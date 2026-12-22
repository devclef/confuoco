from datetime import datetime, timedelta
import os

import pytz

from energy_automation import logger, influxdb, config

# Friendly name of the tank's top sensor in Home Assistant.
TANK_TOP_NAME = os.environ.get("TANK_TOP_FRIENDLY_NAME", "Tank Top Temperature")

log = logger.setup_logger(__name__)

# query influxdb for next heating time
def get_next_heating_time():
    start = datetime.now()
    stop = start + timedelta(hours=10)
    params = {"_stop": stop, "_start": start}
    bucket = "heat_plan"
    query = 'from(bucket: "heat_plan")\
    |> range(start: _start, stop: _stop)\
    |> filter(fn: (r) => r["_measurement"] == "heating")\
    |> filter(fn: (r) => r["_field"] == "Heat")\
    |> filter(fn: (r) => r["type"] == "bool")\
    |> yield(name: "last")'
    result = influxdb.query_influxdb(bucket, query, params=params)
    log.debug(result)
    for table in result:
        for row in table:
            ts = row['_time']
            # debug log value with comment
            log.debug("Next heating time: %s", ts)
            # set tz to utc on ts
            ts = ts.replace(tzinfo=pytz.utc)
            return ts




def furthest_future_entry_in_influxdb():
    bucket = "tibber_data"
    query = 'from(bucket: "tibber_data") |> range(start: -1h) |> filter(fn: (r) => r["_measurement"] == "future-cost-sek-per-kwh")  |> yield(name: "last")'
    result = influxdb.query_influxdb(bucket, query)
    log.debug(f"Result: {result}")
    results = []
    for table in result:
        for row in table:
            results.append(row)
    log.debug(f"Results: {results}")
    for result in results:
        log.debug(f"Result: {result['_time']}")
    furthest_future_entry = max(results, key=lambda x: x['_time'])
    log.debug(f"Furthest future entry: {furthest_future_entry}")

    return furthest_future_entry

def get_current_battery():
    stop = datetime.now()
    start = stop - timedelta(hours=3)
    params = {"_stop": stop, "_start": start}
    bucket = "tibber_data"
    # get most recent top outlet temp from flux
    query = 'from(bucket: "home_assistant")\
  |> range(start: _start, stop: _stop)\
  |> filter(fn: (r) => r["friendly_name"] == "' + TANK_TOP_NAME + '")\
  |> filter(fn: (r) => r["_field"] == "value")\
  |> yield(name: "last")\
  |> last()'
    result = influxdb.query_influxdb(bucket, query, params=params)
    results = []
    log.debug(f"Result: {result}")
    batt_temp = None
    for table in result:
        for row in table:
            batt_temp = row['_value']
    #     break
    if batt_temp:
        log.debug("Battery temp: %s", batt_temp)
    print(config)
    min_battery_temp = config.config['water_battery']['min_battery_temp']
    max_battery_temp = config.config['water_battery']['max_battery_temp']
    battery_percent = ((batt_temp - min_battery_temp) / (max_battery_temp - min_battery_temp)) * 100
    log.debug("Battery percent: %s", battery_percent)
    return battery_percent

