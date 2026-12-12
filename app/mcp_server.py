"""AEOLUS MCP server (Model Context Protocol) — Streamable HTTP at `/mcp`.

Built with the official `mcp` Python SDK, version 2.x. In mcp 2 the class formerly called
`FastMCP` is `MCPServer` (`from mcp.server.mcpserver import MCPServer`); same idea: decorate
plain Python functions with `@mcp.tool()` and the SDK turns their type hints + docstring
into the JSON schema an AI client sees. Think of it as a Gin router whose "handlers" are
called by an LLM instead of a browser.

Tools call the existing service layer (`app/services/*`) directly — never the REST API over
HTTP — so the MCP and REST views of the data cannot drift apart.

How it is wired into FastAPI (see `app/main.py`):
- `build_mcp_asgi_app()` returns the SDK's Starlette app plus its session manager. FastAPI
  does not run a mounted app's lifespan, so `app.main.lifespan` starts the session manager
  itself (otherwise: "Task group is not initialized").
- The SDK's single route `/mcp` is added to the FastAPI router, so the URL is exactly `/mcp`
  (a `Mount("/mcp")` would only match `/mcp/...` and 307-redirect `/mcp`).

Authentication (S3): `McpAuthMiddleware` wraps only the `/mcp` route's endpoint (not the REST
API). It checks `Authorization: Bearer <access token>` with the same code as the REST API
(`auth_service.user_from_access_token`) and answers 401 in the API's error shape otherwise.
On success it stores the user id in the ASGI scope's `state`; a tool reads it back through its
`ctx: Context` parameter (`ctx.request_context.request` is the Starlette request of this POST).
A ContextVar would not work: in stateless mode the SDK may run the tool in its own task group.
"""

import uuid
from typing import Annotated, Any

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from pydantic import Field, ValidationError
from sqlalchemy.orm import Session
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.types import ASGIApp, Receive, Scope, Send

from app import __version__
from app.core.errors import AppError, FieldValidationError, UnauthorizedError, error_body
from app.db.session import get_sessionmaker
from app.models.user import User
from app.schemas import sites as site_schemas
from app.schemas.sites import SiteCreate
from app.schemas.turbines import TurbineClassOut
from app.services import auth_service, resource_service, site_service, turbine_service

MCP_PATH = "/mcp"
# Key in the ASGI scope's "state" dict (per request) holding the authenticated user's id.
USER_ID_STATE_KEY = "mcp_user_id"

mcp = MCPServer(
    name="aeolus",
    title="AEOLUS wind screening",
    version=__version__,
    instructions=(
        "AEOLUS is a screening-level wind resource and energy assessment tool for Bangladesh. "
        "Use these tools to read the user's saved wind-farm sites, the available turbine "
        "classes and a site's wind resource, and to create new sites. Results are demo screening "
        "data, not bankable. When a tool returns status 'not_available', tell the user the "
        "reason instead of inventing values."
    ),
)


def _not_available(reason: str) -> dict[str, Any]:
    return {"status": "not_available", "reason": reason}


# --- authentication -----------------------------------------------------------------


def _bearer_token(scope: Scope) -> str | None:
    """The token from `Authorization: Bearer <token>`, or None if absent / not Bearer."""
    for name, value in scope.get("headers", []):
        if name == b"authorization":
            scheme, _, token = value.decode("latin-1").partition(" ")
            token = token.strip()
            if scheme.lower() == "bearer" and token:
                return token
            return None
    return None


def _authenticate(token: str | None) -> uuid.UUID:
    """Same checks as the REST dependency `app.api.deps.get_current_user`.

    Raises `UnauthorizedError` (codes NOT_AUTHENTICATED, INVALID_TOKEN, TOKEN_EXPIRED).
    Sync (SQLAlchemy session), so the middleware runs it in a worker thread.
    """
    if token is None:
        raise UnauthorizedError("Missing bearer token.", code="NOT_AUTHENTICATED")
    with get_sessionmaker()() as db:
        return auth_service.user_from_access_token(db, token).id


