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

import re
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
from app.schemas.docs import DocSearchOut
from app.schemas.ranking import RankMetric
from app.schemas.sites import SiteCreate
from app.schemas.turbines import TurbineClassOut
from app.services import (
    auth_service,
    design_tools,
    ml_service,
    rag_service,
    ranking_service,
    resource_service,
    site_service,
    study_grid,
    turbine_service,
    yield_service,
)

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
        "classes and a site's wind resource, to estimate a site's energy yield (physics and "
        "AI-corrected values together), to rank the 10 Bangladesh reference sites, to search "
        "the AEOLUS methodology documentation, and to create new sites. Results are demo "
        "screening data, not bankable. When a tool returns status 'not_available', tell the "
        "user the reason instead of inventing values."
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
            site = site_service.create_site(
                db, user, data, origin="assistant", ai_note="Created by an MCP client."
            )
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
    """Name key that ignores case, punctuation and a possessive 's: "Cox Bazar", "cox's bazar"
    and "Cox’s Bazar" all match (models rarely reproduce the apostrophe)."""
    words = re.sub(r"[^\w]+", " ", value.casefold()).split()
    return " ".join(w for w in words if w != "s")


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
        "(kg/m3) and matched_reference (the study-area grid cell or the nearest reference site "
        "it comes from, with "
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


# --- yield, docs search and ranking (SB1) ---------------------------------------------
#
# Each tool calls the same service function as its REST twin, so the numbers cannot differ:
# estimate_yield = GET /sites/{id}/yield + /yield/ml, search_docs = GET /docs/search,
# rank_sites = GET /reference-sites/rank. No calculation happens in this file.


@mcp.tool(
    title="Estimate a site's energy yield",
    annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False),
    description=(
        "Estimate the annual energy yield (AEP, MWh/year) and capacity factor (CF) of one of "
        "the user's saved sites. Returns the PHYSICS result and the AI-CORRECTED result "
        "together: physics {physics_aep_mwh, physics_cf} (power curve + Weibull) and ml "
        "{physics_cf, factor, corrected_aep_mwh, corrected_cf, range_cf {low, high}, "
        "extrapolating, model, caveat}. Always report both, never only one. If extrapolating "
        "is true the site's mean wind speed is outside the range the AI model was trained on, "
        "so say the corrected value is an extrapolation and less reliable. Use this when the "
        "user asks about yield, energy, AEP, capacity factor or production of a site. Identify "
        'the site by site_id (from list_sites) or by site_name, e.g. "Cox\'s Bazar" or the '
        "code 'cox_bazar'. Read-only. Returns {status: 'ok', physics, ml, extrapolating, "
        "disclaimer} - the same values as GET /api/v1/sites/{id}/yield and /yield/ml. Unknown "
        "site or name -> tool error. Always pass on the disclaimer (demo screening data, not "
        "bankable)."
    ),
)
def estimate_yield(
    ctx: Context, site_id: SiteIdArg = "", site_name: SiteNameArg = ""
) -> dict[str, Any]:
    with get_sessionmaker()() as db:
        user = _current_user(ctx, db)
        if user is None:
            return _not_available("No authenticated AEOLUS user for this request.")
        sid = _resolve_site_id(db, user, site_id, site_name)
        try:
            # Same two service calls as REST /yield and /yield/ml (owner-scoped).
            physics = yield_service.get_site_yield(db, user, sid)
            ml = ml_service.get_site_yield_ml(db, user, sid)
        except AppError as exc:
            raise ToolError(f"{exc.code}: {exc.message}") from exc
    return {
        "status": "ok",
        "physics": physics.model_dump(mode="json"),
        "ml": ml.model_dump(mode="json"),
        "extrapolating": ml.extrapolating,
        "disclaimer": ml.disclaimer,
    }


DocsQuery = Annotated[
    str,
    Field(
        min_length=1,
        max_length=500,
        description="Natural-language question or keywords to look up in the AEOLUS docs.",
    ),
]
DocsLimit = Annotated[
    int,
    Field(
        ge=1,
        le=20,
        description=f"Maximum number of documentation chunks to return (default "
        f"{rag_service.DEFAULT_TOP_K}).",
    ),
]


