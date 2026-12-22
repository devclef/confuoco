# confuoco

Decides when the electric heaters of a house's accumulator tank run, so the
heat is bought in the cheap hours of the day-ahead electricity price.

This file is the project guide for the agents that work on the repository.

## The system

- **The tank** ("water battery"): an accumulator tank that feeds the radiators
  and hot water. Two electric immersion heaters, 6 kW and 4.5 kW, each behind a
  contactor. Both follow the same on/off signal, so the planner treats them as
  one 10.5 kW heater. The heaters have their own thermostats and stop drawing
  power when the tank is full, even while the contactor is on.
- **Home Assistant** switches the contactors. It reads the plan from InfluxDB
  through two sensors and has its own protection for the main fuse. Its
  automations are not in this repository.
- **InfluxDB** holds everything: prices, the plan, and every Home Assistant
  sensor.
- **This repository** is a Python image, run as Kubernetes CronJobs from the
  owner's GitOps repository.

## What is read and written

| Bucket | Measurement | Field | Meaning |
|---|---|---|---|
| `tibber_data` | `future-cost-sek-per-kwh` | `future_cost` | Price in SEK/kWh for the slot that starts at the point's time. 15-minute slots (hourly before March 2026). |
| `energy_plan` | `water_battery` | `Planned` (bool, tag `type=bool`) | The plan. One point per slot; Home Assistant turns the heaters on while the newest point not in the future is true. |
| `energy_plan` | `water_battery` | `Emergency` (bool) | Written true by the emergency check when the tank is nearly cold. Home Assistant heats while a true point is under an hour old. |
| `energy_plan` | `water_battery_shadow` (tag `type=bool`) | `Planned` (bool) | The tank-aware planner's plan in shadow mode. Nothing reads it. |
| `energy_plan` | `water_battery_plan` (tag `mode`) | `expected_kwh`, `energy_kwh`, `load_kw`, `price` | The planner's numbers for each slot, in both modes. |
| `energy_plan` | `planner_status` (tag `mode`) | `ok`, `message`, `tank_kwh`, `horizon_slots`, `cost_sek` | One point per run, in both modes. |
| `energy_plan` | `climate` | `Home`, `Away`, `Sleep` | Radiator thermostat setpoints by price level. |
| `energy_plan` | `room_heat` (tags `mode`, `room`) | `temp_c`, `setpoint_c`, `demand_pct`, `deficit_k` | The tank-aware planner's view of each fresh room, with `house_state` on. `deficit_k` is setpoint minus temperature. |
| `energy_plan` | `house_heat` (tag `mode`) | `outdoor_c`, `demand_pct`, `deficit_k`, `rooms_fresh`, `rooms_total`, `base_load_kw`, `hot_water_kwh_day` | The house as a whole, with `house_state` on. Demand and deficit are means over the fresh rooms. |
| `home_assistant` | `°C` | `value` | Tank sensors, by `entity_id`: `tank_top_temperature` (top) and `tank_bottom_temperature` (bottom). |
| `home_assistant` | `kWh` | `value` | `heater_1_contactor_energy` (6 kW) and `heater_2_contactor_energy` (4.5 kW). These meter the **contactor coils** (about 2.5 W), not the heaters: they say when a contactor was on, not how much the heater drew. `grid_energy_import` is the house's grid meter. |
| `home_assistant` | any | `value` | Outdoor temperature: `outdoor_temperature` (`outdoor_entity`). |
| `home_assistant` | any | `temperature` | Fallback outdoor temperature: `weather_home` (`outdoor_fallback_entity`, `outdoor_fallback_field`), plus `outdoor_fallback_offset_c`. |
| `home_assistant` | any | `value` | Rooms, for each room `<room>` in `rooms`: `trv_<room>_local_temperature` (the valve's temperature), `trv_<room>_pi_heating_demand` (the valve's heating demand, %), and the room sensors of `room_temp_entities`, which win over the valve's own temperature. |
| `home_assistant` | any | `temperature` | Room setpoints: `trv_<room>`, the valve's setpoint. |
| `home_assistant` | any | `value` | Hot water: `hot_water_outlet_temperature` (`hot_water_entity`). |

