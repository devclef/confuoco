import unittest
from datetime import datetime, timedelta, timezone

from energy_automation.planner.prices import SLOT, slot_start, to_slots

UTC = timezone.utc


def at(h, m=0, s=0):
    return datetime(2026, 1, 5, h, m, s, tzinfo=UTC)


class SlotStartTest(unittest.TestCase):
    def test_on_boundary(self):
        self.assertEqual(slot_start(at(10, 30)), at(10, 30))

    def test_off_boundary(self):
        self.assertEqual(slot_start(at(10, 44, 59)), at(10, 30))
        self.assertEqual(slot_start(at(10, 59, 59)), at(10, 45))


class ToSlotsTest(unittest.TestCase):
    def test_hourly_points_give_four_slots_each(self):
        pts = [(at(10), 1.0), (at(11), 2.0), (at(12), 3.0)]
        out = to_slots(pts, at(10))
        self.assertEqual(len(out), 12)
        self.assertEqual([p for _, p in out[:4]], [1.0] * 4)
        self.assertEqual([p for _, p in out[4:8]], [2.0] * 4)
        self.assertEqual(out[1][0], at(10) + SLOT)

    def test_quarter_hour_points_give_one_each(self):
        pts = [(at(10) + i * SLOT, float(i)) for i in range(3)]
        out = to_slots(pts, at(10))
        self.assertEqual(out[:3], [(at(10), 0.0), (at(10, 15), 1.0), (at(10, 30), 2.0)])

    def test_point_covers_at_most_four_slots(self):
        out = to_slots([(at(10), 5.0)], at(10))
        self.assertEqual(len(out), 4)
        self.assertEqual(out[-1][0], at(10, 45))

    def test_stops_before_first_uncovered_slot(self):
        pts = [(at(10), 1.0), (at(12), 2.0)]
        out = to_slots(pts, at(10))
        self.assertEqual(len(out), 4)
        self.assertEqual(out[-1][0], at(10, 45))

    def test_point_before_start_that_still_covers_it(self):
        out = to_slots([(at(10), 7.0)], at(10, 30))
        self.assertEqual(out, [(at(10, 30), 7.0), (at(10, 45), 7.0)])

    def test_point_before_start_that_no_longer_covers_it(self):
        self.assertEqual(to_slots([(at(10), 7.0)], at(11)), [])

    def test_later_point_in_one_slot_wins(self):
        pts = [(at(10, 2), 1.0), (at(10, 12), 9.0)]
        out = to_slots(pts, at(10))
        self.assertEqual(out[0], (at(10), 9.0))

    def test_later_wins_even_if_given_out_of_order(self):
        pts = [(at(10, 12), 9.0), (at(10, 2), 1.0)]
        self.assertEqual(to_slots(pts, at(10))[0], (at(10), 9.0))


if __name__ == "__main__":
    unittest.main()
