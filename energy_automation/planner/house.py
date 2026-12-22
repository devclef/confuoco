"""The state of the house: rooms read from the valves and the
load split into a base and hot water.

Standard library only.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Sequence

from energy_automation.planner.load import SLOT, SLOT_HOURS
from energy_automation.planner.settings import Settings
from energy_automation.planner.store import Reading, Store, line

SLOTS_PER_DAY = 96

DEMAND_MAX_AGE = timedelta(hours=24)


@dataclass(frozen=True)
class Room:
    name: str
    temp_c: float
    setpoint_c: float | None
    demand_pct: float | None


def read_rooms(store: Store, s: Settings, now: datetime) -> list[Room]:
    """The fresh rooms, in the order of `rooms`.

    A room is fresh when its valve's local temperature was found. A fresh
    override from `room_temp_entities` replaces the valve's temperature.
    """
    since = now - timedelta(hours=s.room_max_age_hours)
    local_ids = {r: f"trv_{r}_local_temperature" for r in s.rooms}
    overrides = {r: e for r, e in s.room_temp_entities if r in s.rooms}
    valve_ids = {r: f"trv_{r}" for r in s.rooms}
    demand_ids = {r: f"trv_{r}_pi_heating_demand" for r in s.rooms}

    local = store.latest_many(list(local_ids.values()), since)
    override = store.latest_many(list(overrides.values()), since)
    setpoint = store.latest_many(list(valve_ids.values()), since, field="temperature")
    demand = store.latest_many(list(demand_ids.values()), now - DEMAND_MAX_AGE)

    rooms: list[Room] = []
    for r in s.rooms:
        got = local.get(local_ids[r])
        if got is None:
            continue
        temp = got[1]
        if r in overrides and overrides[r] in override:
            temp = override[overrides[r]][1]
        sp = setpoint.get(valve_ids[r])
        dm = demand.get(demand_ids[r])
        rooms.append(Room(
            name=r, temp_c=temp,
            setpoint_c=None if sp is None else sp[1],
            demand_pct=None if dm is None else dm[1]))
    return rooms


def demand_series(store: Store, s: Settings, rooms: Sequence[str],
                  since: datetime, stop: datetime) -> list[Reading]:
    """Mean valve demand per 15-minute slot over [since, stop), oldest first.

    Each slot's value is the mean of `trv_<room>_pi_heating_demand` over the
    `rooms` that have a finite value there. Slots with no room are left out.
    """
    by_slot: dict[datetime, list[float]] = {}
    for r in rooms:
        for t, v in store.at_slots(f"trv_{r}_pi_heating_demand", since, stop):
            if (isinstance(v, (int, float)) and not isinstance(v, bool)
                    and math.isfinite(v)):
                by_slot.setdefault(t, []).append(float(v))
    return [(t, sum(vs) / len(vs)) for t, vs in sorted(by_slot.items())]


def _mean(values: Sequence[float]) -> float | None:
    return sum(values) / len(values) if values else None


def _present(fields: dict[str, float | None]) -> dict[str, float]:
    return {k: float(v) for k, v in fields.items() if v is not None}


def house_lines(rooms: Sequence[Room], outdoor_c: float | None,
                split: tuple[float, float] | None, now: datetime,
                s: Settings) -> list[str]:
    """`room_heat` per room and one `house_heat`, for bucket `energy_plan` at `now`.

    A field with no value is left out; `rooms_fresh` and `rooms_total` are
    always written.
    """
    out: list[str] = []
    deficits: list[float] = []
    demands: list[float] = []
    for room in rooms:
        deficit = None if room.setpoint_c is None else room.setpoint_c - room.temp_c
        if deficit is not None:
            deficits.append(deficit)
        if room.demand_pct is not None:
            demands.append(room.demand_pct)
        out.append(line(
            "room_heat", {"mode": s.mode, "room": room.name},
            _present({"temp_c": room.temp_c, "setpoint_c": room.setpoint_c,
                      "demand_pct": room.demand_pct, "deficit_k": deficit}),
            now))
    base_kw, hot_water = split if split is not None else (None, None)
    out.append(line(
        "house_heat", {"mode": s.mode},
        _present({"outdoor_c": outdoor_c, "demand_pct": _mean(demands),
                  "deficit_k": _mean(deficits), "rooms_fresh": len(rooms),
                  "rooms_total": len(s.rooms), "base_load_kw": base_kw,
                  "hot_water_kwh_day": hot_water}),
        now))
    return out


def split_load(observed: Sequence[Reading], hot_water: Sequence[Reading],
               s: Settings) -> tuple[float, float] | None:
    """(base kW, hot water kWh per day), or None.

    The rise of slot t is hw[t + SLOT] - hw[t]. t is an event slot when the
    rise of t or of t - SLOT is at least `hot_water_rise_k`. An observed slot
    whose own rise is unknown is left out. None when no slot, or no slot
    outside an event, is left.
    """
    hw = {t: float(v) for t, v in hot_water
          if isinstance(v, (int, float)) and not isinstance(v, bool)
          and math.isfinite(v)}

    def rise(t: datetime) -> float | None:
        a, b = hw.get(t), hw.get(t + SLOT)
        return None if a is None or b is None else b - a

    base: list[float] = []
    events: list[float] = []
    for t, kw in observed:
        own = rise(t)
        if own is None:
            continue
        before = rise(t - SLOT)
        if own >= s.hot_water_rise_k or (before is not None
                                         and before >= s.hot_water_rise_k):
            events.append(kw)
        else:
            base.append(kw)
    if not base:
        return None
    base_kw = sum(base) / len(base)
    used = len(base) + len(events)
    energy = sum((kw - base_kw) * SLOT_HOURS for kw in events)
    return base_kw, max(0.0, energy * SLOTS_PER_DAY / used)
