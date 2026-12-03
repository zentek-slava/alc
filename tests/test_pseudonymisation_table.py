# ruff: noqa: E501 - the table keeps one case per line
"""Feedback Case pseudonymisation end to end (CaseBuilder with fakes), as a table of
adversarial German inputs (checklist A4).

Each row is one Feedback Case for order details. It names what must not survive in
anything stored, what the agent must still be able to read in the stored mail (dates,
times, weekdays, quantities, container sizes, waste catalogue codes), and whether the
case is stored or blocked. `model` plays the language model's span pass: the fake finds
these words in the (already pseudonymised) text it is shown, in chunks.

Every name, company, address, number and domain here is invented.
"""

from __future__ import annotations

import json
import random
import re
import unicodedata
import uuid
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from types import SimpleNamespace as NS

import pytest

from alc.domain.directory import DirectoryEntry
from alc.domain.feedback import Stage
from alc.domain.orders import DraftState
from alc.feedback import CaseBuilder
from tests.fakes import FakeSpanFinder

SENDER = "Petra Schulze"
ADDRESS = "p.schulze@lindner-tiefbau.example"
ALWAYS_ABSENT = ("Schulze", "Lindner", "Birkenallee", "80999", "Musterstadt", "100002")
FILLER = "Bitte die Mulde wie besprochen tauschen. "  # 41 characters


@dataclass(frozen=True)
class Row:
    id: str
    body: str
    absent: tuple[str, ...] = ()
    kept: tuple[str, ...] = ()
    outcome: str = "done"
    subject: str = "Containertausch"
    note: str = ""
    sender: str = SENDER
    address: str = ADDRESS
    entry: dict = field(default_factory=dict)
    draft: dict = field(default_factory=dict)
    expected: dict = field(default_factory=dict)
    model: dict = field(default_factory=dict)
    received_at: datetime = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)
    stage: Stage = Stage.DETAILS


