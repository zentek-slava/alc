"""Location directory: minimising order rows, choosing the newest order per service point,
the adaptive prefix scan and ranking search candidates. All data is invented."""

from datetime import date

import pytest

from alc.domain.directory import (
    FULL_PATTERN_LENGTH,
    ROW_CAP,
    Candidate,
    OrderRow,
    ScanCursor,
    ScoredEntry,
    cited_contradicted,
    decide_resolution,
    entries_from_rows,
    minimise_row,
    next_cursor_after_call,
    pattern_for,
    rank_candidates,
    seed_cursor,
)

CONTACT_FIELDS = (
    "ANSPRECHPARTNER",
    "ENTSORGER_EMAIL_B",
    "ENTSORGER_EMAIL_L",
    "ENTSORGER_TELEFON_NR_B",
    "ENTSORGER_TELEFON_NR_L",
    "ENTSORGER_STRASSE_B",
    "ENTSORGER_STRASSE_L",
    "ENTSORGER_POSTLEITZAHL_B",
    "ENTSORGER_POSTLEITZAHL_L",
    "ENTSORGER_ORT_B",
    "ENTSORGER_ORT_L",
)


def raw_row(**overrides):
    row = {
        "AUFTRAG_NR": "EN26000001",
        "AUFTRAG_POS_NR": "1",
        "AUFTRAG_DATUM": "2026-11-02 00:00:00.000",
        "WUNSCH_DATUM": "2026-11-05 00:00:00.000",
        "AUSFUEHRUNG_DATUM": None,
        "AUFTRAGSART": "tauschen",
        "AUFTRAGSTYP": "Abruf",
        "AUFTRAGSSTATUS": "1",
        "ANFAHRRYTHMUS": None,
        "PLAN_MENGE": 1,
        "ECHT_MENGE": None,
        "KUNDE_NR": "1000001",
        "CUSTOMER_NAME": "Beispiel Bau GmbH",
        "CUSTOMER_NAME_2": None,
        "LOCATION_ID": 501,
        "STANDORT_NR": "S-501",
        "STANDORT_NAME": "Lager Nord",
        "STANDORT_NAME_EXTERN": None,
        "STANDORT_STRASSE": "Musterweg 1",
        "STANDORT_POSTLEITZAHL": "12345",
        "STANDORT_ORT": "Musterstadt",
        "STANDORT_LAND": "Deutschland",
        "LEISTUNGSORT_NR": "900001",
        "BEHAELTER": "Absetzmulde 7 m³",
        "BEHAELTER_NR": "AM7",
        "SORTE": "Bauschutt",
        "SORTE_NR": "BS",
        "AVV_NR": "170107",
        "AVV_BESCHREIBUNG": "Gemische aus Beton",
        "ENTSORGER_NR_BEAUFTRAGTER": "E-1",
        "ENTSORGER_NAME_B": "Entsorgung Beispiel",
        "ENTSORGER_NR_LEISTENDER": "E-2",
        "ENTSORGER_NAME_L": "Container Muster",
        "KOSTENTRAEGER_NR": None,
        "REFERENZ_NR_EXTERN": None,
        "EXTERNE_STANDORT_NR": None,
        "ANSPRECHPARTNER": "Erika Muster",
        "ENTSORGER_EMAIL_B": "dispo@entsorgung.example",
        "ENTSORGER_EMAIL_L": "info@container.example",
        "ENTSORGER_TELEFON_NR_B": "+49 000 000000",
        "ENTSORGER_TELEFON_NR_L": "+49 000 111111",
        "ENTSORGER_STRASSE_B": "Hofweg 2",
        "ENTSORGER_STRASSE_L": "Hofweg 3",
        "ENTSORGER_POSTLEITZAHL_B": "54321",
        "ENTSORGER_POSTLEITZAHL_L": "54321",
        "ENTSORGER_ORT_B": "Beispielhausen",
        "ENTSORGER_ORT_L": "Beispielhausen",
        "AUSFUEHRUNG_DATUM_AB": None,
    }
    row.update(overrides)
    return row


def test_minimise_drops_every_contact_field_and_unknown_field():
    row = minimise_row(raw_row(UNEXPECTED_FIELD="x"))
    dumped = repr(row)
    for field in CONTACT_FIELDS:
        assert field.lower() not in dumped.lower()
    for value in ("Erika Muster", "dispo@", "+49", "Hofweg", "Beispielhausen", "54321"):
        assert value not in dumped
    assert not hasattr(row, "unexpected_field")
    assert row.order_number == "EN26000001"
    assert row.order_date == date(2026, 11, 2)
    assert row.service_point == "900001"
    assert row.location_id == "501"
    assert row.planned_quantity == 1


