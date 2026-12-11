"""Admin only: list, add, edit, deactivate operators, and reset passwords.

"Removing" an operator means setting is_active = False. Their past jobs and
checks stay in the history, but they can't log in any more.
"""

from fastapi import APIRouter, HTTPException, status
from sqlmodel import select

from app.deps import AdminUser, SessionDep
from app.models import User, utcnow
from app.schemas import ResetPasswordIn, UserCreateIn, UserOut, UserUpdateIn
from app.security import hash_password

router = APIRouter(prefix="/api/users", tags=["users (admin)"])


def _get_user(session, user_id: int) -> User:
    user = session.get(User, user_id)
    if not user:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="User not found.")
    return user


@router.get("", response_model=list[UserOut])
def list_users(admin: AdminUser, session: SessionDep, active_only: bool = False):
    query = select(User).order_by(User.is_active.desc(), User.full_name)
    if active_only:
        query = query.where(User.is_active == True)  # noqa: E712
    return session.exec(query).all()


@router.post("", response_model=UserOut, status_code=201)
def create_user(body: UserCreateIn, admin: AdminUser, session: SessionDep):
    email = body.email.strip().lower()
    if session.exec(select(User).where(User.email == email)).first():
        raise HTTPException(status.HTTP_409_CONFLICT, detail="A user with this email already exists.")
    user = User(
        email=email,
        full_name=body.full_name.strip(),
        password_hash=hash_password(body.password),
        role=body.role,
    )
    session.add(user)
    session.commit()
    session.refresh(user)
    return user


@router.patch("/{user_id}", response_model=UserOut)
def update_user(user_id: int, body: UserUpdateIn, admin: AdminUser, session: SessionDep):
    user = _get_user(session, user_id)

    # Stop the admin from locking themselves out by mistake.
    if user.id == admin.id and (body.is_active is False or body.role == "operator"):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="You can't deactivate or demote your own account.")

    if body.full_name is not None:
        user.full_name = body.full_name.strip()
    if body.role is not None:
        user.role = body.role
    if body.is_active is not None:
        user.is_active = body.is_active
    user.updated_at = utcnow()
    session.add(user)
    session.commit()
    session.refresh(user)
    return user


@router.post("/{user_id}/reset-password", status_code=204)
def reset_password(user_id: int, body: ResetPasswordIn, admin: AdminUser, session: SessionDep):
    user = _get_user(session, user_id)
    user.password_hash = hash_password(body.new_password)
    user.updated_at = utcnow()
    session.add(user)
    session.commit()
