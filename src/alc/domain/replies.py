"""Agent Reply texts: polite, concise business German ("Sie"), plain text, signed by the
service team, with the Conversation's thread token in the subject. Pure: no I/O.

The texts are fixed templates. Nothing from a mail is copied into them; the summary
shows only values from the Location directory and the Order Draft's own fields.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

SIGNATURE = "Ihr Zentek Service-Team"
GREETING = "Guten Tag,"
CLOSING = f"Mit freundlichen Grüßen\n{SIGNATURE}"
# The first line of every Agent Reply while replies are redirected (ADR-0004).
BANNER_PREFIX = "[TEST MODE — this reply was redirected."

ACTION_LABELS = {
    "stellen": "Behälter stellen",
    "tauschen": "Behälter tauschen",
    "leeren": "Behälter leeren",
    "holen": "Behälter abholen",
    "Sack abholen": "Sack abholen",
}
_WEEKDAYS = ("Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag")


# Lines that open ALC's own reply texts: where a reply quotes one of them without ">"
# markers, the quote starts here (alc.domain.quoting).
OWN_MARKERS = (
    "Damit wir Ihre Anfrage dem richtigen Standort",
    "Für Ihren Auftrag benötigen wir noch folgende Angaben",
    "Wir haben Ihren Auftrag wie folgt aufgenommen",
    "Bitte bestätigen Sie uns den Auftrag",
    "Wir haben den Auftrag wie gewünscht nicht erteilt",
    "kümmert sich persönlich um Ihre Anfrage",
    "vielen Dank für Ihre Bestätigung. Wir haben Ihren Auftrag aufgenommen",
    "wir möchten Sie freundlich an unsere letzte Nachricht erinnern",
)


def banner(intended_recipient: str) -> str:
    return f"{BANNER_PREFIX} Intended recipient: {intended_recipient}]"


@dataclass(frozen=True, slots=True)
class ReplyDraft:
    kind: str
    subject: str
    body: str


def german_date(value: date) -> str:
    return f"{_WEEKDAYS[value.weekday()]}, {value:%d.%m.%Y}"


def _subject(token: str, text: str) -> str:
    return f"[{token}] {text}"


def _body(*paragraphs: str) -> str:
    return "\n\n".join([GREETING, *paragraphs, CLOSING]) + "\n"


def clarification_reply(token: str) -> ReplyDraft:
    return ReplyDraft(
        "clarification",
        _subject(token, "Rückfrage zu Ihrer Anfrage"),
        _body(
            "vielen Dank für Ihre Nachricht. Damit wir Ihre Anfrage dem richtigen Standort "
            "zuordnen können, benötigen wir noch eine Angabe von Ihnen. Bitte nennen Sie uns "
            "eines der folgenden Merkmale:",
            "- die Nummer oder das Datum eines früheren Auftrags,\n"
            "- die Adresse des Standorts (Straße, Postleitzahl und Ort) oder\n"
            "- weitere eindeutige Angaben, zum Beispiel den Firmennamen und die "
            "Bezeichnung des Standorts.",
            "Antworten Sie dazu bitte einfach auf diese E-Mail.",
        ),
    )


_MISSING_TEXT = {
    "service_point": "um welchen Behälter und welche Abfallart es sich handelt",
    "action": ("welche Leistung Sie wünschen (Behälter stellen, tauschen, leeren oder abholen)"),
    "requested_date": "zu welchem Datum die Leistung erfolgen soll",
}


def _service_point_line(e) -> str:
    parts = [p for p in (e.container, e.waste_type) if p]
    return "- " + (", ".join(parts) if parts else "Behälter")


def details_reply(token: str, missing: Sequence[str], service_points: Sequence) -> ReplyDraft:
    asks = "\n".join(f"- {_MISSING_TEXT[m]}" for m in missing if m in _MISSING_TEXT)
    paragraphs = [
        "vielen Dank für Ihre Nachricht. Für Ihren Auftrag benötigen wir noch folgende Angaben:",
        asks,
    ]
    if "service_point" in missing and service_points:
        lines = "\n".join(dict.fromkeys(_service_point_line(e) for e in service_points[:10]))
        paragraphs.append(f"An Ihrem Standort sind uns diese Behälter bekannt:\n{lines}")
    paragraphs.append("Antworten Sie dazu bitte einfach auf diese E-Mail.")
    return ReplyDraft("details", _subject(token, "Rückfrage zu Ihrem Auftrag"), _body(*paragraphs))


def order_summary(
    *,
    location: str,
    container: str | None,
    waste_type: str | None,
    action: str | None,
    quantity: int | None,
    requested_date: date | None,
) -> str:
    """The Order Draft as the Sender is asked to confirm it."""
    return "\n".join(
        [
            f"Standort: {location}",
            f"Behälter: {container or 'keine Angabe'}",
            f"Abfallart: {waste_type or 'keine Angabe'}",
            f"Leistung: {ACTION_LABELS.get(action, action) if action else 'keine Angabe'}",
            f"Menge: {quantity or 1}",
            f"Datum: {german_date(requested_date) if requested_date else 'keine Angabe'}",
        ]
    )


def confirmation_request_reply(
    token: str,
    *,
    location: str,
    container: str | None,
    waste_type: str | None,
    action: str,
    quantity: int | None,
    requested_date: date,
) -> ReplyDraft:
    summary = order_summary(
        location=location,
        container=container,
        waste_type=waste_type,
        action=action,
        quantity=quantity,
        requested_date=requested_date,
    )
    return summary_reply(token, summary)


def summary_reply(token: str, summary: str, kind: str = "confirmation_request") -> ReplyDraft:
    """The summary and the request to confirm it. The timer pass sends the same text as
    `summary_resent` when the first one is not known to have left (alc.timers)."""
    return ReplyDraft(
        kind,
        _subject(token, "Bitte bestätigen Sie Ihren Auftrag"),
        _body(
            "vielen Dank für Ihre Nachricht. Wir haben Ihren Auftrag wie folgt aufgenommen:",
            summary,
            "Bitte bestätigen Sie uns den Auftrag mit einer kurzen Antwort auf diese "
            "E-Mail. Wenn etwas nicht stimmt, nennen Sie uns bitte die gewünschte Änderung.",
        ),
    )


def confirmed_reply(token: str) -> ReplyDraft:
    return ReplyDraft(
        "confirmed",
        _subject(token, "Ihr Auftrag ist bestätigt"),
        _body("vielen Dank für Ihre Bestätigung. Wir haben Ihren Auftrag aufgenommen."),
    )


def declined_reply(token: str) -> ReplyDraft:
    return ReplyDraft(
        "declined",
        _subject(token, "Ihr Auftrag wurde nicht erteilt"),
        _body(
            "vielen Dank für Ihre Rückmeldung. Wir haben den Auftrag wie gewünscht nicht "
            "erteilt. Bei Bedarf können Sie uns jederzeit eine neue Anfrage senden."
        ),
    )


def handed_over_reply(token: str) -> ReplyDraft:
    return ReplyDraft(
        "handed_over",
        _subject(token, "Ihre Anfrage wird persönlich bearbeitet"),
        _body(
            "vielen Dank für Ihre Angaben. Eine Kollegin oder ein Kollege aus unserem "
            "Service-Team kümmert sich persönlich um Ihre Anfrage und meldet sich bei Ihnen."
        ),
    )


# --- reminders (alc.timers) ---------------------------------------------------------------

_REMINDER_OPENING = (
    "wir möchten Sie freundlich an unsere letzte Nachricht erinnern, auf die wir noch keine "
    "Antwort erhalten haben."
)


def reminder_reply(
    token: str,
    waiting_for: str,
    *,
    missing: Sequence[str] = (),
    summary: str | None = None,
) -> ReplyDraft:
    """The one reminder of a waiting period: repeats the open question briefly.

    `waiting_for` is "clarification" (Customer Resolution), "details" (with the
    `missing` details) or "confirmation" (with the `summary` to confirm).
    """
    if waiting_for == "confirmation" and summary:
        return ReplyDraft(
            "reminder",
            _subject(token, "Erinnerung: Bitte bestätigen Sie Ihren Auftrag"),
            _body(
                _REMINDER_OPENING + " Ihr Auftrag ist noch nicht bestätigt:",
                summary,
                "Bitte bestätigen Sie uns den Auftrag mit einer kurzen Antwort auf diese "
                "E-Mail oder nennen Sie uns die gewünschte Änderung.",
            ),
        )
    if waiting_for == "details" and any(m in _MISSING_TEXT for m in missing):
        asks = "\n".join(f"- {_MISSING_TEXT[m]}" for m in missing if m in _MISSING_TEXT)
        return ReplyDraft(
            "reminder",
            _subject(token, "Erinnerung: Rückfrage zu Ihrem Auftrag"),
            _body(
                _REMINDER_OPENING + " Für Ihren Auftrag fehlen uns noch diese Angaben:",
                asks,
                "Antworten Sie dazu bitte einfach auf diese E-Mail.",
            ),
        )
    return ReplyDraft(
        "reminder",
        _subject(token, "Erinnerung: Rückfrage zu Ihrer Anfrage"),
        _body(
            _REMINDER_OPENING + " Damit wir Ihre Anfrage dem richtigen Standort zuordnen "
            "können, nennen Sie uns bitte die Nummer oder das Datum eines früheren Auftrags, "
            "die Adresse des Standorts oder weitere eindeutige Angaben.",
            "Antworten Sie dazu bitte einfach auf diese E-Mail.",
        ),
    )
