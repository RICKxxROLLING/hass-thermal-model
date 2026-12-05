"""Per-zone prediction and diagnostic sensors."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass, SensorEntity, SensorEntityDescription, SensorStateClass,
)
from homeassistant.const import EntityCategory, UnitOfTemperature, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .const import CONF_NAME, CONF_PEOPLE, CONF_PROFILE, DOMAIN, HOUSE_DEVICE_NAMES
from .coordinator import ThermalCoordinator

RATE_UNIT = "°F/h"


def _ts(v: Any):
    return dt_util.parse_datetime(v) if isinstance(v, str) else None


def _r(v: Any, nd: int = 2) -> Any:
    return round(v, nd) if isinstance(v, (int, float)) else v


@dataclass(frozen=True, kw_only=True)
class ThermalSensorDescription(SensorEntityDescription):
    value: Callable[[dict[str, Any]], Any]
    attrs: Callable[[dict[str, Any]], dict[str, Any]] | None = None


SENSORS: tuple[ThermalSensorDescription, ...] = (
    ThermalSensorDescription(
        key="time_to_target", translation_key="time_to_target",
        device_class=SensorDeviceClass.DURATION, native_unit_of_measurement=UnitOfTime.MINUTES,
        state_class=SensorStateClass.MEASUREMENT,
        value=lambda z: z.get("time_to_target"),
        attrs=lambda z: {
            "mode": z.get("target_mode"),
            "target": z.get("target"),
            "p10": z.get("time_to_target_p10"),
            "p90": z.get("time_to_target_p90"),
            "with_aux": z.get("time_to_target_with_aux"),
        },
    ),
    ThermalSensorDescription(
        key="free_float", translation_key="free_float",
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.FAHRENHEIT,
        state_class=SensorStateClass.MEASUREMENT, suggested_display_precision=1,
        value=lambda z: _r(z.get("free_float")),
    ),
    ThermalSensorDescription(
        key="temp_in_60", translation_key="temp_in_60",
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.FAHRENHEIT,
        state_class=SensorStateClass.MEASUREMENT, suggested_display_precision=1,
        value=lambda z: _r(z.get("temp_in_60")),
    ),
    ThermalSensorDescription(
        key="heat_rate", translation_key="heat_rate",
        native_unit_of_measurement=RATE_UNIT, state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        value=lambda z: _r(z.get("heat_rate")),
        attrs=lambda z: {"with_aux": _r(z.get("heat_rate_aux")), "drift": _r(z.get("drift_rate"))},
    ),
    ThermalSensorDescription(
        key="cool_rate", translation_key="cool_rate",
        native_unit_of_measurement=RATE_UNIT, state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        value=lambda z: _r(z.get("cool_rate")),
        attrs=lambda z: {"drift": _r(z.get("drift_rate"))},
    ),
    ThermalSensorDescription(
        key="hvac_stage", translation_key="hvac_stage",
        device_class=SensorDeviceClass.ENUM,
        options=["idle", "heat_pump", "heat_pump_aux", "aux_only", "cooling"],
        value=lambda z: z.get("stage"),
        attrs=lambda z: {"aux_known": z.get("aux_known")},
    ),
    ThermalSensorDescription(
        key="next_block_lead", translation_key="next_block_lead",
        device_class=SensorDeviceClass.DURATION, native_unit_of_measurement=UnitOfTime.MINUTES,
        state_class=SensorStateClass.MEASUREMENT,
        value=lambda z: (z.get("next_block") or {}).get("lead"),
        attrs=lambda z: {k: v for k, v in (z.get("next_block") or {}).items() if k != "lead"},
    ),
    ThermalSensorDescription(
        key="predicted_path", translation_key="predicted_path",
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.FAHRENHEIT,
        suggested_display_precision=1,
        value=lambda z: z.get("path_3h"),
        attrs=lambda z: {
            "path": z.get("path"),
            "path_stage": z.get("path_stage"),
            "outdoor_path": z.get("outdoor_path"),
            "runtime_minutes": z.get("path_runtime"),
            "in_8_hours": z.get("path_end"),
            "forecast": z.get("forecast"),
        },
    ),
    ThermalSensorDescription(
        key="scorecard", translation_key="scorecard",
        native_unit_of_measurement=UnitOfTime.MINUTES, state_class=SensorStateClass.MEASUREMENT,
        value=lambda z: (z.get("scorecard") or {}).get("new_median_error"),
        attrs=lambda z: z.get("scorecard") or {},
    ),
    ThermalSensorDescription(
        key="return_start", translation_key="return_start",
        device_class=SensorDeviceClass.TIMESTAMP,
        value=lambda z: _ts((z.get("return") or {}).get("start_at")),
        attrs=lambda z: {k: v for k, v in (z.get("return") or {}).items() if k != "start_at"},
    ),
    ThermalSensorDescription(
        key="return_setback", translation_key="return_setback",
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.FAHRENHEIT, suggested_display_precision=1,
        value=lambda z: (z.get("return") or {}).get("setback"),
        attrs=lambda z: {
            "limit": (z.get("return") or {}).get("setback_limit"),
            "target": (z.get("return") or {}).get("target"),
            "notice_minutes": (z.get("return") or {}).get("notice_minutes"),
            "status": (z.get("return") or {}).get("status"),
        },
    ),
    ThermalSensorDescription(
        key="comfort_temperature", translation_key="comfort_temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.FAHRENHEIT,
        state_class=SensorStateClass.MEASUREMENT, suggested_display_precision=1,
        value=lambda z: (z.get("priority") or {}).get("comfort"),
        attrs=lambda z: {k: v for k, v in (z.get("priority") or {}).items()
                         if k in ("comfort_in_1_hour", "ecobee_average", "regime", "block", "home", "mode", "rooms")},
    ),
    ThermalSensorDescription(
        key="priority_shift", translation_key="priority_shift",
        native_unit_of_measurement=UnitOfTemperature.FAHRENHEIT,
        state_class=SensorStateClass.MEASUREMENT, suggested_display_precision=1,
        value=lambda z: (z.get("priority") or {}).get("shift"),
        attrs=lambda z: {k: (z.get("priority") or {}).get(k)
                         for k in ("setpoint_now", "setpoint_would_be", "regime", "comfort", "ecobee_average")},
    ),
    ThermalSensorDescription(
        key="cost_aware_start", translation_key="cost_aware_start",
        device_class=SensorDeviceClass.TIMESTAMP,
        value=lambda z: _ts((z.get("cost_plan") or {}).get("start_at")),
        attrs=lambda z: {k: v for k, v in (z.get("cost_plan") or {}).items() if k != "start_at"},
    ),
    ThermalSensorDescription(
        key="grid_kwh_saved", translation_key="grid_kwh_saved",
        device_class=SensorDeviceClass.ENERGY, native_unit_of_measurement="kWh",
        suggested_display_precision=2,
        value=lambda z: (z.get("cost_plan") or {}).get("grid_kwh_saved"),
        attrs=lambda z: {k: (z.get("cost_plan") or {}).get(k) for k in (
            "aux_minutes_saved", "solar_kwh_gained", "savings", "needs_aux", "status")} | {
            "chosen_solar_kwh": ((z.get("cost_plan") or {}).get("chosen") or {}).get("solar_kwh"),
            "chosen_grid_kwh": ((z.get("cost_plan") or {}).get("chosen") or {}).get("grid_kwh"),
            "baseline_grid_kwh": ((z.get("cost_plan") or {}).get("baseline") or {}).get("grid_kwh"),
            "chosen_aux_minutes": ((z.get("cost_plan") or {}).get("chosen") or {}).get("aux_minutes"),
            "baseline_aux_minutes": ((z.get("cost_plan") or {}).get("baseline") or {}).get("aux_minutes"),
        },
    ),
    ThermalSensorDescription(
        key="setpoint_offset", translation_key="setpoint_offset",
        native_unit_of_measurement="°F", state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        value=lambda z: z.get("sp_offset"),
        attrs=lambda z: z.get("sp_offset_info") or {},
    ),
    ThermalSensorDescription(
        key="wall_temperature", translation_key="wall_temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.FAHRENHEIT,
        state_class=SensorStateClass.MEASUREMENT, suggested_display_precision=1,
        value=lambda z: _r(z.get("wall_temp")),
        attrs=lambda z: z.get("wall") or {},
    ),
    ThermalSensorDescription(
        key="precool_start", translation_key="precool_start",
        device_class=SensorDeviceClass.TIMESTAMP,
        value=lambda z: _ts((z.get("precool") or {}).get("start_at")),
        attrs=lambda z: {k: v for k, v in (z.get("precool") or {}).items() if k != "start_at"},
    ),
    ThermalSensorDescription(
        key="heat_capacity", translation_key="heat_capacity",
        native_unit_of_measurement="MJ/K", state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0, entity_category=EntityCategory.DIAGNOSTIC,
        value=lambda z: (z.get("physics") or {}).get("heat_capacity_mj_k"),
        attrs=lambda z: z.get("physics") or {},
    ),
    ThermalSensorDescription(
        key="envelope_ua", translation_key="envelope_ua",
        native_unit_of_measurement="W/K", state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0, entity_category=EntityCategory.DIAGNOSTIC,
        value=lambda z: (z.get("physics") or {}).get("ua_w_k"),
        attrs=lambda z: {k: v for k, v in (z.get("physics") or {}).items()
                         if k in ("basis", "ua_btu_h_f", "geometry_ua_w_k", "heat_capacity_kwh_f", "equipment")},
    ),
    ThermalSensorDescription(
        key="model_rmse", translation_key="model_rmse",
        native_unit_of_measurement=UnitOfTemperature.FAHRENHEIT,
        state_class=SensorStateClass.MEASUREMENT, suggested_display_precision=2,
        entity_category=EntityCategory.DIAGNOSTIC,
        value=lambda z: _r(z.get("rmse_1h"), 3),
        attrs=lambda z: {
            "updates": z.get("updates"),
            "rejected": z.get("rejected"),
            "samples": z.get("samples"),
            "params": z.get("params"),
            "param_history": z.get("param_history"),
        },
    ),
)


HEATING_ONLY = {"heat_rate"}     # not created for a cooling-only house
PRECOOL_ONLY = {"precool_start"}  # only for zones with comfort blocks
WALL_ONLY = {"wall_temperature"}  # only for zones with a wall node
OFFSET_ONLY = {"setpoint_offset"}  # only for IR-controlled (commanded) zones
GEOMETRY_ONLY = {"heat_capacity", "envelope_ua"}  # only for zones with measured geometry (v0.10)


async def async_setup_entry(
    hass: HomeAssistant, entry, async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coord: ThermalCoordinator = entry.runtime_data
    async_add_entities(
        [ThermalSensor(coord, zone[CONF_NAME], desc) for zone in coord.zones for desc in SENSORS
         if not (coord.cooling_only and desc.key in HEATING_ONLY)
         and not (desc.key in PRECOOL_ONLY and zone[CONF_NAME] not in coord.precool_zones)
         and not (desc.key in WALL_ONLY and coord.models[zone[CONF_NAME]].wall is None)
         and not (desc.key in OFFSET_ONLY and zone[CONF_NAME] not in coord.sp_offsets)
         and not (desc.key in GEOMETRY_ONLY and not zone.get("geometry"))]
        + ([ReturnHomeSensor(coord)] if coord.cfg.get(CONF_PEOPLE) else [])
    )


def house_device(coord: ThermalCoordinator) -> DeviceInfo:
    return DeviceInfo(
        identifiers={(DOMAIN, f"{coord.config_entry.entry_id}_house")},
        name=HOUSE_DEVICE_NAMES.get(coord.cfg.get(CONF_PROFILE), "Thermal model House"),
        manufacturer="hass-thermal-model",
        model="Return-home planner",
    )


def zone_device(coord: ThermalCoordinator, zone: str) -> DeviceInfo:
    return DeviceInfo(
        identifiers={(DOMAIN, f"{coord.config_entry.entry_id}_{zone}")},
        name=f"Thermal model {zone}",
        manufacturer="hass-thermal-model",
        model="Grey-box RC zone model",
    )


class ThermalSensor(CoordinatorEntity[ThermalCoordinator], SensorEntity):
    _attr_has_entity_name = True
    # Learned parameters change every 5 minutes; keep them out of the recorder.
    _unrecorded_attributes = frozenset({
        "params", "param_history", "samples", "path", "path_stage", "outdoor_path", "last", "running", "rooms", "candidates", "power_learned", "baseline", "chosen", "tariff",
    })
    entity_description: ThermalSensorDescription

    def __init__(self, coord: ThermalCoordinator, zone: str, desc: ThermalSensorDescription) -> None:
        super().__init__(coord)
        self.entity_description = desc
        self.zone = zone
        self._attr_unique_id = f"{coord.config_entry.entry_id}_{zone}_{desc.key}".lower()
        self._attr_device_info = zone_device(coord, zone)

    @property
    def _zone_data(self) -> dict[str, Any]:
        return (self.coordinator.data or {}).get(self.zone, {})

    @property
    def native_value(self) -> Any:
        return self.entity_description.value(self._zone_data)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if self.entity_description.attrs is None:
            return None
        return self.entity_description.attrs(self._zone_data)


class ReturnHomeSensor(CoordinatorEntity[ThermalCoordinator], SensorEntity):
    """When the first person is due home, and how the model knows."""

    _attr_has_entity_name = True
    _attr_translation_key = "return_home"
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _unrecorded_attributes = frozenset({"candidates", "flights", "detail"})

    def __init__(self, coord: ThermalCoordinator) -> None:
        super().__init__(coord)
        self._attr_unique_id = f"{coord.config_entry.entry_id}_return_home"
        self._attr_device_info = house_device(coord)

    @property
    def _r(self) -> dict[str, Any]:
        return (self.coordinator.data or {}).get("_return", {})

    @property
    def native_value(self):
        return _ts(self._r.get("eta"))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        r = self._r
        return {k: r.get(k) for k in ("someone_home", "minutes", "who", "source", "detail",
                                      "candidates", "flights", "manual_flight")}
