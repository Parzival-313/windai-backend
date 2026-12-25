# AI Correction Model (`app/services/ml_service.py`)

Because ERA5-based physics calculations systematically underestimate real output at many lower-wind-speed sites, AEOLUS provides an optional AI-corrected upper-range scenario via `GET /api/v1/sites/{id}/yield/ml`.

## Model Specification (`app/data/ml_correction.json`)

- **Model Type:** Pure-Python log-linear Ordinary Least Squares (`log_linear_ols`), loaded once at API startup with zero runtime AI-library dependencies (`no scikit-learn`, `pandas`, or `torch`).
- **Training Set:** `trained_on = 30` labelled US wind farms (`state != "BD"`), covering `mean_ws_ms` from `4.0616 m/s` (`mohave_county_wind_63114`) to `7.2996 m/s` (`top_of_world_wind_57327`).
- **Equation:**
  - `factor = exp(2.781373 - 0.393236 * mean_ws_ms)`
  - `corrected_cf = min(1.0, max(0.0, physics_cf * factor))`
  - `corrected_aep_mwh = n_turbines * rated_power_kw * corrected_cf * 8760 / 1000`
- **Leave-One-Out (LOO) Validation on 30 US Farms:**
  - Physics-only capacity-factor MAE: `0.102236` (`~0.102`)
  - AI-corrected LOO capacity-factor MAE: `0.061915` (`~0.062`)

## Uncertainty Range and Extrapolation Flag

- **`range_cf`:** `[max(0.0, corrected_cf - 0.061915), min(1.0, corrected_cf + 0.061915)]`.
- **`extrapolating`:** `true` whenever `mean_ws_ms < 4.0616` or `mean_ws_ms > 7.2996`.
- Among the 10 Bangladesh reference sites, correction factors range from `2.193` (`hatiya_island`, `5.0761 m/s`) to `3.697` (`sirajganj`, `3.7482 m/s`). Only `sirajganj` falls below `4.0616 m/s` and triggers `extrapolating = true`.
- The app always reports physics yield and AI-corrected yield together so users see both the conservative baseline and the upper-range scenario (`demo screening data, not bankable`).
