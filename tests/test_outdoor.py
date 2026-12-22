"""Tests for planner/outdoor.py. No clock, no network."""
import inspect
import unittest
from datetime import timedelta

from energy_automation.planner.outdoor import outdoor_series, trailing_mean
from energy_automation.planner.prices import SLOT
from energy_automation.planner.settings import Settings
from tests.fakes import FakeStore, utc

NOW = utc(2026, 1, 15, 12, 0)
SINCE = NOW - timedelta(hours=24)


def slots(start, n, value):
    return [(start + i * SLOT, float(value)) for i in range(n)]


class SignatureTest(unittest.TestCase):
    def test_design_signatures(self):
        sig = inspect.signature(outdoor_series)
        self.assertEqual(list(sig.parameters), ["store", "s", "since", "now"])
        sig = inspect.signature(trailing_mean)
        self.assertEqual(list(sig.parameters), ["series", "at", "slots", "least"])
        kw = inspect.Parameter.KEYWORD_ONLY
        self.assertEqual(sig.parameters["slots"].kind, kw)
        self.assertEqual(sig.parameters["slots"].default, 96)
        self.assertEqual(sig.parameters["least"].kind, kw)
        self.assertEqual(sig.parameters["least"].default, 24)


class OutdoorSeriesTest(unittest.TestCase):
    def setUp(self):
        self.s = Settings()
        self.fb_key = f"{self.s.outdoor_fallback_entity}:{self.s.outdoor_fallback_field}"

    def test_primary_11_hours_old_is_current(self):
        start = NOW - timedelta(hours=20)
        primary = [r for r in slots(start, 80, -3.0)
                   if r[0] <= NOW - timedelta(hours=11)]
        self.assertEqual(primary[-1][0], NOW - timedelta(hours=11))
        fallback = slots(start, 80, 5.0)
        store = FakeStore(readings={self.s.outdoor_entity: primary,
                                    self.fb_key: fallback})
        got, note = outdoor_series(store, self.s, SINCE, NOW)
        self.assertEqual(got, primary)
        self.assertIsNone(note)

    def test_primary_13_hours_old_uses_fallback_with_offset(self):
        start = NOW - timedelta(hours=20)
        primary = [r for r in slots(start, 80, -3.0)
                   if r[0] <= NOW - timedelta(hours=13)]
        self.assertEqual(primary[-1][0], NOW - timedelta(hours=13))
        fallback = slots(start, 80, 5.0)
        store = FakeStore(readings={self.s.outdoor_entity: primary,
                                    self.fb_key: fallback})
        got, note = outdoor_series(store, self.s, SINCE, NOW)
        offset = self.s.outdoor_fallback_offset_c
        self.assertEqual(got, [(t, v + offset) for t, v in fallback])
        self.assertEqual(note, "outdoor from fallback")
        self.assertNotIn("stale", note)

    def test_no_readings_gives_empty_and_note(self):
        store = FakeStore()
        got, note = outdoor_series(store, self.s, SINCE, NOW)
        self.assertEqual((got, note), ([], "no outdoor temperature"))
        self.assertNotIn("stale", note)


class TrailingMeanTest(unittest.TestCase):
    def test_window_includes_t_and_excludes_t_minus_width(self):
        t = utc(2026, 1, 15, 12, 0)
        series = [(t - 96 * SLOT, 1000.0)] + slots(t - 95 * SLOT, 96, 2.0)
        series[-1] = (t, 50.0)
        got = trailing_mean(series, [t])
        expected = (95 * 2.0 + 50.0) / 96
        self.assertAlmostEqual(got[0], expected)

    def test_needs_least_24_readings(self):
        t = utc(2026, 1, 15, 12, 0)
        self.assertEqual(trailing_mean(slots(t - 22 * SLOT, 23, 4.0), [t]), [None])
        got = trailing_mean(slots(t - 23 * SLOT, 24, 4.0), [t])
        self.assertAlmostEqual(got[0], 4.0)


if __name__ == "__main__":
    unittest.main()
