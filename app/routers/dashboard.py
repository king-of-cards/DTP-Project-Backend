"""Numbers for the dashboards.

  GET /api/dashboard                                  today, for whoever is logged in
  GET /api/dashboard?start=2026-12-01&end=2026-12-07  a date range (India time, both days included)
  GET /api/dashboard?operatorId=5                     admin only: that operator's dashboard
"""

from datetime import date, datetime

from fastapi import APIRouter, HTTPException, Query, status
from sqlmodel import func, select

from app.deps import CurrentUser, SessionDep
from app.models import Check, Job, User
from app.schemas import DashboardOut, OperatorStats, PeriodStats, PersonOut, StatusCounts
from app.services.dates import today_ist, utc_range
from app.services.views import visible_issue_count

router = APIRouter(prefix="/api/dashboard", tags=["dashboard"])

MAX_DAYS = 366


def _counts(rows) -> StatusCounts:
    c = StatusCounts()
    for status_, n in rows:
        setattr(c, status_, n)
        c.total += n
    return c


def period_stats(session, begin: datetime, finish: datetime, operator_id: int | None) -> dict[int, PeriodStats]:
    """Period numbers per operator (key = the job's operator). Sum them for a total."""
    stats: dict[int, PeriodStats] = {}

    def of(op: int) -> PeriodStats:
        return stats.setdefault(op, PeriodStats())

    only = [Job.assigned_to == operator_id] if operator_id else []

    # Each card's first check: the lowest check id per job.
    first_ids = select(func.min(Check.id)).group_by(Check.job_id)
    first_checks = session.exec(
        select(Check, Job.assigned_to)
        .join(Job, Job.id == Check.job_id)
        .where(Check.id.in_(first_ids), Check.created_at >= begin, Check.created_at < finish, *only)
    ).all()
    for check, op in first_checks:
        s = of(op)
        mistakes = visible_issue_count(check)
        s.cards_checked += 1
        s.mistakes_found += mistakes
        if mistakes == 0:
            s.no_errors += 1
        else:
            s.with_mistakes += 1

    for op, n in session.exec(
        select(Job.assigned_to, func.count(Check.id))
        .join(Job, Job.id == Check.job_id)
        .where(Check.created_at >= begin, Check.created_at < finish, *only)
        .group_by(Job.assigned_to)
    ).all():
        of(op).checks_run = n

    for op, n in session.exec(
        select(Job.assigned_to, func.count(Job.id))
        .where(Job.approved_at >= begin, Job.approved_at < finish, *only)
        .group_by(Job.assigned_to)
    ).all():
        of(op).approved = n

    return stats


def total(parts) -> PeriodStats:
    t = PeriodStats()
    for p in parts:
        for field in PeriodStats.model_fields:
            setattr(t, field, getattr(t, field) + getattr(p, field))
    return t


@router.get("", response_model=DashboardOut)
def dashboard(
    user: CurrentUser,
    session: SessionDep,
    start: date | None = None,
    end: date | None = None,
    operator_id: int | None = Query(default=None, alias="operatorId"),
):
    # 1. The period. Default: today.
    start = start or today_ist()
    end = end or start
    if end < start:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="The end date is before the start date.")
    if (end - start).days >= MAX_DAYS:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="Choose a period of one year or less.")
    begin, finish = utc_range(start, end)

    # 2. Whose numbers. An operator always sees their own; the admin sees everyone's,
    #    or one operator's when operatorId is given.
    viewing: User | None = None
    if user.role != "admin":
        viewing = user
    elif operator_id is not None:
        viewing = session.get(User, operator_id)
        if not viewing:
            raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Operator not found.")
    scope_id = viewing.id if viewing else None
    only = [Job.assigned_to == scope_id] if scope_id else []

    # 3. Where jobs stand right now (not limited to the period).
    counts = _counts(session.exec(select(Job.status, func.count(Job.id)).where(*only).group_by(Job.status)).all())
    per_op = period_stats(session, begin, finish, scope_id)

    # 4. The admin's own dashboard also gets a row per operator.
    operators: list[OperatorStats] = []
    if user.role == "admin" and viewing is None:
        per_status: dict[int, list] = {}
        for assignee, status_, n in session.exec(
            select(Job.assigned_to, Job.status, func.count(Job.id)).group_by(Job.assigned_to, Job.status)
        ).all():
            per_status.setdefault(assignee, []).append((status_, n))
        for person in session.exec(select(User).order_by(User.is_active.desc(), User.full_name)).all():
            if person.role != "operator" and person.id not in per_status and person.id not in per_op:
                continue  # skip admins who have no jobs of their own
            operators.append(
                OperatorStats(
                    operator=PersonOut.model_validate(person),
                    is_active=person.is_active,
                    counts=_counts(per_status.get(person.id, [])),
                    period=per_op.get(person.id, PeriodStats()),
                )
            )

    return DashboardOut(
        start=start,
        end=end,
        viewing=PersonOut.model_validate(viewing) if viewing and user.role == "admin" else None,
        counts=counts,
        period=total(per_op.values()),
        operators=operators,
    )