Home Assistant's sensors look one hour back, so a plan that stops being written
leaves the heaters in their last state.

## The code

- `main.py`: the entry point of the CronJobs. One flag per job
  (`--future`, `--historical`, `--generate_plan`, `--emergency_heat_check`,
  `--generate_dehumidifier_plan`, `--generate_battery_plan`, ...).
- `energy_automation/heating_plan.py`: the current planner. It marks the
  cheapest quarter to half of the coming slots as `Planned`, without looking at
  the tank. `emergency_heat_check()` writes `Emergency` when the tank's top is
  below `heat_now_percent`.
- `energy_automation/tibber_api.py`, `tibber_price_helpers.py`: prices in and
  out of InfluxDB.
- `energy_automation/influxdb.py`: InfluxDB access for the code above.
- `energy_automation/dehumidifier_plan.py`, `battery_plan.py`: the same idea
  for a dehumidifier and a UPS.
- `energy_automation/heat_plan.py`: the first planner, which writes to the
  `heat_plan` bucket that nothing reads any more. `--generate_plan` no longer runs
  `heat_plan.new_plan()`; it runs only `heating_plan.generate_plan()`.
- `energy_automation/conf/`: default configuration. The deployed configuration
  is mounted over it from the GitOps repository. Owner-only.
- `energy_automation/planner/`: the tank-aware planner. Standard library only.

## The tank-aware planner

`energy_automation/planner/` plans the heaters from the tank's heat, the load forecast and the prices.

**It is in shadow mode by default.** In shadow mode it writes its plan to separate measurements and controls nothing. Switching to `active` is the owner's step: turn off the old generator in the same change, so the plan has one writer.

### Commands

    python -m energy_automation.planner once [--dry-run]
    python -m energy_automation.planner serve
    python -m energy_automation.planner backtest --start YYYY-MM-DD --end YYYY-MM-DD
    python -m energy_automation.planner forecast-test --start YYYY-MM-DD --end YYYY-MM-DD

- `once` makes and publishes one plan. With `--dry-run` it writes nothing and prints one line per slot (start in local time, `on`/`off`, price, load, expected kWh, tank kWh), then the totals.
- `serve` plans at once, then again at every slot start plus `replan_offset_seconds`. It touches `heartbeat_file` after each published plan.
- `backtest` compares the planner with the stored plan over a period, in kWh, SEK and number of starts. It never writes. It forecasts the load with the model in `load_model`.
- `forecast-test` scores the three load models over a period (`--end` is excluded). It never writes. It prints one line per model and horizon, `hourly`, `outdoor`, `radiators`, each for 6 then 24 hours: `n` forecasts (one every 6 hours, the same for every model), the mean absolute error and the bias (forecast minus observed) of the mean load, in kW. A bad date, or a period with no usable forecast, prints an error and returns 2.

### Load models

`load_model` chooses how the planner forecasts the house's load. It changes only the forecast; the search and what is written stay the same.

| Model | Forecast |
|---|---|
| `hourly` | The default. The mean load by hour of day over the last `load_history_days` days, as before. |
| `outdoor` | Fitted on the last `fit_history_days` days: a load for each 3-hour block of the local day plus a term for the 24-hour mean outdoor temperature. A colder day can only raise the load. |
| `radiators` | As `outdoor`, plus a term for the radiator valves' mean heating demand over the fresh rooms. More demand can only raise the load. |

The outdoor temperature comes from `outdoor_entity`. When it has no value in the last `outdoor_max_age_hours` hours, the planner uses `outdoor_fallback_entity` plus `outdoor_fallback_offset_c`, with the note `outdoor from fallback`.

