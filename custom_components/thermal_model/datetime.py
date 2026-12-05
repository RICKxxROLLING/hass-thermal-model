"""Scheduled landing time for the entered flight."""

from __future__ import annotations

from datetime import datetime

from homeassistant.components.datetime import DateTimeEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .coordinator import ThermalCoordinator
from .sensor import house_device


async def async_setup_entry(hass: HomeAssistant, entry, async_add_entities: AddConfigEntryEntitiesCallback) -> None:
    if entry.runtime_data.cfg.get("people"):
        async_add_entities([FlightLands(entry.runtime_data)])


class FlightLands(CoordinatorEntity[ThermalCoordinator], DateTimeEntity):
    """Scheduled landing; Flightradar24's live estimate overrides it once tracked."""

    _attr_has_entity_name = True
    _attr_translation_key = "flight_lands"
    _attr_icon = "mdi:clock-time-four-outline"

    def __init__(self, coord: ThermalCoordinator) -> None:
        super().__init__(coord)
        self._attr_unique_id = f"{coord.config_entry.entry_id}_flight_lands"
        self._attr_device_info = house_device(coord)

    @property
    def native_value(self) -> datetime | None:
        ts = self.coordinator.manual_flight.get("scheduled")
        return datetime.fromtimestamp(ts, tz=dt_util.UTC) if ts else None

    async def async_set_value(self, value: datetime) -> None:
        self.coordinator.set_manual_flight(scheduled=value.timestamp())
        await self.coordinator.async_save()
        await self.coordinator.async_request_refresh()
