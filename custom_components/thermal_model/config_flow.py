"""Config and options flow. Defaults come from the chosen property profile (Beach or Figtree Cottage)."""

from __future__ import annotations

import copy
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import callback
from homeassistant.helpers import selector

from .const import (
    CONF_DOORS_CLOSED, CONF_PROFILE, PROFILE_BEACH, PROFILES, CONF_BOUNDARY, CONF_IRRADIANCE_BACKUP,
    CONF_OUTDOOR_HUMIDITY_BACKUP, CONF_OUTDOOR_TEMP_BACKUP, CONF_WIND_BACKUP, CONF_CONTROL_CLIMATE, CONF_EQUIPMENT_CLIMATE,
    CONF_HISTORY_TEMPERATURE, CONF_HUMIDITY, CONF_IRRADIANCE, CONF_NAME,
    CONF_FORECAST, CONF_OPENINGS, CONF_OUTDOOR_HUMIDITY, CONF_OUTDOOR_TEMP, CONF_TEMPERATURE,
    CONF_WIND, CONF_ZONES, DOMAIN, PROFILE_TITLES, entry_unique_id,
)

GLOBAL_KEYS = (CONF_OUTDOOR_TEMP, CONF_OUTDOOR_HUMIDITY, CONF_WIND, CONF_IRRADIANCE,
               CONF_OUTDOOR_TEMP_BACKUP, CONF_OUTDOOR_HUMIDITY_BACKUP, CONF_WIND_BACKUP, CONF_IRRADIANCE_BACKUP,
               CONF_FORECAST, CONF_OPENINGS, CONF_DOORS_CLOSED)
ZONE_KEYS = (CONF_CONTROL_CLIMATE, CONF_EQUIPMENT_CLIMATE, CONF_TEMPERATURE,
             CONF_HISTORY_TEMPERATURE, CONF_HUMIDITY, CONF_BOUNDARY)

SENSOR = selector.EntitySelector(selector.EntitySelectorConfig(domain="sensor"))
CLIMATE = selector.EntitySelector(selector.EntitySelectorConfig(domain="climate"))
WEATHER = selector.EntitySelector(selector.EntitySelectorConfig(domain="weather"))
OPENINGS = selector.EntitySelector(selector.EntitySelectorConfig(domain="binary_sensor", multiple=True))
DOORS = selector.EntitySelector(selector.EntitySelectorConfig(domain=["binary_sensor", "schedule", "input_boolean"]))


def _opt(key: str, default: Any) -> vol.Optional:
    return vol.Optional(key, description={"suggested_value": default}) if default else vol.Optional(key)


def _global_schema(values: dict[str, Any]) -> vol.Schema:
    return vol.Schema({
        vol.Required(CONF_OUTDOOR_TEMP, default=values.get(CONF_OUTDOOR_TEMP)): SENSOR,
        _opt(CONF_OUTDOOR_HUMIDITY, values.get(CONF_OUTDOOR_HUMIDITY)): SENSOR,
        _opt(CONF_WIND, values.get(CONF_WIND)): SENSOR,
        _opt(CONF_IRRADIANCE, values.get(CONF_IRRADIANCE)): SENSOR,
        _opt(CONF_OUTDOOR_TEMP_BACKUP, values.get(CONF_OUTDOOR_TEMP_BACKUP)): SENSOR,
        _opt(CONF_OUTDOOR_HUMIDITY_BACKUP, values.get(CONF_OUTDOOR_HUMIDITY_BACKUP)): SENSOR,
        _opt(CONF_WIND_BACKUP, values.get(CONF_WIND_BACKUP)): SENSOR,
        _opt(CONF_IRRADIANCE_BACKUP, values.get(CONF_IRRADIANCE_BACKUP)): SENSOR,
        _opt(CONF_FORECAST, values.get(CONF_FORECAST)): WEATHER,
        _opt(CONF_OPENINGS, values.get(CONF_OPENINGS)): OPENINGS,
        _opt(CONF_DOORS_CLOSED, values.get(CONF_DOORS_CLOSED)): DOORS,
    })


