"""The proofreading engine.

CHECKER_MODE=sample  -> returns a fixed sample result (no AI), for testing the app.
CHECKER_MODE=ai      -> one AI call (Gemini, through its OpenAI-style API) that
                        1. reads the card (image or PDF) exactly as printed, and
                        2. lists the mistakes.
                        No PaddleOCR: the AI model reads the card itself.

The result always has the same shape (CheckResult), so nothing else in the app changes.
"""

from __future__ import annotations

import base64
import io
import json
import logging
import re
import time
from dataclasses import dataclass
from datetime import date
from functools import lru_cache

from app import config

log = logging.getLogger("uvicorn.error")  # shows up in the uvicorn terminal

# Languages an operator can choose for a card.
LANGUAGES = ["English", "Kannada", "Hindi", "Tamil", "Telugu"]
CATEGORIES = ("spelling", "grammar", "punctuation", "detail")

# Images are shrunk to this size (longest side) before sending: plenty for reading,
# and much faster to upload than a 5 MB phone photo.
MAX_SIDE_PX = 2000


@dataclass
class CheckResult:
    languages: list[str]
    ocr_confidence: float
    lines: list[str]
    issues: list[dict]


class CheckError(Exception):
    """A problem the operator should see, with a plain message and an HTTP status."""

    def __init__(self, message: str, status: int = 502):
        super().__init__(message)
        self.message = message
        self.status = status


def run_check(data: bytes, languages: list[str], content_type: str = "image/jpeg") -> CheckResult:
    """Reads the card and finds mistakes.

    `languages` are the ones the operator ticked, e.g. ["Kannada", "English"].
    `content_type` is "image/jpeg", "image/png" or "application/pdf".
    """
    if config.CHECKER_MODE == "sample":
        return sample_result(languages)

    pages = prepare_pages(data, content_type)
    answer = ask_ai(pages, languages)
    return build_result(answer, languages)


# ---------------------------------------------------------------------------
# 1. Turn the upload into page images
# ---------------------------------------------------------------------------

def prepare_pages(data: bytes, content_type: str) -> list[bytes]:
    """Returns one JPEG per page: the image itself, or each page of a PDF."""
    if content_type == "application/pdf":
        return _pdf_pages(data)
    return [_shrink_image(data)]


def _shrink_image(data: bytes) -> bytes:
    from PIL import Image, ImageOps

    try:
        img = Image.open(io.BytesIO(data))
        img = ImageOps.exif_transpose(img)  # phone photos: apply the rotation they were taken with
        img = img.convert("RGB")
    except Exception as e:
        raise CheckError("This image couldn't be opened. Save it again as JPG or PNG and re-upload.", 400) from e
    img.thumbnail((MAX_SIDE_PX, MAX_SIDE_PX))
    out = io.BytesIO()
    img.save(out, format="JPEG", quality=88)
    return out.getvalue()


def _pdf_pages(data: bytes) -> list[bytes]:
    import pymupdf

    try:
        doc = pymupdf.open(stream=data, filetype="pdf")
    except Exception as e:
        raise CheckError("This PDF couldn't be opened. Export it again and re-upload.", 400) from e
    if doc.needs_pass:
        raise CheckError("This PDF is password-protected. Upload a copy without a password.", 400)
    if doc.page_count == 0:
        raise CheckError("This PDF has no pages.", 400)

    pages = []
    for page in doc.pages(0, min(doc.page_count, config.AI_MAX_PDF_PAGES)):
        longest = max(page.rect.width, page.rect.height) or 1
        zoom = min(MAX_SIDE_PX / longest, 4.0)
        pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
        pages.append(pix.tobytes("jpeg", jpg_quality=88))
    doc.close()
    return pages


# ---------------------------------------------------------------------------
# 2. Ask the AI
# ---------------------------------------------------------------------------

