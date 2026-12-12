"""Python classes that mirror the three tables in card_content_checker.

The tables already exist on RDS (see sql/schema.sql). These classes only
describe them so Python can read and write rows.
"""

from datetime import datetime, timezone

from sqlalchemy import JSON, Column, Text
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
    languages: list[str] = Field(sa_column=Column(JSON, nullable=False))
    ocr_confidence: float
    text_lines: list[str] = Field(sa_column=Column(JSON, nullable=False))
    issues: list[dict] = Field(sa_column=Column(JSON, nullable=False))
    ignored_ids: list[str] = Field(sa_column=Column(JSON, nullable=False))
    # Who marked or unmarked issues as ignored, when, and why. Newest last. NULL = never changed.
    # Each entry: {"at", "by", "byName", "ignored": [ids], "unignored": [ids], "reason"}
    ignore_log: list[dict] | None = Field(default=None, sa_column=Column(JSON, nullable=True))
    created_at: datetime = Field(default_factory=utcnow)
