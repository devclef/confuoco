"""Tests for planner.house: rooms and the house's lines. Fake store, fixed now."""
import inspect
import unittest
from dataclasses import FrozenInstanceError, replace
from datetime import timedelta

from energy_automation.planner.house import (Room, demand_series, house_lines, read_rooms,
                                           split_load)
from energy_automation.planner.settings import Settings
from tests.fakes import FakeStore, utc

NOW = utc(2026, 1, 10, 12, 7)
TS = int(NOW.timestamp())
S = replace(Settings(), rooms=("kitchen", "gym", "guest_room"),
            room_temp_entities=(("guest_room", "fake_guest_temperature"),),
            room_max_age_hours=8)


def ago(hours):
    return NOW - timedelta(hours=hours)


def parse(text):
    """(measurement, tags, fields, time) of one line without escaped characters."""
    head, body, ts = text.split(" ")
    measurement, *tags = head.split(",")
    return (measurement, dict(t.split("=") for t in tags),
            {k: float(v) for k, v in (f.split("=") for f in body.split(","))}, int(ts))


class Signatures(unittest.TestCase):
    def test_signatures(self):
        self.assertEqual(list(inspect.signature(read_rooms).parameters),
                         ["store", "s", "now"])
        self.assertEqual(list(inspect.signature(house_lines).parameters),
                         ["rooms", "outdoor_c", "split", "now", "s"])
        self.assertEqual(list(inspect.signature(split_load).parameters),
                         ["observed", "hot_water", "s"])
        room = Room("kitchen", 20.0, 21.0, 30.0)
        with self.assertRaises(FrozenInstanceError):
            room.temp_c = 1.0


class ReadRooms(unittest.TestCase):
    def test_four_reads_with_their_windows(self):
        store = FakeStore()
        read_rooms(store, S, NOW)
        since = ago(8)
        self.assertEqual(store.reads, [
            ("latest_many", ("trv_kitchen_local_temperature", "trv_gym_local_temperature",
                             "trv_guest_room_local_temperature"), since, "value"),
            ("latest_many", ("fake_guest_temperature",), since, "value"),
            ("latest_many", ("trv_kitchen", "trv_gym", "trv_guest_room"), since,
             "temperature"),
            ("latest_many", ("trv_kitchen_pi_heating_demand", "trv_gym_pi_heating_demand",
                             "trv_guest_room_pi_heating_demand"), ago(24), "value"),
        ])

    def test_fresh_rooms_in_settings_order(self):
        store = FakeStore(readings={
            "trv_gym_local_temperature": [(ago(1), 18.0)],
            "trv_kitchen_local_temperature": [(ago(2), 21.5)],
            "trv_kitchen:temperature": [(ago(3), 22.0)],
            "trv_kitchen_pi_heating_demand": [(ago(20), 40.0)],
        })
        self.assertEqual(read_rooms(store, S, NOW), [
            Room("kitchen", 21.5, 22.0, 40.0),
            Room("gym", 18.0, None, None),
        ])

    def test_stale_valve_with_fresh_override_is_left_out(self):
        store = FakeStore(readings={
            "trv_guest_room_local_temperature": [(ago(9), 23.0)],
            "fake_guest_temperature": [(ago(1), 19.0)],
        })
        self.assertEqual(read_rooms(store, S, NOW), [])

    def test_fresh_override_replaces_valve_temperature(self):
        store = FakeStore(readings={
            "trv_guest_room_local_temperature": [(ago(1), 23.0)],
            "fake_guest_temperature": [(ago(1), 19.0)],
        })
        self.assertEqual(read_rooms(store, S, NOW)[0].temp_c, 19.0)

    def test_missing_or_stale_override_keeps_valve_temperature(self):
        for override in ({}, {"fake_guest_temperature": [(ago(9), 19.0)]}):
            with self.subTest(override=override):
                store = FakeStore(readings={
                    "trv_guest_room_local_temperature": [(ago(1), 23.0)], **override})
                self.assertEqual(read_rooms(store, S, NOW)[0].temp_c, 23.0)

    def test_old_demand_is_none(self):
        store = FakeStore(readings={
            "trv_gym_local_temperature": [(ago(1), 18.0)],
            "trv_gym_pi_heating_demand": [(ago(25), 50.0)],
        })
        self.assertIsNone(read_rooms(store, S, NOW)[0].demand_pct)


class HouseLines(unittest.TestCase):
    def test_room_and_house_lines(self):
        rooms = [Room("kitchen", 20.0, 21.0, 40.0), Room("gym", 18.0, 21.0, 60.0)]
        got = [parse(x) for x in house_lines(rooms, -3.5, (1.2, 6.0), NOW, S)]
        self.assertEqual(got, [
            ("room_heat", {"mode": "shadow", "room": "kitchen"},
             {"temp_c": 20.0, "setpoint_c": 21.0, "demand_pct": 40.0, "deficit_k": 1.0}, TS),
            ("room_heat", {"mode": "shadow", "room": "gym"},
             {"temp_c": 18.0, "setpoint_c": 21.0, "demand_pct": 60.0, "deficit_k": 3.0}, TS),
            ("house_heat", {"mode": "shadow"},
             {"outdoor_c": -3.5, "demand_pct": 50.0, "deficit_k": 2.0, "rooms_fresh": 2.0,
              "rooms_total": 3.0, "base_load_kw": 1.2, "hot_water_kwh_day": 6.0}, TS),
        ])

    def test_mode_tag_follows_settings(self):
        lines = house_lines([], None, None, NOW, replace(S, mode="active"))
        self.assertEqual(parse(lines[0])[1], {"mode": "active"})

    def test_none_fields_are_left_out(self):
        rooms = [Room("kitchen", 20.0, None, None), Room("gym", 18.0, 21.0, None)]
        got = [parse(x) for x in house_lines(rooms, None, None, NOW, S)]
        self.assertEqual(got[0][2], {"temp_c": 20.0})
        self.assertEqual(got[1][2], {"temp_c": 18.0, "setpoint_c": 21.0, "deficit_k": 3.0})
        self.assertEqual(got[2][2], {"deficit_k": 3.0, "rooms_fresh": 2.0, "rooms_total": 3.0})

    def test_no_fresh_rooms_still_counts(self):
        got = [parse(x) for x in house_lines([], None, None, NOW, S)]
        self.assertEqual(got, [
            ("house_heat", {"mode": "shadow"}, {"rooms_fresh": 0.0, "rooms_total": 3.0}, TS)])


