"""GET /sites/{id}/financials: same numbers as the advisor's financial node, no LLM."""

import pytest

from app.services import site_service


@pytest.fixture
def cox(db, admin_user):
    return str({s.name: s.id for s, _ in site_service.seed_bd_sites(db, admin_user)}["Cox's Bazar"])


def test_financials_match_yield_and_have_irr_fields(client, auth_headers, cox):
    r = client.get(f"/api/v1/sites/{cox}/financials", headers=auth_headers)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["currency"] == "BDT" and "illustrative" in body["assumption_label"].lower()
    for key in ("physics", "ml"):
        assert {"lcoe_bdt_per_mwh", "npv_bdt", "irr", "irr_note"} <= set(body[key])
    y = client.get(f"/api/v1/sites/{cox}/yield", headers=auth_headers).json()
    assert body["capacity_mw"] == pytest.approx(y["n_turbines"] * y["rated_power_kw"] / 1000)


def test_higher_capex_raises_lcoe(client, auth_headers, cox):
    base = client.get(f"/api/v1/sites/{cox}/financials", headers=auth_headers).json()
    high = client.get(
        f"/api/v1/sites/{cox}/financials?capex_bdt_per_mw=900000000", headers=auth_headers
    ).json()
    assert high["physics"]["lcoe_bdt_per_mwh"] > base["physics"]["lcoe_bdt_per_mwh"]


def test_financials_auth_and_validation(client, auth_headers, cox):
    assert client.get(f"/api/v1/sites/{cox}/financials").status_code == 401
    r = client.get(f"/api/v1/sites/{cox}/financials?discount_rate=3", headers=auth_headers)
    assert r.status_code == 422
    missing = client.get(
        "/api/v1/sites/00000000-0000-0000-0000-000000000000/financials", headers=auth_headers
    )
    assert missing.status_code == 404
