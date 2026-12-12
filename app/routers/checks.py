"""Checks: upload a card (image or PDF) to a job, run the proof check, read the result."""

import logging

from fastapi import APIRouter, Form, HTTPException, UploadFile, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from sqlmodel import select

from app import config
from app.deps import CurrentUser, SessionDep
from app.models import Check, Job, User, utcnow
from app.routers.jobs import get_job_for
from app.schemas import CheckOut, IgnoredIn
from app.security import read_image_sig
from app.services import checker, storage
from app.services.views import check_out

router = APIRouter(tags=["checks"])
log = logging.getLogger("uvicorn.error")


def _delete_file(key: str) -> None:
    path = storage.image_path(key)
    if path:
        path.unlink(missing_ok=True)


def get_check_for(session, check_id: int, user: User) -> Check:
    check = session.get(Check, check_id)
    if not check:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Check not found.")
    get_job_for(session, check.job_id, user)  # raises 404 if this user can't see the job
    return check


@router.post("/api/jobs/{job_id}/checks", response_model=CheckOut, status_code=201)
async def create_check(
    job_id: int,
    file: UploadFile,
    user: CurrentUser,
    session: SessionDep,
    languages: str = Form(..., description="Languages on the card, comma separated, e.g. Kannada,English"),
):
    job = get_job_for(session, job_id, user)

    # Which languages the card is in. Tells the reader (OCR) which scripts to expect.
    chosen = [l.strip() for l in languages.split(",") if l.strip()]
    unknown = [l for l in chosen if l not in checker.LANGUAGES]
    if not chosen or unknown:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail=f"Choose the card's languages from: {', '.join(checker.LANGUAGES)}.",
        )
    chosen = [l for l in checker.LANGUAGES if l in chosen]  # fixed order, no repeats
    if job.status == "approved":
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail="This job is already approved. Reopen it before checking again.",
        )

    # 1. Read the upload, refusing anything too big.
    max_bytes = config.MAX_UPLOAD_MB * 1024 * 1024
    data = await file.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, detail=f"File is larger than {config.MAX_UPLOAD_MB} MB.")

    # 2. Make sure it's really a JPG, PNG or PDF (by its first bytes, not its name).
    content_type = storage.detect_type(data)
    if content_type is None:
        raise HTTPException(status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, detail="Upload a JPG, PNG or PDF file.")
    if content_type == "application/pdf" and len(data) > config.MAX_PDF_MB * 1024 * 1024:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, detail=f"PDF is larger than {config.MAX_PDF_MB} MB.")

    # 3. Save the file, then run the check. Both are slow, so they run in a
    #    background thread and the server stays free for other requests.
    key = await run_in_threadpool(storage.save_image, data, content_type)
    try:
        result = await run_in_threadpool(checker.run_check, data, chosen, content_type)
    except checker.CheckError as e:
        _delete_file(key)
        raise HTTPException(e.status, detail=e.message)
    except Exception as e:
        _delete_file(key)
        log.exception("Check failed for job %s", job_id)  # full error in the uvicorn terminal
        # Only the error's type goes to the browser (safe: no message, no traceback).
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY,
            detail=f"Check failed: unexpected server error ({type(e).__name__}). "
                   "Try again; if it keeps happening, the admin can see details in the server log.",
        )

    # 4. Save the result, and move the job from "pending" to "in progress".
    width, height = await run_in_threadpool(checker.image_size, data, content_type)
    check = Check(
        job_id=job.id,
        user_id=user.id,
        file_name=(file.filename or f"card.{storage.ALLOWED_TYPES[content_type]}")[:255],
        image_key=key,
        image_width=width,
        image_height=height,
        languages=result.languages,
        ocr_confidence=result.ocr_confidence,
        text_lines=result.lines,
        issues=result.issues,
        ignored_ids=[],
    )
    session.add(check)
    if job.status == "pending":
        job.status = "in_progress"
    job.updated_at = utcnow()
    session.add(job)
    session.commit()
    session.refresh(check)
    return check_out(session, check)


@router.get("/api/checks/{check_id}", response_model=CheckOut)
def get_check(check_id: int, user: CurrentUser, session: SessionDep):
    return check_out(session, get_check_for(session, check_id, user))


@router.patch("/api/checks/{check_id}/ignored", response_model=CheckOut)
def set_ignored(check_id: int, body: IgnoredIn, user: CurrentUser, session: SessionDep):
    """Saves which issues the operator marked "ignore" (false alarms), and who did it."""
    check = get_check_for(session, check_id, user)
    known = {i["id"] for i in check.issues}
    before = list(check.ignored_ids or [])
    after = [i for i in dict.fromkeys(body.ignored_ids) if i in known]
    added = [i for i in after if i not in before]
    removed = [i for i in before if i not in after]
    if added or removed:
        reason = (body.reason or "").strip() or None
        # A new list (not .append) so SQLAlchemy sees the JSON column changed.
        check.ignore_log = [*(check.ignore_log or []), {
            "at": utcnow().isoformat().replace("+00:00", "Z"),
            "by": user.id,
            "byName": user.full_name,
            "ignored": added,
            "unignored": removed,
            "reason": reason,
        }]
    check.ignored_ids = after
    session.add(check)
    session.commit()
    session.refresh(check)
    return check_out(session, check)


@router.get("/api/checks/{check_id}/image")
def get_image(check_id: int, session: SessionDep, sig: str = ""):
    """Serves the card image. Needs the temporary signed link from imageUrl, not a login token."""
    if read_image_sig(sig) != check_id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="This image link has expired. Reload the page.")
    check = session.get(Check, check_id)
    path = storage.image_path(check.image_key) if check else None
    if not path:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Image not found.")
    return FileResponse(path, headers={"Cache-Control": "private, max-age=3600"})


@router.get("/api/jobs/{job_id}/checks/latest", response_model=CheckOut)
def latest_check(job_id: int, user: CurrentUser, session: SessionDep):
    job = get_job_for(session, job_id, user)
    check = session.exec(select(Check).where(Check.job_id == job.id).order_by(Check.id.desc())).first()
    if not check:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="No checks yet for this job.")
    return check_out(session, check)
