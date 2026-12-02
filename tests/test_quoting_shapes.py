"""Reply shapes of common mail clients: what `strip_quoted` keeps of each (finding 13).

All names, addresses, dates and texts are invented. Each row is one shape: the Sender's
new text around a quote of one of ALC's own mails, as a client puts it together.
"""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import pytest

from alc.domain.quoting import strip_quoted
from alc.domain.replies import (
    banner,
    confirmation_request_reply,
    details_reply,
    reminder_reply,
)

OWN = confirmation_request_reply(
    "ALC-7F3K9Q2M8XWD",
    location="Beispiel Bau, Musterweg 1",
    container="Absetzmulde",
    waste_type="Bauschutt",
    action="tauschen",
    quantity=1,
    requested_date=date(2026, 12, 4),
).body
REMINDER = reminder_reply(
    "ALC-7F3K9Q2M8XWD",
    "confirmation",
    summary="Standort: Beispiel Bau, Musterweg 1\nBehälter: Absetzmulde\nAbfallart: Bauschutt",
).body
BANNERED = banner("erika@example.test") + "\n\n" + OWN
DETAILS = details_reply(
    "ALC-7F3K9Q2M8XWD",
    ["service_point", "requested_date"],
    [SimpleNamespace(container="Umleerbehälter 1,1 m³", waste_type="Papier")],
).body


def quoted(text: str, prefix: str = "> ") -> str:
    return "\n".join(prefix + line for line in text.splitlines())


def rewrapped(text: str, width: int = 40) -> str:
    """Re-wrap every line at `width` columns, the way some clients re-flow a copy."""
    out: list[str] = []
    for line in text.splitlines():
        current = ""
        for word in line.split():
            if current and len(current) + 1 + len(word) > width:
                out.append(current)
                current = word
            else:
                current = f"{current} {word}".strip()
        out.append(current)
    return "\n".join(out)


OUTLOOK_HEADERS = {
    "de": "Von: Service <svc@example.test>\nGesendet: Mittwoch, 2. Dezember 2026 10:15\n"
    "An: Erika Beispiel <erika@example.test>\n"
    "Betreff: [ALC-7F3K9Q2M8XWD] Bitte bestätigen Sie Ihren Auftrag",
    "en": "From: Service <svc@example.test>\nSent: Wednesday, December 2, 2026 10:15 AM\n"
    "To: Erika Beispiel <erika@example.test>\n"
    "Subject: [ALC-7F3K9Q2M8XWD] Bitte bestätigen Sie Ihren Auftrag",
    "fr": "De : Service <svc@example.test>\nEnvoyé : mercredi 2 décembre 2026 10:15\n"
    "À : Erika Beispiel\nObjet : [ALC-7F3K9Q2M8XWD] Bitte bestätigen Sie Ihren Auftrag",
    "es": "De: Service <svc@example.test>\nEnviado: miércoles, 2 de diciembre de 2026 10:15\n"
    "Para: Erika Beispiel\nAsunto: [ALC-7F3K9Q2M8XWD] Bitte bestätigen Sie Ihren Auftrag",
    "it": "Da: Service <svc@example.test>\nInviato: mercoledì 2 dicembre 2026 10:15\n"
    "A: Erika Beispiel\nOggetto: [ALC-7F3K9Q2M8XWD] Bitte bestätigen Sie Ihren Auftrag",
    "nl": "Van: Service <svc@example.test>\nVerzonden: woensdag 2 december 2026 10:15\n"
    "Aan: Erika Beispiel\nOnderwerp: [ALC-7F3K9Q2M8XWD] Bitte bestätigen Sie Ihren Auftrag",
    "pl": "Od: Service <svc@example.test>\nWysłano: środa, 2 grudnia 2026 10:15\n"
    "Do: Erika Beispiel\nTemat: [ALC-7F3K9Q2M8XWD] Bitte bestätigen Sie Ihren Auftrag",
}
RULE = "_" * 32

