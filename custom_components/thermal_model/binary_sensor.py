"""Model-ready flag per zone."""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import CONF_NAME, READY_MAX_RMSE, READY_MIN_MODE_SAMPLES, READY_MIN_UPDATES
from .coordinator import ThermalCoordinator
from .sensor import house_device, zone_device


async def async_setup_entry(
    hass: HomeAssistant, entry, async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coord: ThermalCoordinator = entry.runtime_data
    async_add_entities(
        [ModelReady(coord, z[CONF_NAME]) for z in coord.zones]
        + [WouldStart(coord, z[CONF_NAME]) for z in coord.zones]
        + [WouldStartReturn(coord, z[CONF_NAME]) for z in coord.zones]
        + [WouldStartCostAware(coord, z[CONF_NAME]) for z in coord.zones]
        + ([] if coord.shadow_only else [InControl(coord, z[CONF_NAME]) for z in coord.zones])
        + [ModeReady(coord, mode) for mode in coord.modes]
        + [WindowsOpen(coord, name) for name in coord.windows]
    )


class ModelReady(CoordinatorEntity[ThermalCoordinator], BinarySensorEntity):
    _attr_has_entity_name = True
    _attr_translation_key = "model_ready"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coord: ThermalCoordinator, zone: str) -> None:
        super().__init__(coord)
        self.zone = zone
        self._attr_unique_id = f"{coord.config_entry.entry_id}_{zone}_model_ready".lower()
        self._attr_device_info = zone_device(coord, zone)

    @property
    def is_on(self) -> bool:
        return bool((self.coordinator.data or {}).get(self.zone, {}).get("ready"))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        meta = (self.coordinator.data or {}).get("_meta", {})
        z = (self.coordinator.data or {}).get(self.zone, {})
        return {
            "needs_updates": READY_MIN_UPDATES,
            "needs_rmse_below": READY_MAX_RMSE,
            "needs_mode_samples": READY_MIN_MODE_SAMPLES,
            "heat_ready": z.get("heat_ready"),
            "aux_ready": z.get("aux_ready"),
            "cool_ready": z.get("cool_ready"),
            "drift_ready": z.get("drift_ready"),
            "samples": z.get("samples"),
            "updates": z.get("updates"),
            "rmse_1h": z.get("rmse_1h"),
            "backfilled_at": meta.get("backfilled_at"),
            "backfill_running": meta.get("backfill_running"),
            "backfill_summary": meta.get("backfill_summary", {}).get(self.zone),
        }


class WouldStart(CoordinatorEntity[ThermalCoordinator], BinarySensorEntity):
    """On when the new model would be pre-conditioning this zone now (shadow only)."""

    _attr_has_entity_name = True
    _attr_translation_key = "would_start_recovery"

    def __init__(self, coord: ThermalCoordinator, zone: str) -> None:
        super().__init__(coord)
        self.zone = zone
        self._attr_unique_id = f"{coord.config_entry.entry_id}_{zone}_would_start".lower()
        self._attr_device_info = zone_device(coord, zone)

    @property
    def _nb(self) -> dict[str, Any]:
        return (self.coordinator.data or {}).get(self.zone, {}).get("next_block") or {}

    @property
    def is_on(self) -> bool:
        return bool(self._nb.get("would_start"))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        nb = self._nb
        return {
            "next_block": nb.get("next_block"),
            "start_by": nb.get("start_by"),
            "lead": nb.get("lead"),
            "lead_p90": nb.get("lead_p90"),
            "old_recovering": nb.get("old_recovering"),
            "blocked_by": nb.get("blocked_by"),
        }


class WouldStartReturn(CoordinatorEntity[ThermalCoordinator], BinarySensorEntity):
    """On when the new model would be recovering this zone for someone's return (shadow only)."""

    _attr_has_entity_name = True
    _attr_translation_key = "would_start_return"

    def __init__(self, coord: ThermalCoordinator, zone: str) -> None:
        super().__init__(coord)
        self.zone = zone
        self._attr_unique_id = f"{coord.config_entry.entry_id}_{zone}_would_start_return".lower()
        self._attr_device_info = zone_device(coord, zone)

    @property
    def _plan(self) -> dict[str, Any]:
        return (self.coordinator.data or {}).get(self.zone, {}).get("return") or {}

    @property
    def is_on(self) -> bool:
        return bool(self._plan.get("would_start"))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        p = self._plan
        return {k: p.get(k) for k in ("eta", "who", "source", "start_at", "target", "lead_p90", "status")}


