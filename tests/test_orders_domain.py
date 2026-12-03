"""Order Draft decisions, German dates, thread tokens, Agent Reply texts and Outbound
Request payloads. All data is invented."""

import json
import re
import uuid
from datetime import UTC, date, datetime

import pytest

from alc.domain.directory import DirectoryEntry
from alc.domain.orders import (
    ACTIONS,
    DraftState,
    Hints,
    choose_service_point,
    draft_state_tone,
    fill_details,
    is_own_agent_reply,
    merge_hints,
    missing_details,
    new_thread_token,
    parse_thread_token,
    resolve_german_date,
)
from alc.domain.outbound import mynature_payload, zentek_connect_payload
from alc.domain.replies import (
    BANNER_PREFIX,
    SIGNATURE,
    clarification_reply,
    confirmation_request_reply,
    confirmed_reply,
    declined_reply,
    details_reply,
    handed_over_reply,
)

TUESDAY = datetime(2026, 12, 1, 9, 30, tzinfo=UTC)  # Tuesday, 10:30 in Berlin


def entry(sp="900001", **kw):
    values = dict(
        service_point=sp,
        customer_number="1000001",
        customer_name="Beispiel Bau GmbH",
        location_id="501",
        location_number="S-501",
        location_name="Lager Nord",
        location_street="Musterweg 1",
        location_postcode="12345",
        location_city="Musterstadt",
        container="Absetzmulde 7 m³",
        container_number="AM7",
        waste_type="Bauschutt",
        waste_type_number="BS",
        avv_code="170107",
        avv_description="Gemische aus Beton",
        performing_disposer_number="E-2",
        performing_disposer_name="Container Muster",
        last_order_number="EN26000009",
        last_order_action="tauschen",
        last_order_date=date(2026, 11, 20),
        last_planned_quantity=1,
    )
    values.update(kw)
    return DirectoryEntry(**values)


# --- Draft State -----------------------------------------------------------------


def test_draft_states_are_exactly_the_glossary_terms():
    assert [s.value for s in DraftState] == [
        "Resolving Customer",
        "Collecting Details",
        "Awaiting Confirmation",
        "Confirmed",
        "Declined",
        "Stalled",
        "Handed to Human",
    ]


@pytest.mark.parametrize(
    "state, tone",
    [
        ("Resolving Customer", "blue"),
        ("Collecting Details", "blue"),
        ("Awaiting Confirmation", "amber"),
        ("Confirmed", "green"),
        ("Declined", "neutral"),
        ("Stalled", "peach"),
        ("Handed to Human", "red"),
        (None, "neutral"),
    ],
)
def test_draft_state_tones_follow_the_ui_guidelines(state, tone):
    assert draft_state_tone(state) == tone


# --- thread tokens and loop prevention -------------------------------------------


def test_thread_token_round_trip_and_forgery():
    token = new_thread_token()
    assert parse_thread_token(f"Re: AW: [{token}] Bitte bestätigen") == token
    assert parse_thread_token(f"re: [{token.lower()}] x") == token
    assert parse_thread_token("Re: [ALC-ABC] kurz") is None
    assert parse_thread_token("Bestellung Container") is None
    assert parse_thread_token(None) is None


def test_own_agent_replies_are_recognised():
    assert is_own_agent_reply("x@beispiel.example", BANNER_PREFIX + " ...]\n\nGuten Tag", "")
    assert is_own_agent_reply("Service@Firma.example", "Hallo", "service@firma.example")
    assert not is_own_agent_reply("kunde@beispiel.example", "> " + BANNER_PREFIX, "s@f.example")
    assert not is_own_agent_reply(None, "Hallo", "")


# --- relative German dates (Europe/Berlin) ---------------------------------------


@pytest.mark.parametrize(
    "text, expected",
    [
        ("morgen", date(2026, 12, 2)),
        ("Bitte übermorgen", date(2026, 12, 3)),
        ("heute noch", date(2026, 12, 1)),
        ("nächsten Dienstag", date(2026, 12, 8)),
        ("am Freitag", date(2026, 12, 4)),
        ("kommenden Montag", date(2026, 12, 7)),
        ("am 15.12.", date(2026, 12, 15)),
        ("am 5.1.", date(2027, 1, 5)),
        ("10.12.2026", date(2026, 12, 10)),
        ("irgendwann", None),
        (None, None),
    ],
)
def test_relative_german_dates(text, expected):
    assert resolve_german_date(text, TUESDAY) == expected