ROWS = [
    # --- registered known values ------------------------------------------------------
    Row("accent-dropped", "Gruß\nAndre Kowalczyk", ("Andre", "Kowalczyk"), sender="André Kowalczyk"),
    Row("accent-kept", "Bitte André Kowalczyk anrufen.", ("André", "Kowalczyk"), sender="Andre Kowalczyk"),
    Row("ae-transliteration", "JUERGEN WEISSGERBER, Juergen Weisgerber", ("rgen", "gerber"), sender="Jürgen Weißgerber"),
    Row("umlaut-variants", "MUELLER, mueller, Muller, Müllers", ("Muller",), sender="Hans Müller"),
    Row("sharp-s-and-accent", "Grosse, GROSSE und Renee", ("Gross", "Renee", "Renée"), sender="Renée Große"),
    Row("nordic-letter", "Gruß Ole Norgaard", ("rgaard",), sender="Ole Nørgaard"),
    Row("cedilla", "Frau Celik meldet sich.", ("Celik",), sender="Zoë Çelik"),
    Row("genitive-short", "Die Mulde auf Kochs Grundstück bitte tauschen.", ("Koch",), sender="Hans Koch"),
    Row("hyphen-and-caps-short", "Koch-Bau hat angerufen, Herr KOCH ist erreichbar.", ("Koch",), sender="Hans Koch"),
    Row("apostrophe-genitive", "Das ist Koch's Mulde.", ("Koch",), sender="Hans Koch"),
    Row("short-surname-salutation", "Frau Li bittet um Tausch der Mulde.", ("Li",), sender="Mei Li"),
    Row("short-surname-phrase", "Bitte tauschen. Mei Li", ("Mei", "Li"), sender="Mei Li"),
    Row("short-surname-alone-blocks", "Li hat angerufen, bitte tauschen.", outcome="blocked", sender="Mei Li"),
    Row("short-surname-alone-model", "Li hat angerufen, bitte tauschen.", ("Li",), sender="Mei Li", model={"Li": "person"}),
    Row("generic-company", "Wir, die Bau Service Nord GmbH, bestellen eine Mulde.", ("Bau Service Nord",), entry={"customer_name": "Bau Service Nord GmbH"}),
    Row("generic-company-hyphen", "Abholung bei Recycling-Hof West bitte.", ("Recycling Hof West", "Recycling-Hof West"), entry={"customer_name": "Recycling Hof West"}),
    Row("three-digit-customer-number", "Kundennummer 123, bitte tauschen.", ("123",), entry={"customer_number": "123"}),
    Row("four-digit-customer-number", "Kd-Nr. 4711 bitte tauschen.", ("4711",), entry={"customer_number": "4711"}),
    Row("two-digit-service-point", "Servicepunkt 77 bitte leeren.", ("Servicepunkt 77",), entry={"service_point": "77"}),
    Row("initial-and-surname", "Rückfragen an H. Müller.", ("Müller",), sender="Hans Müller"),
    Row("closing-after-a-sentence", "Bitte bis Freitag tauschen. Gruss Sabine", ("Sabine",), ("bis Freitag tauschen",)),
    Row("number-with-letter-prefix", "Kd K48213 und Vertrag V-99812 bitte prüfen.", ("48213", "99812")),
    Row("zero-width-and-soft-hyphen", "mail hans.mueller\u200b@firma-wendt.example, Herr Brüm\u00admel", ("mueller", "wendt", "Brümmel", "Brüm")),
    Row("model-span-in-other-case", "Die Firma Steinbrecher GmbH ruft an.", ("Steinbrecher",), model={"steinbrecher gmbh": "company"}),
    Row("unknown-company-legal-form", "Wir, die Zimmerei Petersen GmbH & Co. KG, bestellen eine Mulde.", ("Petersen",), ("bestellen eine Mulde",)),
    Row("unknown-company-after-firma", "Herr Koch von der Firma Steinbrecher ruft an.", ("Koch", "Steinbrecher")),
    # --- compounds -------------------------------------------------------------------------
    Row("name-in-hyphen-compound", "Bitte Container zur Müller-Entsorgung liefern.", ("Müller",), sender="Hans Müller"),
    Row("known-name-adjective", "Die Mulde steht auf der Schmidtschen Baustelle.", ("Schmidt",), sender="Petra Schmidt"),
    Row("unknown-name-adjective-model", "Die Mulde steht auf der Schmidtschen Baustelle.", ("Schmidt",), model={"Schmidt": "person"}),
    Row("becker-compound", "Frau Becker bittet um Rückruf; der Becker-Container steht.", ("Becker",), sender="Lena Becker"),
    # --- signatures --------------------------------------------------------------------
    Row("signature-classic", "Bitte Mulde tauschen.\n\nMit freundlichen Grüßen\nHans Brömmel\nDisposition", ("Hans", "Brömmel")),
    Row("signature-same-line", "Danke.\nViele Grüße, Hans Brömmel", ("Hans", "Brömmel")),
    Row("signature-from-town", "Danke.\nBeste Grüße aus Pinneberg\nSabine", ("Pinneberg", "Sabine")),
    Row("signature-lowercase", "bitte tauschen\n\nmfg\nhans brömmel", ("hans", "brömmel")),
    Row("signature-allcaps", "Bitte tauschen\n\nMfG\nHANS BRÖMMEL", ("HANS", "BRÖMMEL")),
    Row("signature-hello-and-gruss", "Hallo Sabine,\nbitte die Mulde tauschen.\nGruß Jens", ("Sabine", "Jens")),
    Row("signature-i-a", "Bitte tauschen.\n\nMit freundlichen Grüßen\n\ni. A. Hans Brömmel\nBauer & Söhne Tiefbau GmbH\nTel. 030 1234567", ("Hans", "Brömmel", "Bauer", "Söhne", "1234567"), model={"Bauer & Söhne Tiefbau GmbH": "company"}),
    Row("signature-name-only-model", "Bitte Mulde tauschen.\n\nHans Brömmel\nBauleiter", ("Hans", "Brömmel"), model={"Hans Brömmel": "person"}),
    # --- quoted chains -----------------------------------------------------------------
    Row("quoted-chain-with-address", "Ja passt.\n\nAm 12.03.2026 um 10:12 schrieb Hans Brömmel <h.broemmel@firma-wendt.example>:\n> Bitte bestätigen", ("Hans", "Brömmel", "broemmel", "wendt"), ("12.03.2026", "10:12")),
    Row("quoted-chain-text-date", "Ja passt.\n\nAm Do., 12. März 2026 um 10:12 Uhr schrieb Petra Wagenknecht:\n> Bitte bestätigen", ("Petra Wagenknecht", "Wagenknecht"), ("12. März 2026", "10:12 Uhr")),
    Row("outlook-header", "ok\n\nVon: Brinkmann, Ilse\nGesendet: Montag, 3. März 2026 10:00\nAn: Dispo\nBetreff: AW: Mulde", ("Brinkmann", "Ilse"), ("Montag, 3. März 2026 10:00",)),
    # --- addresses ---------------------------------------------------------------------
    Row("address-split-lines", "Lieferadresse:\nBaustelle Wagner\nHauptstr.\n12a\n24837\nSchleswig", ("Wagner", "Hauptstr", "24837", "Schleswig"), model={"Wagner": "person"}),
    Row("street-abbrev", "Anlieferung Hauptstr. 12a bitte.", ("Hauptstr",)),
    Row("street-without-suffix-model", "Bitte nach Am Alten Hafen 3-5 liefern.", ("Alten Hafen",), model={"Am Alten Hafen 3-5": "street"}),
    Row("postcode-town", "Ort: 25746 Heide", ("25746", "Heide")),
    Row("postcode-d-prefix", "Lieferort D-25746 Heide", ("25746", "Heide")),
    Row("known-postcode-d-prefix", "Lieferung nach D-80999 Musterstadt bitte.", ("80999", "Musterstadt")),
    Row("postcode-town-next-line", "Lieferort:\n24837\nSchleswig", ("24837", "Schleswig")),
    # --- phones ------------------------------------------------------------------------
    Row("phone-plus49-zero", "Tel +49 (0) 30 1234-567", ("1234-567", "1234")),
    Row("phone-slash", "Erreichbar unter 030/1234567", ("1234567",)),
    Row("phone-mobile", "mobil 0171 1234567", ("1234567",)),
    Row("phone-0049", "Bitte 0049 30 12345678 anrufen.", ("12345678",)),
    Row("phone-brackets", "Rückruf (040) 12 34 56", ("12 34 56",)),
    Row("phone-dots", "Tel.: 040.123.45.67", ("123.45.67",)),
    Row("phone-spaced-extension", "Durchwahl 040 / 123 456 - 78", ("123 456",)),
    # --- bank, tax, web ----------------------------------------------------------------
    Row("iban-spaced", "IBAN DE89 3704 0044 0532 0130 00", ("3704", "0532")),
    Row("iban-lowercase", "iban de89370400440532013000", ("370400440532013000",)),
    Row("vat-and-tax-number", "USt-IdNr. DE123456789 / Steuernr. 21/815/08150", ("123456789", "815/08150")),
    Row("url-and-mail-with-names", "siehe www.mueller-bau.example/kontakt oder hans.mueller@mueller-bau.example", ("mueller", "hans")),
    Row("url-path-name", "Team: https://firma.example/team/petra-wagenknecht", ("wagenknecht",)),
    # --- names equal to words the agent reads ------------------------------------------
    Row("surname-weekday", "Bitte am Freitag holen. Gruß Paul Freitag", ("Paul", "Paul Freitag"), ("am Freitag holen",), sender="Paul Freitag"),
    Row("salutation-weekday-and-season", "Bitte bei Herrn Montag melden, Frau Sommer ist im Urlaub, am Montag passt es.", ("Herrn Montag", "Sommer"), ("am Montag passt",)),
    Row("salutation-waste-word", "Frau Holz bestellt eine Mulde Holz.", ("Frau Holz",), ("Mulde Holz",)),
    Row("unknown-company-model", "Herr Koch von der Firma Stein GmbH ruft an.", ("Koch", "Stein GmbH"), model={"Stein GmbH": "company"}),
    Row("model-cannot-blank-keep-words", "Bitte Mulde tauschen, Herr Kranzberger.", ("Kranzberger",), ("Mulde tauschen",), model={"Mulde": "company", "tauschen": "person"}),
    Row("salutation-lowercase", "bitte herrn brömmel anrufen", ("brömmel",)),
    Row("salutation-allcaps", "BITTE HERRN BRÖMMEL ANRUFEN", ("BRÖMMEL",)),
    Row("salutation-nobiliary", "Sehr geehrte Frau Dr. von der Brelie,", ("Brelie",)),
    # --- reply-readable content survives (S11) -----------------------------------------
    Row("date-time-header", "Gesendet: Montag, 3. März 2026 10:00\nBitte tauschen.", kept=("Montag, 3. März 2026 10:00",)),
    Row("date-hour-quantity", "Bitte am 12. März 2026 14 Uhr 2 Mulden stellen.", kept=("12. März 2026 14 Uhr 2 Mulden",)),
    Row("calendar-week-and-cbm", "Lieferung KW 50 2026 10 cbm", kept=("KW 50 2026 10 cbm",)),
    Row("avv-spaced-cited", "AVV 17 09 04 gemischte Bauabfälle, 3 x 7 cbm", kept=("AVV 17 09 04", "3 x 7 cbm")),
    Row("avv-unspaced-cited", "Bitte Abfallschlüssel 170904 abholen.", kept=("170904",), entry={"avv_code": "170904"}),
    Row("avv-hazardous", "Abfall nach AVV 17 06 05* (Asbest).", kept=("17 06 05*",)),
    Row("avv-other-code-from-description", "Kein 17 09 03 bitte, Mulde tauschen.", kept=("17 09 03",)),
    Row("sizes-and-litres", "2 Container 10 m³ am 10.12.2026, dazu eine 1.100 l Tonne.", kept=("10 m³", "10.12.2026", "1.100 l")),
    Row("time-range", "Abholung Mittwoch 07:30\u201309:00 Uhr", kept=("Mittwoch 07:30\u201309:00 Uhr",)),
    Row("phone-next-to-avv", "Rückruf unter 0171 17 09 04 bitte.", ("0171 17 09 04",)),
    Row("avv-glued-to-longer-number", "Konto 17 09 04 55 bitte prüfen.", ("17 09 04 55",)),
    # --- long mails: the tail and the note go through the model in chunks ---------------
    Row("body-13k-name-in-tail", FILLER * 320 + "\nRückfragen an Mehmet Yilmaz, Polier.", ("Yilmaz", "Mehmet", "Okafor"), note="Polier Okafor hat es anders gemeint", model={"Mehmet Yilmaz": "person", "Okafor": "person"}),
    Row("body-40k-name-in-tail", FILLER * 980 + "\nRückfragen an Mehmet Yilmaz, Polier.", ("Yilmaz", "Mehmet", "Okafor"), note="Polier Okafor hat es anders gemeint", model={"Mehmet Yilmaz": "person", "Okafor": "person"}),
    # --- free text outside the mail -------------------------------------------------------
    Row("expected-field-typed-by-a-person", "Bitte tauschen.", ("Petersen",), expected={"fields": {"container": "7 m³ Mulde Baustelle Petersen"}}, model={"Petersen": "person"}),
    Row("draft-fields-from-the-model", "Bitte tauschen.", ("Petersen", "Yilmaz"), draft={"waste_type": "Bauschutt Baustelle Petersen", "container": "Mulde Zimmerei Yilmaz"}, model={"Petersen": "person", "Yilmaz": "company"}),
    Row("candidate-free-text", "Bitte tauschen.", ("Okafor",), entry={"container": "7 m³ Mulde bei Okafor"}, model={"Okafor": "person"}),
    # --- third review (F1): the reviewer's reproductions -----------------------------------
    Row("generic-surname-damm", "Rückfragen an Damm (Polier).\n\nGruß\nDamm", ("Damm",), sender="Peter Damm"),
    Row("generic-surname-damm-model", "Rückfragen an Damm (Polier).\n\nGruß\nDamm", ("Damm",), sender="Peter Damm", model={"Damm": "person"}),
    Row("generic-surname-hof", "Rückfragen an Hof (Polier).\n\nGruß\nHof", ("Hof",), sender="Peter Hof"),
    Row("generic-surname-post", "Rückfragen an Post (Polier).\n\nGruß\nPost", ("an Post", "\\nPost\""), sender="Peter Post"),  # "post" is in a key name
    Row("generic-surname-west", "Rückfragen an West (Polier).\n\nGruß\nWest", ("West",), sender="Peter West"),
    Row("generic-surname-alone-unclear", "Damm hat angerufen, bitte tauschen.", ("Damm",), sender="Peter Damm"),
    Row("generic-surname-common-use-kept", "Die Mulde steht am Damm.\nGruß\nDamm", ("Gruß\\nDamm",), ("am Damm",), sender="Peter Damm"),
    Row("keep-word-surname-unclear-blocks", "Freitag hat angerufen, bitte tauschen.", outcome="blocked", sender="Paul Freitag"),
    Row("keep-word-surname-unclear-model", "Freitag hat angerufen, bitte tauschen.", ("Freitag hat",), sender="Paul Freitag", model={"Freitag": "person"}),
    Row("all-generic-company-logistik-west", "Hier ist die Logistik West, bitte Container tauschen.", ("Logistik West",), entry={"customer_name": "Logistik West AG"}),
    Row("all-generic-company-bau-service-nord", "Hier ist die Bau Service Nord, bitte Container tauschen.", ("Bau Service Nord",), entry={"customer_name": "Bau Service Nord GmbH"}),
    Row("all-generic-company-nord-entsorgung", "Hier ist die Nord Entsorgung, bitte Container tauschen.", ("Nord Entsorgung",), entry={"customer_name": "Nord Entsorgung GmbH"}),
    Row("all-generic-company-hof-recycling", "Hier ist die Hof Recycling, bitte Container tauschen.", ("Hof Recycling",), entry={"customer_name": "Hof Recycling GmbH"}),
    Row("all-generic-company-line-break", "Hier ist die Logistik\nWest, bitte tauschen.", ("Logistik West",), entry={"customer_name": "Logistik West AG"}),
    Row("all-generic-company-model", "Hier ist die Logistik West, bitte Container tauschen.", ("Logistik West",), entry={"customer_name": "Logistik West AG"}, model={"Logistik West": "company"}),
    Row("number-4711-quantity-shape", "Kunde 4711 Container tauschen", ("4711",), entry={"customer_number": "4711"}),
    Row("number-4711-label", "Kundennummer 4711 Mulde voll", ("4711",), entry={"customer_number": "4711"}),
    Row("number-815-service-point", "Servicepunkt 815 Tonnen leeren", ("815",), entry={"service_point": "815"}),
    Row("number-170904-avv-shape-cued", "Kunde 17 09 04 Mulde tauschen", ("17 09 04", "170904"), entry={"customer_number": "170904", "avv_code": "20 03 01"}),
    Row("number-170904-avv-shape-uncued-blocks", "Bitte 17 09 04 abholen.", outcome="blocked", entry={"customer_number": "170904", "avv_code": "20 03 01"}),
    Row("number-short-quantities-kept", "Servicepunkt 3 bitte: 3 Container um 10:00 Uhr.", ("Servicepunkt 3",), ("3 Container um 10:00 Uhr",), entry={"service_point": "3"}),
    Row("reply-interpretation-location-street", "Ja, bitte wie immer an Am Hafen 5.", ("Hafen",), stage=Stage.REPLY_INTERPRETATION, entry={"location_street": "Am Hafen 5"}, draft={"location_address": "Am Hafen 5, 80999 Musterstadt", "state": DraftState.CONFIRMED}),
    Row("line-break-hyphen-name", "Bitte Groß-\nmann anrufen, wegen der Mulde.", ("Groß",), sender="Anna Großmann"),
    Row("line-break-hyphen-quoted", "Ok.\n> Bitte Groß-\n> mann anrufen, wegen der Mulde.", ("Groß",), sender="Anna Großmann"),
    Row("short-name-camel-compound", "Die KochBau hat angerufen.", ("Koch",), sender="Hans Koch"),
    Row("short-name-genitive-and-hyphen", "Kochs Mulde und die Koch-Bau.", ("Koch",), sender="Hans Koch"),
    Row("avv-description-free-text", "Bitte tauschen.", ("Okafor",), entry={"avv_description": "Bauabfälle nach Absprache mit Okafor"}, model={"Okafor": "person"}),
    Row("note-grows-past-500", "Bitte tauschen.", ("a1@x.example",), note=" ".join(f"a{i}@x.example" for i in range(40))[:500]),
]  # fmt: skip


