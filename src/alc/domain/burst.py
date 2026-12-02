"""Burst mail for the scaling proof: invented German Inbound Mails and a stand-in classifier.

A burst puts many Inbound Mails into the queue at once so the Workers scale up. The texts
are generated here from templates (never by the language model) and cover the five
Categories evenly. Every burst mail is marked `load_test` (and simulated): the worker
categorises it with StandInClassifier, which sleeps a few seconds instead of calling the
language model, and never starts a Conversation, sends an Agent Reply or creates an
Outbound Request for it. Pure apart from the stand-in's sleep.
"""

from __future__ import annotations

import asyncio
import hashlib
import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime

from alc.domain import Category, Classification, FetchedMail

BURST_CHOICES = (20, 50, 100)
MAX_BURST = 500
SUBJECT_PREFIX = "[Lasttest]"
STAND_IN_NOTE = "Burst mail is categorised by a stand-in, not the language model."
STAND_IN_REASON = "Categorised by the stand-in for burst mail, not the language model."

_CONTAINERS = ("7 m³ Absetzcontainer", "10 m³ Abrollcontainer", "1,1 m³ Umleerbehälter")
_WASTE = ("Bauschutt", "Gewerbeabfall", "Altholz", "Pappe und Papier", "Grünschnitt")
_DAYS = ("Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag")
_SIGN = (
    "\n\nViele Grüße\nTestabsender {n}\n(Lasttest - synthetische Nachricht, keine echte Anfrage)"
)

# (subject, body) per Category; {c} container, {w} waste type, {d} weekday, {n} number.
# Each template contains its Category's keyword (see _RULES) and none of the others'.
TEMPLATES: dict[Category, tuple[tuple[str, str], ...]] = {
    Category.NEW_ORDER_REQUEST: (
        (
            "Bestellung {c} {w}",
            "Guten Tag,\n\nwir möchten für unseren Hof einen {c} für {w} bestellen, "
            "Lieferung bitte am {d}.",
        ),
        (
            "Neue Bestellung: {w}",
            "Hallo,\n\nhiermit bestellen wir einen {c}. Es geht um {w}, Stellung bitte ab {d}.",
        ),
    ),
    Category.ORDER_CHANGE_CANCELLATION: (
        (
            "Termin verschieben {d}",
            "Guten Tag,\n\nbitte verschieben Sie die Abfuhr des {c} ({w}) auf {d}.",
        ),
        (
            "Stornierung Auftrag {n}",
            "Hallo,\n\nwir stornieren den Auftrag für den {c} mit {w}. "
            "Er wird nicht mehr benötigt.",
        ),
    ),
    Category.REKLAMATION: (
        (
            "Reklamation Leerung {d}",
            "Guten Tag,\n\nder {c} mit {w} wurde am {d} nicht geleert. Das ist eine Reklamation.",
        ),
        (
            "Reklamation: Behälter beschädigt",
            "Hallo,\n\nder gelieferte {c} ist beschädigt. Wir reichen hiermit eine "
            "Reklamation ein.",
        ),
    ),
    Category.GENERAL_INQUIRY: (
        (
            "Frage zu {w}",
            "Guten Tag,\n\nwir haben eine Frage: Darf {w} zusammen mit anderem Material "
            "in einen {c}?",
        ),
        (
            "Kurze Frage zu Öffnungszeiten",
            "Hallo,\n\neine Frage: Wann ist Ihr Wertstoffhof am {d} geöffnet?",
        ),
    ),
    Category.NOT_RELEVANT: (
        (
            "Newsletter Dezember",
            "Liebe Leserinnen und Leser,\n\nunser Newsletter stellt Ihnen diesen Monat "
            "das Thema {w} vor.",
        ),
        (
            "Abwesenheitsnotiz",
            "Ich bin bis {d} nicht im Büro (Abwesenheitsnotiz). "
            "Ihre Nachricht wird nicht weitergeleitet.",
        ),
    ),
}

# Checked in this order; the first keyword found decides. Lower-case substrings.
_RULES: tuple[tuple[Category, tuple[str, ...]], ...] = (
    (Category.NOT_RELEVANT, ("newsletter", "abwesenheitsnotiz")),
    (Category.REKLAMATION, ("reklamation",)),
    (Category.ORDER_CHANGE_CANCELLATION, ("storn", "verschieb")),
    (Category.NEW_ORDER_REQUEST, ("bestell",)),
    (Category.GENERAL_INQUIRY, ("frage",)),
)
_ORDER = tuple(Category)


def burst_mails(
    count: int, now: datetime, batch: str | None = None
) -> list[tuple[FetchedMail, Category]]:
    """`count` synthetic Inbound Mails, the Categories in turn, with the Category each
    one was written for. `batch` makes the ids unique per burst (random when omitted)."""
    if not 1 <= count <= MAX_BURST:
        raise ValueError(f"a burst has 1 to {MAX_BURST} mails")
    batch = batch or uuid.uuid4().hex[:12]
    mails = []
    for i in range(count):
        category = _ORDER[i % len(_ORDER)]
        templates = TEMPLATES[category]
        subject, body = templates[(i // len(_ORDER)) % len(templates)]
        n = i + 1
        fill = {
            "c": _CONTAINERS[i % len(_CONTAINERS)],
            "w": _WASTE[(i // 2) % len(_WASTE)],
            "d": _DAYS[(i // 3) % len(_DAYS)],
            "n": f"LT-{n:04d}",
        }
        mails.append(
            (
                FetchedMail(
                    graph_id=f"burst-{batch}-{n}",
                    internet_message_id=f"<burst-{batch}-{n}@alc.invalid>",
                    graph_conversation_id=None,
                    sender_address=f"testabsender{n}@lasttest.invalid",
                    sender_name=f"Testabsender {n}",
                    subject=f"{SUBJECT_PREFIX} {subject.format(**fill)}",
                    body_text=body.format(**fill) + _SIGN.format(n=n),
                    received_at=now,
                ),
                category,
            )
        )
    return mails


async def _sleep(seconds: float) -> None:
    await asyncio.sleep(seconds)


class StandInClassifier:
    """Assigns a Category to burst mail by keyword, after a short pause that stands in
    for the language model's time. Calls no external system, costs nothing."""

    def __init__(
        self,
        min_seconds: float = 2.0,
        max_seconds: float = 4.0,
        sleep: Callable[[float], Awaitable[None]] = _sleep,
    ) -> None:
        if not 0 <= min_seconds <= max_seconds:
            raise ValueError("the stand-in's pause needs 0 <= min_seconds <= max_seconds")
        self._min = min_seconds
        self._max = max_seconds
        self._sleep = sleep

    @property
    def configured(self) -> bool:
        return True

    def delay_for(self, text: str) -> float:
        """A pause between min and max seconds, the same for the same text."""
        digest = hashlib.sha256(text.encode()).digest()
        fraction = int.from_bytes(digest[:4], "big") / 0xFFFFFFFF
        return round(self._min + fraction * (self._max - self._min), 3)

    async def classify(self, subject: str, body_text: str) -> Classification:
        await self._sleep(self.delay_for(subject + "\n" + body_text))
        text = f"{subject}\n{body_text}".lower()
        category = next(
            (cat for cat, words in _RULES if any(w in text for w in words)),
            Category.GENERAL_INQUIRY,
        )
        return Classification(category, 0.9, STAND_IN_REASON)
