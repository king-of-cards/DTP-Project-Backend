"""Logging in, "who am I", and changing your own password."""

from fastapi import APIRouter, HTTPException, status
from sqlmodel import select

from app.deps import CurrentUser, SessionDep
from app.models import User, utcnow
from app.schemas import ChangePasswordIn, LoginIn, LoginOut, UserOut
from app.security import DUMMY_HASH, create_token, hash_password, verify_password

router = APIRouter(prefix="/api/auth", tags=["auth"])


@router.post("/login", response_model=LoginOut)
def login(body: LoginIn, session: SessionDep):
    email = body.email.strip().lower()
    user = session.exec(select(User).where(User.email == email)).first()

    # Always run one password check, so a wrong email takes as long as a wrong password.
    ok = verify_password(body.password, user.password_hash if user else DUMMY_HASH)

    # Same message for "no such email" and "wrong password": don't reveal which emails exist.
    if not user or not ok:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail="Email or password is incorrect.")
    if not user.is_active:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="This account has been deactivated. Contact the admin.")

    return LoginOut(access_token=create_token(user.id), user=UserOut.model_validate(user))


@router.get("/me", response_model=UserOut)
def me(user: CurrentUser):
    return user


@router.post("/change-password", status_code=204)
def change_password(body: ChangePasswordIn, user: CurrentUser, session: SessionDep):
    if not verify_password(body.current_password, user.password_hash):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="Current password is incorrect.")
    user.password_hash = hash_password(body.new_password)
    user.updated_at = utcnow()
    session.add(user)
    session.commit()
