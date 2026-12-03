"""The demo's world: synthetic Inbound Mails driven through the real Order Draft loop.

Everything here is invented (companies, addresses, people, numbers; `.example` domains).
The agent graph runs for real over the in-memory fakes from tests/fakes.py, with a
scripted language model, so Conversations, Order Drafts, Agent Replies, Outbound
Requests and agent steps look exactly as the real system writes them. Dates are relative
to the moment the demo is built; ids come from a fixed seed, so two builds on the same
day produce the same pages.
"""

from __future__ import annotations

import random
import uuid
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta

from langgraph.checkpoint.memory import InMemorySaver

from alc.agent.graph import AgentDeps, OrderDraftSteps, build_graph
from alc.agent.inspect import AgentInspector
from alc.agent.service import ConversationAgent
from alc.db.repositories import StatusRow
from alc.db.scaling import ScalingSample
from alc.domain import Category, FetchedMail
from alc.domain.directory import DirectoryEntry
from alc.domain.orders import Hints
from alc.llm_prices import load_prices
from alc.llm_usage import LIMIT_KEY, CostService
from alc.queue import QueueDepth
from alc.status.derive import Replicas, StatusInputs, derive
from alc.web.services import WebServices
from demo.stores import (
    DemoBurst,
    DemoDirectory,
    DemoFeedback,
    DemoKnowledge,
    DemoUsers,
    nav_counts,
)
from tests.fakes import (
    FakeAgentLog,
    FakeAgentModel,
    FakeAppSettings,
    FakeAuditLog,
    FakeConversationStore,
    FakeEmbeddingHealth,
    FakeLoginThrottle,
    FakeMailSender,
    FakeMailStore,
    FakeOrderHistory,
    FakeStatusStore,
    FakeUsageStore,
    FakeZentekConnect,
)

SEED = 20261203


class Clock:
    """The seed's moving "now": each event happens at its own time in the past."""

    def __init__(self, now: datetime) -> None:
        self.real_now = now
        self.now = now

    def at(self, ago: timedelta) -> datetime:
        self.now = self.real_now - ago
        return self.now

    def __call__(self) -> datetime:
        return self.now


def seeded_uuids(seed: int):
    """Replace uuid.uuid4 with a seeded generator while the world is built."""
    rng = random.Random(seed)  # noqa: S311 - demo ids, not security
    original = uuid.uuid4

    def uuid4() -> uuid.UUID:
        return uuid.UUID(int=rng.getrandbits(128), version=4)

    uuid.uuid4 = uuid4
    return lambda: setattr(uuid, "uuid4", original)


# --- the Location Directory --------------------------------------------------------------


def _entry(sp: str, customer: tuple[str, str], location: tuple, **kw) -> DirectoryEntry:
    number, name = customer
    lid, lname, street, postcode, city = location
    values = dict(
        service_point=sp,
        customer_number=number,
        customer_name=name,
        location_id=lid,
        location_number=f"S-{lid}",
        location_name=lname,
        location_street=street,
        location_postcode=postcode,
        location_city=city,
        container="Absetzmulde 7 m³",
        container_number="AM7",
        waste_type="Bauschutt",
        waste_type_number="BS",
        avv_code="170107",
        avv_description="Gemische aus Beton, Ziegeln, Fliesen und Keramik",
        performing_disposer_number="E-12",
        performing_disposer_name="Entsorgung Beispieltal",
        last_order_number=f"EN26{sp}",
        last_order_action="tauschen",
        last_order_date=None,
        last_planned_quantity=1,
    )
    values.update(kw)
    return DirectoryEntry(**values)


FELDMANN = ("1000101", "Feldmann Bau GmbH")
LINDNER = ("1000102", "Gartenbau Lindner KG")
KOWALSKI = ("1000103", "Malerbetrieb Kowalski")
ALBRECHT = ("1000104", "Schreinerei Albrecht")
HOFMANN = ("1000105", "Hofmann Hochbau AG")
STADTWERK = ("1000106", "Wohnbau Beispielstadt eG")


