"""The deterministic backstop for answers to a summary (review finding 9)."""

from datetime import date

import pytest

from alc.domain.answers import checked_intent, is_plain_agreement

FRIDAY = date(2026, 12, 4)  # a Friday


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # plain agreements: the model's confirm stands
        ("Ja", "confirm"),
        ("Ja, bitte so ausführen.", "confirm"),
        ("Passt, danke!", "confirm"),
        ("Bestätigt.", "confirm"),
        ("OK", "confirm"),
        ("Alles klar, einverstanden. Mit freundlichen Grüßen, Erika Beispiel", "confirm"),
        ("Ja, Freitag passt.", "confirm"),  # the summary's own day
        ("Ja, am 4.12. ist gut.", "confirm"),
        # conditions, reservations, other days: a change, never a confirmation
        ("Ja, aber bitte erst Mittwoch", "change"),
        ("Ja, doch lieber den 10m³ Container", "change"),
        ("Ja, bitte Montag", "change"),
        ("Ja, am 9.12.", "change"),
        ("Ok, aber nicht vor 10 Uhr", "change"),
        ("Ja, morgen bitte", "change"),
        ("Ja, statt Bauschutt Holz", "change"),
        # no agreement at all
        ("Nein", "unclear"),
        ("Nein danke, nicht mehr nötig", "unclear"),
        ("Ja?", "unclear"),
        ("Ist das der richtige Container?", "unclear"),
        ("Ich bin bis Montag nicht im Büro.", "change"),
        ("Vielleicht", "unclear"),
        ("Ja, falls das geht", "unclear"),
        ("", "unclear"),
        ("Not yet", "unclear"),
    ],
)
def test_a_models_confirm_is_kept_only_for_a_plain_agreement(text, expected):
    assert checked_intent("confirm", text, FRIDAY) == expected


@pytest.mark.parametrize("intent", ["decline", "change", "unclear"])
@pytest.mark.parametrize("text", ["Ja", "Ja, bitte so ausführen.", "Nein", ""])
def test_nothing_else_becomes_a_confirmation(intent, text):
    assert checked_intent(intent, text, FRIDAY) == intent


def test_an_unknown_intent_is_unclear():
    assert checked_intent("confirm_immediately", "Ja", FRIDAY) == "unclear"


def test_a_named_day_without_a_requested_date_is_no_plain_agreement():
    assert not is_plain_agreement("Ja, Freitag", None)
    assert is_plain_agreement("Ja", None)
