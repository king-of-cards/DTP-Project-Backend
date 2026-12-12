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
import difflib
import io
import json
import logging
import re
import time
import unicodedata
from dataclasses import dataclass, field
from datetime import date
from functools import lru_cache

from app import config
from app.services.timing import step

log = logging.getLogger("uvicorn.error")  # shows up in the uvicorn terminal

# Languages an operator can choose for a card.
LANGUAGES = ["English", "Kannada", "Hindi", "Tamil", "Telugu"]
CATEGORIES = ("spelling", "grammar", "punctuation", "detail")

# Images are shrunk to config.IMAGE_MAX_SIDE (longest side) before sending. Gemini bills
# (and reads) every image at the same token budget whatever its size, so sending more
# pixels only makes the upload slower. JPEGs are saved at this quality:
JPEG_QUALITY = 95
# A PNG bigger than this after shrinking is sent as JPEG instead, so the request stays
# well under Gemini's ~20 MB limit for images sent inside the request.
PNG_MAX_BYTES = 8 * 1024 * 1024


@dataclass
class AIUsage:
    """How the AI did on one check: saved on the check (or the failure) for the dashboard."""

    model_used: str | None = None  # the model that answered (or, on failure, the last one tried)
    used_fallback: bool = False  # True = the main model failed and a backup answered
    input_tokens: int = 0  # summed over every call, retries included
    output_tokens: int = 0  # includes thinking tokens, which Gemini bills as output
    duration_ms: int | None = None  # the whole check


@dataclass
class CheckResult:
    languages: list[str]
    ocr_confidence: float
    lines: list[str]
    issues: list[dict]
    ai: AIUsage = field(default_factory=AIUsage)


class CheckError(Exception):
    """A problem the operator should see, with a plain message and an HTTP status.

    `reason` is a short code for counting failures (credits, key, busy, bad_file, ...);
    `ai` is what the AI used before it failed.
    """

    def __init__(self, message: str, status: int = 502, reason: str = "error", ai: AIUsage | None = None):
        super().__init__(message)
        self.message = message
        self.status = status
        self.reason = reason
        self.ai = ai or AIUsage()


def run_check(data: bytes, languages: list[str], content_type: str = "image/jpeg") -> CheckResult:
    """Reads the card and finds mistakes.

    `languages` are the ones the operator ticked, e.g. ["Kannada", "English"].
    `content_type` is "image/jpeg", "image/png" or "application/pdf".
    """
    started = time.monotonic()
    if config.CHECKER_MODE == "sample":
        result = sample_result(languages)
        result.ai = AIUsage(model_used="sample", duration_ms=round((time.monotonic() - started) * 1000))
        return result

    usage = AIUsage()
    try:
        with step("prepare"):  # resize / encode (PDF: render the pages)
            pages = prepare_pages(data, content_type)
        with step("ai"):
            answer = ask_ai(pages, languages, usage)
        with step("parse"):  # line cleanup, issue placement, date rule
            result = build_result(answer, languages, page_count=len(pages))
    except CheckError as e:
        usage.duration_ms = round((time.monotonic() - started) * 1000)
        e.ai = usage
        raise
    usage.duration_ms = round((time.monotonic() - started) * 1000)
    result.ai = usage
    return result


# ---------------------------------------------------------------------------
# 1. Turn the upload into page images
# ---------------------------------------------------------------------------

def prepare_pages(data: bytes, content_type: str) -> list[tuple[bytes, str]]:
    """Returns (image bytes, mime type) per page: the image itself, or each page of a PDF."""
    if content_type == "application/pdf":
        return [(page, "image/jpeg") for page in _pdf_pages(data)]
    return [_shrink_image(data, content_type)]