def directory_entries(today: date) -> list[DirectoryEntry]:
    ago = lambda days: today - timedelta(days=days)  # noqa: E731
    return [
        _entry(
            "700101",
            FELDMANN,
            ("611", "Baustelle Lindenallee", "Lindenallee 14", "34117", "Beispielstadt"),
            last_order_date=ago(12),
        ),
        _entry(
            "700102",
            FELDMANN,
            ("612", "Bauhof", "Industriestraße 3", "34123", "Beispielstadt"),
            container="Container 10 m³",
            container_number="C10",
            waste_type="Holz",
            waste_type_number="HO",
            avv_code="170201",
            avv_description="Holz",
            last_order_date=ago(30),
        ),
        _entry(
            "700201",
            LINDNER,
            ("621", "Betriebshof", "Am Gärtnerweg 2", "34225", "Musterau"),
            container="Container 10 m³",
            container_number="C10",
            waste_type="Grünschnitt",
            waste_type_number="GS",
            avv_code="200201",
            avv_description="Biologisch abbaubare Abfälle",
            last_order_date=ago(9),
        ),
        _entry(
            "700301",
            KOWALSKI,
            ("631", "Werkstatt", "Farbenstraße 21", "34130", "Beispielstadt"),
            container="Absetzmulde 5 m³",
            container_number="AM5",
            waste_type="Gemischte Bauabfälle",
            waste_type_number="GB",
            avv_code="170904",
            avv_description="Gemischte Bau- und Abbruchabfälle",
            last_order_date=ago(40),
        ),
        _entry(
            "700401",
            ALBRECHT,
            ("641", "Werkstatt Talweg", "Talweg 8", "34246", "Vellmar-Nord"),
            container="Container 7 m³",
            container_number="C7",
            waste_type="Holz",
            waste_type_number="HO",
            avv_code="170201",
            avv_description="Holz",
            last_order_date=ago(21),
        ),
        _entry(
            "700501",
            HOFMANN,
            ("651", "Neubau Schulzentrum", "Schulweg 1", "34260", "Kaufungen-Ost"),
            last_order_date=ago(5),
        ),
        _entry(
            "700502",
            HOFMANN,
            ("651", "Neubau Schulzentrum", "Schulweg 1", "34260", "Kaufungen-Ost"),
            container="Container 10 m³",
            container_number="C10",
            waste_type="Baumischabfall",
            waste_type_number="BM",
            avv_code="170904",
            avv_description="Gemischte Bau- und Abbruchabfälle",
            last_order_date=ago(5),
        ),
        _entry(
            "700601",
            STADTWERK,
            ("661", "Quartier Am Park", "Parkring 40", "34119", "Beispielstadt"),
            container="Absetzmulde 7 m³",
            waste_type="Sperrmüll",
            waste_type_number="SP",
            avv_code="200307",
            avv_description="Sperrmüll",
            last_order_date=ago(15),
        ),
    ]


# --- the mails ---------------------------------------------------------------------------

GREETING = "Guten Tag,\n\n"


def _body(text: str, name: str) -> str:
    return f"{GREETING}{text}\n\nMit freundlichen Grüßen\n{name}"


@dataclass
class Request:
    """One New Order Request and what happens to it afterwards."""

    ago: timedelta
    sender: str
    name: str
    subject: str
    body: str
    hints: Hints
    replies: list  # (ago, body, intent or None, hints or None)


def _date(today: date, days: int) -> str:
    return (today + timedelta(days=days)).isoformat()


