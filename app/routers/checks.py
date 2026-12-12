"""Checks: upload a card (image or PDF) to a job, run the proof check, read the result,
and accept corrections (with the corrected card image)."""

import io
import logging

from fastapi import APIRouter, Form, HTTPException, UploadFile, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from sqlmodel import select

from app import config
from app.deps import CurrentUser, SessionDep
from app.models import Check, CheckFailure, Job, User, utcnow
from app.routers.jobs import get_job_for
from app.schemas import AcceptedIn, CheckOut, IgnoredIn
from app.security import read_image_sig
from app.services import checker, storage
from app.services.timing import step
from app.services.views import check_out

router = APIRouter(tags=["checks"])
log = logging.getLogger("uvicorn.error")


def _delete_file(key: str) -> None:
    path = storage.image_path(key)
    if path:
        path.unlink(missing_ok=True)


def _record_failure(session, job_id: int, user_id: int, reason: str, message: str,
                    ai: "checker.AIUsage | None") -> None:
    """Saves a failed check so the dashboard can count failures by reason.
    Never lets a problem here hide the error the operator should see."""
    try:
        session.add(CheckFailure(
            job_id=job_id, user_id=user_id, reason=reason[:30], message=message[:500],
            model_used=ai.model_used if ai else None,
            input_tokens=ai.input_tokens if ai else None,
            output_tokens=ai.output_tokens if ai else None,
            duration_ms=ai.duration_ms if ai else None,
        ))
        session.commit()
    except Exception:
        session.rollback()
        log.exception("Couldn't record a failed check for job %s", job_id)


def get_check_for(session, check_id: int, user: User) -> Check:
    """Loads a check and its job in one trip, but only if this user may see the job."""
    row = session.exec(select(Check, Job).join(Job, Job.id == Check.job_id).where(Check.id == check_id)).first()
    if not row:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Check not found.")
    check, job = row
    # An operator gets "not found" for other people's jobs (the same rule and text as get_job_for).
    if user.role != "admin" and job.assigned_to != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Job not found.")
    return check  # the job stays in the session: session.get(Job, ...) costs no trip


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

    # Give the database connection back to the pool while the AI works (5-45 s), so a few
    # checks at once can't use up the pool. The ids are kept; the job is reloaded afterwards.
    job_id, user_id = job.id, user.id
    session.commit()

    # 3. Save the file, then run the check. Both are slow, so they run in a
    #    background thread and the server stays free for other requests.
    with step("save"):
        key = await run_in_threadpool(storage.save_image, data, content_type)
    try:
        result = await run_in_threadpool(checker.run_check, data, chosen, content_type)
    except checker.CheckError as e:
        _delete_file(key)
        _record_failure(session, job_id, user_id, e.reason, e.message, e.ai)
        raise HTTPException(e.status, detail=e.message)
    except Exception as e:
        _delete_file(key)
        log.exception("Check failed for job %s", job_id)  # full error in the uvicorn terminal
        # Only the error's type goes to the browser (safe: no message, no traceback).
        message = (f"Check failed: unexpected server error ({type(e).__name__}). "
                   "Try again; if it keeps happening, the admin can see details in the server log.")
        _record_failure(session, job_id, user_id, "server_error", message, None)
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, detail=message)

    # 4. Save the result, and move the job from "pending" to "in progress".
    with step("size"):
        width, height = await run_in_threadpool(checker.image_size, data, content_type)
    job = session.get(Job, job_id)  # reloaded (one trip): it may have changed meanwhile
    check = Check(
        job_id=job_id,
        user_id=user_id,
        file_name=(file.filename or f"card.{storage.ALLOWED_TYPES[content_type]}")[:255],
        image_key=key,
        image_width=width,
        image_height=height,
        languages=result.languages,
        ocr_confidence=result.ocr_confidence,
        text_lines=result.lines,
        issues=result.issues,
        ignored_ids=[],
        model_used=result.ai.model_used,
        used_fallback=result.ai.used_fallback,
        input_tokens=result.ai.input_tokens,
        output_tokens=result.ai.output_tokens,
        duration_ms=result.ai.duration_ms,
    )
    session.add(check)
    if job.status == "pending":
        job.status = "in_progress"
    job.updated_at = utcnow()
    session.add(job)
    with step("db_save"):
        session.commit()
        session.refresh(check)
    with step("response"):
        return check_out(session, check)


@router.get("/api/checks/{check_id}", response_model=CheckOut)
def get_check(check_id: int, user: CurrentUser, session: SessionDep):
    return check_out(session, get_check_for(session, check_id, user))


@router.patch("/api/checks/{check_id}/ignored", response_model=CheckOut)
def set_ignored(check_id: int, body: IgnoredIn, user: CurrentUser, session: SessionDep):
    """Saves which issues the operator marked "ignore" (false alarms), and who did it.
    Not allowed once the job is approved: the approved record must not change."""
    check = get_check_for(session, check_id, user)
    if session.get(Job, check.job_id).status == "approved":
        raise HTTPException(status.HTTP_400_BAD_REQUEST,
                            detail="This job is already approved. Reopen it before you ignore issues.")
    known = {i["id"] for i in check.issues}
    before = list(check.ignored_ids or [])
    after = [i for i in dict.fromkeys(body.ignored_ids) if i in known]
    both = [i for i in after if i in (check.accepted_ids or [])]
    if both:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail=f"{', '.join(both)} {'is' if len(both) == 1 else 'are'} accepted as a correction. "
                   "Un-accept first: an issue can't be both accepted and ignored.",
        )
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


