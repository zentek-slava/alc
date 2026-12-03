# ruff: noqa: S311 - seeded generators for synthetic test data, not cryptography
"""The acceptance criterion of the Feedback Case verifier (checklist A4, fourth review):
a mutation property test.

Seeded synthetic cases register a person, an e-mail address, a company, a street, a
town, a postcode, a customer number, a service point and a phone number, and write every
one of them into the mail through mutations, alone and combined. The value shapes: a
person with a distinctive, short or generic surname; a company of a distinctive word
and a trade, of generic words only, or of a distinctive word and several generic ones
("Wiesel Bau Service Nord GmbH"); a street with a distinctive or a generic name; a town
of one distinctive or generic word, "Bad" and a word, or a generic head with an
addition ("Halle (Saale)", "Hof/Saale", "Halle an der Quell"); a customer number of
digits (also with leading zeros) or an id with letters or a slash ("S-502", "K4711",
"L 815", "47/11"). The mutations:

    as registered; lower or upper case; joined without spaces; camel-joined;
    hyphenated; split by a line break or a space inside a word at a morpheme boundary;
    letters glued directly before or after; a cue glued before a number; separators
    between digits; leading zeros dropped; the house number dropped; the legal form
    dropped; umlauts respelled (ä as ae or a, ß as ss); and for an e-mail address the
    "(at)" spelling, the local part or the domain alone; a run of two or more of a
    company's words that is not the whole name; a town's head without its addition;
    an id's digits alone, also after a cue compound ("Standortnummer 502").

The pseudonymiser runs as the worker runs it (register, run, model pass, run, verify),
with **no model spans**: the guarantee must not depend on the model. For every case:

    either the verifier blocks the case, or the stored text holds no registered variant
    outside this case's placeholders.

"Registered variant" is defined here, by this file's own normalisation and threshold
(the rule docs/compliance/checklist.md states):

- every variant of five or more letters or digits (the whole value; a person's full
  name; the company with and without its legal form and every run of two or more of
  its words; the street with and without its
  house number; a multi-word town and each word of a town's addition; a distinctive
  name word; an id with its letters and separators; the e-mail address, its
  local part and its domain; a number's or postcode's significant digits; a phone
  number's digits) as a substring of the squeezed text (case-folded, diacritics and
  umlaut spellings folded, everything but letters and digits removed), at no boundary;
- a shorter distinctive word as a whole word (also at a capital inside a compound);
- a town that is one generic word or has a generic head ("Halle", "Halle (Saale)"),
  written where it is the name (not after an article, not joined by a hyphen), as a
  whole word;
- a person's surname equal to a generic word ("Damm", "Hof"), written as a name, as a
  capitalised whole word not joined by a hyphen;
- a number of three or four significant digits as a digit run with up to three
  separators between the digits, not inside a longer digit run (letters glued count);
  one or two digits directly after an identifier cue; for an id with letters, the
  same for its digits alone.

What falls outside these definitions is a documented limit (a short word glued into a
compound, an ambiguous surname in lower case, a one- or two-digit number without a cue).
Every name, company, address and number here is invented.
"""

from __future__ import annotations

import random
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field

import pytest

from alc.domain.pseudonymise import Pseudonymiser

SEED = 20261204
N_CASES = 400
LONG = 5  # this file's threshold: a variant this long is searched as a substring

# --- invented values, built from known parts (so a word can be split where it joins) ---

