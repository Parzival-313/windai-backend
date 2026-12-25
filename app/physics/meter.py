"""One site, one meter: forecast tomorrow, move part of the evening use, score it on the real day.

Pure numpy, no I/O. All arrays are kWh per hour (the same number as average kW). The forecast
model learned from the meters of other companies, so it can start on a new site after four weeks.
Weights and test results: app/data/meter_model.json, made by scripts/train_meter_model.py.
"""

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

import numpy as np

HOURS = 24
HISTORY = 28  # days the forecast looks back
WARM_UP = 7  # days before the site's own test may choose another forecast
SIMPLE = ("yesterday", "week", "fourWeeks", "sevenDays")
WAYS = ("ai", *SIMPLE)


def features(past: np.ndarray, day: date) -> tuple[np.ndarray, float]:
    """Inputs for the 24 hours of `day` from the 28 days before it (oldest first)."""
    level = float(past.mean()) or 1.0
    x, weekday = past / level, day.weekday()
    same = x[[-7, -14, -21, -28]]
    one = [
        x[-1].mean(), x[-2].mean(), x[-7].mean(), x[-7:].mean(), x[-1, -1], x[-1, -3:].mean(),
        x.std(), float(weekday >= 5), float((weekday - 1) % 7 >= 5), x[-1].max(), x[-7].max(),
        same.mean(),
    ]  # fmt: skip
    return np.column_stack(
        [
            np.tile(one, (HOURS, 1)), np.arange(HOURS), np.full(HOURS, weekday),
            x[-1], x[-2], x[-7], x[-14], same.mean(axis=0), np.median(same, axis=0),
            x[-7:].mean(axis=0), x.mean(axis=0), np.roll(x[-7], 1), np.roll(x[-7], -1),
            x[-7] / max(x[-7].mean(), 0.05) * x[-1].mean(),
        ]
    ), level  # fmt: skip


def tree_sum(model: dict[str, Any], x: np.ndarray) -> np.ndarray:
    """The answer of many small decision trees, added up."""
    feature, at, left, right, value = (
        np.asarray(model[k]) for k in ("feature", "at", "left", "right", "value")
    )
    node = np.tile(np.asarray(model["root"]), (len(x), 1))
    row = np.arange(len(x))[:, None]
    while True:
        after = np.where(x[row, feature[node]] <= at[node], left[node], right[node])
        if (after == node).all():
            return model["base"] + value[node].sum(axis=1)
        node = after


def forecasts(model: dict[str, Any], use: np.ndarray, start: date) -> dict[str, np.ndarray]:
    """Every way to forecast, for each day after the first 28 and for the day after the last one."""
    days = range(HISTORY, len(use) + 1)
    made = [features(use[i - HISTORY : i], start + timedelta(days=i)) for i in days]
    level = np.array([m for _, m in made])
    ai = tree_sum(model, np.concatenate([f for f, _ in made])).reshape(-1, HOURS)
    return {
        "ai": np.maximum(ai * level[:, None], 0),
        "yesterday": np.array([use[i - 1] for i in days]),
        "week": np.array([use[i - 7] for i in days]),
        "fourWeeks": np.array([use[[i - 7, i - 14, i - 21, i - 28]].mean(axis=0) for i in days]),
        "sevenDays": np.array([use[i - 7 : i].mean(axis=0) for i in days]),
    }


def best_so_far(made: dict[str, np.ndarray], real: np.ndarray) -> list[str]:
    """For each day, the way that missed least on the 28 days before it. Uses no later day."""
    missed = np.array([np.abs(made[w][: len(real)] - real).sum(axis=1) for w in WAYS])
    total = np.concatenate([np.zeros((len(WAYS), 1)), missed.cumsum(axis=1)], axis=1)
    return [
        WAYS[int((total[:, t] - total[:, max(0, t - HISTORY)]).argmin())] if t >= WARM_UP else "ai"
        for t in range(len(real) + 1)
    ]


