"""Pseudonymisation of Feedback Cases (checklist A4). Pure: no I/O.

One `Pseudonymiser` serves exactly one Feedback Case and is then discarded. Within it
every replacement is deterministic and memoised, so relationships survive: the same real
company becomes the same placeholder in the mail text, in the candidate snapshot and in
the expected values. The random source is seeded freshly per case and never stored, so
a placeholder cannot be traced back by guessing (a postcode keeps its first two digits,
the region; the other three are random).

The interface: register what is known (`person`, `company`, `street`, `city`, `number`,
`postcode`, `email`, `keep`), pseudonymise texts (`run`, `text`), add the spans the
model found (`add_spans`), then `verify` everything that will be stored.

The layers, in order:

1. **Structured knowns.** The caller registers what it knows to be sensitive (the
   Sender's name and address, the candidates' Customer names, streets, postcodes, cities
   and numbers). They are matched spelling-insensitively: any case, every Latin
   diacritic (é = e, ø = o), umlauts written as ä/ae/a, ß as ß/ss, across line breaks
   and hyphens. A name of several words is replaced as a whole phrase, even when every
   word is generic ("Bau Service Nord GmbH") or a word the agent reads ("Paul Freitag").
   On their own, distinctive words of five or more letters are replaced inside longer
   words too ("Kranzstraße"); shorter ones as whole words with a genitive or plural
   ending ("Kochs", "Koch's"). Words the agent must read (weekdays, waste types) and
   two-letter names ("Li") are replaced only in context: in the registered phrase and
   after Herr/Frau. Registered numbers of three or more characters are replaced
   wherever they stand alone; shorter ones only after a number label ("Servicepunkt 7").
2. **Patterns.** E-mail addresses, URLs, IBANs, phone numbers, order numbers (EN + 8
   digits), tax ids, postcodes (also "D-12345", with the town after them), street +
   house number, names after Herr/Frau, a greeting or a closing, in quoted-reply
   headers, company names after "Firma" or before a legal form, a list of large German
   cities, numbers with a letter prefix ("K48213") and any remaining run of six or more
   digits. Invisible characters (soft hyphen, zero-width space) that would split a name
   or an address are removed first.
   What the agent must read is protected before the number patterns run: dates, times,
   calendar weeks, quantities with a unit, container sizes and waste catalogue (AVV)
   codes ("17 09 04", "AVV 170904", "17 06 05*"), and the case's own `keep` values.
3. **Model spans** (`add_spans`): an LLM lists remaining sensitive spans of the text it
   is shown (never a rewritten text); they are registered like knowns and the texts are
   pseudonymised again from the originals. A two-letter name the model flags is then
   replaced everywhere.
4. **Verifier** (`verify`): fails closed and does not trust the replacer. It checks the
   output against every registered value with its own normalisation (case, diacritics,
   whitespace, hyphens; substrings with word boundaries), and against the patterns. A
   registered value still present (also a two-letter name standing alone that nothing
   replaced), a value it cannot check, or a pattern match that is not one of this
   case's own placeholders is a leak; the caller then stores no text at all.
"""

from __future__ import annotations

import random
import re
import unicodedata
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from functools import lru_cache

# --- vocabularies ----------------------------------------------------------------------

