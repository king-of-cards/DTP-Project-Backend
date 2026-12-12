"""Ways of asking the AI, to compare on the evaluation cards. Experiment code: the app
(app/services/checker.py) is not changed by this file.

Each approach takes (page images, languages, model) and returns (answer, calls), where
`answer` has the shape the app's build_result() reads ({"transcription", "issues", ...}) and
`calls` lists one record per AI request (seconds, tokens).

No fallback model here: the model asked is the model that answers, so a run stays on one model.
"""

from __future__ import annotations

import base64
import json
import time

from app import config
from app.services import checker

# ---------------------------------------------------------------------------
# One AI request
# ---------------------------------------------------------------------------


class AIFailed(Exception):
    pass


def ask(model: str, system: str, content: list[dict], calls: list[dict]) -> dict:
    """One JSON request. Records seconds and tokens in `calls`. Raises AIFailed."""
    import openai

    options = {"response_format": {"type": "json_object"}}
    if config.AI_REASONING_EFFORT in ("minimal", "low", "medium", "high"):
        options["reasoning_effort"] = config.AI_REASONING_EFFORT
    started = time.monotonic()
    try:
        r = checker._client().chat.completions.create(
            model=model, temperature=0, max_tokens=config.AI_MAX_OUTPUT_TOKENS,
            messages=[{"role": "system", "content": system}, {"role": "user", "content": content}], **options)
    except openai.APIStatusError as e:
        calls.append({"seconds": round(time.monotonic() - started, 1), "error": e.status_code})
        raise AIFailed(f"HTTP {e.status_code}: {checker._short(e)[:700]}") from e
    except openai.APIError as e:
        calls.append({"seconds": round(time.monotonic() - started, 1), "error": type(e).__name__})
        raise AIFailed(type(e).__name__) from e
    tokens_in, tokens_out = checker._tokens(r.usage)
    choice = r.choices[0] if r.choices else None
    text = (choice.message.content or "") if choice else ""
    calls.append({"seconds": round(time.monotonic() - started, 1), "in": tokens_in, "out": tokens_out,
                  "finish": getattr(choice, "finish_reason", None)})
    answer = checker._parse_json(text)
    if answer is None:
        raise AIFailed(f"not JSON: {text[:200]!r}")
    return answer


def images(pages: list[tuple[bytes, str]]) -> list[dict]:
    return [{"type": "image_url", "image_url": {"url": f"data:{mime};base64,{base64.b64encode(img).decode()}"}}
            for img, mime in pages]


def numbered(lines: list[str]) -> str:
    return "\n".join(f"{n}: {line}" for n, line in enumerate(lines))


# ---------------------------------------------------------------------------
# Shared prompt pieces
# ---------------------------------------------------------------------------

# Misspelled words copied as printed. None of these words is on an evaluation card.
FEW_SHOT = """Examples of copying a misspelled word exactly as printed (left = printed, so write exactly that):
- printed ಸಂತೊಷ -> write ಸಂತೊಷ (NOT the correct ಸಂತೋಷ)
- printed ಸಂಗಿತ -> write ಸಂಗಿತ (NOT ಸಂಗೀತ)
- printed ಹುವು -> write ಹುವು (NOT ಹೂವು)
- printed ಕಾರನ -> write ಕಾರನ (NOT ಕಾರಣ)
- printed ಹಲ್ಲಿಯ ಜಾತ್ರೆ -> write ಹಲ್ಲಿಯ (NOT ಹಳ್ಳಿಯ)
- printed ಅಕನ ಮದುವೆ -> write ಅಕನ (NOT ಅಕ್ಕನ: a missing ottakshara stays missing)
- printed ಶುಭಾಷಯಗಳು -> write ಶುಭಾಷಯಗಳು (NOT ಶುಭಾಶಯಗಳು)
- printed ಬರಬರಬೇಕು -> write ಬರಬರಬೇಕು (an extra syllable stays)
- printed सवागत -> write सवागत (NOT स्वागत)
- printed दिपावली -> write दिपावली (NOT दीपावली)
- printed Accomodation, Wendesday -> write Accomodation, Wendesday"""

ISSUE_RULES = """Find every mistake:
   - spelling (English and Indic: wrong letters, wrong vowel signs/matras such as ೊ/ೋ, ಿ/ೀ, ು/ೂ,
     ि/ी, ु/ू, missing or extra ottakshara/conjunct, ನ/ಣ, ಲ/ಳ, ಶ/ಷ, missing or extra syllables)
   - grammar and punctuation
   - names spelled differently in different places on the card
   - dates: weekday must match the date; date format consistent; year correct
   - times: valid times (minutes 00-59), AM/PM sensible, an end time after the start time
   - venue, address, phone numbers: incomplete or malformed
   - repeated words, missing words, inconsistent spacing
If you are unsure whether something is a mistake, still report it, with reason "please verify"."""

