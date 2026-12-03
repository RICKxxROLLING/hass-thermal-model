"""v0.7: Figtree Cottage profile — cooling only, IR (Cielo) units, door state, fixed airport drive."""

from __future__ import annotations

import random
from datetime import timedelta

import pytest

from custom_components.thermal_model.eta import Flight, Person, house_eta
from custom_components.thermal_model.model import FEATURES, Inputs, ZoneModel
from custom_components.thermal_model.windows import Sample, build_window


# ---------------- pure model ----------------

def test_door_state_learns_two_couplings() -> None:
    """Open-door and closed-door coupling are learned as separate terms."""
    rng = random.Random(1)
    m = ZoneModel(extras=("coupling_closed",))
    for _ in range(1500):
        tin, tother, door = 75 + rng.random() * 8, 72 + rng.random() * 10, float(rng.random() < 0.5)
        x = Inputs(tout=85.0, tother=tother, door=door, hour=rng.random() * 24)
        true = 0.06 * (85.0 - tin) + (0.25 if door else 0.04) * (tother - tin)
        m.update(tin, x, true + rng.gauss(0, 0.1))
    p = m.named_params()
    assert p["coupling"] == pytest.approx(0.25, abs=0.05)
    assert p["coupling_closed"] == pytest.approx(0.04, abs=0.03)


def test_old_layout_migrates_and_new_terms_start_at_prior() -> None:
    m = ZoneModel()
    data = m.to_dict()
    n = FEATURES.index("coupling_closed")
    data["features"] = list(FEATURES[:n])
    data["theta"] = [0.5] * n
    data["P"] = [[1.0 if i == j else 0.0 for j in range(n)] for i in range(n)]
    data["updates"] = 123
    m2 = ZoneModel()
    m2.load_dict(data)
    assert m2.updates == 123 and m2.theta[:n] == [0.5] * n
    assert m2.theta[n:] == [m2.prior[f][0] for f in FEATURES[n:]]
    assert len(m2.P) == len(FEATURES) and all(len(r) == len(FEATURES) for r in m2.P)


def test_unrelated_layout_is_not_loaded() -> None:
    m = ZoneModel()
    m.load_dict({"features": ["something_else"], "theta": [9.0], "P": [[1.0]]})
    assert m.theta[0] == m.prior["envelope"][0]


def test_window_averages_door_and_appliance() -> None:
    t0 = 1_700_000_000.0
    samples = [Sample(t=t0 + i * 60, tin=80 - i * 0.05, tout=85.0, door=0.0 if i < 20 else 1.0,
                      appliance=1.0) for i in range(41)]
    w = build_window(samples, window_minutes=40)
    assert w is not None
    assert 0.4 < w.inputs.door < 0.6 and w.inputs.appliance == 1.0
    assert w.rate == pytest.approx(-3.0, abs=0.01)


# ---------------- ETA ----------------

def test_fixed_airport_drive_from_skb() -> None:
    now = 1_700_000_000.0
    riley = Person(name="Riley", home=False, distance_km=2400.0)   # deep away: flight only
    f = Flight(number="AA1234", scheduled_arrival=now + 3 * 3600)
    eta = house_eta(now, [riley], [f], 45.0, landing_buffer=30.0)
    assert eta.source == "flight"
    assert eta.minutes == pytest.approx(180 + 75)


# ---------------- Home Assistant ----------------

pytest.importorskip("pytest_homeassistant_custom_component")

from homeassistant.core import HomeAssistant, State  # noqa: E402
from homeassistant.util import dt as dt_util  # noqa: E402
from pytest_homeassistant_custom_component.common import (  # noqa: E402
    MockConfigEntry,
)

from custom_components.thermal_model.const import DOMAIN, FIGTREE_COTTAGE_DEFAULTS  # noqa: E402
from custom_components.thermal_model.coordinator import commanded_stage  # noqa: E402


def _cielo(mode: str, sp: float) -> State:
    return State("climate.x", mode, {"temperature": sp, "current_temperature": 80})


def test_commanded_stage() -> None:
    assert commanded_stage(_cielo("cool", 74), 84) == (1.0, True, True)     # recovering: full effort
    assert commanded_stage(_cielo("cool", 74), 75) == (1.0, True, True)
    assert commanded_stage(_cielo("cool", 74), 74) == (0.0, False, False)   # holding: effort unknown
    assert commanded_stage(_cielo("cool", 74), 73) == (0.0, False, True)    # below setpoint: idle
    assert commanded_stage(_cielo("off", 74), 84) == (0.0, False, True)
    assert commanded_stage(_cielo("fan_only", 74), 84) == (0.0, False, True)
    assert commanded_stage(_cielo("dry", 74), 84) == (0.0, False, False)    # dry: unknown
    assert commanded_stage(None, 84) == (0.0, False, False)


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(recorder_mock, enable_custom_integrations):
    yield


