"""Database engine and session factory (sync SQLAlchemy 2.0).

FastAPI runs plain `def` endpoints in a thread pool, so a sync driver is fine
and keeps the code close to what you know from database/sql in Go.
"""

import logging
from collections.abc import Iterator
from functools import lru_cache
from typing import Any

from pgvector.psycopg import register_vector
from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings

logger = logging.getLogger(__name__)


def _register_pgvector(dbapi_connection: Any, _connection_record: Any) -> None:
    try:
        register_vector(dbapi_connection)
    except ValueError as exc:
        # Before migration 0005 creates the `vector` extension, pgvector has no OID yet.
        logger.debug("Skipping pgvector adapter registration: %s", exc)


@lru_cache
def get_engine() -> Engine:
    engine = create_engine(
        get_settings().database_url, pool_pre_ping=True, pool_size=5, max_overflow=5
    )
    event.listen(engine, "connect", _register_pgvector)
    return engine


@lru_cache
def get_sessionmaker() -> sessionmaker[Session]:
    return sessionmaker(bind=get_engine(), autoflush=False, expire_on_commit=False)


def get_db() -> Iterator[Session]:
    """FastAPI dependency: one session per request, always closed afterwards.

    Like `defer db.Close()` in Go — the code after `yield` runs when the request ends.
    """
    db = get_sessionmaker()()
    try:
        yield db
    finally:
        db.close()
