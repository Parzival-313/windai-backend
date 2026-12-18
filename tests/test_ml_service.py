"""Unit tests for pure-Python ML correction loader and predictor (app/services/ml_service.py)."""

import json
import math

import pytest

from app.services import ml_service, resource_service


def test_load_ml_correction_cached_and_matches_artifact():
    ml_service.load_ml_correction.cache_clear()
    first = ml_service.load_ml_correction()
    second = ml_service.load_ml_correction()

    assert first is second
    raw = json.loads(ml_service.ML_CORRECTION_PATH.read_text(encoding="utf-8"))
    assert first.model_dump() == raw
    assert first.trained_on == 30
    assert first.total_reference_sites == 40
    assert first.training_ws_min_ms == pytest.approx(4.0616)
    assert first.training_ws_max_ms == pytest.approx(7.2996)


def test_predict_ml_correction_formula_and_clamping():
    artifact = ml_service.load_ml_correction()

    pred = ml_service.predict_ml_correction(physics_cf=0.078221, mean_ws_ms=4.3148)
    expected_factor = math.exp(artifact.intercept + artifact.coefficient * 4.3148)
    expected_cf = 0.078221 * expected_factor
    assert pred.factor == pytest.approx(expected_factor)
    assert pred.corrected_cf == pytest.approx(expected_cf)
    assert pred.range_cf_low == pytest.approx(expected_cf - artifact.loo_mae_cf)
    assert pred.range_cf_high == pytest.approx(expected_cf + artifact.loo_mae_cf)
    assert pred.extrapolating is False

    # Upper clamp: physics_cf * factor > 1.0 clamps corrected_cf and range_cf_high to 1.0
    high = ml_service.predict_ml_correction(physics_cf=0.95, mean_ws_ms=4.5)
    assert high.factor > 1.0
    assert high.corrected_cf == 1.0
    assert high.range_cf_high == 1.0
    assert high.range_cf_low == pytest.approx(1.0 - artifact.loo_mae_cf)

    # Lower clamp: 0.0 and tiny CF clamp range_cf_low to 0.0
    zero = ml_service.predict_ml_correction(physics_cf=0.0, mean_ws_ms=5.0)
    assert zero.corrected_cf == 0.0
    assert zero.range_cf_low == 0.0
    assert zero.range_cf_high == pytest.approx(artifact.loo_mae_cf)

    tiny = ml_service.predict_ml_correction(physics_cf=0.01, mean_ws_ms=6.5)
    assert tiny.corrected_cf < artifact.loo_mae_cf
    assert tiny.range_cf_low == 0.0
    assert tiny.range_cf_high == pytest.approx(tiny.corrected_cf + artifact.loo_mae_cf)


@pytest.mark.parametrize(
    ("physics_cf", "mean_ws_ms"),
    [
        (-0.01, 5.0),
        (math.nan, 5.0),
        (math.inf, 5.0),
        (0.1, -0.5),
        (0.1, math.nan),
        (0.1, math.inf),
    ],
)
def test_predict_ml_correction_rejects_invalid_inputs(physics_cf, mean_ws_ms):
    with pytest.raises(ValueError):
        ml_service.predict_ml_correction(physics_cf=physics_cf, mean_ws_ms=mean_ws_ms)


def test_predict_ml_correction_extrapolation_boundaries():
    artifact = ml_service.load_ml_correction()
    ws_min = artifact.training_ws_min_ms
    ws_max = artifact.training_ws_max_ms

    assert ml_service.predict_ml_correction(
        physics_cf=0.1, mean_ws_ms=ws_min - 0.0001
    ).extrapolating
    assert not ml_service.predict_ml_correction(physics_cf=0.1, mean_ws_ms=ws_min).extrapolating
    assert not ml_service.predict_ml_correction(physics_cf=0.1, mean_ws_ms=ws_max).extrapolating
    assert ml_service.predict_ml_correction(
        physics_cf=0.1, mean_ws_ms=ws_max + 0.0001
    ).extrapolating


def test_bd_reference_sites_extrapolation_and_upper_scenario_bounds():
    bd_sites = {s.code: s for s in resource_service.list_reference_sites(state="BD")}
    assert len(bd_sites) == 10

    for code, ref in bd_sites.items():
        pred = ml_service.predict_ml_correction(
            physics_cf=ref.physics_cf,
            mean_ws_ms=ref.mean_ws_ms,
        )
        assert 2.15 <= pred.factor <= 3.75, f"{code}: factor={pred.factor}"
        if code == "sirajganj":
            assert ref.mean_ws_ms < 4.0616
            assert pred.extrapolating is True
        else:
            assert pred.extrapolating is False

    cox = bd_sites["cox_bazar"]
    cox_pred = ml_service.predict_ml_correction(
        physics_cf=cox.physics_cf,
        mean_ws_ms=cox.mean_ws_ms,
    )
    assert cox.physics_cf == pytest.approx(0.078221, abs=1e-6)
    assert 0.22 < cox_pred.corrected_cf < 0.24
