"""Tests for planner.service.read_inputs. Fake store, fixed clock."""
import os
import tempfile
import unittest
from datetime import timedelta
from unittest import mock

from dataclasses import replace

from energy_automation.planner import loadmodel, setpoints
from energy_automation.planner.load import observed_load, off_slots
from energy_automation.planner.optimize import Plan, SlotPlan
from energy_automation.planner.outdoor import trailing_mean
from energy_automation.planner.service import (
    FELL_BACK_NOTE, NO_DEMAND_NOTE, Inputs, publish, read_inputs, run_once, serve)
from energy_automation.planner.settings import Settings
from tests.fakes import FakeStore, utc

SLOT = timedelta(minutes=15)
NOW = utc(2026, 1, 10, 12, 7)
START = utc(2026, 1, 10, 12, 0)
S = Settings()


def price_points(n, start=START, price=1.0):
    return [(start + SLOT * i, price + i / 100) for i in range(n)]


def sensors(age_min=5):
    t = NOW - timedelta(minutes=age_min)
    return {S.top_entity: [(t, 50.0)], S.bottom_entity: [(t, 40.0)]}


class ReadInputs(unittest.TestCase):
    def test_was_on_is_newest_planned_value(self):
        planned = [(START - SLOT * 3, True), (START - SLOT, False),
                   (START - SLOT * 2, True)]
        store = FakeStore(prices=price_points(20), readings=sensors(),
                          planned=planned)
        got = read_inputs(store, S, NOW)
        self.assertIsInstance(got, Inputs)
        self.assertFalse(got.was_on)
        store = FakeStore(prices=price_points(20), readings=sensors(),
                          planned=planned[:1] + planned[2:])
        self.assertTrue(read_inputs(store, S, NOW).was_on)

    def test_was_on_false_without_planned(self):
        store = FakeStore(prices=price_points(20), readings=sensors())
        self.assertFalse(read_inputs(store, S, NOW).was_on)

    def test_shapes_and_heater_kw(self):
        store = FakeStore(prices=price_points(20), readings=sensors())
        got = read_inputs(store, S, NOW)
        self.assertEqual(len(got.starts), 23)
        self.assertEqual(len(got.prices), 23)
        self.assertEqual(len(got.load_kw), 23)
        self.assertEqual(got.starts[0], START)
        self.assertIsNone(got.heater_kw)
        self.assertGreater(got.energy0, 0)
        self.assertIn("no load history", got.notes)

    def test_stale_tank_sensor(self):
        store = FakeStore(prices=price_points(20), readings=sensors(age_min=90))
        got = read_inputs(store, S, NOW)
        self.assertEqual(got.energy0, 0.0)
        self.assertIn("tank sensor stale", got.notes)

    def test_missing_prices(self):
        store = FakeStore(prices=[], readings=sensors())
        self.assertIsNone(read_inputs(store, S, NOW))

    def test_too_few_prices(self):
        # a price point covers 4 slots, so 12 points give 15 slots
        store = FakeStore(prices=price_points(S.min_horizon_slots - 4),
                          readings=sensors())
        self.assertIsNone(read_inputs(store, S, NOW))

    def test_enough_prices(self):
        store = FakeStore(prices=price_points(S.min_horizon_slots - 3),
                          readings=sensors())
        self.assertEqual(len(read_inputs(store, S, NOW).starts),
                         S.min_horizon_slots)

    def test_no_write(self):
        store = FakeStore(prices=price_points(20), readings=sensors())
        read_inputs(store, S, NOW)
        self.assertEqual(store.writes, [])


def make_plan():
    slots = tuple(
        SlotPlan(START + SLOT * i, i % 2 == 0, 1.5, 0.5, 0.25, 3.0 + i)
        for i in range(3))
    return Plan(slots=slots, cost_sek=1.0, starts=2, below_reserve_kwh_slots=0.0)


def written(store):
    return [ln for batch in store.writes for ln in batch]


def history(rate_kw, days=None):
    """Flat contactor counters (always off) and an import counter rising at
    `rate_kw`, one point per slot over the load history window."""
    days = S.load_history_days if days is None else days
    n = days * 96
    t0 = START - SLOT * n
    pts = [t0 + SLOT * i for i in range(n)]
    out = {e: [(t, 0.0) for t in pts] for e in S.contactor_entities}
    out[S.import_entity] = [(t, i * rate_kw * 0.25) for i, t in enumerate(pts)]
    return out


class PowerLimit(unittest.TestCase):
    def test_no_limit_never_reads_import(self):
        store = FakeStore(prices=price_points(20), readings=sensors())
        got = read_inputs(store, S, NOW)
        self.assertIsNone(got.heater_kw)
        self.assertNotIn("no import history", got.notes)
        self.assertFalse([r for r in store.reads
                          if r[0] == "at_slots" and r[1] == S.import_entity])

    def test_limit_gives_per_slot_kw_and_no_slot_on_below_minimum(self):
        s = replace(S, max_house_kw=10.0)
        readings = {**sensors(), **history(8.0)}
        store = FakeStore(prices=price_points(20), readings=readings)
        got = read_inputs(store, s, NOW)
        self.assertEqual(len(got.heater_kw), len(got.starts))
        for kw in got.heater_kw:
            self.assertAlmostEqual(kw, 2.0)
        self.assertLess(max(got.heater_kw), s.min_heater_kw)
        self.assertNotIn("no import history", got.notes)
        result = run_once(store, s, NOW, dry_run=True)
        self.assertFalse(any(sl.on for sl in result.slots))

    def test_no_import_history_uses_full_heater_kw(self):
        s = replace(S, max_house_kw=10.0)
        store = FakeStore(prices=price_points(20), readings=sensors())
        got = read_inputs(store, s, NOW)
        self.assertEqual(got.heater_kw, (s.heater_kw,) * len(got.starts))
        self.assertIn("no import history", got.notes)

    def test_no_import_history_note_reaches_the_status(self):
        s = replace(S, max_house_kw=10.0)
        store = FakeStore(prices=price_points(20), readings=sensors())
        run_once(store, s, NOW)
        st = [ln for ln in written(store) if ln.startswith("planner_status,")]
        self.assertEqual(len(st), 1)
        self.assertIn("no import history", st[0])


