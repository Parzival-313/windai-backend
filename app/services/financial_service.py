"""Pure-Python screening financial service (LCOE and NPV in BDT).

No real Bangladesh market cost or tariff data exists in this project; defaults come
from `app/data/financial_assumptions.json` and every input is labelled
`"illustrative assumption, not Bangladesh market data"`.

Formulas (all monetary amounts in BDT, energy in MWh, capacity in MW):
    E_t       = AEP_mwh * (1 - degradation)^(t - 1)                    for t = 1..N
    Capex     = capex_bdt_per_mw * capacity_mw                         at t = 0
    Opex_t    = fixed_opex_bdt_per_mw_year * capacity_mw + variable_opex_bdt_per_mwh * E_t
    Revenue_t = tariff_bdt_per_mwh * E_t

    NPV  = - Capex + sum_{t=1..N} (Revenue_t - Opex_t) / (1 + r)^t
    LCOE = ( Capex + sum_{t=1..N} Opex_t / (1 + r)^t ) / ( sum_{t=1..N} E_t / (1 + r)^t )

IRR and DSCR are intentionally excluded.
"""

import json
from functools import lru_cache
from pathlib import Path

from app.schemas.advisor import (
    ASSUMPTION_LABEL,
    ML_FINANCIAL_CAVEAT,
    AdvisorFinancialOut,
    FinancialAssumptions,
    FinancialAssumptionsOverride,
    FinancialScenarioOut,
)
from app.schemas.resource import DEMO_DISCLAIMER

FINANCIAL_SOURCE = "app/data/financial_assumptions.json"
_ASSUMPTIONS_PATH = Path(__file__).resolve().parents[1] / "data" / "financial_assumptions.json"

PHYSICS_SCENARIO_LABEL = "conservative physics screening estimate"
ML_SCENARIO_LABEL = "ML upper-range scenario (not a prediction)"
ZERO_AEP_LCOE_NOTE = (
    "LCOE is undefined because annual energy production (AEP) is zero or non-positive."
)


@lru_cache(maxsize=1)
def load_default_assumptions() -> FinancialAssumptions:
    """Load and validate illustrative default financial assumptions from disk."""
    raw = json.loads(_ASSUMPTIONS_PATH.read_text(encoding="utf-8"))
    return FinancialAssumptions(
        capex_bdt_per_mw=raw["capex_bdt_per_mw"],
        fixed_opex_bdt_per_mw_year=raw["fixed_opex_bdt_per_mw_year"],
        variable_opex_bdt_per_mwh=raw["variable_opex_bdt_per_mwh"],
        tariff_bdt_per_mwh=raw["tariff_bdt_per_mwh"],
        discount_rate=raw["discount_rate"],
        project_life_years=raw["project_life_years"],
        degradation_per_year=raw["degradation_per_year"],
    )


def resolve_assumptions(
    overrides: FinancialAssumptionsOverride | None = None,
) -> FinancialAssumptions:
    """Merge validated per-request overrides onto illustrative default assumptions."""
    defaults = load_default_assumptions()
    if overrides is None:
        return defaults
    override_data = overrides.model_dump(exclude_none=True)
    if not override_data:
        return defaults
    return defaults.model_copy(update=override_data)


def compute_capacity_mw(n_turbines: int, rated_power_kw: float) -> float:
    """Derive installed plant capacity in MW matching `yield_service` (`n * rated_kw / 1000`)."""
    return round((n_turbines * rated_power_kw) / 1000.0, 6)


def _clean_money(value: float) -> float:
    rounded = round(value, 2)
    return 0.0 if rounded == 0.0 else rounded


