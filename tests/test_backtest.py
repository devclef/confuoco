"""Tests for planner.backtest. Fake store, fixed times, no network."""
import unittest
from contextlib import ExitStack
from dataclasses import replace
from datetime import timedelta
from unittest import mock
from zoneinfo import ZoneInfo

from energy_automation.planner import backtest as bt
from energy_automation.planner import loadmodel
from energy_automation.planner.backtest import Result, backtest
from energy_automation.planner.settings import Settings
from tests.fakes import FakeStore, utc

SLOT = timedelta(minutes=15)
S = Settings()
TZ = ZoneInfo(S.timezone)
# Local midnight 10 and 12 January 2026 (UTC+1).
START = utc(2026, 1, 9, 23)
END = utc(2026, 1, 11, 23)


def price_for(t):
    hour = t.astimezone(TZ).hour
    if hour < 6:
        return 0.3
    if 17 <= hour < 21:
        return 3.0
    return 1.0


def make_store(first=utc(2026, 1, 6, 23), days=9):
    prices = [(first + SLOT * i, price_for(first + SLOT * i))
              for i in range(days * 96)]
    # Legacy plan: heat in the dearest hours, 17:00-21:00 local.
    planned = [(t, 17 <= t.astimezone(TZ).hour < 21) for t, _ in prices]
    readings = {S.top_entity: [(START, 50.0)], S.bottom_entity: [(START, 40.0)]}
    return FakeStore(prices=prices, readings=readings, planned=planned)


class Backtest(unittest.TestCase):
    def test_planner_costs_less_than_legacy(self):
        planner, legacy = backtest(make_store(), S, START, END)
        self.assertLess(planner.cost_sek, legacy.cost_sek)

    def test_kwh_within_20_percent_of_load(self):
        store = make_store()
        got = backtest(store, S, START, END)
        total_load = S.default_load_kw * 0.25 * 2 * 96
        for r in got:
            self.assertAlmostEqual(r.kwh / total_load, 1.0, delta=0.2, msg=r.name)

    def test_result_order(self):
        got = backtest(make_store(), S, START, END)
        self.assertEqual([r.name for r in got], ["planner", "legacy"])
        self.assertTrue(all(isinstance(r, Result) for r in got))

    def test_store_is_never_written(self):
        store = make_store()
        backtest(store, S, START, END)
        self.assertEqual(store.writes, [])
        self.assertTrue(store.reads)

    def test_prices_after_2345_local_unknown_before_1300(self):
        seen = []
        real = bt.make_plan

        def spy(starts, *args, **kw):
            seen.append(starts)
            return real(starts, *args, **kw)

        with mock.patch.object(bt, "make_plan", spy):
            backtest(make_store(), S, START, END)
        self.assertTrue(seen)
        checked = 0
        for starts in seen:
            local = starts[0].astimezone(TZ)
            last = starts[-1].astimezone(TZ)
            self.assertLessEqual((last.date() - local.date()).days,
                                 0 if local.hour < 13 else 1)
            if local.hour < 13:
                self.assertEqual(last.date(), local.date())
                checked += 1
        self.assertGreater(checked, 0)

    def test_cutoff_is_local_midnight(self):
        morning = utc(2026, 1, 10, 11, 45)   # 12:45 local
        noon = utc(2026, 1, 10, 12, 0)       # 13:00 local
        self.assertEqual(bt._cutoff(morning, S), utc(2026, 1, 10, 23))
        self.assertEqual(bt._cutoff(noon, S), utc(2026, 1, 11, 23))


def legacy_call(store):
    """(on list, was_on) that `backtest` passes to the legacy simulate."""
    calls = []
    real = bt.simulate

    def spy(period, prices, load, on, *args, **kw):
        calls.append((list(period), list(on), kw.get("was_on")))
        return real(period, prices, load, on, *args, **kw)

    with mock.patch.object(bt, "simulate", spy):
        result = backtest(store, S, START, END)
    return result[1], calls[0]


def store_with(planned):
    store = make_store()
    store._planned = sorted(planned)
    return store


def heat(t):
    return 17 <= t.astimezone(TZ).hour < 21


