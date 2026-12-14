"""External hourly wind forecast service using Open-Meteo and Redis caching.

Fetches hourly wind speed and direction at the nearest documented Open-Meteo forecast
height (`10`, `80`, `120`, or `180` m above ground) without silent vertical shear
scaling, converts wind speed to expected turbine power using `app.physics.power.power_kw`,
and serves stale Redis cache entries with `stale=True` if the upstream provider fails.
"""

import json
import logging
import math
import time
import uuid
from datetime import UTC, datetime
from typing import Any

import httpx
import redis
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import AppError
from app.models.site import Site
from app.models.turbine_class import TurbineClass
from app.models.user import User
from app.physics import power
from app.schemas.forecast import ForecastHours, ForecastPointOut, SiteForecastOut
from app.services import site_service

logger = logging.getLogger(__name__)

# Documented hourly wind heights on Open-Meteo /v1/forecast
# (verified against open-meteo.com/en/docs).
OPEN_METEO_WIND_HEIGHTS_M: tuple[int, ...] = (10, 80, 120, 180)
FORECAST_SOURCE = (
    "Open-Meteo Weather Forecast API (CC BY 4.0, external weather model — "
    "not an AEOLUS trained model)"
)


class _ForecastProviderError(Exception):
    """Internal marker for upstream Open-Meteo fetch/parse failures."""


def _now_epoch() -> float:
    return time.time()


def _now_utc() -> datetime:
    return datetime.now(UTC)


def select_wind_height_m(hub_height_m: float) -> int:
    """Return the nearest documented Open-Meteo wind height (deterministic lower tie-break)."""
    return min(OPEN_METEO_WIND_HEIGHTS_M, key=lambda h: (abs(h - hub_height_m), h))


def _extract_coordinates(site: Site) -> tuple[float, float]:
    if site.center is None:
        raise AppError(
            "Site is missing valid geographic coordinates required for wind forecast.",
            code="FORECAST_MISSING_COORDINATES",
            status_code=422,
            details={"site_id": str(site.id)},
        )
    try:
        lat, lon = site_service.point_lat_lon(site.center)
    except Exception as exc:  # noqa: BLE001
        raise AppError(
            "Site is missing valid geographic coordinates required for wind forecast.",
            code="FORECAST_MISSING_COORDINATES",
            status_code=422,
            details={"site_id": str(site.id)},
        ) from exc

    if not (
        math.isfinite(lat)
        and math.isfinite(lon)
        and -90.0 <= lat <= 90.0
        and -180.0 <= lon <= 180.0
    ):
        raise AppError(
            "Site is missing valid geographic coordinates required for wind forecast.",
            code="FORECAST_MISSING_COORDINATES",
            status_code=422,
            details={"site_id": str(site.id)},
        )
    return float(lat), float(lon)


def _load_and_validate_power_curve(db: Session, site: Site) -> TurbineClass:
    class_id = (site.turbine_class_id or "").strip()
    cls = db.get(TurbineClass, class_id) if class_id else None
    if cls is None:
        raise AppError(
            "Site is missing a valid turbine class power curve required for wind forecast.",
            code="FORECAST_MISSING_POWER_CURVE",
            status_code=422,
            details={"site_id": str(site.id), "turbine_class_id": site.turbine_class_id},
        )

    speeds_valid = (
        math.isfinite(cls.v_in)
        and math.isfinite(cls.v_rated)
        and math.isfinite(cls.v_out)
        and 0.0 < cls.v_in < cls.v_rated < cls.v_out
    )
    if not (cls.rated_kw > 0 and cls.hub_h_m > 0 and speeds_valid):
        raise AppError(
            "Site is missing a valid turbine class power curve required for wind forecast.",
            code="FORECAST_MISSING_POWER_CURVE",
            status_code=422,
            details={"site_id": str(site.id), "turbine_class_id": site.turbine_class_id},
        )
    return cls


def _cache_key(lat: float, lon: float, wind_height_m: int, hours: ForecastHours) -> str:
    return f"aeolus:forecast:v1:{lat:.3f}:{lon:.3f}:h{wind_height_m}:w{hours}"


def _get_redis_client() -> redis.Redis:
    settings = get_settings()
    return redis.Redis.from_url(
        settings.redis_url,
        socket_connect_timeout=1,
        socket_timeout=1,
        decode_responses=True,
    )


def _read_cache(key: str) -> dict[str, Any] | None:
    try:
        client = _get_redis_client()
        try:
            raw = client.get(key)
        finally:
            client.close()
        if not raw:
            return None
        parsed = json.loads(raw)
        if not isinstance(parsed, dict) or not isinstance(parsed.get("points"), list):
            return None
        if "generated_at" not in parsed or "fetched_at_epoch" not in parsed:
            return None
        return parsed
    except Exception as exc:  # noqa: BLE001 - Redis outages must not crash forecasts
        logger.warning("forecast cache read failed", extra={"error": str(exc)})
        return None


