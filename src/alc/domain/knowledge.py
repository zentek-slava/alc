"""Knowledge Entries and Knowledge Proposals (ADR-0002: their content lives only in the
database). Pure: validation, the prompt section and the side-by-side diff. No I/O.
"""

from __future__ import annotations

import difflib
import re
import uuid
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

TITLE_MAX = 120
BODY_MAX = 2000
RATIONALE_MAX = 2000
REASON_MAX = 500
SOURCE_REF_MAX = 64
# How much of a mail becomes the retrieval query (after the same sanitisation as the
# LLM calls: the subject and the start of the plain-text body).
QUERY_BODY_CHARS = 1500
# Pinned embedding width; the column is vector(1536) and the API is asked for exactly it.
EMBEDDING_DIMS = 1536

OPEN_MARK = "<<<KNOWLEDGE"
CLOSE_MARK = "KNOWLEDGE>>>"


class Kind(StrEnum):
    DEFINITION = "definition"
    RULE = "rule"
    EXAMPLE = "example"


class AppliesTo(StrEnum):
    """The agent step an entry informs (or all of them)."""

    CLASSIFICATION = "classification"
    EXTRACTION = "extraction"
    RESOLUTION = "resolution"
    REPLY_INTERPRETATION = "reply_interpretation"
    ALL = "all"


class EntryStatus(StrEnum):
    ACTIVE = "active"
    ARCHIVED = "archived"


class ProposalStatus(StrEnum):
    OPEN = "open"
    APPROVED = "approved"
    REJECTED = "rejected"


class ProposalSource(StrEnum):
    PERSON = "person"
    IMPROVEMENT_SKILL = "improvement_skill"


class Change(StrEnum):
    """Why a knowledge_entry_version row was written."""

    CREATED = "created"
    EDITED = "edited"
    ARCHIVED = "archived"
    RESTORED = "restored"
    APPROVED = "approved"  # created or changed by an approved Knowledge Proposal


KIND_NAMES = {Kind.DEFINITION: "Definition", Kind.RULE: "Rule", Kind.EXAMPLE: "Example"}
APPLIES_TO_NAMES = {
    AppliesTo.CLASSIFICATION: "Classification",
    AppliesTo.EXTRACTION: "Extraction",
    AppliesTo.RESOLUTION: "Customer Resolution",
    AppliesTo.REPLY_INTERPRETATION: "Reply interpretation",
    AppliesTo.ALL: "All steps",
}


@dataclass(frozen=True, slots=True)
class KnowledgeEntry:
    id: uuid.UUID
    title: str
    body: str
    kind: Kind
    applies_to: AppliesTo
    status: EntryStatus
    version: int
    created_by: str
    created_at: datetime
    updated_at: datetime
    searchable: bool = False  # has an embedding for its current version
    uses_30d: int = 0


@dataclass(frozen=True, slots=True)
class EntryVersion:
    entry_id: uuid.UUID
    version: int
    title: str
    body: str
    kind: Kind
    applies_to: AppliesTo
    status: EntryStatus
    change: Change
    changed_by: str
    changed_at: datetime
    proposal_id: uuid.UUID | None = None


@dataclass(frozen=True, slots=True)
class KnowledgeProposal:
    id: uuid.UUID
    entry_id: uuid.UUID | None  # None: a new entry
    title: str
    body: str
    kind: Kind
    applies_to: AppliesTo
    rationale: str
    source: ProposalSource
    source_ref: str | None
    status: ProposalStatus
    created_by: str
    created_at: datetime
    decided_by: str | None = None
    decided_at: datetime | None = None
    decision_reason: str | None = None
    # The entry's version when the proposal was made (None for a new entry).
    base_version: int | None = None


@dataclass(frozen=True, slots=True)
class EntryDraft:
    """Validated entry fields, as typed in the form or sent by the skill API."""

    title: str
    body: str
    kind: Kind
    applies_to: AppliesTo


def _clean_line(value: object) -> str:
    return " ".join(str(value or "").split())


