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
| `sensor.thermal_model_<zone>_temperature_in_1_hour` | Prediction with the current stage held |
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

## Services
- `thermal_model.predict`: `zone`, `target`, `mode` (heat / heat_aux / cool / off), optional `other_zones_mode` and `max_minutes`. Returns minutes with p10/p90.
- `thermal_model.backfill`: replays N days of recorder history.
- `thermal_model.reset_zone`: forgets a zone and starts again from its priors.

## Install (HACS)
1. HACS → ⋮ → Custom repositories → add this repo as an **Integration**.
2. Install **Thermal Model** and restart Home Assistant.
3. Settings → Devices & services → Add Integration → **Thermal Model**. The form is pre-filled with the Beach mapping.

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
