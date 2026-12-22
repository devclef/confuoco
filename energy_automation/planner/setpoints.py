"""Price levels and the rooms' setpoints. Standard library only."""
from __future__ import annotations

import math
from datetime import datetime
from typing import Mapping, Sequence

from .settings import Settings
from .store import Reading, line


def level(price: float, low: float, high: float,
          temps: Sequence[float]) -> float:
    """The temperature for `price` in the range `low`..`high`. The range is
    cut into len(temps) equal parts; the cheapest part gets the last (warmest)
    temperature and the dearest part the first. A flat range gets the
    middle temperature."""
    n = len(temps)
    if high <= low:
        return temps[n // 2]
    k = math.ceil((price - low) / (high - low) * n - 1e-9) - 1
    k = min(n - 1, max(0, k))
    return temps[n - 1 - k]


def levels(prices: Sequence[Reading], start: datetime,
           s: Settings) -> list[tuple[datetime, dict[str, float]]]:
    """(slot start, {"Home", "Away", "Sleep"}) for each slot from `start` on,
    in time order. The price range comes from all `prices`, including slots
    before `start`."""
    if not prices:
        return []
    values = [p for _, p in prices]
    low, high = min(values), max(values)
    out = []
    for t, p in sorted(prices, key=lambda r: r[0]):
        if t < start:
            continue
        out.append((t, {
            "Home": level(p, low, high, s.home_levels_c),
            "Away": level(p, low, high, s.away_levels_c),
            "Sleep": level(p, low, high, s.sleep_levels_c),
        }))
    return out


def room_targets(at: Mapping[str, float],
                 s: Settings) -> dict[str, dict[str, float]]:
    """{room: {"home", "sleep", "away"}} from the level temperatures `at`.
    A rule part (level, offset) is at[level] + offset; (None, t) is t. Each
    result is clamped to setpoint_min_c..setpoint_max_c."""
    def resolve(part):
        name, value = part
        t = value if name is None else at[name] + value
        return min(s.setpoint_max_c, max(s.setpoint_min_c, t))

    return {r.room: {"home": resolve(r.home), "sleep": resolve(r.sleep),
                     "away": resolve(r.away)}
            for r in s.room_setpoints}


def setpoint_lines(rows: Sequence[tuple[datetime, Mapping[str, float]]],
                   s: Settings) -> list[str]:
    """Line-protocol lines for the levels and the rooms' setpoints. Nothing
    when setpoint_mode is "off". "shadow" writes climate_shadow, "active"
    writes climate; both write room_setpoint tagged with the mode."""
    if s.setpoint_mode == "off":
        return []
    measurement = "climate" if s.setpoint_mode == "active" else "climate_shadow"
    out = []
    for t, at in rows:
        out.append(line(measurement, {"type": "temp"},
                        {k: float(at[k]) for k in ("Home", "Away", "Sleep")},
                        t))
        for room, target in room_targets(at, s).items():
            out.append(line("room_setpoint",
                            {"mode": s.setpoint_mode, "room": room},
                            {k: float(target[k])
                             for k in ("home", "sleep", "away")},
                            t))
    return out
