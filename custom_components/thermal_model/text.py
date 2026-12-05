"""Flight-home entry field."""

from __future__ import annotations

from homeassistant.components.text import TextEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .coordinator import ThermalCoordinator
from .sensor import house_device


async def async_setup_entry(hass: HomeAssistant, entry, async_add_entities: AddConfigEntryEntitiesCallback) -> None:
    if entry.runtime_data.cfg.get("people"):
        async_add_entities([FlightHome(entry.runtime_data)])


class FlightHome(CoordinatorEntity[ThermalCoordinator], TextEntity):
    """Flight number of the next flight into the home airport, e.g. AA1234."""

    _attr_has_entity_name = True
    _attr_translation_key = "flight_home"
    _attr_icon = "mdi:airplane-landing"
    _attr_native_max = 12
    _attr_pattern = r"^$|^[A-Za-z0-9]{2}\s?-?\s?[0-9]{1,4}$"

    def __init__(self, coord: ThermalCoordinator) -> None:
        super().__init__(coord)
        self._attr_unique_id = f"{coord.config_entry.entry_id}_flight_home"
        self._attr_device_info = house_device(coord)

    @property
    def native_value(self) -> str:
        return self.coordinator.manual_flight.get("number") or ""

    async def async_set_value(self, value: str) -> None:
        self.coordinator.set_manual_flight(number=value)
        await self.coordinator.async_save()
        await self.coordinator.async_request_refresh()