The models fall back, in the status `message`:

- `radiators` with no fresh room or no demand uses `outdoor`, note `no radiator demand`.
- `outdoor` with no outdoor temperature, or too little history to fit, uses `hourly`, note `load model fell back to hourly`.

Keep `hourly` until `forecast-test` shows a model does better on the house's own history. Run it over at least a few weeks, compare the 24-hour error and bias, and only then set `load_model`. The review found no gain from `radiators` over `outdoor`; it is there so `forecast-test` can show when that changes.

### Room setpoints

The planner can also compute the radiators' setpoints, the job of the `climate` series that `main.py --generate_plan` writes today. `setpoint_mode` turns this on, apart from `mode`:

| `setpoint_mode` | What happens |
|---|---|
| `"off"` | The default. No setpoint is computed or written. |
| `"shadow"` | The levels go to `climate_shadow`, the rooms to `room_setpoint`. Nothing reads them. |
| `"active"` | The levels go to `climate`, the rooms to `room_setpoint`. Only the owner sets this. |

For each slot from the current one on, the slot's price picks three levels, `Home`, `Away` and `Sleep`, from `home_levels_c`, `away_levels_c` and `sleep_levels_c`. The price range, from the start of the current local day, is cut into as many equal parts as the list has temperatures, and the cheapest part gets the warmest. The levels change only when new prices arrive or the day changes.

Each room in `room_setpoints` then gets a `home`, `sleep` and `away` setpoint: a level plus an offset, or a fixed temperature, kept within `setpoint_min_c` and `setpoint_max_c`. The default table:

| Rooms | `home` | `sleep` | `away` |
|---|---|---|---|
| family_room, dining_room, office, kitchen, living_room | `Sleep` + 1.5 | `Sleep` + 0.5 | `Away` |
| den, hobby_room, laundry_room, stairway_bottom | `Sleep` - 1.5 | `Sleep` - 2.0 | `Away` |
| master_bedroom | `Sleep` + 1.5 | 18 | `Away` |
| guest_room | 19 | 20.5 | `Away` |

The gym has no rule. A room keeps its rule when its valve is silent.

To make one room colder, set `room_setpoints` in `PLANNER_CONFIG`. It replaces the whole table, so list every room you want to keep. A value is a number, or `[level, offset]` with `level` one of `"Home"`, `"Away"`, `"Sleep"` and an offset from -10 to 10. This keeps the default table and makes `hobby_room` one degree colder at home and asleep:

```json
{
  "room_setpoints": {
    "family_room":     {"home": ["Sleep", 1.5],  "sleep": ["Sleep", 0.5],  "away": ["Away", 0]},
    "dining_room":     {"home": ["Sleep", 1.5],  "sleep": ["Sleep", 0.5],  "away": ["Away", 0]},
    "office":          {"home": ["Sleep", 1.5],  "sleep": ["Sleep", 0.5],  "away": ["Away", 0]},
    "kitchen":         {"home": ["Sleep", 1.5],  "sleep": ["Sleep", 0.5],  "away": ["Away", 0]},
    "living_room":     {"home": ["Sleep", 1.5],  "sleep": ["Sleep", 0.5],  "away": ["Away", 0]},
    "den":             {"home": ["Sleep", -1.5], "sleep": ["Sleep", -2.0], "away": ["Away", 0]},
    "hobby_room":      {"home": ["Sleep", -2.5], "sleep": ["Sleep", -3.0], "away": ["Away", 0]},
    "laundry_room":    {"home": ["Sleep", -1.5], "sleep": ["Sleep", -2.0], "away": ["Away", 0]},
    "stairway_bottom": {"home": ["Sleep", -1.5], "sleep": ["Sleep", -2.0], "away": ["Away", 0]},
    "master_bedroom":  {"home": ["Sleep", 1.5],  "sleep": 18,              "away": ["Away", 0]},
    "guest_room":      {"home": 19,              "sleep": 20.5,            "away": ["Away", 0]}
  }
}
```

