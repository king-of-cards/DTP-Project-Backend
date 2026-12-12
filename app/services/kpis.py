"""Dashboard KPIs for a period (India time), for everyone or one operator.

Definitions (also in the API schema comments):
  - "In the period" = the event's time (job created, check run, job approved, failure) falls
    between midnight IST on `start` and midnight IST after `end`.
  - A job belongs to the operator it is assigned to.
  - "Open" issue = not ignored and not accepted (views.visible_issue_count), the same rule as
    the job list, the job page and the approval guard.
  - A "real mistake" = not ignored (accepted corrections were real mistakes that got fixed).
  - An issue's language comes from the script of its wrong text (Kannada letters = Kannada,
    Latin letters = English, ...), so the languages add up to `found`.

How it's loaded (load()): counts are done in SQL; only the period's checks are read (and only
the columns needed: never the transcription or the logs), plus the checks of jobs approved in
the period and the latest check of each unapproved job. Issues are counted in Python, because
they're inside a JSON column. 5-6 database trips for the whole dashboard, whatever the range.
"""

from __future__ import annotations

import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import and_, case
from sqlalchemy.orm import aliased
from sqlmodel import Session, func, select

from app import config
from app.models import Check, CheckFailure, Job, User
from app.schemas import (
    AiKpis, CheckKpis, DailyKpis, IssueKpis, JobKpis, OperatorKpis, PeriodStats, QualityKpis, SpeedKpis,
)
from app.services.checker import CATEGORIES
from app.services.dates import IST
from app.services.views import real_mistake_count, visible_issue_count

# Unicode blocks of the card languages, to tell an issue's language from its text.
_SCRIPTS = [
    ("Kannada", 0x0C80, 0x0CFF),
    ("Telugu", 0x0C00, 0x0C7F),
    ("Tamil", 0x0B80, 0x0BFF),
    ("Hindi", 0x0900, 0x097F),  # Devanagari
]


def _utc(dt: datetime) -> datetime:
    """Times come back from MySQL without a zone; they are UTC."""
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt


def _ist_day(dt: datetime) -> date:
    return _utc(dt).astimezone(IST).date()


def _pct(part: int, whole: int) -> float | None:
    return round(100 * part / whole, 1) if whole else None


def _issue_language(issue: dict, check_languages: list[str]) -> str:
    """The language of an issue's wrong text, from its letters. Numbers and symbols only
    (e.g. "10.30"): the card's language if it has just one, else "Other"."""
    counts: Counter = Counter()
    for ch in str(issue.get("original", "")):
        code = ord(ch)
        for name, lo, hi in _SCRIPTS:
            if lo <= code <= hi:
                counts[name] += 1
                break
        else:
            if ch.isalpha() and unicodedata.name(ch, "").startswith("LATIN"):
                counts["English"] += 1
    if counts:
        return counts.most_common(1)[0][0]
    return check_languages[0] if len(check_languages) == 1 else "Other"


def _issue_key(issue: dict) -> tuple[str, str]:
    """Identity of a mistake across checks of the same job: what was wrong, and the fix."""
    def norm(s: object) -> str:
        return " ".join(unicodedata.normalize("NFC", str(s or "")).split()).casefold()
    return norm(issue.get("original")), norm(issue.get("suggestion"))


def _ignored(check) -> set[str]:
    known = {i.get("id") for i in check.issues}
    return {i for i in (check.ignored_ids or []) if i in known}


def _accepted(check) -> set[str]:
    known = {i.get("id") for i in check.issues}
    return {i for i in (check.accepted_ids or []) if i in known}


# The check columns the dashboard needs: never text_lines or the logs (big, unused here).
_CHECK_COLS = (Check.id, Check.job_id, Check.created_at, Check.issues, Check.ignored_ids, Check.accepted_ids)


@dataclass
class PeriodData:
    """Everything the dashboard needs for one period and scope, loaded in 5-6 trips."""

    # (operator, status, jobs, jobs created in the period): where jobs stand now, per operator
    status_rows: list
    # jobs with approved_at in the period (any status, as the period stats always counted them)
    approved_rows: list[Job]
    # checks run in the period, oldest first: _CHECK_COLS + languages, AI fields, assigned_to,
    # is_first (= the job's first check)
    checks: list
    # job id -> all its checks (oldest first), for the jobs approved in the period
    checks_of_approved: dict[int, list]
    # failed checks of the period: (reason, count, input tokens, output tokens)
    failures: list
    # open issues on the latest check of every unapproved job
    open_now: int


