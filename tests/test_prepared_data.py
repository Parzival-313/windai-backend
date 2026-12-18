"""Tests for P1 prepared data files (app/data/reference_sites.json & ml_correction.json)."""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REFERENCE_SITES_PATH = ROOT / "app" / "data" / "reference_sites.json"
ML_CORRECTION_PATH = ROOT / "app" / "data" / "ml_correction.json"

EXPECTED_BD_CODES = {
    "bob_north",
    "chittagong_coast",
    "cox_bazar",
    "feni_coastal",
    "hatiya_island",
    "kutubdia_island",
    "sandwip_offshore",
    "sirajganj",
    "st_martins",
    "teknaf",
}

REQUIRED_SITE_KEYS = {
    "code",
    "name",
    "state",
    "is_labelled",
    "lat",
    "lon",
    "plant_capacity_mw",
    "n_turbines",
    "hub_height_m",
    "rated_power_kw",
    "weibull_a",
    "weibull_k",
    "mean_ws_ms",
    "dominant_dir_deg",
    "quarterly_mean_ws",
    "monthly_std_ms",
    "air_density",
    "density_tier",
    "physics_aep_mwh",
    "physics_cf",
    "actual_aep_mwh",
    "actual_cf",
    "correction_factor",
    "source",
}


def test_prepared_json_files_exist() -> None:
    assert REFERENCE_SITES_PATH.is_file(), f"Missing {REFERENCE_SITES_PATH}"
    assert ML_CORRECTION_PATH.is_file(), f"Missing {ML_CORRECTION_PATH}"


def test_reference_sites_counts_and_traps() -> None:
    sites = json.loads(REFERENCE_SITES_PATH.read_text(encoding="utf-8"))
    assert isinstance(sites, list)
    assert len(sites) == 40

    labelled = [s for s in sites if s["is_labelled"] is True]
    unlabelled = [s for s in sites if s["is_labelled"] is False]
    assert len(labelled) == 30
    assert len(unlabelled) == 10

    # Trap 1: BD rows are unlabelled and must not carry fake measured labels.
    assert {s["code"] for s in unlabelled} == EXPECTED_BD_CODES
    for s in unlabelled:
        assert s["state"] == "BD"
        assert s["actual_aep_mwh"] is None
        assert s["actual_cf"] is None
        assert s["correction_factor"] is None

    for s in labelled:
        assert s["state"] != "BD"
        assert isinstance(s["actual_aep_mwh"], float) and s["actual_aep_mwh"] > 0
        assert isinstance(s["actual_cf"], float) and s["actual_cf"] > 0
        assert isinstance(s["correction_factor"], float) and s["correction_factor"] > 0

    # Trap 2: corrupted region column must be excluded.
    for s in sites:
        assert "region" not in s
        assert REQUIRED_SITE_KEYS.issubset(s.keys())
        assert set(s["quarterly_mean_ws"].keys()) == {"q1", "q2", "q3", "q4"}


def test_ml_correction_metrics_and_extrapolation_bounds() -> None:
    ml = json.loads(ML_CORRECTION_PATH.read_text(encoding="utf-8"))
    sites = json.loads(REFERENCE_SITES_PATH.read_text(encoding="utf-8"))

    assert ml["trained_on"] == 30
    assert ml["total_reference_sites"] == 40
    assert 0.05 <= ml["loo_mae_cf"] <= 0.08
    assert 0.09 <= ml["physics_mae_cf"] <= 0.12
    assert ml["loo_mae_cf"] < ml["physics_mae_cf"]
    assert ml["coefficient"] < 0
    assert ml["training_ws_min_ms"] < ml["training_ws_max_ms"]

    by_code = {s["code"]: s for s in sites}
    assert by_code["sirajganj"]["mean_ws_ms"] < ml["training_ws_min_ms"]
