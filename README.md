# Thermal Model for Home Assistant

Learns how each HVAC zone of a house heats and cools across the seasons, and predicts how long it takes to reach a temperature. Built for a two-zone heat pump house with aux strips and ecobee thermostats, but the zone mapping is configurable.

**Phase 1 is shadow mode.** The integration only reads states and publishes predictions. It never changes a thermostat.

## What it learns
A grey-box RC model per zone, refined every 5 minutes by recursive least squares:

- Envelope loss to outdoors, wind-driven infiltration, coupling to the other zone (open stairwells), and loss to an adjacent unconditioned space (garage/basement).
- Solar gain per facade (E/S/W/N) from measured irradiance and sun position.
- Heat pump capacity as a curve over outdoor temperature (knots at 10/25/40/55/70 °F). Each knot only learns near its temperature and keeps its value out of season.
- Aux strip boost, which needs an `equipment_running` source such as the ecobee cloud integration.
- Cooling capacity over outdoor temperature (65/75/85/95 °F), with indoor humidity.
- Internal gains by time of day.

On first setup it replays the recorder's history (default 10 days) to bootstrap.

## Entities (per zone)
| Entity | Meaning |
|---|---|
| `sensor.thermal_model_<zone>_time_to_setpoint` | Minutes to reach the control thermostat's current setpoint. Both zones are simulated together. Attributes: `p10`, `p90`, `with_aux` |
| `sensor.thermal_model_<zone>_free_float_temperature` | Where the zone settles with the HVAC off |
| `sensor.thermal_model_<zone>_temperature_in_1_hour` | The thermostat path at +60 min (v0.11.1; was the current stage held for the hour, which read a short cycle as an hour of heating or cooling) |
| `sensor.thermal_model_<zone>_heat_pump_heating_rate` | °F/h right now (attributes: with aux, drift) |
| `sensor.thermal_model_<zone>_cooling_rate` | °F/h right now |
| `sensor.thermal_model_<zone>_hvac_stage` | idle / heat_pump / heat_pump_aux / aux_only / cooling |
| `sensor.thermal_model_<zone>_model_1_hour_error` | Rolling RMSE of 1-hour replays (diagnostic; learned params in attributes) |
| `sensor.thermal_model_<zone>_lead_for_next_block` | Minutes of runtime needed to reach the **next schedule block's** target, forecast-driven, both zones simulated together. Attributes: `next_block`, `target`, `direction`, `minutes_left`, `lead_p10`/`lead_p90`, `lead_with_aux`, `start_by`, `would_start`, `blocked_by`, and the old system's `old_lead` / `old_recovering` |
| `sensor.thermal_model_<zone>_predicted_temperature_in_3_hours` | The thermostat plan (current setpoint, then the next block's, started early when a recovery is due) simulated 8 h ahead against the forecast. Attributes: `path` / `outdoor_path` as `[epoch_ms, °F]` pairs, `path_stage`, `runtime_minutes` |
| `sensor.thermal_model_<zone>_recovery_prediction_error` | Head-to-head scorecard: median absolute error (minutes) of the new model's recovery-time predictions, against the old linear model on the same recoveries. Attributes: both models' median/p90 error, `new_wins`, the running recovery and the last 8 |
| `binary_sensor.thermal_model_<zone>_would_pre_condition_now` | Shadow signal: on when the new model would be pre-conditioning for the next block (p90 lead, capped at the max lead time; stands down for hold, manual, away or off) |
| `binary_sensor.thermal_model_<zone>_model_ready` | Fit is good (≥ 300 updates, 1-hour RMSE ≤ 1 °F) **and** the current season's mode has ≥ 36 windows (~12 h) of runtime. Attributes break out heat / aux / cool / drift readiness |

## Forecast and schedule (v0.2)
- Hourly forecasts come from a weather entity (`weather.forecast_beach`), refreshed every 30 min. They're bias-corrected toward the on-site station: the temperature offset decays over ~3 h, and wind is scaled to the station's sheltered reading. Irradiance comes from a clear-sky model × cloud cover, blended from the measured value over the first hour.
- Next-block targets mirror Smart Recovery exactly. In heat or cool mode the target is the block's comfort setpoint. In auto mode the band comes from your `auto_band` macro in `custom_templates/hvac.jinja`, rendered live, so the rule lives in one place.
- Optional door/window sensors pause learning while any is open.

## Return home (v0.3, shadow)
- **ETA:** whoever is due home first. For each away person it uses their live Waze drive time; if Waze is stale it uses a straight-line estimate. Past ~600 mi a person counts as "deep away".
- **Flights:** flights into the home airport come from the configured calendars (an event with a flight number and the airport in its title/location; the event end is the scheduled landing) or from the **Flight home** / **Flight lands** fields. Upcoming flights are handed to Flightradar24's `Add to track`, so delays and actual landing flow in. Home ETA = landing + buffer (30 min) + the live airport→home Waze drive.
- **Recommended setback:** the deepest temperature (down to the away limits) that each floor can still recover from before the nearest person could be home, heat pump only, with a 15 % margin. A flight booked hours out allows the full away band; someone a 2-hour drive away allows much less. A humidity guard keeps cooling setbacks shallow when indoor RH is over 60 %.
- **Return recovery start:** when to begin recovering, so each floor reaches the setpoint of the block active at the arrival time (p90 lead).

| Entity | Meaning |
|---|---|
| `sensor.thermal_model_house_return_home` | Timestamp of the earliest arrival; attributes `who`, `source` (drive / drive_estimate / flight), `minutes`, `flights`, `candidates` |
| `text.thermal_model_house_flight_home`, `datetime.thermal_model_house_flight_lands_scheduled`, `button.thermal_model_house_clear_flight` | Enter a flight by hand |
| `sensor.thermal_model_<zone>_return_recovery_start` | When recovery for the return would begin |
| `sensor.thermal_model_<zone>_recommended_setback` | Deepest safe setback given the notice time |
| `binary_sensor.thermal_model_<zone>_would_recover_for_return_now` | Shadow signal |

## Room priority (v0.3.5, shadow)

Each zone lists its rooms (`rooms` in the zone config): temperature sensor, occupancy
sensor, a role (`comfort`, `thermostat` or `boundary`), and who sleeps there
(`sleepers`) or whether the bedroom is detected by motion (`motion_bedroom`).

- **Sleep block:** bedrooms whose sleeper is home, or a motion bedroom with motion in the
  last 12 h, get weight 3; other rooms 0.25.
- **Other blocks:** rooms occupied in the last 30 min get 3, living spaces 1, empty bedrooms 0.25.
- **Nobody home:** plain average. Thermostat and boundary sensors are reported but never weighted.

`sensor.thermal_model_<zone>_priority_comfort_temperature` is the weighted temperature
(per-room weights, reasons, learned per-mode offsets and 1-hour predictions in `rooms`).
`sensor.thermal_model_<zone>_priority_setpoint_shift` is how far both setpoints would move
(ecobee average − comfort, ±3 °F, 0.3 °F deadband, 0.5 °F steps). Nothing is sent to the
thermostats.

## Solar-aware recovery start (v0.4.0, shadow)

Beach has no battery and a flat Dominion rate with 1:1 export credit, so the planner
doesn't chase dollars. For the next schedule block it simulates recovery starts every
10 minutes, from the latest on-time start back to the max recovery lead + 2 h, and picks:

1. **Fewest aux-strip minutes** — heat-pump-only starts are tried first; aux is only
   considered when no heat-pump start can be on time *and* the outdoor forecast is at or below the
   ecobee's aux lockout (35 °F, `aux_max_outdoor`). Above it, "with aux" leads aren't computed. If
   nothing can be on time, the earliest start is chosen and the plan is marked late.
2. **Least grid energy** — the most HVAC energy covered by forecast solar surplus
   (Solcast hourly PV minus the learned non-HVAC base load by hour).
3. Near-ties (≤0.1 kWh) go to the later start.

Energy comes from per-zone power models learned from `sensor.hvac_*_power`
(per stage, in 5 °F outdoor bins; defaults until ~30 min per bin).

Entities per zone: `sensor.thermal_model_<zone>_solar_aware_recovery_start` (timestamp;
every candidate with kWh, solar kWh, grid kWh, aux minutes, $ and whether it's on time),
`sensor.thermal_model_<zone>_grid_energy_saved_by_recovery_timing` (vs starting at the
latest on-time moment), `binary_sensor.thermal_model_<zone>_would_start_solar_aware_recovery_now`.

## Live control (v0.5.0)

Everything above runs in shadow until you flip **Model controls heating** or
**Model controls cooling** (`switch.thermal_model_house_model_controls_*`). The model
never calls a climate service. Live, it takes over two existing decisions through the
schedule helpers:

- **Schedule recovery:** turns on `input_boolean.hvac_<floor>_recovering` when the
  solar-aware planner (or the p90 lead) says start; Apply Schedule writes the setpoints.
  Smart Recovery's start branch stands down while `binary_sensor.thermal_model_<zone>_model_in_control` is on.
- **Return home:** turns a floor's away flag off ahead of the earliest ETA, and back on if
  nobody is home 90 min after it.

- **Room priority (v0.6.0):** writes the priority shift to `input_number.hvac_<floor>_priority_offset`
  (±3 °F); the schedule script adds it to the comfort setpoint, and when away adds only a positive
  offset to the away heat limit (Basement freeze guard). Applied per thermostat mode: heat with heating
  live, cool with cooling live, heat_cool with both. The script ignores the offset unless that floor's
  Model in control sensor is on.

A floor drops back to Smart Recovery automatically when the model's 1-hour error goes above
1.5 °F, its indoor temperature is missing, the model isn't fitted, or the integration is down.

`binary_sensor.thermal_model_house_ready_to_take_over_{heating,cooling}` turn on after 15
scored recoveries in that mode with median error ≤15 min, p90 ≤30 min and 1-hour RMSE ≤1 °F.
Aux is not a gate.

## Figtree Cottage profile (v0.7.0, shadow)
The same integration now runs on a second property. Setup asks for a **property profile** first: *Beach* (the original mapping, and what every existing entry is) or *Figtree Cottage* (Nevis). Beach behaves exactly as in v0.6.2: its stored models load with everything they learned, and its predictions are unchanged.

What v0.7 adds, all off unless a profile or option turns it on:
- **Cooling only** (`cooling_only`): no heat-pump or aux terms, no aux planning, no heating switch or ready sensor.
- **Commanded (IR) units** (`stage_source: commanded`, per zone): for mini-splits behind a Cielo-style IR bridge, which report only mode and setpoint. In cool mode ≥1 °F above setpoint counts as full effort; at the setpoint the inverter is throttling to an unknown level, so those minutes are left out of learning. Recoveries are timed from the command.
- **Interior doors** (`doors_closed`, changeable in the options from v0.7.1): an entity that is on while doors are closed. Figtree uses `binary_sensor.cottage_doors_closed`, on only during night hours while Riley or guests are there (an empty cottage is left with doors open). Zone coupling is learned separately for open and closed; when the entity is a schedule, predictions switch at its next change.
- **Switchable appliance gain** (`appliances_off`, per zone): e.g. a fridge that's unplugged while the cottage is empty.
- **Longer learning windows** (`window_minutes`, Figtree 40) for whole-degree sensors, and a 2 °F minimum gap for a scored recovery.
- **Fixed airport drive** (`airport_drive_minutes`) where Waze can't route: Figtree is SKB + 30 min landing buffer + 45 min ferry and drive.
- **Weather backups**: each weather input can name a `_backup` entity, used whenever the primary (a Tempest) is missing, unavailable or silent for 15 minutes. Figtree's primaries are the Tempest names (`sensor.weather_station_*`) with the failover / Weather Underground sensors as backups; the model's `weather_sources` attribute shows which is in use.

Figtree's two zones are **Cottage Kitchen** (`climate.cottage_bedroom_kitchen`) and **Cottage Bedroom** (`climate.cottage_bedroom`). Return-home pre-cool and the humidity-limited setback for Figtree come in the next release.

## Pre-cool to a comfort schedule (v0.8.0)

A zone can have **comfort blocks**: a `schedule` entity (when the block applies) and an
`input_number` (the setpoint). The Figtree Cottage profile has two: evening (16:00–20:00,
`input_number.cottage_evening_setpoint`) and night (20:00–08:00, the bedroom's
`input_number.cottage_comfort_setpoint` and the kitchen's `input_number.cottage_kitchen_night_setpoint`).
Blocks only count while the place is occupied: `person.riley` home or `input_boolean.cottage_occupied` on.

- **Occupied:** the target is the next block's start (72 °F by 16:00, 68 °F by 20:00).
- **Away with an ETA** (flight, Flightradar24, or the drive home): the block running when the
  traveller walks in, aimed at the arrival; arriving in a gap, the next block's start.
- The lead comes from the joint model (p90, self-corrected). Pre-cooling starts at target − lead,
  only if the room is more than 0.5 °F above the target. Once started it holds until the target
  time with someone home, or 90 minutes past the target if nobody turns up.
- **Pre-cool start** sensor per zone: the start time, plus the target, reason, lead and ETA as attributes.

The model never touches the units. While **Model controls cooling** is on and the zone is in control,
it writes the target to the zone's helper (`input_number.cottage_precool_kitchen` /
`input_number.cottage_precool_bedroom`, 0 = no request). The house controller acts on it only while
`binary_sensor.thermal_model_<zone>_model_in_control` is on, so if the model stops reporting the
controller carries on as before. For IR (Cielo) zones the thermostat check treats any available mode as
controllable, because those units show `off` between runs.

## Heat soak from heavy walls (v0.9.0)

A zone can have a hidden **wall node** (`wall: {tau_in, tau_out}` in hours). The wall-surface
temperature isn't measured: it lags the room with `tau_in` and the outdoors with `tau_out`, stepped
every minute from the room's own readings, and in predictions from the simulated room. The model
learns one extra term, `mass · (Twall − Tin)`, so it can explain what thick masonry does: a fast
pull-down when the AC starts, a slow tail as the walls give back heat, and a quick rebound once it
stops.

The Figtree Cottage profile turns it on for both rooms (11–12 in stone/concrete; `tau_in` 8 h,
`tau_out` 30 h). On 2026-12-02 Kitchen data (a 90-minute cool-down and the rebound after, 14 hours
simulated from 4 AM) the wall node cut the error from 0.38 °F to 0.14 °F. New per-zone sensor:
**Wall temperature (estimated)**, with the time constants and the learned heat soak as attributes.
Zones without a wall node (Beach) are unchanged.

## Room reading vs the unit's thermostat (v0.9.1)

IR-controlled units regulate on their own return-air sensor, high on the wall, while the room reading
comes from the bridge (e.g. a Cielo) lower down, so "set 68" can hold the room a couple of degrees either
side. For commanded zones the integration learns that offset from holds: cool mode, setpoint unchanged for
an hour, room reading flat for 45 minutes and within 3 °F of the setpoint (further off is a capacity limit,
not an offset). The median plateau minus the setpoint is one observation, averaged slowly and faded in over
the first three. It is used wherever the model needs where the room actually settles: judging cooling effort
from the command, recovery targets and the scorecard. A backfill learns it from history too. New sensor
**Room vs unit thermostat offset** (positive = room settles warmer than the setpoint).

## Automatic room-sensor calibration (v0.9.5)

For IR-controlled zones with a calibration entity (the Cielo's `number.*_temperature_offset`), the
integration keeps the room sensor reading what the unit's own thermostat reads. The room-vs-unit
offset learner measures where the room settles relative to the setpoint during holds; once three
holds agree on a gap of 0.75 °F or more, it moves the sensor's offset 1 °F to cancel it, at most once
a day. Every offset change — its own or one made by hand in the Cielo app — is recorded as a
recalibration once the first reading on the new scale arrives (see `sensor_recalibrated`), so history,
the wall estimate and the learned offset stay consistent. **Auto-calibrate room sensor** switch per
zone (on by default).

## Measured geometry and heat sources (v0.10.0)

A zone can carry a `geometry` block measured from LiDAR scans (floor area, volume,
exterior wall, roof, and glass per facing split into open and shaded) and a
`heat_sources` list. Beach has both, from the 2026-12-03 scans.

- **Solar starting values** come from the measured glass: shaded glass (under a covered
  deck or porch) counts as 0.3 of open glass, corner windows are split between their two
  faces, scaled so Beach Upstairs east keeps 1.2. A zone with geometry ignores `solar_prior`.
- **Heat sources** feed the model's `appliance` input in kW: a power sensor in W, an on/off
  entity with a nominal `kw`, or a numeric signal with hysteresis (`on_above` / `off_below`).
  Beach Downstairs: the laundry combo and Riley's River 3 (both metered). Beach Upstairs: the
  gas range, detected from the kitchen air monitor's NOx index (on above 10, off below 4,
  nominal 3 kW), so history replays see it too.
- **Effective heat capacity** and **Envelope heat loss (UA)** diagnostic sensors. With metered
  sources the learned °F/h per kW is 1 / heat capacity, and envelope × capacity is UA; until
  that has been learned (or for a zone with only nominal sources) they show the geometry
  estimate, with the learned and geometry values side by side in the attributes.
- An untouched feature that a zone turns on starts at the zone's current prior (this covers
  the heat-source term on stored models). Learned values are kept.
- Config entry 1.2: the Beach workshop room ("Basement") is boundary-only (comfort weight 0,
  freeze guard kept); its sensor stays the Downstairs boundary.

## Heat-pump ratings as the watt reference (v0.10.2)

A zone's `equipment` block holds its heat pump's rated heating capacity at outdoor
temperatures (AHRI points, e.g. 47 / 17 / 5 °F) and its aux strip's kW. Beach:
Upstairs Carrier 25HCE436C300 (35,000 / 21,200 BTU/h), Downstairs Carrier 25SPA524A301
with FT4BNXB24L, AHRI 213280173 (22,800 / 14,400 / 11,000 BTU/h); 10 kW strips on both.

- **Effective heat capacity** is now, in order of trust: rated heat-pump kW ÷ the learned
  °F/h at each well-learned outdoor-temperature knot (≤ 55 °F, weighted least-squares fit);
  the aux strip's kW ÷ the learned aux °F/h once aux has run; metered heat sources only after
  10 h with one above 0.5 kW; else the geometry estimate. Anything more than 3× from the
  geometry estimate is shown in the attributes but not used. **UA** = envelope × that capacity.
- The geometry UA cross-check now includes air leakage at 0.5 air changes per hour.
- One-time fix: the heat-source term is restarted on zones with heat sources. v0.10.0's
  first replay saw Riley's PC as 0 W (no River 3 history yet), and a constant load teaches
  the term nothing, so its 0.02 °F/h per kW was not a measurement.


## Construction overrides and Figtree Cottage geometry (v0.11.2)

A zone's `geometry` block can now carry its own construction values; any key left out keeps
the Beach constants (so Beach is unchanged): `u_wall`, `u_glass`, `u_roof` (W/m²K), `ach`
(air changes per hour), `mass_factor` (effective heat capacity ÷ air), and a roof sun term,
`roof_solar` (glass-equivalent m² per m² of roof) split over `roof_faces` (e.g. `{"e": 0.5, "w": 0.5}`).

Figtree Cottage now has measured geometry (Polycam scans, 2026-12-09):
- **Cottage Kitchen** (bedroom with kitchenette, east gable): 25.3 m², 97.8 m³, vaulted 2.85–4.88 m;
  glass N 1.4, S 2.8 m² open, E 2.95 m² into the unconditioned sunroom (shaded).
- **Cottage Bedroom** (west gable, Bedroom + Bathroom; the Bathroom has no unit): 23.5 m², 81.3 m³;
  glass N 2.5, S 1.9 m² open, W 4.6 m² under the porch.
- Construction: rubble stone walls (U 2.0), single glazing (5.8), uninsulated metal roof on boards
  (4.0), 1.5 ACH, mass factor 30, roof sun 0.07 on east and west slopes (ridges run north–south).
- Read-outs: about 3.5 / 2.9 MJ/K and 321 / 281 W/K (geometry estimates; no metering, so they
  stay the basis). The solar starting values change only for a model that starts fresh; learned
  values are kept.

## Figtree Main House profile (v0.11.0, shadow only)

A third profile, **Figtree Main House**, runs as its own entry beside the Figtree Cottage entry
(Beach and Figtree Cottage keep the original single-entry ID; other profiles get their own, so
the services now find the entry by zone name and `backfill` runs on every entry).

- **Zones:** **Main Primary** (`climate.primary_bedroom`) and **Main Guest** (`climate.guest_bedroom`):
  2-ton inverter mini-splits behind Cielo (commanded stage), cooling only, block walls (wall node),
  strong east/west solar priors for the uninsulated vaulted roof, weak coupling between the rooms.
- **Shadow only, enforced:** `shadow_only` entries have no *Model controls cooling* switch, no
  *Model in control* sensors, no auto-calibration and no pre-cool helper, and refuse to go live.
  Every service call the coordinator makes goes through one guard that only lets read-only
  services through (`weather.get_forecasts`, `schedule.get_schedule`, `calendar.get_events`);
  anything else is dropped and listed under `blocked_writes` in the model-ready sensor's metadata.
- **Nightly start prediction:** the night block is `schedule.bedroom_night_hours` (21:00) at
  `input_number.bedroom_comfort_setpoint`. With `plan_as_occupied` the block is planned every day,
  even with the house empty, so `sensor.thermal_model_main_<zone>_pre_cool_start` shows each
  night when cooling would have to start (`planned_as_occupied: true`). Occupancy itself follows
  `input_select.home_mode` (Home, Sleep, Guest, Entertaining, Cleaning).
- **Estimated windows** (`binary_sensor.thermal_model_main_<zone>_windows_open_estimated`): no window
  sensors, so a room counts as open when, between 07:00 and 21:00, its unit is off and the room's
  temperature (±3 °F) and humidity (±8 % RH) have tracked the outdoors for 30 minutes. It closes
  once the unit runs and the room separates for 30 minutes, or nothing has tracked for 3 hours.
  `input_boolean.<room>_windows_open` forces it open. Open minutes are kept out of learning,
  live and in history replays (`window_open_hours` in the backfill summary).
- **History start** (`history_start`, per zone): Primary history before 2026-12-01 21:15 AST is
  skipped, when its Cielo reading was frozen at 74 °F.

Not in this release: solar-surplus and battery-aware start choice (no Sol-Ark inputs yet), the
close-up alert, and any hand-off to `script.bedroom_climate_room_step`.

## Services
- `thermal_model.predict`: `zone`, `target`, `mode` (heat / heat_aux / cool / off), optional `other_zones_mode` and `max_minutes`. Returns minutes with p10/p90.
- `thermal_model.backfill`: replays N days of recorder history.
- `thermal_model.reset_zone`: forgets a zone and starts again from its priors.

## Install (HACS)
1. HACS → ⋮ → Custom repositories → add this repo as an **Integration**.
2. Install **Thermal Model** and restart Home Assistant.
3. Settings → Devices & services → Add Integration → **Thermal Model**, pick the property profile; the forms are pre-filled from it.

## Development
```
python -m pytest tests/test_model.py          # pure model tests, no HA needed
pip install pytest-homeassistant-custom-component
python -m pytest tests                        # full suite
```

## Dashboard card
`www/thermal-curve-card.js` is a small dependency-free card that plots the learned heat pump (with and without aux) and cooling capacity against outdoor temperature, from each zone's `model_1_hour_error` sensor. Register it as a dashboard module resource, then:
```yaml
type: custom:thermal-curve-card
title: Heating
mode: heat          # or cool
indoor: 68          # reference indoor temperature for the net-rate line
outdoor: sensor.hvac_outdoor_reference
zones:
  - {name: Upstairs, entity: sensor.thermal_model_upstairs_model_1_hour_error, color: "#58A6F0"}
  - {name: Downstairs, entity: sensor.thermal_model_downstairs_model_1_hour_error, color: "#6FCF97"}
```
