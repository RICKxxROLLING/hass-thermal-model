"""Clear the entered flight."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import ThermalCoordinator
from .sensor import house_device


async def async_setup_entry(hass: HomeAssistant, entry, async_add_entities: AddConfigEntryEntitiesCallback) -> None:
    if entry.runtime_data.cfg.get("people"):
        async_add_entities([ClearFlight(entry.runtime_data)])


class ClearFlight(ButtonEntity):
    _attr_has_entity_name = True
    _attr_translation_key = "clear_flight"
    _attr_icon = "mdi:airplane-off"

    def __init__(self, coord: ThermalCoordinator) -> None:
        self.coordinator = coord
        self._attr_unique_id = f"{coord.config_entry.entry_id}_clear_flight"
        self._attr_device_info = house_device(coord)

    async def async_press(self) -> None:
        self.coordinator.set_manual_flight(clear=True)
        await self.coordinator.async_save()
        await self.coordinator.async_request_refresh()
