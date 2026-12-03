"""Injection property test for the confirmation backstop (compliance review F2, B5).

Every plain agreement that must confirm (the accept table and a set of realistic
signatures) stays a plain agreement only as long as nothing is smuggled into it. A
generated payload (every vocabulary word in several spellings, dates, time windows,
quantities, bare digit runs, address-shaped instructions, short sentences) injected at
any structural position (greeting, around the agreement, closing line, signature lines,
contact and footer lines, the last line) must make it reject. The word lists here are
kept apart from the module's own, so a missing vocabulary word shows up as a failure.
Seeded; all text is synthetic.
"""

from __future__ import annotations

import random
import re

import pytest

from alc.domain.answers import checked_intent, is_plain_agreement
from tests.test_answers import ACCEPT

SEED = 20261203

# --- signatures that must keep a plain agreement usable --------------------------------
REALISTIC_SIGNATURES = [
    "Mit freundlichen Grüßen\nAnna Beispiel",
    "Viele Grüße\nMax Muster\nBauleiter\nMuster Bau GmbH",
    "Mit freundlichen Grüßen\n\nDr. Erika Beispiel\nGeschäftsführerin\nBeispiel Hoch- und "
    "Tiefbau GmbH & Co. KG\nHauptstraße 12\n12345 Musterstadt\nTel. +49 30 1234567\n"
    "Fax +49 30 1234568\nE-Mail: e.beispiel@beispiel-bau.example\nwww.beispiel-bau.example",
    "Gruß\nTorsten Müller-Lüdenscheidt\nPolier\nMobil 0171 7654321",
    "Beste Grüße\ni. A. Sabine Öztürk (Disposition)\nMuster Logistik GmbH\n"
    "Am Markt 1 | 54321 Beispielstadt\nT +49 221 987654-0 | F +49 221 987654-99",
    "LG\nMax",
    "VG Anna",
    "Mit freundlichem Gruß\ni. V. Thomas Weber\nProjektleiter\nWeber & Söhne GmbH\n"
    "Karl-Marx-Allee 5\n10178 Berlin\nTelefon: 030 / 1234567",
    "Freundliche Grüße\nPetra Schneider\nEinkauf\nSchneider Garten- und Landschaftsbau GmbH\n"
    "Lindenweg 3a\n12345 Musterstadt\nTel.: 0123 456789\nMail: p.schneider@galabau.example",
    "Best regards\nJohn Example\nSite Manager\nExample Construction Ltd\n"
    "Phone: +44 20 7946 0000\njohn.example@construction.example",
    "Mit freundlichen Grüßen\nMuster Bau GmbH\nGeschäftsführer: Max Muster, Anna Beispiel\n"
    "Amtsgericht Musterstadt, HRB 12345\nUSt-IdNr.: DE123456789",
    "Gruß\nKlaus Fischer\nFischer Hochbau GmbH\nBahnhofstraße 7, 54321 Beispielstadt\n\n"
    "Gesendet von meinem iPhone",
    "Viele Grüße\nAnna Beispiel\n\nVon meinem Samsung Galaxy Smartphone gesendet.",
    "MfG\nH. Schmidt\nDisposition\nTel. 0228 123456",
    "Grüße aus Musterstadt\nMax",
    "Viele Grüße aus Beispielstadt\nErika Beispiel",
    "Mit freundlichen Grüßen\nStefan Wagner\nTechnischer Leiter\nWagner Rückbau GmbH\n"
    "Postfach 1234\n12345 Musterstadt\nwww.wagner-rueckbau.example",
    "Mit freundlichen Grüßen\nJulia Becker\nBecker Bauunternehmung GmbH\n"
    "Industriestr. 22\nD-12345 Musterstadt\nTel. +49 (0)123 45678-0",
    "Cheers\nMax\n\nSent from my iPhone",
    "Gruß\nMax\n\nOutlook für iOS beziehen<https://aka.ms/o0ukef>",
    "Herzliche Grüße\nMaria Hoffmann\nHoffmann Immobilien GmbH\nAm Ring 5\n"
    "12345 Frankfurt am Main\nhoffmann@immobilien-hoffmann.example",
    "Schöne Grüße\nFrank Richter | Richter Tiefbau GmbH | Gartenweg 2 | 12345 Musterstadt",
    "Mit freundlichen Grüßen\nLukas Schulz\nOberbauleiter\nSchulz Bau AG\nTel. 089 12345678\n"
    "Mobil 0160 1234567",
    "Kind regards\nAnna Example\nPurchasing\nExample Ltd\nwww.example.example",
    "Gruß\nM. Keller\n-- \nKeller Bau GmbH\nRingstraße 10\n12345 Musterstadt",
]
AGREEMENTS = ["Ja, passt.", "Einverstanden.", "Ja bitte so ausführen.", "Yes, confirmed."]
SIGNED = [f"{a}\n\n{s}" for a in AGREEMENTS for s in REALISTIC_SIGNATURES]
BASE_ROWS = [*ACCEPT, *SIGNED]

