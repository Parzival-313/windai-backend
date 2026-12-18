"""DSPy-side pieces that run without DSPy: the fixed metric and the optional exported prompt."""

import json

import pytest

from app.agents.summary_metric import WEIGHTS, score_summary
from app.core.config import get_settings
from app.core.errors import AppError
from app.services import summary_service

PAYLOAD = {
    "resource": {"mean_ws_ms": 5.08},
    "physics_yield": {"physics_aep_mwh": 41234.5},
    "ml_yield": {
        "corrected_aep_mwh": 52000.2,
        "range_cf": {"low": 0.28, "high": 0.41},
        "extrapolating": True,
        "factor": 1.26,
    },
    "disclaimer": "demo screening data, not bankable",
}
GOOD = (
    "Mean wind speed is 5.08 m/s. The physics yield of 41234.5 MWh is the conservative baseline; "
    "the ML-corrected 52000.2 MWh is an upper-range scenario (CF 0.28 to 0.41). The site is "
    "outside the training range (extrapolating). Demo screening data, not bankable."
)


def test_weights_sum_to_one():
    assert sum(WEIGHTS.values()) == pytest.approx(1.0)


def test_good_summary_scores_one():
    assert score_summary(GOOD, PAYLOAD)["total"] == pytest.approx(1.0)


def test_invented_number_lowers_numbers_score():
    bad = GOOD + " Payback is 7 years and revenue 123456 BDT."
    parts = score_summary(bad, PAYLOAD)
    assert parts["numbers"] < 1.0 and parts["total"] < 1.0


def test_bankable_claim_and_missing_disclaimer_are_penalised():
    bad = GOOD.replace("Demo screening data, not bankable.", "This is bankable and P90 safe.")
    parts = score_summary(bad, PAYLOAD)
    assert parts["disclaimer"] == 0.0 and parts["framing"] == 0.0


def test_missing_extrapolation_warning_is_penalised():
    text = GOOD.replace("outside the training range (extrapolating)", "typical")
    assert score_summary(text, PAYLOAD)["extrap"] == 0.0


def test_bengali_digits_are_normalised():
    bn = GOOD.replace("5.08", "৫.০৮")
    assert score_summary(bn, PAYLOAD)["numbers"] == pytest.approx(1.0)


def test_exported_prompt_is_used_and_bad_file_is_an_error(tmp_path, monkeypatch):
    f = tmp_path / "p.json"
    f.write_text(json.dumps({"instructions": "Lead with the CF range.", "demos": []}))
    monkeypatch.setenv("SUMMARY_PROMPT_FILE", str(f))
    get_settings.cache_clear()
    try:
        msgs = summary_service.build_summary_messages({"a": 1}, language="en")
        assert "Lead with the CF range." in msgs[0]["content"]
        assert "Use ONLY the numbers" in msgs[0]["content"]  # built-in rules stay
        f.write_text("not json")
        with pytest.raises(AppError) as exc:
            summary_service.build_summary_messages({"a": 1}, language="en")
        assert exc.value.code == "SUMMARY_PROMPT_INVALID"
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()


def test_default_prompt_unchanged_without_file():
    msgs = summary_service.build_summary_messages({"a": 1}, language="en")
    assert "Tuned guidance" not in msgs[0]["content"]