def _write_cache(key: str, data: dict[str, Any], ttl_seconds: int) -> None:
    try:
        client = _get_redis_client()
        try:
            client.set(key, json.dumps(data), ex=ttl_seconds)
        finally:
            client.close()
    except Exception as exc:  # noqa: BLE001 - Redis outages must not crash forecasts
        logger.warning("forecast cache write failed", extra={"error": str(exc)})


def _normalize_timestamp(raw: str) -> str:
    value = raw.strip()
    if value.endswith("Z") or "+" in value[10:] or "-" in value[10:]:
        return value
    if len(value) == 16:  # "YYYY-MM-DDTHH:MM" from Open-Meteo GMT response
        return f"{value}:00Z"
    return f"{value}Z"


def _fetch_open_meteo(
    lat: float,
    lon: float,
    wind_height_m: int,
    hours: ForecastHours,
) -> list[dict[str, Any]]:
    settings = get_settings()
    speed_var = f"wind_speed_{wind_height_m}m"
    dir_var = f"wind_direction_{wind_height_m}m"
    params = {
        "latitude": round(lat, 5),
        "longitude": round(lon, 5),
        "hourly": f"{speed_var},{dir_var}",
        "wind_speed_unit": "ms",
        "forecast_hours": hours,
        "timezone": "GMT",
    }

    try:
        resp = httpx.get(
            settings.open_meteo_base_url,
            params=params,
            timeout=settings.open_meteo_timeout_seconds,
        )
    except httpx.HTTPError as exc:
        raise _ForecastProviderError(f"Open-Meteo HTTP request failed: {exc}") from exc

    if resp.status_code != 200:
        raise _ForecastProviderError(f"Open-Meteo returned HTTP {resp.status_code}")

    try:
        payload = resp.json()
    except ValueError as exc:
        raise _ForecastProviderError("Open-Meteo returned invalid JSON") from exc

    if not isinstance(payload, dict) or payload.get("error"):
        raise _ForecastProviderError("Open-Meteo returned an error payload")

    hourly = payload.get("hourly")
    if not isinstance(hourly, dict):
        raise _ForecastProviderError("Open-Meteo response missing 'hourly' object")

    times = hourly.get("time")
    speeds = hourly.get(speed_var)
    directions = hourly.get(dir_var)
    if (
        not isinstance(times, list)
        or not isinstance(speeds, list)
        or not isinstance(directions, list)
        or len(times) < hours
        or len(speeds) < hours
        or len(directions) < hours
    ):
        raise _ForecastProviderError("Open-Meteo response missing expected hourly arrays")

    points: list[dict[str, Any]] = []
    for idx in range(hours):
        ts_raw = times[idx]
        ws_raw = speeds[idx]
        wd_raw = directions[idx]

        if not isinstance(ts_raw, str) or not ts_raw.strip():
            raise _ForecastProviderError("Open-Meteo timestamp is invalid")
        if not isinstance(ws_raw, (int, float)) or isinstance(ws_raw, bool):
            raise _ForecastProviderError("Open-Meteo wind speed is missing or non-numeric")
        ws = float(ws_raw)
        if not math.isfinite(ws) or ws < 0.0:
            raise _ForecastProviderError("Open-Meteo wind speed is negative or non-finite")

        wd: float | None
        if wd_raw is None:
            wd = None
        elif isinstance(wd_raw, (int, float)) and not isinstance(wd_raw, bool):
            wd_val = float(wd_raw)
            if not math.isfinite(wd_val):
                raise _ForecastProviderError("Open-Meteo wind direction is non-finite")
            wd = round(wd_val, 1)
        else:
            raise _ForecastProviderError("Open-Meteo wind direction is invalid")

        points.append(
            {
                "timestamp": _normalize_timestamp(ts_raw),
                "wind_speed_ms": round(ws, 3),
                "wind_direction_deg": wd,
            }
        )
    return points


def _get_weather_series(
    lat: float,
    lon: float,
    wind_height_m: int,
    hours: ForecastHours,
) -> tuple[list[dict[str, Any]], datetime, bool]:
    settings = get_settings()
    key = _cache_key(lat, lon, wind_height_m, hours)
    cached = _read_cache(key)
    now_epoch = _now_epoch()

    if cached is not None:
        fetched_at_epoch = float(cached["fetched_at_epoch"])
        if (now_epoch - fetched_at_epoch) < settings.forecast_cache_ttl_seconds:
            return cached["points"], datetime.fromisoformat(cached["generated_at"]), False

    try:
        points = _fetch_open_meteo(lat, lon, wind_height_m, hours)
    except _ForecastProviderError as exc:
        logger.warning("open-meteo forecast fetch failed", extra={"error": str(exc)})
        if cached is not None:
            return cached["points"], datetime.fromisoformat(cached["generated_at"]), True
        raise AppError(
            "Wind forecast provider is currently unavailable.",
            code="FORECAST_UNAVAILABLE",
            status_code=503,
            details={"provider": "open-meteo"},
        ) from exc

    generated_at = _now_utc()
    stale_ttl = max(settings.forecast_stale_ttl_seconds, settings.forecast_cache_ttl_seconds)
    _write_cache(
        key,
        {
            "generated_at": generated_at.isoformat(),
            "fetched_at_epoch": now_epoch,
            "points": points,
        },
        ttl_seconds=stale_ttl,
    )
    return points, generated_at, False


