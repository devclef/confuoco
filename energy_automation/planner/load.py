"""The house's load: observe it from the tank's cooling and forecast it."""
from __future__ import annotations

import math
from datetime import datetime, timedelta
from typing import Sequence
from zoneinfo import ZoneInfo

from energy_automation.planner.settings import Settings
from energy_automation.planner.store import Reading

SLOT = timedelta(minutes=15)
SLOT_HOURS = 0.25


def _valid(v: object) -> bool:
    return (isinstance(v, (int, float)) and not isinstance(v, bool)
            and math.isfinite(v))


def _by_time(series: Sequence[Reading]) -> dict[datetime, float]:
    return {t: v for t, v in series if _valid(v)}


def off_slots(counters: Sequence[Sequence[Reading]], s: Settings) -> set[datetime]:
    """Slot starts in which every contactor was off. A slot is off for a
    contactor when its counter rose by less than `contactor_on_kwh` to the next
    slot start. A missing value at either end, or a falling counter, makes the
    slot not off."""
    if not counters:
        return set()
    maps = [_by_time(c) for c in counters]
    off: set[datetime] = set()
    for t in set().union(*maps):
        for m in maps:
            a = m.get(t)
            b = m.get(t + SLOT)
            if a is None or b is None:
                break
            rise = b - a
            if rise < 0 or rise >= s.contactor_on_kwh:
                break
        else:
            off.add(t)
    return off


def observed_load(tm: Sequence[Reading], off: set[datetime], s: Settings) -> list[Reading]:
    """(slot start, kW) for each slot t where t and t + SLOT are both off and
    `tm` has a value at t and at t + SLOT. Never negative."""
    values = _by_time(tm)
    out: list[Reading] = []
    for t in sorted(values):
        n = t + SLOT
        if t not in off or n not in off or n not in values:
            continue
        kw = (values[t] - values[n]) * s.capacity_kwh_per_k / SLOT_HOURS
        out.append((t, max(0.0, kw)))
    return out


def hourly_profile(observed: Sequence[Reading], s: Settings) -> tuple[list[float], str | None]:
    """24 kW values by local hour, each times `load_safety_factor`. An hour
    with no observation takes the mean of all observed slots. No data gives
    24 times `default_load_kw` and the note "no load history"."""
    if not observed:
        return [s.default_load_kw] * 24, "no load history"
    tz = ZoneInfo(s.timezone)
    sums = [0.0] * 24
    counts = [0] * 24
    for t, kw in observed:
        h = t.astimezone(tz).hour
        sums[h] += kw
        counts[h] += 1
    overall = sum(kw for _, kw in observed) / len(observed)
    return [
        (sums[h] / counts[h] if counts[h] else overall) * s.load_safety_factor
        for h in range(24)
    ], None


def forecast(profile: Sequence[float], slots: Sequence[datetime], s: Settings) -> list[float]:
    """kW per slot: profile[local hour of the slot]."""
    tz = ZoneInfo(s.timezone)
    return [profile[t.astimezone(tz).hour] for t in slots]


def base_profile(import_counter: Sequence[Reading], off: set[datetime], s: Settings) -> list[float] | None:
    """24 kW values by local hour: the mean of
    (counter[t + SLOT] - counter[t]) / 0.25 over off slots t with both values
    present and a rise of 0 .. 10 kWh. Hours with no slot take the largest of
    the observed hours' means. None when nothing was observed."""
    values = _by_time(import_counter)
    tz = ZoneInfo(s.timezone)
    sums = [0.0] * 24
    counts = [0] * 24
    for t in off:
        a = values.get(t)
        b = values.get(t + SLOT)
        if a is None or b is None:
            continue
        rise = b - a
        if rise < 0 or rise > 10:
            continue
        h = t.astimezone(tz).hour
        sums[h] += rise / SLOT_HOURS
        counts[h] += 1
    means = [sums[h] / counts[h] for h in range(24) if counts[h]]
    if not means:
        return None
    biggest = max(means)
    return [sums[h] / counts[h] if counts[h] else biggest for h in range(24)]


def heater_limits(base: Sequence[float] | None, slots: Sequence[datetime], s: Settings) -> list[float]:
    """Per slot: min(heater_kw, max(0, max_house_kw - base[local hour])).
    With `base` None: heater_kw for every slot."""
    if base is None or s.max_house_kw is None:
        return [s.heater_kw] * len(slots)
    tz = ZoneInfo(s.timezone)
    return [min(s.heater_kw, max(0.0, s.max_house_kw - base[t.astimezone(tz).hour]))
            for t in slots]
