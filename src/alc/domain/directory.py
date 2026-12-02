"""The Location directory (ADR-0005): minimised order rows, one entry per service point,
the adaptive prefix scan over order numbers, and ranking of search candidates.

Pure: no I/O. Contact fields of the order history (contact persons, Disposer e-mail
addresses, phone numbers and postal addresses) never get past `minimise_row`: the
mapping below is an allowlist, so any field not named here is dropped.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field, fields, replace
from datetime import date, datetime

# --- order rows -----------------------------------------------------------------

# Order-history field -> OrderRow attribute. Everything else is dropped at the boundary.
ALLOWED_FIELDS: dict[str, str] = {
    "AUFTRAG_NR": "order_number",
    "AUFTRAG_POS_NR": "position_number",
    "AUFTRAG_DATUM": "order_date",
    "WUNSCH_DATUM": "requested_date",
    "AUSFUEHRUNG_DATUM": "performed_date",
    "AUFTRAGSART": "action",
    "AUFTRAGSTYP": "order_type",
    "AUFTRAGSSTATUS": "order_status",
    "ANFAHRRYTHMUS": "rhythm",
    "PLAN_MENGE": "planned_quantity",
    "ECHT_MENGE": "actual_quantity",
    "KUNDE_NR": "customer_number",
    "CUSTOMER_NAME": "customer_name",
    "CUSTOMER_NAME_2": "customer_name_2",
    "LOCATION_ID": "location_id",
    "STANDORT_NR": "location_number",
    "STANDORT_NAME": "location_name",
    "STANDORT_NAME_EXTERN": "location_name_external",
    "STANDORT_STRASSE": "location_street",
    "STANDORT_POSTLEITZAHL": "location_postcode",
    "STANDORT_ORT": "location_city",
    "STANDORT_LAND": "location_country",
    "LEISTUNGSORT_NR": "service_point",
    "BEHAELTER": "container",
    "BEHAELTER_NR": "container_number",
    "SORTE": "waste_type",
    "SORTE_NR": "waste_type_number",
    "AVV_NR": "avv_code",
    "AVV_BESCHREIBUNG": "avv_description",
    "ENTSORGER_NR_BEAUFTRAGTER": "commissioned_disposer_number",
    "ENTSORGER_NAME_B": "commissioned_disposer_name",
    "ENTSORGER_NR_LEISTENDER": "performing_disposer_number",
    "ENTSORGER_NAME_L": "performing_disposer_name",
    "KOSTENTRAEGER_NR": "cost_bearer_number",
    "REFERENZ_NR_EXTERN": "external_reference",
    "EXTERNE_STANDORT_NR": "external_location_number",
}
_DATE_FIELDS = {"order_date", "requested_date", "performed_date"}
_INT_FIELDS = {"planned_quantity", "actual_quantity"}
MAX_TEXT = 300

# Order history writes order numbers as "En" + 8 digits; Senders and models write "EN".
# Both are matched against the whole string (`fullmatch`): with `match`, a `$` would
# also accept a trailing newline.
ORDER_NUMBER = re.compile(r"EN\d{8}", re.IGNORECASE)
PATTERN = re.compile(r"EN\d{0,8}%?")


def is_order_number(value: object) -> bool:
    return isinstance(value, str) and ORDER_NUMBER.fullmatch(value) is not None


def is_pattern(value: object) -> bool:
    return isinstance(value, str) and PATTERN.fullmatch(value) is not None


ROW_CAP = 400  # the order-history service returns at most this many rows per call
FULL_PATTERN_LENGTH = 10  # "EN" + 8 digits


@dataclass(frozen=True, slots=True)
class OrderRow:
    """One order position, minimised (no contact data)."""

    order_number: str | None = None
    position_number: str | None = None
    order_date: date | None = None
    requested_date: date | None = None
    performed_date: date | None = None
    action: str | None = None
    order_type: str | None = None
    order_status: str | None = None
    rhythm: str | None = None
    planned_quantity: int | None = None
    actual_quantity: int | None = None
    customer_number: str | None = None
    customer_name: str | None = None
    customer_name_2: str | None = None
    location_id: str | None = None
    location_number: str | None = None
    location_name: str | None = None
    location_name_external: str | None = None
    location_street: str | None = None
    location_postcode: str | None = None
    location_city: str | None = None
    location_country: str | None = None
    service_point: str | None = None
    container: str | None = None
    container_number: str | None = None
    waste_type: str | None = None
    waste_type_number: str | None = None
    avv_code: str | None = None
    avv_description: str | None = None
    commissioned_disposer_number: str | None = None
    commissioned_disposer_name: str | None = None
    performing_disposer_number: str | None = None
    performing_disposer_name: str | None = None
    cost_bearer_number: str | None = None
    external_reference: str | None = None
    external_location_number: str | None = None


def _as_date(value) -> date | None:
    if not isinstance(value, str) or len(value) < 10:
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


def _as_int(value) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return None


def _as_text(value) -> str | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        value = str(value)
    if not isinstance(value, str):
        return None
    value = " ".join(value.split())
    return value[:MAX_TEXT] or None


def minimise_row(raw: dict) -> OrderRow:
    """Keep only the allowlisted fields of one order-history row, typed."""
    values = {}
    for source, target in ALLOWED_FIELDS.items():
        value = raw.get(source)
        if target in _DATE_FIELDS:
            values[target] = _as_date(value)
        elif target in _INT_FIELDS:
            values[target] = _as_int(value)
        else:
            values[target] = _as_text(value)
    return OrderRow(**values)


# --- directory entries ----------------------------------------------------------


@dataclass(frozen=True, slots=True)
class DirectoryEntry:
    """One service point at a Location, with its most recent order."""

    service_point: str
    customer_number: str | None = None
    customer_name: str | None = None
    customer_name_2: str | None = None
    location_id: str | None = None
    location_number: str | None = None
    location_name: str | None = None
    location_street: str | None = None
    location_postcode: str | None = None
    location_city: str | None = None
    location_country: str | None = None
    container: str | None = None
    container_number: str | None = None
    waste_type: str | None = None
    waste_type_number: str | None = None
    avv_code: str | None = None
    avv_description: str | None = None
    order_type: str | None = None
    rhythm: str | None = None
    commissioned_disposer_number: str | None = None
    commissioned_disposer_name: str | None = None
    performing_disposer_number: str | None = None
    performing_disposer_name: str | None = None
    last_order_number: str | None = None
    last_order_action: str | None = None
    last_order_date: date | None = None
    last_planned_quantity: int | None = None
    last_seen_at: datetime | None = None

    @property
    def location_key(self) -> tuple[str, str]:
        return (self.customer_number or "", self.location_id or "")

    def to_dict(self) -> dict:
        out = {f.name: getattr(self, f.name) for f in fields(self)}
        for key in ("last_order_date", "last_seen_at"):
            if out[key] is not None:
                out[key] = out[key].isoformat()
        return out

    @classmethod
    def from_dict(cls, data: dict) -> DirectoryEntry:
        known = {f.name for f in fields(cls)}
        values = {k: v for k, v in data.items() if k in known}
        if isinstance(values.get("last_order_date"), str):
            values["last_order_date"] = date.fromisoformat(values["last_order_date"])
        if isinstance(values.get("last_seen_at"), str):
            values["last_seen_at"] = datetime.fromisoformat(values["last_seen_at"])
        return cls(**values)


def _newness(row: OrderRow) -> tuple:
    return (row.order_date or date.min, row.order_number or "", row.position_number or "")


def entry_from_row(row: OrderRow) -> DirectoryEntry:
    assert row.service_point
    return DirectoryEntry(
        service_point=row.service_point,
        customer_number=row.customer_number,
        customer_name=row.customer_name,
        customer_name_2=row.customer_name_2,
        location_id=row.location_id,
        location_number=row.location_number,
        location_name=row.location_name or row.location_name_external,
        location_street=row.location_street,
        location_postcode=row.location_postcode,
        location_city=row.location_city,
        location_country=row.location_country,
        container=row.container,
        container_number=row.container_number,
        waste_type=row.waste_type,
        waste_type_number=row.waste_type_number,
        avv_code=row.avv_code,
        avv_description=row.avv_description,
        order_type=row.order_type,
        rhythm=row.rhythm,
        commissioned_disposer_number=row.commissioned_disposer_number,
        commissioned_disposer_name=row.commissioned_disposer_name,
        performing_disposer_number=row.performing_disposer_number,
        performing_disposer_name=row.performing_disposer_name,
        last_order_number=row.order_number,
        last_order_action=row.action,
        last_order_date=row.order_date,
        last_planned_quantity=row.planned_quantity,
    )


def entries_from_rows(rows: Iterable[OrderRow]) -> list[DirectoryEntry]:
    """One entry per service point, from its newest order position among `rows`.

    Rows without a service point, Customer number or Location id are skipped: without
    them an entry cannot be told apart from other unidentified ones, and all of those
    would collapse into one search candidate.
    """
    newest: dict[str, OrderRow] = {}
    for row in rows:
        if not (row.service_point and row.customer_number and row.location_id):
            continue
        current = newest.get(row.service_point)
        if current is None or _newness(row) > _newness(current):
            newest[row.service_point] = row
    return [entry_from_row(r) for r in newest.values()]


# --- adaptive prefix scan ---------------------------------------------------------


@dataclass
class ScanCursor:
    """Where the directory refresh stands: a stack of prefixes still to call.

    The last element is called next. A call that returns the row cap pushes the ten
    one-digit-longer prefixes, the highest (newest order numbers) on top. A prefix whose
    call fails in MAX_FAILED_RUNS runs in a row is split one digit deeper (or, at full
    length, skipped for this cycle) so it cannot hold up the rest of the scan.
    """

    pending: list[str] = field(default_factory=list)
    cycle: int = 0  # completed full scans
    calls_in_cycle: int = 0
    failed_prefix: str | None = None  # the prefix whose call failed in the last run(s)
    failed_runs: int = 0  # consecutive runs in which that prefix failed
    skipped: list[str] = field(default_factory=list)  # full order numbers given up this cycle

    def next_prefix(self) -> str | None:
        return self.pending[-1] if self.pending else None

    def to_json(self) -> str:
        return json.dumps(
            {
                "pending": self.pending,
                "cycle": self.cycle,
                "calls_in_cycle": self.calls_in_cycle,
                "failed_prefix": self.failed_prefix,
                "failed_runs": self.failed_runs,
                "skipped": self.skipped,
            }
        )

    @classmethod
    def from_json(cls, text: str | None) -> ScanCursor:
        if not text:
            return cls()
        data = json.loads(text)
        pending = [p for p in data.get("pending", []) if is_pattern(p)]
        failed = data.get("failed_prefix")
        return cls(
            pending=pending,
            cycle=int(data.get("cycle", 0)),
            calls_in_cycle=int(data.get("calls_in_cycle", 0)),
            failed_prefix=failed if is_pattern(failed) else None,
            failed_runs=int(data.get("failed_runs", 0)) if is_pattern(failed) else 0,
            skipped=[p for p in data.get("skipped", []) if is_pattern(p)],
        )


def seed_cursor(year: int, cycle: int = 0) -> ScanCursor:
    """Current and previous year's order numbers; the current year is scanned first."""
    current, previous = f"EN{year % 100:02d}", f"EN{(year - 1) % 100:02d}"
    return ScanCursor(pending=[previous, current], cycle=cycle)


