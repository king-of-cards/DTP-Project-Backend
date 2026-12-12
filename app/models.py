"""Python classes that mirror the three tables in card_content_checker.

The tables already exist on RDS (see sql/schema.sql). These classes only
describe them so Python can read and write rows.
"""

from datetime import datetime, timezone

from sqlalchemy import JSON, Column, Index, Text
from sqlmodel import Field, SQLModel


def utcnow() -> datetime:
    """Current time in UTC. The database stores every time in UTC."""
    return datetime.now(timezone.utc)


class User(SQLModel, table=True):
    __tablename__ = "users"

    id: int | None = Field(default=None, primary_key=True)
    email: str = Field(max_length=255, unique=True, index=True)
    password_hash: str = Field(max_length=255)
    full_name: str = Field(default="", max_length=100)
    role: str = Field(default="operator", max_length=20)  # "admin" or "operator"
    is_active: bool = Field(default=True)
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class Job(SQLModel, table=True):
    __tablename__ = "jobs"
    # The same indexes as sql/schema.sql (so test databases made from these classes get them too)
    __table_args__ = (
        Index("idx_jobs_created", "created_at"),
        Index("idx_jobs_assigned_created", "assigned_to", "created_at"),
        Index("idx_jobs_updated", "updated_at"),
        Index("idx_jobs_approved", "approved_at"),
    )

    id: int | None = Field(default=None, primary_key=True)
    order_no: str = Field(max_length=50)
    customer_name: str = Field(max_length=150)
    notes: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    status: str = Field(default="pending", max_length=20)  # pending / in_progress / approved
    assigned_to: int = Field(foreign_key="users.id", index=True)
    created_by: int = Field(foreign_key="users.id")
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)
    approved_at: datetime | None = None
    approved_by: int | None = Field(default=None, foreign_key="users.id")
    # True when the approved check had accepted corrections (the corrected image went to print)
    approved_with_corrections: bool = Field(default=False)


class Check(SQLModel, table=True):
    __tablename__ = "checks"

    id: int | None = Field(default=None, primary_key=True)
    job_id: int = Field(foreign_key="jobs.id", index=True)
    user_id: int = Field(foreign_key="users.id")
    file_name: str = Field(max_length=255)
    image_key: str = Field(max_length=500)
    # The card's size in pixels as shown in the browser (NULL for checks made before this existed)
    image_width: int | None = None
    image_height: int | None = None
    # The card with the accepted corrections applied, rendered by the frontend (NULL = none saved)
    corrected_image_key: str | None = Field(default=None, max_length=500)
    corrected_by: int | None = Field(default=None, foreign_key="users.id")
    corrected_at: datetime | None = None
    # The frontend's renderer version that drew the corrected image (NULL = not given)
    corrected_render_version: int | None = None
    languages: list[str] = Field(sa_column=Column(JSON, nullable=False))
    ocr_confidence: float
    text_lines: list[str] = Field(sa_column=Column(JSON, nullable=False))
    issues: list[dict] = Field(sa_column=Column(JSON, nullable=False))
    ignored_ids: list[str] = Field(sa_column=Column(JSON, nullable=False))
    # Who marked or unmarked issues as ignored, when, and why. Newest last. NULL = never changed.
    # Each entry: {"at", "by", "byName", "ignored": [ids], "unignored": [ids], "reason"}
    ignore_log: list[dict] | None = Field(default=None, sa_column=Column(JSON, nullable=True))
    # Issues fixed by applying the AI's suggestion (NULL = none). Never also in ignored_ids.
    accepted_ids: list[str] | None = Field(default=None, sa_column=Column(JSON, nullable=True))
    # Who accepted or unaccepted which issues, when, and why. Newest last. Same style as ignore_log:
    # {"at", "by", "byName", "accepted": [ids], "unaccepted": [ids], "reason", "correctedImageCleared"}
    accept_log: list[dict] | None = Field(default=None, sa_column=Column(JSON, nullable=True))
    # How the AI did this check (NULL for checks made before these existed)
    model_used: str | None = Field(default=None, max_length=100)  # "sample" in CHECKER_MODE=sample
    used_fallback: bool | None = None  # True = the main model failed and a backup answered
    input_tokens: int | None = None  # summed over every AI call of this check, retries included
    output_tokens: int | None = None  # includes the model's thinking tokens (billed as output)
    duration_ms: int | None = None  # the whole check: preparing the image, AI, reading the answer
    created_at: datetime = Field(default_factory=utcnow)


class CheckFailure(SQLModel, table=True):
    """One row per check that didn't finish, so failures can be counted by reason."""

    __tablename__ = "check_failures"

    id: int | None = Field(default=None, primary_key=True)
    job_id: int = Field(foreign_key="jobs.id", index=True)
    user_id: int = Field(foreign_key="users.id")
    # Short code: credits, key, model, busy, timeout, connection, bad_request, bad_answer,
    # no_text, bad_file, pdf_unavailable, error (AI service error) or server_error (our bug)
    reason: str = Field(max_length=30)
    message: str = Field(default="", max_length=500)  # what the operator was shown
    model_used: str | None = Field(default=None, max_length=100)  # last model tried
    input_tokens: int | None = None
    output_tokens: int | None = None
    duration_ms: int | None = None
    created_at: datetime = Field(default_factory=utcnow)
