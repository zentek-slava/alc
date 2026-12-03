"""Pseudonymisation of Feedback Cases (checklist A4), with adversarial inputs.

Every name, company, address and number here is invented.
"""

from __future__ import annotations

import random
import re

import pytest

from alc.domain.pseudonymise import (
    CITY_NAMES,
    COMPANY,
    PERSON,
    Pseudonymiser,
    base_form,
    chunks,
)


def p(seed: int = 7) -> Pseudonymiser:
    return Pseudonymiser(random.Random(seed))  # noqa: S311 - deterministic test seeds


def test_base_form_folds_case_diacritics_umlauts_and_sharp_s():
    assert base_form("Müller") == base_form("MUELLER") == base_form("muller") == "muller"
    assert base_form("Straße") == base_form("STRASSE") == base_form("Strase")
    assert base_form("André") == base_form("ANDRE") == "andre"
    assert base_form("Nørgaard") == base_form("Norgaard")
    assert base_form("Çelik") == base_form("celik")


def test_same_company_gets_the_same_placeholder_everywhere_in_a_case():
    ps = p()
    name = ps.company("Kranzhuber Bau GmbH")
    assert "Kranzhuber" not in name and name.endswith(" Bau GmbH")
    text = ps.text(
        "Hallo, hier KRANZHUBER BAU. Die kranzhuber-Baustelle braucht eine Mulde.\n"
        "Kranzhuber Bau GmbH"
    )
    stem = name.split()[0]
    assert "kranzhuber" not in text.lower()
    assert text.count(stem.upper()) == 1 and text.count(stem.lower()) == 1
    assert text.endswith(name)
    assert ps.company("Kranzhuber Bau GmbH") == name  # memoised
    assert ps.verify([text, name]).ok


def test_umlaut_and_sharp_s_variants_of_a_name_are_all_replaced():
    ps = p()
    ps.person("Jürgen Weißgerber")
    text = ps.text("Gruss an Juergen Weissgerber, JÜRGEN WEISSGERBER und Jurgen Weisgerber")
    assert "rgen" not in text.lower()
    assert "gerber" not in text.lower()  # "Weisgerber" (one s) is caught as well
    assert ps.verify([text]).ok


def test_short_names_are_replaced_only_as_whole_words_long_ones_inside_words():
    ps = p()
    ps.person("Ina Bergholtz")
    text = ps.text("Ina meinte: Bergholtzstraße 4 in Kleinstadt, bei Gina und Inaktiv.")
    assert "Gina" in text and "Inaktiv" in text  # "Ina" only as a word
    assert "Ina " not in text
    assert "bergholtz" not in base_form(text)  # 5+ letters, even inside a longer word
    assert ps.verify([text]).ok


def test_line_broken_address_signature_and_contacts():
    ps = p()
    body = (
        "Sehr geehrte Damen und Herren,\n\n"
        "bitte tauschen Sie am Freitag, 12.12.2026, die 7 m³ Absetzmulde Bauschutt.\n"
        "Lieferadresse:\nLindwurmstraße\n17a\n81234 Ansbachtal\n\n"
        "Mit freundlichen Grüßen\nTheodor Quastenberg\nDisposition\n"
        "Kranzhuber Bau GmbH | Tel. 0711 / 123 456-78 | Mobil +49 171 2345678\n"
        "t.quastenberg@kranzhuber-bau.example | www.kranzhuber-bau.example\n"
        "IBAN DE12 5001 0517 0648 4898 90 | USt-IdNr. DE123456789"
    )
    ps.company("Kranzhuber Bau GmbH")
    out = ps.text(body)
    for secret in (
        "Quastenberg", "Theodor", "Kranzhuber", "Lindwurm", "Ansbachtal", "81234",
        "0711", "2345678", "kranzhuber-bau", "5001", "123456789",
    ):  # fmt: skip
        assert secret.lower() not in out.lower(), secret
    # what the agent must interpret survives
    for kept in ("Freitag", "12.12.2026", "7 m³", "Absetzmulde", "Bauschutt", "tauschen"):
        assert kept in out, kept
    assert "81" in out  # the postcode keeps its region digits
    assert ps.verify([out]).ok


