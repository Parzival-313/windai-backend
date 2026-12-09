"""API & service tests for /api/v1/reference-sites and /api/v1/sites/{id}/resource."""

import uuid

from app.models.user import User
from app.physics import geo
from app.schemas.resource import DEMO_DISCLAIMER
from app.schemas.sites import SiteCreate
from app.services import resource_service, site_service

REF_BASE = "/api/v1/reference-sites"
SITES_BASE = "/api/v1/sites"


# --- /api/v1/reference-sites -------------------------------------------------------


def test_reference_sites_requires_auth(client):
    r = client.get(REF_BASE)
    assert r.status_code == 401
    assert r.json()["error"]["code"] == "NOT_AUTHENTICATED"


def test_reference_sites_returns_all_40_rows(client, auth_headers):
    r = client.get(REF_BASE, headers=auth_headers)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["count"] == 40
    assert len(body["sites"]) == 40
    assert body["disclaimer"] == DEMO_DISCLAIMER

    sample = body["sites"][0]
    assert {
        "code",
        "name",
        "state",
        "is_labelled",
        "lat",
        "lon",
        "weibull_a",
        "weibull_k",
        "mean_ws_ms",
        "dominant_dir_deg",
        "quarterly_mean_ws",
        "monthly_std_ms",
        "air_density",
        "physics_aep_mwh",
        "physics_cf",
    }.issubset(sample.keys())


def test_reference_sites_filter_by_state_bd(client, auth_headers):
    for q in ("BD", "bd"):
        r = client.get(f"{REF_BASE}?state={q}", headers=auth_headers)
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["count"] == 10
        assert len(body["sites"]) == 10
        assert body["disclaimer"] == DEMO_DISCLAIMER
        for s in body["sites"]:
            assert s["state"] == "BD"
            assert s["is_labelled"] is False
            assert s["actual_aep_mwh"] is None
            assert s["actual_cf"] is None
            assert s["correction_factor"] is None


def test_reference_sites_filter_by_state_tx_and_unknown(client, auth_headers):
    r_tx = client.get(f"{REF_BASE}?state=TX", headers=auth_headers)
    assert r_tx.status_code == 200
    tx_body = r_tx.json()
    assert tx_body["count"] > 0
    assert all(s["state"] == "TX" and s["is_labelled"] is True for s in tx_body["sites"])

    r_zz = client.get(f"{REF_BASE}?state=ZZ", headers=auth_headers)
    assert r_zz.status_code == 200
    assert r_zz.json() == {"count": 0, "sites": [], "disclaimer": DEMO_DISCLAIMER}


# --- /api/v1/sites/{id}/resource ---------------------------------------------------


def test_site_resource_unknown_and_bad_id(client, auth_headers):
    r_404 = client.get(f"{SITES_BASE}/{uuid.uuid4()}/resource", headers=auth_headers)
    assert r_404.status_code == 404
    assert r_404.json()["error"]["code"] == "SITE_NOT_FOUND"

    r_422 = client.get(f"{SITES_BASE}/not-a-uuid/resource", headers=auth_headers)
    assert r_422.status_code == 422


def test_site_resource_other_users_site_is_404(client, db, auth_headers):
    other = User(email="other-res@example.com", password_hash="x")
    db.add(other)
    db.commit()
    theirs = site_service.create_site(db, other, SiteCreate(lat=21.45, lon=91.98))

    r = client.get(f"{SITES_BASE}/{theirs.id}/resource", headers=auth_headers)
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "SITE_NOT_FOUND"


def test_site_resource_exact_match_coxs_bazar(client, auth_headers):
    created = client.post(
        SITES_BASE,
        json={"name": "Cox's Bazar", "lat": 21.45, "lon": 91.98},
        headers=auth_headers,
    )
    assert created.status_code == 201, created.text
    site_id = created.json()["id"]

    r = client.get(f"{SITES_BASE}/{site_id}/resource", headers=auth_headers)
    assert r.status_code == 200, r.text
    body = r.json()

    assert set(body.keys()) == {
        "site_id",
        "matched_reference",
        "weibull_a",
        "weibull_k",
        "mean_ws_ms",
        "dominant_dir_deg",
        "quarterly_mean_ws",
        "monthly_std_ms",
        "air_density",
        "disclaimer",
    }
    assert body["site_id"] == site_id
    assert body["matched_reference"] == {
        "code": "cox_bazar",
        "name": "cox_bazar",
        "state": "BD",
        "distance_m": 0.0,
    }
    assert body["weibull_a"] == 4.8365
    assert body["weibull_k"] == 2.1471
    assert body["mean_ws_ms"] == 4.3148
    assert body["dominant_dir_deg"] == 231.19
    assert body["quarterly_mean_ws"] == {
        "q1": 4.3334,
        "q2": 4.4351,
        "q3": 5.1184,
        "q4": 3.3788,
    }
    assert body["monthly_std_ms"] == 0.8653
    assert body["air_density"] == 1.1442
    assert body["disclaimer"] == DEMO_DISCLAIMER


def test_site_resource_nearest_match_with_distance(client, auth_headers):
    # Near Kutubdia Island (21.83, 91.85)
    lat, lon = 21.84, 91.86
    created = client.post(
        SITES_BASE,
        json={"name": "Near Kutubdia", "lat": lat, "lon": lon},
        headers=auth_headers,
    )
    assert created.status_code == 201, created.text
    site_id = created.json()["id"]

    r = client.get(f"{SITES_BASE}/{site_id}/resource", headers=auth_headers)
    assert r.status_code == 200, r.text
    body = r.json()

    expected_dist = round(geo.distance_m(lat, lon, 21.83, 91.85), 1)
    assert body["matched_reference"]["code"] == "kutubdia_island"
    assert body["matched_reference"]["state"] == "BD"
    assert body["matched_reference"]["distance_m"] == expected_dist
    assert body["disclaimer"] == DEMO_DISCLAIMER


# --- reusable service functions ----------------------------------------------------


def test_resource_service_helpers():
    all_sites = resource_service.list_reference_sites()
    assert len(all_sites) == 40
    bd_sites = resource_service.list_reference_sites(state="bd")
    assert len(bd_sites) == 10

    ref, dist = resource_service.find_nearest_reference(24.45, 89.72)
    assert ref.code == "sirajganj"
    assert dist == 0.0
