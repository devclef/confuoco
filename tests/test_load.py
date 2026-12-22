import unittest
from datetime import timedelta

from energy_automation.planner.load import (
    SLOT, base_profile, forecast, heater_limits, hourly_profile, observed_load,
    off_slots)
from energy_automation.planner.settings import Settings
from tests.fakes import utc

T0 = utc(2026, 1, 15, 10, 0)
NAN = float("nan")


def counter(_unused, values, t0=T0):
    return [(t0 + i * SLOT, v) for i, v in enumerate(values)
            if v is not None]


class OffSlots(unittest.TestCase):
    def setUp(self):
        self.s = Settings(contactor_on_kwh=0.001)

    def test_all_counters_flat_is_off(self):
        a = counter(0, [1.0, 1.0004, 1.0004])
        b = counter(0, [5.0, 5.0, 5.0])
        self.assertEqual(off_slots([a, b], self.s), {T0, T0 + SLOT})

    def test_one_counter_rose_enough_is_not_off(self):
        a = counter(0, [1.0, 1.0, 1.0])
        b = counter(0, [5.0, 5.5, 5.5])
        self.assertEqual(off_slots([a, b], self.s), {T0 + SLOT})

    def test_rise_equal_to_threshold_is_on(self):
        a = counter(0, [0.0, 0.001])
        self.assertEqual(off_slots([a], Settings(contactor_on_kwh=0.001)), set())

    def test_missing_value_is_not_off(self):
        a = counter(0, [1.0, None, 1.0, 1.0])
        self.assertEqual(off_slots([a], self.s), {T0 + 2 * SLOT})

    def test_nan_is_missing(self):
        a = counter(0, [1.0, NAN, 1.0, 1.0])
        self.assertEqual(off_slots([a], self.s), {T0 + 2 * SLOT})

    def test_falling_counter_is_not_off(self):
        a = counter(0, [2.0, 1.0, 1.0])
        self.assertEqual(off_slots([a], self.s), {T0 + SLOT})

    def test_counter_missing_in_one_series_is_not_off(self):
        a = counter(0, [1.0, 1.0, 1.0])
        b = counter(0, [1.0, None, 1.0])
        self.assertEqual(off_slots([a, b], self.s), set())

    def test_no_counters(self):
        self.assertEqual(off_slots([], self.s), set())


class ObservedLoad(unittest.TestCase):
    def setUp(self):
        self.s = Settings(capacity_kwh_per_k=2.0)

    def test_load_from_cooling(self):
        tm = counter(0, [40.0, 39.0, 39.0])
        off = {T0, T0 + SLOT, T0 + 2 * SLOT}
        # 1 K * 2 kWh/K over a quarter hour = 8 kW
        self.assertEqual(observed_load(tm, off, self.s),
                         [(T0, 8.0), (T0 + SLOT, 0.0)])

    def test_next_slot_must_be_off(self):
        tm = counter(0, [40.0, 39.0])
        self.assertEqual(observed_load(tm, {T0}, self.s), [])

    def test_slot_must_be_off(self):
        tm = counter(0, [40.0, 39.0])
        self.assertEqual(observed_load(tm, {T0 + SLOT}, self.s), [])

    def test_never_negative(self):
        tm = counter(0, [39.0, 41.0])
        self.assertEqual(observed_load(tm, {T0, T0 + SLOT}, self.s),
                         [(T0, 0.0)])

    def test_missing_temperature_skipped(self):
        tm = counter(0, [40.0, None, 38.0])
        off = {T0, T0 + SLOT, T0 + 2 * SLOT}
        self.assertEqual(observed_load(tm, off, self.s), [])


class HourlyProfile(unittest.TestCase):
    def test_no_data(self):
        s = Settings(default_load_kw=2.5)
        profile, note = hourly_profile([], s)
        self.assertEqual(profile, [2.5] * 24)
        self.assertEqual(len(profile), 24)
        self.assertEqual(note, "no load history")

    def test_safety_factor_and_mean_for_unobserved_hours(self):
        s = Settings(load_safety_factor=1.5)
        # January: Stockholm is UTC+1, so 10:00 UTC is local hour 11.
        obs = [(utc(2026, 1, 15, 10, 0), 2.0), (utc(2026, 1, 15, 10, 15), 4.0),
               (utc(2026, 1, 15, 12, 0), 9.0)]
        profile, note = hourly_profile(obs, s)
        self.assertIsNone(note)
        self.assertAlmostEqual(profile[11], 3.0 * 1.5)
        self.assertAlmostEqual(profile[13], 9.0 * 1.5)
        overall = (2.0 + 4.0 + 9.0) / 3
        self.assertAlmostEqual(profile[0], overall * 1.5)
        self.assertAlmostEqual(profile[23], overall * 1.5)

    def test_uses_local_hour_in_summer(self):
        s = Settings(load_safety_factor=1.0)
        profile, _ = hourly_profile([(utc(2026, 7, 1, 10, 0), 5.0)], s)
        self.assertEqual(profile[12], 5.0)  # UTC+2


