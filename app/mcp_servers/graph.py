"""aeolus-graph MCP server: the AEOLUS knowledge graph in Neo4j (read-only, owner-scoped)."""

from typing import Annotated, Any

from mcp.server.mcpserver import Context, MCPServer
from mcp.types import ToolAnnotations
from pydantic import Field

from app import __version__
from app.graph import service as graph_service
from app.mcp_server import SiteIdArg, SiteNameArg, _resolve_site_id
from app.mcp_servers.common import run_tool

server = MCPServer(
    name="aeolus-graph",
    title="AEOLUS knowledge graph",
    version=__version__,
    instructions=(
        "Graph view of the user's AEOLUS wind-farm sites (Site, Turbine, TurbineClass, "
        "ReferenceSite nodes in Neo4j). Use it for relationship questions: which reference "
        "site feeds a site, which turbines sit too close together. If a tool returns the "
        "error GRAPH_UNAVAILABLE or SITE_NOT_IN_GRAPH, tell the user exactly that and do not "
        "guess. Results are demo screening data, not bankable."
    ),
)

_RO = ToolAnnotations(read_only_hint=True, open_world_hint=False)


@server.tool(
    title="Site graph context",
    annotations=_RO,
    description=(
        "Return one of the user's sites as the graph sees it: the site, its turbine class, "
        "its matched ERA5 reference site (with the distance in metres) and all its turbines "
        "with positions. Identify the site by site_id or site_name (see the AEOLUS "
        "list_sites tool). Read-only. Errors: GRAPH_UNAVAILABLE (Neo4j down or not "
        "configured), SITE_NOT_IN_GRAPH (not loaded yet)."
    ),
)
def graph_site_context(
    ctx: Context, site_id: SiteIdArg = "", site_name: SiteNameArg = ""
) -> dict[str, Any]:
    def work(db, user):  # type: ignore[no-untyped-def]
        sid = _resolve_site_id(db, user, site_id, site_name)
        return graph_service.site_context(user.id, sid)

    return run_tool(ctx, work)


@server.tool(
    title="Find turbine layout conflicts",
    annotations=_RO,
    description=(
        "List pairs of turbines of one site that are closer together than a spacing limit "
        "(great-circle distance in metres). Default limit: 3 rotor diameters of the site's "
        "turbine class; pass min_spacing_m to override. Identify the site by site_id or "
        "site_name. Read-only. Errors: GRAPH_UNAVAILABLE, SITE_NOT_IN_GRAPH."
    ),
)
def graph_find_layout_conflicts(
    ctx: Context,
    site_id: SiteIdArg = "",
    site_name: SiteNameArg = "",
    min_spacing_m: Annotated[
        float | None,
        Field(default=None, gt=0, le=20000, description="Spacing limit in metres."),
    ] = None,
) -> dict[str, Any]:
    def work(db, user):  # type: ignore[no-untyped-def]
        sid = _resolve_site_id(db, user, site_id, site_name)
        return graph_service.layout_conflicts(user.id, sid, min_spacing_m=min_spacing_m)

    return run_tool(ctx, work)


@server.tool(
    title="Nearest reference sites",
    annotations=_RO,
    description=(
        "Find the k nearest ERA5 reference sites to a coordinate (lat, lon), nearest first, "
        "with distance in metres, mean wind speed and whether the site is labelled (has "
        "measured generation). Optional state filter, e.g. 'BD'. Read-only. Error: "
        "GRAPH_UNAVAILABLE."
    ),
)
def graph_nearest_reference_sites(
    ctx: Context,
    lat: Annotated[float, Field(ge=-90, le=90)],
    lon: Annotated[float, Field(ge=-180, le=180)],
    k: Annotated[int, Field(ge=1, le=10)] = 3,
    state: Annotated[str | None, Field(default=None, max_length=2)] = None,
) -> dict[str, Any]:
    return run_tool(
        ctx, lambda db, user: graph_service.nearest_reference_sites(lat, lon, k=k, state=state)
    )


@server.tool(
    title="Run a read-only Cypher query",
    annotations=_RO,
    description=(
        "Run one read-only Cypher query over the PUBLIC reference data only: nodes labelled "
        "ReferenceSite (code, name, state, is_labelled, lat, lon, mean_ws_ms, weibull_a, "
        "weibull_k) and TurbineClass (id, name, rotor_d_m, hub_h_m, rated_kw). Every node "
        "pattern needs one of those labels; relationships, writes, CALL and user sites are "
        "rejected (QUERY_NOT_ALLOWED). Example: MATCH (r:ReferenceSite) WHERE r.state = 'BD' "
        "RETURN r.code, r.mean_ws_ms ORDER BY r.mean_ws_ms DESC. At most 200 rows."
    ),
)
def graph_run_cypher_readonly(
    ctx: Context,
    cypher: Annotated[str, Field(min_length=1, max_length=2000)],
    params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return run_tool(ctx, lambda db, user: graph_service.run_cypher_readonly(cypher, params))
