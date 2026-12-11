"""Saving and loading card files (JPG, PNG or PDF).

For now images go into the uploads/ folder on this machine. When we deploy,
only this file changes (to save into an S3 bucket); nothing else in the app does.
"""

import uuid
from datetime import datetime, timezone
from pathlib import Path

from app import config

ALLOWED_TYPES = {"image/jpeg": "jpg", "image/png": "png", "application/pdf": "pdf"}


def detect_type(data: bytes) -> str | None:
    """Checks the file's first bytes, not just its name, so a renamed file can't sneak in."""
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"%PDF-"):
        return "application/pdf"
    return None


def save_image(data: bytes, content_type: str) -> str:
    """Saves the file and returns its key, e.g. 'checks/2026/12/3f2a....jpg'."""
    now = datetime.now(timezone.utc)
    key = f"checks/{now:%Y}/{now:%m}/{uuid.uuid4().hex}.{ALLOWED_TYPES[content_type]}"
    path = config.UPLOAD_DIR / key
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return key


def image_path(key: str) -> Path | None:
    """Turns a key back into a file path. Refuses anything outside the uploads folder."""
    path = (config.UPLOAD_DIR / key).resolve()
    if config.UPLOAD_DIR not in path.parents or not path.is_file():
        return None
    return path
