"""Builds the evaluation cards: tests/eval/cards/<name>.png + <name>.json (the truth).

    python tests/eval/make_cards.py

Each card is written as correct text, then mistakes are planted by replacing a piece of one
line. The JSON keeps the exact printed lines and every planted mistake. Cards are rendered by
headless Chrome (real Kannada/Hindi shaping), not Pillow. Dates are checked with Python's
calendar, so a "correct" weekday really is correct.
"""

from __future__ import annotations

import datetime as dt
import json
import shutil
import subprocess
import sys
import tempfile
import unicodedata
from html import escape
from pathlib import Path

HERE = Path(__file__).parent
OUT = HERE / "cards"
CHROME = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
]

KN_DAYS = ["ಸೋಮವಾರ", "ಮಂಗಳವಾರ", "ಬುಧವಾರ", "ಗುರುವಾರ", "ಶುಕ್ರವಾರ", "ಶನಿವಾರ", "ಭಾನುವಾರ"]  # Monday first
HI_DAYS = ["सोमवार", "मंगलवार", "बुधवार", "गुरुवार", "शुक्रवार", "शनिवार", "रविवार"]
EN_DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def day(names: list[str], y: int, m: int, d: int) -> str:
    return names[dt.date(y, m, d).weekday()]


# A card: lines as (style, correct text); mistakes as (line index, correct piece, wrong piece,
# kind, extra strings that also count as "found" when an issue's text contains them).
# Styles: t = title (big, red), h = heading, n = name (big, bold), b = body, s = small print.
CARDS: list[dict] = [
    {
        "name": "kn_wedding_1", "languages": ["Kannada"],
        "lines": [
            ("t", "ಶ್ರೀ ಗಣೇಶಾಯ ನಮಃ"),
            ("h", "ಶುಭ ವಿವಾಹ ಆಮಂತ್ರಣ"),
            ("b", "ಶ್ರೀ ರಾಮಚಂದ್ರ ಭಟ್ ಮತ್ತು ಶ್ರೀಮತಿ ಲಕ್ಷ್ಮಿ ಭಟ್ ಅವರ ಸುಪುತ್ರ"),
            ("n", "ಚಿ. ಅರ್ಜುನ್"),
            ("b", "ಮತ್ತು"),
            ("n", "ಚಿ.ಸೌ. ಕಾವ್ಯ"),
            ("b", "ಇವರ ವಿವಾಹ ಮಹೋತ್ಸವಕ್ಕೆ ತಮ್ಮನ್ನು ಆದರದಿಂದ ಆಹ್ವಾನಿಸುತ್ತೇವೆ"),
            ("b", f"ದಿನಾಂಕ: 15-02-2027, {day(KN_DAYS, 2027, 2, 15)}"),
            ("b", "ಮುಹೂರ್ತ: ಬೆಳಿಗ್ಗೆ 10.30 ರಿಂದ 11.15 ರವರೆಗೆ"),
            ("b", "ಸ್ಥಳ: ಶ್ರೀ ಕೃಷ್ಣ ಕಲ್ಯಾಣ ಮಂಟಪ, ಉಡುಪಿ"),
            ("s", "ತಮ್ಮ ಆಗಮನವನ್ನು ಬಯಸುವ ಬಂಧು ಮಿತ್ರರು"),
        ],
        "mistakes": [
            (1, "ಆಮಂತ್ರಣ", "ಆಮಂತ್ರನ", "na_Na"),
            (6, "ಮಹೋತ್ಸವಕ್ಕೆ", "ಮಹೊತ್ಸವಕ್ಕೆ", "vowel_o"),
            (6, "ಆಹ್ವಾನಿಸುತ್ತೇವೆ", "ಆಹ್ವಾನಿಸುತೇವೆ", "ottakshara"),
            (7, day(KN_DAYS, 2027, 2, 15), "ಬುಧವಾರ", "weekday", ["15-02-2027"]),
        ],
    },
    {
        "name": "kn_wedding_2", "languages": ["Kannada"],
        "lines": [
            ("t", "ಶ್ರೀ ವೆಂಕಟೇಶ್ವರ ಪ್ರಸನ್ನ"),
            ("h", "ವಿವಾಹ ಮಹೋತ್ಸವದ ಆಮಂತ್ರಣ"),
            ("b", "ಶ್ರೀ ಗೋಪಾಲ ರಾವ್ ಮತ್ತು ಶ್ರೀಮತಿ ಸರೋಜಾ ಅವರ ಸುಪುತ್ರ"),
            ("n", "ಚಿ. ಪ್ರಶಾಂತ್"),
            ("b", "ಹಾಗೂ"),
            ("n", "ಚಿ.ಸೌ. ಮಾನಸ"),
            ("b", "ಇವರ ವಿವಾಹಕ್ಕೆ ತಾವು ಕುಟುಂಬ ಸಮೇತರಾಗಿ ಆದರದಿಂದ ಆಗಮಿಸಬೇಕೆಂದು ವಿನಂತಿ"),
            ("b", f"ದಿನಾಂಕ: 26-05-2027, {day(KN_DAYS, 2027, 5, 26)}"),
            ("b", "ಆರತಕ್ಷತೆ: ಸಂಜೆ 7.45 ಕ್ಕೆ"),
            ("b", "ಸ್ಥಳ: ಶ್ರೀ ಲಕ್ಷ್ಮಿ ಕಲ್ಯಾಣ ಮಂಟಪ, ಶಿವಮೊಗ್ಗ"),
            ("s", "ಶುಭ ಹಾರೈಕೆಗಳೊಂದಿಗೆ: ಪ್ರಶಾಂತ್ ಅವರ ಗೆಳೆಯರು"),
        ],
        "mistakes": [
            (2, "ಶ್ರೀಮತಿ", "ಶ್ರೀಮತೀ", "vowel_i"),
            (6, "ಆದರದಿಂದ", "ಆದರದದಿಂದ", "extra_syllable"),
            (8, "7.45", "7.75", "time"),
            (9, "ಕಲ್ಯಾಣ", "ಕಳ್ಯಾಣ", "la_La"),
            (10, "ಪ್ರಶಾಂತ್", "ಪ್ರಷಾಂತ್", "name_two_ways", ["ಪ್ರಶಾಂತ್"]),
        ],
    },
    {
        "name": "kn_gruhapravesha", "languages": ["Kannada"],
        "lines": [
            ("t", "ಶ್ರೀ ಮಂಜುನಾಥ ಪ್ರಸನ್ನ"),
            ("h", "ಗೃಹಪ್ರವೇಶ ಆಮಂತ್ರಣ"),
            ("b", "ನಮ್ಮ ನೂತನ ಗೃಹದ ಪ್ರವೇಶ ಸಮಾರಂಭಕ್ಕೆ ತಾವು ಆಗಮಿಸಬೇಕೆಂದು ವಿನಂತಿ"),
            ("b", f"ದಿನಾಂಕ: 18-04-2027, {day(KN_DAYS, 2027, 4, 18)}"),
            ("b", "ಗಣಪತಿ ಹೋಮ: ಬೆಳಿಗ್ಗೆ 6.30 ಕ್ಕೆ"),
            ("b", "ಭೋಜನ: ಮಧ್ಯಾಹ್ನ 12.30 ಕ್ಕೆ"),
            ("b", "ವಿಳಾಸ: ನಂ. 45, 3ನೇ ಅಡ್ಡರಸ್ತೆ, ಜಯನಗರ, ಬೆಂಗಳೂರು"),
            ("s", "ಇಂತಿ ತಮ್ಮ ವಿಶ್ವಾಸಿಗಳು: ಶ್ರೀನಿವಾಸ ಮತ್ತು ಕುಟುಂಬ"),
        ],
        "mistakes": [
            (0, "ಪ್ರಸನ್ನ", "ಪ್ರಸಣ್ಣ", "na_Na"),
            (1, "ಗೃಹಪ್ರವೇಶ", "ಗೃಹಪವೇಶ", "ottakshara"),
            (2, "ಸಮಾರಂಭಕ್ಕೆ", "ಸಮಾರಂಕ್ಕೆ", "missing_syllable"),
            (4, "ಹೋಮ", "ಹೊಮ", "vowel_o"),
            (5, "12.30", "12.70", "time"),
        ],
    },
    {
        "name": "kn_namakarana", "languages": ["Kannada"],
        "lines": [
            ("t", "ಶ್ರೀ ಗುರುಭ್ಯೋ ನಮಃ"),
            ("h", "ನಾಮಕರಣ ಮಹೋತ್ಸವ"),
            ("b", "ನಮ್ಮ ಮಗಳ ನಾಮಕರಣ ಸಮಾರಂಭವು"),
            ("b", f"ದಿನಾಂಕ 07-03-2027, {day(KN_DAYS, 2027, 3, 7)} ಬೆಳಿಗ್ಗೆ 11.00 ಕ್ಕೆ ನಡೆಯಲಿದೆ"),
            ("b", "ದಯವಿಟ್ಟು ತಾವೆಲ್ಲರೂ ಆಗಮಿಸಿ ಮಗುವನ್ನು ಆಶೀರ್ವದಿಸಬೇಕಾಗಿ ಕೋರುತ್ತೇವೆ"),
            ("b", "ಸ್ಥಳ: ನಮ್ಮ ಸ್ವಗೃಹ, ವಿಜಯನಗರ, ಬೆಂಗಳೂರು"),
            ("s", "ಇಂತಿ, ಸುರೇಶ್ ಮತ್ತು ಕುಟುಂಬ"),
        ],
        "mistakes": [
            (2, "ಮಗಳ", "ಮಗಲ", "la_La"),
            (3, day(KN_DAYS, 2027, 3, 7), "ಶನಿವಾರ", "weekday", ["07-03-2027"]),
            (4, "ಆಶೀರ್ವದಿಸಬೇಕಾಗಿ", "ಆಶಿರ್ವದಿಸಬೇಕಾಗಿ", "vowel_i"),
            (4, "ಕೋರುತ್ತೇವೆ", "ಕೊರುತ್ತೇವೆ", "vowel_o"),
            (5, "ಬೆಂಗಳೂರು", "ಬೆಂಗಲೂರು", "la_La"),
        ],
    },
    {
        "name": "kn_upanayana", "languages": ["Kannada"],
        "lines": [
            ("t", "ಶ್ರೀ ಗುರು ರಾಘವೇಂದ್ರ ಪ್ರಸನ್ನ"),
            ("h", "ಉಪನಯನ ಆಮಂತ್ರಣ"),
            ("b", "ನಮ್ಮ ಮಗ ಚಿ. ಆದಿತ್ಯನ ಉಪನಯನ ಸಂಸ್ಕಾರವು"),
            ("b", f"ದಿನಾಂಕ 21-04-2027, {day(KN_DAYS, 2027, 4, 21)} ನಡೆಯಲಿದೆ"),
            ("b", "ಮುಹೂರ್ತ: ಬೆಳಿಗ್ಗೆ 8.15 ರಿಂದ 9.00 ರವರೆಗೆ"),
            ("b", "ತಾವು ಆಗಮಿಸಿ ವಟುವನ್ನು ಹರಸಬೇಕಾಗಿ ವಿನಂತಿ"),
            ("b", "ಸ್ಥಳ: ಶ್ರೀ ರಾಘವೇಂದ್ರ ಸಭಾಭವನ, ಮೈಸೂರು"),
            ("s", "ಇಂತಿ: ಚಿ. ಆದಿತ್ಯನ ತಂದೆ ತಾಯಿ, ಸಂಪರ್ಕ: 98450 12345"),
        ],
        "mistakes": [
            (1, "ಉಪನಯನ", "ಉಪನಯಣ", "na_Na"),
            (2, "ಸಂಸ್ಕಾರವು", "ಸಂಸಕಾರವು", "ottakshara"),
            (4, "9.00", "7.00", "time", ["8.15"]),
            (5, "ಹರಸಬೇಕಾಗಿ", "ಹರಸಸಬೇಕಾಗಿ", "extra_syllable"),
            (7, "ಆದಿತ್ಯನ", "ಅದಿತ್ಯನ", "name_two_ways", ["ಆದಿತ್ಯನ"]),
        ],
    },
    {
        "name": "hi_wedding", "languages": ["Hindi"],
        "lines": [
            ("t", "॥ श्री गणेशाय नमः ॥"),
            ("h", "शुभ विवाह"),
            ("b", "श्रीमती एवं श्री रमेश शर्मा के सुपुत्र"),
            ("n", "चि. रोहित"),
            ("b", "संग"),
            ("n", "आयु. प्रिया"),
            ("b", "के शुभ विवाह के पावन अवसर पर आप सादर आमंत्रित हैं"),
            ("b", f"दिनांक: 18 फरवरी 2027, {day(HI_DAYS, 2027, 2, 18)}"),
            ("b", "समय: रात्रि 8:00 बजे"),
            ("b", "स्थान: होटल राजमहल, जयपुर"),
            ("s", "दर्शनाभिलाषी: शर्मा परिवार एवं रोहित के मित्रगण"),
        ],
        "mistakes": [
            (2, "सुपुत्र", "सुपूत्र", "vowel_u"),
            (6, "आमंत्रित", "आमंत्रीत", "vowel_i"),
            (7, day(HI_DAYS, 2027, 2, 18), "शनिवार", "weekday", ["18 फरवरी 2027"]),
            (10, "दर्शनाभिलाषी", "दशनाभिलाषी", "conjunct"),
            (10, "रोहित", "रोहीत", "name_two_ways", ["रोहित"]),
        ],
    },
    {
        "name": "hi_grihapravesh", "languages": ["Hindi"],
        "lines": [
            ("t", "॥ श्री गणेशाय नमः ॥"),
            ("h", "गृह प्रवेश निमंत्रण"),
            ("b", "हमारे नए घर के गृह प्रवेश के शुभ अवसर पर"),
            ("b", "आप सपरिवार सादर आमंत्रित हैं"),
            ("b", f"दिनांक: 10 मार्च 2027, {day(HI_DAYS, 2027, 3, 10)}"),
            ("b", "पूजा: प्रातः 9:30 बजे"),
            ("b", "भोजन: दोपहर 1:00 बजे"),
            ("b", "पता: 24, शांति नगर, इंदौर"),
            ("s", "निवेदक: अग्रवाल परिवार"),
        ],
        "mistakes": [
            (1, "प्रवेश", "प्रवेवेश", "extra_syllable"),
            (5, "प्रातः", "पातः", "conjunct"),
            (5, "9:30", "9:70", "time"),
            (7, "शांति", "शांती", "vowel_i"),
        ],
    },
    {
        "name": "en_reception", "languages": ["English"],
        "lines": [
            ("t", "With the blessings of the Almighty"),
            ("b", "Mr. & Mrs. Rajesh Menon"),
            ("b", "request the pleasure of your company"),
            ("b", "at the wedding reception of their son"),
            ("n", "Vikram"),
            ("b", "with"),
            ("n", "Ananya"),
            ("b", f"on {day(EN_DAYS, 2027, 3, 13)}, 13th March 2027"),
            ("b", "at 7.00 PM onwards"),
            ("b", "Venue: The Grand Ballroom, Hotel Palm Grove, Kochi"),
            ("s", "Kindly confirm your attendance: 98860 54321"),
            ("s", "Best compliments from Vikram's friends"),
        ],
        "mistakes": [
            (0, "Almighty", "Almighity", "extra_syllable"),
            (3, "reception", "receptoin", "spelling"),
            (7, day(EN_DAYS, 2027, 3, 13), "Friday", "weekday", ["13th March 2027"]),
            (8, "7.00 PM", "19.00 PM", "time"),
            (11, "Vikram's", "Vikrum's", "name_two_ways", ["Vikram"]),
        ],
    },
    {
        "name": "mix_kn_en_birthday", "languages": ["Kannada", "English"],
        "lines": [
            ("t", "ಶ್ರೀ ಗಣೇಶ ಪ್ರಸನ್ನ"),
            ("h", "ಹುಟ್ಟುಹಬ್ಬದ ಸಂಭ್ರಮ"),
            ("b", "ನಮ್ಮ ಮಗ ಚಿ. ಸಮರ್ಥನ ಮೊದಲ ಹುಟ್ಟುಹಬ್ಬಕ್ಕೆ ತಮಗೆ ಆತ್ಮೀಯ ಆಹ್ವಾನ"),
            ("n", "Samarth's 1st Birthday Celebration"),
            ("b", f"Date: {day(EN_DAYS, 2027, 4, 4)}, 4th April 2027"),
            ("b", "Time: 6.30 PM"),
            ("b", "Venue: Sri Sai Party Hall, Hubballi"),
            ("s", "RSVP: Mahesh & Deepa, 94480 11223"),
        ],
        "mistakes": [
            (2, "ಮೊದಲ", "ಮೋದಲ", "vowel_o"),
            (2, "ಆತ್ಮೀಯ", "ಆತ್ಮಿಯ", "vowel_i"),
            (2, "ಹುಟ್ಟುಹಬ್ಬಕ್ಕೆ", "ಹುಟುಹಬ್ಬಕ್ಕೆ", "ottakshara"),
            (3, "Celebration", "Celebraton", "spelling"),
        ],
    },
    {
        "name": "mix_hi_en_engagement", "languages": ["Hindi", "English"],
        "lines": [
            ("t", "॥ श्री गणेशाय नमः ॥"),
            ("h", "सगाई समारोह"),
            ("b", "आपको सादर सूचित किया जाता है कि हमारे पुत्र"),
            ("n", "चि. अमित"),
            ("b", "की सगाई आयु. नेहा के साथ"),
            ("b", f"दिनांक 25 अप्रैल 2027, {day(HI_DAYS, 2027, 4, 25)} को सम्पन्न होगी"),
            ("n", "Engagement Ceremony of Amit & Neha"),
            ("b", f"{day(EN_DAYS, 2027, 4, 25)}, 25th April 2027 at 11.00 AM"),
            ("b", "Venue: Shubh Banquet Hall, Lucknow"),
        ],
        "mistakes": [
            (2, "सूचित", "सूचीत", "vowel_i"),
            (2, "पुत्र", "पूत्र", "vowel_u"),
            (5, "सम्पन्न", "सम्पपन्न", "extra_syllable"),
            (5, day(HI_DAYS, 2027, 4, 25), "सोमवार", "weekday", ["25 अप्रैल 2027"]),
            (6, "Ceremony", "Ceremeny", "spelling"),
        ],
    },
    {
        "name": "clean_kn_seemantha", "languages": ["Kannada"],
        "lines": [
            ("t", "ಶ್ರೀ ಗಣೇಶಾಯ ನಮಃ"),
            ("h", "ಸೀಮಂತ ಕಾರ್ಯಕ್ರಮ"),
            ("b", "ನಮ್ಮ ಸೊಸೆ ಸೌ. ಪೂಜಾ ಅವರ ಸೀಮಂತ ಕಾರ್ಯಕ್ರಮಕ್ಕೆ"),
            ("b", "ತಮ್ಮನ್ನು ಆದರದಿಂದ ಆಹ್ವಾನಿಸುತ್ತೇವೆ"),
            ("b", f"ದಿನಾಂಕ: 14-03-2027, {day(KN_DAYS, 2027, 3, 14)}"),
            ("b", "ಸಮಯ: ಬೆಳಿಗ್ಗೆ 10.30 ಕ್ಕೆ"),
            ("b", "ಸ್ಥಳ: ಶ್ರೀ ಗುರು ಕಲ್ಯಾಣ ಮಂಟಪ, ಹಾಸನ"),
            ("s", "ತಮ್ಮ ಆಗಮನವನ್ನು ಬಯಸುವ ಶ್ರೀ ನಾಗರಾಜ್ ಮತ್ತು ಕುಟುಂಬ"),
        ],
        "mistakes": [],
    },
    {
        "name": "clean_hi_en_birthday", "languages": ["Hindi", "English"],
        "lines": [
            ("t", "॥ श्री गणेशाय नमः ॥"),
            ("h", "जन्मदिन समारोह"),
            ("b", "हमारी बेटी आयु. सिया के पहले जन्मदिन पर"),
            ("b", "आप सपरिवार सादर आमंत्रित हैं"),
            ("b", f"दिनांक: 6 जून 2027, {day(HI_DAYS, 2027, 6, 6)}"),
            ("b", "समय: शाम 7:00 बजे"),
            ("n", "Siya's 1st Birthday Party"),
            ("b", "Venue: Green Leaf Lawns, Pune"),
        ],
        "mistakes": [],
    },
]