def image_size(data: bytes, content_type: str) -> tuple[int | None, int | None]:
    """(width, height) in pixels of the card as the browser shows it, or (None, None).

    Images: the file's size, turned for phone photos the way browsers turn them (EXIF).
    PDFs: the first page as rendered for the AI. Only reads headers, so it's quick.
    """
    try:
        if content_type == "application/pdf":
            import pymupdf

            with pymupdf.open(stream=data, filetype="pdf") as doc:
                rect = doc[0].rect
            zoom = min(config.IMAGE_MAX_SIDE / (max(rect.width, rect.height) or 1), 8.0)
            return round(rect.width * zoom), round(rect.height * zoom)

        from PIL import Image

        with Image.open(io.BytesIO(data)) as img:
            width, height = img.size
            # For a PNG, getexif() decodes the whole image unless its EXIF came before the
            # pixels (then it's already in img.info). Only phone photos (JPEG) are ever turned.
            has_exif = img.format != "PNG" or "exif" in img.info
            if has_exif and img.getexif().get(0x0112) in (5, 6, 7, 8):  # EXIF says "rotated 90 degrees"
                width, height = height, width
        return width, height
    except Exception as e:  # never fail a check over this
        log.warning("Couldn't read the card's pixel size: %s", e)
        return None, None


def _shrink_image(data: bytes, content_type: str) -> tuple[bytes, str]:
    """Rotates and shrinks the image. A PNG stays a PNG (sharp text, no JPEG blur)."""
    from PIL import Image, ImageOps

    try:
        img = Image.open(io.BytesIO(data))
        if img.format == "JPEG":
            # Decode a big JPEG at a fraction of its size straight away (much faster);
            # it stays at least IMAGE_MAX_SIDE, so thumbnail() below still sets the final size.
            img.draft("RGB", (config.IMAGE_MAX_SIDE, config.IMAGE_MAX_SIDE))
        img = ImageOps.exif_transpose(img)  # phone photos: apply the rotation they were taken with
        if img.mode in ("RGBA", "LA", "PA") or (img.mode == "P" and "transparency" in img.info):
            # Put transparent parts on white. A plain convert("RGB") makes them black,
            # which hides black text.
            rgba = img.convert("RGBA")
            img = Image.new("RGB", rgba.size, "white")
            img.paste(rgba, mask=rgba.getchannel("A"))
        else:
            img = img.convert("RGB")
    except Exception as e:
        raise CheckError("This image couldn't be opened. Save it again as JPG or PNG and re-upload.", 400, reason="bad_file") from e
    img.thumbnail((config.IMAGE_MAX_SIDE, config.IMAGE_MAX_SIDE))

    if content_type == "image/png":
        out = io.BytesIO()
        img.save(out, format="PNG")  # optimize=True: 2.5x slower for <1% smaller
        if out.tell() <= PNG_MAX_BYTES:
            return out.getvalue(), "image/png"
        log.info("PNG is %.1f MB after shrinking; sending it as JPEG", out.tell() / 1024 / 1024)
    out = io.BytesIO()
    img.save(out, format="JPEG", quality=JPEG_QUALITY)
    return out.getvalue(), "image/jpeg"


def _pdf_pages(data: bytes) -> list[bytes]:
    try:
        import pymupdf
    except ImportError as e:  # e.g. its DLL blocked by Windows Application Control
        log.error("PDF reader (pymupdf) couldn't load: %s", e)
        raise CheckError("Check failed: PDF reading isn't available on this server right now. "
                         "Upload the card as JPG or PNG instead.", 503, reason="pdf_unavailable") from e

    try:
        doc = pymupdf.open(stream=data, filetype="pdf")
    except Exception as e:
        raise CheckError("This PDF couldn't be opened. Export it again and re-upload.", 400, reason="bad_file") from e
    if doc.needs_pass:
        raise CheckError("This PDF is password-protected. Upload a copy without a password.", 400, reason="bad_file")
    if doc.page_count == 0:
        raise CheckError("This PDF has no pages.", 400, reason="bad_file")

    pages = []
    for page in doc.pages(0, min(doc.page_count, config.AI_MAX_PDF_PAGES)):
        longest = max(page.rect.width, page.rect.height) or 1
        zoom = min(config.IMAGE_MAX_SIDE / longest, 8.0)
        pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
        pages.append(pix.tobytes("jpeg", jpg_quality=JPEG_QUALITY))
    doc.close()
    return pages