def _fold(text: str) -> str:
    text = text.casefold().replace("ß", "ss").replace("ø", "o")
    text = "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))
    return re.sub(r"(?<=[a-z])(ae|oe|ue)", lambda m: m[0][0], text)


def survives(needle: str, blob: str) -> bool:
    n, b = _fold(needle), _fold(blob)
    if len(n) <= 3:
        return re.search(rf"(?<![^\W_]){re.escape(n)}(?![^\W_])", b) is not None
    return n in b


class _Feedback:
    def __init__(self, claim: dict) -> None:
        self.claim, self.done, self.blocked = claim, None, None

    async def claim_pending(self, case_id, ttl):
        return self.claim

    async def release_pending(self, case_id, refund=False):
        raise AssertionError("the last attempt must end done or blocked")

    async def block_case(self, case_id, reason):
        self.blocked = reason

    async def complete_case(self, case_id, **values):
        self.done = values

    async def candidates_seen(self, conversation_id):
        return [("100002", "L7", 0.9)]


def _entry(**overrides) -> DirectoryEntry:
    values = {
        "service_point": "1",
        "customer_number": "100002",
        "customer_name": "Lindner Tiefbau GmbH",
        "location_id": "L7",
        "location_name": "Lindner Tiefbau",
        "location_street": "Birkenallee 9",
        "location_postcode": "80999",
        "location_city": "Musterstadt",
        "container": "7 m³ Absetzmulde",
        "waste_type": "Baumischabfall",
        "avv_code": "17 09 04",
        "avv_description": "gemischte Bau- und Abbruchabfälle mit Ausnahme derjenigen, "
        "die unter 17 09 01, 17 09 02 und 17 09 03 fallen",
    }
    values.update(overrides)
    return DirectoryEntry(**values)


