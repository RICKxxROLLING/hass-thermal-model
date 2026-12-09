"""Constants and per-property profiles (Beach, Figtree Cottage, Figtree Main House) for the Thermal Model integration."""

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

# ---- v0.7: profiles and generic options (absent keys keep the Beach behaviour) ----
CONF_PROFILE = "profile"                      # "beach" (default) / "figtree_cottage"
PROFILE_BEACH = "beach"
PROFILE_FIGTREE_COTTAGE = "figtree_cottage"
PROFILE_FIGTREE_MAIN_HOUSE = "figtree_main_house"
# ---- v0.11: shadow-only entries, estimated window state (absent keys: nothing changes) ----
# A shadow-only entry predicts and logs and can never write to Home Assistant: no live-control
# switches, no auto-calibration, no pre-cool helper, no Flightradar24 requests. Every service
# call the coordinator makes goes through one guard that refuses them.
CONF_SHADOW_ONLY = "shadow_only"
# Plan the comfort blocks as if someone were home, so the nightly start time is predicted
# (and can be checked) every day while the house is empty. Only honoured on shadow-only entries.
CONF_PLAN_AS_OCCUPIED = "plan_as_occupied"
# Per zone: estimate whether the room's windows are open (see openings.py). Open minutes are
# kept out of learning. {"override": input_boolean (on = open), "tolerance_f", "tolerance_rh"}
CONF_WINDOWS = "windows"
# Per zone: ISO time; history before it is not learned from (e.g. a sensor that was frozen).
CONF_HISTORY_START = "history_start"
# 11–12 in stone/concrete walls. Fitted on 2026-12-02 Kitchen data (cool-down and rebound,
# 14 h free run): a wall node cut the simulation error from 0.38 to 0.14 °F; any tau_in of
# 6–16 h fit about equally, tau_out ≥ 20 h; heat soak ≈ 0.27 /h.
COTTAGE_WALL = {"tau_in": 8.0, "tau_out": 30.0}
# Beach: wood frame, drywall, furnishings (v0.9.4, Riley 2026-12-02: "drywall walls as the
# starting point"). Light mass that follows the room within a couple of hours and sits inside
# the insulation, so it barely feels the outdoors. The heat soak itself is learned.
BEACH_WALL = {"tau_in": 2.0, "tau_out": 30.0}
# Beach LiDAR geometry (2026-12-03, docs/beach-room-geometry.md). Glass per facing is
# [open, shaded]; shaded = under the covered deck/porch. Downstairs includes the basement
# landing, entry and elevator lobby (open to the stairwell) but not the workshop, which is
# behind a door and is the zone's boundary.
# Nameplates and AHRI ratings (Riley, 2026-12-04). Heating capacity in BTU/h at outdoor °F
# (AHRI; the 17 °F and 5 °F points include defrost). Both air handlers have 10 kW strips on 240 V.
BEACH_EQUIPMENT_UPSTAIRS = {
    "name": "Carrier 25HCE436C300, 3 ton single-stage (2020)",
    "hp_capacity_btuh": {"47": 35000, "17": 21200},
    "aux_kw": 10.0,
}
BEACH_EQUIPMENT_DOWNSTAIRS = {
    "name": "Carrier 25SPA524A301 + FT4BNXB24L, 2 ton single-stage (2024), AHRI 213280173",
    "hp_capacity_btuh": {"47": 22800, "17": 14400, "5": 11000},
    "aux_kw": 10.0,
}
BEACH_GEOMETRY_UPSTAIRS = {
    "floor_m2": 102.9, "volume_m3": 337.4, "exterior_wall_m2": 135.0, "roof_m2": 103.0,
    "glass_m2": {"e": [18.5, 0.0], "ne": [0.9, 0.0], "se": [0.9, 0.0], "s": [0.95, 0.75],
                 "w": [10.23, 4.17], "n": [1.4, 0.0]},
}
BEACH_GEOMETRY_DOWNSTAIRS = {
    "floor_m2": 102.9, "volume_m3": 255.2, "exterior_wall_m2": 104.0, "roof_m2": 0.0,
    "glass_m2": {"e": [0.0, 7.9], "ne": [0.0, 0.8], "se": [0.0, 0.8], "s": [1.17, 0.83],
                 "w": [5.4, 0.0], "n": [1.6, 0.3]},
}
CONF_COOLING_ONLY = "cooling_only"            # no heat pump / aux: those terms stay at 0, no heating switch
CONF_WINDOW_MINUTES = "window_minutes"        # regression window; longer for whole-degree sensors
CONF_DOORS_CLOSED = "doors_closed"            # entity that is "on" while interior doors are closed
CONF_AIRPORT_DRIVE_MINUTES = "airport_drive_minutes"   # fixed airport → home minutes (no Waze)
CONF_SCORECARD_MIN_GAP = "scorecard_min_gap"  # °F a run must start from its setpoint to be scored
# Weather inputs can name a backup, used whenever the primary (a Tempest) is missing,
# unavailable or silent for SOURCE_MAX_AGE_MINUTES. Without a backup the primary is used as before.
BACKUP_SUFFIX = "_backup"
CONF_OUTDOOR_TEMP_BACKUP = "outdoor_temperature_backup"
CONF_OUTDOOR_HUMIDITY_BACKUP = "outdoor_humidity_backup"
CONF_WIND_BACKUP = "wind_speed_backup"
CONF_IRRADIANCE_BACKUP = "irradiance_backup"
SOURCE_MAX_AGE_MINUTES = 15
# Per-zone
CONF_STAGE_SOURCE = "stage_source"            # "equipment" (ecobee / hvac_action) or "commanded" (IR, e.g. Cielo)
STAGE_EQUIPMENT = "equipment"
STAGE_COMMANDED = "commanded"
CONF_WALL = "wall"                            # per zone: {"tau_in": h, "tau_out": h} hidden wall node (v0.9)
CONF_APPLIANCES_OFF = "appliances_off"        # entity that is "on" while the zone's appliances are off
# ---- v0.10: measured geometry and metered heat sources (absent keys: nothing changes) ----
CONF_GEOMETRY = "geometry"                    # per zone: measured areas/volume (see geometry.py)
CONF_HEAT_SOURCES = "heat_sources"            # per zone: [{entity, name, kw?, on_above?, off_below?}] (see heat_sources.py)
CONF_EQUIPMENT = "equipment"                  # per zone (v0.10.2): rated heat-pump capacity and aux strip kW

