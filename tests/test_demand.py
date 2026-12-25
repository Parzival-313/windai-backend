"""Demand response: forecast, planning, safety checks, scoring, live log and routes."""

import json
from datetime import UTC, date, datetime

import numpy as np
import pytest

from app.physics import flex
from app.services import demand_service as d

DAY = date(2026, 8, 30)
FUEL = flex.Fuel(18, 7, 3, 0.65, 0.96, 0.47)


def _load(usual, allowed, limit, key="x"):
    ok = np.zeros(24, bool)
    ok[allowed] = True
    return flex.FlexLoad(key, np.array(usual, float), ok, limit)


def _curve():
    h = np.arange(24)
    return 12000 + 2000 * np.exp(-((h - 20) ** 2) / 8) - 800 * np.exp(-((h - 6) ** 2) / 10)


def test_published_forecast_error_is_what_the_shipped_model_really_does():
    proof = d.default_backtest()
    assert proof["days"] == 340
    assert proof["forecastMapePct"] == pytest.approx(d.model()["test"]["mapePct"], abs=0.02)
    assert proof["forecastMapePct"] < 0.7 * proof["yesterdayMapePct"]


def test_the_saved_yearly_test_can_be_repeated_exactly():
    assert json.loads(json.dumps(d.backtest())) == d.default_backtest()


def test_the_model_never_trained_on_the_test_year():
    assert d.model()["trainedOn"]["to"] < "2026-01-01" <= d.model()["test"]["from"]


def test_forecast_uses_nothing_from_the_day_itself():
    x = d.saved_day(DAY)
    blind = d.DayInput(x.day, x.lags, x.before, x.temp_before, x.temp, None)
    np.testing.assert_array_equal(d.forecast(x), d.forecast(blind))
    sizes, change = {}, []
    for y in (x, blind):
        change.append(d.build_plan(y, sizes, 0)["change"])
    assert change[0] == change[1]


def test_every_plan_of_the_year_passes_the_independent_checks():
    for name in d.days()["days"]:
        x = d.saved_day(date.fromisoformat(name))
        plan = d._plan(x, d.forecast(x), {}, 0)
        assert plan.problems == [], name


def test_plan_keeps_the_energy_and_lowers_the_peak():
    net = _curve()
    load = _load([200] * 24, list(range(24)), 400)
    plan = flex.optimise(net, [load], max_added_mw=900)
    assert plan.problems == []
    assert plan.loads["x"].sum() == pytest.approx(4800, abs=1)
    assert (net + plan.change).max() == pytest.approx(net.max() - 200, abs=1)


def test_plan_is_the_best_one_not_only_a_good_one():
    """No small move between two hours of any load makes the day more even."""
    net = _curve()
    loads = [
        _load([150] * 24, [23, *range(0, 17)], 260, "a"),
        _load([100] * 24, list(range(0, 24)), 130, "b"),
    ]
    plan = flex.optimise(net, loads, max_added_mw=5000)
    assert plan.share_used == 1.0
    after = net + plan.change
    for x in loads:
        use = plan.loads[x.key]
        down = [h for h in range(24) if use[h] > 0.5]
        up = [h for h in range(24) if x.allowed[h] and use[h] < x.limit_mw - 0.5]
        assert max(after[down]) <= min(after[up]) + 1


def test_a_grid_limit_makes_the_plan_smaller_instead_of_breaking_it():
    load = _load([600] * 24, list(range(24)), 2400)
    free = flex.optimise(_curve(), [load], max_added_mw=5000)
    held = flex.optimise(_curve(), [load], max_added_mw=100)
    assert held.share_used < free.share_used
    assert held.change.max() <= 100.5 and held.problems == []


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        ({3: 50}, "full energy"),
        ({20: 100, 3: -100}, "higher peak"),
        ({3: 100, 5: -100}, "outside its allowed"),
        ({6: 250, 20: -100, 19: -100, 18: -50}, "power limit"),
        ({6: 90, 7: 90, 20: -100, 21: -80}, "too much load"),
    ],
)
def test_the_checker_catches_each_kind_of_bad_plan(change, problem):
    load = _load([100] * 24, [h for h in range(24) if h != 3], 250)
    use = load.usual.copy()
    for h, mw in change.items():
        use[h] += mw
    found = flex.check(_curve(), [load], {"x": use}, max_added_mw=80)
    assert any(problem in f for f in found), found


