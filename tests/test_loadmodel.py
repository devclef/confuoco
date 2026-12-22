"""Tests for the weather load model."""
from __future__ import annotations

import dataclasses
import inspect
import unittest
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from energy_automation.planner import loadmodel
from energy_automation.planner.loadmodel import MIN_SLOTS, LoadModel, fit, predict
from energy_automation.planner.outdoor import trailing_mean
from energy_automation.planner.settings import Settings

UTC = timezone.utc
NOW = datetime(2026, 12, 15, 0, 0, tzinfo=UTC)
SLOT = timedelta(minutes=15)
STOCKHOLM = ZoneInfo("Europe/Stockholm")
S1 = Settings(load_safety_factor=1.0)


def slots(start, n):
    return [start + i * SLOT for i in range(n)]


def daily_series(start, n, value_of_day):
    """One reading per slot; the value changes from day to day."""
    return [(t, float(value_of_day((t - start).days))) for t in slots(start, n)]


def outdoor_history(now=NOW, days=28):
    """Outdoor readings from two days before the fit window up to now."""
    start = now - timedelta(days=days + 2)
    n = (days + 2) * 96
    return daily_series(start, n, lambda d: -8 + (d * 7) % 19)


def weather_load(outdoor, now=NOW, days=28, *, sign=-1.0):
    """3 + sign * 0.1 * outdoor mean, plus 0.5 from 06 to 09 local time."""
    times = slots(now - timedelta(days=days), days * 96)
    means = trailing_mean(outdoor, times)
    out = []
    for t, om in zip(times, means):
        kw = 3.0 + sign * 0.1 * om
        if 6 <= t.astimezone(STOCKHOLM).hour < 9:
            kw += 0.5
        out.append((t, kw))
    return out