# ---- v0.8: pre-cool from a comfort schedule and arrivals (absent keys: nothing changes) ----
CONF_CALIBRATION = "calibration_number"       # per zone: room sensor's offset entity (Cielo), auto-calibrated (v0.9.5)
CALIBRATION_MIN_HOLDS = 3                     # holds since the last change before another step
CALIBRATION_MIN_INTERVAL_H = 20               # at most one 1 °F step a day
CALIBRATION_STEP_AT = 0.75                    # learned gap (°F) that triggers a step
CALIBRATION_SETTLE_MINUTES = 60               # wait this long for the first reading on the new scale
CONF_DOORS_SCHEDULE = "doors_schedule"        # schedule the doors-closed entity follows (when it's a template)
CONF_OCCUPANCY = "occupancy"                  # entities meaning "someone is there": person/device_tracker home, else on
CONF_COMFORT_BLOCKS = "comfort_blocks"        # per zone: [{"schedule": schedule.x, "setpoint": input_number.y}]
CONF_PRECOOL_TARGET = "precool_target"        # per zone: input_number the model sets to the target (0 = none) when live
SCHEDULE_REFRESH_MINUTES = 30
PRECOOL_LOOKAHEAD_HOURS = 72
# Commanded (IR) cooling: the unit reports nothing back, so effort is inferred from the command.
# At least this many °F above the setpoint in cool mode = full effort (an inverter runs flat out
# far from setpoint); within it the inverter is throttling to an unknown level, so those minutes
# are kept out of learning instead of guessed.
COMMANDED_FULL_GAP = 1.0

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
            # 3rd floor: heavy east glazing, vaulted 9→14 ft, roof exposure. v0.10: the solar
            # starting values come from the measured glass in CONF_GEOMETRY (LiDAR, 2026-12-03).
            CONF_SOLAR_PRIOR: {"e": 1.2, "s": 0.6, "w": 0.6, "n": 0.15},
            CONF_WALL: dict(BEACH_WALL),
            CONF_GEOMETRY: dict(BEACH_GEOMETRY_UPSTAIRS),
            CONF_EQUIPMENT: dict(BEACH_EQUIPMENT_UPSTAIRS),
            CONF_HEAT_SOURCES: [
                # Gas range: no meter; the kitchen air monitor's NOx index jumps with combustion.
                {"entity": "sensor.home_air_quality_nox_index", "name": "Gas range",
                 "kw": 3.0, "on_above": 10, "off_below": 4},
            ],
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
            CONF_WALL: dict(BEACH_WALL),
            CONF_SOLAR_PRIOR: {"e": 0.8, "s": 0.4, "w": 0.4, "n": 0.15},
            CONF_GEOMETRY: dict(BEACH_GEOMETRY_DOWNSTAIRS),
            CONF_EQUIPMENT: dict(BEACH_EQUIPMENT_DOWNSTAIRS),
            CONF_HEAT_SOURCES: [
                # Ventless heat-pump washer/dryer: nearly all its draw ends up as heat, and the
                # laundry has a return but no supply, so it goes straight into this zone.
                {"entity": "sensor.laundry_all_in_one_power", "name": "Laundry combo"},
                # Riley's PC and desk, all on the River 3 in his room.
                {"entity": "sensor.riley_s_room_river_3_output_power", "name": "Riley PC (River 3)"},
            ],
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
                 "weight_scale": 0.0, "freeze_below": 45},   # v0.10: workshop = boundary only; freeze guard kept
            ],
        },
    ],
}

