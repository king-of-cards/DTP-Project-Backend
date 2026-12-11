"""Dates in India time. The database stores every time in UTC, so a "day" in
India (midnight to midnight IST) has to be turned into a UTC range first."""

from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")


def today_ist() -> date:
    return datetime.now(IST).date()


def utc_range(start: date, end: date) -> tuple[datetime, datetime]:
    """From midnight on `start` to midnight after `end` (India time), as UTC times."""
    begin = datetime.combine(start, time.min, IST).astimezone(timezone.utc)
    finish = datetime.combine(end + timedelta(days=1), time.min, IST).astimezone(timezone.utc)
    return begin, finish
