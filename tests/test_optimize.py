import dataclasses
import itertools
import math
import time
import unittest
from datetime import datetime, timedelta, timezone

from energy_automation.planner.optimize import plan, salvage_price, simulate
from energy_automation.planner.settings import Settings

UTC = timezone.utc
START = datetime(2026, 1, 1, tzinfo=UTC)


def starts(n):
    return [START + timedelta(minutes=15 * i) for i in range(n)]


class Simulate(unittest.TestCase):
    def setUp(self):
        self.s = Settings()
        self.usable = self.s.capacity_kwh_per_k * (
            self.s.tank_max_c - self.s.tank_min_c)

    def test_one_slot_on(self):
        plan = simulate(starts(1), [2.0], [2.0], [True], 10.0, self.s)
        slot = plan.slots[0]
        self.assertEqual(slot.start, START)
        self.assertTrue(slot.on)
        self.assertEqual(slot.price, 2.0)
        self.assertEqual(slot.load_kw, 2.0)
        self.assertEqual(slot.expected_kwh, 2.625)
        self.assertEqual(slot.energy_kwh, 12.125)
        self.assertEqual(plan.cost_sek, 5.25)
        self.assertEqual(plan.starts, 1)
        self.assertEqual(plan.below_reserve_kwh_slots, 0.0)

    def test_one_slot_off(self):
        plan = simulate(starts(1), [2.0], [2.0], [False], 10.0, self.s)
        slot = plan.slots[0]
        self.assertFalse(slot.on)
        self.assertEqual(slot.expected_kwh, 0.0)
        self.assertEqual(slot.energy_kwh, 9.5)
        self.assertEqual(plan.cost_sek, 0.0)
        self.assertEqual(plan.starts, 0)
        self.assertEqual(plan.below_reserve_kwh_slots, 0.0)

    def test_full_tank_draws_only_the_load(self):
        plan = simulate(starts(1), [2.0], [2.0], [True], self.usable,
                        self.s)
        slot = plan.slots[0]
        self.assertEqual(slot.expected_kwh, 0.5)
        self.assertEqual(slot.energy_kwh, self.usable)
        self.assertEqual(plan.cost_sek, 1.0)

    def test_empty_tank_with_load(self):
        plan = simulate(starts(1), [1.0], [2.0], [True], 0.0, self.s)
        slot = plan.slots[0]
        self.assertEqual(slot.expected_kwh, 2.625)
        self.assertEqual(slot.energy_kwh, 2.125)
        self.assertEqual(plan.below_reserve_kwh_slots, 2.875)

    def test_power_below_min_heater_kw_is_off(self):
        plan = simulate(starts(1), [1.0], [2.0], [True], 10.0, self.s,
                        heater_kw=[self.s.min_heater_kw - 0.1])
        self.assertFalse(plan.slots[0].on)
        self.assertEqual(plan.slots[0].expected_kwh, 0.0)
        self.assertEqual(plan.slots[0].energy_kwh, 9.5)
        self.assertEqual(plan.starts, 0)

    def test_power_at_min_heater_kw_is_on(self):
        plan = simulate(starts(1), [1.0], [0.0], [True], 0.0, self.s,
                        heater_kw=[self.s.min_heater_kw])
        self.assertTrue(plan.slots[0].on)
        self.assertEqual(plan.slots[0].expected_kwh, 1.0)

    def test_per_slot_heater_kw(self):
        plan = simulate(starts(2), [1.0, 1.0], [0.0, 0.0],
                        [True, True], 0.0, self.s, heater_kw=[6.0, 10.5])
        self.assertEqual(
            [slot.expected_kwh for slot in plan.slots], [1.5, 2.625])
        self.assertEqual(
            [slot.energy_kwh for slot in plan.slots], [1.5, 4.125])
        self.assertEqual(plan.cost_sek, 4.125)
        self.assertEqual(plan.starts, 1)

    def test_starts_count_was_on(self):
        on = [True, True, False, True]
        self.assertEqual(
            simulate(starts(4), [1.0] * 4, [0.0] * 4, on, 10.0,
                     self.s, was_on=False).starts,
            2)
        self.assertEqual(
            simulate(starts(4), [1.0] * 4, [0.0] * 4, on, 10.0,
                     self.s, was_on=True).starts,
            1)

    def test_below_reserve_kwh_slots_sums_each_slot(self):
        plan = simulate(starts(2), [1.0, 1.0], [0.0, 0.0],
                        [False, False], 4.0, self.s)
        self.assertEqual(plan.below_reserve_kwh_slots, 2.0)

    def test_salvage_price_one_price(self):
        self.assertAlmostEqual(salvage_price([2.0]), 1.9)

    def test_salvage_price_many_prices(self):
        prices = [1.0, 2.0, 3.0, 4.0]
        expected = 0.95 * 1.75
        self.assertAlmostEqual(salvage_price(prices), expected)

    def test_bad_input_raises(self):
        cases = [
            ((starts(1), [1.0], [1.0], [True, False]), {}),
            ((starts(1), [1.0], [1.0, 2.0], [True]), {}),
            ((starts(2), [1.0], [1.0, 2.0], [True, False]), {}),
            (([], [], [], []), {}),
            ((starts(1), [float("nan")], [1.0], [True]), {}),
            ((starts(1), [float("inf")], [1.0], [True]), {}),
            ((starts(1), [1.0], [float("nan")], [True]), {}),
            ((starts(1), [1.0], [float("inf")], [True]), {}),
            ((starts(1), [1.0], [-1.0], [True]), {}),
            ((starts(1), [1.0], [1.0], [True]),
             {"heater_kw": [10.5, 10.5]}),
        ]
        for args, kwargs in cases:
            with self.subTest(args=args, kwargs=kwargs):
                with self.assertRaises(ValueError):
                    simulate(*args, 0.0, self.s, **kwargs)