def pattern_for(prefix: str) -> str:
    return prefix if len(prefix) >= FULL_PATTERN_LENGTH else f"{prefix}%"


def next_cursor_after_call(
    cursor: ScanCursor, prefix: str, rows_returned: int, cap: int = ROW_CAP
) -> ScanCursor:
    pending = [p for p in cursor.pending if p != prefix]
    if rows_returned >= cap and len(prefix) < FULL_PATTERN_LENGTH:
        pending.extend(f"{prefix}{d}" for d in range(10))  # "…9" ends on top
    failed = (
        (None, 0)
        if prefix == cursor.failed_prefix
        else (
            cursor.failed_prefix,
            cursor.failed_runs,
        )
    )
    return replace(
        cursor,
        pending=pending,
        calls_in_cycle=cursor.calls_in_cycle + 1,
        failed_prefix=failed[0],
        failed_runs=failed[1],
    )


MAX_FAILED_RUNS = 3


def next_cursor_after_failure(
    cursor: ScanCursor, prefix: str, max_failed_runs: int = MAX_FAILED_RUNS
) -> tuple[ScanCursor, str | None]:
    """Count a run that failed on `prefix`. After `max_failed_runs` such runs in a row the
    prefix is split into its ten one-digit-longer prefixes ("split") or, when it is a
    full order number, dropped for this cycle ("skipped"); otherwise nothing changes
    but the count (None)."""
    runs = cursor.failed_runs + 1 if cursor.failed_prefix == prefix else 1
    if runs < max_failed_runs:
        return replace(cursor, failed_prefix=prefix, failed_runs=runs), None
    pending = [p for p in cursor.pending if p != prefix]
    if len(prefix) < FULL_PATTERN_LENGTH:
        pending.extend(f"{prefix}{d}" for d in range(10))
        return replace(cursor, pending=pending, failed_prefix=None, failed_runs=0), "split"
    skipped = [*cursor.skipped, prefix]
    return (
        replace(cursor, pending=pending, failed_prefix=None, failed_runs=0, skipped=skipped),
        "skipped",
    )


