"""Neo4j driver access. Optional: without NEO4J_URI every call raises GraphUnavailableError.

The driver is created lazily and only when needed, so the API always starts, even with no
graph database (or a paused Neo4j Aura). A connectivity problem is reported as
`GRAPH_UNAVAILABLE`; no call ever returns data from somewhere else instead.
"""

import logging
from functools import lru_cache
from typing import Any, Literal

from app.core.config import get_settings
from app.core.errors import GraphUnavailableError, QueryNotAllowedError

logger = logging.getLogger(__name__)


def configured() -> bool:
    s = get_settings()
    return bool(s.neo4j_uri and s.neo4j_user and s.neo4j_password)


@lru_cache
def _driver() -> Any:
    from neo4j import GraphDatabase

    s = get_settings()
    assert s.neo4j_password is not None  # guarded by configured()
    return GraphDatabase.driver(
        s.neo4j_uri,
        auth=(s.neo4j_user, s.neo4j_password.get_secret_value()),
        connection_timeout=s.neo4j_timeout_seconds,
        max_connection_lifetime=300,
    )


def reset_driver() -> None:
    """Close and forget the cached driver (tests, or after a settings change)."""
    if _driver.cache_info().currsize:
        try:
            _driver().close()
        except Exception:  # noqa: BLE001
            logger.debug("closing the Neo4j driver failed", exc_info=True)
    _driver.cache_clear()


def get_driver() -> Any:
    if not configured():
        raise GraphUnavailableError(
            "The graph database is not configured (set NEO4J_URI, NEO4J_USER, NEO4J_PASSWORD).",
            details={"reason": "not_configured"},
        )
    return _driver()


def status() -> Literal["ok", "down", "not_configured"]:
    if not configured():
        return "not_configured"
    try:
        _driver().verify_connectivity()
        return "ok"
    except Exception as exc:  # noqa: BLE001
        logger.warning("health: neo4j check failed", extra={"error": str(exc)})
        return "down"


def run_read(cypher: str, params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Run a READ query (routed to a reader, executed in a read transaction)."""
    return _run(cypher, params, write=False)


def run_write(cypher: str, params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Run a write query. Used only by the loader (never by an API route or MCP tool)."""
    return _run(cypher, params, write=True)


def _run(cypher: str, params: dict[str, Any] | None, *, write: bool) -> list[dict[str, Any]]:
    from neo4j import Query, RoutingControl
    from neo4j.exceptions import (
        AuthError,
        ClientError,
        DriverError,
        ServiceUnavailable,
        SessionExpired,
    )

    s = get_settings()
    driver = get_driver()
    try:
        records, _, _ = driver.execute_query(
            Query(cypher, timeout=s.neo4j_timeout_seconds),
            params or {},
            database_=s.neo4j_database,
            routing_=RoutingControl.WRITE if write else RoutingControl.READ,
        )
    except (ServiceUnavailable, SessionExpired, AuthError, OSError) as exc:
        raise GraphUnavailableError(
            "The graph database is not reachable right now. Retry shortly; no substitute "
            "data is returned.",
            details={"reason": type(exc).__name__},
        ) from exc
    except ClientError as exc:
        raise QueryNotAllowedError(
            "The graph database rejected the query.",
            details={"reason": str(getattr(exc, "message", exc))[:200]},
        ) from exc
    except DriverError as exc:
        raise GraphUnavailableError(
            "The graph database driver failed.", details={"reason": type(exc).__name__}
        ) from exc
    return [dict(r) for r in records]
