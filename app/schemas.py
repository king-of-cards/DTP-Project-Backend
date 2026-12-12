"""The shapes of data going in and out of the API.

Models in models.py are database rows. These are what the frontend sends
and receives. Keeping them separate means password_hash is never sent out.
"""

from datetime import date, datetime, timezone
from typing import Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_serializer
from pydantic.alias_generators import to_camel

Role = Literal["admin", "operator"]
Status = Literal["pending", "in_progress", "approved"]


class Out(BaseModel):
    """Base for everything we send out: camelCase names, UTC times with a Z."""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, from_attributes=True)

    @field_serializer("*", when_used="json", check_fields=False)
    def _times(self, value):
        if isinstance(value, datetime):
            if value.tzinfo is None:  # times read from MySQL come back without a zone; they are UTC
                value = value.replace(tzinfo=timezone.utc)
            return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
        return value


class In(BaseModel):
    """Base for everything we receive: accepts camelCase or snake_case."""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)


# ---------- Auth ----------

class LoginIn(In):
    email: EmailStr
    password: str = Field(min_length=1, max_length=64)


class UserOut(Out):
    id: int
    email: str
    full_name: str
    role: Role
    is_active: bool
    created_at: datetime


class LoginOut(Out):
    access_token: str
    token_type: str = "bearer"
    user: UserOut


class ChangePasswordIn(In):
    current_password: str = Field(min_length=1, max_length=64)
    new_password: str = Field(min_length=8, max_length=64)


# ---------- Users (admin) ----------

class UserCreateIn(In):
    email: EmailStr
    full_name: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=8, max_length=64)
    role: Role = "operator"


class UserUpdateIn(In):
    full_name: str | None = Field(default=None, min_length=1, max_length=100)
    role: Role | None = None
    is_active: bool | None = None


class ResetPasswordIn(In):
    new_password: str = Field(min_length=8, max_length=64)


# ---------- Jobs ----------

class JobCreateIn(In):
    order_no: str = Field(min_length=1, max_length=50)
    customer_name: str = Field(min_length=1, max_length=150)
    notes: str | None = Field(default=None, max_length=2000)
    # Admin picks an operator. Operators leave this empty (it becomes themselves).
    assigned_to: int | None = None


class JobUpdateIn(In):
    status: Status | None = None
    notes: str | None = Field(default=None, max_length=2000)
    assigned_to: int | None = None  # admin only


class PersonOut(Out):
    id: int
    full_name: str
    email: str


class CheckSummaryOut(Out):
    id: int
    file_name: str
    issue_count: int
    checked_by: PersonOut
    checked_at: datetime
    image_url: str


class JobOut(Out):
    id: int
    order_no: str
    customer_name: str
    notes: str | None
    status: Status
    assigned_to: PersonOut
    created_by: PersonOut
    created_at: datetime
    updated_at: datetime
    approved_at: datetime | None
    check_count: int
    last_issue_count: int | None
    thumb_url: str | None  # latest card image, for list thumbnails


class JobDetailOut(JobOut):
    checks: list[CheckSummaryOut]


# ---------- Checks ----------
# These match CheckResult and Issue in the frontend's src/lib/types.ts.

class BoxOut(Out):
    """A rectangle as fractions (0 to 1) of the page image's width and height, from the top-left."""

    x: float
    y: float
    w: float
    h: float


class IssueOut(Out):
    id: str
    category: Literal["spelling", "grammar", "punctuation", "detail"]
    # null when the issue couldn't be placed on the text (then unplaced is true)
    line: int | None
    start: int | None
    end: int | None
    original: str
    suggestion: str
    explanation: str
    unplaced: bool = False  # true = listed, but not underlined on the card text
    # Where the wrong text is on the card image (null when the AI couldn't say, or for older checks)
    page: int | None = None  # page of a PDF, from 0 (always 0 for an image)
    box: BoxOut | None = None
    text_color: str | None = None  # "#rrggbb" of the printed text


class CheckOut(Out):
    id: int
    job_id: int
    file_name: str
    languages: list[str]
    ocr_confidence: float
    lines: list[str]
    issues: list[IssueOut]
    ignored_ids: list[str]
    checked_by: PersonOut
    checked_at: datetime
    image_url: str
    image_width: int | None = None  # pixels, as the browser shows the card (null for older checks)
    image_height: int | None = None
    job: JobOut


class IgnoredIn(In):
    ignored_ids: list[str] = Field(max_length=500)
    reason: str | None = Field(default=None, max_length=500)  # optional: why they were ignored


# ---------- Dashboard ----------

class StatusCounts(Out):
    pending: int = 0
    in_progress: int = 0
    approved: int = 0
    total: int = 0


class PeriodStats(Out):
    """Work done in the chosen period (Today, 7 days, 30 days or a custom range).

    Mistake numbers use each card's FIRST check, so a card checked three times
    counts once. That shows how many cards came from DTP with mistakes.
    """

    cards_checked: int = 0  # cards whose first check happened in the period
    no_errors: int = 0  # ...of those, how many had no mistakes
    with_mistakes: int = 0  # ...and how many had at least one
    mistakes_found: int = 0  # total mistakes on those first checks (false alarms not counted)
    checks_run: int = 0  # every check run in the period, re-checks included
    approved: int = 0  # cards approved for print in the period


class OperatorStats(Out):
    operator: PersonOut
    is_active: bool
    counts: StatusCounts  # where their jobs stand right now
    period: PeriodStats


class DashboardOut(Out):
    start: date  # first day of the period (India time)
    end: date  # last day of the period, included
    viewing: PersonOut | None  # the operator whose dashboard this is (None = admin's own)
    counts: StatusCounts  # where the jobs stand right now
    period: PeriodStats
    operators: list[OperatorStats]  # admin's own dashboard only