# Figtree Cottage (Nevis): two Cielo-controlled mini-splits on NEVLEC grid power, cooling only,
# both likely fixed-speed: Kitchen Gree GWC18QD 18k BTU/h, Bedroom ComfortStar CSA12CD 12k BTU/h.
# Two side-by-side stone gables, ridges north–south, square to the compass. East gable: "Kitchen"
# (a bedroom with a kitchenette), one vaulted room, glazed door + small window into an unconditioned
# sunroom on the east. West gable: Bedroom (south, vaulted) and Bathroom (north, flat ceiling, closed
# uninsulated attic above, no AC; served by the Bedroom unit); covered porch on the west.
# Doors between them are open by day and closed at night.
# v0.11.2: geometry from Polycam scans, 2026-12-09 (Figtree project, cottage-model/cottage-geometry.md).
# Construction overrides: ~45 cm rubble stone walls, single-glazed casements and French doors,
# uninsulated corrugated metal roof on tongue-and-groove boards, gable vents and old frames.
# mass_factor 30 checks out against the learned cooling rates (≈4.0 kW and ≈2.6 kW sensible at
# ≈6.7 and ≈5.7 °F/h); the slow stone mass is the wall node's job.
FIGTREE_COTTAGE_CONSTRUCTION = {
    "u_wall": 2.0, "u_glass": 5.8, "u_roof": 4.0, "ach": 1.5, "mass_factor": 30.0,
    "roof_solar": 0.07, "roof_faces": {"e": 0.5, "w": 0.5},
}
FIGTREE_COTTAGE_GEOMETRY_KITCHEN = {
    "floor_m2": 25.3, "volume_m3": 97.8,
    # N and S gables 14.7 m² each, plus the 19.0 m² east wall to the sunroom (unconditioned)
    "exterior_wall_m2": 48.4, "roof_m2": 37.0,
    "glass_m2": {"n": [1.4, 0.0], "s": [2.8, 0.0], "e": [0.0, 2.95]},   # east looks into the sunroom
    **FIGTREE_COTTAGE_CONSTRUCTION,
}
FIGTREE_COTTAGE_GEOMETRY_BEDROOM = {
    # Bedroom 13.8 m² / 54.2 m³ + Bathroom 9.7 m² / 27.1 m³
    "floor_m2": 23.5, "volume_m3": 81.3,
    "exterior_wall_m2": 44.5,          # S gable 15.5, W 10.9, Bathroom N 11.2 and W 6.9
    "roof_m2": 29.2,                   # Bedroom vault 19.5 + Bathroom ceiling under the attic 9.7
    "glass_m2": {"n": [2.5, 0.0], "s": [1.9, 0.0], "w": [0.0, 4.6]},    # west under the porch
    **FIGTREE_COTTAGE_CONSTRUCTION,
}
FIGTREE_COTTAGE_DEFAULTS = {
    CONF_PROFILE: PROFILE_FIGTREE_COTTAGE,
    CONF_COOLING_ONLY: True,
    CONF_WINDOW_MINUTES: 40,
    CONF_SCORECARD_MIN_GAP: 2.0,
    # Primary: the Tempest that's going in (same entity names as Beach's; remap in the options
    # if it comes up named differently). Until then, and whenever it drops out, the backups
    # (the failover sensors / Weather Underground stations) are used automatically.
    CONF_OUTDOOR_TEMP: "sensor.weather_station_temperature",
    CONF_OUTDOOR_HUMIDITY: "sensor.weather_station_humidity",
    CONF_WIND: "sensor.weather_station_wind_speed_average",
    CONF_IRRADIANCE: "sensor.weather_station_irradiance",
    CONF_OUTDOOR_TEMP_BACKUP: "sensor.outdoor_temperature_failover",
    CONF_OUTDOOR_HUMIDITY_BACKUP: "sensor.outdoor_humidity_failover",
    CONF_WIND_BACKUP: "sensor.isaintth45_wind_speed",
    CONF_IRRADIANCE_BACKUP: "sensor.isaintge361_solar_radiation",
    CONF_FORECAST: "weather.forecast_home",
    CONF_OPENINGS: [],
    # On only at night while Riley or guests are there; an empty cottage is left with doors open.
    CONF_DOORS_CLOSED: "binary_sensor.cottage_doors_closed",
    CONF_OCCUPANCY: ["person.riley", "input_boolean.cottage_occupied"],
    # binary_sensor.cottage_doors_closed = this schedule AND someone staying
    CONF_DOORS_SCHEDULE: "schedule.bedroom_night_hours",
    CONF_PEOPLE: [
        {"name": "Riley", "person": "person.riley", "tracker": "device_tracker.rileys_iphone", "waze": None},
    ],
    CONF_AIRPORT_DRIVE: None,
    CONF_AIRPORT_DRIVE_MINUTES: 45,        # + 30 min landing buffer ≈ 75 min landing → walking in
    CONF_FLIGHT_CALENDARS: [],
    CONF_AIRPORTS: ["SKB", "TKPK", "ST KITTS", "BASSETERRE"],
    CONF_LANDING_BUFFER: 30,
    CONF_HOUSE_LOAD: None,
    CONF_PV_FORECAST: [],
    CONF_IMPORT_RATE: "sensor.nevlec_power_rate",
    CONF_EXPORT_RATE: None,
    CONF_CO2: None,
    CONF_ZONES: [
        {
            CONF_NAME: "Cottage Kitchen",
            CONF_SCHEDULE_KEY: "cottage_kitchen",
            CONF_CONTROL_CLIMATE: "climate.cottage_bedroom_kitchen",
            CONF_EQUIPMENT_CLIMATE: None,
            CONF_STAGE_SOURCE: STAGE_COMMANDED,
            CONF_HUMIDITY: "sensor.cottage_bedroom_kitchen_humidity",
            CONF_POWER: None,
            CONF_BOUNDARY: None,
            CONF_APPLIANCES_OFF: "input_boolean.cottage_fridge_freezer_unplugged",
            CONF_SOLAR_PRIOR: {"e": 0.8, "s": 0.6, "w": 0.1, "n": 0.15},
            CONF_WALL: dict(COTTAGE_WALL),
            CONF_GEOMETRY: dict(FIGTREE_COTTAGE_GEOMETRY_KITCHEN),
            CONF_ROOMS: [],
            CONF_COMFORT_BLOCKS: [
                {"schedule": "schedule.cottage_evening_hours", "setpoint": "input_number.cottage_evening_setpoint"},
                {"schedule": "schedule.cottage_night_hours", "setpoint": "input_number.cottage_kitchen_night_setpoint"},
            ],
            CONF_PRECOOL_TARGET: "input_number.cottage_precool_kitchen",
            CONF_CALIBRATION: "number.cottage_bedroom_kitchen_temperature_offset",
        },
        {
            CONF_NAME: "Cottage Bedroom",
            CONF_SCHEDULE_KEY: "cottage_bedroom",
            CONF_CONTROL_CLIMATE: "climate.cottage_bedroom",
            CONF_EQUIPMENT_CLIMATE: None,
            CONF_STAGE_SOURCE: STAGE_COMMANDED,
            CONF_HUMIDITY: "sensor.cottage_bedroom_humidity",
            CONF_POWER: None,
            CONF_BOUNDARY: None,
            CONF_SOLAR_PRIOR: {"e": 0.1, "s": 0.6, "w": 0.9, "n": 0.1},
            CONF_WALL: dict(COTTAGE_WALL),
            CONF_GEOMETRY: dict(FIGTREE_COTTAGE_GEOMETRY_BEDROOM),
            CONF_ROOMS: [],
            CONF_COMFORT_BLOCKS: [
                {"schedule": "schedule.cottage_evening_hours", "setpoint": "input_number.cottage_evening_setpoint"},
                {"schedule": "schedule.cottage_night_hours", "setpoint": "input_number.cottage_comfort_setpoint"},
            ],
            CONF_PRECOOL_TARGET: "input_number.cottage_precool_bedroom",
            CONF_CALIBRATION: "number.cottage_bedroom_temperature_offset",
        },
    ],
}

