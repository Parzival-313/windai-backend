"""aeolus-forecast MCP server: Open-Meteo wind forecast and indicative generation."""

from typing import Annotated, Any, Literal

from mcp.server.mcpserver import Context, MCPServer
from mcp.types import ToolAnnotations
from pydantic import Field

from app import __version__
from app.mcp_server import SiteIdArg, SiteNameArg, _resolve_site_id
from app.mcp_servers.common import run_tool
from app.schemas.resource import DEMO_DISCLAIMER
from app.services import forecast_service

server = MCPServer(
    name="aeolus-forecast",
    title="AEOLUS wind forecast",
    version=__version__,
    instructions=(
        "Short-term (24, 48 or 72 hour) wind forecast for one of the user's sites from the free "
        "Open-Meteo weather API, converted to indicative turbine generation with the site's own "
        "power curve. The wind comes from an external weather provider; the generation is an "
        "AEOLUS estimate, not a measurement. If the result says stale=true the provider was "
        "unreachable and a cached forecast was returned: say so. If a tool returns "
        "FORECAST_UNAVAILABLE, tell the user the provider is down; never invent values. "
        "Results are demo screening data, not bankable."
    ),
)

_RO = ToolAnnotations(read_only_hint=True, open_world_hint=True)
Hours = Annotated[Literal[24, 48, 72], Field(description="Forecast window in hours.")]


def _forecast(db, user, site_id, site_name, hours):  # type: ignore[no-untyped-def]
    sid = _resolve_site_id(db, user, site_id, site_name)
    return forecast_service.get_site_forecast(db, user, sid, hours=hours)


@server.tool(
    title="Site wind forecast",
    annotations=_RO,
    description=(
        "Hourly wind forecast for a site (wind speed at hub-relevant height, direction, "
        "estimated power and energy per hour), 24/48/72 hours ahead, from Open-Meteo with a "
        "Redis cache. Identify the site by site_id or site_name. Returns forecast_source, "
        "generated_at, assumptions, series, total_estimated_energy_kwh and stale."
    ),
)
def forecast_site_wind(
    ctx: Context, site_id: SiteIdArg = "", site_name: SiteNameArg = "", hours: Hours = 24
) -> dict[str, Any]:
    def work(db, user):  # type: ignore[no-untyped-def]
        out = _forecast(db, user, site_id, site_name, hours)
        return out.model_dump(mode="json")

    return run_tool(ctx, work)


@server.tool(
    title="Expected generation",
    annotations=_RO,
    description=(
        "Compact expected-generation summary for a site over the next 24/48/72 hours: total "
        "estimated energy (kWh), estimated capacity factor, mean and peak wind speed, peak "
        "estimated power and when it occurs, turbine count and class, and whether the data is "
        "stale (cached because the weather provider was unreachable). The wind is an external "
        "forecast; the energy is an AEOLUS estimate."
    ),
)
def forecast_expected_generation(
    ctx: Context, site_id: SiteIdArg = "", site_name: SiteNameArg = "", hours: Hours = 24
) -> dict[str, Any]:
    def work(db, user):  # type: ignore[no-untyped-def]
        out = _forecast(db, user, site_id, site_name, hours)
        series = out.series
        peak = max(series, key=lambda p: p.estimated_power_kw) if series else None
        return {
            "site_id": str(out.site_id),
            "forecast_source": out.forecast_source,
            "generated_at": out.generated_at.isoformat(),
            "forecast_hours": out.forecast_hours,
            "turbine_class_id": out.turbine_class_id,
            "n_turbines": out.n_turbines,
            "rated_capacity_kw": out.rated_capacity_kw,
            "total_estimated_energy_kwh": out.total_estimated_energy_kwh,
            "estimated_capacity_factor": out.estimated_capacity_factor,
            "mean_wind_speed_ms": round(sum(p.wind_speed_ms for p in series) / len(series), 2)
            if series
            else None,
            "peak_wind_speed_ms": max((p.wind_speed_ms for p in series), default=None),
            "peak_estimated_power_kw": peak.estimated_power_kw if peak else None,
            "peak_at": peak.timestamp if peak else None,
            "stale": out.stale,
            "assumptions": out.assumptions,
            "disclaimer": DEMO_DISCLAIMER,
        }

    return run_tool(ctx, work)
