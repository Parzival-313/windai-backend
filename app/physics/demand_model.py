"""Day-ahead forecast of Bangladesh's hourly electricity demand. Pure numpy, no I/O.

"Demand" is power supplied plus load shedding: what people wanted, not only what they got.
The same `day_features` builds the inputs for training (scripts/train_demand_model.py) and for
the running app, so the two cannot drift apart. Weights: app/data/demand_model.json.
"""

import math
from datetime import date
from typing import Any

import numpy as np

HOURS = 24
LAG_DAYS = 7

# First day of Eid in Bangladesh. Demand falls sharply for about a week. 2027 depends on the moon.
EID_DAYS = (
    date(2024, 4, 11),
    date(2024, 6, 17),
    date(2025, 3, 31),
    date(2025, 6, 7),
    date(2026, 3, 21),
    date(2026, 5, 28),
    date(2027, 3, 10),
    date(2027, 5, 17),
)


def day_features(
    day: date, lags: np.ndarray, temp_before: np.ndarray, temp: np.ndarray
) -> tuple[np.ndarray, float]:
    """Inputs for one day. `lags` is the demand of the 7 days before it, oldest first (7 x 24).

    `temp` is the temperature *forecast* for the day (24 values), `temp_before` the one for the
    day before. Returns the inputs and the 7-day mean demand they are scaled by.
    """
    if lags.shape != (LAG_DAYS, HOURS) or temp.shape != (HOURS,) or temp_before.shape != (HOURS,):
        raise ValueError("day_features needs 7 x 24 demand values and 24 temperatures")
    level = float(lags.mean())
    scaled = lags / level
    y1, y2, y7 = scaled[-1], scaled[-2], scaled[0]
    angle = 2 * math.pi * day.timetuple().tm_yday / 365.25
    eid = min(((day - e).days for e in EID_DAYS), key=abs)
    single = [
        y1.mean(),
        y1.max(),
        y1[-1],
        y1[-3:].mean(),
        y2.mean(),
        y7.mean(),
        temp.mean(),
        temp.max(),
        temp.mean() - temp_before.mean(),
        math.sin(angle),
        math.cos(angle),
        math.sin(2 * angle),
        math.cos(2 * angle),
        *(float(day.weekday() == w) for w in range(7)),
        float(-3 <= eid <= -1),
        float(0 <= eid <= 2),
        float(3 <= eid <= 6),
    ]
    return np.concatenate([single, y1, y2, y7, scaled.mean(axis=0), temp]), level


def predict(model: dict[str, Any], features: np.ndarray, level: float) -> np.ndarray:
    """24 hourly values in MW: the average of a linear model and several small neural networks."""
    x = (features - np.asarray(model["mean"])) / np.asarray(model["scale"])
    linear = np.asarray(model["linear"]["w"]).T @ x + np.asarray(model["linear"]["b"])
    nets = [
        (np.maximum(x @ np.asarray(n["w1"]) + np.asarray(n["b1"]), 0.0)) @ np.asarray(n["w2"])
        + np.asarray(n["b2"])
        for n in model["nets"]
    ]
    share = float(model["net_share"])
    ratio = (1 - share) * linear + (share * np.mean(nets, axis=0) if nets else 0.0)
    return (1 + ratio / 10) * level