def _correctable(session, check_id: int, user: User, action: str) -> Check:
    """Loads a check that may still be corrected: its job isn't approved, and it is the
    job's latest check (approval is judged on the latest check only)."""
    check = get_check_for(session, check_id, user)
    job = session.get(Job, check.job_id)
    if job.status == "approved":
        raise HTTPException(status.HTTP_400_BAD_REQUEST,
                            detail=f"This job is already approved. Reopen it before you {action}.")
    latest_id = session.exec(select(Check.id).where(Check.job_id == job.id).order_by(Check.id.desc())).first()
    if check.id != latest_id:
        raise HTTPException(status.HTTP_400_BAD_REQUEST,
                            detail=f"Only the job's latest check can be corrected. Open the latest check to {action}.")
    return check


@router.patch("/api/checks/{check_id}/accepted", response_model=CheckOut)
def set_accepted(check_id: int, body: AcceptedIn, user: CurrentUser, session: SessionDep):
    """Marks issues as fixed by applying the AI's suggestion (no re-upload needed).

    Changing which issues are accepted makes a saved corrected image out of date, so it
    is cleared and has to be saved again before approval.
    """
    check = _correctable(session, check_id, user, "accept corrections")
    issues = {i["id"]: i for i in check.issues}
    after = [i for i in dict.fromkeys(body.accepted_ids) if i in issues]

    both = [i for i in after if i in (check.ignored_ids or [])]
    if both:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail=f"{', '.join(both)} {'is' if len(both) == 1 else 'are'} ignored. "
                   "Un-ignore first: an issue can't be both accepted and ignored.",
        )
    nowhere = [i for i in after if issues[i].get("unplaced") and not issues[i].get("box")]
    if nowhere:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail=f"{', '.join(nowhere)} couldn't be located on the card, so the correction can't be "
                   "applied automatically. Fix the card and check again, or ignore it if it's a false alarm.",
        )

    before = list(check.accepted_ids or [])
    added = [i for i in after if i not in before]
    removed = [i for i in before if i not in after]
    stale_key = None
    if added or removed:
        stale_key = check.corrected_image_key
        # A new list (not .append) so SQLAlchemy sees the JSON column changed.
        check.accept_log = [*(check.accept_log or []), {
            "at": utcnow().isoformat().replace("+00:00", "Z"),
            "by": user.id,
            "byName": user.full_name,
            "accepted": added,
            "unaccepted": removed,
            "reason": (body.reason or "").strip() or None,
            "correctedImageCleared": bool(stale_key),
        }]
        if stale_key:  # the saved corrected image no longer matches
            check.corrected_image_key = check.corrected_by = check.corrected_at = None
            check.corrected_render_version = None
    check.accepted_ids = after
    session.add(check)
    session.commit()
    if stale_key:
        _delete_file(stale_key)  # only after the database change succeeded
    session.refresh(check)
    return check_out(session, check)


@router.post("/api/checks/{check_id}/corrected-image", response_model=CheckOut)
async def save_corrected_image(
    check_id: int,
    file: UploadFile,
    user: CurrentUser,
    session: SessionDep,
    render_version: int | None = Form(default=None, alias="renderVersion", ge=0, le=2_147_483_647,
                                      description="The frontend renderer version that drew this image"),
):
    """Stores the corrected card image the frontend rendered (PNG), replacing any earlier one."""
    check = _correctable(session, check_id, user, "save a corrected image")
    if not (check.accepted_ids or []):
        raise HTTPException(status.HTTP_400_BAD_REQUEST,
                            detail="Accept at least one correction before saving a corrected image.")

    max_bytes = config.MAX_UPLOAD_MB * 1024 * 1024
    data = await file.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, detail=f"Image is larger than {config.MAX_UPLOAD_MB} MB.")
    if storage.detect_type(data) != "image/png":
        raise HTTPException(status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, detail="The corrected image must be a PNG.")
    try:
        from PIL import Image
        with Image.open(io.BytesIO(data)) as img:
            img.verify()  # a broken PNG shouldn't go to print
    except Exception:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="This PNG couldn't be opened. Render it again.")

    old_key = check.corrected_image_key
    check.corrected_image_key = await run_in_threadpool(storage.save_image, data, "image/png")
    check.corrected_by = user.id
    check.corrected_at = utcnow()
    check.corrected_render_version = render_version  # None when not sent: never keep an old image's version
    session.add(check)
    session.commit()
    if old_key:
        _delete_file(old_key)  # replaced; only after the database change succeeded
    session.refresh(check)
    return check_out(session, check)


@router.get("/api/checks/{check_id}/corrected-image")
def get_corrected_image(check_id: int, session: SessionDep, sig: str = ""):
    """Serves the corrected card image. Needs the signed link from correctedImageUrl."""
    if read_image_sig(sig, "corrected") != check_id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="This image link has expired. Reload the page.")
    check = session.get(Check, check_id)
    path = storage.image_path(check.corrected_image_key) if check and check.corrected_image_key else None
    if not path:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="No corrected image for this check.")
    return FileResponse(path, media_type="image/png", headers={"Cache-Control": "private, max-age=3600"})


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
