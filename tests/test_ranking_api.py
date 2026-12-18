"""API & service tests for B1: GET /api/v1/reference-sites/rank."""

import pytest

from app.schemas.resource import DEMO_DISCLAIMER
from app.services import ml_service, ranking_service

RANK_URL = "/api/v1/reference-sites/rank"


def test_rank_bd_sites_requires_auth(client):
    r = client.get(RANK_URL)
    assert r.status_code == 401
    assert r.json()["error"]["code"] == "NOT_AUTHENTICATED"


def test_rank_bd_sites_defaults_to_physics_cf_and_g36(client, auth_headers):
    r = client.get(RANK_URL, headers=auth_headers)
    assert r.status_code == 200, r.text
    body = r.json()

    assert set(body.keys()) == {
        "count",
        "sort_by",
        "turbine_class_id",
        "rated_power_kw",
        "sites",
        "model",
        "caveat",
        "disclaimer",
    }
    assert body["count"] == 10
    assert body["sort_by"] == "physics_cf"
    assert body["turbine_class_id"] == "g36"
    assert body["rated_power_kw"] == 3600.0
    assert body["disclaimer"] == DEMO_DISCLAIMER
    assert isinstance(body["caveat"], str) and len(body["caveat"]) > 0

    artifact = ml_service.load_ml_correction()
    assert body["model"] == {
        "trained_on": 30,
        "loo_mae_cf": artifact.loo_mae_cf,
        "physics_mae_cf": artifact.physics_mae_cf,
    }

    sites = body["sites"]
    assert len(sites) == 10
    assert [s["rank"] for s in sites] == list(range(1, 11))
    assert all(s["state"] == "BD" for s in sites)
    assert all(s["turbine_class_id"] == "g36" for s in sites)
    assert all(s["rated_power_kw"] == 3600.0 for s in sites)

    # Hatiya Island has the highest physics_cf; Sirajganj is lowest and extrapolating.
    assert sites[0]["code"] == "hatiya_island"
    assert sites[0]["name"] == "Hatiya Island"
    assert sites[-1]["code"] == "sirajganj"
    assert sites[-1]["name"] == "Sirajganj"
    assert sites[-1]["extrapolating"] is True
    assert all(s["extrapolating"] is False for s in sites[:-1])

    # Monotonically non-increasing by physics_cf and valid ML range bounds.
    cfs = [s["physics_cf"] for s in sites]
    assert cfs == sorted(cfs, reverse=True)
    for site in sites:
        assert 0.0 < site["physics_cf"] <= 1.0
        assert 0.0 <= site["corrected_cf"] <= 1.0
        assert site["corrected_cf"] > site["physics_cf"]
        assert site["corrected_aep_mwh"] > site["physics_aep_mwh"]
        assert 0.0 <= site["range_cf"]["low"] <= site["corrected_cf"]
        assert site["corrected_cf"] <= site["range_cf"]["high"] <= 1.0


@pytest.mark.parametrize(
    "metric",
    [
        "physics_cf",
        "corrected_cf",
        "mean_ws_ms",
        "physics_aep_mwh",
        "corrected_aep_mwh",
    ],
)
def test_rank_bd_sites_supports_all_sort_metrics(client, auth_headers, metric):
    r = client.get(RANK_URL, params={"sort_by": metric}, headers=auth_headers)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["sort_by"] == metric
    assert [s["rank"] for s in body["sites"]] == list(range(1, 11))

    values = [s[metric] for s in body["sites"]]
    assert values == sorted(values, reverse=True)


def test_rank_bd_sites_turbine_class_override(client, auth_headers):
    r_g36 = client.get(RANK_URL, params={"turbine_class_id": "g36"}, headers=auth_headers)
    r_g45 = client.get(RANK_URL, params={"turbine_class_id": "g45"}, headers=auth_headers)
    r_g62 = client.get(RANK_URL, params={"turbine_class_id": "g62"}, headers=auth_headers)
    assert r_g36.status_code == 200
    assert r_g45.status_code == 200
    assert r_g62.status_code == 200

    g36 = r_g36.json()
    g45 = r_g45.json()
    g62 = r_g62.json()
    assert g45["turbine_class_id"] == "g45"
    assert g45["rated_power_kw"] == 4500.0
    assert g62["turbine_class_id"] == "g62"
    assert g62["rated_power_kw"] == 6200.0

    # AEP changes with turbine class while site count and disclaimer stay consistent.
    g36_cox = next(s for s in g36["sites"] if s["code"] == "cox_bazar")
    g62_cox = next(s for s in g62["sites"] if s["code"] == "cox_bazar")
    assert g62_cox["physics_aep_mwh"] != g36_cox["physics_aep_mwh"]
    assert g62_cox["turbine_class_id"] == "g62"


def test_rank_bd_sites_validation_and_unknown_class(client, auth_headers, db):
    r_bad_metric = client.get(RANK_URL, params={"sort_by": "invalid_metric"}, headers=auth_headers)
    assert r_bad_metric.status_code == 422
    assert r_bad_metric.json()["error"]["code"] == "VALIDATION_ERROR"

    r_unknown_cls = client.get(
        RANK_URL, params={"turbine_class_id": "unknown_cls"}, headers=auth_headers
    )
    assert r_unknown_cls.status_code == 404
    assert r_unknown_cls.json()["error"]["code"] == "TURBINE_CLASS_NOT_FOUND"

    with pytest.raises(ValueError, match="Unsupported sort_by metric"):
        ranking_service.rank_bangladesh_sites(db, sort_by="bogus")  # type: ignore[arg-type]
