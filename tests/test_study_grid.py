"""The study-area search: grid data, rules that must never break, filters, wind lookup."""

import json
import uuid

import numpy as np
import pytest

from app.core.errors import FieldValidationError
from app.physics import aep
from app.schemas.site_design import SuggestIn
from app.services import (
    design_tools,
    resource_service,
    study_grid,
    turbine_service,
)
from app.services import site_design_service as design

BASE = "/api/v1/site-design"


def _message(exc) -> str:
    return exc.value.details["fields"][0]["message"]


def test_grid_is_complete_and_plausible():
    c = study_grid.load().cols
    assert len(study_grid.load()) == study_grid.load().meta["cells"]
    assert all(np.isfinite(v).all() for v in c.values())
    assert c["mean_ws_ms"].min() > 4 and c["mean_ws_ms"].max() < 8
    # nothing in Indian or Myanmar waters
    assert all(study_grid.in_bangladesh(a, b) for a, b in zip(c["lat"], c["lon"], strict=True))


@pytest.mark.parametrize("point", [(21.0, 88.9), (20.0, 92.6), (17.0, 91.5), (18.5, 92.5)])
def test_foreign_waters_have_no_cell_and_a_warning(point):
    assert study_grid.cell_at(*point) is None
    assert "outside Bangladesh" in study_grid.problems_at(*point)[0]


def test_fast_score_equals_the_yield_service(db):
    cls = turbine_service.get_class(db, "g62")
    fast = study_grid.capacity_factors(cls, 1.15)
    for i in (0, 1500, 3600):
        row = study_grid.load().row(i)
        slow = aep.compute_physics_yield(
            n_turbines=1,
            curve=cls,
            weibull_a=row["weibull_a"],
            weibull_k=row["weibull_k"],
            air_density=1.15,
        ).physics_cf
        assert fast[i] == pytest.approx(slow, rel=1e-6)


def test_wind_lookup_uses_the_cell_at_sea_and_the_reference_elsewhere():
    def code(lat, lon):
        out = resource_service.get_resource_for_coords(lat, lon, site_id=uuid.uuid4())
        return out.matched_reference.code

    assert code(21.775, 91.575).startswith("grid_")
    assert code(21.45, 91.98) == "cox_bazar"
    assert code(24.45, 89.7) == "sirajganj"


@pytest.mark.parametrize("priority", list(study_grid.TOLERANCE))
def test_every_result_keeps_the_limits(db, admin_user, priority):
    out = design.suggest_locations(db, admin_user, SuggestIn(priority=priority, limit=10))
    for c in out.candidates:
        cell = study_grid.cell_at(c.lat, c.lon)
        assert cell["depth_min_m"] >= 5 and cell["depth_max_m"] <= 50
        assert cell["border_km"] >= 10 and cell["coast_km"] >= 5
        # permission needed there, but not ruled out
        assert set(c.notes) <= {study_grid.NIJHUM_DWIP_WARNING}
    best = max(c.metrics.physics_cf for c in out.candidates)
    allowed = 1 - study_grid.TOLERANCE[priority] - 0.01
    assert out.candidates[0].metrics.physics_cf >= best * allowed


def test_near_a_place_stays_near_it(db, admin_user):
    out = design.suggest_locations(
        db, admin_user, SuggestIn(near="kutubdia island", within_km=40, target_mw=60)
    )
    _, lat, lon = study_grid.find_place("Kutubdia")
    from app.physics.geo import distance_m

    assert all(distance_m(lat, lon, c.lat, c.lon) <= 40_000 for c in out.candidates)
    assert all(c.metrics.installed_capacity_mw >= 60 for c in out.candidates)


def test_inland_place_widens_to_the_closest_sea_and_says_so(db, admin_user):
    out = design.suggest_locations(db, admin_user, SuggestIn(near="Dhaka"))
    assert out.candidates and "widened" in out.search.widened