def test_the_checker_catches_a_steeper_change():
    flat = np.linspace(10000, 10230, 24)
    load = _load([100] * 24, list(range(24)), 200)
    use = load.usual.copy()
    use[5], use[6] = 160, 40
    found = flex.check(flat, [load], {"x": use}, max_added_mw=900)
    assert any("steeper" in f for f in found)


def _score(change, oil, coal, gas, shed):
    full = [
        np.full(24, float(v)) if np.isscalar(v) else np.array(v, float)
        for v in (oil, coal, gas, shed)
    ]
    return flex.score(change, oil=full[0], coal=full[1], gas=full[2], shed=full[3], fuel=FUEL)


def test_scoring_by_hand():
    change = np.zeros(24)
    change[20], change[5] = -100, 100
    oil = np.full(24, 50.0)
    oil[20] = 500
    coal = np.full(24, 4000.0)
    coal[5] = 3940  # only 60 MW of coal to spare at 5 am
    gas = np.full(24, 5000.0)
    gas[5] = 4980  # and 20 MW of gas; the last 20 MW must be oil
    s = _score(change, oil, coal, gas, 0)
    assert s["oilAvoidedMwh"] == 80
    assert s["fuelSavedBdt"] == pytest.approx(1000 * (80 * 18 - 60 * 7 - 20 * 3))
    assert s["co2AvoidedT"] == pytest.approx(80 * 0.65 - 60 * 0.96 - 20 * 0.47)


def test_scoring_ends_power_cuts_first_and_never_invents_cheap_power_in_a_short_hour():
    change = np.zeros(24)
    change[20], change[5] = -100, 100
    oil = np.full(24, 300.0)
    oil[20] = 500
    shed = np.zeros(24)
    shed[20], shed[5] = 70, 10
    coal = np.full(24, 4000.0)
    coal[5] = 3000  # looks spare, but people are cut off at 5 am, so it is not counted
    s = _score(change, oil, coal, 5000, shed)
    assert s["outageAvoidedMwh"] == 70
    assert s["coalAddedMwh"] == 0
    assert s["oilAvoidedMwh"] == 30 - 100


def test_no_change_scores_zero():
    s = _score(np.zeros(24), 500, 4000, 5000, 100)
    assert all(v == 0 for v in s.values())


def test_plan_beats_the_fixed_rule_on_the_same_days():
    m = d.default_backtest()["methods"]
    assert m["plan"]["peakCutMw"] > 3 * m["rule"]["peakCutMw"]
    assert m["plan"]["outageAvoidedGwh"] > m["rule"]["outageAvoidedGwh"]
    assert m["plan"]["worsePeakDays"] < m["rule"]["worsePeakDays"]


def test_the_gain_of_the_ai_forecast_is_stated_against_plain_forecasts():
    b = d.default_backtest()
    m = b["methods"]
    assert m["plan"]["peakCutMw"] >= m["week"]["peakCutMw"] > m["yesterday"]["peakCutMw"]
    assert m["plan"]["worsePeakDays"] < m["yesterday"]["worsePeakDays"]
    # a timetable made in advance is weaker than the best one chosen afterwards
    assert m["rule"]["peakCutMw"] < m["timetable"]["peakCutMw"] < m["bestTimetable"]["peakCutMw"]
    g, by_month = b["otherGroups"], b["months"]
    assert g["half"]["peakCutMw"] < m["plan"]["peakCutMw"] < g["double"]["peakCutMw"]
    assert [x["canMoveMw"] for x in by_month] == [900] * 3 + [1050] * 2 + [550] * 5 + [400] * 2
    assert 300 < b["betterThanRuleDays"] <= b["days"] and 2 < b["peakCutPct"] < 5


