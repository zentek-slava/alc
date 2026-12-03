"""How the web pages write times, durations, amounts and counts. Pure."""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from zoneinfo import ZoneInfo

BERLIN = ZoneInfo("Europe/Berlin")


def _local_time(value: datetime | None) -> str:
    if value is None:
        return ""
    return value.astimezone(BERLIN).strftime("%d.%m.%Y %H:%M")


def _local_time_seconds(value: datetime | None) -> str:
    if value is None:
        return ""
    return value.astimezone(BERLIN).strftime("%d.%m.%Y %H:%M:%S")


def _days(value: float) -> str:
    """'1 day', '3 days', '2.5 days' (whole days without a decimal)."""
    value = round(float(value), 1)
    text = str(int(value)) if value.is_integer() else f"{value:.1f}"
    return f"{text} day" if value == 1 else f"{text} days"


def _duration(value: timedelta | None) -> str:
    """'0.4 s', '12 s', '3 min', '2 h 13 min', '3 days 4 h'."""
    if value is None:
        return ""
    seconds = max(value.total_seconds(), 0)
    if seconds < 10:
        return f"{seconds:.1f} s"
    if seconds < 60:
        return f"{seconds:.0f} s"
    minutes = int(seconds // 60)
    if minutes < 60:
        return f"{minutes} min"
    hours, minutes = divmod(minutes, 60)
    if hours < 24:
        return f"{hours} h {minutes} min" if minutes else f"{hours} h"
    days, hours = divmod(hours, 24)
    day_word = "day" if days == 1 else "days"
    return f"{days} {day_word} {hours} h" if hours else f"{days} {day_word}"


def _relative_time(value: datetime | None, now: datetime | None = None) -> str:
    """'4 min ago', 'Yesterday', … for the Inbox; the exact time is always shown with it."""
    if value is None:
        return ""
    now = now or datetime.now(BERLIN)
    seconds = (now - value).total_seconds()
    if seconds < 60:
        return "Just now"
    if seconds < 3600:
        return f"{int(seconds // 60)} min ago"
    if seconds < 86400:
        return f"{int(seconds // 3600)} h ago"
    days = (now.astimezone(BERLIN).date() - value.astimezone(BERLIN).date()).days
    if days <= 1:
        return "Yesterday"
    if days < 7:
        return f"{days} days ago"
    return value.astimezone(BERLIN).strftime("%d.%m.%Y")


def _percent(value: float | None) -> str:
    if value is None:
        return ""
    return f"{round(value * 100)} %"


def _usd(value) -> str:
    """Estimated US dollars: cents from $1 and for whole cents (a limit), else four
    decimals (a small spend)."""
    if value is None:
        return "unknown"
    amount = Decimal(str(value))
    if amount == 0:
        return "$0.00"
    cents = Decimal("0.01")
    places = cents if abs(amount) >= 1 or amount == amount.quantize(cents) else Decimal("0.0001")
    return f"${amount.quantize(places, rounding=ROUND_HALF_UP):,}"


def _thousands(value) -> str:
    return f"{int(value or 0):,}"