FIRSTS = ["Jörg", "Renée", "Björn", "Ewa", "Mehmet", "Ilse", "Tomasz", "Birte", "Søren", "Lars"]
SURNAME_HEADS = ["Brümmel", "Kranz", "Achter", "Quast", "Lind", "Heide", "Groß", "Kühne", "Oster"]
SURNAME_TAILS = ["kamp", "berger", "mann", "meier", "hagen", "bruch", "feld", "rath", "holt"]
SHORT_SURNAMES = ["Koch", "Wolf", "Kurz"]
AMBIGUOUS_SURNAMES = ["Damm", "Hof", "Post"]
COMPANY_HEADS = ["Quell", "Wiesel", "Kranich", "Möller", "Tannen", "Silber", "Eschen"]
COMPANY_TAILS = ["brück", "hof", "stein", "berg", "werth", "au"]
TRADES = ["Tiefbau", "Entsorgung", "Containerdienst", "Recycling", "Bau"]
LEGAL = ["GmbH", "AG", "KG", "GmbH & Co. KG", "UG"]
GENERIC_COMPANIES = [  # every word generic
    (["Bau", "Service", "Nord"], "GmbH"),
    (["Logistik", "West"], "AG"),
    (["Transport", "Süd"], "UG"),
    (["Entsorgung", "Ost"], "GmbH"),
]
STREET_HEADS = ["Oster", "Wiesen", "Kranz", "Möwen", "Birken", "Quell", "Sonnen"]
STREET_TAILS = ["straße", "weg", "allee", "ring", "damm"]
GENERIC_STREETS = [["Am", "Damm"], ["Am", "Ring"], ["Im", "Hof"], ["An", "der", "Post"]]
TOWN_HEADS = ["Quell", "Oster", "Kranz", "Heide", "Wiesen", "Möwen"]
TOWN_TAILS = ["brück", "moor", "felde", "walde", "stedt", "hausen"]
GENERIC_TOWNS = ["Halle", "Hof"]
TOWN_ADDITIONS = ["(Saale)", "/Saale", "an der Quell", "(Oster)"]  # "Halle (Saale)"
ID_PREFIXES = ["S-", "K", "SP-", "L "]  # ids with letters: "S-502", "K4711", "L 815"


@dataclass
class Value:
    kind: str
    words: list[list[str]]  # each word as its parts (morphemes), joined without a gap
    legal: str = ""  # companies
    house: str = ""  # streets
    addition: str = ""  # towns: "(Saale)", "/Saale", "an der Quell"
    generic: bool = False  # every word generic (companies, streets, towns)
    ambiguous: bool = False  # a person's surname equal to a generic word

    def text(self) -> str:
        out = " ".join("".join(w) for w in self.words)
        if self.house:
            out += " " + self.house
        if self.legal:
            out += " " + self.legal
        if self.addition:
            out += ("" if self.addition.startswith("/") else " ") + self.addition
        return out


def _person(rng) -> tuple[Value, str, str]:
    first = rng.choice(FIRSTS)
    roll = rng.random()
    if roll < 0.2:
        surname, ambiguous = [rng.choice(AMBIGUOUS_SURNAMES)], True
    elif roll < 0.35:
        surname, ambiguous = [rng.choice(SHORT_SURNAMES)], False
    else:
        surname, ambiguous = [rng.choice(SURNAME_HEADS), rng.choice(SURNAME_TAILS)], False
    return Value("person", [[first], surname], ambiguous=ambiguous), first, "".join(surname)


def _company(rng) -> Value:
    roll = rng.random()
    if roll < 0.3:
        words, legal = rng.choice(GENERIC_COMPANIES)
        return Value("company", [[w] for w in words], legal=legal, generic=True)
    head = [rng.choice(COMPANY_HEADS), rng.choice(COMPANY_TAILS)]
    if roll < 0.5:  # a distinctive word and several generic ones: "Wiesel Bau Service Nord"
        words, _ = rng.choice(GENERIC_COMPANIES)
        return Value("company", [head] + [[w] for w in words], legal=rng.choice(LEGAL))
    return Value("company", [head, [rng.choice(TRADES)]], legal=rng.choice(LEGAL))


def _street(rng) -> Value:
    house = str(rng.randint(1, 99)) + rng.choice(["", "", "a"])
    if rng.random() < 0.3:
        return Value(
            "street", [[w] for w in rng.choice(GENERIC_STREETS)], house=house, generic=True
        )
    return Value("street", [[rng.choice(STREET_HEADS), rng.choice(STREET_TAILS)]], house=house)


