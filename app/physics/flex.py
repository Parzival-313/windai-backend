"""Demand response: move flexible electricity use to better hours of the same day. Pure numpy.

The plan makes the day's load on fuel plants as even as possible (least sum of squares), while
each flexible load keeps its full daily energy, its allowed hours and its power limit. Loads are
filled one after the other, like water finding its level, until nothing changes: the problem is
convex and the limits of the loads are separate, so this reaches the best plan, not just a good one.

`check` is a second, independent look at a finished plan. Nothing is shown unless it passes.
"""

from dataclasses import dataclass, field

import numpy as np

HOURS = 24
TOLERANCE_MW = 0.5


@dataclass(frozen=True, eq=False)
class FlexLoad:
    """A group of users who can choose their hour. `usual` is what they use now, MW per hour."""

    key: str
    usual: np.ndarray
    allowed: np.ndarray  # bool per hour
    limit_mw: float  # the most they can draw at once


@dataclass
class Plan:
    loads: dict[str, np.ndarray]  # new use per load, MW per hour
    change: np.ndarray  # total change per hour, MW (negative = less use)
    share_used: float  # 1.0 = the full plan; lower when a grid limit held it back
    held: list[str] = field(default_factory=list)  # left as usual: too few free hours
    problems: list[str] = field(default_factory=list)


def _fill(base: np.ndarray, energy: float, cap: np.ndarray) -> np.ndarray:
    """Spread `energy` over the hours so that base + fill is as level as the caps allow."""
    if energy <= 0:
        return np.zeros(HOURS)
    low, high = float(base.min()), float((base + cap).max())
    for _ in range(60):
        level = (low + high) / 2
        if np.clip(level - base, 0, cap).sum() < energy:
            low = level
        else:
            high = level
    return np.clip(high - base, 0, cap)


def optimise(
    net_load: np.ndarray,
    loads: list[FlexLoad],
    *,
    max_added_mw: float,
    blocked: np.ndarray | None = None,
    without_wind: np.ndarray | None = None,
    rounds: int = 200,
) -> Plan:
    """`net_load` is the expected demand minus sun and wind, with the usual flexible use inside.

    `blocked`: hours in which the grid operator allows no extra load. `without_wind`: the same
    day if the new wind farms stop; the plan must not make a higher peak then either.
    """
    if max_added_mw <= 0:  # the control room pressed stop: exactly nothing moves
        usual = {x.key: x.usual.copy() for x in loads}
        return Plan(usual, np.zeros(HOURS), 0.0, [x.key for x in loads])
    everyone = loads
    closed = np.zeros(HOURS, bool) if blocked is None else blocked

    def cap_of(x: FlexLoad) -> np.ndarray:
        cap = np.where(x.allowed, x.limit_mw, 0.0)
        return np.where(closed, np.minimum(cap, x.usual), cap)

    # A load whose free hours cannot hold its energy keeps its usual hours: nobody goes without.
    loads = [x for x in everyone if cap_of(x).sum() >= x.usual.sum() - TOLERANCE_MW]
    held = [x.key for x in everyone if x not in loads]
    rules = {"max_added_mw": max_added_mw, "blocked": blocked, "without_wind": without_wind}
    use = {x.key: x.usual.copy() for x in loads}
    rigid = net_load - sum((x.usual for x in loads), np.zeros(HOURS))
    for _ in range(rounds):
        moved = 0.0
        for x in loads:
            others = rigid + sum((use[k] for k in use if k != x.key), np.zeros(HOURS))
            new = _fill(others, float(x.usual.sum()), cap_of(x))
            moved = max(moved, float(np.abs(new - use[x.key]).max()))
            use[x.key] = new
        if moved < 0.01:
            break

    # The usual day meets every grid limit, so a smaller part of the plan always does too.
    def part(share: float) -> dict[str, np.ndarray]:
        return {x.key: x.usual + share * (use[x.key] - x.usual) for x in loads}

    share = 1.0
    if check(net_load, loads, part(1.0), load_limits=False, **rules):
        low, high = 0.0, 1.0
        for _ in range(30):
            share = (low + high) / 2
            if check(net_load, loads, part(share), load_limits=False, **rules):
                high = share
            else:
                low = share
        share = low
    final = part(share)
    change = sum((final[x.key] - x.usual for x in loads), np.zeros(HOURS))
    problems = check(net_load, loads, final, load_limits=share == 1.0, **rules)
    final |= {x.key: x.usual.copy() for x in everyone if x.key in held}
    return Plan(final, change, share, held, problems)


