"""Thermal Model: learns how a house heats and cools, and predicts recovery times.

Phase 1 runs in shadow mode. It reads thermostats, room sensors and weather,
learns a per-zone grey-box thermal model, and publishes predictions. It never
changes a thermostat.
"""

from __future__ import annotations

import voluptuous as vol

from homeassistant.util import dt as dt_util

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
import homeassistant.helpers.config_validation as cv

from .const import BACKFILL_DAYS, DOMAIN, MODES, PLATFORMS
from .coordinator import ThermalCoordinator

type ThermalConfigEntry = ConfigEntry[ThermalCoordinator]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


def migrate_zones(data: dict) -> dict:
    """1.1 → 1.2 (v0.10): the Beach workshop (room "Basement") becomes boundary-only.

    It sits behind a usually closed door, runs warmer than the zone, and is the
    Downstairs boundary sensor; its comfort weight goes from 0.1 to 0, and its
    freeze guard stays. Pure function, unit-tested.
    """
    import copy
    new = copy.deepcopy(data)
    for z in new.get("zones") or []:
        for r in z.get("rooms") or []:
            if r.get("name") == "Basement" and r.get("weight_scale") == 0.1:
                r["weight_scale"] = 0.0
    return new


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    if entry.version > 1:
        return False
    if entry.minor_version < 2:
        hass.config_entries.async_update_entry(
            entry, data=migrate_zones(dict(entry.data)), options=migrate_zones(dict(entry.options)),
            minor_version=2)
    return True

PREDICT_SCHEMA = vol.Schema({
    vol.Required("zone"): cv.string,
    vol.Required("target"): vol.Coerce(float),
    vol.Required("mode"): vol.In(MODES),
    vol.Optional("other_zones_mode"): vol.In(MODES),
    vol.Optional("max_minutes", default=480): vol.All(vol.Coerce(int), vol.Range(min=5, max=1440)),
})
BACKFILL_SCHEMA = vol.Schema({
    vol.Optional("days", default=BACKFILL_DAYS): vol.All(vol.Coerce(int), vol.Range(min=1, max=30)),
})
RESET_SCHEMA = vol.Schema({vol.Required("zone"): cv.string})
RECAL_SCHEMA = vol.Schema({
    vol.Required("zone"): cv.string,
    vol.Required("delta"): vol.All(vol.Coerce(float), vol.Range(min=-10, max=10)),
    vol.Optional("at"): cv.datetime,
})
ROOMS_SCHEMA = vol.Schema({vol.Optional("rooms"): vol.All(cv.ensure_list, [cv.string])})


def _coordinators(hass: HomeAssistant) -> list[ThermalCoordinator]:
    entries = [e for e in hass.config_entries.async_loaded_entries(DOMAIN)]
    if not entries:
        raise HomeAssistantError("Thermal Model is not loaded")
    return [e.runtime_data for e in entries]


def _coordinator(hass: HomeAssistant, zone: str | None = None) -> ThermalCoordinator:
    """The entry that has `zone` (v0.11: several entries can run side by side), else the first."""
    coords = _coordinators(hass)
    if zone is not None:
        for c in coords:
            if zone in c.models:
                return c
    return coords[0]


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    async def predict(call: ServiceCall) -> ServiceResponse:
        zone = call.data["zone"]
        coord = _coordinator(hass, zone)
        if zone not in coord.models:
            raise ServiceValidationError(f"Unknown zone {zone}; known: {', '.join(coord.models)}")
        try:
            return await hass.async_add_executor_job(
                coord.predict, zone, call.data["target"], call.data["mode"],
                call.data["max_minutes"], call.data.get("other_zones_mode"),
            )
        except ValueError as err:
            raise HomeAssistantError(str(err)) from err

    async def backfill(call: ServiceCall) -> ServiceResponse:
        out: dict = {}
        for coord in _coordinators(hass):
            out.update(await coord.async_backfill(call.data["days"]))
        return out

    async def reset(call: ServiceCall) -> None:
        zone = call.data["zone"]
        coord = _coordinator(hass, zone)
        if zone not in coord.models:
            raise ServiceValidationError(f"Unknown zone {zone}")
        coord.reset_zone(zone)
        await coord.async_save()
        await coord.async_request_refresh()

    hass.services.async_register(DOMAIN, "predict", predict, PREDICT_SCHEMA,
                                 supports_response=SupportsResponse.ONLY)
    hass.services.async_register(DOMAIN, "backfill", backfill, BACKFILL_SCHEMA,
                                 supports_response=SupportsResponse.OPTIONAL)
    hass.services.async_register(DOMAIN, "reset_zone", reset, RESET_SCHEMA)

    async def recalibrated(call: ServiceCall) -> ServiceResponse:
        zone = call.data["zone"]
        coord = _coordinator(hass, zone)
        if zone not in coord.models:
            raise ServiceValidationError(f"Unknown zone {zone}")
        at = call.data.get("at")
        ts = dt_util.as_utc(at).timestamp() if at is not None else dt_util.utcnow().timestamp()
        res = coord.sensor_recalibrated(zone, call.data["delta"], ts)
        await coord.async_save()
        await coord.async_request_refresh()
        return res

    hass.services.async_register(DOMAIN, "sensor_recalibrated", recalibrated, RECAL_SCHEMA,
                                 supports_response=SupportsResponse.OPTIONAL)

    async def reset_rooms(call: ServiceCall) -> ServiceResponse:
        coord = _coordinator(hass)
        rooms = call.data.get("rooms")
        done = coord.reset_room_offsets(rooms, f"room sensors moved: {', '.join(rooms) if rooms else 'all'}")
        await coord.async_save()
        await coord.async_request_refresh()
        return {"reset": done}

    hass.services.async_register(DOMAIN, "reset_room_offsets", reset_rooms, ROOMS_SCHEMA,
                                 supports_response=SupportsResponse.OPTIONAL)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ThermalConfigEntry) -> bool:
    coord = ThermalCoordinator(hass, entry)
    await coord.async_load()
    await coord.async_config_entry_first_refresh()
    entry.runtime_data = coord
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_reload_on_options))
    if not coord.base_load.seeded():
        entry.async_create_background_task(hass, coord.async_seed_base_load(), f"{DOMAIN}_base_load")
    if not coord.param_history_rebuilt:
        entry.async_create_background_task(hass, coord.async_rebuild_param_history(),
                                           f"{DOMAIN}_param_history")
    if coord.backfilled_at is None:
        entry.async_create_background_task(hass, coord.async_backfill(), f"{DOMAIN}_backfill")
    return True


async def _reload_on_options(hass: HomeAssistant, entry: ThermalConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ThermalConfigEntry) -> bool:
    await entry.runtime_data.async_save()
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