# ---------------------------------------------------------------------------
# 2. Ask the AI
# ---------------------------------------------------------------------------

# {languages} is filled in by ask_ai().
INSTRUCTIONS = """You are a strict proofreader for printed wedding and event invitation cards (King of Cards, India).
Card languages: {languages}. Work in TWO PASSES, both in the same JSON reply.

PASS 1: "transcription"
Copy every line of the card image, top to bottom, including small print, CHARACTER BY CHARACTER
exactly as printed, keeping the original script (Kannada, Hindi, Tamil, Telugu, English).
- Copy mistakes exactly as they are. NEVER correct, normalize, or complete a word while
  transcribing. Example: if the card says ಮಹೊತ್ಸವಕ್ಕೆ, transcribe ಮಹೊತ್ಸವಕ್ಕೆ, NOT ಮಹೋತ್ಸವಕ್ಕೆ.
  Copy wrong vowel signs/matras, missing or extra characters, wrong spacing and wrong punctuation as printed.
- A mistake you silently fix in the transcription is a mistake that gets printed.
- If part of the card is unreadable, don't guess: leave it out and list it in "unreadable".

PASS 2: "issues"
Compare your transcription against correct spelling, grammar and facts, and find every mistake:
   - spelling (English and Indic: wrong letters, wrong vowel signs/matras, missing or extra characters)
   - grammar and punctuation
   - names spelled differently in different places on the card
   - dates: weekday must match the date; date format consistent; year correct
   - times: valid times, AM/PM present and sensible (e.g. a wedding muhurtham at 3:00 AM is suspicious)
   - venue, address, phone numbers: incomplete or malformed
   - repeated words, missing words, inconsistent spacing
For each mistake give: the line number, the wrong text copied EXACTLY from your transcription
(character for character), the suggested correction, a category
(spelling | grammar | punctuation | detail), a short reason, and where the wrong text is on the image.
If you are unsure whether something is a mistake, still report it, with reason "please verify".
Return only JSON, compact: on one line, no indentation.

JSON shape (use exactly these keys):
{"transcription": ["first printed line", "second printed line"],
 "issues": [{"line": 0, "category": "spelling", "original": "wrong text", "suggestion": "correction",
             "explanation": "short reason", "page": 0, "box_2d": [120, 85, 160, 310], "text_color": "#8b1a1a"}],
 "unreadable": [{"part": "bottom-right small print", "page": 0, "box_2d": [900, 600, 980, 990]}],
 "readability": 0.95}
- "transcription": one item per printed line, in reading order. Don't add empty lines.
- "line": the index of the line in "transcription", starting at 0.
- "original": the shortest piece of that line (usually one word) that contains the mistake, copied
  character for character from "transcription". "suggestion": what should replace exactly that
  piece (empty string if it should be deleted).
- "explanation": the reason in at most 10 words ("please verify" if unsure).
- "page": which page image the text is on, starting at 0 (always 0 for a single image).
- "box_2d": the bounding box of the wrong text on that page image, as [ymin, xmin, ymax, xmax]
  normalized to 0-1000. Use null if you can't locate it.
- "text_color": the colour of that printed text as hex "#rrggbb". Use null if unsure.
- "unreadable": empty list if everything was readable.
- "readability": 0 to 1, how clearly you could read the card (below 0.8 = parts were hard to read)."""


@lru_cache
def _client():
    from openai import OpenAI

    # No automatic retries: a check tries the main model once, then the backup once.
    return OpenAI(
        api_key=config.GEMINI_API_KEY,
        base_url=config.GEMINI_BASE_URL,
        timeout=config.AI_TIMEOUT_SECONDS,
        max_retries=0,
    )