def _town(rng) -> Value:
    roll = rng.random()
    if roll < 0.15:
        return Value("town", [[rng.choice(GENERIC_TOWNS)]], generic=True)
    if roll < 0.3:  # a generic head with an addition: "Halle (Saale)", "Hof/Saale"
        return Value(
            "town", [[rng.choice(GENERIC_TOWNS)]], generic=True, addition=rng.choice(TOWN_ADDITIONS)
        )
    if roll < 0.4:
        return Value("town", [["Bad"], [rng.choice(TOWN_HEADS), rng.choice(TOWN_TAILS)]])
    return Value("town", [[rng.choice(TOWN_HEADS), rng.choice(TOWN_TAILS)]])


def _significant(number: str) -> str:
    """The digits of a registered number, leading zeros dropped ("S-0502" -> "502")."""
    digits = re.sub(r"\D", "", number)
    return digits.lstrip("0") or digits


def _digits(rng, n: int) -> str:
    return str(rng.randint(1, 9)) + "".join(str(rng.randint(0, 9)) for _ in range(n - 1))


# --- mutations -----------------------------------------------------------------------------

WORD_MUTATIONS = [
    "lower", "upper", "joined", "camel", "hyphen", "split", "glue_before", "glue_after", "umlaut",
]  # fmt: skip
NUMBER_MUTATIONS = [
    "digit_sep", "glue_before", "glue_after", "cue_glued", "zeros_dropped", "digits_only",
]  # fmt: skip
MUTATIONS = {
    "person": WORD_MUTATIONS,
    "company": [*WORD_MUTATIONS, "no_legal_form", "partial_run"],
    "street": [*WORD_MUTATIONS, "no_house_number"],
    "town": [*WORD_MUTATIONS, "head_only"],
    "postcode": ["digit_sep", "glue_before", "glue_after", "zeros_dropped"],
    "number": NUMBER_MUTATIONS,
    "service_point": ["digit_sep", "cue_glued"],
    "email": ["lower", "upper", "at_spelled", "local_only", "domain_only", "glue_before"],
    "phone": ["digit_sep", "glue_before", "joined"],
}
GLUE_BEFORE = ["x", "Ab", "ver", "Z"]
GLUE_AFTER = ["er", "x", "haus", "s"]
SEPARATORS = [" ", "-", ".", "\n", "/", "  ", " - "]


def _respell(text: str, rng) -> str:
    style = rng.choice(["ae", "a"])
    table = {"ä": "ae", "ö": "oe", "ü": "ue", "Ä": "Ae", "Ö": "Oe", "Ü": "Ue"}
    if style == "a":
        table = {"ä": "a", "ö": "o", "ü": "u", "Ä": "A", "Ö": "O", "Ü": "U"}
    table |= {"ß": "ss", "ø": "o" if style == "a" else "oe", "é": "e"}
    return "".join(table.get(c, c) for c in text)


def mutate_words(v: Value, chosen: list[str], rng) -> str:
    words = [list(w) for w in v.words]
    if "partial_run" in chosen and len(words) >= 3:
        i = rng.randrange(0, len(words) - 1)
        j = rng.randrange(i + 1, min(len(words), i + 3))
        if (i, j) == (0, len(words) - 1):
            i += 1
        words = words[i : j + 1]  # a run of two or more of its words, not the whole name
    legal = "" if {"no_legal_form", "partial_run"} & set(chosen) else v.legal
    house = "" if "no_house_number" in chosen else v.house
    if "split" in chosen:
        options = [(i, k) for i, w in enumerate(words) for k in range(1, len(w))]
        if options:
            i, k = rng.choice(options)
            words[i][k] = rng.choice([" ", "\n"]) + words[i][k]
    flat = ["".join(w) for w in words]
    if "camel" in chosen:
        body = "".join(w[:1].upper() + w[1:] for w in flat)
    elif "joined" in chosen:
        body = flat[0] + "".join(w.lower() for w in flat[1:])
    elif "hyphen" in chosen:
        body = "-".join(flat)
    else:
        body = " ".join(flat)
    if house:
        body += ("" if "joined" in chosen or "camel" in chosen else " ") + house
    if legal:
        body += " " + legal
    if v.addition and "head_only" not in chosen:
        body += ("" if v.addition.startswith("/") else " ") + v.addition
    if "lower" in chosen:
        body = body.lower()
    elif "upper" in chosen:
        body = body.upper()
    if "umlaut" in chosen:
        body = _respell(body, rng)
    if "glue_before" in chosen:
        body = rng.choice(GLUE_BEFORE) + body
    if "glue_after" in chosen:
        body = body + rng.choice(GLUE_AFTER)
    return body