def test_quoted_reply_chain_and_header_names():
    ps = p()
    body = (
        "Ja, bitte so ausführen.\n\n"
        "Von: Waltraud Pfefferkorn <w.pfefferkorn@example.org>\n"
        "Gesendet: Montag, 1. Dezember 2026 09:12\n"
        "> Sehr geehrte Frau Pfefferkorn,\n"
        "> wir bestätigen Ihren Auftrag EN26012345 für Herrn Dr. Ostermeyer.\n"
    )
    out = ps.text(body)
    for secret in ("Waltraud", "Pfefferkorn", "Ostermeyer", "pfefferkorn@", "EN26012345"):
        assert secret.lower() not in out.lower(), secret
    assert "Montag" in out and "Ja, bitte so ausführen." in out
    assert re.search(r"EN26\d{6}", out)  # same shape, year kept
    assert ps.verify([out]).ok


def test_numbers_keep_their_shape_and_are_consistent_with_structured_values():
    ps = p()
    customer = ps.number("100234")
    location = ps.number("L-5521")
    order = ps.order_number("EN25098765")
    assert re.fullmatch(r"\d{6}", customer) and customer != "100234"
    assert re.fullmatch(r"L-\d{4}", location) and location != "L-5521"
    assert order.startswith("EN25") and len(order) == 10 and order != "EN25098765"
    text = ps.text("Kd-Nr. 100234, Standort L-5521, letzter Auftrag en25098765.")
    assert customer in text and location in text and order in text
    assert ps.verify([text]).ok


def test_postcode_keeps_region_and_city_maps_to_an_invented_city():
    ps = p()
    assert ps.postcode("70565")[:2] == "70" and ps.postcode("70565") != "70565"
    city = ps.city("Stuttgart")
    assert city in CITY_NAMES
    out = ps.text("Abholung in 70565 Stuttgart-Vaihingen und Stuttgart Mitte")
    assert "stuttgart" not in out.lower()
    assert "Vaihingen" not in out  # the city after a postcode is learned from the pattern
    assert ps.verify([out]).ok


def test_unknown_large_city_in_a_signature_is_replaced():
    ps = p()
    out = ps.text("Viele Grüße aus Hamburg")
    assert "Hamburg" not in out and ps.verify([out]).ok


def test_dates_weekdays_sizes_waste_types_and_quantities_are_kept():
    ps = p()
    text = (
        "Bitte nächsten Dienstag (09.12.2026) zwei 10 m³ Abrollcontainer Holz A2 stellen, "
        "Mittwoch 2026-12-10 leeren, 3 Stück, ab 07:30 Uhr."
    )
    assert ps.text(text) == text


def test_names_equal_to_words_the_agent_needs_are_a_known_limit():
    ps = p()
    ps.person("Paul Freitag")  # a surname that is a weekday stays (documented limit)
    out = ps.text("Bitte am Freitag holen. Gruß Paul")
    assert "am Freitag holen" in out and "Paul" not in out


def test_model_spans_are_registered_and_applied_everywhere():
    ps = p()
    first = ps.run(["Die Okonomo liefert an Halde Wiesgrund.", "Okonomo ruft an."])
    assert "Okonomo" in first[0]  # nothing knew it yet
    taken = ps.add_spans(
        [("Okonomo", COMPANY), ("Halde Wiesgrund", "other"), ("not in text", PERSON)],
        "\n".join(first),
    )
    assert taken == 2
    final = ps.run(["Die Okonomo liefert an Halde Wiesgrund.", "Okonomo ruft an."])
    assert all("Okonomo" not in t and "Wiesgrund" not in t for t in final)
    assert ps.verify(final).ok


def test_model_spans_cannot_target_placeholders_or_hallucinate():
    ps = p()
    out = ps.text("Gruß\nTheodor Quastenberg")
    placeholder = out.split("\n")[-1]
    assert ps.add_spans([(placeholder, PERSON)], out) == 0
    assert ps.add_spans([("Ganz woanders", PERSON)], out) == 0


