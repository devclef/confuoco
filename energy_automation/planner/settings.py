"""Planner settings: defaults, JSON loader and InfluxDB environment."""
import dataclasses
import json
import os
import re
from dataclasses import dataclass
from typing import Mapping, Optional, Tuple

DEFAULT_INFLUX_URL = "http://influxdb.influxdb.svc.cluster.local:8086"


@dataclass(frozen=True)
class RoomRule:
    """A room's setpoint at home, asleep and away. Each is (level, offset)
    with level "Home", "Away" or "Sleep", or (None, temperature)."""
    room: str
    home: Tuple[Optional[str], float]
    sleep: Tuple[Optional[str], float]
    away: Tuple[Optional[str], float]


def _rules(rooms, home, sleep, away):
    return [RoomRule(r, home, sleep, away) for r in rooms]


# The default setpoint rules. The gym has no rule.
DEFAULT_ROOM_SETPOINTS: Tuple[RoomRule, ...] = tuple(sorted(
    _rules(("family_room", "dining_room", "office", "kitchen",
            "living_room"),
           ("Sleep", 1.5), ("Sleep", 0.5), ("Away", 0.0))
    + _rules(("den", "hobby_room", "laundry_room", "stairway_bottom"),
             ("Sleep", -1.5), ("Sleep", -2.0), ("Away", 0.0))
    + _rules(("master_bedroom",), ("Sleep", 1.5), (None, 18.0), ("Away", 0.0))
    + _rules(("guest_room",), (None, 19.0), (None, 20.5), ("Away", 0.0)),
    key=lambda r: r.room))


@dataclass(frozen=True)
class Settings:
    mode: str = "shadow"
    timezone: str = "Europe/Stockholm"
    capacity_kwh_per_k: float = 1.9
    tank_min_c: float = 34.0
    tank_max_c: float = 59.0
    bottom_offset_c: float = 10.0
    reserve_kwh: float = 5.0
    heater_kw: float = 10.5
    min_heater_kw: float = 4.0
    max_house_kw: Optional[float] = None
    start_penalty_sek: float = 0.05
    reserve_penalty_sek_per_kwh: float = 1.0
    energy_step_kwh: float = 0.25
    load_history_days: int = 3
    load_safety_factor: float = 1.1
    default_load_kw: float = 2.0
    sensor_max_age_minutes: int = 30
    min_horizon_slots: int = 16
    replan_offset_seconds: int = 20
    heartbeat_file: str = "/tmp/planner-heartbeat"
    top_entity: str = "tank_top_temperature"
    bottom_entity: str = "tank_bottom_temperature"
    contactor_entities: Tuple[str, ...] = (
        "heater_1_contactor_energy",
        "heater_2_contactor_energy",
    )
    contactor_on_kwh: float = 0.00003
    import_entity: str = "grid_energy_import"
    load_model: str = "hourly"
    fit_history_days: int = 28
    outdoor_entity: str = "outdoor_temperature"
    outdoor_max_age_hours: int = 12
    outdoor_fallback_entity: str = "weather_home"
    outdoor_fallback_field: str = "temperature"
    outdoor_fallback_offset_c: float = 1.2
    house_state: bool = False
    rooms: Tuple[str, ...] = (
        "family_room", "dining_room", "den", "guest_room", "gym",
        "office", "kitchen", "laundry_room", "master_bedroom",
    )
    room_temp_entities: Tuple[Tuple[str, str], ...] = (
        ("guest_room", "guest_room_temperature"),
        ("laundry_room", "laundry_room_temperature"),
    )
    room_max_age_hours: int = 8
    hot_water_entity: str = "hot_water_outlet_temperature"
    hot_water_rise_k: float = 4.0
    setpoint_mode: str = "off"
    home_levels_c: Tuple[float, ...] = (17.5, 18.0, 18.0, 18.5, 18.5)
    away_levels_c: Tuple[float, ...] = (17.0, 17.0, 17.5)
    sleep_levels_c: Tuple[float, ...] = (17.0, 17.5, 18.0, 18.5)
    setpoint_min_c: float = 5.0
    setpoint_max_c: float = 23.0
    room_setpoints: Tuple[RoomRule, ...] = DEFAULT_ROOM_SETPOINTS


