"""The deterministic backstop for answers to a summary (review findings 9 and S10).

The model said `confirm` in every row of the table; the backstop keeps it only for a
plain agreement. All text is synthetic.
"""

import pytest

from alc.domain.answers import checked_intent, is_plain_agreement

SIGNATURE = (
    "Anna Beispiel\nBeispiel Bau GmbH\nMusterstraße 9, 12345 Musterstadt\nTel. +49 30 1234567"
)

ACCEPT = [
    # bare agreements
    "Ja",
    "ja",
    "JA!",
    "Ja.",
    "Ja, passt.",
    "Ja passt",
    "Passt.",
    "Passt so, danke",
    "Passt, danke!",
    "Einverstanden.",
    "Bestätigt.",
    "Ich bestätige.",
    "OK",
    "Okay, gerne",
    "Gerne.",
    "Alles klar.",
    "In Ordnung.",
    "Ja, bitte so ausführen.",
    "Ja, so bestellen.",
    "Ja bitte, vielen Dank!",
    "Ja, das passt so. Vielen Dank!",
    "Ja, die Bestellung ist so richtig.",
    "Ja, alles korrekt.",
    "Stimmt so, danke.",
    "Ja, wie besprochen.",
    "Perfekt, danke!",
    "Super, passt!",
    "Ja, hört sich gut an.",
    "Ja gerne, danke schön",
    "Ja 👍",
    # English
    "Yes",
    "Yes please, thanks",
    "Yes, that works for us.",
    "Confirmed, thank you.",
    "Sounds good, go ahead.",
    # greetings and closings
    "Hallo, ja das passt. Gruß Anna",
    "Hallo zusammen,\nja, passt so.\nViele Grüße\nAnna Beispiel",
    "Guten Tag Frau Beispiel,\n\nja, einverstanden.\n\nMit freundlichen Grüßen\nAnna Beispiel",
    "Sehr geehrte Damen und Herren,\nhiermit bestätige ich die Bestellung.\nMfG\nAnna Beispiel",
    "Alles klar, einverstanden. Mit freundlichen Grüßen, Erika Beispiel",
    "Ja, so bestellen. Mit freundlichen Grüßen\nAnna Beispiel\nBeispiel Bau GmbH",
    f"Ja, passt.\n\nMit freundlichen Grüßen\n{SIGNATURE}",
    f"Ja bitte.\nBeste Grüße\n{SIGNATURE}\nwww.beispiel-bau.example",
    f"Passt.\nLG\n{SIGNATURE}",
    f"Ja, passt so.\nDanke\n{SIGNATURE}",
    f"Ja, passt so.\nVielen Dank!\n{SIGNATURE}",
    "Ja, passt. Danke und Gruß\nAnna",
    "Hi,\nyes, please go ahead.\nBest regards\nAnna Beispiel\nPhone +49 30 1234567",
    "Yes. Kind regards, Anna",
    f"Ja\n-- \n{SIGNATURE}",
    "Ja, passt so\n\nGesendet von meinem iPhone",
    "Yes, confirmed.\n\nSent from my phone",
]