def test_verifier_fails_closed_on_any_remaining_known_value_or_pattern():
    ps = p()
    ps.person("Theodor Quastenberg")
    ps.number("100234")
    assert not ps.verify(["Gruß, QUASTENBERG"]).ok
    assert "known:person" in ps.verify(["Gruß, Quastenberg"]).leaks
    assert "known:number" in ps.verify(["Kunde 100 234"]).leaks
    for leak in (
        "a@b.example",
        "https://intern.example/x",
        "0171 2345678",
        "EN26000001",
        "DE12 5001 0517 0648 4898 90",
        "PLZ 45127",
        "Konto 12345678",
        "aus Dortmund",
    ):
        assert not ps.verify([f"Text {leak} Ende"]).ok, leak
    # this case's own placeholders are not leaks
    placeholder = ps.text("Gruß, Quastenberg")
    assert ps.verify([placeholder]).ok


def test_values_kept_on_purpose_are_not_number_leaks_but_known_values_still_are():
    """Waste catalogue (AVV) codes and their descriptions are public classification
    values the case keeps; "17 09 04" looks like a six-digit run to the pattern check."""
    ps = p()
    ps.person("Theodor Quastenberg")
    code = ps.keep("17 09 04")
    text = ps.keep("Bauabfälle mit Ausnahme derjenigen, die unter 17 09 01 und 17 09 03 fallen")
    assert code == "17 09 04" and text.endswith("17 09 03 fallen")
    assert ps.verify([code, text]).ok
    # only the kept literal is exempt: the same digits elsewhere, or a real name in a
    # kept value, still fail closed
    assert "pattern:number" in ps.verify(["Konto 17 09 04 55"]).leaks
    assert "pattern:number" in ps.verify(["Telefon 170 904"]).leaks
    assert "known:person" in ps.verify([ps.keep("17 09 04 Quastenberg")]).leaks
    assert ps.keep(None) is None and ps.keep("") == ""


def test_a_placeholder_house_number_cannot_mask_a_real_postcode():
    ps = p()
    ps.street("Lindwurmstraße 41")
    ps._values[("house", "x")] = "41"  # force a short placeholder
    ps.placeholders.add("41")
    assert not ps.verify(["Leak: 41234"]).ok


def test_a_real_word_equal_to_a_placeholder_fails_closed():
    ps = p()
    first = ps.person("Theodor Quastenberg")
    placeholder_word = first.split()[-1]
    ps.person(placeholder_word)  # e.g. found later by the model in another mail
    assert "collision" in ps.verify(["x"]).leaks


@pytest.mark.parametrize("seed", range(5))
def test_placeholders_differ_from_the_real_value_for_any_seed(seed):
    ps = p(seed)
    assert ps.postcode("12345") != "12345"
    assert ps.number("4711") != "4711"
    assert base_form(ps.person("Kim").strip()) != "kim"


def test_two_cases_get_independent_placeholders():
    a = Pseudonymiser(random.Random(1))  # noqa: S311
    b = Pseudonymiser(random.Random(2))  # noqa: S311
    names = {a.company("Kranzhuber Bau"), b.company("Kranzhuber Bau")}
    assert len(names) == 2  # nothing ties one case's placeholders to another's


def test_iso_timestamps_are_kept_and_pass_the_verifier():
    ps = p()
    stamp = "2026-12-01T08:15:00+00:00"
    assert ps.text(f"Eingang {stamp}, Kunde 4711203").startswith(f"Eingang {stamp}, Kunde ")
    assert ps.verify([stamp, "2026-12-01T08:15:00.123456Z"]).ok
    assert not ps.verify(["2026-12-01 4711203"]).ok


def test_the_verifier_does_not_trust_the_replacer(monkeypatch):
    """Every registered value is checked again with the verifier's own normalisation:
    a replacer that misses a spelling cannot make the verifier miss it too."""
    ps = p()
    ps.person("André Kowalczyk")
    ps.company("Bau Service Nord GmbH")
    ps.person("Mei Li")
    ps.number("123")
    monkeypatch.setattr(Pseudonymiser, "_replace_tokens", lambda self, s: s)
    monkeypatch.setattr(Pseudonymiser, "_replace_squeezed", lambda self, s: s)
    monkeypatch.setattr(Pseudonymiser, "_registered_numbers", lambda self, s: s)
    for leak, kind in (
        ("Gruß, ANDRE KOWALCZYK", "known:person"),
        ("Gruss, Kowalczyks Team", "known:person"),
        ("die Bau-Service  Nord GmbH", "known:company"),
        ("Rückfragen an Li.", "known:person"),
        ("Kunde 1 23", "known:number"),
    ):
        out = ps.text(leak)
        assert kind in ps.verify([out]).leaks, leak


