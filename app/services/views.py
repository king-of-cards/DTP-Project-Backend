"""Turns database rows into the shapes the frontend receives.

Done in bulk, and each person is loaded once per request: a list of 200 jobs takes
2 database trips (check counts + latest checks, then people), not 600.
"""

from collections.abc import Iterable

from sqlmodel import Session, func, select

from app.models import Check, Job, User
from app.security import corrected_image_url, image_url
from app.schemas import CheckOut, CheckSummaryOut, JobDetailOut, JobOut, PersonOut


def people(session: Session, ids: Iterable[int]) -> dict[int, PersonOut]:
    ids = set(ids)
    if not ids:
        return {}
    rows = session.exec(select(User).where(User.id.in_(ids))).all()
    return {u.id: PersonOut.model_validate(u) for u in rows}


def visible_issue_count(check: Check) -> int:
    """Open issues on a check: not ignored AND not accepted. THE "open issue" rule, used by
    the job list, the job page, the approval guard and the dashboard."""
    closed = set(check.ignored_ids or []) | set(check.accepted_ids or [])
    return sum(1 for i in check.issues if i.get("id") not in closed)


def real_mistake_count(check: Check) -> int:
    """Real mistakes on a check: every issue not ignored as a false alarm. Accepted
    corrections count: they were real mistakes, fixed by applying the suggestion."""
    ignored = set(check.ignored_ids or [])
    return sum(1 for i in check.issues if i.get("id") not in ignored)


def accepted_count(check: Check) -> int:
    """Accepted issues that really exist on the check."""
    known = {i.get("id") for i in check.issues}
    return sum(1 for i in (check.accepted_ids or []) if i in known)


def approval_blocker(latest: Check | None) -> str | None:
    """Why a job can't be approved yet, judged on its latest check; None = it can be.
    The approval guard shows this message; readyToApprove is "this is None"."""
    if latest is None:
        return "Run at least one check before approving."
    if not latest.text_lines:
        return ("The latest check read no text from the card, so it proves nothing. "
                "Upload a clearer file and check again before approving.")
    open_issues = visible_issue_count(latest)
    if open_issues:
        return (f"The latest check still has {open_issues} open "
                f"{'issue' if open_issues == 1 else 'issues'}. Fix the card and check again, "
                "or mark false alarms as ignored, before approving.")
    accepted = accepted_count(latest)
    if accepted and not latest.corrected_image_key:
        return (f"The latest check has {accepted} accepted "
                f"{'correction' if accepted == 1 else 'corrections'}. Save the corrected card image "
                "before approving, so the corrected version is what gets printed.")
    return None


def _job_people(jobs: Iterable[Job]) -> list[int]:
    return [i for j in jobs for i in (j.assigned_to, j.created_by, j.approved_by) if i]


def check_stats(session: Session, job_ids: list[int]) -> tuple[dict[int, int], dict[int, Check]]:
    """How many checks each job has, and its latest check (for "3 issues left"): one query."""
    if not job_ids:
        return {}, {}
    per_job = (
        select(Check.job_id, func.count(Check.id).label("n"), func.max(Check.id).label("latest_id"))
        .where(Check.job_id.in_(job_ids)).group_by(Check.job_id).subquery()
    )
    rows = session.exec(select(Check, per_job.c.n).join(per_job, Check.id == per_job.c.latest_id)).all()
    return {c.job_id: n for c, n in rows}, {c.job_id: c for c, _ in rows}


def jobs_out(session: Session, jobs: list[Job]) -> list[JobOut]:
    if not jobs:
        return []
    counts, latest = check_stats(session, [j.id for j in jobs])
    return _jobs_out(jobs, counts, latest, people(session, _job_people(jobs)))


def _jobs_out(jobs: list[Job], counts: dict[int, int], latest: dict[int, Check],
              who: dict[int, PersonOut]) -> list[JobOut]:
    """Builds the job rows from data already loaded (no database trips)."""
    return [
        JobOut(
            id=j.id,
            order_no=j.order_no,
            customer_name=j.customer_name,
            notes=j.notes,
            status=j.status,
            assigned_to=who[j.assigned_to],
            created_by=who[j.created_by],
            created_at=j.created_at,
            updated_at=j.updated_at,
            approved_at=j.approved_at,
            approved_by=who.get(j.approved_by) if j.approved_by else None,
            approved_with_corrections=bool(j.approved_with_corrections),
            ready_to_approve=j.status != "approved" and approval_blocker(latest.get(j.id)) is None,
            check_count=counts.get(j.id, 0),
            last_issue_count=visible_issue_count(latest[j.id]) if j.id in latest else None,
            thumb_url=image_url(latest[j.id].id) if j.id in latest else None,
        )
        for j in jobs
    ]


def job_detail_out(session: Session, job: Job) -> JobDetailOut:
    # All the job's checks give its check count and latest check too: 2 trips in all.
    checks = session.exec(select(Check).where(Check.job_id == job.id).order_by(Check.id.desc())).all()
    who = people(session, _job_people([job]) + [c.user_id for c in checks])
    base = _jobs_out([job], {job.id: len(checks)}, {job.id: checks[0]} if checks else {}, who)[0]
    return JobDetailOut(
        **base.model_dump(),
        checks=[
            CheckSummaryOut(
                id=c.id,
                file_name=c.file_name,
                issue_count=visible_issue_count(c),
                checked_by=who[c.user_id],
                checked_at=c.created_at,
                image_url=image_url(c.id),
            )
            for c in checks
        ],
    )


def check_out(session: Session, check: Check) -> CheckOut:
    job = session.get(Job, check.job_id)  # usually already loaded by the access check: no trip
    counts, latest = check_stats(session, [job.id])
    who = people(session, _job_people([job]) + [check.user_id] + ([check.corrected_by] if check.corrected_by else []))
    return CheckOut(
        id=check.id,
        job_id=check.job_id,
        file_name=check.file_name,
        languages=check.languages,
        ocr_confidence=check.ocr_confidence,
        lines=check.text_lines,
        issues=check.issues,
        ignored_ids=check.ignored_ids,
        accepted_ids=check.accepted_ids or [],
        ignore_log=check.ignore_log or [],
        accept_log=check.accept_log or [],
        checked_by=who[check.user_id],
        checked_at=check.created_at,
        image_url=image_url(check.id),
        image_width=check.image_width,
        image_height=check.image_height,
        corrected_image_url=corrected_image_url(check.id, check.corrected_image_key) if check.corrected_image_key else None,
        corrected_by=who.get(check.corrected_by) if check.corrected_by else None,
        corrected_at=check.corrected_at if check.corrected_image_key else None,
        corrected_render_version=check.corrected_render_version if check.corrected_image_key else None,
        model_used=check.model_used,
        used_fallback=check.used_fallback,
        input_tokens=check.input_tokens,
        output_tokens=check.output_tokens,
        duration_ms=check.duration_ms,
        job=_jobs_out([job], counts, latest, who)[0],
    )