def ask_ai(pages: list[tuple[bytes, str]], languages: list[str], usage: AIUsage | None = None) -> dict:
    """Sends the page images to the AI and returns its parsed JSON answer.

    One call to the main model (at most AI_TIMEOUT_SECONDS). If it times out, is busy,
    is down, isn't found, or gives an answer that is cut off or isn't valid JSON, one call
    to the backup model. Nothing else is retried. Errors that the backup would get too
    (key refused, credits used up, request rejected) stop at once. Raises CheckError with
    a message the operator can understand, so a broken answer never turns into
    "no mistakes found".
    """
    import openai

    usage = usage if usage is not None else AIUsage()  # filled in as the calls happen
    content: list[dict] = [{
        "type": "text",
        "text": f"Card languages: {', '.join(languages)}. "
                f"The card has {len(pages)} page image(s), in order.",
    }]
    for image, mime in pages:
        b64 = base64.b64encode(image).decode()
        content.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}})
    system = INSTRUCTIONS.replace("{languages}", ", ".join(languages))
    messages = [{"role": "system", "content": system}, {"role": "user", "content": content}]

    problem = "error"  # what went wrong last: a key of messages_for_operator below
    failed_status: int | str = "?"
    options: dict = {"response_format": {"type": "json_object"}}
    if config.AI_REASONING_EFFORT in ("minimal", "low", "medium", "high"):
        options["reasoning_effort"] = config.AI_REASONING_EFFORT

    for model in [config.GEMINI_MODEL, *config.GEMINI_FALLBACK_MODELS[:1]]:
        usage.model_used = model
        usage.used_fallback = model != config.GEMINI_MODEL
        started = time.monotonic()
        try:
            response = _client().chat.completions.create(
                model=model, messages=messages, temperature=0,
                max_tokens=config.AI_MAX_OUTPUT_TOKENS, **options,
            )
        except openai.APITimeoutError:
            log.warning("AI %s: no answer within %ss", model, config.AI_TIMEOUT_SECONDS)
            problem = "timeout"
            continue  # -> backup
        except openai.RateLimitError as e:
            # Quotas are per model, so the backup may still have room.
            log.warning("AI %s: busy or usage limit reached: %s", model, _short(e))
            problem = "busy"
            continue
        except openai.NotFoundError as e:
            log.error("AI %s: model not found: %s", model, _short(e))
            problem = "model"
            continue
        except openai.APIConnectionError as e:
            log.warning("AI %s: couldn't connect: %s", model, _short(e))
            problem = "connection"
            continue
        except (openai.AuthenticationError, openai.PermissionDeniedError) as e:
            log.error("AI %s: key refused: %s", model, _short(e))
            problem = "key"
            break  # same key for the backup: don't try it
        except openai.BadRequestError as e:
            log.error("AI %s: bad request: %s", model, _short(e))
            problem = "bad_request"
            break  # the same request would be rejected again
        except openai.APIStatusError as e:
            log.warning("AI %s: HTTP %s: %s", model, e.status_code, _short(e))
            # 402 = Gemini prepaid credits used up (Google's text: "prepayment credits are depleted")
            # 503 = model overloaded ("experiencing high demand")
            problem = {402: "credits", 503: "busy"}.get(e.status_code, "error")
            failed_status = e.status_code
            if 400 <= e.status_code < 500:
                break  # other 4xx: the backup would get the same answer
            continue  # 5xx: the backup may be fine

        seconds = time.monotonic() - started
        tokens_in, tokens_out = _tokens(getattr(response, "usage", None))
        usage.input_tokens += tokens_in
        usage.output_tokens += tokens_out
        log.info("AI %s answered in %.1fs (tokens in %s, out %s incl. thinking)",
                 model, seconds, tokens_in, tokens_out)
        choice = response.choices[0] if response.choices else None
        text = (choice.message.content or "") if choice else ""
        finish = getattr(choice, "finish_reason", None)
        answer = _parse_json(text) if finish != "length" else None
        if answer is not None and _has_shape(answer):
            return answer

        reason = "cut off (hit the output token limit)" if finish == "length" else "not valid JSON in the expected shape"
        log.warning("AI %s: answer %s: %r", model, reason, text[:300])
        problem = "bad_answer"  # -> backup

    # Short, safe reasons the frontend shows as-is: no keys, no tracebacks.
    messages_for_operator = {
        "timeout": (f"Check failed: AI didn't answer within {config.AI_TIMEOUT_SECONDS} seconds. "
                    "Try again in a minute.", 504),
        "busy": ("Check failed: AI quota reached or AI busy. Try again in a minute; if it keeps "
                 "happening, ask the admin to check the Gemini quota.", 429),
        "credits": ("Check failed: AI credits used up (the Gemini prepaid balance is empty). "
                    "Ask the admin to top it up in Google AI Studio.", 502),
        "key": ("Check failed: AI key rejected. Ask the admin to check GEMINI_API_KEY.", 502),
        "model": (f"Check failed: AI model not found ({config.GEMINI_MODEL}). "
                  "Ask the admin to check GEMINI_MODEL.", 502),
        "bad_request": ("Check failed: AI rejected the request (the card file may be too large "
                        "or unreadable). Try a smaller JPG or PNG.", 502),
        "connection": ("Check failed: couldn't reach the AI service (network problem). Try again.", 502),
        "bad_answer": ("Check failed: AI reply could not be read (cut off or not valid JSON), so this "
                       "card was NOT checked. Try again; if it keeps happening, split a long card into pages.", 502),
        "error": (f"Check failed: AI service error (HTTP {failed_status}). Try again.", 502),
    }
    message, status = messages_for_operator[problem]
    raise CheckError(message, status, reason=problem, ai=usage)


