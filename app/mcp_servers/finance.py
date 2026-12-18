"""aeolus-finance MCP server: screening LCOE, NPV and IRR in BDT (illustrative assumptions)."""

from typing import Annotated, Any, Literal

from mcp.server.mcpserver import Context, MCPServer
from mcp.types import ToolAnnotations
from pydantic import Field, ValidationError

from app import __version__
from app.mcp_server import SiteIdArg, SiteNameArg, _resolve_site_id
from app.mcp_servers.common import run_tool
from app.schemas.advisor import ASSUMPTION_LABEL, FinancialAssumptionsOverride
from app.schemas.resource import DEMO_DISCLAIMER
from app.services import financial_service, ml_service, yield_service

server = MCPServer(
    name="aeolus-finance",
    title="AEOLUS screening economics",
    version=__version__,
    instructions=(
        "Screening-level project economics in Bangladeshi taka (BDT): LCOE, NPV and IRR, from "
        "a site's physics and ML-corrected annual energy. All cost, tariff and discount inputs "
        "are ILLUSTRATIVE assumptions, not Bangladesh market data: always repeat the "
        "assumption_label. Report physics (lower) and ML (upper-range) results together. IRR "
        "is null when it does not exist (the note says why); never state a number for it then. "
        "Results are demo screening data, not bankable."
    ),
)

_RO = ToolAnnotations(read_only_hint=True, open_world_hint=False)
Capex = Annotated[float | None, Field(default=None, gt=0, description="BDT per MW installed.")]
Tariff = Annotated[float | None, Field(default=None, ge=0, description="BDT per MWh sold.")]
Rate = Annotated[float | None, Field(default=None, ge=0, le=1, description="Discount rate, 0-1.")]
FixedOpex = Annotated[float | None, Field(default=None, ge=0, description="BDT per MW per year.")]
Life = Annotated[int | None, Field(default=None, ge=1, le=40, description="Project life, years.")]

SENSITIVITY_PARAMETERS = (
    "capex_bdt_per_mw",
    "tariff_bdt_per_mwh",
    "discount_rate",
    "fixed_opex_bdt_per_mw_year",
)


def _overrides(**values: Any) -> FinancialAssumptionsOverride | None:
    given = {k: v for k, v in values.items() if v is not None}
    return FinancialAssumptionsOverride(**given) if given else None


@server.tool(
    title="Site economics (LCOE, NPV, IRR)",
    annotations=_RO,
    description=(
        "LCOE (BDT/MWh), NPV (BDT) and IRR for one of the user's sites, for the physics AEP "
        "and the ML-corrected AEP side by side, using the same numbers as the yield tools. "
        "Identify the site by site_id or site_name. Optional overrides of the illustrative "
        "assumptions: capex_bdt_per_mw, tariff_bdt_per_mwh, discount_rate, "
        "fixed_opex_bdt_per_mw_year, project_life_years. Returns the assumptions used."
    ),
)
def finance_site_economics(
    ctx: Context,
    site_id: SiteIdArg = "",
    site_name: SiteNameArg = "",
    capex_bdt_per_mw: Capex = None,
    tariff_bdt_per_mwh: Tariff = None,
    discount_rate: Rate = None,
    fixed_opex_bdt_per_mw_year: FixedOpex = None,
    project_life_years: Life = None,
) -> dict[str, Any]:
    def work(db, user):  # type: ignore[no-untyped-def]
        overrides = _overrides(
            capex_bdt_per_mw=capex_bdt_per_mw,
            tariff_bdt_per_mwh=tariff_bdt_per_mwh,
            discount_rate=discount_rate,
            fixed_opex_bdt_per_mw_year=fixed_opex_bdt_per_mw_year,
            project_life_years=project_life_years,
        )
        sid = _resolve_site_id(db, user, site_id, site_name)
        physics = yield_service.get_site_yield(db, user, sid)
        ml = ml_service.get_site_yield_ml(db, user, sid)
        out = financial_service.evaluate_site_financials(
            physics_aep_mwh=physics.physics_aep_mwh,
            ml_aep_mwh=ml.corrected_aep_mwh,
            n_turbines=physics.n_turbines,
            rated_power_kw=physics.rated_power_kw,
            overrides=overrides,
        )
        return {
            "site_id": str(sid),
            "physics_aep_mwh": physics.physics_aep_mwh,
            "ml_aep_mwh": ml.corrected_aep_mwh,
            "extrapolating": ml.extrapolating,
            **out.model_dump(mode="json"),
        }

    return run_tool(ctx, work)


