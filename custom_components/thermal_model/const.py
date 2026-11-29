"""Constants and Beach defaults for the Thermal Model integration."""

from __future__ import annotations

DOMAIN = "thermal_model"
STORAGE_VERSION = 1
PLATFORMS = ["sensor", "binary_sensor", "text", "datetime", "button", "switch"]

SAMPLE_SECONDS = 60
LEARN_EVERY_MINUTES = 5
WINDOW_MINUTES = 20
BUFFER_MINUTES = 90
BACKFILL_DAYS = 10
SAVE_EVERY_MINUTES = 15

READY_MIN_UPDATES = 300
READY_MAX_RMSE = 1.0
# Active-mode evidence needed before a mode's predictions count as ready
# (weighted 20-minute windows, ~12 h of runtime).
READY_MIN_MODE_SAMPLES = 36

# Global input keys
CONF_OUTDOOR_TEMP = "outdoor_temperature"
CONF_OUTDOOR_HUMIDITY = "outdoor_humidity"
CONF_WIND = "wind_speed"
CONF_IRRADIANCE = "irradiance"
CONF_ZONES = "zones"
CONF_FORECAST = "forecast"                    # weather entity with hourly forecasts
CONF_OPENINGS = "openings"                    # door/window binary_sensors; learning pauses while open
CONF_PEOPLE = "people"                        # [{name, person, tracker, waze}]
CONF_AIRPORT_DRIVE = "airport_drive"          # Waze sensor: home airport → home
CONF_FLIGHT_CALENDARS = "flight_calendars"
CONF_AIRPORTS = "airports"                    # codes/names that count as "home airport"
CONF_LANDING_BUFFER = "landing_buffer"        # minutes wheels-down → driving away
CONF_HOUSE_LOAD = "house_load"                # whole-house consumption (W or kW)
CONF_PV_FORECAST = "pv_forecast"              # Solcast forecast sensors with detailedHourly
CONF_IMPORT_RATE = "import_rate"              # $/kWh sensor
CONF_EXPORT_RATE = "export_rate"              # $/kWh sensor
CONF_CO2 = "co2_intensity"                    # gCO2/kWh sensor

# Per-zone keys
CONF_NAME = "name"
CONF_CONTROL_CLIMATE = "control_climate"      # thermostat used for control (HomeKit)
CONF_EQUIPMENT_CLIMATE = "equipment_climate"  # ecobee cloud climate with equipment_running
CONF_TEMPERATURE = "temperature"              # optional override for indoor temp
CONF_HISTORY_TEMPERATURE = "history_temperature"  # fine-grained temp for backfill
CONF_HUMIDITY = "humidity"
CONF_BOUNDARY = "boundary_temperature"        # e.g. garage/basement next to the zone
CONF_SOLAR_PRIOR = "solar_prior"              # e/s/w/n relative window weights
CONF_SCHEDULE_KEY = "schedule_key"            # floor key in the hvac_* schedule helpers
CONF_POWER = "power"                          # zone HVAC power meter (W or kW)
CONF_ROOMS = "rooms"                          # [{name, temperature, occupancy, role, sleepers, motion_bedroom}]

