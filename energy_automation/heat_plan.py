import configparser
import os
from datetime import datetime, timedelta
import pytz
from energy_automation import logger, influxdb

# Friendly name of the tank's top sensor in Home Assistant.
TANK_TOP_NAME = os.environ.get("TANK_TOP_FRIENDLY_NAME", "Tank Top Temperature")

log = logger.setup_logger(__name__)

# config parser
config = configparser.ConfigParser()
config.read('energy_automation/conf/params.ini')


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
    battery_percent = ((batt_temp - min_battery_temp) / (max_battery_temp - min_battery_temp)) * 100
    log.debug("Battery percent: %s", battery_percent)
    return battery_percent


def get_prices(start, stop):
    params = {"_stop": stop, "_start": start}
    # params={"_stop": timedelta(hours=hours)}
    bucket = "tibber_data"
    query = 'from(bucket: "tibber_data")\
  |> range(start: _start, stop: _stop)\
  |> filter(fn: (r) => r["_measurement"] == "future-cost-sek-per-kwh")\
  |> filter(fn: (r) => r["_field"] == "future_cost")'
    result = influxdb.query_influxdb(bucket, query, params=params)
    results = []
    log.debug(f"Result: {result}")
    priceDictHourly = dict()
    for table in result:
        priceDictHourly = dict()
        priceDictPrices = dict()

        for record in table.records:
            val = record.get_value()
            ts = record.get_time()
            priceDictHourly[ts] = val
    return priceDictHourly


def generate_dicts(priceDictHourly):
    price_dict_dynamic = dict()
    price_dict_prices = dict(sorted(priceDictHourly.items(), key=lambda item: item[1]))
    min_price = list(price_dict_prices.items())[0][1]
    max_price = list(price_dict_prices.items())[-1][1]
    average_price = sum(priceDictHourly.values()) / len(priceDictHourly)
    price_ratio = max_price / min_price
    price_dict_dynamic["min_price"] = min_price
    price_dict_dynamic["max_price"] = max_price
    price_dict_dynamic["average_price"] = average_price
    price_dict_dynamic["price_ratio"] = price_ratio
    log.debug("Min price: %s", min_price)
    log.debug("Max price: %s", max_price)
    log.debug("Average price: %s", average_price)
    log.debug("Price ratio: %s", price_ratio)

    # print(average_price)
    for ts in priceDictHourly:
        price = priceDictHourly[ts]
        ratio = price / max_price
        # print(ratio,ts)
    return price_dict_prices, price_dict_dynamic


def pick_strategy():
    batt_percent = get_current_battery()
    # start_time=datetime.now().replace(microsecond=0, second=0, minute=0).replace(tzinfo=pytz.timezone('UTC'))
    max_end_time = start_time + timedelta(hours=int(60))
    max_hours = len(get_prices(start_time, max_end_time))
    print("Found", max_hours, " Hours")
    price_compare = dict()
    next_heating = get_next_heating_time()
    log.info("Next heating time: %s", next_heating)
    # hoursUntilHeating = (next_heating - start_time).total_seconds() / 3600
    heat_within = None
    #    log.info("Battery below half, using strategy 4 with 1 hours heating")
    #    strategy=4
    #    return strategy, 1
    for i in heating_plan_future_options:
        if max_hours < int(i):
            log.info("Not enough hours in future to use strategy %s with %s hours heating", i, int(int(i) / 6))
            continue
        end_time = start_time + timedelta(hours=int(i))
        # print(end_time)
        priceDictHourly = get_prices(start_time, end_time)
        print("Strategy", i)
        price_compare[i] = generate_dicts(priceDictHourly)
    strategy = None
    price_ratio = None
    for k in price_compare:
        if price_ratio:
            if price_compare[k][1]['price_ratio'] > price_ratio:
                strategy = int(k)
        else:
            price_ratio = price_compare[k][1]['price_ratio']
            strategy = int(k)
    log.info("Strategy is %s", strategy)
    if strategy:
        log.info(f"Strategy is {strategy}")
        #hardcode 2 hours of heating for now
        #heating_hours = 9
        heating_hours = strategy/3
    #if not enough time for strategy, do nothing
    else:
        strategy = None
        heating_hours = None
    return (strategy, heating_hours, heat_within)


