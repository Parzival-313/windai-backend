"""The study-area grid: every ~5 km sea cell of Bangladesh with its wind, depth and risks.

Loads `app/data/study_grid.csv` (built offline by `scripts/build_study_grid.py` from ERA5, GEBCO,
IBTrACS and the gazetted maritime boundary) once per process. Two uses:

- `cell_at` gives a site at sea its own wind instead of a reference point's (resource_service);
- `find_cells` filters and ranks the whole area for the assistant's "best site" searches.

A search only scores cells with numpy (milliseconds for all of them); the figures shown to the
user still come from the normal yield services.
"""

from __future__ import annotations

import csv
import json
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal

import numpy as np

from app.physics.aep import INTEGRAL_MAX_SPEED, INTEGRAL_STEP, STD_AIR_DENSITY
from app.physics.geo import distance_m
from app.physics.power import curve_speeds, power_kw

DATA = Path(__file__).resolve().parents[1] / "data"

Priority = Literal["balanced", "energy", "near_shore", "shallow", "fewer_cyclones"]

# Screening limits (engineering rules of thumb, not a permit check).
FIXED_BOTTOM_MAX_M = 50.0  # usual limit for foundations standing on the seabed
FLOATING_MAX_M = 1000.0
MIN_DEPTH_M = 5.0  # shallower water dries out or shifts, and vessels cannot work in it
BORDER_BUFFER_KM = 10.0
# Sundarbans World Heritage forest: its coast runs from the Indian border to about 89.9 E.
# An approximate caution zone, not the legal boundary.
SUNDARBANS = {"south": 21.3, "east": 89.9}
SUNDARBANS_WARNING = (
    "In or next to the Sundarbans, a World Heritage mangrove forest: do not build here."
)
# Nijhum Dwip marine protected area (2019, 3,188 km2, made for hilsa and dolphins). The outer
# corners as printed on the map in "Nijhum Dwip MPA for Balancing Biodiversity" (BIMRAD).
# The coast side is simplified. We have not read which uses the law allows inside.
NIJHUM_DWIP = {"south": 21.65, "north": 22.07, "west": 90.40, "east": 91.28}
NIJHUM_DWIP_WARNING = (
    "In or at the edge of the Nijhum Dwip marine protected area (fish and dolphins): "
    "ask for permission before anything else."
)
HALF_CELL = 0.025  # degrees: a square counts if any part of it lies in the area
# How much energy each priority may give up against the best cell. 5 % is about what the 2 %
# error of the wind data does to the energy, so closer results are a tie on wind alone.
TOLERANCE: dict[str, float] = {
    "balanced": 0.05,
    "energy": 0.0,
    "near_shore": 0.15,
    "shallow": 0.15,
    "fewer_cyclones": 0.15,
}
SPACING_KM = 25.0

NOT_CHECKED = (
    "Not checked: seabed soil, shipping lanes, fishing, protected areas other than the "
    "Sundarbans and Nijhum Dwip, military zones, and grid connection."
)

# Coastal places people name; approximate town or island centres (lat, lon).
PLACES: dict[str, tuple[float, float]] = {
    "Mongla": (22.47, 89.60),
    "Kuakata": (21.82, 90.12),
    "Payra": (21.99, 90.28),
    "Bhola": (22.69, 90.65),
    "Nijhum Dwip": (22.05, 91.00),
    "Hatiya": (22.40, 91.10),
    "Sandwip": (22.49, 91.45),
    "Chattogram": (22.34, 91.83),
    "Kutubdia": (21.83, 91.85),
    "Matarbari": (21.70, 91.88),
    "Moheshkhali": (21.55, 91.95),
    "Cox's Bazar": (21.43, 91.98),
    "Teknaf": (20.86, 92.30),
    "St. Martin's": (20.63, 92.33),
}
# Inland towns: a search near them looks for the closest suitable sea.
INLAND: dict[str, tuple[float, float]] = {
    "Dhaka": (23.81, 90.41),
    "Khulna": (22.82, 89.55),
    "Barishal": (22.70, 90.37),
    "Rajshahi": (24.37, 88.60),
    "Sylhet": (24.90, 91.87),
    "Rangpur": (25.74, 89.25),
    "Mymensingh": (24.75, 90.41),
    "Cumilla": (23.46, 91.18),
    "Feni": (23.02, 91.40),
    "Noakhali": (22.87, 91.10),
    "Sirajganj": (24.45, 89.70),
    "Sundarbans": (21.95, 89.40),
}
_ALIASES = {
    "chittagong": "Chattogram",
    "coxs bazar": "Cox's Bazar",
    "coxsbazar": "Cox's Bazar",
    "maheshkhali": "Moheshkhali",
    "saint martins": "St. Martin's",
    "st martin": "St. Martin's",
    "comilla": "Cumilla",
    "barisal": "Barishal",
    "sundarban": "Sundarbans",
}
_AVOIDING = re.compile(r"\b(not|except|avoid\w*|instead|besides|other than|away from)\b")


