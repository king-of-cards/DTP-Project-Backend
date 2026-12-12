"""Jobs: one card / order that needs a proof check.

Who can do what:
  - Admin:    see all jobs, create for anyone, change anything, delete.
  - Operator: see and change only jobs assigned to them, create jobs for themselves.
"""

from datetime import date

from fastapi import APIRouter, HTTPException, Query, status
from sqlmodel import Session, or_, select

from app.deps import AdminUser, CurrentUser, SessionDep
from app.models import Check, Job, User, utcnow
from app.schemas import JobCreateIn, JobDetailOut, JobOut, JobUpdateIn, Status
from app.services import storage
from app.services.dates import utc_range
from app.services.views import job_detail_out, jobs_out, visible_issue_count

router = APIRouter(prefix="/api/jobs", tags=["jobs"])


def get_job_for(session: Session, job_id: int, user: User) -> Job:
    """Loads a job, but only if this user is allowed to see it."""
    job = session.get(Job, job_id)
    # An operator gets "not found" for other people's jobs, so they can't even
    # learn that the job exists.
    if not job or (user.role != "admin" and job.assigned_to != user.id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Job not found.")
    return job


def _active_user(session: Session, user_id: int) -> User:
    person = session.get(User, user_id)
    if not person or not person.is_active:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="That operator doesn't exist or is deactivated.")
    return person


@router.get("", response_model=list[JobOut])
def list_jobs(
    user: CurrentUser,
    session: SessionDep,
    status_: Status | None = Query(default=None, alias="status"),
    assigned_to: int | None = Query(default=None, alias="assignedTo"),
    search: str | None = Query(default=None, max_length=100, description="Order no or customer name"),
    start: date | None = Query(default=None, description="Last worked on, from this day (India time)"),
    end: date | None = Query(default=None, description="Last worked on, up to and including this day"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
):
    query = select(Job)
    if user.role != "admin":
        query = query.where(Job.assigned_to == user.id)
    elif assigned_to is not None:
        query = query.where(Job.assigned_to == assigned_to)
    if status_:
        query = query.where(Job.status == status_)
    if search:
        like = f"%{search.strip()}%"
        query = query.where(or_(Job.order_no.like(like), Job.customer_name.like(like)))
    if start or end:
        # "Last worked on" = the job's last change: added, checked, approved or reassigned.
        begin, finish = utc_range(start or date(2000, 1, 1), end or date(2100, 1, 1))
        query = query.where(Job.updated_at >= begin, Job.updated_at < finish)
    query = query.order_by(Job.created_at.desc(), Job.id.desc()).offset(offset).limit(limit)
    return jobs_out(session, list(session.exec(query).all()))


@router.post("", response_model=JobOut, status_code=201)
def create_job(body: JobCreateIn, user: CurrentUser, session: SessionDep):
    if user.role == "admin":
        assignee = body.assigned_to or user.id
        _active_user(session, assignee)
    else:
        if body.assigned_to not in (None, user.id):
            raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Operators can only create jobs for themselves.")
        assignee = user.id

    job = Job(
        order_no=body.order_no.strip(),
        customer_name=body.customer_name.strip(),
        notes=(body.notes or "").strip() or None,
        assigned_to=assignee,
        created_by=user.id,
    )
    session.add(job)
    session.commit()
    session.refresh(job)
    return jobs_out(session, [job])[0]


@router.get("/{job_id}", response_model=JobDetailOut)
def get_job(job_id: int, user: CurrentUser, session: SessionDep):
    return job_detail_out(session, get_job_for(session, job_id, user))


@router.patch("/{job_id}", response_model=JobOut)
def update_job(job_id: int, body: JobUpdateIn, user: CurrentUser, session: SessionDep):
    job = get_job_for(session, job_id, user)

    if body.assigned_to is not None and body.assigned_to != job.assigned_to:
        if user.role != "admin":
            raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Only an admin can reassign a job.")
        _active_user(session, body.assigned_to)
        job.assigned_to = body.assigned_to

    if body.notes is not None:
        job.notes = body.notes.strip() or None

    if body.status is not None and body.status != job.status:
        if body.status == "approved":
            latest = session.exec(
                select(Check).where(Check.job_id == job.id).order_by(Check.id.desc()).limit(1)
            ).first()
            if not latest:
                raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="Run at least one check before approving.")
            if not latest.text_lines:
                raise HTTPException(
                    status.HTTP_400_BAD_REQUEST,
                    detail="The latest check read no text from the card, so it proves nothing. "
                           "Upload a clearer file and check again before approving.",
                )
            open_issues = visible_issue_count(latest)
            if open_issues:
                raise HTTPException(
                    status.HTTP_400_BAD_REQUEST,
                    detail=f"The latest check still has {open_issues} open "
                           f"{'issue' if open_issues == 1 else 'issues'}. Fix the card and check again, "
                           "or mark false alarms as ignored, before approving.",
                )
            job.approved_at = utcnow()
        else:
            job.approved_at = None
        job.status = body.status

    job.updated_at = utcnow()
    session.add(job)
    session.commit()
    session.refresh(job)
    return jobs_out(session, [job])[0]


@router.delete("/{job_id}", status_code=204)
def delete_job(job_id: int, admin: AdminUser, session: SessionDep):
    job = session.get(Job, job_id)
    if not job:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Job not found.")
    checks = session.exec(select(Check).where(Check.job_id == job.id)).all()
    keys = [c.image_key for c in checks]
    for c in checks:
        session.delete(c)
    session.delete(job)
    session.commit()
    # Remove the images only after the database change succeeded.
    for key in keys:
        path = storage.image_path(key)
        if path:
            path.unlink(missing_ok=True)
