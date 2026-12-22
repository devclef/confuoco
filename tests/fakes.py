"""Shared test fakes. Standard library only; no network, no clock."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Mapping, Sequence

from energy_automation.planner.store import Reading


def utc(y: int, m: int, d: int, h: int = 0, mi: int = 0) -> datetime:
    return datetime(y, m, d, h, mi, tzinfo=timezone.utc)


class FakeStore:
    """In-memory Store. Records every write call in `writes`."""

    def __init__(
        self,
        prices: Sequence[Reading] = (),
        readings: Mapping[str, Sequence[Reading]] | None = None,
        planned: Sequence[tuple[datetime, bool]] = (),
    ) -> None:
        self._prices = sorted(prices)
        self._readings = {k: sorted(v) for k, v in (readings or {}).items()}
        self._planned = sorted(planned)
        self.writes: list[list[str]] = []
        self.reads: list[tuple] = []

    def prices(self, start: datetime, stop: datetime) -> list[Reading]:
        self.reads.append(("prices", start, stop))
        return [r for r in self._prices if start <= r[0] < stop]

    @staticmethod
    def _key(entity_id: str, field: str) -> str:
        """Data for field "value" sits under the plain id, else under "<id>:<field>"."""
        return entity_id if field == "value" else f"{entity_id}:{field}"

    def _latest(self, entity_id: str, since: datetime, field: str) -> Reading | None:
        rows = [r for r in self._readings.get(self._key(entity_id, field), []) if r[0] >= since]
        return rows[-1] if rows else None

    def latest(self, entity_id: str, since: datetime, *,
               field: str = "value") -> Reading | None:
        self.reads.append(("latest", entity_id, since) if field == "value"
                          else ("latest", entity_id, since, field))
        return self._latest(entity_id, since, field)

    def at_slots(self, entity_id: str, start: datetime, stop: datetime, *,
                 field: str = "value") -> list[Reading]:
        self.reads.append(("at_slots", entity_id, start, stop) if field == "value"
                          else ("at_slots", entity_id, start, stop, field))
        return [r for r in self._readings.get(self._key(entity_id, field), [])
                if start <= r[0] < stop]

    def latest_many(self, entity_ids: Sequence[str], since: datetime, *,
                    field: str = "value") -> dict[str, Reading]:
        """Newest reading per id. Ids with no reading are left out."""
        self.reads.append(("latest_many", tuple(entity_ids), since, field))
        out: dict[str, Reading] = {}
        for eid in entity_ids:
            got = self._latest(eid, since, field)
            if got is not None:
                out[eid] = got
        return out

    def planned(self, start: datetime, stop: datetime) -> list[tuple[datetime, bool]]:
        self.reads.append(("planned", start, stop))
        return [r for r in self._planned if start <= r[0] < stop]

    def write(self, lines: Sequence[str]) -> None:
        self.writes.append(list(lines))
