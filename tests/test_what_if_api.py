"""API & service tests for B2: POST /api/v1/sites/{id}/what-if."""

import uuid

import pytest

from app.core.errors import FieldValidationError
from app.models.user import User
from app.schemas.resource import DEMO_DISCLAIMER
from app.schemas.sites import SiteCreate
from app.services import site_service, what_if_service

SITES_BASE = "/api/v1/sites"


def test_what_if_requires_auth(client):
    r = client.post(f"{SITES_BASE}/{uuid.uuid4()}/what-if", json={"count": 20})
    assert r.status_code == 401
    assert r.json()["error"]["code"] == "NOT_AUTHENTICATED"


def test_what_if_unknown_and_other_users_site_is_404(client, db, auth_headers):
    r_missing = client.post(
        f"{SITES_BASE}/{uuid.uuid4()}/what-if", json={"count": 20}, headers=auth_headers
    )
    assert r_missing.status_code == 404
    assert r_missing.json()["error"]["code"] == "SITE_NOT_FOUND"

    other = User(email="other-whatif@example.com", password_hash="x")
    db.add(other)
    db.commit()
    theirs = site_service.create_site(db, other, SiteCreate(lat=21.45, lon=91.98))

    r_other = client.post(
        f"{SITES_BASE}/{theirs.id}/what-if", json={"count": 20}, headers=auth_headers
    )
    assert r_other.status_code == 404
    assert r_other.json()["error"]["code"] == "SITE_NOT_FOUND"


def test_what_if_validation_and_unknown_turbine_class(client, auth_headers, db, admin_user):
    created = client.post(
        SITES_BASE,
        json={"name": "Cox's Bazar", "lat": 21.45, "lon": 91.98, "count": 10, "model": "g36"},
        headers=auth_headers,
    )
    assert created.status_code == 201
    site_id = created.json()["id"]

    for bad_payload in (
        {},
        {"count": 0},
        {"count": 81},
        {"count": 10, "unexpected": True},
    ):
        r = client.post(f"{SITES_BASE}/{site_id}/what-if", json=bad_payload, headers=auth_headers)
        assert r.status_code == 422
        assert r.json()["error"]["code"] == "VALIDATION_ERROR"

    r_cls = client.post(
        f"{SITES_BASE}/{site_id}/what-if",
        json={"count": 20, "turbine_class_id": "nonexistent"},
        headers=auth_headers,
    )
    assert r_cls.status_code == 404
    assert r_cls.json()["error"]["code"] == "TURBINE_CLASS_NOT_FOUND"

    with pytest.raises(FieldValidationError):
        what_if_service.simulate_site_what_if(
            db,
            admin_user,
            uuid.UUID(site_id),
            count=True,  # type: ignore[arg-type]
        )


def test_what_if_scales_linearly_and_does_not_mutate_saved_site(client, auth_headers):
    created = client.post(
        SITES_BASE,
        json={
            "name": "Cox's Bazar",
            "lat": 21.45,
            "lon": 91.98,
            "radius": 3000,
            "count": 10,
            "model": "g36",
        },
        headers=auth_headers,
    )
    assert created.status_code == 201
    site_before = created.json()
    site_id = site_before["id"]
    assert len(site_before["turbines"]) == 10

    r = client.post(
        f"{SITES_BASE}/{site_id}/what-if",
        json={"count": 20},
        headers=auth_headers,
    )
    assert r.status_code == 200, r.text
    body = r.json()

    assert set(body.keys()) == {
        "site_id",
        "site_name",
        "matched_reference",
        "mean_ws_ms",
        "factor",
        "extrapolating",
        "baseline",
        "scenario",
        "delta",
        "model",
        "caveat",
        "disclaimer",
    }
    assert body["site_id"] == site_id
    assert body["site_name"] == "Cox's Bazar"
    assert body["matched_reference"]["code"] == "cox_bazar"
    assert body["extrapolating"] is False
    assert body["disclaimer"] == DEMO_DISCLAIMER

    base = body["baseline"]
    scen = body["scenario"]
    delta = body["delta"]

    assert base["turbine_class_id"] == "g36"
    assert base["n_turbines"] == 10
    assert base["installed_capacity_mw"] == pytest.approx(36.0)
    assert scen["turbine_class_id"] == "g36"
    assert scen["n_turbines"] == 20
    assert scen["installed_capacity_mw"] == pytest.approx(72.0)

    # Same turbine class keeps CFs identical and doubles AEP.
    assert scen["physics_cf"] == base["physics_cf"]
    assert scen["corrected_cf"] == base["corrected_cf"]
    assert scen["physics_aep_mwh"] == pytest.approx(base["physics_aep_mwh"] * 2.0, abs=0.2)
    assert scen["corrected_aep_mwh"] == pytest.approx(base["corrected_aep_mwh"] * 2.0, abs=0.2)

    assert delta["n_turbines"] == 10
    assert delta["installed_capacity_mw"] == pytest.approx(36.0)
    assert delta["physics_aep_pct_change"] == pytest.approx(100.0, abs=0.05)
    assert delta["corrected_aep_pct_change"] == pytest.approx(100.0, abs=0.05)

    # Verify persisted site was NOT mutated.
    r_after = client.get(f"{SITES_BASE}/{site_id}", headers=auth_headers)
    assert r_after.status_code == 200
    site_after = r_after.json()
    assert site_after["count"] == 10
    assert site_after["model"] == "g36"
    assert len(site_after["turbines"]) == 10


