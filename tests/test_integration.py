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
    end = (dt_util.now() + timedelta(minutes=90)).isoformat()
    hass.states.async_set("binary_sensor.hvac_block_day", "on", {"before": end})
    for b in ("wake", "evening", "sleep"):
        hass.states.async_set(f"binary_sensor.hvac_block_{b}", "off", {"before": end})
    for floor in ("upstairs", "downstairs"):
        hass.states.async_set(f"input_number.hvac_{floor}_cool_evening", "70")
        hass.states.async_set(f"input_number.hvac_{floor}_rate_heat_slope", "0.097")
        hass.states.async_set(f"input_number.hvac_{floor}_rate_heat_intercept", "-0.062")
        hass.states.async_set(f"input_boolean.hvac_{floor}_away", "off")
        hass.states.async_set(f"input_boolean.hvac_{floor}_manual_active", "off")
        hass.states.async_set(f"sensor.hvac_{floor}_time_to_evening", "120")
    hass.states.async_set("input_boolean.hvac_hold", "off")
    hass.states.async_set("input_number.hvac_max_recovery_minutes", "150")
    hass.states.async_set("sensor.hvac_outdoor_reference", str(tout))


async def test_config_flow_creates_beach_entry(hass: HomeAssistant) -> None:
    set_beach_states(hass)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    assert result["type"] == "form" and result["step_id"] == "user"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"profile": "beach"})
    assert result["type"] == "form" and result["step_id"] == "globals"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {
        "outdoor_temperature": "sensor.weather_station_temperature",
        "outdoor_humidity": "sensor.weather_station_humidity",
        "wind_speed": "sensor.weather_station_wind_speed_average",
        "irradiance": "sensor.weather_station_irradiance",
    })
    assert result["step_id"] == "zone"
    z = BEACH_DEFAULTS["zones"][0]
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {
        k: v for k, v in z.items() if k not in ("name", "solar_prior", "schedule_key", "rooms", "power", "wall", "geometry", "heat_sources", "equipment") and v})
    assert result["step_id"] == "zone"
    z = BEACH_DEFAULTS["zones"][1]
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {
        k: v for k, v in z.items() if k not in ("name", "solar_prior", "schedule_key", "rooms", "power", "wall", "geometry", "heat_sources", "equipment") and v})
    assert result["type"] == "create_entry"
    assert result["data"]["zones"][1]["boundary_temperature"] == "sensor.basement_temperature_2"
    await hass.async_block_till_done()