class McpAuthMiddleware:
    """ASGI wrapper around the SDK's `/mcp` endpoint: no valid access JWT → 401.

    Like a Gin middleware on one route group: it runs before the handler, and either aborts
    with JSON or calls the next handler with the user id set (here in `scope["state"]`).
    OPTIONS passes through unauthenticated: browsers send CORS preflights without the
    `Authorization` header (FastAPI's CORSMiddleware normally answers them before this point).
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] == "OPTIONS":
            await self.app(scope, receive, send)
            return
        try:
            user_id = await run_in_threadpool(_authenticate, _bearer_token(scope))
        except UnauthorizedError as exc:
            response = JSONResponse(
                error_body(exc.code, exc.message, exc.details),
                status_code=exc.status_code,
                headers=exc.headers,  # WWW-Authenticate: Bearer
            )
            await response(scope, receive, send)
            return
        scope.setdefault("state", {})[USER_ID_STATE_KEY] = user_id
        await self.app(scope, receive, send)


def _current_user(ctx: Context, db: Session) -> User | None:
    """The authenticated caller of this tool call (set by `McpAuthMiddleware`), or None."""
    request = ctx.request_context.request
    scope = getattr(request, "scope", None) or {}
    user_id = scope.get("state", {}).get(USER_ID_STATE_KEY)
    if user_id is None:
        return None
    user = db.get(User, user_id)
    return user if user is not None and user.is_active else None


@mcp.tool(
    title="List my wind-farm sites",
    annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False),
    description=(
        "List every wind-farm site saved by the current AEOLUS user, with its id, name, centre "
        "(lat, lon), radius in metres, turbine count, turbine model, layout direction and the "
        "placed turbine positions. Use this first whenever the user asks which sites they have, "
        "refers to a site by name (to find its id), or before any tool that needs a site id. "
        "Takes no arguments. Returns {status: 'ok', count, sites} or {status: 'not_available', "
        "reason}."
    ),
)
def list_sites(ctx: Context) -> dict[str, Any]:
    # A sync tool: the SDK runs it in a worker thread, like FastAPI runs plain `def` routes.
    # `ctx` is injected by the SDK and is not part of the tool's input schema.
    with get_sessionmaker()() as db:
        user = _current_user(ctx, db)
        if user is None:
            return _not_available("No authenticated AEOLUS user for this request.")
        sites = [
            site_service.site_out(s).model_dump(mode="json", by_alias=True)
            for s in site_service.list_sites(db, user)
        ]
    return {"status": "ok", "count": len(sites), "sites": sites}


@mcp.tool(
    title="List turbine classes",
    annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False),
    description=(
        "List the generic wind-turbine classes AEOLUS supports (smallest first), with each "
        "class's id, name, rotor diameter D (m), hub height H (m), rated power (kW), cut-in / "
        "rated / cut-out wind speeds vin / vr / vout (m/s) and rotor speed range (rpm). Use "
        "this before create_site to pick a valid `model` id (create_site rejects unknown ids), "
        "or when the user asks which turbines are available or how big a class is. Read-only; "
        "takes no arguments. Returns {status: 'ok', count, turbineClasses}."
    ),
)
def list_turbine_classes(ctx: Context) -> dict[str, Any]:
    with get_sessionmaker()() as db:
        if _current_user(ctx, db) is None:
            return _not_available("No authenticated AEOLUS user for this request.")
        classes = [
            TurbineClassOut.model_validate(c).model_dump(mode="json", by_alias=True)
            for c in turbine_service.list_classes(db)
        ]
    return {"status": "ok", "count": len(classes), "turbineClasses": classes}


def _invalid(errors: list[dict[str, Any]]) -> ToolError:
    """A tool error listing `field: message (type)` lines, like REST's `details.fields`.

    The SDK turns a raised `ToolError` into a `CallToolResult` with `isError: true` and this
    text (prefixed "Error executing tool create_site: "), the same way it reports arguments
    that fail the input schema. Any other exception would be hidden as a generic crash.
    """
    lines = "; ".join(f"{e['field']}: {e['message']} ({e['type']})" for e in errors)
    return ToolError(f"Invalid input: {lines}")


# Argument types for create_site: the limits and defaults are SiteCreate's own constants
# (app/schemas/sites.py), so the input schema shows exactly what POST /api/v1/sites accepts.
_s = site_schemas  # short alias for the limits/defaults below
SiteName = Annotated[
    str,
    Field(
        min_length=1,
        max_length=_s.NAME_MAX,
        description=f"Site name, 1-{_s.NAME_MAX} characters (surrounding spaces are removed).",
    ),
]
Lat = Annotated[
    float,
    Field(
        ge=-_s.LAT_ABS_MAX,
        le=_s.LAT_ABS_MAX,
        allow_inf_nan=False,
        description="Latitude of the site centre in decimal degrees (WGS84). Bangladesh "
        "study region: 15.5 to 23.",
    ),
]
Lon = Annotated[
    float,
    Field(
        ge=-_s.LON_ABS_MAX,
        le=_s.LON_ABS_MAX,
        allow_inf_nan=False,
        description="Longitude of the site centre in decimal degrees (WGS84). Bangladesh "
        "study region: 89 to 93.",
    ),
]
Radius = Annotated[
    int,
    Field(
        ge=_s.RADIUS_MIN_M,
        le=_s.RADIUS_MAX_M,
        description="Radius of the site area in metres; turbines are placed inside it.",
    ),
]
Count = Annotated[
    int,
    Field(ge=_s.COUNT_MIN, le=_s.COUNT_MAX, description="Number of turbines to place."),
]
Model = Annotated[
    str,
    Field(description="Turbine class id from list_turbine_classes, e.g. 'g45'."),
]
LayoutDir = Annotated[
    int,
    Field(
        ge=0,
        le=_s.LAYOUT_DIR_MAX,
        description="Wind-from direction the turbine rows face, in degrees (0 = north, clockwise).",
    ),
]


@mcp.tool(
    title="Create a wind-farm site",
    annotations=ToolAnnotations(
        read_only_hint=False,
        destructive_hint=False,
        idempotent_hint=False,
        open_world_hint=False,
    ),
    description=(
        "CHANGES DATA: creates and saves a new wind-farm site for the current AEOLUS user and "
        "generates its turbine layout. Use this only when the user asks to create, add or save "
        "a site; do not call it to look something up (use list_sites), and do not call it "
        "twice for one request (each call creates another site). Only lat and lon are "
        "required; the others default to the same values as the REST API (name "
        f"'{_s.DEFAULT_NAME}', radius {_s.DEFAULT_RADIUS_M} m, count {_s.DEFAULT_COUNT}, model "
        f"'{_s.DEFAULT_MODEL}', layout_dir {_s.DEFAULT_LAYOUT_DIR}). Call list_turbine_classes "
        "first if the user names a turbine size, to pick a valid model id. Invalid input "
        "returns a tool error naming each bad field. Success returns {status: 'ok', site} "
        "with the created site (id, layout, turbines, warnings such as OUTSIDE_STUDY_REGION)."
    ),
)
def create_site(
    ctx: Context,
    lat: Lat,
    lon: Lon,
    name: SiteName = _s.DEFAULT_NAME,
    radius: Radius = _s.DEFAULT_RADIUS_M,
    count: Count = _s.DEFAULT_COUNT,
    model: Model = _s.DEFAULT_MODEL,
    layout_dir: LayoutDir = _s.DEFAULT_LAYOUT_DIR,
) -> dict[str, Any]:
    # The SDK has already checked types and limits against the input schema. SiteCreate runs
    # the REST body's own validators too (e.g. a name of only spaces), and the service checks
    # what needs the database (unknown turbine class) — the same code POST /sites runs.
    try:
        data = SiteCreate(
            name=name,
            lat=lat,
            lon=lon,
            radius=radius,
            count=count,
            model=model,
            layout_dir=layout_dir,
        )
    except ValidationError as exc:
        raise _invalid(
            [
                {
                    "field": ".".join(str(p) for p in err["loc"]),
                    "message": err["msg"],
                    "type": err["type"],
                }
                for err in exc.errors()
            ]
        ) from exc
    with get_sessionmaker()() as db:
        user = _current_user(ctx, db)
        if user is None:
            return _not_available("No authenticated AEOLUS user for this request.")
        try:
            site = site_service.create_site(db, user, data)
        except FieldValidationError as exc:
            raise _invalid(exc.details["fields"]) from exc
        except AppError as exc:
            raise ToolError(f"{exc.code}: {exc.message}") from exc
        out = site_service.site_out(site).model_dump(mode="json", by_alias=True)
    return {"status": "ok", "site": out}


# --- finding a site: by id or by name (S7) --------------------------------------------
#
# Decision (S7, Shadman): tools that work on one site take EITHER `site_id` (a UUID from
# list_sites) OR `site_name`. Both are plain strings defaulting to "" (no `anyOf/null` in the
# input schema, which Gemini-based clients handle poorly). A name matches the caller's sites
# case-insensitively, ignoring surrounding/repeated spaces and curly apostrophes; a seeded
# reference code such as "cox_bazar" (site_service.BD_SITE_NAMES) also matches the seeded
# site name ("Cox's Bazar"). Exactly one match is required; 0 or >1 → tool error.

SiteIdArg = Annotated[
    str,
    Field(
        max_length=64,
        description="The site's id (UUID) from list_sites. Give this OR site_name, not both.",
    ),
]
SiteNameArg = Annotated[
    str,
    Field(
        max_length=100,
        description=(
            "The site's name as shown by list_sites, e.g. \"Cox's Bazar\" (case-insensitive), or "
            "a seeded reference code such as 'cox_bazar'. Must match exactly one of the user's "
            "sites. Give this OR site_id, not both."
        ),
    ),
]


def _norm_name(value: str) -> str:
    return " ".join(value.replace("’", "'").casefold().split())


def _resolve_site_id(db: Session, user: User, site_id: str, site_name: str) -> uuid.UUID:
    """The id of one of the caller's sites, from `site_id` or `site_name` (tool error if not)."""
    site_id, site_name = site_id.strip(), site_name.strip()
    if bool(site_id) == bool(site_name):
        raise ToolError(
            "Invalid input: give exactly one of site_id or site_name (call list_sites to see "
            "the user's sites)."
        )
    if site_id:
        try:
            return uuid.UUID(site_id)
        except ValueError as exc:
            raise _invalid(
                [
                    {
                        "field": "site_id",
                        "message": "Input should be a valid UUID",
                        "type": "uuid_parsing",
                    }
                ]
            ) from exc
    wanted = {_norm_name(site_name)}
    codes = {code.casefold(): name for code, name in site_service.BD_SITE_NAMES.items()}
    if site_name.casefold() in codes:
        wanted.add(_norm_name(codes[site_name.casefold()]))
    matches = [s for s in site_service.list_sites(db, user) if _norm_name(s.name) in wanted]
    if not matches:
        raise ToolError(
            f"SITE_NOT_FOUND: the user has no site named '{site_name}'. Call list_sites to see "
            "the user's sites (run seed-sites to create the Bangladesh demo sites)."
        )
    if len(matches) > 1:
        ids = ", ".join(str(s.id) for s in matches)
        raise ToolError(
            f"AMBIGUOUS_SITE_NAME: {len(matches)} of the user's sites are named '{site_name}' "
            f"(ids: {ids}). Ask the user which one, then pass its site_id."
        )
    return matches[0].id


