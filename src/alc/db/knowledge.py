"""PostgreSQL Knowledge Entries, their version history, Knowledge Proposals and use.

Every change writes a knowledge_entry_version row and an audit row in the same
transaction; audit rows carry ids, versions and states only, never entry text
(checklist A7, B3). An edit clears the embedding, so the worker embeds the new version.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from alc.db.models import (
    AppSettingRow,
    AuditLogRow,
    KnowledgeEntryRow,
    KnowledgeEntryVersionRow,
    KnowledgeProposalRow,
    KnowledgeUseRow,
)
from alc.db.vector import to_literal
from alc.domain.knowledge import (
    AppliesTo,
    Change,
    EntryDraft,
    EntryStatus,
    EntryVersion,
    Kind,
    KnowledgeEntry,
    KnowledgeProposal,
    ProposalSource,
    ProposalStatus,
)
from alc.llm_usage import current_attribution

USE_WINDOW = timedelta(days=30)
LIST_LIMIT = 500


class StaleEntry(Exception):
    """The entry changed since the form (or proposal) was based on it."""


class NotFound(Exception):
    pass


class AlreadyDecided(Exception):
    pass


def _entry(row: KnowledgeEntryRow, searchable: bool, uses: int = 0) -> KnowledgeEntry:
    return KnowledgeEntry(
        id=row.id,
        title=row.title,
        body=row.body,
        kind=Kind(row.kind),
        applies_to=AppliesTo(row.applies_to),
        status=EntryStatus(row.status),
        version=row.version,
        created_by=row.created_by,
        created_at=row.created_at,
        updated_at=row.updated_at,
        searchable=searchable,
        uses_30d=uses,
    )


def _proposal(row: KnowledgeProposalRow) -> KnowledgeProposal:
    return KnowledgeProposal(
        id=row.id,
        entry_id=row.entry_id,
        title=row.title,
        body=row.body,
        kind=Kind(row.kind),
        applies_to=AppliesTo(row.applies_to),
        rationale=row.rationale,
        source=ProposalSource(row.source),
        source_ref=row.source_ref,
        status=ProposalStatus(row.status),
        created_by=row.created_by,
        created_at=row.created_at,
        decided_by=row.decided_by,
        decided_at=row.decided_at,
        decision_reason=row.decision_reason,
        base_version=row.base_version,
    )


def _version(row: KnowledgeEntryVersionRow) -> EntryVersion:
    return EntryVersion(
        entry_id=row.entry_id,
        version=row.version,
        title=row.title,
        body=row.body,
        kind=Kind(row.kind),
        applies_to=AppliesTo(row.applies_to),
        status=EntryStatus(row.status),
        change=Change(row.change),
        changed_by=row.changed_by,
        changed_at=row.changed_at,
        proposal_id=row.proposal_id,
    )


_ENTRY_COLUMNS = (
    KnowledgeEntryRow,
    KnowledgeEntryRow.embedding.is_not(None).label("searchable"),
)


class SqlKnowledgeStore:
    def __init__(self, sessions: async_sessionmaker) -> None:
        self._sessions = sessions

    # --- helpers -----------------------------------------------------------------------

    @staticmethod
    def _history(
        s: AsyncSession, row: KnowledgeEntryRow, change: Change, actor: str, proposal_id=None
    ) -> None:
        s.add(
            KnowledgeEntryVersionRow(
                entry_id=row.id,
                version=row.version,
                title=row.title,
                body=row.body,
                kind=row.kind,
                applies_to=row.applies_to,
                status=row.status,
                change=change.value,
                changed_by=actor,
                proposal_id=proposal_id,
            )
        )

    @staticmethod
    def _audit(
        s: AsyncSession, actor: str, action: str, subject_type: str, subject_id, **detail: Any
    ) -> None:
        s.add(
            AuditLogRow(
                actor=actor,
                action=action,
                subject_type=subject_type,
                subject_id=str(subject_id),
                detail={k: v for k, v in detail.items() if v is not None},
            )
        )

    @staticmethod
    async def _locked(s: AsyncSession, entry_id: uuid.UUID) -> KnowledgeEntryRow:
        row = await s.scalar(
            select(KnowledgeEntryRow).where(KnowledgeEntryRow.id == entry_id).with_for_update()
        )
        if row is None:
            raise NotFound()
        return row

    # --- entries -----------------------------------------------------------------------

    async def create_entry(
        self, draft: EntryDraft, actor: str, *, proposal_id: uuid.UUID | None = None, s=None
    ) -> uuid.UUID:
        if s is None:
            async with self._sessions.begin() as s:
                return await self.create_entry(draft, actor, proposal_id=proposal_id, s=s)
        row = KnowledgeEntryRow(
            id=uuid.uuid4(),
            title=draft.title,
            body=draft.body,
            kind=draft.kind.value,
            applies_to=draft.applies_to.value,
            status=EntryStatus.ACTIVE.value,
            created_by=actor,
            version=1,
        )
        s.add(row)
        await s.flush()
        change = Change.APPROVED if proposal_id else Change.CREATED
        self._history(s, row, change, actor, proposal_id)
        self._audit(
            s,
            actor,
            "knowledge_entry_created",
            "knowledge_entry",
            row.id,
            version=1,
            proposal_id=str(proposal_id) if proposal_id else None,
        )
        return row.id

    async def update_entry(
        self,
        entry_id: uuid.UUID,
        draft: EntryDraft,
        actor: str,
        expected_version: int | None,
        *,
        proposal_id: uuid.UUID | None = None,
        s=None,
    ) -> int:
        if s is None:
            async with self._sessions.begin() as s:
                return await self.update_entry(
                    entry_id, draft, actor, expected_version, proposal_id=proposal_id, s=s
                )
        row = await self._locked(s, entry_id)
        if expected_version is not None and row.version != expected_version:
            raise StaleEntry()
        if proposal_id is not None:
            row.status = EntryStatus.ACTIVE.value  # an approved change is in use again
        row.title, row.body = draft.title, draft.body
        row.kind, row.applies_to = draft.kind.value, draft.applies_to.value
        row.version += 1
        row.embedding = None  # the worker embeds the new version
        row.updated_at = func.now()
        await s.flush()
        self._history(s, row, Change.APPROVED if proposal_id else Change.EDITED, actor, proposal_id)
        self._audit(
            s,
            actor,
            "knowledge_entry_edited",
            "knowledge_entry",
            entry_id,
            version=row.version,
            proposal_id=str(proposal_id) if proposal_id else None,
        )
        return row.version

    async def set_status(self, entry_id: uuid.UUID, status: EntryStatus, actor: str) -> bool:
        """Archive or restore. False when the entry already had that status."""
        async with self._sessions.begin() as s:
            row = await self._locked(s, entry_id)
            if row.status == status.value:
                return False
            row.status = status.value
            row.version += 1
            row.updated_at = func.now()
            await s.flush()
            change = Change.ARCHIVED if status is EntryStatus.ARCHIVED else Change.RESTORED
            self._history(s, row, change, actor)
            self._audit(
                s,
                actor,
                f"knowledge_entry_{change.value}",
                "knowledge_entry",
                entry_id,
                version=row.version,
            )
            return True

    async def get_entry(self, entry_id: uuid.UUID) -> KnowledgeEntry | None:
        async with self._sessions() as s:
            found = (
                await s.execute(select(*_ENTRY_COLUMNS).where(KnowledgeEntryRow.id == entry_id))
            ).first()
            if found is None:
                return None
            uses = await self._use_counts(s, [entry_id])
            return _entry(found[0], found[1], uses.get(entry_id, 0))

    async def list_entries(
        self, search: str = "", status: EntryStatus | None = None, limit: int = LIST_LIMIT
    ) -> list[KnowledgeEntry]:
        stmt = select(*_ENTRY_COLUMNS).order_by(KnowledgeEntryRow.updated_at.desc()).limit(limit)
        if status is not None:
            stmt = stmt.where(KnowledgeEntryRow.status == status.value)
        needle = " ".join(search.split())
        if needle:
            pattern = "%" + needle.replace("\\", "\\\\").replace("%", r"\%").replace("_", r"\_")
            pattern += "%"
            stmt = stmt.where(
                or_(
                    KnowledgeEntryRow.title.ilike(pattern, escape="\\"),
                    KnowledgeEntryRow.body.ilike(pattern, escape="\\"),
                )
            )
        async with self._sessions() as s:
            rows = (await s.execute(stmt)).all()
            uses = await self._use_counts(s, [r[0].id for r in rows])
        return [_entry(r[0], r[1], uses.get(r[0].id, 0)) for r in rows]

    async def versions(self, entry_id: uuid.UUID) -> list[EntryVersion]:
        async with self._sessions() as s:
            rows = await s.scalars(
                select(KnowledgeEntryVersionRow)
                .where(KnowledgeEntryVersionRow.entry_id == entry_id)
                .order_by(KnowledgeEntryVersionRow.version.desc())
            )
            return [_version(r) for r in rows]

    async def count_entries(self) -> int:
        async with self._sessions() as s:
            return await s.scalar(select(func.count()).select_from(KnowledgeEntryRow)) or 0

    @staticmethod
    async def _use_counts(s: AsyncSession, ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, int]:
        if not ids:
            return {}
        rows = await s.execute(
            select(KnowledgeUseRow.entry_id, func.count())
            .where(
                KnowledgeUseRow.entry_id.in_(ids),
                KnowledgeUseRow.at > func.now() - USE_WINDOW,
            )
            .group_by(KnowledgeUseRow.entry_id)
        )
        return dict(rows.all())

    # --- embeddings (the worker) -----------------------------------------------------

    async def pending_embedding(self, limit: int = 20) -> list[KnowledgeEntry]:
        async with self._sessions() as s:
            rows = await s.scalars(
                select(KnowledgeEntryRow)
                .where(KnowledgeEntryRow.embedding.is_(None))
                .order_by(KnowledgeEntryRow.updated_at)
                .limit(limit)
            )
            return [_entry(r, False) for r in rows]

    async def set_embedding(
        self, entry_id: uuid.UUID, version: int, embedding: Sequence[float]
    ) -> bool:
        """Store the embedding of exactly this version (an edit meanwhile wins)."""
        async with self._sessions.begin() as s:
            result = await s.execute(
                update(KnowledgeEntryRow)
                .where(KnowledgeEntryRow.id == entry_id, KnowledgeEntryRow.version == version)
                .values(embedding=list(embedding))
            )
            return result.rowcount == 1

    # --- retrieval (the worker) ------------------------------------------------------

    async def nearest(
        self,
        embedding: Sequence[float],
        applies_to: AppliesTo,
        k: int,
        min_similarity: float,
    ) -> list[KnowledgeEntry]:
        """Active entries for this step by cosine similarity, at least min_similarity."""
        sql = text(
            "SELECT id, 1 - (embedding <=> CAST(:q AS vector)) AS similarity "
            "FROM knowledge_entry "
            "WHERE status = 'active' AND embedding IS NOT NULL "
            "AND applies_to IN (:step, 'all') "
            "ORDER BY embedding <=> CAST(:q AS vector) LIMIT :k"
        )
        async with self._sessions() as s:
            rows = (
                await s.execute(sql, {"q": to_literal(embedding), "step": applies_to.value, "k": k})
            ).all()
            ids = [r.id for r in rows if r.similarity >= min_similarity]
            return await self._by_ids(s, ids)

    async def title_matches(
        self, query: str, applies_to: AppliesTo, k: int, only_unembedded: bool
    ) -> list[KnowledgeEntry]:
        """Fallback: active entries whose title appears (fuzzily) in the query text."""
        sql = text(
            "SELECT id FROM knowledge_entry "
            "WHERE status = 'active' AND applies_to IN (:step, 'all') "
            "AND (NOT :only_unembedded OR embedding IS NULL) "
            "AND word_similarity(lower(title), lower(:q)) >= 0.6 "
            "ORDER BY word_similarity(lower(title), lower(:q)) DESC LIMIT :k"
        )
        params = {"q": query, "step": applies_to.value, "k": k, "only_unembedded": only_unembedded}
        async with self._sessions() as s:
            ids = list(await s.scalars(sql, params))
            return await self._by_ids(s, ids)

    @staticmethod
    async def _by_ids(s: AsyncSession, ids: Sequence[uuid.UUID]) -> list[KnowledgeEntry]:
        if not ids:
            return []
        rows = {
            r[0].id: r
            for r in (
                await s.execute(select(*_ENTRY_COLUMNS).where(KnowledgeEntryRow.id.in_(ids)))
            ).all()
        }
        return [_entry(rows[i][0], rows[i][1]) for i in ids if i in rows]

    async def record_use(
        self, inbound_mail_id: uuid.UUID, step: AppliesTo, entries: Sequence[KnowledgeEntry]
    ) -> None:
        if not entries:
            return
        call_id = uuid.uuid4()
        step_key = current_attribution().agent_step_key  # the agent step, if any
        async with self._sessions.begin() as s:
            s.add_all(
                KnowledgeUseRow(
                    inbound_mail_id=inbound_mail_id,
                    call_id=call_id,
                    step=step.value,
                    entry_id=e.id,
                    entry_version=e.version,
                    agent_step_key=step_key,
                )
                for e in entries
            )

    async def uses_for_mail(self, inbound_mail_id: uuid.UUID) -> list[dict[str, Any]]:
        async with self._sessions() as s:
            rows = await s.scalars(
                select(KnowledgeUseRow)
                .where(KnowledgeUseRow.inbound_mail_id == inbound_mail_id)
                .order_by(KnowledgeUseRow.id)
            )
            return [
                {
                    "call_id": r.call_id,
                    "step": r.step,
                    "entry_id": r.entry_id,
                    "entry_version": r.entry_version,
                    "at": r.at,
                }
                for r in rows
            ]

    # --- proposals ---------------------------------------------------------------------

    async def create_proposal(
        self,
        draft: EntryDraft,
        *,
        entry_id: uuid.UUID | None,
        rationale: str,
        source: ProposalSource,
        source_ref: str | None,
        actor: str,
    ) -> uuid.UUID:
        async with self._sessions.begin() as s:
            base_version = None
            if entry_id is not None:
                base = await s.get(KnowledgeEntryRow, entry_id)
                if base is None:
                    raise NotFound()
                base_version = base.version
            row = KnowledgeProposalRow(
                id=uuid.uuid4(),
                entry_id=entry_id,
                base_version=base_version,
                title=draft.title,
                body=draft.body,
                kind=draft.kind.value,
                applies_to=draft.applies_to.value,
                rationale=rationale,
                source=source.value,
                source_ref=source_ref,
                status=ProposalStatus.OPEN.value,
                created_by=actor,
            )
            s.add(row)
            await s.flush()
            self._audit(
                s,
                actor,
                "knowledge_proposal_created",
                "knowledge_proposal",
                row.id,
                entry_id=str(entry_id) if entry_id else None,
                source=source.value,
            )
            return row.id

    async def get_proposal(self, proposal_id: uuid.UUID) -> KnowledgeProposal | None:
        async with self._sessions() as s:
            row = await s.get(KnowledgeProposalRow, proposal_id)
            return _proposal(row) if row else None

    async def list_proposals(
        self, status: ProposalStatus | None = None, limit: int = LIST_LIMIT
    ) -> list[KnowledgeProposal]:
        stmt = select(KnowledgeProposalRow).limit(limit)
        if status is ProposalStatus.OPEN:
            stmt = stmt.where(KnowledgeProposalRow.status == "open").order_by(
                KnowledgeProposalRow.created_at
            )
        else:
            if status is not None:
                stmt = stmt.where(KnowledgeProposalRow.status == status.value)
            else:
                stmt = stmt.where(KnowledgeProposalRow.status != "open")
            stmt = stmt.order_by(KnowledgeProposalRow.decided_at.desc().nulls_last())
        async with self._sessions() as s:
            return [_proposal(r) for r in await s.scalars(stmt)]

    async def count_open_proposals(self) -> int:
        async with self._sessions() as s:
            return (
                await s.scalar(
                    select(func.count())
                    .select_from(KnowledgeProposalRow)
                    .where(KnowledgeProposalRow.status == "open")
                )
                or 0
            )

    async def _open_locked(self, s: AsyncSession, proposal_id: uuid.UUID) -> KnowledgeProposalRow:
        row = await s.scalar(
            select(KnowledgeProposalRow)
            .where(KnowledgeProposalRow.id == proposal_id)
            .with_for_update()
        )
        if row is None:
            raise NotFound()
        if row.status != ProposalStatus.OPEN.value:
            raise AlreadyDecided()
        return row

    async def approve(self, proposal_id: uuid.UUID, actor: str) -> uuid.UUID:
        """Create or update the entry from the proposal; returns the entry id.

        StaleEntry when the entry changed after the proposal was made: the person sees
        the current text and decides again on a fresh proposal.
        """
        async with self._sessions.begin() as s:
            row = await self._open_locked(s, proposal_id)
            draft = EntryDraft(row.title, row.body, Kind(row.kind), AppliesTo(row.applies_to))
            if row.entry_id is None:
                entry_id = await self.create_entry(draft, actor, proposal_id=row.id, s=s)
            else:
                entry_id = row.entry_id
                await self.update_entry(
                    entry_id, draft, actor, row.base_version, proposal_id=row.id, s=s
                )
            row.status = ProposalStatus.APPROVED.value
            row.decided_by = actor
            row.decided_at = func.now()
            if row.entry_id is None:
                row.entry_id = entry_id
            self._audit(
                s,
                actor,
                "knowledge_proposal_approved",
                "knowledge_proposal",
                proposal_id,
                entry_id=str(entry_id),
            )
            return entry_id

    async def reject(self, proposal_id: uuid.UUID, actor: str, reason: str) -> None:
        async with self._sessions.begin() as s:
            row = await self._open_locked(s, proposal_id)
            row.status = ProposalStatus.REJECTED.value
            row.decided_by = actor
            row.decided_at = func.now()
            row.decision_reason = reason or None
            self._audit(
                s,
                actor,
                "knowledge_proposal_rejected",
                "knowledge_proposal",
                proposal_id,
                with_reason=bool(reason),
            )


# --- the embedding model's shared back-off and "Check again now" -------------------------

EMBEDDINGS_KEY = "knowledge_embeddings"


class SqlEmbeddingHealth:
    """The embedding back-off every worker shares, and "Check again now" requests and
    their answers (alc.knowledge.KnowledgeBase): one JSON value in app_setting. System
    state, so updates are not audited; a person's check request is."""

    def __init__(self, sessions: async_sessionmaker, actor: str = "worker") -> None:
        self._sessions = sessions
        self._actor = actor

    async def get(self) -> dict[str, Any]:
        async with self._sessions() as s:
            value = await s.scalar(
                select(AppSettingRow.value).where(AppSettingRow.key == EMBEDDINGS_KEY)
            )
            return dict(value or {})

    async def _merge(self, s: AsyncSession, patch: dict[str, Any], actor: str) -> None:
        stmt = insert(AppSettingRow).values(
            key=EMBEDDINGS_KEY, value=patch, updated_by=actor, updated_at=func.now()
        )
        stmt = stmt.on_conflict_do_update(
            index_elements=["key"],
            set_={
                "value": AppSettingRow.value.op("||")(stmt.excluded.value),
                "updated_by": stmt.excluded.updated_by,
                "updated_at": func.now(),
            },
        )
        await s.execute(stmt)

    async def update(self, patch: dict[str, Any]) -> None:
        async with self._sessions.begin() as s:
            await self._merge(s, patch, self._actor)

    async def request_check(self, actor: str, at: datetime | None = None) -> str:
        """A person asked to check the embedding model again (audited). Returns the
        request's time, which the answer carries as `last_check.requested_at`."""
        async with self._sessions.begin() as s:
            when = (at or await s.scalar(select(func.now()))).isoformat()
            await self._merge(s, {"check_requested_at": when, "check_requested_by": actor}, actor)
            s.add(
                AuditLogRow(
                    actor=actor,
                    action="embedding_check_requested",
                    subject_type="app_setting",
                    subject_id=EMBEDDINGS_KEY,
                    detail={"key": EMBEDDINGS_KEY},
                )
            )
            return when
