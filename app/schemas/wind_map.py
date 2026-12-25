"""Wind map (GWA) — display only. See app/services/gwa_service.py."""

from datetime import datetime

from pydantic import Field

from app.schemas.base import CamelModel


class LegendStopOut(CamelModel):
    ws_ms: float = Field(..., description="Wind speed at this colour stop (m/s).")
    color: str = Field(..., description="Hex colour, e.g. #2a78b6.")


class WindMapOut(CamelModel):
    source: str = Field("Global Wind Atlas", description="Data source.")
    height_m: int = Field(..., description="Height above ground or sea (m).")
    variable: str = Field("mean_wind_speed", description="Long-term mean wind speed (m/s).")
    bounds: list[float] = Field(..., description="[west, south, east, north] in degrees.")
    resolution_deg: float = Field(..., description="Pixel size of the image (degrees).")
    image_url: str = Field(..., description="PNG overlay (path under the API base).")
    legend: list[LegendStopOut]
    attribution: str
    note: str = Field(..., description="Display only; not used in calculations.")
    display_only: bool = True
    fetched_at: datetime = Field(..., description="When the GWA file was downloaded.")


class WindMapPointOut(CamelModel):
    lat: float
    lon: float
    height_m: int
    mean_ws_ms: float | None = Field(
        None, description="GWA mean wind speed (m/s); null outside the map or over no data."
    )
    resolution_deg: float
    note: str
    display_only: bool = True
