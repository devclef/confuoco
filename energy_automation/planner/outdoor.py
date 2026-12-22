"""The outdoor temperature: a slot series and its trailing mean."""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Sequence

from .prices import SLOT, slot_start
from .settings import Settings
from .store import Reading, Store

FALLBACK_NOTE = "outdoor from fallback"
MISSING_NOTE = "no outdoor temperature"


def outdoor_series(store: Store, s: Settings, since: datetime,
                   now: datetime) -> tuple[list[Reading], str | None]:
    """(slot readings from `since` to slot_start(now), note).

    The notes never contain the word "stale": a missing outdoor temperature
    must not make the status `ok` false.
    """
    current_since = now - timedelta(hours=s.outdoor_max_age_hours)
    stop = slot_start(now)
    if store.latest(s.outdoor_entity, current_since) is not None:
        return list(store.at_slots(s.outdoor_entity, since, stop)), None
    field = s.outdoor_fallback_field
    if store.latest(s.outdoor_fallback_entity, current_since, field=field) is not None:
        offset = s.outdoor_fallback_offset_c
        got = store.at_slots(s.outdoor_fallback_entity, since, stop, field=field)
        return [(t, v + offset) for t, v in got], FALLBACK_NOTE
    return [], MISSING_NOTE


def trailing_mean(series: Sequence[Reading], at: Sequence[datetime],
                  *, slots: int = 96, least: int = 24) -> list[float | None]:
    """Per time t: the mean of the readings with t - slots * SLOT < time <= t,
    None with fewer than `least`."""
    width = slots * SLOT
    points = sorted(series, key=lambda r: r[0])
    prefix = [0.0]
    for _, v in points:
        prefix.append(prefix[-1] + v)
    out: list[float | None] = [None] * len(at)
    lo = hi = 0  # window is points[lo:hi]
    for i in sorted(range(len(at)), key=lambda k: at[k]):
        t = at[i]
        while hi < len(points) and points[hi][0] <= t:
            hi += 1
        while lo < hi and points[lo][0] <= t - width:
            lo += 1
        n = hi - lo
        if n >= max(least, 1):
            out[i] = (prefix[hi] - prefix[lo]) / n
    return out