class Publish(unittest.TestCase):
    def test_shadow(self):
        store = FakeStore()
        publish(store, make_plan(), replace(S, mode="shadow"))
        lines = written(store)
        self.assertEqual(len(store.writes), 1)
        self.assertEqual(len(lines), 6)
        shadow = [ln for ln in lines if ln.startswith("water_battery_shadow,type=bool ")]
        self.assertEqual(len(shadow), 3)
        self.assertIn("Planned=true", shadow[0])
        self.assertIn("Planned=false", shadow[1])
        self.assertFalse(any(ln.startswith("water_battery,") for ln in lines))
        plan = [ln for ln in lines if ln.startswith("water_battery_plan,mode=shadow ")]
        self.assertEqual(len(plan), 3)
        for f in ("expected_kwh=", "energy_kwh=", "load_kw=", "price="):
            self.assertIn(f, plan[0])

    def test_active(self):
        store = FakeStore()
        publish(store, make_plan(), replace(S, mode="active"))
        lines = written(store)
        active = [ln for ln in lines if ln.startswith("water_battery,type=bool ")]
        self.assertEqual(len(active), 3)
        self.assertIn("Planned=true", active[0])
        self.assertFalse(any(ln.startswith("water_battery_shadow") for ln in lines))
        self.assertEqual(
            len([ln for ln in lines if ln.startswith("water_battery_plan,mode=active ")]), 3)

    def test_no_emergency_field(self):
        for mode in ("shadow", "active"):
            store = FakeStore()
            publish(store, make_plan(), replace(S, mode=mode))
            self.assertTrue(written(store))
            for ln in written(store):
                self.assertNotIn("Emergency", ln)

    def test_dry_run_never_writes(self):
        store = FakeStore()
        publish(store, make_plan(), S, dry_run=True)
        self.assertEqual(store.writes, [])


def status_lines(store):
    return [ln for ln in written(store) if ln.startswith("planner_status,")]


class RunOnce(unittest.TestCase):
    def test_one_status_point_with_all_fields(self):
        store = FakeStore(prices=price_points(20), readings=sensors())
        self.assertIsNotNone(run_once(store, S, NOW))
        st = status_lines(store)
        self.assertEqual(len(st), 1)
        self.assertTrue(st[0].startswith("planner_status,mode=shadow "))
        for f in ("ok=", "message=", "tank_kwh=", "horizon_slots=", "cost_sek="):
            self.assertIn(f, st[0])
        self.assertIn("ok=true", st[0])
        self.assertTrue(any(ln.startswith("water_battery_shadow") for ln in written(store)))

    def test_stale_tank_is_not_ok(self):
        store = FakeStore(prices=price_points(20), readings=sensors(age_min=90))
        self.assertIsNotNone(run_once(store, S, NOW))
        st = status_lines(store)
        self.assertEqual(len(st), 1)
        self.assertIn("ok=false", st[0])
        self.assertIn("tank sensor stale", st[0])

    def test_missing_prices_is_not_ok(self):
        store = FakeStore(prices=[], readings=sensors())
        self.assertIsNone(run_once(store, S, NOW))
        st = status_lines(store)
        self.assertEqual(len(st), 1)
        self.assertIn("ok=false", st[0])
        self.assertIn('message="prices missing"', st[0])
        self.assertIn("horizon_slots=0.0", st[0])

    def test_short_horizon_returns_none_without_plan_line(self):
        store = FakeStore(prices=price_points(S.min_horizon_slots - 4),
                          readings=sensors())
        self.assertIsNone(run_once(store, S, NOW))
        self.assertEqual(len(written(store)), 1)
        self.assertEqual(len(status_lines(store)), 1)
        self.assertFalse(any(ln.startswith("water_battery") for ln in written(store)))

    def test_dry_run_never_writes(self):
        for prices in (price_points(20), []):
            store = FakeStore(prices=prices, readings=sensors())
            run_once(store, S, NOW, dry_run=True)
            self.assertEqual(store.writes, [])

    def test_store_down_raises_and_writes_nothing(self):
        class Down(FakeStore):
            def prices(self, start, stop):
                raise OSError("down")
        store = Down(readings=sensors())
        with self.assertRaises(OSError):
            run_once(store, S, NOW)
        self.assertEqual(store.writes, [])


RECENT_DROP = 0.01   # K per slot in the last load_history_days
OLD_DROP = 0.03      # K per slot before that


