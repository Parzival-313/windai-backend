"""Train the day-ahead demand forecast and write the two data files the app uses. Offline only.

    python scripts/train_demand_model.py <rows.csv> <temperature.json>

rows.csv          hourly log of Power Grid Bangladesh PLC (public page view_generations)
temperature.json  Open-Meteo previous-runs API, temperature_2m_previous_day1, four cities

Honest split: settings are chosen on July-December 2025, the model is then trained on
February 2024-December 2025, and 2026 is used once, for the published error.
Needs numpy and scikit-learn, which the server does not.
"""

import csv
import json
import sys
import warnings
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
from sklearn.linear_model import Ridge
from sklearn.neural_network import MLPRegressor
from sklearn.preprocessing import StandardScaler

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app.physics.demand_model import day_features, predict  # noqa: E402

COLS = ("gas", "liquid", "coal", "hydro", "solar", "wind", "nuclear")
IMPORTS = ("bheramara", "tripura", "adani", "nepal")
warnings.filterwarnings("ignore", message="Stochastic Optimizer")
CITY_SHARE = (0.45, 0.20, 0.20, 0.15)  # Dhaka, Chattogram, Rajshahi, Khulna
START = date(2023, 11, 2)
TEST_FROM, VALID_FROM, TRAIN_FROM = date(2026, 1, 1), date(2025, 7, 1), date(2024, 2, 10)


def number(text: str) -> float:
    return float(text) if text else 0.0


def load_log(path: str) -> tuple[np.ndarray, np.ndarray, int]:
    """(days x 24 x 9) in the order COLS, imports, shedding; which days are complete; bad rows."""
    seen: dict[datetime, dict] = {}
    for row in csv.DictReader(Path(path).read_text(encoding="utf8").splitlines()):
        try:
            t = datetime.strptime(f"{row['date']} {row['time']}", "%d-%m-%Y %H:%M:%S")
        except ValueError:
            continue
        if t.minute == 0 and t.date() >= START:
            seen.setdefault(t, row)
    last = max(seen).date()
    if max(seen).hour < 23:
        last -= timedelta(days=1)
    grid = np.full(((last - START).days + 1, 24, 9), np.nan)
    bad = 0
    for t, row in seen.items():
        i = (t.date() - START).days
        if i >= len(grid):
            continue
        parts = [number(row[c]) for c in COLS] + [sum(number(row[c]) for c in IMPORTS)]
        total, shed = number(row["gen"]), number(row["hid2"])
        # Typing errors in the log: parts that do not add up, or impossible totals.
        if abs(sum(parts) - total) > 0.05 * total or not 5000 < total < 18500 or shed > 5000:
            bad += 1
            continue
        grid[i, t.hour] = [*parts, shed]
    complete = ~np.isnan(grid[:, :, 0]).any(axis=1)
    flat = grid.reshape(-1, 9)
    for c in range(9):  # a gap becomes a straight line, used only as an input for later days
        gap = np.isnan(flat[:, c])
        flat[gap, c] = np.interp(np.flatnonzero(gap), np.flatnonzero(~gap), flat[~gap, c])
    return grid, complete, bad


def load_temperature(path: str, days: int) -> np.ndarray:
    out = np.full((days, 24), np.nan)
    cities = json.loads(Path(path).read_text())
    first = (date.fromisoformat(cities[0]["hourly"]["time"][0][:10]) - START).days
    values = np.array(
        [
            [np.nan if v is None else v for v in c["hourly"]["temperature_2m_previous_day1"]]
            for c in cities
        ],
        float,
    )
    mean = np.tensordot(CITY_SHARE, values, axes=1).reshape(-1, 24)[: days - first]
    out[first : first + len(mean)] = mean
    return out


