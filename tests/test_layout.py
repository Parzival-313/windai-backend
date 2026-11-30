"""Unit tests for app/physics/geo.py and app/physics/layout.py (no database).

Parity: for every case in tests/fixtures/layout_js.json (produced by Node from the
frontend's own `Geo` + `generateLayout`), the Python port must give the same labels, order,
manual/outside flags and layoutInfo, and the same positions (to 1e-9°, about 0.1 mm).
"""

import hashlib
import json
import math
from pathlib import Path

import pytest

from app.physics.geo import DEG, EARTH_RADIUS_M, distance_m, frame
from app.physics.js_trig import SIN_COS_BY_DEGREE
from app.physics.layout import (
    SPACING_FACTORS,
    LayoutTurbine,
    generate_layout,
    js_hypot,
    js_sin_cos_deg,
    label_sort_key,
)

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = json.loads((ROOT / "tests/fixtures/layout_js.json").read_text("utf-8"))
CASES = FIXTURE["cases"]
POS_TOL = 1e-9  # degrees


def _run(inp: dict):
    existing = [
        LayoutTurbine(label=t["id"], lat=t["lat"], lon=t["lon"], manual=t["manual"])
        for t in inp["turbines"]
    ]
    return generate_layout(
        lat=inp["lat"],
        lon=inp["lon"],
        radius_m=inp["radius"],
        count=inp["count"],
        rotor_d_m=inp["D"],
        layout_dir_deg=inp["layoutDir"],
        existing=existing,
        keep_manual=inp["keepManual"],
    )


def _cut(html: str, start: str, end: str) -> str:
    i = html.index(start)
    return html[i : html.index(end, i)]


def test_fixture_matches_current_frontend_code():
    """Fails if Geo/generateLayout in the frontend changed after the fixture was made."""
    html = (ROOT / FIXTURE["source"]).read_text("utf-8").replace("\r\n", "\n")
    source = _cut(html, "const Geo = {", "const Merc = {") + _cut(
        html, "function generateLayout(", "function layoutStats("
    )
    assert hashlib.sha256(source.encode("utf-8")).hexdigest() == FIXTURE["sourceSha256"], (
        "frontend layout code changed: run `node tests/fixtures/make_layout_fixture.mjs`"
    )


@pytest.mark.parametrize("case", CASES, ids=[c["name"] for c in CASES])
def test_layout_matches_frontend_js(case):
    layout = _run(case["input"])
    expected = case["output"]

    got = [(t.label, t.manual, t.outside) for t in layout.turbines]
    want = [(t["id"], t["manual"], t["outside"]) for t in expected["turbines"]]
    assert got == want

    for t, e in zip(layout.turbines, expected["turbines"], strict=True):
        assert abs(t.lat - e["lat"]) <= POS_TOL and abs(t.lon - e["lon"]) <= POS_TOL, t.label

    info = expected["layoutInfo"]
    assert list(layout.info.spacing) == info["spacing"]
    assert layout.info.placed == info["placed"]
    assert layout.info.requested == info["requested"]
    # Deliberate fix: the frontend's `relaxed` is always true (it compares a freshly built
    # array by reference). The backend reports the intended meaning.
    assert layout.info.relaxed == (info["spacing"] != list(SPACING_FACTORS[0]))


def test_fixture_covers_the_interesting_cases():
    names = {c["name"] for c in CASES}
    assert {"coxs-bazar-seed", "too-small-relaxed", "keep-manual-count-below-manual"} <= names
    small = next(c for c in CASES if c["name"] == "too-small-relaxed")["output"]["layoutInfo"]
    assert small["placed"] < small["requested"]
    assert any(t["outside"] for c in CASES for t in c["output"]["turbines"])


# --- behaviour (hand-checked, independent of the fixture) ---------------------------


def _cox(**kw):
    args = dict(
        lat=21.4347, lon=92.0053, radius_m=3000, count=16, rotor_d_m=170, layout_dir_deg=200
    )
    args.update(kw)
    return generate_layout(**args)