def test_a_registered_value_the_verifier_cannot_check_fails_closed():
    ps = p()
    ps.person("A.")  # a single letter: no safe way to look for it
    assert "known:person:unchecked" in ps.verify(["Bitte tauschen."]).leaks
    ps = p()
    ps.person("Disposition")  # only a role word: nothing personal to look for
    assert ps.verify(["Bitte tauschen."]).ok


def test_short_names_are_replaced_in_context_and_block_when_alone():
    ps = p()
    ps.person("Mei Li")
    out = ps.text("Frau Li ruft an. Gruß, Mei Li")
    assert not re.search(r"\bLi\b", out) and ps.verify([out]).ok
    alone = ps.text("Li ruft an.")
    assert "Li ruft" in alone and "known:person" in ps.verify([alone]).leaks
    seen = ps.text("Li ruft an.")
    ps.add_spans([("Li", PERSON)], seen)  # the model flagged it: replaced everywhere
    final = ps.text("Li ruft an.")
    assert "Li " not in final and ps.verify([final]).ok


def test_names_equal_to_words_the_agent_reads_are_replaced_in_context_only():
    ps = p()
    ps.person("Paul Freitag")
    out = ps.text("Bitte am Freitag holen, Herr Freitag. Gruß Paul Freitag")
    assert "am Freitag holen" in out
    assert "Herr Freitag" not in out and "Paul" not in out
    assert ps.verify([out]).ok


@pytest.mark.parametrize(
    "text",
    ["0171 17 09 04", "17 09 04@kranz.example", "Tel 17 09 04", "17 09 04 55", "+49.17 09 04.5"],
)
def test_a_kept_code_does_not_hide_a_phone_number_or_address_around_it(text):
    ps = p()
    ps.keep("17 09 04")
    out = ps.text(text)
    assert ps.verify([out]).ok
    assert out != text
    assert not ps.verify([text]).ok


def test_reply_readable_content_survives_and_a_registered_number_inside_it_blocks():
    """A registered number equal to a year or a catalogue code, with no identifier cue
    before it, cannot be told from the date or code: the text stays readable, and the
    verifier blocks the case as ambiguous (review F1). Without such a number it passes."""
    text = (
        "Gesendet: Montag, 3. März 2026 10:00\n"
        "AVV 17 09 04 und Abfallschlüssel 170904, KW 50, 3 x 7 cbm, 1.100 l, 14 Uhr"
    )
    plain = p()
    assert plain.text(text) == text and plain.verify([text]).ok
    for registered in ("2026", "170904"):
        ps = p()
        ps.number(registered)
        out = ps.text(text)
        assert out == text and "known:number" in ps.verify([out]).leaks


def test_a_postcode_after_d_is_replaced_with_its_town():
    ps = p()
    ps.postcode("80999")
    out = ps.text("D-80999 Kleinmoorstedt und D-25746 Heide")
    assert "80999" not in out and "25746" not in out
    assert "Kleinmoorstedt" not in out and "Heide" not in out
    assert out.startswith("D-80") and ps.verify([out]).ok
    assert "pattern:postcode" in ps.verify(["D-25746"]).leaks