def requests(today: date) -> list[Request]:
    d, h = timedelta(days=1), timedelta(hours=1)
    return [
        Request(
            6 * d + 3 * h,
            "dispo@feldmann-bau.example",
            "Jonas Feldmann",
            "Containertausch Lindenallee",
            _body(
                "bitte tauschen Sie an der Baustelle Lindenallee 14 die 7 m³ Mulde Bauschutt "
                f"am {(today - 4 * d).strftime('%d.%m.')} aus.",
                "Jonas Feldmann",
            ),
            Hints(
                company="Feldmann Bau GmbH",
                street="Lindenallee 14",
                postcode="34117",
                city="Beispielstadt",
                action="tauschen",
                container="Absetzmulde 7 m³",
                waste_type="Bauschutt",
                requested_date=_date(today, -4),
            ),
            [(6 * d + h, "Ja, passt so. Danke!", "confirm", None)],
        ),
        Request(
            4 * d + 5 * h,
            "betrieb@lindner-garten.example",
            "Mira Lindner",
            "Abholung Grünschnitt",
            _body(
                "unser 10er Container mit Grünschnitt am Gärtnerweg ist voll. Bitte "
                "abholen, gerne schon übermorgen.",
                "Mira Lindner",
            ),
            Hints(
                company="Gartenbau Lindner",
                street="Am Gärtnerweg 2",
                postcode="34225",
                action="abholen",
                container="Container 10 m³",
                waste_type="Grünschnitt",
                requested_date=_date(today, -2),
            ),
            [(4 * d + 2 * h, "Passt, vielen Dank.", "confirm", None)],
        ),
        Request(
            3 * d + 2 * h,
            "bauleitung@hofmann-hochbau.example",
            "Petra Hofmann",
            "Schulzentrum: Baumischabfall",
            _body(
                "für den Neubau Schulzentrum brauchen wir einen Tausch des 10 m³ Containers "
                "Baumischabfall.",
                "Petra Hofmann",
            ),
            Hints(
                company="Hofmann Hochbau",
                street="Schulweg 1",
                city="Kaufungen-Ost",
                action="tauschen",
                container="Container 10 m³",
                waste_type="Baumischabfall",
            ),
            [
                (
                    3 * d,
                    f"Am {(today + 2 * d).strftime('%d.%m.')} bitte.",
                    None,
                    Hints(requested_date=_date(today, 2)),
                ),
                (2 * d + 20 * h, "Ja, so bestätigt.", "confirm", None),
            ],
        ),
        Request(
            2 * d + 6 * h,
            "info@wohnbau-beispielstadt.example",
            "Tarek Yilmaz",
            "Sperrmüll Quartier Am Park",
            _body(
                "im Quartier Am Park (Parkring 40) steht wieder eine volle Mulde Sperrmüll. "
                f"Bitte zum {(today + 3 * d).strftime('%d.%m.')} tauschen.",
                "Tarek Yilmaz",
            ),
            Hints(
                company="Wohnbau Beispielstadt",
                street="Parkring 40",
                postcode="34119",
                action="tauschen",
                waste_type="Sperrmüll",
                requested_date=_date(today, 3),
            ),
            [
                (
                    2 * d + 2 * h,
                    "Bitte doch erst am Folgetag, danke.",
                    "change",
                    Hints(requested_date=_date(today, 4)),
                )
            ],
        ),
        Request(
            d + 4 * h,
            "m.kowalski@kowalski-malerei.example",
            "Marek Kowalski",
            "Mulde Werkstatt",
            _body(
                "wir brauchen an der Werkstatt Farbenstraße eine neue 5er Mulde für "
                f"Bauabfälle, am besten am {(today + 2 * d).strftime('%d.%m.')}.",
                "Marek Kowalski",
            ),
            Hints(
                company="Malerbetrieb Kowalski",
                street="Farbenstraße 21",
                postcode="34130",
                action="stellen",
                container="Absetzmulde 5 m³",
                waste_type="Gemischte Bauabfälle",
                requested_date=_date(today, 2),
            ),
            [],
        ),
        Request(
            5 * h,
            "werkstatt@schreinerei-albrecht.example",
            "Lena Albrecht",
            "Container Holz",
            _body("bitte den Holzcontainer am Talweg wieder tauschen.", "Lena Albrecht"),
            Hints(
                company="Schreinerei Albrecht",
                street="Talweg 8",
                action="tauschen",
                waste_type="Holz",
            ),
            [],
        ),
        Request(
            3 * d + 7 * h,
            "einkauf@nordlicht-handel.example",
            "Sven Brandt",
            "Container bestellen",
            _body("wir möchten einen Container für Kartonagen bestellen.", "Sven Brandt"),
            Hints(company="Nordlicht Handel GmbH", city="Irgendwo"),
            [
                (
                    3 * d + 3 * h,
                    "Wir sind die Nordlicht Handel, Hafenstraße.",
                    None,
                    Hints(company="Nordlicht Handel", street="Hafenstraße"),
                )
            ],
        ),
        Request(
            5 * d + 2 * h,
            "dispo@feldmann-bau.example",
            "Jonas Feldmann",
            "Holzcontainer Bauhof",
            _body(
                "bitte am Bauhof Industriestraße den 10er Holzcontainer abholen.", "Jonas Feldmann"
            ),
            Hints(
                company="Feldmann Bau GmbH",
                street="Industriestraße 3",
                postcode="34123",
                action="abholen",
                container="Container 10 m³",
                waste_type="Holz",
                requested_date=_date(today, -3),
            ),
            [(5 * d, "Hat sich erledigt, bitte nicht abholen.", "decline", None)],
        ),
    ]


