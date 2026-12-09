# Data Notes, Known Dataset Traps, and Screening Caveats

This document records the critical data quality findings from `data/raw/training_table.csv` (40 processed rows, 26 columns) and `training_table_log.json`.

## The Three Data Traps

1. **Trap 1 — Bangladesh Rows Have No Measured Labels:**
   For all 10 Bangladesh rows (`state == "BD"`), the raw CSV sets `actual_aep_mwh == physics_aep_mwh` and `correction_factor == 1.0`. These are **not** real measured plant labels. AEOLUS sets `is_labelled = False` and nulls `actual_aep_mwh`, `actual_cf`, and `correction_factor` for every `BD` row (`source = "physics_only"`), training strictly on the 30 US rows (`is_labelled = state != "BD"`).
2. **Trap 2 — Corrupted `region` Column:**
   In the raw table, 34 of 40 rows (including US wind farms) erroneously say `region = "bangladesh"`. AEOLUS completely ignores `region` and partitions labelled vs. unlabelled sites using `state`.
3. **Trap 3 — Systematic Physics Underestimation at Lower Wind Speeds:**
   ERA5 physics underestimates measured generation at many US sites, causing `correction_factor` (`actual_aep_mwh / physics_aep_mwh`) to correlate at roughly `-0.90` with `era5_mean_ws_ms`.

## The 6 Skipped US Wind Plants

`training_table_log.json` records `40` processed rows, `10` physics-only BD rows, and `6` skipped US plants excluded because their reported capacity factors (`cf > 1.0`) were physically impossible due to capacity/generation mismatches:

- `alta_wind_energy_57294` (`cf = 28.985`)
- `manzana_wind_57484` (`cf = 54.625`)
- `ocotillo_express_57514` (`cf = 4.579`)
- `pryor_mountain_wind_59757` (`cf = 6.447`)
- `solano_wind_7526` (`cf = 6.187`)
- `windy_flats_wind_57159` (`cf = 6.762`)

## US-to-Bangladesh Upper-Range Scenario Caveat

Applying a correction factor learned on 30 US wind farms to Bangladesh sites multiplies physics output by approximately `2.2x` to `3.7x` (`2.193x` at `hatiya_island` up to `3.697x` at `sirajganj`; for example, `cox_bazar` reference CF rises from `~0.078` to `~0.23`). Because US terrain, hub heights, wake conditions, and grid curtailment differ from Bangladesh, **the ML-corrected figure is an upper-range scenario learned from US sites, not a prediction or guarantee**, and `sirajganj` (`3.7482 m/s < 4.0616 m/s`) must always be flagged as `extrapolating`. All outputs remain `demo screening data, not bankable`.
