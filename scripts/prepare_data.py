"""Offline data preparation for AEOLUS reference sites and ML correction model.

Reads ``data/raw/training_table.csv`` and produces:
- ``app/data/reference_sites.json`` (all 40 sites; BD rows have null labels)
- ``app/data/ml_correction.json`` (OLS log(correction_factor) ~ era5_mean_ws_ms)

Run offline with:
    uv run --with pandas --with scikit-learn python scripts/prepare_data.py
"""

from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.linear_model import LinearRegression
from sklearn.model_selection import LeaveOneOut

ROOT = Path(__file__).resolve().parents[1]
RAW_CSV = ROOT / "data" / "raw" / "training_table.csv"
OUT_DIR = ROOT / "app" / "data"
REFERENCE_SITES_PATH = OUT_DIR / "reference_sites.json"
ML_CORRECTION_PATH = OUT_DIR / "ml_correction.json"

REQUIRED_COLUMNS = {
    "plant_code",
    "plant_name",
    "state",
    "region",
    "lat",
    "lon",
    "plant_capacity_mw",
    "n_turbines",
    "hub_height_m",
    "rated_power_kw",
    "era5_weibull_A",
    "era5_weibull_k",
    "era5_mean_ws_ms",
    "era5_dominant_dir",
    "era5_ws_q1",
    "era5_ws_q2",
    "era5_ws_q3",
    "era5_ws_q4",
    "era5_ws_monthly_std",
    "mean_rho_kg_m3",
    "density_tier",
    "actual_aep_mwh",
    "physics_aep_mwh",
    "actual_cf",
    "correction_factor",
    "source",
}


def build_reference_sites(df: pd.DataFrame) -> list[dict[str, object]]:
    """Map raw CSV rows to normalized reference site dictionaries."""
    # Trap 2: region is corrupted (34 rows say "bangladesh", including US plants); drop it.
    clean = df.drop(columns=["region"]).copy()
    # Trap 1: BD rows have dummy labels (actual_aep_mwh == physics_aep_mwh, factor == 1.0).
    clean["is_labelled"] = clean["state"].astype(str).str.strip().ne("BD")
    clean = clean.sort_values("plant_code", kind="mergesort").reset_index(drop=True)

    records: list[dict[str, object]] = []
    for row in clean.itertuples(index=False):
        is_labelled = bool(row.is_labelled)
        plant_capacity_mw = float(row.plant_capacity_mw)
        physics_aep_mwh = float(row.physics_aep_mwh)
        physics_cf = round(physics_aep_mwh / (plant_capacity_mw * 8760.0), 6)

        records.append(
            {
                "code": str(row.plant_code),
                "name": str(row.plant_name),
                "state": str(row.state).strip(),
                "is_labelled": is_labelled,
                "lat": float(row.lat),
                "lon": float(row.lon),
                "plant_capacity_mw": plant_capacity_mw,
                "n_turbines": int(row.n_turbines),
                "hub_height_m": float(row.hub_height_m),
                "rated_power_kw": float(row.rated_power_kw),
                "weibull_a": float(row.era5_weibull_A),
                "weibull_k": float(row.era5_weibull_k),
                "mean_ws_ms": float(row.era5_mean_ws_ms),
                "dominant_dir_deg": float(row.era5_dominant_dir),
                "quarterly_mean_ws": {
                    "q1": float(row.era5_ws_q1),
                    "q2": float(row.era5_ws_q2),
                    "q3": float(row.era5_ws_q3),
                    "q4": float(row.era5_ws_q4),
                },
                "monthly_std_ms": float(row.era5_ws_monthly_std),
                "air_density": float(row.mean_rho_kg_m3),
                "density_tier": int(row.density_tier),
                "physics_aep_mwh": physics_aep_mwh,
                "physics_cf": physics_cf,
                "actual_aep_mwh": float(row.actual_aep_mwh) if is_labelled else None,
                "actual_cf": float(row.actual_cf) if is_labelled else None,
                "correction_factor": float(row.correction_factor) if is_labelled else None,
                "source": str(row.source),
            }
        )
    return records