async def build(row: Row, finder: FakeSpanFinder | None = None):
    mail = NS(
        id=uuid.uuid4(),
        subject=row.subject,
        body_text=row.body,
        sender_name=row.sender,
        sender_address=row.address,
        received_at=row.received_at,
        category=None,
        category_confidence=None,
        load_test=False,
    )
    entry = _entry(**row.entry)
    draft = {
        "conversation_id": uuid.uuid4(),
        "state": DraftState.COLLECTING_DETAILS,
        "customer_number": entry.customer_number,
        "customer_name": entry.customer_name,
        "location_id": "L7",
        "location_name": "Lindner Tiefbau",
        "location_address": "Birkenallee 9, 80999 Musterstadt",
        "service_point": entry.service_point,
        "action": "tauschen",
        "container": "7 m³ Absetzmulde",
        "waste_type": "Baumischabfall",
        "quantity": 1,
        "requested_date": date(2026, 12, 10),
        "confirmation_rounds": 0,
        **row.draft,
    }
    view = NS(draft=NS(**draft), mails=[mail], replies=[])
    claim = {
        "id": uuid.uuid4(),
        "stage": row.stage,
        "inbound_mail_id": mail.id,
        "conversation_id": draft["conversation_id"],
        "expected": row.expected,
        "note": row.note,
        "attempts": 3,  # the last attempt: a verifier objection blocks at once
    }
    feedback = _Feedback(claim)

    class Mails:
        async def get(self, mail_id):
            return mail

    class Conversations:
        async def view(self, conversation_id):
            return view

    class Directory:
        async def location_entries(self, customer_number, location_id):
            return [entry]

    finder = finder or FakeSpanFinder(words=row.model)
    builder = CaseBuilder(
        feedback=feedback,
        mails=Mails(),
        conversations=Conversations(),
        directory=Directory(),
        knowledge=None,
        spans=finder,
        prompt_version="prompts-test",
        rng_factory=lambda: random.Random(11),  # noqa: S311 - deterministic placeholders
    )
    outcome = await builder.process(claim["id"])
    return outcome, feedback, finder