def _zone_schema(zone: dict[str, Any]) -> vol.Schema:
    return vol.Schema({
        vol.Required(CONF_CONTROL_CLIMATE, default=zone.get(CONF_CONTROL_CLIMATE)): CLIMATE,
        _opt(CONF_EQUIPMENT_CLIMATE, zone.get(CONF_EQUIPMENT_CLIMATE)): CLIMATE,
        _opt(CONF_TEMPERATURE, zone.get(CONF_TEMPERATURE)): SENSOR,
        _opt(CONF_HISTORY_TEMPERATURE, zone.get(CONF_HISTORY_TEMPERATURE)): SENSOR,
        _opt(CONF_HUMIDITY, zone.get(CONF_HUMIDITY)): SENSOR,
        _opt(CONF_BOUNDARY, zone.get(CONF_BOUNDARY)): SENSOR,
    })


PROFILE_SCHEMA = vol.Schema({
    vol.Required(CONF_PROFILE, default=PROFILE_BEACH): selector.SelectSelector(
        selector.SelectSelectorConfig(options=list(PROFILES), translation_key="profile")),
})


class ThermalModelConfigFlow(ConfigFlow, domain=DOMAIN):
    """Pick a property profile, then confirm its entities; each zone gets its own step."""

    VERSION = 1
    MINOR_VERSION = 2   # v0.10: Beach workshop room boundary-only (see __init__.migrate_zones)

    def __init__(self) -> None:
        self._data: dict[str, Any] = {}
        self._zone_index = 0

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            profile = user_input.get(CONF_PROFILE) or PROFILE_BEACH
            # v0.11: one entry per property profile family (Beach/Cottage share the original ID).
            await self.async_set_unique_id(entry_unique_id(profile))
            self._abort_if_unique_id_configured()
            self._data = copy.deepcopy(PROFILES[profile])
            self._data[CONF_PROFILE] = profile
            return await self.async_step_globals()
        return self.async_show_form(step_id="user", data_schema=PROFILE_SCHEMA)

    async def async_step_globals(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            for key in GLOBAL_KEYS:
                self._data[key] = user_input.get(key)
            return await self.async_step_zone()
        return self.async_show_form(step_id="globals", data_schema=_global_schema(self._data))

    async def async_step_zone(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        zone = self._data[CONF_ZONES][self._zone_index]
        if user_input is not None:
            for key in ZONE_KEYS:
                zone[key] = user_input.get(key)
            self._zone_index += 1
            if self._zone_index >= len(self._data[CONF_ZONES]):
                title = PROFILE_TITLES.get(self._data.get(CONF_PROFILE) or PROFILE_BEACH, "Beach")
                return self.async_create_entry(title=f"{title} thermal model", data=self._data)
            zone = self._data[CONF_ZONES][self._zone_index]
        return self.async_show_form(
            step_id="zone", data_schema=_zone_schema(zone),
            description_placeholders={"zone": zone[CONF_NAME]},
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return ThermalModelOptionsFlow()


class ThermalModelOptionsFlow(OptionsFlow):
    """Re-map entities without losing what the model has learned."""

    def __init__(self) -> None:
        self._data: dict[str, Any] | None = None
        self._zone_index = 0

    def _current(self) -> dict[str, Any]:
        if self._data is None:
            self._data = copy.deepcopy({**self.config_entry.data, **self.config_entry.options})
        return self._data

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        data = self._current()
        if user_input is not None:
            for key in GLOBAL_KEYS:
                data[key] = user_input.get(key)
            return await self.async_step_zone()
        return self.async_show_form(step_id="init", data_schema=_global_schema(data))

    async def async_step_zone(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        data = self._current()
        zone = data[CONF_ZONES][self._zone_index]
        if user_input is not None:
            for key in ZONE_KEYS:
                zone[key] = user_input.get(key)
            self._zone_index += 1
            if self._zone_index >= len(data[CONF_ZONES]):
                return self.async_create_entry(data=data)
            zone = data[CONF_ZONES][self._zone_index]
        return self.async_show_form(
            step_id="zone", data_schema=_zone_schema(zone),
            description_placeholders={"zone": zone[CONF_NAME]},
        )
