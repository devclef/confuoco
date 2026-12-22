import ast
import dataclasses
import os
import unittest
from datetime import datetime, timedelta, timezone

from energy_automation.planner.settings import RoomRule, Settings
from energy_automation.planner.setpoints import (level, levels, room_targets,
                                              setpoint_lines)

T0 = datetime(2026, 1, 5, 12, 0, tzinfo=timezone.utc)
SLOT = timedelta(minutes=15)


class Level(unittest.TestCase):
    def test_price_bands(self):
        temps = (17.0, 17.5, 18.0, 18.5)
        cases = [(0, 18.5), (1, 18.5), (1.01, 18.0), (2, 18.0),
                 (3, 17.5), (3.01, 17.0), (4, 17.0)]
        for price, want in cases:
            with self.subTest(price=price):
                self.assertEqual(level(price, 0, 4, temps), want)

    def test_flat_price_gives_middle(self):
        self.assertEqual(level(2, 2, 2, (17.0, 17.5, 18.0, 18.5)), 18.0)


class Levels(unittest.TestCase):
    def test_range_includes_earlier_slots_but_returns_from_start(self):
        s = Settings(home_levels_c=(17.0, 18.0), away_levels_c=(16.0, 17.0),
                     sleep_levels_c=(15.0, 16.0))
        prices = [(T0 + 2 * SLOT, 2.0), (T0, 0.0), (T0 + SLOT, 4.0),
                  (T0 + 3 * SLOT, 1.0)]
        got = levels(prices, T0 + 2 * SLOT, s)
        self.assertEqual(got, [
            (T0 + 2 * SLOT, {"Home": 18.0, "Away": 17.0, "Sleep": 16.0}),
            (T0 + 3 * SLOT, {"Home": 18.0, "Away": 17.0, "Sleep": 16.0}),
        ])
        # Without the earlier slots the range is 1..2 and 2.0 is dear.
        only = levels(prices[:1] + prices[3:], T0 + 2 * SLOT, s)
        self.assertEqual(only[0][1]["Home"], 17.0)


class RoomTargets(unittest.TestCase):
    def test_default_rules(self):
        got = room_targets({"Home": 18.0, "Away": 17.0, "Sleep": 17.0},
                           Settings())
        self.assertEqual(got["kitchen"],
                         {"home": 18.5, "sleep": 17.5, "away": 17.0})
        self.assertEqual(got["den"],
                         {"home": 15.5, "sleep": 15.0, "away": 17.0})
        self.assertEqual(got["guest_room"],
                         {"home": 19.0, "sleep": 20.5, "away": 17.0})
        self.assertEqual(got["master_bedroom"],
                         {"home": 18.5, "sleep": 18.0, "away": 17.0})
        self.assertNotIn("gym", got)

    def test_clamps_to_min_and_max(self):
        s = dataclasses.replace(
            Settings(), setpoint_min_c=10.0, setpoint_max_c=20.0,
            room_setpoints=(RoomRule("lab", ("Home", 5.0), (None, 4.0),
                                     ("Away", 0.0)),))
        got = room_targets({"Home": 18.0, "Away": 15.0, "Sleep": 17.0}, s)
        self.assertEqual(got, {"lab": {"home": 20.0, "sleep": 10.0,
                                       "away": 15.0}})


ROWS = [(T0, {"Home": 18.0, "Away": 17.0, "Sleep": 17.0})]
LAB = (RoomRule("lab", ("Home", 0.5), ("Sleep", 0.0), (None, 16.0)),)
TS = str(int(T0.timestamp()))


class SetpointLines(unittest.TestCase):
    def settings(self, mode, rooms=LAB):
        s = dataclasses.replace(Settings(), setpoint_mode=mode)
        if rooms is None:  # keep the default rules
            return s
        return dataclasses.replace(s, room_setpoints=rooms)

    def test_shadow_writes_climate_shadow_only(self):
        got = setpoint_lines(ROWS, self.settings("shadow"))
        self.assertEqual(got, [
            "climate_shadow,type=temp Home=18.0,Away=17.0,Sleep=17.0 " + TS,
            "room_setpoint,mode=shadow,room=lab "
            "home=18.5,sleep=17.0,away=16.0 " + TS,
        ])
        self.assertFalse(any(x.startswith("climate,") for x in got))

    def test_active_writes_climate(self):
        got = setpoint_lines(ROWS, self.settings("active"))
        self.assertEqual(got, [
            "climate,type=temp Home=18.0,Away=17.0,Sleep=17.0 " + TS,
            "room_setpoint,mode=active,room=lab "
            "home=18.5,sleep=17.0,away=16.0 " + TS,
        ])

    def test_one_room_line_per_room_and_slot(self):
        rows = ROWS + [(T0 + SLOT, {"Home": 19.0, "Away": 17.0,
                                    "Sleep": 18.0})]
        got = setpoint_lines(rows, self.settings("shadow", rooms=None))
        rooms = [x for x in got if x.startswith("room_setpoint,")]
        self.assertEqual(len(rooms), 2 * len(Settings().room_setpoints))
        self.assertTrue(all(",mode=shadow,room=" in x for x in rooms))

    def test_no_rooms_writes_no_room_lines(self):
        got = setpoint_lines(ROWS, self.settings("active", rooms=()))
        self.assertEqual(got, [
            "climate,type=temp Home=18.0,Away=17.0,Sleep=17.0 " + TS])

    def test_off_writes_nothing(self):
        self.assertEqual(setpoint_lines(ROWS, self.settings("off")), [])


LEGACY = {"heat_plan", "heating_plan", "tibber_api", "influxdb",
          "tibber_price_helpers"}


class NoLegacyImports(unittest.TestCase):
    def test_imports(self):
        path = os.path.join(os.path.dirname(__file__), os.pardir,
                            "energy_automation", "planner", "setpoints.py")
        with open(path, encoding="utf-8") as f:
            tree = ast.parse(f.read())
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                if node.level:
                    continue  # relative: inside planner
                names = [node.module or ""]
            else:
                continue
            for name in names:
                with self.subTest(name=name):
                    self.assertNotIn(name.split(".")[0], LEGACY)
                    if name.startswith("energy_automation"):
                        self.assertTrue(name.startswith(
                            "energy_automation.planner"))


if __name__ == "__main__":
    unittest.main()
