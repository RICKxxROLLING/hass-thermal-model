"""Home Assistant integration tests (needs pytest-homeassistant-custom-component)."""

from __future__ import annotations

from datetime import timedelta

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")

from homeassistant.core import HomeAssistant  # noqa: E402
from homeassistant.setup import async_setup_component  # noqa: E402
from homeassistant.util import dt as dt_util  # noqa: E402
from pytest_homeassistant_custom_component.common import (  # noqa: E402
    MockConfigEntry, async_fire_time_changed,
)

from custom_components.thermal_model.const import BEACH_DEFAULTS, DOMAIN  # noqa: E402


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(recorder_mock, enable_custom_integrations):
    yield


def set_beach_states(hass: HomeAssistant, up=64.0, down=63.0, up_running="heatPump,fan",
                     down_running="", tout=48.0) -> None:
    hass.states.async_set("sensor.weather_station_temperature", str(tout))
    hass.states.async_set("sensor.weather_station_humidity", "66")
    hass.states.async_set("sensor.weather_station_wind_speed_average", "7")
    hass.states.async_set("sensor.weather_station_irradiance", "300")
    hass.states.async_set("sensor.basement_temperature_2", "61.5")
    hass.states.async_set("sensor.upstairs_humidity", "50")
    hass.states.async_set("sensor.downstairs_humidity", "51")
    hass.states.async_set("sensor.hvac_upstairs_indoor_temp", str(up))
    hass.states.async_set("sensor.hvac_downstairs_indoor_temp", str(down))
    hass.states.async_set("climate.upstairs", "heat", {
        "current_temperature": round(up), "temperature": 69, "hvac_action": "heating"})
    hass.states.async_set("climate.downstairs", "heat", {
        "current_temperature": round(down), "temperature": 68, "hvac_action": "idle"})
    hass.states.async_set("climate.upstairs_2", "heat", {
        "current_temperature": up, "temperature": 69, "equipment_running": up_running})
    hass.states.async_set("climate.downstairs_2", "heat", {
        "current_temperature": down, "temperature": 68, "equipment_running": down_running})


async def test_config_flow_creates_beach_entry(hass: HomeAssistant) -> None:
    set_beach_states(hass)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    assert result["type"] == "form" and result["step_id"] == "user"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {
        "outdoor_temperature": "sensor.weather_station_temperature",
        "outdoor_humidity": "sensor.weather_station_humidity",
        "wind_speed": "sensor.weather_station_wind_speed_average",
        "irradiance": "sensor.weather_station_irradiance",
    })
    assert result["step_id"] == "zone"
    z = BEACH_DEFAULTS["zones"][0]
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {
        k: v for k, v in z.items() if k not in ("name", "solar_prior") and v})
    assert result["step_id"] == "zone"
    z = BEACH_DEFAULTS["zones"][1]
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {
        k: v for k, v in z.items() if k not in ("name", "solar_prior") and v})
    assert result["type"] == "create_entry"
    assert result["data"]["zones"][1]["boundary_temperature"] == "sensor.basement_temperature_2"
    await hass.async_block_till_done()


async def test_setup_entities_predict_and_backfill(hass: HomeAssistant) -> None:
    set_beach_states(hass)
    entry = MockConfigEntry(domain=DOMAIN, data=BEACH_DEFAULTS, unique_id=DOMAIN)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    stage = hass.states.get("sensor.thermal_model_upstairs_hvac_stage")
    assert stage is not None, sorted(s for s in hass.states.async_entity_ids() if "thermal" in s)
    assert stage.state == "heat_pump"
    assert hass.states.get("sensor.thermal_model_downstairs_hvac_stage").state == "idle"

    # Run 30 simulated minutes of 1-minute ticks
    now = dt_util.utcnow()
    for m in range(1, 31):
        set_beach_states(hass, up=64.0 + m * 0.04)
        async_fire_time_changed(hass, now + timedelta(minutes=m))
        await hass.async_block_till_done()

    ttt = hass.states.get("sensor.thermal_model_upstairs_time_to_setpoint")
    assert ttt is not None
    print("time_to_setpoint", ttt.state, ttt.attributes)
    assert ttt.attributes["mode"] == "heat" and ttt.attributes["target"] == 69
    ff = hass.states.get("sensor.thermal_model_downstairs_free_float_temperature")
    print("free float", ff.state)
    ready = hass.states.get("binary_sensor.thermal_model_upstairs_model_ready")
    assert ready.state == "off"

    resp = await hass.services.async_call(
        DOMAIN, "predict",
        {"zone": "Upstairs", "target": 68, "mode": "heat_aux", "other_zones_mode": "heat"},
        blocking=True, return_response=True,
    )
    print("predict", resp)
    assert resp["zone"] == "Upstairs" and resp["minutes"] is not None

    await hass.async_block_till_done(wait_background_tasks=True)
    meta = hass.states.get("binary_sensor.thermal_model_upstairs_model_ready").attributes
    print("startup backfill", meta.get("backfilled_at"), meta.get("backfill_summary"))
    resp = await hass.services.async_call(DOMAIN, "backfill", {"days": 1},
                                          blocking=True, return_response=True)
    print("backfill", resp)
    assert "Upstairs" in resp

    # Never touched a thermostat
    assert hass.states.get("climate.upstairs").attributes["temperature"] == 69

    assert await hass.config_entries.async_unload(entry.entry_id)