def test_the_table_is_large_enough():
    assert len(ROWS) >= 60
    assert len({r.id for r in ROWS}) == len(ROWS)


@pytest.mark.parametrize("row", ROWS, ids=lambda r: r.id)
async def test_pseudonymisation_table(row: Row):
    outcome, feedback, _ = await build(row)
    if row.outcome == "blocked":
        assert outcome == "blocked" and feedback.done is None
        assert feedback.blocked
        return
    assert outcome == "done", feedback.blocked
    blob = json.dumps(feedback.done, ensure_ascii=False, default=str)
    for needle in (*row.absent, *ALWAYS_ABSENT):
        assert not survives(needle, blob), needle
    mail = feedback.done["pseudonymised_input"]["mail"]
    readable = "\n".join([mail["subject"], mail["body"], feedback.done["note"] or ""])
    for kept in row.kept:
        assert kept in readable, kept


async def test_the_model_pass_sees_every_free_text_part_of_the_case():
    row = Row(
        "all-parts",
        FILLER * 980 + "\nRückfragen an Mehmet Yilmaz.",
        subject="Tausch Baustelle Quelloh",
        note="Polier Okafor meinte etwas anderes",
        entry={"container": "7 m³ Mulde bei Ferreira"},
        draft={"waste_type": "Bauschutt Baustelle Petersen"},
        expected={"fields": {"container": "Mulde für Zimmerei Dunkhorst"}},
    )
    outcome, _, finder = await build(row)
    assert outcome == "done"
    assert len(finder.texts) > 1 and all(len(t) <= finder.max_chars for t in finder.texts)
    seen = "".join(finder.texts)
    for part in ("Quelloh", "Yilmaz", "Okafor", "Ferreira", "Petersen", "Dunkhorst"):
        assert part in seen, part