An empty object writes no `room_setpoint`.

The planner does not decide who is home or whether it is night, and sends nothing to a valve. Home Assistant chooses between home, sleep and away and sets the valves, as today. In `"active"` it reads the planner's `climate` with no change on its side. Today it adds its own offsets per room; `room_setpoint` is there so it can read the rooms from the planner later.

`climate` has one writer at a time: the old generator (`confuoco-cron-hourly-plan-generator`, `main.py --generate_plan`) or the planner with `"setpoint_mode": "active"`. That job writes both `water_battery` and `climate`, so the owner switches `"mode": "active"`, `"setpoint_mode": "active"` and suspends the job in one change. **Suspending the old generator without `"setpoint_mode": "active"` stops the setpoints**: `climate` is no longer written and Home Assistant's sensors run out.

### Environment variables

| Variable | Meaning |
|---|---|
| `INFLUX_URL` | InfluxDB address. Default `http://influxdb.influxdb.svc.cluster.local:8086`. |
| `INFLUX_ORG` | InfluxDB organisation. Required. |
| `INFLUX_TOKEN` | InfluxDB token. Required. Set it in the environment only. |
| `TANK_TOP_FRIENDLY_NAME` | Friendly name of the tank's top sensor, for the older `main.py` jobs. Default `Tank Top Temperature`. |
| `PRICE_ENTITY_ID` | Entity ID of the current electricity price, for the older `main.py` jobs. Default `electricity_price`. |
| `TIBBER_TOKEN` | Tibber token. Set it in the environment only. |
| `PLANNER_CONFIG` | Path to a JSON file with settings. No file gives the defaults. |

Never put a token or the house's address in code, tests or docs.

### Settings

`PLANNER_CONFIG` is a JSON object. Unknown keys, wrong types and values out of range are refused.

