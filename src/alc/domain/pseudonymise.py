"""Pseudonymisation of Feedback Cases (checklist A4). Pure: no I/O.

One `Pseudonymiser` serves exactly one Feedback Case and is then discarded. Within it
every replacement is deterministic and memoised, so relationships survive: the same real
company becomes the same placeholder in the mail text, in the candidate snapshot and in
the expected values. The random source is seeded freshly per case and never stored, so
a placeholder cannot be traced back by guessing (a postcode keeps its first two digits,
the region; the other three are random).

The layers, in order:

1. **Structured knowns.** The caller registers what it knows to be sensitive (the
   Sender's name and address, the candidates' Customer names, streets, postcodes, cities
   and numbers, extracted hints). Names are split into words; every *distinctive* word
   (not a legal form, not a generic trade word, not a word the agent must interpret) gets
   a placeholder word, and is then replaced wherever it appears: any case, umlauts
   written as ä/ae/a, ß as ß/ss, across line breaks. Words of five or more letters are
   replaced inside longer words too ("Kranzstraße"); shorter ones only as whole words.
2. **Patterns.** E-mail addresses, URLs, IBANs, phone numbers, order numbers (EN + 8
   digits), tax ids, postcodes (with the city after them), street + house number,
   "Herr/Frau Name", the name under a closing greeting, header lines of quoted replies,
   a list of large German cities, and any remaining run of six or more digits.
3. **Model spans** (`add_spans`): an LLM lists remaining sensitive spans of the text it
   is shown (never a rewritten text); they are registered like knowns and the texts are
   pseudonymised again from the originals.
4. **Verifier** (`verify`): fails closed. Any known sensitive word or number, or any
   pattern match that is not one of this case's own placeholders, is a leak; the caller
   then stores no text at all.

Kept on purpose, because the agent must interpret them: dates and weekdays, times,
container sizes, waste types, quantities and actions (KEEP_WORDS).
"""

from __future__ import annotations

import random
import re
from collections.abc import Iterable
from dataclasses import dataclass

# --- vocabularies ----------------------------------------------------------------------