INSTRUCTIONS = """You proofread the text of Indian wedding and event invitation cards for King of Cards, \
just before they are printed. Cards can be in English, Hindi, Kannada, Tamil and Telugu, often mixed.

STEP 1. COPY THE TEXT EXACTLY.
Copy every line of text on the card, top to bottom, one list item per printed line.
- Keep the original script. Copy spelling mistakes EXACTLY as printed. Never correct, normalise,
  translate or transliterate anything while copying. A mistake you silently fix here is a mistake
  that gets printed.
- Skip decorative symbols and pictures. If a word is hard to read, write your best reading.

STEP 2. FIND THE MISTAKES in the text you copied:
- spelling: misspelt words; wrong or missing matras, halant, nukta or conjuncts.
- grammar: wrong word forms, wrong agreement, missing or doubled words.
- punctuation: missing or extra commas and full stops, purna viram (।), unclosed brackets or quotes,
  wrong spacing around punctuation.
- detail: facts that don't fit: a weekday that doesn't match the date, impossible dates or times
  (e.g. 31 June, 13.75 am), the same name spelt two different ways on the card, phone numbers
  that aren't 10 digits.

RULES
- Never flag or change names of people, families, places or venues, unless the same name is spelt
  two different ways on the card (then flag it as "detail").
- Don't flag honorifics and traditional titles such as Shri, Smt., Chi., Sow., Kum., चि., आयु., सौ.
- Only real mistakes. No style rewrites, no translations, no changes of tone.
- Report something only if you are reasonably sure it is wrong. Leave regional or traditional
  spellings alone when unsure.
- "original" must be copied exactly from that line: the shortest piece (usually one word) that
  contains the mistake. "suggestion" is what should replace exactly that piece.
- "explanation": one short, plain-English sentence.

Answer with JSON only, in exactly this shape:
{"lines": ["first line", "second line"],
 "issues": [{"line": 0, "category": "spelling", "original": "...", "suggestion": "...", "explanation": "..."}],
 "readability": 0.95}
"line" is the index in "lines", starting at 0. "category" is one of spelling, grammar, punctuation, detail.
"readability" (0 to 1) is how clearly you could read the card: 1 = perfectly clear, below 0.8 = parts
were hard to read."""


@lru_cache
def _client():
    from openai import OpenAI

    # We handle retries ourselves (by trying the backup model), so max_retries=0.
    return OpenAI(
        api_key=config.QWEN_API_KEY,
        base_url=config.QWEN_BASE_URL,
        timeout=config.AI_TIMEOUT_SECONDS,
        max_retries=0,
    )