@mcp.tool(
    title="Search the AEOLUS documentation",
    annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False),
    description=(
        "Semantic search over the AEOLUS methodology, data and caveat documentation (physics "
        "yield method, AI correction, data notes, limits). Use this when the user asks how "
        "AEOLUS computes something, what a caveat or term means, or why a value is what it is. "
        "Quote only what the returned chunks say; do not invent documentation. Arguments: "
        "query (1-500 characters) and optional limit (1-20, default 4). Read-only. Returns "
        "{status: 'ok', query, count, results: [{source, content, score}]} - the same as "
        "GET /api/v1/docs/search; score is cosine similarity, higher is closer, and count 0 "
        "means nothing matched. If search cannot run (documentation search unavailable) it "
        "returns a tool error 'RAG_UNAVAILABLE: ...'; tell the user it is unavailable and do "
        "not make up an answer. Documentation describes demo screening data, not bankable."
    ),
)
def search_docs(
    ctx: Context, query: DocsQuery, limit: DocsLimit = rag_service.DEFAULT_TOP_K
) -> dict[str, Any]:
    with get_sessionmaker()() as db:
        if _current_user(ctx, db) is None:
            return _not_available("No authenticated AEOLUS user for this request.")
        try:
            hits = rag_service.search_docs(db, query, limit=limit)
        except FieldValidationError as exc:
            # The REST parameter is called `q`; the tool's argument is `query`.
            raise _invalid(
                [
                    {**f, "field": "query" if f["field"] == "q" else f["field"]}
                    for f in exc.details["fields"]
                ]
            ) from exc
        except rag_service.RagUnavailableError as exc:
            # REST returns the provider-specific message; the tool says only that search is
            # unavailable (no provider name, status code, URL or key problem is revealed).
            raise ToolError(
                "RAG_UNAVAILABLE: Documentation search is not available right now. Try again later."
            ) from exc
        except AppError as exc:
            raise ToolError(f"{exc.code}: {exc.message}") from exc
    out = DocSearchOut(query=query.strip(), count=len(hits), results=hits)
    return {"status": "ok", **out.model_dump(mode="json")}


SortByArg = Annotated[
    RankMetric,
    Field(
        description=(
            "Metric to rank by, highest first: physics_cf, corrected_cf (capacity factors), "
            "mean_ws_ms (mean wind speed), physics_aep_mwh or corrected_aep_mwh (annual energy)."
        )
    ),
]
TurbineClassArg = Annotated[
    str,
    Field(
        min_length=1,
        max_length=32,
        description="Turbine class id from list_turbine_classes, e.g. 'g36' (default).",
    ),
]


@mcp.tool(
    title="Rank the Bangladesh reference sites",
    annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False),
    description=(
        "Rank the 10 Bangladesh reference sites (the seeded demo locations, not the user's own "
        "saved sites) under one turbine class, best first. Each site shows physics values "
        "(physics_cf, physics_aep_mwh) AND AI-corrected values (corrected_cf, "
        "corrected_aep_mwh, range_cf) together, plus mean_ws_ms and an extrapolating flag; "
        "always report both and say when a site is extrapolating (outside the AI model's "
        "training range, so its corrected value is less reliable). Use this when the user asks "
        "which site is best, windiest, highest or lowest, or for a ranking. Arguments: sort_by "
        "(one of physics_cf, corrected_cf, mean_ws_ms, physics_aep_mwh, corrected_aep_mwh; "
        "default physics_cf) and turbine_class_id (default 'g36'; see list_turbine_classes). "
        "Read-only. Returns {status: 'ok', count, sort_by, turbine_class_id, rated_power_kw, "
        "sites, model, caveat, disclaimer} - the same as GET /api/v1/reference-sites/rank. "
        "Unknown turbine class -> tool error. Always pass on the disclaimer (demo screening "
        "data, not bankable)."
    ),
)
def rank_sites(
    ctx: Context,
    sort_by: SortByArg = ranking_service.DEFAULT_SORT_BY,
    turbine_class_id: TurbineClassArg = ranking_service.DEFAULT_TURBINE_CLASS_ID,
) -> dict[str, Any]:
    with get_sessionmaker()() as db:
        if _current_user(ctx, db) is None:
            return _not_available("No authenticated AEOLUS user for this request.")
        try:
            out = ranking_service.rank_bangladesh_sites(
                db, sort_by=sort_by, turbine_class_id=turbine_class_id
            )
        except AppError as exc:
            raise ToolError(f"{exc.code}: {exc.message}") from exc
    return {"status": "ok", **out.model_dump(mode="json")}


