"""The connection to the database."""

from collections.abc import Iterator

from sqlalchemy import URL
from sqlmodel import Session, create_engine

from app import config
from app.services.timing import install_query_counter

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
        # Replace connections after 280 s: below the ~350 s after which AWS networking drops
        # idle connections (MySQL's own wait_timeout on RDS is 8 hours).
        pool_recycle=280,
        # Connections kept open per server process, plus extra ones for bursts. RDS allows only
        # 61 connections in all (max_connections), so 4 processes x 10 still leave room.
        # Requests hold one for ~0.1 s (a check gives it back while the AI works).
        pool_size=config.DB_POOL_SIZE,
        max_overflow=config.DB_MAX_OVERFLOW,
        pool_timeout=10,  # wait at most 10 s for a free connection, then fail the request
    )


install_query_counter(engine)  # "db=5q/40ms" in each request's log line


def get_session() -> Iterator[Session]:
    """Gives each request its own database session, and closes it afterwards."""
    with Session(engine) as session:
        yield session