def check(
    net_load: np.ndarray,
    loads: list[FlexLoad],
    use: dict[str, np.ndarray],
    *,
    max_added_mw: float,
    load_limits: bool = True,
    blocked: np.ndarray | None = None,
    without_wind: np.ndarray | None = None,
) -> list[str]:
    """Every rule the plan breaks, in plain words. Empty = safe to show."""
    found: list[str] = []
    change = np.zeros(HOURS)
    for x in loads:
        new = use[x.key]
        change += new - x.usual
        if not np.isfinite(new).all() or (new < -TOLERANCE_MW).any():
            found.append(f"{x.key}: impossible power value")
        if abs(new.sum() - x.usual.sum()) > TOLERANCE_MW * HOURS:
            found.append(f"{x.key}: does not get its full energy")
        # Also in a plan that was made smaller: a group may keep its usual use, never get more of
        # it in an hour that is not its own, or above its limit.
        most = np.where(x.allowed, np.maximum(x.limit_mw, x.usual), x.usual)
        if (new > most + TOLERANCE_MW).any():
            found.append(f"{x.key}: gets extra power outside its hours or above its limit")
        if load_limits:
            if (new > x.limit_mw + TOLERANCE_MW).any():
                found.append(f"{x.key}: above its power limit")
            if (new[~x.allowed] > TOLERANCE_MW).any():
                found.append(f"{x.key}: runs outside its allowed hours")
    after = net_load + change
    if after.max() > net_load.max() + TOLERANCE_MW:
        found.append("a new, higher peak")
    if without_wind is not None and (
        (without_wind + change).max() > without_wind.max() + TOLERANCE_MW
    ):
        found.append("a higher peak if the new wind farms stop")
    if change.max() > max_added_mw + TOLERANCE_MW:
        found.append("too much load added in one hour")
    if blocked is not None and (change[blocked] > TOLERANCE_MW).any():
        found.append("load added in an hour the operator has blocked")
    ramp = np.abs(np.diff(net_load)).max()
    if np.abs(np.diff(after)).max() > ramp + TOLERANCE_MW:
        found.append("a steeper hourly change than the grid has that day")
    return found


@dataclass(frozen=True)
class Fuel:
    oil_bdt: float  # fuel cost per kWh
    coal_bdt: float
    gas_bdt: float
    oil_kg: float  # CO2 per kWh
    coal_kg: float
    gas_kg: float


def score(
    change: np.ndarray,
    *,
    oil: np.ndarray,
    coal: np.ndarray,
    gas: np.ndarray,
    shed: np.ndarray,
    fuel: Fuel,
    spare_oil: bool = True,
) -> dict[str, float]:
    """What the plan would have changed on a day that really happened, hour by hour (MWh, BDT, t).

    Less use first ends load shedding, then replaces oil, never below the day's lowest oil use
    (plants that must run). Extra use is met by coal and gas plants only up to what they really
    produced at some hour of the same day; the rest is charged as oil. In an hour with load
    shedding there is no cheap power to spare, so extra use is charged as oil, and anything above
    the day's highest oil output is counted as more shedding. That oil plants could give more in
    such an hour is an assumption: with `spare_oil=False` they cannot, and every unit of use that
    is moved into an hour with load shedding is cut off there.
    """
    less, more = np.maximum(-change, 0), np.maximum(change, 0)
    relieved = np.minimum(less, shed)
    oil_down = np.minimum(less - relieved, oil - oil.min())
    other_down = less - relieved - oil_down  # no oil left to replace: gas is turned down
    short = np.where(shed > 0, more, 0.0)
    oil_short = np.minimum(short, oil.max() - oil) if spare_oil else np.zeros(len(short))
    cut_off = short - oil_short
    rest = more - short
    coal_up = np.minimum(rest, coal.max() - coal)
    gas_up = np.minimum(rest - coal_up, gas.max() - gas)
    oil_up = rest - coal_up - gas_up + oil_short
    kwh = 1000.0
    bdt = kwh * (
        (oil_down.sum() - oil_up.sum()) * fuel.oil_bdt
        - coal_up.sum() * fuel.coal_bdt
        - (gas_up.sum() - other_down.sum()) * fuel.gas_bdt
    )
    co2 = (
        (oil_down.sum() - oil_up.sum()) * fuel.oil_kg
        - coal_up.sum() * fuel.coal_kg
        - (gas_up.sum() - other_down.sum()) * fuel.gas_kg
    )  # MWh x kg/kWh = tonnes
    return {
        "movedMwh": float(less.sum()),
        "oilAvoidedMwh": float(oil_down.sum() - oil_up.sum()),
        "outageAvoidedMwh": float(relieved.sum() - cut_off.sum()),
        "coalAddedMwh": float(coal_up.sum()),
        "gasAddedMwh": float(gas_up.sum() - other_down.sum()),
        "fuelSavedBdt": float(bdt),
        "co2AvoidedT": float(co2),
    }
