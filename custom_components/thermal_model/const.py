"""Constants and Beach defaults for the Thermal Model integration."""

from __future__ import annotations

DOMAIN = "thermal_model"
STORAGE_VERSION = 1
PLATFORMS = ["sensor", "binary_sensor"]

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

# Per-zone keys
CONF_NAME = "name"
CONF_CONTROL_CLIMATE = "control_climate"      # thermostat used for control (HomeKit)
CONF_EQUIPMENT_CLIMATE = "equipment_climate"  # ecobee cloud climate with equipment_running
CONF_TEMPERATURE = "temperature"              # optional override for indoor temp
CONF_HISTORY_TEMPERATURE = "history_temperature"  # fine-grained temp for backfill
CONF_HUMIDITY = "humidity"
CONF_BOUNDARY = "boundary_temperature"        # e.g. garage/basement next to the zone
CONF_SOLAR_PRIOR = "solar_prior"              # e/s/w/n relative window weights

BEACH_DEFAULTS = {
    CONF_OUTDOOR_TEMP: "sensor.weather_station_temperature",
    CONF_OUTDOOR_HUMIDITY: "sensor.weather_station_humidity",
    CONF_WIND: "sensor.weather_station_wind_speed_average",
    CONF_IRRADIANCE: "sensor.weather_station_irradiance",
    CONF_ZONES: [
        {
            CONF_NAME: "Upstairs",
            CONF_CONTROL_CLIMATE: "climate.upstairs",
            CONF_EQUIPMENT_CLIMATE: "climate.upstairs_2",
            CONF_HISTORY_TEMPERATURE: "sensor.hvac_upstairs_indoor_temp",
            CONF_HUMIDITY: "sensor.upstairs_humidity",
            CONF_BOUNDARY: None,
            # 3rd floor: heavy east glazing, vaulted 9→14 ft, roof exposure
            CONF_SOLAR_PRIOR: {"e": 1.2, "s": 0.6, "w": 0.6, "n": 0.15},
        },
        {
            CONF_NAME: "Downstairs",
            CONF_CONTROL_CLIMATE: "climate.downstairs",
            CONF_EQUIPMENT_CLIMATE: "climate.downstairs_2",
            CONF_HISTORY_TEMPERATURE: "sensor.hvac_downstairs_indoor_temp",
            CONF_HUMIDITY: "sensor.downstairs_humidity",
            # 1st-floor garage / pump room side
            CONF_BOUNDARY: "sensor.basement_temperature_2",
            CONF_SOLAR_PRIOR: {"e": 0.8, "s": 0.4, "w": 0.4, "n": 0.15},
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
