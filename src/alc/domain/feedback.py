"""Feedback Cases and the Benchmark: what a person can say was wrong, which stage of the
agent that concerns, the expected values per stage, and the structured scoring of one
replayed case. Pure: no I/O.

The content of Feedback Cases lives only in the database, pseudonymised (ADR-0002,
checklist A4); nothing here holds or logs any of it.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum

from alc.domain import Category
from alc.domain.orders import ACTIONS

NOTE_MAX = 500  # what a person may type
# What a case may store of the note once pseudonymised: placeholders can be longer than
# what they replace (an address becomes kontaktN@beispielN.invalid), so a typed note
# of NOTE_MAX characters may grow; this bounds it (migration 0014).
STORED_NOTE_MAX = 4000
FIELD_MAX = 120


class Stage(StrEnum):
    CLASSIFICATION = "classification"
    EXTRACTION = "extraction"
    RESOLUTION = "resolution"
    DETAILS = "details"
    REPLY_INTERPRETATION = "reply_interpretation"
    OTHER = "other"


class CaseStatus(StrEnum):
    OPEN = "open"
    ADDRESSED = "addressed"
    DISMISSED = "dismissed"


class Pseudonymisation(StrEnum):
    PENDING = "pending"  # the worker has not pseudonymised it yet
    DONE = "done"
    BLOCKED = "blocked"  # could not be pseudonymised safely: no text was stored


class WhatWrong(StrEnum):
    CATEGORY = "category"
    CUSTOMER_LOCATION = "customer_location"
    ORDER_DETAILS = "order_details"
    ASKING = "asking"
    REPLY_UNDERSTANDING = "reply_understanding"
    OTHER = "other"


WHAT_WRONG_NAMES = {
    WhatWrong.CATEGORY: "Wrong Category",
    WhatWrong.CUSTOMER_LOCATION: "Wrong Customer or Location",
    WhatWrong.ORDER_DETAILS: "Wrong order details (action, container, waste type, quantity, date)",
    WhatWrong.ASKING: "Should not have asked, or should have asked",
    WhatWrong.REPLY_UNDERSTANDING: "Misunderstood the Sender's reply (confirm, decline, change)",
    WhatWrong.OTHER: "Something else",
}
STAGE_NAMES = {
    Stage.CLASSIFICATION: "Classification",
    Stage.EXTRACTION: "Extraction",
    Stage.RESOLUTION: "Customer Resolution",
    Stage.DETAILS: "Order details",
    Stage.REPLY_INTERPRETATION: "Reply interpretation",
    Stage.OTHER: "Other",
}
STATUS_NAMES = {
    CaseStatus.OPEN: "Open",
    CaseStatus.ADDRESSED: "Addressed",
    CaseStatus.DISMISSED: "Dismissed",
}
# Why a case was dismissed: a fixed code, never free text (the case outlives the purge
# and the reason is not pseudonymised). "other" only marks reasons written before the
# list existed, whose text was removed (migration 0015); it cannot be chosen.
DISMISS_REASONS = {
    "duplicate": "Duplicate of another case",
    "not_a_mistake": "The agent was right",
    "cannot_be_fixed": "Cannot be fixed",
    "out_of_scope": "Outside what the agent handles",
    "test_mail": "Test mail",
}
LEGACY_DISMISS_REASON = "other"
DISMISS_REASON_NAMES = {**DISMISS_REASONS, LEGACY_DISMISS_REASON: "Other (earlier text removed)"}
STATUS_TONES = {
    CaseStatus.OPEN: "amber",
    CaseStatus.ADDRESSED: "green",
    CaseStatus.DISMISSED: "neutral",
}
INTENTS = ("confirm", "decline", "change", "unclear")
INTENT_NAMES = {
    "confirm": "Confirm the order",
    "decline": "Decline the order",
    "change": "Change the order",
    "unclear": "Unclear (ask again or hand over)",
}
DETAIL_FIELDS = ("action", "container", "waste_type", "quantity", "requested_date")
DETAIL_NAMES = {
    "action": "Action",
    "container": "Container",
    "waste_type": "Waste type",
    "quantity": "Quantity",
    "requested_date": "Requested date",
}
# Resolution outcomes besides a listed candidate.
NONE_OF_THESE = "none"
SHOULD_BE_UNCLEAR = "unclear"
# Model calls one replay makes at most, per stage (for the "Run Benchmark" estimate).
CALLS_PER_STAGE = {
    Stage.CLASSIFICATION: 1,
    Stage.EXTRACTION: 1,
    Stage.RESOLUTION: 2,  # extraction, and the tie-break when it is needed
    Stage.DETAILS: 1,
    Stage.REPLY_INTERPRETATION: 1,
    Stage.OTHER: 0,
}
SCORED_STAGES = tuple(s for s in Stage if s is not Stage.OTHER)


def options_for(in_conversation: bool) -> list[WhatWrong]:
    """What a person can report: a mail outside a Conversation was only classified."""
    if not in_conversation:
        return [WhatWrong.CATEGORY, WhatWrong.OTHER]
    return list(WhatWrong)


def stage_for(what: WhatWrong, location_resolved: bool) -> Stage:
    if what is WhatWrong.CATEGORY:
        return Stage.CLASSIFICATION
    if what is WhatWrong.CUSTOMER_LOCATION:
        return Stage.RESOLUTION
    if what in (WhatWrong.ORDER_DETAILS, WhatWrong.ASKING):
        return Stage.DETAILS if location_resolved else Stage.EXTRACTION
    if what is WhatWrong.REPLY_UNDERSTANDING:
        return Stage.REPLY_INTERPRETATION
    return Stage.OTHER


def candidate_key(customer_number: str | None, location_id: str | None) -> str:
    return f"{customer_number or ''}/{location_id or ''}"


# --- dates and values ----------------------------------------------------------------

_DMY = re.compile(r"^\s*(\d{1,2})\.(\d{1,2})\.(\d{4}|\d{2})\s*$")


def normalise_date(value: object) -> str | None:
    """ISO date from an ISO or German (dd.mm.yyyy / dd.mm.yy) date; None if not a date."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    text = str(value).strip()
    m = _DMY.match(text)
    try:
        if m:
            year = int(m[3]) + (2000 if len(m[3]) == 2 else 0)
            return date(year, int(m[2]), int(m[1])).isoformat()
        return date.fromisoformat(text[:10]).isoformat()
    except ValueError:
        return None


