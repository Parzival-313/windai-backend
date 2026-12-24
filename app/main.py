"""FastAPI application factory.

Run with: uvicorn app.main:app  (the compose `api` service does this for you).
"""

import logging
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from slowapi.errors import RateLimitExceeded

from app import __version__
from app.api.routers import (
    advisor,
    agents,
    analytics,
    anomaly_lab,
    auth,
    chat,
    demand,
    docs,
    financials,
    health,
    insights,
    reference_sites,
    showcase,
    site_design,
    sites,
    turbines,
    wind_map,
)
from app.core.config import get_settings
from app.core.errors import register_error_handlers
from app.core.logging import configure_logging, request_id_var
from app.core.memory import log_process_memory
from app.core.rate_limit import limiter, rate_limit_exceeded_handler
from app.db.session import get_sessionmaker
from app.mcp_server import build_mcp_asgi_app
from app.mcp_servers import build_extra_mcp_apps
from app.services import auth_service, ml_service, showcase_live

logger = logging.getLogger("app")

API_PREFIX = "/api/v1"


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    # Startup code goes before `yield`, shutdown code after it.
    # AsyncExitStack = a list of `defer`s: everything entered here is closed in reverse order
    # when the app stops. FastAPI does not run the lifespan of the MCP app, so its session
    # manager is started here ("Task group is not initialized" means this did not run).
    async with AsyncExitStack() as stack:
        settings = get_settings()
        logger.info("api starting", extra={"version": __version__, "env": settings.environment})
        if not settings.groq_models:
            logger.warning(
                "GROQ_MODELS is empty (models=%s); chat and summary endpoints will return 503",
                settings.groq_models,
            )
        ml_service.load_ml_correction()
        log_process_memory("startup", log=logger)
        if settings.admin_email and settings.admin_password:
            # First-start bootstrap. Migrations have already run (`alembic upgrade head`).
            with get_sessionmaker()() as db:
                auth_service.bootstrap_admin(db, settings)
        await stack.enter_async_context(app.state.mcp_session_manager.run())
        for manager in app.state.extra_mcp_session_managers:
            await stack.enter_async_context(manager.run())
        yield
        logger.info("api stopping")


def create_app() -> FastAPI:
    settings = get_settings()  # fails fast on bad / missing env
    configure_logging(settings.log_level)

    app = FastAPI(
        title="AEOLUS API",
        version=__version__,
        summary="Screening-level wind resource and energy assessment for Bangladesh.",
        lifespan=lifespan,
    )

    register_error_handlers(app)
    app.state.limiter = limiter  # slowapi looks the limiter up here
    app.add_exception_handler(RateLimitExceeded, rate_limit_exceeded_handler)  # type: ignore[arg-type]

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=False,  # bearer tokens in headers, no cookies
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "X-Request-ID"],
        expose_headers=["X-Request-ID", "Content-Disposition"],
    )

    @app.middleware("http")
    async def request_context(request: Request, call_next):  # type: ignore[no-untyped-def]
        rid = request.headers.get("X-Request-ID") or uuid.uuid4().hex
        token = request_id_var.set(rid)
        start = time.perf_counter()
        try:
            response = await call_next(request)
        finally:
            request_id_var.reset(token)
        ms = round((time.perf_counter() - start) * 1000, 1)
        showcase_live.traffic.add(response.status_code, ms)
        response.headers["X-Request-ID"] = rid
        logger.info(
            "request",
            extra={
                "requestId": rid,
                "method": request.method,
                "path": request.url.path,
                "status": response.status_code,
                "ms": ms,
            },
        )
        return response

    app.include_router(health.router)
    app.include_router(auth.router, prefix=API_PREFIX)
    app.include_router(turbines.router, prefix=API_PREFIX)
    app.include_router(sites.router, prefix=API_PREFIX)
    app.include_router(site_design.router, prefix=API_PREFIX)
    app.include_router(wind_map.router, prefix=API_PREFIX)
    app.include_router(reference_sites.router, prefix=API_PREFIX)
    app.include_router(docs.router, prefix=API_PREFIX)
    app.include_router(chat.router, prefix=API_PREFIX)
    app.include_router(advisor.router, prefix=API_PREFIX)
    app.include_router(anomaly_lab.router, prefix=API_PREFIX)
    app.include_router(analytics.router, prefix=API_PREFIX)
    app.include_router(financials.router, prefix=API_PREFIX)
    app.include_router(agents.router, prefix=API_PREFIX)
    app.include_router(insights.router, prefix=API_PREFIX)
    app.include_router(demand.router, prefix=API_PREFIX)
    app.include_router(showcase.router, prefix=API_PREFIX)
    app.include_router(showcase.admin, prefix=API_PREFIX)

    # MCP (Streamable HTTP) at exactly `/mcp`, outside API_PREFIX. The SDK app has one route;
    # it is added to our router rather than mounted so `/mcp` matches without a redirect and
    # unknown paths keep the API's JSON 404 shape. See app/mcp_server.py.
    mcp_app, app.state.mcp_session_manager = build_mcp_asgi_app()
    app.router.routes.extend(mcp_app.routes)
    # Four more MCP servers, each at its own path (/mcp/graph, /mcp/lakehouse, /mcp/forecast,
    # /mcp/finance); same Bearer-JWT check. See app/mcp_servers/.
    app.state.extra_mcp_session_managers = []
    for _path, extra_app, manager in build_extra_mcp_apps():
        app.router.routes.extend(extra_app.routes)
        app.state.extra_mcp_session_managers.append(manager)

    return app


app = create_app()