def test_payback_arithmetic():
    e = d.default_backtest()["economics"]
    assert e["enabledMw"] == 1050
    left = e["valueBdtPerYear"] - e["runBdtPerYear"]
    assert e["paybackYears"] == pytest.approx(e["setupBdt"] / left, abs=0.06)
    assert e["paybackLowYears"] < e["paybackYears"] < e["paybackHighYears"]


def test_every_assumption_names_its_basis():
    a = d.assumptions()
    for load in a["loads"]:
        assert load["basis"] and load["url"].startswith("https://")
        assert 0 < load["mw"] <= load["max"] and len(load["usualShape"]) == 24
    assert all(v["source"] and v["url"] for v in a["fuel"].values())
    for item in a["suggestedDays"]:
        d.saved_day(date.fromisoformat(item["day"]))


# --- live log ------------------------------------------------------------------------

ROW = """<tr><td class="x">{date}</td><td>{hour:02d}:00:00</td><td>{total}</td>
<!--td></td--> <!--<td>-9.00</td><td>{shed}</td>-->
<td>4000</td><td>1,500</td><td>4000</td><td>50</td><td>0</td><td>10</td><td></td>
<td>900</td><td>90</td><td>700</td><td>0</td><td>note</td></tr>"""


def test_reads_the_operator_page_with_its_hidden_column():
    html = "<table><tbody>" + ROW.format(date="24-12-2026", hour=21, total=11250, shed=130)
    rows = d.parse_page(html + "</tbody></table>")
    values = rows[datetime(2026, 12, 24, 21)]
    assert values == [4000, 1500, 4000, 50, 0, 10, 0, 1690, 130]


def test_a_row_that_does_not_add_up_is_dropped():
    assert d.parse_page(ROW.format(date="24-12-2026", hour=21, total=15000, shed=0)) == {}
    assert d.parse_page("<tr><td>rubbish</td></tr>") == {}


def _fake_live(monkeypatch, missing=(), open_from=24):
    now = datetime.now(d.DHAKA).date()
    log = d.saved_log()
    from datetime import timedelta

    days = {
        (now - timedelta(days=b)).isoformat(): log.hours[-b - 1].tolist()
        for b in range(1, 8)
        if b not in missing
    }
    last = (now - timedelta(days=1)).isoformat()
    if last in days:
        days[last] = days[last][:open_from] + [None] * (24 - open_from)
    temps = {(now - timedelta(days=b)).isoformat(): [22.0] * 24 for b in range(3)}
    live = {"readAt": datetime.now(UTC).isoformat(), "days": days, "temperature": temps}
    monkeypatch.setattr(d, "_live", lambda: live)


def test_plans_today_from_live_data(client, monkeypatch):
    _fake_live(monkeypatch)
    r = client.post("/api/v1/demand/plan", json={})
    assert r.status_code == 200, r.text
    assert r.json()["isReplay"] is False and r.json()["usage"] is None


def test_just_after_midnight_the_ai_fills_in_the_hours_not_published_yet(client, monkeypatch):
    _fake_live(monkeypatch, open_from=20)
    monkeypatch.setattr(d, "measured_day", _measured_or_saved)
    r = client.post("/api/v1/demand/plan", json={})
    assert r.status_code == 200, r.text
    assert r.json()["openHours"] == 4
    _fake_live(monkeypatch, open_from=9)  # too little is known: no plan
    assert client.post("/api/v1/demand/plan", json={}).status_code == 503


def _measured_or_saved(day, live):
    """Eight days are needed, the fake page has seven: the oldest one is an average day."""
    rows = live["days"].get(day.isoformat())
    return d.whole_day(rows) if rows else d.saved_log().hours[-9]


def test_without_live_data_it_says_so(client, monkeypatch):
    monkeypatch.setattr(d, "_live", lambda: None)
    r = client.post("/api/v1/demand/plan", json={})
    assert (r.status_code, r.json()["error"]["code"]) == (503, "LIVE_LOG_UNAVAILABLE")