# --- site design (AI site-design feature, part 3) -----------------------------------------
#
# Same rules as the chat assistant (app/services/design_tools.py): these tools never change
# or delete an existing site. create_best_site / create_site_variant / merge_sites make NEW
# sites (origin "assistant"); propose_delete_site only proposes, for assistant sites, and
# there is deliberately no MCP tool to apply a proposal: only the user applies it.

RegionArg = Annotated[
    str,
    Field(
        max_length=32,
        description=(
            "Region code: bay_of_bengal (default), chittagong_coast, southern_tip or bangladesh."
        ),
    ),
]
NearArg = Annotated[
    str,
    Field(
        max_length=60,
        description="Search around this place instead of the region: one of the user's sites or "
        f"{', '.join(study_grid.PLACES)}.",
    ),
]
WithinArg = Annotated[float, Field(ge=0, le=400, description="Radius (km) around near; 0 = 60.")]
PriorityArg = Annotated[
    str,
    Field(
        max_length=20,
        description=f"What matters besides energy: {', '.join(study_grid.TOLERANCE)}.",
    ),
]
MaxDepthArg = Annotated[
    float,
    Field(ge=0, le=1000, description="Deepest sea (m); 0 = 50, fixed foundations. More: floating."),
]
MetricArg = Annotated[
    str,
    Field(
        max_length=32,
        description=(
            "What 'best' means: physics_cf (conservative), corrected_cf (AI upper range), "
            "mean_ws_ms or physics_aep_mwh. '' = physics_cf, or physics_aep_mwh when only a "
            "budget is given."
        ),
    ),
]
OptModel = Annotated[
    str, Field(max_length=32, description="Turbine class id (e.g. g62); '' = choose / keep.")
]
OptCount = Annotated[int, Field(ge=0, le=80, description="Number of turbines; 0 = default / keep.")]
OptTargetMw = Annotated[
    float,
    Field(ge=0, description="Installed capacity wanted in MW (sets the count); 0 = none."),
]
OptBudget = Annotated[float, Field(ge=0, description="Most the build may cost, in BDT; 0 = none.")]
OptCapex = Annotated[
    float,
    Field(
        ge=0,
        le=2_000_000_000,
        description="Build cost per MW in BDT; 0 = the illustrative default assumption.",
    ),
]
OptName = Annotated[str, Field(max_length=48, description="Name for the new site; '' = automatic.")]
OptNote = Annotated[str, Field(max_length=300, description="One sentence: why this site was made.")]


def _design_call(ctx: Context, name: str, args: dict[str, Any], site=("", "")) -> dict[str, Any]:
    """Run one design tool for the caller; tool errors become ToolError, app frames dropped."""
    with get_sessionmaker()() as db:
        user = _current_user(ctx, db)
        if user is None:
            return _not_available("No authenticated AEOLUS user for this request.")
        if any(site):
            args = {**args, "site": str(_resolve_site_id(db, user, *site))}
        result = design_tools.execute(db, user, name, args)
    if "error" in result:
        raise ToolError(f"{result['error']}: {result['message']}")
    view, action = design_tools.split_action(result)
    view.pop("status", None)  # MCP results use status "ok" / "not_available"
    if action and action.get("type") == "delete_proposal":
        view["proposed_only"] = True
        view["proposal_id"] = action["proposalId"]
        view["expires_at"] = action["expiresAt"]
        view["how_to_apply"] = (
            "Only the user can apply it: the AEOLUS app, or POST "
            '/api/v1/site-design/proposals/apply with {"proposalId": ...}.'
        )
    return {"status": "ok", **view}