def _tokens(usage) -> tuple[int, int]:
    """(input, output) tokens of one AI call. Gemini's completion_tokens leaves out the
    thinking tokens, which are billed as output, so output = total - input when total is given."""
    if usage is None:
        return 0, 0
    tokens_in = int(getattr(usage, "prompt_tokens", 0) or 0)
    total = int(getattr(usage, "total_tokens", 0) or 0)
    tokens_out = total - tokens_in if total >= tokens_in and total else int(getattr(usage, "completion_tokens", 0) or 0)
    return tokens_in, tokens_out


def _short(e: Exception) -> str:
    """One line for the server log. Gemini's OpenAI-style endpoint wraps its error JSON in
    a list, which the openai client can't read, so the response body is added here."""
    text = str(e)
    response = getattr(e, "response", None)
    if response is not None:
        try:
            text += " | " + response.text
        except Exception:
            pass
    if config.GEMINI_API_KEY:
        text = text.replace(config.GEMINI_API_KEY, "<key>")
    return " ".join(text.split())[:500]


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


def _transcription(answer: dict):
    """The AI's lines: "transcription" (current prompt), or "lines" (older prompt)."""
    return answer.get("transcription") if "transcription" in answer else answer.get("lines")


def _has_shape(answer: dict) -> bool:
    """A usable answer has a list of lines and a list of issues (which may be empty)."""
    return isinstance(_transcription(answer), list) and isinstance(answer.get("issues"), list)


# ---------------------------------------------------------------------------
# 3. Turn the AI's answer into a clean result
# ---------------------------------------------------------------------------