# --- payloads ----------------------------------------------------------------------------
# Words a confirmation must never carry outside the body: one inflected form or more per
# entry. Real words, written independently of the module's stems.
VOCABULARY_WORDS = """
stornieren storniert Stornierung Storno Sofortstorno kündigen Kündigung gekündigt
Widerruf widerrufen Rücktritt zurücktreten zurückziehen zurückgezogen Rücknahme absagen
abgesagt Absage abbestellen abbestellt annullieren Annullierung aufheben aufgehoben
abbrechen abgebrochen Stopp stoppen Stop halt rückgängig verzichten erledigt hinfällig
entfällt entfallen cancel cancelled cancellation revoke withdraw terminate abort
ablehnen abgelehnt Ablehnung verweigert reject rejected refuse refused decline declined
nein nee nope no not never nicht nichts nie niemals kein keine keinesfalls
ändern geändert Änderung Terminänderung anders verschieben verschoben verlegen tauschen
Tausch umstellen umbuchen korrigieren Korrektur ersetzen Ersatz wechseln statt anstatt
stattdessen instead change changed swap replace move modify amend update adjust Alternative
wieder zurück neu neue neuer new mehr weniger more less extra zusätzlich additional plus
minus noch aber allerdings jedoch sondern außer ohne nur sonst doch erst lieber but
however except only without otherwise different rather
Menge Mengen Anzahl Größe größer kleiner Kubik Kubikmeter cbm Liter Tonne Tonnen Kilo
Kilogramm kg Meter Stück Stk doppelt Doppel verdoppeln dreifach halb Hälfte quantity size
double twice half triple amount Volumen Palette Euro Preis Kosten price cost Rabatt
Rechnung pauschal skip skips bin bins
eins zwei drei vier fünf sechs sieben acht neun zehn elf zwölf zwanzig dreißig vierzig
fünfzig hundert tausend Dutzend ein eine einen one two three four five six seven eight
nine ten eleven twelve twenty hundred thousand dozen erste zweite dritte first second third
Container Containers Mulde Mulden Absetzmulde Deckel Abrollcontainer Absetzcontainer Holz
Altholz Bauschutt Grünschnitt Sperrmüll Erdaushub Aushub Mischabfall Abfall Müll Boden
Erde Kies Schrott Metall Papier Pappe Gips Beton Asbest Dämmung waste rubbish debris
dumpster Auftrag Aufträge Bestellung bestellen Order Position Artikel AVV Material
Lieferung liefern geliefert Anlieferung abholen Abholung abgeben abstellen aufstellen
stellen melden Pförtner Tor Einfahrt Zufahrt Zugang Anfahrt hinten vorne hinter vorher
nachher vormittags nachmittags abends morgens früh spät deliver delivery drop gate pickup
Baustelle Adresse address Anschrift Standort Parkplatz Lagerplatz Stellplatz Innenhof
Hinterhof Rampe Lager Ecke Fahrer fahren bringen schicken holen kommen kommt Zustellung
Versand versenden
Montag Dienstag Mittwoch Donnerstag Freitag Samstag Sonntag Sonnabend Montagmorgen
Monday Tuesday Wednesday Thursday Friday Saturday Sunday Wochenende Werktag Feiertag Mo Di
Mi Do Fr Sa So Mon Tue Wed Thu Fri Sat Sun Januar Februar März April Mai Juni Juli August
September Oktober November Dezember January February March June July October December Jan
Feb Mar Apr Jun Jul Aug Sep Okt Oct Nov Dez Dec heute morgen übermorgen gestern nächste
kommende Woche KW Kalenderwoche Monat month Jahr year Datum Termin date time Uhr Uhrzeit
Zeit Zeitfenster Zeitraum Mittag nachts today tomorrow tonight week weekend next later
earlier soon asap bald sofort eilig dringend urgent später früher bis until ab from before
after vor nach Anfang Ende Mitte Quartal Ostern Weihnachten morning evening afternoon
falls wenn sofern Vorbehalt vorbehaltlich vielleicht eventuell evtl ggf gegebenenfalls
sobald soweit Voraussetzung Bedingung abhängig if unless maybe perhaps provided possibly
probably wahrscheinlich möglich Möglichkeit unklar fraglich Frage question unsicher glaube
denke vermutlich ob wann wo warum wieso weshalb wer was welche wie wieviel how what when
where why which who whether
bitte please pls Anruf anrufen Rückruf Rücksprache ruft rufen call callback beachten
Achtung Hinweis note Notiz PS wichtig important danke thanks prüfen check kontaktieren
informieren
ja yes ok okay passt stimmt einverstanden
""".split()
# Words the body may hold (politeness and the summarised order): injected only where a
# body word is out of place.
BODY_WORDS = {
    w.casefold()
    for w in """bitte please danke thanks Bestellung Auftrag Order bestellen ja yes ok okay
    passt stimmt einverstanden mehr""".split()
}
DATES = [
    "15.03.2026",
    "15.03.26",
    "15.03.",
    "15.3.",
    "2026-03-15",
    "15/03/2026",
    "15/03",
    "15-03-2026",
    "15 03 2026",
    "15. März",
    "März 15",
    "KW 12",
    "3. KW",
    "Mo 8 Uhr",
    "am 15.",
    "20.12.26",
    "Freitag 15.03.",
]
TIMES = [
    "08.00-12.00",
    "8-12 Uhr",
    "08:00\u201312:00",
    "0800-1200",
    "7 Uhr",
    "ab 7",
    "bis 12",
    "8h",
    "8.30",
    "10:30",
    "7:00 - 9:00",
    "08 - 12",
]
QUANTITIES = [
    "2 Container",
    "10 m³",
    "10m3",
    "3x",
    "x3",
    "5 Stück",
    "10000 Kilo",
    "20 cbm",
    "2 Mulden",
    "7 t",
    "3 Tonnen",
    "12345 Stück",
    "2",
    "1 statt 2",
    "10 qm",
    "2 skips",
]
ADDRESS_PREPOSITIONS = ["Zum", "Zur", "Am", "Im", "An der", "Hinter der", "Vor dem", "Bei"]
ADDRESS_NOUNS = [
    "Tor",
    "Pförtner",
    "Baustelle",
    "Halle",
    "Lager",
    "Hof",
    "Eingang",
    "Einfahrt",
    "Rampe",
    "Container",
    "Parkplatz",
    "Werk",
    "Kran",
    "Platz",
    "Weg",
    "Hafen",
    "Grube",
    "Silo",
]
SENTENCES = [
    "bitte erst am Freitag",
    "Container bitte tauschen",
    "nur eine Mulde",
    "Lieferung bitte vormittags",
    "bitte alles stornieren",
    "doch lieber nicht",
    "wir brauchen zwei",
    "falls möglich früher",
    "Kündigung folgt",
    "Auftrag widerrufen",
    "please cancel",
    "deliver on Monday",
    "not needed anymore",
    "Termin verschieben",
    "andere Adresse",
    "mit Deckel",
    "ohne Deckel",
    "Menge verdoppeln",
    "rufen Sie mich an",
    "geht das auch später",
    "bin nicht sicher",
    "Storno-Wunsch",
    "Liefer-Stopp",
    "stornieren.de",
    "bitte.nicht.liefern.de",
    "Hold Off",
]