def ask_ai(pages: list[bytes], languages: list[str]) -> dict:
    """Sends the page images to the AI and returns its parsed JSON answer.

    Tries the main model, then each backup model. Raises CheckError with a message
    the operator can understand when none of them answer.
    """
    import openai

    content: list[dict] = [{
        "type": "text",
        "text": f"Languages on this card (chosen by the operator): {', '.join(languages)}. "
                f"The card has {len(pages)} page image(s), in order.",
    }]
    for jpg in pages:
        b64 = base64.b64encode(jpg).decode()
        content.append({"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}})
    messages = [{"role": "system", "content": INSTRUCTIONS}, {"role": "user", "content": content}]

    problem = "error"  # what went wrong last: "timeout", "busy", "key" or "error"
    for model in [config.QWEN_MODEL, *config.QWEN_FALLBACK_MODELS]:
        options: dict = {"response_format": {"type": "json_object"}}
        if config.AI_REASONING_EFFORT in ("low", "medium", "high"):
            options["reasoning_effort"] = config.AI_REASONING_EFFORT

        for attempt in (1, 2):  # attempt 2 only if the API refused one of the options above
            started = time.monotonic()
            try:
                response = _client().chat.completions.create(
                    model=model, messages=messages, temperature=0, **options
                )
            except openai.APITimeoutError:
                log.warning("AI %s: no answer within %ss", model, config.AI_TIMEOUT_SECONDS)
                problem = "timeout"
                break
            except openai.RateLimitError as e:
                log.warning("AI %s: busy or usage limit reached: %s", model, _short(e))
                problem = "busy"
                break
            except (openai.AuthenticationError, openai.PermissionDeniedError) as e:
                log.error("AI %s: key refused: %s", model, _short(e))
                problem = "key"
                break
            except openai.BadRequestError as e:
                if attempt == 1 and options:
                    log.warning("AI %s refused an option, retrying without it: %s", model, _short(e))
                    options = {}
                    continue
                log.error("AI %s: bad request: %s", model, _short(e))
                break
            except (openai.APIConnectionError, openai.APIStatusError) as e:
                log.warning("AI %s: %s", model, _short(e))
                break

            seconds = time.monotonic() - started
            usage = getattr(response, "usage", None)
            log.info(
                "AI %s answered in %.1fs (tokens in %s, out %s)",
                model, seconds,
                getattr(usage, "prompt_tokens", "?"), getattr(usage, "completion_tokens", "?"),
            )
            text = (response.choices[0].message.content or "") if response.choices else ""
            answer = _parse_json(text)
            if answer is not None:
                return answer
            log.warning("AI %s: answer wasn't valid JSON: %r", model, text[:300])
            break

    messages_for_operator = {
        "timeout": (f"The AI didn't answer within {config.AI_TIMEOUT_SECONDS} seconds. Try again in a minute.", 504),
        "busy": ("The AI is busy or today's usage limit is reached. Try again in a minute.", 429),
        "key": ("The AI service refused the app's key. Ask the admin to check the AI settings.", 502),
        "error": ("The check didn't finish. Try again.", 502),
    }
    raise CheckError(*messages_for_operator[problem])


def _short(e: Exception) -> str:
    return str(e).replace("\n", " ")[:300]


def _parse_json(text: str) -> dict | None:
    text = text.strip()
    # Some models wrap JSON in ```json ... ``` even when asked not to
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start == -1 or end <= start:
            return None
        try:
            data = json.loads(text[start : end + 1])
        except json.JSONDecodeError:
            return None
    return data if isinstance(data, dict) else None


# ---------------------------------------------------------------------------
# 3. Turn the AI's answer into a clean result
# ---------------------------------------------------------------------------

def build_result(answer: dict, languages: list[str]) -> CheckResult:
    lines = [str(x).strip() for x in (answer.get("lines") or []) if str(x).strip()][:300]
    if not lines:
        raise CheckError("No text could be read from this card. Upload a clearer photo or scan.", 422)

    issues = []
    for raw in answer.get("issues") or []:
        issue = _clean_issue(raw, lines)
        if issue:
            issues.append(issue)

    # The date rule is plain code, so it's never wrong about the calendar
    issues += weekday_issues(lines, issues)

    issues = _without_overlaps(issues)
    for n, issue in enumerate(issues, start=1):
        issue["id"] = f"i{n}"

    try:
        readability = float(answer.get("readability", 0.9))
    except (TypeError, ValueError):
        readability = 0.9
    return CheckResult(
        languages=list(languages),
        ocr_confidence=round(min(max(readability, 0.0), 1.0), 2),
        lines=lines,
        issues=issues,
    )


def _clean_issue(raw: object, lines: list[str]) -> dict | None:
    """Checks one issue from the AI and works out exactly where it sits in the line.

    The frontend underlines the exact characters, so an issue whose word can't be
    found in the text is dropped rather than shown in the wrong place.
    """
    if not isinstance(raw, dict):
        return None
    category = str(raw.get("category", "")).strip().lower()
    original = str(raw.get("original", "")).strip()
    suggestion = str(raw.get("suggestion", "")).strip()
    explanation = str(raw.get("explanation", "")).strip() or "Check this."
    if category not in CATEGORIES or not original or original == suggestion:
        return None

    try:
        line = int(raw.get("line", -1))
    except (TypeError, ValueError):
        line = -1
    # Look on the line the AI named first, then on every other line
    candidates = ([line] if 0 <= line < len(lines) else []) + [i for i in range(len(lines)) if i != line]
    for i in candidates:
        start = lines[i].find(original)
        if start != -1:
            return {
                "category": category, "line": i,
                "start": start, "end": start + len(original),
                "original": original, "suggestion": suggestion, "explanation": explanation[:500],
            }
    log.info("Dropped an issue whose word isn't in the text: %r", original)
    return None


def _without_overlaps(issues: list[dict]) -> list[dict]:
    """Keeps issues in reading order and drops any that overlap an earlier one."""
    kept: list[dict] = []
    for issue in sorted(issues, key=lambda x: (x["line"], x["start"], -x["end"])):
        if any(k["line"] == issue["line"] and issue["start"] < k["end"] and k["start"] < issue["end"] for k in kept):
            continue
        kept.append(issue)
    return kept


# ---------------------------------------------------------------------------
# The date rule: does the weekday match the date? (English and Hindi)
# ---------------------------------------------------------------------------

EN_DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
HI_DAYS = ["सोमवार", "मंगलवार", "बुधवार", "गुरुवार", "शुक्रवार", "शनिवार", "रविवार"]
HI_DAY_ALIASES = {"इतवार": 6, "बृहस्पतिवार": 3, "वीरवार": 3}

EN_MONTHS = {m.lower(): i for i, m in enumerate(
    ["January", "February", "March", "April", "May", "June", "July",
     "August", "September", "October", "November", "December"], start=1)}
EN_MONTHS.update({m[:3]: i for m, i in list(EN_MONTHS.items())})
EN_MONTHS["sept"] = 9
HI_MONTHS = {
    "जनवरी": 1, "फरवरी": 2, "फ़रवरी": 2, "मार्च": 3, "अप्रैल": 4, "अप्रेल": 4, "मई": 5, "जून": 6,
    "जुलाई": 7, "अगस्त": 8, "सितंबर": 9, "सितम्बर": 9, "अक्टूबर": 10, "अक्तूबर": 10,
    "नवंबर": 11, "नवम्बर": 11, "दिसंबर": 12, "दिसम्बर": 12,
}
DEVANAGARI_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")

_MONTH_WORDS = "|".join(sorted(list(EN_MONTHS) + list(HI_MONTHS), key=len, reverse=True))
# "18 April 2027", "14th Feb, 2027", "१८ अप्रैल २०२७"
_DAY_MONTH_YEAR = re.compile(rf"(\d{{1,2}})(?:st|nd|rd|th)?\s+({_MONTH_WORDS})\.?,?\s+(\d{{4}})", re.IGNORECASE)
# "February 14, 2027"
_MONTH_DAY_YEAR = re.compile(rf"({_MONTH_WORDS})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+(\d{{4}})", re.IGNORECASE)
_EN_DAY = re.compile(r"\b(" + "|".join(EN_DAYS) + r")\b", re.IGNORECASE)
_HI_DAY = re.compile("(" + "|".join(HI_DAYS + list(HI_DAY_ALIASES)) + ")")


def _month_number(word: str) -> int | None:
    return EN_MONTHS.get(word.lower().rstrip(".")) or HI_MONTHS.get(word)


def _find_date(text: str) -> date | None:
    digits = text.translate(DEVANAGARI_DIGITS)
    found = []
    for m in _DAY_MONTH_YEAR.finditer(digits):
        found.append((int(m.group(1)), _month_number(m.group(2)), int(m.group(3))))
    for m in _MONTH_DAY_YEAR.finditer(digits):
        found.append((int(m.group(2)), _month_number(m.group(1)), int(m.group(3))))
    if len(found) != 1:  # none, or several dates on one line: too unclear to judge
        return None
    day, month, year = found[0]
    try:
        return date(year, month, day) if month else None
    except ValueError:
        return None  # an impossible date (31 June); the AI flags those


def weekday_issues(lines: list[str], existing: list[dict]) -> list[dict]:
    """Adds a "detail" issue when a line's weekday doesn't match its date."""
    out = []
    for i, text in enumerate(lines):
        when = _find_date(text)
        if not when:
            continue
        actual = when.weekday()  # Monday = 0
        for m in list(_EN_DAY.finditer(text)) + list(_HI_DAY.finditer(text)):
            word = m.group(1)
            if word.lower() in (d.lower() for d in EN_DAYS):
                written = [d.lower() for d in EN_DAYS].index(word.lower())
                right_word = EN_DAYS[actual] if word[0].isupper() else EN_DAYS[actual].lower()
            else:
                written = HI_DAYS.index(word) if word in HI_DAYS else HI_DAY_ALIASES[word]
                right_word = HI_DAYS[actual]
            if written == actual:
                continue
            start, end = m.start(1), m.end(1)
            if any(x["line"] == i and start < x["end"] and x["start"] < end for x in existing):
                continue  # the AI already flagged this word
            out.append({
                "category": "detail", "line": i, "start": start, "end": end,
                "original": word, "suggestion": right_word,
                "explanation": f"{when:%d %B %Y} is a {EN_DAYS[actual]}, not a {EN_DAYS[written]}. "
                               "Confirm the date and the day with the family.",
            })
    return out


# ---------------------------------------------------------------------------
# Sample result (CHECKER_MODE=sample)
# ---------------------------------------------------------------------------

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


def _sample_issue(id_, category, line, word, suggestion, explanation) -> dict:
    start = SAMPLE_LINES[line].index(word)
    return {
        "id": id_, "category": category, "line": line,
        "start": start, "end": start + len(word),
        "original": word, "suggestion": suggestion, "explanation": explanation,
    }


def sample_result(languages: list[str]) -> CheckResult:
    return CheckResult(
        languages=list(languages),
        ocr_confidence=0.91,
        lines=list(SAMPLE_LINES),
        issues=[_sample_issue(*row) for row in SAMPLE_ISSUES],
    )
