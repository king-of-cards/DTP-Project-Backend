import calendar
import re
from datetime import date
from difflib import get_close_matches
 
# ---------- 1. Did the OCR actually read the languages the operator ticked? ----------
 
SCRIPT_RANGES = {
    "Hindi": (0x0900, 0x097F),
    "Tamil": (0x0B80, 0x0BFF),
    "Telugu": (0x0C00, 0x0C7F),
    "Kannada": (0x0C80, 0x0CFF),
}
 
 
def missing_scripts(lines: list[str], languages: list[str]) -> list[str]:
    """Languages that were ticked but have no characters at all in the text that was read."""
    text = "".join(lines)
    missing = []
    for lang in languages:
        span = SCRIPT_RANGES.get(lang)
        if span and not any(span[0] <= ord(c) <= span[1] for c in text):
            missing.append(lang)
    return missing
 
 
# ---------- 2. Date vs weekday ----------
 
WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
MONTHS = [
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
]
 
_WEEKDAY_FULL = {w.lower(): i for i, w in enumerate(WEEKDAYS)}
_WEEKDAY_ABBR = {"mon": 0, "tue": 1, "tues": 1, "wed": 2, "thu": 3, "thur": 3, "thurs": 3,
                 "fri": 4, "sat": 5, "sun": 6}
_WEEKDAY_WORDS = {**_WEEKDAY_FULL, **_WEEKDAY_ABBR}
_WEEKDAY_RE = re.compile(
    r"\b(" + "|".join(sorted(_WEEKDAY_WORDS, key=len, reverse=True)) + r")\b", re.IGNORECASE
)
 
_MONTH_NUMBER = {m.lower(): i + 1 for i, m in enumerate(MONTHS)}
_MONTH_NUMBER.update({"jan": 1, "feb": 2, "mar": 3, "apr": 4, "jun": 6, "jul": 7,
                      "aug": 8, "sep": 9, "sept": 9, "oct": 10, "nov": 11, "dec": 12})
 
# 14th February 2027 / 14 Feb, 2027 / 14th of February 2027
_DAY_MONTH_YEAR = re.compile(
    r"\b(\d{1,2})(?:st|nd|rd|th)?[\s,.-]*(?:of\s+)?([A-Za-z]{3,9})\.?,?\s*(\d{4})\b", re.IGNORECASE
)
# February 14th, 2027
_MONTH_DAY_YEAR = re.compile(
    r"\b([A-Za-z]{3,9})\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})\b", re.IGNORECASE
)
# 14/02/2027, 14-02-2027, 14.02.2027  (day first, as in India)
_NUMERIC = re.compile(r"\b(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})\b")
 
_MAX_GAP = 25  # a weekday this close to a date (in characters) belongs to it
 
 
def _month_number(word: str) -> int | None:
    word = word.lower().rstrip(".")
    if word in _MONTH_NUMBER:
        return _MONTH_NUMBER[word]
    if len(word) >= 5:  # catches misspellings like "Febuary" or "Novmber"
        close = get_close_matches(word, [m.lower() for m in MONTHS], n=1, cutoff=0.8)
        if close:
            return _MONTH_NUMBER[close[0]]
    return None
 
 
def _find_dates(line: str) -> list[dict]:
    found = []
    for m in _DAY_MONTH_YEAR.finditer(line):
        month = _month_number(m.group(2))
        if month:
            found.append({"day": int(m.group(1)), "month": month, "year": int(m.group(3)), "span": m.span()})
    for m in _MONTH_DAY_YEAR.finditer(line):
        month = _month_number(m.group(1))
        if month:
            found.append({"day": int(m.group(2)), "month": month, "year": int(m.group(3)), "span": m.span()})
    for m in _NUMERIC.finditer(line):
        day, month = int(m.group(1)), int(m.group(2))
        if 1 <= month <= 12:
            found.append({"day": day, "month": month, "year": int(m.group(3)), "span": m.span()})
    # Two patterns can match the same date; keep one.
    unique, seen = [], []
    for d in sorted(found, key=lambda d: d["span"]):
        if not any(d["span"][0] < s[1] and s[0] < d["span"][1] for s in seen):
            unique.append(d)
            seen.append(d["span"])
    return unique
 
 
def _weekday_style(token: str, weekday: int) -> str:
    """The right weekday, written the way the card wrote it (full or short, same capitals)."""
    name = WEEKDAYS[weekday]
    if token.lower() in _WEEKDAY_ABBR and token.lower() not in _WEEKDAY_FULL:
        name = name[:3]
    return name.upper() if token.isupper() and len(token) > 1 else name
 
 
def _issue(category, line, start, end, original, suggestion, explanation) -> dict:
    return {"category": category, "line": line, "start": start, "end": end,
            "original": original, "suggestion": suggestion, "explanation": explanation}
 
 
def check_dates(lines: list[str]) -> list[dict]:
    issues = []
    used = set()  # (line, start) of weekdays already matched to a date
 
    for i, line in enumerate(lines):
        weekdays = [(m.start(), m.end(), m.group(0)) for m in _WEEKDAY_RE.finditer(line)]
        for d in _find_dates(line):
            start, end = d["span"]
            text = line[start:end]
            if d["day"] > calendar.monthrange(d["year"], d["month"])[1] or d["day"] < 1:
                issues.append(_issue(
                    "detail", i, start, end, text, text,
                    f"{d['day']} {MONTHS[d['month'] - 1]} {d['year']} is not a real date. Confirm it with the family."))
                continue
            actual = date(d["year"], d["month"], d["day"]).weekday()
 
            # The weekday on the same line, or a weekday-only line just above or below.
            pick = None
            near = [w for w in weekdays if min(abs(w[0] - end), abs(w[1] - start)) <= _MAX_GAP
                    or (start <= w[0] < end)]
            if near:
                w = min(near, key=lambda w: min(abs(w[0] - end), abs(w[1] - start)))
                pick = (i, w)
            else:
                for j in (i - 1, i + 1):
                    if 0 <= j < len(lines):
                        only = lines[j].strip(" ,.-:()")
                        m = _WEEKDAY_RE.fullmatch(only)
                        if m:
                            s = lines[j].find(m.group(0))
                            pick = (j, (s, s + len(m.group(0)), m.group(0)))
                            break
            if not pick or (pick[0], pick[1][0]) in used:
                continue
            used.add((pick[0], pick[1][0]))
            j, (ws, we, token) = pick
            said = _WEEKDAY_WORDS[token.lower()]
            if said != actual:
                issues.append(_issue(
                    "detail", j, ws, we, token, _weekday_style(token, actual),
                    f"{d['day']} {MONTHS[d['month'] - 1]} {d['year']} falls on a {WEEKDAYS[actual]}, "
                    f"not a {WEEKDAYS[said]}. Confirm the date and the day with the family."))
    return issues
 
 
# ---------- 3. Repeated words ("the the") ----------
 
_REPEAT = re.compile(r"\b([A-Za-z]{2,})\s+\1\b", re.IGNORECASE)
_ALLOWED_REPEATS = {"had", "that"}
 
 
def check_repeats(lines: list[str]) -> list[dict]:
    issues = []
    for i, line in enumerate(lines):
        for m in _REPEAT.finditer(line):
            if m.group(1).lower() not in _ALLOWED_REPEATS:
                issues.append(_issue("grammar", i, m.start(), m.end(), m.group(0), m.group(1),
                                     "This word is repeated."))
    return issues
 
 
def code_checks(lines: list[str]) -> list[dict]:
    return check_dates(lines) + check_repeats(lines)