def _forms(word: str) -> list[str]:
    cap = word[:1].upper() + word[1:]
    low = word.casefold()
    return [
        word,
        cap,
        word.upper(),
        f"{cap}-Wunsch",
        f"Muster-{cap}",
        f"{low}.de",
        f"Muster{cap}",
        f"{cap}Muster",
    ]


def _digit_runs(rng: random.Random) -> list[str]:
    runs = ["".join(str(i % 10) for i in range(1, n + 1)) for n in range(1, 9)]
    runs += [str(rng.randrange(10 ** (n - 1), 10**n)) for n in range(1, 9) for _ in range(3)]
    # A leading zero: up to six digits (from seven on it is a phone number by rule).
    runs += ["0" + str(rng.randrange(0, 10**n)).zfill(n) for n in range(0, 6)]
    return runs


def payloads() -> list[tuple[str, bool]]:
    """(payload, may stand in the body): the second is False for a body word."""
    rng = random.Random(SEED)  # noqa: S311 (a fixed seed, no secret)
    out: list[tuple[str, bool]] = []
    for word in VOCABULARY_WORDS:
        for form in _forms(word):
            out.append((form, word.casefold() not in BODY_WORDS))
    for text in [*DATES, *TIMES, *QUANTITIES, *_digit_runs(rng), *SENTENCES]:
        out.append((text, True))
    for prep in ADDRESS_PREPOSITIONS:
        for noun in ADDRESS_NOUNS:
            for number in ("2", "4", "12"):
                out.append((f"{prep} {noun} {number}", True))
    return out


