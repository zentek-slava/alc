"""In-memory read stores for the demo build: Knowledge, Feedback, burst mail, nav counts.

They implement only what the web pages read. Every text is invented for the demo.
"""

from __future__ import annotations

import uuid
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal

from alc.auth import hash_password
from alc.db.repositories import StoredUser
from alc.domain.feedback import (
    BenchmarkRun,
    CaseStatus,
    FeedbackCase,
    Pseudonymisation,
    Stage,
    WhatWrong,
)
from alc.domain.knowledge import (
    AppliesTo,
    Change,
    EntryStatus,
    EntryVersion,
    Kind,
    KnowledgeEntry,
    KnowledgeProposal,
    ProposalSource,
    ProposalStatus,
)
from alc.domain.orders import FINAL_STATES, DraftState
from tests.fakes import FakeDirectory

DEMO_USER = "demo"
# The build signs in with this throwaway password; no server ever checks it.
DEMO_PASSWORD = "demo-build-only-not-a-secret"  # noqa: S105


class DemoUsers:
    def __init__(self) -> None:
        self.users = {DEMO_USER: StoredUser(DEMO_USER, hash_password(DEMO_PASSWORD))}

    async def get(self, username):
        return self.users.get(username)

    async def set_password_hash(self, username, password_hash):
        self.users[username] = StoredUser(username, password_hash)


class DemoDirectory(FakeDirectory):
    """The Location Directory fake, with the lookup "Mark as incorrect" uses."""

    async def candidate_for(self, customer_number, location_id):
        from alc.domain.directory import group_by_location

        groups = group_by_location(await self.location_entries(customer_number, location_id))
        return groups[0] if groups else None


class DemoBurst:
    async def insert(self, mails, actor):
        return []

    async def remove(self, actor):
        return 0

    async def count(self):
        return 0


# --- Knowledge -----------------------------------------------------------------------------

ENTRIES = [
    (
        "KX-Tausch",
        Kind.DEFINITION,
        AppliesTo.EXTRACTION,
        "„KX-Tausch“ bedeutet: den vollen Container gegen einen leeren gleicher Größe tauschen.",
    ),
    (
        "Mulde = Absetzmulde",
        Kind.DEFINITION,
        AppliesTo.EXTRACTION,
        "Schreibt ein Sender nur „Mulde“, ist eine Absetzmulde gemeint.",
    ),
    (
        "Grünschnitt ist kein Holz",
        Kind.RULE,
        AppliesTo.EXTRACTION,
        "Grünschnitt (Äste, Laub, Rasen) wird nie als Abfallart Holz erfasst.",
    ),
    (
        "Newsletter sind nicht relevant",
        Kind.RULE,
        AppliesTo.CLASSIFICATION,
        "Einladungen, Newsletter und Werbung sind Not Relevant, auch wenn sie Container erwähnen.",
    ),
    (
        "Storno per Mail",
        Kind.EXAMPLE,
        AppliesTo.CLASSIFICATION,
        "„Den Tausch für Freitag brauchen wir nicht mehr“ ist eine Order Change/Cancellation.",
    ),
    (
        "Baustellen-Namen",
        Kind.RULE,
        AppliesTo.RESOLUTION,
        "Nennt ein Sender eine Baustelle beim Namen, zählt der Standortname mehr als die Stadt.",
    ),
    (
        "„Passt“ heißt bestätigt",
        Kind.EXAMPLE,
        AppliesTo.REPLY_INTERPRETATION,
        "Eine Antwort wie „Passt, danke“ auf eine Zusammenfassung bestätigt den Auftrag.",
    ),
]