OTHER_MAILS = [
    # (ago, category, confidence, reason, sender, name, subject, text)
    (
        timedelta(days=5, hours=6),
        Category.REKLAMATION,
        0.93,
        "The Sender complains that a container was not picked up on the agreed day.",
        "dispo@feldmann-bau.example",
        "Jonas Feldmann",
        "Abholung nicht erfolgt",
        "die für gestern vereinbarte Abholung an der Lindenallee hat nicht stattgefunden. "
        "Bitte um Klärung.",
    ),
    (
        timedelta(days=4, hours=1),
        Category.GENERAL_INQUIRY,
        0.88,
        "The Sender asks which waste types a container may hold; no order.",
        "m.kowalski@kowalski-malerei.example",
        "Marek Kowalski",
        "Frage zu Farbresten",
        "dürfen eingetrocknete Farbeimer in die Mulde für Bauabfälle?",
    ),
    (
        timedelta(days=2, hours=9),
        Category.NOT_RELEVANT,
        0.97,
        "A newsletter with no request.",
        "newsletter@fachmesse.example",
        "Fachmesse Team",
        "Einladung zur Fachmesse 2027",
        "wir laden Sie herzlich zu unserer Fachmesse im Frühjahr ein.",
    ),
    (
        timedelta(days=1, hours=8),
        Category.ORDER_CHANGE_CANCELLATION,
        0.86,
        "The Sender cancels an order placed by phone; no new order.",
        "bauleitung@hofmann-hochbau.example",
        "Petra Hofmann",
        "Storno Auftrag",
        "den telefonisch beauftragten Tausch für Freitag brauchen wir nicht mehr.",
    ),
    (
        timedelta(hours=2),
        Category.GENERAL_INQUIRY,
        0.81,
        "The Sender asks for the opening hours of the recycling yard.",
        "info@wohnbau-beispielstadt.example",
        "Tarek Yilmaz",
        "Öffnungszeiten Wertstoffhof",
        "wie sind die Öffnungszeiten des Wertstoffhofs zwischen den Feiertagen?",
    ),
]


# --- building the world ------------------------------------------------------------------


class World:
    """All fakes behind the web app, filled with the demo's synthetic data."""

    def __init__(self, now: datetime) -> None:
        self.clock = Clock(now)
        self.today = now.date()
        self.mails = FakeMailStore()
        self.mails.now = self.clock
        self.store = FakeConversationStore(self.mails)
        self.store.clock = self.clock
        self.directory = DemoDirectory()
        self.model = FakeAgentModel()
        self.status = FakeStatusStore()
        self.usage = FakeUsageStore()
        self.usage.clock = self.clock
        self.app_settings = FakeAppSettings()
        steps = OrderDraftSteps(
            AgentDeps(
                store=self.store,
                mails=self.mails,
                directory=self.directory,
                history=FakeOrderHistory([]),
                model=self.model,
                sender=FakeMailSender(allowlisted="ops-inbox@alc-demo.example"),
                zentek=FakeZentekConnect(known={"EN26700101", "EN26700201", "EN26700502"}),
                status=self.status,
                clock=self.clock,
            )
        )
        self.graph = build_graph(steps, InMemorySaver())
        self.agent = ConversationAgent(
            store=self.store,
            mails=self.mails,
            graph=self.graph,
            status=self.status,
            max_attempts=3,
            steps=steps,
        )
        self.n = 0

    def _fetched(self, at, sender, name, subject, body) -> FetchedMail:
        self.n += 1
        return FetchedMail(
            graph_id=f"demo-graph-{self.n}",
            internet_message_id=f"<demo-{self.n}@alc-demo.example>",
            graph_conversation_id=f"demo-conv-{self.n}",
            sender_address=sender,
            sender_name=name,
            subject=subject,
            body_text=body,
            received_at=at,
        )

    def _classify(self, mail_id, category, confidence, reason) -> None:
        at = self.clock.now + timedelta(seconds=40)
        self.mails.rows[mail_id] = replace(
            self.mails.rows[mail_id],
            category=category,
            category_confidence=confidence,
            category_reason=reason,
            classified_at=at,
        )
        self.usage.add(at, "classification", "0.0021", (1850, 120), inbound_mail_id=mail_id)

    async def _advance(self, mail_id, conversation_id) -> None:
        self.clock.now += timedelta(minutes=1)
        await self.agent.advance(mail_id)
        self.usage.add(
            self.clock.now,
            "extraction",
            "0.0034",
            (2400, 260),
            conversation_id=conversation_id,
            inbound_mail_id=mail_id,
        )
        self.usage.add(
            self.clock.now, "reply", "0.0019", (1300, 210), conversation_id=conversation_id
        )

    async def request(self, r: Request) -> None:
        at = self.clock.at(r.ago)
        self.model.extractions[r.subject] = r.hints
        (mail_id,) = await self.mails.insert_new(
            [self._fetched(at, r.sender, r.name, r.subject, r.body)]
        )
        self._classify(
            mail_id,
            Category.NEW_ORDER_REQUEST,
            0.95,
            "The Sender asks for a container service at a site.",
        )
        conversation = await self.store.start_for_mail(mail_id)
        conversation = replace(conversation, created_at=at, last_activity_at=at)
        self.store.conversations[conversation.id] = conversation
        self.usage.thread_tokens[conversation.id] = conversation.thread_token
        await self._advance(mail_id, conversation.id)
        for ago, text, intent, hints in r.replies:
            at = self.clock.at(ago)
            subject = f"AW: [{conversation.thread_token}] {r.subject}"
            if hints is not None:
                self.model.extractions[subject] = hints
            if intent is not None:
                self.model.intents.append(intent)
            (reply_id,) = await self.mails.insert_new(
                [self._fetched(at, r.sender, r.name, subject, _body(text, r.name))]
            )
            # A reply is attached to its Conversation, never classified on its own.
            await self.store.attach_mail(reply_id, conversation.id)
            await self._advance(reply_id, conversation.id)

    async def other(self, ago, category, confidence, reason, sender, name, subject, text):
        at = self.clock.at(ago)
        (mail_id,) = await self.mails.insert_new(
            [self._fetched(at, sender, name, subject, _body(text, name))]
        )
        self._classify(mail_id, category, confidence, reason)

    def background_usage(self) -> None:
        """Earlier days' model calls, so the cost chart has a history."""
        rng = random.Random(SEED)  # noqa: S311 - invented usage, not security
        for day in range(7, 14):
            for _ in range(rng.randint(8, 22)):
                at = self.clock.real_now - timedelta(days=day, minutes=rng.randint(0, 600))
                self.usage.add(
                    at,
                    rng.choice(["classification", "extraction", "reply"]),
                    f"0.00{rng.randint(12, 39)}",
                    (rng.randint(900, 2600), 180),
                )