ISSUE_SHAPE = """For each mistake: "line" (index in the transcription, from 0), "original" (the shortest piece of
that line, usually one word, copied character for character from the transcription), "suggestion"
(what should replace exactly that piece), "category" (spelling | grammar | punctuation | detail),
"explanation" (at most 10 words), "page" (0), "box_2d" ([ymin, xmin, ymax, xmax] of the wrong text on
the image, normalized 0-1000, or null), "text_color" ("#rrggbb" or null)."""


# ---------------------------------------------------------------------------
# baseline: the app's current single call (two passes in one reply)
# ---------------------------------------------------------------------------

def baseline(pages, languages, model):
    calls: list[dict] = []
    content = [{"type": "text", "text": f"Card languages: {', '.join(languages)}. "
                                        f"The card has {len(pages)} page image(s), in order."}] + images(pages)
    answer = ask(model, checker.INSTRUCTIONS.replace("{languages}", ", ".join(languages)), content, calls)
    return answer, calls


# ---------------------------------------------------------------------------
# a: call 1 transcribes only (an OCR engine that never corrects), call 2 checks it
# ---------------------------------------------------------------------------

OCR_PROMPT = """You are an OCR engine for printed invitation cards (languages: {languages}).
Copy every printed line of the image, top to bottom, CHARACTER BY CHARACTER, exactly as printed,
in its original script. You are NOT a proofreader. NEVER correct, normalize or complete anything.

These cards often contain deliberate spelling mistakes: wrong vowel signs, missing ottakshara or
conjuncts, ನ/ಣ or ಲ/ಳ swapped, extra or missing syllables, wrong weekdays and times. A proofreader
checks your copy afterwards, so a mistake you silently fix is a mistake that gets printed.
Copy what the ink shows, even when it looks wrong.

{few_shot}

Return only JSON: {{"transcription": ["first line", "second line", ...]}}
One item per printed line, in reading order, no empty items."""

CHECK_PROMPT = """You are a strict proofreader for printed wedding and event invitation cards (King of Cards, India).
Card languages: {languages}. You get the card image and an exact transcription of it, made by an OCR
that copies mistakes exactly as printed. The transcription is NOT corrected: the card itself may have
mistakes, and your job is to find them. Check every word of every line; look at the image when a
word is unclear.

{rules}

{shape}

Return only JSON, compact: {{"issues": [...], "unreadable": [{{"part": "...", "page": 0, "box_2d": null}}], "readability": 0.95}}"""


def _check(pages, languages, model, transcription, calls) -> dict:
    content = [{"type": "text", "text": "Transcription (line index: text):\n" + numbered(transcription)}] + images(pages)
    system = CHECK_PROMPT.format(languages=", ".join(languages), rules=ISSUE_RULES, shape=ISSUE_SHAPE)
    found = ask(model, system, content, calls)
    return {"transcription": transcription, "issues": found.get("issues") or [],
            "unreadable": found.get("unreadable") or [], "readability": found.get("readability", 0.9)}


def a_two_calls(pages, languages, model):
    calls: list[dict] = []
    ocr = ask(model, OCR_PROMPT.format(languages=", ".join(languages), few_shot=FEW_SHOT),
              [{"type": "text", "text": "Transcribe this card."}] + images(pages), calls)
    transcription = [str(x) for x in (ocr.get("transcription") or []) if str(x).strip()]
    if not transcription:
        raise AIFailed("empty transcription")
    return _check(pages, languages, model, transcription, calls), calls


# ---------------------------------------------------------------------------
# b: like a, but the OCR call spells each Indic word akshara by akshara first
# ---------------------------------------------------------------------------

OCR_AKSHARA_PROMPT = """You are an OCR engine for printed invitation cards (languages: {languages}).
Copy every printed line of the image, top to bottom, exactly as printed, in its original script.
You are NOT a proofreader. NEVER correct, normalize or complete anything.

These cards often contain deliberate spelling mistakes: wrong vowel signs, missing ottakshara or
conjuncts, ನ/ಣ or ಲ/ಳ swapped, extra or missing syllables. A proofreader checks your copy
afterwards, so a mistake you silently fix is a mistake that gets printed.

For lines in Kannada, Hindi, Tamil or Telugu, FIRST spell every word as the list of aksharas
(syllable clusters) you see in the ink, one by one, e.g. ಮಹೋತ್ಸವ -> ["ಮ","ಹೋ","ತ್ಸ","ವ"],
ಮಹೊತ್ಸವ -> ["ಮ","ಹೊ","ತ್ಸ","ವ"], सवागत -> ["स","वा","ग","त"]. Look at each vowel sign and each
ottakshara/conjunct separately. THEN write the line's text, which must be those aksharas joined
(with the line's spaces and punctuation). For English lines, "aksharas" is [].

{few_shot}

Return only JSON: {{"lines": [{{"aksharas": [["ಮ","ಹೊ"], ["..."]], "text": "the line exactly as printed"}}, ...]}}
One item per printed line, in reading order."""


