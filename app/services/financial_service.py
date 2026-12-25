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

DSCR is intentionally excluded. IRR is computed by bisection (`irr_from_cashflows`).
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
ML_SCENARIO_LABEL = "AI upper-range scenario (not a prediction)"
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


IRR_SEARCH_LOW = -0.5
IRR_SEARCH_HIGH = 1.0
IRR_TOLERANCE = 1e-9
IRR_MAX_ITERATIONS = 200
IRR_NO_SOLUTION_NOTE = (
    "IRR is undefined for these cash flows: no sign change of the net present value was "
    "found between -50 % and +100 % (for example the project never pays back its capex)."
)
IRR_ZERO_AEP_NOTE = "IRR is undefined because annual energy production is 0 MWh."


def _npv_at(cashflows: list[float], rate: float) -> float:
    return sum(cf / (1.0 + rate) ** t for t, cf in enumerate(cashflows))


def irr_from_cashflows(cashflows: list[float]) -> float | None:
    """Internal rate of return by bisection, or `None` when there is no sign change.

    `cashflows[0]` is the t = 0 outlay (negative), `cashflows[t]` the net cash flow of year t.
    Searches the bracket [-50 %, +100 %]. Pure Python and deterministic. The result is the
    rate r with NPV(r) = 0; it is never guessed: no sign change in the bracket -> `None`.
    """
    if len(cashflows) < 2 or not any(cf > 0 for cf in cashflows):
        return None
    low, high = IRR_SEARCH_LOW, IRR_SEARCH_HIGH
    f_low, f_high = _npv_at(cashflows, low), _npv_at(cashflows, high)
    if f_low == 0.0:
        return low
    if f_high == 0.0:
        return high
    if f_low * f_high > 0.0:
        return None
    for _ in range(IRR_MAX_ITERATIONS):
        mid = (low + high) / 2.0
        f_mid = _npv_at(cashflows, mid)
        if abs(f_mid) < IRR_TOLERANCE or (high - low) / 2.0 < IRR_TOLERANCE:
            return mid
        if f_low * f_mid < 0.0:
            high, f_high = mid, f_mid
        else:
            low, f_low = mid, f_mid
    return (low + high) / 2.0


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
            irr=None,
            irr_note=IRR_ZERO_AEP_NOTE,
            scenario_label=scenario_label,
        )

    pv_net_cashflow = 0.0
    pv_opex = 0.0
    pv_energy = 0.0
    cashflows = [-capex]

    for t in range(1, n_years + 1):
        discount_factor = 1.0 if r == 0.0 else (1.0 + r) ** t
        e_t = aep_mwh * ((1.0 - d) ** (t - 1))
        opex_t = fixed_opex_year + assumptions.variable_opex_bdt_per_mwh * e_t
        revenue_t = assumptions.tariff_bdt_per_mwh * e_t

        pv_net_cashflow += (revenue_t - opex_t) / discount_factor
        pv_opex += opex_t / discount_factor
        pv_energy += e_t / discount_factor
        cashflows.append(revenue_t - opex_t)

    npv_bdt = _clean_money(-capex + pv_net_cashflow)
    lcoe_bdt_per_mwh = _clean_money((capex + pv_opex) / pv_energy)
    irr = irr_from_cashflows(cashflows)
    return FinancialScenarioOut(
        lcoe_bdt_per_mwh=lcoe_bdt_per_mwh,
        npv_bdt=npv_bdt,
        lcoe_note=None,
        irr=None if irr is None else round(irr, 6),
        irr_note=IRR_NO_SOLUTION_NOTE if irr is None else None,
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
    """Compute side-by-side physics and AI financial screening metrics in BDT."""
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