LEGAL_FORMS = {
    "gmbh", "mbh", "ag", "kg", "kgaa", "co", "ug", "ohg", "gbr", "ek", "ev", "se", "ltd",
    "inc", "haftungsbeschrankt", "und", "&", "partner", "gruppe", "holding", "niederlassung",
}  # fmt: skip
GENERIC_WORDS = LEGAL_FORMS | {
    # titles and salutations
    "herr", "herrn", "frau", "hr", "fr", "dr", "prof", "dipl", "ing", "kaufm", "mfg",
    # trade words that say nothing about who someone is
    "bau", "bauunternehmen", "baugesellschaft", "hochbau", "tiefbau", "entsorgung",
    "recycling", "service", "services", "logistik", "transport", "transporte", "handel",
    "gebaude", "gebaudeservice", "technik", "systeme", "verwaltung", "immobilien",
    "dienstleistungen", "industrie", "werk", "werke", "zentrale", "filiale", "lager",
    "halle", "hof", "baustelle", "standort", "projekt", "abteilung", "disposition",
    "einkauf", "buchhaltung", "kundenservice", "team", "office", "info", "kontakt",
    "mail", "post", "bestellung", "auftrag", "auftrage", "dispo", "noreply", "no", "reply",
    # small words
    "der", "die", "das", "den", "dem", "des", "ein", "eine", "von", "vom", "zum", "zur",
    "am", "an", "im", "in", "bei", "fur", "mit", "auf", "und", "oder", "the", "of", "and",
    # address words
    "strasse", "str", "weg", "platz", "allee", "ring", "gasse", "damm", "ufer", "chaussee",
    "deutschland", "germany", "nord", "sud", "ost", "west",
    # mail and web words
    "de", "com", "net", "org", "eu", "www", "http", "https", "gmx", "web", "gmail",
    "googlemail", "outlook", "hotmail", "yahoo", "online", "t", "freenet", "icloud",
}  # fmt: skip
# Words the agent must interpret; never replaced, even if part of a name (a known limit).
KEEP_WORDS = {
    "montag", "dienstag", "mittwoch", "donnerstag", "freitag", "samstag", "sonnabend",
    "sonntag", "heute", "morgen", "ubermorgen", "nachste", "nachsten", "nachster", "woche",
    "januar", "februar", "marz", "april", "mai", "juni", "juli", "august", "september",
    "oktober", "november", "dezember", "fruh", "vormittag", "nachmittag", "abend", "uhr",
    "stellen", "tauschen", "leeren", "holen", "abholen", "sack", "sacke", "wechsel",
    "tausch", "abholung", "leerung", "lieferung", "stornieren", "storno", "absagen",
    "mulde", "mulden", "absetzmulde", "abrollcontainer", "container", "behalter",
    "presscontainer", "tonne", "tonnen", "bigbag", "kubik", "cbm", "liter",
    "bauschutt", "holz", "altholz", "papier", "pappe", "kartonagen", "grunschnitt",
    "erdaushub", "boden", "schrott", "metall", "glas", "folie", "gewerbeabfall",
    "gewerbeabfalle", "gemischte", "baumischabfall", "restmull", "sperrmull", "gips",
    "dammstoffe", "asbest", "dachpappe", "beton", "ziegel", "fliesen", "keramik",
    "ja", "nein", "bitte", "danke", "bestatigt", "passt", "gerne",
}  # fmt: skip
# Large German cities: a city in a signature is replaced even when nothing else knew it.
CITIES = {
    "berlin", "hamburg", "munchen", "koln", "frankfurt", "stuttgart", "dusseldorf",
    "leipzig", "dortmund", "bremen", "dresden", "hannover", "nurnberg", "duisburg",
    "bochum", "wuppertal", "bielefeld", "bonn", "munster", "mannheim", "karlsruhe",
    "augsburg", "wiesbaden", "monchengladbach", "gelsenkirchen", "aachen", "braunschweig",
    "kiel", "chemnitz", "magdeburg", "freiburg", "krefeld", "mainz", "lubeck",
    "erfurt", "oberhausen", "rostock", "kassel", "hagen", "potsdam", "saarbrucken", "hamm",
    "ludwigshafen", "oldenburg", "mulheim", "osnabruck", "leverkusen", "darmstadt",
    "heidelberg", "solingen", "herne", "regensburg", "neuss", "paderborn", "ingolstadt",
    "offenbach", "fürth", "wurzburg", "ulm", "heilbronn", "pforzheim", "wolfsburg",
    "gottingen", "bottrop", "reutlingen", "koblenz", "recklinghausen", "bremerhaven",
    "erlangen", "trier", "remscheid", "jena", "moers", "salzgitter", "siegen",
    "hildesheim", "cottbus", "gutersloh", "kaiserslautern", "witten", "schwerin", "zwickau",
    "gera", "iserlohn", "ratingen", "dessau", "esslingen", "wien", "zurich", "graz",
}  # fmt: skip