def set_figtree_states(hass: HomeAssistant, kitchen=85.0, bedroom=84.0, k_mode="off", b_mode="off",
                       k_sp=74, b_sp=78, night=False, unplugged=True) -> None:
    hass.states.async_set("sensor.outdoor_temperature_failover", "85", {"unit_of_measurement": "°F"})
    hass.states.async_set("sensor.outdoor_humidity_failover", "72")
    hass.states.async_set("sensor.isaintth45_wind_speed", "10")
    hass.states.async_set("sensor.isaintge361_solar_radiation", "800")
    hass.states.async_set("sensor.cottage_bedroom_kitchen_humidity", "63")
    hass.states.async_set("sensor.cottage_bedroom_humidity", "64")
    hass.states.async_set("sensor.nevlec_power_rate", "0.5963")
    hass.states.async_set("input_boolean.cottage_fridge_freezer_unplugged", "on" if unplugged else "off")
    nxt = dt_util.now().replace(hour=21, minute=0, second=0, microsecond=0)
    if nxt <= dt_util.now():
        nxt += timedelta(days=1)
    hass.states.async_set("schedule.bedroom_night_hours", "on" if night else "off", {"next_event": nxt})
    hass.states.async_set("climate.cottage_bedroom_kitchen", k_mode, {
        "current_temperature": kitchen, "temperature": k_sp, "hvac_modes": ["off", "cool", "dry"]})
    hass.states.async_set("climate.cottage_bedroom", b_mode, {
        "current_temperature": bedroom, "temperature": b_sp, "hvac_modes": ["off", "cool", "dry"]})
    hass.states.async_set("person.riley", "not_home")
    hass.states.async_set("device_tracker.rileys_iphone", "not_home",
                          {"latitude": 36.37, "longitude": -75.83})


async def test_config_flow_creates_figtree_entry(hass: HomeAssistant) -> None:
    set_figtree_states(hass)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"profile": "figtree_cottage"})
    assert result["step_id"] == "globals"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {
        "outdoor_temperature": "sensor.outdoor_temperature_failover",
        "irradiance": "sensor.isaintge361_solar_radiation",
    })
    for z in FIGTREE_COTTAGE_DEFAULTS["zones"]:
        assert result["step_id"] == "zone"
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {
            "control_climate": z["control_climate"], "humidity": z["humidity"]})
    assert result["type"] == "create_entry"
    assert result["title"] == "Figtree Cottage thermal model"
    data = result["data"]
    assert data["profile"] == "figtree_cottage" and data["cooling_only"] is True
    assert [z["name"] for z in data["zones"]] == ["Cottage Kitchen", "Cottage Bedroom"]
    assert all(z["stage_source"] == "commanded" for z in data["zones"])
    assert "climate.storage_room" not in str(data)
    await hass.async_block_till_done()