# --- search candidates ---------------------------------------------------------------

MAX_CANDIDATES = 8
WEIGHTS = {"company": 0.5, "street": 0.25, "postcode": 0.15, "city": 0.1}
# A candidate resolves deterministically when it alone scores at least this, with a
# strong company or street match (a postcode alone never resolves).
RESOLVE_THRESHOLD = 0.8
STRONG_FIELD = 0.6
# Weaker candidates still go to the tie-break; below this they are not shown at all.
MIN_CANDIDATE_SCORE = 0.35


@dataclass(frozen=True, slots=True)
class ScoredEntry:
    """A directory entry with its similarity per search field (None: field not given)."""

    entry: DirectoryEntry
    company: float | None = None
    street: float | None = None
    postcode: float | None = None
    city: float | None = None

    @property
    def score(self) -> float:
        given = {k: getattr(self, k) for k in WEIGHTS if getattr(self, k) is not None}
        if not given:
            return 0.0
        total = sum(WEIGHTS[k] for k in given)
        return sum(WEIGHTS[k] * v for k, v in given.items()) / total

    @property
    def strong(self) -> bool:
        return max(self.company or 0.0, self.street or 0.0) >= STRONG_FIELD


@dataclass(frozen=True, slots=True)
class Candidate:
    """One Customer and Location that a mail may refer to, with its service points."""

    customer_number: str | None
    customer_name: str | None
    customer_name_2: str | None
    location_id: str | None
    location_number: str | None
    location_name: str | None
    location_street: str | None
    location_postcode: str | None
    location_city: str | None
    score: float
    strong: bool
    service_points: tuple[DirectoryEntry, ...]

    @classmethod
    def from_entries(
        cls, entries: Sequence[DirectoryEntry], score: float = 1.0, strong: bool = True
    ) -> Candidate:
        first = max(entries, key=lambda e: e.last_order_date or date.min)
        return cls(
            customer_number=first.customer_number,
            customer_name=first.customer_name,
            customer_name_2=first.customer_name_2,
            location_id=first.location_id,
            location_number=first.location_number,
            location_name=first.location_name,
            location_street=first.location_street,
            location_postcode=first.location_postcode,
            location_city=first.location_city,
            score=score,
            strong=strong,
            service_points=tuple(sorted(entries, key=lambda e: e.service_point)),
        )

    @property
    def address(self) -> str:
        town = " ".join(p for p in (self.location_postcode, self.location_city) if p)
        return ", ".join(p for p in (self.location_street, town) if p)