def _separate(digits: str, rng) -> str:
    out = digits[0]
    for d in digits[1:]:
        out += (rng.choice(SEPARATORS) if rng.random() < 0.4 else "") + d
    return out


def mutate_number(digits: str, registered: str, chosen: list[str], rng, cue: str) -> str:
    body = digits if {"zeros_dropped", "digits_only"} & set(chosen) else registered
    if "digits_only" in chosen and rng.random() < 0.5:
        cue = rng.choice(["Standortnummer", "Kundennummer", "Standort"])  # cue compounds
    if "digit_sep" in chosen:
        body = _separate(body, rng)
    if "glue_after" in chosen:
        body += rng.choice(GLUE_AFTER)
    if "cue_glued" in chosen:
        return rng.choice(["KdNr", "SP", "Kunde", "Nr.", "K"]) + body
    if "glue_before" in chosen:
        return rng.choice(GLUE_BEFORE) + body
    return f"{cue} {body}"


# --- one generated case ----------------------------------------------------------------------


@dataclass
class Case:
    values: dict[str, Value | str]
    texts: list[str]
    mutations: dict[str, list[str]] = field(default_factory=dict)
    numbers: dict[str, str] = field(default_factory=dict)  # kind -> registered digits
    first: str = ""
    surname: str = ""
    email: str = ""
    phone: str = ""


def _choose(kind: str, rng) -> list[str]:
    options = MUTATIONS[kind]
    roll = rng.random()
    if roll < 0.12:
        return []  # as registered
    n = 1 if roll < 0.6 else rng.randint(2, 3)
    chosen = rng.sample(options, min(n, len(options)))
    # one joining style, one case style at a time
    for group in (("joined", "camel", "hyphen"), ("lower", "upper")):
        kept = [m for m in chosen if m in group][:1]
        chosen = [m for m in chosen if m not in group or m in kept]
    return chosen


