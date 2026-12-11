"""A pretend card, for testing the screens without the AI (CHECKER_MODE=sample in .env).

Whatever image is uploaded, this returns the same Ananya & Rohit card with 6
planted mistakes. Never use it for real cards.
"""


SAMPLE_LINES = [
    "ಶ್ರೀ ಗಣೇಶಾಯ ನಮಃ",
    "Mr. & Mrs. Ramesh Kumar",
    "request the pleasure of you company",
    "at the marriage of their daughter",
    "Ananya",
    "with",
    "Rohit",
    "(S/o Mr. & Mrs. Suresh Rao)",
    "on Saturday, 14th Febuary 2027",
    "Muhurtham: 10.30 am to 11.15 am",
    "Venue: Sri Krishna Convention Hall, Jayanagar Bengaluru",
    "Reception at 7.00 pm on the same day",
    "Your presence is our greatest blessings",
    "With best compliments from: Family and Freinds",
]

# (id, category, line, word, suggestion, explanation)
SAMPLE_ISSUES = [
    ("i1", "grammar", 2, "you", "your", "“Company” needs the possessive “your”."),
    ("i2", "detail", 8, "Saturday", "Sunday",
     "14 February 2027 falls on a Sunday, not a Saturday. Confirm the date and the day with the family."),
    ("i3", "spelling", 8, "Febuary", "February", "Misspelled month name."),
    ("i4", "punctuation", 10, "Jayanagar", "Jayanagar,", "Add a comma between the area and the city."),
    ("i5", "grammar", 12, "blessings", "blessing",
     "“Our greatest” refers to one thing, so use the singular “blessing”."),
    ("i6", "spelling", 13, "Freinds", "Friends", "Misspelled word: “i” before “e” here."),
]


def _issue(id_, category, line, word, suggestion, explanation) -> dict:
    start = SAMPLE_LINES[line].index(word)
    return {
        "id": id_, "category": category, "line": line,
        "start": start, "end": start + len(word),
        "original": word, "suggestion": suggestion, "explanation": explanation,
    }


def result(languages: list[str]) -> dict:
    return {
        "languages": list(languages),
        "ocr_confidence": 0.91,
        "lines": list(SAMPLE_LINES),
        "issues": [_issue(*row) for row in SAMPLE_ISSUES],
    }
