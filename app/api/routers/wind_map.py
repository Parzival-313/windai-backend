"""`/api/v1/wind-map` — the Global Wind Atlas map for the dashboard's Wind map view.

DISPLAY ONLY: nothing in AEOLUS calculates from these values. No sign-in needed: GWA is open
data (CC BY 4.0), and a map image is loaded by the map library, which sends no token.
"""

from typing import Annotated

from fastapi import APIRouter, Query, Request, Response
from fastapi.concurrency import run_in_threadpool

from app.core.rate_limit import limiter
from app.schemas.wind_map import LegendStopOut, WindMapOut, WindMapPointOut
from app.services import gwa_service

router = APIRouter(prefix="/wind-map", tags=["wind map"])

_503 = {503: {"description": "GWA unreachable and nothing cached (WIND_MAP_UNAVAILABLE)"}}
IMAGE_PATH = "/wind-map/gwa.png"


@router.get(
    "/gwa",
    response_model=WindMapOut,
    summary="GWA wind map: bounds, legend, image URL (display only)",
    responses=_503,
)
@limiter.limit("60/minute")
async def gwa_map(request: Request) -> WindMapOut:
    wm = await run_in_threadpool(gwa_service.get_wind_map)
    g = wm.png_grid
    return WindMapOut(
        height_m=gwa_service.HEIGHT_M,
        bounds=[round(g.west, 5), round(g.south, 5), round(g.east, 5), round(g.north, 5)],
        resolution_deg=round(g.res_lon, 6),
        image_url=IMAGE_PATH,
        legend=[LegendStopOut(ws_ms=s, color=c) for s, c in gwa_service.LEGEND],
        attribution=gwa_service.ATTRIBUTION,
        note=gwa_service.NOTE,
        fetched_at=wm.fetched_at,
    )


@router.get(
    "/gwa.png",
    response_class=Response,
    summary="GWA wind map image (PNG, transparent outside the data)",
    responses={200: {"content": {"image/png": {}}}, **_503},
)
@limiter.limit("60/minute")
async def gwa_png(request: Request) -> Response:
    wm = await run_in_threadpool(gwa_service.get_wind_map)
    return Response(
        content=wm.png,
        media_type="image/png",
        headers={"Cache-Control": "public, max-age=86400"},
    )


@router.get(
    "/gwa/point",
    response_model=WindMapPointOut,
    summary="GWA mean wind speed at one point (display only)",
    responses=_503,
)
@limiter.limit("240/minute")
async def gwa_point(
    request: Request,
    lat: Annotated[float, Query(ge=-90, le=90)],
    lon: Annotated[float, Query(ge=-180, le=180)],
) -> WindMapPointOut:
    wm = await run_in_threadpool(gwa_service.get_wind_map)
    value = wm.point_grid.at(lat, lon)
    return WindMapPointOut(
        lat=lat,
        lon=lon,
        height_m=gwa_service.HEIGHT_M,
        mean_ws_ms=None if value is None else round(value, 2),
        resolution_deg=round(wm.point_grid.res_lon, 6),
        note=gwa_service.NOTE,
    )