def generate(rng: random.Random) -> Case:
    person, first, surname = _person(rng)
    company, street, town = _company(rng), _street(rng), _town(rng)
    postcode = rng.choice(["0", ""]) + _digits(rng, 5 if True else 4)
    postcode = postcode[:5]
    number = rng.choice(["", "", "00"]) + _digits(rng, rng.randint(3, 9))
    if rng.random() < 0.35:  # an id with letters or a separator: "S-502", "K4711", "47/11"
        n = _digits(rng, rng.randint(3, 4))
        number = rng.choice([*[x + n for x in ID_PREFIXES], n[:2] + "/" + n[2:]])
    service_point = _digits(rng, rng.randint(1, 2))
    town_word = "".join(town.words[-1]).lower()
    email = f"{first.lower()}.{surname.lower()}@kontor-{town_word}.example"
    email = _respell(email, random.Random(0)) if not email.isascii() else email
    phone = "0" + _digits(rng, rng.randint(2, 4)) + " " + _digits(rng, rng.randint(6, 8))
    case = Case(
        {"person": person, "company": company, "street": street, "town": town},
        [],
        numbers={"postcode": postcode, "number": number, "service_point": service_point},
        first=first,
        surname=surname,
        email=email,
        phone=phone,
    )
    m = {kind: _choose(kind, rng) for kind in MUTATIONS}
    case.mutations = m
    surname_value = Value("person", [person.words[-1]], ambiguous=person.ambiguous)
    written = {
        "person": mutate_words(person, m["person"], rng),
        "surname": mutate_words(surname_value, m["person"], rng),
        "company": mutate_words(company, m["company"], rng),
        "street": mutate_words(street, m["street"], rng),
        "town": mutate_words(town, m["town"], rng),
        "postcode": mutate_number(postcode.lstrip("0"), postcode, m["postcode"], rng, "PLZ"),
        "number": mutate_number(_significant(number), number, m["number"], rng, "Kundennummer"),
        "service_point": mutate_number(
            service_point, service_point, m["service_point"], rng, "Servicepunkt"
        ),
    }
    em = email
    if "local_only" in m["email"]:
        em = email.split("@")[0]
    elif "domain_only" in m["email"]:
        em = email.split("@")[1]
    elif "at_spelled" in m["email"]:
        em = email.replace("@", rng.choice([" (at) ", "[at]", " at "]))
    if "upper" in m["email"]:
        em = em.upper()
    if "glue_before" in m["email"]:
        em = rng.choice(GLUE_BEFORE) + em
    ph = phone
    if "digit_sep" in m["phone"]:
        ph = _separate(phone.replace(" ", ""), rng)
    if "joined" in m["phone"]:
        ph = ph.replace(" ", "")
    if "glue_before" in m["phone"]:
        ph = rng.choice(["Tel", "x", "Mobil"]) + ph
    body = (
        f"Hallo,\nhier {written['person']}. Herr {written['surname']} hat die Mulde bestellt.\n"
        f"Wir, Firma {written['company']}, bitten um Tausch an der Baustelle "
        f"{written['street']} in {written['town']}, {written['postcode']}.\n"
        f"Bitte {written['number']} prüfen, {written['service_point']} leeren.\n"
        f"Rückfragen an {em} oder {ph}.\n\n"
        f"Mit freundlichen Grüßen\n{first} {surname}\nTel. {phone}"
    )
    case.texts = [f"Containertausch {written['company']}", body]
    return case


def run_case(case: Case, seed: int):
    p = Pseudonymiser(random.Random(seed))
    person, company = case.values["person"], case.values["company"]
    street, town = case.values["street"], case.values["town"]
    p.person(person.text())
    p.email(case.email)
    p.company(company.text())
    p.number(case.numbers["number"])
    p.number(case.numbers["service_point"])
    p.street(street.text())
    p.postcode(case.numbers["postcode"])
    p.city(town.text())
    seen = "\n".join(t for t in p.run(case.texts) if t)
    p.add_spans([], seen)  # no model spans: the guarantee may not depend on the model
    out = [t or "" for t in p.run(case.texts)]
    return p, out, p.verify(out)


# --- the invariant, checked by this file's own rules --------------------------------------------


def squeeze(text: str, drop: bool) -> tuple[str, list[int]]:
    """Letters and digits only, case-folded, accents dropped; umlauts as ae/oe/ue, or
    as a/o/u (drop). Returns the squeezed text and each character's source index."""
    out: list[str] = []
    where: list[int] = []
    for i, c in enumerate(text):
        c = c.casefold().replace("ß", "ss")
        if not drop:
            c = c.replace("ä", "ae").replace("ö", "oe").replace("ü", "ue").replace("ø", "oe")
        c = c.replace("ø", "o")
        c = "".join(x for x in unicodedata.normalize("NFKD", c) if not unicodedata.combining(x))
        for x in c:
            if x.isalnum():
                out.append(x)
                where.append(i)
    return "".join(out), where


def words_of(text: str, camel: bool = False) -> list[str]:
    if camel:
        text = re.sub(r"(?<=[a-zäöüß])(?=[A-ZÄÖÜ])", " ", text)
    return [squeeze(w, True)[0] for w in re.findall(r"[^\W_]+", text)]


def placeholder_spans(text: str, placeholders: set[str]) -> list[tuple[int, int]]:
    spans = []
    for ph in placeholders:
        if not ph.strip():
            continue
        rx = rf"(?<!\d){re.escape(ph)}(?!\d)" if ph[0].isdigit() else re.escape(ph)
        spans += [m.span() for m in re.finditer(rx, text, re.IGNORECASE)]
    return spans