async def test_a_name_cut_at_a_chunk_boundary_is_found_in_the_overlap():
    size = 1000
    start = size - 3  # "Yilmaz" begins three characters before the first chunk ends
    head = "Containertausch\n"
    filler = ("Bitte tauschen. " * 100)[: start - len(head) - 1] + " "
    row = Row("boundary", filler + "Yilmaz ruft an.", ("Yilmaz",), model={"Yilmaz": "person"})
    finder = FakeSpanFinder(words=row.model, max_chars=size)
    outcome, feedback, finder = await build(row, finder)
    assert outcome == "done"
    assert finder.texts[0].endswith("Yil") and "Yilmaz" in finder.texts[1]
    assert not survives("Yilmaz", json.dumps(feedback.done, ensure_ascii=False))


async def test_more_text_than_the_model_pass_may_see_blocks_the_case():
    row = Row("too-long", FILLER * 300)  # 12,300 characters
    finder = FakeSpanFinder(max_chars=1000)  # more than 8 chunks
    outcome, feedback, finder = await build(row, finder)
    assert outcome == "blocked" and feedback.blocked == "too_long"
    assert feedback.done is None and finder.texts == []


async def test_the_span_finder_takes_one_chunk_whole_and_refuses_more():
    from alc.adapters.llm import MAX_BODY_CHARS
    from alc.adapters.spans import OpenAISpanFinder, _Span, _Spans

    class Model:
        configured = True
        seen = ""

        async def _parse(self, purpose, system, user, schema):
            Model.seen = user
            return _Spans(spans=[_Span(text="Yilmaz", kind="person")])

    finder = OpenAISpanFinder(Model())
    assert finder.max_chars == MAX_BODY_CHARS
    text = "x" * (MAX_BODY_CHARS - 6) + "Yilmaz"
    assert await finder.find(text) == [("Yilmaz", "person")]
    assert "Yilmaz" in Model.seen  # not cut
    with pytest.raises(ValueError):
        await finder.find(text + "!")