# Figtree Main House (Nevis), v0.11, shadow only. Two bedrooms, each its own zone, each with a
# 2-ton inverter mini-split behind a Cielo (IR), on Sol-Ark solar + battery. ~10 in concrete
# block walls; uninsulated vaulted wood roof under standing-seam metal, ridge north–south, so
# the slopes face east and west and the west slope heats the rooms in the afternoon. Casement
# windows are opened by day with the unit switched off by hand; when a unit runs its room is
# shut off from the rest of the house. Master (~235 ft²): south end of the bedroom wing, east and
# west windows, glass French door south onto a covered porch. Guest (~215 ft²): middle of the
# wing, east and west windows. Users: Steve and Heather; occupancy follows the home-mode select.
FIGTREE_MAIN_HOUSE_DEFAULTS = {
    CONF_PROFILE: PROFILE_FIGTREE_MAIN_HOUSE,
    CONF_SHADOW_ONLY: True,
    CONF_PLAN_AS_OCCUPIED: True,
    CONF_COOLING_ONLY: True,
    CONF_WINDOW_MINUTES: 40,
    CONF_SCORECARD_MIN_GAP: 2.0,
    CONF_OUTDOOR_TEMP: "sensor.weather_station_temperature",
    CONF_OUTDOOR_HUMIDITY: "sensor.weather_station_humidity",
    CONF_WIND: "sensor.weather_station_wind_speed_average",
    CONF_IRRADIANCE: "sensor.weather_station_irradiance",
    CONF_OUTDOOR_TEMP_BACKUP: "sensor.outdoor_temperature_failover",
    CONF_OUTDOOR_HUMIDITY_BACKUP: "sensor.outdoor_humidity_failover",
    CONF_WIND_BACKUP: "sensor.isaintth45_wind_speed",
    CONF_IRRADIANCE_BACKUP: "sensor.isaintge361_solar_radiation",
    CONF_FORECAST: "weather.forecast_home",
    CONF_OPENINGS: [],
    CONF_DOORS_CLOSED: None,
    CONF_OCCUPANCY: [{"entity": "input_select.home_mode",
                      "states": ["Home", "Sleep", "Guest", "Entertaining", "Cleaning"]}],
    CONF_PEOPLE: [],
    CONF_AIRPORT_DRIVE: None,
    CONF_AIRPORT_DRIVE_MINUTES: 45,
    CONF_FLIGHT_CALENDARS: [],
    CONF_AIRPORTS: ["SKB", "TKPK", "ST KITTS", "BASSETERRE"],
    CONF_LANDING_BUFFER: 30,
    CONF_HOUSE_LOAD: None,
    CONF_PV_FORECAST: [],
    CONF_IMPORT_RATE: None,
    CONF_EXPORT_RATE: None,
    CONF_CO2: None,
    CONF_ZONES: [
        {
            CONF_NAME: "Main Primary",
            CONF_SCHEDULE_KEY: "main_primary",
            CONF_CONTROL_CLIMATE: "climate.primary_bedroom",
            CONF_EQUIPMENT_CLIMATE: None,
            CONF_STAGE_SOURCE: STAGE_COMMANDED,
            CONF_HUMIDITY: "sensor.primary_bedroom_humidity",
            CONF_POWER: None,
            CONF_BOUNDARY: None,
            # East and west windows, west roof slope in the afternoon, French door behind the porch.
            CONF_SOLAR_PRIOR: {"e": 0.6, "s": 0.3, "w": 1.0, "n": 0.1},
            CONF_WALL: dict(COTTAGE_WALL),
            CONF_ROOMS: [],
            CONF_COMFORT_BLOCKS: [
                {"schedule": "schedule.bedroom_night_hours", "setpoint": "input_number.bedroom_comfort_setpoint"},
            ],
            CONF_WINDOWS: {"override": "input_boolean.primary_bedroom_windows_open"},
            # The Primary Cielo's reading was frozen at 74 °F until the evening of 2026-12-01.
            CONF_HISTORY_START: "2026-12-02T01:15:00+00:00",
        },
        {
            CONF_NAME: "Main Guest",
            CONF_SCHEDULE_KEY: "main_guest",
            CONF_CONTROL_CLIMATE: "climate.guest_bedroom",
            CONF_EQUIPMENT_CLIMATE: None,
            CONF_STAGE_SOURCE: STAGE_COMMANDED,
            CONF_HUMIDITY: "sensor.guest_bedroom_humidity",
            CONF_POWER: None,
            CONF_BOUNDARY: None,
            CONF_SOLAR_PRIOR: {"e": 0.6, "s": 0.05, "w": 0.9, "n": 0.05},
            CONF_WALL: dict(COTTAGE_WALL),
            CONF_ROOMS: [],
            CONF_COMFORT_BLOCKS: [
                {"schedule": "schedule.bedroom_night_hours", "setpoint": "input_number.bedroom_comfort_setpoint"},
            ],
            CONF_WINDOWS: {"override": "input_boolean.guest_bedroom_windows_open"},
        },
    ],
}

