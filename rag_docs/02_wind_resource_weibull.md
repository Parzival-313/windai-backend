# Wind Resource Data and Weibull Distribution

AEOLUS stores 40 reference locations in `app/data/reference_sites.json` derived from ERA5 reanalysis data: 30 labelled US wind farms and 10 unlabelled Bangladesh candidate sites.

## Resource Metrics

For any user site, `GET /api/v1/sites/{id}/resource` matches the site center to the nearest reference site using geodesic distance (`matched_reference.code`, `matched_reference.distance_m`) and returns:

- **`weibull_a` (m/s):** Weibull scale parameter (`A`), representing characteristic wind speed.
- **`weibull_k` (dimensionless):** Weibull shape parameter (`k`), measuring wind speed consistency (higher `k` indicates narrower distribution around the mean).
- **`mean_ws_ms` (m/s):** Annual mean wind speed.
- **`dominant_dir_deg` (°):** Prevailing wind direction (`0–360°`), used to orient turbine rows perpendicular to the wind.
- **`quarterly_mean_ws` (`q1`–`q4`, m/s):** Seasonal mean wind speeds across the four quarters.
- **`monthly_std_ms` (m/s):** Month-to-month wind speed standard deviation.
- **`air_density` (kg/m³):** Site mean air density used to scale aerodynamic power relative to standard sea-level density (`1.225 kg/m³`).

## Bangladesh Monsoon Seasonality

Across Bangladesh reference sites, winds show strong monsoon seasonality:

- **Peak Quarters (`Q2` and `Q3`):** Southwest monsoon winds peak in `Q2` and `Q3` (for example, `hatiya_island` reaches `5.9631 m/s` in `Q2` and `6.3928 m/s` in `Q3`; `sandwip_offshore` reaches `5.8458 m/s` in `Q2` and `6.2603 m/s` in `Q3`).
- **Low-Wind Quarters (`Q4` and `Q1`):** Post-monsoon `Q4` is consistently the calmest period (`2.8653 m/s` at `sirajganj` to `3.6816 m/s` at `hatiya_island`).
- **Southern Islands Exception (`st_martins`, `teknaf`):** These southernmost sites maintain relatively stronger `Q1` winds (`5.0623 m/s` at `st_martins` and `4.5957 m/s` at `teknaf`).