LEGAL_FORMS = {
    "gmbh", "mbh", "ag", "kg", "kgaa", "co", "ug", "ohg", "gbr", "ek", "ev", "se", "ltd",
    "inc", "haftungsbeschrankt", "und", "&", "partner", "gruppe", "holding", "niederlassung",
}  # fmt: skip
GENERIC_WORDS = LEGAL_FORMS | {
    # titles, salutations and roles
    "herr", "herrn", "frau", "hr", "fr", "dr", "prof", "dipl", "ing", "kaufm", "mfg",
    "firma", "bauleitung", "bauleiter", "polier", "geschaftsfuhrung", "geschaftsfuhrer",
    "inhaber", "inhaberin", "ppa", "zusammen", "allerseits",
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
    "aus", "nach", "zu", "ich", "wir", "sie", "ihr", "ihre", "ihren", "ihnen", "uns",
    "euch", "van", "ter",
    # address words
    "strasse", "str", "weg", "platz", "allee", "ring", "gasse", "damm", "ufer", "chaussee",
    "deutschland", "germany", "nord", "sud", "ost", "west",
    # mail and web words
    "de", "com", "net", "org", "eu", "www", "http", "https", "gmx", "web", "gmail",
    "googlemail", "outlook", "hotmail", "yahoo", "online", "t", "freenet", "icloud",
}  # fmt: skip
# Words the agent must interpret; replaced only in context (a registered phrase, after
# Herr/Frau), never on their own.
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
    "offenbach", "furth", "wurzburg", "ulm", "heilbronn", "pforzheim", "wolfsburg",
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
# Placeholder streets and towns carry the "Muster" mark of German sample addresses: a
# common stem ("Linden") would equal real streets, and a real "Lindenstraße" registered
# after the placeholder "Lindenstraße" was given out would block the case at random.
STREET_STEMS = [
    "Musterahorn", "Musterbirken", "Mustereschen", "Musterlinden", "Musterulmen",
    "Mustererlen", "Musterkastanien", "Musterholunder", "Musterlerchen", "Musteramsel",
    "Musterfinken", "Musterdrossel", "Musterweiden", "Musterkiefern", "Mustertannen",
    "Mustereiben",
]  # fmt: skip
CITY_NAMES = [
    "Musterfelde", "Musterbrück", "Musterstedt", "Musterwalde", "Mustersee", "Musterhausen",
    "Mustermarkt", "Musterbrunn", "Musterfurt", "Musterhain", "Musterau", "Musterbrook",
    "Musterrode", "Musterbach", "Musterhafen", "Musterdorf",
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
MIN_TOKEN = 3  # replaced on its own from this many letters; two letters only in context
MIN_NUMBER = 3  # a registered number this long is replaced wherever it stands alone
LONG_NUMBER = 5  # ... and from this long even where it looks like a date or quantity
# Between the characters of a registered number: up to three separators of any kind.
_NUMBER_GAP = r"[ \t./\-\u2010-\u2015_]{0,3}"
# Endings a name takes in running text: "Kochs", "Koch's", "Müllers", "Petersen".
_ENDINGS = ("'s", "\u2019s", "es", "en", "s", "n", "'", "\u2019")

# --- normalisation -----------------------------------------------------------------------

_SPECIAL = {
    "ß": "ss", "ẞ": "ss", "æ": "ae", "œ": "oe", "ø": "o", "ł": "l", "đ": "d", "ð": "d",
    "þ": "th", "\u0131": "i",
}  # fmt: skip
_DIGRAPH = re.compile(r"ae|oe|ue|ss")  # ä, ö, ü written out; ß, ss and s alike
_WORDS = re.compile(r"[^\W_]+")


@lru_cache(maxsize=4096)
def _fold_char(c: str) -> str:
    if c.isascii():
        return c.lower()
    out = []
    for ch in c.casefold():
        if ch in _SPECIAL:
            out.append(_SPECIAL[ch])
            continue
        bare = "".join(x for x in unicodedata.normalize("NFKD", ch) if not unicodedata.combining(x))
        out.append(bare or ch)
    return "".join(out)


@dataclass(frozen=True)
class _Folded:
    """A text in base form, with where each of its characters came from."""

    text: str
    starts: list[int]
    ends: list[int]

    def original(self, a: int, b: int) -> tuple[int, int]:
        return self.starts[a], self.ends[b - 1]


def _fold(s: str) -> _Folded:
    chars: list[str] = []
    starts: list[int] = []
    ends: list[int] = []
    for i, c in enumerate(s):
        for ch in _fold_char(c):
            chars.append(ch)
            starts.append(i)
            ends.append(i + 1)
    text = "".join(chars)
    if not _DIGRAPH.search(text):
        return _Folded(text, starts, ends)
    out, out_starts, out_ends, i = [], [], [], 0
    for m in _DIGRAPH.finditer(text):
        a = m.start()
        out.append(text[i:a] + text[a])
        out_starts += starts[i : a + 1]
        out_ends += [*ends[i:a], ends[a + 1]]
        i = a + 2
    out.append(text[i:])
    out_starts += starts[i:]
    out_ends += ends[i:]
    return _Folded("".join(out), out_starts, out_ends)


def base_form(word: str) -> str:
    """Case- and spelling-insensitive form: Müller, MUELLER, Muller -> muller; André,
    Andre -> andre; Große, GROSSE -> grosse."""
    return _fold(word).text


# The vocabularies in base form (the lists above are written as people spell them).
LEGAL_FORMS = {base_form(w) for w in LEGAL_FORMS}
GENERIC_WORDS = {base_form(w) for w in GENERIC_WORDS}
KEEP_WORDS = {base_form(w) for w in KEEP_WORDS}
CITIES = {base_form(w) for w in CITIES}


def _shape_case(source: str, placeholder: str) -> str:
    if len(source) > 1 and source.isupper():
        return placeholder.upper()
    if source[:1].islower():
        return placeholder.lower()
    return placeholder


# --- patterns ------------------------------------------------------------------------

EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", re.UNICODE)
URL = re.compile(r"(?:https?://|www\.)[^\s<>\"')\]]+", re.IGNORECASE)
IBAN = re.compile(r"\b[A-Z]{2}\d{2}(?:[ ]?[A-Z0-9]{4}){3,7}(?:[ ]?[A-Z0-9]{1,3})?\b", re.IGNORECASE)
ORDER = re.compile(r"\bEN\d{8}\b", re.IGNORECASE)
VAT_ID = re.compile(r"\b(?:DE|AT)[ ]?\d{9}\b|\b\d{2,3}/\d{3,4}/\d{4,5}\b")
PHONE = re.compile(
    r"(?:(?<![\w+])(?:\+|00)\d[\d \t/().-]{6,}\d)"  # international
    r"|(?:(?<![\w.])\(?0\d{2,5}\)?[ \t]?[/-]?[ \t]?\d[\d \t/-]{3,}\d)"  # national
)
PHONE_LABEL = re.compile(
    r"(?:tel(?:efon)?|fon|phone|mobil|handy|fax|mob)\.?\s*[:.]?\s*([+\d(][\d \t/().-]{5,}\d)",
    re.IGNORECASE,
)
_POSTCODE_START = r"(?:(?<=\bD-)|(?<![\w.,/-]))"
POSTCODE = re.compile(_POSTCODE_START + r"\d{5}(?![\w.,/-]\d)(?!\d)")
POSTCODE_CITY = re.compile(
    _POSTCODE_START + r"(\d{5})(?:[ \t]+|[ \t]*\n[ \t]*)"
    r"([A-ZÄÖÜ][^\W\d_]+(?:-[A-ZÄÖÜ][^\W\d_]+)?)"
)
LONG_DIGITS = re.compile(r"(?<![\d])\d(?:[\d]|[ -](?=\d)){5,}(?!\d)")
# A customer or contract number with a letter prefix ("K48213", "V-99812").
CODE_NUMBER = re.compile(r"(?<![\w-])[A-Za-z]{1,3}-?\d{5,}(?!\w)")
# Invisible characters that would split a name or an address: removed first.
INVISIBLE = re.compile("[\u00ad\u200b-\u200f\u2060-\u2064\ufeff]")
STREET = re.compile(
    r"\b([A-ZÄÖÜ][^\W\d_]*(?:" + "|".join(STREET_SUFFIXES) + r")\.?)"
    r"[ \t]*\n?[ \t]*(\d{1,4}(?:[ \t]?[a-zA-Z](?![^\W_]))?)(?![^\W_])",
)
# A street name on its own (e.g. a line-broken address): registered even without number.
STREET_WORD = re.compile(
    r"\b[A-ZÄÖÜ][^\W\d_]*(?:straße|strasse|str\.|weg|allee|gasse|damm|chaussee|ufer)\b"
)
# Dates (kept as they are; the ISO form also for stored timestamps).
DATE = re.compile(
    r"\b\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:\d{2})?)?(?![\d-])"
    r"|\b\d{1,2}\.\d{1,2}\.(?:\d{4}|\d{2})?(?!\d)"
)
_MONTH = (
    r"(?:Jan(?:uar)?|Feb(?:ruar)?|M(?:ä|ae)rz|Mrz|Apr(?:il)?|Mai|Juni?|Juli?|Aug(?:ust)?"
    r"|Sep(?:t(?:ember)?)?|Okt(?:ober)?|Nov(?:ember)?|Dez(?:ember)?)"
)
_UNIT = (
    r"(?:x|\u00d7|cbm|m³|m3|qm|m²|m2|kubik(?:meter)?|l|ltr|liter|t|to|tonnen?|kg|stk|stück|stueck"
    r"|säcke?|saecke?|sack|big[ -]?bags?|container|mulden?|behälter|behaelter|fässer|fass)"
)
# A waste catalogue (AVV) code: chapter 01-20, spaced, or unspaced after a label.
_AVV_CODE = r"(?:0[1-9]|1\d|20)"
AVV = re.compile(
    r"\b(?:AVV|ASN|EAV|Abfallschl(?:ü|ue)ssel(?:nummer)?|Abfallcode)[ \t.:#-]*(?:Nr\.?[ \t]*)?"
    rf"{_AVV_CODE}(?:\d{{4}}| \d{{2}} \d{{2}})\*?(?![ \t/.-]?\d)"
    rf"|(?<!\d)(?<!\d[ /.-]){_AVV_CODE} \d{{2}} \d{{2}}\*?(?![ /.-]?\d)"
    rf"|(?<!\d){_AVV_CODE}\d{{4}}\*(?!\d)",
    re.IGNORECASE,
)
# What the agent must read in a reply: protected from the number patterns.
PROTECTED = re.compile(
    "|".join(
        [
            DATE.pattern,
            rf"\b\d{{1,2}}\.?[ \t]*{_MONTH}\b\.?(?:[ \t]+\d{{4}}\b)?",  # 3. März 2026
            rf"\b{_MONTH}[ \t]+\d{{4}}\b",  # März 2026
            r"\b\d{1,2}[:.]\d{2}(?:[:.]\d{2})?(?!\d)(?:[ \t]*(?:Uhr|h)\b)?",  # 10:00 Uhr
            r"\b\d{1,2}[ \t]*Uhr\b",  # 14 Uhr
            r"\bKW[ \t]*\d{1,2}\b",  # KW 50
            rf"(?<![\w.,])\d{{1,3}}(?:\.\d{{3}})+(?:,\d+)?[ \t]*{_UNIT}(?![^\W_])",  # 1.100 l
            rf"(?<![\w.,])\d+(?:[.,]\d+)?[ \t]*{_UNIT}(?![^\W_])",  # 7 cbm, 3 x
            AVV.pattern,
        ]
    ),
    re.IGNORECASE,
)
_NAME = r"[A-ZÄÖÜ][^\W\d_]+(?:-[A-ZÄÖÜ][^\W\d_]+)?"
_ANY_NAME = r"[^\W\d_]{2,}(?:-[^\W\d_]{2,})?"
SALUTATION = re.compile(
    r"\b(?P<sal>Herrn?|Frau|Hr\.|Fr\.)[ \t]+"
    r"(?P<title>(?:(?:Dr|Prof)\.[ \t]*)*(?:(?:von|van|de|zu|vom|ter)(?:[ \t]+(?:der|den))?[ \t]+)?)"
    rf"(?P<name>{_NAME}(?:[ \t]+{_NAME})?)"
    r"|\b(?P<capsal>HERRN?|FRAU)[ \t]+(?P<capname>[A-ZÄÖÜ]{2,})\b"
    r"|\b(?P<lowsal>herrn?|frau)[ \t]+(?P<lowname>[a-zäöüß]{2,})\b",
)
_GREETING = (
    r"(?:(?:mit[ \t]+)?(?:freundlich\w*|viele|beste|liebe|herzlich\w*|sonnige|schöne)[ \t]+)?"
    r"(?:gr(?:ü|ue|u)(?:ß|ss)(?:e|en)?|mfg|lg|vg|bg|(?:best|kind)[ \t]+regards|regards|cheers)"
)
_SIGNED = r"(?:(?:i\.[ \t]?A\.|i\.[ \t]?V\.|ppa\.)[ \t]*)?"  # i. A., i. V., ppa.
_NAMES = rf"{_ANY_NAME}(?:[ \t]+{_ANY_NAME}){{0,2}}"
CLOSING = re.compile(
    rf"^[ \t>]*{_GREETING}\b[^\n]{{0,60}}\n+[ \t>]*{_SIGNED}(?P<name>{_NAMES})[ \t]*$"
    rf"|(?:^[ \t>]*|(?<=[.!?] )){_GREETING}\b[ \t]*,?[ \t]+(?P<same>{_NAMES})[ \t]*$",
    re.IGNORECASE | re.MULTILINE,
)
GREETING_FROM = re.compile(rf"(?i:gr(?:ü|ue|u)(?:ß|ss)(?:e|en)?)[ \t]+aus[ \t]+(?P<city>{_NAME})")
HELLO = re.compile(
    r"^[ \t]*(?:Hallo|hallo|Hi|Moin|moin|Servus|Hey|Liebe[rs]?|Guten Tag)[ \t]+"
    r"(?!(?i:gr(?:ü|ue|u)(?:ß|ss)))"  # "Liebe Grüße" is a closing, not a name
    rf"(?P<name>{_NAME}(?:[ \t]+{_NAME})?)[ \t]*[,!.]?[ \t]*$",
    re.MULTILINE,
)
HEADER_NAME = re.compile(
    r"^[ \t>]*(?:Von|From|An|To|Cc|Gesendet von)[ \t]*:[ \t]*\"?"
    r"((?:[A-ZÄÖÜ][^\W\d_]+[ \t,]*){1,3})",
    re.MULTILINE,
)
WROTE = re.compile(
    rf"\b(?:schrieb|wrote)[ \t]+\"?(?P<after>{_NAME}(?:[ \t,]+{_NAME}){{0,2}})"
    rf"|(?P<before>{_NAME}(?:[ \t]+{_NAME}){{1,2}})[ \t]*(?:<[^>\n]*>)?[ \t]*(?:schrieb|wrote)\b",
)
# A company nobody registered: after "Firma", or the capitalised words before a legal form.
COMPANY_NAME = re.compile(
    rf"\b(?:Firma|Fa\.)[ \t]+(?P<after>{_NAME}(?:[ \t]*[&+][ \t]*{_NAME}|[ \t]+{_NAME}){{0,2}})"
    rf"|(?P<before>{_NAME}(?:[ \t]*[&+][ \t]*{_NAME}|[ \t]+{_NAME}){{0,2}})[ \t]+"
    r"(?:GmbH|AG|KG|UG|OHG|GbR|e\.[ \t]?K\.|mbH)\b"
)
# A short registered number is replaced only after one of these labels.
NUMBER_LABEL = (
    r"\b(?:Kunden?(?:-?(?:nummer|nr\.?))?|Kd\.?[ -]?Nr\.?|KdNr\.?|Servicepunkt|Leistungsort"
    r"|Standort(?:-?(?:nummer|nr\.?))?|SP|Nr\.?)[ \t.:#-]*"
)
# Placeholders already inserted are parked behind private-use characters, which no
# pattern matches, and put in at the very end.
_SLOT_OPEN, _SLOT_CLOSE, _SLOT_BASE = "\ue000", "\ue001", 0xF0000
SENTINEL = re.compile("\ue000(.)\ue001")
_MASK = "\u25af"  # where the verifier blanked a placeholder: no letter, no space
# Between the words of a registered phrase: anything but a letter, digit or slot.
_PHRASE_GAP = r"(?:[^\w\ue000\ue001\U000F0000-\U000FFFFD]|_)+"


@dataclass(frozen=True)
class _Token:
    """A registered word or phrase, in base form (words joined by one space)."""

    kind: str
    form: str
    placeholder: str
    standalone: bool  # matched on its own; otherwise only inside a phrase


@dataclass(frozen=True)
class Verdict:
    """The verifier's answer: ok, or the kinds of what leaked (never the values)."""

    ok: bool
    leaks: tuple[str, ...] = ()


def chunks(text: str, size: int, overlap: int) -> list[str]:
    """Cut `text` into windows of at most `size` characters, each starting `size -
    overlap` after the one before, so that every span of up to `overlap` characters lies
    whole inside at least one window."""
    if size <= overlap:
        raise ValueError("a chunk must be longer than its overlap")
    if len(text) <= size:
        return [text] if text else []
    step = size - overlap
    out = []
    for start in range(0, len(text), step):
        out.append(text[start : start + size])
        if start + size >= len(text):
            break
    return out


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
        self._tokens: dict[str, _Token] = {}  # base form -> token
        self._matcher: tuple[re.Pattern, list[_Token]] | None = None
        self._numbers: dict[str, str] = {}  # normalised real -> placeholder
        self._number_kinds: dict[str, str] = {}
        self._values: dict[tuple[str, str], str] = {}  # (kind, real) -> placeholder
        self._known: list[tuple[str, str]] = []  # (kind, real value) for the verifier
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

    def _token(self, form: str, kind: str, make: Callable[[], str], standalone: bool) -> str:
        """Register one word or phrase (in base form); returns its placeholder."""
        known = self._tokens.get(form)
        if known is not None:
            if standalone and not known.standalone:
                self._tokens[form] = _Token(kind, form, known.placeholder, True)
                self._matcher = None
            return known.placeholder
        if form in self._placeholder_bases:
            # A real word equal to one of our placeholders: fail closed in verify().
            self._collision = True
        placeholder = make()
        while base_form(placeholder) == form:
            placeholder = make()
        self._tokens[form] = _Token(kind, form, placeholder, standalone)
        self._matcher = None
        if " " not in form:
            self._remember(placeholder)
        return placeholder

    def _name(
        self, value: str | None, kind: str, make: Callable[[str, int, int], str], model=False
    ) -> str | None:
        """Register a name of one or more words and return its placeholder. Distinctive
        words are replaced on their own too; words the agent reads and two-letter words
        only inside the whole phrase (two-letter words on their own when the model
        flagged them)."""
        if not value or not value.strip():
            return value
        words = list(_WORDS.finditer(value))
        if words and all(base_form(m[0]) in LEGAL_FORMS for m in words):
            return value  # "GmbH & Co. KG" alone identifies nobody
        named = [m for m in words if not m[0].isdigit() and base_form(m[0]) not in GENERIC_WORDS]
        out, last, replaced = [], 0, False
        for m in words:
            word, form = m[0], base_form(m[0])
            out.append(value[last : m.start()])
            last = m.end()
            if word.isdigit():
                out.append(self.house_number(word) if kind == STREET else word)
            elif form in GENERIC_WORDS or len(form) < 2:
                out.append(word)
            else:
                standalone = self.distinctive(word) or (
                    model and len(form) >= 2 and form not in KEEP_WORDS
                )
                i = named.index(m)
                placeholder = self._token(
                    form, kind, lambda w=word, i=i: make(w, i, len(named)), standalone
                )
                out.append(_shape_case(word, placeholder))
                replaced = True
        out.append(value[last:])
        placeholder = "".join(out)
        if not replaced and kind == COMPANY:
            # Every word is generic ("Bau Service Nord GmbH"): the first one that is not a
            # legal form gets a placeholder, used inside this phrase only.
            first = next((m for m in words if base_form(m[0]) not in LEGAL_FORMS), None)
            if first is not None:
                stem = self._token(
                    "\x00" + base_form(first[0]), kind, lambda: self._next(COMPANY), False
                )
                placeholder = value[: first.start()] + stem + value[first.end() :]
        if len(words) >= 2 and placeholder != value:
            self._token(" ".join(base_form(m[0]) for m in words), kind, lambda: placeholder, True)
        self._known.append((kind, value))
        return placeholder

    def _person_make(self, _word: str, i: int, n: int) -> str:
        return self._next("last" if n == 1 or i == n - 1 else "first")

    def person(self, name: str | None, model: bool = False) -> str | None:
        """A person's name; every name word gets a first or last name."""
        return self._name(name, PERSON, self._person_make, model)

    def company(self, name: str | None, model: bool = False) -> str | None:
        return self._name(name, COMPANY, lambda *_: self._next(COMPANY), model)

    def city(self, name: str | None, model: bool = False) -> str | None:
        return self._name(name, CITY, lambda *_: self._next(CITY), model)

    def _street_make(self, word: str, *_) -> str:
        lower = base_form(word)
        suffix = next((s for s in STREET_SUFFIXES if lower.endswith(base_form(s))), "")
        stem = self._next(STREET)
        if not suffix:
            return stem + "weg"
        tail = word[len(word) - len(suffix) :] if word.lower().endswith(suffix) else suffix
        return stem + tail.lower()

    def _street_word(self, word: str) -> None:
        if self.distinctive(word):
            self._token(base_form(word), STREET, lambda: self._street_make(word), True)
            self._known.append((STREET, word))

    def street(self, value: str | None, model: bool = False) -> str | None:
        """A street with house number: the street words and the number are replaced."""
        return self._name(value, STREET, self._street_make, model)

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
        out: list[str] = []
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
                    self.person(word)
            label = domain.split(".")[0] if domain else ""
            for word in re.split(r"[-_]", label):
                if word.isalpha() and self.distinctive(word):
                    self.company(word)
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
        key = ("iban", re.sub(r"\s", "", value).upper())
        if key not in self._values:
            fake = "DE00" + "".join(str(self._rng.randint(0, 9)) for _ in range(18))
            self._values[key] = self._remember(" ".join(fake[i : i + 4] for i in range(0, 22, 4)))
        return self._values[key]

    def known_text(self, value: str | None, kind: str, model: bool = False) -> None:
        """Register a free-text value (e.g. an extracted company) by its kind."""
        if not value:
            return
        {
            PERSON: self.person,
            COMPANY: self.company,
            STREET: self.street,
            CITY: self.city,
        }.get(kind, self.company)(value, model=model)

    def add_spans(self, spans: Iterable[tuple[str, str]], seen_text: str) -> int:
        """Register spans an LLM found in `seen_text` (already pseudonymised). Spans that
        are not in that text (in any case), that contain one of our placeholders, or that
        hold nothing but words the agent reads are ignored. Returns how many were taken."""
        seen = " ".join(seen_text.split()).casefold()
        taken = 0
        queue = list(spans)
        while queue:
            text, kind = queue.pop(0)
            text = " ".join(str(text).split())
            if not text or len(text) > 120 or text.casefold() not in seen:
                continue
            if text in self.placeholders:
                continue
            words = _WORDS.findall(text)
            if any(base_form(w) in self._placeholder_bases for w in words):
                # The model's span runs over one of our placeholders: what stands
                # beside it is still a finding ("<placeholder> und Ewa Nowak").
                rest = re.split(
                    r"[^\w]*\b(?:"
                    + "|".join(
                        re.escape(w) for w in words if base_form(w) in self._placeholder_bases
                    )
                    + r")\b[^\w]*",
                    text,
                )
                queue += [(part, kind) for part in rest if part.strip() and part != text]
                continue
            if kind == NUMBER or not any(c.isalpha() for c in text):
                if any(c.isdigit() for c in text):
                    self.number(text)
                    taken += 1
                continue
            if not any(
                len(base_form(w)) >= 2 and base_form(w) not in GENERIC_WORDS | KEEP_WORDS
                for w in words
                if not w.isdigit()
            ):
                continue
            if kind == CONTACT and "@" in text:
                self.email(text)
            else:
                self.known_text(text, kind if kind in (PERSON, STREET, CITY) else COMPANY, True)
            taken += 1
        return taken

    def keep(self, value: str | None) -> str | None:
        """A public value the case keeps unchanged on purpose (a waste catalogue code
        such as "17 09 04", or its description, which cites more codes). Where it stands
        alone in a text it is protected like a date; the verifier's number checks skip
        exactly this text. The known-value and contact checks still see it, so a real
        name in a kept value, or a phone number around it, still fails closed."""
        if value:
            self._kept.add(value)
        return value

    # --- free text --------------------------------------------------------------------

    def _slot(self, placeholder: str) -> str:
        self._slots.append(placeholder)
        return f"{_SLOT_OPEN}{chr(_SLOT_BASE + len(self._slots) - 1)}{_SLOT_CLOSE}"

    def _street(self, m: re.Match) -> str:
        if not self.distinctive(m[1].rstrip(".")):
            return m[0]
        self._street_word(m[1].rstrip("."))
        return m[0][: m.start(2) - m.start(0)] + self._slot(self.house_number(m[2]))

    def _kept_pattern(self, kept: str) -> str:
        return rf"(?<![\w])(?<!\d[ /.-]){re.escape(kept)}(?![ /.-]?\d)(?![\w])"

    def _protect_catalogue(self, s: str) -> str:
        """Kept values and AVV codes (public catalogue): before any number at all."""
        for kept in sorted(self._kept, key=len, reverse=True):
            s = re.sub(self._kept_pattern(kept), lambda m: self._slot(m[0]), s)
        return AVV.sub(lambda m: self._slot(m[0]), s)

    def _without_catalogue(self, s: str) -> str:
        for kept in sorted(self._kept, key=len, reverse=True):
            s = re.sub(self._kept_pattern(kept), " ", s)
        return AVV.sub(" ", s)

    def _protect(self, s: str) -> str:
        return PROTECTED.sub(lambda m: self._slot(m[0]), s)

    def _known_numbers(self, s: str, long_only: bool = False) -> str:
        """Registered numbers with any separators between their characters. Long ones
        (LONG_NUMBER) go before the protection of dates and quantities, so "500123
        Container" cannot hide a customer number; shorter ones after it."""
        for real in sorted(self._numbers, key=len, reverse=True):
            if self._number_kinds.get(real) == "postcode":
                continue  # POSTCODE below, also after "D-"
            if long_only and len(real) < LONG_NUMBER:
                continue
            fake = self._numbers[real]
            pattern = _NUMBER_GAP.join(re.escape(c) for c in real)
            if len(real) >= MIN_NUMBER:
                s = re.sub(
                    rf"(?<![\w]){pattern}(?![\w])",
                    lambda _m, f=fake: self._slot(f),
                    s,
                    flags=re.IGNORECASE,
                )
            else:
                s = re.sub(
                    rf"({NUMBER_LABEL}){pattern}(?![\w])",
                    lambda m, f=fake: m[1] + self._slot(f),
                    s,
                    flags=re.IGNORECASE,
                )
        return s

    def _find_names(self, s: str) -> None:
        """Heuristics that find people and places nobody registered."""
        for m in SALUTATION.finditer(s):
            if m["name"]:
                # In context: "Herrn Montag" is a name, "am Montag" is not.
                self.person(f"{m['sal']} {m['title']}{m['name']}")
            else:
                self.person(f"{m['capsal'] or m['lowsal']} {m['capname'] or m['lowname']}")
        for m in CLOSING.finditer(s):
            self.person(m["name"] or m["same"])
        for m in HEADER_NAME.finditer(s):
            self.person(m[1])
        for m in WROTE.finditer(s):
            self.person(m["after"] or m["before"])
        for m in HELLO.finditer(s):
            self.person(m["name"])
        for m in COMPANY_NAME.finditer(s):
            self.company(m["after"] or m["before"])
        for m in GREETING_FROM.finditer(s):
            self.city(m["city"])
        for m in POSTCODE_CITY.finditer(s):
            if base_form(m[2]) not in KEEP_WORDS:
                self.city(m[2])
        for m in STREET_WORD.finditer(s):
            self._street_word(m[0].rstrip("."))
        for word in set(_WORDS.findall(s)):
            if base_form(word) in CITIES:
                self.city(word)  # a large city nobody registered (e.g. in a signature)

    def _compiled(self) -> tuple[re.Pattern, list[_Token]] | None:
        if self._matcher is None:
            tokens = sorted(
                (t for t in self._tokens.values() if t.standalone),
                key=lambda t: len(t.form),
                reverse=True,
            )
            if not tokens:
                return None
            ending = "(?:" + "|".join(re.escape(e) for e in _ENDINGS) + ")?"
            parts = []
            for i, t in enumerate(tokens):
                words = t.form.split(" ")
                body = _PHRASE_GAP.join(re.escape(w) for w in words)
                if len(words) > 1 or len(t.form) < LONG_TOKEN:
                    body = rf"(?<![^\W_]){body}{ending}(?![^\W_])"
                parts.append(f"(?P<t{i}>{body})")
            self._matcher = (re.compile("|".join(parts)), tokens)
        return self._matcher

    def _replace_tokens(self, s: str) -> str:
        """Every registered word and phrase, longest first, in any spelling."""
        compiled = self._compiled()
        if compiled is None:
            return s
        rx, tokens = compiled
        folded = _fold(s)
        out, last = [], 0
        for m in rx.finditer(folded.text):
            token = tokens[int(m.lastgroup[1:])]
            last_word = token.form.rsplit(" ", 1)[-1]
            ending = (
                next((e for e in _ENDINGS if m[0].endswith(last_word + e)), "")
                if len(token.form) < LONG_TOKEN or " " in token.form
                else ""
            )
            a, b = folded.original(m.start(), m.end())
            core_end = folded.original(m.start(), m.end() - len(ending))[1] if ending else b
            out.append(s[last:a])
            replacement = _shape_case(s[a:core_end], token.placeholder) + s[core_end:b]
            out.append(self._slot(replacement))
            last = b
        out.append(s[last:])
        return "".join(out)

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
        s = INVISIBLE.sub("", value.replace(_SLOT_OPEN, "").replace(_SLOT_CLOSE, ""))
        s = EMAIL.sub(lambda m: self._slot(self.email(m[0])), s)
        s = URL.sub(lambda m: self._slot(self.url(m[0])), s)
        s = IBAN.sub(lambda m: self._slot(self.iban(m[0])), s)
        s = ORDER.sub(lambda m: self._slot(self.order_number(m[0])), s)
        s = VAT_ID.sub(lambda m: self._slot(self.number(m[0], keep=0)), s)
        s = PHONE_LABEL.sub(
            lambda m: m[0][: m.start(1) - m.start(0)] + self._slot(self.phone(m[1])), s
        )
        s = PHONE.sub(lambda m: self._slot(self.phone(m[0])), s)
        s = self._protect_catalogue(s)
        s = self._known_numbers(s, long_only=True)
        s = self._protect(s)  # what the agent reads, before any number pattern
        s = self._known_numbers(s)
        self._find_names(s)
        s = STREET.sub(self._street, s)
        s = self._replace_tokens(s)
        s = POSTCODE.sub(lambda m: self._slot(self.postcode(m[0])), s)
        s = CODE_NUMBER.sub(lambda m: self._slot(self.number(m[0])), s)
        s = LONG_DIGITS.sub(lambda m: self._slot(self.number(m[0])), s)
        return SENTINEL.sub(lambda m: self._slots[ord(m[1]) - _SLOT_BASE], s)

    # --- the verifier ---------------------------------------------------------------

    def _mask(self, text: str) -> str:
        """Blank out this case's own placeholders, as whole tokens only (a placeholder
        house number "41" must not hide a real postcode "41234")."""
        for p in sorted(self.placeholders, key=len, reverse=True):
            text = re.sub(rf"(?<![^\W_]){re.escape(p)}(?![^\W_])", _MASK, text, flags=re.IGNORECASE)
        return text

    def verify(self, texts: Iterable[str | None]) -> Verdict:
        """Fail closed: does any registered value or sensitive pattern remain? Does not
        use the replacer's own matching: every registered value is checked again with
        an independent normalisation (_Check)."""
        leaks: set[str] = set()
        if self._collision:
            leaks.add("collision")
        checks = []
        for kind, value in self._known:
            check = _Check.of(value)
            if check is None:
                leaks.add(f"known:{kind}:unchecked")
            elif check.words or check.phrase:
                checks.append((kind, check))
        numbers = [
            (kind, r"[\W_]{0,3}".join(re.escape(c) for c in real), len(real) >= LONG_NUMBER)
            for real, kind in self._number_kinds.items()
            if len(real) >= MIN_NUMBER
        ]
        for raw in texts:
            if not raw:
                continue
            masked = self._mask(INVISIBLE.sub("", raw))
            for name, rx in (
                ("email", EMAIL),
                ("url", URL),
                ("iban", IBAN),
                ("order_number", ORDER),
                ("tax_id", VAT_ID),
                ("phone", PHONE),
                ("phone", PHONE_LABEL),
            ):
                if rx.search(masked):
                    leaks.add(f"pattern:{name}")
            catalogue_free = self._without_catalogue(masked)
            # Dates, times, quantities, AVV codes; recognised before our placeholders are
            # masked, so a placeholder "03" cannot break the date "2026-12-03" apart.
            public = self._mask(PROTECTED.sub(" ", INVISIBLE.sub("", raw)))
            form = _Check.form(public)
            for kind, check in checks:
                if check.found_in(form):
                    leaks.add(f"known:{kind}")
            for m in SALUTATION.finditer(public):
                name = m["name"] or m["capname"] or m["lowname"]
                if any(base_form(w) not in GENERIC_WORDS for w in _WORDS.findall(name)):
                    leaks.add("pattern:salutation")
            for word in _WORDS.findall(public):
                if base_form(word) in CITIES and self.distinctive(word):
                    leaks.add("pattern:city")
            unkept = public
            for kept in sorted(self._kept, key=len, reverse=True):
                unkept = re.sub(self._kept_pattern(kept), " ", unkept)
            for kind, pattern, long in numbers:
                # A long registered number is looked for before anything is treated as
                # a date or quantity: the verifier does not trust that protection.
                where = catalogue_free if long else unkept
                if re.search(rf"(?<![^\W_]){pattern}(?![^\W_])", where, re.IGNORECASE):
                    leaks.add(f"known:{kind}")
            for name, rx in (
                ("postcode", POSTCODE),
                ("number", LONG_DIGITS),
                ("number", CODE_NUMBER),
            ):
                if rx.search(unkept):
                    leaks.add(f"pattern:{name}")
        return Verdict(not leaks, tuple(sorted(leaks)))


_CHECK_SPECIAL = str.maketrans(
    {"ø": "o", "ł": "l", "đ": "d", "ð": "d", "þ": "th", "æ": "ae", "œ": "oe", "\u0131": "i"}
)
_CHECK_ENDING = r"(?:s|es|n|en)?"


@dataclass(frozen=True)
class _Check:
    """How the verifier looks for one registered value: its own normalisation, kept
    apart from the replacer's on purpose."""

    phrase: str | None  # all words, for a value of two or more words
    words: tuple[tuple[str, bool], ...]  # (word, inside other words too)

    @staticmethod
    def form(text: str) -> str:
        """Case, diacritics, ß, ae/oe/ue, whitespace and hyphens folded; words between
        single spaces."""
        t = unicodedata.normalize("NFKD", text.casefold())
        t = "".join(c for c in t if not unicodedata.combining(c)).translate(_CHECK_SPECIAL)
        t = re.sub(r"ae|oe|ue|ss", lambda m: m[0][0], t)
        return " " + " ".join(re.split(r"[\W_]+", t)).strip() + " "

    @classmethod
    def of(cls, value: str) -> _Check | None:
        """None: the value has a name word that cannot be checked safely (a single
        letter, say, of a value with nothing else to check)."""
        words = cls.form(value).split()
        if not words or all(w in LEGAL_FORMS for w in words):
            return cls(None, ())  # nothing that names anyone
        named = [w for w in words if w not in GENERIC_WORDS and not w.isdigit()]
        checks = []
        for w in named:
            if w in KEEP_WORDS:
                if len(words) == 1:
                    checks.append((w, False))  # a whole name equal to a word we read
            elif len(w) >= LONG_TOKEN:
                checks.append((w, True))
            elif len(w) >= 2:
                checks.append((w, False))
        phrase = " ".join(words) if len(words) > 1 else None
        if named and not checks and phrase is None:
            return None
        return cls(phrase, tuple(checks))

    def found_in(self, form: str) -> bool:
        if self.phrase and re.search(rf" {re.escape(self.phrase)}{_CHECK_ENDING} ", form):
            return True
        for word, inside in self.words:
            if inside and word in form:
                return True
            if re.search(rf" {re.escape(word)}{_CHECK_ENDING} ", form):
                return True
        return False