class StoredPlan(unittest.TestCase):
    HOURS = [utc(2026, 1, 6, 23) + timedelta(hours=h) for h in range(9 * 24)]

    def test_hourly_and_per_slot_give_the_same_legacy_result(self):
        hourly = [(t, heat(t)) for t in self.HOURS]
        per_slot = [(t + SLOT * k, heat(t)) for t in self.HOURS
                    for k in range(4)]
        a, (_, on_a, _) = legacy_call(store_with(hourly))
        b, (_, on_b, _) = legacy_call(store_with(per_slot))
        self.assertEqual(a, b)
        self.assertEqual(on_a, on_b)
        self.assertTrue(any(on_a))

    def test_gap_covers_four_slots_and_later_points_count(self):
        p1 = utc(2026, 1, 10, 6)
        p2 = p1 + timedelta(hours=3)  # two hours with no point after p1's hour
        planned = [(p1, True), (p2, True)]
        _, (period, on, _) = legacy_call(store_with(planned))
        got = {t for t, x in zip(period, on) if x}
        want = {p1 + SLOT * k for k in range(4)} | {p2 + SLOT * k
                                                     for k in range(4)}
        self.assertEqual(got, want)
        slots = bt._planned_slots(planned)
        self.assertEqual(sorted(slots), sorted(want))

    def test_was_on_comes_from_the_covered_slots(self):
        cases = [
            ([(START - timedelta(hours=1), True)], True),
            ([(START - timedelta(hours=1), False)], False),
            ([(START - SLOT, True)], True),
            ([(START - timedelta(hours=3), True),
              (START - timedelta(minutes=150), False)], False),
            ([], False),
        ]
        for planned, want in cases:
            with self.subTest(planned=planned):
                _, (_, _, was_on) = legacy_call(store_with(planned))
                self.assertIs(was_on, want)

    def test_point_just_before_since_is_read(self):
        store = make_store()
        backtest(store, S, START, END)
        since = START - timedelta(days=S.load_history_days)
        starts = [r[1] for r in store.reads if r[0] == "planned"]
        self.assertEqual(starts, [since - timedelta(hours=1)])
        slots = bt._planned_slots([(since - timedelta(minutes=30), True)])
        self.assertTrue(slots[since])
        self.assertNotIn(since + 2 * SLOT, slots)


PLAN_AT = START + timedelta(hours=12)   # 12:00 local, 10 January
GAP = (PLAN_AT - timedelta(hours=30), PLAN_AT - timedelta(hours=28))


def tank_store(after_drop):
    """Store with tank readings every slot and idle contactors. Readings in
    GAP are missing. From PLAN_AT on, the tank cools by an extra
    `after_drop` K per slot."""
    store = make_store()
    since = START - timedelta(days=S.load_history_days)
    temps, temp = [], 60.0
    t = since
    while t <= END:
        if not GAP[0] <= t < GAP[1]:
            temps.append((t, temp))
        temp -= 0.02 + (after_drop if t >= PLAN_AT else 0.0)
        t += SLOT
    counters = [(p, 100.0) for p, _ in temps]
    store._readings = {S.top_entity: temps, S.bottom_entity: list(temps)}
    for e in S.contactor_entities:
        store._readings[e] = list(counters)
    return store


def forecast_inputs(store):
    """(observed load, hist at PLAN_AT, forecast at PLAN_AT)."""
    seen = {"hist": {}, "fc": {}}
    real_obs, real_prof, real_plan = (bt.observed_load, bt.hourly_profile,
                                      bt.make_plan)
    current = []

    def obs(*a, **kw):
        seen["observed"] = real_obs(*a, **kw)
        return seen["observed"]

    def prof(hist, *a, **kw):
        current[:] = [list(hist)]
        return real_prof(hist, *a, **kw)

    def plan(starts, prices, fc, *a, **kw):
        seen["hist"][starts[0]] = current[0]
        seen["fc"][starts[0]] = list(fc)
        return real_plan(starts, prices, fc, *a, **kw)

    with ExitStack() as stack:
        for name, fn in (("observed_load", obs), ("hourly_profile", prof),
                         ("make_plan", plan)):
            stack.enter_context(mock.patch.object(bt, name, fn))
        backtest(store, S, START, END)
    return seen["observed"], seen["hist"][PLAN_AT], seen["fc"][PLAN_AT]


class ForecastFromPast(unittest.TestCase):
    def test_later_readings_do_not_change_the_plan_at_t(self):
        obs_a, hist_a, fc_a = forecast_inputs(tank_store(0.0))
        obs_b, hist_b, fc_b = forecast_inputs(tank_store(0.5))
        self.assertNotEqual(obs_a, obs_b)   # the stores differ after t
        self.assertEqual(hist_a, hist_b)
        self.assertEqual(fc_a, fc_b)
        self.assertTrue(hist_a)

    def test_hist_is_observed_before_t_minus_slot(self):
        observed, hist, _ = forecast_inputs(tank_store(0.5))
        since = PLAN_AT - timedelta(days=S.load_history_days)
        want = [(p, kw) for p, kw in observed if since <= p < PLAN_AT - SLOT]
        self.assertEqual(hist, want)
        times = {p for p, _ in hist}
        self.assertNotIn(PLAN_AT - SLOT, times)
        # Filled slots in the reading gap never feed the forecast.
        gap = {p for p in times if GAP[0] - SLOT <= p < GAP[1]}
        self.assertEqual(gap, set())
        self.assertTrue(any(p < GAP[0] for p in times))