def _clean_text(value: object) -> str:
    text = str(value or "").replace("\r\n", "\n").replace("\r", "\n")
    return "\n".join(line.rstrip() for line in text.split("\n")).strip()


def validate_entry(
    title: object, body: object, kind: object, applies_to: object
) -> tuple[EntryDraft | None, dict[str, str]]:
    """Clean and check the fields. Errors are one sentence each, keyed by field name."""
    t, b = _clean_line(title), _clean_text(body)
    errors: dict[str, str] = {}
    if not t:
        errors["title"] = "Give the entry a short title."
    elif len(t) > TITLE_MAX:
        errors["title"] = f"Keep the title to {TITLE_MAX} characters or fewer."
    if not b:
        errors["body"] = "Write what the agent should know."
    elif len(b) > BODY_MAX:
        errors["body"] = f"Keep the text to {BODY_MAX} characters or fewer."
    if not isinstance(kind, str) or kind not in {k.value for k in Kind}:
        errors["kind"] = "Choose a kind: definition, rule or example."
    if not isinstance(applies_to, str) or applies_to not in {a.value for a in AppliesTo}:
        errors["applies_to"] = "Choose the step this entry applies to."
    if errors:
        return None, errors
    return EntryDraft(t, b, Kind(str(kind)), AppliesTo(str(applies_to))), {}


def clean_reason(value: object, limit: int) -> str:
    return _clean_text(value)[:limit]


def query_text(subject: str, body_text: str) -> str:
    """The retrieval query for one mail: its subject and the start of its body."""
    body = " ".join(body_text[:QUERY_BODY_CHARS].split())
    return f"{' '.join(subject.split())}\n{body}".strip()


def embedding_text(title: str, body: str) -> str:
    return f"{title}\n\n{body}"


_MARKS = re.compile(r"<<<\s*(KNOWLEDGE|MAIL|REQUEST)|(KNOWLEDGE|MAIL|REQUEST)\s*>>>", re.IGNORECASE)


def defang_marks(text: str) -> str:
    """Break every section marker (<<<KNOWLEDGE, MAIL>>>, <<<REQUEST, in any case or
    spacing) inside untrusted text, so a mail or an entry can never open or close a
    section of the prompt (review 16)."""
    return _MARKS.sub(lambda m: m.group(0).replace("<<<", "<< <").replace(">>>", "> >>"), text)


_defang = defang_marks


def render_section(preamble: str, entries: list[KnowledgeEntry] | tuple) -> str:
    """The delimited Knowledge section appended to a system prompt ("" when empty)."""
    if not entries:
        return ""
    blocks = [
        f"[K{i}] {_defang(e.title)} ({e.kind.value})\n{_defang(e.body)}"
        for i, e in enumerate(entries, start=1)
    ]
    listing = "\n\n".join(blocks)
    return f"\n\n## Knowledge\n\n{preamble.strip()}\n\n{OPEN_MARK}\n{listing}\n{CLOSE_MARK}\n"


# --- side-by-side diff -------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class DiffSide:
    """One side of a word diff: (op, text) pairs, op in "same" | "del" | "ins"."""

    parts: tuple[tuple[str, str], ...]


def word_diff(old: str, new: str) -> tuple[DiffSide, DiffSide]:
    """Current and proposed text with removed words marked on the left and added words
    on the right. Whitespace is kept so line breaks survive."""
    a = re.findall(r"\s+|[^\s]+", old)
    b = re.findall(r"\s+|[^\s]+", new)
    left: list[tuple[str, str]] = []
    right: list[tuple[str, str]] = []
    matcher = difflib.SequenceMatcher(a=a, b=b, autojunk=False)
    for op, i1, i2, j1, j2 in matcher.get_opcodes():
        if op == "equal":
            left.append(("same", "".join(a[i1:i2])))
            right.append(("same", "".join(b[j1:j2])))
            continue
        if i2 > i1:
            left.append(("del", "".join(a[i1:i2])))
        if j2 > j1:
            right.append(("ins", "".join(b[j1:j2])))
    return DiffSide(tuple(left)), DiffSide(tuple(right))