def _drop_empty(**kwargs: Any) -> dict[str, Any]:
    return {k: v for k, v in kwargs.items() if v not in ("", 0, None)}


_DESIGN_NOTE = (
    "The search covers every ~5 km sea cell of Bangladesh's waters (ERA5 wind, GEBCO depth, "
    "past cyclones, sea borders); data_note says what is not checked. Pass on the disclaimer "
    "(demo screening data, not bankable)."
)


@mcp.tool(
    title="Suggest locations for a new site",
    annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False),
    description=(
        "Search the sea for the best places for a NEW wind site, each with its depth, distance "
        "to the coast, past cyclones, best turbine class, suggested turbine count and layout "
        "direction, physics and "
        "AI yield, and whether one of the user's sites is already nearby. Saves nothing. "
        + _DESIGN_NOTE
    ),
)
def suggest_site_locations(
    ctx: Context,
    region: RegionArg = "bay_of_bengal",
    near: NearArg = "",
    within_km: WithinArg = 0,
    priority: PriorityArg = "balanced",
    max_depth_m: MaxDepthArg = 0,
    metric: MetricArg = "",
    turbine_class_id: OptModel = "",
    count: OptCount = 0,
    target_mw: OptTargetMw = 0,
    budget_bdt: OptBudget = 0,
    capex_bdt_per_mw: OptCapex = 0,
) -> dict[str, Any]:
    return _design_call(
        ctx,
        "suggest_site_locations",
        _drop_empty(
            region=region,
            near=near,
            within_km=within_km,
            priority=priority,
            max_depth_m=max_depth_m,
            metric=metric,
            turbine_class_id=turbine_class_id,
            count=count,
            target_mw=target_mw,
            budget_bdt=budget_bdt,
            capex_bdt_per_mw=capex_bdt_per_mw,
        ),
    )


@mcp.tool(
    title="Check a location",
    annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False),
    description=(
        "Check one place for a wind site: sea depth, distance to the coast, cautions (borders, "
        "protected forest, too deep), yield and how it compares with the rest of the sea. Give "
        "near (a coastal place or saved site) OR lat and lon. Saves nothing. " + _DESIGN_NOTE
    ),
)
def check_location(
    ctx: Context,
    near: NearArg = "",
    lat: Annotated[float, Field(ge=-90, le=90)] = 0,
    lon: Annotated[float, Field(ge=-180, le=180)] = 0,
) -> dict[str, Any]:
    args = {"near": near} if near else {"lat": lat, "lon": lon}
    return _design_call(ctx, "check_location", args)


@mcp.tool(
    title="Suggest changes for a site",
    annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False),
    description=(
        "Suggest changes for one of the user's sites: other turbine classes at the same place "
        "and better sea locations nearby, each with the change in annual energy. Changes "
        "nothing; to act on a suggestion use create_site_variant (a new site). Give site_id OR "
        "site_name."
    ),
)
def suggest_site_changes(
    ctx: Context, site_id: SiteIdArg = "", site_name: SiteNameArg = ""
) -> dict[str, Any]:
    return _design_call(ctx, "suggest_site_changes", {}, site=(site_id, site_name))


@mcp.tool(
    title="Create the best site in a region",
    annotations=ToolAnnotations(
        read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False
    ),
    description=(
        "CHANGES DATA: creates a NEW site (marked as made by the assistant) at the best "
        "place found in the sea area, e.g. 'create the best site in the Bay of Bengal' or, with "
        "target_mw or budget_bdt, for a capacity or a budget. Picks "
        "the turbine class, layout direction and radius unless given. Call once per request. "
        "Returns the new site's summary, its physics and AI yield, and warnings. " + _DESIGN_NOTE
    ),
)
def create_best_site(
    ctx: Context,
    region: RegionArg = "bay_of_bengal",
    near: NearArg = "",
    within_km: WithinArg = 0,
    priority: PriorityArg = "balanced",
    max_depth_m: MaxDepthArg = 0,
    metric: MetricArg = "",
    turbine_class_id: OptModel = "",
    count: OptCount = 0,
    target_mw: OptTargetMw = 0,
    budget_bdt: OptBudget = 0,
    capex_bdt_per_mw: OptCapex = 0,
    name: OptName = "",
) -> dict[str, Any]:
    return _design_call(
        ctx,
        "create_best_site",
        _drop_empty(
            region=region,
            near=near,
            within_km=within_km,
            priority=priority,
            max_depth_m=max_depth_m,
            metric=metric,
            turbine_class_id=turbine_class_id,
            count=count,
            target_mw=target_mw,
            budget_bdt=budget_bdt,
            capex_bdt_per_mw=capex_bdt_per_mw,
            name=name,
        ),
    )


