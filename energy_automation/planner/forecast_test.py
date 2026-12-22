"""Measure the load models on stored history.

Read-only: `forecast_test` never calls `store.write`. Standard library only.
"""
from __future__ import annotations

from bisect import bisect_left
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Sequence

from energy_automation.planner.backtest import _mean_tank
from energy_automation.planner.house import demand_series
from energy_automation.planner.load import (
    SLOT, forecast, hourly_profile, observed_load, off_slots)
from energy_automation.planner.loadmodel import fit, predict
from energy_automation.planner.outdoor import trailing_mean
from energy_automation.planner.prices import slot_start
from energy_automation.planner.settings import Settings
from energy_automation.planner.store import Reading, Store

MODELS = ("hourly", "outdoor", "radiators")
HOURS = (6, 24)
MIN_OBSERVED = {6: 8, 24: 24}
STEP = timedelta(hours=6)


@dataclass(frozen=True)
class Score:
    model: str            # "hourly" | "outdoor" | "radiators"
    hours: int            # 6 | 24
    n: int
    mae_kw: float
    bias_kw: float        # forecast minus observed


@dataclass(frozen=True)
class _Data:
    observed: list[Reading]     # sorted by time
    outdoor: list[Reading]      # sorted by time
    demand: list[Reading]       # sorted by time


def _sorted(series: Sequence[Reading]) -> list[Reading]:
    return sorted(series, key=lambda r: r[0])


def _before(series: list[Reading], t: datetime) -> list[Reading]:
    """The readings of a time-sorted series with time < t."""
    return series[:bisect_left([r[0] for r in series], t)]


def _read(store: Store, s: Settings, since: datetime, stop: datetime) -> _Data:
    """Read every input once, over [since, stop)."""
    top = store.at_slots(s.top_entity, since, stop)
    bottom = store.at_slots(s.bottom_entity, since, stop)
    counters = [store.at_slots(e, since, stop) for e in s.contactor_entities]
    outdoor = store.at_slots(s.outdoor_entity, since, stop)
    demand = demand_series(store, s, s.rooms, since, stop)
    observed = observed_load(_mean_tank(top, bottom), off_slots(counters, s), s)
    return _Data(_sorted(observed), _sorted(outdoor), _sorted(demand))


def _forecasts(d: _Data, t: datetime, s: Settings,
               slots: Sequence[datetime]) -> dict[str, list[float]] | None:
    """Each model's kW for `slots` from what was known at `t`, or None when
    any model cannot be fitted. Observed slots are those before t - SLOT
   ; outdoor and demand readings those before t."""
    observed = _before(d.observed, t - SLOT)
    outdoor = _before(d.outdoor, t)
    demand = _before(d.demand, t)

    hist = [(p, kw) for p, kw in observed
            if p >= t - timedelta(days=s.load_history_days)]
    profile, note = hourly_profile(hist, s)
    if note is not None:
        return None
    outdoor_mean = trailing_mean(outdoor, [t])[0]
    demand_mean = trailing_mean(demand, [t])[0]
    if outdoor_mean is None or demand_mean is None:
        return None
    weather = fit(observed, outdoor, t, s)
    radiators = fit(observed, outdoor, t, s, demand=demand)
    if weather is None or radiators is None:
        return None
    return {
        "hourly": forecast(profile, slots, s),
        "outdoor": predict(weather, slots, outdoor_mean, s),
        "radiators": predict(radiators, slots, outdoor_mean, s,
                             demand_mean=demand_mean),
    }


def forecast_test(store: Store, s: Settings, start: datetime,
                  end: datetime) -> list[Score]:
    """Scores of each model's mean load forecast over the next 6 and 24 hours,
    from an origin every six hours from `start` while origin + 24 h <= `end`.

    An origin counts only when every model could be fitted and both windows
    have enough observed slots, so all models share the same origins. Order:
    hourly, outdoor, radiators, each with 6 then 24 hours. Empty when no
    origin counts.
    """
    first = slot_start(start)
    days = max(s.fit_history_days, s.load_history_days) + 1
    d = _read(store, s, first - timedelta(days=days), end)
    seen = dict(d.observed)

    errors: dict[tuple[str, int], list[float]] = {
        (m, h): [] for m in MODELS for h in HOURS}
    t = first
    while t + timedelta(hours=24) <= end:
        windows: dict[int, list[datetime]] = {}
        for h in HOURS:
            grid = [t + SLOT * i for i in range(h * 4)]
            windows[h] = [p for p in grid if p in seen]
        if all(len(windows[h]) >= MIN_OBSERVED[h] for h in HOURS):
            got = _forecasts(d, t, s, windows[24])
            if got is not None:
                for h in HOURS:
                    k = len(windows[h])  # the first k slots of the 24 h window
                    obs = sum(seen[p] for p in windows[h]) / k
                    for m in MODELS:
                        errors[(m, h)].append(sum(got[m][:k]) / k - obs)
        t += STEP

    if not errors[(MODELS[0], HOURS[0])]:
        return []
    out: list[Score] = []
    for m in MODELS:
        for h in HOURS:
            e = errors[(m, h)]
            out.append(Score(m, h, len(e), sum(abs(x) for x in e) / len(e),
                             sum(e) / len(e)))
    return out