FIRST_NAMES = [
    "Alex", "Kim", "Robin", "Jona", "Mika", "Sascha", "Luca", "Noa", "Toni", "Charly",
    "Eike", "Janne", "Kai", "Lou", "Nele", "Ole", "Pia", "Rike", "Sven", "Tilda", "Uli",
    "Vero", "Wanja", "Yuki",
]  # fmt: skip
LAST_NAMES = [
    "Brandtner", "Oswaldt", "Weidenfels", "Kornacker", "Lindqvist", "Tessmer", "Rabeling",
    "Hollweg", "Quandtke", "Sorensen", "Falkenrath", "Gerdsmeier", "Hinrichsen", "Jaspers",
    "Kellermeyer", "Lorenzen", "Marquardt", "Nolting", "Pahlke", "Riedesel", "Stuhlmann",
    "Thiessen", "Ulbrich", "Wennemar",
]  # fmt: skip
COMPANY_STEMS = [
    "Nordwerk", "Talbach", "Kranichfeld", "Silberau", "Eschental", "Altmoor", "Birkwerk",
    "Dornhain", "Elstwerk", "Fennbruch", "Gerwald", "Hagenfeld", "Isenkamp", "Jorkland",
    "Kaltenbrook", "Lohwerk", "Marnfeld", "Nettwerk", "Oberkamp", "Plessau", "Quellbach",
    "Rodewerk", "Sandkamp", "Tiefenbrook",
]  # fmt: skip
STREET_STEMS = [
    "Ahorn", "Birken", "Eschen", "Linden", "Ulmen", "Erlen", "Kastanien", "Holunder",
    "Lerchen", "Amsel", "Finken", "Drossel", "Weiden", "Kiefern", "Tannen", "Eiben",
]  # fmt: skip
CITY_NAMES = [
    "Birkenfelde", "Haselbrück", "Eichenstedt", "Moorwalde", "Kranichsee", "Talhausen",
    "Steinmarkt", "Wiesenbrunn", "Rabenfurt", "Ulmenhain", "Lerchenau", "Erlenbrook",
    "Fennwalde", "Grauhafen", "Hollerbach", "Kiefernrode",
]  # fmt: skip
STREET_SUFFIXES = (
    "straße", "strasse", "str", "weg", "allee", "platz", "ring", "gasse", "damm", "ufer",
    "chaussee", "steig", "pfad", "markt", "hof", "graben", "berg",
)  # fmt: skip

# Kinds of sensitive values (what the verifier and the counts report, never the value).
PERSON, COMPANY, STREET, CITY, NUMBER, CONTACT = (
    "person", "company", "street", "city", "number", "contact",
)  # fmt: skip
LONG_TOKEN = 5  # replaced inside longer words from this many letters (base form)
MIN_TOKEN = 3

# --- normalisation -----------------------------------------------------------------------

_UMLAUTS = str.maketrans({"ä": "a", "ö": "o", "ü": "u", "ß": "ss", "é": "e", "è": "e"})
_DIGRAPHS = re.compile(r"(?<=[a-z])(ae|oe|ue)|^(ae|oe|ue)")
_WORDS = re.compile(r"[^\W_]+")


def base_form(word: str) -> str:
    """Case- and spelling-insensitive form: Müller, MUELLER, Muller -> muller."""
    folded = word.casefold().translate(_UMLAUTS)
    return _DIGRAPHS.sub(lambda m: (m.group(1) or m.group(2))[0], folded)


_VARIANT = {
    "a": "(?:ä|ae|a)",
    "o": "(?:ö|oe|o)",
    "u": "(?:ü|ue|u)",
}


def variant_pattern(base: str) -> str:
    """A regex (to compile case-insensitively) matching every spelling of `base`."""
    out, i = [], 0
    while i < len(base):
        if base.startswith("ss", i):
            out.append("(?:ß|ss|s)")
            i += 2
            continue
        ch = base[i]
        out.append(_VARIANT.get(ch, re.escape(ch)))
        i += 1
    return "".join(out)


def _shape_case(source: str, placeholder: str) -> str:
    if len(source) > 1 and source.isupper():
        return placeholder.upper()
    if source[:1].islower():
        return placeholder.lower()
    return placeholder


# --- patterns ------------------------------------------------------------------------

EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", re.UNICODE)
URL = re.compile(r"(?:https?://|www\.)[^\s<>\"')\]]+", re.IGNORECASE)
IBAN = re.compile(r"\b[A-Z]{2}\d{2}(?:[ ]?[A-Z0-9]{4}){3,7}(?:[ ]?[A-Z0-9]{1,3})?\b")
ORDER = re.compile(r"\bEN\d{8}\b", re.IGNORECASE)
VAT_ID = re.compile(r"\b(?:DE|AT)[ ]?\d{9}\b|\b\d{2,3}/\d{3,4}/\d{4,5}\b")
PHONE = re.compile(
    r"(?:(?<![\w+])(?:\+|00)\d[\d \t/().-]{6,}\d)"  # international
    r"|(?:(?<![\w.])0\d{2,5}[ \t]?[/-]?[ \t]?\d[\d \t/-]{3,}\d)"  # national
)
PHONE_LABEL = re.compile(
    r"(?:tel(?:efon)?|fon|phone|mobil|handy|fax|mob)\.?\s*[:.]?\s*([+\d(][\d \t/().-]{5,}\d)",
    re.IGNORECASE,
)
POSTCODE = re.compile(r"(?<![\w.,/-])\d{5}(?![\w.,/-]\d)(?!\d)")
POSTCODE_CITY = re.compile(r"(?<![\w.,/-])(\d{5})[ \t]+([A-ZÄÖÜ][^\W\d_]+(?:-[A-ZÄÖÜ][^\W\d_]+)?)")
LONG_DIGITS = re.compile(r"(?<![\d])\d(?:[\d]|[ -](?=\d)){5,}(?!\d)")
STREET = re.compile(
    r"\b([A-ZÄÖÜ][^\W\d_]*(?:" + "|".join(STREET_SUFFIXES) + r")\.?)"
    r"[ \t]*\n?[ \t]*(\d{1,4}(?:[ \t]?[a-zA-Z](?![^\W_]))?)(?![^\W_])",
)
# A street name on its own (e.g. a line-broken address): registered even without number.
STREET_WORD = re.compile(
    r"\b[A-ZÄÖÜ][^\W\d_]*(?:straße|strasse|str\.|weg|allee|gasse|damm|chaussee|ufer)\b"
)
# Dates are kept as they are, and protected from the number patterns.
DATE = re.compile(
    r"\b\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:\d{2})?)?(?![\d-])"
    r"|\b\d{1,2}\.\d{1,2}\.(?:\d{4}|\d{2})?(?!\d)"
)
SALUTATION = re.compile(
    r"\b(?:Herrn?|Frau|Hr\.|Fr\.)[ \t]+(?:(?:Dr|Prof)\.[ \t]*)?"
    r"((?:[A-ZÄÖÜ][^\W\d_]+[ \t]?){1,2})",
)
CLOSING = re.compile(
    r"(?i:Gr(?:ü|ue)(?:ß|ss)en?|Gru(?:ß|ss)|MfG|Regards|LG|VG|Dank)\W*\n+[ \t]*"
    r"((?:[A-ZÄÖÜ][^\W\d_]+\.?[ \t-]?){1,3})[ \t]*(?:\n|$)",
)
HEADER_NAME = re.compile(
    r"^[ \t>]*(?:Von|From|An|To|Cc|Gesendet von)[ \t]*:[ \t]*\"?"
    r"((?:[A-ZÄÖÜ][^\W\d_]+[ \t,]*){1,3})",
    re.MULTILINE,
)
# Placeholders already inserted are parked behind private-use characters, which no
# pattern matches, and put in at the very end.
_SLOT_OPEN, _SLOT_CLOSE, _SLOT_BASE = "\ue000", "\ue001", 0xF0000
SENTINEL = re.compile("\ue000(.)\ue001")


@dataclass(frozen=True)
class _Token:
    kind: str
    base: str
    placeholder: str
    regex: re.Pattern


@dataclass(frozen=True)
class Verdict:
    """The verifier's answer: ok, or the kinds of what leaked (never the values)."""

    ok: bool
    leaks: tuple[str, ...] = ()