def test_late_evening_utc_counts_as_the_next_berlin_day():
    late = datetime(2026, 12, 1, 23, 30, tzinfo=UTC)  # already Wednesday in Berlin
    assert resolve_german_date("morgen", late) == date(2026, 12, 3)


# --- details -----------------------------------------------------------------------


def test_hints_merge_new_values_over_old_and_union_order_numbers():
    old = Hints(company="Beispiel Bau", order_numbers=["EN26000001"], container="Mulde")
    new = Hints(street="Musterweg 1", order_numbers=["EN26000002"], container=None)
    merged = merge_hints(old, new)
    assert merged.company == "Beispiel Bau" and merged.street == "Musterweg 1"
    assert merged.container == "Mulde"
    assert merged.order_numbers == ["EN26000001", "EN26000002"]


def test_hints_from_an_old_checkpoint_with_notes_load_and_drop_them():
    """Checkpoints written before `notes` was dropped still carry it (review O1): they load,
    and the next merge writes hints without it, so the sentence leaves the checkpoint."""
    old_shape = {
        "company": "Beispiel Bau",
        "order_numbers": ["EN26000001"],
        "requested_date": "2026-12-04",
        "notes": "Zufahrt über Tor 2",
    }
    hints = Hints.from_dict(old_shape)
    assert hints.company == "Beispiel Bau" and hints.requested_date == "2026-12-04"
    assert not hasattr(hints, "notes")
    merged = merge_hints(hints, Hints(street="Musterweg 1"))
    assert "notes" not in merged.to_dict()
    assert "Tor 2" not in json.dumps(merged.to_dict())


def test_a_single_service_point_is_proposed_for_a_vague_mail():
    choice = choose_service_point([entry()], Hints())
    assert choice is not None and choice.service_point == "900001"


def test_the_clearly_most_recent_order_is_proposed_for_a_vague_mail():
    older = entry("900002", last_order_date=date(2026, 9, 1), waste_type="Holz")
    assert choose_service_point([older, entry()], Hints()).service_point == "900001"


def test_equally_recent_service_points_without_hints_are_not_guessed():
    other = entry("900002", waste_type="Holz")
    assert choose_service_point([other, entry()], Hints()) is None


def test_the_requested_waste_type_picks_its_service_point():
    holz = entry("900002", waste_type="Holz A2-A3", container="Abrollcontainer 30 m³")
    choice = choose_service_point([entry(), holz], Hints(waste_type="holz"))
    assert choice.service_point == "900002"


def test_a_cited_order_number_picks_its_service_point():
    other = entry("900002", last_order_number="EN26000123", last_order_date=date(2026, 1, 1))
    choice = choose_service_point([entry(), other], Hints(order_numbers=["EN26000123"]))
    assert choice.service_point == "900002"


def test_details_fall_back_to_the_most_recent_order():
    details = fill_details(entry(), Hints(requested_date="2026-12-08"))
    assert details["action"] == "tauschen"
    assert details["quantity"] == 1
    assert details["container"] == "Absetzmulde 7 m³"
    assert details["waste_type"] == "Bauschutt"
    assert details["requested_date"] == date(2026, 12, 8)


def test_a_requested_action_and_quantity_win_over_history():
    details = fill_details(entry(), Hints(action="holen", quantity=2))
    assert (details["action"], details["quantity"]) == ("holen", 2)


def test_a_previous_no_show_is_not_proposed_as_the_action():
    details = fill_details(entry(last_order_action="Fehlfahrt"), Hints())
    assert details["action"] is None


def test_missing_details_names_what_is_needed():
    assert missing_details(service_point=None, action=None, requested_date=None) == [
        "service_point",
        "action",
        "requested_date",
    ]
    assert missing_details("900001", "leeren", date(2026, 12, 8)) == []


def test_actions_are_the_order_history_vocabulary():
    assert set(ACTIONS) == {"stellen", "tauschen", "leeren", "holen", "Sack abholen"}


# --- Agent Reply texts --------------------------------------------------------------


def _check_reply(reply, token):
    assert reply.subject.startswith(f"[{token}] ")
    assert "\n" not in reply.subject
    assert reply.body.rstrip().endswith(SIGNATURE)
    body = reply.body.split("Mit freundlichen")[0]
    assert re.search(r"\b(Sie|Ihre|Ihnen|Ihren)\b", body)  # formal address
    assert not re.search(r"\b(du|dich|dir|dein|deine)\b", body, re.IGNORECASE)
    assert "Kundennummer" not in reply.body  # never ask for a customer number (ADR-0003)


