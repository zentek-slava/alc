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
    # declaratives that look like the start of a question but are not one
    "Ist so richtig.",
    "Ja, das ist so richtig.",
    "Ja, ist richtig.",
    # realistic greetings and signatures (compliance review F3: usefulness holds)
    "Hallo Frau Muster,\nja, passt so.\nGruß\nMax",
    "Hallo Anna und Max,\nja passt.\nGruß Erika",
    "Hallo Team Disposition,\nja passt.\nLG Anna",
    "Ja, passt.\nVielen Dank!\nViele Grüße\nAnna Beispiel",
    "Ja passt\nVG\nAnna Beispiel\nPolier\nTel. 030 1234567 | Mobil 0171 7654321",
    "Einverstanden.\nGruß\nDr. Anna Beispiel\nGeschäftsführerin\nBeispiel Bau AG\n"
    "Beispielstr. 5, 12345 Musterstadt",
    "OK, danke.\nViele Grüße\nMax Muster (Disposition)\nmax.muster@beispiel.example",
    "Ja, passt.\n\nMit freundlichen Grüßen\ni.A. Max Muster\nBauleitung\n"
    "Muster Bau GmbH & Co. KG\nMusterweg 12a\nD-12345 Musterstadt\n"
    "Tel.: +49 (0)30 123456-0\nFax: +49 (0)30 123456-99\nE-Mail: max.muster@muster-bau.example",
    "Sehr geehrter Herr Muster,\nwir bestätigen die Bestellung.\nMit freundlichem Gruß\n"
    "i. A. Anna Beispiel\nEinkauf\nBeispiel Bau GmbH\nTel. 030/1234567\nFax 030/1234568",
    "Guten Tag Herr Dr. Beispiel,\nja, bestätigt.\nMfG\nAnna Muster\nMuster GmbH\n"
    "Amtsgericht Musterstadt HRB 12345",
    "Passt so.\n-- \nAnna Beispiel\nBeispiel Garten- und Landschaftsbau GmbH\nAm Hafendamm 3\n"
    "12345 Musterstadt\nwww.beispiel-galabau.example",
    "Yes, confirmed.\nBest regards\nMax Example\nSite Manager\nExample Construction Ltd\n"
    "Phone: +44 20 7946 0000",
    "Ja.\nGruß\nAnna Beispiel | Beispiel Bau GmbH | Musterstraße 9 | 12345 Musterstadt",
    "Ja passt\n\nVon meinem iPhone gesendet",
    # third review (F2): listed footers, phones, streets that end in a street suffix
    "Ja, passt so.\n\nVon meinem Samsung Galaxy Smartphone gesendet.",
    "Ja.\n\nGesendet mit der GMX Mail App",
    "Ok\n\nOutlook für iOS beziehen<https://aka.ms/o0ukef>",
    "Ja, passt.\nGruß\nMax Muster\nAm Markt 1\n12345 Musterstadt\nMobil: +49 (0) 171 / 123 45 67",
    "Ja.\nBeste Grüße / Best regards\nAnna Beispiel",
    "Passt.\nGrüße aus Musterstadt\nMax",
    # a statement of agreement (decided deliberately): no question, no request
    "Alles richtig so",
    "Alles richtig so.",
    "Ja 👍🏻 :-)",
]