PROFILES = {PROFILE_BEACH: BEACH_DEFAULTS, PROFILE_FIGTREE_COTTAGE: FIGTREE_COTTAGE_DEFAULTS,
            PROFILE_FIGTREE_MAIN_HOUSE: FIGTREE_MAIN_HOUSE_DEFAULTS}
# Entry title and the house-level device name per profile. Beach and Figtree Cottage keep the
# names (and so the entity IDs) they always had.
PROFILE_TITLES = {PROFILE_BEACH: "Beach", PROFILE_FIGTREE_COTTAGE: "Figtree Cottage",
                  PROFILE_FIGTREE_MAIN_HOUSE: "Figtree Main House"}
HOUSE_DEVICE_NAMES = {PROFILE_FIGTREE_MAIN_HOUSE: "Thermal model Main House"}


def entry_unique_id(profile: str | None) -> str:
    """Beach and Figtree Cottage keep the original single-entry unique ID; other profiles get their own,
    so a second property profile can run beside an existing entry on the same Home Assistant."""
    if profile in (None, PROFILE_BEACH, PROFILE_FIGTREE_COTTAGE):
        return DOMAIN
    return f"{DOMAIN}_{profile}"


def profile_defaults(cfg: dict) -> dict:
    """The defaults for an entry's profile. Entries made before v0.7 have no profile: Beach."""
    return PROFILES.get(cfg.get(CONF_PROFILE) or PROFILE_BEACH, BEACH_DEFAULTS)