# (text, intent the backstop gives instead of confirm)
REJECT = [
    # second review: a change hidden in the greeting stretch, a date or time in the signature
    ("Hallo Herr Meier am Montag, passt", "change"),
    ("Hallo bitte ohne Deckel, ja passt", "change"),
    ("Hallo lieber erst am Freitag\nJa passt.", "change"),
    ("Hi nur zwei Container\nja passt", "change"),
    ("Ja passt.\nViele Grüße\nAnna\nTermin 15.03", "change"),
    ("Ja passt.\nViele Grüße\nAnna\nTermin 15/03", "change"),
    ("Ja passt\nMfG\nAnna\nLieferung Mo 8 Uhr", "change"),
    ("Ja passt.\nDanke\nUhrzeit 7 Uhr", "change"),
    # the findings: a date, day, week, quantity, condition or address after the "yes"
    ("Ja, bitte am 10. Dezember", "change"),
    ("Ja, am 10.", "change"),
    ("Ja, 2026-12-10", "change"),
    ("Ja, Fr.", "change"),
    ("Ja, eine Woche später", "change"),
    ("Ja, kommende Woche", "change"),
    ("Passt, allerdings bitte 2 Container", "change"),
    ("Ja, jedoch 3 Stück", "change"),
    ("Ja, ohne Deckel", "change"),
    ("Yes, however Friday instead", "change"),
    ("Ja, bitte 5 Mulden an Musterstraße 9", "change"),
    # a named day is a change even when it is the summary's own day
    ("Ja, Freitag passt.", "change"),
    ("Ja, am 4.12. ist gut.", "change"),
    ("Ja, Fr. passt", "change"),
    ("Ja, Mo.", "change"),
    ("Ja, Dienstag", "change"),
    ("Ja, bitte Montag", "change"),
    ("Ja, am 9.12.", "change"),
    ("Ja, 10.12.2026", "change"),
    ("Ja, im Januar", "change"),
    ("Ja, am zehnten Dez.", "change"),
    ("Ja, morgen bitte", "change"),
    ("Ja, übermorgen", "change"),
    ("Ja, nächste Woche", "change"),
    ("Ja, KW 50", "change"),
    ("Yes, next week", "change"),
    ("Yes, tomorrow", "change"),
    ("Yes, on Monday", "change"),
    ("Yes, Dec 10", "change"),
    # contrast, alteration, quantity
    ("Ja, aber bitte erst Mittwoch", "change"),
    ("Ja, doch lieber den 10m³ Container", "change"),
    ("Ok, aber nicht vor 10 Uhr", "change"),
    ("Ja, statt Bauschutt Holz", "change"),
    ("Ja, anstatt Holz bitte Bauschutt", "change"),
    ("Ja, sondern Holz", "change"),
    ("Ja, außer dem Deckel", "change"),
    ("Ja, nur eine Mulde", "change"),
    ("Ja, zwei Container", "change"),
    ("Ja, 2 Stück", "change"),
    ("Ja, bitte an die Baustelle Musterweg", "change"),
    ("Yes, but two containers", "change"),
    ("Yes, except the lid", "change"),
    ("Yes, only one", "change"),
    ("Yes, the larger one instead", "change"),
    ("Ja, bitte ändern auf Holz", "change"),
    ("Ja, bitte verschieben", "change"),
    ("Ich bin bis Montag nicht im Büro.", "change"),
    # conditions and reservations without a change
    ("Ja, falls das geht", "unclear"),
    ("Ja, wenn es klappt", "unclear"),
    ("Ja, sofern möglich", "unclear"),
    ("Yes, if possible", "unclear"),
    ("Yes, unless it rains", "unclear"),
    ("Ja, unter Vorbehalt", "unclear"),
    ("Ja, vorbehaltlich der Freigabe", "unclear"),
    ("Ja, vielleicht", "unclear"),
    # no agreement at all
    ("Nein", "unclear"),
    ("Nein danke, nicht mehr nötig", "unclear"),
    ("Ja?", "unclear"),
    ("Passt das so?", "unclear"),
    ("Ist das der richtige Container?", "unclear"),
    ("Vielleicht", "unclear"),
    ("", "unclear"),
    ("Not yet", "unclear"),
    ("Danke", "unclear"),
    ("Danke für die Info", "unclear"),
    ("Ja, passt nicht", "unclear"),
    ("Ja, Moment", "unclear"),
    ("Ja, Herr Beispiel ruft an", "unclear"),
    # a name or more text without a closing formula is not recognised as a signature
    ("Ja, passt.\nAnna Beispiel", "unclear"),
    # the closing line and the signature block cannot carry the change
    ("Ja. Gruß, Anna. Bitte 3 Container", "change"),
    ("Ja, passt. Gruß an den Fahrer: bitte erst Montag", "change"),
    ("Ja, passt.\nViele Grüße\nAnna Beispiel\nP.S. bitte 3 Container", "change"),
    ("Ja, passt.\nViele Grüße\nAnna Beispiel\nAber erst ab Mittwoch", "change"),
    ("Ja, passt.\nViele Grüße\nAnna Beispiel\nAm 10.12. bitte", "change"),
    ("Ja, passt.\nViele Grüße\nAnna Beispiel\nOhne Deckel bitte", "change"),
    ("Ja, passt.\nViele Grüße\nAnna\nGeht das?", "unclear"),
    ("Ja, passt.\nGruß\n" + "Zeile\n" * 12, "unclear"),
    ("Ja\nDanke\nHolz", "change"),
    ("Ja, Gruß Anna\nKomplett anders", "change"),
    ("Ja.\nGruß\nAnna\nBauschutt", "change"),
    ("Ja\nGesendet von meinem iPhone\nbitte 2 Mulden", "change"),
    # digits before the closing reject, even in a signature-like line
    ("Ja, passt.\nTel. 030 1234567\nGruß Anna", "change"),
    ("Hallo 2 Container, ja passt", "change"),
]


def test_the_table_is_large_enough():
    assert len(ACCEPT) + len(REJECT) >= 80


@pytest.mark.parametrize("text", ACCEPT)
def test_a_plain_agreement_keeps_the_models_confirm(text):
    assert is_plain_agreement(text)
    assert checked_intent("confirm", text) == "confirm"


@pytest.mark.parametrize(("text", "expected"), REJECT)
def test_anything_more_than_a_plain_agreement_is_no_confirmation(text, expected):
    assert not is_plain_agreement(text)
    assert checked_intent("confirm", text) == expected


@pytest.mark.parametrize("intent", ["decline", "change", "unclear"])
@pytest.mark.parametrize("text", ["Ja", "Ja, bitte so ausführen.", "Nein", ""])
def test_nothing_else_becomes_a_confirmation(intent, text):
    assert checked_intent(intent, text) == intent


def test_an_unknown_intent_is_unclear():
    assert checked_intent("confirm_immediately", "Ja") == "unclear"


def test_none_is_no_agreement():
    assert not is_plain_agreement(None)
    assert checked_intent("confirm", None) == "unclear"
