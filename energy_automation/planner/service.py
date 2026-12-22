"""Read the inputs, plan once and publish. Standard library only."""
from __future__ import annotations

import logging
import os
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from energy_automation.planner.load import (
    base_profile, forecast, heater_limits, hourly_profile, observed_load,
    off_slots)
from energy_automation.planner import house, loadmodel, setpoints
from energy_automation.planner.optimize import Plan, plan as make_plan
from energy_automation.planner.outdoor import outdoor_series, trailing_mean
from energy_automation.planner.prices import SLOT, slot_start, to_slots
from energy_automation.planner.settings import Settings
from energy_automation.planner.store import Reading, Store, line
from energy_automation.planner.tank import tank_energy

log = logging.getLogger(__name__)

HOUR = timedelta(hours=1)
HORIZON = timedelta(hours=72)
FELL_BACK_NOTE = "load model fell back to hourly"
NO_DEMAND_NOTE = "no radiator demand"


@dataclass(frozen=True)
class Inputs:
    starts: tuple[datetime, ...]
    prices: tuple[float, ...]
    load_kw: tuple[float, ...]
    heater_kw: tuple[float, ...] | None
    energy0: float
    was_on: bool
    notes: tuple[str, ...]


def _mean_tank(top: list[Reading], bottom: list[Reading]) -> list[Reading]:
    b = dict(bottom)
    return [(t, (v + b[t]) / 2) for t, v in top if t in b]


def read_inputs(store: Store, s: Settings, now: datetime) -> Inputs | None:
    """None when fewer than `min_horizon_slots` slots have a price."""
    start = slot_start(now)
    since = start - timedelta(days=s.load_history_days)
    slots = to_slots(store.prices(start - HOUR, start + HORIZON), start)
    if len(slots) < s.min_horizon_slots:
        return None
    notes: list[str] = []

    energy0, note = tank_energy(
        store.latest(s.top_entity, now - timedelta(hours=3)),
        store.latest(s.bottom_entity, now - timedelta(hours=3)), now, s)
    if note:
        notes.append(note)

    weather = s.load_model in ("outdoor", "radiators")
    fetch_since = since
    if weather:
        days = max(s.load_history_days, s.fit_history_days)
        fetch_since = start - timedelta(days=days)
    top = store.at_slots(s.top_entity, fetch_since, start)
    bottom = store.at_slots(s.bottom_entity, fetch_since, start)
    counters = [store.at_slots(e, fetch_since, start) for e in s.contactor_entities]
    off = off_slots(counters, s)
    observed = observed_load(_mean_tank(top, bottom), off, s)
    recent = [r for r in observed if r[0] >= since] if weather else observed
    profile, note = hourly_profile(recent, s)
    if note:
        notes.append(note)

    starts = tuple(t for t, _ in slots)
    load_kw = None
    if weather:
        series, note = outdoor_series(store, s, fetch_since - timedelta(days=1), now)
        if note is not None:
            notes.append(note)
        outdoor_mean = trailing_mean(series, [start])[0]
        model = None
        demand_mean = None
        if s.load_model == "radiators":
            # The valves' demand; else the outdoor forecast with a note.
            rooms = house.read_rooms(store, s, now)
            if rooms:
                demand = house.demand_series(
                    store, s, [r.name for r in rooms],
                    fetch_since - timedelta(days=1), start)
                demand_mean = trailing_mean(demand, [start])[0]
                if demand_mean is not None:
                    model = loadmodel.fit(observed, series, start, s,
                                          demand=demand)
            if model is None:
                demand_mean = None
                notes.append(NO_DEMAND_NOTE)
        if model is None:
            model = loadmodel.fit(observed, series, start, s)
        if model is not None and outdoor_mean is not None:
            load_kw = tuple(loadmodel.predict(model, starts, outdoor_mean, s,
                                              demand_mean=demand_mean))
        else:
            notes.append(FELL_BACK_NOTE)
    if load_kw is None:
        load_kw = tuple(forecast(profile, starts, s))
    heater_kw = None
    if s.max_house_kw is not None:
        base = base_profile(store.at_slots(s.import_entity, since, start), off, s)
        if base is None:
            notes.append("no import history")
        heater_kw = tuple(heater_limits(base, starts, s))
    planned = store.planned(start - HOUR, start)
    was_on = max(planned, key=lambda p: p[0])[1] if planned else False
    return Inputs(
        starts=starts,
        prices=tuple(p for _, p in slots),
        load_kw=load_kw,
        heater_kw=heater_kw,
        energy0=energy0,
        was_on=was_on,
        notes=tuple(notes),
    )


def publish(store: Store, plan: Plan, s: Settings, *, dry_run: bool = False) -> None:
    """Write the plan in one call. Never writes an `Emergency` field."""
    series = "water_battery" if s.mode == "active" else "water_battery_shadow"
    lines: list[str] = []
    for slot in plan.slots:
        lines.append(line(series, {"type": "bool"}, {"Planned": slot.on}, slot.start))
        lines.append(line(
            "water_battery_plan", {"mode": s.mode},
            {"expected_kwh": slot.expected_kwh, "energy_kwh": slot.energy_kwh,
             "load_kw": slot.load_kw, "price": slot.price},
            slot.start))
    if dry_run or not lines:
        return
    store.write(lines)


def _status(store: Store, s: Settings, now: datetime, *, ok: bool, message: str,
            tank_kwh: float, horizon_slots: int, cost_sek: float) -> None:
    store.write([line(
        "planner_status", {"mode": s.mode},
        {"ok": ok, "message": message, "tank_kwh": float(tank_kwh),
         "horizon_slots": float(horizon_slots), "cost_sek": float(cost_sek)},
        now)])