# key -> (low, high, low_exclusive); a None bound is open. reserve_kwh's upper
# bound, usable_kwh, depends on other keys and is checked in _cross.
_NUM = {
    "capacity_kwh_per_k": (0, None, True),
    "tank_min_c": (None, None, False),
    "tank_max_c": (None, None, False),
    "bottom_offset_c": (0, None, False),
    "reserve_kwh": (0, None, False),
    "heater_kw": (0, None, True),
    "min_heater_kw": (0, None, False),
    "max_house_kw": (0, None, True),
    "start_penalty_sek": (0, None, False),
    "reserve_penalty_sek_per_kwh": (0, None, True),
    "energy_step_kwh": (0, None, True),
    "load_safety_factor": (0.5, 3, False),
    "default_load_kw": (0, None, False),
    "contactor_on_kwh": (0, None, True),
    "outdoor_fallback_offset_c": (-10, 10, False),
    "hot_water_rise_k": (0, None, True),
    # setpoint_min_c <= setpoint_max_c is checked in _cross.
    "setpoint_min_c": (5, 25, False),
    "setpoint_max_c": (5, 25, False),
}
_INT = {
    "load_history_days": (1, 14),
    "sensor_max_age_minutes": (1, None),
    "min_horizon_slots": (1, None),
    "replan_offset_seconds": (0, 600),
    "fit_history_days": (7, 60),
    "outdoor_max_age_hours": (1, 48),
    "room_max_age_hours": (1, 48),
}
_STR = ("timezone", "heartbeat_file", "top_entity", "bottom_entity",
        "import_entity", "outdoor_entity", "outdoor_fallback_entity",
        "outdoor_fallback_field", "hot_water_entity")
_LOAD_MODELS = ("hourly", "outdoor", "radiators")
_NAME_RE = re.compile(r"[A-Za-z0-9_]+")


def _is_name(v):
    return isinstance(v, str) and _NAME_RE.fullmatch(v) is not None


def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _is_finite(v):
    return _is_num(v) and v == v and v not in (float("inf"), float("-inf"))


_LEVELS = ("home_levels_c", "away_levels_c", "sleep_levels_c")
_LEVEL_NAMES = ("Home", "Away", "Sleep")
_RULE_KEYS = ("home", "sleep", "away")


def _levels(key, value):
    if (not isinstance(value, list) or not value
            or not all(_is_finite(v) for v in value)):
        raise ValueError(f"{key}: must be a non-empty list of numbers")
    if any(v < 5 or v > 25 for v in value):
        raise ValueError(f"{key}: every value must be within 5 to 25")
    if any(b < a for a, b in zip(value, value[1:])):
        raise ValueError(f"{key}: must never fall")
    return tuple(float(v) for v in value)


def _target(room, part, value):
    where = f"room_setpoints: {room}: {part}"
    if _is_finite(value):
        return (None, float(value))
    if isinstance(value, bool):
        raise ValueError(f"{where}: must not be a boolean")
    if not isinstance(value, list) or len(value) != 2:
        raise ValueError(f"{where}: must be a number or [level, offset]")
    name, offset = value
    if name not in _LEVEL_NAMES:
        raise ValueError(f"{where}: level must be 'Home', 'Away' or 'Sleep'")
    if isinstance(offset, bool):
        raise ValueError(f"{where}: offset must not be a boolean")
    if not _is_finite(offset):
        raise ValueError(f"{where}: offset must be a number")
    if offset < -10 or offset > 10:
        raise ValueError(f"{where}: offset must be within -10 to 10")
    return (name, float(offset))


def _room_setpoints(value):
    if not isinstance(value, dict):
        raise ValueError("room_setpoints: must be an object from room to rule")
    rules = []
    for room, rule in value.items():
        if not _is_name(room):
            raise ValueError(
                f"room_setpoints: {room}: room must be a name of letters, "
                "digits and underscores")
        if not isinstance(rule, dict):
            raise ValueError(f"room_setpoints: {room}: must be an object")
        missing = [k for k in _RULE_KEYS if k not in rule]
        extra = sorted(k for k in rule if k not in _RULE_KEYS)
        if missing or extra:
            raise ValueError(
                f"room_setpoints: {room}: must have exactly the keys home, "
                f"sleep and away (missing {missing}, extra {extra})")
        rules.append(RoomRule(room, *(_target(room, k, rule[k])
                                      for k in _RULE_KEYS)))
    return tuple(sorted(rules, key=lambda r: r.room))


