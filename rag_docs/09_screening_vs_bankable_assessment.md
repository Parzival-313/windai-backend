# Screening Assessment vs. Bankable Wind Study

AEOLUS is explicitly designed as a **pre-feasibility screening tool** (`demo screening data, not bankable`). Moving from AEOLUS screening to project financing requires a bankable wind resource assessment.

## What AEOLUS Includes (Screening Level)

- Coarse-grid ERA5 reanalysis Weibull parameters matched by nearest neighbor (`distance_m` may be tens of kilometers for custom user coordinates).
- Idealized manufacturer-style cubic power curves (`g36`, `g45`, `g62`) with air-density scaling, without site-specific wake loss modeling, terrain speedup/roughness modeling, electrical losses, or availability downtime.
- A 30-farm US empirical bias correction (`ml_correction.json`) intended only as an upper-range sensitivity check (`loo_mae_cf = 0.0619`).

## What a Bankable Assessment Requires

Before investment or power-purchase commitments, developers must perform:

1. **On-Site Measurements:** At least `12–24 months` of calibrated hub-height met mast or LiDAR wind speed, direction, turbulence intensity, and vertical wind shear data.
2. **Measure-Correlate-Predict (MCP):** Long-term historical adjustment correlating on-site measurements with multi-decade reanalysis data.
3. **Microscale Flow & Wake Modeling:** High-resolution terrain/roughness CFD or WAsP flow modeling plus array wake losses across the exact turbine layout.
4. **Full Loss & Uncertainty Budget (P50 / P75 / P90):** Accounting for wake, turbine availability, electrical/substation losses, curtailment, environmental/cyclone shutdowns, and statistical exceedance probabilities.
