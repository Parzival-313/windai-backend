"""Usage -> forecast -> control -> savings, for Bangladesh's national grid.

usage     hourly log of the grid operator (app/data/grid_log.json, plus the newest days read live)
forecast  app.physics.demand_model, day ahead: it only sees what was known the evening before
control   app.physics.flex, checked against the grid rules before anything is returned
savings   scored on what the power plants really did that day, not on the forecast

AEOLUS only advises. It has no connection to any switch, meter or plant.
"""

import contextlib
import hashlib
import json
import logging
import ssl
import threading
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, timezone
from functools import lru_cache
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

import certifi
import httpx
import numpy as np
import redis

from app.core.config import get_settings
from app.core.errors import AppError, NotFoundError
from app.physics import demand_model, flex

logger = logging.getLogger(__name__)

DATA = Path(__file__).resolve().parents[1] / "data"
DHAKA = timezone(timedelta(hours=6))
OIL, COAL, GAS, SOLAR, WIND, SHED = 1, 2, 0, 4, 5, 8
WIND_FARM_MW = 66.0  # Khurushkul, Cox's Bazar: 22 turbines of 3 MW, nearly all wind in the log
EVENING = range(17, 23)  # official peak hours, 5 pm to 11 pm
LIVE_PAGES = 5
LIVE_KEY, LIVE_TTL, LIVE_RETRY = "demand:live:v1", 3600, 600


@lru_cache
def assumptions() -> dict[str, Any]:
    return json.loads((DATA / "demand_assumptions.json").read_text(encoding="utf-8"))


@lru_cache
def model() -> dict[str, Any]:
    raw = json.loads((DATA / "demand_model.json").read_text(encoding="utf-8"))
    for key in ("mean", "scale"):
        raw[key] = np.array(raw[key])
    raw["linear"] = {k: np.array(v) for k, v in raw["linear"].items()}
    raw["nets"] = [{k: np.array(v) for k, v in n.items()} for n in raw["nets"]]
    return raw


@dataclass(frozen=True)
class Log:
    start: date
    hours: np.ndarray  # days x 24 x 9, MW
    complete: np.ndarray  # bool per day
    temperature: np.ndarray  # day-ahead forecast, days x 24

    def index(self, day: date) -> int:
        i = (day - self.start).days
        if not 0 <= i < len(self.hours):
            raise NotFoundError("The grid log has no data for that day.", code="DAY_NOT_FOUND")
        return i

    def demand(self) -> np.ndarray:
        return self.hours.sum(axis=2)

    @property
    def last(self) -> date:
        return self.start + timedelta(days=len(self.hours) - 1)


@lru_cache
def saved_log() -> Log:
    raw = json.loads((DATA / "grid_log.json").read_text(encoding="utf-8"))
    return Log(
        date.fromisoformat(raw["start"]),
        np.array(raw["hours"], float),
        np.array(raw["complete"], bool),
        np.array(raw["temperature"], float),
    )


# --- the flexible loads -----------------------------------------------------------------


def flex_loads(day: date, sizes: dict[str, float]) -> list[flex.FlexLoad]:
    out = []
    for item in assumptions()["loads"]:
        size = float(sizes.get(item["key"], item["mw"]))
        months = item.get("months")
        if size <= 0 or (months and day.month not in months):
            continue
        allowed = np.zeros(24, bool)
        allowed[item["allowedHours"]] = True
        shape = np.array(item["usualShape"], float)
        out.append(
            flex.FlexLoad(item["key"], shape / shape.max() * size, allowed, size * item["limit"])
        )
    return out


def fuel() -> flex.Fuel:
    f = assumptions()["fuel"]
    return flex.Fuel(
        oil_bdt=f["oilBdtPerKwh"]["value"],
        coal_bdt=f["coalBdtPerKwh"]["value"],
        gas_bdt=f["gasBdtPerKwh"]["value"],
        oil_kg=f["oilKgPerKwh"]["value"],
        coal_kg=f["coalKgPerKwh"]["value"],
        gas_kg=f["gasKgPerKwh"]["value"],
    )