# Per-zone thermal-mass priors from the floor plan. Envelope rate ≈ UA/C, so a
# larger air volume and roof exposure shift the starting guesses.
ZONE_PRIORS = {
    "Upstairs": {"envelope": (0.045, 0.04), "coupling": (0.10, 0.10), "boundary": (0.0, 0.001),
                 "mass": (0.5, 0.5)},
    "Downstairs": {"envelope": (0.035, 0.04), "coupling": (0.12, 0.10), "boundary": (0.03, 0.05),
                   "mass": (0.5, 0.5)},
    # Single-storey cottage, small air volume per ton: faster envelope, strong open-door
    # coupling by day, weak through closed doors at night. 2 tons each on ~500 / ~330 ft².
    "Cottage Kitchen": {"envelope": (0.08, 0.06), "coupling": (0.15, 0.12),
                        "coupling_closed": (0.03, 0.05), "boundary": (0.0, 0.001),
                        "cool_75": (-5.0, 3.0), "cool_85": (-4.5, 3.0), "cool_95": (-4.0, 3.0),
                        "mass": (0.27, 0.25)},
    "Cottage Bedroom": {"envelope": (0.08, 0.06), "coupling": (0.2, 0.15),
                        "coupling_closed": (0.04, 0.05), "boundary": (0.0, 0.001),
                        "cool_75": (-6.0, 3.0), "cool_85": (-5.5, 3.0), "cool_95": (-5.0, 3.0),
                        "appliance": (0.0, 0.001), "mass": (0.27, 0.25)},
    # Main house bedrooms: block walls like the cottage, but an uninsulated roof over a vaulted
    # ceiling (faster envelope by day) and only weak coupling (separate rooms off a corridor).
    # 2 tons on ~230 ft² each.
    "Main Primary": {"envelope": (0.10, 0.08), "coupling": (0.03, 0.05), "boundary": (0.0, 0.001),
                     "cool_75": (-6.0, 3.0), "cool_85": (-5.5, 3.0), "cool_95": (-5.0, 3.0),
                     "mass": (0.27, 0.25)},
    "Main Guest": {"envelope": (0.10, 0.08), "coupling": (0.03, 0.05), "boundary": (0.0, 0.001),
                   "cool_75": (-6.0, 3.0), "cool_85": (-5.5, 3.0), "cool_95": (-5.0, 3.0),
                   "mass": (0.27, 0.25)},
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

# Ghost trail of the learned capacity curves on the dashboard
PARAM_SNAPSHOT_HOURS = 6
PARAM_HISTORY_DAYS = 60
PARAM_SNAPSHOT_KEYS = ("hp_", "aux", "cool_", "envelope", "gain")

# Live dynamic setback (v0.8.2): signed °F the schedule script adds to the away setpoint
SETBACK_RAISE = "input_number.hvac_{key}_setback_raise"
