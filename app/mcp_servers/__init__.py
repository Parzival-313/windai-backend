"""Additional AEOLUS MCP servers (Streamable HTTP), each at its own path next to `/mcp`.

    /mcp/graph       aeolus-graph       Neo4j knowledge graph
    /mcp/lakehouse   aeolus-lakehouse   Delta Lake + DuckDB analytics
    /mcp/forecast    aeolus-forecast    Open-Meteo wind forecast + generation estimate
    /mcp/finance     aeolus-finance     LCOE / NPV / IRR screening economics

All of them use the same Bearer-JWT middleware as `/mcp` and call the same service layer as
the REST API, so MCP and REST cannot disagree.
"""

from mcp.server.mcpserver import MCPServer
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from starlette.applications import Starlette

from app.mcp_servers import finance, forecast, graph, lakehouse
from app.mcp_servers.common import build_asgi_app

SERVERS: tuple[tuple[str, MCPServer], ...] = (
    ("/mcp/graph", graph.server),
    ("/mcp/lakehouse", lakehouse.server),
    ("/mcp/forecast", forecast.server),
    ("/mcp/finance", finance.server),
)


def build_extra_mcp_apps() -> list[tuple[str, Starlette, StreamableHTTPSessionManager]]:
    """One (path, ASGI app, session manager) per extra server; fresh for each FastAPI app."""
    return [(path, *build_asgi_app(server, path)) for path, server in SERVERS]