def test_minimise_tolerates_nulls_and_wrong_types():
    row = minimise_row({"AUFTRAG_NR": "EN26000002", "PLAN_MENGE": "zwei", "AUFTRAG_DATUM": "?"})
    assert isinstance(row, OrderRow)
    assert row.planned_quantity is None and row.order_date is None
    assert row.customer_name is None


def test_entries_keep_the_newest_order_per_service_point():
    rows = [
        minimise_row(raw_row(AUFTRAG_NR="EN26000001", AUFTRAG_DATUM="2026-10-01 00:00:00.000")),
        minimise_row(
            raw_row(
                AUFTRAG_NR="EN26000009",
                AUFTRAG_DATUM="2026-11-20 00:00:00.000",
                AUFTRAGSART="leeren",
            )
        ),
        minimise_row(raw_row(AUFTRAG_NR="EN26000005", LEISTUNGSORT_NR="900002")),
        minimise_row(raw_row(LEISTUNGSORT_NR=None)),
    ]
    entries = {e.service_point: e for e in entries_from_rows(rows)}
    assert set(entries) == {"900001", "900002"}
    assert entries["900001"].last_order_number == "EN26000009"
    assert entries["900001"].last_order_action == "leeren"


# --- adaptive prefix scan ------------------------------------------------------


def test_seed_scans_the_current_year_first_then_the_previous():
    cursor = seed_cursor(2026)
    assert cursor.pending == ["EN25", "EN26"]  # a stack: the last is taken first
    assert cursor.next_prefix() == "EN26"


def test_a_capped_answer_descends_one_digit_newest_first():
    cursor = ScanCursor(pending=["EN25", "EN26"])
    after = next_cursor_after_call(cursor, "EN26", rows_returned=ROW_CAP)
    assert after.pending[0] == "EN25"
    assert after.pending[-1] == "EN269" and after.pending[1] == "EN260"
    assert len(after.pending) == 11


def test_an_uncapped_answer_does_not_descend():
    after = next_cursor_after_call(ScanCursor(pending=["EN25", "EN26"]), "EN26", rows_returned=12)
    assert after.pending == ["EN25"]


def test_descending_stops_at_full_length():
    full = "EN26123456"
    assert len(full) == FULL_PATTERN_LENGTH
    after = next_cursor_after_call(ScanCursor(pending=[full]), full, rows_returned=ROW_CAP)
    assert after.pending == []


def test_patterns_are_prefix_likes_except_at_full_length():
    assert pattern_for("EN26") == "EN26%"
    assert pattern_for("EN26123456") == "EN26123456"


def test_cursor_survives_a_json_round_trip():
    cursor = ScanCursor(pending=["EN25", "EN261"], cycle=3, calls_in_cycle=17)
    assert ScanCursor.from_json(cursor.to_json()) == cursor


# --- ranking and the deterministic rule ----------------------------------------


def scored(service_point, customer="1000001", location="501", **scores):
    entry = entries_from_rows(
        [
            minimise_row(
                raw_row(LEISTUNGSORT_NR=service_point, KUNDE_NR=customer, LOCATION_ID=location)
            )
        ]
    )[0]
    base = {"company": None, "street": None, "postcode": None, "city": None}
    base.update(scores)
    # By default a fully agreeing company stands for an exact name match.
    base.setdefault("company_exact", (base["company"] or 0) >= 1.0)
    return ScoredEntry(entry=entry, **base)


def test_candidates_are_grouped_by_customer_and_location_with_their_service_points():
    candidates = rank_candidates(
        [
            scored("900001", company=0.95, street=0.9),
            scored("900002", company=0.95, street=0.9),
            scored("900003", customer="1000002", location="777", company=0.4),
        ]
    )
    assert [c.customer_number for c in candidates] == ["1000001", "1000002"]
    assert [s.service_point for s in candidates[0].service_points] == ["900001", "900002"]
    assert candidates[0].score > candidates[1].score


def test_at_most_eight_candidates():
    many = [scored(f"9{i:05d}", customer=f"{i}", location=f"{i}", company=0.5) for i in range(20)]
    assert len(rank_candidates(many)) == 8


def test_exactly_one_strong_candidate_resolves():
    candidates = rank_candidates(
        [
            scored("900001", company=1.0, street=0.9, postcode=1.0),
            scored("900003", customer="2", location="2", company=0.3),
        ]
    )
    decision = decide_resolution(candidates)
    assert decision.resolved is candidates[0]
    assert decision.needs_tie_break == ()