@dataclass(frozen=True)
class Rules:
    share: float  # part of the use in the high-price hours that can move, 0 to 1
    dear: np.ndarray  # bool per hour: the hours with the high price
    full: np.ndarray  # bool per hour: cheap, but the country has too little power then
    any_hour: bool = False  # True: may also run when the site is usually quiet, e.g. charging


def free_hours(past: np.ndarray, rules: Rules) -> np.ndarray:
    """Cheap hours in which the site usually works (or all cheap hours, if the owner says so),
    without the hours in which moved use would only make the country's power cuts longer."""
    usual = past.mean(axis=0)
    working = usual >= 0.5 * np.quantile(usual, 0.8)
    return (np.ones(HOURS, bool) if rules.any_hour else working) & ~(rules.dear | rules.full)


def _fill(base: np.ndarray, energy: float, room: np.ndarray) -> np.ndarray:
    low, high = float(base.min()), float((base + room).max())
    for _ in range(45):
        level = (low + high) / 2
        if np.clip(level - base, 0, room).sum() < energy:
            low = level
        else:
            high = level
    return np.clip(high - base, 0, room)


def plan_day(expected: np.ndarray, past: np.ndarray, rules: Rules) -> np.ndarray:
    """Change per hour. Takes from the high-price hours, fills the lowest free hours, and never
    plans more than the highest hour of the last four weeks."""
    limit = float(past.max())
    room = np.where(free_hours(past, rules), np.maximum(limit - expected, 0), 0.0)
    less = np.where(rules.dear, rules.share * expected, 0.0)
    energy = min(float(less.sum()), float(room.sum()))
    if energy <= 0:
        return np.zeros(HOURS)
    return _fill(expected, energy, room) - less * energy / less.sum()


def problems(change: np.ndarray, expected: np.ndarray, past: np.ndarray, rules: Rules) -> list[str]:
    """A second look at a finished plan. Empty = every rule holds."""
    small = 1e-3 * max(1.0, float(past.max()))
    found = []
    if not np.isfinite(change).all() or abs(change.sum()) > 24 * small:
        found.append("the day's work is not all done")
    if (change[~free_hours(past, rules)] > small).any():
        found.append("extra use in a high-price or closed hour")
    if (-change > rules.share * expected * rules.dear + small).any():
        found.append("more is taken away than can move")
    if (expected + change > max(float(past.max()), float(expected.max())) + small).any():
        found.append("above the site's own limit")
    return found


def done(change: np.ndarray, real: np.ndarray, share: float) -> np.ndarray:
    """What the plan does on the day that really came: only work that is there can move."""
    less = np.minimum(np.maximum(-change, 0), share * real)
    more = np.maximum(change, 0)
    if more.sum() <= 0:
        return np.zeros(HOURS)
    return more * less.sum() / more.sum() - less


def replay(
    use: np.ndarray, made: dict[str, np.ndarray], picks: list[str], price: np.ndarray, rules: Rules
) -> dict[str, Any]:
    """The plan of every past day, made only from the days before it and scored on the real day."""
    real = use[HISTORY:]
    plans = [plan_day(made[picks[t]][t], use[t : t + HISTORY], rules) for t in range(len(real))]
    changes = np.array([done(p, r, rules.share) for p, r in zip(plans, real, strict=True)])
    most = np.where(changes < 0, changes, np.maximum(plans, 0))
    limits = np.array([use[t : t + HISTORY].max() for t in range(len(real))])
    top = np.maximum(limits, real.max(axis=1))  # a day that was above its limit anyway is not ours
    return {
        "changes": changes,
        "bill": float((real * price).sum()),
        "saved": float(-(changes * price).sum()),
        "moved": float(np.maximum(-changes, 0).sum()),
        "movedMostKw": float(np.quantile(np.maximum(-changes, 0).max(axis=1), 0.95)),
        # In the morning nobody knows how much evening work will really come. So here the full
        # planned extra use counts, not only the part that later turned out to be possible.
        "daysAbove": int(((real + most).max(axis=1) > 1.001 * top).sum()),
        "days": len(real),
    }