@mcp.tool(
    title="Create a variant of a site",
    annotations=ToolAnnotations(
        read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False
    ),
    description=(
        "CHANGES DATA: the safe way to 'edit' a site. Creates a NEW site copied from one of the "
        "user's sites with the given changes (turbine class, count, centre, radius, layout "
        "direction); the original is NOT changed. With no changes it is an exact copy. Give "
        "site_id OR site_name. Returns the new site and its yield next to the original's."
    ),
)
def create_site_variant(
    ctx: Context,
    site_id: SiteIdArg = "",
    site_name: SiteNameArg = "",
    turbine_class_id: OptModel = "",
    count: OptCount = 0,
    lat: Annotated[float, Field(ge=-90, le=90, description="New centre latitude; 0 = keep.")] = 0,
    lon: Annotated[
        float, Field(ge=-180, le=180, description="New centre longitude; 0 = keep.")
    ] = 0,
    radius_m: Annotated[int, Field(ge=0, le=6000, description="Radius in m; 0 = keep.")] = 0,
    layout_dir_deg: Annotated[
        int, Field(ge=-1, le=359, description="Layout direction in degrees; -1 = keep.")
    ] = -1,
    name: OptName = "",
    note: OptNote = "",
) -> dict[str, Any]:
    args = _drop_empty(
        turbine_class_id=turbine_class_id,
        count=count,
        lat=lat,
        lon=lon,
        radius_m=radius_m,
        name=name,
        note=note,
    )
    if layout_dir_deg >= 0:
        args["layout_dir_deg"] = layout_dir_deg
    return _design_call(ctx, "create_site_variant", args, site=(site_id, site_name))


@mcp.tool(
    title="Merge sites into a new site",
    annotations=ToolAnnotations(
        read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False
    ),
    description=(
        "CHANGES DATA: creates a NEW site holding the turbines of 2-5 of the user's sites at "
        "their exact positions; the original sites are kept. The sites must be close (merged "
        "radius at most 6 km, at most 80 turbines). If they use different turbine classes, "
        "give turbine_class_id. site_ids are ids or names from list_sites."
    ),
)
def merge_sites(
    ctx: Context,
    site_ids: Annotated[
        list[str],
        Field(min_length=2, max_length=5, description="2-5 site ids or names from list_sites."),
    ],
    turbine_class_id: OptModel = "",
    name: OptName = "",
    note: OptNote = "",
) -> dict[str, Any]:
    return _design_call(
        ctx,
        "merge_sites",
        {"sites": site_ids, **_drop_empty(turbine_class_id=turbine_class_id, name=name, note=note)},
    )


@mcp.tool(
    title="Propose deleting a site",
    annotations=ToolAnnotations(
        read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=False
    ),
    description=(
        "Proposes deleting a site the assistant created; NOTHING is deleted. Only the user can "
        "apply the proposal (in the AEOLUS app, or POST /api/v1/site-design/proposals/apply). "
        "The user's own sites and the sample sites cannot be proposed (SITE_PROTECTED). Tell "
        "the user it is only a proposal. Give site_id OR site_name."
    ),
)
def propose_delete_site(
    ctx: Context, site_id: SiteIdArg = "", site_name: SiteNameArg = ""
) -> dict[str, Any]:
    return _design_call(ctx, "propose_delete_site", {}, site=(site_id, site_name))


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
