import asyncio
import os

import tibber
from energy_automation import logger, influxdb

log = logger.setup_logger(__name__)


# update_influxdb(bucket, measurement, tag_k, tag_v, field_k, field_v, ts=datetime.utcnow().
#                    replace(microsecond=0, second=0, minute=0).replace(tzinfo=pytz.timezone('UTC')):
async def historical_data(tibber_connection):
    hist_dict = dict()
    home = tibber_connection.get_homes()[0]
    hist = await home.get_historic_data(100, "DAILY")
    for row in hist:
        ts = row['from']
        act_per_kwh = row['unitPrice']
        kwh_consumption = row['consumption']
        if kwh_consumption:
            kwh_consumption = float(kwh_consumption)
        total_cost = row['totalCost']
        hist_dict[ts] = {'actual_cost': act_per_kwh, 'consumption_kwh': kwh_consumption, 'tibber_total': total_cost}
        influxdb.update_influxdb("tibber_data", "actual-cost-sek-per-kwh", "integration", "tibber", "actual_cost",
                                 act_per_kwh, ts)
        influxdb.update_influxdb('tibber_data', "total-consumption-kwh", "integration", "tibber",
                                 "total_consumption_kwh", kwh_consumption, ts)
        influxdb.update_influxdb('tibber_data', "total-cost-sek", "integration", "tibber", "total_cost", total_cost, ts)
        influxdb.update_influxdb('tibber_data', "actual-cost-sek-per-kwh", "integration", "tibber",
                                 "actual_cost_per_kwh", act_per_kwh, ts)
        log.debug(f"{ts} {act_per_kwh} {kwh_consumption} {total_cost}")
        # updateDb(ts, "total-cost-sek", "integration", "tibber", "Total Cost", totalCost)
        # updateDb(ts, "actuals-sek-per-kwh", "integration", "tibber", "Cost Per kwh", act_per_kwh)
    hist_avg_price = await home.get_historic_price_data("DAILY")
    # {'time': '2023-03-20T00:00:00.000+01:00', 'total': 1.255}
    for row in hist_avg_price:
        ts = row['time']
        average_tibber = row['total']
        influxdb.update_influxdb('tibber_data', "average-cost-sek-per-kwh", "integration", "tibber",
                                 "average_cost_tibber", average_tibber, ts)
        log.debug(f"{ts} {average_tibber}")


async def future_data(tibber_connection):
    home = tibber_connection.get_homes()[0]
    await home.update_info_and_price_info()
    log.debug(f"All Home Info: {home.price_total}")
    for ts in home.price_total:
        price = float(home.price_total[ts])
        log.debug(f"{ts} {price}")
        influxdb.update_influxdb("tibber_data", "future-cost-sek-per-kwh", "integration", "tibber", "future_cost",
                                 price, ts)


async def start_future(tibber_connection):
    await tibber_connection.update_info()
    await future_data(tibber_connection)
    await tibber_connection.close_connection()


async def start_historical(tibber_connection):
    await tibber_connection.update_info()
    await historical_data(tibber_connection)
    await tibber_connection.close_connection()


def get_future_prices():
    async def _get_future_prices():
        tibber_connection = tibber.Tibber(os.environ["TIBBER_TOKEN"], user_agent="python")
        await start_future(tibber_connection)

    asyncio.run(_get_future_prices())


def get_historical_data():
    async def _get_historical_data():
        tibber_connection = tibber.Tibber(os.environ["TIBBER_TOKEN"], user_agent="python")
        await start_historical(tibber_connection)

    asyncio.run(_get_historical_data())
