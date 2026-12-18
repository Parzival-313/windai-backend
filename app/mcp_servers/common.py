"""Shared plumbing for the extra MCP servers (auth, error mapping, ASGI app factory)."""

from collections.abc import Callable
from typing import Any

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import ValidationError
from sqlalchemy.orm import Session
from starlette.applications import Starlette
from starlette.routing import Route

from app.core.errors import AppError
from app.db.session import get_sessionmaker
from app.mcp_server import McpAuthMiddleware, _current_user, _not_available
from app.models.user import User


def run_tool(ctx: Context, fn: Callable[[Session, User], dict[str, Any]]) -> dict[str, Any]:
    """Authenticate the caller, run `fn(db, user)` and wrap the result as {status: 'ok', ...}.

    An unauthenticated call gets `status: 'not_available'` (same as the `/mcp` tools). A service
    error (`AppError`) becomes a tool error `CODE: message` so the client can tell the user the
    exact reason (GRAPH_UNAVAILABLE, LAKE_UNAVAILABLE, ...) instead of a made-up answer.
    """
    with get_sessionmaker()() as db:
        user = _current_user(ctx, db)
        if user is None:
            return _not_available("No authenticated AEOLUS user for this request.")
        try:
            return {"status": "ok", **fn(db, user)}
        except AppError as exc:
            raise ToolError(f"{exc.code}: {exc.message}") from exc
        except ValidationError as exc:
            lines = "; ".join(
                f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors()
            )
            raise ToolError(f"VALIDATION_ERROR: {lines}") from exc


def build_asgi_app(server: MCPServer, path: str) -> tuple[Starlette, StreamableHTTPSessionManager]:
    """Streamable HTTP app for `server` at exactly `path`, behind `McpAuthMiddleware`.

    Same options as `/mcp` (stateless, JSON responses, DNS-rebinding guard off because every
    request needs a Bearer JWT; see `app/mcp_server.build_mcp_asgi_app`).
    """
    starlette_app = server.streamable_http_app(
        streamable_http_path=path,
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
    routes = starlette_app.router.routes
    for i, route in enumerate(routes):
        if isinstance(route, Route) and route.path == path:
            routes[i] = Route(path, endpoint=McpAuthMiddleware(route.endpoint))
            break
    else:  # pragma: no cover - the SDK changed how it builds the app
        raise RuntimeError(f"MCP route {path} not found in the SDK app")
    return starlette_app, server.session_manager