def build_result(answer: dict, languages: list[str], page_count: int = 1) -> CheckResult:
    # Keep the lines, dropping empty ones. new_index[j] maps the AI's line number j to
    # its place in `lines`, so dropping an empty line doesn't shift every later issue.
    lines: list[str] = []
    new_index: list[int] = []
    for x in _transcription(answer) or []:
        new_index.append(len(lines))
        text = unicodedata.normalize("NFC", str(x)).strip()
        if text:
            lines.append(text)
    lines = lines[:300]
    if not lines:
        raise CheckError("No text could be read from this card. Upload a clearer photo or scan.", 422, reason="no_text")

    placed: list[dict] = []
    unplaced: list[dict] = []
    for raw in answer.get("issues") or []:
        issue = _clean_issue(raw, lines, new_index, placed)
        if issue is None:
            continue
        issue.update(_image_position(raw, page_count))
        (unplaced if issue.get("unplaced") else placed).append(issue)

    # The date rule is plain code, so it's never wrong about the calendar
    placed += [{**x, "page": None, "box": None, "text_color": None} for x in weekday_issues(lines, placed)]

    # Parts of the card the AI couldn't read: shown as issues, so nobody misses them.
    for raw in answer.get("unreadable") or []:
        note = str(raw.get("part", "") if isinstance(raw, dict) else raw).strip()
        if note:
            log.warning("AI couldn't read part of the card: %r", note)
            issue = _unplaced_issue(
                "detail", note[:200], "",
                "This part of the card couldn't be read. Check it by eye before printing.",
            )
            issue.update(_image_position(raw, page_count))
            unplaced.append(issue)

    issues = sorted(placed, key=lambda x: (x["line"], x["start"])) + unplaced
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


ZERO_WIDTH = {"\u200b", "\u200c", "\u200d", "\ufeff"}  # zero-width space, ZWNJ, ZWJ, BOM
FUZZY_MIN_RATIO = 0.8


def _unplaced_issue(category: str, original: str, suggestion: str, explanation: str) -> dict:
    """An issue that is listed but not underlined: line, start and end are null."""
    return {
        "category": category, "line": None, "start": None, "end": None,
        "original": original, "suggestion": suggestion, "explanation": explanation[:500],
        "unplaced": True,
    }


def _clean_issue(raw: object, lines: list[str], new_index: list[int], placed: list[dict]) -> dict | None:
    """Checks one issue from the AI and works out exactly where it sits in the text.

    The frontend underlines the exact characters, so the issue is placed on the
    real text. An issue that can't be placed is still KEPT, with "unplaced": true
    and no position, so a real mistake is never lost just because it can't be found.
    Dropped only when it isn't an issue at all (not an object), when it changes
    nothing (suggestion == original), when the transcription already reads as the
    suggestion (self-check: a false alarm), or when it repeats an issue already placed.
    Every drop is logged at WARNING.
    """
    if not isinstance(raw, dict):
        log.warning("Dropped an AI issue that isn't an object: %r", raw)
        return None
    original = unicodedata.normalize("NFC", str(raw.get("original", ""))).strip()
    suggestion = unicodedata.normalize("NFC", str(raw.get("suggestion", ""))).strip()
    explanation = str(raw.get("explanation", "")).strip() or "Check this."
    if original == suggestion:
        log.warning("Dropped an AI issue whose suggestion is the same as the original: %r", original)
        return None

    category = str(raw.get("category", "")).strip().lower()
    if category not in CATEGORIES:
        log.warning("AI issue had unknown category %r; using 'detail': %r", category, original)
        category = "detail"

    try:
        ai_line = int(raw.get("line", -1))
    except (TypeError, ValueError):
        ai_line = -1
    hint = new_index[ai_line] if 0 <= ai_line < len(new_index) else -1

    found = _locate(original, suggestion, hint, lines, placed) if original else None
    if found:
        line, start, end, cut_front, cut_back = found
        if cut_front and suggestion.startswith(cut_front):
            suggestion = suggestion[len(cut_front):]
        if cut_back and suggestion.endswith(cut_back):
            suggestion = suggestion[: len(suggestion) - len(cut_back)]
        return {
            "category": category, "line": line, "start": start, "end": end,
            # The exact characters underlined, so original, position and suggestion agree.
            "original": lines[line][start:end], "suggestion": suggestion,
            "explanation": explanation[:500],
        }

    # Couldn't place it. Self-check: if the suggested correction is already what the
    # transcription says there, the card is already right and this is a false alarm.
    if _already_correct(suggestion, hint, lines):
        log.warning("Dropped an AI issue: the transcription already reads %r (AI quoted %r)%s",
                    suggestion, original, f" on line {hint + 1}" if 0 <= hint < len(lines) else "")
        return None
    # A repeat of an issue that is already shown is dropped; anything else is kept, unplaced.
    if original and any(
        _match_key(p["original"], True)[0] == _match_key(original, True)[0] and p["suggestion"] == suggestion
        for p in placed
    ):
        log.warning("Dropped a duplicate AI issue: %r -> %r", original, suggestion)
        return None
    where = f" (look near line {hint + 1})" if 0 <= hint < len(lines) else ""
    log.warning("Kept an AI issue unplaced, its text isn't in the transcription%s: %r -> %r",
                where, original, suggestion)
    return _unplaced_issue(
        category, original, suggestion,
        f"{explanation} [Couldn't mark this on the card text{where}; find it by eye.]",
    )