def weather_history(tank_days, outdoor=True, fallback=False):
    """Tank cooling (contactors always off) over `tank_days`, plus an outdoor
    series that starts a day before the fit window. Faster cooling before
    the load history window, so a profile from all of it differs."""
    n = tank_days * 96
    t0 = START - SLOT * n
    cut = START - timedelta(days=S.load_history_days)
    temp = 60.0
    tank = []
    for i in range(n):
        t = t0 + SLOT * i
        tank.append((t, temp))
        temp -= RECENT_DROP if t >= cut else OLD_DROP
    out = {S.top_entity: tank + sensors()[S.top_entity],
           S.bottom_entity: tank + sensors()[S.bottom_entity]}
    for e in S.contactor_entities:
        out[e] = [(t, 0.0) for t, _ in tank]
    o0 = START - timedelta(days=S.fit_history_days + 1)
    m = (START - o0) // SLOT
    temps = [(o0 + SLOT * i, -5.0 + 2.5 * ((i // 96) % 5)) for i in range(m)]
    if outdoor:
        out[S.outdoor_entity] = temps
    if fallback:
        key = f"{S.outdoor_fallback_entity}:{S.outdoor_fallback_field}"
        out[key] = temps
    return out


def cold_history(last_day_c=None, days=30):
    """Tank cools faster on colder days. `last_day_c` overrides the outdoor
    temperature of the last day only; the tank data stays the same."""
    n = days * 96
    t0 = START - SLOT * n
    def day_c(i):
        return -5.0 + 2.5 * ((i // 96) % 5)
    temp = 80.0
    tank, outdoor = [], []
    for i in range(n):
        t = t0 + SLOT * i
        tank.append((t, temp))
        temp -= 0.02 - 0.002 * day_c(i)
        c = day_c(i)
        if last_day_c is not None and i >= n - 96:
            c = last_day_c
        outdoor.append((t, c))
    out = {S.top_entity: tank + sensors()[S.top_entity],
           S.bottom_entity: tank + sensors()[S.bottom_entity],
           S.outdoor_entity: outdoor}
    for e in S.contactor_entities:
        out[e] = [(t, 0.0) for t, _ in tank]
    return out


def recent_kw(s):
    return RECENT_DROP * s.capacity_kwh_per_k / 0.25 * s.load_safety_factor


class LoadModels(unittest.TestCase):
    def test_hourly_store_calls_are_unchanged(self):
        s = replace(S, max_house_kw=10.0)
        store = FakeStore(prices=price_points(20), readings=weather_history(30))
        read_inputs(store, s, NOW)
        since = START - timedelta(days=s.load_history_days)
        old = NOW - timedelta(hours=3)
        want = [("prices", START - timedelta(hours=1), START + timedelta(hours=72)),
                ("latest", s.top_entity, old), ("latest", s.bottom_entity, old),
                ("at_slots", s.top_entity, since, START),
                ("at_slots", s.bottom_entity, since, START)]
        want += [("at_slots", e, since, START) for e in s.contactor_entities]
        want += [("at_slots", s.import_entity, since, START),
                 ("planned", START - timedelta(hours=1), START)]
        self.assertEqual(store.reads, want)

    def test_hourly_load_uses_only_recent_history(self):
        store = FakeStore(prices=price_points(20), readings=weather_history(30))
        got = read_inputs(store, S, NOW)
        for kw in got.load_kw:
            self.assertAlmostEqual(kw, recent_kw(S))
        self.assertFalse(any("load model" in n for n in got.notes))

    def test_outdoor_windows(self):
        s = replace(S, load_model="outdoor", max_house_kw=10.0)
        store = FakeStore(prices=price_points(20), readings=weather_history(30))
        read_inputs(store, s, NOW)
        fetch = START - timedelta(days=max(s.load_history_days, s.fit_history_days))
        since = START - timedelta(days=s.load_history_days)
        at = {r[1]: r[2:] for r in store.reads if r[0] == "at_slots"}
        for e in (s.top_entity, s.bottom_entity, *s.contactor_entities):
            self.assertEqual(at[e], (fetch, START))
        self.assertEqual(at[s.import_entity], (since, START))
        self.assertEqual(at[s.outdoor_entity],
                         (fetch - timedelta(days=1), START))

    def test_fit_window_follows_the_larger_setting(self):
        s = replace(S, load_model="outdoor", load_history_days=14,
                    fit_history_days=7)
        store = FakeStore(prices=price_points(20), readings=weather_history(30))
        read_inputs(store, s, NOW)
        at = {r[1]: r[2:] for r in store.reads if r[0] == "at_slots"}
        self.assertEqual(at[s.top_entity],
                         (START - timedelta(days=14), START))

    def _expected_model_kw(self, s, store_data, starts):
        stop = START
        fetch = START - timedelta(days=max(s.load_history_days, s.fit_history_days))
        def rows(e):
            return [r for r in store_data[e] if fetch <= r[0] < stop]
        top, bottom = rows(s.top_entity), rows(s.bottom_entity)
        off = off_slots([rows(e) for e in s.contactor_entities], s)
        b = dict(bottom)
        tm = [(t, (v + b[t]) / 2) for t, v in top if t in b]
        observed = observed_load(tm, off, s)
        series = [r for r in store_data[s.outdoor_entity]
                  if fetch - timedelta(days=1) <= r[0] < stop]
        model = loadmodel.fit(observed, series, START, s)
        self.assertIsNotNone(model)
        mean = trailing_mean(series, [START])[0]
        return loadmodel.predict(model, starts, mean, s)

    def test_outdoor_model_is_used(self):
        s = replace(S, load_model="outdoor")
        data = weather_history(30)
        got = read_inputs(FakeStore(prices=price_points(20), readings=data), s, NOW)
        want = self._expected_model_kw(s, data, got.starts)
        self.assertEqual(len(got.load_kw), len(got.starts))
        for a, b in zip(got.load_kw, want):
            self.assertAlmostEqual(a, b)
        self.assertGreater(abs(got.load_kw[0] - recent_kw(s)), 0.01)
        self.assertNotIn(FELL_BACK_NOTE, got.notes)
        self.assertFalse(any("outdoor" in n for n in got.notes))

    def test_hourly_matches_default_settings_baseline(self):
        data = weather_history(30)
        base_store = FakeStore(prices=price_points(20), readings=data)
        base = read_inputs(base_store, replace(Settings(), max_house_kw=10.0), NOW)
        store = FakeStore(prices=price_points(20), readings=data)
        got = read_inputs(store, replace(S, load_model="hourly",
                                         max_house_kw=10.0), NOW)
        self.assertEqual(store.reads, base_store.reads)
        self.assertEqual(got, base)

    def test_colder_last_day_gives_higher_load(self):
        s = replace(S, load_model="outdoor")
        mild = cold_history()
        cold = cold_history(last_day_c=-15.0)
        a = read_inputs(FakeStore(prices=price_points(20), readings=mild), s, NOW)
        b = read_inputs(FakeStore(prices=price_points(20), readings=cold), s, NOW)
        self.assertNotIn(FELL_BACK_NOTE, a.notes)
        self.assertNotIn(FELL_BACK_NOTE, b.notes)
        for lo, hi in zip(a.load_kw, b.load_kw):
            self.assertGreater(hi, lo)

    def test_run_once_outdoor_fallback_note_keeps_status_ok(self):
        s = replace(S, load_model="outdoor")
        store = FakeStore(prices=price_points(20),
                          readings=weather_history(30, outdoor=False,
                                                   fallback=True))
        self.assertIsNotNone(run_once(store, s, NOW))
        st = status_lines(store)
        self.assertEqual(len(st), 1)
        self.assertIn("ok=true", st[0])
        self.assertIn("outdoor from fallback", st[0])

    def test_outdoor_from_fallback_note(self):
        s = replace(S, load_model="outdoor")
        data = weather_history(30, outdoor=False, fallback=True)
        got = read_inputs(FakeStore(prices=price_points(20), readings=data), s, NOW)
        self.assertIn("outdoor from fallback", got.notes)
        self.assertNotIn(FELL_BACK_NOTE, got.notes)

    def test_missing_outdoor_falls_back_to_hourly(self):
        s = replace(S, load_model="outdoor")
        data = weather_history(30, outdoor=False)
        got = read_inputs(FakeStore(prices=price_points(20), readings=data), s, NOW)
        self.assertIn("no outdoor temperature", got.notes)
        self.assertIn(FELL_BACK_NOTE, got.notes)
        for kw in got.load_kw:
            self.assertAlmostEqual(kw, recent_kw(s))

    def test_too_little_history_falls_back_to_hourly(self):
        s = replace(S, load_model="outdoor")
        data = weather_history(1)   # 96 slots < loadmodel.MIN_SLOTS
        got = read_inputs(FakeStore(prices=price_points(20), readings=data), s, NOW)
        self.assertIn(FELL_BACK_NOTE, got.notes)
        self.assertNotIn("no outdoor temperature", got.notes)
        for kw in got.load_kw:
            self.assertAlmostEqual(kw, recent_kw(s))

    def test_fallback_notes_keep_status_ok(self):
        s = replace(S, load_model="outdoor")
        store = FakeStore(prices=price_points(20),
                          readings=weather_history(30, outdoor=False))
        self.assertIsNotNone(run_once(store, s, NOW))
        st = status_lines(store)
        self.assertEqual(len(st), 1)
        self.assertIn("ok=true", st[0])
        self.assertIn(FELL_BACK_NOTE, st[0])


RS = replace(S, load_model="radiators")
DEMAND_ID = "trv_kitchen_pi_heating_demand"


def radiator_history(fresh=True, demand_slots=None, last_day_pct=None,
                     days=30):
    """Tank cools faster on days with more valve demand (outdoor varies
    apart). `demand_slots` keeps only the newest demand slots (0: none);
    `last_day_pct` overrides the last day's demand, the tank stays the same."""
    n = days * 96
    t0 = START - SLOT * n
    def pct(i):
        return 20.0 + 10.0 * ((i // 96) % 5)
    temp = 80.0
    tank, outdoor, demand = [], [], []
    for i in range(n):
        t = t0 + SLOT * i
        tank.append((t, temp))
        temp -= 0.01 + 0.0004 * pct(i)
        outdoor.append((t, -4.0 + 3.0 * ((i // 96) % 3)))
        p = pct(i)
        if last_day_pct is not None and i >= n - 96:
            p = last_day_pct
        demand.append((t, p))
    if demand_slots is not None:
        demand = demand[len(demand) - demand_slots:] if demand_slots else []
    out = {S.top_entity: tank + sensors()[S.top_entity],
           S.bottom_entity: tank + sensors()[S.bottom_entity],
           S.outdoor_entity: outdoor, DEMAND_ID: demand}
    for e in S.contactor_entities:
        out[e] = [(t, 0.0) for t, _ in tank]
    if fresh:
        out["trv_kitchen_local_temperature"] = [(NOW - SLOT, 20.0)]
    return out


class RadiatorModel(unittest.TestCase):
    def _outdoor_kw(self, data):
        got = read_inputs(FakeStore(prices=price_points(20), readings=data),
                          replace(S, load_model="outdoor"), NOW)
        self.assertNotIn(FELL_BACK_NOTE, got.notes)
        return got.load_kw

    def _assert_outdoor_with_note(self, data):
        store = FakeStore(prices=price_points(20), readings=data)
        got = read_inputs(store, RS, NOW)
        self.assertIn(NO_DEMAND_NOTE, got.notes)
        self.assertNotIn(FELL_BACK_NOTE, got.notes)
        for a, b in zip(got.load_kw, self._outdoor_kw(data), strict=True):
            self.assertAlmostEqual(a, b)
        store = FakeStore(prices=price_points(20), readings=data)
        self.assertIsNotNone(run_once(store, RS, NOW))
        st = status_lines(store)
        self.assertEqual(len(st), 1)
        self.assertIn("ok=true", st[0])
        self.assertIn(NO_DEMAND_NOTE, st[0])

    def test_demand_is_fitted_and_predicted(self):
        data = radiator_history()
        store = FakeStore(prices=price_points(20), readings=data)
        got = read_inputs(store, RS, NOW)
        self.assertNotIn(NO_DEMAND_NOTE, got.notes)
        self.assertNotIn(FELL_BACK_NOTE, got.notes)
        fetch = START - timedelta(days=max(RS.load_history_days,
                                           RS.fit_history_days))
        self.assertIn(("at_slots", DEMAND_ID, fetch - timedelta(days=1), START),
                      store.reads)
        def rows(e, since=fetch):
            return [r for r in data[e] if since <= r[0] < START]
        off = off_slots([rows(e) for e in RS.contactor_entities], RS)
        b = dict(rows(RS.bottom_entity))
        observed = observed_load(
            [(t, (v + b[t]) / 2) for t, v in rows(RS.top_entity) if t in b],
            off, RS)
        series = rows(RS.outdoor_entity, fetch - timedelta(days=1))
        demand = rows(DEMAND_ID, fetch - timedelta(days=1))
        model = loadmodel.fit(observed, series, START, RS, demand=demand)
        self.assertIsNotNone(model)
        self.assertGreater(model.demand, 0.0)
        want = loadmodel.predict(
            model, got.starts, trailing_mean(series, [START])[0], RS,
            demand_mean=trailing_mean(demand, [START])[0])
        for a, w in zip(got.load_kw, want, strict=True):
            self.assertAlmostEqual(a, w)

        low = read_inputs(FakeStore(prices=price_points(20),
                                    readings=radiator_history(last_day_pct=10.0)),
                          RS, NOW)
        high = read_inputs(FakeStore(prices=price_points(20),
                                     readings=radiator_history(last_day_pct=90.0)),
                           RS, NOW)
        self.assertNotIn(NO_DEMAND_NOTE, low.notes)
        self.assertNotIn(NO_DEMAND_NOTE, high.notes)
        for lo, hi in zip(low.load_kw, high.load_kw, strict=True):
            self.assertGreaterEqual(hi, lo)
        self.assertGreater(sum(high.load_kw), sum(low.load_kw))

    def test_no_fresh_room_uses_outdoor(self):
        self._assert_outdoor_with_note(radiator_history(fresh=False))

    def test_no_demand_mean_uses_outdoor(self):
        self._assert_outdoor_with_note(radiator_history(demand_slots=0))

    def test_too_few_demand_slots_uses_outdoor(self):
        data = radiator_history(demand_slots=150)
        self.assertGreater(len(data[DEMAND_ID]), 24)
        self.assertLess(len(data[DEMAND_ID]), loadmodel.MIN_SLOTS)
        self._assert_outdoor_with_note(data)

    def test_default_load_model_is_hourly(self):
        self.assertEqual(Settings().load_model, "hourly")


class Clock:
    """Fake clock; `wait` advances it and stops after `stops` calls."""

    def __init__(self, stops):
        self.now = NOW
        self.stops = stops
        self.waits = []

    def __call__(self):
        return self.now

    def wait(self, seconds):
        self.waits.append(seconds)
        self.now += timedelta(seconds=seconds)
        return len(self.waits) >= self.stops


class FailingWrite(FakeStore):
    """Every write raises; `attempts` counts the tries."""

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.attempts = 0

    def write(self, lines):
        self.attempts += 1
        raise OSError("down")


class Serve(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.beat = os.path.join(tmp.name, "heartbeat")
        with open(self.beat, "w"):
            pass
        os.utime(self.beat, (1000, 1000))

    def good_store(self):
        return FakeStore(prices=price_points(20), readings=sensors())

    def test_wait_lengths_follow_slot_start_plus_offset(self):
        clock = Clock(stops=3)
        serve(self.good_store(), S, clock=clock, wait=clock.wait,
              heartbeat_path=self.beat)
        # 12:07 -> 12:15:20, then every 15-minute slot
        self.assertEqual(clock.waits, [8 * 60 + S.replan_offset_seconds,
                                       900, 900])

    def test_start_before_offset_replans_in_the_same_slot(self):
        clock = Clock(stops=2)
        clock.now = utc(2026, 1, 10, 12, 0) + timedelta(seconds=5)
        serve(self.good_store(), S, clock=clock, wait=clock.wait,
              heartbeat_path=self.beat)
        self.assertEqual(clock.waits, [S.replan_offset_seconds - 5, 900])

    def test_heartbeat_path_defaults_to_settings(self):
        clock = Clock(stops=1)
        serve(self.good_store(), replace(S, heartbeat_file=self.beat),
              clock=clock, wait=clock.wait)
        self.assertGreater(os.stat(self.beat).st_mtime, 1000)

    def test_runs_once_before_first_wait(self):
        store = self.good_store()
        clock = Clock(stops=1)
        serve(store, S, clock=clock, wait=clock.wait, heartbeat_path=self.beat)
        self.assertEqual(len(clock.waits), 1)
        self.assertEqual(len(store.writes), 2)  # plan, status

    def test_survives_run_once_exception_and_tries_failure_status(self):
        store = self.good_store()
        real = store.prices
        calls = []

        def prices(start, stop):
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("boom")
            return real(start, stop)

        store.prices = prices
        clock = Clock(stops=2)
        with self.assertLogs("energy_automation.planner.service", "ERROR"):
            serve(store, S, clock=clock, wait=clock.wait,
                  heartbeat_path=self.beat)
        self.assertEqual(len(clock.waits), 2)
        first = store.writes[0]
        self.assertEqual(len(first), 1)
        self.assertIn("planner_status", first[0])
        self.assertIn("ok=false", first[0].lower())
        self.assertIn("RuntimeError", first[0])
        self.assertGreater(len(store.writes), 1)  # second round planned

    def test_failing_status_write_is_ignored(self):
        store = FailingWrite(prices=price_points(20), readings=sensors())
        clock = Clock(stops=2)
        with self.assertLogs("energy_automation.planner.service", "ERROR"):
            serve(store, S, clock=clock, wait=clock.wait,
                  heartbeat_path=self.beat)
        self.assertEqual(len(clock.waits), 2)
        self.assertEqual(store.attempts, 4)  # plan + failure status, twice

    def test_heartbeat_changes_after_published_plan(self):
        clock = Clock(stops=1)
        serve(self.good_store(), S, clock=clock, wait=clock.wait,
              heartbeat_path=self.beat)
        self.assertGreater(os.stat(self.beat).st_mtime, 1000)

    def test_heartbeat_unchanged_after_failed_run(self):
        clock = Clock(stops=2)
        with self.assertLogs("energy_automation.planner.service", "ERROR"):
            serve(FailingWrite(prices=price_points(20), readings=sensors()),
                  S, clock=clock, wait=clock.wait, heartbeat_path=self.beat)
        self.assertEqual(os.stat(self.beat).st_mtime, 1000)

    def test_heartbeat_unchanged_without_prices(self):
        clock = Clock(stops=1)
        serve(FakeStore(readings=sensors()), S, clock=clock,
              wait=clock.wait, heartbeat_path=self.beat)
        self.assertEqual(os.stat(self.beat).st_mtime, 1000)


HS = replace(S, house_state=True)
KW_LOW = 0.1 * S.capacity_kwh_per_k * 4   # tank drop of 0.1 K per slot
KW_OLD = 0.5 * S.capacity_kwh_per_k * 4   # before load_history_days
HOUSE_MEASUREMENTS = ("room_heat", "house_heat")


def house_readings():
    """Tank, contactors (always off), hot water, outdoor and one room.

    The last `load_history_days` days drop 0.1 K per slot, with one hot
    water event at EVENT whose two slots drop 0.3 K. The two days before
    drop 0.5 K, so using them would raise the base load.
    """
    since = START - timedelta(days=S.load_history_days)
    first = since - timedelta(days=2)
    event = since + SLOT * 40
    n = int((START - first) / SLOT)
    times = [first + SLOT * i for i in range(n)]
    tank, hot = [], []
    level = 1000.0
    for t in times:
        tank.append((t, level))
        if t < since:
            level -= 0.5
        elif t in (event, event + SLOT):
            level -= 0.3
        else:
            level -= 0.1
        hot.append((t, 60.0 if t == event + SLOT else 50.0))
    out = sensors()
    out[S.top_entity] = tank + out[S.top_entity]
    out[S.bottom_entity] = tank + out[S.bottom_entity]
    for e in S.contactor_entities:
        out[e] = [(t, 100.0) for t in times]
    out[S.hot_water_entity] = hot
    out[S.outdoor_entity] = [(START - SLOT * 2, -3.0), (START - SLOT, -4.5)]
    out["trv_kitchen_local_temperature"] = [(NOW - SLOT, 20.0)]
    out["trv_kitchen:temperature"] = [(NOW - SLOT, 21.5)]
    return out


def measurement(ln):
    return ln.split(" ", 1)[0].split(",", 1)[0]


def fields(ln):
    body = ln.split(" ")[1]
    return {k: v for k, v in (kv.split("=", 1) for kv in body.split(","))}


def house_written(store):
    return [ln for ln in written(store) if measurement(ln) in HOUSE_MEASUREMENTS]


class HouseState(unittest.TestCase):
    def test_off_reads_and_writes_no_house_state(self):
        store = FakeStore(prices=price_points(20), readings=house_readings())
        self.assertIsNotNone(run_once(store, S, NOW))
        ids = {r[1] for r in store.reads if r[0] in ("latest", "at_slots")}
        ids |= {e for r in store.reads if r[0] == "latest_many" for e in r[1]}
        self.assertFalse(any(e.startswith("trv_") for e in ids))
        for e in (S.outdoor_entity, S.hot_water_entity,
                  *(e for _, e in S.room_temp_entities)):
            self.assertNotIn(e, ids)
        self.assertEqual(house_written(store), [])

    def test_on_writes_house_lines_after_plan_and_status(self):
        off = FakeStore(prices=price_points(20), readings=house_readings())
        on = FakeStore(prices=price_points(20), readings=house_readings())
        self.assertEqual(run_once(on, HS, NOW), run_once(off, S, NOW))
        self.assertEqual(on.writes[:-1], off.writes)
        last = on.writes[-1]
        self.assertEqual([measurement(ln) for ln in last],
                         ["room_heat", "house_heat"])
        self.assertIn("room=kitchen", last[0])
        self.assertEqual(float(fields(last[0])["deficit_k"]), 1.5)
        house = fields(last[1])
        self.assertEqual(float(house["outdoor_c"]), -4.5)
        self.assertEqual(float(house["rooms_fresh"]), 1.0)
        self.assertAlmostEqual(float(house["base_load_kw"]), KW_LOW)
        self.assertLess(float(house["base_load_kw"]), KW_OLD)
        self.assertGreater(float(house["hot_water_kwh_day"]), 0.0)
        since = START - timedelta(days=S.load_history_days)
        self.assertIn(("at_slots", S.hot_water_entity, since, START), on.reads)

    def test_failure_is_logged_and_plan_kept(self):
        class RoomsDown(FakeStore):
            def latest_many(self, *a, **kw):
                raise RuntimeError("down")

        class HouseWriteDown(FakeStore):
            def write(self, lines):
                if any(measurement(ln) in HOUSE_MEASUREMENTS for ln in lines):
                    raise RuntimeError("down")
                super().write(lines)

        off = FakeStore(prices=price_points(20), readings=house_readings())
        expected = run_once(off, S, NOW)
        for cls in (RoomsDown, HouseWriteDown):
            with self.subTest(cls.__name__):
                store = cls(prices=price_points(20), readings=house_readings())
                with self.assertLogs("energy_automation.planner.service",
                                     "ERROR") as logs:
                    got = run_once(store, HS, NOW)
                self.assertEqual(got, expected)
                self.assertEqual(store.writes, off.writes)
                self.assertTrue(any("house state failed" in m
                                    for m in logs.output))

    def test_dry_run_never_writes(self):
        class CountingStore(FakeStore):
            calls = 0

            def write(self, lines):
                self.calls += 1
                super().write(lines)

        store = CountingStore(prices=price_points(20), readings=house_readings())
        self.assertIsNotNone(run_once(store, HS, NOW, dry_run=True))
        self.assertEqual(store.calls, 0)
        self.assertEqual(store.writes, [])

    def test_only_known_measurements_are_written(self):
        allowed = {"water_battery", "water_battery_shadow", "water_battery_plan",
                   "planner_status", "room_heat", "house_heat"}
        for s in (HS, replace(HS, mode="active")):
            store = FakeStore(prices=price_points(20), readings=house_readings())
            run_once(store, s, NOW)
            got = {measurement(ln) for ln in written(store)}
            self.assertLessEqual(got, allowed)
            self.assertIn("house_heat", got)


DAY = utc(2026, 1, 9, 23, 0)  # local midnight, Europe/Stockholm in January
SP_END = utc(2026, 1, 10, 20, 0)
SETPOINT_MEASUREMENTS = {"climate", "climate_shadow", "room_setpoint"}


def day_prices(start=DAY, end=SP_END):
    n = int((end - start) / SLOT)
    return [(start + SLOT * i, 1.0 + (i % 7) / 10) for i in range(n)]


class Recording(FakeStore):
    """FakeStore that also records reads and writes in one ordered list."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.events = []

    def prices(self, start, stop):
        self.events.append(("prices", start, stop))
        return super().prices(start, stop)

    def latest(self, entity_id, since, **kw):
        self.events.append(("latest", entity_id))
        return super().latest(entity_id, since, **kw)

    def at_slots(self, entity_id, start, stop, **kw):
        self.events.append(("at_slots", entity_id))
        return super().at_slots(entity_id, start, stop, **kw)

    def write(self, lines):
        self.events.append(("write", tuple(measurement(ln) for ln in lines)))
        super().write(lines)


def setpoint_lines_of(store):
    return [ln for ln in written(store)
            if measurement(ln) in SETPOINT_MEASUREMENTS]


class PublishSetpoints(unittest.TestCase):
    def test_off_reads_and_writes_as_before(self):
        base = Recording(prices=day_prices(), readings=sensors())
        off = Recording(prices=day_prices(), readings=sensors())
        run_once(base, S, NOW)
        run_once(off, replace(S, setpoint_mode="off"), NOW)
        self.assertEqual(off.events, base.events)
        self.assertEqual(off.writes, base.writes)
        self.assertEqual(off.events[0], ("prices", START - timedelta(hours=1),
                                         START + timedelta(hours=72)))
        self.assertEqual(setpoint_lines_of(off), [])

    def test_on_writes_every_slot_in_one_call_before_tank_reads(self):
        tank = {S.top_entity, S.bottom_entity}
        # the last point also covers the three slots after its own
        want_times = [START + SLOT * i
                      for i in range(int((SP_END - START) / SLOT) + 3)]
        for mode, climate in (("shadow", "climate_shadow"),
                              ("active", "climate")):
            with self.subTest(mode):
                s = replace(S, setpoint_mode=mode)
                store = Recording(prices=day_prices(), readings=sensors())
                self.assertIsNotNone(run_once(store, s, NOW))
                self.assertEqual(store.events[0],
                                 ("prices", DAY - timedelta(hours=1),
                                  START + timedelta(hours=72)))
                calls = [i for i, w in enumerate(store.writes)
                         if set(m for m in map(measurement, w))
                         & SETPOINT_MEASUREMENTS]
                self.assertEqual(len(calls), 1)
                lines = store.writes[calls[0]]
                self.assertEqual({measurement(ln) for ln in lines},
                                 {climate, "room_setpoint"})
                times = [int(ln.rsplit(" ", 1)[1]) for ln in lines
                         if measurement(ln) == climate]
                self.assertEqual(times,
                                 [int(t.timestamp()) for t in want_times])
                rooms = [ln for ln in lines
                         if measurement(ln) == "room_setpoint"]
                self.assertEqual(len(rooms),
                                 len(want_times) * len(s.room_setpoints))
                self.assertTrue(all(f"mode={mode}" in ln for ln in rooms))
                first_write = next(i for i, e in enumerate(store.events)
                                   if e[0] == "write")
                first_tank = next(i for i, e in enumerate(store.events)
                                  if e[0] in ("latest", "at_slots")
                                  and e[1] in tank)
                self.assertLess(first_write, first_tank)
                self.assertTrue(set(store.events[first_write][1])
                                <= SETPOINT_MEASUREMENTS)

    def test_too_few_prices_writes_no_setpoint(self):
        s = replace(S, setpoint_mode="shadow")
        cases = {
            # the last point covers 4 slots: 15 slots from START
            "short": day_prices(end=START + SLOT * (S.min_horizon_slots - 4)),
            "before_now": day_prices(end=START - SLOT * 4),
            "none": [],
        }
        for name, prices in cases.items():
            with self.subTest(name):
                store = Recording(prices=prices, readings=sensors())
                run_once(store, s, NOW)
                self.assertEqual(setpoint_lines_of(store), [])

    def test_first_hours_without_price_start_at_first_priced_slot(self):
        s = replace(S, setpoint_mode="shadow")
        late = DAY + timedelta(hours=3)
        store = Recording(prices=day_prices(start=late), readings=sensors())
        run_once(store, s, NOW)
        n = int((SP_END - START) / SLOT) + 3
        climate = [ln for ln in setpoint_lines_of(store)
                   if measurement(ln) == "climate_shadow"]
        self.assertEqual(len(climate), n)

    def test_dry_run_never_writes(self):
        for mode in ("shadow", "active"):
            with self.subTest(mode):
                store = Recording(prices=day_prices(), readings=sensors())
                run_once(store, replace(S, setpoint_mode=mode), NOW,
                         dry_run=True)
                self.assertEqual(store.writes, [])

    def test_failure_note_joins_status(self):
        class SetpointWriteDown(Recording):
            def write(self, lines):
                if any(measurement(ln) in SETPOINT_MEASUREMENTS
                       for ln in lines):
                    raise RuntimeError("down")
                super().write(lines)

        class DayPricesDown(Recording):
            def prices(self, start, stop):
                if start == DAY - timedelta(hours=1):
                    raise RuntimeError("down")
                return super().prices(start, stop)

        s = replace(S, setpoint_mode="shadow")
        for name, cls, prices in (("planned", SetpointWriteDown, day_prices()),
                                  ("missing", DayPricesDown, [])):
            with self.subTest(name):
                store = cls(prices=prices, readings=sensors())
                with self.assertLogs("energy_automation.planner.service",
                                     "ERROR") as logs:
                    run_once(store, s, NOW)
                self.assertTrue(any("setpoints failed" in m
                                    for m in logs.output))
                st = [ln for ln in written(store)
                      if measurement(ln) == "planner_status"]
                self.assertEqual(len(st), 1)
                self.assertIn("setpoints failed", st[0])
                self.assertIn("ok=false", st[0])
                if name == "missing":
                    self.assertIn("prices missing", st[0])


def tank_now(now):
    t = now - timedelta(minutes=5)
    return {S.top_entity: [(t, 50.0)], S.bottom_entity: [(t, 40.0)]}


def local_day_prices(day, end):
    """Hourly prices from an hour before `day` to `end`, varied. The day's
    cheapest and dearest hours come first, so a range that slides with
    `now` gives other values."""
    n = int((end - day) / timedelta(hours=1)) + 1
    special = {1: 0.1, 2: 3.0}
    return [(day - timedelta(hours=1) + timedelta(hours=i),
             special.get(i, 0.5 + ((i * 5) % 11) / 10)) for i in range(n)]


def setpoint_points(store):
    """{(measurement and tags, time): fields} of the setpoint lines."""
    out = {}
    for ln in setpoint_lines_of(store):
        head, body, t = ln.split(" ")
        out[(head, int(t))] = body
    return out


class SetpointStability(unittest.TestCase):
    # (local midnight in UTC, next local midnight in UTC), Europe/Stockholm
    DAYS = {
        "winter": (utc(2026, 1, 9, 23), utc(2026, 1, 10, 23)),
        "spring": (utc(2026, 3, 28, 23), utc(2026, 3, 29, 22)),
        "autumn": (utc(2026, 10, 24, 22), utc(2026, 10, 25, 23)),
    }

    def test_shared_slots_get_equal_values(self):
        s = replace(S, setpoint_mode="shadow")
        for name, (day, end) in self.DAYS.items():
            with self.subTest(name):
                prices = local_day_prices(day, end)
                early = day + timedelta(minutes=7)
                late = end - timedelta(hours=6, minutes=8)
                got = []
                for now in (early, late):
                    store = FakeStore(prices=prices, readings=tank_now(now))
                    run_once(store, s, now)
                    got.append(setpoint_points(store))
                a, b = got
                shared = set(a) & set(b)
                self.assertTrue(shared)
                self.assertEqual(shared, set(b))
                self.assertLess(len(b), len(a))
                for k in shared:
                    self.assertEqual(a[k], b[k], k)
                homes = {v for (head, _), v in b.items()
                         if head.startswith("climate_shadow")}
                self.assertGreater(len(homes), 1)


class SetpointErrors(unittest.TestCase):
    def _plan_lines(self, store):
        return [ln for ln in written(store)
                if measurement(ln).startswith("water_battery")]

    def _assert_plan_kept_and_status_failed(self, store, s):
        base = FakeStore(prices=day_prices(), readings=sensors())
        expected = run_once(base, replace(s, setpoint_mode="off"), NOW)
        with self.assertLogs("energy_automation.planner.service", "ERROR"):
            got = run_once(store, s, NOW)
        self.assertEqual(got, expected)
        self.assertTrue(self._plan_lines(store))
        self.assertEqual(self._plan_lines(store), self._plan_lines(base))
        self.assertEqual(setpoint_lines_of(store), [])
        st = status_lines(store)
        self.assertEqual(len(st), 1)
        self.assertIn("setpoints failed", st[0])
        self.assertIn("ok=false", st[0])

    def test_failing_setpoint_write_keeps_tank_plan(self):
        class SetpointWriteDown(FakeStore):
            def write(self, lines):
                if any(measurement(ln) in SETPOINT_MEASUREMENTS
                       for ln in lines):
                    raise RuntimeError("down")
                super().write(lines)

        for mode in ("shadow", "active"):
            with self.subTest(mode):
                store = SetpointWriteDown(prices=day_prices(),
                                          readings=sensors())
                self._assert_plan_kept_and_status_failed(
                    store, replace(S, setpoint_mode=mode))

    def test_failing_setpoint_lines_keeps_tank_plan(self):
        store = FakeStore(prices=day_prices(), readings=sensors())
        with mock.patch.object(setpoints, "setpoint_lines",
                               side_effect=RuntimeError("bad")):
            self._assert_plan_kept_and_status_failed(
                store, replace(S, setpoint_mode="shadow"))

    def test_tank_read_failure_after_setpoints_are_written(self):
        class TankDown(FakeStore):
            def latest(self, entity_id, since, **kw):
                if entity_id in (S.top_entity, S.bottom_entity):
                    raise OSError("down")
                return super().latest(entity_id, since, **kw)

        store = TankDown(prices=day_prices(), readings=sensors())
        with self.assertRaises(OSError):
            run_once(store, replace(S, setpoint_mode="shadow"), NOW)
        self.assertEqual(len(store.writes), 1)
        self.assertTrue(setpoint_lines_of(store))
        self.assertEqual(setpoint_lines_of(store), written(store))


class ModePairs(unittest.TestCase):
    def test_climate_and_water_battery_follow_their_modes(self):
        modes = ("off", "shadow", "active")
        for mode in modes:
            for sp in modes:
                with self.subTest(mode=mode, setpoint_mode=sp):
                    s = replace(HS, mode=mode, setpoint_mode=sp)
                    store = FakeStore(prices=day_prices(),
                                      readings=house_readings())
                    self.assertIsNotNone(run_once(store, s, NOW))
                    got = {measurement(ln) for ln in written(store)}
                    self.assertEqual("climate" in got, sp == "active")
                    self.assertEqual("climate_shadow" in got, sp == "shadow")
                    self.assertEqual("water_battery" in got, mode == "active")
                    self.assertIn("house_heat", got)


if __name__ == "__main__":
    unittest.main()
