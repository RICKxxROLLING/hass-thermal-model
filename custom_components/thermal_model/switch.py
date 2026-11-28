"""Live/shadow switches for heating and cooling control (Phase 5)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .coordinator import ThermalCoordinator
from .sensor import house_device


async def async_setup_entry(
    hass: HomeAssistant, entry, async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coord: ThermalCoordinator = entry.runtime_data
    async_add_entities([LiveControl(coord, "heat"), LiveControl(coord, "cool")])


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
