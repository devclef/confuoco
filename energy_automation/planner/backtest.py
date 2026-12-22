"""Replay the planner over stored history. Standard library only.

Read-only: `backtest` never calls `store.write`.
"""
from __future__ import annotations

from bisect import bisect_left
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from energy_automation.planner import loadmodel
from energy_automation.planner.house import demand_series
from energy_automation.planner.load import (
    hourly_profile, forecast, observed_load, off_slots)
from energy_automation.planner.optimize import plan as make_plan, simulate
from energy_automation.planner.outdoor import trailing_mean
from energy_automation.planner.prices import SLOT, slot_start, to_slots
from energy_automation.planner.settings import Settings
from energy_automation.planner.store import Reading, Store
from energy_automation.planner.tank import tank_energy

HOUR_SLOTS = 4
FILL_DAYS = 3
PRICE_REACH = timedelta(days=3)  # prices are read this far past `end`
PRICES_KNOWN_HOUR = 13           # local hour when the next day's prices appear


@dataclass(frozen=True)
class Result:
    name: str             # "planner" or "legacy"
    kwh: float
    cost_sek: float
    starts: int
    below_reserve_kwh_slots: float


class _Total:
    def __init__(self) -> None:
        self.kwh = 0.0
        self.cost = 0.0
        self.starts = 0
        self.below = 0.0

    def add(self, p) -> None:
        self.kwh += sum(x.expected_kwh for x in p.slots)
        self.cost += p.cost_sek
        self.starts += p.starts
        self.below += p.below_reserve_kwh_slots

    def result(self, name: str) -> Result:
        return Result(name, self.kwh, self.cost, self.starts, self.below)


def _mean_tank(top: list[Reading], bottom: list[Reading]) -> list[Reading]:
    b = dict(bottom)
    return [(t, (v + b[t]) / 2) for t, v in top if t in b]


def _last_at(series: list[Reading], t: datetime) -> Reading | None:
    rows = [r for r in series if r[0] <= t]
    return max(rows, key=lambda r: r[0]) if rows else None


def _before(series: list[Reading], t: datetime) -> list[Reading]:
    """The readings of a time-sorted series with time < t."""
    return series[:bisect_left([r[0] for r in series], t)]


class _Weather:
    """The `outdoor` or `radiators` forecast in step 4.

    Fits on the observed slots before t - SLOT, at the first plan of each
    local day, and reuses that model for the rest of the day.
    """

    def __init__(self, observed: list[Reading], outdoor: list[Reading],
                 demand: list[Reading] | None, s: Settings) -> None:
        self.observed = sorted(observed, key=lambda r: r[0])
        self.outdoor = sorted(outdoor, key=lambda r: r[0])
        self.demand = (None if demand is None
                       else sorted(demand, key=lambda r: r[0]))
        self.s = s
        self.tz = ZoneInfo(s.timezone)
        self.day: date | None = None
        self.model: loadmodel.LoadModel | None = None

    def forecast(self, t: datetime,
                 starts: tuple[datetime, ...]) -> list[float] | None:
        """kW per slot from what was known at `t`, or None to use the
        hourly profile."""
        outdoor = _before(self.outdoor, t)
        demand = None if self.demand is None else _before(self.demand, t)
        day = t.astimezone(self.tz).date()
        if day != self.day:
            self.day = day
            self.model = loadmodel.fit(_before(self.observed, t - SLOT),
                                       outdoor, t, self.s, demand=demand)
        if self.model is None:
            return None
        outdoor_mean = trailing_mean(outdoor, [t])[0]
        if outdoor_mean is None:
            return None
        demand_mean = None
        if demand is not None:
            demand_mean = trailing_mean(demand, [t])[0]
            if demand_mean is None:
                return None
        return loadmodel.predict(self.model, starts, outdoor_mean, self.s,
                                 demand_mean=demand_mean)


def _planned_slots(points) -> dict[datetime, bool]:
    """Stored Planned points as {slot start: on}, by the `to_slots` rule: a
    point covers its own slot and the next slots up to the next point's slot,
    at most HOUR_SLOTS. Slots no point covers are left out; points after a gap
    still count. Two points in one slot: the later one wins."""
    by_slot: dict[datetime, bool] = {}
    for t, on in sorted(points, key=lambda p: p[0]):
        by_slot[slot_start(t)] = bool(on)
    starts = sorted(by_slot)
    out: dict[datetime, bool] = {}
    for i, a in enumerate(starts):
        stop = a + SLOT * HOUR_SLOTS
        if i + 1 < len(starts):
            stop = min(stop, starts[i + 1])
        t = a
        while t < stop:
            out[t] = by_slot[a]
            t += SLOT
    return out


