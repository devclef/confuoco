"""Tests for planner.forecast_test. Fake store, fixed times."""
from __future__ import annotations

import dataclasses
import unittest
from datetime import timedelta

from energy_automation.planner import forecast_test as ft
from energy_automation.planner.forecast_test import Score, forecast_test
from energy_automation.planner.settings import Settings
from tests.fakes import FakeStore, utc

SLOT = timedelta(minutes=15)
S = Settings(fit_history_days=10, load_history_days=3)
HISTORY = utc(2026, 1, 1)          # first reading
START = utc(2026, 1, 13)           # first origin; cold spell from here
END = utc(2026, 1, 16)
ROOMS = ("kitchen", "gym")


def outdoor_at(t):
    """Daily outdoor temperature: varied before START, -15 C from START."""
    if t >= START:
        return -15.0
    return -5.0 + ((t - HISTORY).days * 7) % 15


def make_readings(stop=END + timedelta(days=1)):
    """A house whose load is 1 + 0.15 * (15 - outdoor) kW. The tank cools by
    that load and is reheated once a day at 00:00 UTC."""
    n = int((stop - HISTORY) / SLOT)
    times = [HISTORY + SLOT * i for i in range(n)]
    tank, counter = [], []
    temp, kwh = 70.0, 100.0
    for t in times:
        tank.append((t, temp))
        counter.append((t, kwh))
        if t.hour == 0 and t.minute == 0:
            temp, kwh = 70.0, kwh + 3.0          # heaters on in this slot
        else:
            kw = 1.0 + 0.15 * (15.0 - outdoor_at(t))
            temp -= kw * 0.25 / S.capacity_kwh_per_k
    readings = {S.top_entity: tank, S.bottom_entity: list(tank),
                S.outdoor_entity: [(t, outdoor_at(t)) for t in times]}
    for e in S.contactor_entities:
        readings[e] = list(counter)
    for r in ROOMS:
        readings[f"trv_{r}_pi_heating_demand"] = [
            (t, 40.0 - 2.0 * outdoor_at(t)) for t in times]
    return readings


def no_writes(store):
    def fail(lines):
        raise AssertionError("store.write called")
    store.write = fail
    return store


class ForecastTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.scores = forecast_test(no_writes(FakeStore(readings=make_readings())),
                                   S, START, END)

    def test_score_fields_and_order(self):
        self.assertEqual([f.name for f in dataclasses.fields(Score)],
                         ["model", "hours", "n", "mae_kw", "bias_kw"])
        self.assertEqual([(x.model, x.hours) for x in self.scores],
                         [("hourly", 6), ("hourly", 24), ("outdoor", 6),
                          ("outdoor", 24), ("radiators", 6), ("radiators", 24)])
        with self.assertRaises(dataclasses.FrozenInstanceError):
            self.scores[0].n = 0

    def test_origins_every_six_hours(self):
        # 13 Jan 00:00 .. 15 Jan 00:00 every 6 h: 9 origins.
        self.assertEqual({x.n for x in self.scores}, {9})

    def test_same_origins_for_every_model(self):
        for h in (6, 24):
            self.assertEqual(len({x.n for x in self.scores if x.hours == h}), 1)

    def test_outdoor_beats_hourly_in_cold_spell(self):
        by = {(x.model, x.hours): x for x in self.scores}
        self.assertLess(by[("outdoor", 24)].mae_kw, by[("hourly", 24)].mae_kw)
        # The hourly profile remembers the warmer days: it forecasts too low.
        self.assertLess(by[("hourly", 24)].bias_kw, 0.0)
        for x in self.scores:
            self.assertGreaterEqual(x.mae_kw, abs(x.bias_kw) - 1e-9)

    def test_short_range_gives_empty_list(self):
        store = no_writes(FakeStore(readings=make_readings()))
        self.assertEqual(forecast_test(store, S, START,
                                       START + timedelta(hours=23)), [])

    def test_missing_data_gives_empty_list(self):
        for missing in ([S.outdoor_entity],
                        [f"trv_{r}_pi_heating_demand" for r in ROOMS],
                        [S.top_entity]):
            with self.subTest(missing=missing):
                readings = make_readings()
                for e in missing:
                    del readings[e]
                store = no_writes(FakeStore(readings=readings))
                self.assertEqual(forecast_test(store, S, START, END), [])

    def test_store_is_never_written(self):
        store = FakeStore(readings=make_readings())
        forecast_test(store, S, START, END)
        self.assertEqual(store.writes, [])
        self.assertTrue(store.reads)

    def test_forecast_uses_only_readings_before_origin(self):
        t = START + timedelta(hours=6)
        changed = make_readings()
        for key, series in changed.items():
            # The counter at t closes the last observed slot, t - 2 * SLOT,
            # which is allowed; every later reading is changed.
            limit = t + SLOT if key in S.contactor_entities else t
            changed[key] = [(p, v * 3.0 + 7.0 if p >= limit else v)
                            for p, v in series]
        since = START - timedelta(days=11)
        slots = [t + SLOT * i for i in range(96)]
        a = ft._forecasts(ft._read(FakeStore(readings=make_readings()), S,
                                   since, END), t, S, slots)
        b = ft._forecasts(ft._read(FakeStore(readings=changed), S,
                                   since, END), t, S, slots)
        self.assertIsNotNone(a)
        self.assertEqual(a, b)
        # The changed readings do change a later origin's forecast.
        later = t + timedelta(hours=6)
        self.assertNotEqual(
            ft._forecasts(ft._read(FakeStore(readings=make_readings()), S,
                                   since, END), later, S, slots),
            ft._forecasts(ft._read(FakeStore(readings=changed), S,
                                   since, END), later, S, slots))


if __name__ == "__main__":
    unittest.main()