STYLE = {
    "t": "font-size:30px;color:#8b1a1a;margin:6px 0",
    "h": "font-size:25px;margin:6px 0",
    "n": "font-size:32px;font-weight:bold;color:#7a1f1f;margin:6px 0",
    "b": "font-size:20px;margin:5px 0",
    "s": "font-size:14px;margin:4px 0",
}
LINE_PX = {"t": 48, "h": 42, "n": 50, "b": 36, "s": 26}


def nfc(s: str) -> str:
    return unicodedata.normalize("NFC", s)


def build(card: dict) -> tuple[list[str], list[dict]]:
    """Plants the mistakes. Returns the printed lines and the truth list."""
    lines = [nfc(text) for _, text in card["lines"]]
    truth = []
    for n, (idx, correct, wrong, kind, *also) in enumerate(card["mistakes"], start=1):
        correct, wrong = nfc(correct), nfc(wrong)
        assert lines[idx].count(correct) == 1, (card["name"], idx, correct)
        assert correct != wrong
        lines[idx] = lines[idx].replace(correct, wrong)
        truth.append({"id": f"m{n}", "kind": kind, "line": idx, "wrong": wrong, "correct": correct,
                      "also": [nfc(a) for a in (also[0] if also else [])]})
    return lines, truth


def render(card: dict, lines: list[str], png: Path) -> None:
    rows = "\n".join(f'<div style="{STYLE[st]}">{escape(text)}</div>'
                     for (st, _), text in zip(card["lines"], lines))
    height = 90 + sum(LINE_PX[st] for st, _ in card["lines"])
    html = f"""<!DOCTYPE html><html><head><meta charset="utf-8"><style>
html,body{{margin:0;background:#fffaf0}}
.c{{width:1000px;min-height:{height}px;box-sizing:border-box;margin:10px;border:3px double #b8860b;
   padding:24px 36px;font-family:"Nirmala UI",sans-serif;color:#3a2a1a;text-align:center}}
</style></head><body><div class="c">{rows}</div></body></html>"""
    chrome = next(c for c in CHROME if Path(c).exists())
    with tempfile.TemporaryDirectory() as tmp:
        page = Path(tmp) / "card.html"
        page.write_text(html, encoding="utf-8")
        subprocess.run([chrome, "--headless=new", "--disable-gpu", "--hide-scrollbars",
                        "--force-device-scale-factor=2", f"--window-size=1020,{height + 30}",
                        f"--screenshot={png}", page.as_uri()],
                       check=True, capture_output=True, timeout=60)


def main() -> None:
    if OUT.exists():
        shutil.rmtree(OUT)
    OUT.mkdir(parents=True)
    total = 0
    for card in CARDS:
        lines, truth = build(card)
        png = OUT / f"{card['name']}.png"
        render(card, lines, png)
        (OUT / f"{card['name']}.json").write_text(json.dumps(
            {"name": card["name"], "languages": card["languages"], "lines": lines, "mistakes": truth},
            ensure_ascii=False, indent=1), encoding="utf-8")
        total += len(truth)
        print(f"{card['name']:24} {len(lines):2} lines  {len(truth)} mistakes")
    print(f"{len(CARDS)} cards, {total} planted mistakes -> {OUT}")


if __name__ == "__main__":
    sys.exit(main())