def test_what_if_turbine_class_override_and_sirajganj_extrapolating(client, auth_headers):
    created = client.post(
        SITES_BASE,
        json={
            "name": "Sirajganj",
            "lat": 24.45,
            "lon": 89.72,
            "radius": 3000,
            "count": 15,
            "model": "g36",
        },
        headers=auth_headers,
    )
    assert created.status_code == 201
    site_id = created.json()["id"]

    r = client.post(
        f"{SITES_BASE}/{site_id}/what-if",
        json={"count": 25, "turbine_class_id": "g62"},
        headers=auth_headers,
    )
    assert r.status_code == 200, r.text
    body = r.json()

    assert body["matched_reference"]["code"] == "sirajganj"
    assert body["extrapolating"] is True
    assert body["baseline"]["turbine_class_id"] == "g36"
    assert body["baseline"]["rated_power_kw"] == 3600.0
    assert body["scenario"]["turbine_class_id"] == "g62"
    assert body["scenario"]["rated_power_kw"] == 6200.0
    assert body["scenario"]["n_turbines"] == 25
    assert body["scenario"]["installed_capacity_mw"] == pytest.approx(155.0)
    assert body["scenario"]["physics_cf"] != body["baseline"]["physics_cf"]
    assert body["disclaimer"] == DEMO_DISCLAIMER

    # Saved site remains g36 with 15 turbines.
    site_after = client.get(f"{SITES_BASE}/{site_id}", headers=auth_headers).json()
    assert site_after["model"] == "g36"
    assert site_after["count"] == 15


def test_what_if_zero_turbine_baseline_handles_pct_change_cleanly(client, auth_headers):
    created = client.post(
        SITES_BASE,
        json={"name": "Empty Layout", "lat": 21.45, "lon": 91.98, "count": 5, "model": "g36"},
        headers=auth_headers,
    )
    assert created.status_code == 201
    site_id = created.json()["id"]

    cleared = client.put(f"{SITES_BASE}/{site_id}/turbines", json=[], headers=auth_headers)
    assert cleared.status_code == 200
    assert cleared.json() == []

    r = client.post(
        f"{SITES_BASE}/{site_id}/what-if",
        json={"count": 12},
        headers=auth_headers,
    )
    assert r.status_code == 200, r.text
    body = r.json()

    assert body["baseline"]["n_turbines"] == 0
    assert body["baseline"]["physics_aep_mwh"] == 0.0
    assert body["baseline"]["corrected_aep_mwh"] == 0.0
    assert body["scenario"]["n_turbines"] == 12
    assert body["scenario"]["physics_aep_mwh"] > 0.0
    assert body["delta"]["n_turbines"] == 12
    assert body["delta"]["physics_aep_pct_change"] is None
    assert body["delta"]["corrected_aep_pct_change"] is None
    assert body["disclaimer"] == DEMO_DISCLAIMER