def _build_assumptions(
    *,
    cls: TurbineClass,
    wind_height_m: int,
    height_difference_m: float,
    n_turbines: int,
    rated_capacity_kw: float,
    stale: bool,
    generated_at: datetime,
) -> list[str]:
    if height_difference_m != 0.0:
        height_note = (
            f"Forecast wind speed is taken from Open-Meteo at {wind_height_m} m above ground, "
            f"whereas turbine class {cls.id} hub height is {cls.hub_h_m} m "
            f"(height difference {height_difference_m:+.1f} m); no vertical shear scaling applied."
        )
    else:
        height_note = (
            f"Forecast wind speed height ({wind_height_m} m) matches turbine class "
            f"{cls.id} hub height ({cls.hub_h_m} m); no vertical shear scaling applied."
        )

    items = [
        height_note,
        (
            f"Hourly instantaneous wind speeds are converted via the {cls.id} power curve "
            f"({n_turbines} placed turbine(s), {cls.rated_kw} kW rated each, "
            f"{rated_capacity_kw:.1f} kW total rated capacity) assuming 1-hour intervals "
            "with no wake, availability, or curtailment losses."
        ),
        (
            "Weather data is an external forecast from Open-Meteo (/v1/forecast, "
            "CC BY 4.0 non-commercial terms), not an AEOLUS-trained forecast model."
        ),
    ]
    if stale:
        items.append(
            "Serving stale cached forecast because Open-Meteo was unreachable; "
            f"original forecast timestamp is {generated_at.isoformat()}."
        )
    return items


def compute_site_forecast(
    db: Session,
    site: Site,
    *,
    hours: ForecastHours = 24,
) -> SiteForecastOut:
    """Compute a 24/48/72-hour wind forecast and estimated energy series for a Site."""
    lat, lon = _extract_coordinates(site)
    cls = _load_and_validate_power_curve(db, site)
    wind_height_m = select_wind_height_m(cls.hub_h_m)
    height_difference_m = round(float(wind_height_m - cls.hub_h_m), 2)

    points, generated_at, stale = _get_weather_series(lat, lon, wind_height_m, hours)

    n_turbines = len(site.turbines)
    rated_capacity_kw = float(n_turbines * cls.rated_kw)

    series: list[ForecastPointOut] = []
    for point in points:
        ws_ms = float(point["wind_speed_ms"])
        estimated_power_kw = round(power.power_kw(cls, ws_ms) * n_turbines, 3)
        interval_energy_kwh = estimated_power_kw  # 1-hour step: kW * 1 h = kWh
        series.append(
            ForecastPointOut(
                timestamp=str(point["timestamp"]),
                wind_speed_ms=ws_ms,
                wind_direction_deg=point["wind_direction_deg"],
                estimated_power_kw=estimated_power_kw,
                interval_energy_kwh=interval_energy_kwh,
            )
        )

    total_estimated_energy_kwh = round(sum(item.interval_energy_kwh for item in series), 3)
    estimated_capacity_factor: float | None = None
    if rated_capacity_kw > 0.0 and series:
        estimated_capacity_factor = round(
            total_estimated_energy_kwh / (rated_capacity_kw * len(series)),
            6,
        )

    assumptions = _build_assumptions(
        cls=cls,
        wind_height_m=wind_height_m,
        height_difference_m=height_difference_m,
        n_turbines=n_turbines,
        rated_capacity_kw=rated_capacity_kw,
        stale=stale,
        generated_at=generated_at,
    )

    return SiteForecastOut(
        site_id=site.id,
        forecast_source=FORECAST_SOURCE,
        generated_at=generated_at,
        forecast_hours=hours,
        wind_height_m=wind_height_m,
        hub_height_m=cls.hub_h_m,
        height_difference_m=height_difference_m,
        turbine_class_id=cls.id,
        n_turbines=n_turbines,
        rated_capacity_kw=rated_capacity_kw,
        assumptions=assumptions,
        series=series,
        total_estimated_energy_kwh=total_estimated_energy_kwh,
        estimated_capacity_factor=estimated_capacity_factor,
        stale=stale,
    )


def get_site_forecast(
    db: Session,
    owner: User,
    site_id: uuid.UUID,
    *,
    hours: ForecastHours = 24,
) -> SiteForecastOut:
    """Fetch an owner-scoped site and compute its Open-Meteo wind forecast."""
    site = site_service.get_site(db, owner, site_id)
    return compute_site_forecast(db, site, hours=hours)