def test_clarification_asks_for_a_previous_order_or_the_location_never_a_customer_number():
    reply = clarification_reply("ALC-7F3K9Q")
    _check_reply(reply, "ALC-7F3K9Q")
    assert "früheren Auftrags" in reply.body and "Adresse" in reply.body
    assert reply.kind == "clarification"


def test_details_reply_lists_only_what_is_missing_and_known_service_points():
    reply = details_reply("ALC-7F3K9Q", ["requested_date"], [entry()])
    _check_reply(reply, "ALC-7F3K9Q")
    assert "Datum" in reply.body
    assert "Behälter" not in reply.body.split("Datum")[0]
    with_sp = details_reply("ALC-7F3K9Q", ["service_point"], [entry()])
    assert "Absetzmulde 7 m³" in with_sp.body and "Bauschutt" in with_sp.body


def test_confirmation_request_summarises_in_german():
    reply = confirmation_request_reply(
        "ALC-7F3K9Q",
        location="Lager Nord, Musterweg 1, 12345 Musterstadt",
        container="Absetzmulde 7 m³",
        waste_type="Bauschutt",
        action="tauschen",
        quantity=1,
        requested_date=date(2026, 12, 8),
    )
    _check_reply(reply, "ALC-7F3K9Q")
    for part in (
        "Lager Nord",
        "Absetzmulde 7 m³",
        "Bauschutt",
        "Behälter tauschen",
        "1",
        "08.12.2026",
    ):
        assert part in reply.body
    assert "Dienstag" in reply.body
    assert "bestätigen" in reply.body


@pytest.mark.parametrize(
    "factory, kind",
    [
        (confirmed_reply, "confirmed"),
        (declined_reply, "declined"),
        (handed_over_reply, "handed_over"),
    ],
)
def test_short_replies(factory, kind):
    reply = factory("ALC-7F3K9Q")
    _check_reply(reply, "ALC-7F3K9Q")
    assert reply.kind == kind


# --- Outbound Request payloads --------------------------------------------------------


def test_mynature_payload_has_order_fields_and_no_mail_text():
    conversation_id = uuid.uuid4()
    payload = mynature_payload(
        conversation_id=conversation_id,
        thread_token="ALC-7F3K9Q",
        service_point=entry(),
        action="tauschen",
        quantity=1,
        requested_date=date(2026, 12, 8),
    )
    text = json.dumps(payload)
    assert payload["CustomerNumber"] == "1000001"
    assert payload["TaskDateFrom"] == "2026-12-08"
    assert payload["DisposerNumber"] == "E-2"
    assert payload["Reference"] == "ALC-7F3K9Q"
    assert payload["ConversationId"] == str(conversation_id)
    (position,) = payload["Positions"]
    assert position["LocationContainerId"] == "900001"
    assert position["EakNumber"] == "170107"
    assert position["ActionType"] == "tauschen"
    assert "Memo" not in text


def test_zentek_connect_payload_refers_to_the_same_order():
    payload = zentek_connect_payload(
        conversation_id=uuid.uuid4(),
        thread_token="ALC-7F3K9Q",
        service_point=entry(),
        action="leeren",
        quantity=2,
        requested_date=date(2026, 12, 8),
    )
    assert payload["customerNumber"] == "1000001"
    assert payload["serviceLocationNumber"] == "900001"
    assert payload["requestedDate"] == "2026-12-08"
    assert payload["externalReference"] == "ALC-7F3K9Q"


def test_order_numbers_match_regardless_of_case():
    # The order history writes "En" + 8 digits; Senders write "EN".
    hints = Hints(order_numbers=["en26000009", "EN26000010"])
    assert hints.cited_orders == ["EN26000009", "EN26000010"]
    entries = [entry("900001", last_order_number="En26000009"), entry("900002")]
    entries[1] = entry("900002", last_order_number="En26000077")
    assert choose_service_point(entries, hints).service_point == "900001"


def test_mynature_payload_falls_back_to_the_commissioned_disposer():
    import uuid as _uuid

    from alc.domain.outbound import mynature_payload

    e = entry(
        performing_disposer_number=None,
        performing_disposer_name=None,
        commissioned_disposer_number="E-9",
        commissioned_disposer_name="Muster Entsorgung",
    )
    p = mynature_payload(
        conversation_id=_uuid.uuid4(),
        thread_token="ALC-7F3K9Q",
        service_point=e,
        action="tauschen",
        quantity=1,
        requested_date=date(2026, 12, 4),
    )
    assert p["DisposerNumber"] == "E-9" and p["DisposerName"] == "Muster Entsorgung"