def substring_leak(variant: str, text: str, spans: list[tuple[int, int]]) -> bool:
    for drop in (False, True):
        sq, where = squeeze(text, drop)
        v = squeeze(variant, drop)[0]
        if len(v) < 2:
            continue
        covered = [False] * len(sq)
        for a, b in spans:
            for k, src in enumerate(where):
                if a <= src < b:
                    covered[k] = True
        # placeholders side by side: the characters between them are not letters/digits
        start = sq.find(v)
        while start >= 0:
            if not all(covered[start : start + len(v)]):
                return True
            start = sq.find(v, start + 1)
    return False


def whole_word_leak(word: str, text: str, ending: bool = True) -> bool:
    w = squeeze(word, True)[0]
    endings = {w, w + "s", w + "es", w + "n", w + "en"} if ending else {w}
    return any(x in endings for x in words_of(text) + words_of(text, camel=True))


def number_run_leak(significant: str, text: str, spans, cue_only: bool) -> bool:
    ascii_text = "".join(
        str(unicodedata.decimal(c)) if c.isdecimal() and not c.isascii() else c for c in text
    )
    sep = r"[ \t\n.,/\-_>]{0,3}"
    rx = rf"(?<!\d)(?:0{sep})*" + sep.join(significant) + r"(?!\d)"
    for m in re.finditer(rx, ascii_text):
        a, b = m.span()
        if any(pa <= a and b <= pb for pa, pb in spans):
            continue
        before = ascii_text[max(0, a - 20) : a]
        cued = re.search(
            r"(?:kunde\w*|kdnr|kd\.?-?nr\.?|servicepunkt|sp|nr\.?|standort|plz)[\s:.#-]*$",
            before,
            re.IGNORECASE,
        )
        if not cue_only or cued:
            return True
    return False


def leaks(case: Case, p: Pseudonymiser, stored: list[str]) -> list[str]:
    found = []
    text = "\n⁣\n".join(stored)  # an invisible barrier between the stored strings
    spans = placeholder_spans(text, p.placeholders)
    person, company = case.values["person"], case.values["company"]
    street, town = case.values["street"], case.values["town"]

    def sub(label: str, variant: str) -> None:
        if len(squeeze(variant, True)[0]) >= LONG and substring_leak(variant, text, spans):
            found.append(label)

    # person
    sub("person:full", f"{case.first} {case.surname}")
    for label, word in (("person:first", case.first), ("person:surname", case.surname)):
        if person.ambiguous and word == case.surname:
            for m in re.finditer(rf"(?<![\w-]){re.escape(word)}s?(?![\w-])", text):
                if m[0][:1].isupper():
                    found.append("person:ambiguous")
        elif len(squeeze(word, True)[0]) >= LONG:
            sub(label, word)
        elif whole_word_leak(word, text):
            found.append(label + ":short")
    # company
    core = " ".join("".join(w) for w in company.words)
    sub("company:full", company.text())
    sub("company:core", core)
    flat = ["".join(w) for w in company.words]
    for i in range(len(flat)):
        for j in range(i + 1, len(flat)):
            sub("company:run", " ".join(flat[i : j + 1]))  # every run of two or more words
    generic_words = {w for words, _ in GENERIC_COMPANIES for w in words}
    for w in company.words:
        word = "".join(w)
        if not company.generic and word not in TRADES and word not in generic_words:
            sub("company:word", word)
    # street
    sub("street:full", street.text())
    sub("street:name", " ".join("".join(w) for w in street.words))
    if not street.generic:
        sub("street:word", "".join(street.words[0]))
    # town
    town_text = "".join(town.words[0])
    if town.addition:
        sub("town:full", town.text())
        for word in re.findall(r"[^\W_]+", town.addition):
            if word not in ("an", "der"):
                sub("town:addition", word)
    if town.generic:
        # where it is the name: not after an article, not joined by a hyphen (limits)
        for m in re.finditer(rf"(?<![\w-]){re.escape(town_text)}(?![\w-])", text, re.I):
            if not re.search(
                r"\b(?:der|die|das|dem|den|im|am|zum|zur)\s+$", text[: m.start()], re.I
            ):
                found.append("town:generic")
    else:
        sub("town:full", town_text)
        last = "".join(town.words[-1])
        sub("town:word", last)
        if len(town.words) > 1 and whole_word_leak("Bad", text, ending=False):
            found.append("town:short")
    # e-mail
    local, _, domain = case.email.partition("@")
    for label, variant in (("email:full", case.email), ("email:local", local)):
        sub(label, variant)
    sub("email:domain", domain)
    sub("email:label", domain.split(".")[0])
    # numbers
    for kind, registered in case.numbers.items():
        significant = _significant(registered)
        if not registered.isdigit():
            sub(f"{kind}:id", registered)  # the whole id, separators and letters too
        if len(significant) >= LONG:
            sub(f"{kind}:digits", significant)
        elif len(significant) >= 3:
            if number_run_leak(significant, text, spans, cue_only=False):
                found.append(f"{kind}:run")
        elif number_run_leak(significant, text, spans, cue_only=True):
            found.append(f"{kind}:cued")
    sub("phone:digits", re.sub(r"\D", "", case.phone).lstrip("0"))
    return found