class DemoKnowledge:
    def __init__(self, entries, versions, proposals) -> None:
        self.entries: dict[uuid.UUID, KnowledgeEntry] = {e.id: e for e in entries}
        self._versions = versions
        self.proposals: dict[uuid.UUID, KnowledgeProposal] = {p.id: p for p in proposals}

    @classmethod
    def seeded(cls, now: datetime) -> DemoKnowledge:
        entries, versions = [], []
        for i, (title, kind, applies, body) in enumerate(ENTRIES):
            created = now - timedelta(days=20 - i * 2, hours=i)
            edited = i % 3 == 0
            entry = KnowledgeEntry(
                id=uuid.uuid4(),
                title=title,
                body=body,
                kind=kind,
                applies_to=applies,
                status=EntryStatus.ACTIVE,
                version=2 if edited else 1,
                created_by=DEMO_USER,
                created_at=created,
                updated_at=created + timedelta(days=3) if edited else created,
                searchable=True,
                uses_30d=(7 * i + 3) % 19,
            )
            entries.append(entry)
            versions.append(
                EntryVersion(
                    entry.id,
                    1,
                    title,
                    body,
                    kind,
                    applies,
                    EntryStatus.ACTIVE,
                    Change.CREATED,
                    DEMO_USER,
                    created,
                )
            )
            if edited:
                versions.append(
                    EntryVersion(
                        entry.id,
                        2,
                        title,
                        body,
                        kind,
                        applies,
                        EntryStatus.ACTIVE,
                        Change.EDITED,
                        DEMO_USER,
                        entry.updated_at,
                    )
                )
        archived = KnowledgeEntry(
            id=uuid.uuid4(),
            title="Sammeltermine Dezember",
            body="Veraltet: Sammeltermine 2025.",
            kind=Kind.RULE,
            applies_to=AppliesTo.ALL,
            status=EntryStatus.ARCHIVED,
            version=2,
            created_by=DEMO_USER,
            created_at=now - timedelta(days=60),
            updated_at=now - timedelta(days=10),
            searchable=False,
        )
        entries.append(archived)
        target = entries[1]
        proposals = [
            KnowledgeProposal(
                id=uuid.uuid4(),
                entry_id=None,
                title="10er = Container 10 m³",
                body="„10er“ oder „Zehner“ meint einen Container mit 10 m³.",
                kind=Kind.DEFINITION,
                applies_to=AppliesTo.EXTRACTION,
                rationale="Two Feedback Cases read „10er“ as a quantity of ten.",
                source=ProposalSource.IMPROVEMENT_SKILL,
                source_ref="benchmark",
                status=ProposalStatus.OPEN,
                created_by="improvement-skill",
                created_at=now - timedelta(hours=20),
            ),
            KnowledgeProposal(
                id=uuid.uuid4(),
                entry_id=target.id,
                title=target.title,
                body=target.body + " Eine „Mulde“ ohne Größe ist 7 m³.",
                kind=target.kind,
                applies_to=target.applies_to,
                rationale="Senders rarely give the size of a Mulde.",
                source=ProposalSource.PERSON,
                source_ref=None,
                status=ProposalStatus.OPEN,
                created_by=DEMO_USER,
                created_at=now - timedelta(hours=6),
                base_version=target.version,
            ),
            KnowledgeProposal(
                id=uuid.uuid4(),
                entry_id=None,
                title="Ab Montag = nächster Montag",
                body="„Ab Montag“ meint den nächsten Montag.",
                kind=Kind.RULE,
                applies_to=AppliesTo.EXTRACTION,
                rationale="Seen in one Feedback Case.",
                source=ProposalSource.PERSON,
                source_ref=None,
                status=ProposalStatus.REJECTED,
                created_by=DEMO_USER,
                created_at=now - timedelta(days=4),
                decided_by=DEMO_USER,
                decided_at=now - timedelta(days=3),
                decision_reason="Too broad; the date is asked for instead.",
            ),
        ]
        return cls(entries, versions, proposals)

    async def get_entry(self, entry_id):
        return self.entries.get(entry_id)

    async def list_entries(self, search="", status=None, limit=200):
        needle = " ".join(search.split()).lower()
        out = [
            e
            for e in self.entries.values()
            if (status is None or e.status == status)
            and (not needle or needle in e.title.lower() or needle in e.body.lower())
        ]
        return sorted(out, key=lambda e: e.updated_at, reverse=True)[:limit]

    async def versions(self, entry_id):
        return sorted(
            (v for v in self._versions if v.entry_id == entry_id),
            key=lambda v: v.version,
            reverse=True,
        )

    async def count_entries(self):
        return sum(e.status == EntryStatus.ACTIVE for e in self.entries.values())

    async def get_proposal(self, proposal_id):
        return self.proposals.get(proposal_id)

    async def list_proposals(self, status=None, limit=200):
        if status is ProposalStatus.OPEN:
            out = sorted(
                (p for p in self.proposals.values() if p.status == status),
                key=lambda p: p.created_at,
            )
        else:
            out = [
                p
                for p in self.proposals.values()
                if (p.status == status if status else p.status != ProposalStatus.OPEN)
            ]
            out.sort(key=lambda p: p.decided_at or p.created_at, reverse=True)
        return out[:limit]

    async def count_open_proposals(self):
        return sum(p.status == ProposalStatus.OPEN for p in self.proposals.values())


