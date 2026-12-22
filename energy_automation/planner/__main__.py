"""Command line: `python -m energy_automation.planner once|serve`. Standard library only."""
from __future__ import annotations

import argparse
import logging
import os
import signal
import sys
import threading
from collections.abc import Mapping, Sequence
from datetime import date, datetime, time
from zoneinfo import ZoneInfo

from energy_automation.planner.backtest import backtest
from energy_automation.planner.forecast_test import forecast_test
from energy_automation.planner.service import run_once, serve, setpoint_rows
from energy_automation.planner.settings import influx_env, load_settings


def _print_plan(plan, tz: ZoneInfo) -> None:
    for slot in plan.slots:
        print(f"{slot.start.astimezone(tz):%Y-%m-%d %H:%M} "
              f"{'on' if slot.on else 'off'} price={slot.price:.3f} "
              f"load={slot.load_kw:.2f} expected={slot.expected_kwh:.2f} "
              f"tank={slot.energy_kwh:.2f}")
    print(f"total: cost={plan.cost_sek:.2f} SEK starts={plan.starts} "
          f"below_reserve={plan.below_reserve_kwh_slots:.2f}")


def _print_levels(store, settings, now: datetime) -> None:
    """The current slot's Home, Away and Sleep levels. Reads only."""
    try:
        rows = setpoint_rows(store, settings, now)
    except Exception:  # noqa: BLE001 - the plan is already printed
        print("setpoints: failed")
        return
    if not rows:
        print("setpoints: none")
        return
    _, at = rows[0]
    print(f"setpoints: Home={at['Home']:.1f} Away={at['Away']:.1f} "
          f"Sleep={at['Sleep']:.1f}")


def _local_midnight(text: str, tz: ZoneInfo) -> datetime:
    return datetime.combine(date.fromisoformat(text), time(0), tz)


def _print_backtest(results) -> None:
    for r in results:
        mean = r.cost_sek / r.kwh if r.kwh else 0.0
        print(f"{r.name}: kwh={r.kwh:.2f} cost={r.cost_sek:.2f} SEK "
              f"mean_price={mean:.3f} SEK/kWh starts={r.starts} "
              f"below_reserve={r.below_reserve_kwh_slots:.2f}")
    planner, legacy = results
    diff = legacy.cost_sek - planner.cost_sek
    pct = 100.0 * diff / legacy.cost_sek if legacy.cost_sek else 0.0
    print(f"difference: {diff:.2f} SEK ({pct:.1f}%) cheaper with the planner")


def _print_scores(scores) -> None:
    for x in scores:
        print(f"{x.model} {x.hours}h: n={x.n} mae={x.mae_kw:.3f} kW "
              f"bias={x.bias_kw:+.3f} kW")


def main(argv: Sequence[str] | None = None, *, store=None,
         env: Mapping[str, str] | None = None,
         now: datetime | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m energy_automation.planner")
    sub = parser.add_subparsers(dest="command", required=True)
    once = sub.add_parser("once", help="plan once and exit")
    once.add_argument("--dry-run", action="store_true",
                      help="print the plan, write nothing")
    bt = sub.add_parser("backtest", help="replay the planner over history")
    bt.add_argument("--start", required=True, help="first day, YYYY-MM-DD")
    bt.add_argument("--end", required=True, help="end day, YYYY-MM-DD (excluded)")
    ft = sub.add_parser("forecast-test", help="score the load models on history")
    ft.add_argument("--start", required=True, help="first day, YYYY-MM-DD")
    ft.add_argument("--end", required=True, help="end day, YYYY-MM-DD (excluded)")
    sub.add_parser("serve", help="plan every slot until stopped")
    args = parser.parse_args(argv)

    env = os.environ if env is None else env
    logging.basicConfig(level=logging.INFO, stream=sys.stdout)
    try:
        settings = load_settings(env.get("PLANNER_CONFIG"))
        if store is None:
            url, org, token = influx_env(env)
            from energy_automation.planner.store import InfluxStore
            store = InfluxStore(url, org, token)
    except ValueError as exc:
        print(exc)
        return 2
    tz = ZoneInfo(settings.timezone)

    def clock() -> datetime:
        return now if now is not None else datetime.now(tz)

    if args.command == "backtest":
        try:
            start = _local_midnight(args.start, tz)
            end = _local_midnight(args.end, tz)
            if end <= start:
                raise ValueError("--end must be after --start")
            results = backtest(store, settings, start, end)
        except ValueError as exc:
            print(f"error: {exc}")
            return 2
        _print_backtest(results)
        return 0

    if args.command == "forecast-test":
        try:
            start = _local_midnight(args.start, tz)
            end = _local_midnight(args.end, tz)
            if end <= start:
                raise ValueError("--end must be after --start")
            scores = forecast_test(store, settings, start, end)
            if not scores:
                raise ValueError("no usable forecast origin in the range")
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        _print_scores(scores)
        return 0

    if args.command == "once":
        at = clock()
        plan = run_once(store, settings, at, dry_run=args.dry_run)
        if plan is None:
            print("no plan: too few priced slots")
            return 1
        if args.dry_run:
            _print_plan(plan, tz)
            if settings.setpoint_mode != "off":
                _print_levels(store, settings, at)
        return 0

    stop = threading.Event()

    def _stop(signum, frame) -> None:  # noqa: ARG001
        stop.set()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    serve(store, settings, clock=clock, wait=stop.wait,
          heartbeat_path=settings.heartbeat_file)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
