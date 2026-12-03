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
   Sender's name and address, the candidates' and the draft's Customer and Location
   names, streets, postcodes, cities and numbers). They are matched
   spelling-insensitively: any case, every Latin diacritic (é = e, ø = o), umlauts
   written as ä/ae/a, ß as ß/ss, across line breaks, hyphens and words broken at a line
   end ("Groß-\nmann"). A name of several words is replaced as a whole phrase, and so is
   every run of two or more of a person's name words ("Meyer-Damm"). A company is also
   registered without its legal forms and as each run of its significant words
   ("Logistik West" of "Logistik West AG"); a company whose words are all generic gets
   one placeholder for all of them. On their own, distinctive words of five or more
   letters are replaced inside longer words too ("Kranzstraße"); shorter ones as whole
   words with a genitive or plural ending ("Kochs", "Koch's") and at a capital inside a
   compound ("KochBau"). A person's name word equal to a generic word ("Damm", "Hof",
   "Post", "West") or to a word the agent reads ("Freitag", "Holz") is replaced where it
   stands as a name (`name_context`: after a salutation, title, greeting or closing, in
   a signature, before a role in brackets, after "an"/"von" without an article ...);
   where its place cannot be decided a generic word is replaced too, a word the agent
   reads is left (and the verifier blocks the case); the common word ("am Hof", "am
   Freitag") stays. Two-letter names ("Li") are replaced only in context (the phrase,
   after Herr/Frau). Registered numbers of any length are matched with up to three
   separators between their characters (spaces, dashes, dots, slashes, underscores,
   line breaks) before anything is protected: after an identifier cue ("Kunde",
   "Kd.-Nr.", "Servicepunkt", "Auftrag", "Standort", "Nr." ...) always replaced; where
   they coincide with a date, time, quantity, AVV code or kept value without a cue they
   stay (and from four characters on the verifier blocks the case as ambiguous);
   elsewhere replaced from three characters on, one or two characters only after a cue.
   A squeeze pass then replaces every registered form of five or more letters or digits
   wherever it occurs with only non-alphanumerics removed (the company "Wieselstein"
   written "WIESEL STEIN" or glued into "Wieselsteinmulde"), so the verifier's substring
   check rarely finds what is left.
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
   pseudonymised again from the originals. A span equal to a registered value or made of
   registered name words is never dropped; a generic name word the model flags is then
   replaced everywhere, a word the agent reads wherever it is not the common word; a
   two-letter name everywhere. A span of only generic words is taken as a phrase when it
   has two or more words.
4. **Verifier** (`verify`): fails closed and does not trust the replacer; it shares no
   matching code with it. It checks the output against every registered value, whether
   or not the replacer chose to replace it, in its own squeezed form of the text (case
   folded, diacritics and the umlaut spellings ä/ae/a and ß/ss folded, every character
   that is not a letter or digit removed) and excuses a hit only inside this case's
   placeholders. A hit, a place it cannot decide, or a value it cannot check is a leak;
   the caller then stores no text at all.

What the verifier guarantees, without the model, holds for exactly the value shapes and
written forms the tests enumerate (tests/test_pseudonymisation_mutations.py: 400 seeded
cases, every shape and written form alone and combined, no model spans; and the review
reproductions in tests/test_pseudonymise.py): for these, every case is blocked or stores
no registered value. Value shapes: a person of a first name and a distinctive, short
(under five letters) or generic surname; a company of a distinctive word and a trade, of
generic words only, or of a distinctive word and several generic words, with a legal
form; a street of a distinctive or generic name and a house number; a town of one
distinctive or generic word, of "Bad" and a word, or of a generic head with an addition
("Halle (Saale)", "Hof/Saale", "Halle an der Quell"); a postcode; a customer number of
three to nine digits, also with leading zeros, or an id with letters or a slash
("S-502", "K4711", "L 815", "47/11"); a service point of one or two digits; an e-mail
address; a phone number. Written forms: as registered; in lower or upper case; joined,
camel-joined or hyphenated; split by a space or a line break inside a word; with letters
glued before or after; with umlauts respelled (ä as ae or a, ß as ss); without the legal
form or the house number; a run of two or more of a company's words; a town's head
without its addition; an e-mail address with "(at)", or its local part or domain alone;
a number with separators between its digits, without its leading zeros, with a cue glued
before it, or an id's digits alone (also after "Standortnummer"); a surname the agent
reads beside a replaced first name or address ("Freitag, Anna"). How it checks them, in
its own squeezed form of the text (case folded, diacritics and the umlaut spellings
ä/ae/a and ß/ss folded, every character that is not a letter or digit removed), excusing
a hit only inside this case's placeholders: (a) a registered variant of five or more
letters or digits is a leak anywhere as a substring; (b) a shorter variant is a leak as
a whole word, also at a capital inside a compound and with the endings s, es, n, en; (c)
a person's name word equal to a generic word or a word the agent reads ("Damm", "Hof",
"Freitag") is a leak where it stands as a name (after a salutation, greeting or closing,
in a signature, beside a replaced name or address); a town that is a single generic
word, and each generic word of a longer town name ("Halle", "Halle (Saale)"), is a leak
where it stands as the name (after a postcode, after a house number and a comma, after
"in", "aus", "nach", "bei", "von", "Baustelle", "Firma", on a line of its own) and is
not checked where it is the common word (after an article, beside a word the agent
reads, in a hyphen compound); where neither can be decided the case is blocked as
unchecked; (d) a registered number of five or more significant digits is a leak as a
substring; of three or four, as a digit run with up to three separators between its
digits that is not part of a longer digit run, letters glued included; three digits are
excused only wholly inside a date, time or quantity with no letter glued to them, four
never; one or two digits are a leak only directly after an identifier cue (Kunde,
Kd.-Nr., Servicepunkt, Auftrag, Standort, Nr. ..., also glued: "Kunde12"); an id with
letters is a leak as a whole, any separator standing for its own, and by its digits
under the same rule; (e) e-mail addresses, URLs, IBANs, phone numbers, order and tax
numbers, unknown postcodes, long digit runs, a name after Herr/Frau, a large German city
and a word mixing Latin with letters of another script are leaks wherever they are not
this case's placeholders. Pseudonymisation of any other value shape or written form is
best effort (the replacer and the model pass), not a guarantee: a stored Feedback Case
is therefore still treated as personal data, readable only behind the UI login and the
skill API token.