# (text, intent the backstop gives instead of confirm)
REJECT = [
    # third review (F2): rows of the accept table that now reject (flipped on purpose):
    # "Hafen" ends in no street suffix, so "Am Hafen 3" is a place with a number
    (
        "Passt so.\n-- \nAnna Beispiel\nBeispiel Garten- und Landschaftsbau GmbH\nAm Hafen 3\n"
        "12345 Musterstadt\nwww.beispiel-galabau.example",
        "change",
    ),
    # third review (F2): free text on a mail-app footer line
    ("Ja\nGesendet mit meinem Handy 10 statt 5 Container", "change"),
    ("Ok\nGesendet von meinem Handy bitte alles stornieren", "change"),
    ("Ja passt\nGesendet von meinem iPhone bitte doch erst am Freitag liefern", "change"),
    ("Yes\nSent from my phone please cancel the order", "change"),
    ("Ja\nVon meinem Handy aber bitte 2 Mulden gesendet", "change"),
    ("Ja\nSent from my iPhone 15", "change"),
    ("Ja passt\nOutlook für iOS beziehen<https://aka.ms/storno>", "change"),
    # a date, time window or digit run in the signature is no phone number
    ("Ja, passt.\nGruß\nMax\n15.03.2026", "change"),
    ("Ok.\nMfG\nMax Muster\n20.12.26", "change"),
    ("Passt.\nVG\nMax | 17.03.2026", "change"),
    ("Ja\nGruß\nMax\n2026-03-15", "change"),
    ("Ja\nGruß\nMax\n08.00-12.00", "change"),
    ("Ja\nGruß\nMax\n100000", "change"),
    ("Ja\nGruß\nMax\nTel 15.03.2026", "change"),
    ("Ja\nGruß\nMax\n10 - 12", "change"),
    ("Ja\nGruß\nMax\n15/03/2026", "change"),
    ("Ja\nGruß\nMax\n7 000 000", "change"),
    ("Ja\nGruß\nMax\nSteuer-Nr. 15/03/2026", "change"),
    ("Ja\nGruß\nMax\nUSt-Id 5 7 9", "change"),
    ("Ja\nGruß\nMax\nTel. 0800-1200", "change"),
    ("Ja\nGruß\nMax\n+49 15 03 2026", "change"),
    ("Ja\nGruß\nMax\n+49 30 1234567-1530", "change"),
    ("Ja\nGruß\nMax\nTel. 1234567", "change"),
    ("Ja\nGruß\nMax\nTel. 030 1234567 12", "change"),
    # a delivery instruction in address shape
    ("Ja.\nGruß\nMax\nZum Tor 2", "change"),
    ("Ja.\nGruß\nMax\nZum Pförtner 2", "change"),
    ("Ja\nGruß\nMax\nZur Baustelle 2", "change"),
    ("Ja\nGruß\nMax\nHinter der Halle 4", "change"),
    ("Ja\nGruß\nMax\nAm Montagmorgen 8", "change"),
    ("Ja\nGruß\nMax\n10000 Kilo", "change"),
    ("Ja\nGruß\nMax\nIm Hof 2", "change"),
    ("Ja\nGruß\nMax\nAm Lager 12", "change"),
    ("Ja\nGruß\nMax\nPostfach 15 03 2026", "change"),
    ("Ja.\nDanke\nMax\nZum Tor 2", "change"),
    ("Ja\nGruß\nMax\nMusterstraße 15-3", "change"),
    # a vocabulary word in a hyphen compound, a compound or a web address
    ("Ja\nGruß\nMax\nStorno-Wunsch", "change"),
    ("Ja\nGruß\nMax\nLiefer-Stopp", "change"),
    ("Ja\nGruß\nMax\nMenge-Doppelt", "change"),
    ("Ja\nGruß\nMax\nSofortstorno", "change"),
    ("Ja\nGruß\nMax\nStörno", "unclear"),
    ("Hallo Freitag-Lieferung, passt", "change"),
    ("Hallo Storno-Bitte, ok", "change"),
    ("Hallo Terminänderung, ja", "change"),
    ("Ja.\nGruß\nMax\nstornieren.de", "change"),
    ("Ja.\nGruß\nMax\nbitte.nicht.liefern.de", "change"),
    ("Ja\nGruß\nMax\nwww.doch-nicht-bestellen", "change"),
    ("Ja\nGruß\nMax\nmail: storno@nicht.liefern.example", "change"),
    # words the earlier vocabularies did not hold
    ("Ja\nGruß\nMax\nKündigung", "change"),
    ("Ok\nGruß\nMax\nWiderruf", "change"),
    ("Ja\nGruß\nMax\nAbgelehnt", "unclear"),
    ("Ja\nGruß Max Stopp", "change"),
    ("Ja\nGruß\nMax\nZwanzig", "change"),
    ("Hallo Widerruf, ja", "change"),
    ("Yes\nRegards\nMax\nHold Off\nUntil Notice", "unclear"),
    ("Ja\nGruß\nMax\nWiderruf & Kündigung", "change"),
    ("Ja\nGruß\nMax\nRücknahme der Zusage & Co.", "change"),
    ("Ja\nGruß\nMax\nKosten", "unclear"),
    ("Ja\nGruß\nMax\nPreis Unklar", "unclear"),
    ("ok\nGruß\nMax\n(Polier)\nRückruf", "unclear"),
    ("Ja\nGruß\nMax\nUrlaub", "unclear"),
    ("Hallo lieber,\nja passt", "change"),
    ("Hallo Fr.,\nja passt", "change"),
    # observations: a request, a doubt, a question, a symbol
    ("Ja 👎", "unclear"),
    ("Ja :-(", "unclear"),
    ("Ja ✅ ❌", "unclear"),
    ("Bitte bestätigen", "unclear"),
    ("Bitte prüfen", "unclear"),
    ("Bitte ausführen", "unclear"),
    ("Please confirm", "unclear"),
    ("Wie ist das dann gut", "unclear"),
    ("Alles richtig so?", "unclear"),
    ("Ist alles richtig so", "unclear"),
    ("Ja\nSo", "unclear"),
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
    # compliance review F3: these were accepted as plain agreements
    ("Hallo Frau Muster stornieren, passt so", "change"),
    ("Hallo doppelte Anzahl, ja", "change"),
    ("Hallo Anlieferung vormittags, passt so", "change"),
    ("Ja.\nMfG\nMax\nStornieren Sie den Auftrag", "change"),
    ("Passt so.\nVG\nMax\nMenge 5", "change"),
    ("ok\nLG\nstattdessen 10 Kubik", "change"),
    ("Ja.\nVG Max\nGröße 10 cbm", "change"),
    ("Passt so.\nDanke\nBeim Pförtner melden", "change"),
    ("Ok\n-- \nLieferung an Lager Zwei Hamburg", "change"),
    ("Ja passt. Gruß stornieren Sie alles", "change"),
    ("Ist das so richtig", "unclear"),
    # a change in the greeting stretch
    ("Hallo Herr Muster bitte stornieren, ja", "change"),
    ("Guten Tag Frau Beispiel Menge verdoppeln, passt", "change"),
    ("Hallo Max Lieferung morgen, ja passt", "change"),
    ("Sehr geehrte Damen und Herren stornieren Sie bitte, danke", "change"),
    ("Hallo Kubik Zehn, passt", "change"),
    ("Hallo Herr Muster Storno, ja passt", "change"),
    ("Hi Anna cancel the order, yes", "change"),
    # a question without a question mark
    ("Passt das so", "unclear"),
    ("Stimmt das", "unclear"),
    ("Geht das so", "unclear"),
    ("Ja, ist das so richtig", "unclear"),
    ("Kann man das so machen", "unclear"),
    ("Is that correct", "unclear"),
    ("Hallo Frau Muster,\nist das so in Ordnung\nGruß Max", "unclear"),
    ("Ja.\nGruß\nMax\nGeht das so", "unclear"),
    ("Passt so.\nVielen Dank!\nAnna\nKommt das so", "unclear"),
    # a change in a signature line: verbs, cancellations, quantities, units, products
    ("Ja.\nViele Grüße\nMax Muster\nBitte alles stornieren", "change"),
    ("Passt.\nMfG\nAnna\nAuftrag absagen", "change"),
    ("Ok.\nLG Max\nStorno", "change"),
    ("Ja.\nGruß\nMax\nStornieren", "change"),
    ("Yes.\nBest regards\nMax\nPlease cancel the order", "change"),
    ("Ja.\nGruß\nAnna\nDoppelte Menge", "change"),
    ("Ja.\nGruß\nAnna\nZehn Kubik", "change"),
    ("Ja.\nGruß\nAnna\nFünf Stück", "change"),
    ("Ja.\nGruß\nAnna\n3 Mulden", "change"),
    ("Passt.\nVG\nMax\n10 cbm statt 7 cbm", "change"),
    ("Ja.\nMfG\nAnna\nAnzahl: 3", "change"),
    ("Ja.\nGruß\nAnna\nAbrollcontainer 20 m³", "change"),
    ("Yes.\nRegards\nMax\nTwo skips instead", "change"),
    # a delivery instruction in a signature line
    ("Ja.\nGruß\nMax\nLieferung bitte an Halle 3", "change"),
    ("Ja.\nGruß\nMax\nAnlieferung über Tor 2", "change"),
    ("Ja.\nGruß\nMax\nVorher anrufen", "change"),
    ("Ja.\nGruß\nAnna\nBeim Pförtner abgeben", "change"),
    ("Ok.\nCheers\nMax\nDeliver to gate 2", "change"),
    # a change on the closing's own line
    ("Ja passt. Gruß Max, bitte Menge 5", "change"),
    ("Ja passt. Viele Grüße und stornieren Sie alles", "change"),
    ("Ja. MfG Anna Muster Lieferung abbestellen", "change"),
    # a change after "-- ", a mail app's footer or a thanks line
    ("Ok\n-- \nBitte stornieren", "change"),
    ("Ok\n-- \nMax Muster\nMenge verdoppeln", "change"),
    ("Ja\n\nGesendet von meinem iPhone\nStorniert bitte", "change"),
    ("Ja\nSent from my phone\ncancel it", "change"),
    ("Passt so.\nDanke\nAnlieferung nur vormittags", "change"),
    # a contact or address shape that carries more than contact or address
    ("Ja.\nGruß\nAnna\nTel. 030 1234567\nStattdessen Größe 7", "change"),
    ("Ja.\nGruß\nAnna\nwww.beispiel.example\nund bitte doppelt", "change"),
    ("Ja.\nGruß\nMax\nMusterweg 5 Container hinten", "change"),
    ("Ja.\nGruß\nMax\n12345 Musterstadt Lieferung", "change"),
    ("Ja.\nGruß\nMax\nTel. 5 Container", "change"),
    ("Ja.\nGruß\nMax Muster\nGeschäftsführer\nbitte nicht liefern", "change"),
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