| Setting | Default | Meaning |
|---|---|---|
| `mode` | `"shadow"` | `"shadow"` or `"active"`. |
| `timezone` | `"Europe/Stockholm"` | Time zone of the house. |
| `capacity_kwh_per_k` | `1.9` | Heat held by the tank per kelvin, kWh/K. Above 0. |
| `tank_min_c` | `34.0` | Lowest mean tank temperature, °C. |
| `tank_max_c` | `59.0` | Highest mean tank temperature, °C. Above `tank_min_c`. |
| `bottom_offset_c` | `10.0` | Offset used with the bottom sensor, °C. 0 or more. |
| `reserve_kwh` | `5.0` | Heat to keep in the tank. 0 up to the usable kWh. |
| `heater_kw` | `10.5` | Power of all heaters, kW. Above 0. |
| `min_heater_kw` | `4.0` | Least heater power to run, kW. 0 up to `heater_kw`. |
| `max_house_kw` | `null` | Limit on the house's power, kW. `null` or above 0. |
| `start_penalty_sek` | `0.05` | Cost added for each heater start, SEK. 0 or more. |
| `reserve_penalty_sek_per_kwh` | `1.0` | Cost per kWh below the reserve, SEK. Above 0. |
| `energy_step_kwh` | `0.25` | Step of the planner's energy search, kWh. Above 0. |
| `load_history_days` | `3` | Days of history for the load forecast. 1 to 14. |
| `load_safety_factor` | `1.1` | Factor on the forecast load. 0.5 to 3. |
| `default_load_kw` | `2.0` | Load where none was seen, kW. 0 or more. |
| `sensor_max_age_minutes` | `30` | A sensor older than this is stale. 1 or more. |
| `min_horizon_slots` | `16` | Fewest priced slots needed to plan. 1 or more. |
| `replan_offset_seconds` | `20` | Delay after a slot starts before `serve` plans. 0 to 600. |
| `heartbeat_file` | `"/tmp/planner-heartbeat"` | File touched after each published plan. |
| `top_entity` | `"tank_top_temperature"` | Top tank sensor. |
| `bottom_entity` | `"tank_bottom_temperature"` | Bottom tank sensor. |
| `contactor_entities` | `heater_1_contactor_energy` and `heater_2_contactor_energy` | Contactor energy counters. A non-empty list. |
| `contactor_on_kwh` | `0.00003` | Counter rise per slot that means a contactor was on. Above 0. |
| `import_entity` | `"grid_energy_import"` | The house's grid meter. |
| `load_model` | `"hourly"` | Load forecast: `"hourly"`, `"outdoor"` or `"radiators"`. See "Load models". |
| `fit_history_days` | `28` | Days of history the `outdoor` and `radiators` models are fitted on. 7 to 60. |
| `outdoor_entity` | `"outdoor_temperature"` | Outdoor temperature sensor. |
| `outdoor_max_age_hours` | `12` | With no `outdoor_entity` value this recent, the fallback is used. 1 to 48. |
| `outdoor_fallback_entity` | `"weather_home"` | Fallback outdoor temperature, the weather service entity. |
| `outdoor_fallback_field` | `"temperature"` | Field of the fallback entity. |
| `outdoor_fallback_offset_c` | `1.2` | Added to the fallback's temperature, °C. -10 to 10. |
| `house_state` | `false` | Publish the rooms' and the house's state. `true` or `false`. |
| `rooms` | `family_room`, `dining_room`, `den`, `guest_room`, `gym`, `office`, `kitchen`, `laundry_room`, `master_bedroom` | Rooms with a radiator valve `trv_<room>`. A list, possibly empty, of distinct names of letters, digits and `_`. |
| `room_temp_entities` | `guest_room`: `guest_room_temperature`, `laundry_room`: `laundry_room_temperature` | A JSON object from room to a temperature sensor read instead of the valve's own. Rooms not in `rooms` are ignored. |
| `room_max_age_hours` | `8` | A room's reading older than this is stale. 1 to 48. |
| `hot_water_entity` | `"hot_water_outlet_temperature"` | Hot water outlet sensor. |
| `hot_water_rise_k` | `4.0` | Rise of the hot water outlet in one 15-minute slot that marks hot water use, K. Above 0. |
| `setpoint_mode` | `"off"` | Room setpoints: `"off"`, `"shadow"` or `"active"`. Only the owner sets `"active"`. |
| `home_levels_c` | `[17.5, 18.0, 18.0, 18.5, 18.5]` | `Home` setpoint by price level, coldest first, °C. Non-empty, never falling, each 5 to 25. |
| `away_levels_c` | `[17.0, 17.0, 17.5]` | `Away` setpoint by price level, as above. |
| `sleep_levels_c` | `[17.0, 17.5, 18.0, 18.5]` | `Sleep` setpoint by price level, as above. |
| `setpoint_min_c` | `5.0` | Lowest room setpoint, °C. 5 up to `setpoint_max_c`. |
| `setpoint_max_c` | `23.0` | Highest room setpoint, °C. `setpoint_min_c` up to 25. |
| `room_setpoints` | the default table of rooms | Each room's `home`, `sleep` and `away` setpoint. A JSON object that replaces the whole table. |

### What it writes

All to bucket `energy_plan`, for every slot of the horizon on each run.