# The load model in step 4.
SHORT_END = START + timedelta(hours=30)   # 10 January 00:00 to 11 January 06:00
MODEL = loadmodel.LoadModel(mean_kw=3.0, blocks=(0.0,) * 8, outdoor=-1.0,
                            demand=1.0)
ROOM = "test_room"


def weather_store():
    """make_store plus fake outdoor (-5 C) and demand (40) every slot."""
    store = make_store()
    t, outdoor, demand = utc(2026, 1, 6, 23), [], []
    while t < SHORT_END + SLOT:
        outdoor.append((t, -5.0))
        demand.append((t, 40.0))
        t += SLOT
    store._readings[S.outdoor_entity] = outdoor
    store._readings[f"trv_{ROOM}_pi_heating_demand"] = demand
    return store


class LoadModelInBacktest(unittest.TestCase):
    def setUp(self):
        self.fits = []
        self.fit_result = MODEL
        self.forecasts = {}

        def fake_fit(observed, outdoor, now, s, *, demand=None):
            self.fits.append((now, demand is not None))
            return self.fit_result

        real_plan = bt.make_plan

        def spy_plan(starts, prices, fc, *a, **kw):
            self.forecasts[starts[0]] = list(fc)
            return real_plan(starts, prices, fc, *a, **kw)

        for target, name, fn in ((loadmodel, "fit", fake_fit),
                                 (bt, "make_plan", spy_plan)):
            patcher = mock.patch.object(target, name, fn)
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_with(self, model, store=None):
        s = replace(S, load_model=model, rooms=(ROOM,))
        store = store or weather_store()
        return s, store, backtest(store, s, START, SHORT_END)

    def test_forecast_comes_from_the_model(self):
        for model, demand_mean in (("outdoor", None), ("radiators", 40.0)):
            with self.subTest(model=model):
                self.forecasts.clear()
                s, _, _ = self.run_with(model)
                self.assertTrue(self.forecasts)
                for t, fc in self.forecasts.items():
                    starts = [t + SLOT * k for k in range(len(fc))]
                    want = loadmodel.predict(MODEL, starts, -5.0, s,
                                             demand_mean=demand_mean)
                    self.assertEqual(fc, want)
                # Not the hourly profile: that would be default_load_kw here.
                self.assertNotAlmostEqual(fc[0], s.default_load_kw)

    def test_radiators_reads_outdoor_and_demand_once(self):
        _, store, _ = self.run_with("radiators")
        ids = [r[1] for r in store.reads if r[0] == "at_slots"]
        self.assertEqual(ids.count(S.outdoor_entity), 1)
        self.assertEqual(ids.count(f"trv_{ROOM}_pi_heating_demand"), 1)
        self.assertEqual(store.writes, [])

    def test_fit_runs_once_per_local_day(self):
        _, _, _ = self.run_with("radiators")
        days = [now.astimezone(TZ).date() for now, _ in self.fits]
        self.assertEqual(days, sorted(set(days)))
        self.assertEqual(len(days), 2)          # 10 and 11 January
        self.assertTrue(all(with_demand for _, with_demand in self.fits))
        # The first plan of each day: local midnight here.
        self.assertEqual([now.astimezone(TZ).hour for now, _ in self.fits],
                         [0, 0])

    def test_no_fit_uses_the_hourly_profile(self):
        self.fit_result = None
        s, _, _ = self.run_with("outdoor")
        self.assertTrue(self.forecasts)
        for fc in self.forecasts.values():
            # No observed load in this store: the profile is default_load_kw.
            self.assertEqual(fc, [s.default_load_kw] * len(fc))

    def test_hourly_reads_and_result_are_unchanged(self):
        store = make_store()
        got = backtest(store, S, START, SHORT_END)
        self.assertEqual(self.fits, [])
        read_stop = utc(2026, 1, 11, 5, 15)
        since = utc(2026, 1, 6, 23)
        self.assertEqual(store.reads, [
            ("prices", utc(2026, 1, 6, 22), utc(2026, 1, 14, 5)),
            ("at_slots", S.top_entity, since, read_stop),
            ("at_slots", S.bottom_entity, since, read_stop),
            *[("at_slots", e, since, read_stop) for e in S.contactor_entities],
            ("planned", utc(2026, 1, 6, 22), utc(2026, 1, 11, 5)),
        ])
        # The Result from before the load model was used in step 4.
        planner, legacy = got
        self.assertEqual((planner.starts, legacy.starts), (2, 1))
        self.assertAlmostEqual(planner.kwh, 86.6)
        self.assertAlmostEqual(planner.cost_sek, 25.98)
        self.assertAlmostEqual(planner.below_reserve_kwh_slots, 0.0)
        self.assertAlmostEqual(legacy.kwh, 42.0)
        self.assertAlmostEqual(legacy.cost_sek, 126.0)
        self.assertAlmostEqual(legacy.below_reserve_kwh_slots, 162.125)


if __name__ == "__main__":
    unittest.main()