T0 = utc(2026, 1, 9, 8, 0)


def slot(i):
    return T0 + timedelta(minutes=15 * i)


def tank(rises):
    """Hot water readings at slot(0)..slot(len(rises)), rising by `rises`."""
    out, value = [(slot(0), 50.0)], 50.0
    for i, r in enumerate(rises, 1):
        value += r
        out.append((slot(i), value))
    return out


class SplitLoad(unittest.TestCase):
    def test_marks_by_own_rise_and_by_previous_rise(self):
        # Slot 1 rises 4 K (event by own rise), slot 2 follows it (event by
        # the previous rise). Slots 0 and 3 are the base.
        observed = [(slot(0), 1.0), (slot(1), 5.0), (slot(2), 9.0), (slot(3), 3.0)]
        base, kwh_day = split_load(observed, tank([0.0, 4.0, 0.0, 0.0]), S)
        self.assertEqual(base, 2.0)
        self.assertEqual(kwh_day, ((5.0 - 2.0) + (9.0 - 2.0)) * 0.25 * 96 / 4)

    def test_rise_below_threshold_is_not_an_event(self):
        observed = [(slot(0), 1.0), (slot(1), 3.0)]
        self.assertEqual(split_load(observed, tank([3.9, 0.0]), S), (2.0, 0.0))

    def test_slot_without_own_rise_is_left_out(self):
        # No reading at slot(3), so slot 2 has no rise and its 100 kW is unused.
        observed = [(slot(0), 2.0), (slot(1), 2.0), (slot(2), 100.0)]
        hw = tank([0.0, 0.0])
        self.assertEqual(split_load(observed, hw, S), (2.0, 0.0))

    def test_none_without_observed_slots(self):
        self.assertIsNone(split_load([], tank([0.0, 5.0]), S))

    def test_none_without_hot_water_readings(self):
        self.assertIsNone(split_load([(slot(0), 2.0), (slot(1), 3.0)], [], S))

    def test_none_with_event_slots_only(self):
        observed = [(slot(0), 4.0), (slot(1), 5.0)]
        self.assertIsNone(split_load(observed, tank([6.0, 0.0]), S))

    def test_known_base_with_one_shower(self):
        # Eight slots at 2 kW, a shower adds 3 kW and 2 kW in slots 3 and 4.
        kws = [2.0, 2.0, 2.0, 5.0, 4.0, 2.0, 2.0, 2.0]
        observed = [(slot(i), kw) for i, kw in enumerate(kws)]
        hw = tank([0.0, 0.0, 0.0, 6.0, 0.0, 0.0, 0.0, 0.0])
        # (3 + 2) kW * 0.25 h = 1.25 kWh over 8 slots = 1/12 day -> 15 kWh/day.
        self.assertEqual(split_load(observed, hw, S), (2.0, 15.0))


class DemandSeries(unittest.TestCase):
    SINCE = utc(2026, 1, 9, 0, 0)
    STOP = utc(2026, 1, 9, 1, 0)

    def q(self, i):
        return self.SINCE + timedelta(minutes=15 * i)

    def store(self):
        return FakeStore(readings={
            "trv_kitchen_pi_heating_demand": [(self.q(0), 40.0), (self.q(1), 10.0)],
            "trv_gym_pi_heating_demand": [(self.q(0), 60.0), (self.q(2), 30.0)],
        })

    def test_mean_one_room_and_missing_slot(self):
        got = demand_series(self.store(), S, ("kitchen", "gym"), self.SINCE, self.STOP)
        # Both rooms at slot 0; one room at slots 1 and 2; none at slot 3.
        self.assertEqual(got, [(self.q(0), 50.0), (self.q(1), 10.0), (self.q(2), 30.0)])

    def test_reads_each_room_over_range(self):
        store = self.store()
        demand_series(store, S, ("kitchen", "gym"), self.SINCE, self.STOP)
        self.assertEqual(store.reads, [
            ("at_slots", "trv_kitchen_pi_heating_demand", self.SINCE, self.STOP),
            ("at_slots", "trv_gym_pi_heating_demand", self.SINCE, self.STOP)])

    def test_empty_room_list(self):
        self.assertEqual(demand_series(self.store(), S, (), self.SINCE, self.STOP), [])

    def test_room_without_data_is_ignored(self):
        got = demand_series(self.store(), S, ("guest_room", "kitchen"),
                            self.SINCE, self.STOP)
        self.assertEqual(got, [(self.q(0), 40.0), (self.q(1), 10.0)])


if __name__ == "__main__":
    unittest.main()