@mcp.tool(
    title="Get a site's wind resource",
    annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False),
    description=(
        "Get the screening-level wind resource for one of the user's saved sites: Weibull scale "
        "weibull_a (m/s) and shape weibull_k, mean wind speed mean_ws_ms (m/s), dominant wind "
        "direction dominant_dir_deg, quarterly mean wind speeds, monthly_std_ms, air_density "
        "(kg/m3) and matched_reference (the nearest reference site it comes from, with "
        "distance_m). Use this when the user asks about the wind, wind speed, Weibull "
        "parameters, wind direction or resource of a site. Identify the site by site_id (from "
        "list_sites) or by site_name, e.g. \"Cox's Bazar\" or the code 'cox_bazar'; if unsure "
        "of the name, call list_sites first. Read-only. Returns {status: 'ok', site_id, "
        "matched_reference, weibull_a, weibull_k, mean_ws_ms, dominant_dir_deg, "
        "quarterly_mean_ws, monthly_std_ms, air_density, disclaimer} - the same values as "
        "GET /api/v1/sites/{id}/resource. Unknown site or name → tool error. Always pass on "
        "the disclaimer (demo screening data, not bankable)."
    ),
)
def get_site_resource(
    ctx: Context, site_id: SiteIdArg = "", site_name: SiteNameArg = ""
) -> dict[str, Any]:
    with get_sessionmaker()() as db:
        user = _current_user(ctx, db)
        if user is None:
            return _not_available("No authenticated AEOLUS user for this request.")
        sid = _resolve_site_id(db, user, site_id, site_name)
        try:
            # Same service call as REST GET /sites/{id}/resource (owner-scoped: another
            # user's site is SITE_NOT_FOUND, exactly like the REST 404).
            out = resource_service.get_site_resource(db, user, sid)
        except AppError as exc:
            raise ToolError(f"{exc.code}: {exc.message}") from exc
    return {"status": "ok", **out.model_dump(mode="json")}