| Mode | Measurement | Fields |
|---|---|---|
| shadow | `water_battery_shadow` (tag `type=bool`) | `Planned` |
| active | `water_battery` (tag `type=bool`) | `Planned` |
| both | `water_battery_plan` (tag `mode`) | `expected_kwh`, `energy_kwh`, `load_kw`, `price` |
| both | `planner_status` (tag `mode`) | `ok`, `message`, `tank_kwh`, `horizon_slots`, `cost_sek` |
| both, `house_state` on | `room_heat` (tags `mode`, `room`) | `temp_c`, `setpoint_c`, `demand_pct`, `deficit_k`, one point per fresh room |
| both, `house_state` on | `house_heat` (tag `mode`) | `outdoor_c`, `demand_pct`, `deficit_k`, `rooms_fresh`, `rooms_total`, `base_load_kw`, `hot_water_kwh_day` |
| `setpoint_mode` `"shadow"` | `climate_shadow` (tag `type=temp`) | `Home`, `Away`, `Sleep` |
| `setpoint_mode` `"active"` | `climate` (tag `type=temp`) | `Home`, `Away`, `Sleep` |
| `setpoint_mode` `"shadow"` or `"active"` | `room_setpoint` (tags `mode`, `room`) | `home`, `sleep`, `away` |

The setpoints are one point per slot, at the slot's start, from the current slot to the last with a price. They are written before the tank's plan, whether or not it succeeds, and never with `--dry-run`. With too few prices none are written and those already written stay. An error in them is logged as `setpoints failed`, joins the status `message` and makes `ok` false. `once --dry-run` prints the current slot's levels when `setpoint_mode` is not `"off"`.

`room_heat` and `house_heat` are written once per run, at the run's time, after the status and never with `--dry-run`. A field with no value is left out; `rooms_fresh` and `rooms_total` are always written. A room is fresh when its valve's local temperature is under `room_max_age_hours` old. The hot water figure counts only slots with the heaters off, mostly by day, so it errs high: it is for the dashboard, not the plan.

`Emergency` is never written by the planner. In active mode `water_battery` is the series the old generator writes, so the owner suspends the old generator at the switch. The same job writes `climate`, so the switch also sets `"setpoint_mode": "active"`: see "Room setpoints".

### When something fails

| Failure | Result |
|---|---|
| Tank top sensor stale | Plans from an empty tank: heats soon. Status `ok` is false. |
| Prices missing | No new plan. Slots already published stay. Status `ok` is false. |
| InfluxDB down | No plan and no status. The heartbeat file ages and the liveness probe restarts the pod. |
| Outdoor sensor silent for `outdoor_max_age_hours` | Uses `outdoor_fallback_entity` plus `outdoor_fallback_offset_c`. Note `outdoor from fallback`. Status `ok` stays true. |
| No outdoor temperature at all | `outdoor` and `radiators` use `hourly`. Notes `no outdoor temperature` and `load model fell back to hourly`. `house_heat` has no `outdoor_c`. Status `ok` stays true. |
| A valve silent for `room_max_age_hours` | The room is left out: no `room_heat` point, a lower `rooms_fresh`, and `radiators` uses the other rooms. With no fresh room, `radiators` uses `outdoor`, note `no radiator demand`. |
| Error in the house's state | Logged as `house state failed`. That run writes no `room_heat` or `house_heat`. The plan and status are already written and do not change. |
| Planner stopped, active mode | Published slots run out at the end of the last horizon. Then Home Assistant's sensor goes `unknown` and its own fallback, if you set one up, or the emergency CronJob heats. |

## Rules

- This code switches real heaters in a real house in winter. A change must not
  alter what an existing `main.py` flag writes unless its ticket says so.
- New behaviour starts off, or in shadow mode, and is turned on by
  configuration.
- No token, password or address in code, tests or docs. Secrets come from
  environment variables.
- `energy_automation/planner/` and `tests/` use the Python standard library
  only, and tests never use the network or the real clock.

## Checks

    bash scripts/check.sh                       # everything CI runs
    python3 -m unittest tests.test_<name> -q    # one test file

## Images

A merge to `main` publishes `ghcr.io/devclef/confuoco:edge` and
`:sha-<commit>`. A git tag `vX.Y.Z` publishes `:X.Y.Z`, once. The CronJobs run
a fixed version, so nothing merged here reaches the house until the owner
tags a version and changes the GitOps repository.