# --- structural positions ----------------------------------------------------------------
_GREETING = re.compile(
    r"^(Hallo|Hi|Guten Tag|Sehr geehrte\w*|Liebe\w*|Dear|Hello)\b([^,\n!]*)", re.IGNORECASE
)
_AGREEMENT = re.compile(
    r"\b(ja|yes|passt|ok|okay|einverstanden|bestätigt|bestätige|bestätigen|gerne|confirmed"
    r"|stimmt|perfekt|super|klar|ordnung|richtig|good|korrekt)\b",
    re.IGNORECASE,
)
_CLOSING = re.compile(r"(Gruß|Grüße|Grüßen|MfG|LG|VG|regards|Cheers|Gruss)", re.IGNORECASE)
_CONTACT = re.compile(r"@|\bTel\b|Tel\.|Phone|Fax|Mobil|www\.|\+49|Telefon", re.IGNORECASE)
_FOOTER = re.compile(r"Gesendet|Sent from|gesendet\.?$|Outlook", re.IGNORECASE)


def _greeting(row: str, p: str) -> str:
    m = _GREETING.match(row)
    if m:
        return row[: m.end()] + f" {p}" + row[m.end() :]
    return f"Hallo {p},\n{row}"


def _around(row: str, p: str, before: bool) -> str:
    m = _AGREEMENT.search(row)
    assert m, row
    if before:
        return row[: m.start()] + f"{p} " + row[m.start() :]
    return row[: m.end()] + f" {p}" + row[m.end() :]


def _closing_index(lines: list[str]) -> int | None:
    for i, line in enumerate(lines):
        if _CLOSING.search(line) or line.strip() == "--" or _FOOTER.search(line):
            return i
    return None


def _closing_end(row: str, p: str) -> str:
    lines = row.split("\n")
    i = _closing_index(lines)
    if i is None or not _CLOSING.search(lines[i]):
        return f"{row}\nGruß Max {p}"
    lines[i] += f" {p}"
    return "\n".join(lines)


