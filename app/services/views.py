"""Turns database rows into the shapes the frontend receives.

Done in bulk (one query for all the people, one for all the check counts)
so a list of 200 jobs takes 3 database trips, not 600.
"""

from collections.abc import Iterable

from sqlmodel import Session, func, select

from app.models import Check, Job, User
from app.security import image_url
from app.schemas import CheckOut, CheckSummaryOut, JobDetailOut, JobOut, PersonOut


def people(session: Session, ids: Iterable[int]) -> dict[int, PersonOut]:
    ids = set(ids)
    if not ids:
        return {}
    rows = session.exec(select(User).where(User.id.in_(ids))).all()
    return {u.id: PersonOut.model_validate(u) for u in rows}


def visible_issue_count(check: Check) -> int:
    ignored = set(check.ignored_ids or [])
    return sum(1 for i in check.issues if i.get("id") not in ignored)


def jobs_out(session: Session, jobs: list[Job]) -> list[JobOut]:
    if not jobs:
        return []
    job_ids = [j.id for j in jobs]

    # How many checks each job has
    counts = dict(
        session.exec(
            select(Check.job_id, func.count(Check.id)).where(Check.job_id.in_(job_ids)).group_by(Check.job_id)
        ).all()
    )
    # The latest check of each job, to show "3 issues left"
    latest_ids = session.exec(
        select(func.max(Check.id)).where(Check.job_id.in_(job_ids)).group_by(Check.job_id)
    ).all()
    latest = {c.job_id: c for c in session.exec(select(Check).where(Check.id.in_(latest_ids))).all()} if latest_ids else {}

    who = people(session, [j.assigned_to for j in jobs] + [j.created_by for j in jobs])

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
            check_count=counts.get(j.id, 0),
            last_issue_count=visible_issue_count(latest[j.id]) if j.id in latest else None,
            thumb_url=image_url(latest[j.id].id) if j.id in latest else None,
        )
        for j in jobs
    ]


def job_detail_out(session: Session, job: Job) -> JobDetailOut:
    base = jobs_out(session, [job])[0]
    checks = session.exec(select(Check).where(Check.job_id == job.id).order_by(Check.id.desc())).all()
    who = people(session, [c.user_id for c in checks])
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
    return CheckOut(
        id=check.id,
        job_id=check.job_id,
        file_name=check.file_name,
        languages=check.languages,
        ocr_confidence=check.ocr_confidence,
        lines=check.text_lines,
        issues=check.issues,
        ignored_ids=check.ignored_ids,
        checked_by=people(session, [check.user_id])[check.user_id],
        checked_at=check.created_at,
        image_url=image_url(check.id),
        image_width=check.image_width,
        image_height=check.image_height,
        job=jobs_out(session, [session.get(Job, check.job_id)])[0],
    )
