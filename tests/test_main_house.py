"""v0.11: Figtree Main House profile — shadow only, estimated window state, side-by-side entries."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from custom_components.thermal_model.openings import OPEN_AFTER_MIN, WindowEstimator

AST = timezone(timedelta(hours=-4))


# ---------------- window estimate (pure) ----------------

def _run(est: WindowEstimator, minutes: int, t0: float, hour0: float, **kw) -> tuple[bool, float]:
    t = t0
    for m in range(minutes):
        est.update(t, (hour0 + m / 60) % 24, **kw)
        t += 60
    return est.is_open, t


def test_window_opens_when_unit_off_and_room_tracks_outdoors_by_day() -> None:
    est = WindowEstimator()
    # 29 minutes is not enough
    is_open, t = _run(est, OPEN_AFTER_MIN - 1, 0.0, 9.0, unit_off=True, tin=81, tout=82, rh=78, rh_out=80)
    assert not is_open
    is_open, t = _run(est, 5, t, 9.5, unit_off=True, tin=81, tout=82, rh=78, rh_out=80)
    assert is_open and "tracking" in est.reason


def test_closed_room_free_floating_is_not_open() -> None:
    """Empty house, humidity cycling: the room is near outdoor temperature but much drier."""
    est = WindowEstimator()
    is_open, _ = _run(est, 240, 0.0, 10.0, unit_off=True, tin=79, tout=82, rh=62, rh_out=80)
    assert not is_open


def test_not_open_at_night_or_while_cooling() -> None:
    est = WindowEstimator()
    assert not _run(est, 120, 0.0, 22.0, unit_off=True, tin=76, tout=76, rh=80, rh_out=81)[0]
    assert not _run(WindowEstimator(), 120, 0.0, 10.0, unit_off=False, tin=80, tout=81, rh=79, rh_out=80)[0]


def test_closes_when_unit_runs_and_room_separates() -> None:
    est = WindowEstimator()
    _, t = _run(est, 60, 0.0, 9.0, unit_off=True, tin=81, tout=82, rh=78, rh_out=80)
    assert est.is_open
    # Evening: windows shut, unit on, the room pulls away from the outdoors
    _, t = _run(est, 20, t, 21.0, unit_off=False, tin=76, tout=80, rh=60, rh_out=82)
    assert est.is_open                        # not for long enough yet
    _, t = _run(est, 15, t, 21.4, unit_off=False, tin=74, tout=80, rh=55, rh_out=82)
    assert not est.is_open and "separated" in est.reason


def test_manual_override_wins_and_clears() -> None:
    est = WindowEstimator()
    assert est.update(0, 23.0, True, 70, 80, 50, 80, override=True)
    assert est.reason == "manual override"
    assert not est.update(60, 23.0, True, 70, 80, 50, 80, override=False)


def test_missing_humidity_needs_a_close_temperature_match() -> None:
    est = WindowEstimator()
    assert est.tracking(80, 82, None, 80) is False
    assert est.tracking(81, 82, None, 80) is True
    assert est.tracking(None, 82, 70, 80) is None


def test_persists() -> None:
    est = WindowEstimator()
    _run(est, 60, 0.0, 9.0, unit_off=True, tin=81, tout=82, rh=78, rh_out=80)
    est2 = WindowEstimator()
    est2.load_dict(est.to_dict())
    assert est2.is_open


def test_unique_ids_per_profile() -> None:
    from custom_components.thermal_model.const import DOMAIN, entry_unique_id
    assert entry_unique_id("beach") == DOMAIN
    assert entry_unique_id("figtree_cottage") == DOMAIN
    assert entry_unique_id(None) == DOMAIN
    assert entry_unique_id("figtree_main_house") == f"{DOMAIN}_figtree_main_house"


def test_profile_never_names_beach_or_cottage_units() -> None:
    from custom_components.thermal_model.const import FIGTREE_MAIN_HOUSE_DEFAULTS as D
    text = str(D)
    assert "storage_room" not in text and "cottage" not in text
    assert D["shadow_only"] is True
    assert all(not z.get("precool_target") and not z.get("calibration_number") for z in D["zones"])


# ---------------- Home Assistant ----------------

pytest.importorskip("pytest_homeassistant_custom_component")

from homeassistant.core import HomeAssistant  # noqa: E402
from homeassistant.exceptions import HomeAssistantError  # noqa: E402
from homeassistant.setup import async_setup_component  # noqa: E402
from homeassistant.util import dt as dt_util  # noqa: E402
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_mock_service  # noqa: E402

from custom_components.thermal_model.const import (  # noqa: E402
    DOMAIN, FIGTREE_COTTAGE_DEFAULTS, FIGTREE_MAIN_HOUSE_DEFAULTS,
)

DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(recorder_mock, enable_custom_integrations):
    yield


def set_main_states(hass: HomeAssistant, primary=80.0, guest=79.0, p_mode="off", g_mode="off",
                    p_rh=62, g_rh=63, tout=82, rh_out=80, home_mode="Away") -> None:
    hass.states.async_set("sensor.outdoor_temperature_failover", str(tout), {"unit_of_measurement": "°F"})
    hass.states.async_set("sensor.outdoor_humidity_failover", str(rh_out))
    hass.states.async_set("sensor.isaintth45_wind_speed", "10")
    hass.states.async_set("sensor.isaintge361_solar_radiation", "700")
    hass.states.async_set("sensor.primary_bedroom_humidity", str(p_rh))
    hass.states.async_set("sensor.guest_bedroom_humidity", str(g_rh))
    hass.states.async_set("input_select.home_mode", home_mode)
    hass.states.async_set("climate.primary_bedroom", p_mode, {
        "current_temperature": primary, "temperature": 72, "hvac_modes": ["off", "cool", "dry"]})
    hass.states.async_set("climate.guest_bedroom", g_mode, {
        "current_temperature": guest, "temperature": 72, "hvac_modes": ["off", "cool", "dry"]})


async def _helpers(hass: HomeAssistant) -> None:
    assert await async_setup_component(hass, "schedule", {"schedule": {
        "bedroom_night_hours": {"name": "Bedroom night", **{d: [{"from": "00:00:00", "to": "07:00:00"},
                                                                 {"from": "21:00:00", "to": "24:00:00"}] for d in DAYS}},
    }})
    assert await async_setup_component(hass, "input_number", {"input_number": {
        "bedroom_comfort_setpoint": {"min": 66, "max": 80, "initial": 70},
    }})
    assert await async_setup_component(hass, "input_boolean", {"input_boolean": {
        "primary_bedroom_windows_open": {}, "guest_bedroom_windows_open": {},
    }})


async def test_main_house_is_shadow_only_and_predicts_the_night(hass: HomeAssistant, freezer) -> None:
    await hass.config.async_set_time_zone("America/Puerto_Rico")
    hass.config.latitude, hass.config.longitude = 17.125, -62.589
    freezer.move_to(datetime(2026, 12, 8, 13, 0, tzinfo=AST))
    await _helpers(hass)
    writes = []
    for domain, service in (("climate", "set_temperature"), ("climate", "set_hvac_mode"), ("climate", "turn_on"),
                            ("climate", "turn_off"), ("number", "set_value"), ("text", "set_value"),
                            ("input_boolean", "turn_on"), ("input_boolean", "turn_off"),
                            ("select", "select_option")):
        writes += [async_mock_service(hass, domain, service)]
    set_main_states(hass)

    # The cottage entry keeps running beside it.
    cottage = MockConfigEntry(domain=DOMAIN, data=FIGTREE_COTTAGE_DEFAULTS, unique_id=DOMAIN)
    cottage.add_to_hass(hass)
    entry = MockConfigEntry(domain=DOMAIN, data=FIGTREE_MAIN_HOUSE_DEFAULTS, unique_id=f"{DOMAIN}_figtree_main_house",
                            title="Figtree Main House thermal model")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    coord = entry.runtime_data
    assert coord.shadow_only and coord.live_modes == () and coord.cal_zones == []

    from homeassistant.helpers import entity_registry as er
    ids = sorted(e.entity_id for e in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id))
    assert "sensor.thermal_model_main_primary_hvac_stage" in ids, ids
    assert "sensor.thermal_model_main_guest_pre_cool_start" in ids, ids
    assert "binary_sensor.thermal_model_main_primary_windows_open_estimated" in ids, ids
    assert not any(e.startswith("switch.") and "controls" in e for e in ids), ids
    assert not any("in_control" in e for e in ids), ids
    assert not any(e.startswith(("text.", "datetime.", "button.")) for e in ids), ids
    assert "binary_sensor.thermal_model_main_house_ready_to_take_over_cooling" in ids, ids
    assert not any("cottage" in e for e in ids), ids
    # The cottage entry is untouched: its own house entities keep their names.
    assert hass.states.get("switch.thermal_model_house_model_controls_cooling") is not None

    # Primary cools from 80 toward 72 in the evening, Guest's windows are open by day.
    now = dt_util.utcnow()
    p = 80.0
    for m in range(1, 61):
        mode = "cool" if m >= 10 else "off"
        if mode == "cool":
            p = max(72.0, p - 0.1)
        set_main_states(hass, primary=float(round(p)), p_mode=mode, guest=81.0, g_rh=79)
        freezer.move_to(now + timedelta(minutes=m))
        await coord.async_refresh()
        await hass.async_block_till_done()

    assert hass.states.get("sensor.thermal_model_main_primary_hvac_stage").state == "cooling"
    win = hass.states.get("binary_sensor.thermal_model_main_guest_windows_open_estimated")
    assert win.state == "on", win
    assert hass.states.get("binary_sensor.thermal_model_main_primary_windows_open_estimated").state == "off"
    assert coord.buffers["Main Guest"][-1].excluded            # open minutes are not learned

    # Nobody home, but the night block is planned anyway (shadow learning).
    pc = hass.states.get("sensor.thermal_model_main_guest_pre_cool_start")
    assert pc.attributes["reason"] == "schedule" and pc.attributes["target"] == 70
    assert dt_util.parse_datetime(pc.attributes["target_at"]) == datetime(2026, 12, 8, 21, 0, tzinfo=AST)
    assert pc.attributes["occupied"] is False and pc.attributes["planned_as_occupied"] is True

    # Force every write path: the guard refuses them all.
    coord.precool_active["Main Guest"] = {"since": 0, "at": 0, "setpoint": 70}
    await coord._apply_precool({"Main Guest": {"precool": {"would_start": True}, "control": {"in_control": True}}})
    assert await coord._call("number", "set_value", {"entity_id": "number.primary_bedroom_temperature_offset",
                                                     "value": 1}) is None
    assert await coord._call("climate", "set_temperature", {"entity_id": "climate.primary_bedroom",
                                                            "temperature": 68}) is None
    assert len(coord.blocked_writes) >= 2
    with pytest.raises(HomeAssistantError):
        await coord.async_set_live("cool", True)
    await hass.async_block_till_done()
    assert all(not calls for calls in writes), [c for calls in writes for c in calls]

    # Services find the right entry by zone
    resp = await hass.services.async_call(
        DOMAIN, "predict", {"zone": "Main Primary", "target": 72, "mode": "cool", "other_zones_mode": "off"},
        blocking=True, return_response=True)
    assert resp["zone"] == "Main Primary"
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_config_flow_adds_main_house_beside_cottage(hass: HomeAssistant) -> None:
    set_main_states(hass)
    MockConfigEntry(domain=DOMAIN, data=FIGTREE_COTTAGE_DEFAULTS, unique_id=DOMAIN).add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"profile": "figtree_main_house"})
    assert result["step_id"] == "globals"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {
        "outdoor_temperature": "sensor.outdoor_temperature_failover"})
    for z in FIGTREE_MAIN_HOUSE_DEFAULTS["zones"]:
        assert result["step_id"] == "zone"
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {
            "control_climate": z["control_climate"], "humidity": z["humidity"]})
    assert result["type"] == "create_entry"
    assert result["title"] == "Figtree Main House thermal model"
    assert result["result"].unique_id == f"{DOMAIN}_figtree_main_house"
    assert result["data"]["shadow_only"] is True
    await hass.async_block_till_done()
    # A second cottage entry is still refused
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"profile": "figtree_cottage"})
    assert result["type"] == "abort"
