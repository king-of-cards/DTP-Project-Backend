"""Reusable checks that run before an endpoint: "who is this?" and "are they admin?"."""

from typing import Annotated

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlmodel import Session

from app.database import get_session
from app.models import User
from app.security import read_token

bearer = HTTPBearer(auto_error=False)

SessionDep = Annotated[Session, Depends(get_session)]


def get_current_user(
    session: SessionDep,
    creds: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> User:
    not_logged_in = HTTPException(
        status.HTTP_401_UNAUTHORIZED,
        detail="Log in to continue.",
        headers={"WWW-Authenticate": "Bearer"},
    )
    if creds is None:
        raise not_logged_in
    user_id = read_token(creds.credentials)
    if user_id is None:
        raise not_logged_in
    user = session.get(User, user_id)
    # A removed (deactivated) operator is logged out at once, even with a valid token.
    if user is None or not user.is_active:
        raise not_logged_in
    return user


def require_admin(user: Annotated[User, Depends(get_current_user)]) -> User:
    if user.role != "admin":
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Only an admin can do this.")
    return user


CurrentUser = Annotated[User, Depends(get_current_user)]
AdminUser = Annotated[User, Depends(require_admin)]
