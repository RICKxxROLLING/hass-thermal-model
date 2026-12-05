"""Live/shadow switches for heating and cooling control (Phase 5)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .coordinator import ThermalCoordinator
from .sensor import house_device, zone_device


async def async_setup_entry(
    hass: HomeAssistant, entry, async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coord: ThermalCoordinator = entry.runtime_data
    toggles = [RoomInUse(coord, zone, r.name) for zone, rooms in coord.rooms.items() for r in rooms if r.toggle]
    cal = [AutoCalibrate(coord, name) for name in coord.cal_zones]
    async_add_entities([*(LiveControl(coord, mode) for mode in coord.live_modes), *toggles, *cal])


class LiveControl(CoordinatorEntity[ThermalCoordinator], SwitchEntity):
    """Off = shadow (predict only). On = the model runs this mode's recoveries."""

    _attr_has_entity_name = True

    def __init__(self, coord: ThermalCoordinator, mode: str) -> None:
        super().__init__(coord)
        self.mode = mode
        self._attr_translation_key = f"{mode}ing_control"
        self._attr_unique_id = f"{coord.config_entry.entry_id}_{mode}_live_control"
        self._attr_device_info = house_device(coord)
        self._attr_icon = "mdi:heat-pump" if mode == "heat" else "mdi:snowflake"

    @property
    def is_on(self) -> bool:
        return bool(self.coordinator.live.get(self.mode))

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_live(self.mode, True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_live(self.mode, False)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        r = ((self.coordinator.data or {}).get("_control") or {}).get(self.mode) or {}
        return {"ready": r.get("ready"), "recoveries": r.get("recoveries"),
                "median_error": r.get("median_error"), "p90_error": r.get("p90_error")}


class RoomInUse(CoordinatorEntity[ThermalCoordinator], SwitchEntity):
    """Marks a bedroom as slept in: it gets top priority during the sleep block."""

    _attr_has_entity_name = True
    _attr_icon = "mdi:bed"

    def __init__(self, coord: ThermalCoordinator, zone: str, room: str) -> None:
        super().__init__(coord)
        self.room = room
        self._attr_name = f"{room} in use"
        self._attr_unique_id = f"{coord.config_entry.entry_id}_{room}_in_use".lower().replace(" ", "_")
        self._attr_device_info = zone_device(coord, zone)

    @property
    def is_on(self) -> bool:
        return bool(self.coordinator.room_toggles.get(self.room))

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_room_toggle(self.room, True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_room_toggle(self.room, False)


class AutoCalibrate(CoordinatorEntity[ThermalCoordinator], SwitchEntity):
    """Keep the room sensor's offset so it reads what the unit's own thermostat reads (v0.9.5)."""

    _attr_has_entity_name = True
    _attr_translation_key = "auto_calibrate"
    _attr_icon = "mdi:thermometer-check"

    def __init__(self, coord: ThermalCoordinator, zone: str) -> None:
        super().__init__(coord)
        self.zone = zone
        self._attr_unique_id = f"{coord.config_entry.entry_id}_{zone}_auto_calibrate".lower().replace(" ", "_")
        self._attr_device_info = zone_device(coord, zone)

    @property
    def is_on(self) -> bool:
        return bool(self.coordinator.autocal.get(self.zone))

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_autocal(self.zone, True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_autocal(self.zone, False)