def _already_correct(suggestion: str, hint: int, lines: list[str]) -> bool:
    """True when `suggestion` already appears, as whole words, on the line the AI named
    (on any line when it named none). Suggestions under 3 characters are never judged
    this way: a stray "," or "a" elsewhere on the line proves nothing."""
    wanted = _match_key(suggestion, False)[0]
    if len(wanted) < 3:
        return False
    where = [hint] if 0 <= hint < len(lines) else range(len(lines))
    for i in where:
        hay = _match_key(lines[i], False)[0]
        for a, b in _exact_spans(hay, wanted):
            if not _is_word_char(hay[a - 1:a]) and not _is_word_char(hay[b:b + 1]):
                return True
    return False


def _is_word_char(ch: str) -> bool:
    """Letters, digits and combining marks (Indic vowel signs, halant) are part of a word."""
    return bool(ch) and (ch.isalnum() or unicodedata.category(ch).startswith("M"))


# Where an issue is on the card image (Gemini's box_2d: [ymin, xmin, ymax, xmax], 0-1000)
_HEX_COLOR = re.compile(r"#?([0-9a-fA-F]{6}|[0-9a-fA-F]{3})")


def _image_position(raw: object, page_count: int) -> dict:
    """page, box ({x, y, w, h} as 0-1 fractions of the page image) and text_color for one
    AI item. Anything missing or invalid becomes None, never an error."""
    raw = raw if isinstance(raw, dict) else {}

    if page_count == 1:
        page = 0  # a single image: always page 0, whatever the AI wrote
    else:
        try:
            page = int(raw.get("page", 0))
        except (TypeError, ValueError):
            page = None
        if page is not None and not 0 <= page < page_count:
            page = None

    box = None
    b = raw.get("box_2d")
    if page is not None and isinstance(b, (list, tuple)) and len(b) == 4 and all(
        isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v <= 1000 for v in b
    ):
        ymin, xmin, ymax, xmax = b
        if ymin < ymax and xmin < xmax:
            box = {"x": round(xmin / 1000, 4), "y": round(ymin / 1000, 4),
                   "w": round((xmax - xmin) / 1000, 4), "h": round((ymax - ymin) / 1000, 4)}
    if b is not None and box is None:
        log.warning("Ignored an invalid box from the AI: %r", b)

    color = None
    m = _HEX_COLOR.fullmatch(str(raw.get("text_color") or "").strip())
    if m:
        h = m.group(1).lower()
        color = "#" + (h if len(h) == 6 else "".join(c * 2 for c in h))

    return {"page": page, "box": box, "text_color": color}