SHAPES = [
    # --- Gmail, Apple Mail, Yahoo, Samsung: attribution line + ">" quote -----------------
    (
        "gmail_de",
        "Ja, passt.\n\nAm Mi., 2. Dez. 2026 um 10:15 Uhr schrieb Service <svc@example.test>:\n\n"
        + quoted(BANNERED),
        "Ja, passt.",
    ),
    (
        "gmail_de_wrapped_header",
        "Ja\n\nAm Mi., 2. Dez. 2026 um 10:15 Uhr schrieb Zentek Service Team <\n"
        "svc@example.test>:\n" + quoted(OWN),
        "Ja",
    ),
    (
        "gmail_en",
        "Yes\n\nOn Wed, Dec 2, 2026 at 10:15 AM Service <svc@example.test> wrote:\n" + quoted(OWN),
        "Yes",
    ),
    (
        "gmail_en_wrapped_header",
        "Yes please\n\nOn Wed, Dec 2, 2026 at 10:15 AM Zentek Service Team <\n"
        "svc@example.test> wrote:\n" + quoted(OWN),
        "Yes please",
    ),
    (
        "apple_mail_de",
        "Ja bitte\n\n> Am 02.12.2026 um 10:15 schrieb Service <svc@example.test>:\n> \n"
        + quoted(OWN),
        "Ja bitte",
    ),
    (
        "yahoo_de",
        "Ja\n\n    Am Mittwoch, 2. Dezember 2026 um 10:15:03 MEZ hat Service "
        "<svc@example.test> Folgendes geschrieben:  \n \n " + BANNERED.replace("\n", "\n "),
        "Ja",
    ),
    (
        "name_schrieb_am",
        "Nein\n\nService <svc@example.test> schrieb am Mi., 2. Dez. 2026, 10:15:\n" + quoted(OWN),
        "Nein",
    ),
    (
        "name_schrieb_am_unquoted_merged_greeting",
        "Ja\n\nService <svc@example.test> schrieb am Mi., 2. Dez. 2026, 10:15:\n"
        + OWN.replace("Guten Tag,\n\nvielen", "Guten Tag, vielen"),
        "Ja",
    ),
    (
        "samsung_original_message",
        "Ja\n\n-------- Ursprüngliche Nachricht --------\nVon: Service\n"
        "Datum: 02.12.26 10:15\n" + BANNERED,
        "Ja",
    ),
    (
        "forwarded",
        "FYI\n\n---------- Forwarded message ---------\nFrom: Service\n" + BANNERED,
        "FYI",
    ),
    # --- Outlook header blocks (no ">", whole previous mail copied) ---------------------
    *[
        (f"outlook_{lang}", f"Antwort {lang}\n\n{header}\n\n{OWN}", f"Antwort {lang}")
        for lang, header in OUTLOOK_HEADERS.items()
    ],
    (
        "outlook_de_with_rule_and_banner",
        f"Ja, einverstanden.\n\n{RULE}\n{OUTLOOK_HEADERS['de']}\n\n{BANNERED}",
        "Ja, einverstanden.",
    ),
    (
        "outlook_en_with_rule",
        f"OK\n\n{RULE}\n{OUTLOOK_HEADERS['en']}\n\n{OWN}",
        "OK",
    ),
    (
        "outlook_bold_fields",
        "Passt.\n\n*Von:* Service <svc@example.test>\n*Gesendet:* Mittwoch, 2. Dezember "
        "2026 10:15\n*An:* Erika\n*Betreff:* [ALC-7F3K9Q2M8XWD] Bitte\n\n" + OWN,
        "Passt.",
    ),
    (
        "outlook_older_history_below_is_dropped",
        f"Bitte auf Montag.\n\n{OUTLOOK_HEADERS['de']}\n\n{OWN}\n\n"
        "Von: Erika Beispiel <erika@example.test>\nGesendet: Dienstag, 1. Dezember 2026 "
        "09:00\nAn: Service\nBetreff: Containertausch\n\nBitte die Mulde am Freitag tauschen.",
        "Bitte auf Montag.",
    ),
    (
        "outlook_inline_answers_in_unquoted_copy",
        f"{OUTLOOK_HEADERS['de']}\n\n"
        + OWN.replace(
            "Behälter: Absetzmulde\n", "Behälter: Absetzmulde\nNein, die große Mulde bitte.\n"
        ),
        "Nein, die große Mulde bitte.",
    ),
    # --- GMX / Web.de: "Gesendet:" comes first ------------------------------------------
    (
        "gmx_webde",
        "Ja\n \n \nGesendet: Mittwoch, 02. Dezember 2026 um 10:15 Uhr\n"
        'Von: "Service" <svc@example.test>\nAn: erika@example.test\n'
        "Betreff: [ALC-7F3K9Q2M8XWD] Bitte bestätigen Sie Ihren Auftrag\n" + OWN,
        "Ja",
    ),
    (
        "gmx_summary_fields_only",
        "Nein\n \nGesendet: Mittwoch, 02. Dezember 2026 um 10:15 Uhr\n"
        'Von: "Service" <svc@example.test>\nAn: erika@example.test\nBetreff: x\n'
        "Standort: Beispiel Bau\nDatum: Freitag, 04.12.2026",
        "Nein",
    ),
    # --- signatures, top-posted only-quote, bottom-posts, inline answers -----------------
    (
        "signature_then_quote",
        "Ja\n--\nErika Beispiel\nTel 0123 456789\n\n"
        "Am 02.12.2026 um 10:15 schrieb Service:\n" + quoted(OWN),
        "Ja\n--\nErika Beispiel\nTel 0123 456789",
    ),
    ("only_quote", "\n\nAm 02.12.2026 um 10:15 schrieb Service:\n" + quoted(OWN), ""),
    ("only_outlook_copy", f"\n\n{OUTLOOK_HEADERS['en']}\n\n{BANNERED}", ""),
    (
        "bottom_post",
        "Am 02.12.2026 um 10:15 schrieb Service:\n" + quoted(OWN) + "\n\nNein, bitte stornieren.",
        "Nein, bitte stornieren.",
    ),
    (
        "inline_answers",
        "Am 02.12.2026 um 10:15 schrieb Service:\n> Behälter: Absetzmulde\n"
        "Nein, bitte den 10 m³ Container\n> Datum: Freitag, 04.12.2026\nLieber Montag",
        "Nein, bitte den 10 m³ Container\nLieber Montag",
    ),
    (
        "inline_without_header",
        "> Behälter: Absetzmulde\nNein, bitte den 10 m³ Container\n"
        "> Datum: Freitag, 04.12.2026\nLieber Montag",
        "Nein, bitte den 10 m³ Container\nLieber Montag",
    ),
    ("nbsp_before_quote_marker", "Ja\n\n\u00a0> Standort: Beispiel Bau\n  > Menge: 1", "Ja"),
    (
        "nested_quote_markers",
        "Ja\n\nOn Wed, Dec 2, 2026 at 10:15 AM Service <svc@example.test> wrote:\n"
        + quoted(OWN, ">> "),
        "Ja",
    ),
    # --- unquoted copies of our own mail without any header ------------------------------
    (
        "rewrapped_own_summary_without_markers",
        "Stimmt nicht\n\n" + rewrapped(OWN),
        "Stimmt nicht",
    ),
    (
        "rewrapped_bannered_copy_narrow",
        "Ja gerne\n\n" + rewrapped(BANNERED, 28),
        "Ja gerne",
    ),
    (
        "mobile_outlook_footer_then_copy",
        "Nein\n\nGesendet von Outlook für iOS\n" + OWN,
        "Nein\n\nGesendet von Outlook für iOS",
    ),
    (
        "details_request_copy",
        f"Die blaue Tonne, am 7.12.\n\n{OUTLOOK_HEADERS['de']}\n\n{DETAILS}",
        "Die blaue Tonne, am 7.12.",
    ),
    (
        "details_request_rewrapped",
        "Die blaue Tonne bitte\n\n" + rewrapped(DETAILS, 35),
        "Die blaue Tonne bitte",
    ),
    (
        "reminder_copy_crlf",
        ("Bestätigt.\n\n" + OUTLOOK_HEADERS["de"] + "\n\n" + REMINDER).replace("\n", "\r\n"),
        "Bestätigt.",
    ),
    (
        "french_attribution",
        "Oui, merci\n\nLe mer. 2 déc. 2026 à 10:15, Service <svc@example.test> a écrit :\n"
        + quoted(OWN),
        "Oui, merci",
    ),
    (
        "sender_text_below_unquoted_copy",
        f"{OUTLOOK_HEADERS['de']}\n\n{OWN}\n\nNoch eine Frage: kommt der Fahrer vormittags?",
        "Noch eine Frage: kommt der Fahrer vormittags?",
    ),
    # --- false positives: the Sender's own sentences are not reply headers --------------
    (
        "sender_writes_am_schrieb",
        "Guten Tag,\nAm Montag schrieb ich Ihnen bereits. Bitte stornieren Sie den Auftrag.\nMfG",
        "Guten Tag,\nAm Montag schrieb ich Ihnen bereits. Bitte stornieren Sie den Auftrag.\nMfG",
    ),
    (
        "sender_writes_on_wrote",
        "Hello,\nOn Monday I wrote to you. Please cancel.\n",
        "Hello,\nOn Monday I wrote to you. Please cancel.",
    ),
    (
        "sender_von_line",
        "Ja.\nVon: Tor 3 aus anfahren\nDatum: Freitag passt",
        "Ja.\nVon: Tor 3 aus anfahren\nDatum: Freitag passt",
    ),
    (
        "sender_von_an_lowercase",
        "Bitte ändern.\nvon: Montag\nan: Dienstag verschieben",
        "Bitte ändern.\nvon: Montag\nan: Dienstag verschieben",
    ),
    (
        "sender_short_words_from_our_text",
        "Bitte\nMenge: 2\nDatum: Montag",
        "Bitte\nMenge: 2\nDatum: Montag",
    ),
]


@pytest.mark.parametrize(("body", "kept"), [s[1:] for s in SHAPES], ids=[s[0] for s in SHAPES])
def test_reply_shape(body, kept):
    assert strip_quoted(body) == kept


@pytest.mark.parametrize("body", [s[1] for s in SHAPES], ids=[s[0] for s in SHAPES])
def test_our_own_text_is_never_read_back(body):
    out = strip_quoted(body).casefold()
    for phrase in ("Absetzmulde", "Bauschutt", "Papier", "bestätigen", "aufgenommen", "TEST MODE"):
        assert phrase.casefold() not in out


def test_at_least_twenty_shapes():
    assert len(SHAPES) >= 20
