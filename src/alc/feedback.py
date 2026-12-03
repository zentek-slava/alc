"""Turns a pending Feedback Case into its pseudonymised record (runs in the worker).

The web stores what a person reported (stage, expected values, an optional note) with
references to the source mail and Conversation, and queues the case; the web has no
model access. Here the worker reads the originals, builds what the agent did (actual
output), the relevant mail and, for Customer Resolution and order details, a snapshot of
the candidate directory entries the agent saw, and pseudonymises all of it in one
`Pseudonymiser` (alc.domain.pseudonymise): structured knowns, patterns, the model's
span list, and the fail-closed verifier. Every free-text part of the record (subject,
body, the reviewer's note, free-text fields of the draft, the candidates and the
expected values) goes through every layer; the model sees all of it, in overlapping
chunks of at most one call's cap. Only a verified record is stored; otherwise, or when
any part cannot be shown to the model, the case is "blocked" and keeps no text at all.
No raw mail text is ever written into a Feedback Case, and nothing of the content is
logged.
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import random
import secrets
import uuid
from dataclasses import fields
from datetime import datetime, time, timedelta

from alc.adapters.llm import LLMError, LLMUnavailable
from alc.adapters.spans import TooManySpans
from alc.domain.directory import DirectoryEntry
from alc.domain.feedback import STORED_NOTE_MAX, Stage, candidate_key
from alc.domain.orders import BERLIN, DraftState, ReplyKind
from alc.domain.pseudonymise import Pseudonymiser, chunks
from alc.llm_usage import BudgetExceeded
from alc.logging import get_logger

log = get_logger(__name__)

CLAIM_TTL = timedelta(minutes=5)
MAX_ATTEMPTS = 3
PENDING_MAX_AGE = timedelta(hours=24)  # a case still pending then is blocked
# The model pass sees every free text of a case in chunks of the span finder's cap that
# overlap by this much (a span is at most 120 characters, so a name cut at one chunk's
# end is whole in the next). More chunks than this: the case is blocked ("too_long").
CHUNK_OVERLAP = 400
MAX_MODEL_CALLS = 8

# How each directory field is pseudonymised; free-text fields (_FREE_ENTRY_FIELDS) go
# through every layer with the mail; the rest is kept (the AVV code, dates and
# quantities).
_COMPANY_FIELDS = (
    "customer_name",
    "customer_name_2",
    "location_name",
    "commissioned_disposer_name",
    "performing_disposer_name",
)
# The public catalogue code is kept as it is; the verifier must not read its digit
# groups ("17 09 04") as a personal number unless a registered number equals it.
_KEPT_FIELDS = ("avv_code",)
# Directory fields that are free text (they may name a person or a site). The AVV
# description is catalogue text, but it is stored as the directory gave it, so it goes
# through every layer too (its codes are protected like any AVV code).
_FREE_ENTRY_FIELDS = (
    "container",
    "waste_type",
    "order_type",
    "rhythm",
    "last_order_action",
    "avv_description",
)
_FREE_DRAFT_FIELDS = ("action", "container", "waste_type", "location_address")
_NUMBER_FIELDS = (
    "service_point",
    "customer_number",
    "location_id",
    "location_number",
    "container_number",
    "commissioned_disposer_number",
    "performing_disposer_number",
)
_INTENT_BY_STATE = {
    DraftState.CONFIRMED: "confirm",
    DraftState.DECLINED: "decline",
    DraftState.COLLECTING_DETAILS: "change",
    DraftState.RESOLVING_CUSTOMER: "change",
    DraftState.AWAITING_CONFIRMATION: "unclear",
    DraftState.HANDED_TO_HUMAN: "unclear",
    DraftState.STALLED: "unclear",
}


def replay_time(received_at: datetime) -> str:
    """What a case keeps of the mail's received time: its day in Europe/Berlin, at noon.
    The Benchmark replay needs the date and weekday (relative dates, the plausible-date
    window, all by Berlin day); the exact minute would only help to find the mail."""
    day = received_at.astimezone(BERLIN).date()
    return datetime.combine(day, time(12), tzinfo=BERLIN).isoformat()


def _free_text(record_input: dict, actual: dict, expected: dict, notes: dict) -> list:
    """(holder, key) of every free-text string of a case record: the mail, the note,
    the draft's and the candidates' free-text fields, and the free text in what the
    agent did and what a person expected."""
    refs: list[tuple[dict, str]] = [
        (record_input["mail"], "subject"),
        (record_input["mail"], "body"),
    ]
    refs.append((notes, "note"))
    for entry in record_input.get("candidates", []):
        refs += [(entry, name) for name in _FREE_ENTRY_FIELDS if isinstance(entry.get(name), str)]
    draft = record_input.get("draft") or {}
    refs += [(draft, name) for name in _FREE_DRAFT_FIELDS if isinstance(draft.get(name), str)]
    for outcome in (actual, expected):
        fields_ = outcome.get("fields")
        if isinstance(fields_, dict):
            refs += [(fields_, k) for k, v in fields_.items() if isinstance(v, str)]
        if isinstance(outcome.get("reason"), str):
            refs.append((outcome, "reason"))
    return refs


def _strings(value) -> list[str]:
    """Every string inside a JSON-like value (what the verifier checks)."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for k, v in value.items() for s in (*_strings(k), *_strings(v))]
    if isinstance(value, list | tuple):
        return [s for v in value for s in _strings(v)]
    return []