BEACH_DEFAULTS = {
    CONF_OUTDOOR_TEMP: "sensor.weather_station_temperature",
    CONF_OUTDOOR_HUMIDITY: "sensor.weather_station_humidity",
    CONF_WIND: "sensor.weather_station_wind_speed_average",
    CONF_IRRADIANCE: "sensor.weather_station_irradiance",
    CONF_FORECAST: "weather.forecast_beach",
    CONF_OPENINGS: [],
    CONF_PEOPLE: [
        {"name": "Riley", "person": "person.riley_hire", "tracker": "device_tracker.rileys_iphone",
         "waze": "sensor.waze_riley_to_beach"},
        {"name": "Heather", "person": "person.heather", "tracker": "device_tracker.heather_hire_iphone",
         "waze": "sensor.waze_heather_to_beach"},
        {"name": "Steve", "person": "person.steve", "tracker": "device_tracker.iphone_main",
         "waze": "sensor.waze_steve_to_beach"},
    ],
    CONF_AIRPORT_DRIVE: "sensor.waze_korf_to_beach",
    CONF_FLIGHT_CALENDARS: ["calendar.family", "calendar.personal"],
    CONF_AIRPORTS: ["ORF", "KORF", "NORFOLK"],
    CONF_LANDING_BUFFER: 30,
    CONF_HOUSE_LOAD: "sensor.solaredge_power_consumption",
    CONF_PV_FORECAST: ["sensor.solcast_pv_forecast_forecast_today", "sensor.solcast_pv_forecast_forecast_tomorrow"],
    CONF_IMPORT_RATE: "sensor.dominion_nc_electric_rate",
    CONF_EXPORT_RATE: "sensor.dominion_nc_export_credit_rate",
    CONF_CO2: "sensor.electricity_maps_co2_intensity",
    CONF_ZONES: [
        {
            CONF_NAME: "Upstairs",
            CONF_SCHEDULE_KEY: "upstairs",
            CONF_CONTROL_CLIMATE: "climate.upstairs",
            CONF_EQUIPMENT_CLIMATE: "climate.upstairs_2",
            CONF_HISTORY_TEMPERATURE: "sensor.hvac_upstairs_indoor_temp",
            CONF_HUMIDITY: "sensor.upstairs_humidity",
            CONF_POWER: "sensor.hvac_upstairs_power",
            CONF_BOUNDARY: None,
            # 3rd floor: heavy east glazing, vaulted 9→14 ft, roof exposure
            CONF_SOLAR_PRIOR: {"e": 1.2, "s": 0.6, "w": 0.6, "n": 0.15},
            CONF_ROOMS: [
                {"name": "Thermostat (landing)", "temperature": "sensor.upstairs_temperature",
                 "occupancy": "binary_sensor.upstairs_occupancy", "role": "thermostat"},
                {"name": "Living Room", "temperature": "sensor.kitchen_temperature_2",
                 "occupancy": "binary_sensor.apollo_living_room_ld2450_presence",
                 "occupancy_fallback": "binary_sensor.kitchen_occupancy_2"},
                {"name": "Primary Bedroom", "temperature": "sensor.primary_bedroom_temperature",
                 "occupancy": "binary_sensor.primary_bedroom_occupancy", "sleepers": ["Heather", "Steve"]},
            ],
        },
        {
            CONF_NAME: "Downstairs",
            CONF_SCHEDULE_KEY: "downstairs",
            CONF_CONTROL_CLIMATE: "climate.downstairs",
            CONF_EQUIPMENT_CLIMATE: "climate.downstairs_2",
            CONF_HISTORY_TEMPERATURE: "sensor.hvac_downstairs_indoor_temp",
            CONF_HUMIDITY: "sensor.downstairs_humidity",
            CONF_POWER: "sensor.hvac_downstairs_power",
            # 1st-floor garage / pump room side
            CONF_BOUNDARY: "sensor.basement_temperature_2",
            CONF_SOLAR_PRIOR: {"e": 0.8, "s": 0.4, "w": 0.4, "n": 0.15},
            CONF_ROOMS: [
                {"name": "Thermostat (hall)", "temperature": "sensor.downstairs_temperature",
                 "occupancy": "binary_sensor.downstairs_occupancy", "role": "thermostat"},
                {"name": "Alex Bedroom", "temperature": "sensor.h8n2_temperature",
                 "occupancy": "binary_sensor.h8n2_occupancy", "toggle": True},
                {"name": "Office", "temperature": "sensor.office_temperature",
                 "occupancy": "binary_sensor.office_occupancy"},
                {"name": "Riley Bedroom", "temperature": "sensor.riley_bedroom_temperature",
                 "occupancy": "binary_sensor.riley_bedroom_occupancy", "sleepers": ["Riley"]},
                {"name": "Basement", "temperature": "sensor.basement_temperature",
                 "occupancy": "binary_sensor.basement_occupancy",
                 "weight_scale": 0.1, "freeze_below": 45},
            ],
        },
    ],
}

