from energy_automation import logger, config, influxdb, water_battery
from energy_automation import tibber_price_helpers as tph
import pandas as pd

from energy_automation.water_battery import get_current_battery

log = logger.setup_logger(__name__)


def get_water_battery_temp():
    current_temp = water_battery.get_current_battery()
    return current_temp


def get_price_df():
    price_df = tph.future_price_dataframe()
    price_df = price_df.resample('15min').ffill()
    return price_df


def get_past_price_df(start="-24h", stop="-5m"):
    df = tph.get_past_prices(start=start, stop=stop)
    df = df.resample('15min').ffill()
    return df


def generate_heating_hours_wip(df, heating_hours, max_consecutive_intervals=None):
    # If max_consecutive_intervals is not provided, get it from config
    if max_consecutive_intervals is None:
        max_consecutive_intervals = config.config['water_battery']['max_consecutive_hours'] * 4
    max_intervals_without_heating = config.config['water_battery']['max_hours_without_heating'] * 4
    # Sort by price and get the required heating hours
    sorted_df = df.sort_values(by='price').head(heating_hours)

    # Now, sort the obtained heating hours in chronological order
    sorted_by_time = sorted_df.sort_index()

    last_time = None
    consecutive_count = 0
    final_hours = []
    #last heating time from influx
    last_time=water_battery.get_next_heating_time()
    # Iterate over the chronologically sorted hours
    for time in sorted_by_time.index:
        if last_time is not None and (time - last_time).total_seconds() == 900:  # Check if consecutive
            consecutive_count += 1
        else:
            consecutive_count = 1

        # Check for max_hours_without_heating condition
        if max_intervals_without_heating and last_time:
            time_gap = (time - last_time).total_seconds() / 900
            if time_gap > max_intervals_without_heating:
                # Find a time within the gap to heat
                potential_times = pd.date_range(start=last_time + pd.Timedelta(minutes=15),
                                                end=time - pd.Timedelta(minutes=15), freq='15min')
                for potential_time in potential_times:
                    if potential_time not in final_hours:
                        final_hours.append(potential_time)
                        df.at[potential_time, 'heating'] = True
                        break

        # If the consecutive hours are within the allowed limit
        if consecutive_count <= max_consecutive_intervals:
            final_hours.append(time)
            df.at[time, 'heating'] = True
            last_time = time
        else:
            # Reset consecutive_count if the limit is reached
            consecutive_count = 1
            last_time = None

    return df

def generate_heating_hours(df, heating_hours, max_consecutive_intervals=None):
    # If max_consecutive_intervals is not provided, get it from config
    if max_consecutive_intervals is None:
        max_consecutive_intervals = config.config['water_battery']['max_consecutive_hours'] * 4

    # Sort the entire DataFrame by price
    sorted_df = df.sort_values(by='price')

    # Extract the top heating_hours cheapest times
    cheapest_times = set(sorted_df.index[:heating_hours])
    scheduled_times = []

    # Sort the top times chronologically
    sorted_cheapest_times = sorted(cheapest_times)

    last_time = None
    consecutive_count = 0

    for time in sorted_cheapest_times:
        if last_time and (time - last_time).total_seconds() == 900:
            consecutive_count += 1
        else:
            consecutive_count = 1

        if consecutive_count > max_consecutive_intervals:
            # Find the next available cheapest time that isn't in our list of cheapest_times or scheduled_times
            for next_time in sorted_df.index:
                if next_time not in cheapest_times and next_time not in scheduled_times:
                    if not last_time or (next_time - last_time).total_seconds() != 900:  # Ensure it's not consecutive
                        time = next_time
                        cheapest_times.add(time)  # Add this time to our list so we don't consider it again
                        break

            consecutive_count = 1  # Reset counter

        df.at[time, 'heating'] = True
        last_time = time
        scheduled_times.append(time)

    return df

def generate_heating_hours_oi(df, heating_hours, max_consecutive_intervals=None):
    # If max_consecutive_intervals is not provided, get it from config
    if max_consecutive_intervals is None:
        max_consecutive_intervals = config.config['water_battery']['max_consecutive_hours'] * 4
    print(f"Max consecutive intervals: {max_consecutive_intervals}")
    print(f"Heating intervals: {heating_hours}")
    # Sort by price and get the required heating hours
    sorted_df = df.sort_values(by='price').head(heating_hours)
    print(sorted_df)
    # Now, sort the obtained heating hours in chronological order
    sorted_by_time = sorted_df.sort_index()

    last_time = None
    consecutive_count = 0
    final_hours = []

    # Iterate over the chronologically sorted hours
    for time in sorted_by_time.index:
        if last_time is not None and (time - last_time).total_seconds() == 900:  # Check if consecutive
            consecutive_count += 1
        else:
            consecutive_count = 1

        # If the consecutive hours are within the allowed limit
        if consecutive_count <= max_consecutive_intervals:
            final_hours.append(time)
            df.at[time, 'heating'] = True
            last_time = time
        else:
            # Reset consecutive_count if the limit is reached
            consecutive_count = 1
            last_time = None
    print(f"Final intervals: {final_hours}")
    return df




def generate_heating_hours_old(df, heating_hours, max_consecutive_intervals):
    sorted_df = df.sort_values(by='price').head(heating_hours)
    consecutive_count = 1
    if not max_consecutive_intervals:
        max_consecutive_intervals = config.config['water_battery']['max_consecutive_hours'] * 4
    last_time = None
    final_hours = []
    for time in sorted_df.index:
        if last_time is not None and (time - last_time).total_seconds() == 900:  # Check if consecutive
            consecutive_count += 1
        else:
            consecutive_count = 1
        if consecutive_count <= max_consecutive_intervals:
            final_hours.append(time)
            df.at[time, 'heating'] = True
            last_time = time

    return df