class CaseBuilder:
    def __init__(
        self,
        *,
        feedback,  # alc.db.feedback.SqlFeedbackStore
        mails,  # MailStore
        conversations,  # SqlConversationStore
        directory,  # LocationDirectory (read-only use)
        knowledge,  # SqlKnowledgeStore (knowledge_use), or None
        spans,  # alc.adapters.spans.OpenAISpanFinder
        prompt_version: str,
        rng_factory=lambda: random.Random(secrets.randbits(64)),  # noqa: S311
        status=None,  # StatusStore: a refused model call shows OpenAI degraded
    ) -> None:
        self._feedback = feedback
        self._mails = mails
        self._conversations = conversations
        self._directory = directory
        self._knowledge = knowledge
        self._spans = spans
        self._prompt_version = prompt_version
        self._rng_factory = rng_factory
        self._status = status

    async def process(self, case_id: uuid.UUID) -> str:
        """done | blocked | retry | paused (the daily language-model budget is used up:
        the case stays pending, the attempt is not counted, and the worker's sweep tries
        again) | skipped (claimed elsewhere or already processed)."""
        claim = await self._feedback.claim_pending(case_id, CLAIM_TTL)
        if claim is None:
            return "skipped"
        if claim["attempts"] > MAX_ATTEMPTS:  # earlier attempts ended without a word
            return await self._block(case_id, "failed")
        try:
            return await self._process(claim)
        except asyncio.CancelledError:
            # Shutting down: free the claim at once and give the attempt back.
            with contextlib.suppress(Exception):
                await asyncio.shield(self._feedback.release_pending(case_id, refund=True))
            raise
        except BudgetExceeded:
            await self._feedback.release_pending(case_id, refund=True)
            log.info("feedback_case_paused", feedback_case_id=str(case_id), reason="budget")
            return "paused"
        except LLMError as exc:
            if isinstance(exc, LLMUnavailable):
                from alc.benchmark.runner import report_model_failure

                await report_model_failure(self._status, "Feedback Case pseudonymisation", exc)
            if claim["attempts"] >= MAX_ATTEMPTS:
                await self._feedback.block_case(case_id, "model_unavailable")
                return "blocked"
            await self._feedback.release_pending(case_id)
            log.warning("feedback_case_retry", feedback_case_id=str(case_id), error=str(exc))
            return "retry"
        except Exception as exc:
            log.error(
                "feedback_case_failed", feedback_case_id=str(case_id), error=type(exc).__name__
            )
            if claim["attempts"] >= MAX_ATTEMPTS:
                await self._feedback.block_case(case_id, "failed")
                return "blocked"
            await self._feedback.release_pending(case_id)
            return "retry"

    async def _block(self, case_id: uuid.UUID, reason: str) -> str:
        await self._feedback.block_case(case_id, reason)
        log.warning("feedback_case_blocked", feedback_case_id=str(case_id), reason=reason)
        return "blocked"

    async def _process(self, claim: dict) -> str:
        case_id: uuid.UUID = claim["id"]
        if not self._spans.configured:
            return await self._block(case_id, "model_not_configured")
        mail = await self._mails.get(claim["inbound_mail_id"]) if claim["inbound_mail_id"] else None
        if mail is None:
            return await self._block(case_id, "source_purged")
        if mail.load_test:  # synthetic burst mail: never a Feedback Case, never to the model
            return await self._block(case_id, "load_test")
        stage: Stage = claim["stage"]
        view = None
        if claim["conversation_id"] is not None:
            view = await self._conversations.view(claim["conversation_id"])
            if view is None:
                return await self._block(case_id, "source_purged")

        p = Pseudonymiser(self._rng_factory())
        senders = [mail] + (list(view.mails) if view else [])
        for m in senders:
            p.person(m.sender_name)
            if m.sender_address:
                p.email(m.sender_address)

        # The candidates the agent saw, as directory entries (stored for resolution and
        # details). The draft's own directory entry is registered for every stage with a
        # Conversation: its values may stand in the mail and in the stored draft.
        entries: list[DirectoryEntry] = []
        if view is not None:
            d = view.draft
            draft_key = (d.customer_number or "", d.location_id or "")
            keys = []
            if stage in (Stage.RESOLUTION, Stage.DETAILS):
                keys = [
                    (cn, lid)
                    for cn, lid, _ in await self._feedback.candidates_seen(d.conversation_id)
                ]
            if (d.customer_number or d.location_id) and draft_key not in keys:
                keys.append(draft_key)
            for cn, lid in keys:
                found = await self._directory.location_entries(cn or None, lid or None)
                for e in found:
                    self._register_entry(p, e)
                if stage in (Stage.RESOLUTION, Stage.DETAILS):
                    entries.extend(found)
            p.company(d.customer_name)
            p.company(d.location_name)
            for value in (d.customer_number, d.location_id, d.service_point):
                p.number(value)
            p.address(d.location_address)

        actual = self._actual(stage, mail, view)
        expected = copy.deepcopy(claim["expected"])
        # A Sender reply (not the Conversation's first mail) is replayed as one, so the
        # Benchmark strips its quoted part like the live agent does.
        first = min(view.mails, key=lambda m: m.received_at) if view and view.mails else None
        record_input: dict = {
            "mail": {
                "subject": mail.subject or "",
                "body": mail.body_text or "",
                "received_at": replay_time(mail.received_at),
                "is_reply": first is not None and first.id != mail.id,
            }
        }
        if entries:
            record_input["candidates"] = [self._entry(p, e) for e in entries]
        if view is not None and stage in (
            Stage.DETAILS,
            Stage.RESOLUTION,
            Stage.REPLY_INTERPRETATION,
        ):
            record_input["draft"] = self._draft(p, view.draft)
        actual = self._pseudonymise_outcome(p, actual)
        expected = self._pseudonymise_outcome(p, expected)
        notes = {"note": claim["note"] or None}

        # Every free text of the record, whoever wrote it (Sender, model, reviewer),
        # goes through all layers together, the model pass included.
        refs = _free_text(record_input, actual, expected, notes)
        texts = [holder[key] for holder, key in refs]
        seen = "\n".join(t for t in p.run(texts) if t)
        parts = chunks(seen, self._spans.max_chars, CHUNK_OVERLAP)
        if len(parts) > MAX_MODEL_CALLS:
            return await self._block(case_id, "too_long")
        spans: list[tuple[str, str]] = []
        calls = 0
        while parts:
            part = parts.pop(0)
            calls += 1
            try:
                spans += await self._spans.find(part)
            except TooManySpans:
                # More spans than one answer may hold: none is dropped; the part is
                # shown again in two overlapping halves, within a budget of calls.
                size = len(part) // 2 + CHUNK_OVERLAP
                if size >= len(part) or calls + 2 > 2 * MAX_MODEL_CALLS:
                    return await self._block(case_id, "too_long")
                parts[:0] = chunks(part, size, CHUNK_OVERLAP)
        p.add_spans(spans, seen)
        for (holder, key), value in zip(refs, p.run(texts), strict=True):
            holder[key] = value
        note = notes["note"][:STORED_NOTE_MAX] if notes["note"] else notes["note"]

        verdict = p.verify(_strings(record_input) + _strings(actual) + _strings(expected) + [note])
        if not verdict.ok:
            log.warning(
                "feedback_case_not_pseudonymised",
                feedback_case_id=str(case_id),
                leaks=list(verdict.leaks),
                attempt=claim["attempts"],
            )
            if claim["attempts"] < MAX_ATTEMPTS:
                # Placeholders and the model's spans differ per attempt; nothing is stored.
                await self._feedback.release_pending(case_id)
                return "retry"
            return await self._block(case_id, "verifier:" + ",".join(verdict.leaks)[:50])

        used = []
        if self._knowledge is not None:
            used = [
                {"entry_id": str(u["entry_id"]), "version": u["entry_version"], "step": u["step"]}
                for u in await self._knowledge.uses_for_mail(mail.id)
            ]
        await self._feedback.complete_case(
            case_id,
            pseudonymised_input=record_input,
            actual=actual,
            expected=expected,
            note=note,
            knowledge_used=used,
            prompt_version=self._prompt_version,
            replaced_count=p.replaced,
        )
        log.info(
            "feedback_case_pseudonymised",
            feedback_case_id=str(case_id),
            replaced=p.replaced,
            model_spans=len(spans),
            model_calls=calls,
        )
        return "done"

    # --- what the agent did -----------------------------------------------------------

    @staticmethod
    def _actual(stage: Stage, mail, view) -> dict:
        if stage is Stage.CLASSIFICATION or view is None:
            return {
                "category": mail.category.value if mail.category else None,
                "confidence": mail.category_confidence,
            }
        d = view.draft
        if stage is Stage.RESOLUTION:
            resolved = bool(d.customer_number or d.location_id)
            return {
                "candidate": candidate_key(d.customer_number, d.location_id) if resolved else None
            }
        if stage in (Stage.DETAILS, Stage.EXTRACTION):
            asked = any(
                r.kind in (ReplyKind.DETAILS, ReplyKind.CLARIFICATION) for r in view.replies
            )
            return {
                "fields": {
                    "action": d.action,
                    "container": d.container,
                    "waste_type": d.waste_type,
                    "quantity": d.quantity,
                    "requested_date": d.requested_date.isoformat() if d.requested_date else None,
                },
                "asks": asked,
            }
        if stage is Stage.REPLY_INTERPRETATION:
            return {
                "intent": _INTENT_BY_STATE.get(d.state, "unclear"),
                "derived_from": "draft_state",
            }
        return {"draft_state": d.state.value}

    # --- pseudonymising structured values ------------------------------------------------

    @staticmethod
    def _register_entry(p: Pseudonymiser, e: DirectoryEntry) -> None:
        for name in _COMPANY_FIELDS:
            p.company(getattr(e, name))
        for name in _NUMBER_FIELDS:
            p.number(getattr(e, name))
        p.street(e.location_street)
        p.postcode(e.location_postcode)
        p.city(e.location_city)
        for name in _KEPT_FIELDS:
            p.keep(getattr(e, name))
        if e.last_order_number:
            p.order_number(e.last_order_number)

    @staticmethod
    def _entry(p: Pseudonymiser, e: DirectoryEntry) -> dict:
        out = {}
        for f in fields(DirectoryEntry):
            value = getattr(e, f.name)
            if f.name in _COMPANY_FIELDS:
                value = p.company(value)
            elif f.name in _NUMBER_FIELDS:
                value = p.number(value)
            elif f.name == "location_street":
                value = p.street(value)
            elif f.name == "location_postcode":
                value = p.postcode(value)
            elif f.name == "location_city":
                value = p.city(value)
            elif f.name in _KEPT_FIELDS:
                value = p.keep(value)
            elif f.name == "last_order_number":
                value = p.order_number(value) if value else None
            elif f.name == "last_seen_at":
                value = None
            elif f.name == "last_order_date":
                value = value.isoformat() if value else None
            out[f.name] = value
        return out

    @staticmethod
    def _draft(p: Pseudonymiser, d) -> dict:
        return {
            "state": d.state.value,
            "customer_number": p.number(d.customer_number),
            "customer_name": p.company(d.customer_name),
            "location_id": p.number(d.location_id),
            "location_name": p.company(d.location_name),
            "location_address": d.location_address,
            "service_point": p.number(d.service_point),
            "action": d.action,
            "container": d.container,
            "waste_type": d.waste_type,
            "quantity": d.quantity,
            "requested_date": d.requested_date.isoformat() if d.requested_date else None,
            "confirmation_rounds": d.confirmation_rounds,
        }

    @staticmethod
    def _key(p: Pseudonymiser, key: str | None) -> str | None:
        if not key:
            return key
        cn, _, lid = key.partition("/")
        return candidate_key(p.number(cn) if cn else cn, p.number(lid) if lid else lid)

    def _pseudonymise_outcome(self, p: Pseudonymiser, value: dict) -> dict:
        """The structured part (candidate keys); free text goes through `_free_text`."""
        out = dict(value)
        if "candidate" in out:
            out["candidate"] = self._key(p, out["candidate"])
        if isinstance(out.get("fields"), dict):
            out["fields"] = dict(out["fields"])
        return out
