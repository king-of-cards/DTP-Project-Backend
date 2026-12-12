"""Numbers for the dashboards.

  GET /api/dashboard                                  today, for whoever is logged in
  GET /api/dashboard?start=2026-12-01&end=2026-12-07  a date range (India time, both days included)
  GET /api/dashboard?operatorId=5                     admin only: that operator's dashboard

Each answer is kept for CACHE_SECONDS per (user, period, operatorId): opening the dashboard
again, or several tabs, doesn't redo the work. Numbers can be up to that many seconds old.
"""

import time
from datetime import date

from fastapi import APIRouter, HTTPException, Query, status
from sqlmodel import select

from app.deps import CurrentUser, SessionDep
from app.models import User
from app.schemas import DashboardOut, OperatorStats, PeriodStats, PersonOut, StatusCounts
from app.services import kpis
from app.services.dates import today_ist, utc_range

router = APIRouter(prefix="/api/dashboard", tags=["dashboard"])

MAX_DAYS = 366
CACHE_SECONDS = 30
_CACHE_MAX = 500  # answers kept at most (each is a few KB)
_cache: dict[tuple, tuple[float, DashboardOut]] = {}  # key -> (time saved, answer)


def _counts(rows) -> StatusCounts:
    c = StatusCounts()
    for status_, n in rows:  # may hold the same status several times (one row per operator)
        setattr(c, status_, getattr(c, status_) + n)
        c.total += n
    return c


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

    key = (user.id, user.role, start, end, operator_id)
    now = time.monotonic()
    hit = _cache.get(key)
    if hit and now - hit[0] < CACHE_SECONDS:
        return hit[1]
    answer = _dashboard(user, session, start, end, operator_id)
    if len(_cache) >= _CACHE_MAX:  # drop expired answers, then the oldest if still full
        for k in [k for k, (saved, _) in _cache.items() if now - saved >= CACHE_SECONDS]:
            del _cache[k]
        while len(_cache) >= _CACHE_MAX:
            del _cache[next(iter(_cache))]
    _cache[key] = (now, answer)
    return answer


def _dashboard(user: User, session, start: date, end: date, operator_id: int | None) -> DashboardOut:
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

    # 3. Load the period once (a few lean queries); every number below comes from it.
    data = kpis.load(session, begin, finish, scope_id)
    per_status: dict[int, list] = {}  # operator -> [(status, jobs)]: where their jobs stand right now
    for assignee, status_, n, _ in data.status_rows:
        per_status.setdefault(assignee, []).append((status_, n))
    counts = _counts([pair for pairs in per_status.values() for pair in pairs])
    per_op = kpis.period_stats(data)

    # 4. The admin's own dashboard also gets a row per operator.
    operators: list[OperatorStats] = []
    listed: list[User] = [viewing] if viewing else []  # the people in perOperator
    if user.role == "admin" and viewing is None:
        for person in session.exec(select(User).order_by(User.is_active.desc(), User.full_name)).all():
            if person.role != "operator" and person.id not in per_status and person.id not in per_op:
                continue  # skip admins who have no jobs of their own
            listed.append(person)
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
        # 5. KPIs, with the same scope: an operator sees only their own numbers.
        **kpis.compute(data, start, end, listed),
    )