def _match_key(text: str, fold: bool) -> tuple[str, list[int]]:
    """The form of `text` used for matching, plus where each of its characters sits in `text`.

    Zero-width characters are left out, runs of whitespace become one space, and the
    ends are trimmed. With fold=True, letters are lower-cased. `text` must be NFC.
    """
    out: list[str] = []
    where: list[int] = []
    after_space = True  # True at the start, so leading spaces are skipped
    for i, ch in enumerate(text):
        if ch in ZERO_WIDTH:
            continue
        if ch.isspace():
            if after_space:
                continue
            ch, after_space = " ", True
        else:
            after_space = False
            if fold:
                low = ch.lower()
                ch = low if len(low) == 1 else ch  # keep offsets one-to-one
        out.append(ch)
        where.append(i)
    if out and out[-1] == " ":
        out.pop()
        where.pop()
    return "".join(out), where


def _trim_punctuation(text: str) -> tuple[str, str, str]:
    """Splits off punctuation around a quote: '"Febuary,"' -> ('"', 'Febuary', ',"')."""
    a, b = 0, len(text)
    while a < b and unicodedata.category(text[a]).startswith("P"):
        a += 1
    while b > a and unicodedata.category(text[b - 1]).startswith("P"):
        b -= 1
    return text[:a], text[a:b].strip(), text[b:]


def _exact_spans(hay: str, needle: str) -> list[tuple[int, int]]:
    spans, i = [], hay.find(needle)
    while i != -1:
        spans.append((i, i + len(needle)))
        i = hay.find(needle, i + 1)
    return spans


def _fuzzy_spans(hay: str, needle: str) -> list[tuple[int, int]]:
    """Whole-word stretches of `hay` that look like `needle` (difflib ratio >= 0.8), best first."""
    words = [(m.start(), m.end()) for m in re.finditer(r"\S+", hay)]
    n = needle.count(" ") + 1
    scored = []
    for size in {n - 1, n, n + 1} - {0}:
        for k in range(len(words) - size + 1):
            a, b = words[k][0], words[k + size - 1][1]
            sm = difflib.SequenceMatcher(None, needle, hay[a:b], autojunk=False)
            if sm.real_quick_ratio() < FUZZY_MIN_RATIO or sm.quick_ratio() < FUZZY_MIN_RATIO:
                continue
            ratio = sm.ratio()
            if ratio >= FUZZY_MIN_RATIO:
                scored.append((-ratio, a, b))
    return [(a, b) for _, a, b in sorted(scored)]


def _locate(original: str, suggestion: str, hint: int, lines: list[str], placed: list[dict]):
    """Finds where `original` sits: (line, start, end, punctuation cut from the front, from the back).

    Order: on the line the AI named, exact -> ignoring case -> fuzzy; then the same on
    the other lines, nearest first. When the text appears more than once, the first
    occurrence not already marked by another issue is used (repeated words).
    A stretch that already reads as the suggestion is skipped: that happens when the
    AI quietly fixed the mistake while transcribing, and marking it there would hide it.
    """
    wanted = _match_key(suggestion, False)[0]
    front, core, back = _trim_punctuation(original)
    variants = [(original, "", "")]
    if core and core != original:
        variants.append((core, front, back))

    order = sorted(range(len(lines)), key=lambda i: (i != hint, abs(i - hint) if hint >= 0 else 0, i))
    for i in order:
        taken = [(p["start"], p["end"]) for p in placed if p["line"] == i]
        for fold, finder in ((False, _exact_spans), (True, _exact_spans), (True, _fuzzy_spans)):
            hay, where = _match_key(lines[i], fold)
            for text, cut_front, cut_back in variants:
                needle = _match_key(text, fold)[0]
                if not needle:
                    continue
                for a, b in finder(hay, needle):
                    start, end = where[a], where[b - 1] + 1
                    if any(start < t_end and t_start < end for t_start, t_end in taken):
                        continue  # already marked by another issue: try the next occurrence
                    if _match_key(lines[i][start:end], False)[0] in (wanted, _match_key(cut_front + suggestion + cut_back, False)[0]):
                        continue  # this text is already correct
                    return i, start, end, cut_front, cut_back
    return None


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