def _publish_house(store: Store, s: Settings, now: datetime) -> None:
    """Write `room_heat` and `house_heat` in one call."""
    rooms = house.read_rooms(store, s, now)
    start = slot_start(now)
    series, _ = outdoor_series(
        store, s, start - timedelta(hours=s.outdoor_max_age_hours), now)
    outdoor_c = max(series, key=lambda r: r[0])[1] if series else None
    since = start - timedelta(days=s.load_history_days)
    top = store.at_slots(s.top_entity, since, start)
    bottom = store.at_slots(s.bottom_entity, since, start)
    counters = [store.at_slots(e, since, start) for e in s.contactor_entities]
    observed = observed_load(_mean_tank(top, bottom), off_slots(counters, s), s)
    hot_water = store.at_slots(s.hot_water_entity, since, start)
    split = house.split_load(observed, hot_water, s)
    store.write(house.house_lines(rooms, outdoor_c, split, now, s))


def setpoint_rows(store: Store, s: Settings, now: datetime
                  ) -> list[tuple[datetime, dict[str, float]]] | None:
    """The levels for each priced slot from the current one on. The price
    range starts at the local day's first priced slot. None when the slots
    do not reach the current slot or fewer than `min_horizon_slots` lie
    from it on."""
    start = slot_start(now)
    tz = ZoneInfo(s.timezone)
    day = datetime.combine(now.astimezone(tz).date(), time(0), tz
                           ).astimezone(timezone.utc)
    points = store.prices(day - HOUR, start + HORIZON)
    slots = to_slots(points, day)
    if not slots:
        later = sorted(slot_start(t) for t, _ in points if slot_start(t) > day)
        if later:
            slots = to_slots(points, later[0])
    if not slots or slots[0][0] > start or slots[-1][0] < start:
        return None
    if sum(1 for t, _ in slots if t >= start) < s.min_horizon_slots:
        return None
    return setpoints.levels(slots, start, s)


def _publish_setpoints(store: Store, s: Settings, now: datetime,
                       dry_run: bool) -> str | None:
    """Write the levels and room setpoints in one call. A note on failure."""
    try:
        rows = setpoint_rows(store, s, now)
        if rows is None:
            return None
        lines = setpoints.setpoint_lines(rows, s)
        if not dry_run and lines:
            store.write(lines)
    except Exception:  # noqa: BLE001 - the plan must still run
        log.exception("setpoints failed")
        return "setpoints failed"
    return None


def _join(message: str, note: str | None) -> str:
    return message if note is None else f"{message}; {note}"


def run_once(store: Store, s: Settings, now: datetime, *,
             dry_run: bool = False) -> Plan | None:
    """Read, plan, publish and write one `planner_status` point.

    With `dry_run` nothing is written. No plan (too few priced slots) writes
    no plan line and returns None.
    """
    note = None
    if s.setpoint_mode != "off":
        note = _publish_setpoints(store, s, now, dry_run)
    inputs = read_inputs(store, s, now)
    if inputs is None:
        if not dry_run:
            start = slot_start(now)
            found = len(to_slots(store.prices(start - HOUR, start + HORIZON), start))
            _status(store, s, now, ok=False,
                    message=_join("prices missing", note),
                    tank_kwh=0.0, horizon_slots=found, cost_sek=0.0)
        return None
    result = make_plan(inputs.starts, inputs.prices, inputs.load_kw,
                       inputs.energy0, s, heater_kw=inputs.heater_kw,
                       was_on=inputs.was_on)
    publish(store, result, s, dry_run=dry_run)
    if not dry_run:
        stale = any("stale" in n for n in inputs.notes)
        _status(store, s, now, ok=not stale and note is None,
                message="; ".join(inputs.notes + ((note,) if note else ()))
                or "ok",
                tank_kwh=inputs.energy0, horizon_slots=len(inputs.starts),
                cost_sek=result.cost_sek)
        if s.house_state:
            try:
                _publish_house(store, s, now)
            except Exception:  # noqa: BLE001 - the plan is already written
                log.exception("house state failed")
    return result


def _touch(path: str) -> None:
    """Update the file's mtime, creating it when missing."""
    with open(path, "a"):
        os.utime(path, None)


def serve(store: Store, s: Settings, *, clock: Callable[[], datetime],
          wait: Callable[[float], bool],
          heartbeat_path: str | None = None) -> None:
    """Plan at once, then at each slot start + `replan_offset_seconds`.

    `wait(seconds)` sleeps and returns True when serve must stop. A failed
    run is logged and written as a status with ok false (that write may
    fail and is then ignored); the heartbeat (`heartbeat_path`, default
    `s.heartbeat_file`) is touched only after a plan.
    """
    heartbeat_path = s.heartbeat_file if heartbeat_path is None else heartbeat_path
    while True:
        now = clock()
        try:
            if run_once(store, s, now) is not None:
                _touch(heartbeat_path)
        except Exception as exc:  # noqa: BLE001 - serve must keep going
            log.exception("planning failed")
            try:
                _status(store, s, now, ok=False, message=type(exc).__name__,
                        tank_kwh=0.0, horizon_slots=0, cost_sek=0.0)
            except Exception:  # noqa: BLE001 - store may be unreachable
                pass
        now = clock()
        due = slot_start(now) + timedelta(seconds=s.replan_offset_seconds)
        if due <= now:
            due += SLOT
        if wait(max(0.0, (due - now).total_seconds())):
            return