async def test_setup_entities_predict_and_backfill(hass: HomeAssistant) -> None:
    set_beach_states(hass, up_running="")
    entry = MockConfigEntry(domain=DOMAIN, data=BEACH_DEFAULTS, unique_id=DOMAIN)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    stage = hass.states.get("sensor.thermal_model_upstairs_hvac_stage")
    assert stage is not None, sorted(s for s in hass.states.async_entity_ids() if "thermal" in s)
    assert stage.state == "idle"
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

    lead = hass.states.get("sensor.thermal_model_upstairs_lead_for_next_block")
    print("next block lead", lead.state, dict(lead.attributes))
    assert lead.attributes["next_block"] == "evening" and lead.attributes["target"] == 70
    ws = hass.states.get("binary_sensor.thermal_model_upstairs_would_pre_condition_now")
    print("would start", ws.state, dict(ws.attributes))
    assert ws.state in ("on", "off")
    path = hass.states.get("sensor.thermal_model_upstairs_predicted_temperature_in_3_hours")
    print("path", path.state, len(path.attributes["path"]), path.attributes["runtime_minutes"])
    assert len(path.attributes["path"]) == 49
    # The 1-hour forecast is the thermostat path at +60 min, not a held-stage run
    t60 = hass.states.get("sensor.thermal_model_upstairs_temperature_in_1_hour")
    at60 = next(t for ts, t in path.attributes["path"] if ts - path.attributes["path"][0][0] >= 3_600_000)
    if t60.attributes.get("unit_of_measurement") == "°C":   # test instance runs metric
        at60 = (at60 - 32) * 5 / 9
    assert float(t60.state) == pytest.approx(at60, abs=0.06)
    sc = hass.states.get("sensor.thermal_model_upstairs_recovery_prediction_error")
    print("scorecard", dict(sc.attributes))
    assert sc.attributes["running"] is not None        # a recovery started during the test run

    # Never touched a thermostat
    assert hass.states.get("climate.upstairs").attributes["temperature"] == 69

    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_flight_return_plan(hass: HomeAssistant) -> None:
    set_beach_states(hass, up_running="", up=61.0, down=61.0)
    hass.config.latitude, hass.config.longitude = 36.368, -75.827
    for floor in ("upstairs", "downstairs"):
        hass.states.async_set(f"input_number.hvac_{floor}_heat_away", "60")
        hass.states.async_set(f"input_number.hvac_{floor}_cool_away", "78")
        for b in ("wake", "day", "sleep"):
            hass.states.async_set(f"input_number.hvac_{floor}_cool_{b}", "69")
    starts = {"wake": "06:00", "day": "09:00", "evening": "18:00", "sleep": "21:30"}
    today = dt_util.now().date().isoformat()
    for b, hhmm in starts.items():
        st = hass.states.get(f"binary_sensor.hvac_block_{b}")
        hass.states.async_set(st.entity_id, st.state, {**st.attributes, "after": f"{today}T{hhmm}:00"})
    # Everyone deep away (Nevis); Waze can't route
    for person, tracker in (("person.riley_hire", "device_tracker.rileys_iphone"),
                            ("person.heather", "device_tracker.heather_hire_iphone"),
                            ("person.steve", "device_tracker.iphone_main")):
        hass.states.async_set(person, "not_home")
        hass.states.async_set(tracker, "not_home", {"latitude": 17.13, "longitude": -62.59})
    hass.states.async_set("sensor.waze_korf_to_beach", "123")

    entry = MockConfigEntry(domain=DOMAIN, data=BEACH_DEFAULTS, unique_id=DOMAIN)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    rh = hass.states.get("sensor.thermal_model_house_return_home")
    assert rh is not None, sorted(s for s in hass.states.async_entity_ids() if "thermal" in s)
    assert rh.state == "unknown"                         # deep away, no flight
    sb = hass.states.get("sensor.thermal_model_upstairs_recommended_setback")
    print("setback with nobody due", sb.state, dict(sb.attributes))
    # Phase 5: shadow by default — nothing in control, nothing written
    assert hass.states.get("switch.thermal_model_house_model_controls_heating").state == "off"
    ic = hass.states.get("binary_sensor.thermal_model_upstairs_model_in_control")
    assert ic.state == "off" and ic.attributes["reason"] == "shadow"
    assert hass.states.get("binary_sensor.thermal_model_house_ready_to_take_over_heating").state == "off"
    assert hass.states.get("input_boolean.hvac_upstairs_recovering") is None
    # Flip heating live: an unfitted model must fall back, still writing nothing
    await hass.services.async_call("switch", "turn_on",
                                   {"entity_id": "switch.thermal_model_house_model_controls_heating"}, blocking=True)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=70))
    await hass.async_block_till_done()
    ic = hass.states.get("binary_sensor.thermal_model_upstairs_model_in_control")
    print("live heating, unfitted", ic.state, dict(ic.attributes))
    assert ic.state == "off" and "fallback" in ic.attributes["reason"]
    assert hass.states.get("input_boolean.hvac_upstairs_recovering") is None
    assert hass.states.get("input_boolean.hvac_upstairs_away").state == "off"
    assert ic.attributes.get("priority_offset") in ("helper missing", 0.0)
    await hass.services.async_call("switch", "turn_off",
                                   {"entity_id": "switch.thermal_model_house_model_controls_heating"}, blocking=True)
    cs = hass.states.get("sensor.thermal_model_upstairs_solar_aware_recovery_start")
    assert cs is not None, sorted(e for e in hass.states.async_entity_ids() if "cost" in e)
    cands = cs.attributes.get("candidates") or []
    print("cost plan", cs.state, {k: cs.attributes.get(k) for k in ("status", "needs_aux", "grid_kwh_saved", "aux_minutes_saved", "chosen", "baseline")}, len(cands))
    assert cs.attributes.get("status") in ("ok", "late", "no_recovery")
    if cs.attributes.get("status") == "ok":
        assert cands and all(c["kwh"] >= 0 for c in cands)
        assert hass.states.get("binary_sensor.thermal_model_upstairs_would_start_solar_aware_recovery_now") is not None

    lands = dt_util.now() + timedelta(hours=5)
    await hass.services.async_call("text", "set_value",
                                   {"entity_id": "text.thermal_model_house_flight_home", "value": "aa 1234"},
                                   blocking=True)
    await hass.services.async_call("datetime", "set_value",
                                   {"entity_id": "datetime.thermal_model_house_flight_lands_scheduled",
                                    "datetime": lands.isoformat()}, blocking=True)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=15))
    await hass.async_block_till_done()
    rh = hass.states.get("sensor.thermal_model_house_return_home")
    print("return home", rh.state, {k: rh.attributes.get(k) for k in ("who", "source", "minutes")})
    assert rh.attributes["source"] == "flight" and rh.attributes["who"] == "flight AA1234"
    expect = lands + timedelta(minutes=30 + 123)
    assert abs(dt_util.parse_datetime(rh.state) - expect) < timedelta(minutes=2)
    start = hass.states.get("sensor.thermal_model_upstairs_return_recovery_start")
    print("return start", start.state, dict(start.attributes))
    assert start.attributes["source"] == "flight" and start.attributes["target"] is not None
    sb = hass.states.get("sensor.thermal_model_upstairs_recommended_setback")
    print("setback with flight", sb.state, dict(sb.attributes))
    ws = hass.states.get("binary_sensor.thermal_model_upstairs_would_recover_for_return_now")
    assert ws.state in ("on", "off")

    await hass.services.async_call("button", "press",
                                   {"entity_id": "button.thermal_model_house_clear_flight"}, blocking=True)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=40))
    await hass.async_block_till_done()
    assert hass.states.get("sensor.thermal_model_house_return_home").state == "unknown"
    assert await hass.config_entries.async_unload(entry.entry_id)
