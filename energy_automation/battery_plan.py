from energy_automation import logger, config, influxdb
from energy_automation import tibber_price_helpers as tph
import pandas as pd

log = logger.setup_logger(__name__)


# get price data and convert to pandas dataframe
def get_price_data():
    future_price_dict = tph.get_future_price_dict()
    price_df = dict_to_dataframe(future_price_dict)
    return price_df


def dict_to_dataframe(price_dict_hourly):
    # Convert the dictionary to a DataFrame
    df = pd.DataFrame(list(price_dict_hourly.items()), columns=['time', 'price'])
    # Convert the time column to a datetime type
    df['time'] = pd.to_datetime(df['time'])
    # Set the time column as the index
    df.set_index('time', inplace=True)

    return df


# find hours above rolling mean
def generate_battery_plan():
    # get rolling mean
    price_df = get_price_data()
    log.debug(price_df)
    price_df['rolling_mean'] = price_df['price'].rolling(window=2).mean()
    # get min price
    price_df['min_price'] = price_df['price'].min()
    # average price
    price_df['average_price'] = price_df['price'].mean()
    # price_df['rolling_mean'] = price_df['price'].mean()
    log.debug("Rolling mean: %s", price_df['rolling_mean'])
    log.debug("test")
    Z = 2  # adjust this threshold as per your needs
    min_ratio = 4
    log.debug(price_df['price'].max() / price_df['min_price'])
    max_battery_runtime = config.config['battery']['max_battery_runtime']
    # price_df['spike'] = price_df['price'] > Z * price_df['rolling_mean']
    price_df['min_spike'] = price_df['price'] > min_ratio * price_df['min_price']
    price_df['spike'] = price_df['price'] > Z * price_df['average_price']
    price_df['charge_hour'] = price_df['price'] < price_df['average_price']
    # Identify interesting patterns
    battery_hours = []
    for i, row in price_df.iterrows():
        log.debug("Row: times: %s, price: %s", i, row['price'])
        if row['spike'] or row['min_spike']:
            log.debug("has spike: %s %s", i, row['price'])
            spike_time = i
            # check returns to normal within battery runtime
            can_charge = False
            for j in range(1, max_battery_runtime):
                next_row = price_df.shift(j).loc[i]  # This will give us the next row
                if next_row['charge_hour'] == True:
                    log.debug("Can charge in %s hours, ups possible at %s with cost %s", j,i, row['price'])
                    can_charge = True
                    break
            if can_charge:
                # set influxdb bool to true for hours to run on ups, under bucket energy_plan
                log.debug("Set DB to use battery at %s when cost is %s", i, row['price'])
                influxdb.update_influxdb("energy_plan", "battery_power", "type", "bool", "Active", True, ts=i)
                battery_hours.append(spike_time)
            else:
                log.debug("Cannot use battery due to no charge in future: %s %s", i, row)
                influxdb.update_influxdb("energy_plan", "battery_power", "type", "bool", "Active", False, ts=i)
        else:
            log.debug("No spike: %s %s", i, row['price'])
            influxdb.update_influxdb("energy_plan", "battery_power", "type", "bool", "Active", False, ts=i)
    #        next_row = price_df.shift(-1).loc[i]  # This will give us the next row
    # if next_row['spike'] == False:  # Check if the next hour is not a spike
    #   return_to_normal_time = next_row.name  # `.name` attribute of the series gives us its index (time)
    # get hours above rolling mean
    log.debug("Found %s interesting hours", len(battery_hours))
    log.debug("Interesting hours: %s", battery_hours)
    return battery_hours

# log.debug("Price data: %s", get_price_data())
# generate_battery_plan(get_price_data())