@pytest.mark.parametrize("size,overlap", [(10, 3), (12_000, 400), (50, 49)])
def test_chunks_cover_every_short_span_whole(size, overlap):
    text = "".join(chr(65 + i % 26) for i in range(3 * size + 7))
    parts = chunks(text, size, overlap)
    assert all(len(c) <= size for c in parts)
    assert "".join(c[: size - overlap] for c in parts[:-1]) + parts[-1] == text
    for start in range(0, len(text) - overlap, max(1, size // 7)):
        span = text[start : start + overlap]
        assert any(span in c for c in parts)
    assert chunks("", 10, 3) == [] and chunks("kurz", 10, 3) == ["kurz"]


# --- found live and by the second review --------------------------------------------


@pytest.mark.parametrize("value", ["GmbH & Co. KG", "GmbH", "AG", "e.K."])
def test_a_value_of_legal_forms_only_is_not_a_name_and_does_not_block(value):
    # A directory field holding nothing but a legal form identifies nobody.
    ps = p()
    ps.company(value)
    ps.company("Brandtwerk Tiefbau GmbH & Co. KG")
    out = ps.run([f"Gruß\nBrandtwerk Tiefbau {value}\nund {value}"])
    assert "Brandtwerk" not in out[0]
    assert ps.verify(out).ok, ps.verify(out).leaks


def test_a_model_span_with_one_of_our_placeholders_still_registers_the_rest():
    ps = p()
    ps.person("Uli Marquardt")
    first = ps.run(["Uli Marquardt und Ewa Nowak kommen."])
    placeholder = first[0].split(" und ")[0]
    ps.add_spans([(f"{placeholder} und Ewa Nowak", "person")], first[0])
    out = ps.run(["Uli Marquardt und Ewa Nowak kommen."])
    assert "Nowak" not in out[0] and "Ewa" not in out[0]


@pytest.mark.parametrize("spelling", ["4711 - 08", "4711\u201308", "4711_08", "4711 / 08"])
def test_a_registered_number_in_any_separator_spelling_is_replaced(spelling):
    ps = p()
    ps.number("4711-08")
    out = ps.run([f"Kundennummer {spelling} bitte"])
    assert "4711" not in out[0]
    # And the verifier finds it on its own if the replacer had missed it.
    assert not ps.verify([f"Kundennummer {spelling} bitte"]).ok


@pytest.mark.parametrize(
    "text", ["bitte 500123 Container", "Nr 123456 Stück", "Nr. 12.34.56", "am 123456 Uhr"]
)
def test_a_registered_number_that_looks_like_a_quantity_is_replaced_or_blocks(text):
    """After a cue, or where it is no quantity, it is replaced; an un-cued one in a
    quantity's shape ("500123 Container") stays and blocks the case as ambiguous."""
    ps = p()
    ps.number("500123")
    ps.number("123456")
    out = ps.run([text])
    replaced = "500123" not in out[0] and "123456" not in out[0].replace(".", "")
    assert replaced or "known:number" in ps.verify(out).leaks
    assert replaced == (text != "bitte 500123 Container")
    assert not ps.verify([text]).ok  # the verifier does not trust the protection


def test_liebe_gruesse_is_a_closing_not_a_name():
    ps = p()
    out = ps.run(["Ja, passt so.\n\nLiebe Grüße\nAnna"])
    assert "Liebe Grüße" in out[0]
    assert "Anna" not in out[0]


@pytest.mark.parametrize("placeholder", ["03", "12", "2026", "10"])
def test_a_placeholder_equal_to_part_of_a_date_does_not_break_the_date_for_the_verifier(
    placeholder,
):
    # Found live: a fake house number "03" masked the day of "2026-12-03", and the rest
    # read as a long number: the case was blocked at random.
    ps = p()
    ps._remember(placeholder)
    assert ps.verify(["letzte Bestellung 2026-12-03, am 03.12.2026 um 10:03"]).ok


@pytest.mark.parametrize("seed", range(12))
def test_real_streets_and_towns_never_equal_a_placeholder_given_out_earlier(seed):
    # Found live: placeholders were built from common street stems ("Linden" + "straße"),
    # so a real "Lindenstraße" registered after the placeholder "Lindenstraße" was given
    # out collided, and the case failed closed at random.
    from alc.domain.pseudonymise import CITY_NAMES, STREET_STEMS

    ps = p(seed)
    for i in range(6):
        ps.street(f"Weidenstraße {i + 1}")
        ps.city(f"Altdorf{i}")
    common = ["Ahorn", "Birken", "Eschen", "Linden", "Ulmen", "Erlen", "Kastanien", "Lerchen"]
    for stem in common:
        ps.street(f"{stem}straße 4")
        ps.street(f"{stem}weg 4")
    for town in ["Birkenfelde", "Lerchenau", "Steinmarkt", "Rabenfurt", "Talhausen"]:
        ps.city(town)
    out = ps.run(["Lindenstraße 4, Ahornweg 4, Birkenfelde"])
    assert ps.verify(out).ok, ps.verify(out).leaks
    assert not any(stem in common for stem in STREET_STEMS)
    assert not any(name in ("Birkenfelde", "Lerchenau", "Steinmarkt") for name in CITY_NAMES)


# --- third review (F1): the verifier on its own --------------------------------------------


@pytest.mark.parametrize(
    "register, leak",
    [
        (("person", "Peter Damm"), "Rückfragen an Damm (Polier)."),
        (("person", "Peter Damm"), "Danke.\n\nGruß\nDamm"),
        (("person", "Peter Hof"), "Herr Hof ruft an."),
        (("person", "Paul Freitag"), "Freitag hat angerufen."),
        (("person", "Paul Freitag"), "Freitags Mulde steht hinten."),
        (("person", "Anna Großmann"), "Bitte Groß-\nmann anrufen."),
        (("person", "Hans Koch"), "Die KochBau ruft an."),
        (("company", "Logistik West AG"), "Hier ist die Logistik\nWest."),
        (("company", "Bau Service Nord GmbH"), "die bau-service nord ruft an"),
        (("number", "4711"), "Kunde 47 11 Container tauschen"),
        (("number", "4711"), "Bitte 4711 Container"),  # a quantity's shape: ambiguous
        (("number", "170904"), "Kunde 17 09 04 Mulde"),
        (("number", "815"), "Servicepunkt 815 Tonnen leeren"),
        (("number", "815"), "Bitte 815 prüfen"),
        (("number", "7"), "Servicepunkt 7 leeren"),
    ],
)
def test_the_verifier_finds_registered_values_the_replacer_left(monkeypatch, register, leak):
    """With every replacing pass switched off, the verifier still blocks (review F1)."""
    ps = p()
    getattr(ps, register[0])(register[1])
    for name in (
        "_replace_tokens",
        "_replace_squeezed",
        "_registered_numbers",
        "_replace_context_names",
    ):
        monkeypatch.setattr(Pseudonymiser, name, lambda self, s: s)
    out = ps.text(leak)
    assert not ps.verify([out]).ok, leak


@pytest.mark.parametrize(
    "register, text",
    [
        (("person", "Peter Hof"), "Bitte die Mulde am Hof abstellen."),
        (("person", "Paul Freitag"), "Bitte am Freitag holen, Freitag 10 Uhr passt."),
        (("person", "Paul Freitag"), "freitags geht es nicht"),
        (("person", "Lena Holz"), "Holz"),
        (("number", "3"), "Bitte 3 Container um 10:00 Uhr"),
        (("number", "10"), "Bitte 3 Container um 10:00 Uhr"),
        (("number", "815"), "Bitte 815 Liter"),
    ],
)
def test_the_common_word_or_a_quantity_is_no_leak(register, text):
    ps = p()
    getattr(ps, register[0])(register[1])
    out = ps.text(text)
    assert out == text and ps.verify([out]).ok


def test_a_model_span_equal_to_a_registered_generic_name_is_never_dropped():
    ps = p()
    ps.person("Peter Damm")
    seen = ps.text("Die Mulde steht am Damm.")  # the common word: left for the model
    assert "am Damm" in seen
    assert ps.add_spans([("Damm", PERSON)], seen) == 1  # registered: never dropped
    out = ps.text("Die Mulde steht am Damm.")
    assert "Damm" not in out and ps.verify([out]).ok


# --- fourth review (F1 a-d): value shapes the earlier tests did not register -----------

_N4711 = r"4\W{0,3}7\W{0,3}1\W{0,3}1"
_WIESEL = "Wiesel Bau Service Nord GmbH"
_HALLE_ADDRESS = "Osterweg 5, 06108 Halle (Saale)"
_FOURTH_REVIEW = [
    # (a) a registered number with letters or separators: its digits alone, glued, other
    # separators
    (("number", "S-502"), "Bitte am Standort 502 den Container tauschen.", r"5\W{0,3}0\W{0,3}2"),
    (("number", "S-502"), "Standortnummer 502 bitte tauschen", r"5\W{0,3}0\W{0,3}2"),
    (("number", "S-502"), "Behälter xS-502 tauschen.", r"5\W{0,3}0\W{0,3}2"),
    (("number", "S-502"), "S-502a", r"5\W{0,3}0\W{0,3}2"),
    (("number", "S-5021"), "Standort 5021", r"5\W{0,3}0\W{0,3}2\W{0,3}1"),
    (("number", "K-4711"), "Kunde 4711 tauschen", _N4711),
    (("number", "K4711"), "Kunde 4711 tauschen", _N4711),
    (("number", "47/11"), "Unsere Kundennummer 47-11, bitte tauschen.", _N4711),
    (("number", "47/11"), "Kunde 4711", _N4711),
    # (b) a town of several words whose head is a generic word
    (("address", _HALLE_ADDRESS), "Baustelle in Halle, bitte tauschen.", r"\bHalle\b"),
    (("city", "Halle (Saale)"), "in Halle", r"\bHalle\b"),
    (("city", "Halle (Saale)"), "aus Halle", r"\bHalle\b"),
    (("city", "Halle (Saale)"), "nach Halle liefern", r"\bHalle\b"),
    (("city", "Halle (Saale)"), "Am Ring 12, Halle", r"\bHalle\b"),
    (("city", "Halle (Saale)"), "Halle/Saale", r"\bHalle\b|Saale"),
    (("city", "Hof (Saale)"), "Lieferung nach Hof, Osterweg 5", r"\bHof\b"),
    # (c) a run of a company's significant words that is not the whole run
    (("company", _WIESEL), "Hier ist die Bau Service Nord, bitte.", r"Bau\W*Service\W*Nord"),
    (("company", _WIESEL), "BauServiceNord", r"Bau\W*Service\W*Nord"),
    (("company", _WIESEL), "Gruß\nWiesel Bau Service Nord GmbH", r"Bau\W*Service|Service\W*Nord"),
    # (d) a surname the agent reads, beside placeholders only
    (("person", "Anna Freitag"), "Freitag, Anna", r"Freitag"),
    (("person", "Anna Freitag"), "Freitag (Anna)", r"Freitag"),
    (("person", "Max Holz"), "Holz, Max", r"Holz"),
]  # fmt: skip


@pytest.mark.parametrize("register, text, real", _FOURTH_REVIEW)
def test_fourth_review_shapes_are_replaced_or_block(register, text, real):
    """Each reproduction of the fourth review: as the worker runs it (no model spans),
    the stored text holds no part of the registered value, or the case blocks."""
    for seed in (7, 11, 1234):
        ps = Pseudonymiser(random.Random(seed))  # noqa: S311
        getattr(ps, register[0])(register[1])
        seen = ps.text(text)
        ps.add_spans([], seen or "")
        out = ps.text(text)
        if ps.verify([out]).ok:
            assert not re.search(real, out, re.IGNORECASE), (seed, out)


@pytest.mark.parametrize("register, text, real", _FOURTH_REVIEW)
def test_fourth_review_shapes_block_without_the_replacer(monkeypatch, register, text, real):
    """The same with every replacing pass switched off: the verifier blocks on its own."""
    ps = p()
    getattr(ps, register[0])(register[1])
    for name in (
        "_replace_tokens",
        "_replace_squeezed",
        "_registered_numbers",
        "_replace_context_names",
    ):
        monkeypatch.setattr(Pseudonymiser, name, lambda self, s: s)
    out = ps.text(text)
    assert not ps.verify([out]).ok, out


def test_freitag_with_an_address_block_below_is_replaced_or_blocks():
    for seed in (7, 11, 1234):
        ps = Pseudonymiser(random.Random(seed))  # noqa: S311
        ps.person("Anna Freitag")
        ps.street("Osterweg 5")
        ps.postcode("80999")
        ps.city("Quellbrück")
        text = "Freitag\nOsterweg 5\n80999 Quellbrück"
        out = ps.text(text)
        assert not ps.verify([out]).ok or "Freitag" not in out, out


def test_the_common_word_beside_a_placeholder_after_an_article_stays():
    ps = p()
    ps.person("Anna Freitag")
    text = "Bitte am Freitag, Anna kommt."
    out = ps.text(text)
    assert out.startswith("Bitte am Freitag,") and "Anna" not in out
    assert ps.verify([out]).ok
