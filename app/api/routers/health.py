from fastapi import APIRouter, Response, status

from app import __version__
from app.schemas.health import HealthOut
from app.services import health_service

router = APIRouter(tags=["health"])


@router.get(
    "/health",
    response_model=HealthOut,
    summary="Service health (no auth)",
    responses={503: {"model": HealthOut, "description": "A dependency is down"}},
)
def health(response: Response) -> HealthOut:
    db = health_service.check_db()
    rds = health_service.check_redis()
    healthy = db == "ok" and rds == "ok"
    if not healthy:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return HealthOut(status="ok" if healthy else "degraded", db=db, redis=rds, version=__version__)


@router.get(
    "/health/components",
    summary="Optional components: Neo4j graph and Delta lakehouse (no auth)",
)
def health_components() -> dict[str, str]:
    """Status of the optional components. Never fails: `not_configured` is a normal state.

    Separate from `/health` on purpose, so the deployment health check does not depend on them.
    """
    from app.graph import client as graph_client
    from app.lake import reader as lake_reader

    return {"graph": graph_client.status(), "lake": lake_reader.status()}
