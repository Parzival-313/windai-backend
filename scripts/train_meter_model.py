"""Teach the site forecast on real meters and test it on meters it has never seen.

    python scripts/train_meter_model.py <folder>

The folder holds two open data sets (both CC BY 4.0, UCI Machine Learning Repository):
- electricityloaddiagrams20112014.zip as pt.zip: 370 customers in Portugal. Only 2011 is used, so
  the first 40 MB are enough; customers without a full year are left out.
- steel industry energy consumption.zip as steel.zip: a steel factory in Gwangyang, Korea, 2018.
Needs scikit-learn (not part of the app). Writes app/data/meter_model.json and
app/data/example_meter.json. The app itself only needs numpy.
"""

import json
import struct
import sys
import zipfile
import zlib
from datetime import date
from pathlib import Path

import numpy as np
from sklearn.ensemble import HistGradientBoostingRegressor

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.physics import meter as m  # noqa: E402

DATA = Path(__file__).resolve().parents[1] / "app" / "data"
DEAR = np.isin(np.arange(24), range(17, 23))
FULL = np.isin(np.arange(24), (23, 0, 1, 2))  # the country is short of power
PRICE = np.where(DEAR, 16.06, 11.56)  # factory, 11 kV


def portugal(path: Path) -> np.ndarray:
    raw = path.read_bytes()
    name, extra = struct.unpack("<HH", raw[26:30])
    text = zlib.decompressobj(-15).decompress(raw[30 + name + extra :])
    rows = text.split(b"\n")[1 : 1 + 365 * 96]
    kw = np.array([np.array(r.replace(b",", b".").split(b";")[1:], float) for r in rows])
    use = kw.reshape(-1, 4, kw.shape[1]).mean(axis=1).reshape(365, 24, -1).transpose(2, 0, 1)
    full = (use.sum(axis=2) > 0).all(axis=1) & ((use == 0).mean(axis=(1, 2)) < 0.02)
    return use[full]


def steel(path: Path) -> np.ndarray:
    text = zipfile.ZipFile(path).read("Steel_industry_data.csv").decode("utf-8-sig")
    kwh = np.array([float(x.split(",")[1]) for x in text.splitlines()[1:]])
    return kwh.reshape(365, 24, 4).sum(axis=2)


def as_json(model: HistGradientBoostingRegressor) -> dict:
    out: dict = {"base": float(np.ravel(model._baseline_prediction)[0]), "root": []}
    out |= {k: [] for k in ("feature", "at", "left", "right", "value")}
    for (tree,) in model._predictors:
        first = len(out["feature"])
        out["root"].append(first)
        for node in tree.nodes:
            here, leaf = len(out["feature"]), bool(node["is_leaf"])
            out["feature"].append(0 if leaf else int(node["feature_idx"]))
            out["at"].append(0 if leaf else float(f"{node['num_threshold']:.9g}"))
            out["left"].append(here if leaf else first + int(node["left"]))
            out["right"].append(here if leaf else first + int(node["right"]))
            out["value"].append(float(f"{node['value']:.4g}") if leaf else 0)
    return out


def test(model: dict, use: np.ndarray, start: date) -> dict:
    """One site, one year: how far each forecast missed, and what plans made with it saved."""
    made, real = m.forecasts(model, use, start), use[m.HISTORY :]
    picks = m.best_so_far(made, real)
    made["chosen"] = np.array([made[p][t] for t, p in enumerate(picks)])
    n, out = len(real), {}
    out["missPct"] = {k: 100 * np.abs(v[:n] - real).sum() / real.sum() for k, v in made.items()}
    out["meanKw"] = float(use.mean())
    for share in (0.1, 0.3):
        rules = m.Rules(share, DEAR, FULL)
        for way in ("chosen", "yesterday"):
            r = m.replay(use, made, [way] * (n + 1), PRICE, rules)
            out[f"{way}{round(100 * share)}"] = {
                "savedPct": 100 * r["saved"] / r["bill"],
                "savedMonthBdt": r["saved"] / n * 30.4,
                "daysAbove": r["daysAbove"],
                "movedMostKw": r["movedMostKw"],
            }
    return out


def main(folder: Path) -> None:
    sites, factory = portugal(folder / "pt.zip"), steel(folder / "steel.zip")
    order = np.random.RandomState(7).permutation(len(sites))
    taught, unseen = order[:110], order[110:]
    start = date(2011, 1, 1)
    xs, ys = [], []
    for site in sites[taught]:
        for i in range(m.HISTORY, 365, 2):
            x, level = m.features(site[i - m.HISTORY : i], date.fromordinal(start.toordinal() + i))
            xs.append(x)
            ys.append(site[i] / level)
    learner = HistGradientBoostingRegressor(
        loss="absolute_error", max_iter=150, max_leaf_nodes=12, learning_rate=0.1,
        min_samples_leaf=300, l2_regularization=1, random_state=1,
    ).fit(np.concatenate(xs), np.concatenate(ys))  # fmt: skip
    model = as_json(learner)
    results = [test(model, sites[i], start) for i in unseen]
    ways = (*m.WAYS, "chosen")
    simple_best = [min(r["missPct"][w] for w in m.SIMPLE) for r in results]

    def middle(key: str, what: str) -> float:
        return round(float(np.median([r[key][what] for r in results])), 2)

    tested = {
        "taught": len(taught),
        "unseen": len(unseen),
        "daysEach": 365 - m.HISTORY,
        "missPct": {w: round(float(np.mean([r["missPct"][w] for r in results])), 1) for w in ways},
        "aiBestOn": sum(
            bool(r["missPct"]["ai"] < b) for r, b in zip(results, simple_best, strict=True)
        ),
        "medianKw": round(float(np.median([r["meanKw"] for r in results]))),
        **{
            key: {
                "savedPct": middle(key, "savedPct"),
                "savedMonthBdt": round(middle(key, "savedMonthBdt")),
                "movedMostKw": middle(key, "movedMostKw"),
                "daysAbovePerYear": round(
                    float(np.mean([r[key]["daysAbove"] for r in results])) * 365 / 337, 1
                ),
            }
            for key in ("chosen10", "chosen30", "yesterday10", "yesterday30")
        },
    }
    # The example is the middle site of the unseen ones, by what it saves: not the best one.
    middle_one = int(
        np.argsort([r["chosen10"]["savedMonthBdt"] for r in results])[len(results) // 2]
    )
    business = sites[unseen[middle_one]]
    tested["exampleKw"] = round(results[middle_one]["meanKw"])
    factory_test = test(model, factory, date(2018, 1, 1))
    tested["factoryMissPct"] = {k: round(v, 1) for k, v in factory_test["missPct"].items()}
    write = {"separators": (",", ":")}
    (DATA / "meter_model.json").write_text(json.dumps({"tested": tested, **model}, **write))
    (DATA / "example_meter.json").write_text(
        json.dumps(
            {
                "business": {"start": "2011-01-01", "kwh": business.round(1).tolist()},
                "steel": {"start": "2018-01-01", "kwh": factory.round(1).tolist()},
            },
            **write,
        )
    )
    print(json.dumps(tested, indent=1))


if __name__ == "__main__":
    main(Path(sys.argv[1]))