# Per-zone thermal-mass priors from the floor plan. Envelope rate ≈ UA/C, so a
# larger air volume and roof exposure shift the starting guesses.
ZONE_PRIORS = {
    "Upstairs": {"envelope": (0.045, 0.04), "coupling": (0.10, 0.10), "boundary": (0.0, 0.001)},
    "Downstairs": {"envelope": (0.035, 0.04), "coupling": (0.12, 0.10), "boundary": (0.03, 0.05)},
}

MODES = ("heat", "heat_aux", "cool", "off")

FORECAST_REFRESH_MINUTES = 30
PATH_MINUTES = 480
PATH_EVERY = 10

# ---- Beach schedule helpers (read-only; Phase 2 mirrors Smart Recovery) ----
BLOCKS = ("wake", "day", "evening", "sleep")
NEXT_BLOCK = {"wake": "day", "day": "evening", "evening": "sleep", "sleep": "wake"}
SCHED_BLOCK = "binary_sensor.hvac_block_{block}"
SCHED_SETPOINT = "input_number.hvac_{key}_cool_{block}"   # one comfort setpoint per block
SCHED_AUTO_BAND = "{{% from 'hvac.jinja' import auto_band %}}{{{{ auto_band('{key}', '{block}') }}}}"
SCHED_MANUAL = "input_boolean.hvac_{key}_manual_active"
SCHED_AWAY = "input_boolean.hvac_{key}_away"
SCHED_HOLD = "input_boolean.hvac_hold"
SCHED_MAX_LEAD = "input_number.hvac_max_recovery_minutes"
OLD_LEAD = "sensor.hvac_{key}_time_to_{block}"
OLD_RECOVERING = "input_boolean.hvac_{key}_recovering"
OLD_RATE = "input_number.hvac_{key}_rate_{mode}_{part}"   # mode heat/cool, part slope/intercept
OLD_OUTDOOR = "sensor.hvac_outdoor_reference"

SCORECARD_KEEP = 60
SCORECARD_MIN_GAP = 1.0        # °F between indoor and target for a run to count as a recovery
SCORECARD_MAX_MINUTES = 600

# ---- Phase 3: return home ----
SCHED_AWAY_HEAT = "input_number.hvac_{key}_heat_away"
SCHED_AWAY_COOL = "input_number.hvac_{key}_cool_away"
FR24_ADD = "text.flightradar24_add_to_track"
FR24_TRACKED = "sensor.flightradar24_additional_tracked"
CALENDAR_REFRESH_MINUTES = 15
CALENDAR_LOOKAHEAD_HOURS = 72
FR24_TRACK_WITHIN_HOURS = 18
HUMIDITY_GUARD_RH = 60.0

# ---- Phase 4: cost-aware start ----
COST_STEP_MINUTES = 10        # candidate start spacing
COST_EXTRA_LOOKBACK = 120     # look this far before the latest on-time start (or max lead)
COST_TAIL_MINUTES = 60        # keep pricing this long after the block starts
DEFAULT_IMPORT_RATE = 0.13

# Bump when room sensors are physically moved: learned room offsets and last-seen
# times are cleared once on the next start, and the move is logged.
ROOM_LAYOUT = "2026-11-29"   # all sensors moved to the placement plan; Kitchen → Living Room

# Aux strips are locked out by the ecobee above this outdoor temperature
# (Riley's "Aux Heat Max Outdoor Temp", set 2026-11-29). No aux leads or aux plans above it.
CONF_AUX_MAX_OUTDOOR = "aux_max_outdoor"
AUX_MAX_OUTDOOR = 35.0
# The ecobee decides the lockout from its own weather-service outdoor temperature, which can
# differ from the Tempest by several degrees (42 vs 50.9 °F on 2026-11-29). Use it for "now".
CONF_AUX_OUTDOOR = "aux_outdoor_weather"
AUX_OUTDOOR_WEATHER = "weather.upstairs"
# Live room priority goes through the schedule script via these helpers (°F, -3..3).
PRIORITY_OFFSET = "input_number.hvac_{key}_priority_offset"
PRIORITY_MIN_WRITE_MINUTES = 10     # don't nudge the offset more often than this (except back to 0)
