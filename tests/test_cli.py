"""Tests for the planner command line. Fake store, fixed now, env dict."""
import contextlib
import io
import dataclasses
import signal
import unittest
from datetime import timedelta
from unittest import mock

from energy_automation.planner import __main__ as cli
from energy_automation.planner.settings import Settings
from tests.fakes import FakeStore, utc
from tests.test_backtest import make_store
from tests.test_forecast_test import S as FT_SETTINGS, make_readings

SLOT = timedelta(minutes=15)
NOW = utc(2026, 1, 10, 12, 7)
START = utc(2026, 1, 10, 12, 0)
S = Settings()
ENV = {"INFLUX_ORG": "fake-org", "INFLUX_TOKEN": "fake-token"}


def good_store():
    t = NOW - timedelta(minutes=5)
    return FakeStore(
        prices=[(START + SLOT * i, 1.0 + i / 100) for i in range(20)],
        readings={S.top_entity: [(t, 50.0)], S.bottom_entity: [(t, 40.0)]})


def run(argv, **kw):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = cli.main(argv, **kw)
    return code, out.getvalue()


def run_both(argv, **kw):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(argv, **kw)
    return code, out.getvalue(), err.getvalue()


class Once(unittest.TestCase):
    def test_dry_run_prints_one_line_per_slot(self):
        store = good_store()
        code, text = run(["once", "--dry-run"], store=store, env=dict(ENV),
                         now=NOW)
        self.assertEqual(code, 0)
        slot_lines = [ln for ln in text.splitlines() if " price=" in ln]
        self.assertGreater(len(slot_lines), 0)
        self.assertIn("total:", text)
        self.assertEqual(store.writes, [])

    def test_no_prices_returns_1(self):
        code, text = run(["once"], store=FakeStore(), env=dict(ENV), now=NOW)
        self.assertEqual(code, 1)
        self.assertIn("no plan", text)

    def test_missing_token_returns_2(self):
        env = {"INFLUX_ORG": "fake-org"}
        code, text = run(["once"], env=env, now=NOW)
        self.assertEqual(code, 2)
        self.assertIn("INFLUX_TOKEN", text)


class OnceSetpointLevels(unittest.TestCase):
    def run_mode(self, mode):
        settings = dataclasses.replace(S, setpoint_mode=mode)
        patcher = mock.patch.object(cli, "load_settings",
                                    lambda path=None: settings)
        patcher.start()
        self.addCleanup(patcher.stop)
        store = good_store()
        code, text = run(["once", "--dry-run"], store=store, env=dict(ENV),
                         now=NOW)
        self.assertEqual(code, 0)
        self.assertIn("total:", text)
        self.assertEqual(store.writes, [])
        return text

    def test_dry_run_shadow_prints_current_levels(self):
        text = self.run_mode("shadow")
        lines = [ln for ln in text.splitlines() if ln.startswith("setpoints:")]
        self.assertEqual(len(lines), 1)
        _, at = cli.setpoint_rows(good_store(),
                                  dataclasses.replace(S, setpoint_mode="shadow"),
                                  NOW)[0]
        self.assertEqual(lines[0],
                         f"setpoints: Home={at['Home']:.1f} "
                         f"Away={at['Away']:.1f} Sleep={at['Sleep']:.1f}")

    def test_dry_run_off_prints_no_levels(self):
        text = self.run_mode("off")
        self.assertNotIn("setpoints:", text)
        self.assertNotIn("Home=", text)


class Backtest(unittest.TestCase):
    ARGV = ["backtest", "--start", "2026-01-10", "--end", "2026-01-12"]

    def test_prints_both_results_and_difference(self):
        code, text = run(self.ARGV, store=make_store(), env=dict(ENV), now=NOW)
        self.assertEqual(code, 0)
        self.assertIn("planner:", text)
        self.assertIn("legacy:", text)
        self.assertIn("difference:", text)
        self.assertEqual(text.count("mean_price="), 2)
        self.assertIn("SEK", text)
        self.assertIn("%", text)

    def test_bad_date_returns_2(self):
        for bad in ("2026-13-40", "yesterday"):
            store = make_store()
            code, text = run(["backtest", "--start", bad, "--end", "2026-01-12"],
                             store=store, env=dict(ENV), now=NOW)
            self.assertEqual(code, 2)
            self.assertIn("error", text)
            self.assertEqual(store.writes, [])

    def test_end_before_start_returns_2(self):
        code, _ = run(["backtest", "--start", "2026-01-12", "--end", "2026-01-10"],
                      store=make_store(), env=dict(ENV), now=NOW)
        self.assertEqual(code, 2)

    def test_writes_nothing(self):
        store = make_store()
        run(self.ARGV, store=store, env=dict(ENV), now=NOW)
        self.assertEqual(store.writes, [])


class ForecastTestCommand(unittest.TestCase):
    ARGV = ["forecast-test", "--start", "2026-01-13", "--end", "2026-01-16"]

    def setUp(self):
        patcher = mock.patch.object(cli, "load_settings",
                                    lambda path=None: FT_SETTINGS)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_good_data_prints_six_lines(self):
        store = FakeStore(readings=make_readings())
        code, text, err = run_both(self.ARGV, store=store, env=dict(ENV),
                                   now=NOW)
        self.assertEqual(code, 0, err)
        lines = [ln for ln in text.splitlines() if " mae=" in ln]
        self.assertEqual(len(lines), 6)
        for model in ("hourly", "outdoor", "radiators"):
            for hours in (6, 24):
                self.assertTrue(any(ln.startswith(f"{model} {hours}h:")
                                    for ln in lines))
        self.assertIn("bias=", text)
        self.assertEqual(store.writes, [])

    def test_bad_date_returns_2(self):
        for argv in (["forecast-test", "--start", "2026-13-40",
                      "--end", "2026-01-16"],
                     ["forecast-test", "--start", "2026-01-16",
                      "--end", "2026-01-13"]):
            with self.subTest(argv=argv):
                code, text, err = run_both(argv, store=FakeStore(),
                                           env=dict(ENV), now=NOW)
                self.assertEqual(code, 2)
                self.assertIn("error", err)
                self.assertNotIn(" mae=", text)

    def test_no_usable_origin_returns_2(self):
        store = FakeStore(readings=make_readings())
        code, text, err = run_both(
            ["forecast-test", "--start", "2025-06-01", "--end", "2025-06-03"],
            store=store, env=dict(ENV), now=NOW)
        self.assertEqual(code, 2)
        self.assertIn("error", err)
        self.assertNotIn(" mae=", text)
        self.assertEqual(store.writes, [])


class Signals(unittest.TestCase):
    def test_handler_sets_stop_event(self):
        saved = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGINT)}
        self.addCleanup(lambda: [signal.signal(s, h) for s, h in saved.items()])
        seen = {}

        def fake_serve(store, settings, *, clock, wait, heartbeat_path):
            seen["before"] = wait(0)
            signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)
            seen["after"] = wait(0)

        with mock.patch.object(cli, "serve", fake_serve):
            code, _ = run(["serve"], store=good_store(), env=dict(ENV), now=NOW)
        self.assertEqual(code, 0)
        self.assertFalse(seen["before"])
        self.assertTrue(seen["after"])


if __name__ == "__main__":
    unittest.main()