class Forecast(unittest.TestCase):
    def setUp(self):
        self.s = Settings(timezone="Europe/Stockholm")
        self.profile = [float(h) for h in range(24)]

    def test_winter_offset(self):
        self.assertEqual(forecast(self.profile, [utc(2026, 1, 15, 10, 0)], self.s),
                         [11.0])

    def test_spring_forward(self):
        # 2026-03-29: 01:00 UTC is when 02:00 CET jumps to 03:00 CEST.
        slots = [utc(2026, 3, 29, 0, 45) + i * SLOT for i in range(3)]
        self.assertEqual(forecast(self.profile, slots, self.s), [1.0, 3.0, 3.0])
        # Day before is still UTC+1, day after UTC+2.
        self.assertEqual(forecast(self.profile, [utc(2026, 3, 28, 12, 0)], self.s), [13.0])
        self.assertEqual(forecast(self.profile, [utc(2026, 3, 30, 12, 0)], self.s), [14.0])

    def test_fall_back(self):
        # 2026-10-25: 01:00 UTC is when 03:00 CEST falls back to 02:00 CET.
        slots = [utc(2026, 10, 25, 0, 45) + i * SLOT for i in range(3)]
        self.assertEqual(forecast(self.profile, slots, self.s), [2.0, 2.0, 2.0])
        self.assertEqual(forecast(self.profile, [utc(2026, 10, 24, 12, 0)], self.s), [14.0])
        self.assertEqual(forecast(self.profile, [utc(2026, 10, 26, 12, 0)], self.s), [13.0])

    def test_fall_back_hour_repeats(self):
        slots = [utc(2026, 10, 25, 0, 0) + i * SLOT for i in range(8)]
        hours = forecast(self.profile, slots, self.s)
        self.assertEqual(hours, [2.0] * 8)  # 02:00 CEST .. 02:45 CET

    def test_other_timezone(self):
        s = Settings(timezone="UTC")
        self.assertEqual(forecast(self.profile, [utc(2026, 1, 15, 10, 0)], s), [10.0])


class BaseProfile(unittest.TestCase):
    def setUp(self):
        self.s = Settings(timezone="UTC")

    def test_off_slots_only(self):
        c = counter(0, [0.0, 0.5, 1.5])
        p = base_profile(c, {T0}, self.s)
        self.assertEqual(p[10], 2.0)

    def test_rise_outside_range_ignored(self):
        c = counter(0, [0.0, 11.0, 11.0, 10.0, 10.5])
        off = {T0, T0 + SLOT, T0 + 2 * SLOT, T0 + 3 * SLOT}
        p = base_profile(c, off, self.s)
        # rises: 11 (dropped), 0 (kept), -1 (dropped), 0.5 (kept) -> mean 1 kW
        self.assertEqual(p[10], 1.0)

    def test_rise_of_ten_is_kept(self):
        c = counter(0, [0.0, 10.0])
        self.assertEqual(base_profile(c, {T0}, self.s)[10], 40.0)

    def test_unobserved_hour_takes_largest_mean(self):
        t1 = T0 + timedelta(hours=1)
        c = counter(0, [0.0, 0.5]) + counter(0, [0.0, 0.25], t1)
        p = base_profile(c, {T0, t1}, self.s)
        self.assertEqual(p[10], 2.0)
        self.assertEqual(p[11], 1.0)
        self.assertEqual(p[3], 2.0)
        self.assertEqual(len(p), 24)

    def test_missing_value_skipped(self):
        c = counter(0, [0.0, None, 1.0])
        self.assertIsNone(base_profile(c, {T0, T0 + SLOT}, self.s))

    def test_nothing_observed(self):
        self.assertIsNone(base_profile([], set(), self.s))
        self.assertIsNone(base_profile(counter(0, [0.0, 1.0]), set(), self.s))


class HeaterLimits(unittest.TestCase):
    def test_both_clamps(self):
        s = Settings(timezone="UTC", heater_kw=10.5, max_house_kw=12.0)
        base = [1.0] * 24
        base[11] = 5.0
        base[12] = 20.0
        slots = [T0, T0 + timedelta(hours=1), T0 + timedelta(hours=2)]
        self.assertEqual(heater_limits(base, slots, s), [10.5, 7.0, 0.0])

    def test_no_base_gives_heater_kw(self):
        s = Settings(timezone="UTC", heater_kw=10.5, max_house_kw=12.0)
        self.assertEqual(heater_limits(None, [T0, T0 + SLOT], s), [10.5, 10.5])


if __name__ == "__main__":
    unittest.main()