def test_two_strong_candidates_need_a_tie_break():
    candidates = rank_candidates(
        [
            scored("900001", company=1.0, street=0.9),
            scored("900003", customer="2", location="2", company=1.0, street=0.9),
        ]
    )
    assert all(c.strong for c in candidates)
    decision = decide_resolution(candidates)
    assert decision.resolved is None
    assert len(decision.needs_tie_break) == 2


def test_postcode_alone_never_resolves():
    candidates = rank_candidates([scored("900001", postcode=1.0)])
    decision = decide_resolution(candidates)
    assert decision.resolved is None


def test_no_candidate_is_unclear():
    decision = decide_resolution([])
    assert decision.resolved is None and decision.needs_tie_break == ()


def test_order_numbers_and_patterns_match_as_a_whole():
    from alc.domain.directory import ORDER_NUMBER, PATTERN, is_order_number
    from alc.domain.orders import Hints

    assert is_order_number("EN12345678") and is_order_number("en12345678")
    assert not is_order_number("EN12345678\n")
    assert ORDER_NUMBER.fullmatch("EN12345678\n") is None
    assert PATTERN.fullmatch("EN26%\n") is None
    assert Hints(order_numbers=["EN12345678\n", "EN87654321"]).cited_orders == ["EN87654321"]
    assert ScanCursor.from_json('{"pending": ["EN26\\n", "EN25"]}').pending == ["EN25"]


def test_rows_without_customer_or_location_are_skipped_at_import():
    rows = [
        minimise_row(raw_row(LEISTUNGSORT_NR="900001")),
        minimise_row(raw_row(LEISTUNGSORT_NR="900002", KUNDE_NR=None)),
        minimise_row(raw_row(LEISTUNGSORT_NR="900003", LOCATION_ID=None)),
        minimise_row(raw_row(LEISTUNGSORT_NR="900004", KUNDE_NR="  ", LOCATION_ID="")),
    ]
    assert [e.service_point for e in entries_from_rows(rows)] == ["900001"]


# --- Customer Resolution needs two agreeing fields, and a distinctive name (S3) ----------


@pytest.mark.parametrize(
    "query, name, low, high",
    [
        ("Beispiel Bau GmbH", "Beispiel Bau GmbH", 1.0, 1.0),
        ("Beispiel Bau", "Beispiel Bau GmbH & Co. KG", 1.0, 1.0),
        ("Müller Bau", "Mueller Bau GmbH", 1.0, 1.0),
        ("Müllerbau", "Müller Bau GmbH", 1.0, 1.0),
        ("Schmitt GmbH", "Schmidt GmbH", 0.8, 1.0),  # a typo still agrees
        ("Schmidt GmbH", "Autohaus Schmidt GmbH", 0.0, 0.6),  # only part of the name
        ("Recycling", "Muster Recycling AG", 0.0, 0.0),  # a generic word says nothing
        ("Entsorgung GmbH", "Entsorgung Beispiel GmbH", 0.0, 0.0),
        ("Beispiel", "Völlig Anders KG", 0.0, 0.0),
    ],
)
def test_company_agreement_uses_distinctive_words_only(query, name, low, high):
    from alc.domain.directory import company_agreement

    assert low <= company_agreement(query, name) <= high


def test_company_agreement_takes_the_best_name_and_none_without_a_query():
    from alc.domain.directory import company_agreement

    assert company_agreement("Lager Nord", "Beispiel Bau GmbH", None, "Lager Nord") == 1.0
    assert company_agreement(None, "Beispiel Bau GmbH") is None
    assert company_agreement("", "Beispiel Bau GmbH") is None


@pytest.mark.parametrize(
    "scores",
    [
        {"company": 1.0},  # company alone
        {"street": 1.0},  # a street alone: whoever lives there
        {"postcode": 1.0, "city": 1.0},  # a town is not an address
        {"company": 0.5, "street": 1.0, "postcode": 1.0, "city": 1.0},  # name contradicts
        {"company": 1.0, "city": 1.0, "postcode": 0.0},  # postcode contradicts
        {"street": 1.0, "postcode": 1.0},  # no company: whoever is at that address
        {"company": 1.0, "city": 1.0},  # a town is not an address
        {"company": 0.9, "postcode": 1.0, "company_exact": False},  # only similar
        {"company": 1.0, "street": 1.0, "house_number_agrees": False},  # another number
    ],
)
def test_one_field_or_a_contradiction_never_resolves(scores):
    decision = decide_resolution(rank_candidates([scored("900001", **scores)]))
    assert decision.resolved is None


