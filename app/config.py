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

# Any OpenAI-style API works. For Gemini direct from Google:
#   QWEN_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai/
#   QWEN_MODEL=gemini-2.5-pro
# (The names start with QWEN_ because Qwen was the first plan. They work for any model.)
QWEN_API_KEY = os.getenv("QWEN_API_KEY", "").strip()
QWEN_BASE_URL = os.getenv("QWEN_BASE_URL", "https://generativelanguage.googleapis.com/v1beta/openai/").strip()
QWEN_MODEL = os.getenv("QWEN_MODEL", "gemini-2.5-pro").strip()
# Backup models, tried in order when the main one is busy, too slow or down.
QWEN_FALLBACK_MODELS = [m.strip() for m in os.getenv("QWEN_FALLBACK_MODELS", "").split(",") if m.strip()]

# Give up on one AI call after this many seconds, so a check can never hang forever.
AI_TIMEOUT_SECONDS = int(os.getenv("AI_TIMEOUT_SECONDS", "90"))
# How hard the model "thinks" before answering: low (fastest), medium or high.
# Leave empty to use the model's own default.
AI_REASONING_EFFORT = os.getenv("AI_REASONING_EFFORT", "low").strip().lower()
# PDFs: how many pages to send at most (a card is usually 1-2 pages).
AI_MAX_PDF_PAGES = int(os.getenv("AI_MAX_PDF_PAGES", "4"))

if not SECRET_KEY or len(SECRET_KEY) < 32:
    raise RuntimeError(
        "SECRET_KEY is missing or too short in .env. "
        "Generate one with:  python -c \"import secrets; print(secrets.token_urlsafe(48))\""
    )

if CHECKER_MODE not in ("sample", "ai"):
    raise RuntimeError('CHECKER_MODE in .env must be "sample" or "ai".')

# Stop at startup (with a clear message) instead of failing on every check later.
if CHECKER_MODE == "ai" and not QWEN_API_KEY:
    raise RuntimeError(
        "CHECKER_MODE=ai but QWEN_API_KEY is empty. Put your Gemini API key in the .env file "
        "next to the app/ folder (the one with DB_HOST), not in app/routers/.env."
    )