class Pseudonymiser:
    def __init__(self, rng: random.Random | None = None) -> None:
        self._rng = rng or random.Random()  # noqa: S311 - not cryptographic, only placeholders
        self._pools = {
            "first": self._shuffled(FIRST_NAMES),
            "last": self._shuffled(LAST_NAMES),
            COMPANY: self._shuffled(COMPANY_STEMS),
            STREET: self._shuffled(STREET_STEMS),
            CITY: self._shuffled(CITY_NAMES),
        }
        self._used = {k: 0 for k in self._pools}
        self._tokens: dict[str, _Token] = {}
        self._numbers: dict[str, str] = {}  # normalised real -> placeholder
        self._number_kinds: dict[str, str] = {}
        self._values: dict[tuple[str, str], str] = {}  # (kind, real) -> placeholder
        self.placeholders: set[str] = set()
        self._placeholder_bases: set[str] = set()
        self._collision = False
        self._slots: list[str] = []
        self._kept: set[str] = set()  # public values kept as they are (see `keep`)

    # --- helpers -------------------------------------------------------------------

    def _shuffled(self, items: list[str]) -> list[str]:
        out = list(items)
        self._rng.shuffle(out)
        return out

    def _next(self, pool: str) -> str:
        items = self._pools[pool]
        i = self._used[pool]
        self._used[pool] = i + 1
        name = items[i % len(items)]
        if i >= len(items):
            name = f"{name}{i // len(items) + 1}"
        return name

    def _remember(self, placeholder: str) -> str:
        self.placeholders.add(placeholder)
        for word in _WORDS.findall(placeholder):
            self._placeholder_bases.add(base_form(word))
        return placeholder

    @property
    def replaced(self) -> int:
        """How many distinct real values this case replaced (for reporting; no values)."""
        return len(self._tokens) + len(self._numbers) + len(self._values)

    # --- registering knowns ----------------------------------------------------------

    @staticmethod
    def distinctive(word: str) -> bool:
        base = base_form(word)
        return (
            len(base) >= MIN_TOKEN
            and not base.isdigit()
            and any(c.isalpha() for c in base)
            and base not in GENERIC_WORDS
            and base not in KEEP_WORDS
        )

    def _token(self, word: str, kind: str, placeholder_for) -> str | None:
        """Register one word as sensitive; returns its placeholder (None if not
        distinctive)."""
        if not self.distinctive(word):
            return None
        base = base_form(word)
        known = self._tokens.get(base)
        if known is not None:
            return known.placeholder
        if base in self._placeholder_bases:
            # A real word equal to one of our placeholders: fail closed in verify().
            self._collision = True
        placeholder = placeholder_for(word)
        while base_form(placeholder) == base:
            placeholder = placeholder_for(word)
        bounded = len(base) < LONG_TOKEN
        pattern = variant_pattern(base)
        if bounded:
            pattern = rf"(?<![^\W_]){pattern}(?![^\W_])"
        self._tokens[base] = _Token(
            kind, base, placeholder, re.compile(pattern, re.IGNORECASE | re.UNICODE)
        )
        self._remember(placeholder)
        return placeholder

    def _words_replaced(self, value: str, register) -> str:
        return _WORDS.sub(lambda m: _shape_case(m[0], register(m[0]) or m[0]), value)

    def person(self, name: str | None) -> str | None:
        """A person's name; every distinctive word gets a first or last name."""
        if not name:
            return name
        words = [w for w in _WORDS.findall(name) if self.distinctive(w)]
        last = words[-1] if words else None

        def register(word: str) -> str | None:
            pool = "last" if word == last and len(words) > 1 else "first"
            if len(words) == 1:
                pool = "last"
            return self._token(word, PERSON, lambda _w, p=pool: self._next(p))

        return self._words_replaced(name, register)

    def company(self, name: str | None) -> str | None:
        if not name:
            return name
        return self._words_replaced(
            name, lambda w: self._token(w, COMPANY, lambda _w: self._next(COMPANY))
        )

    def city(self, name: str | None) -> str | None:
        if not name:
            return name
        return self._words_replaced(
            name, lambda w: self._token(w, CITY, lambda _w: self._next(CITY))
        )

    def _street_word(self, word: str) -> str | None:
        def make(w: str) -> str:
            lower = base_form(w)
            suffix = next((s for s in STREET_SUFFIXES if lower.endswith(base_form(s))), "")
            stem = self._next(STREET)
            if not suffix:
                return stem + "weg"
            tail = w[len(w) - len(suffix) :] if w.lower().endswith(suffix) else suffix
            return stem + tail.lower()

        return self._token(word, STREET, make)

    def street(self, value: str | None) -> str | None:
        """A street with house number: the street words and the number are replaced."""
        if not value:
            return value
        out = self._words_replaced(value, lambda w: self._street_word(w))
        return re.sub(r"\d+", lambda m: self.house_number(m[0]), out)

    def house_number(self, value: str) -> str:
        key = ("house", value)
        if key not in self._values:
            self._values[key] = self._remember(str(self._rng.randint(1, 99)))
        return self._values[key]

    def postcode(self, value: str | None) -> str | None:
        if not value:
            return value
        digits = re.sub(r"\D", "", value)
        if len(digits) != 5:
            return self.number(value)
        if digits not in self._numbers:
            while True:
                fake = digits[:2] + "".join(str(self._rng.randint(0, 9)) for _ in range(3))
                if fake != digits:
                    break
            self._numbers[digits] = self._remember(fake)
            self._number_kinds[digits] = "postcode"
        return self._numbers[digits]

    def number(self, value: str | None, keep: int = 0) -> str | None:
        """A customer, Location, service point or order number: same shape, other digits.
        `keep` leading digits stay (e.g. the year of an order number)."""
        if not value:
            return value
        key = re.sub(r"[\s-]", "", value).upper()
        if not any(c.isdigit() for c in key):
            return value
        if key in self._numbers:
            return self._numbers[key]
        seen = 0
        out = []
        while True:
            out.clear()
            seen = 0
            for ch in value:
                if ch.isdigit():
                    seen += 1
                    if seen <= keep:
                        out.append(ch)
                    else:
                        low = 1 if seen == 1 and ch != "0" else 0
                        out.append(str(self._rng.randint(low, 9)))
                else:
                    out.append(ch)
            fake = "".join(out)
            if re.sub(r"[\s-]", "", fake).upper() != key:
                break
        self._numbers[key] = self._remember(fake)
        self._number_kinds[key] = NUMBER
        return fake

    def order_number(self, value: str) -> str:
        return self.number(value.upper(), keep=2) or value

    def email(self, value: str) -> str:
        key = (CONTACT, value.lower())
        if key not in self._values:
            local, _, domain = value.partition("@")
            for word in re.split(r"[._+-]", local):
                if word.isalpha() and self.distinctive(word) and len(word) > 3:
                    self._token(word, PERSON, lambda _w: self._next("last"))
            label = domain.split(".")[0] if domain else ""
            for word in re.split(r"[-_]", label):
                if word.isalpha() and self.distinctive(word):
                    self._token(word, COMPANY, lambda _w: self._next(COMPANY))
            n = sum(1 for k in self._values if k[0] == CONTACT) + 1
            self._values[key] = self._remember(f"kontakt{n}@beispiel{n}.invalid")
        return self._values[key]

    def url(self, value: str) -> str:
        key = ("url", value.lower().rstrip("/.,"))
        if key not in self._values:
            n = sum(1 for k in self._values if k[0] == "url") + 1
            self._values[key] = self._remember(f"https://beispiel{n}.invalid/")
        return self._values[key]

    def phone(self, value: str) -> str:
        digits = re.sub(r"\D", "", value)
        key = ("phone", digits)
        if key not in self._values:
            out, first = [], True
            for ch in value:
                if ch.isdigit():
                    # keep a leading 0 / country code shape, randomise the rest
                    out.append(ch if first else str(self._rng.randint(0, 9)))
                    first = False
                else:
                    out.append(ch)
            self._values[key] = self._remember("".join(out))
        return self._values[key]

    def iban(self, value: str) -> str:
        key = ("iban", re.sub(r"\s", "", value))
        if key not in self._values:
            fake = "DE00" + "".join(str(self._rng.randint(0, 9)) for _ in range(18))
            self._values[key] = self._remember(" ".join(fake[i : i + 4] for i in range(0, 22, 4)))
        return self._values[key]

    def known_text(self, value: str | None, kind: str) -> None:
        """Register a free-text value (e.g. an extracted company) by its kind."""
        if not value:
            return
        {
            PERSON: self.person,
            COMPANY: self.company,
            STREET: self.street,
            CITY: self.city,
        }.get(kind, self.company)(value)

    def add_spans(self, spans: Iterable[tuple[str, str]], seen_text: str) -> int:
        """Register spans an LLM found in `seen_text` (already pseudonymised). Spans that
        are not in that text, or that contain one of our placeholders, are ignored.
        Returns how many were taken."""
        taken = 0
        for text, kind in spans:
            text = " ".join(str(text).split())
            if not text or len(text) > 120 or text not in " ".join(seen_text.split()):
                continue
            words = _WORDS.findall(text)
            if any(base_form(w) in self._placeholder_bases for w in words):
                continue
            if text in self.placeholders:
                continue
            if kind == NUMBER or (not any(c.isalpha() for c in text)):
                if any(c.isdigit() for c in text):
                    self.number(text)
                    taken += 1
                continue
            if kind == CONTACT and "@" in text:
                self.email(text)
            elif kind == STREET:
                self.street(text)
            elif kind in (PERSON, COMPANY, CITY):
                self.known_text(text, kind)
            else:
                self.company(text)
            taken += 1
        return taken

    # --- free text --------------------------------------------------------------------

    def _slot(self, placeholder: str) -> str:
        self._slots.append(placeholder)
        return f"{_SLOT_OPEN}{chr(_SLOT_BASE + len(self._slots) - 1)}{_SLOT_CLOSE}"

    def _street(self, m: re.Match) -> str:
        if not self.distinctive(m[1].rstrip(".")):
            return m[0]
        self._street_word(m[1].rstrip("."))
        return m[0][: m.start(2) - m.start(0)] + self._slot(self.house_number(m[2]))

    def run(self, values: list[str | None]) -> list[str | None]:
        """Pseudonymise several texts of one case: a first pass registers what the
        patterns find in any of them, the second applies everything to all of them."""
        for v in values:
            self.text(v)
        return [self.text(v) for v in values]

    def text(self, value: str | None) -> str | None:
        """Pseudonymise one free text with everything registered so far (and register
        what the patterns find)."""
        if not value:
            return value
        self._slots = []
        s = value.replace(_SLOT_OPEN, "").replace(_SLOT_CLOSE, "")
        s = EMAIL.sub(lambda m: self._slot(self.email(m[0])), s)
        s = DATE.sub(lambda m: self._slot(m[0]), s)
        s = URL.sub(lambda m: self._slot(self.url(m[0])), s)
        s = IBAN.sub(lambda m: self._slot(self.iban(m[0])), s)
        s = ORDER.sub(lambda m: self._slot(self.order_number(m[0])), s)
        s = VAT_ID.sub(lambda m: self._slot(self.number(m[0], keep=0)), s)
        s = PHONE_LABEL.sub(
            lambda m: m[0][: m.start(1) - m.start(0)] + self._slot(self.phone(m[1])), s
        )
        s = PHONE.sub(lambda m: self._slot(self.phone(m[0])), s)
        for real in sorted(self._numbers, key=len, reverse=True):
            if len(real) < 4 or self._number_kinds.get(real) == "postcode":
                continue
            fake = self._numbers[real]
            pattern = r"[\s-]?".join(re.escape(c) for c in real)
            s = re.sub(
                rf"(?<![\w]){pattern}(?![\w])",
                lambda _m, f=fake: self._slot(f),
                s,
                flags=re.IGNORECASE,
            )
        # heuristics that find people and places nobody registered
        for m in SALUTATION.finditer(s):
            self.person(m[1])
        for m in CLOSING.finditer(s):
            self.person(m[1])
        for m in HEADER_NAME.finditer(s):
            self.person(m[1])
        for m in POSTCODE_CITY.finditer(s):
            if base_form(m[2]) not in KEEP_WORDS:
                self.city(m[2])
        s = STREET.sub(self._street, s)
        for m in STREET_WORD.finditer(s):
            if self.distinctive(m[0].rstrip(".")):
                self._street_word(m[0].rstrip("."))
        for word in set(_WORDS.findall(s)):
            if base_form(word) in CITIES:
                self.city(word)  # a large city nobody registered (e.g. in a signature)
        # every registered word, longest first
        for token in sorted(self._tokens.values(), key=lambda t: len(t.base), reverse=True):
            s = token.regex.sub(lambda m, t=token: self._slot(_shape_case(m[0], t.placeholder)), s)
        s = POSTCODE.sub(lambda m: self._slot(self.postcode(m[0])), s)
        s = LONG_DIGITS.sub(lambda m: self._slot(self.number(m[0])), s)
        return SENTINEL.sub(lambda m: self._slots[ord(m[1]) - _SLOT_BASE], s)

    def keep(self, value: str | None) -> str | None:
        """A public value the case keeps unchanged on purpose (a waste catalogue code
        such as "17 09 04", or its description, which cites more codes). The verifier's
        pattern checks skip exactly this text; the known-value checks still see it, so a
        real name inside a kept value still fails closed."""
        if value:
            self._kept.add(value)
        return value

    # --- the verifier ---------------------------------------------------------------

    def _mask(self, text: str) -> str:
        """Blank out this case's own placeholders, as whole tokens only (a placeholder
        house number "41" must not hide a real postcode "41234")."""
        for p in sorted(self.placeholders, key=len, reverse=True):
            text = re.sub(rf"(?<![^\W_]){re.escape(p)}(?![^\W_])", " ", text, flags=re.IGNORECASE)
        return text

    def verify(self, texts: Iterable[str | None]) -> Verdict:
        """Fail closed: does any known sensitive value or sensitive pattern remain?"""
        leaks: set[str] = set()
        if self._collision:
            leaks.add("collision")
        for raw in texts:
            if not raw:
                continue
            masked = DATE.sub(" ", self._mask(raw))
            for token in self._tokens.values():
                if token.regex.search(masked):
                    leaks.add(f"known:{token.kind}")
            for real, kind in self._number_kinds.items():
                if len(real) < 4:
                    continue
                pattern = r"[\s-]?".join(re.escape(c) for c in real)
                if re.search(rf"(?<![\w]){pattern}(?![\w])", masked, re.IGNORECASE):
                    leaks.add(f"known:{kind}")
            unkept = masked
            for kept in sorted(self._kept, key=len, reverse=True):
                # Only where it stands alone: "17 09 04 55" is still a longer number.
                alone = rf"(?<![\w])(?<![\d][ -]){re.escape(kept)}(?![ -]?\d)(?![\w])"
                unkept = re.sub(alone, " ", unkept)
            for name, rx in (
                ("email", EMAIL),
                ("url", URL),
                ("iban", IBAN),
                ("order_number", ORDER),
                ("tax_id", VAT_ID),
                ("phone", PHONE),
                ("postcode", POSTCODE),
                ("number", LONG_DIGITS),
            ):
                if rx.search(unkept):
                    leaks.add(f"pattern:{name}")
            for word in _WORDS.findall(masked):
                if base_form(word) in CITIES and self.distinctive(word):
                    leaks.add("pattern:city")
        return Verdict(not leaks, tuple(sorted(leaks)))
