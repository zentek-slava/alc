"""Quoted text is removed from a Sender's reply before the language model sees it (S9).

Reply shapes imitate Outlook and Gmail; all names, addresses and texts are invented.
"""

from __future__ import annotations

import pytest

from alc.domain.quoting import strip_quoted
from alc.domain.replies import confirmation_request_reply, details_reply
from tests.test_orders_domain import entry

SUMMARY = confirmation_request_reply(
    "ALC-0123456789AB",
    location="Baustelle Nord, Musterweg 1, 12345 Musterstadt",
    container="Absetzmulde 7 m³",
    waste_type="Bauschutt",
    action="tauschen",
    quantity=1,
    requested_date=__import__("datetime").date(2026, 12, 4),
).body

OUTLOOK = f"""Bitte den Termin auf Montag verschieben.

Viele Grüße
Erika Beispiel

________________________________
Von: Zentek Service-Team <service@alc.example>
Gesendet: Dienstag, 1. Dezember 2026 10:02
An: Erika Beispiel <erika@beispiel-bau.example>
Betreff: [ALC-0123456789AB] Bitte bestätigen Sie Ihren Auftrag

{SUMMARY}"""

GMAIL = f"""Passt so, danke!

Am Di., 1. Dez. 2026 um 10:02 Uhr schrieb Zentek Service-Team <
service@alc.example>:

{"".join("> " + line + chr(10) for line in SUMMARY.splitlines())}"""

ENGLISH = f"""Yes please go ahead.

On Tue, Dec 1, 2026 at 10:02 AM Zentek Service <service@alc.example> wrote:
{"".join("> " + line + chr(10) for line in SUMMARY.splitlines())}"""

ORIGINAL_MESSAGE = f"""Nein, bitte nicht.

-----Ursprüngliche Nachricht-----
Von: service@alc.example
Betreff: [ALC-0123456789AB] Bitte bestätigen Sie Ihren Auftrag

{SUMMARY}"""

BARE_COPY = f"""ok

[TEST MODE — this reply was redirected. Intended recipient: erika@beispiel-bau.example]

{SUMMARY}"""


@pytest.mark.parametrize(
    ("body", "kept"),
    [
        (OUTLOOK, "Bitte den Termin auf Montag verschieben."),
        (GMAIL, "Passt so, danke!"),
        (ENGLISH, "Yes please go ahead."),
        (ORIGINAL_MESSAGE, "Nein, bitte nicht."),
        (BARE_COPY, "ok"),
    ],
)
def test_reply_keeps_only_the_new_text(body, kept):
    out = strip_quoted(body)
    assert out.startswith(kept)
    assert "Absetzmulde" not in out and "Bauschutt" not in out
    assert "bestätigen" not in out.lower()


def test_details_mail_listing_containers_is_not_read_back():
    asked = details_reply("ALC-0123456789AB", ["service_point"], [entry("900001")]).body
    body = "Den Container bitte.\n\n" + "".join("> " + x + "\n" for x in asked.splitlines())
    assert strip_quoted(body) == "Den Container bitte."


def test_only_quoted_text_leaves_nothing():
    assert strip_quoted("> Ja, gerne\n> Gruß") == ""
    assert strip_quoted("\n\n" + OUTLOOK.split("________________________________")[1]) == ""


def test_a_plain_mail_is_unchanged_apart_from_trailing_space():
    body = "Bitte am Freitag tauschen.\nDanke\n\n"
    assert strip_quoted(body) == "Bitte am Freitag tauschen.\nDanke"


def test_the_summary_offers_no_ready_made_confirmation_sentence():
    assert "„" not in SUMMARY and "Ja, bitte so ausführen" not in SUMMARY
