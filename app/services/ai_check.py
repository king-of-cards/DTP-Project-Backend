"""Step 2 of a check: ask Qwen to find the mistakes in the text that was read.

Qwen is called through an OpenAI-compatible service (OpenRouter by default).
Only the card's TEXT is sent, never the image. The provider, key and model come
from .env (QWEN_BASE_URL, QWEN_API_KEY, QWEN_MODEL), so changing provider needs
no code change.

Qwen is asked to reply in JSON. Its answer is treated as a suggestion only:
checker.py checks every issue against the real text before keeping it.
"""

import json
import logging
import re
import time

import httpx

from app import config
from app.services.errors import CheckerError

log = logging.getLogger(__name__)

TRIES_PER_MODEL = 3

PROMPT = """You are the final proofreader at King of Cards, a wedding and event card printer in India.
The customer gave the wording; a designer typed it into the card. Your job is to catch real mistakes
before the card is printed. Printing a mistake is costly, but so is a false alarm, so be precise.

The card's text was read from an image by OCR. Lines are numbered from 0.

Report these kinds of mistakes:
- spelling: a misspelled English word, or a clearly misspelled word in {languages}
- grammar: wrong word form or agreement ("you company" -> "your company")
- punctuation: a missing or wrong comma, full stop, bracket or apostrophe that changes clarity
- detail: something inconsistent on the card (the same name spelled two ways, a time range that ends
  before it starts, "a.m."/"pm" used inconsistently in a confusing way)

Do NOT report:
- names of people, families, places, venues, temples or companies, unless the card spells the same
  name two different ways
- Indian words written in English letters (Muhurtham, Shubh Vivah, Chiranjeevi, Sowbhagyavathi, Kalyana
  Mantapa...) and honorifics (Shri, Sri, Smt., Kum., Chi., Sow., Late, S/o, D/o)
- style preferences, or wording that is unusual but not wrong
- whether a weekday matches its date: that is checked separately
- text that looks garbled in a way no person would type: that is an OCR reading error, not a typo

How to answer:
- Reply with JSON only, no other text, in exactly this shape:
  {{"issues": [{{"line": 2, "original": "you", "suggestion": "your", "category": "grammar",
  "explanation": "\\"Company\\" needs the possessive \\"your\\"."}}]}}
- "original" must be copied EXACTLY from that line, character for character, and be as short as
  possible: usually one word, at most a few.
- "suggestion" replaces exactly the "original" text.
- "category" is one of: spelling, grammar, punctuation, detail.
- "explanation" is one short, plain English sentence for the designer.
- If there are no mistakes, reply {{"issues": []}}.
"""


def _messages(lines: list[str], languages: list[str]) -> list[dict]:
    numbered = "\n".join(f"{i}: {line}" for i, line in enumerate(lines))
    return [
        {"role": "system", "content": PROMPT.format(languages=", ".join(languages))},
        {"role": "user", "content": f"Languages on this card: {', '.join(languages)}\n\nCard text:\n{numbered}"},
    ]


def _parse(content: str) -> list[dict]:
    """Pulls the JSON out of the reply, even if it's wrapped in ```json fences or has notes around it."""
    content = re.sub(r"<think>.*?</think>", "", content, flags=re.S)  # some models "think aloud" first
    start, end = content.find("{"), content.rfind("}")
    if start == -1 or end <= start:
        raise ValueError("no JSON object in reply")
    data = json.loads(content[start : end + 1])
    issues = data.get("issues") if isinstance(data, dict) else None
    if not isinstance(issues, list):
        raise ValueError("reply has no 'issues' list")
    return [i for i in issues if isinstance(i, dict)]


def _error_for(status: int) -> CheckerError:
    if status in (401, 403):
        return CheckerError("The AI service didn't accept the API key. Check QWEN_API_KEY in the backend's .env.", 503)
    if status == 402:
        return CheckerError("The AI service account has run out of credits. Add credits, then try again.", 503)
    if status == 404:
        return CheckerError("The AI model in QWEN_MODEL wasn't found. Check the model ID in the backend's .env.", 503)
    if status == 429:
        return CheckerError("The AI service is busy, or the free daily limit was reached. Try again in a minute.", 503)
    if status in (502, 503, 504):
        return CheckerError("The AI service is overloaded right now. Wait a minute, then click Check card again.", 503)
    return CheckerError("The AI service had a problem. Try again in a minute.", 502)


def ensure_configured() -> None:
    """Fails straight away (before the slow reading step) if the AI settings are missing."""
    if not config.QWEN_API_KEY:
        raise CheckerError("Card checking isn't set up yet: QWEN_API_KEY is missing in the backend's .env.", 503)
    if not config.QWEN_MODEL:
        raise CheckerError("Card checking isn't set up yet: QWEN_MODEL is missing in the backend's .env.", 503)


def find_mistakes(lines: list[str], languages: list[str]) -> list[dict]:
    """Returns the AI's issues as given (not yet checked). Raises CheckerError if it can't get an answer.

    Tries QWEN_MODEL first. If that model is busy or down, tries each model in
    QWEN_FALLBACK_MODELS (if set) before giving up.
    """
    ensure_configured()
    headers = {
        "Authorization": f"Bearer {config.QWEN_API_KEY}",
        "Content-Type": "application/json",
        "X-Title": "Card Content Checker",  # shows the app's name in the OpenRouter dashboard
    }
    url = f"{config.QWEN_BASE_URL}/chat/completions"
    messages = _messages(lines, languages)
    models = list(dict.fromkeys([config.QWEN_MODEL, *config.QWEN_FALLBACK_MODELS]))

    last_error = CheckerError("The AI service didn't answer. Try again in a minute.", 504)
    for model in models:
        payload = {"model": model, "temperature": 0, "messages": messages}
        # A few tries per model: busy services (429, 503) and hiccups often clear on a retry.
        for attempt in range(TRIES_PER_MODEL):
            if attempt:
                time.sleep(2 * attempt)
            try:
                r = httpx.post(url, json=payload, headers=headers, timeout=config.QWEN_TIMEOUT_SECONDS)
            except httpx.HTTPError as e:
                log.warning("%s: request failed (try %d): %s", model, attempt + 1, e)
                continue
            if r.status_code == 429 or r.status_code >= 500:
                log.warning("%s returned %d (try %d): %s", model, r.status_code, attempt + 1, r.text[:300])
                last_error = _error_for(r.status_code)
                continue
            if r.status_code != 200:
                log.error("%s returned %d: %s", model, r.status_code, r.text[:500])
                raise _error_for(r.status_code)
            try:
                content = r.json()["choices"][0]["message"]["content"] or ""
                issues = _parse(content)
            except (ValueError, KeyError, IndexError, TypeError) as e:
                log.warning("%s: couldn't read the reply (try %d): %s", model, attempt + 1, e)
                last_error = CheckerError("The AI gave an answer that couldn't be read. Try again.", 502)
                continue
            if model != config.QWEN_MODEL:
                log.info("Used the backup model %s (main model was busy)", model)
            return issues
        if len(models) > 1:
            log.warning("%s didn't answer; trying the next model", model)
    raise last_error
