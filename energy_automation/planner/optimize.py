"""Plan and simulate the heater schedule on the tank."""
import math
import statistics
from dataclasses import dataclass
from datetime import datetime
from typing import Sequence

from energy_automation.planner.settings import Settings

SLOT_HOURS = 0.25


@dataclass(frozen=True)
class SlotPlan:
    start: datetime
    on: bool
    price: float          # SEK/kWh
    load_kw: float
    expected_kwh: float   # drawn from the grid in this slot
    energy_kwh: float     # in the tank at the end of the slot


@dataclass(frozen=True)
class Plan:
    slots: tuple[SlotPlan, ...]
    cost_sek: float       # sum of expected_kwh * price
    starts: int
    below_reserve_kwh_slots: float


def salvage_price(prices: Sequence[float]) -> float:
    """0.95 * the 25th percentile (statistics.quantiles(n=4, method="inclusive")[0];
    the single value for one price)."""
    if len(prices) == 1:
        return 0.95 * prices[0]
    return 0.95 * statistics.quantiles(
        prices, n=4, method="inclusive")[0]


def _usable_kwh(s) -> float:
    """Usable tank energy between tank_min_c and tank_max_c.

    Kept here until planner/tank.py exists; both must agree.
    """
    return s.capacity_kwh_per_k * (s.tank_max_c - s.tank_min_c)


def simulate(starts: Sequence[datetime], prices: Sequence[float],
             load_kw: Sequence[float], on: Sequence[bool], energy0: float,
             s: Settings, *, heater_kw: Sequence[float] | None = None,
             was_on: bool = False) -> Plan:
    """The Plan that results from the given on/off choices.

    Same physics as `plan` but without the energy grid. `heater_kw[i]` is the
    power available in slot i (s.heater_kw when omitted); an on slot whose
    power is below s.min_heater_kw is treated as off.
    """
    if not (len(starts) == len(prices) == len(load_kw) == len(on)):
        raise ValueError(
            "starts, prices, load_kw and on must have the same length")
    if heater_kw is not None and len(heater_kw) != len(starts):
        raise ValueError("heater_kw must have one value per slot")
    if len(starts) == 0:
        raise ValueError("the horizon must not be empty")
    for price in prices:
        if not math.isfinite(price):
            raise ValueError("prices must be finite")
    for load in load_kw:
        if not math.isfinite(load):
            raise ValueError("loads must be finite")
        if load < 0:
            raise ValueError("loads must be non-negative")
    usable = _usable_kwh(s)
    energy = energy0
    previous_on = was_on
    starts_count = 0
    cost_sek = 0.0
    below_reserve = 0.0
    slots = []
    for i, start in enumerate(starts):
        power = s.heater_kw if heater_kw is None else heater_kw[i]
        slot_on = bool(on[i]) and power >= s.min_heater_kw
        load = load_kw[i] * SLOT_HOURS
        if slot_on:
            drawn = min(power * SLOT_HOURS,
                        max(0.0, usable - energy + load))
        else:
            drawn = 0.0
        energy = max(0.0, energy + drawn - load)
        if slot_on and not previous_on:
            starts_count += 1
        previous_on = slot_on
        cost_sek += drawn * prices[i]
        below_reserve += max(0.0, s.reserve_kwh - energy)
        slots.append(SlotPlan(
            start=start,
            on=slot_on,
            price=prices[i],
            load_kw=load_kw[i],
            expected_kwh=drawn,
            energy_kwh=energy,
        ))
    return Plan(
        slots=tuple(slots),
        cost_sek=cost_sek,
        starts=starts_count,
        below_reserve_kwh_slots=below_reserve,
    )