class WouldStartCostAware(CoordinatorEntity[ThermalCoordinator], BinarySensorEntity):
    """On when the cost-aware planner would start this zone's recovery now (shadow only)."""

    _attr_has_entity_name = True
    _attr_translation_key = "would_start_cost_aware"

    def __init__(self, coord: ThermalCoordinator, zone: str) -> None:
        super().__init__(coord)
        self.zone = zone
        self._attr_unique_id = f"{coord.config_entry.entry_id}_{zone}_would_start_cost_aware".lower()
        self._attr_device_info = zone_device(coord, zone)

    @property
    def _plan(self) -> dict[str, Any]:
        return (self.coordinator.data or {}).get(self.zone, {}).get("cost_plan") or {}

    @property
    def is_on(self) -> bool:
        return bool(self._plan.get("would_start_now"))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        p = self._plan
        return {k: p.get(k) for k in ("start_at", "status", "blocked_by", "needs_aux", "aux_minutes_saved", "grid_kwh_saved")}


class InControl(CoordinatorEntity[ThermalCoordinator], BinarySensorEntity):
    """On while the model, not Smart Recovery, decides this floor's recoveries.

    Smart Recovery's start branch checks this is not 'on'; if the integration is
    down the entity is unavailable and Smart Recovery carries on as before.
    """

    _attr_has_entity_name = True
    _attr_translation_key = "model_in_control"

    def __init__(self, coord: ThermalCoordinator, zone: str) -> None:
        super().__init__(coord)
        self.zone = zone
        self._attr_unique_id = f"{coord.config_entry.entry_id}_{zone}_in_control".lower()
        self._attr_device_info = zone_device(coord, zone)

    @property
    def _c(self) -> dict[str, Any]:
        return (self.coordinator.data or {}).get(self.zone, {}).get("control") or {}

    @property
    def is_on(self) -> bool:
        return bool(self._c.get("in_control"))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return dict(self._c)


class WindowsOpen(CoordinatorEntity[ThermalCoordinator], BinarySensorEntity):
    """Estimated: the room's windows are open (v0.11). Open minutes are kept out of learning."""

    _attr_has_entity_name = True
    _attr_translation_key = "windows_open"
    _attr_device_class = BinarySensorDeviceClass.WINDOW

    def __init__(self, coord: ThermalCoordinator, zone: str) -> None:
        super().__init__(coord)
        self.zone = zone
        self._attr_unique_id = f"{coord.config_entry.entry_id}_{zone}_windows_open".lower().replace(" ", "_")
        self._attr_device_info = zone_device(coord, zone)

    @property
    def is_on(self) -> bool:
        return self.coordinator.windows[self.zone].is_open

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {**self.coordinator.windows[self.zone].attributes(), "estimated": True}


class ModeReady(CoordinatorEntity[ThermalCoordinator], BinarySensorEntity):
    """On once the model has earned control of heating (or cooling)."""

    _attr_has_entity_name = True

    def __init__(self, coord: ThermalCoordinator, mode: str) -> None:
        super().__init__(coord)
        self.mode = mode
        self._attr_translation_key = f"{mode}ing_ready"
        self._attr_unique_id = f"{coord.config_entry.entry_id}_{mode}_ready"
        self._attr_device_info = house_device(coord)

    @property
    def _r(self) -> dict[str, Any]:
        return ((self.coordinator.data or {}).get("_control") or {}).get(self.mode) or {}

    @property
    def is_on(self) -> bool:
        return bool(self._r.get("ready"))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {**self._r, "live": ((self.coordinator.data or {}).get("_control") or {}).get("live", {}).get(self.mode),
                "log": ((self.coordinator.data or {}).get("_control") or {}).get("log")}