# --- one day ------------------------------------------------------------------------------


@dataclass(frozen=True)
class DayInput:
    day: date
    lags: np.ndarray  # demand of the 7 days before
    before: np.ndarray  # hours of the day before, 24 x 9
    temp_before: np.ndarray
    temp: np.ndarray
    actual: np.ndarray | None  # 24 x 9, when the day is over


def saved_day(day: date) -> DayInput:
    log = saved_log()
    i = log.index(day)
    if i < 8 or not log.complete[i]:
        raise NotFoundError("The grid log is incomplete for that day.", code="DAY_NOT_FOUND")
    return DayInput(
        day, log.demand()[i - 7 : i], log.hours[i - 1], log.temperature[i - 1],
        log.temperature[i], log.hours[i],
    )  # fmt: skip


def forecast(x: DayInput) -> np.ndarray:
    features, level = demand_model.day_features(x.day, x.lags, x.temp_before, x.temp)
    return demand_model.predict(model(), features, level)


def _plan(x: DayInput, expected: np.ndarray, sizes: dict[str, float], wind_mw: float) -> flex.Plan:
    """Uses only what is known the evening before: the forecast, and yesterday's sun and wind."""
    wind = x.before[:, WIND] * (1 + wind_mw / WIND_FARM_MW)
    net = expected - x.before[:, SOLAR] - wind
    return flex.optimise(
        net, flex_loads(x.day, sizes), max_added_mw=assumptions()["maxAddedMw"]["value"]
    )


def _score(change: np.ndarray, hours: np.ndarray) -> dict[str, float]:
    return flex.score(
        change, oil=hours[:, OIL], coal=hours[:, COAL], gas=hours[:, GAS],
        shed=hours[:, SHED], fuel=fuel(),
    )  # fmt: skip


def _savings(change: np.ndarray, hours: np.ndarray, wind_mw: float) -> dict[str, Any]:
    usage = hours.sum(axis=1)
    after = usage + change
    evening = list(EVENING)
    out: dict[str, Any] = _score(change, hours)
    # A kWh that was cut off is worth at least what it costs to make it with oil.
    out["valueBdt"] = out["fuelSavedBdt"] + out["outageAvoidedMwh"] * 1000 * fuel().oil_bdt
    out.update(
        peakBeforeMw=float(usage.max()),
        peakAfterMw=float(after.max()),
        peakCutMw=float(usage.max() - after.max()),
        eveningCutMw=float(-change[evening].mean()),
        oilBurntMwh=float(hours[:, OIL].sum()),
        outageMwh=float(hours[:, SHED].sum()),
    )
    if wind_mw > 0:
        extra = hours[:, WIND] / WIND_FARM_MW * wind_mw
        both = _score(change - extra, hours)
        out["wind"] = {
            "energyMwh": float(extra.sum()),
            "fuelSavedBdt": both["fuelSavedBdt"] - out["fuelSavedBdt"],
            "co2AvoidedT": both["co2AvoidedT"] - out["co2AvoidedT"],
            "outageAvoidedMwh": both["outageAvoidedMwh"] - out["outageAvoidedMwh"],
            "valueBdt": both["fuelSavedBdt"]
            + both["outageAvoidedMwh"] * 1000 * fuel().oil_bdt
            - out["valueBdt"],
        }
    return out


def _round(values: Any, digits: int = 0) -> list[float]:
    return [round(float(v), digits) if digits else round(float(v)) for v in values]


