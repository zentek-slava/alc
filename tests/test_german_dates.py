"""The deterministic resolver for German requested dates (Europe/Berlin), and the
fallback to the model's own date when the resolver declines. All texts are synthetic."""

from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

import httpx2
import pytest

from alc.domain.orders import resolve_german_date
from tests.test_agent_model import EXTRACTION, RECEIVED, model
from tests.test_llm_adapter import completion

BERLIN = ZoneInfo("Europe/Berlin")


def berlin(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=BERLIN)


MON_07 = berlin("2026-12-07T10:00")  # Monday, ISO week 50
WED_02 = berlin("2026-12-02T10:00")  # Wednesday, ISO week 49
DEC_30 = berlin("2026-12-30T10:00")  # Wednesday, ISO week 53 of 2026
JAN_02 = berlin("2027-01-02T10:00")  # Saturday, still ISO week 53 of 2026
DEC_01_2027 = berlin("2027-12-01T10:00")  # ISO 2027 and 2028 have no week 53


@pytest.mark.parametrize(
    "text, received, expected",
    [
        # --- the reviewer's cases ---
        ("nächste Woche Dienstag", MON_07, date(2026, 12, 15)),
        ("übernächste Woche Montag", WED_02, date(2026, 12, 14)),
        ("heute, Montag", MON_07, date(2026, 12, 7)),
        ("Freitag in einer Woche", WED_02, date(2026, 12, 11)),
        ("Montag in drei Wochen", WED_02, date(2026, 12, 21)),
        ("in KW 2 am Dienstag", WED_02, date(2027, 1, 12)),
        ("nicht am Montag, sondern am Dienstag", WED_02, date(2026, 12, 8)),
        ("morgen um 7.12.", MON_07, date(2026, 12, 8)),
        ("Guten Morgen", MON_07, None),
        # --- week phrases ---
        ("Dienstag nächster Woche", MON_07, date(2026, 12, 15)),
        ("nächste Woche Montag", MON_07, date(2026, 12, 14)),
        ("kommende Woche Freitag", WED_02, date(2026, 12, 11)),
        ("übernächste Woche Freitag", MON_07, date(2026, 12, 25)),
        ("diese Woche Freitag", WED_02, date(2026, 12, 4)),
        ("nächste Woche", WED_02, None),  # a week, not a day
        ("Anfang nächster Woche", WED_02, None),
        ("Ende der Woche", WED_02, None),
        ("in drei Wochen am Montag", WED_02, date(2026, 12, 21)),
        ("in einer Woche am Freitag", MON_07, date(2026, 12, 18)),
        ("Freitag in 8 Tagen", WED_02, None),  # 8 days on is a Thursday: contradiction
        ("Donnerstag in 8 Tagen", WED_02, date(2026, 12, 10)),
        # --- calendar weeks ---
        ("Dienstag KW 2", WED_02, date(2027, 1, 12)),
        ("KW 2", WED_02, date(2027, 1, 11)),
        ("kw 02", WED_02, date(2027, 1, 11)),
        ("Kalenderwoche 2", WED_02, date(2027, 1, 11)),
        ("KW 49", WED_02, date(2026, 12, 2)),  # the current week: today
        ("KW 49 am Montag", WED_02, None),  # already past
        ("KW 50", WED_02, date(2026, 12, 7)),
        ("KW 48", WED_02, None),  # over this year, next year too far ahead
        ("KW 53", WED_02, date(2026, 12, 28)),
        ("KW 1", DEC_30, date(2027, 1, 4)),
        ("KW 53", DEC_30, date(2026, 12, 30)),
        ("KW 53", JAN_02, date(2027, 1, 2)),
        ("KW 1", JAN_02, date(2027, 1, 4)),
        ("KW 1 am Freitag", JAN_02, date(2027, 1, 8)),
        ("KW 52", JAN_02, None),
        ("KW 53", DEC_01_2027, None),  # no such week
        ("KW 50/51", MON_07, None),  # a range
        ("KW50-51", MON_07, None),
        # --- weekdays, heute, morgen, übermorgen ---
        ("Mittwoch", WED_02, date(2026, 12, 9)),
        ("nächsten Mittwoch", WED_02, date(2026, 12, 9)),
        ("diesen Freitag", WED_02, date(2026, 12, 4)),
        ("Montag", MON_07, date(2026, 12, 14)),
        ("kommenden Montag", MON_07, date(2026, 12, 14)),
        ("Montag morgen", WED_02, date(2026, 12, 7)),
        ("Montagmorgen", WED_02, date(2026, 12, 7)),
        ("Dienstagvormittag", WED_02, date(2026, 12, 8)),
        ("Donnerstag morgen", WED_02, date(2026, 12, 3)),
        ("morgen, Donnerstag", WED_02, date(2026, 12, 3)),
        ("morgen Freitag", WED_02, None),  # tomorrow is Thursday: contradiction
        ("heute Freitag", WED_02, None),
        ("heute morgen", WED_02, date(2026, 12, 2)),
        ("heute Abend", WED_02, date(2026, 12, 2)),
        ("am Morgen", WED_02, None),
        ("Morgen früh", WED_02, date(2026, 12, 3)),
        ("morgen Abend", WED_02, date(2026, 12, 3)),
        ("guten morgen, bitte am Freitag", MON_07, date(2026, 12, 11)),
        ("guten morgen, wir brauchen es heute", MON_07, date(2026, 12, 7)),
        ("montags", MON_07, None),  # recurring
        ("jeden Montag", MON_07, None),
        ("übernächsten Dienstag", MON_07, None),  # not parsed: defer
        # --- times are not dates ---
        ("um 8.30 Uhr morgen", WED_02, date(2026, 12, 3)),
        ("morgen um 7.30", WED_02, date(2026, 12, 3)),
        ("morgen um 8.30.", MON_07, date(2026, 12, 8)),
        ("morgen 8.00 Uhr", WED_02, date(2026, 12, 3)),
        ("Freitag um 7.30.", MON_07, date(2026, 12, 11)),
        ("Freitag, 7.30 Uhr", MON_07, date(2026, 12, 11)),
        ("ab 7.30 Uhr am Freitag", WED_02, date(2026, 12, 4)),
        ("24.12.2026 12:00", MON_07, date(2026, 12, 24)),
        ("übermorgen 10.15.", MON_07, date(2026, 12, 9)),  # 10.15. is no date
        ("am 31.02., also Freitag", WED_02, date(2026, 12, 4)),
        # --- explicit dates ---
        ("Dienstag, den 8.12.", WED_02, date(2026, 12, 8)),
        ("Dienstag, 9.12.", WED_02, None),  # 9.12. is a Wednesday: contradiction
        ("31.12.", WED_02, date(2026, 12, 31)),
        ("1.1.", WED_02, date(2027, 1, 1)),
        ("01.01.27", WED_02, date(2027, 1, 1)),
        ("15.12.26", WED_02, date(2026, 12, 15)),
        ("2026-12-15", WED_02, date(2026, 12, 15)),
        ("29.02.", WED_02, None),
        ("02.12.", WED_02, date(2026, 12, 2)),
        ("am 2.1.", DEC_30, date(2027, 1, 2)),
        ("31.12.", JAN_02, None),  # next 31 Dec is too far ahead
        ("15.12. und 16.12.", WED_02, None),  # two dates
        # --- plausibility window ---
        ("30.11.", WED_02, None),
        ("15.12.2025", WED_02, None),
        ("2027-06-30", WED_02, None),  # > 183 days
        ("in 200 Tagen", WED_02, None),
        ("in 183 Tagen", WED_02, date(2027, 6, 3)),
        ("in 184 Tagen", WED_02, None),
        # --- spans ---
        ("in einer Woche", WED_02, date(2026, 12, 9)),
        ("In Einer Woche", WED_02, date(2026, 12, 9)),
        ("in 2 wochen", WED_02, date(2026, 12, 16)),
        ("heute in zwei Wochen", WED_02, date(2026, 12, 16)),
        ("morgen in einer Woche", WED_02, date(2026, 12, 10)),
        ("in 14 Tagen", WED_02, date(2026, 12, 16)),
        ("IN ZWEI TAGEN", WED_02, date(2026, 12, 4)),
        ("in einer Woche", DEC_30, date(2027, 1, 6)),
        ("Montag", DEC_30, date(2027, 1, 4)),
        # --- negation, alternatives, ranges, deadlines: defer to the model ---
        ("nicht morgen, sondern Freitag", MON_07, date(2026, 12, 11)),
        ("bitte nicht Montag sondern Dienstag", WED_02, date(2026, 12, 8)),
        ("Bitte nicht heute, erst morgen", MON_07, None),
        ("nicht vor dem 10.12.", WED_02, None),
        ("nicht am Montag", WED_02, None),
        ("Dienstag statt Montag", WED_02, None),
        ("morgen oder übermorgen", WED_02, None),
        ("Montag oder Dienstag", WED_02, None),
        ("3.12.2026 oder 4.12.2026", WED_02, None),
        ("zwischen 10.12. und 12.12.", WED_02, None),
        ("bis spätestens 10.12.", WED_02, None),
        ("bis 10.12.", WED_02, None),
        ("frühestens übermorgen", WED_02, None),
        ("ab Montag", WED_02, None),
        ("10.-12.12.", WED_02, None),
        ("Montag - Mittwoch", WED_02, None),
        ("10.12.\u201312.12.", WED_02, None),  # en dash
        ("in zwei bis drei Tagen", WED_02, None),
        # --- no date at all ---
        ("asap", WED_02, None),
        ("Mitte Januar", WED_02, None),
        ("15.12", WED_02, None),
        ("1.2.3", WED_02, None),
        ("", WED_02, None),
        (None, WED_02, None),
    ],
)
def test_resolve_german_date(text, received, expected):
    assert resolve_german_date(text, received) == expected


