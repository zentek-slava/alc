"""Knowledge for Benchmark replays: what-if proposals, and entries held in memory.

Both are knowledge *stores* for the unchanged retrieval logic (alc.knowledge.
KnowledgeBase), so a replay looks knowledge up exactly as the agent does:

- `WhatIfStore` treats open Knowledge Proposals as active without approving anything:
  a change proposal replaces its entry's text, a new-entry proposal is one more entry.
  Proposals have no embedding yet (like a freshly approved entry), so they are found by
  title (alc.domain.trigram, PostgreSQL's threshold) or, if an embedder is given, by
  cosine similarity of an embedding made on the fly.
- `InMemoryKnowledgeStore` serves entries fetched through the skill API on a developer
  machine (no database there).
"""

from __future__ import annotations

import math
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime

from alc.domain.knowledge import (
    AppliesTo,
    EntryStatus,
    Kind,
    KnowledgeEntry,
    embedding_text,
)
from alc.domain.trigram import WORD_SIMILARITY_THRESHOLD, word_similarity
from alc.logging import get_logger

log = get_logger(__name__)


def entry_from_dict(d: dict) -> KnowledgeEntry:
    now = datetime.now(UTC)
    return KnowledgeEntry(
        id=uuid.UUID(str(d["id"])),
        title=d["title"],
        body=d["body"],
        kind=Kind(d["kind"]),
        applies_to=AppliesTo(d["applies_to"]),
        status=EntryStatus(d.get("status", "active")),
        version=int(d.get("version", 1)),
        created_by=d.get("created_by", ""),
        created_at=now,
        updated_at=now,
        searchable=False,
    )


def proposal_as_entry(p) -> KnowledgeEntry:
    """A Knowledge Proposal (domain record or API dict) as the entry it would make."""
    get = (lambda k: p.get(k)) if isinstance(p, dict) else (lambda k: getattr(p, k))
    entry_id = get("entry_id")
    base = get("base_version")
    now = datetime.now(UTC)
    return KnowledgeEntry(
        id=uuid.UUID(str(entry_id or get("id"))),
        title=get("title"),
        body=get("body"),
        kind=Kind(get("kind")),
        applies_to=AppliesTo(get("applies_to")),
        status=EntryStatus.ACTIVE,
        version=(int(base) + 1) if base else 1,
        created_by="proposal",
        created_at=now,
        updated_at=now,
        searchable=False,
    )


def _applies(entry: KnowledgeEntry, step: AppliesTo) -> bool:
    return entry.status is EntryStatus.ACTIVE and entry.applies_to in (step, AppliesTo.ALL)


def _cosine(a: Sequence[float], b: Sequence[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=False))
    na = math.sqrt(sum(x * x for x in a)) or 1.0
    nb = math.sqrt(sum(y * y for y in b)) or 1.0
    return dot / (na * nb)


def _title_hits(entries, query: str, step: AppliesTo, k: int) -> list[KnowledgeEntry]:
    scored = [
        (word_similarity(e.title.lower(), query.lower()), e) for e in entries if _applies(e, step)
    ]
    hits = [(s, e) for s, e in scored if s >= WORD_SIMILARITY_THRESHOLD]
    hits.sort(key=lambda t: -t[0])
    return [e for _, e in hits[:k]]


class _Embedded:
    """Embeddings of entries made on the fly (None for all when embedding fails)."""

    def __init__(self, embedder) -> None:
        self._embedder = embedder
        self._vectors: dict[tuple[uuid.UUID, int], list[float] | None] = {}

    async def vectors(self, entries: Sequence[KnowledgeEntry]):
        if self._embedder is None or not self._embedder.configured:
            return {}
        missing = [e for e in entries if (e.id, e.version) not in self._vectors]
        if missing:
            try:
                made = await self._embedder.embed(
                    [embedding_text(e.title, e.body) for e in missing]
                )
            except Exception as exc:
                log.warning("benchmark_embedding_failed", error=type(exc).__name__)
                made = [None] * len(missing)
            for e, v in zip(missing, made, strict=True):
                self._vectors[(e.id, e.version)] = v
        return {e.id: self._vectors.get((e.id, e.version)) for e in entries}


class InMemoryKnowledgeStore:
    def __init__(self, entries: Sequence[KnowledgeEntry], embedder=None) -> None:
        self._entries = list(entries)
        self._embedded = _Embedded(embedder)

    async def nearest(self, embedding, applies_to, k, min_similarity) -> list[KnowledgeEntry]:
        candidates = [e for e in self._entries if _applies(e, applies_to)]
        vectors = await self._embedded.vectors(candidates)
        scored = [(_cosine(embedding, vectors[e.id]), e) for e in candidates if vectors.get(e.id)]
        scored = [t for t in scored if t[0] >= min_similarity]
        scored.sort(key=lambda t: -t[0])
        return [e for _, e in scored[:k]]

    async def title_matches(self, query, applies_to, k, only_unembedded) -> list[KnowledgeEntry]:
        entries = self._entries
        if only_unembedded:
            vectors = await self._embedded.vectors(entries)
            entries = [e for e in entries if not vectors.get(e.id)]
        return _title_hits(entries, query, applies_to, k)


class WhatIfStore:
    """A knowledge store with open Knowledge Proposals treated as active."""

    def __init__(self, inner, proposals: Sequence[KnowledgeEntry], embedder=None) -> None:
        self._inner = inner
        self._proposals = list(proposals)
        self._replacing = {p.id: p for p in self._proposals}
        self._embedded = _Embedded(embedder)

    def _swap(self, found: Sequence[KnowledgeEntry]) -> list[KnowledgeEntry]:
        return [self._replacing.get(e.id, e) for e in found]

    @staticmethod
    def _merge(first, more) -> list[KnowledgeEntry]:
        out, seen = [], set()
        for e in [*first, *more]:
            if e.id not in seen:
                seen.add(e.id)
                out.append(e)
        return out

    async def nearest(self, embedding, applies_to, k, min_similarity) -> list[KnowledgeEntry]:
        found = self._swap(await self._inner.nearest(embedding, applies_to, k, min_similarity))
        candidates = [p for p in self._proposals if _applies(p, applies_to)]
        vectors = await self._embedded.vectors(candidates)
        extra = [
            p
            for p in candidates
            if vectors.get(p.id) and _cosine(embedding, vectors[p.id]) >= min_similarity
        ]
        return self._merge(extra, found)

    async def title_matches(self, query, applies_to, k, only_unembedded) -> list[KnowledgeEntry]:
        found = self._swap(await self._inner.title_matches(query, applies_to, k, only_unembedded))
        extra = _title_hits(self._proposals, query, applies_to, k)
        return self._merge(extra, found)
