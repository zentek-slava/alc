# ruff: noqa: S311 - seeded generators for synthetic test data, not cryptography
"""Feedback Case pseudonymisation as a property (checklist A4, third review F1).

Generated synthetic cases (seeded, so every run sees the same ones) combine invented
people (also with surnames equal to generic words or to words the agent reads),
companies (also all-generic names, with and without their legal form), registered
numbers of one to ten digits in varied spellings, addresses, German sentence templates,
greetings, signatures, quoted chains, line breaks and hyphenation. For every case:

    either the case is blocked, or no registered value, in any normalised form, is
    left in anything stored.

This test's own check is independent of the pseudonymiser: plain folding and regular
expressions written here.

A second, fixed set of ordinary cases shows that usefulness does not collapse: few are
blocked, and dates, times, quantities, container sizes and real AVV codes survive.

Every name, company, address and number here is invented.
"""

from __future__ import annotations

import asyncio
import json
import random
import re
import unicodedata
from dataclasses import dataclass, field

import pytest

from alc.domain.feedback import Stage
from tests.test_pseudonymisation_table import Row, build

SEED = 20261203
N_CASES = 320

FIRST = ["Peter", "Anna", "Jörg", "Renée", "Mehmet", "Ewa", "Lars", "Ilse", "Tomasz", "Birte"]
# Surnames equal to generic words or to words the agent reads, and distinctive ones.
GENERIC_SURNAMES = ["Damm", "Hof", "Post", "West", "Bauer", "Sommer", "Winter", "Lager", "Nord"]
KEEP_SURNAMES = ["Freitag", "Holz", "Montag"]
DISTINCT_SURNAMES = [
    "Kranzberger",
    "Wolczyk",
    "Achterberg",
    "Großmann",
    "Koch",
    "Li",
    "Okonkwo",
    "Brümmelkamp",
    "Nguyen",
    "Østergaard",
]
COMPANIES = [
    "Logistik West AG", "Logistik West", "Bau Service Nord GmbH", "Nord Entsorgung GmbH",
    "Hof Recycling GmbH", "Kranzberger Tiefbau GmbH", "Achterberg & Söhne KG",
    "Quellbrück Containerdienst GmbH & Co. KG", "Transport Süd UG", "Wolczyk Bau",
]  # fmt: skip
STREETS = ["Am Hafen 5", "Birkenallee 9", "Kranzweg 12a", "Ostermoorstraße 3", "Im Wiesengrund 14"]
CITIES = ["Quellbrück", "Ostermoor", "Kranzfelde", "Heidewalde"]
CUES = ["Kunde", "Kundennummer", "Kd.-Nr.", "Servicepunkt", "Standort", "Nr.", "Auftrag"]
TEMPLATES = [
    "Rückfragen an {surname} (Polier).",
    "Bitte {first} {surname} anrufen.",
    "Herr {surname} meldet sich morgen.",
    "Hier ist die {company_core}, bitte Container tauschen.",
    "Wir, die {company}, bestellen eine Mulde.",
    "{cue} {number} Container tauschen.",
    "{cue} {number} bitte leeren.",
    "Bitte für {number_uncued} prüfen.",
    "Lieferung an {street}, {postcode} {city}.",
    "Die {surname_camel} hat angerufen.",
    "Bitte Herrn {surname_hyphen} anrufen.",
    "{surname}s Mulde steht im Hof hinten.",
]
GREETINGS = ["Hallo {first},", "Guten Tag Herr {surname},", "Sehr geehrte Frau {surname},", "Moin,"]
SIGNATURES = [
    "\n\nGruß\n{surname}",
    "\n\nMit freundlichen Grüßen\n{first} {surname}\nDisposition\n{company}",
    "\nViele Grüße, {first} {surname}",
    "\n\nMfG\n{first} {surname}\n{street}\n{postcode} {city}",
    "\n-- \n{first} {surname}\n{company}",
]
QUOTES = [
    "",
    "\n\nAm 12.03.2026 um 10:12 schrieb {first} {surname}:\n> Bitte bestätigen",
    "\n\nVon: {surname}, {first}\nGesendet: Montag, 3. März 2026 10:00\n> Mulde",
]