class LoadModelTest(unittest.TestCase):
    def test_signatures(self):
        fields = [f.name for f in dataclasses.fields(LoadModel)]
        self.assertEqual(fields, ["mean_kw", "blocks", "outdoor", "demand"])
        self.assertEqual(list(inspect.signature(fit).parameters),
                         ["observed", "outdoor", "now", "s", "demand"])
        self.assertEqual(inspect.signature(fit).parameters["demand"].kind,
                         inspect.Parameter.KEYWORD_ONLY)
        self.assertEqual(list(inspect.signature(predict).parameters),
                         ["m", "slots", "outdoor_mean", "s", "demand_mean"])
        self.assertEqual((loadmodel.MIN_SLOTS, loadmodel.RIDGE, loadmodel.DECAY_SLOTS),
                         (200, 10.0, 960.0))
        outdoor = outdoor_history()
        observed = weather_load(outdoor)
        m = fit(observed, outdoor, NOW, S1, demand=outdoor)
        self.assertIsInstance(m, LoadModel)
        got = predict(m, [NOW], 0.0, S1, demand_mean=50.0)
        self.assertEqual(len(got), 1)

    def test_recovers_weather_load(self):
        outdoor = outdoor_history()
        m = fit(weather_load(outdoor), outdoor, NOW, S1)
        self.assertIsNotNone(m)
        self.assertLess(m.outdoor, 0.0)
        day = datetime(2026, 12, 15, tzinfo=STOCKHOLM)
        for om in (-5.0, 10.0):
            for hour in range(24):
                t = (day + timedelta(hours=hour)).astimezone(UTC)
                truth = 3.0 - 0.1 * om + (0.5 if 6 <= hour < 9 else 0.0)
                got = predict(m, [t], om, S1)[0]
                self.assertAlmostEqual(got, truth, delta=0.2, msg=(om, hour))

    def test_wrong_signs_are_dropped(self):
        outdoor = outdoor_history()
        rising = weather_load(outdoor, sign=1.0)
        m = fit(rising, outdoor, NOW, S1)
        self.assertIsNotNone(m)
        self.assertEqual(m.outdoor, 0.0)

        demand = daily_series(NOW - timedelta(days=30), 30 * 96,
                              lambda d: 10 + (d * 13) % 70)
        times = slots(NOW - timedelta(days=28), 28 * 96)
        dmeans = trailing_mean(demand, times)
        falling = [(t, 5.0 - 0.05 * dm) for t, dm in zip(times, dmeans)]
        m = fit(falling, outdoor, NOW, S1, demand=demand)
        self.assertIsNotNone(m)
        self.assertEqual(m.demand, 0.0)

    def test_too_few_and_out_of_window_slots(self):
        outdoor = outdoor_history()
        observed = weather_load(outdoor)
        few = observed[-(MIN_SLOTS - 1):]
        self.assertIsNone(fit(few, outdoor, NOW, S1))

        start = NOW - timedelta(days=S1.fit_history_days)
        wild = [(NOW, 500.0), (NOW + SLOT, -400.0), (NOW + timedelta(days=1), 900.0),
                (start - SLOT, 700.0), (start - timedelta(days=1), -300.0)]
        self.assertIsNone(fit(few + wild, outdoor, NOW, S1))
        self.assertEqual(fit(observed + wild, outdoor, NOW, S1),
                         fit(observed, outdoor, NOW, S1))

    def test_predict_floor_factor_and_local_hour(self):
        m = LoadModel(mean_kw=1.0, blocks=(0.0, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7),
                      outdoor=-1.0, demand=0.5)
        t = datetime(2026, 12, 15, 5, 0, tzinfo=UTC)  # 06:00 in Stockholm
        self.assertEqual(predict(m, [t], 100.0, S1), [0.0])
        one = predict(m, [t], 0.0, S1)[0]
        two = predict(m, [t], 0.0, dataclasses.replace(S1, load_safety_factor=2.0))[0]
        self.assertAlmostEqual(one, 1.2)
        self.assertAlmostEqual(two, 2.0 * one)
        in_utc = predict(m, [t], 0.0, dataclasses.replace(S1, timezone="UTC"))[0]
        self.assertAlmostEqual(in_utc, 1.1)
        self.assertAlmostEqual(predict(m, [t], 0.0, S1, demand_mean=20.0)[0], 1.7)

    def test_deterministic(self):
        outdoor = outdoor_history()
        observed = weather_load(outdoor)
        a = fit(observed, outdoor, NOW, S1)
        b = fit(list(observed), list(outdoor), NOW, S1)
        self.assertEqual(a, b)
        ts = slots(NOW, 192)
        self.assertEqual(predict(a, ts, 2.5, S1), predict(b, ts, 2.5, S1))

    def test_dst_change_in_october(self):
        m = LoadModel(mean_kw=10.0, blocks=tuple(float(i) for i in range(8)),
                      outdoor=0.0, demand=0.0)
        start = datetime(2026, 10, 24, 20, 0, tzinfo=UTC)
        ts = slots(start, 4 * 12)  # 20:00 to 08:00 UTC, across 01:00 UTC
        got = predict(m, ts, 0.0, S1)
        change = datetime(2026, 10, 25, 1, 0, tzinfo=UTC)
        for t, kw in zip(ts, got):
            offset = 2 if t < change else 1  # CEST before, CET after
            local_hour = (t.hour + offset) % 24
            self.assertEqual(kw, 10.0 + local_hour // 3, msg=t)
        by_time = dict(zip(ts, got))
        self.assertEqual(by_time[datetime(2026, 10, 25, 0, 45, tzinfo=UTC)], 10.0)
        self.assertEqual(by_time[datetime(2026, 10, 25, 1, 0, tzinfo=UTC)], 10.0)
        self.assertEqual(by_time[datetime(2026, 10, 25, 4, 0, tzinfo=UTC)], 11.0)
        self.assertEqual(by_time[datetime(2026, 10, 25, 5, 0, tzinfo=UTC)], 12.0)


if __name__ == "__main__":
    unittest.main()