@server.tool(
    title="Economics of a given energy scenario",
    annotations=_RO,
    description=(
        "LCOE, NPV and IRR (BDT) for ANY annual energy yield and installed capacity you "
        "supply, with no site needed: aep_mwh (MWh per year) and capacity_mw. Same formulas "
        "and illustrative assumptions as finance_site_economics, with the same optional "
        "overrides. IRR is null with a note when it does not exist."
    ),
)
def finance_scenario(
    ctx: Context,
    aep_mwh: Annotated[float, Field(ge=0, le=100_000_000)],
    capacity_mw: Annotated[float, Field(gt=0, le=100_000)],
    capex_bdt_per_mw: Capex = None,
    tariff_bdt_per_mwh: Tariff = None,
    discount_rate: Rate = None,
    fixed_opex_bdt_per_mw_year: FixedOpex = None,
    project_life_years: Life = None,
) -> dict[str, Any]:
    def work(db, user):  # type: ignore[no-untyped-def]
        assumptions = financial_service.resolve_assumptions(
            _overrides(
                capex_bdt_per_mw=capex_bdt_per_mw,
                tariff_bdt_per_mwh=tariff_bdt_per_mwh,
                discount_rate=discount_rate,
                fixed_opex_bdt_per_mw_year=fixed_opex_bdt_per_mw_year,
                project_life_years=project_life_years,
            )
        )
        scenario = financial_service.compute_scenario_financials(
            aep_mwh=aep_mwh,
            capacity_mw=capacity_mw,
            assumptions=assumptions,
            scenario_label="user-supplied scenario",
        )
        return {
            "currency": "BDT",
            "capacity_mw": capacity_mw,
            "aep_mwh": aep_mwh,
            "result": scenario.model_dump(mode="json"),
            "assumptions": assumptions.model_dump(mode="json"),
            "assumption_label": ASSUMPTION_LABEL,
            "disclaimer": DEMO_DISCLAIMER,
        }

    return run_tool(ctx, work)


@server.tool(
    title="Economics sensitivity",
    annotations=_RO,
    description=(
        "How LCOE, NPV and IRR of a site change when ONE assumption is scaled: parameter is "
        "capex_bdt_per_mw, tariff_bdt_per_mwh, discount_rate or fixed_opex_bdt_per_mw_year; "
        "multipliers (default 0.8, 1.0, 1.2) scale it. Physics and ML-corrected energy are "
        "both reported. A multiplier that makes the assumption invalid (e.g. discount rate "
        "above 100 %) is reported as an error for that row."
    ),
)
def finance_sensitivity(
    ctx: Context,
    parameter: Literal[
        "capex_bdt_per_mw",
        "tariff_bdt_per_mwh",
        "discount_rate",
        "fixed_opex_bdt_per_mw_year",
    ],
    site_id: SiteIdArg = "",
    site_name: SiteNameArg = "",
    multipliers: Annotated[list[float], Field(min_length=1, max_length=9)] | None = None,
) -> dict[str, Any]:
    scales = multipliers or [0.8, 1.0, 1.2]

    def work(db, user):  # type: ignore[no-untyped-def]
        sid = _resolve_site_id(db, user, site_id, site_name)
        physics = yield_service.get_site_yield(db, user, sid)
        ml = ml_service.get_site_yield_ml(db, user, sid)
        base = financial_service.resolve_assumptions(None)
        base_value = getattr(base, parameter)
        capacity = financial_service.compute_capacity_mw(physics.n_turbines, physics.rated_power_kw)
        rows = []
        for scale in scales:
            row: dict[str, Any] = {"multiplier": scale, parameter: round(base_value * scale, 6)}
            try:
                assumptions = financial_service.resolve_assumptions(
                    _overrides(**{parameter: base_value * scale})
                )
            except ValidationError as exc:
                row["error"] = exc.errors()[0]["msg"]
                rows.append(row)
                continue
            for label, aep in (("physics", physics.physics_aep_mwh), ("ml", ml.corrected_aep_mwh)):
                result = financial_service.compute_scenario_financials(
                    aep_mwh=aep,
                    capacity_mw=capacity,
                    assumptions=assumptions,
                    scenario_label=label,
                )
                row[label] = {
                    "lcoe_bdt_per_mwh": result.lcoe_bdt_per_mwh,
                    "npv_bdt": result.npv_bdt,
                    "irr": result.irr,
                    "irr_note": result.irr_note,
                }
            rows.append(row)
        return {
            "site_id": str(sid),
            "parameter": parameter,
            "baseline_value": base_value,
            "capacity_mw": capacity,
            "rows": rows,
            "assumption_label": ASSUMPTION_LABEL,
            "disclaimer": DEMO_DISCLAIMER,
        }

    return run_tool(ctx, work)
