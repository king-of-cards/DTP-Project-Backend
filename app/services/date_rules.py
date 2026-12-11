"""Checks that a weekday written on the card matches its date.

"Saturday, 14th February 2027" -> 14 Feb 2027 is a Sunday -> flag "Saturday".

This is plain calendar arithmetic, so it's done in code instead of asking the AI:
code is never wrong about which day a date falls on. A slightly misspelled month
("Febuary") is still understood, so the day is checked even when the month has a typo.
"""

import calendar
import difflib
import re
from datetime import date

WEEKDAYS = list(calendar.day_name)  # Monday ... Sunday
MONTHS = list(calendar.month_name)[1:]  # January ... December

# Full weekday names in any case; short forms (Mon, Tue...) only when capitalised,
# so words like "wed" in "to be wed" aren't mistaken for Wednesday.
WEEKDAY_RE = re.compile(
    r"\b(?:(?i:monday|tuesday|wednesday|thursday|friday|saturday|sunday)"
    r"|Mon|Tue|Tues|Wed|Thu|Thur|Thurs|Fri|Sat|Sun|MON|TUE|WED|THU|FRI|SAT|SUN)\b"
)
DAY = r"(\d{1,2})(?:st|nd|rd|th)?"
MONTH = r"([A-Za-z]{3,10})\.?"
YEAR = r"(\d{4})"
DATE_RES = [
    # 14th February 2027 / 14 Feb, 2027 / 14th of February 2027
    ("dmy", re.compile(rf"\b{DAY}\s*(?:of\s+)?{MONTH},?\s*{YEAR}\b", re.I)),
    # February 14th, 2027
    ("mdy", re.compile(rf"\b{MONTH}\s+{DAY},?\s*{YEAR}\b", re.I)),
    # 14-02-2027 / 14/02/2027 / 14.02.2027 (Indian order: day first)
    ("num", re.compile(r"\b(\d{1,2})[./-](\d{1,2})[./-](\d{4})\b")),
]


def _month(word: str) -> int | None:
    """'Feb', 'february', 'Sept', even 'Febuary' -> 2. None if it isn't a month."""
    w = word.lower().rstrip(".")
    for i, name in enumerate(MONTHS, start=1):
        if w == name.lower() or (len(w) >= 3 and name.lower().startswith(w)):
            return i
    close = difflib.get_close_matches(w, [m.lower() for m in MONTHS], n=1, cutoff=0.8)
    return MONTHS.index(close[0].title()) + 1 if close else None


# A day number joined to the date in front of it: "13th & 14th March", "13 and 14 March", "13-14 March"
RANGE_BEFORE = re.compile(r"\d{1,2}(?:st|nd|rd|th)?\s*(?:&|and|to|-|–|,)\s*$", re.I)


def _dates(line: str) -> list[date]:
    found = []
    for kind, pattern in DATE_RES:
        for m in pattern.finditer(line):
            if kind == "dmy" and RANGE_BEFORE.search(line[: m.start()]):
                found.append(None)  # a range of days: counts as more than one date, so it's skipped
                continue
            try:
                if kind == "dmy":
                    d, mon, y = int(m[1]), _month(m[2]), int(m[3])
                elif kind == "mdy":
                    mon, d, y = _month(m[1]), int(m[2]), int(m[3])
                else:
                    d, mon, y = int(m[1]), int(m[2]), int(m[3])
                if mon and 1900 <= y <= 2200:
                    found.append(date(y, mon, d))
            except ValueError:
                pass  # not a real date (e.g. 30 February): the AI step can point that out
    return found


def _weekday(word: str) -> int:
    w = word.lower()
    return next(i for i, name in enumerate(WEEKDAYS) if name.lower().startswith(w[:3]))


def _same_style(right: str, written: str) -> str:
    """Write the correct day the way the card wrote the wrong one (Sat -> Sun, SATURDAY -> SUNDAY)."""
    out = right[:3] if len(written) <= 5 else right
    if written.isupper():
        return out.upper()
    if written.islower():
        return out.lower()
    return out


def check(lines: list[str]) -> list[dict]:
    """Returns an issue for every weekday that doesn't match the date next to it."""
    issues = []
    for i, line in enumerate(lines):
        dates = _dates(line)
        if len(dates) != 1 or dates[0] is None:
            continue  # no date, several, or a range ("13th & 14th"): too unclear to pair up
        when = dates[0]
        # The weekday is usually on the same line, otherwise on the line just above or below.
        for j in (i, i - 1, i + 1):
            if not 0 <= j < len(lines) or (j != i and _dates(lines[j])):
                continue
            days = list(WEEKDAY_RE.finditer(lines[j]))
            if len(days) != 1:
                continue
            m = days[0]
            if _weekday(m[0]) != when.weekday():
                right = WEEKDAYS[when.weekday()]
                written = WEEKDAYS[_weekday(m[0])]
                issues.append({
                    "category": "detail",
                    "line": j,
                    "original": m[0],
                    "start": m.start(),
                    "suggestion": _same_style(right, m[0]),
                    "explanation": (
                        f"{when.day} {MONTHS[when.month - 1]} {when.year} falls on a {right}, not a {written}. "
                        "Confirm the date and the day with the family."
                    ),
                })
            break
    return issues