def b_aksharas(pages, languages, model):
    calls: list[dict] = []
    ocr = ask(model, OCR_AKSHARA_PROMPT.format(languages=", ".join(languages), few_shot=FEW_SHOT),
              [{"type": "text", "text": "Transcribe this card."}] + images(pages), calls)
    transcription = []
    for item in ocr.get("lines") or []:
        text = item.get("text") if isinstance(item, dict) else item
        if str(text or "").strip():
            transcription.append(str(text))
    if not transcription:
        raise AIFailed("empty transcription")
    return _check(pages, languages, model, transcription, calls), calls


# ---------------------------------------------------------------------------
# c: self-verification, one more call on top of another approach's answer
# ---------------------------------------------------------------------------

VERIFY_PROMPT = """You are a second proofreader for a printed invitation card (languages: {languages}).
You get the card image, a transcription of it, and the mistakes the first proofreader found.
Re-read EACH line of the image slowly, word by word, looking at every vowel sign, ottakshara/conjunct
and letter (ನ/ಣ, ಲ/ಳ, ಶ/ಷ, ि/ी, ु/ू). For every printed word that is not correctly spelled, and for
any date/weekday, time, name or number problem, that is NOT already in the list, add an issue.
If the transcription of a word differs from what the image shows, the image is right: report the
word as printed in the image.

{shape}

Return only JSON, compact: {{"issues": [...]}} (an empty list if nothing was missed)."""


def c_verify(pages, languages, model, base_answer: dict):
    """One extra request on top of `base_answer` (the saved answer of approach a or b)."""
    calls: list[dict] = []
    transcription = base_answer["transcription"]
    already = [{k: i.get(k) for k in ("line", "original", "suggestion")} for i in base_answer.get("issues") or []
               if isinstance(i, dict)]
    content = [{"type": "text", "text": "Transcription (line index: text):\n" + numbered(transcription)
                + "\n\nMistakes already found:\n" + json.dumps(already, ensure_ascii=False)}] + images(pages)
    extra = ask(model, VERIFY_PROMPT.format(languages=", ".join(languages), shape=ISSUE_SHAPE), content, calls)
    answer = dict(base_answer)
    answer["issues"] = list(base_answer.get("issues") or []) + list(extra.get("issues") or [])
    return answer, calls


APPROACHES = {"baseline": baseline, "a": a_two_calls, "b": b_aksharas}


# ---------------------------------------------------------------------------
# e (extra, not in the original list): more pixels for the reading call. Gemini scales every
# image to the same ~1,100-token budget, so small vowel signs blur. Sending the card again as
# overlapping horizontal strips gives each strip its own budget (~3x the detail).
# ---------------------------------------------------------------------------

STRIPS_NOTE = """
Image 1 is the whole card (use it for the order of the lines). Images 2 and after are the same card
cut into horizontal strips, top to bottom, at higher zoom, overlapping a little: READ THE LETTERS
FROM THE STRIPS, where every vowel sign and ottakshara is clear. A line that appears in two strips
(at an overlap) is still ONE line: write it once."""


def strips(page: tuple[bytes, str], count: int = 3, overlap: float = 0.15) -> list[tuple[bytes, str]]:
    import io

    from PIL import Image

    img = Image.open(io.BytesIO(page[0]))
    w, h = img.size
    step = h / count
    out = []
    for n in range(count):
        top = max(0, int(n * step - overlap * step))
        bottom = min(h, int((n + 1) * step + overlap * step))
        buf = io.BytesIO()
        img.crop((0, top, w, bottom)).save(buf, format="PNG")
        out.append((buf.getvalue(), "image/png"))
    return out


def e_strips(pages, languages, model):
    calls: list[dict] = []
    zoomed = [s for p in pages for s in strips(p)]
    ocr = ask(model, OCR_AKSHARA_PROMPT.format(languages=", ".join(languages), few_shot=FEW_SHOT) + STRIPS_NOTE,
              [{"type": "text", "text": "Transcribe this card."}] + images(pages) + images(zoomed), calls)
    transcription = []
    for item in ocr.get("lines") or []:
        text = item.get("text") if isinstance(item, dict) else item
        if str(text or "").strip():
            transcription.append(str(text))
    if not transcription:
        raise AIFailed("empty transcription")
    return _check(pages, languages, model, transcription, calls), calls


APPROACHES["e"] = e_strips
