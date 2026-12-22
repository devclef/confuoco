"""The tank's state: usable energy and energy read from its sensors."""
from __future__ import annotations

from datetime import datetime, timedelta

from energy_automation.planner.settings import Settings
from energy_automation.planner.store import Reading


def usable_kwh(s: Settings) -> float:
    return s.capacity_kwh_per_k * (s.tank_max_c - s.tank_min_c)


def _fresh(reading: Reading | None, now: datetime, s: Settings) -> float | None:
    """The reading's value when it is at most sensor_max_age_minutes old."""
    if reading is None:
        return None
    if now - reading[0] > timedelta(minutes=s.sensor_max_age_minutes):
        return None
    return reading[1]


def tank_energy(top: Reading | None, bottom: Reading | None,
                now: datetime, s: Settings) -> tuple[float, str | None]:
    """(kWh, note). `Reading` is (time, value). A reading older than
    `sensor_max_age_minutes` counts as missing. No top: (0.0, "tank sensor
    stale"). No bottom: bottom = top - bottom_offset_c, note "bottom sensor
    stale". The energy is clamped to 0 .. usable_kwh."""
    top_c = _fresh(top, now, s)
    if top_c is None:
        return 0.0, "tank sensor stale"
    bottom_c = _fresh(bottom, now, s)
    note = None
    if bottom_c is None:
        bottom_c = top_c - s.bottom_offset_c
        note = "bottom sensor stale"
    mean_c = (top_c + bottom_c) / 2
    energy = s.capacity_kwh_per_k * (mean_c - s.tank_min_c)
    return min(max(energy, 0.0), usable_kwh(s)), note