@pytest.mark.parametrize(
    "received,kept",
    [
        (datetime(2026, 12, 1, 8, 0, tzinfo=UTC), "2026-12-01T12:00:00+01:00"),
        (datetime(2026, 11, 30, 23, 30, tzinfo=UTC), "2026-12-01T12:00:00+01:00"),
        (datetime(2026, 6, 30, 22, 30, tzinfo=UTC), "2026-07-01T12:00:00+02:00"),
    ],
)
async def test_a_case_keeps_the_received_day_in_berlin_not_the_minute(received, kept):
    from alc.benchmark.harness import _mail
    from alc.domain.orders import berlin_date

    row = Row("received", "Bitte morgen tauschen.", received_at=received)
    outcome, feedback, _ = await build(row)
    assert outcome == "done"
    stored = feedback.done["pseudonymised_input"]["mail"]
    assert stored["received_at"] == kept
    # the replay reads the same Berlin day and weekday as the live agent did
    replayed = _mail(feedback.done["pseudonymised_input"]).received_at
    assert berlin_date(replayed) == berlin_date(received)


async def test_more_spans_than_one_answer_holds_are_asked_again_in_halves_not_dropped():
    """An answer over MAX_SPANS is never cut (review O10): the part is shown again in two
    halves; the names in both halves are replaced."""
    from alc.adapters.spans import MAX_SPANS, TooManySpans

    class Overflowing(FakeSpanFinder):
        async def find(self, text):
            found = await super().find(text)
            if len(text) > 1000:
                raise TooManySpans(MAX_SPANS + 1)
            return found

    body = "Bitte tauschen. " * 50 + "Yilmaz ruft an. " + "Bitte tauschen. " * 50 + "Okafor auch."
    row = Row(
        "overflow", body, ("Yilmaz", "Okafor"), model={"Yilmaz": "person", "Okafor": "person"}
    )
    outcome, feedback, finder = await build(row, Overflowing(words=row.model))
    assert outcome == "done", feedback.blocked
    assert len(finder.texts) > 1
    blob = json.dumps(feedback.done, ensure_ascii=False)
    assert not survives("Yilmaz", blob) and not survives("Okafor", blob)


async def test_an_answer_over_max_spans_that_cannot_be_split_blocks_the_case():
    from alc.adapters.spans import MAX_SPANS, TooManySpans

    class AlwaysOverflowing(FakeSpanFinder):
        async def find(self, text):
            await super().find(text)
            raise TooManySpans(MAX_SPANS + 1)

    outcome, feedback, _ = await build(
        Row("overflow-blocks", "Bitte tauschen."), AlwaysOverflowing()
    )
    assert outcome == "blocked" and feedback.blocked == "too_long" and feedback.done is None


async def test_the_span_finder_refuses_an_answer_over_max_spans():
    from alc.adapters.spans import MAX_SPANS, OpenAISpanFinder, TooManySpans, _Span, _Spans

    class Model:
        configured = True

        async def _parse(self, purpose, system, user, schema):
            return _Spans(spans=[_Span(text=f"N{i}", kind="person") for i in range(MAX_SPANS + 1)])

    with pytest.raises(TooManySpans):
        await OpenAISpanFinder(Model()).find("Bitte tauschen.")
