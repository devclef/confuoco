import argparse
from energy_automation import logger, tibber_api, heat_plan, config, dehumidifier_plan, battery_plan, heating_plan
import os


def main():
    log = logger.setup_logger(__name__)
    log.info("Starting main.py")
    log.level = logger.logging.ERROR
    # load config
    config.load_config()
    parser = argparse.ArgumentParser(description='Process some integers.')
    # option to run historical data
    parser.add_argument('--historical', action='store_true', help='Run historical data')
    # option to run future data
    parser.add_argument('--future', action='store_true', help='Run future data')
    # option to skip db
    parser.add_argument('--skip_db', action='store_true', help='Skip DB Update')
    # generate plan
    parser.add_argument('--generate_plan', action='store_true', help='Generate plan')
    # generate dehumidifier plan
    parser.add_argument('--generate_dehumidifier_plan', action='store_true', help='Generate dehumidifier plan')
    # check for heat now
    parser.add_argument('--check_heat_now', action='store_true', help='Check for heat now')
    # check for emergency heating
    parser.add_argument('--emergency_heat_check', action='store_true', help='Check for emergency heat')
    # add option which influxdb url to use
    parser.add_argument('--remote-influxdb', action='store_true', help='Use remote influxdb')
    # add option to check for emergency humidifier
    parser.add_argument('--emergency_humidifier_check', action='store_true', help='Check for emergency humidifier')
    # add option to generate battery plan
    parser.add_argument('--generate_battery_plan', action='store_true', help='Generate battery plan')
    args = parser.parse_args()
    # set skip_db variable to true if --skip_db is passed
    if args.remote_influxdb:
        log.info("Using remote influxdb")
        os.environ['REMOTE_INFLUXDB'] = "True"
        log.debug("REMOTE_INFLUXDB: %s", os.environ.get('REMOTE_INFLUXDB', None))
    if args.skip_db:
        log.info("Skipping DB Update")
        os.environ['SKIP_DB'] = "True"
    # run historical data if --historical is passed
    if args.historical:
        log.info("Running historical data")
        tibber_api.get_historical_data()
    # run future data if --future is passed
    if args.future:
        log.info("Running future data")
        tibber_api.get_future_prices()
    # generate plan if --generate_plan is passed
    if args.generate_plan:
        log.info("Generating plan")
        heating_plan.generate_plan()
    # check for heat now if --check_heat_now is passed
    if args.check_heat_now:
        log.info("Checking for heat now")
        heat_plan.check_heat_now()
    # check for emergency heat if --emergency_heat_check is passed
    if args.emergency_heat_check:
        log.info("Checking for emergency heat")
        heating_plan.emergency_heat_check()
    # generate dehumidifier plan if --generate_dehumidifier_plan is passed
    if args.generate_dehumidifier_plan:
        log.info("Generating dehumidifier plan")
        dehumidifier_plan.gen_dehumidifier_plan()
    # run dehumidifier debug plan
    if args.emergency_humidifier_check:
        log.info("Checking for emergency humidifier")
        dehumidifier_plan.check_emergency_humidifier()
    # run battery plan
    if args.generate_battery_plan:
        log.info("Generating battery plan")
        battery_plan.generate_battery_plan()


if __name__ == "__main__":
    main()
 #   os.environ['REMOTE_INFLUXDB'] = "True"
    #os.environ['SKIP_DB'] = "True"
 #   heating_plan.generate_plan()
    #heating_plan.generate_climate_temps()
    #heating_plan.go()
    #heating_plan.emergency_heat_check()
    #battery_plan.generate_battery_plan()
