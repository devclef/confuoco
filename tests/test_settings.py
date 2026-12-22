import dataclasses
import json
import os
import tempfile
import unittest

from energy_automation.planner.settings import (
    DEFAULT_INFLUX_URL, DEFAULT_ROOM_SETPOINTS, RoomRule, Settings,
    influx_env, load_settings)


class SettingsTestCase(unittest.TestCase):
    def write(self, content):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        p = os.path.join(d.name, "settings.json")
        with open(p, "w", encoding="utf-8") as f:
            f.write(content if isinstance(content, str)
                    else json.dumps(content))
        return p

    def bad(self, data, key):
        with self.assertRaises(ValueError) as cm:
            load_settings(self.write(data))
        self.assertIn(key, str(cm.exception))


class TestDefaults(SettingsTestCase):
    def test_defaults(self):
        s = Settings()
        self.assertEqual(s.mode, "shadow")
        self.assertEqual(s.heater_kw, 10.5)
        self.assertIsNone(s.max_house_kw)
        self.assertIsInstance(s.contactor_entities, tuple)
        self.assertEqual(s.load_history_days, 3)

    def test_frozen(self):
        with self.assertRaises(dataclasses.FrozenInstanceError):
            Settings().mode = "active"

    def test_none_path(self):
        self.assertEqual(load_settings(None), Settings())

    def test_missing_file(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(
                load_settings(os.path.join(d, "none.json")), Settings())


class TestLoad(SettingsTestCase):
    def test_override_only_named(self):
        s = load_settings(self.write({"mode": "active", "heater_kw": 6}))
        self.assertEqual(s.mode, "active")
        self.assertEqual(s.heater_kw, 6)
        self.assertEqual(
            dataclasses.replace(s, mode="shadow", heater_kw=10.5), Settings())

    def test_contactors_tuple(self):
        s = load_settings(self.write({"contactor_entities": ["a", "b"]}))
        self.assertEqual(s.contactor_entities, ("a", "b"))

    def test_max_house_kw(self):
        self.assertIsNone(
            load_settings(self.write({"max_house_kw": None})).max_house_kw)
        self.assertEqual(
            load_settings(self.write({"max_house_kw": 12})).max_house_kw, 12)

    def test_unknown_key(self):
        self.bad({"bogus": 1}, "bogus")

    def test_wrong_types(self):
        self.bad({"heater_kw": "10"}, "heater_kw")
        self.bad({"load_history_days": 2.5}, "load_history_days")
        self.bad({"timezone": 3}, "timezone")
        self.bad({"mode": "auto"}, "mode")
        self.bad({"contactor_entities": "a"}, "contactor_entities")
        self.bad({"contactor_entities": []}, "contactor_entities")

    def test_bool_not_number(self):
        self.bad({"heater_kw": True}, "heater_kw")
        self.bad({"load_history_days": True}, "load_history_days")
        self.bad({"max_house_kw": False}, "max_house_kw")

    def test_ranges(self):
        for key, val in [
            ("capacity_kwh_per_k", 0), ("heater_kw", 0),
            ("max_house_kw", 0), ("reserve_penalty_sek_per_kwh", 0),
            ("energy_step_kwh", 0), ("contactor_on_kwh", 0),
            ("bottom_offset_c", -1), ("reserve_kwh", -1),
            ("min_heater_kw", -1), ("start_penalty_sek", -1),
            ("default_load_kw", -1), ("load_safety_factor", 0.4),
            ("load_safety_factor", 3.1), ("load_history_days", 0),
            ("load_history_days", 15), ("sensor_max_age_minutes", 0),
            ("min_horizon_slots", 0), ("replan_offset_seconds", -1),
            ("replan_offset_seconds", 601), ("heater_kw", float("inf")),
            ("heater_kw", float("nan")),
        ]:
            with self.subTest(key=key, val=val):
                self.bad(f'{{"{key}": {json.dumps(val)}}}', key)

    def test_cross_checks(self):
        self.bad({"tank_min_c": 50, "tank_max_c": 50}, "tank_max_c")
        self.bad({"min_heater_kw": 11}, "min_heater_kw")
        # usable_kwh = 1.9 * (59 - 34) = 47.5 with the defaults
        self.bad({"reserve_kwh": 47.6}, "reserve_kwh")
        self.assertEqual(load_settings(self.write({"reserve_kwh": 47.5})).reserve_kwh, 47.5)
        self.bad({"reserve_kwh": 10, "tank_max_c": 38}, "reserve_kwh")

    def test_top_level_not_object(self):
        self.bad([1, 2], "top level")


OLD_FIELDS = [
    "mode", "timezone", "capacity_kwh_per_k", "tank_min_c", "tank_max_c",
    "bottom_offset_c", "reserve_kwh", "heater_kw", "min_heater_kw",
    "max_house_kw", "start_penalty_sek", "reserve_penalty_sek_per_kwh",
    "energy_step_kwh", "load_history_days", "load_safety_factor",
    "default_load_kw", "sensor_max_age_minutes", "min_horizon_slots",
    "replan_offset_seconds", "heartbeat_file", "top_entity",
    "bottom_entity", "contactor_entities", "contactor_on_kwh",
    "import_entity",
]

NEW_DEFAULTS = {
    "load_model": "hourly",
    "fit_history_days": 28,
    "outdoor_entity": "outdoor_temperature",
    "outdoor_max_age_hours": 12,
    "outdoor_fallback_entity": "weather_home",
    "outdoor_fallback_field": "temperature",
    "outdoor_fallback_offset_c": 1.2,
    "house_state": False,
    "rooms": (
        "family_room", "dining_room", "den", "guest_room", "gym",
        "office", "kitchen", "laundry_room", "master_bedroom",
    ),
    "room_temp_entities": (
        ("guest_room", "guest_room_temperature"),
        ("laundry_room", "laundry_room_temperature"),
    ),
    "room_max_age_hours": 8,
    "hot_water_entity": "hot_water_outlet_temperature",
    "hot_water_rise_k": 4.0,
}

SETPOINT_FIELDS = [
    "setpoint_mode", "home_levels_c", "away_levels_c", "sleep_levels_c",
    "setpoint_min_c", "setpoint_max_c", "room_setpoints",
]


class TestHouseHeatDefaults(SettingsTestCase):
    def test_new_defaults(self):
        s = Settings()
        for key, val in NEW_DEFAULTS.items():
            with self.subTest(key=key):
                self.assertEqual(getattr(s, key), val)
        self.assertIs(s.house_state, False)

    def test_field_order(self):
        names = [f.name for f in dataclasses.fields(Settings)]
        self.assertEqual(names[:len(OLD_FIELDS)], OLD_FIELDS)
        self.assertEqual(names[len(OLD_FIELDS):],
                         list(NEW_DEFAULTS) + SETPOINT_FIELDS)


class TestHouseHeatLoad(SettingsTestCase):
    def test_each_value_stored(self):
        for key, val, want in [
            ("load_model", "outdoor", "outdoor"),
            ("fit_history_days", 14, 14),
            ("outdoor_entity", "fake_outdoor", "fake_outdoor"),
            ("outdoor_max_age_hours", 6, 6),
            ("outdoor_fallback_entity", "fake_weather", "fake_weather"),
            ("outdoor_fallback_field", "temp", "temp"),
            ("outdoor_fallback_offset_c", -2.5, -2.5),
            ("house_state", True, True),
            ("rooms", ["room_b", "room_a"], ("room_b", "room_a")),
            ("rooms", [], ()),
            ("room_temp_entities", {"room_b": "sensor_b", "room_a": "sensor_a"},
             (("room_a", "sensor_a"), ("room_b", "sensor_b"))),
            ("room_max_age_hours", 24, 24),
            ("hot_water_entity", "fake_hot_water", "fake_hot_water"),
            ("hot_water_rise_k", 2.5, 2.5),
        ]:
            with self.subTest(key=key, val=val):
                s = load_settings(self.write({key: val}))
                self.assertEqual(getattr(s, key), want)
                if isinstance(want, tuple):
                    self.assertIsInstance(getattr(s, key), tuple)
                self.assertEqual(
                    dataclasses.replace(s, **{key: getattr(Settings(), key)}),
                    Settings())

    def test_room_not_in_rooms_accepted(self):
        s = load_settings(self.write({
            "rooms": ["room_a"],
            "room_temp_entities": {"other_room": "sensor_x"}}))
        self.assertEqual(s.room_temp_entities, (("other_room", "sensor_x"),))

    def test_refusals(self):
        for key, val in [
            ("load_model", "linear"),
            ("house_state", 1), ("house_state", "true"),
            ("house_state", None),
            ("fit_history_days", 6), ("fit_history_days", 61),
            ("outdoor_max_age_hours", 0), ("outdoor_max_age_hours", 49),
            ("room_max_age_hours", 0), ("room_max_age_hours", 49),
            ("outdoor_fallback_offset_c", -10.5),
            ("outdoor_fallback_offset_c", 10.5),
            ("hot_water_rise_k", 0), ("hot_water_rise_k", -1),
            ("rooms", "room_a"), ("rooms", {"room_a": 1}),
            ("rooms", ["room_a", "room_a"]), ("rooms", ["bad-room"]),
            ("rooms", [""]), ("rooms", [3]),
            ("room_temp_entities", [["room_a", "sensor_a"]]),
            ("room_temp_entities", {"bad-room": "sensor_a"}),
            ("room_temp_entities", {"room_a": "bad-entity"}),
            ("room_temp_entities", {"room_a": ""}),
            ("room_temp_entities", {"room_a": 3}),
        ]:
            with self.subTest(key=key, val=val):
                self.bad({key: val}, key)


EXPECTED_ROOM_SETPOINTS = {
    "family_room": (("Sleep", 1.5), ("Sleep", 0.5), ("Away", 0.0)),
    "dining_room": (("Sleep", 1.5), ("Sleep", 0.5), ("Away", 0.0)),
    "office": (("Sleep", 1.5), ("Sleep", 0.5), ("Away", 0.0)),
    "kitchen": (("Sleep", 1.5), ("Sleep", 0.5), ("Away", 0.0)),
    "living_room": (("Sleep", 1.5), ("Sleep", 0.5), ("Away", 0.0)),
    "den": (("Sleep", -1.5), ("Sleep", -2.0), ("Away", 0.0)),
    "hobby_room": (("Sleep", -1.5), ("Sleep", -2.0), ("Away", 0.0)),
    "laundry_room": (("Sleep", -1.5), ("Sleep", -2.0), ("Away", 0.0)),
    "stairway_bottom": (("Sleep", -1.5), ("Sleep", -2.0), ("Away", 0.0)),
    "master_bedroom": (("Sleep", 1.5), (None, 18.0), ("Away", 0.0)),
    "guest_room": ((None, 19.0), (None, 20.5), ("Away", 0.0)),
}


class TestSetpointDefaults(SettingsTestCase):
    def test_defaults(self):
        s = Settings()
        self.assertEqual(s.setpoint_mode, "off")
        self.assertEqual(s.home_levels_c, (17.5, 18.0, 18.0, 18.5, 18.5))
        self.assertEqual(s.away_levels_c, (17.0, 17.0, 17.5))
        self.assertEqual(s.sleep_levels_c, (17.0, 17.5, 18.0, 18.5))
        self.assertEqual(s.setpoint_min_c, 5.0)
        self.assertEqual(s.setpoint_max_c, 23.0)
        self.assertIs(s.room_setpoints, DEFAULT_ROOM_SETPOINTS)

    def test_default_rules(self):
        rules = {r.room: r for r in DEFAULT_ROOM_SETPOINTS}
        self.assertEqual(len(DEFAULT_ROOM_SETPOINTS), 11)
        self.assertEqual(set(rules), set(EXPECTED_ROOM_SETPOINTS))
        self.assertNotIn("gym", rules)
        for room, (home, sleep, away) in EXPECTED_ROOM_SETPOINTS.items():
            with self.subTest(room=room):
                self.assertEqual(rules[room], RoomRule(room, home, sleep, away))

    def test_default_rules_sorted(self):
        rooms = [r.room for r in DEFAULT_ROOM_SETPOINTS]
        self.assertEqual(rooms, sorted(rooms))

    def test_rule_frozen(self):
        with self.assertRaises(dataclasses.FrozenInstanceError):
            DEFAULT_ROOM_SETPOINTS[0].home = (None, 30.0)


class TestSetpointLoad(SettingsTestCase):
    def test_values_stored(self):
        s = load_settings(self.write({
            "setpoint_mode": "shadow",
            "home_levels_c": [16, 17.5],
            "setpoint_min_c": 10, "setpoint_max_c": 21}))
        self.assertEqual(s.setpoint_mode, "shadow")
        self.assertEqual(s.home_levels_c, (16.0, 17.5))
        self.assertIsInstance(s.home_levels_c, tuple)
        self.assertEqual((s.setpoint_min_c, s.setpoint_max_c), (10, 21))
        self.assertEqual(s.away_levels_c, Settings().away_levels_c)

    def test_room_setpoints_replace_table(self):
        s = load_settings(self.write({"room_setpoints": {
            "room_b": {"home": ["Home", -0.5], "sleep": 16,
                       "away": ["Away", 0]},
            "room_a": {"home": 19.5, "sleep": ["Sleep", 1],
                       "away": ["Home", 2.5]},
        }}))
        self.assertEqual(s.room_setpoints, (
            RoomRule("room_a", (None, 19.5), ("Sleep", 1.0), ("Home", 2.5)),
            RoomRule("room_b", ("Home", -0.5), (None, 16.0), ("Away", 0.0)),
        ))
        self.assertIsInstance(s.room_setpoints, tuple)

    def test_empty_table(self):
        s = load_settings(self.write({"room_setpoints": {}}))
        self.assertEqual(s.room_setpoints, ())


def _rule(**parts):
    rule = {"home": ["Home", 0], "sleep": ["Sleep", 0], "away": ["Away", 0]}
    rule.update(parts)
    return {"room_setpoints": {"room_a": rule}}


class TestSetpointRefusals(SettingsTestCase):
    def bad_rule(self, data, part):
        with self.assertRaises(ValueError) as cm:
            load_settings(self.write(data))
        msg = str(cm.exception)
        self.assertIn("room_setpoints", msg)
        self.assertIn("room_a", msg)
        self.assertIn(part, msg)

    def test_unknown_mode(self):
        self.bad({"setpoint_mode": "auto"}, "setpoint_mode")

    def test_empty_levels(self):
        self.bad({"home_levels_c": []}, "home_levels_c")

    def test_falling_levels(self):
        self.bad({"away_levels_c": [18, 17.5]}, "away_levels_c")

    def test_level_below_5(self):
        self.bad({"sleep_levels_c": [4.5, 17]}, "sleep_levels_c")

    def test_level_above_25(self):
        self.bad({"home_levels_c": [18, 25.5]}, "home_levels_c")

    def test_min_above_max(self):
        self.bad({"setpoint_min_c": 20, "setpoint_max_c": 19},
                 "setpoint_min_c")

    def test_missing_key(self):
        data = _rule()
        del data["room_setpoints"]["room_a"]["away"]
        self.bad_rule(data, "away")

    def test_extra_key(self):
        self.bad_rule(_rule(party=["Home", 0]), "party")

    def test_unknown_level(self):
        self.bad_rule(_rule(home=["Comfort", 0]), "home")

    def test_boolean(self):
        self.bad_rule(_rule(sleep=True), "sleep")

    def test_boolean_offset(self):
        self.bad_rule(_rule(sleep=["Sleep", True]), "sleep")

    def test_offset_above_10(self):
        self.bad_rule(_rule(away=["Away", 10.5]), "away")

    def test_offset_below_minus_10(self):
        self.bad_rule(_rule(away=["Away", -10.5]), "away")


class TestInfluxEnv(SettingsTestCase):
    def test_all_set(self):
        env = {"INFLUX_URL": "http://fake:1", "INFLUX_ORG": "org-x",
               "INFLUX_TOKEN": "fake-token"}
        self.assertEqual(influx_env(env),
                         ("http://fake:1", "org-x", "fake-token"))

    def test_default_url(self):
        env = {"INFLUX_ORG": "org-x", "INFLUX_TOKEN": "fake-token"}
        self.assertEqual(influx_env(env)[0], DEFAULT_INFLUX_URL)
        env["INFLUX_URL"] = ""
        self.assertEqual(influx_env(env)[0], DEFAULT_INFLUX_URL)

    def test_missing_or_empty(self):
        for env, name in [
            ({"INFLUX_TOKEN": "t"}, "INFLUX_ORG"),
            ({"INFLUX_ORG": "", "INFLUX_TOKEN": "t"}, "INFLUX_ORG"),
            ({"INFLUX_ORG": "o"}, "INFLUX_TOKEN"),
            ({"INFLUX_ORG": "o", "INFLUX_TOKEN": ""}, "INFLUX_TOKEN"),
        ]:
            with self.subTest(env=env):
                with self.assertRaises(ValueError) as cm:
                    influx_env(env)
                self.assertIn(name, str(cm.exception))


if __name__ == "__main__":
    unittest.main()