def _norm_text(value: object) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).casefold().replace("m3", "m³").replace("cbm", "m³").split())
    return text.replace(" m³", "m³") or None


def normalise_field(name: str, value: object) -> object:
    if value is None or value == "":
        return None
    if name == "requested_date":
        return normalise_date(value)
    if name == "quantity":
        try:
            return int(value)
        except (TypeError, ValueError):
            return None
    if name == "action":
        return str(value)
    return _norm_text(value)


# --- expected values from the form ---------------------------------------------------


def _clean(value: object, limit: int = FIELD_MAX) -> str:
    return " ".join(str(value or "").split())[:limit]


def expected_from_form(
    what: WhatWrong, form: Mapping[str, object], candidate_keys: Iterable[str] = ()
) -> tuple[dict | None, dict[str, str]]:
    """The structured expected values for one report, or the errors (one sentence each)."""
    errors: dict[str, str] = {}
    if what is WhatWrong.CATEGORY:
        category = _clean(form.get("expected_category"))
        if category not in {c.value for c in Category}:
            return None, {"expected_category": "Choose the Category the mail should have had."}
        return {"category": category}, {}
    if what is WhatWrong.CUSTOMER_LOCATION:
        chosen = _clean(form.get("expected_candidate"), 200)
        if chosen in (NONE_OF_THESE, SHOULD_BE_UNCLEAR):
            return {"candidate": None, "outcome": chosen}, {}
        if chosen and chosen in set(candidate_keys):
            return {"candidate": chosen, "outcome": "candidate"}, {}
        return None, {
            "expected_candidate": "Choose the right Customer and Location, or say none fits."
        }
    if what in (WhatWrong.ORDER_DETAILS, WhatWrong.ASKING):
        fields: dict[str, object] = {}
        action = _clean(form.get("expected_action"))
        if action:
            if action not in ACTIONS:
                errors["expected_action"] = "Choose one of the listed actions."
            fields["action"] = action
        for name in ("container", "waste_type"):
            value = _clean(form.get(f"expected_{name}"))
            if value:
                fields[name] = value
        quantity = _clean(form.get("expected_quantity"))
        if quantity:
            if not quantity.isdigit() or not 0 < int(quantity) < 100:
                errors["expected_quantity"] = "Give the quantity as a whole number from 1 to 99."
            else:
                fields["quantity"] = int(quantity)
        when = _clean(form.get("expected_requested_date"))
        if when:
            iso = normalise_date(when)
            if iso is None:
                errors["expected_requested_date"] = "Give the date as DD.MM.YYYY."
            else:
                fields["requested_date"] = iso
        asks = _clean(form.get("expected_asks"))
        expected: dict = {"fields": fields, "asks": None}
        if asks in ("yes", "no"):
            expected["asks"] = asks == "yes"
        if what is WhatWrong.ASKING and expected["asks"] is None:
            errors["expected_asks"] = "Say whether the agent should have asked the Sender."
        if what is WhatWrong.ORDER_DETAILS and not fields:
            errors["expected_action"] = "Fill in at least one detail as it should have been."
        return (None, errors) if errors else (expected, {})
    if what is WhatWrong.REPLY_UNDERSTANDING:
        intent = _clean(form.get("expected_intent"))
        if intent not in INTENTS:
            return None, {"expected_intent": "Choose how the reply should have been understood."}
        return {"intent": intent}, {}
    return {}, {}


