# Physics Yield Methodology (`app/physics/aep.py`)

AEOLUS computes screening-level Annual Energy Production (AEP) and capacity factor in pure Python without external scientific libraries.

## Mathematical Formulation

For a site with `n_turbines` placed turbines, turbine power curve `power_kw(v)`, Weibull parameters `(A, k)`, and site `air_density` (kg/m³):

1. **Weibull Probability Density Function:**
   `pdf(v) = (k / A) * (v / A)^(k - 1) * exp(-(v / A)^k)` for `v > 0`.
2. **Expected Power per Turbine (kW):**
   Numerical trapezoidal integration of `power_kw(v) * pdf(v)` from `0` to `35.0 m/s` in `0.1 m/s` steps, multiplied by the air density ratio `(air_density / 1.225)`.
3. **Capacity Factor (`physics_cf`):**
   `physics_cf = single_mean_kw / rated_power_kw`.
4. **Annual Energy Production (`physics_aep_mwh`):**
   `physics_aep_mwh = n_turbines * single_mean_kw * 8760 / 1000`.

## Generic Reference Curve vs. Site Turbine Class

- **40-Row Reference Validation:** Using the generic curve (`v_in = 3.5 m/s`, `v_rated = 11.0 m/s`, `v_out = 25.0 m/s`) against all 40 rows of `reference_sites.json`, `compute_physics_yield` matches `physics_aep_mwh` with a mean error of `1.406%`, maximum error of `3.798%` (`sirajganj`), and capacity-factor MAE of `0.002937` (all well under `10%`).
- **Site Endpoint (`GET /api/v1/sites/{id}/yield`):** Uses the site's selected `TurbineClass` (`g36`, `g45`, or `g62`, each with `v_in = 3.0 m/s`) and the actual placed turbine count `len(site.turbines)`. If `0` turbines are placed, `physics_aep_mwh` is `0.0` while `physics_cf` still reflects single-turbine performance.

## Conservative Baseline Interpretation

Physics yield represents the **lower, conservative screening estimate** because ERA5 reanalysis underestimates local hub-height wind acceleration and meso-scale coastal effects at many real-world sites.