def load(session: Session, begin: datetime, finish: datetime, scope_id: int | None) -> PeriodData:
    """`scope_id` = one operator, None = everyone."""
    only = [Job.assigned_to == scope_id] if scope_id else []

    # 1. Jobs per operator and status, and how many were created in the period (SQL counts)
    status_rows = session.exec(
        select(Job.assigned_to, Job.status, func.count(Job.id),
               func.sum(case((and_(Job.created_at >= begin, Job.created_at < finish), 1), else_=0)))
        .where(*only).group_by(Job.assigned_to, Job.status)
    ).all()

    # 2. Jobs approved in the period
    approved_rows = list(session.exec(
        select(Job).where(Job.approved_at >= begin, Job.approved_at < finish, *only)
    ).all())

    # 3. Checks run in the period, each marked whether it was its job's first check
    earlier = aliased(Check)
    first_id = select(func.min(earlier.id)).where(earlier.job_id == Check.job_id).scalar_subquery()
    checks = session.exec(
        select(*_CHECK_COLS, Check.languages, Check.model_used, Check.used_fallback,
               Check.input_tokens, Check.output_tokens, Job.assigned_to,
               (Check.id == first_id).label("is_first"))
        .join(Job, Job.id == Check.job_id)
        .where(Check.created_at >= begin, Check.created_at < finish, *only)
        .order_by(Check.id)
    ).all()

    # 4. Every check of the jobs approved in the period (for "fixed", first time right, speed)
    checks_of_approved: dict[int, list] = defaultdict(list)
    approved_ids = [j.id for j in approved_rows if j.status == "approved"]
    if approved_ids:
        for c in session.exec(select(*_CHECK_COLS).where(Check.job_id.in_(approved_ids)).order_by(Check.id)).all():
            checks_of_approved[c.job_id].append(c)

    # 5. Failed checks of the period, counted in SQL
    failures = session.exec(
        select(CheckFailure.reason, func.count(CheckFailure.id),
               func.coalesce(func.sum(CheckFailure.input_tokens), 0),
               func.coalesce(func.sum(CheckFailure.output_tokens), 0))
        .join(Job, Job.id == CheckFailure.job_id)
        .where(CheckFailure.created_at >= begin, CheckFailure.created_at < finish, *only)
        .group_by(CheckFailure.reason).order_by(func.count(CheckFailure.id).desc(), CheckFailure.reason)
    ).all()

    # 6. Open issues right now: the latest check of each unapproved job only (= the job list's numbers)
    latest = (
        select(func.max(Check.id).label("id")).join(Job, Job.id == Check.job_id)
        .where(Job.status != "approved", *only).group_by(Check.job_id).subquery()
    )
    open_now = sum(visible_issue_count(c) for c in session.exec(
        select(Check.issues, Check.ignored_ids, Check.accepted_ids).join(latest, Check.id == latest.c.id)
    ).all())

    return PeriodData(status_rows, approved_rows, checks, checks_of_approved, failures, open_now)


def period_stats(data: PeriodData) -> dict[int, PeriodStats]:
    """Period numbers per operator (key = the job's operator). Sum them for a total.
    Mistake numbers use each card's first check (see PeriodStats)."""
    stats: dict[int, PeriodStats] = {}

    def of(op: int) -> PeriodStats:
        return stats.setdefault(op, PeriodStats())

    for c in data.checks:
        s = of(c.assigned_to)
        s.checks_run += 1
        if c.is_first:
            mistakes = real_mistake_count(c)  # accepted corrections were mistakes too
            s.cards_checked += 1
            s.mistakes_found += mistakes
            if mistakes == 0:
                s.no_errors += 1
            else:
                s.with_mistakes += 1
    for j in data.approved_rows:
        of(j.assigned_to).approved += 1
    return stats