@dataclass(frozen=True)
class Grid:
    cols: dict[str, np.ndarray]
    meta: dict[str, Any]
    index: dict[tuple[int, int], int]

    def __len__(self) -> int:
        return len(self.cols["lat"])

    def row(self, i: int) -> dict[str, float]:
        return {name: float(values[i]) for name, values in self.cols.items()}


def _key(lat: float, lon: float, step: float) -> tuple[int, int]:
    return math.floor(lat / step + 1e-6), math.floor(lon / step + 1e-6)


@lru_cache(maxsize=1)
def load() -> Grid:
    meta = json.loads((DATA / "study_grid.json").read_text(encoding="utf-8"))
    with open(DATA / "study_grid.csv", newline="", encoding="utf-8") as f:
        reader = csv.reader(f)
        names = next(reader)
        table = np.array([[float(v) for v in row] for row in reader])
    cols = dict(zip(names, table.T, strict=True))
    step = meta["step_deg"]
    index = {_key(a, b, step): i for i, (a, b) in enumerate(zip(*table.T[:2], strict=True))}
    return Grid(cols, meta, index)


def cell_at(lat: float, lon: float) -> dict[str, float] | None:
    """The sea cell containing the point; None on land, in foreign waters or off the grid."""
    grid = load()
    i = grid.index.get(_key(lat, lon, grid.meta["step_deg"]))
    return None if i is None else grid.row(i)


def in_bangladesh(lat: float, lon: float) -> bool:
    """Inside the gazetted sea limits, or on land that may be Bangladesh.

    There is no land-border data, so north of the sea borders this only checks a box.
    """
    if (lat >= 21.65 and 88.0 <= lon <= 92.7 and lat <= 26.7) or (
        20.7 <= lat < 21.65 and 92.0 <= lon <= 92.4  # Cox's Bazar - Teknaf, up to the river Naf
    ):
        return True
    hit = False
    poly = load().meta["sea_polygon"]
    for (y1, x1), (y2, x2) in zip(poly, poly[1:] + poly[:1], strict=True):
        if (y1 > lat) != (y2 > lat) and lon < (x2 - x1) * (lat - y1) / (y2 - y1) + x1:
            hit = not hit
    return hit


# --- names ----------------------------------------------------------------------------------


def _norm(text: str) -> str:
    text = text.lower().replace("'", "").replace(".", "").replace("’", "")
    return " ".join(w for w in text.split() if w not in ("island", "the", "coast", "port", "city"))


def find_place(name: str) -> tuple[str, float, float] | None:
    wanted = _norm(name)
    wanted = _norm(_ALIASES.get(wanted, wanted))
    for place, (lat, lon) in {**PLACES, **INLAND}.items():
        if _norm(place) == wanted:
            return place, lat, lon
    return None


def places_in(text: str) -> set[str]:
    """The known places a question names."""
    words = f" {_norm(re.sub(r'[,?!;:()]', ' ', text))} "
    names = {_norm(p): p for p in (*PLACES, *INLAND)} | {_norm(a): p for a, p in _ALIASES.items()}
    return {place for name, place in names.items() if f" {name} " in words}


def place_in(text: str) -> str | None:
    """The one place a search is about, or None (none, several, or one to avoid)."""
    found = places_in(text)
    if len(found) != 1 or _AVOIDING.search(text.lower()):
        return None
    return found.pop()


def describe(lat: float, lon: float) -> str:
    """'38 km SW of Kutubdia'."""
    place, (p_lat, p_lon) = min(
        PLACES.items(), key=lambda p: distance_m(lat, lon, p[1][0], p[1][1])
    )
    km = distance_m(lat, lon, p_lat, p_lon) / 1000
    if km < 3:
        return place
    bearing = math.degrees(math.atan2((lon - p_lon) * math.cos(math.radians(lat)), lat - p_lat))
    compass = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")[round(bearing / 45) % 8]
    return f"{km:.0f} km {compass} of {place}"


# --- scoring and searching --------------------------------------------------------------------


@lru_cache(maxsize=32)
def _capacity_factors(
    v_in: float, v_rated: float, v_out: float, rated_kw: float, density: float
) -> np.ndarray:
    """physics_cf of every cell: the same integral as aep.mean_power_kw, for all cells at once."""

    grid = load()
    curve = SimpleNamespace(v_in=v_in, v_rated=v_rated, v_out=v_out, rated_kw=rated_kw)
    v = np.array(curve_speeds(INTEGRAL_STEP, max_speed=INTEGRAL_MAX_SPEED))[1:]  # pdf(0) = 0
    power = np.array([power_kw(curve, float(s)) for s in v])
    a = grid.cols["weibull_a"][:, None]
    k = grid.cols["weibull_k"][:, None]
    ratio = v / a
    y = power * (k / a) * ratio ** (k - 1) * np.exp(-(ratio**k))
    integral = (y.sum(1) - 0.5 * y[:, -1]) * INTEGRAL_STEP
    out = integral * (density / STD_AIR_DENSITY) / rated_kw
    out.setflags(write=False)  # shared by every caller of the cache
    return out


