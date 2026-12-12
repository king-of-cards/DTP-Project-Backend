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
    approved_by: PersonOut | None = None  # who approved it (null when not approved)
    # True when it was approved with accepted corrections (the corrected image is what prints)
    approved_with_corrections: bool = False
    # True when the latest check has text and no open issues, and the job isn't approved yet
    ready_to_approve: bool = False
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
    accepted_ids: list[str] = []  # issues fixed by applying the suggestion (never also ignored)
    # Who ignored / accepted what, and when: entries are {at, by, byName, ignored|accepted,
    # unignored|unaccepted, reason}, oldest first. Stored camelCase, returned as is.
    ignore_log: list[dict] = []
    accept_log: list[dict] = []
    checked_by: PersonOut
    checked_at: datetime
    image_url: str
    image_width: int | None = None  # pixels, as the browser shows the card (null for older checks)
    image_height: int | None = None
    # The card with the accepted corrections applied (null when none is saved)
    corrected_image_url: str | None = None
    corrected_by: PersonOut | None = None
    corrected_at: datetime | None = None
    corrected_render_version: int | None = None  # renderer version that drew it (null = none saved / not given)
    # How the AI did this check (null for checks made before this was recorded)
    model_used: str | None = None
    used_fallback: bool | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None  # includes the model's thinking tokens
    duration_ms: int | None = None
    job: JobOut


class IgnoredIn(In):
    ignored_ids: list[str] = Field(max_length=500)
    reason: str | None = Field(default=None, max_length=500)  # optional: why they were ignored


class AcceptedIn(In):
    accepted_ids: list[str] = Field(max_length=500)
    reason: str | None = Field(default=None, max_length=500)  # optional note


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


# ----- KPIs. "In the period" = between midnight IST on start and midnight IST after end.
# Percentages are 0-100 and null when there is nothing to divide by.

class JobKpis(Out):
    created: int = 0  # jobs created in the period
    pending: int = 0  # right now (same as the job list's "pending" filter)
    in_progress: int = 0  # right now
    approved: int = 0  # approved in the period


class CheckKpis(Out):
    total: int = 0  # checks that finished in the period, re-checks included
    failed: int = 0  # checks that didn't finish in the period
    failed_by_reason: dict[str, int] = {}  # e.g. {"busy": 2, "credits": 1}
    avg_checks_per_job: float = 0.0  # total / jobs checked in the period


class IssueKpis(Out):
    found: int = 0  # issues in every check of the period (open + ignored)
    by_category: dict[str, int] = {}  # spelling, grammar, punctuation, detail
    by_language: dict[str, int] = {}  # from the script of the wrong text; adds up to found
    # issues of earlier checks gone from the check a job was approved on, plus the issues
    # accepted on that check (each mistake counted once)
    fixed: int = 0
    ignored: int = 0  # of found, marked ignored (false alarms)
    accepted: int = 0  # of found, fixed by accepting the AI's correction
    ignore_rate: float | None = None  # ignored / found, %
    open_now: int = 0  # open issues on the latest check of every unapproved job (= job list sum)


class QualityKpis(Out):
    # approved in period whose first check had no real mistakes (only false alarms, i.e. ignored), %.
    # Accepted corrections count as mistakes: that card wasn't right the first time.
    first_time_right_pct: float | None = None
    approved_with_ignored: int = 0  # approved in period with ignored issues on the approved check
    approved_with_corrections: int = 0  # approved in period with accepted corrections


class SpeedKpis(Out):
    avg_minutes_first_check_to_approval: float | None = None  # jobs approved in the period


class AiKpis(Out):
    checks_main_model: int = 0
    checks_backup_model: int = 0
    input_tokens: int = 0  # checks + failed checks of the period
    output_tokens: int = 0  # includes the model's thinking tokens (billed as output)
    est_cost: float = 0.0  # from AI_PRICE_PER_M_INPUT / AI_PRICE_PER_M_OUTPUT (0 when not set)


class OperatorKpis(Out):
    operator_id: int
    name: str
    checks: int = 0
    approved: int = 0
    issues_found: int = 0
    ignored: int = 0
    ignore_rate: float | None = None  # %
    avg_minutes_to_approval: float | None = None  # first check -> approval


class DailyKpis(Out):
    date: date  # IST day
    checks: int = 0
    approved: int = 0
    issues_found: int = 0


class DashboardOut(Out):
    start: date  # first day of the period (India time)
    end: date  # last day of the period, included
    viewing: PersonOut | None  # the operator whose dashboard this is (None = admin's own)
    counts: StatusCounts  # where the jobs stand right now
    period: PeriodStats
    operators: list[OperatorStats]  # admin's own dashboard only
    # KPIs (see the classes above for exact definitions)
    jobs: JobKpis
    checks: CheckKpis
    issues: IssueKpis
    quality: QualityKpis
    speed: SpeedKpis
    ai: AiKpis
    per_operator: list[OperatorKpis]
    daily: list[DailyKpis]