def compute(data: PeriodData, start: date, end: date, people: list[User]) -> dict:
    """All new dashboard sections. `people` = the operators to list in perOperator."""
    period_checks = data.checks
    approved_jobs = [j for j in data.approved_rows if j.status == "approved"]
    checks_of_approved = data.checks_of_approved

    # --- jobs ---
    status_now: Counter = Counter()
    created = 0
    for _, status, n, n_created in data.status_rows:
        status_now[status] += n
        created += int(n_created or 0)
    job_kpis = JobKpis(
        created=created,
        pending=status_now["pending"],
        in_progress=status_now["in_progress"],
        approved=len(approved_jobs),
    )

    # --- checks ---
    jobs_checked = {c.job_id for c in period_checks}
    failed = sum(n for _, n, _, _ in data.failures)
    check_kpis = CheckKpis(
        total=len(period_checks),
        failed=failed,
        failed_by_reason={reason: n for reason, n, _, _ in data.failures},
        avg_checks_per_job=round(len(period_checks) / len(jobs_checked), 2) if jobs_checked else 0.0,
    )

    # --- issues (every check run in the period) ---
    by_category = {c: 0 for c in CATEGORIES}
    by_language: Counter = Counter()
    found = ignored = accepted = 0
    for c in period_checks:
        skip, took = _ignored(c), _accepted(c)
        for issue in c.issues:
            found += 1
            ignored += issue.get("id") in skip
            accepted += issue.get("id") in took
            cat = issue.get("category")
            by_category[cat if cat in by_category else "detail"] += 1
            by_language[_issue_language(issue, c.languages or [])] += 1

    # fixed: real mistakes of a job's earlier checks that are gone from the check it was approved
    # on, plus the corrections accepted on that check (a mistake still there but accepted counts once)
    fixed = 0
    first_time_right = approved_with_ignored = approved_with_corrections = 0
    minutes_to_approval: dict[int, list[float]] = defaultdict(list)  # operator -> minutes
    for j in approved_jobs:
        checks = checks_of_approved.get(j.id, [])
        if not checks:
            continue
        final, first = checks[-1], checks[0]
        final_keys = {_issue_key(i) for i in final.issues}
        earlier: set = set()
        for c in checks[:-1]:
            skip = _ignored(c)
            earlier |= {_issue_key(i) for i in c.issues if i.get("id") not in skip}
        fixed += len(earlier - final_keys) + len(_accepted(final))
        # Right first time = the first check had no real mistakes (only ignored false alarms)
        first_time_right += real_mistake_count(first) == 0
        approved_with_ignored += bool(_ignored(final))
        approved_with_corrections += bool(j.approved_with_corrections)
        minutes = (_utc(j.approved_at) - _utc(first.created_at)).total_seconds() / 60
        minutes_to_approval[j.assigned_to].append(max(minutes, 0.0))

    open_now = data.open_now

    issue_kpis = IssueKpis(
        found=found, by_category=by_category, by_language=dict(by_language.most_common()),
        fixed=fixed, ignored=ignored, accepted=accepted, ignore_rate=_pct(ignored, found), open_now=open_now,
    )
    quality = QualityKpis(
        first_time_right_pct=_pct(first_time_right, len(approved_jobs)),
        approved_with_ignored=approved_with_ignored,
        approved_with_corrections=approved_with_corrections,
    )
    all_minutes = [m for ms in minutes_to_approval.values() for m in ms]
    speed = SpeedKpis(
        avg_minutes_first_check_to_approval=round(sum(all_minutes) / len(all_minutes), 1) if all_minutes else None,
    )

    # --- AI usage (checks and failed checks of the period) ---
    tokens_in = sum((c.input_tokens or 0) for c in period_checks) + sum(int(t or 0) for _, _, t, _ in data.failures)
    tokens_out = sum((c.output_tokens or 0) for c in period_checks) + sum(int(t or 0) for _, _, _, t in data.failures)
    ai = AiKpis(
        checks_main_model=sum(1 for c in period_checks if c.model_used and c.model_used != "sample" and not c.used_fallback),
        checks_backup_model=sum(1 for c in period_checks if c.used_fallback),
        input_tokens=tokens_in,
        output_tokens=tokens_out,
        est_cost=round(tokens_in / 1e6 * config.AI_PRICE_PER_M_INPUT + tokens_out / 1e6 * config.AI_PRICE_PER_M_OUTPUT, 4),
    )

    # --- per operator ---
    per: dict[int, dict] = defaultdict(lambda: {"checks": 0, "approved": 0, "found": 0, "ignored": 0})
    for c in period_checks:
        p = per[c.assigned_to]
        skip = _ignored(c)
        p["checks"] += 1
        p["found"] += len(c.issues)
        p["ignored"] += sum(1 for i in c.issues if i.get("id") in skip)
    for j in approved_jobs:
        per[j.assigned_to]["approved"] += 1
    per_operator = []
    for person in people:
        p = per.get(person.id, {"checks": 0, "approved": 0, "found": 0, "ignored": 0})
        ms = minutes_to_approval.get(person.id, [])
        per_operator.append(OperatorKpis(
            operator_id=person.id, name=person.full_name or person.email,
            checks=p["checks"], approved=p["approved"], issues_found=p["found"], ignored=p["ignored"],
            ignore_rate=_pct(p["ignored"], p["found"]),
            avg_minutes_to_approval=round(sum(ms) / len(ms), 1) if ms else None,
        ))

    # --- daily (every IST day of the period, for a chart) ---
    days = {start + timedelta(days=n): {"checks": 0, "approved": 0, "found": 0} for n in range((end - start).days + 1)}
    for c in period_checks:
        d = days.get(_ist_day(c.created_at))
        if d is not None:
            d["checks"] += 1
            d["found"] += len(c.issues)
    for j in approved_jobs:
        d = days.get(_ist_day(j.approved_at))
        if d is not None:
            d["approved"] += 1
    daily = [DailyKpis(date=day, checks=v["checks"], approved=v["approved"], issues_found=v["found"])
             for day, v in days.items()]

    return {
        "jobs": job_kpis, "checks": check_kpis, "issues": issue_kpis, "quality": quality,
        "speed": speed, "ai": ai, "per_operator": per_operator, "daily": daily,
    }
