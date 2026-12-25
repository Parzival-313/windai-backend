"""Forecasts written down before the day: never replaced, and marked honestly."""

import json
from datetime import UTC, date, datetime, timedelta

import numpy as np
import pytest

from app.core.errors import AppError
from app.services import demand_service as d
from app.services import sealed_service as s

TODAY = date(2026, 10, 12)
EVENING = datetime(2026, 10, 12, 14, 30, tzinfo=UTC)  # 8:30 pm in Dhaka


def _live(open_after: int | None = 19, last: date = TODAY) -> dict:
    """The operator's page as it looked that evening, built from the saved log."""
    log, days, temps = d.saved_log(), {}, {}
    for back in range(12):
        day = last - timedelta(days=back)
        days[day.isoformat()] = log.hours[log.index(day)].tolist()
    if open_after is not None:
        rows = days[last.isoformat()]
        days[last.isoformat()] = [v if h <= open_after else None for h, v in enumerate(rows)]
    for k in range(-1, 12):
        day = last - timedelta(days=k)
        temps[day.isoformat()] = log.temperature[log.index(day)].tolist()
    return {"readAt": "", "days": days, "temperature": temps, "sea": {}}


@pytest.fixture
def folder(tmp_path, monkeypatch):
    monkeypatch.setattr(s, "FOLDER", tmp_path / "sealed")
    monkeypatch.setattr(d, "_live", _live)
    return tmp_path / "sealed"


def test_the_forecast_is_made_from_the_evening_before_and_nothing_later(folder, monkeypatch):
    first = s.make(EVENING)
    assert first["day"] == "2026-10-13" and first["hoursOfTodayKnown"] == 20
    assert first["windMw"] == 0  # no wind forecast that evening, so no invented wind
    changed = _live()
    tomorrow = d.saved_log().hours[d.saved_log().index(TODAY + timedelta(days=1))]
    changed["days"]["2026-10-13"] = (tomorrow * 3).tolist()  # a day nobody can know yet
    monkeypatch.setattr(d, "_live", lambda: changed)
    assert s.make(EVENING) == first
    real = tomorrow.sum(axis=1)
    assert np.mean(np.abs(np.array(first["forecast"]) - real) / real) < 0.08


def test_too_early_or_without_the_log_nothing_is_sealed(folder, monkeypatch):
    with pytest.raises(AppError, match="Too early"):
        s.seal(EVENING - timedelta(hours=6))
    monkeypatch.setattr(d, "_live", lambda: _live(open_after=8))
    with pytest.raises(AppError, match="Too early"):
        s.seal(EVENING)
    monkeypatch.setattr(d, "_live", lambda: None)
    with pytest.raises(AppError, match="live log"):
        s.seal(EVENING)
    assert not folder.exists()


def test_a_sealed_day_is_never_written_twice(folder):
    made = s.seal(EVENING)
    path = folder / f"{made['day']}.json"
    before = path.read_bytes()
    with pytest.raises(AppError, match="already sealed"):
        s.seal(EVENING + timedelta(hours=1))
    assert path.read_bytes() == before


def test_the_next_day_marks_it_hour_by_hour_and_keeps_the_result(folder, monkeypatch):
    s.seal(EVENING)
    assert s.record()["days"][0]["missPct"] is None  # nothing measured yet
    next_day = TODAY + timedelta(days=1)
    monkeypatch.setattr(d, "_live", lambda: _live(open_after=9, last=next_day))
    part = s.record()["days"][0]
    assert part["hoursMeasured"] == 10 and part["missPct"] > 0 and part["peakCutMw"] is None
    assert s.keep_measured() == []  # the day is not over
    monkeypatch.setattr(d, "_live", lambda: _live(open_after=None, last=next_day))
    whole = s.record()
    row, log = whole["days"][0], d.saved_log()
    real = log.demand()[log.index(next_day)]
    miss = 100 * np.mean(np.abs(np.array(row["forecast"]) - np.round(real)) / np.round(real))
    assert whole["finished"] == 1 and row["missPct"] == pytest.approx(miss, abs=0.06)
    assert row["unchanged"] and row["beforeTheDay"] and row["yesterdayMissPct"] > 0
    assert isinstance(row["peakCutMw"], int)
    assert s.keep_measured() == ["2026-10-13"]
    monkeypatch.setattr(d, "_live", lambda: None)  # later the live page forgets the day
    assert s.record()["days"][0]["missPct"] == row["missPct"]


def test_a_changed_or_late_file_says_so(folder):
    made = s.seal(EVENING)
    path = folder / f"{made['day']}.json"
    content = json.loads(path.read_text())
    content["forecast"][19] += 1
    path.write_text(json.dumps(content))
    assert s.record()["days"][0]["unchanged"] is False
    late = {k: v for k, v in made.items() if k != "sha256"} | {
        "madeAt": "2026-10-13T03:00:00+00:00"
    }
    path.write_text(json.dumps({**late, "sha256": s._digest(late)}))
    row = s.record()["days"][0]
    assert row["unchanged"] is True and row["beforeTheDay"] is False


def test_the_record_is_public(client):
    got = client.get("/api/v1/demand/sealed")
    assert got.status_code == 200 and all(x["unchanged"] for x in got.json()["days"])


def test_the_worker_seals_in_the_evening_and_never_fails_loudly(folder, monkeypatch):
    from app.worker import celery_app as w

    assert {v["task"] for v in w.celery_app.conf.beat_schedule.values()} == {"aeolus.seal_tomorrow"}
    monkeypatch.setattr(d, "_live", lambda: None)
    assert w.seal_tomorrow() == "LIVE_LOG_UNAVAILABLE"


def test_an_hour_that_was_never_published_does_not_mark_the_forecast(folder, monkeypatch):
    s.seal(EVENING)
    day = date(2026, 10, 13)
    live = _live(open_after=None, last=day)
    live["days"][day.isoformat()][5] = None
    monkeypatch.setattr(d, "_live", lambda: live)
    assert s.keep_measured() == [day.isoformat()]
    row = s.record()
    assert row["days"][0]["hoursMeasured"] == 23 and row["finished"] == 1
    assert row["days"][0]["peakCutMw"] is None