def compute_scenario_financials(
    *,
    aep_mwh: float,
    capacity_mw: float,
    assumptions: FinancialAssumptions,
    scenario_label: str,
) -> FinancialScenarioOut:
    """Compute screening NPV and LCOE in BDT for a single annual energy scenario.

    Uses:
        E_t       = AEP_mwh * (1 - degradation)^(t - 1)                    for t = 1..N
        Capex     = capex_bdt_per_mw * capacity_mw                         at t = 0
        Opex_t    = fixed_opex_bdt_per_mw_year * capacity_mw + variable_opex_bdt_per_mwh * E_t
        Revenue_t = tariff_bdt_per_mwh * E_t
        NPV       = - Capex + sum_{t=1..N} (Revenue_t - Opex_t) / (1 + r)^t
        LCOE      = ( Capex + sum_{t=1..N} Opex_t / (1 + r)^t ) / ( sum_{t=1..N} E_t / (1 + r)^t )
    """
    capex = assumptions.capex_bdt_per_mw * capacity_mw
    fixed_opex_year = assumptions.fixed_opex_bdt_per_mw_year * capacity_mw
    r = assumptions.discount_rate
    n_years = assumptions.project_life_years
    d = assumptions.degradation_per_year

    if aep_mwh <= 0.0:
        pv_net_cashflow = 0.0
        for t in range(1, n_years + 1):
            discount_factor = 1.0 if r == 0.0 else (1.0 + r) ** t
            opex_t = fixed_opex_year
            revenue_t = 0.0
            pv_net_cashflow += (revenue_t - opex_t) / discount_factor
        npv_bdt = _clean_money(-capex + pv_net_cashflow)
        return FinancialScenarioOut(
            lcoe_bdt_per_mwh=None,
            npv_bdt=npv_bdt,
            lcoe_note=ZERO_AEP_LCOE_NOTE,
            scenario_label=scenario_label,
        )

    pv_net_cashflow = 0.0
    pv_opex = 0.0
    pv_energy = 0.0

    for t in range(1, n_years + 1):
        discount_factor = 1.0 if r == 0.0 else (1.0 + r) ** t
        e_t = aep_mwh * ((1.0 - d) ** (t - 1))
        opex_t = fixed_opex_year + assumptions.variable_opex_bdt_per_mwh * e_t
        revenue_t = assumptions.tariff_bdt_per_mwh * e_t

        pv_net_cashflow += (revenue_t - opex_t) / discount_factor
        pv_opex += opex_t / discount_factor
        pv_energy += e_t / discount_factor

    npv_bdt = _clean_money(-capex + pv_net_cashflow)
    lcoe_bdt_per_mwh = _clean_money((capex + pv_opex) / pv_energy)
    return FinancialScenarioOut(
        lcoe_bdt_per_mwh=lcoe_bdt_per_mwh,
        npv_bdt=npv_bdt,
        lcoe_note=None,
        scenario_label=scenario_label,
    )


def evaluate_site_financials(
    *,
    physics_aep_mwh: float,
    ml_aep_mwh: float,
    n_turbines: int,
    rated_power_kw: float,
    overrides: FinancialAssumptionsOverride | None = None,
) -> AdvisorFinancialOut:
    """Compute side-by-side physics and ML financial screening metrics in BDT."""
    assumptions = resolve_assumptions(overrides)
    capacity_mw = compute_capacity_mw(n_turbines, rated_power_kw)

    physics_fin = compute_scenario_financials(
        aep_mwh=physics_aep_mwh,
        capacity_mw=capacity_mw,
        assumptions=assumptions,
        scenario_label=PHYSICS_SCENARIO_LABEL,
    )
    ml_fin = compute_scenario_financials(
        aep_mwh=ml_aep_mwh,
        capacity_mw=capacity_mw,
        assumptions=assumptions,
        scenario_label=ML_SCENARIO_LABEL,
    )

    return AdvisorFinancialOut(
        currency="BDT",
        capacity_mw=capacity_mw,
        physics=physics_fin,
        ml=ml_fin,
        assumptions=assumptions,
        assumption_label=ASSUMPTION_LABEL,
        ml_caveat=ML_FINANCIAL_CAVEAT,
        disclaimer=DEMO_DISCLAIMER,
    )