@pytest.mark.parametrize(
    "scores",
    [
        {"company": 1.0, "postcode": 1.0},
        {"company": 0.9, "street": 0.85, "company_exact": True},
        {"company": 1.0, "street": 1.0, "postcode": 1.0, "city": 1.0},
    ],
)
def test_two_independent_agreeing_fields_resolve(scores):
    decision = decide_resolution(rank_candidates([scored("900001", **scores)]))
    assert decision.resolved is not None


def test_a_company_only_candidate_goes_to_the_tie_break():
    decision = decide_resolution(rank_candidates([scored("900001", company=1.0)]))
    assert [c.customer_number for c in decision.needs_tie_break] == ["1000001"]


def test_near_duplicates_are_told_apart_by_the_postcode():
    candidates = rank_candidates(
        [
            scored("900001", company=1.0, postcode=1.0),
            scored("900002", customer="2", location="2", company=1.0, postcode=0.0),
        ]
    )
    decision = decide_resolution(candidates)
    assert decision.resolved is not None and decision.resolved.customer_number == "1000001"


@pytest.mark.parametrize(
    "value",
    [
        "EN" + "١٢٣٤٥٦٧٨",  # Arabic-Indic digits
        "EN" + "".join(chr(0xFF11 + i) for i in range(8)),  # fullwidth digits
        "EN1234567٨",  # one non-ASCII digit
    ],
)
def test_order_numbers_and_patterns_accept_ascii_digits_only(value):
    from alc.domain.directory import is_order_number, is_pattern
    from alc.domain.orders import Hints

    assert not is_order_number(value)
    assert not is_pattern(value) and not is_pattern(value + "%")
    assert Hints(order_numbers=[value]).cited_orders == []


@pytest.mark.parametrize(
    "query, name, exact",
    [
        ("Müller", "Müller & Söhne Bau GmbH", True),
        ("Müller", "Möller Bau GmbH", False),  # a near-miss surname is another company
        ("Mueller Bau", "Müller Bau GmbH", True),  # umlaut folding
        ("MÜLLER", "müller gmbh", True),  # case
        ("Müllerbau", "Müller Bau GmbH", True),  # a generic tail
        ("Schmitt GmbH", "Schmidt GmbH", False),  # a typo is not exact
        ("Schmidt Beispiel", "Schmidt GmbH", False),  # every distinctive word must match
        ("Bau GmbH", "Bau GmbH", False),  # nothing distinctive
        ("Straße", "Straße GmbH", True),
        ("Groß", "Gross KG", True),  # ß folding
    ],
)
def test_company_exact_is_exact_after_normalisation(query, name, exact):
    from alc.domain.directory import company_exact

    assert company_exact(query, name) is exact


@pytest.mark.parametrize(
    "given, known, agree",
    [
        ("Musterweg 1", "Musterweg 1", True),
        ("Musterweg 1", "Musterweg 3", False),
        ("Musterweg 12 a", "Musterweg 12a", True),
        ("Musterweg 12a", "Musterweg 12b", False),
        ("Musterweg", "Musterweg 3", True),  # one side without a number
        ("Hauptstr. 3-5", "Hauptstr. 3", True),
        ("Straße des 17. Juni", "Straße des 17. Juni 4", True),
    ],
)
def test_house_numbers_must_be_equal_when_both_are_given(given, known, agree):
    from alc.domain.directory import house_numbers_agree

    assert house_numbers_agree(given, known) is agree


# --- review 4: what a mail says against the order it cites ------------------------------


@pytest.mark.parametrize(
    ("fields", "contradicted"),
    [
        ({}, False),
        ({"company": "Beispiel"}, False),
        ({"company": "Beispiel Bau"}, False),
        ({"company": "beispiel gmbh"}, False),
        ({"company": "Bespiel Bau"}, True),  # similar is not the same
        ({"company": "Beispiel Nord Bau"}, True),
        ({"company": "Bau GmbH"}, True),  # nothing distinctive
        ({"postcode": "12345"}, False),
        ({"postcode": "12346"}, True),
        ({"street": "Musterweg 1"}, False),
        ({"street": "Musterweg"}, False),
        ({"street": "musterweg 1a"}, True),
        ({"street": "Musterweg 2"}, True),
        ({"street": "Mustergasse 1"}, False),  # the same name, another kind word
        ({"street": "Bahnhofstraße 1"}, True),
        ({"city": "Musterstadt"}, False),
        ({"city": "Muster"}, False),  # a short form
        ({"city": "Beispielhausen"}, True),
        ({"company": "Beispiel", "postcode": "99999"}, True),
    ],
)
def test_cited_contradicted(fields, contradicted):
    cited = Candidate.from_entries(entries_from_rows([minimise_row(raw_row())]))
    assert cited_contradicted(cited, **fields) is contradicted