# --- the tests -----------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def generated():
    rng = random.Random(SEED)
    out = []
    for i in range(N_CASES):
        case = generate(rng)
        p, stored, verdict = run_case(case, SEED + i)
        out.append((case, p, stored, verdict))
    return out


def test_the_mutation_set_covers_every_value_kind_and_mutation(generated):
    assert len(generated) >= 300
    seen = Counter(
        (kind, m) for case, *_ in generated for kind, ms in case.mutations.items() for m in ms
    )
    for kind, options in MUTATIONS.items():
        for m in options:
            assert seen[(kind, m)] >= 10, (kind, m, seen[(kind, m)])
    combined = sum(1 for case, *_ in generated for ms in case.mutations.values() if len(ms) >= 2)
    assert combined >= 300
    # the value shapes of the fourth review, each generated often enough
    shapes = Counter()
    for case, *_ in generated:
        number, town = case.numbers["number"], case.values["town"]
        company = case.values["company"]
        shapes["id with letters"] += any(c.isalpha() for c in number)
        shapes["id with a slash"] += "/" in number
        shapes["town with an addition"] += bool(town.addition)
        shapes["company: distinctive and generic words"] += (
            not company.generic and len(company.words) >= 3
        )
    for shape in (
        "id with letters",
        "id with a slash",
        "town with an addition",
        "company: distinctive and generic words",
    ):
        assert shapes[shape] >= 10, (shape, shapes[shape])


def test_every_mutated_case_is_blocked_or_stores_no_registered_variant(generated):
    failures = []
    for case, p, stored, verdict in generated:
        if not verdict.ok:
            continue
        found = leaks(case, p, stored)
        if found:
            failures.append((found, case.mutations, case.texts, stored))
    assert not failures, failures[:3]


def test_the_mutated_cases_are_not_simply_all_blocked(generated):
    """The invariant holds mostly because values are replaced, not because cases block."""
    blocked = sum(1 for *_, verdict in generated if not verdict.ok)
    print(f"mutation cases blocked: {blocked}/{len(generated)}")
    assert blocked / len(generated) <= 0.25, blocked


class _NoPlaceholders:
    placeholders = frozenset()


def test_this_files_check_finds_every_mutated_value_in_the_unreplaced_text(generated):
    """The check above is not vacuous: run on the mutated mail before pseudonymisation,
    it finds every kind of value in every case. The only misses are the documented
    limit: a town that is one generic word glued into a longer word ("Hallex")."""
    for case, *_ in generated:
        body = case.texts[1].split("\n\nMit freundlichen")[0]  # without the signature
        found = {f.split(":")[0] for f in leaks(case, _NoPlaceholders(), [case.texts[0], body])}
        missing = {"person", "company", "street", "town", "postcode", "number", "email", "phone"}
        missing -= found
        town = case.values["town"]
        glued = {"glue_before", "glue_after"} & set(case.mutations["town"])
        assert missing <= ({"town"} if town.generic and glued else set()), (missing, case.texts)