def test_fresh_layout_labels_and_info():
    layout = _cox()
    assert [t.label for t in layout.turbines] == [f"T{k:02d}" for k in range(1, 17)]
    assert not any(t.manual or t.outside for t in layout.turbines)
    assert layout.info.as_dict() == {
        "spacing": [4, 7],
        "placed": 16,
        "requested": 16,
        "relaxed": False,
    }


def test_generated_turbines_stay_inside_keep_out_circle():
    layout = _cox()
    r_in = 3000 - 0.6 * 170
    for t in layout.turbines:
        assert distance_m(21.4347, 92.0053, t.lat, t.lon) <= r_in + 1.0  # 1 m: flat-frame error


def test_too_small_site_places_fewer_and_relaxes():
    layout = generate_layout(
        lat=21, lon=91, radius_m=500, count=80, rotor_d_m=170, layout_dir_deg=90
    )
    assert layout.info.placed < 80
    assert layout.info.relaxed is True
    assert list(layout.info.spacing) == [1.6, 2.2]


def test_keep_manual_keeps_label_and_position():
    base = _cox().turbines
    moved = [
        LayoutTurbine(label=t.label, lat=t.lat + 0.001, lon=t.lon, manual=True)
        if t.label == "T05"
        else t
        for t in base
    ]
    layout = _cox(existing=moved, keep_manual=True, radius_m=2600)
    t05 = next(t for t in layout.turbines if t.label == "T05")
    assert t05.manual and t05.lat == base[4].lat + 0.001
    assert sum(t.manual for t in layout.turbines) == 1
    assert len({t.label for t in layout.turbines}) == 16


def test_without_keep_manual_dragged_turbines_are_dropped():
    base = _cox().turbines
    moved = [LayoutTurbine(label=t.label, lat=t.lat, lon=t.lon, manual=True) for t in base]
    assert not any(t.manual for t in _cox(existing=moved, keep_manual=False).turbines)


def test_manual_turbines_are_cut_to_count():
    base = _cox().turbines
    moved = [LayoutTurbine(label=t.label, lat=t.lat, lon=t.lon, manual=True) for t in base[:5]]
    layout = _cox(existing=moved, keep_manual=True, count=3)
    assert [t.label for t in layout.turbines] == ["T01", "T02", "T03"]
    assert layout.info.placed == 3


def test_label_sort_is_numeric():
    assert sorted(["T10", "T02", "T01"], key=label_sort_key) == ["T01", "T02", "T10"]


# --- geo + JS number helpers -------------------------------------------------------


def test_distance_one_degree_of_latitude():
    assert distance_m(0, 0, 1, 0) == pytest.approx(EARTH_RADIUS_M * DEG, rel=1e-12)


def test_frame_round_trip_and_scale():
    f = frame(0, 0)
    assert f.m_lat == pytest.approx(111132.92 - 559.82 + 1.175)
    assert f.m_lon == pytest.approx(111412.84 - 93.5)
    g = frame(21.4347, 92.0053)
    x, z = g.to_local(21.44, 92.01)
    lat, lon = g.to_geo(x, z)
    assert lat == pytest.approx(21.44, abs=1e-12) and lon == pytest.approx(92.01, abs=1e-12)
    assert z < 0  # north of the centre is negative z (Three.js convention)


@pytest.mark.parametrize(("x", "y", "expected"), [(3, 4, 5), (0, 0, 0), (-3, 4, 5), (0, 2.5, 2.5)])
def test_js_hypot_simple_values(x, y, expected):
    assert js_hypot(x, y) == expected


def test_js_hypot_special_values():
    assert js_hypot(math.inf, math.nan) == math.inf
    assert math.isnan(js_hypot(1, math.nan))


def test_js_trig_table_is_close_to_python():
    assert len(SIN_COS_BY_DEGREE) == 360
    for d, (s, c) in enumerate(SIN_COS_BY_DEGREE):
        assert s == pytest.approx(math.sin(d * DEG), abs=1e-15)
        assert c == pytest.approx(math.cos(d * DEG), abs=1e-15)
    assert js_sin_cos_deg(90) == SIN_COS_BY_DEGREE[90]
    assert js_sin_cos_deg(12.5) == (math.sin(12.5 * DEG), math.cos(12.5 * DEG))