def group_by_location(entries: Iterable[DirectoryEntry]) -> list[Candidate]:
    groups: dict[tuple[str, str], list[DirectoryEntry]] = {}
    for e in entries:
        groups.setdefault(e.location_key, []).append(e)
    return [Candidate.from_entries(g) for g in groups.values()]


def rank_candidates(scored: Iterable[ScoredEntry]) -> list[Candidate]:
    """Group scored entries by Customer and Location, best first, at most eight."""
    groups: dict[tuple[str, str], list[ScoredEntry]] = {}
    for s in scored:
        groups.setdefault(s.entry.location_key, []).append(s)
    candidates = [
        Candidate.from_entries(
            [s.entry for s in group],
            score=round(max(s.score for s in group), 4),
            strong=any(s.strong for s in group),
        )
        for group in groups.values()
    ]
    candidates.sort(key=lambda c: (-c.score, c.customer_number or "", c.location_id or ""))
    return candidates[:MAX_CANDIDATES]


@dataclass(frozen=True)
class ResolutionDecision:
    resolved: Candidate | None
    needs_tie_break: tuple[Candidate, ...] = ()


def decide_resolution(candidates: Sequence[Candidate]) -> ResolutionDecision:
    """The deterministic rule of Customer Resolution (ADR-0003).

    Exactly one strong candidate at or above RESOLVE_THRESHOLD resolves. Otherwise the
    plausible candidates go to the tie-break, which may only choose one of them.
    """
    above = [c for c in candidates if c.score >= RESOLVE_THRESHOLD and c.strong]
    if len(above) == 1:
        return ResolutionDecision(resolved=above[0])
    plausible = tuple(c for c in candidates if c.score >= MIN_CANDIDATE_SCORE)
    return ResolutionDecision(resolved=None, needs_tie_break=plausible)