def checkConcurrentHeating(heating_plan, ts):
    heating_plan_list = []
    previousTime = None
    for ts in heating_plan:
        heating_plan_list.append([ts, heating_plan[ts]])
    max_conc_count = 0
    for row in sorted(heating_plan_list):
        for i in range(0, heating_max_concurrent_hours + 1):
            if (ts - timedelta(hours=i)) == row[0]:
                # print("Found a Previous True")
                max_conc_count += 1
            if (ts + timedelta(hours=i)) == row[0]:
                # print("Found a Future True")
                max_conc_count += 1
    if max_conc_count > heating_max_concurrent_hours:
        # print("too many concurrent, Reject")
        return False
    # print(max_conc_count)
    return True


#    if ts == row[0]:
#      print("Found my time", ts, row[0], previousTime)
#      if previousTime:
#        print(row[0]-previousTime)
#    previousTime=row[0]

global heating_plan_window_hours
global heating_max_concurrent_hours
global heating_hours
global heating_plan_future_options
global min_price_data_hours
global min_battery_temp
global max_battery_temp
global min_battery_percent
global low_battery_percent
global half_battery_percent
global start_time
start_time = datetime.utcnow().replace(microsecond=0, second=0, minute=0).replace(tzinfo=pytz.timezone('UTC'))
half_battery_percent = float(config["parameters"]["half_battery_percent"])
low_battery_percent = float(config["parameters"]["low_battery_percent"])
min_battery_temp = float(config["parameters"]["min_battery_temp"])
max_battery_temp = float(config["parameters"]["max_battery_temp"])
min_battery_percent = float(config["parameters"]["min_battery_percent"])
min_price_data_hours = int(config["parameters"]["min_price_data_hours"])
heating_plan_future_options = config["parameters"]["heating_plan_future_options"].split(',')
heating_plan_window_hours = int(config["parameters"]["heating_plan_window_hours"])
heating_max_concurrent_hours = int(config["parameters"]["heating_max_concurrent_hours"])
always_on = float(config["parameters"]["always_on"])
#log always on value
log.info("Always on value: %s", always_on)
# heating_hours=int(config["parameters"]["heating_hours"])
print(heating_plan_future_options)


def generatePlan(strategy, heating_hours=1, heatWithin=None):
    print(heating_hours)
    # start_time=datetime.now().replace(microsecond=0, second=0, minute=0).replace(tzinfo=pytz.timezone('UTC'))
    end_time = start_time + timedelta(hours=strategy)
    print(start_time, end_time)

    priceDictHourly = get_prices(start_time, end_time)
    priceDictPrices, priceDictDynamic = generate_dicts(priceDictHourly)
    count = 0
    heating_plan = dict()
    for ts in priceDictPrices.keys():
        price = priceDictPrices[ts]
        log.info("Price: %s", price)
        #if cost below always on value, always heat
        if price < always_on:
            log.info("Price of %s below always on value, heating", price)
            heating_plan[ts] = True
            count += 1
            influxdb.update_influxdb("heat_plan", "heating", "type", "bool", "Heat", True, ts)
            continue
        if count <= heating_hours:
            if checkConcurrentHeating(heating_plan, ts):
                heating_plan[ts] = True
                count += 1
                influxdb.update_influxdb("heat_plan", "heating", "type", "bool", "Heat", True, ts)
            #                update_influx_db("heat_plan", "heating", "bool", "Heat", True, ts)
            else:
                influxdb.update_influxdb("heat_plan", "heating", "type", "bool", "Heat", False, ts)
                #                update_influx_db("heat_plan", "heating", "bool", "Heat", False, ts)
                heating_plan[ts] = False
        if count > heating_hours:
            # print("Above heating hours")
            heating_plan[ts] = False
            influxdb.update_influxdb("heat_plan", "heating", "type", "bool", "Heat", False, ts)
            # update_influx_db("heat_plan", "heating", "bool", "Heat", False, ts)

    heating_plan_list = []
    previousTime = None
    for ts in heating_plan:
        heating_plan_list.append([ts, heating_plan[ts]])
    for row in sorted(heating_plan_list):
        print(row)