def capacity_factors(curve: Any, density: float) -> np.ndarray:
    return _capacity_factors(
        float(curve.v_in), float(curve.v_rated), float(curve.v_out), float(curve.rated_kw), density
    )


def distance_km(lat: float, lon: float) -> np.ndarray:
    grid = load()
    y1, y2 = math.radians(lat), np.radians(grid.cols["lat"])
    dx = np.radians(grid.cols["lon"] - lon)
    h = np.sin((y2 - y1) / 2) ** 2 + math.cos(y1) * np.cos(y2) * np.sin(dx / 2) ** 2
    return 2 * 6371.0088 * np.arcsin(np.sqrt(h))


@dataclass(frozen=True)
class Found:
    cells: list[int]  # grid rows, best first
    searched: int
    suitable: int
    excluded: dict[str, int]  # reason -> cells it alone or with others rules out


def blockers(
    *,
    max_depth_m: float,
    min_coast_km: float,
    max_coast_km: float | None,
    min_depth_m: float = MIN_DEPTH_M,
) -> dict[str, np.ndarray]:
    c = load().cols
    out = {
        f"deeper than {max_depth_m:g} m": c["depth_max_m"] > max_depth_m,
        f"shallower than {min_depth_m:g} m": c["depth_min_m"] < min_depth_m,
        f"closer than {min_coast_km:g} km to the coast": c["coast_km"] < min_coast_km,
        f"within {BORDER_BUFFER_KM:g} km of the Indian or Myanmar sea border": c["border_km"]
        < BORDER_BUFFER_KM,
        "next to the Sundarbans World Heritage forest": (c["lat"] > SUNDARBANS["south"])
        & (c["lon"] < SUNDARBANS["east"]),
    }
    if max_coast_km is not None:
        out[f"farther than {max_coast_km:g} km from the coast"] = c["coast_km"] > max_coast_km
    return out


def find_cells(
    scores: np.ndarray,
    area: np.ndarray,
    blocked: Mapping[str, np.ndarray],
    *,
    priority: Priority = "balanced",
    limit: int = 5,
    spacing_km: float = SPACING_KM,
) -> Found:
    """The best cells of `area`, at least `spacing_km` apart so that they are real alternatives.

    Cells whose score is within the priority's tolerance of the best are treated as equal on
    energy and ordered by what the priority asks for; the rest follow by energy.
    """
    c = load().cols
    ok = area.copy()
    excluded = {}
    for reason, mask in blocked.items():
        hit = int((area & mask).sum())
        if hit:
            excluded[reason] = hit
        ok &= ~mask
    rows = np.flatnonzero(ok)
    found: list[int] = []
    if len(rows):
        s = scores[rows]
        tie = s >= s.max() * (1 - TOLERANCE[priority])
        second = {
            "balanced": c["coast_km"],
            "near_shore": c["coast_km"],
            "shallow": c["depth_m"],
            "fewer_cyclones": c["cyclones"],
            "energy": np.zeros(len(c["lat"])),
        }[priority][rows]
        order = np.lexsort((-s, np.where(tie, second, 0), ~tie))
        for i in rows[order]:
            if all(
                distance_m(c["lat"][i], c["lon"][i], c["lat"][j], c["lon"][j]) >= spacing_km * 1000
                for j in found
            ):
                found.append(int(i))
                if len(found) == limit:
                    break
    return Found(found, int(area.sum()), len(rows), excluded)


def problems_at(lat: float, lon: float) -> Sequence[str]:
    """Plain warnings about building at a point (empty = nothing found by the screening)."""
    cell = cell_at(lat, lon)
    if cell is None and 21.6 <= lat <= 22.4 and 89.0 <= lon <= SUNDARBANS["east"]:
        return [SUNDARBANS_WARNING]
    if cell is None:
        if in_bangladesh(lat, lon):
            return []  # land or the shoreline: the sea checks do not apply
        return ["This point is outside Bangladesh: another country's land or waters."]
    out = []
    if cell["depth_max_m"] > FLOATING_MAX_M:
        out.append(f"The sea is about {cell['depth_m']:.0f} m deep: too deep for wind turbines.")
    elif cell["depth_max_m"] > FIXED_BOTTOM_MAX_M:
        out.append(
            f"The sea is about {cell['depth_m']:.0f} m deep: beyond about "
            f"{FIXED_BOTTOM_MAX_M:g} m floating turbines are needed, which cost much more."
        )
    elif cell["depth_min_m"] < MIN_DEPTH_M:
        out.append("Very shallow, shifting seabed (under 5 m deep in places).")
    if cell["border_km"] < BORDER_BUFFER_KM:
        out.append(f"Only {cell['border_km']:.0f} km from the Indian or Myanmar sea border.")
    if lat > SUNDARBANS["south"] and lon < SUNDARBANS["east"]:
        out.append("Next to the Sundarbans World Heritage forest: permission is unlikely.")
    area = NIJHUM_DWIP
    if (
        area["south"] - HALF_CELL < lat < area["north"] + HALF_CELL
        and area["west"] - HALF_CELL < lon < area["east"] + HALF_CELL
    ):
        out.append(NIJHUM_DWIP_WARNING)
    return out
