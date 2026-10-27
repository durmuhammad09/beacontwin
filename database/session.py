"""
Database connection and session management.

This is the ONLY place an engine is created. Every module that
needs the database imports SessionLocal / get_db from here.
"""

import os
from datetime import datetime, timezone

from dotenv import load_dotenv
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker


load_dotenv()

DATABASE_URL = os.getenv("DATABASE_URL")

if not DATABASE_URL:
    raise RuntimeError(
        "DATABASE_URL is not configured."
    )


_engine_kwargs = {
    "pool_pre_ping": True,
    # SQLAlchemy errors otherwise embed bound parameters (emails, password
    # hashes, customer data) in their message, which then reaches the logs.
    "hide_parameters": True,
}

if DATABASE_URL.startswith("sqlite"):
    # SQLite is used by the test suite.
    _engine_kwargs["connect_args"] = {"check_same_thread": False}

engine = create_engine(DATABASE_URL, **_engine_kwargs)

if DATABASE_URL.startswith("sqlite"):
    from sqlalchemy import event

    # SQLite ignores foreign keys unless asked, which would let tests pass
    # that PostgreSQL would reject (including composite tenant keys).
    @event.listens_for(engine, "connect")
    def _sqlite_foreign_keys(dbapi_connection, _record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

SessionLocal = sessionmaker(
    bind=engine,
    autoflush=False,
    autocommit=False,
)


def get_db():
    """
    FastAPI dependency that yields a session and always closes it.
    """

    db = SessionLocal()

    try:
        yield db
    finally:
        db.close()


def utcnow() -> datetime:
    """
    Current UTC time as a naive datetime.

    Columns are TIMESTAMP WITHOUT TIME ZONE, so values are stored
    as naive UTC to avoid the database applying a session offset.
    """

    return datetime.now(timezone.utc).replace(tzinfo=None)
