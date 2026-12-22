import unittest
from datetime import timedelta

from energy_automation.planner.settings import Settings
from energy_automation.planner.tank import tank_energy, usable_kwh
from tests.fakes import FakeStore, utc

NOW = utc(2026, 1, 15, 12, 0)
TOP_ENTITY = "tank_top_temperature"
BOTTOM_ENTITY = "tank_bottom_temperature"


class TankEnergy(unittest.TestCase):
    def setUp(self):
        self.s = Settings()
        self.usable = usable_kwh(self.s)
        # Wide enough that stale readings reach tank_energy, which decides
        # freshness itself; a fixed now keeps every run the same.
        self.since = NOW - timedelta(days=1)

    def energy(self, top=None, bottom=None):
        readings = {}
        if top is not None:
            readings[TOP_ENTITY] = [top]
        if bottom is not None:
            readings[BOTTOM_ENTITY] = [bottom]
        store = FakeStore(readings=readings)
        top_reading = store.latest(TOP_ENTITY, self.since)
        bottom_reading = store.latest(BOTTOM_ENTITY, self.since)
        return tank_energy(top_reading, bottom_reading, NOW, self.s)

    def test_usable_kwh(self):
        self.assertEqual(self.usable, 1.9 * (59.0 - 34.0))

    def test_both_readings_fresh(self):
        kwh, note = self.energy((NOW, 50.0), (NOW, 40.0))
        self.assertEqual(kwh, self.s.capacity_kwh_per_k * (45.0 - 34.0))
        self.assertIsNone(note)

    def test_exactly_max_age_counts_as_fresh(self):
        edge = NOW - timedelta(minutes=self.s.sensor_max_age_minutes)
        kwh, note = self.energy((edge, 50.0), (edge, 40.0))
        self.assertEqual(kwh, self.s.capacity_kwh_per_k * (45.0 - 34.0))
        self.assertIsNone(note)

    def test_older_top_counts_as_missing(self):
        stale = NOW - timedelta(
            minutes=self.s.sensor_max_age_minutes, seconds=1)
        self.assertEqual(self.energy((stale, 50.0), (NOW, 40.0)),
                         (0.0, "tank sensor stale"))

    def test_no_top(self):
        self.assertEqual(self.energy(bottom=(NOW, 40.0)),
                         (0.0, "tank sensor stale"))

    def test_missing_bottom_is_derived_from_top(self):
        kwh, note = self.energy(top=(NOW, 50.0))
        self.assertEqual(kwh, self.s.capacity_kwh_per_k * (45.0 - 34.0))
        self.assertEqual(note, "bottom sensor stale")

    def test_stale_bottom_is_derived_from_top(self):
        stale = NOW - timedelta(
            minutes=self.s.sensor_max_age_minutes, seconds=1)
        kwh, note = self.energy((NOW, 50.0), (stale, 40.0))
        self.assertEqual(kwh, self.s.capacity_kwh_per_k * (45.0 - 34.0))
        self.assertEqual(note, "bottom sensor stale")

    def test_energy_is_clamped_at_zero(self):
        raw = self.s.capacity_kwh_per_k * (25.0 - self.s.tank_min_c)
        self.assertLess(raw, 0.0)
        kwh, note = self.energy((NOW, 30.0), (NOW, 20.0))
        self.assertEqual(kwh, 0.0)
        self.assertGreaterEqual(kwh, 0.0)
        self.assertLessEqual(kwh, self.usable)
        self.assertIsNone(note)

    def test_energy_is_clamped_at_usable_kwh(self):
        raw = self.s.capacity_kwh_per_k * (90.0 - self.s.tank_min_c)
        self.assertGreater(raw, self.usable)
        kwh, note = self.energy((NOW, 90.0), (NOW, 90.0))
        self.assertEqual(kwh, self.usable)
        self.assertGreaterEqual(kwh, 0.0)
        self.assertLessEqual(kwh, self.usable)
        self.assertIsNone(note)


if __name__ == "__main__":
    unittest.main()