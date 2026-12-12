"""All settings in one place. Values come from the .env file."""

import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

# --- Database (RDS MySQL) ---
DB_HOST = os.getenv("DB_HOST", "")
DB_PORT = int(os.getenv("DB_PORT", "3306"))
DB_USER = os.getenv("DB_USER", "")
DB_PASSWORD = os.getenv("DB_PASSWORD", "")
DB_NAME = os.getenv("DB_NAME", "card_content_checker")

# Connections per server process (see database.py). RDS allows 61 in all.
DB_POOL_SIZE = int(os.getenv("DB_POOL_SIZE", "5"))
DB_MAX_OVERFLOW = int(os.getenv("DB_MAX_OVERFLOW", "5"))

# Optional: a full database URL. Overrides the DB_* values above.
# Used only for local testing (e.g. sqlite:///./test.db).
DATABASE_URL = os.getenv("DATABASE_URL", "")

# --- Login tokens ---
# A long random secret used to sign login tokens. Never share it.
SECRET_KEY = os.getenv("SECRET_KEY", "")
TOKEN_HOURS = int(os.getenv("TOKEN_HOURS", "12"))

# --- Frontend ---
# The address of the Next.js app, so the browser is allowed to call this API.
FRONTEND_ORIGINS = [
    o.strip() for o in os.getenv("FRONTEND_ORIGINS", "http://localhost:3000").split(",") if o.strip()
]

# --- Image storage ---
# For now images are saved in a folder on this machine. S3 comes at deploy time.
UPLOAD_DIR = Path(os.getenv("UPLOAD_DIR", "uploads")).resolve()
MAX_UPLOAD_MB = int(os.getenv("MAX_UPLOAD_MB", "15"))
MAX_PDF_MB = int(os.getenv("MAX_PDF_MB", "5"))

# --- Card checking (AI) ---
# "sample" = always return the built-in sample result (no AI, for testing the app).
# "ai"     = send the card to the AI model below.
CHECKER_MODE = os.getenv("CHECKER_MODE", "sample").strip().lower()

def _env(name: str, old_name: str, default: str = "") -> str:
    """Reads GEMINI_* first, then the old QWEN_* name (kept so older .env files still work)."""
    return (os.getenv(name) or os.getenv(old_name) or default).strip()


# Gemini, through its OpenAI-style API (any OpenAI-style API works).
GEMINI_API_KEY = _env("GEMINI_API_KEY", "QWEN_API_KEY")
GEMINI_BASE_URL = _env("GEMINI_BASE_URL", "QWEN_BASE_URL", "https://generativelanguage.googleapis.com/v1beta/openai/")
# (gemini-2.5-flash is "no longer available to new users": new AI Studio projects get a 404.)
GEMINI_MODEL = _env("GEMINI_MODEL", "QWEN_MODEL", "gemini-3.5-flash")
# Backup model, tried once when the main one is busy, too slow, down or answers badly.
# Only the first one listed is used (one fallback, no retries).
GEMINI_FALLBACK_MODELS = [
    m.strip() for m in _env("GEMINI_FALLBACK_MODELS", "QWEN_FALLBACK_MODELS").split(",")
    if m.strip() and m.strip() != GEMINI_MODEL
]
# Room for the model's answer (thinking + every line of a long card + the issues).
AI_MAX_OUTPUT_TOKENS = max(int(os.getenv("AI_MAX_OUTPUT_TOKENS", "16384")), 8192)
# Card images are shrunk to this size (longest side, in pixels) before sending.
# Tested on a 4480 px Kannada card with 10 px small print: 2000 reads every line the same as
# 3500 (Gemini scales every image to the same token budget anyway), and prepares 2x faster.
IMAGE_MAX_SIDE = int(os.getenv("IMAGE_MAX_SIDE", "2000"))

# Give up on one AI call after this many seconds, then try the backup model once (also
# with this limit). So a check takes at most about twice this.
AI_TIMEOUT_SECONDS = int(os.getenv("AI_TIMEOUT_SECONDS", "45"))
# How hard the model "thinks" before answering: minimal (no thinking), low, medium or high.
# Both gemini-3.5-flash and -lite accept these. Leave empty to use the model's own default.
# (low and minimal found the same mistakes in testing; low costs a few hundred tokens.)
AI_REASONING_EFFORT = os.getenv("AI_REASONING_EFFORT", "low").strip().lower()
# PDFs: how many pages to send at most (a card is usually 1-2 pages).
AI_MAX_PDF_PAGES = int(os.getenv("AI_MAX_PDF_PAGES", "4"))
# Price per million tokens, for the dashboard's cost estimate (0 = don't estimate).
# Output includes the model's "thinking" tokens, which Gemini bills as output.
AI_PRICE_PER_M_INPUT = float(os.getenv("AI_PRICE_PER_M_INPUT", "0") or 0)
AI_PRICE_PER_M_OUTPUT = float(os.getenv("AI_PRICE_PER_M_OUTPUT", "0") or 0)

if not SECRET_KEY or len(SECRET_KEY) < 32:
    raise RuntimeError(
        "SECRET_KEY is missing or too short in .env. "
        "Generate one with:  python -c \"import secrets; print(secrets.token_urlsafe(48))\""
    )

if CHECKER_MODE not in ("sample", "ai"):
    raise RuntimeError('CHECKER_MODE in .env must be "sample" or "ai".')

# Stop at startup (with a clear message) instead of failing on every check later.
if CHECKER_MODE == "ai" and not GEMINI_API_KEY:
    raise RuntimeError(
        "CHECKER_MODE=ai but GEMINI_API_KEY is empty. Put your Gemini API key in the .env file "
        "next to the app/ folder (the one with DB_HOST), not in app/routers/.env."
    )