def build_mcp_asgi_app() -> tuple[Starlette, StreamableHTTPSessionManager]:
    """Create a fresh Streamable HTTP app and its session manager (one per FastAPI app).

    A session manager's `run()` may be entered only once, and tests build a new FastAPI app
    per test, so this is called from `create_app()`, not at import time.

    - `stateless_http=True`: no `Mcp-Session-Id` to keep; each POST stands alone. Survives
      Render restarts/sleeps and keeps memory flat (no per-client session state).
    - `json_response=True`: POST answers are plain `application/json` instead of an SSE
      stream. Both are standard Streamable HTTP; JSON is simpler for Postman and tests.
    - DNS-rebinding protection off: the SDK would otherwise accept only `localhost` Host
      headers, which breaks Render. It guards unauthenticated local servers against malicious
      web pages; `/mcp` requires a Bearer JWT, which a browser never attaches on its own.
    - The SDK's `/mcp` route is replaced by one whose endpoint is wrapped in
      `McpAuthMiddleware`; every other route (none today) is kept as is.
    """
    starlette_app = mcp.streamable_http_app(
        streamable_http_path=MCP_PATH,
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
    routes = starlette_app.router.routes
    for i, route in enumerate(routes):
        if isinstance(route, Route) and route.path == MCP_PATH:
            routes[i] = Route(MCP_PATH, endpoint=McpAuthMiddleware(route.endpoint))
            break
    else:  # pragma: no cover - would mean the SDK changed how it builds the app
        raise RuntimeError(f"MCP route {MCP_PATH} not found in the SDK app")
    return starlette_app, mcp.session_manager