def compare_future_past(future_df, past_df, min_intervals, max_intervals, max_consecutive_intervals):
    for i in range(min_intervals, max_intervals):
        # future_average_price = future_df['price'].head(i).mean()
        # past_average_price = past_df['price'].head(i).mean()
        future_heating_plan_df = generate_heating_hours(future_df.copy(), i, max_consecutive_intervals)
        if i == min_intervals:
            result = future_heating_plan_df
        past_heating_plan_df = generate_heating_hours(past_df.copy(), i, max_consecutive_intervals)
        future_average_price = future_df[future_heating_plan_df['heating'] == True]['price'].mean()
        past_average_price = past_df[past_heating_plan_df['heating'] == True]['price'].mean()
        print("Initial True count:", result['heating'].sum())
        print(f"Future average price: {future_average_price}")
        print(f"Past average price: {past_average_price}")
        print(f"Future intervals: {i}")
        if future_average_price < past_average_price:
            result = future_heating_plan_df
    print(f"Result: {result}")
    return result


def strategy():
    lower_heating_ratio = config.config['water_battery']['lower_heating_ratio']
    upper_heating_ratio = config.config['water_battery']['upper_heating_ratio']
    future_price_df = get_price_df().sort_values(by='price')
    past_price_df = get_past_price_df().sort_values(by='price')
    future_average_price = future_price_df['price'].mean()
    past_average_price = past_price_df['price'].mean()
    available_intervals = len(future_price_df)
    min_heating_intervals = int(available_intervals / lower_heating_ratio)
    max_heating_intervals = int(available_intervals / upper_heating_ratio)
    print(f"Available intervals: {available_intervals}")
    print(f"Future average price: {future_average_price}")
    print(f"Past average price: {past_average_price}")
    print(f"Min heating intervals: {min_heating_intervals}")
    print(f"Max heating intervals: {max_heating_intervals}")
    max_consecutive_intervals = config.config['water_battery']['max_consecutive_hours'] * 4
    # print average price of these hours
    heating_hours_df = compare_future_past(future_price_df, past_price_df, min_heating_intervals, max_heating_intervals,
                                        max_consecutive_intervals)
    return heating_hours_df

def update_heating_plan(heating_hours_df):
    for i, row in heating_hours_df.iterrows():
        if row['heating'] == True:
            print(f"Setting heating to true at {i} with price {row['price']}")
            influxdb.update_influxdb("energy_plan", "water_battery", "type", "bool", "Planned", True, ts=i)
        else:
            print(f"Setting heating to false at {i} with price {row['price']}")
            influxdb.update_influxdb("energy_plan", "water_battery", "type", "bool", "Planned", False, ts=i)
    #Set latest time with a heating value set

def emergency_heat_check():
    current_battery = get_current_battery()
    heat_now_percent = config.config['water_battery']['heat_now_percent']
    if current_battery < heat_now_percent:
        print(f"Current battery is {current_battery}%, triggering emergency heating")
        influxdb.update_influxdb("energy_plan", "water_battery", "type", "bool", "Emergency", True)
    else:
        print(f"Current battery is {current_battery}%, not triggering emergency heating")

def generate_climate_temps():
    away_temp_array = config.config['trv_settings']['away_temp_array']
    home_temp_array = config.config['trv_settings']['home_temp_array']
    sleep_temp_array = config.config['trv_settings']['sleep_temp_array']
    away_bucket_count=len(away_temp_array)
    home_bucket_count=len(home_temp_array)
    sleep_bucket_count=len(sleep_temp_array)
    future_price_df = get_price_df().copy()
    away_buckets_df, away_buckets_labels = tph.price_buckets(future_price_df.copy(), away_bucket_count)
    home_buckets_df, home_buckets_labels = tph.price_buckets(future_price_df.copy(), home_bucket_count)
    sleep_buckets_df, sleep_buckets_labels = tph.price_buckets(future_price_df.copy(), sleep_bucket_count)
    away_map=dict(zip(away_buckets_labels, reversed(away_temp_array)))
    home_map=dict(zip(home_buckets_labels, reversed(home_temp_array)))
    sleep_map=dict(zip(sleep_buckets_labels, reversed(sleep_temp_array)))
    away_buckets_df['away_temp'] = away_buckets_df['level'].map(away_map)
    home_buckets_df['home_temp'] = home_buckets_df['level'].map(home_map)
    sleep_buckets_df['sleep_temp'] = sleep_buckets_df['level'].map(sleep_map)
    for i, row in away_buckets_df.iterrows():
        print(f"Setting away temp to {row['away_temp']} at {i}")
        influxdb.update_influxdb("energy_plan", "climate", "type", "temp", "Away", row['away_temp'], ts=i)
    for i, row in home_buckets_df.iterrows():
        print(f"Setting home temp to {row['home_temp']} at {i}")
        influxdb.update_influxdb("energy_plan", "climate", "type", "temp", "Home", row['home_temp'], ts=i)
    for i, row in sleep_buckets_df.iterrows():
        print(f"Setting sleep temp to {row['sleep_temp']} at {i}")
        influxdb.update_influxdb("energy_plan", "climate", "type", "temp", "Sleep", row['sleep_temp'], ts=i)

def generate_plan():
    log.info("Starting tibber_price.py")
    heating_hours_df = strategy()
    update_heating_plan(heating_hours_df)
    generate_climate_temps()

def go():
    print("Starting water_battery.py")
    #generate_climate_temps()
    #buckets=tph.price_buckets(tph.future_price_dataframe(), 5)
    #for bucket in buckets:
    #    print(bucket)
