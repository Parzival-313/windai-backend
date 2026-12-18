"""aeolus-lakehouse MCP server: Delta Lake tables queried with DuckDB (read-only)."""

from typing import Annotated, Any

from mcp.server.mcpserver import Context, MCPServer
from mcp.types import ToolAnnotations
from pydantic import Field

from app import __version__
from app.lake import service as lake_service
from app.mcp_servers.common import run_tool

server = MCPServer(
    name="aeolus-lakehouse",
    title="AEOLUS lakehouse",
    version=__version__,
    instructions=(
        "Analytics over AEOLUS's Delta Lake tables (reference wind sites, quarterly wind "
        "speeds, and any Parquet tables loaded later). Tables are versioned: results name the "
        "table version they used and older versions can be queried (time travel). If a tool "
        "returns LAKE_UNAVAILABLE or QUERY_NOT_ALLOWED, tell the user that and do not guess. "
        "Bangladesh rows are unlabelled screening sites with no measured generation. Results "
        "are demo screening data, not bankable."
    ),
)

_RO = ToolAnnotations(read_only_hint=True, open_world_hint=False)
Table = Annotated[str, Field(min_length=1, max_length=63, pattern=r"^[a-z][a-z0-9_]*$")]
Version = Annotated[int, Field(ge=0, le=100000)]


@server.tool(
    title="List lakehouse tables",
    annotations=_RO,
    description=(
        "List the Delta Lake tables with their current version, row count and columns. Call "
        "this first to learn the table and column names before lake_query_readonly. "
        "Read-only. Error: LAKE_UNAVAILABLE."
    ),
)
def lake_list_tables(ctx: Context) -> dict[str, Any]:
    return run_tool(ctx, lambda db, user: lake_service.list_tables())


@server.tool(
    title="Lakehouse table history",
    annotations=_RO,
    description=(
        "Show the commit history of one table: version, timestamp, operation and rows added. "
        "Use it to see what versions exist before comparing or time-travelling. Read-only."
    ),
)
def lake_table_history(ctx: Context, table: Table) -> dict[str, Any]:
    return run_tool(ctx, lambda db, user: lake_service.table_history(table))


@server.tool(
    title="Site climatology from the lakehouse",
    annotations=_RO,
    description=(
        "Wind climatology of one reference site by its code (e.g. 'cox_bazar', 'bob_north'): "
        "mean wind speed, quarterly means, monthly standard deviation, Weibull A and k, air "
        "density, and whether it is labelled. Read-only. Error: LAKE_UNAVAILABLE if the code "
        "is not in the lake."
    ),
)
def lake_site_climatology(
    ctx: Context, code: Annotated[str, Field(min_length=1, max_length=64)]
) -> dict[str, Any]:
    return run_tool(ctx, lambda db, user: lake_service.site_climatology(code))


@server.tool(
    title="Rank reference sites",
    annotations=_RO,
    description=(
        "Rank the reference sites by a metric (mean_ws_ms, weibull_a, monthly_std_ms, "
        "physics_cf, physics_aep_mwh or air_density), highest first, computed with SQL in "
        "DuckDB over the Delta table. Optional filters: state (e.g. 'BD') and labelled "
        "(true = US farms with measured generation, false = unlabelled screening sites). "
        "Optional table version for time travel. Read-only."
    ),
)
def lake_rank_sites(
    ctx: Context,
    metric: str = "mean_ws_ms",
    limit: Annotated[int, Field(ge=1, le=40)] = 10,
    state: Annotated[str | None, Field(default=None, max_length=2)] = None,
    labelled: bool | None = None,
    version: Version | None = None,
) -> dict[str, Any]:
    return run_tool(
        ctx,
        lambda db, user: lake_service.rank_sites(
            metric=metric, limit=limit, state=state, labelled=labelled, version=version
        ),
    )


@server.tool(
    title="Compare two table versions",
    annotations=_RO,
    description=(
        "Compare two versions of a table (time travel): row counts, how many rows were added "
        "or removed between them, and a sample of the added rows. Read-only."
    ),
)
def lake_compare_versions(
    ctx: Context, table: Table, from_version: Version, to_version: Version
) -> dict[str, Any]:
    return run_tool(
        ctx, lambda db, user: lake_service.compare_versions(table, from_version, to_version)
    )


@server.tool(
    title="Run a read-only SQL query",
    annotations=_RO,
    description=(
        "Run ONE read-only DuckDB SQL SELECT (or WITH ... SELECT) over the lakehouse tables "
        "(names from lake_list_tables). Optional versions maps a table name to the Delta "
        'version to read, e.g. {"reference_sites": 0}. Writes, file access, multiple '
        "statements and functions such as read_csv are rejected (QUERY_NOT_ALLOWED). At most "
        "1000 rows (default 200), 5 s."
    ),
)
def lake_query_readonly(
    ctx: Context,
    sql: Annotated[str, Field(min_length=1, max_length=4000)],
    versions: dict[str, int] | None = None,
    limit: Annotated[int, Field(ge=1, le=1000)] = 200,
) -> dict[str, Any]:
    return run_tool(
        ctx, lambda db, user: lake_service.query_readonly(sql, versions=versions, limit=limit)
    )
