"""PostgreSQL Location directory (ADR-0005): upsert, similarity search, purge, cursor."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, fields
from datetime import date, datetime, timedelta

from sqlalchemy import case, delete, func, select, text, tuple_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import async_sessionmaker

from alc.db.models import DirectoryEntryRow, DirectoryScanStateRow
from alc.domain.directory import (
    Candidate,
    DirectoryEntry,
    ScanCursor,
    ScoredEntry,
    company_agreement,
    company_exact,
    group_by_location,
    house_numbers_agree,
    rank_candidates,
)

UPSERT_CHUNK = 500
# Locations (not rows) a search takes from PostgreSQL before they are scored and ranked
# here; every matching service point of each comes along.
SEARCH_LOCATIONS = 40
SCAN_STATE_ID = 1
_ENTRY_FIELDS = [f.name for f in fields(DirectoryEntry)]


def _to_entry(row: DirectoryEntryRow) -> DirectoryEntry:
    return DirectoryEntry(**{name: getattr(row, name) for name in _ENTRY_FIELDS})


@dataclass(frozen=True)
class DirectoryStats:
    entries: int
    last_success_at: datetime | None
    now: datetime


def _clean(value: str | None) -> str | None:
    value = " ".join((value or "").split())
    return value[:200] or None


class SqlLocationDirectory:
    def __init__(self, sessions: async_sessionmaker) -> None:
        self._sessions = sessions

    async def upsert(self, entries: Sequence[DirectoryEntry], seen_at: datetime) -> int:
        """Insert or update entries per service point, keeping the newest order."""
        if not entries:
            return 0
        t = DirectoryEntryRow.__table__
        total = 0
        async with self._sessions.begin() as s:
            for start in range(0, len(entries), UPSERT_CHUNK):
                chunk = entries[start : start + UPSERT_CHUNK]
                values = []
                for e in chunk:
                    v = e.to_dict()
                    v["last_order_date"] = e.last_order_date
                    v["last_seen_at"] = seen_at
                    values.append(v)
                stmt = insert(t).values(values)
                ex = stmt.excluded
                newer = tuple_(
                    func.coalesce(ex.last_order_date, date(1, 1, 1)),
                    func.coalesce(ex.last_order_number, ""),
                ) >= tuple_(
                    func.coalesce(t.c.last_order_date, date(1, 1, 1)),
                    func.coalesce(t.c.last_order_number, ""),
                )
                set_ = {
                    name: case((newer, ex[name]), else_=t.c[name])
                    for name in _ENTRY_FIELDS
                    if name not in ("service_point", "last_seen_at")
                }
                set_["last_seen_at"] = func.greatest(t.c.last_seen_at, ex.last_seen_at)
                stmt = stmt.on_conflict_do_update(index_elements=["service_point"], set_=set_)
                result = await s.execute(stmt)
                total += result.rowcount or 0
        return total

    async def search(
        self,
        company: str | None = None,
        street: str | None = None,
        postcode: str | None = None,
        city: str | None = None,
        free_text: str | None = None,
    ) -> list[Candidate]:
        """Ranked candidates (at most eight), grouped by Customer and Location."""
        params = {
            "company": _clean(company),
            "street": _clean(street),
            "postcode": _clean(postcode),
            "city": _clean(city),
            "free": _clean(free_text),
            "limit": SEARCH_LOCATIONS,
        }
        if not any(params[k] for k in ("company", "street", "postcode", "city", "free")):
            return []
        sql = text(
            """
            WITH q AS (
              SELECT CAST(:company AS text) AS company, CAST(:street AS text) AS street,
                     CAST(:postcode AS text) AS postcode, CAST(:city AS text) AS city,
                     CAST(:free AS text) AS free
            ), scored AS (
              SELECT d.*,
                CASE WHEN q.company IS NULL AND q.free IS NULL THEN NULL ELSE greatest(
                    word_similarity(coalesce(q.company, ''), coalesce(d.customer_name, '')),
                    word_similarity(coalesce(q.company, ''), coalesce(d.customer_name_2, '')),
                    word_similarity(coalesce(q.company, ''), coalesce(d.location_name, '')),
                    word_similarity(coalesce(q.free, ''), coalesce(d.location_name, '')),
                    word_similarity(coalesce(q.free, ''), coalesce(d.customer_name, ''))
                  ) END AS s_company,
                CASE WHEN q.street IS NULL THEN NULL
                  ELSE word_similarity(q.street, coalesce(d.location_street, '')) END AS s_street,
                CASE WHEN q.postcode IS NULL THEN NULL
                  WHEN d.location_postcode = q.postcode THEN 1.0 ELSE 0.0 END AS s_postcode,
                CASE WHEN q.city IS NULL THEN NULL
                  ELSE similarity(q.city, coalesce(d.location_city, '')) END AS s_city,
                coalesce(d.customer_number, '') AS k_customer,
                coalesce(d.location_id, '') AS k_location
              FROM directory_entry d CROSS JOIN q
              WHERE q.company <% d.customer_name
                 OR q.company <% d.customer_name_2
                 OR q.company <% d.location_name
                 OR q.free <% d.location_name
                 OR q.street <% d.location_street
                 OR d.location_postcode = q.postcode
                 OR q.city % d.location_city
            ), locations AS (
              -- grouped into Locations before the limit: a Location with many service
              -- points must not crowd out another one
              SELECT k_customer, k_location,
                max(0.5 * coalesce(s_company, 0) + 0.25 * coalesce(s_street, 0)
                    + 0.15 * coalesce(s_postcode, 0) + 0.1 * coalesce(s_city, 0)) AS best
              FROM scored GROUP BY k_customer, k_location
              ORDER BY best DESC, k_customer, k_location
              LIMIT :limit
            )
            SELECT scored.* FROM scored
            JOIN locations USING (k_customer, k_location)
            """
        )
        async with self._sessions() as s:
            rows = (await s.execute(sql, params)).mappings().all()
        # The trigram query finds the rows; the company field is then scored on its
        # distinctive words, so a generic word or part of a longer name never counts as
        # agreement (alc.domain.directory.company_agreement).
        scored = []
        for r in rows:
            entry = DirectoryEntry(**{name: r[name] for name in _ENTRY_FIELDS})
            scored.append(
                ScoredEntry(
                    entry=entry,
                    company=_company(params["company"], params["free"], entry),
                    street=_f(r["s_street"]),
                    postcode=_f(r["s_postcode"]),
                    city=_f(r["s_city"]),
                    company_exact=company_exact(
                        params["company"],
                        entry.customer_name,
                        entry.customer_name_2,
                        entry.location_name,
                    ),
                    house_number_agrees=house_numbers_agree(
                        params["street"], entry.location_street
                    ),
                )
            )
        return rank_candidates(scored)

    async def location_entries(
        self, customer_number: str | None, location_id: str | None
    ) -> list[DirectoryEntry]:
        """Every service point of one Customer's Location."""
        async with self._sessions() as s:
            rows = await s.scalars(
                select(DirectoryEntryRow)
                .where(
                    DirectoryEntryRow.customer_number == customer_number,
                    DirectoryEntryRow.location_id == location_id,
                )
                .order_by(DirectoryEntryRow.service_point)
            )
            return [_to_entry(r) for r in rows]

    async def candidate_for(self, customer_number: str, location_id: str) -> Candidate | None:
        entries = await self.location_entries(customer_number, location_id)
        groups = group_by_location(entries)
        return groups[0] if groups else None

    async def stats(self) -> DirectoryStats:
        async with self._sessions() as s:
            count = await s.scalar(select(func.count()).select_from(DirectoryEntryRow)) or 0
            last = await s.scalar(
                select(DirectoryScanStateRow.last_success_at).where(
                    DirectoryScanStateRow.id == SCAN_STATE_ID
                )
            )
            now = await s.scalar(select(func.now()))
        return DirectoryStats(entries=count, last_success_at=last, now=now)

    async def purge_unseen(self, older_than: timedelta) -> int:
        async with self._sessions.begin() as s:
            result = await s.execute(
                delete(DirectoryEntryRow).where(
                    DirectoryEntryRow.last_seen_at < func.now() - older_than
                )
            )
            return result.rowcount or 0

    async def load_cursor(self) -> ScanCursor:
        async with self._sessions() as s:
            raw = await s.scalar(
                select(DirectoryScanStateRow.cursor).where(
                    DirectoryScanStateRow.id == SCAN_STATE_ID
                )
            )
        return ScanCursor.from_json(raw)

    async def save_cursor(
        self,
        cursor: ScanCursor,
        *,
        success_at: datetime | None = None,
        error: str | None = None,
        run_at: datetime | None = None,
    ) -> None:
        values: dict = {"id": SCAN_STATE_ID, "cursor": cursor.to_json()}
        if run_at is not None:
            values["last_run_at"] = run_at
        if success_at is not None:
            values["last_success_at"] = success_at
            values["last_error"] = None
        if error is not None:
            values["last_error"] = error
        stmt = insert(DirectoryScanStateRow).values(values)
        stmt = stmt.on_conflict_do_update(
            index_elements=["id"], set_={k: stmt.excluded[k] for k in values if k != "id"}
        )
        async with self._sessions.begin() as s:
            await s.execute(stmt)


def _company(company: str | None, free: str | None, e: DirectoryEntry) -> float | None:
    """The company field's agreement: the company against the Customer's names and the
    Location name, the site name against the Location and Customer name; the better."""
    scores = [
        s
        for s in (
            company_agreement(company, e.customer_name, e.customer_name_2, e.location_name),
            company_agreement(free, e.location_name, e.customer_name),
        )
        if s is not None
    ]
    return max(scores) if scores else None


def _f(value) -> float | None:
    return None if value is None else float(value)