def plan(starts: Sequence[datetime], prices: Sequence[float],
         load_kw: Sequence[float], energy0: float, s: Settings, *,
         heater_kw: Sequence[float] | None = None,
         was_on: bool = False) -> Plan:
    """The cheapest Plan found by dynamic programming on a tank-energy grid.

    State is (energy level, previous slot on). Energy between levels is
    valued by linear interpolation, and the forward pass follows the exact
    energy. Cost is energy + starts + reserve penalty - salvage. Ties go
    to off. The result is built by `simulate` on the chosen choices.
    """
    n_slots = len(starts)
    if not (n_slots == len(prices) == len(load_kw)):
        raise ValueError("starts, prices and load_kw must have the same length")
    if heater_kw is not None and len(heater_kw) != n_slots:
        raise ValueError("heater_kw must have one value per slot")
    if n_slots == 0:
        raise ValueError("the horizon must not be empty")
    for price in prices:
        if not math.isfinite(price):
            raise ValueError("prices must be finite")
    for load in load_kw:
        if not math.isfinite(load):
            raise ValueError("loads must be finite")
        if load < 0:
            raise ValueError("loads must be non-negative")
    if not math.isfinite(energy0):
        raise ValueError("energy0 must be finite")

    usable = _usable_kwh(s)
    levels = max(1, round(usable / s.energy_step_kwh))
    step = usable / levels

    def at(v: list[float], energy: float) -> float:
        """Linear interpolation of the level values v at energy."""
        x = min(max(energy, 0.0), usable) / step
        k = min(levels - 1, int(math.floor(x)))
        frac = x - k
        return v[k] + (v[k + 1] - v[k]) * frac

    salvage = salvage_price(prices)
    penalty = s.reserve_penalty_sek_per_kwh
    reserve = s.reserve_kwh
    start_cost = s.start_penalty_sek
    tie = 1e-12

    def slot_costs(i: int, energy: float, v_off: list[float],
                   v_on: list[float]) -> tuple[float, float | None]:
        """Off and on cost of slot i from energy, None when on is not
        available. Each includes the value after the slot."""
        load = load_kw[i] * SLOT_HOURS
        e_off = max(0.0, energy - load)
        off = penalty * max(0.0, reserve - e_off) + at(v_off, e_off)
        power = s.heater_kw if heater_kw is None else heater_kw[i]
        if power < s.min_heater_kw:
            return off, None
        drawn = min(power * SLOT_HOURS, max(0.0, usable - energy + load))
        e_on = max(0.0, energy + drawn - load)
        on_cost = (drawn * prices[i] + penalty * max(0.0, reserve - e_on)
                   + at(v_on, e_on))
        return off, on_cost

    # values[i] = (v_off, v_on): value before slot i by the previous state.
    terminal = [-salvage * k * step for k in range(levels + 1)]
    values: list[tuple[list[float], list[float]]] = (
        [(terminal, terminal)] * (n_slots + 1))
    for i in range(n_slots - 1, -1, -1):
        v_off_next, v_on_next = values[i + 1]
        v_off, v_on = [], []
        for k in range(levels + 1):
            off, on_cost = slot_costs(i, k * step, v_off_next, v_on_next)
            if on_cost is None:
                v_off.append(off)
                v_on.append(off)
            else:
                v_off.append(min(off, on_cost + start_cost))
                v_on.append(min(off, on_cost))
        values[i] = (v_off, v_on)

    clamped = min(max(energy0, 0.0), usable)
    energy = clamped
    previous_on = was_on
    on: list[bool] = []
    for i in range(n_slots):
        off, on_cost = slot_costs(i, energy, *values[i + 1])
        slot_on = (on_cost is not None and
                   on_cost + (0.0 if previous_on else start_cost)
                   < off - tie)
        on.append(slot_on)
        load = load_kw[i] * SLOT_HOURS
        if slot_on:
            power = s.heater_kw if heater_kw is None else heater_kw[i]
            drawn = min(power * SLOT_HOURS, max(0.0, usable - energy + load))
            energy = max(0.0, energy + drawn - load)
        else:
            energy = max(0.0, energy - load)
        previous_on = slot_on
    return simulate(starts, prices, load_kw, on, clamped, s,
                    heater_kw=heater_kw, was_on=was_on)