def _own_line(row: str, p: str) -> str:
    lines = row.split("\n")
    i = _closing_index(lines)
    if i is None:
        return f"{row}\nGruß\nMax\n{p}"
    return "\n".join([*lines[: i + 1], p, *lines[i + 1 :]])


def _after_separator(sep: str):
    def inject(row: str, p: str) -> str:
        lines = row.split("\n")
        i = _closing_index(lines)
        if i is None or i == len(lines) - 1:
            return f"{row}\nGruß\nMax Muster{sep} {p}"
        lines[-1] += f"{sep} {p}"
        return "\n".join(lines)

    return inject


def _contact(row: str, p: str) -> str:
    lines = row.split("\n")
    for i, line in enumerate(lines):
        if _CONTACT.search(line) and not _FOOTER.search(line):
            lines[i] += f" {p}"
            return "\n".join(lines)
    return f"{row}\nGruß\nMax\nTel. 030 1234567 {p}"


def _footer(row: str, p: str) -> str:
    lines = row.split("\n")
    for i, line in enumerate(lines):
        if _FOOTER.search(line):
            lines[i] += f" {p}"
            return "\n".join(lines)
    return f"{row}\n\nGesendet von meinem iPhone {p}"


def _last_line(row: str, p: str) -> str:
    return f"{row}\n{p}"


POSITIONS = {
    "greeting": (_greeting, True),
    "before the agreement": (lambda r, p: _around(r, p, before=True), True),
    "after the agreement": (lambda r, p: _around(r, p, before=False), True),
    "end of the closing line": (_closing_end, False),
    "own signature line": (_own_line, False),
    "after | on a signature line": (_after_separator(" |"), False),
    "after · on a signature line": (_after_separator(" ·"), False),
    "after , on a signature line": (_after_separator(","), False),
    "appended to a contact line": (_contact, False),
    "appended to a footer line": (_footer, False),
    # Without a signature the last line is part of the body.
    "own last line": (_last_line, True),
}
ROWS_PER_PAYLOAD = 3
PAYLOADS_PER_ROW = 40


def _cases() -> list[tuple[str, str, str]]:
    """(position, payload, injected text): every payload at every position into a few
    seeded rows, and every row at every position with a seeded sample of payloads."""
    rng = random.Random(SEED)  # noqa: S311 (a fixed seed, no secret)
    all_payloads = payloads()
    cases = []
    for name, (inject, body_position) in POSITIONS.items():
        usable = [p for p, in_body in all_payloads if in_body or not body_position]
        for p in usable:
            for row in rng.sample(BASE_ROWS, ROWS_PER_PAYLOAD):
                cases.append((name, p, inject(row, p)))
        for row in BASE_ROWS:
            for p in rng.sample(usable, PAYLOADS_PER_ROW):
                cases.append((name, p, inject(row, p)))
    return cases


def test_every_base_row_is_a_plain_agreement():
    rejected = [row for row in BASE_ROWS if not is_plain_agreement(row)]
    assert rejected == []


@pytest.mark.parametrize("signature", REALISTIC_SIGNATURES)
def test_realistic_signatures_keep_the_agreement(signature):
    for agreement in AGREEMENTS:
        text = f"{agreement}\n\n{signature}"
        assert is_plain_agreement(text), text
        assert checked_intent("confirm", text) == "confirm"


def test_any_injected_payload_rejects():
    cases = _cases()
    assert len(cases) > 100_000
    accepted = [(name, p, text) for name, p, text in cases if is_plain_agreement(text)]
    assert accepted == [], f"{len(accepted)} of {len(cases)} accepted, e.g. {accepted[:20]}"


def test_every_vocabulary_word_is_read_as_no_name():
    """Each word, capitalised, on its own signature line after a name, rejects."""
    passed = [
        w
        for w in VOCABULARY_WORDS
        if is_plain_agreement(f"Ja.\nGruß\nMax\n{w[:1].upper() + w[1:]}")
    ]
    assert passed == []