def test_a_second_visitor_waits_for_the_first_reading(monkeypatch):
    class Store:
        asked = 0

        def get(self, key):
            self.asked += 1
            return b'{"readAt": "x"}' if self.asked > 3 else None

        def set(self, *args, **kwargs):
            return None  # somebody else is reading right now

    monkeypatch.setattr(d.redis.Redis, "from_url", lambda *a, **k: Store())
    monkeypatch.setattr(d.time, "sleep", lambda s: None)
    assert d._live() == {"readAt": "x"}
    monkeypatch.setattr(Store, "get", lambda self, key: None)
    assert d._live() is None  # it does not wait for ever


# --- routes --------------------------------------------------------------------------


def test_replay_route_is_public_and_repeatable(client):
    body = {"day": DAY.isoformat(), "windMw": 200, "rickshaws": 400}
    first, second = (client.post("/api/v1/demand/plan", json=body).json() for _ in range(2))
    assert first == second and len(first["planId"]) == 16
    assert first["savings"]["wind"]["energyMwh"] > 0
    assert len(first["checks"]) == 6  # five for the grid, one for the wind


@pytest.mark.parametrize(
    ("body", "status"),
    [
        ({"day": "2020-01-01"}, 404),
        ({"day": "2026-13-01"}, 422),
        ({"day": "2026-08-30", "irrigation": -1}, 422),
        ({"day": "2026-08-30", "windMw": 99999}, 422),
    ],
)
def test_bad_input(client, body, status):
    assert client.post("/api/v1/demand/plan", json=body).status_code == status


def test_all_loads_off_changes_nothing(client):
    body = {"day": "2026-08-30", "irrigation": 0, "rickshaws": 0, "cooling": 0, "industry": 0}
    out = client.post("/api/v1/demand/plan", json=body).json()
    assert set(out["change"]) == {0} and out["savings"]["fuelSavedBdt"] == 0


def test_a_plan_that_was_made_smaller_never_adds_use_outside_a_groups_hours():
    """6 March 2026: the plan is cut to a small part, and the pumps keep their usual hours."""
    for day in (date(2026, 3, 6), date(2026, 8, 30)):
        x = d.saved_day(day)
        plan = d._plan(x, d.forecast(x), {}, 0.0)
        for group in d.flex_loads(day, {}):
            extra = plan.loads[group.key] - group.usual
            assert (extra[~group.allowed] <= flex.TOLERANCE_MW).all()
    assert plan.share_used == 1


def test_the_rule_for_a_groups_hours_is_checked_in_every_plan():
    x = d.saved_day(date(2026, 8, 30))
    loads = d.flex_loads(x.day, {})
    use = {g.key: g.usual.copy() for g in loads}
    closed = int(np.flatnonzero(~loads[0].allowed)[0])
    use[loads[0].key][closed] += 50
    net = d.forecast(x)
    found = flex.check(net, loads, use, max_added_mw=900, load_limits=False)
    assert any("outside its hours" in f for f in found)


def test_what_held_on_the_forecast_is_also_counted_on_the_real_day():
    b = d.default_backtest()
    assert b["realDay"]["higherPeak"] == b["methods"]["plan"]["worsePeakDays"]
    assert 0 < b["realDay"]["steeper"] < 40


def test_a_signature_that_is_not_text_is_refused_not_an_error():
    assert d.is_genuine({"signature": "\ud800"}) is False


def test_without_spare_oil_moved_use_is_cut_off_in_its_new_hour():
    """The savings depend on this assumption, so both answers are published."""
    change, shed = np.zeros(24), np.zeros(24)
    change[19], change[3] = -100, 100
    shed[[19, 3]] = 200
    oil = np.full(24, 500.0)
    oil[12] = 900
    day = dict(oil=oil, coal=np.full(24, 900.0), gas=np.full(24, 900.0), shed=shed, fuel=d.fuel())
    assert flex.score(change, **day)["outageAvoidedMwh"] == 100
    assert flex.score(change, **day, spare_oil=False)["outageAvoidedMwh"] == 0