def clean_note(value: object) -> tuple[str, str | None]:
    text = str(value or "").replace("\r\n", "\n").strip()
    if len(text) > NOTE_MAX:
        return text, f"Keep the note to {NOTE_MAX} characters or fewer."
    return text, None


# --- scoring ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Score:
    passed: bool
    detail: dict = field(default_factory=dict)  # field -> {"expected", "observed", "ok"}


def _check(detail: dict, name: str, expected: object, observed: object) -> bool:
    ok = expected == observed
    detail[name] = {"expected": expected, "observed": observed, "ok": ok}
    return ok


def score(stage: Stage | str, expected: Mapping, observed: Mapping) -> Score:
    """Exact, structured comparison of one replay with the expected values."""
    stage = Stage(stage)
    detail: dict = {}
    if stage is Stage.CLASSIFICATION:
        ok = _check(detail, "category", expected.get("category"), observed.get("category"))
        return Score(ok, detail)
    if stage is Stage.RESOLUTION:
        if expected.get("outcome") == "candidate":
            ok = _check(detail, "candidate", expected.get("candidate"), observed.get("candidate"))
        else:  # none of these / should have been unclear: the agent must not choose
            ok = _check(detail, "candidate", None, observed.get("candidate"))
        return Score(ok, detail)
    if stage in (Stage.DETAILS, Stage.EXTRACTION):
        ok = True
        want = expected.get("fields") or {}
        have = observed.get("fields") or {}
        for name in DETAIL_FIELDS:
            if name in want:
                ok &= _check(
                    detail,
                    name,
                    normalise_field(name, want[name]),
                    normalise_field(name, have.get(name)),
                )
        if expected.get("asks") is not None:
            ok &= _check(detail, "asks", bool(expected["asks"]), bool(observed.get("asks")))
        return Score(ok, detail)
    if stage is Stage.REPLY_INTERPRETATION:
        ok = _check(detail, "intent", expected.get("intent"), observed.get("intent"))
        return Score(ok, detail)
    return Score(False, {"stage": {"expected": None, "observed": None, "ok": False}})


