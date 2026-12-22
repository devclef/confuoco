import logging
import os

import numpy as np

from energy_automation import logger, influxdb
import pandas as pd

# Entity ID of the current electricity price in Home Assistant.
PRICE_ENTITY = os.environ.get("PRICE_ENTITY_ID", "electricity_price")
log = logger.setup_logger(__name__)
# set log level
log.setLevel(logging.DEBUG)

#need to remove this later
#os.environ['REMOTE_INFLUXDB'] = "True"

# generate dictionary of prices for all future data points

def get_current_price():
    # get current price
    bucket = 'home_assistant'
    query = 'from(bucket: "home_assistant") |> range(start: -2h) |> filter(fn: (r) => r["_measurement"] == "SEK/kWh")' \
            '  |> filter(fn: (r) => r["_field"] == "value")    |> filter(fn: (r) => r["domain"] == "sensor") |> ' \
            'filter(fn: (r) => r["entity_id"] =="' + PRICE_ENTITY + '") |> yield(name: "last")'

    log.debug("Querying influxdb: bucket: %s, query: %s", bucket, query)
    result = influxdb.query_influxdb(bucket=bucket, query=query)
    log.debug("Results: %s", result)
    for table in result:
        for record in table.records:
            log.debug("Record: %s", record)
            current_price = record.get_value()
            log.debug("Current price: %s", current_price)


def get_future_prices(stop="48h", start="-1h"):
    bucket = 'tibber_data'
    params = {"stop": stop, "start": start}
    # query for tibber price
    query = 'from(bucket: "tibber_data") |> range(start: duration(v: start), stop: duration(v: stop)) |> filter(fn: (' \
            'r) => r["_measurement"] == "future-cost-sek-per-kwh")  |> yield(name: "last")'
    log.debug("Querying influxdb: bucket: %s, query: %s", bucket, query)
    result = influxdb.query_influxdb(bucket=bucket, query=query, params=params)
    log.debug("Results: %s", result)
    return result


# return dictionary of future prices sorted by price
def get_future_price_dict(stop="48h", start="-1h"):
    result = get_future_prices(stop=stop, start=start)
    price_dict_hourly = dict()
    for table in result:
        for record in table.records:
            log.debug("Record: %s", record)
            price = record.get_value()
            log.debug("Price: %s", price)
            time = record.get_time()
            log.debug("Time: %s", time)
            price_dict_hourly[time] = price
    log.debug("Price dict: %s", price_dict_hourly)
    return price_dict_hourly


# sort dictionary by price
def sort_price_dict(price_dict_hourly):
    price_dict_sorted = dict(sorted(price_dict_hourly.items(), key=lambda item: item[1]))
    log.debug("Sorted price dict: %s", price_dict_sorted)
    return price_dict_sorted


def future_price_dataframe():
    # Convert the dictionary to a DataFrame
    price_dict_hourly = get_future_price_dict()
    df = pd.DataFrame(list(price_dict_hourly.items()), columns=['time', 'price'])
    # Convert the time column to a datetime type
    df['time'] = pd.to_datetime(df['time'])
    # Set the time column as the index
    df.set_index('time', inplace=True)
    return df

def result_to_dataframe(result):
    # Extracting data from the result
    data = []
    for table in result:
        for record in table.records:
            data.append((record.get_time(), record.get_value()))

    # Convert to DataFrame
    df = pd.DataFrame(data, columns=['time', 'price'])
    df['time'] = pd.to_datetime(df['time'])
    df.set_index('time', inplace=True)
    return df


def get_past_prices(stop="-5m", start="-36h"):
    bucket = 'tibber_data'
    params = {"stop": stop, "start": start}
    # query for tibber price
    query = 'from(bucket: "tibber_data") |> range(start: duration(v: start), stop: duration(v: stop)) |> filter(fn: (' \
            'r) => r["_measurement"] == "future-cost-sek-per-kwh")  |> yield(name: "last")'
    log.debug("Querying influxdb: bucket: %s, query: %s", bucket, query)
    result = influxdb.query_influxdb(bucket=bucket, query=query, params=params)
    log.debug("Results: %s", result)
    df=result_to_dataframe(result)
    return df

def price_buckets(df, Y):
    # Determine bin edges based on min, max and Y
    bin_edges = np.linspace(df['price'].min(), df['price'].max(), Y+1)
    print(bin_edges)
    # Create labels for the bins
    labels = [f"level_{i+1}" for i in range(Y)]

    # Use pd.cut to categorize each hour's cost into a bin
    df['level'] = pd.cut(df['price'], bins=bin_edges, labels=labels, include_lowest=True)
    print(df)
    return df, labels