def components(now: datetime):
    rows = [
        StatusRow(k, pod, "online", "Heartbeat", now, now)
        for k, pod in [
            ("worker", "alc-worker-6f9c-k2x7q"),
            ("worker", "alc-worker-6f9c-p4m8z"),
            ("web", "alc-web-5c7d-r9t2w"),
            ("web", "alc-web-5c7d-h3n6v"),
            ("poller", "alc-poller-7b4e-d8s1f"),
            ("scheduler", "alc-scheduler-8c2a-q5j3b"),
        ]
    ]
    replicas = {
        "worker": Replicas(2, 2),
        "web": Replicas(2, 2),
        "poller": Replicas(1, 1),
        "scheduler": Replicas(1, 1),
    }
    return derive(
        StatusInputs(now=now, rows=rows, db_ok=True, queue=QueueDepth(0, 0), replicas=replicas)
    )


def scaling_samples(now: datetime) -> list[ScalingSample]:
    """A burst ten minutes ago: the queue fills, workers scale up and back down."""
    out = []
    for i in range(90):  # every 10 s for 15 minutes
        t = 900 - i * 10
        depth = max(0, int(120 * (1 - abs(t - 600) / 180))) if 420 < t < 780 else 0
        workers = 2 if depth == 0 and t < 420 else (6 if 450 < t < 720 else (4 if depth else 2))
        out.append(ScalingSample(now - timedelta(seconds=t), depth, workers))
    return out


async def build_world(now: datetime | None = None) -> WebServices:
    now = now or datetime.now(UTC).replace(microsecond=0)
    restore = seeded_uuids(SEED)
    try:
        world = World(now)
        await world.directory.upsert(directory_entries(world.today), now - timedelta(days=1))
        for r in sorted(requests(world.today), key=lambda r: r.ago, reverse=True):
            await world.request(r)
        for values in OTHER_MAILS:
            await world.other(*values)
        world.background_usage()
        world.clock.now = now
        knowledge = DemoKnowledge.seeded(now)
        feedback = DemoFeedback.seeded(now, world)
    finally:
        restore()

    await world.app_settings.set(LIMIT_KEY, "5.00", "admin")
    costs = CostService(
        usage=world.usage,
        settings=world.app_settings,
        prices=load_prices(),
        clock=lambda: now,
    )
    samples = scaling_samples(now)

    async def history(window):
        return samples

    async def components_now():
        return components(now)

    async def readiness():
        return {"database": True, "queue": True}

    async def no_publisher():
        return None

    services = WebServices(
        mails=world.mails,
        users=DemoUsers(),
        audit=FakeAuditLog(),
        throttle=FakeLoginThrottle(),
        components=components_now,
        readiness=readiness,
        conversations=world.store,
        publisher=no_publisher,
        agent=AgentInspector(FakeAgentLog(world.store), world.graph),
        knowledge=knowledge,
        embeddings=FakeEmbeddingHealth(),
        costs=costs,
        burst=DemoBurst(),
        scaling_history=history,
        feedback=feedback,
        directory=world.directory,
    )
    services.nav_counts = nav_counts(services)
    return services