async def test_figtree_shadow_cooling_only(hass: HomeAssistant, freezer) -> None:
    set_figtree_states(hass)
    hass.config.latitude, hass.config.longitude = 17.125, -62.589
    entry = MockConfigEntry(domain=DOMAIN, data=FIGTREE_COTTAGE_DEFAULTS, unique_id=DOMAIN)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    ids = sorted(e for e in hass.states.async_entity_ids() if "thermal_model" in e)
    assert "switch.thermal_model_house_model_controls_cooling" in ids
    assert not any("heating" in e for e in ids), ids
    assert not any("heat_rate" in e or "heating_rate" in e for e in ids), ids
    assert hass.states.get("sensor.thermal_model_cottage_kitchen_hvac_stage").state == "idle"

    # Kitchen unit commanded to cool from 85 → 74 at t=5: a recovery, timed from the command.
    now = dt_util.utcnow()
    k = 85.0
    for m in range(1, 46):
        mode = "cool" if m >= 5 else "off"
        if mode == "cool":
            k = max(74.0, k - 0.25)
        set_figtree_states(hass, kitchen=float(round(k)), k_mode=mode)
        freezer.move_to(now + timedelta(minutes=m))
        await entry.runtime_data.async_refresh()
        await hass.async_block_till_done()

    stage = hass.states.get("sensor.thermal_model_cottage_kitchen_hvac_stage")
    assert stage.state == "cooling", stage
    ttt = hass.states.get("sensor.thermal_model_cottage_kitchen_time_to_setpoint")
    assert ttt.attributes["mode"] == "cool" and ttt.attributes["target"] == 74
    sc = hass.states.get("sensor.thermal_model_cottage_kitchen_recovery_prediction_error")
    run = sc.attributes["running"]
    assert run is not None and run["mode"] == "cool" and run["tin0"] == 85.0
    bed = hass.states.get("sensor.thermal_model_cottage_bedroom_hvac_stage")
    assert bed.state == "idle"
    # v0.9.2: with no schedule the predicted path holds the AC at its current setpoint
    path3 = hass.states.get("sensor.thermal_model_cottage_kitchen_predicted_temperature_in_3_hours")
    assert path3.attributes["runtime_minutes"]["cool"] > 0, path3.attributes["runtime_minutes"]

    # Shadow: nothing in control, no Beach helpers touched, thermostats untouched
    ic = hass.states.get("binary_sensor.thermal_model_cottage_kitchen_model_in_control")
    assert ic.state == "off" and ic.attributes["reason"] == "shadow"
    assert hass.states.get("binary_sensor.thermal_model_house_ready_to_take_over_cooling").state == "off"
    assert hass.states.get("climate.cottage_bedroom_kitchen").attributes["temperature"] == 74
    assert not any(e.startswith("input_boolean.hvac_") for e in hass.states.async_entity_ids())

    resp = await hass.services.async_call(
        DOMAIN, "predict", {"zone": "Cottage Bedroom", "target": 74, "mode": "cool", "other_zones_mode": "off"},
        blocking=True, return_response=True)
    assert resp["zone"] == "Cottage Bedroom" and resp["minutes"] is not None

    await hass.async_block_till_done(wait_background_tasks=True)
    coord = entry.runtime_data
    # No Tempest yet: every weather input comes from its backup.
    assert coord.weather_sources["outdoor_temperature"] == "sensor.outdoor_temperature_failover"
    assert coord.weather_sources["irradiance"] == "sensor.isaintge361_solar_radiation"
    # Tempest arrives: it becomes the source...
    hass.states.async_set("sensor.weather_station_temperature", "88.4")
    assert coord._weather("outdoor_temperature") == 88.4
    assert coord.weather_sources["outdoor_temperature"] == "sensor.weather_station_temperature"
    # ...until it drops out or goes quiet, then the backup takes over again.
    hass.states.async_set("sensor.weather_station_temperature", "unavailable")
    assert coord._weather("outdoor_temperature") == 85.0
    hass.states.async_set("sensor.weather_station_temperature", "88.4")
    freezer.tick(timedelta(minutes=20))
    assert coord._weather("outdoor_temperature") == 85.0
    assert coord.models["Cottage Kitchen"].extras == ("coupling_closed", "appliance", "mass")
    assert coord.models["Cottage Bedroom"].extras == ("coupling_closed", "mass")
    # v0.9: each cottage zone carries a hidden wall temperature, started at the room temperature
    assert coord.models["Cottage Bedroom"].wall == (8.0, 30.0)
    assert coord.walls["Cottage Bedroom"] is not None
    wt = hass.states.get("sensor.thermal_model_cottage_bedroom_wall_temperature_estimated")
    assert wt is not None, sorted(e for e in hass.states.async_entity_ids() if "wall" in e)
    assert wt.attributes["tau_in_h"] == 8.0
    assert coord.window_minutes == 40
    # Empty cottage: doors count as open, and a helper (not a schedule) has no next change.
    assert coord.cfg["doors_closed"] == "binary_sensor.cottage_doors_closed"
    assert coord._door_flip() is None
    hass.states.async_set("binary_sensor.cottage_doors_closed", "on")
    assert coord._door(hass.states.get("binary_sensor.cottage_doors_closed")) == 0.0
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_options_flow_changes_doors_entity(hass: HomeAssistant) -> None:
    set_figtree_states(hass)
    entry = MockConfigEntry(domain=DOMAIN, data={**FIGTREE_COTTAGE_DEFAULTS, "doors_closed": "schedule.bedroom_night_hours"},
                            unique_id=DOMAIN)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["step_id"] == "init"
    result = await hass.config_entries.options.async_configure(result["flow_id"], {
        "outdoor_temperature": "sensor.weather_station_temperature",
        "outdoor_temperature_backup": "sensor.outdoor_temperature_failover",
        "doors_closed": "binary_sensor.cottage_doors_closed",
    })
    for z in FIGTREE_COTTAGE_DEFAULTS["zones"]:
        result = await hass.config_entries.options.async_configure(result["flow_id"], {
            "control_climate": z["control_climate"], "humidity": z["humidity"]})
    assert result["type"] == "create_entry"
    await hass.async_block_till_done()
    assert entry.options["doors_closed"] == "binary_sensor.cottage_doors_closed"
    assert entry.options["zones"][0]["stage_source"] == "commanded"      # everything else kept
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_figtree_door_flip_from_schedule(hass: HomeAssistant) -> None:
    """The doors helper is a template with no next_event: the change comes from the night schedule."""
    set_figtree_states(hass)
    hass.states.async_set("binary_sensor.cottage_doors_closed", "off")
    entry = MockConfigEntry(domain=DOMAIN, data=FIGTREE_COTTAGE_DEFAULTS, unique_id=DOMAIN)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    coord = entry.runtime_data
    # Empty cottage: doors stay open at 21:00, so no change is predicted.
    assert coord._door_flip() is None
    # Riley home: they close when night hours start.
    hass.states.async_set("person.riley", "home")
    flip = coord._door_flip()
    assert flip is not None and flip[1] == 0.0 and flip[0] >= 0
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_figtree_sensor_recalibrated(hass: HomeAssistant, freezer) -> None:
    """A Cielo calibration removed: history, buffer, wall and offset move to the new scale."""
    set_figtree_states(hass)
    entry = MockConfigEntry(domain=DOMAIN, data=FIGTREE_COTTAGE_DEFAULTS, unique_id=DOMAIN)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    coord = entry.runtime_data
    await coord.async_refresh()
    name = "Cottage Bedroom"
    before = [s.tin for s in coord.buffers[name]]
    wall = coord.walls[name]
    coord.sp_offsets[name].offset, coord.sp_offsets[name].count = 1.5, 8
    freezer.tick(120)
    at = dt_util.utcnow().timestamp()
    res = await hass.services.async_call(DOMAIN, "sensor_recalibrated",
                                         {"zone": name, "delta": -2}, blocking=True, return_response=True)
    assert res["samples_moved"] == len(before) > 0
    assert [s.tin for s in coord.buffers[name]][:len(before)] == [t - 2 for t in before]
    assert coord.walls[name] == pytest.approx(wall - 2, abs=0.1)   # one refresh step since
    assert coord.sp_offsets[name].offset == pytest.approx(-0.5)
    assert coord._corrected(name, at - 60, 80.0) == 78.0      # history before: shifted
    assert coord._corrected(name, at + 60, 80.0) == 80.0      # readings after: as they are
    assert coord._corrected("Cottage Kitchen", at - 60, 80.0) == 80.0
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_figtree_auto_calibration(hass: HomeAssistant, freezer) -> None:
    """Offset changes are picked up as recalibrations; the learned gap steers the Cielo offset."""
    set_figtree_states(hass)
    num = "number.cottage_bedroom_temperature_offset"
    hass.states.async_set(num, "2", {"min": -10, "max": 10})
    calls = []

    async def set_value(call):
        calls.append(dict(call.data))
        hass.states.async_set(num, str(call.data["value"]), {"min": -10, "max": 10})

    hass.services.async_register("number", "set_value", set_value)
    entry = MockConfigEntry(domain=DOMAIN, data=FIGTREE_COTTAGE_DEFAULTS, unique_id=DOMAIN)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    coord = entry.runtime_data
    name = "Cottage Bedroom"
    await coord.async_refresh()
    assert coord.cal[name]["known"] == 2.0
    assert hass.states.get("switch.thermal_model_cottage_bedroom_auto_calibrate_room_sensor").state == "on"

    # By hand in the Cielo app: +2 → 0. Recalibrated once the next reading arrives.
    hass.states.async_set(num, "0", {"min": -10, "max": 10})
    freezer.tick(60)
    await coord.async_refresh()
    assert coord.cal[name].get("pending", {}).get("delta") == -2.0
    freezer.tick(60)
    st = hass.states.get("climate.cottage_bedroom")
    hass.states.async_set("climate.cottage_bedroom", st.state, {**st.attributes, "current_temperature": 82})
    await coord.async_refresh()
    assert "pending" not in coord.cal[name]
    assert coord.reading_corrections[name][-1]["delta"] == -2.0

    # Learned: the room settles 1.5 °F above the setpoint over 3 holds → offset steps 1 °F down.
    lr = coord.sp_offsets[name]
    lr.offset, lr.count = 1.5, 3
    coord.cal[name]["count_at"], coord.cal[name]["last_change"] = 0, 0
    await coord._calibration_step()
    assert calls[-1] == {"entity_id": num, "value": -1.0}
    # No second step until a day and three more holds have passed.
    await coord._calibration_step()
    assert len(calls) == 1
    # Switched off: no steps.
    await hass.services.async_call("switch", "turn_off", {"entity_id":
                                   "switch.thermal_model_cottage_bedroom_auto_calibrate_room_sensor"}, blocking=True)
    coord.cal[name]["last_change"], coord.cal[name]["count_at"] = 0, -10
    await coord._calibration_step()
    assert len(calls) == 1
    assert await hass.config_entries.async_unload(entry.entry_id)