def check_emergency_heat():
    batt_percent = get_current_battery()
    next_heating_time = get_next_heating_time()
    if next_heating_time:
        next_heating_time = next_heating_time.replace(tzinfo=pytz.timezone('UTC'))
        hoursUntilHeating = (next_heating_time - datetime.utcnow().replace(
            tzinfo=pytz.timezone('UTC'))).total_seconds() / 3600
    else:
        hoursUntilHeating = 99
    log.info("Battery percent: %s, Next heating time: %s, Hours until heating: %s", batt_percent, next_heating_time,
             hoursUntilHeating)
    if batt_percent < min_battery_percent:
        log.info("Battery critical, Checking if heating within 1 hours")
        if hoursUntilHeating < 1.5:
            log.info("Next heating time in %s hours, trigger heating immediately", hoursUntilHeating)
            influxdb.update_influxdb("heat_plan", "heating", "type", "bool", "Heat", True)
    #            update_influx_db("heat_plan", "heating", "bool", "Heat", True)
    if batt_percent < low_battery_percent:
        log.info("Battery low, using strategy 3 with 1 hours heating")
        if hoursUntilHeating < 4:
            log.info("Next heating time in %s hours, using strategy 2 with 1 hours heating", hoursUntilHeating)
            heatWithin = 4
            generatePlan(2, 1)

#def check_uptime():
    #query = 'from(bucket: "home_assistant") |> range(start: v.timeRangeStart, stop: v.timeRangeStop) |> filter(fn: (r) => r["friendly_name"] == "Uptime") |> filter(fn: (r) => r["_field"] == "state") |> group(columns: ["_value"]) |> aggregateWindow(every: v.windowPeriod, fn: last, createEmpty: false) |> yield(name: "last")'


# check for heat now button data from home assistant bucket influxdb
def check_heat_now():
    # setup influxdb client
    bucket = "home_assistant"
    query = 'from(bucket:"home_assistant") |> range(start: -1h) |> filter(fn: (r) => r._measurement == "state") |> ' \
            'filter(fn: (r) => r._field == "editable") |> filter(fn: (r) => r.entity_id =="heat_now")|> last()'
    result = influxdb.query_influxdb(bucket, query)
    log.debug("result: %s", result)
    for table in result:
        for record in table.records:
            if record.get_value() == 1:
                # get time of button press
                ts = record.get_time().replace(tzinfo=pytz.timezone('UTC'))
                log.debug("ts: %s", ts)
                log.debug("now: %s", datetime.utcnow().replace(tzinfo=pytz.timezone('UTC')))
                # if button pressed within last 5 minutes, heat now
                if ts > datetime.utcnow().replace(tzinfo=pytz.timezone('UTC')) - timedelta(minutes=5):
                    log.info("Heat now within last 5 minutes")
                    # update influxdb with heat now
                    influxdb.update_influxdb("heat_plan", "heating", "manual", "bool", "Heat", True)
                    # update_influx_db("heat_plan", "heating", "bool", "Heat", True)
                return True
    return False


# update all future heat plan to false
def cancel_future_heating():
    #    start_time=datetime.utcnow().replace(tzinfo=pytz.timezone('UTC'))
    end_time = start_time + timedelta(days=7)
    price_dict_hourly = get_prices(start_time, end_time)
    price_dict_prices, price_dict_dynamic = generate_dicts(price_dict_hourly)
    for ts in price_dict_prices.keys():
        influxdb.update_influxdb("heat_plan", "heating", "type", "bool", "Heat", False, ts)


#        update_influx_db("heat_plan", "heating", "bool", "Heat", False, ts)


def new_plan():
    strategy, hours, heat_within = pick_strategy()
    log.info("Strategy: %s, Hours: %s, Heat within: %s", strategy, hours, heat_within)
    if strategy:
        log.info("Remove future heating")
        cancel_future_heating()
        generatePlan(int(strategy), int(hours))
    else:
        log.info("No strategy found, exiting")