def total_cost(result, prices, s):
    """Energy + starts + reserve penalty - salvage, as `plan` minimises."""
    return (result.cost_sek + result.starts * s.start_penalty_sek
            + result.below_reserve_kwh_slots * s.reserve_penalty_sek_per_kwh
            - salvage_price(prices) * result.slots[-1].energy_kwh)


def choices(result):
    return [slot.on for slot in result.slots]


class Search(unittest.TestCase):
    def setUp(self):
        self.s = Settings()

    def test_plan_equals_simulate_of_its_choices(self):
        prices = [1.0, 0.2, 0.3, 2.0, 0.1, 1.5]
        loads = [2.0, 3.0, 1.0, 4.0, 2.5, 3.5]
        got = plan(starts(6), prices, loads, 6.0, self.s)
        again = simulate(starts(6), prices, loads, choices(got), 6.0,
                         self.s)
        self.assertEqual(got, again)

    def test_matches_brute_force_on_ten_slots(self):
        s = dataclasses.replace(self.s, energy_step_kwh=0.05)
        cases = [
            ([1.0, 0.9, 0.2, 0.1, 0.3, 1.2, 1.5, 0.4, 0.2, 1.0],
             [3.0, 3.0, 3.5, 4.0, 4.0, 3.0, 5.0, 5.0, 4.5, 4.0], 6.0),
            ([0.5, 0.5, 0.5, 0.4, 0.4, 0.4, 0.9, 0.9, 0.9, 0.3],
             [6.0, 1.0, 0.0, 6.0, 1.0, 0.0, 6.0, 1.0, 0.0, 6.0], 3.0),
            ([2.0, 0.1, 2.5, 0.1, 2.0, 0.2, 3.0, 0.1, 2.2, 0.3],
             [4.0, 4.0, 4.0, 4.0, 4.0, 4.0, 4.0, 4.0, 4.0, 4.0], 8.0),
        ]
        for prices, loads, energy0 in cases:
            with self.subTest(prices=prices):
                got = plan(starts(10), prices, loads, energy0, s)
                best = min(
                    total_cost(simulate(starts(10), prices, loads,
                                        list(on), energy0, s), prices, s)
                    for on in itertools.product((False, True), repeat=10))
                self.assertLessEqual(total_cost(got, prices, s),
                                     best + 0.02)

    def test_energy_between_levels_is_interpolated(self):
        s = dataclasses.replace(self.s, reserve_kwh=5.2)
        # 5.2 kWh sits between the 5.0 and 5.25 levels; valued at the exact
        # energy the tank stays at reserve, so the slot is off.
        got = plan(starts(1), [0.05], [0.0], 5.2, s)
        self.assertEqual(choices(got), [False])

    def test_coarse_energy_step_costs_about_the_same(self):
        # A 0.25 kWh step must not cost much more than 0.05 kWh.
        prices = [1.0 + 0.6 * math.sin(i / 5.0) + 0.2 * (i % 3)
                  for i in range(140)]
        coarse = dataclasses.replace(self.s, energy_step_kwh=0.25)
        fine = dataclasses.replace(self.s, energy_step_kwh=0.05)
        for load in (1.0, 1.7, 2.2, 2.5, 3.1, 3.8):
            with self.subTest(load=load):
                loads = [load] * 140
                got_coarse = total_cost(
                    plan(starts(140), prices, loads, 15.0, coarse),
                    prices, coarse)
                got_fine = total_cost(
                    plan(starts(140), prices, loads, 15.0, fine),
                    prices, fine)
                self.assertLessEqual(abs(got_coarse - got_fine), 0.10)

    def test_ties_go_to_off(self):
        s = dataclasses.replace(self.s, start_penalty_sek=0.0)
        got = plan(starts(4), [0.0] * 4, [0.0] * 4, 20.0, s)
        self.assertEqual(choices(got), [False] * 4)

    def test_same_inputs_give_an_equal_plan(self):
        prices = [1.0, 0.2, 0.3, 2.0, 0.1, 1.5, 0.8, 0.7]
        loads = [2.0, 3.0, 1.0, 4.0, 2.5, 3.5, 2.0, 2.0]
        first = plan(starts(8), prices, loads, 6.0, self.s)
        second = plan(starts(8), prices, loads, 6.0, self.s)
        self.assertEqual(first, second)

    def test_empty_tank_with_load_turns_first_slot_on(self):
        prices = [self.s.reserve_penalty_sek_per_kwh / 2] * 8
        got = plan(starts(8), prices, [1.0] * 8, 0.0, self.s)
        self.assertTrue(got.slots[0].on)

    def test_flat_price_limits_the_number_of_runs(self):
        s = dataclasses.replace(self.s, start_penalty_sek=0.05)
        loads = [1.0] * 96
        got = plan(starts(96), [1.0] * 96, loads, 0.0, s)
        usable = s.capacity_kwh_per_k * (s.tank_max_c - s.tank_min_c)
        limit = math.ceil(sum(loads) * 0.25 / usable) + 1
        on = choices(got)
        runs = sum(1 for i, x in enumerate(on)
                   if x and (i == 0 or not on[i - 1]))
        self.assertLessEqual(runs, limit)

    def test_long_horizon_is_fast(self):
        prices = [1.0 + 0.5 * math.sin(i / 7.0) for i in range(192)]
        loads = [2.0 + (i % 5) * 0.5 for i in range(192)]
        t0 = time.monotonic()
        plan(starts(192), prices, loads, 6.0, self.s)
        self.assertLess(time.monotonic() - t0, 5.0)

    def test_cheap_slots_are_chosen_over_dear_ones(self):
        s = dataclasses.replace(self.s, start_penalty_sek=0.0)
        prices = [5.0] * 8 + [0.1] * 8
        got = plan(starts(16), prices, [2.0] * 16, 6.0, s)
        on = choices(got)
        self.assertGreater(sum(on[8:]), sum(on[:8]))

    def test_tank_not_drained_at_end_when_last_prices_low(self):
        prices = [1.0] * 12 + [0.05] * 4
        got = plan(starts(16), prices, [2.0] * 16, 6.0, self.s)
        self.assertTrue(any(choices(got)[12:]))
        self.assertGreaterEqual(got.slots[-1].energy_kwh, 6.0)


if __name__ == "__main__":
    unittest.main()