# --- runs --------------------------------------------------------------------------------


class RunLost(Exception):
    """This worker's claim of a Benchmark run is no longer current (taken over, handed
    back or ended): it must stop writing to the run."""


@dataclass(frozen=True)
class CaseResult:
    case_id: uuid.UUID
    stage: Stage
    passed: bool | None  # None: the replay failed (provider error), not scored
    detail: dict = field(default_factory=dict)


def summarise(results: Iterable[CaseResult]) -> dict:
    """Totals of one run: passed / scored overall and per stage, plus errors."""
    out = {"passed": 0, "scored": 0, "errors": 0, "per_stage": {}}
    for r in results:
        stage = out["per_stage"].setdefault(r.stage.value, {"passed": 0, "scored": 0})
        if r.passed is None:
            out["errors"] += 1
            continue
        out["scored"] += 1
        stage["scored"] += 1
        if r.passed:
            out["passed"] += 1
            stage["passed"] += 1
    out["score"] = round(out["passed"] / out["scored"], 4) if out["scored"] else None
    return out


def regressions(
    previous: Mapping[uuid.UUID, bool | None], current: Mapping[uuid.UUID, bool | None]
) -> list[uuid.UUID]:
    """Cases that passed in the previous run and fail now (errors are not regressions)."""
    return sorted(
        (cid for cid, passed in current.items() if passed is False and previous.get(cid) is True),
        key=str,
    )


def expected_calls(stages: Iterable[Stage | str]) -> int:
    return sum(CALLS_PER_STAGE[Stage(s)] for s in stages)


def percent(value: float | None) -> str:
    return "-" if value is None else f"{round(value * 100)} %"


# --- records -------------------------------------------------------------------------------


@dataclass(frozen=True)
class FeedbackCase:
    id: uuid.UUID
    created_by: str
    created_at: datetime
    stage: Stage
    what_wrong: WhatWrong
    status: CaseStatus
    pseudonymisation: Pseudonymisation
    inbound_mail_id: uuid.UUID | None = None
    conversation_id: uuid.UUID | None = None
    status_reason: str | None = None
    status_changed_by: str | None = None
    status_changed_at: datetime | None = None
    blocked_reason: str | None = None
    replaced_count: int | None = None
    input: dict | None = None  # pseudonymised: mail, candidates, draft
    actual: dict | None = None
    expected: dict | None = None
    note: str | None = None
    knowledge_used: list = field(default_factory=list)
    prompt_version: str | None = None
    addressed_by_run: uuid.UUID | None = None

    @property
    def short_id(self) -> str:
        return str(self.id)[:8]

    @property
    def benchmarkable(self) -> bool:
        return (
            self.pseudonymisation is Pseudonymisation.DONE
            and self.status in (CaseStatus.OPEN, CaseStatus.ADDRESSED)
            and self.stage is not Stage.OTHER
        )


@dataclass(frozen=True)
class BenchmarkRun:
    id: uuid.UUID
    created_at: datetime
    requested_by: str
    trigger: str  # ui | skill | cli
    mode: str  # in_cluster | external
    state: str  # queued | running | finished | stopped (daily budget) | failed
    started_at: datetime | None = None
    finished_at: datetime | None = None
    prompt_version: str | None = None
    proposal_ids: list = field(default_factory=list)
    knowledge_snapshot: dict = field(default_factory=dict)
    totals: dict = field(default_factory=dict)
    progress_done: int = 0
    progress_total: int = 0
    cost_usd: Decimal | None = None  # estimated, from llm_usage (in-cluster runs)
    error: str | None = None
    claim: uuid.UUID | None = None  # the current claim of a running run (who may write)

    @property
    def what_if(self) -> bool:
        """Measured with something not (yet) in effect: open proposals or working-copy
        prompts. Such a run can never mark a case addressed."""
        return bool(self.proposal_ids) or self.mode == "external"

    @property
    def short_id(self) -> str:
        return str(self.id)[:8]
