"""Creates the first admin (or resets an existing admin's password).

Run from the project folder:
    python -m scripts.create_admin --email rahul@kingofcards.in --name Rahul

It asks for the password (typing is hidden) and saves it hashed.
"""

import argparse
import getpass
import sys

from sqlmodel import Session, select

from app.database import engine
from app.models import User, utcnow
from app.security import hash_password


def main() -> None:
    parser = argparse.ArgumentParser(description="Create or reset an admin account.")
    parser.add_argument("--email", required=True)
    parser.add_argument("--name", required=True)
    args = parser.parse_args()

    email = args.email.strip().lower()
    password = getpass.getpass("Password (min 8 characters): ")
    if len(password) < 8 or len(password) > 64:
        sys.exit("Password must be 8 to 64 characters.")
    if getpass.getpass("Type it again: ") != password:
        sys.exit("Passwords don't match.")

    with Session(engine) as session:
        user = session.exec(select(User).where(User.email == email)).first()
        if user:
            user.full_name = args.name
            user.role = "admin"
            user.is_active = True
            user.password_hash = hash_password(password)
            user.updated_at = utcnow()
            action = "Updated"
        else:
            user = User(email=email, full_name=args.name, role="admin", password_hash=hash_password(password))
            action = "Created"
        session.add(user)
        session.commit()
        session.refresh(user)
        print(f"{action} admin: {user.full_name} <{user.email}> (id {user.id})")


if __name__ == "__main__":
    main()