def _check(key, value):
    if key == "setpoint_mode":
        if value not in ("off", "shadow", "active"):
            raise ValueError(
                "setpoint_mode: must be 'off', 'shadow' or 'active'")
        return value
    if key in _LEVELS:
        return _levels(key, value)
    if key == "room_setpoints":
        return _room_setpoints(value)
    if key == "mode":
        if value not in ("shadow", "active"):
            raise ValueError("mode: must be 'shadow' or 'active'")
        return value
    if key == "load_model":
        if value not in _LOAD_MODELS:
            raise ValueError(
                "load_model: must be 'hourly', 'outdoor' or 'radiators'")
        return value
    if key == "house_state":
        if not isinstance(value, bool):
            raise ValueError("house_state: must be true or false")
        return value
    if key == "rooms":
        if (not isinstance(value, list)
                or not all(_is_name(r) for r in value)
                or len(set(value)) != len(value)):
            raise ValueError(
                "rooms: must be a list of distinct names of letters, "
                "digits and underscores")
        return tuple(value)
    if key == "room_temp_entities":
        if (not isinstance(value, dict)
                or not all(_is_name(k) and _is_name(v)
                           for k, v in value.items())):
            raise ValueError(
                "room_temp_entities: must map room names to entity names "
                "of letters, digits and underscores")
        return tuple(sorted(value.items()))
    if key in _STR:
        if not isinstance(value, str) or not value:
            raise ValueError(f"{key}: must be a non-empty string")
        return value
    if key == "contactor_entities":
        if (not isinstance(value, (list, tuple)) or not value
                or not all(isinstance(e, str) and e for e in value)):
            raise ValueError(
                "contactor_entities: must be a non-empty list of "
                "non-empty strings")
        return tuple(value)
    if key in _INT:
        if not isinstance(value, int) or isinstance(value, bool):
            raise ValueError(f"{key}: must be an integer")
        lo, hi = _INT[key]
        if value < lo or (hi is not None and value > hi):
            raise ValueError(f"{key}: out of range")
        return value
    if key in _NUM:
        if value is None and key == "max_house_kw":
            return None
        if not _is_num(value):
            raise ValueError(f"{key}: must be a number")
        if value != value or value in (float("inf"), float("-inf")):
            raise ValueError(f"{key}: must be finite")
        lo, hi, excl = _NUM[key]
        if lo is not None and (value <= lo if excl else value < lo):
            raise ValueError(f"{key}: out of range")
        if hi is not None and value > hi:
            raise ValueError(f"{key}: out of range")
        return value
    raise ValueError(f"{key}: unknown key")


def _cross(s):
    if s.tank_max_c <= s.tank_min_c:
        raise ValueError("tank_max_c: must be greater than tank_min_c")
    if s.min_heater_kw > s.heater_kw:
        raise ValueError("min_heater_kw: must not exceed heater_kw")
    if s.setpoint_min_c > s.setpoint_max_c:
        raise ValueError("setpoint_min_c: must not exceed setpoint_max_c")
    # usable_kwh in the design (planner/tank.py): the energy between tank_min_c
    # and tank_max_c.
    usable = s.capacity_kwh_per_k * (s.tank_max_c - s.tank_min_c)
    if s.reserve_kwh > usable:
        raise ValueError(
            f"reserve_kwh: must not exceed usable_kwh ({usable:g} kWh)")


def load_settings(path: Optional[str]) -> Settings:
    """Defaults, replaced by the keys of the JSON object in `path`."""
    if path is None or not os.path.exists(path):
        return Settings()
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        raise ValueError("settings: top level must be a JSON object")
    names = {f.name for f in dataclasses.fields(Settings)}
    values = {}
    for key, value in data.items():
        if key not in names:
            raise ValueError(f"{key}: unknown key")
        values[key] = _check(key, value)
    s = dataclasses.replace(Settings(), **values)
    _cross(s)
    return s


def influx_env(environ: Mapping[str, str] = os.environ) -> Tuple[str, str, str]:
    """(url, org, token) from INFLUX_URL, INFLUX_ORG, INFLUX_TOKEN."""
    url = environ.get("INFLUX_URL") or DEFAULT_INFLUX_URL
    org = environ.get("INFLUX_ORG")
    if not org:
        raise ValueError("INFLUX_ORG is missing or empty")
    token = environ.get("INFLUX_TOKEN")
    if not token:
        raise ValueError("INFLUX_TOKEN is missing or empty")
    return url, org, token