def test_the_place_the_user_named_is_put_back():
    def near(question, args="{}", tool="create_best_site"):
        return json.loads(design_tools.keep_place(tool, args, question)).get("near")

    assert near("best 100 MW farm near kutubdia, max 25 km from shore") == "Kutubdia"
    assert near("a site near Chittagong?") == "Chattogram"
    assert near("Kutubdia or Teknaf?") is None  # two places: the model decides
    assert near("anywhere except Teknaf") is None
    assert near("near Teknaf", '{"near": "Hatiya"}') == "Hatiya"
    assert near("near Teknaf", tool="list_sites") is None


def test_sundarbans_is_a_clear_no(db, admin_user):
    out = design.check_location(db, admin_user, near="Sundarbans", lat=None, lon=None)
    assert "do not build" in out.problems[0]


def test_deep_water_only_when_allowed_and_then_flagged(db, admin_user):
    q = SuggestIn(max_depth_m=1000, priority="energy")
    top = design.suggest_locations(db, admin_user, q).candidates[0]
    assert top.depth_m > 50 and "floating" in top.notes[0]


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ({"near": "Atlantis"}, "Unknown place"),
        ({"lat": 40.7, "lon": -74.0}, "sea sites only"),
        ({"near": "Dhaka", "within_km": 50}, "sea sites only"),
        ({"lat": 21.5}, "both lat and lon"),
        ({"near": "Teknaf", "within_km": 25, "min_coast_km": 200}, "closer than 200 km"),
        ({"max_coast_km": 5, "min_coast_km": 20}, "must exceed"),
    ],
)
def test_impossible_searches_say_what_to_change(db, admin_user, query, expected):
    with pytest.raises(FieldValidationError) as exc:
        design.suggest_locations(db, admin_user, SuggestIn(**query))
    assert expected in _message(exc)


def test_check_location(client, auth_headers):
    def check(**params):
        r = client.get(f"{BASE}/check", params=params, headers=auth_headers)
        assert r.status_code == 200, r.text
        return r.json()

    good = check(lat=21.775, lon=91.575)
    assert good["atSea"] and not good["problems"] and good["betterThanPctOfSuitableCells"] > 50
    deep = check(lat=19, lon=90.5)
    assert "too deep" in deep["problems"][0]
    assert check(lat=20.0, lon=92.6)["metrics"] is None
    land = check(near="Chittagong")
    assert land["atSea"] is False and "On land" in land["problems"][-1]
    assert client.get(f"{BASE}/check", headers=auth_headers).status_code == 422


def test_chat_tool_sends_the_places_to_the_map(db, admin_user):
    out = design_tools.execute(
        db, admin_user, "suggest_site_locations", {"near": "Kutubdia", "priority": "near_shore"}
    )
    view, action = design_tools.split_action(out)
    assert action["type"] == "candidates"
    assert [c["lat"] for c in action["candidates"]] == [c["lat"] for c in view["candidates"]]
    bad = design_tools.execute(db, admin_user, "suggest_site_locations", {"near": "Atlantis"})
    assert "Kutubdia" in str(bad)  # the model sees which places it can use


def test_floating_only_search_returns_deep_water(db, admin_user):
    q = SuggestIn(near="Cox's Bazar", within_km=150, min_depth_m=50, max_depth_m=1000)
    assert all(c.depth_m >= 50 for c in design.suggest_locations(db, admin_user, q).candidates)


def test_a_place_with_its_coordinates_is_not_a_conflict(db, admin_user):
    args = {"near": "Kutubdia", "lat": 21.83, "lon": 91.85}
    out = design_tools.execute(db, admin_user, "suggest_site_locations", args)
    assert out["candidates"] and out["search"]["strongest_wind_ms"] >= 5.7


def test_warns_about_the_nijhum_dwip_protected_area():
    warning = study_grid.NIJHUM_DWIP_WARNING
    assert warning in study_grid.problems_at(21.875, 91.125)  # well inside
    assert warning in study_grid.problems_at(22.075, 91.225)  # the square crosses the edge
    assert warning not in study_grid.problems_at(21.475, 91.725)  # near Cox's Bazar
