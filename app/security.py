"""Passwords and login tokens."""

from datetime import datetime, timedelta, timezone

import bcrypt
import jwt

from app import config

ALGORITHM = "HS256"


# ---------- Passwords ----------
# We never store a real password. bcrypt turns it into a scrambled "hash".
# At login we hash what was typed and compare. The hash can't be turned back.

def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("utf-8"))
    except ValueError:
        return False


# A hash of a random string, used to keep login timing the same when the email
# doesn't exist. Without it, an attacker could time responses to find real emails.
DUMMY_HASH = hash_password("not-a-real-password-just-for-timing")


# ---------- Login tokens (JWT) ----------
# After login, the browser gets a token. It sends it with every request.
# The token says "user 5, valid until 9 pm", signed with SECRET_KEY so it
# can't be faked or edited.

def create_token(user_id: int) -> str:
    now = datetime.now(timezone.utc)
    payload = {"sub": str(user_id), "iat": now, "exp": now + timedelta(hours=config.TOKEN_HOURS)}
    return jwt.encode(payload, config.SECRET_KEY, algorithm=ALGORITHM)


def create_image_sig(check_id: int, kind: str = "original") -> str:
    """A signed pass for ONE card image, valid for 1 to 2 hours.

    Needed because an <img> tag can't send the login token. The pass only opens
    this one image, so it's harmless if it ends up in a browser's history.
    The expiry is rounded to the hour, so the link stays the same for a while and
    the browser can reuse the cached image instead of downloading it again.
    `kind` ("original" or "corrected") is signed too, so one image's pass can't open the other.
    """
    now = int(datetime.now(timezone.utc).timestamp())
    exp = (now // 3600 + 2) * 3600
    payload = {"img": check_id, "exp": exp}
    if kind != "original":
        payload["kind"] = kind
    return jwt.encode(payload, config.SECRET_KEY, algorithm=ALGORITHM)


def read_image_sig(sig: str, kind: str = "original") -> int | None:
    """Returns the check id a valid image pass of this kind is for, or None."""
    try:
        data = jwt.decode(sig, config.SECRET_KEY, algorithms=[ALGORITHM])
        if data.get("kind", "original") != kind:
            return None
        return int(data["img"])
    except (jwt.PyJWTError, KeyError, ValueError, TypeError):
        return None


def image_url(check_id: int) -> str:
    return f"/api/checks/{check_id}/image?sig={create_image_sig(check_id)}"


def corrected_image_url(check_id: int, image_key: str) -> str:
    """Link to the corrected card image. `v` comes from the stored file's unique name, so it
    changes every time the image is replaced and the browser never shows a cached older version."""
    v = image_key.rsplit("/", 1)[-1].split(".", 1)[0][:12]
    return f"/api/checks/{check_id}/corrected-image?sig={create_image_sig(check_id, 'corrected')}&v={v}"


def read_token(token: str) -> int | None:
    """Returns the user id inside a valid token, or None if it's fake or expired."""
    try:
        payload = jwt.decode(token, config.SECRET_KEY, algorithms=[ALGORITHM])
        if "img" in payload:  # an image pass is not a login
            return None
        return int(payload["sub"])
    except (jwt.PyJWTError, KeyError, ValueError):
        return None
