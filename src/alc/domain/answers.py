"""A deterministic backstop for the Sender's answer to a summary. Pure: no I/O.

The language model classifies the answer (confirm, decline, change, unclear). A
confirmation finalises an order, so the model's `confirm` is accepted only when the
Sender's own text (quoted text already removed) also reads as a plain agreement here:
it contains an affirmative word and nothing that negates, conditions or changes it.
A day the answer names ("Ja, bitte Freitag", "ja, am 9.12.") must be the summary's
requested date; another day, or a relative one ("morgen"), is a change. Otherwise the
answer is `change` when it carries a change signal (the agent then reads the mail for
new details and sends a new summary) and `unclear` when it does not (the agent asks
again). Nothing here can turn another answer into `confirm`, and Knowledge
Entries play no part in it.
"""

from __future__ import annotations

import re
from datetime import date

INTENTS = ("confirm", "decline", "change", "unclear")

_AFFIRMATIVE = re.compile(
    r"\b(ja|jawohl|jep|yes|einverstanden|passt|bestätig\w*|ok|okay|okey|in ordnung"
    r"|so ausführen|richtig|korrekt|stimmt|genau so|alles klar|gerne|perfekt)\b",
    re.IGNORECASE,
)
# Words that negate, condition, defer or alter an agreement ("Ja, aber erst Mittwoch").
_BLOCKING = re.compile(
    r"\b(nicht|nein|nee|kein\w*|aber|doch|erst|falls|wenn|sofern|sondern|statt|anstatt"
    r"|lieber|außer|ausser|bevor|stornier\w*|storno|abbestell\w*|abbrech\w*|absag\w*"
    r"|änder\w*|aender\w*|verschieb\w*|verleg\w*|noch nicht|warte\w*|unter vorbehalt"
    r"|vorbehaltlich|no|not|but)\b|\?",
    re.IGNORECASE,
)
# What says the Sender wants something different: a change, not just "not sure".
_CHANGE = re.compile(
    r"\b(aber|doch|erst|sondern|statt|anstatt|lieber|änder\w*|aender\w*|verschieb\w*"
    r"|verleg\w*|montag|dienstag|mittwoch|donnerstag|freitag|samstag|morgen|übermorgen"
    r"|woche|kw)\b|\d{1,2}\.\d{1,2}\.",
    re.IGNORECASE,
)


_WEEKDAYS = ("montag", "dienstag", "mittwoch", "donnerstag", "freitag", "samstag", "sonntag")
_WEEKDAY = re.compile(r"\b(" + "|".join(_WEEKDAYS) + r")s?\b", re.IGNORECASE)
_DAY_MONTH = re.compile(r"\b(\d{1,2})\.\s?(\d{1,2})\.", re.ASCII)
_RELATIVE_DAY = re.compile(r"\b(heute|morgen|übermorgen|uebermorgen|nächste\w*|kw\s?\d+)\b", re.I)


def _names_another_day(text: str, requested: date | None) -> bool:
    """Whether the text names a day that is not the requested date (or a relative one,
    which cannot be checked here)."""
    if _RELATIVE_DAY.search(text):
        return True
    for match in _WEEKDAY.finditer(text):
        if requested is None or _WEEKDAYS.index(match[1].casefold()) != requested.weekday():
            return True
    for match in _DAY_MONTH.finditer(text):
        if requested is None or (int(match[1]), int(match[2])) != (
            requested.day,
            requested.month,
        ):
            return True
    return False


def is_plain_agreement(text: str | None, requested: date | None = None) -> bool:
    """An affirmative word and no negation, condition or change in the Sender's text,
    and no day named other than the summary's requested date."""
    text = text or ""
    return (
        bool(_AFFIRMATIVE.search(text))
        and not _BLOCKING.search(text)
        and not _names_another_day(text, requested)
    )


def checked_intent(model_intent: str, text: str | None, requested: date | None = None) -> str:
    """The model's intent, except that `confirm` must pass is_plain_agreement."""
    intent = model_intent if model_intent in INTENTS else "unclear"
    if intent != "confirm" or is_plain_agreement(text, requested):
        return intent
    return "change" if _CHANGE.search(text or "") else "unclear"