What it cannot guarantee (the same list as in docs/compliance/checklist.md and
docs/architecture.md): (1) a name, company or place nobody registered that the patterns
miss is found only by the model (recall is not perfect); (2) a registered word shorter
than five letters glued into another word without a capital, glued to a digit, after a
single capital, or derived ("Kochbau", "Koch2", "UKoch" for Herr Koch, "Tölzer" for
Tölz); (3) spellings beyond the folding: letters spaced out ("K o c h"), misspellings
("Maier" for Meyer), nicknames, a full transliteration into another script, and
abbreviations other than "...str." ("Bahnhofspl.", "Kranzw.", "Neust."); (4) a person's
ambiguous name word written as the common word: in lower case, after an article, inside
a compound or hyphenated ("auf dem Hof", "der Damm", "Postmulde", "Damm-Baustelle" for
Herr Damm or Herr Post), or where the stored string holds no other word, in any case
("Damm", "DAMM." as a whole subject or field), and a name word the agent reads in a
common context ("Freitag, Mulde tauschen", "bitte Freitag anrufen" for Frau Freitag);
(5) a single generic word of a company, street or town in a common context, glued into
another word, or in a genitive or derived form ("die Logistik", "in der Halle" for the
town Halle, "Logistiks Mulde", "Hofer"); a generic word of a longer company or street
name on its own ("Nord" of "Wiesel Bau Service Nord GmbH"); part of a generic street
name ("Damm 5" for "Am Damm 5"); (6) a company with only generic words reordered or
abbreviated ("West Logistik" for "Logistik West AG", "BSN" for "Bau Service Nord GmbH");
(7) a one- or two-digit registered number without an identifier cue directly before it
("Kunde ist 12", "Kunde (12)", or after a word not in the cue list: "KNR", "Kto",
"Debitor", "customer"), and a number with its digit groups reordered ("11-47" for 4711);
(8) an e-mail local part or domain label shorter than five characters on its own.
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
# Words of a person's name field that are never the person's name: legal forms,
# salutations and titles, roles and departments, small words and mail words. Every other
# word of a registered person name is a name word, even one equal to a generic word
# ("Damm", "Hof", "Post", "West") or to a word the agent reads ("Freitag", "Holz"):
# those are ambiguous and replaced and verified by their context (`name_context`).
NON_NAME_WORDS = LEGAL_FORMS | {
    "herr", "herrn", "frau", "hr", "fr", "dr", "prof", "dipl", "ing", "kaufm", "mfg",
    "firma", "bauleitung", "bauleiter", "polier", "geschaftsfuhrung", "geschaftsfuhrer",
    "inhaber", "inhaberin", "ppa", "zusammen", "allerseits", "team", "office", "info",
    "kontakt", "mail", "bestellung", "auftrag", "auftrage", "dispo", "disposition",
    "noreply", "no", "reply", "einkauf", "buchhaltung", "kundenservice", "abteilung",
    "zentrale", "filiale", "verwaltung",
    "der", "die", "das", "den", "dem", "des", "ein", "eine", "von", "vom", "zum", "zur",
    "am", "an", "im", "in", "bei", "fur", "mit", "auf", "und", "oder", "the", "of", "and",
    "aus", "nach", "zu", "ich", "wir", "sie", "ihr", "ihre", "ihren", "ihnen", "uns",
    "euch", "van", "ter",
    "de", "com", "net", "org", "eu", "www", "http", "https", "gmx", "web", "gmail",
    "googlemail", "outlook", "hotmail", "yahoo", "online", "t", "freenet", "icloud",
}  # fmt: skip
# Roles that, after a name in brackets or after a comma, mark the word before as a name.
ROLE_WORDS = {
    "polier", "polierin", "bauleiter", "bauleiterin", "bauleitung", "disposition", "dispo",
    "disponent", "disponentin", "geschaftsfuhrer", "geschaftsfuhrerin", "inhaber",
    "inhaberin", "vorarbeiter", "vorarbeiterin", "fahrer", "fahrerin", "einkauf",
    "buchhaltung", "projektleiter", "projektleiterin", "architekt", "architektin",
    "sekretariat", "assistenz", "kollege", "kollegin", "mitarbeiter", "mitarbeiterin",
    "sachbearbeiter", "sachbearbeiterin", "leitung", "leiter", "leiterin", "werkstatt",
}  # fmt: skip
# Words that join a company's name words ("Müller und Partner", "Haus am See").
_CONNECTORS = {
    "der", "die", "das", "den", "dem", "des", "von", "vom", "zum", "zur", "am", "an", "im",
    "in", "bei", "fur", "mit", "auf", "the", "of", "and", "und",
}  # fmt: skip
# Words before a noun that make it the common word, not a name ("am Hof", "dem Damm").
DETERMINERS = {
    "der", "die", "das", "den", "dem", "des", "ein", "eine", "einen", "einem", "einer",
    "eines", "am", "im", "vom", "zum", "zur", "beim", "ins", "ans", "aufs", "ubers",
    "unser", "unsere", "unseren", "unserem", "unserer", "euer", "eure", "euren", "ihr",
    "ihre", "ihren", "ihrem", "ihrer", "sein", "seine", "seinen", "seinem", "seiner",
    "mein", "meine", "meinen", "meinem", "dein", "deine", "kein", "keine", "keinen",
    "keinem", "jeden", "jede", "jedem", "jeder", "diesen", "diese", "diesem", "dieser",
    "dieses", "welche", "welchen", "nachsten", "nachste", "kommenden", "kommende",
    "letzten", "letzte", "ubernachsten", "bis", "ab", "seit", "gegen", "vor", "uber",
    "the", "a", "this", "next", "last", "every", "until", "on", "by", "from",
}  # fmt: skip
# Before a word, these make it a name when no determiner stands between ("an Damm").
WEAK_NAME_CUES = {"an", "von", "bei", "mit", "fur", "durch", "via", "per", "ruckfragen"}
# Before a town, company or street word, these make it the name when no determiner
# stands between ("in Halle", "Baustelle Hof", "Firma Logistik"); see place_context.
PLACE_CUES = {
    "in", "aus", "nach", "bei", "von", "um", "richtung", "raum", "nahe", "stadt",
    "gemeinde", "ort", "ortsteil", "standort", "baustelle", "werk", "filiale",
    "niederlassung", "firma", "fa", "wohnort", "lieferort", "leistungsort",
}  # fmt: skip
# Labels of public mail providers: their domain names no one ("web.de", "t-online.de").
MAIL_PROVIDERS = {
    "gmx", "web", "gmail", "googlemail", "outlook", "hotmail", "yahoo", "online", "t",
    "freenet", "icloud", "posteo", "aol", "live", "me", "msn", "mail", "email", "arcor",
    "protonmail", "proton", "mailbox", "ionos", "telekom", "vodafone", "de", "com",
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
# Between the characters of a registered number: up to three characters that are not a
# letter or digit (spaces, dashes, dots, commas, slashes, brackets, line breaks ...).
_NUMBER_GAP = r"(?:_|[^\w\ue000\ue001\U000F0000-\U000FFFFD]){0,3}"


def _letter_beside(text: str, a: int, b: int, protected: list[tuple[int, int]]) -> bool:
    """A letter glued to text[a:b] on either side that is not part of a date, time or
    quantity around it ("K4711", "4711a"; not the "h" of "8:15h")."""

    def free(i: int) -> bool:
        return text[i].isalpha() and not any(pa <= i < pb for pa, pb in protected)

    return (a > 0 and free(a - 1)) or (b < len(text) and free(b))


def _town_place_word(form: str) -> bool:
    """A word of a longer town name that is a generic word or a word the agent reads
    ("Halle", "Hof", "Bad"), not a small connecting word ("am", "an der", "bei")."""
    return (
        len(form) >= 3
        and (form in GENERIC_WORDS or form in KEEP_WORDS)
        and form not in DETERMINERS
        and form not in _CONNECTORS
        and form not in PLACE_CUES
    )


def _sub_runs(indices: list[int]) -> list[tuple[int, int]]:
    """Every (first, last) of two or more adjacent indices: [1, 2, 3, 5] gives (1, 2),
    (1, 3), (2, 3)."""
    out = []
    runs: list[list[int]] = []
    for k in indices:
        if runs and k == runs[-1][-1] + 1:
            runs[-1].append(k)
        else:
            runs.append([k])
    for run in runs:
        for x in range(len(run)):
            for y in range(x + 1, len(run)):
                out.append((run[x], run[y]))
    return out


def _ascii_digits(text: str) -> str:
    """Digits of any script (fullwidth, Arabic-Indic ...) as 0-9, every other character
    where it was."""
    if text.isascii():
        return text
    return "".join(str(unicodedata.decimal(c)) if c.isdecimal() else c for c in text)


def _number_rx(real: str, gap: str) -> tuple[str, int]:
    """A pattern for a registered number and the count of its significant digits. A
    number of digits only is found with or without leading zeros and with letters glued
    to it, never inside a longer digit run ("815" not in "08152"); a number with letters
    ("L7", "K48213") as a whole token."""
    if real.isdigit():
        significant = real.lstrip("0") or "0"
        body = gap.join(significant)
        return rf"(?<!\d)(?:0{gap})*{body}(?!\d)", len(significant)
    body = gap.join(re.escape(c) for c in real)
    return rf"(?<![^\W_]){body}(?![^\W_])", len(real)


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


# A word broken at a line end ("Groß-\nmann", also in a quoted line "Groß-\n> mann"):
# matched as one word. A capital after the break is a compound ("Koch-\nBau"), kept.
LINE_BREAK_HYPHEN = re.compile(r"(?<=[^\W\d_])-[ \t]*\r?\n[ \t>]*(?=[a-zäöüß])")


def _fold(s: str) -> _Folded:
    chars: list[str] = []
    starts: list[int] = []
    ends: list[int] = []
    skip: set[int] = set()
    if "\n" in s:
        for m in LINE_BREAK_HYPHEN.finditer(s):
            skip.update(range(m.start(), m.end()))
    for i, c in enumerate(s):
        if i in skip:
            continue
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


def _provider(domain: str) -> bool:
    """A public mail provider's domain ("web.de", "t-online.de") names no one."""
    label = domain.split(".")[0]
    return all(base_form(w) in MAIL_PROVIDERS for w in _WORDS.findall(label))


def _rsqueeze(text: str) -> str:
    """The replacer's joined form: base form, letters and digits only ("BauService-Nord"
    -> "bauservicenord")."""
    return "".join(c for c in base_form(text) if c.isalnum())


# The vocabularies in base form (the lists above are written as people spell them).
LEGAL_FORMS = {base_form(w) for w in LEGAL_FORMS}
GENERIC_WORDS = {base_form(w) for w in GENERIC_WORDS}
KEEP_WORDS = {base_form(w) for w in KEEP_WORDS}
CITIES = {base_form(w) for w in CITIES}
NON_NAME_WORDS = {base_form(w) for w in NON_NAME_WORDS}
ROLE_WORDS = {base_form(w) for w in ROLE_WORDS}
DETERMINERS = {base_form(w) for w in DETERMINERS}
WEAK_NAME_CUES = {base_form(w) for w in WEAK_NAME_CUES}
PLACE_CUES = {base_form(w) for w in PLACE_CUES}
MAIL_PROVIDERS = {base_form(w) for w in MAIL_PROVIDERS}
# A mailbox name that names a role, not a person ("info@", "dispo@").
_ROLE_LOCAL_WORDS = NON_NAME_WORDS | GENERIC_WORDS | KEEP_WORDS
# A name word that equals a generic word or a word the agent reads: replaced and
# verified by its context (name_context), never left to chance.
AMBIGUOUS_NAME_WORDS = (GENERIC_WORDS - NON_NAME_WORDS) | KEEP_WORDS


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
STREET_NUMBER = re.compile(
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
    r"\b(?:Kunden?(?:-?(?:nummer|nr\.?))?|Kd\.?[ -]?Nr\.?|KdNr\.?|Kundennr\.?|Servicepunkt"
    r"(?:-?(?:nummer|nr\.?))?|Leistungsort|Standort(?:-?(?:nummer|nr\.?))?|SP|Nr\.?|Nummer"
    r"|Auftrag(?:s-?(?:nummer|nr\.?))?|Bestell(?:-?(?:nummer|nr\.?))|Vertrag(?:s-?(?:nummer"
    r"|nr\.?))?|Objekt(?:-?(?:nummer|nr\.?))?|Location(?:[ -]?ID)?|ID|Platz(?:-?nr\.?)?"
    r"|Behälter(?:-?nr\.?)|Containernummer|Container-?Nr\.?)[ \t.:#-]*"
)
# A lower-case letter followed by a capital: where a compound "KochBau" is split.
_CAMEL = re.compile(r"(?<=[a-zäöüß])(?=[A-ZÄÖÜ])")
_CAMEL_MARK = "\x1f"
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
    # An ambiguous person name word (AMBIGUOUS_NAME_WORDS), replaced by its context
    # (name_context) instead: "keep" if the agent reads it, "model" if the model flagged it.
    context: bool = False
    keep: bool = False
    model: bool = False


# --- where a word stands: name or common word --------------------------------------------

NAME = "name"  # a name: replaced, and a leak if it stays
COMMON = "common"  # the common word ("am Hof", "am Freitag"): kept
UNCLEAR = "unclear"  # cannot be decided: replaced unless the agent reads the word, a leak

_ROLE_AFTER = re.compile(
    r"^[ \t]*(?:\(|,[ \t]*|[ \t]-[ \t]|[ \t]*/[ \t]*)[ \t]*(?P<role>[^\W\d_]+)", re.IGNORECASE
)
_STRONG_BEFORE = re.compile(
    r"(?:\b(?:herrn?|frau|hr\.|fr\.|kollegen?|kollegin|dr\.|prof\.|mr\.?|mrs\.?|ms\.?)"
    r"[ \t]*(?:(?:dr|prof)\.[ \t]*)*(?:(?:von|van|de|zu|vom|ter)(?:[ \t]+(?:der|den))?[ \t]+)?"
    r"|(?:^|[.!?;:,][ \t]*)[ \t>]*(?:hallo|hi|hey|moin|servus|liebe[rs]?|dear|guten[ \t]+tag"
    r"|sehr[ \t]+geehrte[rs]?|i\.[ \t]?a\.|i\.[ \t]?v\.|ppa\.|" + _GREETING + r")\b[ \t,]*"
    r"(?:[^\W\d_]+\.?[ \t]+){0,2}"
    r"|^[ \t>]*(?:von|from|an|to|cc|gesendet[ \t]+von)[ \t]*:[ \t]*\"?(?:[^\W\d_]+[ \t,]+){0,2}"
    r"|\b[A-ZÄÖÜ]\.[ \t]*)$",
    re.IGNORECASE,
)
_NAME_AFTER = re.compile(r"^[ \t]*(?:<|schrieb\b|wrote\b|\[mailto)", re.IGNORECASE)
_CLOSING_LINE = re.compile(
    r"^[ \t>]*(?:" + _GREETING + r"|danke|vielen[ \t]+dank|thanks)\b[^\n]{0,40}$", re.IGNORECASE
)


def _words_of(text: str) -> list[str]:
    return re.findall(r"[^\W_]+", text)


def name_context(text: str, a: int, b: int, keep: bool, genitive: bool = False) -> str:
    """Whether the word at text[a:b] stands as a name (NAME), as the common word
    (COMMON) or cannot be told (UNCLEAR). The rule, in order:

    1. NAME after a salutation or title (Herr, Frau, Dr., Kollege), after a greeting or
       closing on its line (Hallo, Gruß, MfG, i. A., possibly with a first name between),
       in a quoted-reply header (Von:, An:), after an initial ("P."), before a role
       in brackets or after a comma ("(Polier)", ", Bauleiter"), before "schrieb" or an
       address in angle brackets, or on one of the three lines below a closing formula
       when that line holds at most four words.
    2. For a word the agent reads (keep): COMMON when a neighbour (two words either side
       in the same sentence) is a word the agent reads or holds a digit ("Freitag 10
       Uhr", "Mulde mit Holz", "Freitag passt").
    3. NAME after an/von/bei/mit/für with no article ("Rückfragen an Damm").
    4. COMMON after an article, a contraction, a possessive or a time preposition, also
       with one lower-case adjective between ("am Hof", "dem neuen Damm", "bis
       Freitag"); inside a hyphenated compound ("Recycling-Hof"); written in lower case;
       or when the whole text is this one word (a field value such as "Holz").
    5. A line of one to three capitalised words: NAME for a generic word, UNCLEAR for a
       word the agent reads.
    6. Anything else is UNCLEAR.

    A word the agent reads with a genitive "s" (`genitive`) is a NAME before a
    capitalised noun ("Freitags Mulde") and otherwise the adverb ("freitags"), COMMON.
    """
    if genitive and keep:
        # "Freitags Mulde": a possessive name before a noun; "freitags", "Freitags geht
        # es" is the adverb.
        follows = re.match(r"[ \t]+([^\W\d_]+)", text[b:])
        return NAME if follows and follows[1][:1].isupper() else COMMON
    line_start = text.rfind("\n", 0, a) + 1
    line_end = text.find("\n", b)
    line_end = len(text) if line_end < 0 else line_end
    before, after, word = text[line_start:a], text[b:line_end], text[a:b]
    if _STRONG_BEFORE.search(before) or _NAME_AFTER.match(after):
        return NAME
    role = _ROLE_AFTER.match(after)
    if role and base_form(role["role"]) in ROLE_WORDS:
        return NAME
    if line_start > 0:
        recent = [ln for ln in text[:line_start].split("\n")[:-1][-3:] if ln.strip()]
        line_words = _words_of(before + word + after)
        if (
            recent
            and any(_CLOSING_LINE.match(ln) for ln in recent)
            and len(line_words) <= 4
            and (
                all(w[:1].isupper() for w in line_words)
                or not any(
                    base_form(w) in KEEP_WORDS | DETERMINERS | NON_NAME_WORDS
                    for w in line_words
                    if w != word
                )
            )
            and not re.search(r"\d", before + after)
        ):
            return NAME
    # Neighbours within the sentence only.
    sentence_before = re.split(r"[.!?;](?=\s)", before)[-1]
    sentence_after = re.split(r"[.!?;](?=\s|$)", after)[0]
    prev = _words_of(sentence_before)[-2:]
    nxt = _words_of(sentence_after)[:2]
    if keep and any(base_form(w) in KEEP_WORDS or any(c.isdigit() for c in w) for w in prev + nxt):
        return COMMON
    tail = before.rstrip()
    if prev and tail.endswith(prev[-1]) and base_form(prev[-1]) in WEAK_NAME_CUES:
        return NAME
    if prev and base_form(prev[-1]) in DETERMINERS:
        return COMMON
    if len(prev) == 2 and prev[-1].islower() and base_form(prev[0]) in DETERMINERS:
        return COMMON
    if (a > 0 and text[a - 1] == "-") or after.startswith("-"):
        return COMMON
    if word[:1].islower():
        return COMMON
    if _words_of(text) == [word]:
        return COMMON  # the whole text is this word: a field value ("Holz")
    line_words = _words_of(before + word + after)
    if len(line_words) <= 3 and all(w[:1].isupper() for w in line_words) and "\n" in text:
        return UNCLEAR if keep else NAME
    return UNCLEAR


def beside_placeholder(text: str, a: int, b: int, bases: set[str]) -> bool:
    """Whether the capitalised word at text[a:b] stands right beside a name or address
    placeholder ("Freitag, Sascha", "Sascha Freitag", "Freitag" on the line above a
    placeholder street, "Freitag (Sascha)", "Freitag; kontakt1@..."): then it is part of
    that name, address or contact block. Only spaces, one punctuation mark (, ; : | / (
    < ) or one line break may stand between; not after an article ("am Freitag, Sascha
    kommt")."""
    if not text[a:b][:1].isupper():
        return False
    prev = _words_of(text[:a])[-1:]
    if prev and base_form(prev[0]) in DETERMINERS:
        return False
    left = re.search(r"([^\W_]+)[ \t]*(?:[,;:|/)>][ \t]*|\r?\n[ \t>]*)?$", text[:a])
    right = re.match(r"(?:[ \t]*[,;:|/(<]|[ \t]*\r?\n[ \t>]*|[ \t]+)[ \t]*([^\W_]+)", text[b:])
    return any(m and base_form(m[1]) in bases for m in (left, right))


_POSTCODE_BEFORE = re.compile(r"(?<!\d)\d{5}[ \t]*(?:\r?\n[ \t>]*)?$")
_HOUSE_NUMBER_BEFORE = re.compile(r"\d{1,4}[ \t]?[a-zA-Z]?[ \t]*,[ \t]*$")


def place_context(text: str, a: int, b: int, keep: bool = False) -> str:
    """Whether a town, company or street word equal to a generic word or a word the
    agent reads ("Halle", "Hof", "Logistik") stands at text[a:b] as the name (NAME), as
    the common word (COMMON) or cannot be told (UNCLEAR). The rule, in order:

    1. NAME after a postcode (also on the line above: "06108 Halle") or after a house
       number and a comma ("Am Ring 12, Halle").
    2. COMMON inside a hyphenated compound ("Lager-Halle"); after an article, a
       contraction, a possessive or a time preposition, also with one lower-case
       adjective between ("in der Halle", "auf dem Hof", "in der großen Halle").
    3. NAME after a place cue with no article between ("in Halle", "aus Hof",
       "Baustelle Halle", "Firma Logistik").
    4. For a word the agent reads (keep): COMMON when a neighbour (two words either side
       in the same sentence) is a word the agent reads or holds a digit.
    5. NAME on a line of one to three capitalised words (a signature or address line).
    6. Anything else is UNCLEAR (the verifier blocks the case if the word stays).
    """
    if _POSTCODE_BEFORE.search(text[max(0, a - 16) : a]):
        return NAME
    line_start = text.rfind("\n", 0, a) + 1
    line_end = text.find("\n", b)
    line_end = len(text) if line_end < 0 else line_end
    before, after, word = text[line_start:a], text[b:line_end], text[a:b]
    if _HOUSE_NUMBER_BEFORE.search(before):
        return NAME
    if (a > 0 and text[a - 1] == "-") or after.startswith("-"):
        return COMMON
    sentence_before = re.split(r"[.!?;](?=\s)", before)[-1]
    sentence_after = re.split(r"[.!?;](?=\s|$)", after)[0]
    prev = _words_of(sentence_before)[-2:]
    nxt = _words_of(sentence_after)[:2]
    if prev and base_form(prev[-1]) in DETERMINERS:
        return COMMON
    if len(prev) == 2 and prev[-1].islower() and base_form(prev[0]) in DETERMINERS:
        return COMMON
    if prev and before.rstrip().endswith(prev[-1]) and base_form(prev[-1]) in PLACE_CUES:
        return NAME
    if keep and any(base_form(w) in KEEP_WORDS or any(c.isdigit() for c in w) for w in prev + nxt):
        return COMMON
    line_words = _words_of(before + word + after)
    if len(line_words) <= 3 and all(w[:1].isupper() for w in line_words) and "\n" in text:
        return NAME
    return UNCLEAR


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
        self._known: list[tuple[str, str, bool]] = []  # (kind, value, model) to verify
        self.placeholders: set[str] = set()
        self._placeholder_bases: set[str] = set()
        self._collision = False
        self._slots: list[str] = []
        self._kept: set[str] = set()  # public values kept as they are (see `keep`)
        # Joined forms (letters and digits only, base form) -> placeholder: what the
        # squeeze pass replaces however the value is split, joined or glued.
        self._squeezed: dict[str, str] = {}
        self._from_address: set[str] = set()  # joined forms taken from an e-mail address
        # A town, company or street that is one generic word or one word the agent
        # reads ("Halle", "Logistik"): base form -> (placeholder, the agent reads it).
        self._places: dict[str, tuple[str, bool]] = {}
        self._emails: list[str] = []  # registered e-mail addresses, for the verifier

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

    def _token(
        self,
        form: str,
        kind: str,
        make: Callable[[], str],
        standalone: bool,
        *,
        context: bool = False,
        keep: bool = False,
        model: bool = False,
    ) -> str:
        """Register one word or phrase (in base form); returns its placeholder."""
        known = self._tokens.get(form)
        if known is not None:
            upgraded = _Token(
                known.kind,
                form,
                known.placeholder,
                known.standalone or standalone,
                context=(known.context or context) and not (known.standalone or standalone),
                keep=known.keep or keep,
                model=known.model or model,
            )
            if upgraded != known:
                self._tokens[form] = upgraded
                self._matcher = None
            return known.placeholder
        if form in self._placeholder_bases:
            # A real word equal to one of our placeholders: fail closed in verify().
            self._collision = True
        placeholder = make()
        while base_form(placeholder) == form:
            placeholder = make()
        self._tokens[form] = _Token(
            kind, form, placeholder, standalone, context=context, keep=keep, model=model
        )
        self._matcher = None
        if " " not in form:
            self._remember(placeholder)
        return placeholder

    def _name_word(self, word: str, kind: str) -> bool:
        form = base_form(word)
        if word.isdigit() or len(form) < 2:
            return False
        if kind == STREET and any(c.isdigit() for c in word):
            return False  # a house number ("12a")
        if kind == PERSON:
            return form not in NON_NAME_WORDS
        return form not in GENERIC_WORDS

    def _name(
        self, value: str | None, kind: str, make: Callable[[str, int, int], str], model=False
    ) -> str | None:
        """Register a name of one or more words and return its placeholder.

        Distinctive words are replaced on their own too. A person's name word equal to a
        generic word or a word the agent reads ("Damm", "Freitag") is replaced where it
        stands as a name (name_context), everywhere once the model flagged a generic one.
        Other words the agent reads and two-letter words are replaced inside the whole
        phrase (two-letter words on their own when the model flagged them). Every run of
        two or more name words is registered as a phrase too ("Meyer-Damm" of "Anna
        Meyer-Damm"), and a company also without its legal forms ("Logistik West" of
        "Logistik West AG"); a company whose words are all generic gets one placeholder
        for all of them."""
        if not value or not value.strip():
            return value
        words = list(_WORDS.finditer(value))
        if words and all(base_form(m[0]) in LEGAL_FORMS for m in words):
            return value  # "GmbH & Co. KG" alone identifies nobody
        named = [m for m in words if self._name_word(m[0], kind)]
        outs: list[str] = []
        replaced = False
        for m in words:
            word, form = m[0], base_form(m[0])
            if word.isdigit() or (kind == STREET and any(c.isdigit() for c in word)):
                outs.append(self.house_number(word) if kind == STREET else word)
                continue
            if m not in named:
                outs.append(word)
                continue
            i = named.index(m)
            make_one = lambda w=word, i=i: make(w, i, len(named))  # noqa: E731
            if kind == PERSON and form in AMBIGUOUS_NAME_WORDS:
                keep = form in KEEP_WORDS
                placeholder = self._token(
                    form, kind, make_one, model and not keep, context=True, keep=keep, model=model
                )
            elif kind == PERSON or form not in KEEP_WORDS:
                standalone = self.distinctive(word) or (
                    model and len(form) >= 2 and form not in KEEP_WORDS
                )
                placeholder = self._token(form, kind, make_one, standalone)
            else:  # a word the agent reads in a company, street or town: phrase only
                placeholder = self._token(form, kind, make_one, False)
            outs.append(_shape_case(word, placeholder))
            replaced = True
        town_words = [k for k, m in enumerate(words) if not m[0].isdigit()]
        if kind == CITY and len(town_words) >= 2:
            # A generic word of a longer town name ("Halle" of "Halle (Saale)", "Hof" of
            # "Hof/Saale"): a placeholder of its own, replaced where it stands as the
            # name ("in Halle", "Am Ring 12, Halle"; place_context).
            for k in town_words:
                form = base_form(words[k][0])
                if _town_place_word(form):
                    if base_form(outs[k]) == form:
                        outs[k] = self._remember(
                            self._token("\x00" + form, kind, lambda: self._next(CITY), False)
                        )
                    self._places.setdefault(form, (outs[k], form in KEEP_WORDS))
                    replaced = True
        if kind == COMPANY and replaced:
            # Two or more adjacent generic words beside a distinctive one ("Bau Service
            # Nord" of "Wiesel Bau Service Nord GmbH") get one placeholder in the name's
            # own placeholder, so the company's signature does not keep them.
            run: list[int] = []
            for k in [*range(len(words)), -1]:
                form = base_form(words[k][0]) if k >= 0 else ""
                plain = (
                    k >= 0
                    and form not in LEGAL_FORMS
                    and form not in _CONNECTORS
                    and not words[k][0].isdigit()
                    and base_form(outs[k]) == form
                )
                if plain:
                    run.append(k)
                    continue
                if len(run) >= 2:
                    core = " ".join(base_form(words[i][0]) for i in run)
                    outs[run[0]] = self._remember(
                        self._token("\x00" + core, kind, lambda: self._next(COMPANY), False)
                    )
                    for i in run[1:]:
                        outs[i] = ""
                run = []
        significant = [
            k
            for k, m in enumerate(words)
            if base_form(m[0]) not in LEGAL_FORMS and base_form(m[0]) not in _CONNECTORS
        ]
        # The name part of a street (without its house number) and of a town.
        name_part = [k for k, m in enumerate(words) if not any(c.isdigit() for c in m[0])]
        town = [k for k, m in enumerate(words) if not m[0].isdigit()]
        core_idx = {COMPANY: significant, STREET: name_part, CITY: town}.get(kind, [])
        if not replaced and core_idx:
            # Every word is generic ("Bau Service Nord GmbH", "Am Damm 5", "Halle"): one
            # placeholder for all of them, used inside the phrase; a single such word is
            # replaced where it stands as the name (place_context).
            first, last_ = core_idx[0], core_idx[-1]
            core = " ".join(base_form(m[0]) for m in words[first : last_ + 1])
            make_stem = (
                (lambda w=words[last_][0]: self._street_make(w))
                if kind == STREET
                else (lambda: self._next(kind))
            )
            stem = self._remember(self._token("\x00" + core, kind, make_stem, False))
            if first == last_ and len(core) >= 2:
                self._places.setdefault(core, (stem, core in KEEP_WORDS))
            outs[first] = stem
            for k in range(first + 1, last_ + 1):
                outs[k] = ""

        def rebuild(i: int, j: int) -> str:
            out = [outs[i]]
            for k in range(i + 1, j + 1):
                gap = value[words[k - 1].end() : words[k].start()]
                out.append(("" if not outs[k] and not outs[k - 1] else gap) + outs[k])
            return re.sub(r"[ \t]{2,}", " ", "".join(out)).strip()

        placeholder = (
            value[: words[0].start()] + rebuild(0, len(words) - 1) + value[words[-1].end() :]
            if words
            else value
        )
        spans: set[tuple[int, int]] = set()
        if len(words) >= 2:
            spans.add((0, len(words) - 1))
        if kind == PERSON:
            ends = [words.index(m) for m in named]
            spans |= {(i, j) for i in ends for j in ends if i < j and j - i <= 5}
        elif kind == COMPANY and significant:
            spans.add((significant[0], significant[-1]))
            # every run of two or more adjacent significant words, also part of a longer
            # run ("Bau Service Nord" and "Service Nord" of "Wiesel Bau Service Nord GmbH")
            for x, i in enumerate(significant):
                j = i
                for k in significant[x + 1 :]:
                    if k != j + 1:
                        break
                    j = k
                    spans.add((i, j))
            if significant[-1] - significant[0] + 1 > len(significant):
                # "Bau & Service" for "Bau und Service GmbH": without the connectors
                joined = "".join(words[k][0] for k in significant)
                self._squeeze_variant(joined, rebuild(significant[0], significant[-1]))
        elif kind == STREET and name_part:
            spans.add((name_part[0], name_part[-1]))  # the street without its number
        for i, j in sorted(spans):
            if i == j:
                continue
            real = value[words[i].start() : words[j].end()]
            fake = rebuild(i, j)
            if kind == COMPANY and (not fake.strip() or base_form(fake) == base_form(real)):
                # a run of generic words inside a company with a distinctive one ("Bau
                # Service Nord" of "Wiesel Bau Service Nord GmbH"): a placeholder of its own
                form = " ".join(base_form(m[0]) for m in words[i : j + 1])
                fake = self._remember(
                    self._token("\x00" + form, kind, lambda: self._next(COMPANY), False)
                )
            if base_form(fake) != base_form(real):
                form = " ".join(base_form(m[0]) for m in words[i : j + 1])
                self._token(form, kind, lambda f=fake: f, True)
                self._squeeze_variant(real, fake)
        for k, m in enumerate(words):
            form = base_form(m[0])
            if not outs[k] or base_form(outs[k]) == form:
                continue
            if self.distinctive(m[0]) and not (kind == PERSON and form in AMBIGUOUS_NAME_WORDS):
                self._squeeze_variant(m[0], outs[k])  # "Brümmel kamp", split at a line
            if kind == STREET and form.endswith("strase") and len(form) > 6:
                # "Hauptstr." for "Hauptstraße"
                short = re.sub(r"(?i)stra(?:ß|ss)e$", "str", outs[k])
                self._token(form[:-6] + "str", STREET, lambda s=short: s, True)
                self._squeeze_variant(re.sub(r"(?i)stra(?:ß|ss)e$", "str", m[0]), short)
        if kind in (COMPANY, STREET, CITY) and len(core_idx) == 1 and replaced:
            only = core_idx[0]
            form = base_form(words[only][0])
            if form in KEEP_WORDS:  # a town or company that is a word the agent reads
                self._places.setdefault(form, (outs[only], True))
        self._known.append((kind, value, model))
        return placeholder

    def _squeeze_variant(self, real: str, fake: str, address: bool = False) -> None:
        """Register the joined form of a real value for the squeeze pass (from five
        letters or digits on; shorter joined forms would match inside ordinary words)."""
        squeezed, fake_squeezed = _rsqueeze(real), _rsqueeze(fake)
        if len(squeezed) < LONG_TOKEN or fake_squeezed == squeezed:
            return
        if any(v in fake_squeezed for v in self._squeezed):
            # The placeholder keeps another registered value's words ("Transport Süd
            # Altmoor" for a found "Transport Süd UGhaus"): that value is replaced first.
            return
        if squeezed in self._from_address and not address:
            # A company or person named like an e-mail domain or mailbox keeps its own
            # placeholder, so the same company reads the same everywhere.
            self._from_address.discard(squeezed)
            self._squeezed[squeezed] = fake
            return
        if squeezed not in self._squeezed and address:
            self._from_address.add(squeezed)
        self._squeezed.setdefault(squeezed, fake)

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
            self._known.append((STREET, word, False))

    def street(self, value: str | None, model: bool = False) -> str | None:
        """A street with house number: the street words and the number are replaced."""
        return self._name(value, STREET, self._street_make, model)

    def address(self, value: str | None) -> None:
        """Register a one-line address as the directory writes it ("Am Hafen 5, 80999
        Musterstadt"): the street with its house number, the postcode and the town."""
        if not value:
            return
        for part in re.split(r"[,;\n]+", value):
            part = part.strip()
            m = re.fullmatch(r"(?:D-)?(\d{5})\s+(.+)", part)
            if m:
                self.postcode(m[1])
                self.city(m[2])
            elif re.search(r"\d", part):
                self.street(part)
            elif part:
                self.city(part)

    def _taken_numbers(self) -> set[str]:
        """Registered numbers (also without leading zeros) and number placeholders: a
        new placeholder must equal none of them, or it could hide a real number."""
        out = set(self.placeholders)
        for key in self._numbers:
            out |= {key, key.lstrip("0") or key}
        return out

    def _fresh(self, make: Callable[[], str]) -> str:
        taken = self._taken_numbers()
        fake = make()
        for _ in range(50):
            if fake not in taken and (fake.lstrip("0") or fake) not in taken:
                break
            fake = make()
        return fake

    def house_number(self, value: str) -> str:
        key = ("house", value)
        if key not in self._values:
            fake = self._fresh(lambda: str(self._rng.randint(1, 99)))
            self._values[key] = self._remember(fake)
        return self._values[key]

    def postcode(self, value: str | None) -> str | None:
        if not value:
            return value
        digits = re.sub(r"\D", "", value)
        if len(digits) != 5:
            return self.number(value)
        if digits not in self._numbers:
            while True:
                fake = self._fresh(
                    lambda: digits[:2] + "".join(str(self._rng.randint(0, 9)) for _ in range(3))
                )
                if fake != digits:
                    break
            self._numbers[digits] = self._remember(fake)
            self._number_kinds[digits] = "postcode"
            self._squeeze_variant(digits, fake)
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
            fake_key = re.sub(r"[\s-]", "", fake).upper()
            taken = self._taken_numbers()
            fake_digits = re.sub(r"\D", "", fake_key)
            # An id with letters: its digits alone must differ from the real ones too.
            plain = key.isdigit() or sum(c.isdigit() for c in key) <= keep
            if (
                fake_key != key
                and fake_key not in taken
                and (plain or fake_digits != re.sub(r"\D", "", key))
                and (plain or (fake_digits.lstrip("0") or fake_digits) not in taken)
            ):
                break
        self._numbers[key] = self._remember(fake)
        self._number_kinds[key] = NUMBER
        digits = re.sub(r"\D", "", key)
        if not key.isdigit() and digits and digits not in self._numbers:
            # An id with letters or separators ("S-502", "K4711", "47/11"): its digits
            # also on their own ("Standort 502", "Standortnummer 502", "xS-502a").
            fake_digits = re.sub(r"\D", "", fake)
            if fake_digits != digits:
                self._numbers[digits] = self._remember(fake_digits)
                self._number_kinds[digits] = NUMBER
        self._squeeze_variant(key, fake)
        if len(digits.lstrip("0")) >= LONG_TOKEN:
            self._squeeze_variant(digits.lstrip("0"), re.sub(r"\D", "", fake))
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
            self._emails.append(value)
            # The local part and the domain on their own ("p.damm (at) ...",
            # "logistik-west.example"): replaced by the squeeze pass.
            local_words = [base_form(w) for w in _WORDS.findall(local)]
            if not (len(local_words) == 1 and local_words[0] in _ROLE_LOCAL_WORDS):
                self._squeeze_variant(local, self._remember(f"kontakt{n}"), address=True)
            if domain and not _provider(domain):
                self._squeeze_variant(domain, self._remember(f"beispiel{n}.invalid"), True)
                self._squeeze_variant(label, self._remember(f"beispiel{n}"), address=True)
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
            fake = self._remember("".join(out))
            self._values[key] = fake
            # Its digits, also in the national form, wherever they stand later
            # ("Tel030-123 45 67", glued to a word, other separators).
            international = value.strip().startswith(("+", "00"))
            bare = digits.lstrip("0")
            national = "0" + bare[2:] if international and bare.startswith("49") else ""
            for form in {digits, national} - {""}:
                if form not in self._numbers and len(form) >= MIN_NUMBER:
                    self._numbers[form] = self._remember(re.sub(r"\D", "", fake))
                    self._number_kinds[form] = "phone"
                    self._squeeze_variant(form.lstrip("0"), re.sub(r"\D", "", fake))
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
            registered = self._is_registered(words)
            letters = [base_form(w) for w in words if not w.isdigit()]
            if not registered and not any(
                len(w) >= 2 and w not in GENERIC_WORDS | KEEP_WORDS for w in letters
            ):
                # Only generic words: taken as a phrase when it has two or more words
                # that are not all words the agent reads ("Logistik West"), else dropped.
                if len(letters) < 2 or all(w in KEEP_WORDS | LEGAL_FORMS for w in letters):
                    continue
                self.company(text, model=True)
                taken += 1
                continue
            if kind == CONTACT and "@" in text:
                self.email(text)
            else:
                self.known_text(text, kind if kind in (PERSON, STREET, CITY) else COMPANY, True)
            taken += 1
        return taken

    def _is_registered(self, words: list[str]) -> bool:
        """Whether a span is a registered value or made of registered name words: such
        a span is never dropped (add_spans)."""
        forms = [base_form(w) for w in words]
        if not forms:
            return False
        if " ".join(forms) in self._tokens:
            return True
        names = {f for f, t in self._tokens.items() if t.kind == PERSON and " " not in f}
        known = {" ".join(base_form(w) for w in _WORDS.findall(v)) for _, v, _ in self._known}
        return " ".join(forms) in known or all(f in names for f in forms)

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

    def _number_pattern(self, real: str) -> str:
        return _NUMBER_GAP.join(re.escape(c) for c in real)

    def _protected_spans(self, s: str) -> list[tuple[int, int]]:
        """Where dates, times, quantities, AVV codes and kept values stand in `s`."""
        spans = [m.span() for m in PROTECTED.finditer(s)]
        spans += [m.span() for m in AVV.finditer(s)]
        for kept in self._kept:
            spans += [m.span() for m in re.finditer(self._kept_pattern(kept), s)]
        return spans

    def _registered_numbers(self, s: str) -> str:
        """Every registered number (any length, also postcodes and phone digits), with
        up to three separators of any kind between its characters (spaces, dashes, dots,
        slashes, underscores, line breaks), with or without leading zeros, also glued to
        letters ("K4711", "KdNr4711", "4711a"), before anything is protected:

        - after an identifier cue (NUMBER_LABEL: Kunde, Kd.-Nr., Servicepunkt, Auftrag,
          Standort, Nr. ..., also glued: "SP12") it is replaced, whatever shape it has
          ("Kunde 4711 Container", "Kunde 17 09 04");
        - where it coincides with a date, time, quantity, AVV code or kept value without
          a cue and without a letter glued to it, it stays (the agent reads it; the
          verifier blocks the case for one of four or more digits: ambiguous);
        - elsewhere it is replaced from three digits on; one or two digits only after a
          cue ("Servicepunkt 7", never "3 Container")."""
        if not self._numbers:
            return s
        protected = self._protected_spans(s)
        found: list[tuple[int, int, str]] = []
        taken: list[tuple[int, int]] = []
        digits = _ascii_digits(s)
        for real in sorted(self._numbers, key=len, reverse=True):
            fake = self._numbers[real]
            pattern, size = _number_rx(real, _NUMBER_GAP)
            for m in re.finditer(pattern, digits, re.IGNORECASE):
                a, b = m.span()
                if any(a < tb and ta < b for ta, tb in taken):
                    continue
                inside = any(a < pb and pa < b for pa, pb in protected)
                if self._number_kinds.get(real) == "postcode" and m[0].isdigit() and not inside:
                    exact = POSTCODE.match(s, a)
                    if exact and exact.end() == b:
                        continue  # POSTCODE below replaces it and learns the town after it
                cued = re.search(rf"(?:{NUMBER_LABEL})$", s[max(0, a - 40) : a], re.IGNORECASE)
                glued = _letter_beside(s, a, b, protected)
                if cued or (size >= MIN_NUMBER and (glued or not inside)):
                    found.append((a, b, fake))
                    taken.append((a, b))
        out, last = [], 0
        for a, b, fake in sorted(found):
            out += [s[last:a], self._slot(fake)]
            last = b
        out.append(s[last:])
        return "".join(out)

    def _replace_squeezed(self, s: str) -> str:
        """The squeeze pass: every registered value of five or more letters or digits
        in its joined form ("bauservicenord", "amdamm", "pdamm", "47110"), found in the
        text with everything but letters and digits removed, so however it is split,
        joined, hyphenated, camel-cased or glued to other letters ("BauService Nord",
        "LogistikWest", "Brümmel kamp", "logistik-west.example")."""
        if not self._squeezed:
            return s
        folded = _fold(s)
        chars: list[str] = []
        where: list[int] = []
        for k, ch in enumerate(folded.text):
            if ch.isalnum():
                chars.append(ch)
            elif ch == _SLOT_OPEN or ch == _SLOT_CLOSE or ord(ch) >= _SLOT_BASE:
                chars.append("\x00")  # a placeholder or protected value: a barrier
            else:
                continue
            where.append(k)
        squeezed = "".join(chars)
        used = [False] * len(squeezed)
        hits: list[tuple[int, int, str]] = []
        for variant in sorted(self._squeezed, key=len, reverse=True):
            start = squeezed.find(variant)
            while start >= 0:
                end = start + len(variant)
                if not any(used[start:end]):
                    used[start:end] = [True] * (end - start)
                    a, b = folded.original(where[start], where[end - 1] + 1)
                    hits.append((a, b, self._squeezed[variant]))
                start = squeezed.find(variant, start + 1)
        for a, b, fake in sorted(hits, reverse=True):
            s = s[:a] + self._slot(_shape_case(s[a:b], fake)) + s[b:]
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

    def _replace_with(self, s: str, rx: re.Pattern, tokens: list[_Token]) -> str:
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
            out.append(self._slot(replacement.replace(_CAMEL_MARK, "")))
            last = b
        out.append(s[last:])
        return "".join(out)

    def _replace_tokens(self, s: str) -> str:
        """Every registered word and phrase, longest first, in any spelling; then short
        single words also at a capital inside a word ("KochBau")."""
        compiled = self._compiled()
        if compiled is None:
            return s
        s = self._replace_with(s, *compiled)
        short = [
            t
            for t in compiled[1]
            if " " not in t.form and len(t.form) < LONG_TOKEN and t.kind in (PERSON, COMPANY)
        ]
        if not short or not _CAMEL.search(s):
            return s
        rx = re.compile(
            "|".join(
                rf"(?P<t{i}>(?<![^\W_]){re.escape(t.form)}(?![^\W_]))" for i, t in enumerate(short)
            )
        )
        marked = _CAMEL.sub(_CAMEL_MARK, s)
        return self._replace_with(marked, rx, short).replace(_CAMEL_MARK, "")

    def _replace_context_names(self, s: str) -> str:
        """Ambiguous person name words ("Damm", "Freitag") where they stand as a name
        (name_context): NAME always; UNCLEAR unless the agent reads the word and the
        model did not flag it; COMMON never."""
        s = self._replace_places(s)
        tokens = [t for t in self._tokens.values() if t.context and not t.standalone]
        if not tokens:
            return s
        bases = {w for w in self._placeholder_bases if not w.isdigit()}
        for t in sorted(tokens, key=lambda t: len(t.form), reverse=True):
            folded = _fold(s)
            out, last = [], 0
            for m in re.finditer(
                rf"(?<![^\W_]){re.escape(t.form)}(?:'s|\u2019s|s)?(?![^\W_])", folded.text
            ):
                a, b = folded.original(m.start(), m.end())
                where = name_context(s, a, b, t.keep, genitive=m[0] != t.form)
                if where != NAME and beside_placeholder(s, a, b, bases):
                    where = NAME  # "Freitag, Sascha", "Freitag" above a replaced street
                if where == NAME or (where == UNCLEAR and (not t.keep or t.model)):
                    core = s[a:b]
                    tail = next((e for e in ("'s", "\u2019s", "s") if core.endswith(e)), "")
                    tail = tail if base_form(core) != t.form else ""
                    out += [
                        s[last:a],
                        _shape_case(core[: len(core) - len(tail)], t.placeholder) + tail,
                    ]
                    last = b
            out.append(s[last:])
            s = "".join(out)
        return s

    def _replace_places(self, s: str) -> str:
        """A town, company or street that is one generic word or one word the agent
        reads ("Halle", "Hof", "Logistik"), where it stands as the name (place_context:
        "in Halle", "06108 Halle", "Am Ring 12, Halle"): NAME always; UNCLEAR unless the
        agent reads the word; COMMON ("in der Halle", "auf dem Hof") never."""
        for form, (placeholder, keep) in sorted(self._places.items(), key=lambda x: -len(x[0])):
            folded = _fold(s)
            out, last = [], 0
            for m in re.finditer(rf"(?<![^\W_]){re.escape(form)}(?![^\W_])", folded.text):
                a, b = folded.original(m.start(), m.end())
                where = place_context(s, a, b, keep)
                if where == NAME or (where == UNCLEAR and not keep):
                    out += [s[last:a], _shape_case(s[a:b], placeholder)]
                    last = b
            out.append(s[last:])
            s = "".join(out)
        return s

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
        s = self._registered_numbers(s)  # before anything is protected
        s = self._protect_catalogue(s)
        s = self._protect(s)  # what the agent reads, before any number pattern
        self._find_names(s)
        s = STREET_NUMBER.sub(self._street, s)
        s = self._replace_squeezed(s)
        s = self._replace_tokens(s)
        s = POSTCODE.sub(lambda m: self._slot(self.postcode(m[0])), s)
        s = CODE_NUMBER.sub(lambda m: self._slot(self.number(m[0])), s)
        s = LONG_DIGITS.sub(lambda m: self._slot(self.number(m[0])), s)
        s = SENTINEL.sub(lambda m: self._slots[ord(m[1]) - _SLOT_BASE], s)
        return self._replace_context_names(s)

    # --- the verifier ---------------------------------------------------------------

    def _mask(self, text: str) -> str:
        """Blank out this case's own placeholders, as whole tokens only (a placeholder
        house number "41" must not hide a real postcode "41234"), keeping every other
        character where it was."""
        for p in sorted(self.placeholders, key=len, reverse=True):
            # a number or phone placeholder: also glued to letters ("SP571", "Tel030 ...")
            numeric = bool(re.fullmatch(r"[\d \t()+./-]+", p)) and p[:1].isdigit()
            # never a part of a longer digit run with a separator ("5" of "5.75 6")
            text = re.sub(
                rf"(?<!\d)(?<!\d[^\w\n]){re.escape(p)}(?!\d)(?![^\w\n]\d)"
                if numeric
                else rf"(?<![^\W_]){re.escape(p)}(?![^\W_])",
                lambda m: _MASK * len(m[0]),
                text,
                flags=re.IGNORECASE,
            )
        return text

    def _number_leaks(
        self, clean: str, masked: str, squeezed: str, regions: list[tuple[int, int]]
    ) -> set[str]:
        """Registered numbers (also postcodes and phone digits), compared by their
        significant digits (leading zeros dropped):

        - five or more: anywhere in the squeezed text, glued to anything;
        - three or four: as a digit run with up to three separators between the digits
          and any leading zeros, not inside a longer digit run, letters glued on either
          side allowed ("K4711", "4711a"); a leak, except a three-digit run without a
          cue and without a glued letter that lies whole inside a date, time, quantity,
          AVV code or kept value ("8.15 Uhr", "815 Tonnen");
        - one or two: the same run, a leak after an identifier cue (also glued: "SP12").
        """
        leaks: set[str] = set()
        protected = None
        for real, kind in self._number_kinds.items():
            label = f"known:{kind}"
            digits = re.sub(r"\D", "", real)
            significant = digits.lstrip("0") or digits
            if not real.isdigit():
                # An id with letters or separators ("S-502", "K4711", "47/11"): the whole
                # id, its separators as gaps and letters glued on either side ("xS-502a");
                # then its digits alone by the digit-run rule below ("Standort 502").
                whole = _squeeze(real)
                if len(whole) >= SQUEEZE_MIN and _found(whole, squeezed, regions):
                    leaks.add(label)
                chars = [c for c in _ascii_digits(real) if c.isalnum()]
                body = _VERIFY_GAP.join(re.escape(c) for c in chars)
                ascii_masked = _ascii_digits(masked)
                for m in re.finditer(rf"(?<!\d){body}(?!\d)", ascii_masked, re.IGNORECASE):
                    before = masked[max(0, m.start() - 40) : m.start()]
                    if re.search(rf"(?:{NUMBER_LABEL})$", before, re.I) or len(chars) >= MIN_NUMBER:
                        leaks.add(label)
                        break
                if not significant:
                    continue
            if len(significant) >= SQUEEZE_MIN:
                if _found(significant, squeezed, regions):
                    leaks.add(label)
                continue
            body = _VERIFY_GAP.join(significant)
            for m in re.finditer(rf"(?<!\d)(?:0{_VERIFY_GAP})*{body}(?!\d)", _ascii_digits(masked)):
                a, b = m.span()
                if re.search(rf"(?:{NUMBER_LABEL})$", masked[max(0, a - 40) : a], re.I):
                    leaks.add(label)
                    break
                if len(significant) < MIN_NUMBER:
                    continue
                if len(significant) == MIN_NUMBER:
                    if protected is None:
                        protected = self._protected_spans(clean)
                    # Whole inside a date, time or quantity, and no letter glued to it
                    # but the unit's own ("8:15h"): read as that, unambiguous.
                    if any(pa <= a and b <= pb for pa, pb in protected) and not _letter_beside(
                        masked, a, b, protected
                    ):
                        continue
                leaks.add(label)
                break
        return leaks

    def _context_leak(self, clean: str, masked: str, check: _Check) -> str | None:
        """NAME where an ambiguous word stands as a name, UNCLEAR where that cannot be
        told (both leaks), None where every occurrence is the common word."""
        worst = None
        if check.context:
            bases = {w for w in self._placeholder_bases if not w.isdigit()}
            folded = _fold(masked)
            for word, keep, everywhere in check.context:
                for m in re.finditer(
                    rf"(?<![^\W_]){re.escape(word)}(?:'s|\u2019s|s)?(?![^\W_])", folded.text
                ):
                    if everywhere:
                        return NAME
                    a, b = folded.original(m.start(), m.end())
                    where = name_context(masked, a, b, keep, genitive=m[0] != word)
                    if where != NAME and beside_placeholder(clean, a, b, bases):
                        where = NAME  # "Freitag, Sascha": masked, the name looked alone
                    if where == NAME:
                        return NAME
                    if where == UNCLEAR:
                        worst = UNCLEAR
        if check.places:
            folded = _fold(clean)
            for word, keep in check.places:
                for m in re.finditer(rf"(?<![^\W_]){re.escape(word)}(?![^\W_])", folded.text):
                    a, b = folded.original(m.start(), m.end())
                    where = place_context(clean, a, b, keep)
                    if where == NAME:
                        return NAME
                    if where == UNCLEAR:
                        worst = UNCLEAR
        return worst

    def _number_collision(self) -> bool:
        """A registered number equal to one of this case's number placeholders: a real
        occurrence could be taken for the placeholder."""
        fakes: set[str] = set()
        for p in self.placeholders:
            if re.fullmatch(r"[\d \t()+./-]+", p):
                digits = re.sub(r"\D", "", p)
                fakes |= {digits, digits.lstrip("0") or digits}
        for real in self._number_kinds:
            digits = re.sub(r"\D", "", real)
            if digits and (digits in fakes or (digits.lstrip("0") or digits) in fakes):
                return True
        return False

    def verify(self, texts: Iterable[str | None]) -> Verdict:
        """Fail closed: does any registered value or sensitive pattern remain? Does not
        use the replacer's matching or normalisation. Every registered value is checked
        again, whether or not the replacer chose to replace it (`_Check.of`):

        - its squeezed variants of SQUEEZE_MIN or more letters or digits (squeeze: case,
          diacritics, ß and ä/ae folded, everything but letters and digits removed) are
          searched as substrings of the squeezed text, with no boundary at all; a hit
          is a leak unless it lies whole inside one of this case's placeholders;
        - shorter words and phrases as whole words (also split at a capital, joined);
        - an ambiguous person name word with name_context, a town, company or street
          that is one generic word with place_context: a leak where it stands as the
          name, and where that cannot be told (`known:<kind>:unchecked`);
        - registered numbers by their digits (`_number_leaks`);
        - a value it cannot check at all is a leak (`known:<kind>:unchecked`).

        Then the patterns (e-mail, URL, IBAN, phone, order and tax numbers, postcodes,
        long digit runs, names after a salutation, large cities)."""
        leaks: set[str] = set()
        if self._collision or self._number_collision():
            leaks.add("collision")
        checks: list[tuple[str, _Check]] = []
        for kind, value, model in self._known:
            check = _Check.of(kind, value, model)
            if check is None:
                leaks.add(f"known:{kind}:unchecked")
            elif not check.empty:
                checks.append((kind, check))
        for value in self._emails:
            check = _Check.email(value)
            if check is None:
                leaks.add(f"known:{CONTACT}:unchecked")
            elif not check.empty:
                checks.append((CONTACT, check))
        forms = sorted({_squeeze(p) for p in self.placeholders} - {""}, key=len, reverse=True)
        for raw in texts:
            if not raw:
                continue
            clean = INVISIBLE.sub("", raw)
            masked = self._mask(clean)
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
            squeezed = _squeeze(clean)
            regions = _regions(squeezed, forms)
            # Dates, times, quantities, AVV codes; recognised before our placeholders are
            # masked, so a placeholder "03" cannot break the date "2026-12-03" apart.
            public = self._mask(PROTECTED.sub(" ", clean))
            plain, camel = _Check.forms(public)
            for kind, check in checks:
                if any(_found(v, squeezed, regions) for v in check.subs) or check.found_in(
                    plain, camel
                ):
                    leaks.add(f"known:{kind}")
                if check.context or check.places:
                    where = self._context_leak(clean, masked, check)
                    if where == NAME:
                        leaks.add(f"known:{kind}")
                    elif where == UNCLEAR:
                        leaks.add(f"known:{kind}:unchecked")
            for m in SALUTATION.finditer(public):
                name = m["name"] or m["capname"] or m["lowname"]
                if any(base_form(w) not in GENERIC_WORDS for w in _WORDS.findall(name)):
                    leaks.add("pattern:salutation")
            for word in _WORDS.findall(public):
                if base_form(word) in CITIES and self.distinctive(word):
                    leaks.add("pattern:city")
            if not clean.isascii() and _mixed_script(clean):
                leaks.add("pattern:mixed_script")
            leaks |= self._number_leaks(clean, masked, squeezed, regions)
            unkept = public
            for kept in sorted(self._kept, key=len, reverse=True):
                unkept = re.sub(self._kept_pattern(kept), " ", unkept)
            for name, rx in (
                ("postcode", POSTCODE),
                ("number", LONG_DIGITS),
                ("number", CODE_NUMBER),
            ):
                if rx.search(unkept):
                    leaks.add(f"pattern:{name}")
        return Verdict(not leaks, tuple(sorted(leaks)))


# --- the verifier's own normalisation ------------------------------------------------------
#
# Kept apart from the replacer's on purpose: the replacer folds "ä", "ae" and "a" to one
# letter and works on words; the verifier expands "ä" to "ae", drops nothing but what is
# not a letter or digit, and lets every "a", "o", "u" of a registered value match with
# or without a following "e", and "ss" match "ss" or "s".

# The threshold rule: a squeezed variant this long (letters or digits, in base form) is
# searched as a substring of the squeezed text, with no boundary; shorter ones only as
# whole words.
SQUEEZE_MIN = 5
_VERIFY_GAP = r"(?:_|[^\w\u25af]){0,3}"  # up to three non-letters, non-digits
_V_SPECIAL = {
    "æ": "ae", "œ": "oe", "ø": "oe", "ł": "l", "đ": "d", "ð": "d", "þ": "th", "\u0131": "i",
}  # fmt: skip


def _squeeze(text: str) -> str:
    """Case-folded, diacritics dropped, ä/ö/ü as ae/oe/ue, ß as ss, digits of any script
    as 0-9, and everything that is not a letter or digit removed: "BauService-\\nNord"
    -> "bauservicenord", "Müller" -> "mueller", "\uff14\uff17 11" -> "4711"."""
    out: list[str] = []
    for c in unicodedata.normalize("NFC", text):
        if c.isascii():
            if c.isalnum():
                out.append(c.lower())
            continue
        digit = unicodedata.decimal(c, None)
        if digit is not None:
            out.append(str(digit))
            continue
        start = len(out)
        for ch in unicodedata.normalize("NFKD", c.casefold()):
            if ch == "̈" and len(out) > start and out[-1] in "aou":
                out.append("e")
                continue
            if unicodedata.combining(ch):
                continue
            for x in _V_SPECIAL.get(ch, ch):
                if x.isalnum():
                    d = unicodedata.decimal(x, None)
                    out.append(str(d) if d is not None else x)
    return "".join(out)


def _mixed_script(text: str) -> bool:
    """A word that mixes Latin letters with letters of another script (a Latin name
    with one Cyrillic or Greek look-alike letter): a spelling no normalisation folds;
    the case blocks."""
    for word in re.findall(r"[^\W\d_]+", text):
        if word.isascii():
            continue
        latin = other = False
        for c in word:
            name = unicodedata.name(c, "")
            if name.startswith("LATIN") or c.isascii():
                latin = True
            elif c.isalpha() and not name.startswith(("FULLWIDTH LATIN", "MODIFIER")):
                other = True
        if latin and other:
            return True
    return False


@lru_cache(maxsize=4096)
def _variant_rx(variant: str) -> re.Pattern:
    """A squeezed variant as a pattern over squeezed text: each a/o/u with or without a
    following e (Müller = Mueller = Muller), ss as ss or s; overlapping hits."""
    parts, i = [], 0
    while i < len(variant):
        two = variant[i : i + 2]
        if two in ("ae", "oe", "ue"):
            parts.append(two[0] + "e?")
            i += 2
        elif variant[i] in "aou":
            parts.append(variant[i] + "e?")
            i += 1
        elif two == "ss":
            parts.append("ss?")
            i += 2
        else:
            parts.append(re.escape(variant[i]))
            i += 1
    return re.compile(f"(?=({''.join(parts)}))")


def _regions(squeezed: str, forms: list[str]) -> list[tuple[int, int]]:
    """Where this case's placeholders stand in a squeezed text (a number placeholder
    not inside a longer digit run), adjacent ones joined."""
    out = []
    for p in forms:
        i = squeezed.find(p)
        while i >= 0:
            j = i + len(p)
            if not (
                (p[0].isdigit() and i > 0 and squeezed[i - 1].isdigit())
                or (p[-1].isdigit() and j < len(squeezed) and squeezed[j].isdigit())
            ):
                out.append((i, j))
            i = squeezed.find(p, i + 1)
    # Placeholders standing side by side ("Musterulmenweg" + house number "45") form
    # one region: a hit made only of placeholder characters is no leak.
    merged: list[tuple[int, int]] = []
    for a, b in sorted(out):
        if merged and a <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    return merged


def _found(variant: str, squeezed: str, regions: list[tuple[int, int]]) -> bool:
    """A hit of the variant anywhere in the squeezed text that does not lie whole inside
    one of this case's placeholders."""
    for m in _variant_rx(variant).finditer(squeezed):
        a, b = m.start(), m.start() + len(m[1])
        if not any(ra <= a and b <= rb for ra, rb in regions):
            return True
    return False


_CHECK_SPECIAL = str.maketrans(
    {"ø": "o", "ł": "l", "đ": "d", "ð": "d", "þ": "th", "æ": "ae", "œ": "oe", "\u0131": "i"}
)
_CHECK_ENDING = r"(?:s|es|n|en)?"


@dataclass(frozen=True)
class _Check:
    """How the verifier looks for one registered value (the threshold rule):

    - `subs`: squeezed variants of SQUEEZE_MIN or more letters/digits (in base form),
      searched as substrings with no boundary: the whole value; every run of two or more
      of a person's name words; the company without its legal forms and every run of two
      or more of its significant words; the street without its house number (and
      "...str" for "...straße"); the e-mail address, its local part and its domain (not
      a public mail provider's); and each distinctive word (not a generic word, not a
      word the agent reads);
    - `phrases`, `words`: the shorter ones, as whole words in the word form (also split
      at a capital; a phrase also joined into one word), with a plural or genitive
      ending;
    - `context`: a person name word equal to a generic word or a word the agent reads,
      judged by name_context: (word, the agent reads it, a leak anywhere);
    - `places`: a company, street or town whose whole name is one generic word or one
      word the agent reads ("Logistik" of "Logistik GmbH", "Halle"), judged by
      place_context: (word, the agent reads it).

    A generic word of a longer town name ("Halle" of "Halle (Saale)") is judged by
    place_context too; a generic word that is part of a longer company or street name
    ("Nord" of "Bau Service Nord") is not checked on its own."""

    subs: tuple[str, ...] = ()
    phrases: tuple[str, ...] = ()
    words: tuple[str, ...] = ()
    context: tuple[tuple[str, bool, bool], ...] = ()
    places: tuple[tuple[str, bool], ...] = ()

    @property
    def empty(self) -> bool:
        return not (self.subs or self.phrases or self.words or self.context or self.places)

    @staticmethod
    def form(text: str) -> str:
        """Case, diacritics, ß, ae/oe/ue, whitespace, hyphens and words broken at a line
        end folded; words between single spaces."""
        text = LINE_BREAK_HYPHEN.sub("", text)
        t = unicodedata.normalize("NFKD", text.casefold())
        t = "".join(c for c in t if not unicodedata.combining(c)).translate(_CHECK_SPECIAL)
        t = re.sub(r"ae|oe|ue|ss", lambda m: m[0][0], t)
        return " " + " ".join(re.split(r"[\W_]+", t)).strip() + " "

    @classmethod
    def forms(cls, text: str) -> tuple[str, str]:
        """The form, and the form with compounds split at a capital ("KochBau")."""
        return cls.form(text), cls.form(_CAMEL.sub(" ", text))

    @classmethod
    def of(cls, kind: str, value: str, model: bool = False) -> _Check | None:
        """None: the value has a name word that cannot be checked safely (a single
        letter, say, of a value with nothing else to check)."""
        tokens = re.findall(r"[^\W_]+", unicodedata.normalize("NFC", value))
        parts = [(cls.form(t).strip().replace(" ", ""), _squeeze(t)) for t in tokens]
        parts = [(b, sq) for b, sq in parts if b and sq]
        if not parts or all(b in LEGAL_FORMS for b, _ in parts):
            return cls()  # nothing that names anyone ("GmbH & Co. KG")
        subs: set[str] = set()
        phrases: set[str] = set()
        words: set[str] = set()
        context: list[tuple[str, bool, bool]] = []
        places: list[tuple[str, bool]] = []

        def span(i: int, j: int) -> None:
            bases = [parts[k][0] for k in range(i, j + 1)]
            if len("".join(bases)) >= SQUEEZE_MIN:
                subs.add("".join(parts[k][1] for k in range(i, j + 1)))
            else:
                phrases.add(" ".join(bases))

        def alone(k: int) -> None:  # a distinctive word on its own
            base, squeezed = parts[k]
            if len(base) >= SQUEEZE_MIN:
                subs.add(squeezed)
            elif len(base) >= 2:
                words.add(base)

        if kind == PERSON:
            named = [
                k for k, (b, _) in enumerate(parts) if b not in NON_NAME_WORDS and not b.isdigit()
            ]
            longer = [k for k in named if len(parts[k][0]) >= 2]
            if named and not longer:
                return None
            for i in longer:
                for j in longer:
                    if i < j <= i + 5:
                        span(i, j)
            for k in longer:
                base = parts[k][0]
                if base in AMBIGUOUS_NAME_WORDS:
                    context.append((base, base in KEEP_WORDS, model and base not in KEEP_WORDS))
                else:
                    alone(k)
        else:
            if kind == COMPANY:
                core = [
                    k
                    for k, (b, _) in enumerate(parts)
                    if b not in LEGAL_FORMS and b not in _CONNECTORS and not b.isdigit()
                ]
            elif kind == STREET:  # the street without its house number ("12a")
                core = [k for k, (b, _) in enumerate(parts) if not any(c.isdigit() for c in b)]
            else:
                core = [k for k, (b, _) in enumerate(parts) if not b.isdigit()]
            if not core:
                return cls() if all(b.isdigit() for b, _ in parts) else None
            if len(parts) >= 2:
                span(0, len(parts) - 1)
            if core[-1] > core[0]:
                span(core[0], core[-1])
            if kind == COMPANY:
                if core[-1] - core[0] + 1 > len(core):  # without the connectors ("und")
                    bases = [parts[k][0] for k in core]
                    if len("".join(bases)) >= SQUEEZE_MIN:
                        subs.add("".join(parts[k][1] for k in core))
                    else:
                        phrases.add(" ".join(bases))
                # every run of two or more adjacent significant words ("Bau Service
                # Nord" and "Service Nord" of "Wiesel Bau Service Nord GmbH")
                for i, j in _sub_runs(core):
                    span(i, j)
            if kind == STREET:
                for k in core:
                    base, squeezed = parts[k]
                    if base.endswith("strase") and squeezed.endswith("strasse") and len(base) > 6:
                        subs.add(squeezed[: -len("strasse")] + "str")  # "Hauptstr."
            if len(core) == 1:
                base = parts[core[0]][0]
                if base in GENERIC_WORDS or base in KEEP_WORDS:
                    places.append((base, base in KEEP_WORDS))
                elif len(base) >= 2:
                    alone(core[0])
                elif not subs and not phrases:
                    return None
            else:
                for k in core:
                    base = parts[k][0]
                    if base not in GENERIC_WORDS and base not in KEEP_WORDS:
                        alone(k)
                    elif kind == CITY and _town_place_word(base):
                        # "Halle" of "Halle (Saale)": judged by place_context
                        places.append((base, base in KEEP_WORDS))
        return cls(
            tuple(sorted(subs)),
            tuple(sorted(phrases)),
            tuple(sorted(words)),
            tuple(context),
            tuple(places),
        )

    @classmethod
    def email(cls, value: str) -> _Check | None:
        """An e-mail address: the whole address, the local part (unless it is a single
        role word: "info", "dispo") and the domain (unless a public mail provider's)
        with and without its top-level domain, each as a squeezed variant; shorter than
        SQUEEZE_MIN, the address and the domain as whole words."""
        local, _, domain = value.partition("@")
        subs: set[str] = set()
        phrases: set[str] = set()

        def add(text: str, short_too: bool) -> None:
            squeezed = _squeeze(text)
            if len(cls.form(text).replace(" ", "")) >= SQUEEZE_MIN:
                subs.add(squeezed)
            elif short_too and len(squeezed) >= 2:
                phrases.add(cls.form(text).strip())

        add(value, True)
        local_words = cls.form(local).split()
        if local_words and not (len(local_words) == 1 and local_words[0] in _ROLE_LOCAL_WORDS):
            add(local, False)
        if domain and not _provider(domain):
            add(domain, True)
            add(domain.split(".")[0], False)
        if not subs and not phrases:
            return None
        return cls(tuple(sorted(subs)), tuple(sorted(phrases)))

    def found_in(self, form: str, camel: str | None = None) -> bool:
        for f in (form, camel) if camel else (form,):
            for phrase in self.phrases:
                joined = re.escape(phrase.replace(" ", ""))
                if re.search(rf" (?:{re.escape(phrase)}|{joined}){_CHECK_ENDING} ", f):
                    return True
            for word in self.words:
                if re.search(rf" {re.escape(word)}{_CHECK_ENDING} ", f):
                    return True
        return False