def main() -> None:
    grid, complete, bad = load_log(sys.argv[1])
    n = len(grid)
    temp = load_temperature(sys.argv[2], n)
    demand = grid.sum(axis=2)
    day = [START + timedelta(days=i) for i in range(n)]
    idx = [i for i in range((TRAIN_FROM - START).days, n) if complete[i]]
    pairs = [day_features(day[i], demand[i - 7 : i], temp[i - 1], temp[i]) for i in idx]
    x, level = np.array([p[0] for p in pairs]), np.array([p[1] for p in pairs])
    actual = demand[idx]
    target = (actual / level[:, None] - 1) * 10
    when = np.array([day[i] for i in idx])

    def fit(rows: np.ndarray, alpha: float, hidden: int, decay: float, count: int) -> dict:
        scale = StandardScaler().fit(x[rows])
        z = scale.transform(x[rows])
        lin = Ridge(alpha).fit(z, target[rows])
        nets = []
        for seed in range(count):
            m = MLPRegressor(
                hidden_layer_sizes=(hidden,),
                alpha=decay,
                learning_rate_init=2e-3,
                max_iter=250,
                early_stopping=True,
                validation_fraction=0.12,
                n_iter_no_change=20,
                random_state=seed,
            ).fit(z, target[rows])
            nets.append(
                {
                    "w1": m.coefs_[0],
                    "b1": m.intercepts_[0],
                    "w2": m.coefs_[1],
                    "b2": m.intercepts_[1],
                }
            )
        return {
            "mean": scale.mean_,
            "scale": scale.scale_,
            "net_share": 0.0,
            "linear": {"w": lin.coef_.T, "b": lin.intercept_},
            "nets": nets,
        }

    def run(model: dict, rows: np.ndarray) -> np.ndarray:
        return np.array([predict(model, x[r], level[r]) for r in np.flatnonzero(rows)])

    def mape(p: np.ndarray, rows: np.ndarray) -> float:
        return float(100 * np.mean(np.abs(p - actual[rows]) / actual[rows]))

    train, valid = when < VALID_FROM, (when >= VALID_FROM) & (when < TEST_FROM)
    test, both = when >= TEST_FROM, when < TEST_FROM
    best = None
    for hidden, decay in ((16, 3.0), (32, 3.0), (32, 10.0)):
        for alpha in (30.0, 100.0, 300.0):
            m = fit(train, alpha, hidden, decay, 5)
            for share in (0.0, 0.5, 1.0):
                m["net_share"] = share
                score = mape(run(m, valid), valid)
                if best is None or score < best[0]:
                    best = (score, alpha, hidden, decay, share)
    score, alpha, hidden, decay, share = best
    print(
        f"chosen on Jul-Dec 2025: ridge {alpha}, {hidden} neurons, decay {decay}, "
        f"nets {share}: {score:.2f} %"
    )

    model = fit(both, alpha, hidden, decay, 6 if share else 0)
    model["net_share"] = share
    listed = json.loads(json.dumps(model, default=lambda a: np.round(a, 5).tolist()))
    forecast = run(listed, test)
    ti = [i for i, t in zip(idx, test, strict=True) if t]
    # The usual miss per hour: trained on 2024 only, measured over the whole of 2025.
    early, year = when < date(2025, 1, 1), (when >= date(2025, 1, 1)) & (when < TEST_FROM)
    m = fit(early, alpha, hidden, decay, 4 if share else 0)
    m["net_share"] = share
    guess = run(m, year)
    spread = (actual[year] - guess) / guess
    low, high = np.quantile(spread, [0.1, 0.9], axis=0)
    inside = (actual[test] >= forecast * (1 + low)) & (actual[test] <= forecast * (1 + high))
    error = {
        "testDays": len(ti),
        "from": day[ti[0]].isoformat(),
        "to": day[ti[-1]].isoformat(),
        "mapePct": round(mape(forecast, test), 2),
        "maeMw": round(float(np.abs(forecast - actual[test]).mean())),
        "yesterdayMapePct": round(mape(demand[[i - 1 for i in ti]], test), 2),
        "lastWeekMapePct": round(mape(demand[[i - 7 for i in ti]], test), 2),
        "peakErrorMw": round(float(np.abs(forecast.max(1) - actual[test].max(1)).mean())),
        "bandCoveragePct": round(float(100 * inside.mean()), 1),
    }
    print(error)
    listed.update(
        band={"low": np.round(low, 4).tolist(), "high": np.round(high, 4).tolist()},
        trainedOn={"from": TRAIN_FROM.isoformat(), "to": "2025-12-31", "days": int(both.sum())},
        chosen={"on": "2025-07-01 to 2025-12-31", "mapePct": round(score, 2)},
        test=error,
    )
    data = ROOT / "app" / "data"
    (data / "demand_model.json").write_text(
        json.dumps(listed, separators=(",", ":")), encoding="utf8"
    )
    first = (TEST_FROM - START).days - 8
    (data / "grid_log.json").write_text(
        json.dumps(
            {
                "source": "Power Grid Bangladesh PLC, hourly generation log",
                "url": "https://erp.powergrid.gov.bd/web/generations/view_generations",
                "columns": [*COLS, "imports", "shed"],
                "start": day[first].isoformat(),
                "badRowsRemoved": bad,
                "complete": [int(c) for c in complete[first:]],
                "temperature": np.round(temp[first:], 1).tolist(),
                "hours": np.round(grid[first:]).astype(int).tolist(),
            },
            separators=(",", ":"),
        ),
        encoding="utf8",
    )
    for name in ("demand_model.json", "grid_log.json"):
        print(name, (data / name).stat().st_size // 1024, "KB")


if __name__ == "__main__":
    main()