def fit_ml_correction(df: pd.DataFrame) -> dict[str, object]:
    """Train OLS on labelled US rows only and compute leave-one-out CF MAE."""
    is_labelled = df["state"].astype(str).str.strip().ne("BD")
    labelled = df.loc[is_labelled].copy().reset_index(drop=True)

    x_ws = labelled[["era5_mean_ws_ms"]].to_numpy(dtype=float)
    y_log_factor = np.log(labelled["correction_factor"].to_numpy(dtype=float))
    actual_cf = labelled["actual_cf"].to_numpy(dtype=float)
    physics_cf = (
        labelled["physics_aep_mwh"] / (labelled["plant_capacity_mw"] * 8760.0)
    ).to_numpy(dtype=float)

    model = LinearRegression().fit(x_ws, y_log_factor)
    intercept = float(model.intercept_)
    coefficient = float(model.coef_[0])

    loo = LeaveOneOut()
    loo_abs_errors: list[float] = []
    for train_idx, test_idx in loo.split(x_ws):
        loo_model = LinearRegression().fit(x_ws[train_idx], y_log_factor[train_idx])
        pred_log_factor = float(loo_model.predict(x_ws[test_idx])[0])
        pred_cf = float(physics_cf[test_idx][0]) * math.exp(pred_log_factor)
        loo_abs_errors.append(abs(float(actual_cf[test_idx][0]) - pred_cf))

    physics_mae_cf = float(np.mean(np.abs(actual_cf - physics_cf)))
    loo_mae_cf = float(np.mean(loo_abs_errors))

    return {
        "model_type": "log_linear_ols",
        "feature": "era5_mean_ws_ms",
        "target": "log_correction_factor",
        "intercept": round(intercept, 6),
        "coefficient": round(coefficient, 6),
        "trained_on": int(len(labelled)),
        "total_reference_sites": int(len(df)),
        "loo_mae_cf": round(loo_mae_cf, 6),
        "physics_mae_cf": round(physics_mae_cf, 6),
        "training_ws_min_ms": round(float(x_ws.min()), 4),
        "training_ws_max_ms": round(float(x_ws.max()), 4),
        "caveat": (
            "Trained on 30 US wind farms; applying to Bangladesh represents an upper-range "
            "scenario, not a bankable prediction. Sites with mean_ws_ms outside "
            "[training_ws_min_ms, training_ws_max_ms] are extrapolating."
        ),
    }


def main() -> None:
    if not RAW_CSV.exists():
        raise FileNotFoundError(f"Missing raw training table: {RAW_CSV}")

    df = pd.read_csv(RAW_CSV)
    missing = REQUIRED_COLUMNS - set(df.columns)
    if missing:
        raise ValueError(f"Missing required CSV columns: {sorted(missing)}")

    reference_sites = build_reference_sites(df)
    ml_correction = fit_ml_correction(df)

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    REFERENCE_SITES_PATH.write_text(
        json.dumps(reference_sites, indent=2) + "\n", encoding="utf-8"
    )
    ML_CORRECTION_PATH.write_text(
        json.dumps(ml_correction, indent=2) + "\n", encoding="utf-8"
    )

    unlabelled = len(reference_sites) - int(ml_correction["trained_on"])
    print(
        f"Loaded {len(reference_sites)} rows "
        f"({ml_correction['trained_on']} labelled, {unlabelled} unlabelled)"
    )
    print(
        f"OLS: intercept={ml_correction['intercept']}, "
        f"coefficient={ml_correction['coefficient']}"
    )
    print(
        f"MAE (CF): physics_mae_cf={ml_correction['physics_mae_cf']}, "
        f"loo_mae_cf={ml_correction['loo_mae_cf']}"
    )
    print(
        f"Training ws range: [{ml_correction['training_ws_min_ms']}, "
        f"{ml_correction['training_ws_max_ms']}] m/s"
    )
    print(
        f"Wrote {REFERENCE_SITES_PATH.relative_to(ROOT)} "
        f"and {ML_CORRECTION_PATH.relative_to(ROOT)}"
    )


if __name__ == "__main__":
    main()
