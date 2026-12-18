"""Lakehouse analytics (Delta Lake + DuckDB, read-only). Same service as the MCP lakehouse tools."""

from typing import Annotated, Any

from fastapi import APIRouter, Query
from pydantic import BaseModel, ConfigDict, Field

from app.api.deps import CurrentUser
from app.lake import service

router = APIRouter(prefix="/analytics", tags=["analytics"])

_ERRORS: dict[int | str, dict[str, Any]] = {
    401: {"description": "Not authenticated / invalid token"},
    400: {"description": "QUERY_NOT_ALLOWED: the query is not read-only or not whitelisted"},
    503: {"description": "LAKE_UNAVAILABLE: the lakehouse is missing or unreadable"},
}


class QueryIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sql: str = Field(min_length=1, max_length=4000)
    versions: dict[str, int] | None = None
    limit: int = Field(default=200, ge=1, le=1000)


@router.get("/tables", summary="List lakehouse tables", responses=_ERRORS)
def tables(_: CurrentUser) -> dict[str, Any]:
    return service.list_tables()


@router.get("/tables/{name}/history", summary="Commit history of a table", responses=_ERRORS)
def history(name: str, _: CurrentUser) -> dict[str, Any]:
    return service.table_history(name)


@router.get("/tables/{name}/compare", summary="Compare two table versions", responses=_ERRORS)
def compare(
    name: str,
    _: CurrentUser,
    from_version: Annotated[int, Query(alias="from", ge=0)],
    to_version: Annotated[int, Query(alias="to", ge=0)],
) -> dict[str, Any]:
    return service.compare_versions(name, from_version, to_version)


@router.get("/rank", summary="Rank reference sites by a metric (SQL over Delta)", responses=_ERRORS)
def rank(
    _: CurrentUser,
    metric: str = "mean_ws_ms",
    limit: Annotated[int, Query(ge=1, le=40)] = 10,
    state: Annotated[str | None, Query(max_length=2)] = None,
    labelled: bool | None = None,
    version: Annotated[int | None, Query(ge=0)] = None,
) -> dict[str, Any]:
    return service.rank_sites(
        metric=metric, limit=limit, state=state, labelled=labelled, version=version
    )


@router.get("/climatology/{code}", summary="Climatology of one reference site", responses=_ERRORS)
def climatology(code: str, _: CurrentUser) -> dict[str, Any]:
    return service.site_climatology(code)


@router.post("/query", summary="Run one read-only SQL SELECT", responses=_ERRORS)
def query(body: QueryIn, _: CurrentUser) -> dict[str, Any]:
    return service.query_readonly(body.sql, versions=body.versions, limit=body.limit)
