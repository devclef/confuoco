"""Turn price points into 15-minute slots. Standard library only."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Sequence

from .store import Reading

SLOT = timedelta(minutes=15)
MAX_COVER = 4  # a point covers at most this many slots


def slot_start(t: datetime) -> datetime:
    """`t` rounded down to :00, :15, :30 or :45, in UTC."""
    t = t.astimezone(timezone.utc)
    return t.replace(minute=t.minute - t.minute % 15, second=0, microsecond=0)


def to_slots(points: Sequence[Reading], start: datetime) -> list[Reading]:
    """One (slot start, price) per slot from `start` (a slot start) up to, not
    including, the first slot that no point covers. A point covers its own
    slot and the following slots until the next point's slot, at most four
    slots. Points before `start` count when they still cover `start`. Two
    points in one slot: the later one wins."""
    by_slot: dict[datetime, float] = {}
    for t, price in sorted(points, key=lambda p: p[0]):
        by_slot[slot_start(t)] = price  # later point overwrites
    starts = sorted(by_slot)
    covered: dict[datetime, float] = {}
    for i, s in enumerate(starts):
        end = s + SLOT * MAX_COVER
        if i + 1 < len(starts):
            end = min(end, starts[i + 1])
        t = s
        while t < end:
            covered[t] = by_slot[s]
            t += SLOT
    out: list[Reading] = []
    t = start
    while t in covered:
        out.append((t, covered[t]))
        t += SLOT
    return out
