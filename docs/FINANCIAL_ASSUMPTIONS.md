# AEOLUS Financial Screening Assumptions (PB2)

> **Important:** No real Bangladesh wind-farm cost, O&M, or PPA tariff data exists in this project. Every default below is an **illustrative assumption, not Bangladesh market data**, approved by Pallab on `feat/advisor-financial` for screening-level LCOE and NPV calculations only (`demo screening data, not bankable`).

## Approved Default Inputs (`app/data/financial_assumptions.json`)

| Input | Default Value | Unit | Override Validation Bounds | Label |
|---|---|---|---|---|
| `capex_bdt_per_mw` | `180000000.0` (180M) | BDT / MW installed | `> 0` and `<= 2000000000` | illustrative assumption, not Bangladesh market data |
| `fixed_opex_bdt_per_mw_year` | `4500000.0` (4.5M) | BDT / MW / year | `>= 0` and `<= 500000000` | illustrative assumption, not Bangladesh market data |
| `variable_opex_bdt_per_mwh` | `0.0` | BDT / MWh | `>= 0` and `<= 500000` | illustrative assumption, not Bangladesh market data |
| `tariff_bdt_per_mwh` | `12000.0` (12 BDT/kWh) | BDT / MWh sold | `>= 0` and `<= 500000` | illustrative assumption, not Bangladesh market data |
| `discount_rate` | `0.1` (10%) | fraction / year | `0.0 <= r <= 1.0` | illustrative assumption, not Bangladesh market data |
| `project_life_years` | `20` | integer years | `1 <= N <= 40` | illustrative assumption, not Bangladesh market data |
| `degradation_per_year` | `0.005` (0.5%) | fraction / year | `0.0 <= d <= 0.05` | illustrative assumption, not Bangladesh market data |

## Capacity Derivation

Verified against `app/services/yield_service.py` and `app/services/ml_service.py`:

```text
capacity_mw = (n_turbines * rated_power_kw) / 1000.0
```

where `n_turbines = len(site.turbines)` and `rated_power_kw = float(cls.rated_kw)` from `turbine_service.get_class(db, site.turbine_class_id)`.

## Formulas (BDT)

```text
E_t       = AEP_mwh * (1 - degradation)^(t - 1)                    for t = 1..N
Capex     = capex_bdt_per_mw * capacity_mw                         at t = 0
Opex_t    = fixed_opex_bdt_per_mw_year * capacity_mw + variable_opex_bdt_per_mwh * E_t
Revenue_t = tariff_bdt_per_mwh * E_t

NPV  = - Capex + sum_{t=1..N} (Revenue_t - Opex_t) / (1 + r)^t
LCOE = ( Capex + sum_{t=1..N} Opex_t / (1 + r)^t ) / ( sum_{t=1..N} E_t / (1 + r)^t )
```

## Edge Cases & Exclusions

- **Zero or non-positive AEP (`aep_mwh <= 0`):** Never divide by zero. `lcoe_bdt_per_mwh` is `null` with an explicit `lcoe_note` explaining why LCOE is undefined. `npv_bdt` is still computed (`E_t = 0.0`, `Revenue_t = 0.0`, `Opex_t = fixed_opex_bdt_per_mw_year * capacity_mw`).
- **Zero discount rate (`discount_rate == 0.0`):** `(1 + 0)^t = 1.0`, yielding undiscounted cash-flow and energy sums.
- **Physics vs ML side by side:** Both `physics` (conservative screening estimate) and `ml` (upper-range scenario learned from 30 US farms, not a prediction or bankable forecast) are always computed and returned side by side, together with the echoed `assumptions`, `assumption_label`, `ml_caveat`, and `disclaimer: "demo screening data, not bankable"`.
- **Excluded metrics:** IRR (optional `OPT2`) and DSCR (out of scope) are not computed or exposed.