@pytest.mark.parametrize(
    "text, received, expected",
    [
        # 00:30 in Berlin is already the next day though UTC is still the day before
        ("morgen", datetime(2026, 12, 1, 23, 30, tzinfo=UTC), date(2026, 12, 3)),
        ("heute", datetime(2026, 12, 1, 23, 30, tzinfo=UTC), date(2026, 12, 2)),
        ("morgen", berlin("2026-12-02T00:30"), date(2026, 12, 3)),
        # summer time: UTC 22:30 is 00:30 the next day in Berlin
        ("heute", datetime(2026, 6, 30, 22, 30, tzinfo=UTC), date(2026, 7, 1)),
        # the night clocks change
        ("morgen", berlin("2027-03-28T01:30"), date(2027, 3, 29)),
        ("morgen", datetime(2026, 10, 24, 22, 30, tzinfo=UTC), date(2026, 10, 26)),
        ("übermorgen", datetime(2026, 10, 25, 0, 30, tzinfo=UTC), date(2026, 10, 27)),
    ],
)
def test_the_received_day_is_the_berlin_day(text, received, expected):
    assert resolve_german_date(text, received) == expected


@pytest.mark.parametrize(
    "text, iso, expected",
    [
        ("morgen oder übermorgen", "2026-12-03", "2026-12-03"),
        ("bis spätestens 10.12.", "2026-12-10", "2026-12-10"),
        ("nicht vor dem 10.12.", "2026-11-20", None),  # still bounded by the window
        ("Guten Morgen", None, None),
        ("morgen", "2026-12-20", "2026-12-02"),  # the resolver wins when it is sure
    ],
)
async def test_the_models_date_is_used_when_the_resolver_defers(text, iso, expected):
    out = {**EXTRACTION, "requested_date_text": text, "requested_date": iso}
    m, _ = model(lambda r: httpx2.Response(200, json=completion(out)))
    hints = await m.extract("Mulde tauschen", "Bitte tauschen.", RECEIVED)
    assert hints.requested_date == expected
