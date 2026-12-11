"""The connection to the database."""

from collections.abc import Iterator

from sqlalchemy import URL
from sqlmodel import Session, create_engine

from app import config

if config.DATABASE_URL:
    # Local testing only
    engine = create_engine(config.DATABASE_URL, connect_args={"check_same_thread": False})
else:
    url = URL.create(
        drivername="mysql+pymysql",
        username=config.DB_USER,
        password=config.DB_PASSWORD,
        host=config.DB_HOST,
        port=config.DB_PORT,
        database=config.DB_NAME,
        query={"charset": "utf8mb4"},  # keeps Kannada text correct
    )
    engine = create_engine(
        url,
        pool_pre_ping=True,  # check a connection is alive before using it
        pool_recycle=280,  # replace connections before AWS closes idle ones
    )


def get_session() -> Iterator[Session]:
    """Gives each request its own database session, and closes it afterwards."""
    with Session(engine) as session:
        yield session