def _true_load(observed: list[Reading], grid: list[datetime],
               s: Settings) -> list[float]:
    """Observed kW where observed, else the mean of the observed slots in the
    same local hour within 3 days either side, else `default_load_kw`."""
    tz = ZoneInfo(s.timezone)
    seen = dict(observed)
    by_hour: dict[tuple[date, int], list[float]] = {}
    for t, kw in observed:
        local = t.astimezone(tz)
        by_hour.setdefault((local.date(), local.hour), []).append(kw)
    out: list[float] = []
    for t in grid:
        if t in seen:
            out.append(seen[t])
            continue
        local = t.astimezone(tz)
        vals: list[float] = []
        for d in range(-FILL_DAYS, FILL_DAYS + 1):
            vals += by_hour.get((local.date() + timedelta(days=d), local.hour), [])
        out.append(sum(vals) / len(vals) if vals else s.default_load_kw)
    return out


def _cutoff(t: datetime, s: Settings) -> datetime:
    """First instant whose price is not yet known at `t`: the end of the same
    local day before 13:00 local, of the next day from 13:00."""
    tz = ZoneInfo(s.timezone)
    local = t.astimezone(tz)
    days = 1 if local.hour < PRICES_KNOWN_HOUR else 2
    end = datetime.combine(local.date() + timedelta(days=days), time(0), tz)
    return end.astimezone(timezone.utc)


def backtest(store: Store, s: Settings, start: datetime,
             end: datetime) -> list[Result]:
    """[planner, legacy] over the slots from `start` up to `end`.

    The period ends early at the first slot with no price. Where the planner
    has fewer than `min_horizon_slots` known prices it plans nothing, so the
    heater stays off for that hour.
    """
    first = slot_start(start)
    last = slot_start(end)
    since = first - timedelta(days=s.load_history_days)
    weather = s.load_model in ("outdoor", "radiators")
    # The load models fit on more history; "hourly" reads as before.
    read_since = (first - timedelta(days=max(s.fit_history_days,
                                             s.load_history_days) + 1)
                  if weather else since)

    # 1. Read once.
    price_points = store.prices(since - timedelta(hours=1), last + PRICE_REACH)
    top_all = store.at_slots(s.top_entity, read_since, last + SLOT)
    bottom_all = store.at_slots(s.bottom_entity, read_since, last + SLOT)
    counters_all = [store.at_slots(e, read_since, last + SLOT)
                    for e in s.contactor_entities]
    stored = _planned_slots(store.planned(since - timedelta(hours=1), last))
    model = None
    if weather:
        outdoor = store.at_slots(s.outdoor_entity, read_since, last + SLOT)
        demand = (demand_series(store, s, s.rooms, read_since, last + SLOT)
                  if s.load_model == "radiators" else None)
        model = _Weather(
            observed_load(_mean_tank(top_all, bottom_all),
                          off_slots(counters_all, s), s),
            outdoor, demand, s)
    # The true load and the tank start from `since` for every model.
    top = [r for r in top_all if r[0] >= since]
    bottom = [r for r in bottom_all if r[0] >= since]
    counters = [[r for r in c if r[0] >= since] for c in counters_all]

    period = [t for t, _ in to_slots(price_points, first) if t < last]
    if not period:
        raise ValueError("no prices in the period")
    price_of = dict(to_slots(price_points, first))
    prices = [price_of[t] for t in period]

    # 2. True load, for the history before `first` and the period.
    observed = observed_load(_mean_tank(top, bottom), off_slots(counters, s), s)
    grid = []
    t = slot_start(since)
    while t <= period[-1]:
        grid.append(t)
        t += SLOT
    load_by = dict(zip(grid, _true_load(observed, grid, s)))
    load = [load_by[t] for t in period]

    energy0, _ = tank_energy(_last_at(top, first), _last_at(bottom, first),
                             first, s)

    # 3. Legacy: the stored plan, a slot with no value is off.
    before = [t for t in stored if t < first]
    was_on = stored[max(before)] if before else False
    legacy = _Total()
    legacy.add(simulate(period, prices, load,
                        [stored.get(t, False) for t in period],
                        energy0, s, was_on=was_on))

    # 4. Planner: replan at every full hour.
    planner = _Total()
    energy = energy0
    on_now = was_on
    i = 0
    while i < len(period):
        t = period[i]
        n = min(HOUR_SLOTS - t.minute // 15, len(period) - i)
        cut = _cutoff(t, s)
        known = [(p, v) for p, v in price_points if p < cut]
        slots = [(p, v) for p, v in to_slots(known, t) if p < cut]
        if len(slots) >= s.min_horizon_slots:
            starts = tuple(p for p, _ in slots)
            # Only real readings known at `t`: never filled or later values.
            hist = [(p, kw) for p, kw in observed
                    if t - timedelta(days=s.load_history_days) <= p < t - SLOT]
            profile, _ = hourly_profile(hist, s)
            load_kw = None if model is None else model.forecast(t, starts)
            if load_kw is None:
                load_kw = forecast(profile, starts, s)
            result = make_plan(starts, tuple(v for _, v in slots),
                               load_kw, energy, s, was_on=on_now)
            on = [x.on for x in result.slots[:n]]
        else:
            on = [False] * n
        applied = simulate(period[i:i + n], prices[i:i + n], load[i:i + n],
                           on, energy, s, was_on=on_now)
        planner.add(applied)
        energy = applied.slots[-1].energy_kwh
        on_now = applied.slots[-1].on
        i += n
    return [planner.result("planner"), legacy.result("legacy")]