def _number_spellings(rng: random.Random, digits: str) -> str:
    if len(digits) < 4:
        return digits
    style = rng.choice(["plain", "pairs", "triples", "dash", "dots", "newline"])
    if style == "pairs":
        return " ".join(digits[i : i + 2] for i in range(0, len(digits), 2))
    if style == "triples":
        return " ".join(digits[i : i + 3] for i in range(0, len(digits), 3))
    if style == "dash":
        return digits[: len(digits) // 2] + "-" + digits[len(digits) // 2 :]
    if style == "dots":
        return ".".join(digits[i : i + 3] for i in range(0, len(digits), 3))
    if style == "newline":
        return digits[: len(digits) // 2] + "\n" + digits[len(digits) // 2 :]
    return digits


def _digits(rng: random.Random, n: int) -> str:
    return str(rng.randint(1, 9)) + "".join(str(rng.randint(0, 9)) for _ in range(n - 1))


def _core(company: str) -> str:
    return re.sub(r"\s*(?:GmbH & Co\. KG|GmbH|AG|KG|UG)\s*$", "", company)


@dataclass
class Case:
    row: Row
    surnames: list[str]
    firsts: list[str]
    companies: list[str]
    numbers: list[str]  # digits only
    streets: list[str]
    postcodes: list[str]
    cities: list[str]
    keep_words: set[str] = field(default_factory=set)


def generate(rng: random.Random, i: int) -> Case:
    pool = rng.choice([GENERIC_SURNAMES, KEEP_SURNAMES, DISTINCT_SURNAMES, DISTINCT_SURNAMES])
    surname, first = rng.choice(pool), rng.choice(FIRST)
    company = rng.choice(COMPANIES)
    customer = _digits(rng, rng.randint(1, 10))
    service_point = _digits(rng, rng.randint(1, 3))
    street, city = rng.choice(STREETS), rng.choice(CITIES)
    postcode = _digits(rng, 5)
    number = rng.choice([customer, service_point])
    values = {
        "first": first,
        "surname": surname,
        "company": company,
        "company_core": _core(company),
        "cue": rng.choice(CUES),
        "number": _number_spellings(rng, number),
        "number_uncued": _number_spellings(rng, customer) if len(customer) >= 4 else "Mulde",
        "street": street,
        "postcode": postcode,
        "city": city,
        "surname_camel": surname + "Bau",
        "surname_hyphen": surname[: len(surname) // 2]
        + "-\n"
        + surname[len(surname) // 2 :].lower()
        if len(surname) >= 6
        else surname,
    }
    templates = [t for t in TEMPLATES if surname.casefold() not in t.casefold()]
    sentences = rng.sample(templates, rng.randint(2, 5))
    if surname == "Hof":  # the template's own "im Hof" would be the common word
        sentences = [t for t in sentences if "im Hof" not in t] or [templates[0]]
    body = (
        (rng.choice(GREETINGS) + "\n" if rng.random() < 0.6 else "")
        + " ".join(sentences)
        + (rng.choice(SIGNATURES) if rng.random() < 0.8 else "")
        + rng.choice(QUOTES).replace("Montag", "Dienstag" if surname == "Montag" else "Montag")
    ).format(**values)
    model: dict[str, str] = {}
    roll = rng.random()
    if roll < 0.35:
        model[surname] = "person"
    elif roll < 0.5:
        model[_core(company)] = "company"
    row = Row(
        f"generated-{i}",
        body,
        sender=f"{first} {surname}",
        address=f"{first.lower()}.{surname.lower()}@kontor-{city.lower()}.example",
        entry={
            "customer_name": company,
            "customer_number": customer,
            "service_point": service_point,
            "location_name": _core(company),
            "location_street": street,
            "location_postcode": postcode,
            "location_city": city,
            "avv_code": "20 03 01",
        },
        draft={"location_address": f"{street}, {postcode} {city}", "location_name": _core(company)},
        model=model,
    )
    return Case(
        row, [surname], [first], [company], [customer, service_point], [street], [postcode], [city]
    )


# --- the invariant, checked independently -------------------------------------------------


def fold(text: str) -> str:
    text = re.sub(r"(?<=[^\W\d_])-[ \t]*\n[ \t>]*(?=[a-zäöüß])", "", text)
    text = text.casefold().replace("ß", "ss").replace("ø", "o")
    text = "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))
    return re.sub(r"(ae|oe|ue)", lambda m: m[0][0], text)


def words_form(text: str) -> str:
    return " " + " ".join(re.findall(r"[^\W_]+", fold(text))) + " "


LEGAL = {"gmbh", "ag", "kg", "ug", "co", "und"}
GENERIC = {w.casefold() for w in GENERIC_SURNAMES} | {
    "logistik",
    "bau",
    "service",
    "nord",
    "entsorgung",
    "recycling",
    "tiefbau",
    "transport",
    "sud",
    "sohne",
    "containerdienst",
}
KEEP = {w.casefold() for w in KEEP_SURNAMES}


def leaks(case: Case, stored: list[str]) -> list[str]:
    """Registered values still present in the stored strings (by this test's rules)."""
    found = []
    texts = [s for s in stored if s]
    forms = [words_form(s) for s in texts]
    camels = [words_form(re.sub(r"(?<=[a-zäöüß])(?=[A-ZÄÖÜ])", " ", s)) for s in texts]
    folded = [fold(s) for s in texts]

    def phrase(p: str) -> bool:
        p = words_form(p).strip()
        return bool(p) and any(f" {p} " in f or f" {p}s " in f for f in forms)

    for first, surname in zip(case.firsts, case.surnames, strict=True):
        if phrase(f"{first} {surname}"):
            found.append("person:full")
        s = words_form(surname).strip()
        if s in GENERIC or s in KEEP:
            # An ambiguous surname: the generator used it as a name only (never as the
            # common word), so it must be gone wherever it stood.
            if any(re.search(rf" {s}s? ", f) for f in forms):
                found.append("person:ambiguous")
        elif len(s) >= 5:
            if any(s in f.replace(" ", "") for f in forms):
                found.append("person:surname")
        elif any(re.search(rf" {s}s? ", f) for f in forms + camels):
            found.append("person:short")
    for company in case.companies:
        words = [w for w in words_form(company).split() if w not in LEGAL]
        if phrase(company) or (len(words) >= 2 and phrase(" ".join(words))):
            found.append("company:phrase")
        for w in words:
            if w not in GENERIC and len(w) >= 5 and any(w in f.replace(" ", "") for f in forms):
                found.append("company:word")
    for street in case.streets:
        for w in words_form(street).split():
            if len(w) >= 5 and w not in {"strasse"} and any(w in f for f in forms):
                found.append("street")
    for city in case.cities:
        if phrase(city):
            found.append("city")
    gap = r"[\s./\-_>]{0,3}"
    for number in case.numbers + case.postcodes:
        rx = gap.join(number)
        for f in folded:
            for m in re.finditer(rf"(?<![\w]){rx}(?![\w])", f):
                cued = re.search(
                    r"(?:kunde\w*|kd\.?-?nr\.?|servicepunkt|standort|nr\.?|auftrag)[\s:.#-]*$",
                    f[max(0, m.start() - 20) : m.start()],
                )
                if len(number) >= 4 or cued:
                    found.append(f"number:{len(number)}")
                elif len(number) == 3 and not re.match(
                    rf"{rx}\s*(?:uhr|cbm|m³|l\b|x\b|container|mulden?|tonnen?|stuck)",
                    f[m.start() :],
                ):
                    found.append("number:3")
    return found


def _stored(feedback) -> list[str]:
    def strings(v):
        if isinstance(v, str):
            return [v]
        if isinstance(v, dict):
            return [s for k, x in v.items() for s in (*strings(k), *strings(x))]
        if isinstance(v, list | tuple):
            return [s for x in v for s in strings(x)]
        return []

    return strings(feedback.done)


def _run(row: Row):
    return asyncio.run(build(row))


@pytest.fixture(scope="module")
def generated():
    rng = random.Random(SEED)
    cases = [generate(rng, i) for i in range(N_CASES)]
    return [(case, *_run(case.row)[:2]) for case in cases]


def test_the_generated_set_is_large_and_varied(generated):
    assert len(generated) >= 300
    surnames = {c.surnames[0] for c, _, _ in generated}
    assert set(GENERIC_SURNAMES) & surnames and set(KEEP_SURNAMES) & surnames
    assert {len(n) for c, _, _ in generated for n in c.numbers} >= set(range(1, 11))


def test_every_generated_case_is_blocked_or_keeps_no_registered_value(generated):
    failures = []
    for case, outcome, feedback in generated:
        if outcome == "blocked":
            assert feedback.done is None
            continue
        assert outcome == "done", (case.row.id, feedback.blocked)
        found = leaks(case, _stored(feedback))
        if found:
            failures.append((case.row.id, found, case.row.body))
    assert not failures, failures[:5]


def test_the_generated_set_is_not_simply_blocked(generated):
    """The invariant holds because values are replaced, not because everything blocks."""
    done = sum(outcome == "done" for _, outcome, _ in generated)
    assert done / len(generated) >= 0.5, done


# --- usefulness: ordinary cases ---------------------------------------------------------

ORDINARY_SURNAMES = [
    "Kranzberger",
    "Wolczyk",
    "Achterberg",
    "Lindqvorst",
    "Okonkwo",
    "Brümmelkamp",
    "Tessendorf",
    "Quandtmeyer",
]
ORDINARY_COMPANIES = [
    "Kranzberger Tiefbau GmbH",
    "Achterberg & Söhne KG",
    "Wolczyk Bau GmbH",
    "Quellbrück Containerdienst GmbH",
]
ORDINARY_BODIES = [
    "Bitte am 12.12.2026 um 10:00 Uhr die 7 m³ Absetzmulde tauschen. Abfall: AVV 17 09 04.",
    "Wir brauchen nächsten Dienstag 2 Container 10 cbm für Bauschutt, AVV 17 01 07.",
    "Die Mulde ist voll, bitte am Freitag ab 7:30 Uhr abholen. KW 50 wäre auch gut.",
    "Bitte 3 x 7 cbm Baumischabfall (17 09 04) am 03.12. stellen, Zufahrt über Tor 2.",
    "Abholung Montag, 14. Dezember 2026, zwischen 8 und 12 Uhr. 1.100 l Tonne leeren.",
    "Kundennummer {customer}: bitte den 20 m³ Abrollcontainer Holz am 15.12. wechseln.",
    "Servicepunkt {service_point}: Container tauschen, gerne am 9.12. vormittags.",
    "Wir hätten gerne eine weitere Mulde 5 m³ für Grünschnitt, Lieferung KW 51.",
]
ORDINARY_KEPT = [
    "12.12.2026",
    "10:00 Uhr",
    "7 m³",
    "AVV 17 09 04",
    "2 Container 10 cbm",
    "17 01 07",
    "7:30 Uhr",
    "KW 50",
    "3 x 7 cbm",
    "17 09 04",
    "03.12.",
    "14. Dezember 2026",
    "1.100 l",
    "20 m³",
    "15.12.",
    "9.12.",
    "5 m³",
    "KW 51",
]
# Accepted share of ordinary cases blocked. Ordinary cases carry no ambiguous name and
# no registered number in a date's or quantity's shape, so a block among them is a
# false alarm; one in ten would still leave the Benchmark useful, any more would not.
ORDINARY_BLOCK_RATE_MAX = 0.10


def ordinary(rng: random.Random, i: int) -> Row:
    surname, first = rng.choice(ORDINARY_SURNAMES), rng.choice(FIRST)
    company = rng.choice(ORDINARY_COMPANIES)
    customer, service_point = _digits(rng, 6), _digits(rng, rng.randint(1, 2))
    body = (
        rng.choice(["Hallo,\n", "Guten Tag,\n", ""])
        + rng.choice(ORDINARY_BODIES).format(customer=customer, service_point=service_point)
        + rng.choice(
            [
                "\n\nGruß\n{first} {surname}",
                "\n\nMit freundlichen Grüßen\n{first} {surname}\n{company}\nTel. 030 1234567",
                "",
            ]
        )
    ).format(first=first, surname=surname, company=company)
    return Row(
        f"ordinary-{i}",
        body,
        sender=f"{first} {surname}",
        address=f"{surname.lower()}@kontor.example",
        entry={
            "customer_name": company,
            "customer_number": customer,
            "service_point": service_point,
        },
    )


@pytest.fixture(scope="module")
def ordinary_cases():
    rng = random.Random(SEED + 1)
    rows = [ordinary(rng, i) for i in range(48)]
    return [(row, *_run(row)[:2]) for row in rows]


def test_ordinary_cases_are_rarely_blocked_and_stay_readable(ordinary_cases):
    assert len(ordinary_cases) >= 40
    blocked = [r.id for r, outcome, _ in ordinary_cases if outcome == "blocked"]
    rate = len(blocked) / len(ordinary_cases)
    print(f"ordinary block rate: {len(blocked)}/{len(ordinary_cases)} = {rate:.1%}")
    assert rate <= ORDINARY_BLOCK_RATE_MAX, blocked
    for row, outcome, feedback in ordinary_cases:
        if outcome != "done":
            continue
        body = feedback.done["pseudonymised_input"]["mail"]["body"]
        for kept in ORDINARY_KEPT:
            if kept in row.body:
                assert kept in body, (row.id, kept)


# Ordinary cases whose registered values are generic words (a Sender named Hof, Damm,
# Post or Freitag; a Location in the town Halle or Hof, in the street "Am Damm"), while
# the mail uses the same words as common words ("in der Halle", "auf dem Hof", "am
# Freitag"). The common word must stay readable and must not block the case.
GENERIC_SENDERS = ["Hof", "Damm", "Post", "Freitag", "Winter"]
GENERIC_TOWNS = ["Halle", "Hof"]
GENERIC_STREETS = ["Am Damm 5", "Am Ring 12", "Ostermoorstraße 3"]
GENERIC_BODIES = [
    "Die Mulde steht hinten auf dem Hof, bitte am Freitag tauschen.",
    "Bitte den Container in der Halle abholen, die Zufahrt ist über den Hof.",
    "Am Freitag ab 7:30 Uhr ist die Halle offen, bitte 7 m³ Absetzmulde stellen.",
    "Der Abrollcontainer im Hof ist voll. Abholung bitte am Freitag, 12.12.2026.",
    "Wir brauchen für die Halle eine weitere Mulde 5 m³, Lieferung am Freitag.",
    "Bitte die Tonne auf dem Hof leeren, die Post kommt erst mittags.",
    "Die Mulde steht in der großen Halle, bitte am 15.12. wechseln.",
    "Am Freitag passt es gut, die Einfahrt am Hof ist frei.",
]
GENERIC_KEPT = ["auf dem Hof", "in der Halle", "am Freitag", "Am Freitag", "die Halle", "im Hof"]


def ordinary_generic(rng: random.Random, i: int) -> Row:
    surname, first = rng.choice(GENERIC_SENDERS), rng.choice(FIRST)
    town, street = rng.choice(GENERIC_TOWNS), rng.choice(GENERIC_STREETS)
    body = (
        rng.choice(["Hallo,\n", "Guten Tag,\n", ""])
        + rng.choice(GENERIC_BODIES)
        + rng.choice(["\n\nGruß\n{first} {surname}", "\n\nViele Grüße, {first} {surname}", ""])
    ).format(first=first, surname=surname)
    return Row(
        f"ordinary-generic-{i}",
        body,
        sender=f"{first} {surname}",
        address=f"{first.lower()}@kontor.example",
        entry={
            "customer_name": rng.choice(ORDINARY_COMPANIES),
            "customer_number": _digits(rng, 6),
            "service_point": _digits(rng, rng.randint(1, 2)),
            "location_street": street,
            "location_postcode": _digits(rng, 5),
            "location_city": town,
        },
        draft={"location_address": f"{street}, 80999 {town}"},
    )


@pytest.fixture(scope="module")
def ordinary_generic_cases():
    rng = random.Random(SEED + 2)
    rows = [ordinary_generic(rng, i) for i in range(48)]
    return [(row, *_run(row)[:2]) for row in rows]


def test_common_words_equal_to_registered_generic_words_rarely_block(
    ordinary_cases, ordinary_generic_cases
):
    blocked = [r.id for r, outcome, _ in ordinary_generic_cases if outcome == "blocked"]
    rate = len(blocked) / len(ordinary_generic_cases)
    every = [
        r.id for r, outcome, _ in ordinary_cases + ordinary_generic_cases if outcome == "blocked"
    ]
    total = len(ordinary_cases) + len(ordinary_generic_cases)
    print(
        f"ordinary generic-word block rate: {len(blocked)}/{len(ordinary_generic_cases)}"
        f" = {rate:.1%}; all ordinary: {len(every)}/{total} = {len(every) / total:.1%}"
    )
    assert rate <= ORDINARY_BLOCK_RATE_MAX, blocked
    for row, outcome, feedback in ordinary_generic_cases:
        if outcome != "done":
            continue
        body = feedback.done["pseudonymised_input"]["mail"]["body"]
        for kept in GENERIC_KEPT:
            if kept in row.body:
                assert kept in body, (row.id, kept, body)


def test_reply_interpretation_cases_register_the_draft_location_too():
    row = Row(
        "reply-street",
        "Ja, wie immer an Ostermoorstraße 3 in Ostermoor.",
        ("Ostermoor",),
        stage=Stage.REPLY_INTERPRETATION,
        entry={"location_street": "Ostermoorstraße 3", "location_city": "Ostermoor"},
        draft={"location_address": "Ostermoorstraße 3, 80999 Ostermoor"},
    )
    outcome, feedback, _ = _run(row)
    assert outcome == "done"
    assert "ostermoor" not in json.dumps(feedback.done, ensure_ascii=False).casefold()
