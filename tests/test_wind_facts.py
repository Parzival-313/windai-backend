"""The wind facts and the open site search on /docs."""

import pytest

from app.models.site import Site
from app.services import study_grid, wind_facts

TRY = "/api/v1/site-design/try"


def test_real_plant_output_comes_from_the_grid_log():
    m = wind_facts.measured()
    assert m["days"] > 300 and 5 < m["meanMw"] < 20
    assert m["gwhPerYear"] == pytest.approx(m["meanMw"] * 8.76, abs=0.1)
    assert len(m["monthMw"]) == 12 and all(v is not None for v in m["monthMw"])


def test_plant_check_supports_what_the_page_says(db):
    """The pitch says our range holds the real value, and that the owner's figure is further off."""
    c = wind_facts.plant_check(db)
    assert c["inside"] is True
    ours, owner = c["ours"]["aiPct"] - c["realPct"], c["expectedPct"] - c["realPct"]
    assert 0 < ours < owner
    assert c["ours"]["physicsPct"] < c["realPct"]


def test_study_area_adds_up():
    a = wind_facts.study_area()
    assert sum(a["counts"].values()) == a["cells"] == len(study_grid.load())
    assert [p["gw"] for p in a["plan"]] == [0.1, 1, 2, 5, 10]
    gwh = [p["gwh"] for p in a["plan"]]
    assert gwh == sorted(gwh)


def test_worked_example_has_nine_cases_and_the_right_direction(db):
    cases = {c["name"]: c for c in wind_facts.worked_example(db)["cases"]}
    assert len(cases) == 9
    base = cases["base"]["aiLcoe"]
    assert cases["capex -20%"]["aiLcoe"] < base < cases["capex +20%"]["aiLcoe"]
    assert all(c["aiLcoe"] < c["physicsLcoe"] for c in cases.values())


def test_reference_places(db):
    refs = wind_facts.references()
    home = [r for r in refs if r["state"] == "BD"]
    assert (len(home), len(refs)) == (10, 40)
    assert all(r["measuredPct"] is None for r in home)


def test_open_search_needs_no_account_and_saves_nothing(client, db):
    before = db.query(Site).count()
    r = client.post(TRY, json={"targetMw": 60, "priority": "near_shore"})
    assert r.status_code == 200, r.text
    b = r.json()
    assert (b["searched"], len(b["places"])) == (3615, 3)
    assert b["disclaimer"]
    for p in b["places"]:
        y = p["yield"]
        assert y["capacityMw"] >= 60 and 5 <= p["depthM"] <= 50 and p["coastKm"] >= 5
        assert y["physicsMwh"] < y["aiMwh"] and y["lowPct"] < y["aiPct"] < y["highPct"]
        assert len(p["monthMs"]) == 12
        assert p["money"]["ai"]["bdtPerKwh"] < p["money"]["physics"]["bdtPerKwh"]
    assert db.query(Site).count() == before


def test_open_search_never_shows_saved_sites(client, auth_headers):
    first = client.post(TRY, json={}).json()["places"][0]
    site = {"name": "Secret plan", "lat": first["lat"], "lon": first["lon"]}
    assert client.post("/api/v1/sites", json=site, headers=auth_headers).status_code == 201
    r = client.post(TRY, json={})
    assert "Secret plan" not in r.text
    assert r.json()["places"][0]["name"] == first["name"]


def test_price_changes_the_money_but_not_the_place(client):
    low = client.post(TRY, json={"capexBdtPerMw": 150_000_000}).json()["places"][0]
    high = client.post(TRY, json={"capexBdtPerMw": 500_000_000}).json()["places"][0]
    assert low["name"] == high["name"] and low["yield"] == high["yield"]
    assert low["money"]["physics"]["bdtPerKwh"] < high["money"]["physics"]["bdtPerKwh"]


@pytest.mark.parametrize(
    "body", [{"targetMw": 5}, {"targetMw": 9000}, {"priority": "cheap"}, {"capexBdtPerMw": 0}]
)
def test_open_search_refuses_bad_input(client, body):
    assert client.post(TRY, json=body).status_code == 422


PLANT = "/api/v1/site-design/plant"


def test_virtual_plant_answers_the_whole_question(client, db):
    before = db.query(Site).count()
    at = client.post(TRY, json={}).json()["places"][0]
    ask = {"lat": at["lat"], "lon": at["lon"], "model": "g62", "count": 20}
    r = client.post(PLANT, json=ask)
    assert r.status_code == 200, r.text
    p = r.json()
    assert (
        p["disclaimer"]
        and p["warnings"] == [study_grid.NIJHUM_DWIP_WARNING]
        and p["name"] == at["name"]
    )
    assert p["turbines"] == len(p["layout"]["xy"]) == 20
    assert p["yield"]["capacityMw"] == pytest.approx(124)
    assert p["yield"]["physicsMwh"] < p["yield"]["aiMwh"]
    assert max(x * x + y * y for x, y in p["layout"]["xy"]) <= p["layout"]["radiusM"] ** 2
    assert len(p["cases"]) == 9 and len(p["monthMs"]) == 12
    assert p["money"]["ai"]["bdtPerKwh"] < p["money"]["physics"]["bdtPerKwh"]
    assert db.query(Site).count() == before


def test_virtual_plant_agrees_with_the_search(client):
    at = client.post(TRY, json={"targetMw": 108}).json()["places"][0]
    ask = {k: at[k] for k in ("lat", "lon")} | {"model": at["turbineId"], "count": at["turbines"]}
    p = client.post(PLANT, json=ask).json()
    assert p["yield"] == at["yield"] and p["costBdt"] == at["costBdt"]
    assert p["money"]["ai"]["bdtPerKwh"] == at["money"]["ai"]["bdtPerKwh"]


def test_more_turbines_make_more_energy_and_a_higher_price_pays(client):
    at = client.post(TRY, json={}).json()["places"][0]
    ask = {k: at[k] for k in ("lat", "lon")}
    small, big = (client.post(PLANT, json=ask | {"count": n}).json() for n in (10, 40))
    assert big["yield"]["physicsMwh"] == pytest.approx(4 * small["yield"]["physicsMwh"], rel=1e-3)
    rich = client.post(PLANT, json=ask | {"tariffBdtPerMwh": 60_000}).json()
    assert all(c["aiPays"] and c["physicsPays"] for c in rich["cases"])


@pytest.mark.parametrize(
    "body",
    [
        {"lat": 23.8, "lon": 90.4},  # Dhaka, on land
        {"lat": 21.9, "lon": 89.5},  # the Sundarbans
        {"lat": 21.0, "lon": 91.0, "count": 0},
        {"lat": 21.0, "lon": 91.0, "model": "x"},
        {"lat": 0, "lon": 0},
    ],
)
def test_virtual_plant_refuses_a_place_or_design_that_cannot_be(client, body):
    assert client.post(PLANT, json=body).status_code == 422