def build_plan(x: DayInput, sizes: dict[str, float], wind_mw: float) -> dict[str, Any]:
    expected = forecast(x)
    plan = _plan(x, expected, sizes, wind_mw)
    if plan.problems:  # never show a plan that breaks a rule
        raise AppError(
            "No safe plan was found for these inputs.", code="PLAN_NOT_SAFE", status_code=422,
            details={"problems": plan.problems},
        )  # fmt: skip
    band = model()["band"]
    names = {i["key"]: i for i in assumptions()["loads"]}
    loads = flex_loads(x.day, sizes)
    reference = x.actual if x.actual is not None else x.before
    saved = _savings(plan.change, reference, wind_mw)
    out: dict[str, Any] = {
        "day": x.day.isoformat(),
        "isReplay": x.actual is not None,
        "usage": None if x.actual is None else _round(x.actual.sum(axis=1)),
        "oil": _round(reference[:, OIL]),
        "shed": _round(reference[:, SHED]),
        "forecast": _round(expected),
        "forecastLow": _round(expected * (1 + np.array(band["low"]))),
        "forecastHigh": _round(expected * (1 + np.array(band["high"]))),
        "change": _round(plan.change),
        "planned": _round(expected + plan.change),
        "loads": [
            {
                "key": load.key,
                "name": names[load.key]["name"],
                "usual": _round(load.usual),
                "planned": _round(plan.loads[load.key]),
                "allowedHours": names[load.key]["allowedHours"],
            }
            for load in loads
        ],
        "shareUsed": round(plan.share_used, 3),
        "checks": SAFETY_CHECKS,
        "savings": {
            k: ({a: round(b, 1) for a, b in v.items()} if isinstance(v, dict) else round(v, 1))
            for k, v in saved.items()
        },
        "windMw": wind_mw,
    }
    if x.actual is not None:
        real = x.actual.sum(axis=1)
        out["forecastErrorPct"] = round(float(100 * np.mean(np.abs(expected - real) / real)), 2)
    # Same inputs, same plan, same id: anyone can run it again and compare.
    out["planId"] = hashlib.sha256(
        json.dumps(out, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()[:16]
    return out


SAFETY_CHECKS = [
    "Every load still gets its full daily energy",
    "No load runs outside its allowed hours or above its power limit",
    "The plan makes no new, higher peak",
    "No hourly change is steeper than the grid already has that day",
    "The load added in one hour stays under the set limit",
]


def replay(day: date, sizes: dict[str, float], wind_mw: float) -> dict[str, Any]:
    return build_plan(saved_day(day), sizes, wind_mw)


# --- proof: every complete day of the test year -----------------------------------------------


def _rule_of_thumb(loads: list[flex.FlexLoad]) -> np.ndarray:
    """Today's method: one fixed appeal, "avoid 5 pm to 11 pm, use 11 pm to 7 am"."""
    change = np.zeros(24)
    night = np.zeros(24, bool)
    night[[23, 0, 1, 2, 3, 4, 5, 6]] = True
    for x in loads:
        to = x.allowed & night
        moved = np.where(np.isin(np.arange(24), list(EVENING)), x.usual, 0.0)
        room = np.where(to, np.maximum(x.limit_mw - x.usual, 0), 0.0)
        amount = min(moved.sum(), room.sum())
        if amount > 0:
            change += room / room.sum() * amount - moved / moved.sum() * amount
    return change


def _economics(s: dict[str, float], days_run: int, sizes: dict[str, float]) -> dict[str, Any]:
    """Simple payback of the whole programme for the country, before any payment to users."""
    p, f = assumptions()["programme"], assumptions()["fuel"]
    enabled_kw = 1000 * sum(float(sizes.get(x["key"], x["mw"])) for x in assumptions()["loads"])
    rate, year = p["bdtPerUsd"]["value"], 365 / days_run
    run = enabled_kw * p["runUsdPerKwYear"]["value"] * rate
    value = s["valueBdt"] * year
    # If the gas for the moved load had to be imported at today's price instead.
    dear_gas = max(s["gasAddedMwh"], 0) * 1000 * year
    dear_gas *= f["importedGasBdtPerKwh"]["value"] - f["gasBdtPerKwh"]["value"]

    def years(cost_usd: float, worth: float) -> float | None:
        left = worth - run
        return round(enabled_kw * cost_usd * rate / left, 1) if left > 0 else None

    cost = p["enableUsdPerKw"]
    return {
        "enabledMw": round(enabled_kw / 1000),
        "setupBdt": round(enabled_kw * cost["value"] * rate),
        "runBdtPerYear": round(run),
        "valueBdtPerYear": round(value),
        "valueLowBdtPerYear": round(value - dear_gas),
        "paybackYears": years(cost["value"], value),
        "paybackLowYears": years(cost["low"], value),
        "paybackHighYears": years(cost["high"], value - dear_gas),
    }


def backtest(sizes: dict[str, float] | None = None, wind_mw: float = 0.0) -> dict[str, Any]:
    log = saved_log()
    first = max(8, (date(2026, 1, 1) - log.start).days)
    rows: list[dict[str, Any]] = []
    totals: dict[str, dict[str, float]] = {}
    errors, simple = [], []
    for i in range(first, len(log.hours)):
        if not log.complete[i]:
            continue
        x = saved_day(log.start + timedelta(days=i))
        assert x.actual is not None
        expected, real = forecast(x), x.actual.sum(axis=1)
        errors.append(np.abs(expected - real) / real)
        simple.append(np.abs(x.lags[-1] - real) / real)
        loads = flex_loads(x.day, sizes or {})
        ours = _plan(x, expected, sizes or {}, wind_mw)
        if ours.problems:
            raise RuntimeError(f"unsafe plan on {x.day}: {ours.problems}")
        known = flex.optimise(
            real - x.actual[:, SOLAR] - x.actual[:, WIND], loads,
            max_added_mw=assumptions()["maxAddedMw"]["value"],
        )  # fmt: skip
        for name, change in (
            ("plan", ours.change), ("rule", _rule_of_thumb(loads)), ("perfect", known.change)
        ):  # fmt: skip
            s = _savings(change, x.actual, 0.0)
            sums = totals.setdefault(name, {})
            for k, v in s.items():
                sums[k] = sums.get(k, 0.0) + v
            if name == "plan":
                rows.append(
                    {
                        "day": x.day.isoformat(),
                        "peakCutMw": round(s["peakCutMw"]),
                        "eveningCutMw": round(s["eveningCutMw"]),
                        "fuelSavedBdt": round(s["fuelSavedBdt"]),
                        "outageMwh": round(s["outageMwh"]),
                    }
                )
            sums["worsePeakDays"] = sums.get("worsePeakDays", 0) + (s["peakCutMw"] < -1)
    n = len(rows)
    real_days = log.hours[first:][log.complete[first:]]
    return {
        "days": n,
        "from": rows[0]["day"],
        "to": rows[-1]["day"],
        "cutDays": int((real_days[:, :, SHED].sum(axis=1) > 0).sum()),
        "bigCutDays": int((real_days[:, :, SHED].sum(axis=1) >= 1000).sum()),
        "forecastMapePct": round(float(100 * np.mean(errors)), 2),
        "yesterdayMapePct": round(float(100 * np.mean(simple)), 2),
        "methods": {
            name: {
                "peakCutMw": round(s["peakCutMw"] / n),
                "eveningCutMw": round(s["eveningCutMw"] / n),
                "worsePeakDays": int(s["worsePeakDays"]),
                "movedMwhPerDay": round(s["movedMwh"] / n),
                "oilAvoidedGwh": round(s["oilAvoidedMwh"] / 1000, 1),
                "oilAvoidedPct": round(100 * s["oilAvoidedMwh"] / s["oilBurntMwh"], 1),
                "outageAvoidedGwh": round(s["outageAvoidedMwh"] / 1000, 1),
                "outageGwh": round(s["outageMwh"] / 1000, 1),
                "fuelSavedBdt": round(s["fuelSavedBdt"]),
                "co2AvoidedT": round(s["co2AvoidedT"]),
                "valueBdt": round(s["valueBdt"]),
                "gasAddedGwh": round(s["gasAddedMwh"] / 1000, 1),
            }
            for name, s in totals.items()
        },
        "economics": _economics(totals["plan"], n, sizes or {}),
        "daily": rows,
        "profile": {
            "usage": _round(real_days.sum(axis=2).mean(axis=0)),
            "oil": _round(real_days[:, :, OIL].mean(axis=0)),
            "shed": _round(real_days[:, :, SHED].mean(axis=0)),
        },
    }  # fmt: skip


_backtest_lock = threading.Lock()


@lru_cache
def default_backtest() -> dict[str, Any]:
    """The saved result of `backtest()`. A test recomputes it, so it cannot drift from the code."""
    return json.loads((DATA / "demand_backtest.json").read_text(encoding="utf-8"))


def days() -> dict[str, Any]:
    log = saved_log()
    usable = [
        (log.start + timedelta(days=i)).isoformat()
        for i in range(8, len(log.hours))
        if log.complete[i]
    ]
    return {"days": usable, "suggested": assumptions()["suggestedDays"]}


# --- the newest days, read live ----------------------------------------------------------------


class _Table(HTMLParser):
    """Rows of the public page. Load shedding sits in HTML comments between the visible cells."""

    def __init__(self) -> None:
        super().__init__()
        self.rows: list[tuple[list[str], list[str]]] = []
        self._cells: list[str] | None = None
        self._hidden: list[str] = []
        self._text: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        if tag == "tr":
            self._cells, self._hidden = [], []
        elif tag == "td" and self._cells is not None:
            self._text = []

    def handle_endtag(self, tag: str) -> None:
        if tag == "td" and self._text is not None and self._cells is not None:
            self._cells.append("".join(self._text).strip())
            self._text = None
        elif tag == "tr" and self._cells:
            self.rows.append((self._cells, self._hidden))
            self._cells = None

    def handle_data(self, data: str) -> None:
        if self._text is not None:
            self._text.append(data)

    def handle_comment(self, data: str) -> None:
        inner = _Table()
        inner.feed(f"<tr>{data}</tr>")
        for cells, _ in inner.rows:
            self._hidden.extend(c for c in cells if c)


def _number(text: str) -> float:
    return float(text.replace(",", "")) if text else 0.0


def parse_page(html: str) -> dict[datetime, list[float]]:
    """{time: 9 values as in the saved log}. A row that does not add up is left out."""
    table = _Table()
    table.feed(html)
    out: dict[datetime, list[float]] = {}
    for cells, hidden in table.rows:
        try:
            when = datetime.strptime(f"{cells[0]} {cells[1]}", "%d-%m-%Y %H:%M:%S")
            total, *parts = (_number(c) for c in cells[2:14])
            shed = _number(hidden[-1]) if len(hidden) >= 2 else 0.0
        except (ValueError, IndexError):
            continue
        if len(parts) != 11 or abs(sum(parts) - total) > 0.05 * total or not 5000 < total < 18500:
            continue
        if when.minute == 0 and 0 <= shed <= 5000:
            out[when] = [*parts[:7], sum(parts[7:]), shed]
    return out


def _tls() -> ssl.SSLContext:
    """Full certificate checks. The operator's server forgets to send its intermediate
    certificate, so that (public) one is supplied here; it must still lead to a trusted root."""
    context = ssl.create_default_context(cafile=certifi.where())
    context.load_verify_locations(DATA / "grid_log_ca.pem")
    return context


def _fetch_live(now: datetime) -> dict[str, Any]:
    url = assumptions()["gridLogUrl"]
    seen: dict[datetime, list[float]] = {}
    agent = {"User-Agent": "Mozilla/5.0 (compatible; research reader)"}
    with httpx.Client(timeout=8.0, headers=agent, verify=_tls()) as c:
        for page in range(1, LIVE_PAGES + 1):
            r = c.get(url, params={"page": page})
            r.raise_for_status()
            for when, values in parse_page(r.text).items():
                seen.setdefault(when, values)
        cities = assumptions()["cities"]
        r = c.get(
            get_settings().open_meteo_base_url,
            params={
                "latitude": ",".join(str(x["lat"]) for x in cities),
                "longitude": ",".join(str(x["lon"]) for x in cities),
                "hourly": "temperature_2m",
                "past_days": 2,
                "forecast_days": 2,
                "timezone": "Asia/Dhaka",
            },
        )
        r.raise_for_status()
        weather = r.json()
    by_day: dict[str, list[Any]] = {}
    for when, values in seen.items():
        by_day.setdefault(when.date().isoformat(), [None] * 24)[when.hour] = values
    temperature: dict[str, list[float]] = {}
    for city, share in zip(weather, (x["share"] for x in cities), strict=True):
        for t, v in zip(city["hourly"]["time"], city["hourly"]["temperature_2m"], strict=True):
            row = temperature.setdefault(t[:10], [0.0] * 24)
            row[int(t[11:13])] += share * float(v)
    return {"readAt": now.isoformat(), "days": by_day, "temperature": temperature}


def _live() -> dict[str, Any] | None:
    """The newest days, at most an hour old. None when the source cannot be reached."""
    try:
        store = redis.Redis.from_url(
            get_settings().redis_url, socket_connect_timeout=1, socket_timeout=2
        )
        cached = store.get(LIVE_KEY)
        if cached:
            return json.loads(cached) or None
        # One reader at a time; the others use the saved log for a moment.
        if not store.set(LIVE_KEY + ":lock", "1", nx=True, ex=60):
            return None
    except redis.RedisError:
        return None  # without a cache every visitor would load the operator's site
    try:
        fresh = _fetch_live(datetime.now(UTC))
        store.set(LIVE_KEY, json.dumps(fresh), ex=LIVE_TTL)
        return fresh
    except (httpx.HTTPError, ValueError, KeyError, TypeError, redis.RedisError) as exc:
        logger.warning("live grid log not available", extra={"error": str(exc)[:200]})
        with contextlib.suppress(redis.RedisError):
            store.set(LIVE_KEY, "null", ex=LIVE_RETRY)
        return None
    finally:
        with contextlib.suppress(redis.RedisError):
            store.delete(LIVE_KEY + ":lock")


def _complete(day: list[Any] | None) -> np.ndarray | None:
    """A day with at most 3 missing hours, the gaps filled with a straight line."""
    if day is None:
        return None
    have = [h for h, v in enumerate(day) if v is not None]
    if len(have) < 21 or 23 not in have:
        return None
    table = np.array([day[h] for h in have], float)
    return np.column_stack([np.interp(range(24), have, table[:, c]) for c in range(9)])


def today_input() -> tuple[DayInput, str] | None:
    """Everything needed to plan today, and when the grid log was read. None = not available."""
    live = _live()
    if live is None:
        return None
    today = datetime.now(DHAKA).date()
    log = saved_log()
    days_before = []
    for back in range(7, 0, -1):
        day = today - timedelta(days=back)
        hours = _complete(live["days"].get(day.isoformat()))
        if hours is None and log.start <= day <= log.last and log.complete[log.index(day)]:
            hours = log.hours[log.index(day)]
        if hours is None:
            return None
        days_before.append(hours)
    temps = live["temperature"]
    t0, t1 = temps.get((today - timedelta(days=1)).isoformat()), temps.get(today.isoformat())
    if t0 is None or t1 is None:
        return None
    return (
        DayInput(
            today, np.array([d.sum(axis=1) for d in days_before]), days_before[-1],
            np.array(t0), np.array(t1), None,
        ),
        live["readAt"],
    )  # fmt: skip


def today_plan(sizes: dict[str, float], wind_mw: float) -> dict[str, Any]:
    found = today_input()
    if found is None:
        raise AppError(
            "The grid operator's live log cannot be read right now. Pick a day of 2026 instead.",
            code="LIVE_LOG_UNAVAILABLE",
            status_code=503,
        )
    x, read_at = found
    out = build_plan(x, sizes, wind_mw)
    live = _live()
    hours = (live or {}).get("days", {}).get(x.day.isoformat())
    if hours:  # what has been measured so far today, to compare with the forecast
        out["usageSoFar"] = [None if h is None else round(sum(h)) for h in hours]
    out["readAt"] = read_at
    return out