def test_reply_state_tones():
    from alc.domain.orders import ReplyState, reply_state_tone

    assert reply_state_tone(ReplyState.SENT) == "green"
    assert reply_state_tone(ReplyState.UNCONFIRMED) == "amber"
    assert reply_state_tone("refused") == "amber"
    assert reply_state_tone(ReplyState.FAILED) == "red"
    assert reply_state_tone(ReplyState.SENDING) == "blue"


# Tuesday 1 Dec 2026, 10:30 Berlin (TUESDAY above); Wednesday 30 Dec 2026 for the year
# boundary; 15 Dec 2026 for a numeric date that has already passed this year.
DEC_30 = datetime(2026, 12, 30, 8, 0, tzinfo=UTC)
DEC_15 = datetime(2026, 12, 15, 8, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    "text, received, expected",
    [
        # a weekday wins over "morgen" (a time of day after a weekday)
        ("nächsten Dienstag morgen", TUESDAY, date(2026, 12, 8)),
        ("Montag morgen früh", TUESDAY, date(2026, 12, 7)),
        ("am Donnerstag Morgen", TUESDAY, date(2026, 12, 3)),
        ("Freitag vormittag", TUESDAY, date(2026, 12, 4)),
        # a numeric date wins over "morgen" and over a weekday
        ("am 15.12. morgens", TUESDAY, date(2026, 12, 15)),
        ("Dienstag, den 15.12.", TUESDAY, date(2026, 12, 15)),
        # "morgen" alone (also with früh/vormittag) is tomorrow
        ("morgen früh", TUESDAY, date(2026, 12, 2)),
        ("morgen vormittag bitte", TUESDAY, date(2026, 12, 2)),
        ("heute morgen", TUESDAY, date(2026, 12, 1)),
        ("übermorgen", TUESDAY, date(2026, 12, 3)),
        # spans
        ("heute in einer Woche", TUESDAY, date(2026, 12, 8)),
        ("in einer Woche", TUESDAY, date(2026, 12, 8)),
        ("in zwei Wochen", TUESDAY, date(2026, 12, 15)),
        ("in 3 Tagen", TUESDAY, date(2026, 12, 4)),
        ("in drei Tagen", TUESDAY, date(2026, 12, 4)),
        ("morgen in einer Woche", TUESDAY, date(2026, 12, 9)),
        # calendar weeks: the Monday, or today within the current week
        ("KW 51", TUESDAY, date(2026, 12, 14)),
        ("in der Kalenderwoche 2", TUESDAY, date(2027, 1, 11)),
        ("KW49", TUESDAY, date(2026, 12, 1)),
        # year boundary (30 Dec 2026, a Wednesday)
        ("Montag", DEC_30, date(2027, 1, 4)),
        ("am 2.1.", DEC_30, date(2027, 1, 2)),
        ("KW 2", DEC_30, date(2027, 1, 11)),
        ("KW 1", DEC_30, date(2027, 1, 4)),
        ("morgen", DEC_30, date(2026, 12, 31)),
        ("übermorgen", DEC_30, date(2027, 1, 1)),
        # numeric without a year: this year from today on, otherwise next year
        ("1.12.", TUESDAY, date(2026, 12, 1)),
        ("1.12.", DEC_15, None),  # 1 Dec 2027 is too far ahead: the agent asks
        # past or too far ahead: None, so the agent asks
        ("am 30.11.2026", TUESDAY, None),
        ("2026-11-30", TUESDAY, None),
        ("10.12.2025", TUESDAY, None),
        ("am 1.7.2027", TUESDAY, None),
        ("am 1.6.2027", TUESDAY, date(2027, 6, 1)),
    ],
)
def test_relative_german_dates_precedence_spans_and_bounds(text, received, expected):
    assert resolve_german_date(text, received) == expected


@pytest.mark.parametrize(
    "value, expected",
    [
        (date(2026, 12, 1), date(2026, 12, 1)),
        (date(2026, 11, 30), None),
        (date(2027, 6, 2), date(2027, 6, 2)),  # 183 days ahead
        (date(2027, 6, 3), None),
        (None, None),
    ],
)
def test_plausible_requested_date_bounds(value, expected):
    from alc.domain.orders import plausible_requested_date

    assert plausible_requested_date(value, TUESDAY) == expected