# --- Feedback Cases and the Benchmark --------------------------------------------------------


class DemoFeedback:
    def __init__(self, cases, runs, results) -> None:
        self.cases: dict[uuid.UUID, FeedbackCase] = {c.id: c for c in cases}
        self.runs: dict[uuid.UUID, BenchmarkRun] = {r.id: r for r in runs}
        self._results = results  # run id -> case id -> (passed, detail)

    @classmethod
    def seeded(cls, now: datetime, world) -> DemoFeedback:
        conversations = list(world.store.conversations.values())
        first = conversations[0].id if conversations else None
        mail = {
            "subject": "Abholung Container",
            "body": "Guten Tag,\n\nbitte den 10er Container am Ahornweg 5 abholen.\n\n"
            "Mit freundlichen Grüßen\nAnna Muster",
        }
        candidates = [
            {
                "customer_number": "2000001",
                "location_id": "901",
                "customer_name": "Muster Bau GmbH",
                "location_name": "Lager",
                "location_street": "Ahornweg 5",
                "location_postcode": "10000",
                "location_city": "Musterhausen",
                "service_point": "800001",
                "container": "Container 10 m³",
                "waste_type": "Holz",
            },
        ]

        def case(i, stage, what, status, actual, expected, **kw):
            return FeedbackCase(
                id=uuid.uuid4(),
                created_by=DEMO_USER,
                created_at=now - timedelta(days=9 - i, hours=i),
                stage=stage,
                what_wrong=what,
                status=status,
                pseudonymisation=Pseudonymisation.DONE,
                replaced_count=4,
                input={"mail": mail, "candidates": candidates},
                actual=actual,
                expected=expected,
                prompt_version="extract@4c1e2a",
                **kw,
            )

        cases = [
            case(
                0,
                Stage.EXTRACTION,
                WhatWrong.ORDER_DETAILS,
                CaseStatus.OPEN,
                {"fields": {"quantity": 10, "container": None}},
                {"fields": {"quantity": 1, "container": "Container 10 m³"}},
                conversation_id=first,
                note="„10er“ ist die Größe, nicht die Anzahl.",
            ),
            case(
                1,
                Stage.CLASSIFICATION,
                WhatWrong.CATEGORY,
                CaseStatus.ADDRESSED,
                {"category": "New Order Request"},
                {"category": "Not Relevant"},
                status_changed_by=DEMO_USER,
                status_changed_at=now - timedelta(days=2),
            ),
            case(
                2,
                Stage.REPLY_INTERPRETATION,
                WhatWrong.REPLY_UNDERSTANDING,
                CaseStatus.OPEN,
                {"intent": "unclear"},
                {"intent": "confirm"},
            ),
            case(
                3,
                Stage.RESOLUTION,
                WhatWrong.CUSTOMER_LOCATION,
                CaseStatus.DISMISSED,
                {"candidate": None},
                {"outcome": "unclear"},
                status_reason="not_a_mistake",
                status_changed_by=DEMO_USER,
                status_changed_at=now - timedelta(days=1),
            ),
        ]
        scored = [c for c in cases if c.status != CaseStatus.DISMISSED]

        def run(days, passed):
            r = BenchmarkRun(
                id=uuid.uuid4(),
                created_at=now - timedelta(days=days),
                requested_by=DEMO_USER,
                trigger="ui",
                mode="in_cluster",
                state="finished",
                started_at=now - timedelta(days=days),
                finished_at=now - timedelta(days=days) + timedelta(minutes=3),
                prompt_version="extract@4c1e2a",
                totals={
                    "cases": len(scored),
                    "passed": passed,
                    "failed": len(scored) - passed,
                    "errors": 0,
                },
                progress_done=len(scored),
                progress_total=len(scored),
                cost_usd=Decimal("0.0412"),
            )
            return r

        runs = [run(5, 1), run(2, 2)]
        results = {
            runs[0].id: {c.id: (i == 1, {}) for i, c in enumerate(scored)},
            runs[1].id: {c.id: (i != 0, {}) for i, c in enumerate(scored)},
        }
        cases = [
            replace(c, addressed_by_run=runs[1].id) if c.status == CaseStatus.ADDRESSED else c
            for c in cases
        ]
        return cls(cases, runs, results)

    async def get_case(self, case_id):
        return self.cases.get(case_id)

    async def list_cases(self, status=None, stage=None, limit=200, done_only=False):
        out = [
            c
            for c in self.cases.values()
            if (status is None or c.status == status)
            and (stage is None or c.stage == stage)
            and (not done_only or c.pseudonymisation is Pseudonymisation.DONE)
        ]
        return sorted(out, key=lambda c: c.created_at, reverse=True)[:limit]

    async def cases_for_conversation(self, conversation_id):
        return sorted(
            (c for c in self.cases.values() if c.conversation_id == conversation_id),
            key=lambda c: c.created_at,
        )

    async def candidates_seen(self, conversation_id):
        return []  # the resolved Customer and Location are offered on their own

    async def counts(self):
        out: dict[str, int] = {}
        for c in self.cases.values():
            out[c.status.value] = out.get(c.status.value, 0) + 1
        return out

    async def benchmark_cases(self):
        return sorted(
            (c for c in self.cases.values() if c.benchmarkable), key=lambda c: c.created_at
        )

    async def get_run(self, run_id):
        return self.runs.get(run_id)

    async def list_runs(self, limit=20):
        return sorted(self.runs.values(), key=lambda r: r.created_at, reverse=True)[:limit]

    async def runs_created_since(self, since, trigger=None):
        return sum(
            r.created_at >= since and (trigger is None or r.trigger == trigger)
            for r in self.runs.values()
        )

    async def active_run(self):
        return None

    async def results(self, run_id):
        return dict(self._results.get(run_id, {}))

    async def previous_run(self, run):
        earlier = [
            r
            for r in self.runs.values()
            if r.state == "finished" and not r.what_if and r.created_at < run.created_at
        ]
        return max(earlier, key=lambda r: r.created_at, default=None)

    async def regressions(self, run):
        from alc.domain.feedback import regressions

        previous = await self.previous_run(run)
        if previous is None:
            return []
        before = {cid: p for cid, (p, _) in (await self.results(previous.id)).items()}
        now = {cid: p for cid, (p, _) in (await self.results(run.id)).items()}
        return regressions(before, now)

    async def latest_results(self, case_ids):
        out = {}
        for run in sorted(self.runs.values(), key=lambda r: r.created_at):
            for cid, (passed, detail) in self._results.get(run.id, {}).items():
                if cid in case_ids:
                    out[cid] = (run.id, passed, detail)
        return out


# --- the navigation tree's counts ----------------------------------------------------------


def nav_counts(services):
    """Mirrors alc.db.nav.SqlNavCounts over the demo's stores."""

    async def counts() -> dict[str, int]:
        store = services.conversations
        ended = (*FINAL_STATES, DraftState.STALLED)
        out = {
            f"inbox.{v}": len(await store.inbox(v))
            for v in ("all", "needs-person", "waiting", "confirmed")
        }
        drafts = list(store.drafts.values())
        for state in DraftState:
            slug = state.value.lower().replace(" ", "-")
            out[f"conversations.{slug}"] = sum(d.state == state for d in drafts)
        out["conversations.all"] = len(drafts)
        out["conversations.active"] = sum(d.state not in ended for d in drafts)
        out["outbox.requests"] = len(store.outbound)
        out["outbox.replies"] = len(store.replies)
        out["outbox.all"] = out["outbox.requests"] + out["outbox.replies"]
        out["knowledge.entries"] = await services.knowledge.count_entries()
        out["knowledge.proposals"] = await services.knowledge.count_open_proposals()
        out["feedback.open"] = (await services.feedback.counts()).get("open", 0)
        return out

    return counts
