"""The planner for one site: reading a file, no look into the future, safe plans, honest sums."""

from datetime import date, datetime, timedelta

import numpy as np
import pytest

from app.physics import meter as m
from app.services import meter_service as s

URL = "/api/v1/demand/meter"
RULES = m.Rules(0.3, s.DEAR, s.FULL)


def _file(days=60, step=60, sep=",", fmt="%Y-%m-%d %H:%M", head="time,kwh"):
    rows, t = [head] if head else [], datetime(2026, 9, 1)
    for i in range(days * 24 * 60 // step):
        at = t + timedelta(minutes=i * step)
        busy = 100.0 if 8 <= at.hour < 21 and at.weekday() != 4 else 20.0
        rows.append(f"{at.strftime(fmt)}{sep}{busy * step / 60}")
    return "\n".join(rows)


@pytest.mark.parametrize(
    "kind",
    [
        {}, {"step": 15}, {"step": 30, "sep": ";"}, {"fmt": "%d/%m/%Y %H:%M", "head": None},
        {"sep": "\t", "fmt": "%Y-%m-%d %H:%M:%S"},
    ],
)  # fmt: skip
def test_the_same_site_is_read_from_every_kind_of_file(kind):
    start, use, _ = s.read(_file(**kind), "kwh")
    assert start == date(2026, 9, 1) and use.shape == (60, 24)
    assert use[0, 12] == pytest.approx(100) and use[0, 2] == pytest.approx(20)


def test_average_power_gives_the_same_energy():
    _, use, _ = s.read(_file(step=15).replace("25.0", "100.0").replace("5.0", "20.0"), "kw")
    assert use[0, 12] == pytest.approx(100)


@pytest.mark.parametrize(
    ("text", "says"),
    [
        ("hello", "too few rows"),
        ("\n".join(["a,b"] * 50), "cannot read the times"),
        (_file(days=20), "at least 35 days"),
        (_file().replace("100.0", "-5", 1), "below zero"),
        (_file(days=40).replace("100.0", "0").replace("20.0", "0"), "one site"),
        (_file().replace("100.0", "100,5"), "only two columns"),
        (
            "\n".join(f"{r.split(',')[0]},{i}" for i, r in enumerate(_file(head=None).split("\n"))),
            "go up",
        ),
        (_file().replace("2026-", "9998-"), "years"),
        ("\n".join(r for i, r in enumerate(_file().split("\n")) if i % 3), "missing"),
        (_file(step=60).replace("2026-", "2026-", 1) + "\n" * 3 + "x", "time and a value"),
    ],
)
def test_a_bad_file_gets_a_clear_answer(client, text, says):
    r = client.post(URL, json={"text": text})
    assert r.status_code == 422 and r.json()["error"]["code"] == "METER_FILE"
    assert says in r.json()["error"]["message"]


def test_a_short_gap_is_filled_and_a_long_one_starts_again():
    lines = _file(days=100).split("\n")
    _, use, filled = s.read("\n".join(lines[:500] + lines[502:]), "kwh")
    assert len(use) == 100 and filled == 2
    start, use, _ = s.read("\n".join(lines[:500] + lines[560:]), "kwh")
    assert len(use) < 80 and start > date(2026, 9, 20)
    start, use, _ = s.read("\n".join(lines[:2000] + lines[2010:]), "kwh")  # the end is too short
    assert start == date(2026, 9, 1) and len(use) == 83


def test_times_that_mark_the_end_of_a_row_are_moved_back():
    for step in (15, 60):
        rows = _file(step=step, head=None).split("\n")
        late = datetime(2026, 9, 1)
        text = "\n".join(
            f"{late + timedelta(minutes=(i + 1) * step)},{r.split(',')[1]}"
            for i, r in enumerate(rows)
        )
        start, use, _ = s.read(text, "kwh")
        assert start == date(2026, 9, 1) and np.array_equal(use, s.read(_file(step=step), "kwh")[1])


@pytest.mark.parametrize(
    ("cell", "value"), [("125,5", 125.5), ("1,234.50", 1234.5), ("1.234,50", 1234.5), ("x", None)]
)
def test_numbers_are_never_read_wrong_in_silence(cell, value):
    assert s._number(cell) == value
    with pytest.raises(s.MeterFileError):
        s._number("1,234")


def test_a_site_that_closed_gets_an_answer_not_a_crash(client):
    rows = _file(days=40).split("\n")
    closed = rows[: 28 * 24 + 1] + [f"{r.split(',')[0]},0" for r in rows[28 * 24 + 1 :]]
    r = client.post(URL, json={"text": "\n".join(closed)})
    assert r.status_code == 422 and "no use" in r.json()["error"]["message"]


def test_the_plan_adds_nothing_when_the_country_is_short_of_power(client):
    for body in ({}, {"anyHour": True, "sharePct": 50}, {"example": "steel", "anyHour": True}):
        r = client.post(URL, json=body).json()
        for change in (r["day"]["change"], r["next"]["change"]):
            assert max(change[h] for h in (23, 0, 1, 2)) <= 0 and max(change) > 0


def test_the_check_list_says_what_was_checked(client):
    usual, free = (client.post(URL, json={"anyHour": x}).json()["checks"] for x in (False, True))
    assert "usually quiet" in usual[1] and "quiet" not in free[1] and len(usual) == len(free) == 5


def test_the_forecast_never_sees_the_day_itself():
    start, use = s.example()
    before = m.forecasts(s.model(), use[:60], start)
    changed = use[:60].copy()
    changed[50:] *= 3
    after = m.forecasts(s.model(), changed, start)
    picks = [
        m.best_so_far(made, u[m.HISTORY :]) for made, u in ((before, use[:60]), (after, changed))
    ]
    until = 50 - m.HISTORY
    for way in m.WAYS:
        assert np.array_equal(before[way][: until + 1], after[way][: until + 1])
    assert picks[0][: until + 1] == picks[1][: until + 1]


@pytest.mark.parametrize("share", [0.05, 0.3, 1.0])
def test_every_plan_of_the_factory_keeps_the_rules(share):
    start, use = s.example()
    rules = m.Rules(share, s.DEAR, s.FULL, any_hour=share == 1.0)
    made = m.forecasts(s.model(), use, start)["ai"]
    for t in range(0, len(use) - m.HISTORY, 5):
        past = use[t : t + m.HISTORY]
        change = m.plan_day(made[t], past, rules)
        assert m.problems(change, made[t], past, rules) == []


def test_the_second_look_finds_each_broken_rule():
    start, use = s.example()
    past = use[30:58]
    expected = past.mean(axis=0)
    good = m.plan_day(expected, past, RULES)
    assert good.min() < 0
    night, evening, tall = good.copy(), good.copy(), good.copy()
    night[3] += 20
    evening[18] -= 100
    tall[10] += 1000
    assert "the day's work is not all done" in m.problems(night, expected, past, RULES)
    assert "extra use in a high-price or closed hour" in m.problems(night, expected, past, RULES)
    assert "more is taken away than can move" in m.problems(evening, expected, past, RULES)
    assert "above the site's own limit" in m.problems(tall, expected, past, RULES)


def test_the_example_is_scored_on_real_days_and_the_sums_agree(client):
    small = client.post(URL, json={"example": "steel"}).json()
    large = client.post(URL, json={"example": "steel", "sharePct": 30}).json()
    assert small["days"] == 337 and len(small["forecasts"]) == 5 and small["checks"]
    a, b = small["savings"], large["savings"]
    assert 0 < a["savedMonthBdt"] < b["savedMonthBdt"] < 0.05 * b["billMonthBdt"]
    assert a["leftMonthBdt"] == pytest.approx(a["savedMonthBdt"] - a["feeMonthBdt"], abs=1)
    assert sum(small["day"]["after"]) == pytest.approx(sum(small["day"]["usage"]), rel=0.01)
    nothing = client.post(URL, json={"sharePct": 0}).json()["savings"]
    assert nothing["savedMonthBdt"] == 0 and nothing["paybackMonths"] is None


def test_it_says_when_it_is_not_worth_it(client):
    business = client.post(URL, json={"example": "business"}).json()["savings"]
    factory = client.post(URL, json={"example": "steel"}).json()["savings"]
    assert business["leftMonthBdt"] > 2 * business["feeMonthBdt"]
    assert factory["leftMonthBdt"] < 0.2 * factory["feeMonthBdt"]


def test_the_sample_file_can_be_sent_back(client):
    text = client.get(URL + "/example.csv").text
    r = client.post(URL, json={"text": text, "name": "<b>x</b>", "tariff": "charging"}).json()
    assert r["days"] == 120 - m.HISTORY and r["name"] == "<b>x</b>"
    assert r["tariff"]["peak"] == 14.14


def test_a_strange_last_day_stops_the_next_plan(client):
    rows = client.get(URL + "/example.csv").text.strip().split("\n")
    rows[-14:] = [f"{r.split(',')[0]},9000" for r in rows[-14:]]
    after = client.post(URL, json={"text": "\n".join(rows)}).json()["next"]
    assert after["needsPerson"] and not any(after["change"])


def test_the_ai_beats_the_simple_ways_on_meters_it_never_saw(client):
    t = client.get(URL + "/test").json()
    simple = min(t["missPct"][w] for w in m.SIMPLE)
    assert t["unseen"] == 45 and t["missPct"]["ai"] < simple and t["aiBestOn"] >= 40
    # and it does not on the irregular factory, which is why the tool tests all ways first
    assert t["factoryMissPct"]["fourWeeks"] < t["factoryMissPct"]["ai"]
