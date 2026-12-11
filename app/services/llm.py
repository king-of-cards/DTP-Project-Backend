

import json
import logging
import re

import httpx

from app import config
from app.services.errors import CheckerError

log = logging.getLogger(__name__)

CATEGORIES = {"spelling", "grammar", "punctuation", "detail"}

SYSTEM_PROMPT = """You are a careful proofreader for wedding and ceremony invitation cards printed in India.
You receive the text lines read from one card. Find real mistakes in spelling, grammar and punctuation.

Rules:
- Report only mistakes you are sure about. If unsure, do not report it. A false alarm costs the operator time.
- Never report names of people, places, venues, streets or addresses, and never suggest changing them.
- Do not check dates or weekdays. Another tool does that.
- Do not rewrite for style or tone, and do not add missing content.
- The text may be English, Kannada, Telugu, Tamil or Hindi, or a mix. Check each line in its own language.
- "word" must be copied EXACTLY from the line: the shortest piece of text that contains the mistake (usually one word).
  For a missing comma or full stop, use the word before it and put the punctuation on the end of "suggestion".
- "category" is one of: spelling, grammar, punctuation.
- "line" is the number shown in square brackets before each line.
- "explanation" is one short sentence an operator can read at a glance.

Reply with JSON only, in exactly this shape:
{"issues": [{"line": 0, "word": "...", "category": "spelling", "suggestion": "...", "explanation": "..."}]}
If there are no mistakes, reply {"issues": []}."""


def _models() -> list[str]:
    models = [config.QWEN_MODEL] if config.QWEN_MODEL else []
    return models + [m for m in config.QWEN_FALLBACK_MODELS if m not in models]


def _call(model: str, messages: list[dict]) -> str:
    url = f"{config.QWEN_BASE_URL.rstrip('/')}/chat/completions"
    headers = {"Authorization": f"Bearer {config.QWEN_API_KEY}"}
    body = {"model": model, "messages": messages, "temperature": 0,
            "response_format": {"type": "json_object"}}
    response = httpx.post(url, headers=headers, json=body, timeout=config.LLM_TIMEOUT_SECONDS)
    if response.status_code == 400:  # some models don't support JSON mode; ask again without it
        body.pop("response_format")
        response = httpx.post(url, headers=headers, json=body, timeout=config.LLM_TIMEOUT_SECONDS)
    response.raise_for_status()
    return response.json()["choices"][0]["message"]["content"]


def _parse(text: str) -> list[dict]:
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip()
    text = re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.MULTILINE).strip()
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1:
        raise ValueError("no JSON in reply")
    data = json.loads(text[start:end + 1])
    items = data.get("issues", [])
    if not isinstance(items, list):
        raise ValueError("issues is not a list")
    return items


def _clean(items: list[dict], lines: list[str]) -> list[dict]:
    """Keeps only issues we can place exactly on the card. Drops anything doubtful."""
    issues, taken = [], []
    for item in items:
        if not isinstance(item, dict):
            continue
        line, word = item.get("line"), item.get("word")
        suggestion, category = item.get("suggestion"), item.get("category")
        if not (isinstance(line, int) and 0 <= line < len(lines)):
            continue
        if not (isinstance(word, str) and word and isinstance(suggestion, str) and suggestion):
            continue
        if category not in CATEGORIES or suggestion == word:
            continue
        # Find the word in the line, skipping spots already used by another issue.
        pos = lines[line].find(word)
        while pos != -1 and any(l == line and pos < e and s < pos + len(word) for l, s, e in taken):
            pos = lines[line].find(word, pos + 1)
        if pos == -1:
            continue  # the model quoted text that isn't on the card
        taken.append((line, pos, pos + len(word)))
        issues.append({
            "category": category, "line": line, "start": pos, "end": pos + len(word),
            "original": word, "suggestion": suggestion,
            "explanation": str(item.get("explanation") or "").strip()[:300] or "Possible mistake.",
        })
    return issues


def proofread(lines: list[str], languages: list[str]) -> list[dict]:
    """Returns the AI's issues. Raises CheckerError if the AI could not be reached,
    so a failed proofread is never shown to the operator as 'no mistakes'."""
    models = _models()
    if not config.QWEN_API_KEY or not models:
        raise CheckerError("The AI proofreader isn't set up on the server (QWEN_API_KEY / QWEN_MODEL).", 503)

    numbered = "\n".join(f"[{i}] {line}" for i, line in enumerate(lines))
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": f"Card languages: {', '.join(languages)}\n\nLines:\n{numbered}"},
    ]
    for model in models:
        try:
            return _clean(_parse(_call(model, messages)), lines)
        except Exception as exc:  # try the next model
            log.warning("Proofreading with %s failed: %s", model, exc)
    raise CheckerError("The AI proofreader didn't respond. Try the check again in a moment.", 502)