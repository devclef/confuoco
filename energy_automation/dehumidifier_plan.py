from energy_automation import tibber_price_helpers as tph
from energy_automation import logger, config, influxdb

log = logger.setup_logger(__name__)


def gen_price_dict():
    log.info("Getting future prices")
    price_dict_hourly = tph.get_future_price_dict()
    price_dict_sorted = tph.sort_price_dict(price_dict_hourly)
    return price_dict_sorted


def gen_strategy(price_dict_sorted):
    # strategy dict
    strategy_dict = dict()
    # get config parameters
    # get max concurrent hours from config
    max_concurrent_hours = config.config['dehumidifier']['max_concurrent_hours']
    log.debug("Max concurrent hours: %s", max_concurrent_hours)
    strategy_dict['max_concurrent_hours'] = max_concurrent_hours
    # get min hours available from config
    min_future_hours_available = config.config['dehumidifier']['min_future_hours_available']
    log.debug("Min future hours available: %s", min_future_hours_available)
    # get active ratio from config
    active_ratio = config.config['dehumidifier']['active_ratio']
    log.debug("Active ratio: %s", active_ratio)
    # get future hours available
    future_hours_available = len(price_dict_sorted)
    log.debug("Future hours available: %s", future_hours_available)
    strategy_dict['future_hours_available'] = future_hours_available
    # check if future hours available is less than min hours available
    if future_hours_available < min_future_hours_available:
        log.info("Not enough future hours available, %s, to run dehumidifier", future_hours_available)
        return None
    active_hours = int(future_hours_available * active_ratio)
    strategy_dict['active_hours'] = active_hours
    log.debug("Active hours: %s", active_hours)
    log.info("Strategy Dict: %s", strategy_dict)
    return strategy_dict


# generate dehumidifier plan
def gen_dehumidifier_plan():
    price_dict_sorted = gen_price_dict()
    strategy_dict = gen_strategy(price_dict_sorted)
    if strategy_dict:
        # get max concurrent hours
        max_concurrent_hours = strategy_dict['max_concurrent_hours']
        # get active hours
        active_hours = strategy_dict['active_hours']
        # keep count as we activate hours
        count = 0
        for hour in price_dict_sorted:
            log.debug("Hour: %s", hour)
            # check if we have reached max concurrent hours
            if count < max_concurrent_hours:
                log.debug("Count: %s, max_concurrent_hours: %s", count, max_concurrent_hours)
                # check if we have reached active hours
                if count < active_hours:
                    log.debug("Count: %s, active_hours: %s", count, active_hours)
                    # add hour to plan as true since we have not reached max concurrent hours or active hours
                    # update influxdb with dehumidifier plan
                    influxdb.update_influxdb("energy_plan", "dehumidifier", "type", "bool", "Active", True, ts=hour)
                    # increment count
                    count += 1
                else:
                    # add hour to plan as false since we have reached active hours
                    influxdb.update_influxdb("energy_plan", "dehumidifier", "type", "bool", "Active", False, ts=hour)
            else:
                # add hour to plan as false since we have reached max concurrent hours
                influxdb.update_influxdb("energy_plan", "dehumidifier", "type", "bool", "Active", False, ts=hour)

    else:
        log.error("No strategy dict returned")
        return None


# check for emergency humdifier
def check_emergency_humidifier():
    # query influxdb
    query = 'from(bucket: "home_assistant")  |> range(start: -1h)  |> filter(fn: (r) => r["entity_id"] == ' \
            '"humidify_now")  |> filter(fn: (r) => r["_field"] == "editable")  |> filter(fn: (r) => r["_measurement"] ' \
            '== "state")  |> yield(name: "last")'
    result = influxdb.query_influxdb("home_assistant", query)
    log.debug("Result: %s", result)
    for table in result:
        for record in table.records:
            log.debug("Record: %s", record)
            if record.get_value() == 1:
                log.info("Emergency humidifier is on")
                #update influxdb to turn on humidifier
                influxdb.update_influxdb("energy_plan", "dehumidifier", "type", "bool", "Active", True)
                return True
