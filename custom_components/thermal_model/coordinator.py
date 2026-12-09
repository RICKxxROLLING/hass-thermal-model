"""Sampling, learning and prediction loop for the Thermal Model integration.

Never calls a climate service. In shadow mode (the default) it only reads
states and publishes predictions. When Riley switches heating or cooling to
live, it takes over two existing decisions through the schedule's own helpers:
turning on `input_boolean.hvac_<floor>_recovering` and lifting/re-arming
`input_boolean.hvac_<floor>_away` for a return (see control.py).

A shadow-only entry (v0.11, the Figtree main house) can never write anything: every
service call goes through `_call`, which lets only read-only services through.
"""

from __future__ import annotations

import logging
import math
import time
from collections import deque
from datetime import datetime, timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from homeassistant.exceptions import HomeAssistantError, TemplateError
from homeassistant.helpers.template import Template

from .const import (
    BLOCKS, CONF_FORECAST, CONF_OPENINGS, CONF_SCHEDULE_KEY, FORECAST_REFRESH_MINUTES,
    NEXT_BLOCK, OLD_LEAD, OLD_OUTDOOR, OLD_RATE, OLD_RECOVERING, PATH_EVERY, PATH_MINUTES,
    SCHED_AUTO_BAND, SCHED_AWAY, SCHED_BLOCK, SCHED_HOLD, SCHED_MANUAL, SCHED_MAX_LEAD,
    SCHED_SETPOINT, SCORECARD_KEEP, SCORECARD_MAX_MINUTES, SCORECARD_MIN_GAP,
    BACKFILL_DAYS, BUFFER_MINUTES, CONF_BOUNDARY, CONF_CONTROL_CLIMATE,
    CONF_EQUIPMENT_CLIMATE, CONF_HISTORY_TEMPERATURE, CONF_HUMIDITY, CONF_IRRADIANCE,
    CONF_NAME, CONF_OUTDOOR_TEMP, CONF_SOLAR_PRIOR, CONF_TEMPERATURE, CONF_WIND,
    CONF_ZONES, DOMAIN, LEARN_EVERY_MINUTES, READY_MAX_RMSE, READY_MIN_MODE_SAMPLES, READY_MIN_UPDATES,
    SAMPLE_SECONDS, SAVE_EVERY_MINUTES, STORAGE_VERSION, WINDOW_MINUTES, ZONE_PRIORS,
)
from .const import (
    CALENDAR_LOOKAHEAD_HOURS, CALENDAR_REFRESH_MINUTES, CONF_AIRPORT_DRIVE, CONF_AIRPORTS,
    CONF_FLIGHT_CALENDARS, CONF_LANDING_BUFFER, CONF_PEOPLE, FR24_ADD, FR24_TRACK_WITHIN_HOURS,
    FR24_TRACKED, HUMIDITY_GUARD_RH, SCHED_AWAY_COOL, SCHED_AWAY_HEAT,
)
from .const import (
    CONF_CO2, CONF_EXPORT_RATE, CONF_HOUSE_LOAD, CONF_IMPORT_RATE, CONF_POWER, CONF_PV_FORECAST, CONF_ROOMS,
    COST_EXTRA_LOOKBACK, COST_STEP_MINUTES, SETBACK_RAISE, PARAM_HISTORY_DAYS, PARAM_SNAPSHOT_HOURS, PARAM_SNAPSHOT_KEYS, COST_TAIL_MINUTES, DEFAULT_IMPORT_RATE, ROOM_LAYOUT,
    AUX_MAX_OUTDOOR, AUX_OUTDOOR_WEATHER, CONF_AUX_MAX_OUTDOOR, CONF_AUX_OUTDOOR,
    PRIORITY_MIN_WRITE_MINUTES, PRIORITY_OFFSET,
)
from .const import (
    COMMANDED_FULL_GAP, CONF_AIRPORT_DRIVE_MINUTES, CONF_APPLIANCES_OFF, CONF_COOLING_ONLY,
    CONF_DOORS_CLOSED, CONF_SCORECARD_MIN_GAP, CONF_STAGE_SOURCE, CONF_WINDOW_MINUTES,
    STAGE_COMMANDED, profile_defaults, BACKUP_SUFFIX, SOURCE_MAX_AGE_MINUTES,
)
from .const import (
    CALIBRATION_MIN_HOLDS, CALIBRATION_MIN_INTERVAL_H, CALIBRATION_SETTLE_MINUTES, CALIBRATION_STEP_AT,
    CONF_CALIBRATION, CONF_COMFORT_BLOCKS, CONF_DOORS_SCHEDULE, CONF_OCCUPANCY, CONF_PRECOOL_TARGET, PRECOOL_LOOKAHEAD_HOURS,
    SCHEDULE_REFRESH_MINUTES,
)
from .precool import Target, block_intervals, decide, next_target
from .const import CONF_HISTORY_START, CONF_OUTDOOR_HUMIDITY, CONF_PLAN_AS_OCCUPIED, CONF_SHADOW_ONLY, CONF_WINDOWS
from .openings import WindowEstimator
from .const import CONF_EQUIPMENT, CONF_GEOMETRY, CONF_HEAT_SOURCES, CONF_WALL
from .model import HP_KNOTS
from . import geometry as geo
from .heat_sources import all_metered, zone_kw
from .setpoint_offset import OffsetLearner

WALL_RESET_GAP_H = 12      # longer than this without a reading: restart the wall at the room temperature
from .cost import BaseLoad, PowerModel, Tariff, choose_start, price_plan, pv_kw_at
from .control import (
    ZoneControlInput, in_control, mode_readiness, setback_raise, should_rearm_away, should_release_away,
    should_start_recovery,
)
from .eta import Eta, Flight, Person, apply_tracking, flights_from_events, haversine_km, house_eta, normalise_flight
from .forecast import Forecast, hour_of
from .model import IDX as _MODEL_IDX
from .model import Inputs, Setpoint, ZoneModel, joint_simulate, joint_time_to, thermostat_path


# The only services a shadow-only entry may call: they read and change nothing.
READ_ONLY_SERVICES = frozenset({("weather", "get_forecasts"), ("schedule", "get_schedule"),
                                ("calendar", "get_events")})


def occupancy_on(eid: str | dict, st: State | None) -> bool:
    """One occupancy source: person/device_tracker home, a {"entity", "states"} match, else "on"."""
    if st is None:
        return False
    if isinstance(eid, dict):
        return st.state in (eid.get("states") or [])
    if eid.split(".")[0] in ("person", "device_tracker"):
        return st.state == "home"
    return st.state == "on"


def model_idx(name: str) -> int:
    return _MODEL_IDX[name]
from .calibration import recovery_factor, scale, walk_forward
from .scorecard import Scorecard, old_linear_minutes
from .rooms import (
    ROLE_COMFORT, OCCUPIED_RECENT_MIN, Room, RoomOffsets, RoomReading, comfort_temperature,
    room_weights, setpoint_shift,
)
from .solar import facade_irradiance, sun_position
from .windows import Sample, build_window, replay_error

_LOGGER = logging.getLogger(__name__)


def _num(value: Any) -> float | None:
    if value is None or value in (STATE_UNAVAILABLE, STATE_UNKNOWN, ""):
        return None
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def parse_equipment(running: str | None) -> tuple[float, float, float]:
    """(heat_pump, aux, cool) from ecobee's equipmentRunning string."""
    s = (running or "").lower()
    hp = 1.0 if "heatpump" in s else 0.0
    aux = 1.0 if "auxheat" in s else 0.0
    cool = 1.0 if "compcool" in s else 0.0
    return hp, aux, cool


def stage_from_states(equip: State | None, control: State | None) -> tuple[float, float, float, bool]:
    """HVAC stage and whether aux status is actually known."""
    if equip is not None and equip.state not in (STATE_UNAVAILABLE, STATE_UNKNOWN):
        running = equip.attributes.get("equipment_running")
        if running is not None:
            hp, aux, cool = parse_equipment(running)
            return hp, aux, cool, True
    if control is not None:
        action = control.attributes.get("hvac_action")
        if action == "heating":
            return 1.0, 0.0, 0.0, False
        if action == "cooling":
            return 0.0, 0.0, 1.0, True
    return 0.0, 0.0, 0.0, True


def commanded_stage(control: State | None, tin: float | None,
                    offset: float = 0.0) -> tuple[float, bool, bool]:
    """(cool effort, equipment active, effort known) for an IR-controlled unit.

    The unit (e.g. via a Cielo bridge) reports only what it was told: mode and
    setpoint. In cool mode at least COMMANDED_FULL_GAP above the setpoint an
    inverter runs flat out; at or just around the setpoint it throttles to an
    unknown level, so those minutes are marked unknown and kept out of learning.
    Below the setpoint, or off / fan only, it isn't cooling.

    `offset` is the learned gap between the room reading and the unit's own
    thermostat (room plateau ≈ setpoint + offset), so the comparison is made
    against where the room actually settles.
    """
    if control is None or control.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
        return 0.0, False, False
    mode = control.state
    if mode in ("off", "fan_only"):
        return 0.0, False, True
    if mode != "cool":
        return 0.0, False, False          # dry / heat / auto: effort unknown
    sp = _num(control.attributes.get("temperature"))
    if sp is None or tin is None:
        return 0.0, False, False
    sp += offset
    if tin >= sp + COMMANDED_FULL_GAP:
        return 1.0, True, True
    if tin <= sp - COMMANDED_FULL_GAP:
        return 0.0, False, True
    return 0.0, tin > sp, False


def zone_stage(z: dict[str, Any], equip: State | None, control: State | None, tin: float | None,
               cooling_only: bool, offset: float = 0.0) -> tuple[float, float, float, bool, bool | None, bool]:
    """(hp, aux, cool, aux_known, active, effort_known) for one zone.

    `active` is None for equipment-reporting zones: the scorecard then reads the
    stage itself, exactly as before v0.7.
    """
    if z.get(CONF_STAGE_SOURCE) == STAGE_COMMANDED:
        cool, active, known = commanded_stage(control, tin, offset)
        return 0.0, 0.0, cool, True, active, known
    hp, aux, cool, aux_known = stage_from_states(equip, control)
    if cooling_only:
        hp = aux = 0.0
    return hp, aux, cool, aux_known, None, True


def stage_name(hp: float, aux: float, cool: float) -> str:
    if cool > 0.5:
        return "cooling"
    if hp > 0.5 and aux > 0.5:
        return "heat_pump_aux"
    if hp > 0.5:
        return "heat_pump"
    if aux > 0.5:
        return "aux_only"
    return "idle"


class ThermalCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Owns the zone models, the sample buffers and the published outputs."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        super().__init__(
            hass, _LOGGER, name=DOMAIN, config_entry=entry,
            update_interval=timedelta(seconds=SAMPLE_SECONDS),
        )
        self.cfg = {**entry.data, **entry.options}
        # Entries created before v0.7 have no profile key: they are Beach.
        self.defaults = profile_defaults(self.cfg)
        # Entries created before v0.2 have no forecast key; give them the profile default.
        self.cfg.setdefault(CONF_FORECAST, self.defaults[CONF_FORECAST])
        self.cfg.setdefault(CONF_OPENINGS, [])
        for key in (CONF_PEOPLE, CONF_AIRPORT_DRIVE, CONF_FLIGHT_CALENDARS, CONF_AIRPORTS, CONF_LANDING_BUFFER,
                    CONF_HOUSE_LOAD, CONF_PV_FORECAST, CONF_IMPORT_RATE, CONF_EXPORT_RATE, CONF_CO2):
            self.cfg.setdefault(key, self.defaults[key])
        self.cooling_only = bool(self.cfg.get(CONF_COOLING_ONLY))
        self.modes: tuple[str, ...] = ("cool",) if self.cooling_only else ("heat", "cool")
        # v0.11: shadow-only entries never get live-control switches and never write.
        self.shadow_only = bool(self.cfg.get(CONF_SHADOW_ONLY))
        self.live_modes: tuple[str, ...] = () if self.shadow_only else self.modes
        self.plan_as_occupied = self.shadow_only and bool(self.cfg.get(CONF_PLAN_AS_OCCUPIED))
        self.blocked_writes: list[dict[str, Any]] = []
        self.window_minutes = int(self.cfg.get(CONF_WINDOW_MINUTES) or WINDOW_MINUTES)
        self.weather_sources: dict[str, str | None] = {}   # input → entity actually used
        self.zones: list[dict[str, Any]] = [dict(z) for z in self.cfg[CONF_ZONES]]
        defaults = {d[CONF_NAME]: d for d in self.defaults[CONF_ZONES]}
        for z in self.zones:
            z.setdefault(CONF_ROOMS, (defaults.get(z[CONF_NAME]) or {}).get(CONF_ROOMS, []))
            z.setdefault(CONF_POWER, (defaults.get(z[CONF_NAME]) or {}).get(CONF_POWER))
            # v0.8: entries made earlier pick up their profile's comfort blocks and pre-cool helper.
            for key in (CONF_COMFORT_BLOCKS, CONF_PRECOOL_TARGET, CONF_WALL, CONF_CALIBRATION,
                        CONF_GEOMETRY, CONF_HEAT_SOURCES, CONF_EQUIPMENT, CONF_WINDOWS, CONF_HISTORY_START):
                z.setdefault(key, (defaults.get(z[CONF_NAME]) or {}).get(key))
        self.cfg.setdefault(CONF_OCCUPANCY, self.defaults.get(CONF_OCCUPANCY))
        self.cfg.setdefault(CONF_DOORS_SCHEDULE, self.defaults.get(CONF_DOORS_SCHEDULE))
        self.precool_zones = [z[CONF_NAME] for z in self.zones if z.get(CONF_COMFORT_BLOCKS)]
        self.schedules: dict[str, dict] = {}          # schedule entity → weekly config
        self._schedules_at = 0.0
        self.precool_active: dict[str, dict[str, float]] = {}   # zone → {"since", "at", "setpoint"}
        # v0.9.3: room-sensor recalibrations — readings before `until` get `delta` added (history replay)
        self.reading_corrections: dict[str, list[dict[str, float]]] = {}
        self.rooms: dict[str, list[Room]] = {
            z[CONF_NAME]: [Room.from_dict(r) for r in z[CONF_ROOMS]] for z in self.zones
        }
        self.room_offsets: dict[str, RoomOffsets] = {z[CONF_NAME]: RoomOffsets() for z in self.zones}
        self.room_last_seen: dict[str, float] = {}
        self.power: dict[str, PowerModel] = {z[CONF_NAME]: PowerModel() for z in self.zones}
        self.base_load = BaseLoad()
        self.pv_hourly: list[tuple[float, float]] = []
        self.tariff = Tariff(DEFAULT_IMPORT_RATE, DEFAULT_IMPORT_RATE)
        self.live: dict[str, bool] = {"heat": False, "cool": False}
        self.released_away: dict[str, float] = {}     # zone → ETA epoch the model lifted away for
        self.control_log: list[dict[str, Any]] = []
        self._run_start: dict[str, tuple[float, float | None]] = {}
        self.room_toggles: dict[str, bool] = {}       # room name → marked in use (bedroom switches)
        self._offset_written: dict[str, float] = {}
        self._src_mem: dict[str, list[bool]] = {}    # v0.10: heat-source on/off (hysteresis)
        self.gain_excited: dict[str, float] = {}     # v0.10.2: minutes with a heat source above 0.5 kW
        self.fixes: list[str] = []                   # one-time data fixes already applied
        self.models: dict[str, ZoneModel] = {}
        for z in self.zones:
            prior = dict(ZONE_PRIORS.get(z[CONF_NAME], {}))
            geom = z.get(CONF_GEOMETRY)
            # v0.10: measured glass replaces the hand-set solar weights
            solar = geo.solar_prior(geom) if geom else (z.get(CONF_SOLAR_PRIOR) or {})
            for face, w in solar.items():
                prior[f"solar_{face}"] = (float(w), 0.2 if face == "n" else 1.0)
            if geom and z.get(CONF_HEAT_SOURCES) and geo.appliance_prior(geom):
                prior["appliance"] = geo.appliance_prior(geom)    # °F/h per kW = 1 / heat capacity
            extras = tuple(f for f, used in (("coupling_closed", bool(self.cfg.get(CONF_DOORS_CLOSED))),
                                             ("appliance", bool(z.get(CONF_APPLIANCES_OFF) or z.get(CONF_HEAT_SOURCES))),
                                             ("mass", bool(z.get(CONF_WALL)))) if used)
            wall = z.get(CONF_WALL)
            self.models[z[CONF_NAME]] = ZoneModel(
                prior=prior, extras=extras,
                wall=(float(wall["tau_in"]), float(wall["tau_out"])) if wall else None)
        # v0.9: hidden wall temperature per zone with a wall node, and when it was last stepped
        self.walls: dict[str, float | None] = {z[CONF_NAME]: None for z in self.zones}
        # v0.9.1: room reading vs the unit's own thermostat, learned from holds (IR-controlled zones)
        self.sp_offsets: dict[str, OffsetLearner] = {
            z[CONF_NAME]: OffsetLearner() for z in self.zones if z.get(CONF_STAGE_SOURCE) == STAGE_COMMANDED}
        # v0.9.5: room-sensor auto-calibration (zones with a calibration entity and an offset learner)
        self.cal_zones = [z[CONF_NAME] for z in self.zones
                          if z.get(CONF_CALIBRATION) and z[CONF_NAME] in self.sp_offsets and not self.shadow_only]
        # v0.11: estimated window state for zones without window sensors
        self.windows: dict[str, WindowEstimator] = {
            z[CONF_NAME]: WindowEstimator.from_config(z[CONF_WINDOWS]) for z in self.zones if z.get(CONF_WINDOWS)}
        self.history_start: dict[str, float] = {}
        for z in self.zones:
            hs = dt_util.parse_datetime(str(z[CONF_HISTORY_START])) if z.get(CONF_HISTORY_START) else None
            if hs is not None:
                self.history_start[z[CONF_NAME]] = hs.timestamp()
        self.autocal: dict[str, bool] = {n: True for n in self.cal_zones}
        self.cal: dict[str, dict[str, Any]] = {n: {} for n in self.cal_zones}  # known, pending, last_change, count_at
        self._walls_at: dict[str, float] = {}
        self.buffers: dict[str, deque[Sample]] = {
            z[CONF_NAME]: deque(maxlen=BUFFER_MINUTES + 10) for z in self.zones
        }
        self.store: Store = Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}")
        self.backfilled_at: str | None = None
        self.backfill_running = False
        self.backfill_summary: dict[str, Any] = {}
        self._tick = 0
        self._last_save = time.monotonic()
        self._outputs_dirty = True
        self.forecast_raw: list[dict] | None = None
        self._forecast_at = 0.0
        self._last_ghi: float | None = None
        self.schedule: dict[str, Any] = {}
        self._cal: dict[str, dict[str, dict[str, Any]]] = {}
        # Snapshots of the learned curves (heat pump / aux / cooling knots) for the
        # dashboard's ghost trail: replayed from recorder history once, then live.
        self.param_history: dict[str, list[dict[str, Any]]] = {z[CONF_NAME]: [] for z in self.zones}
        self.param_history_rebuilt = False
        self.scorecard = Scorecard(keep=SCORECARD_KEEP,
                                   min_gap=float(self.cfg.get(CONF_SCORECARD_MIN_GAP) or SCORECARD_MIN_GAP),
                                   max_minutes=SCORECARD_MAX_MINUTES)
        self.manual_flight: dict[str, Any] = {"number": None, "scheduled": None}
        self.calendar_flights: list[Flight] = []
        self._calendar_at = 0.0
        self._fr24_requested: dict[str, float] = {}
        self.eta: Eta = Eta()
        self.flights: list[Flight] = []

    # ---------------- persistence ----------------

    async def async_load(self) -> None:
        data = await self.store.async_load() or {}
        for name, mdata in (data.get("models") or {}).items():
            if name in self.models:
                self.models[name].load_dict(mdata)
        for name, model in self.models.items():
            if model.wall is not None and model.seed_unused("mass"):
                _LOGGER.info("%s: heat soak turned on, starting at %.2f /h", name, model.theta[model_idx("mass")])
            if "appliance" in model.extras and model.seed_unused("appliance"):
                _LOGGER.info("%s: heat sources turned on, starting at %.2f °F/h per kW",
                             name, model.theta[model_idx("appliance")])
        self.gain_excited = {n: float(v) for n, v in (data.get("gain_excited") or {}).items()}
        self.fixes = list(data.get("fixes") or [])
        if "v0.10.2-heat-source-reset" not in self.fixes:
            # v0.10.0's first replay read the River 3 (no history yet) as 0 W while the PC ran,
            # and a constant input taught the heat-source term nothing real: start it again.
            for z in self.zones:
                m = self.models.get(z[CONF_NAME])
                if m is not None and z.get(CONF_HEAT_SOURCES) and "appliance" in m.extras:
                    m.reset_feature("appliance")
                    self.gain_excited[z[CONF_NAME]] = 0.0
                    _LOGGER.info("%s: heat-source term restarted at %.2f °F/h per kW",
                                 z[CONF_NAME], m.theta[model_idx("appliance")])
            self.fixes.append("v0.10.2-heat-source-reset")
        self.backfilled_at = data.get("backfilled_at")
        self.backfill_summary = data.get("backfill_summary", {})
        self.scorecard.load_dict(data.get("scorecard"))
        self.manual_flight = data.get("manual_flight") or self.manual_flight
        for name, od in (data.get("room_offsets") or {}).items():
            if name in self.room_offsets:
                self.room_offsets[name].load_dict(od)
        self.room_last_seen = dict(data.get("room_last_seen") or {})
        for name, pd in (data.get("power") or {}).items():
            if name in self.power:
                self.power[name].load_dict(pd)
        self.base_load.load_dict(data.get("base_load"))
        self.live.update({k: bool(v) for k, v in (data.get("live") or {}).items() if k in self.live})
        if self.shadow_only:
            self.live = {"heat": False, "cool": False}
        for n, wd in (data.get("windows") or {}).items():
            if n in self.windows:
                self.windows[n].load_dict(wd)
        self.released_away = dict(data.get("released_away") or {})
        self.control_log = list(data.get("control_log") or [])[-20:]
        self.room_toggles = {k: bool(v) for k, v in (data.get("room_toggles") or {}).items()}
        self.precool_active = {k: dict(v) for k, v in (data.get("precool_active") or {}).items()
                               if isinstance(v, dict)}
        for n, on in (data.get("autocal") or {}).items():
            if n in self.autocal:
                self.autocal[n] = bool(on)
        for n, c in (data.get("cal") or {}).items():
            if n in self.cal and isinstance(c, dict):
                self.cal[n] = dict(c)
        self.reading_corrections = {n: [dict(c) for c in v] for n, v in (data.get("reading_corrections") or {}).items()
                                    if isinstance(v, list)}
        for name, od in (data.get("sp_offsets") or {}).items():
            if name in self.sp_offsets:
                self.sp_offsets[name].load_dict(od)
        for name, w in (data.get("walls") or {}).items():
            if name in self.walls and isinstance(w, list) and len(w) == 2:
                self.walls[name], self._walls_at[name] = float(w[0]), float(w[1])
        self.room_layout = data.get("room_layout")
        for name, snaps in (data.get("param_history") or {}).items():
            if name in self.param_history:
                self.param_history[name] = list(snaps)
        self.param_history_rebuilt = bool(data.get("param_history_rebuilt"))
        if self.room_layout != ROOM_LAYOUT:
            self.reset_room_offsets(None, f"sensor layout {ROOM_LAYOUT}: rooms moved, offsets relearning")
            self.room_layout = ROOM_LAYOUT

    def _store_data(self) -> dict[str, Any]:
        return {
            "models": {n: m.to_dict() for n, m in self.models.items()},
            "gain_excited": self.gain_excited,
            "fixes": self.fixes,
            "backfilled_at": self.backfilled_at,
            "backfill_summary": self.backfill_summary,
            "scorecard": self.scorecard.to_dict(),
            "manual_flight": self.manual_flight,
            "room_offsets": {n: o.to_dict() for n, o in self.room_offsets.items()},
            "room_last_seen": self.room_last_seen,
            "power": {n: p.to_dict() for n, p in self.power.items()},
            "base_load": self.base_load.to_dict(),
            "live": self.live,
            "released_away": self.released_away,
            "control_log": self.control_log[-20:],
            "room_toggles": self.room_toggles,
            "room_layout": getattr(self, "room_layout", ROOM_LAYOUT),
            "precool_active": self.precool_active,
            "sp_offsets": {n: o.to_dict() for n, o in self.sp_offsets.items()},
            "reading_corrections": self.reading_corrections,
            "autocal": self.autocal,
            "cal": self.cal,
            "walls": {n: [w, self._walls_at[n]] for n, w in self.walls.items()
                      if w is not None and n in self._walls_at},
            "param_history": self.param_history,
            "param_history_rebuilt": self.param_history_rebuilt,
            "windows": {n: w.to_dict() for n, w in self.windows.items()},
        }

    async def async_save(self) -> None:
        await self.store.async_save(self._store_data())
        self._last_save = time.monotonic()

    def _calibration_watch(self, z: dict[str, Any], now: float) -> None:
        """Notice offset changes on the room sensor (ours or by hand) and recalibrate once the
        first reading on the new scale has arrived."""
        name = z[CONF_NAME]
        c = self.cal.get(name)
        if c is None:
            return
        st = self._state(z.get(CONF_CALIBRATION))
        cur = _num(st.state) if st is not None else None
        if cur is not None:
            known = c.get("known")
            if known is None:
                c["known"] = cur
            elif cur != known:
                pend = c.get("pending")
                delta = cur - known + (pend["delta"] if pend else 0.0)
                c["pending"] = {"delta": delta, "since": now}
                c["known"] = cur
                c["last_change"] = now
                self._log("calibration", name, f"room sensor offset {known:+g} → {cur:+g} °F")
        pend = c.get("pending")
        if not pend:
            return
        ctl = self._state(z.get(CONF_CONTROL_CLIMATE)) or self._state(z.get(CONF_EQUIPMENT_CLIMATE))
        upd = ctl.last_updated.timestamp() if ctl is not None else 0.0
        if upd > pend["since"] + 5 or now - pend["since"] > CALIBRATION_SETTLE_MINUTES * 60:
            at = upd if upd > pend["since"] + 5 else now
            c.pop("pending", None)
            if pend["delta"]:
                self.sensor_recalibrated(name, pend["delta"], at)
                lr = self.sp_offsets.get(name)
                c["count_at"] = lr.count if lr is not None else 0

    async def _calibration_step(self) -> None:
        """Move each room sensor's offset 1 °F toward where its unit's own thermostat reads."""
        now = dt_util.utcnow().timestamp()
        for z in self.zones:
            name = z[CONF_NAME]
            c, lr = self.cal.get(name), self.sp_offsets.get(name)
            if c is None or lr is None or not self.autocal.get(name) or c.get("pending"):
                continue
            if lr.count - int(c.get("count_at", 0)) < CALIBRATION_MIN_HOLDS:
                continue
            if now - float(c.get("last_change", 0)) < CALIBRATION_MIN_INTERVAL_H * 3600:
                continue
            gap = lr.offset          # room plateau − setpoint, on the current scale
            if abs(gap) < CALIBRATION_STEP_AT:
                continue
            eid = z.get(CONF_CALIBRATION)
            st = self._state(eid)
            cur = _num(st.state) if st is not None else None
            if cur is None:
                continue
            lo, hi = _num(st.attributes.get("min")), _num(st.attributes.get("max"))
            new = cur - (1.0 if gap > 0 else -1.0)
            if (lo is not None and new < lo) or (hi is not None and new > hi):
                continue
            try:
                await self._call("number", "set_value", {"entity_id": eid, "value": new},
                                                    blocking=True)
            except HomeAssistantError as err:
                _LOGGER.warning("thermal_model calibration of %s failed: %s", name, err)
                continue
            c["last_change"] = now
            self._log("calibration", name, f"room reads {gap:+.1f} °F vs its unit's thermostat: "
                                           f"offset {cur:+g} → {new:+g} °F")

    async def async_set_autocal(self, name: str, on: bool) -> None:
        self.autocal[name] = on
        await self.async_save()
        await self.async_request_refresh()

    def _corrected(self, name: str, t: float, tin: float | None) -> float | None:
        """A historical room reading on today's sensor scale (after any recalibration)."""
        if tin is None:
            return None
        return tin + sum(c["delta"] for c in self.reading_corrections.get(name, ()) if t < c["until"])

    def sensor_recalibrated(self, name: str, delta: float, at: float) -> dict[str, Any]:
        """The zone's room sensor was recalibrated at `at`: readings before it were off by -delta.

        Records the correction for history replays and moves everything learned on the old
        scale onto the new one: buffered samples, the hidden wall temperature, the room-vs-unit
        offset and any recovery being scored.
        """
        self.reading_corrections.setdefault(name, []).append({"until": at, "delta": delta})
        moved = 0
        for s in self.buffers.get(name, ()):
            if s.t < at and s.tin is not None:
                s.tin += delta
                if s.twall is not None:
                    s.twall += delta
                moved += 1
        if self.walls.get(name) is not None:
            self.walls[name] += delta
        lr = self.sp_offsets.get(name)
        if lr is not None:
            lr.shift(delta)
        rec = self.scorecard.active.get(name)
        if rec is not None and rec.t0 < at:
            rec.tin0 += delta
        self._outputs_dirty = True
        return {"zone": name, "delta": delta, "at": at, "samples_moved": moved,
                "wall": self.walls.get(name), "offset": lr.offset if lr is not None else None}

    def reset_zone(self, name: str) -> None:
        old = self.models[name]
        self.models[name] = ZoneModel(prior=old.prior, forgetting=old.lam, extras=old.extras, wall=old.wall)
        self._outputs_dirty = True

    # ---------------- sampling ----------------

    def _state(self, entity_id: str | None) -> State | None:
        return self.hass.states.get(entity_id) if entity_id else None

    def _value(self, entity_id: str | None) -> float | None:
        st = self._state(entity_id)
        return _num(st.state) if st else None

    def _zone_tin(self, z: dict[str, Any]) -> float | None:
        if z.get(CONF_TEMPERATURE):
            return self._value(z[CONF_TEMPERATURE])
        for key in (CONF_EQUIPMENT_CLIMATE, CONF_CONTROL_CLIMATE):
            st = self._state(z.get(key))
            if st is not None and st.state not in (STATE_UNAVAILABLE, STATE_UNKNOWN):
                v = _num(st.attributes.get("current_temperature"))
                if v is not None:
                    return v
        return None

    @staticmethod
    def _step_wall(model: ZoneModel, wall: float | None, at: float | None, t: float,
                   tin: float | None, tout: float | None) -> tuple[float | None, float | None]:
        """Advance a zone's hidden wall temperature to time t. Returns (wall, stepped-at)."""
        if model.wall is None:
            return None, None
        if tin is None or tout is None:
            return wall, at
        if wall is None or at is None or t - at > WALL_RESET_GAP_H * 3600 or t < at:
            return tin, t
        return model.next_wall(wall, tin, tout, (t - at) / 60.0), t

    def _offset(self, name: str, ctl: State | None, tin: float | None, t: float,
                learners: dict[str, OffsetLearner] | None = None) -> float:
        """Feed the zone's offset learner and return the offset to use now."""
        learner = (learners if learners is not None else self.sp_offsets).get(name)
        if learner is None:
            return 0.0
        if ctl is not None and ctl.state not in (STATE_UNAVAILABLE, STATE_UNKNOWN):
            learner.observe(t, ctl.state, _num(ctl.attributes.get("temperature")), tin)
        return learner.value

    def _sample_now(self) -> dict[str, Sample]:
        now = dt_util.utcnow()
        local = dt_util.as_local(now)
        hour = local.hour + local.minute / 60
        tout = self._weather(CONF_OUTDOOR_TEMP)
        wind = self._weather(CONF_WIND) or 0.0
        ghi = self._weather(CONF_IRRADIANCE) or 0.0
        self._last_ghi = ghi
        az, el = sun_position(now, self.hass.config.latitude, self.hass.config.longitude)
        solar = facade_irradiance(ghi, az, el)
        tins = {z[CONF_NAME]: self._zone_tin(z) for z in self.zones}
        opened = any(
            (st := self._state(e)) is not None and st.state == "on"
            for e in (self.cfg.get(CONF_OPENINGS) or [])
        )
        door = self._door(self._state(self.cfg.get(CONF_DOORS_CLOSED)))
        rh_out = self._weather(CONF_OUTDOOR_HUMIDITY) if self.windows else None
        out: dict[str, Sample] = {}
        for z in self.zones:
            name = z[CONF_NAME]
            self._calibration_watch(z, now.timestamp())
            w, at = self._step_wall(self.models[name], self.walls.get(name), self._walls_at.get(name),
                                    now.timestamp(), tins[name], tout)
            self.walls[name] = w
            if at is not None:
                self._walls_at[name] = at
            ctl = self._state(z.get(CONF_CONTROL_CLIMATE))
            hp, aux, cool, aux_known, active, known = zone_stage(
                z, self._state(z.get(CONF_EQUIPMENT_CLIMATE)), ctl,
                tins[name], self.cooling_only, self._offset(name, ctl, tins[name], now.timestamp()),
            )
            others = [v for n, v in tins.items() if n != name and v is not None]
            rh = self._value(z.get(CONF_HUMIDITY))
            win_open = self._window_open(name, z, self.windows.get(name), now.timestamp(), hour, ctl,
                                         tins[name], tout, rh, rh_out, self._state)
            out[name] = Sample(
                t=now.timestamp(), tin=tins[name], tout=tout, wind=wind,
                tother=sum(others) / len(others) if others else None,
                tbound=self._value(z.get(CONF_BOUNDARY)),
                solar=solar, hp=hp, aux=aux, cool=cool,
                rh=rh, hour=hour, aux_known=aux_known,
                excluded=opened or not known or win_open,
                door=door, appliance=self._gain_input(z, self._state, self._src_mem),
                active=active, twall=w,
            )
        return out

    @staticmethod
    def _window_open(name: str, z: dict[str, Any], est: WindowEstimator | None, t: float, hour: float,
                     ctl: State | None, tin: float | None, tout: float | None, rh: float | None,
                     rh_out: float | None, get_state) -> bool:
        """Step the zone's window estimate (v0.11). False for zones without one."""
        if est is None:
            return False
        unit_off = None
        if ctl is not None and ctl.state not in (STATE_UNAVAILABLE, STATE_UNKNOWN):
            unit_off = ctl.state == "off"
        ov = get_state((z.get(CONF_WINDOWS) or {}).get("override"))
        return est.update(t, hour, unit_off, tin, tout, rh, rh_out, override=ov is not None and ov.state == "on")

    def _weather(self, key: str) -> float | None:
        """A weather input from its primary entity, or its backup when the primary is out.

        With no backup configured this is exactly the primary's value (the Beach behaviour).
        """
        primary, backup = self.cfg.get(key), self.cfg.get(key + BACKUP_SUFFIX)
        st = self._state(primary)
        v = _num(st.state) if st is not None else None
        if not backup:
            self.weather_sources[key] = primary if v is not None else None
            return v
        if v is not None:
            seen = st.last_reported or st.last_updated
            if (dt_util.utcnow() - seen).total_seconds() <= SOURCE_MAX_AGE_MINUTES * 60:
                self.weather_sources[key] = primary
                return v
        b = self._value(backup)
        self.weather_sources[key] = backup if b is not None else None
        return b

    @staticmethod
    def _door(st: State | None) -> float:
        """1.0 = interior doors open. Without a doors-closed entity they always count as open."""
        return 0.0 if st is not None and st.state == "on" else 1.0

    @staticmethod
    def _appliance(st: State | None) -> float:
        """1.0 while the zone's switchable appliances run (their "appliances off" entity is off)."""
        return 1.0 if st is not None and st.state == "off" else 0.0

    @staticmethod
    def _physics(z: dict[str, Any], model: ZoneModel, s: Sample, excited_min: float = 0.0) -> dict[str, Any]:
        """Effective heat capacity and UA (v0.10.2).

        Watts need a known heat input. In order of trust:
        1. the heat pump: rated capacity at each outdoor-temperature knot ÷ the learned
           °F/h at that knot (each run is a known 7–10 kW);
        2. the aux strip, when it has run enough: its rated kW ÷ the learned aux °F/h;
        3. metered heat sources, only after ≥10 h with one above 0.5 kW;
        else the geometry estimate. A learned value more than 3× from the geometry
        estimate is shown in the attributes but not used.
        """
        geom = z[CONF_GEOMETRY]
        eq = z.get(CONF_EQUIPMENT) or {}
        sources = z.get(CONF_HEAT_SOURCES) or []
        c_geo, ua_geo = geo.heat_capacity_estimate(geom), geo.ua_estimate(geom)
        env = model.theta[model_idx("envelope")]
        knots = [(k, model.theta[model_idx(f"hp_{int(k)}")], model.learned_fraction(f"hp_{int(k)}")) for k in HP_KNOTS]
        c_hp, used = geo.capacity_from_heat_pump(knots, eq) if eq else (None, [])
        aux_frac = model.learned_fraction("aux")
        aux_rate = model.theta[model_idx("aux")]
        c_aux = eq["aux_kw"] / aux_rate if eq.get("aux_kw") and aux_rate > 0.2 and aux_frac >= 0.5 else None
        i = model_idx("appliance")
        src_frac = model.learned_fraction("appliance")
        lp = geo.learned_physics(env, model.theta[i]) if sources else None
        c_src = lp[0] if lp and all_metered(sources) and src_frac >= 0.5 and excited_min >= geo.GAIN_EXCITED_MIN else None
        basis, c = "geometry estimate", c_geo
        for name, val in (("heat pump rating", c_hp), ("aux strip rating", c_aux), ("metered heat sources", c_src)):
            if geo.plausible(val, c_geo):
                basis, c = name, val
                break
        ua = env * c * geo.KW_PER_F_TO_W_PER_K if c else None
        r = lambda v, k: round(v * k, 1) if v else None
        return {
            "heat_capacity_mj_k": r(c, geo.KWH_PER_F_TO_MJ_PER_K),
            "ua_w_k": round(ua, 0) if ua else None,
            "basis": basis,
            "heat_capacity_kwh_f": round(c, 3) if c else None,
            "heat_capacity_btu_f": round(c * geo.BTU_PER_KWH) if c else None,
            "ua_btu_h_f": round(ua / geo.KW_PER_F_TO_W_PER_K * geo.BTU_PER_KWH, 0) if ua else None,
            "heat_pump_heat_capacity_mj_k": r(c_hp, geo.KWH_PER_F_TO_MJ_PER_K),
            "heat_pump_knots": used,
            "aux_heat_capacity_mj_k": r(c_aux, geo.KWH_PER_F_TO_MJ_PER_K),
            "heat_source_heat_capacity_mj_k": r(c_src, geo.KWH_PER_F_TO_MJ_PER_K),
            "geometry_heat_capacity_mj_k": r(c_geo, geo.KWH_PER_F_TO_MJ_PER_K),
            "geometry_ua_w_k": round(ua_geo, 0) if ua_geo else None,
            "rated_capacity_now_kw": round(geo.hp_capacity_kw(eq, s.tout), 2) if eq and s.tout is not None and geo.hp_capacity_kw(eq, s.tout) else None,
            "equipment": eq.get("name"),
            "gain_per_kw_f_h": round(model.theta[i], 3),
            "gain_learned_fraction": round(src_frac, 2),
            "gain_excited_hours": round(excited_min / 60, 1),
            "heat_sources_kw": s.appliance if sources else None,
            "heat_sources": [src.get("name") or src.get("entity") for src in sources],
            "floor_m2": geom.get("floor_m2"), "volume_m3": geom.get("volume_m3"),
            "effective_glass_m2": {f: round(v, 2) for f, v in geo.effective_glass(geom).items()},
            "roof_solar_glass_m2": {f: round(v, 2) for f, v in geo.roof_solar_area(geom).items()},
            "construction": {k: geom[k] for k in ("u_wall", "u_glass", "u_roof", "ach", "mass_factor", "roof_solar")
                             if geom.get(k) is not None} or None,
        }

    def _gain_input(self, z: dict[str, Any], get_state, mem: dict[str, list[bool]]) -> float:
        """The zone's `appliance` input: kW from its heat sources (v0.10), else the on/off flag."""
        sources = z.get(CONF_HEAT_SOURCES) or []
        if not sources:
            return self._appliance(get_state(z.get(CONF_APPLIANCES_OFF)))
        states = []
        for src in sources:
            st = get_state(src.get("entity"))
            states.append(st.state if st is not None else None)
        return zone_kw(sources, states, mem.setdefault(z[CONF_NAME], []))

    def _door_flip(self) -> tuple[int, float] | None:
        """(minutes from now, door value after) when the doors-closed entity is a schedule."""
        st = self._state(self.cfg.get(CONF_DOORS_CLOSED))
        nxt = st.attributes.get("next_event") if st is not None else None
        when = dt_util.parse_datetime(nxt) if isinstance(nxt, str) else nxt
        after = 1.0 - self._door(st)
        if not isinstance(when, datetime):
            # A template doors entity (e.g. "night schedule AND someone staying") has no
            # next_event: take the change from the schedule it follows.
            sch = self._state(self.cfg.get(CONF_DOORS_SCHEDULE))
            nxt = sch.attributes.get("next_event") if sch is not None else None
            when = dt_util.parse_datetime(nxt) if isinstance(nxt, str) else nxt
            if not isinstance(when, datetime):
                return None
            closes = sch.state == "off" and self._occupied()
            after = 0.0 if closes else 1.0
            if after == self._door(st):
                return None
        minutes = int((when - dt_util.utcnow()).total_seconds() // 60)
        return (minutes, after) if minutes >= 0 else None

    # ---------------- main loop ----------------

    async def _async_update_data(self) -> dict[str, Any]:
        samples = self._sample_now()
        prev = {n: (buf[-1] if buf else None) for n, buf in self.buffers.items()}
        for name, s in samples.items():
            self.buffers[name].append(s)
        self._tick += 1
        learn_tick = self._tick % LEARN_EVERY_MINUTES == 0
        if learn_tick and not self.backfill_running:
            for name, buf in self.buffers.items():
                model = self.models[name]
                w = build_window(list(buf), self.window_minutes)
                if w is not None and w.t_end > model.last_t:
                    model.update(w.tin, w.inputs, w.rate, w.weight)
                    model.last_t = w.t_end
                    if (w.inputs.appliance or 0.0) >= 0.5:
                        self.gain_excited[name] = self.gain_excited.get(name, 0.0) + LEARN_EVERY_MINUTES
                err = replay_error(model, list(buf), 60)
                if err is not None:
                    model.record_rmse(err)

        if learn_tick and not self.backfill_running:
            self._snapshot_params(time.time())
            if self.cal_zones:
                await self._calibration_step()
        new_recovery = self._observe_scorecard(samples, prev)
        self._learn_power(samples)

        if time.monotonic() - self._forecast_at > FORECAST_REFRESH_MINUTES * 60 or self.forecast_raw is None:
            await self._refresh_forecast()
        if time.monotonic() - self._calendar_at > CALENDAR_REFRESH_MINUTES * 60:
            await self._refresh_calendar_flights()
        if self.precool_zones and (time.monotonic() - self._schedules_at > SCHEDULE_REFRESH_MINUTES * 60
                                   or not self.schedules):
            await self._refresh_schedules()
        self.flights = self._current_flights()
        if not self.shadow_only:
            await self._request_fr24_tracking()
        self.eta = self._house_eta()

        no_sched = not self.schedule and self._tick <= 15   # block sensors may load after us
        if self.data is None or self._outputs_dirty or learn_tick or new_recovery or no_sched:
            self._outputs_dirty = False
            self.schedule = self._read_schedule()
            self._read_energy()
            outputs = await self.hass.async_add_executor_job(self._compute_outputs, samples, self.schedule)
            for z in self.zones:
                zo = outputs.get(z[CONF_NAME], {})
                self.scorecard.fill_new_prediction(
                    z[CONF_NAME], zo.get("time_to_target"), zo.get("time_to_target_p90"),
                    zo.get("time_to_target_raw"))
            scored = walk_forward(self.scorecard.events)
            for name in self.models:
                if name in outputs:
                    outputs[name]["scorecard"] = {**self.scorecard.stats(name, scored),
                                                  "correction": outputs[name].get("recovery_correction")}
        else:
            outputs = self.data
        outputs = dict(outputs)
        for name, pr in self._room_priority(samples, outputs).items():
            outputs[name] = {**outputs.get(name, {}), "priority": pr}
        await self._apply_control(samples, outputs)
        if self.precool_zones:
            await self._apply_precool(outputs)
        if time.monotonic() - self._last_save > SAVE_EVERY_MINUTES * 60:
            await self.async_save()
        return outputs

    # ---------------- aux lockout ----------------

    def _aux_available(self, samples: dict[str, Sample], fc: Forecast | None, minutes: int = 120) -> bool:
        """Aux strips can only run at or below the ecobee's aux max outdoor temperature."""
        if self.cooling_only:
            return False
        limit = float(self.cfg.get(CONF_AUX_MAX_OUTDOOR, AUX_MAX_OUTDOOR))
        st = self._state(self.cfg.get(CONF_AUX_OUTDOOR, AUX_OUTDOOR_WEATHER))
        ecobee_now = _num(st.attributes.get("temperature")) if st is not None else None
        local_now = next((s.tout for s in samples.values() if s.tout is not None), None)
        base = ecobee_now if ecobee_now is not None else local_now
        if base is None:
            return False
        temps = [base]
        if fc is not None:
            f0 = fc.at(0).get("tout")
            if f0 is not None:
                # the ecobee's own reading, moved by how much the forecast says it will change
                temps += [base + (t - f0) for m in range(30, minutes + 1, 30)
                          if (t := fc.at(m).get("tout")) is not None]
        return min(temps) <= limit

    # ---------------- energy (Phase 4) ----------------

    def _watts(self, entity_id: str | None) -> float | None:
        st = self._state(entity_id)
        v = _num(st.state) if st is not None else None
        if v is None:
            return None
        unit = str(st.attributes.get("unit_of_measurement") or "W")
        return v * 1000.0 if unit.lower() == "kw" else v

    def _learn_power(self, samples: dict[str, Sample]) -> None:
        hvac_w = 0.0
        for z in self.zones:
            s = samples.get(z[CONF_NAME])
            w = self._watts(z.get(CONF_POWER))
            if s is None or w is None:
                continue
            hvac_w += w
            stage = stage_name(s.hp, s.aux, s.cool)
            if stage == "aux_only":
                stage = "heat_pump_aux"
            if stage.startswith("heat_pump") and not s.aux_known:
                continue
            self.power[z[CONF_NAME]].update(stage, s.tout, w)
        house = self._watts(self.cfg.get(CONF_HOUSE_LOAD))
        if house is not None:
            self.base_load.update(dt_util.now().hour, max(0.0, (house - hvac_w) / 1000.0))

    def _read_energy(self) -> None:
        """Tariff and the hourly solar forecast, read in the event loop for the planner."""
        imp = self._value(self.cfg.get(CONF_IMPORT_RATE))
        exp = self._value(self.cfg.get(CONF_EXPORT_RATE))
        co2 = self._value(self.cfg.get(CONF_CO2))
        imp = imp if imp is not None else DEFAULT_IMPORT_RATE
        self.tariff = Tariff(imp, exp if exp is not None else imp, co2)
        hourly: list[tuple[float, float]] = []
        for eid in self.cfg.get(CONF_PV_FORECAST) or []:
            st = self._state(eid)
            for row in (st.attributes.get("detailedHourly") or []) if st is not None else []:
                start = row.get("period_start")
                if isinstance(start, str):
                    start = dt_util.parse_datetime(start)
                kw = _num(row.get("pv_estimate"))
                if start is not None and kw is not None:
                    hourly.append((start.timestamp(), kw))
        self.pv_hourly = sorted(hourly)

    def _current_setpoint(self, z: dict[str, Any], ctl: State | None, zs: dict[str, Any]) -> Setpoint:
        """What the control thermostat is holding now, for the predicted path.

        Houses with a schedule pass it in `zs`; without one (Figtree) it is read from
        the thermostat itself, so the path keeps the AC running instead of assuming
        it's off. IR-controlled zones hold where the room actually settles
        (setpoint + learned offset).
        """
        mode = ctl.state if ctl is not None else "off"
        cur_t, lo, hi = zs.get("cur_temp"), zs.get("cur_low"), zs.get("cur_high")
        if ctl is not None and not zs:
            cur_t = _num(ctl.attributes.get("temperature"))
            lo = _num(ctl.attributes.get("target_temp_low"))
            hi = _num(ctl.attributes.get("target_temp_high"))
        off = self.sp_offsets.get(z[CONF_NAME])
        if off is not None and mode == "cool" and cur_t is not None:
            cur_t += off.value
        return Setpoint(0, mode, low=cur_t if mode == "heat" else lo, high=cur_t if mode == "cool" else hi)

    def _plan_at(self, z: dict[str, Any], sched: dict[str, Any], start: int, aux: bool = False) -> list[Setpoint]:
        """Hold the current setpoint, then switch to the next block's target at `start`."""
        name = z[CONF_NAME]
        ctl = self._state(z.get(CONF_CONTROL_CLIMATE))
        mode = ctl.state if ctl is not None else "off"
        zs = (sched.get("zones") or {}).get(name, {})
        plans = [self._current_setpoint(z, ctl, zs)]
        c, band, start = zs.get("setpoint"), zs.get("band"), max(0, start)
        if mode == "heat" and c is not None:
            plans.append(Setpoint(start, "heat", low=c, aux=aux))
        elif mode == "cool" and c is not None:
            plans.append(Setpoint(start, "cool", high=c))
        elif mode == "heat_cool" and band is not None:
            plans.append(Setpoint(start, "heat_cool", low=band[0], high=band[1], aux=aux))
        return plans

    def _cost_plan(self, samples: dict[str, Sample], sched: dict[str, Any], fc: Forecast | None,
                   tins: dict[str, float], have_all: bool, out: dict[str, Any]) -> None:
        """Price candidate start times for the next block and pick the cheapest on-time one."""
        if not sched or not have_all:
            return
        ml = int(sched["minutes_left"])
        horizon = min(PATH_MINUTES, ml + COST_TAIL_MINUTES)
        if horizon <= 0:
            return
        t0 = dt_util.utcnow().timestamp()
        any_s = next(iter(samples.values()))
        tout = [((fc.at(m)["tout"] if fc is not None else None) or any_s.tout or 60.0) for m in range(horizon)]
        surplus = []
        for m in range(horizon):
            epoch = t0 + m * 60
            hour = dt_util.as_local(dt_util.utc_from_timestamp(epoch)).hour
            surplus.append(pv_kw_at(self.pv_hourly, epoch) - self.base_load.at(hour))
        base_plans = {}
        for z in self.zones:
            nb = out[z[CONF_NAME]].get("next_block") or {}
            base_plans[z[CONF_NAME]] = self._plan(z, sched, nb.get("lead_p90") or nb.get("lead"),
                                                  bool(nb.get("would_start")))
        fn = self._inputs_fn(samples, fc, {})
        iso = lambda m: dt_util.utc_from_timestamp(t0 + m * 60).isoformat()

        for z in self.zones:
            name = z[CONF_NAME]
            nb = out[name].get("next_block") or {}
            res: dict[str, Any] = {"tariff": {"import": self.tariff.import_rate, "export": self.tariff.export_rate,
                                              "co2_g_per_kwh": self.tariff.co2_g_per_kwh},
                                   "power_learned": self.power[name].learned()}
            out[name]["cost_plan"] = res
            if not nb or (nb.get("needed") or 0) <= 0 or nb.get("target") is None:
                res["status"] = "no_recovery"
                continue
            res["blocked_by"] = nb.get("blocked_by")
            l90 = nb.get("lead_p90") or nb.get("lead")
            direction, target = nb.get("direction"), nb.get("target")
            max_lead = float(sched.get("max_lead") or 120)
            hp_late = l90 is None or l90 > ml        # heat pump alone can't make it from now
            latest = max(0, int(ml - l90)) if l90 is not None else 0
            earliest = max(0, int(ml - max(l90 or 0, max_lead) - COST_EXTRA_LOOKBACK))
            starts = sorted({latest, *range(latest, earliest - 1, -COST_STEP_MINUTES)})

            def run(st: int, aux: bool) -> dict[str, Any]:
                plans = dict(base_plans)
                plans[name] = self._plan_at(z, sched, st, aux=aux)
                sim = thermostat_path(self.models, tins, fn, plans, horizon, every=horizon, record_calls=True)
                t_at = sim["temps"][name][min(ml, horizon) - 1] if ml > 0 else tins[name]
                on_time = (t_at >= target - 0.5) if direction == "heat" else (t_at <= target + 0.5)
                pc = price_plan(sim["calls"], {zn: (zn == name and aux) for zn in plans},
                                self.power, tout, surplus, self.tariff)
                return {"start_minute": st, "start_at": iso(st), "aux": aux, "on_time": bool(on_time),
                        "temp_at_block": round(t_at, 1), "beyond_max_lead": (ml - st) > max_lead + 0.5,
                        **pc.as_dict()}

            # Heat pump only first; aux candidates only if no heat-pump start is on time and
            # it's cold enough outside for the ecobee to allow the strips at all.
            aux_ok = direction == "heat" and self._aux_available(samples, fc, horizon)
            cands = [run(st, False) for st in starts]
            if aux_ok and not any(c["on_time"] for c in cands):
                cands += [run(st, True) for st in starts]
            res["aux_allowed"] = aux_ok
            base = next((c for c in cands if c["start_minute"] == latest and c["aux"] == hp_late), None) \
                or next((c for c in cands if c["start_minute"] == latest), None)
            best = choose_start(cands)
            late = best is None
            if late and cands:
                # Can't be on time: start as early as possible (closest to target at block start).
                key = (lambda c: c["temp_at_block"]) if direction == "heat" else (lambda c: -c["temp_at_block"])
                best = max(cands, key=key)
            res.update({
                "status": "late" if late else "ok",
                "objective": "fewest aux minutes, then most solar surplus (least grid kWh)",
                "needs_aux": bool(best and best["aux"]),
                "direction": direction, "target": target,
                "block_start": sched.get("block_end"),
                "baseline": base, "chosen": best,
                "start_at": best["start_at"] if best else None,
                "would_start_now": bool(best) and best["start_minute"] <= 0 and nb.get("blocked_by") is None,
                "aux_minutes_saved": (base["aux_minutes"] - best["aux_minutes"]) if best and base else None,
                "solar_kwh_gained": round(best["solar_kwh"] - base["solar_kwh"], 2) if best and base else None,
                "grid_kwh_saved": round(base["grid_kwh"] - best["grid_kwh"], 2) if best and base else None,
                "savings": round(base["cost"] - best["cost"], 3) if best and base else None,
                "candidates": cands,
            })

    # ---------------- live control (Phase 5) ----------------

    def reset_room_offsets(self, rooms: list[str] | None, why: str) -> list[str]:
        """Forget learned room offsets (and last-seen times) after sensors move."""
        done = []
        for zone, offs in self.room_offsets.items():
            names = {r.name for r in self.rooms[zone]}
            for name in list(offs.mean):
                if rooms is None or name in rooms or name not in names:
                    offs.mean.pop(name, None)
                    offs.n.pop(name, None)
                    done.append(name)
        if rooms is None:
            self.room_last_seen = {}
        self._log("reset_room_offsets", None, why)
        return done

    async def async_set_room_toggle(self, room: str, on: bool) -> None:
        self.room_toggles[room] = on
        await self.async_save()
        await self.async_request_refresh()

    async def async_set_live(self, mode: str, on: bool) -> None:
        if self.shadow_only and on:
            raise HomeAssistantError("This thermal model entry is shadow-only: it never takes control")
        self.live[mode] = on
        self._log("live" if on else "shadow", None, f"{mode}ing switched {'live' if on else 'to shadow'}")
        await self.async_save()
        self.async_update_listeners()

    async def _call(self, domain: str, service: str, data: dict[str, Any], **kwargs: Any) -> Any:
        """Every service call goes through here. A shadow-only entry may only read."""
        if self.shadow_only and (domain, service) not in READ_ONLY_SERVICES:
            self.blocked_writes.append({"at": dt_util.now().isoformat(), "service": f"{domain}.{service}",
                                        "entity_id": data.get("entity_id")})
            self.blocked_writes = self.blocked_writes[-10:]
            _LOGGER.debug("thermal_model shadow-only: refused %s.%s %s", domain, service, data)
            return None
        return await self.hass.services.async_call(domain, service, data, **kwargs)

    def _log(self, action: str, zone: str | None, why: str) -> None:
        self.control_log.append({"at": dt_util.now().isoformat(), "action": action, "zone": zone, "why": why})
        self.control_log = self.control_log[-20:]

    async def _apply_control(self, samples: dict[str, Sample], outputs: dict[str, Any]) -> None:
        """Readiness per mode, who is in charge of each floor, and the live actions."""
        rmse = {z[CONF_NAME]: self.models[z[CONF_NAME]].rmse_1h for z in self.zones}
        events = walk_forward(self.scorecard.events)
        outputs["_control"] = {
            "live": dict(self.live),
            **{m: mode_readiness(events, m, rmse) for m in self.modes},
            "log": self.control_log[-10:],
        }
        sched = self.schedule or {}
        someone_home = bool(self.eta.home)
        now = dt_util.utcnow().timestamp()
        for z in self.zones:
            name = z[CONF_NAME]
            zo = outputs.get(name) or {}
            key = self._schedule_key(z)
            zs = (sched.get("zones") or {}).get(name, {})
            ret = zo.get("return") or {}
            nb = zo.get("next_block") or {}
            away = self._bool(SCHED_AWAY.format(key=key))
            direction = ret.get("direction") if away else nb.get("direction")
            if name in self.precool_zones:
                pc = zo.get("precool") or {}
                direction = "cool" if (pc.get("would_start") or pc.get("hold")) else None
            ctl = self._state(z.get(CONF_CONTROL_CLIMATE))
            zi = ZoneControlInput(
                direction=direction if direction in ("heat", "cool") else None,
                live_heat=self.live["heat"], live_cool=self.live["cool"],
                tin=samples[name].tin if name in samples else None,
                rmse=self.models[name].rmse_1h, drift_ready=bool(zo.get("drift_ready")),
                thermostat_mode=("cool" if z.get(CONF_STAGE_SOURCE) == STAGE_COMMANDED and ctl is not None
                                 and ctl.state not in (STATE_UNAVAILABLE, STATE_UNKNOWN)
                                 else ctl.state if ctl is not None else None),
                recovering=self._bool(OLD_RECOVERING.format(key=key)),
                manual=self._bool(SCHED_MANUAL.format(key=key)),
                away=away, hold=self._bool(SCHED_HOLD),
            )
            ok, why = in_control(zi)
            cp = zo.get("cost_plan") or {}
            decision = (bool(cp.get("would_start_now")) if cp.get("status") == "ok"
                        else bool(nb.get("would_start")))
            control = {"in_control": ok, "reason": why, "direction": zi.direction,
                       "decision_now": decision, "released_away_for": self.released_away.get(name)}
            try:
                if should_start_recovery(zi, decision) and zs:
                    await self._call(
                        "input_boolean", "turn_on", {"entity_id": OLD_RECOVERING.format(key=key)})
                    self._log("start_recovery", name,
                              f"{zi.direction} for {nb.get('next_block')} ({cp.get('status') and 'solar-aware' or 'p90 lead'})")
                    control["last_action"] = "start_recovery"
                eta_ts = dt_util.parse_datetime(ret["eta"]).timestamp() if ret.get("eta") else None
                if should_release_away(zi, bool(ret.get("would_start")), someone_home) and eta_ts:
                    await self._call(
                        "input_boolean", "turn_off", {"entity_id": SCHED_AWAY.format(key=key)})
                    self.released_away[name] = eta_ts
                    self._log("release_away", name, f"{ret.get('who')} due {ret.get('eta')} via {ret.get('source')}")
                    control["last_action"] = "release_away"
                elif someone_home and name in self.released_away:
                    self.released_away.pop(name, None)
                elif should_rearm_away(self.released_away.get(name), now, someone_home, away):
                    await self._call(
                        "input_boolean", "turn_on", {"entity_id": SCHED_AWAY.format(key=key)})
                    self.released_away.pop(name, None)
                    self._log("rearm_away", name, "nobody arrived within 90 min of the ETA")
                    control["last_action"] = "rearm_away"
                elif away and name in self.released_away:
                    self.released_away.pop(name, None)     # something else put away back on
                await self._apply_priority_offset(z, zi, ok, zo, control)
                await self._apply_setback_raise(z, zi, ok, someone_home, zo, control)
            except HomeAssistantError as err:
                _LOGGER.warning("thermal_model control action failed for %s: %s", name, err)
                control["error"] = str(err)
            outputs[name] = {**zo, "control": control}

    async def _apply_priority_offset(self, z: dict[str, Any], zi: ZoneControlInput, ok: bool,
                                     zo: dict[str, Any], control: dict[str, Any]) -> None:
        """Live room priority: nudge the schedule's setpoint by the priority shift.

        Goes through `input_number.hvac_<floor>_priority_offset`, which the schedule
        script adds to the comfort setpoint (and, if positive, to the away heat
        limit, for the freeze guard). The script ignores the offset whenever this
        floor's Model in control sensor isn't on, so a dropout falls back cleanly.
        """
        key = self._schedule_key(z)
        eid = PRIORITY_OFFSET.format(key=key)
        st = self._state(eid)
        if st is None:
            control["priority_offset"] = "helper missing"
            return
        current = _num(st.state) or 0.0
        mode = zi.thermostat_mode
        mode_live = ((mode == "heat" and zi.live_heat) or (mode == "cool" and zi.live_cool)
                     or (mode == "heat_cool" and zi.live_heat and zi.live_cool))
        want = 0.0
        active = ok and mode_live and not zi.manual and not zi.hold
        if active:
            want = float((zo.get("priority") or {}).get("shift") or 0.0)
            if zi.away:
                want = max(0.0, want)          # away: only ever raise heat (freeze guard), never deepen
        control["priority_offset"] = want
        if abs(want - current) < 0.25:
            return
        # While the model is in charge, hold each value at least PRIORITY_MIN_WRITE_MINUTES in
        # both directions (v0.9.3): someone walking into a warm room and then a cold one used to
        # flip the offset to a value and back to 0 within a minute, re-writing the thermostats.
        # Losing control (fallback, manual, hold, shadow) still clears it at once.
        last = self._offset_written.get(eid, 0.0)
        if active and time.monotonic() - last < PRIORITY_MIN_WRITE_MINUTES * 60:
            return
        await self._call("input_number", "set_value", {"entity_id": eid, "value": want})
        self._offset_written[eid] = time.monotonic()
        self._log("priority_offset", z[CONF_NAME], f"{current:+.1f}° → {want:+.1f}° "
                  f"({(zo.get('priority') or {}).get('regime')})")

    async def _apply_setback_raise(self, z: dict[str, Any], zi: ZoneControlInput, ok: bool,
                                   someone_home: bool, zo: dict[str, Any], control: dict[str, Any]) -> None:
        """Live dynamic setback: keep an empty house only as far from comfort as it can
        recover in the time the nearest person needs to get home (see control.setback_raise)."""
        eid = SETBACK_RAISE.format(key=self._schedule_key(z))
        st = self._state(eid)
        if st is None:
            return                              # helper not set up (e.g. Figtree): nothing to do
        current = _num(st.state) or 0.0
        ret = zo.get("return") or {}
        want = setback_raise(zi, ok, someone_home, ret.get("setback"), ret.get("setback_limit"))
        control["setback_raise"] = want
        if abs(want - current) < 0.25:
            return
        last = self._offset_written.get(eid, 0.0)
        if want != 0.0 and time.monotonic() - last < PRIORITY_MIN_WRITE_MINUTES * 60:
            return
        await self._call("input_number", "set_value", {"entity_id": eid, "value": want})
        self._offset_written[eid] = time.monotonic()
        self._log("setback", z[CONF_NAME], f"{current:+.1f}° → {want:+.1f}° "
                  f"(setback {ret.get('setback')} vs limit {ret.get('setback_limit')}, "
                  f"{ret.get('who')} in {ret.get('notice_minutes')} min)")

    # ---------------- room priority (Phase 3.5, shadow) ----------------

    def _room_priority(self, samples: dict[str, Sample], outputs: dict[str, Any]) -> dict[str, Any]:
        """Weighted comfort temperature per zone and the setpoint shift it implies."""
        now = dt_util.utcnow().timestamp()
        readings: dict[str, dict[str, RoomReading]] = {}
        for zone, rooms in self.rooms.items():
            readings[zone] = {}
            for r in rooms:
                occ = self._state(r.occupancy)
                if (occ is None or occ.state in (STATE_UNAVAILABLE, STATE_UNKNOWN)) and r.occupancy_fallback:
                    occ = self._state(r.occupancy_fallback)
                on = occ is not None and occ.state == "on"
                if on and r.occupancy:
                    self.room_last_seen[r.occupancy] = now
                readings[zone][r.name] = RoomReading(
                    temp=self._value(r.temperature), occupied=on,
                    last_seen=self.room_last_seen.get(r.occupancy) if r.occupancy else None)
        home = {p.name for p in self._people() if p.home}
        recent = any(
            rd.last_seen is not None and now - rd.last_seen <= OCCUPIED_RECENT_MIN * 60
            for zr in readings.values() for rd in zr.values()
        )
        anyone_home = bool(home) or recent
        block = (self.schedule or {}).get("block")

        out: dict[str, Any] = {}
        for z in self.zones:
            zone = z[CONF_NAME]
            s = samples.get(zone)
            zone_t = s.tin if s is not None else None
            mode = ("heat" if s is not None and (s.hp > 0 or s.aux > 0)
                    else "cool" if s is not None and s.cool > 0 else "idle")
            offs = self.room_offsets[zone]
            for r in self.rooms[zone]:
                offs.update(r.name, mode, readings[zone][r.name].temp, zone_t)

            weights, reasons, regime = room_weights(
                self.rooms[zone], readings[zone], now, block, home, anyone_home,
                toggled={n for n, on in self.room_toggles.items() if on})
            comfort = comfort_temperature(weights, readings[zone])
            shift = setpoint_shift(zone_t, comfort)
            total = sum(weights.values()) or 1.0

            t60 = (outputs.get(zone) or {}).get("temp_in_60")
            rooms_attr: dict[str, Any] = {}
            comfort_60_num = 0.0
            comfort_60_ok = t60 is not None and bool(weights)
            for r in self.rooms[zone]:
                rd = readings[zone][r.name]
                o_now = offs.get(r.name, mode)
                pred = (t60 + o_now) if (t60 is not None and o_now is not None) else None
                if r.name in weights:
                    if pred is None:
                        comfort_60_ok = False
                    else:
                        comfort_60_num += weights[r.name] * pred
                rooms_attr[r.name] = {
                    "temperature": rd.temp,
                    "role": r.role,
                    "weight": round(weights[r.name] / total, 3) if r.name in weights else 0.0,
                    "why": reasons.get(r.name, r.role if r.role != ROLE_COMFORT else "no reading"),
                    "occupied": rd.occupied,
                    "last_seen": (dt_util.utc_from_timestamp(rd.last_seen).isoformat()
                                  if rd.last_seen else None),
                    "offset": {m: (round(v, 2) if (v := offs.get(r.name, m)) is not None else None)
                               for m in offs.MODES},
                    "in_1_hour": round(pred, 1) if pred is not None else None,
                }

            zs = ((self.schedule or {}).get("zones") or {}).get(zone, {})
            def moved(v: float | None) -> float | None:
                return round(v + shift, 1) if v is not None else None
            out[zone] = {
                "comfort": round(comfort, 2) if comfort is not None else None,
                "comfort_in_1_hour": round(comfort_60_num / total, 2) if comfort_60_ok else None,
                "ecobee_average": zone_t,
                "shift": shift,
                "regime": regime,
                "block": block,
                "home": sorted(home),
                "mode": mode,
                "setpoint_now": {
                    "heat": zs.get("cur_low") if zs.get("cur_low") is not None
                    else zs.get("cur_temp") if zs.get("mode") == "heat" else None,
                    "cool": zs.get("cur_high") if zs.get("cur_high") is not None
                    else zs.get("cur_temp") if zs.get("mode") == "cool" else None,
                },
                "rooms": rooms_attr,
            }
            sp = out[zone]["setpoint_now"]
            out[zone]["setpoint_would_be"] = {"heat": moved(sp["heat"]), "cool": moved(sp["cool"])}
        return out

    # ---------------- forecast ----------------

    async def _refresh_forecast(self) -> None:
        entity = self.cfg.get(CONF_FORECAST)
        self._forecast_at = time.monotonic()
        if not entity or self.hass.states.get(entity) is None:
            return
        try:
            resp = await self._call(
                "weather", "get_forecasts", {"entity_id": entity, "type": "hourly"},
                blocking=True, return_response=True,
            )
        except (HomeAssistantError, ValueError) as err:
            _LOGGER.debug("Forecast fetch failed: %s", err)
            return
        fc = (resp or {}).get(entity, {}).get("forecast")
        if fc:
            self.forecast_raw = fc

    # ---------------- return home: people, flights, ETA ----------------

    async def _refresh_calendar_flights(self) -> None:
        self._calendar_at = time.monotonic()
        cals = [c for c in (self.cfg.get(CONF_FLIGHT_CALENDARS) or []) if self.hass.states.get(c)]
        if not cals:
            self.calendar_flights = []
            return
        try:
            resp = await self._call(
                "calendar", "get_events",
                {"entity_id": cals, "start_date_time": (dt_util.now() - timedelta(hours=12)).isoformat(),
                 "end_date_time": (dt_util.now() + timedelta(hours=CALENDAR_LOOKAHEAD_HOURS)).isoformat()},
                blocking=True, return_response=True,
            )
        except (HomeAssistantError, ValueError) as err:
            _LOGGER.debug("Calendar fetch failed: %s", err)
            return
        events = [ev for cal in (resp or {}).values() for ev in (cal or {}).get("events", [])]
        self.calendar_flights = flights_from_events(events, tuple(self.cfg.get(CONF_AIRPORTS) or ()))

    def _tracked_fr24(self) -> list[dict]:
        st = self._state(FR24_TRACKED)
        return list(st.attributes.get("flights") or []) if st is not None else []

    def _current_flights(self) -> list[Flight]:
        flights: list[Flight] = []
        mf = self.manual_flight or {}
        if mf.get("number"):
            flights.append(Flight(number=mf["number"], scheduled_arrival=mf.get("scheduled"), source="manual"))
        seen = {f.number for f in flights}
        flights += [Flight(**{**f.__dict__}) for f in self.calendar_flights if f.number not in seen]
        tracked = self._tracked_fr24()
        return [apply_tracking(f, tracked) for f in flights]

    async def _request_fr24_tracking(self) -> None:
        """Ask Flightradar24 to track an upcoming flight home (once per 30 min per flight)."""
        if self.hass.states.get(FR24_ADD) is None:
            return
        now = dt_util.utcnow().timestamp()
        for f in self.flights:
            if f.tracked:
                continue
            arr = f.arrival
            if arr is not None and not (now - 3600 < arr < now + FR24_TRACK_WITHIN_HOURS * 3600):
                continue
            if now - self._fr24_requested.get(f.number, 0) < 1800:
                continue
            self._fr24_requested[f.number] = now
            try:
                await self._call(
                    "text", "set_value", {"entity_id": FR24_ADD, "value": f.number}, blocking=True)
            except (HomeAssistantError, ValueError) as err:
                _LOGGER.debug("Flightradar24 track request failed: %s", err)

    def _people(self) -> list[Person]:
        now = dt_util.utcnow()
        out = []
        for p in self.cfg.get(CONF_PEOPLE) or []:
            pst = self._state(p.get("person"))
            home = pst is not None and pst.state == "home"
            waze = self._state(p.get("waze"))
            wm = _num(waze.state) if waze is not None else None
            age = ((now - (waze.last_reported or waze.last_updated)).total_seconds() / 60
                   if waze is not None else None)
            trk = self._state(p.get("tracker"))
            dist = None
            if trk is not None:
                lat, lon = _num(trk.attributes.get("latitude")), _num(trk.attributes.get("longitude"))
                if lat is not None and lon is not None:
                    dist = haversine_km(lat, lon, self.hass.config.latitude, self.hass.config.longitude)
            out.append(Person(name=p.get("name") or p.get("person"), home=home, waze_minutes=wm,
                              waze_age_minutes=age, distance_km=dist))
        return out

    def _house_eta(self) -> Eta:
        people = self._people()
        if not people:
            return Eta()
        drive = self._value(self.cfg.get(CONF_AIRPORT_DRIVE))
        if drive is None and self.cfg.get(CONF_AIRPORT_DRIVE_MINUTES) is not None:
            drive = float(self.cfg[CONF_AIRPORT_DRIVE_MINUTES])   # no Waze: a fixed trip
        return house_eta(
            dt_util.utcnow().timestamp(), people, self.flights, drive,
            landing_buffer=float(self.cfg.get(CONF_LANDING_BUFFER) or 30),
        )

    def set_manual_flight(self, number: str | None = None, scheduled: float | None = None,
                          clear: bool = False) -> None:
        if clear:
            self.manual_flight = {"number": None, "scheduled": None}
        else:
            if number is not None:
                self.manual_flight["number"] = normalise_flight(number) if number.strip() else None
            if scheduled is not None:
                self.manual_flight["scheduled"] = scheduled
        self._outputs_dirty = True

    # ---------------- schedule (read-only mirror of Smart Recovery) ----------------

    def _schedule_key(self, z: dict[str, Any]) -> str:
        return z.get(CONF_SCHEDULE_KEY) or z[CONF_NAME].lower()

    def _bool(self, entity_id: str) -> bool:
        st = self._state(entity_id)
        return st is not None and st.state == "on"

    def _read_schedule(self) -> dict[str, Any]:
        """Current block, next block, its targets, and who is in charge. Empty if no schedule."""
        now = dt_util.now()
        block = None
        end = None
        for b in BLOCKS:
            st = self._state(SCHED_BLOCK.format(block=b))
            if st is not None and st.state == "on":
                block = b
                before = st.attributes.get("before")
                try:
                    end = dt_util.parse_datetime(str(before)) if before else None
                except ValueError:
                    end = None
        if block is None or end is None:
            return {}
        nb = NEXT_BLOCK[block]
        starts: dict[str, int] = {}
        for b in BLOCKS:
            st = self._state(SCHED_BLOCK.format(block=b))
            after = st.attributes.get("after") if st is not None else None
            t = dt_util.parse_datetime(str(after)) if after else None
            if t is not None:
                t = dt_util.as_local(t)
                starts[b] = t.hour * 60 + t.minute
        out: dict[str, Any] = {
            "block": block,
            "next_block": nb,
            "block_end": end.isoformat(),
            "minutes_left": max(0.0, (end - now).total_seconds() / 60.0),
            "hold": self._bool(SCHED_HOLD),
            "max_lead": self._value(SCHED_MAX_LEAD) or 120.0,
            "starts": starts,
            "zones": {},
        }
        for z in self.zones:
            key = self._schedule_key(z)
            ctl = self._state(z.get(CONF_CONTROL_CLIMATE))
            mode = ctl.state if ctl is not None else None
            bands: dict[str, tuple[float, float] | None] = {}
            if mode == "heat_cool":
                for b in BLOCKS:
                    try:
                        raw = Template(SCHED_AUTO_BAND.format(key=key, block=b), self.hass).async_render(
                            parse_result=False)
                        lo, hi = (float(v) for v in str(raw).split(","))
                        bands[b] = (lo, hi)
                    except (TemplateError, ValueError, TypeError) as err:
                        _LOGGER.debug("auto_band render failed for %s/%s: %s", key, b, err)
                        bands[b] = None
            band = bands.get(nb)
            out["zones"][z[CONF_NAME]] = {
                "key": key,
                "mode": mode,
                "setpoint": self._value(SCHED_SETPOINT.format(key=key, block=nb)),
                "band": band,
                "bands": bands,
                "setpoints": {b: self._value(SCHED_SETPOINT.format(key=key, block=b)) for b in BLOCKS},
                "away_heat": self._value(SCHED_AWAY_HEAT.format(key=key)),
                "away_cool": self._value(SCHED_AWAY_COOL.format(key=key)),
                "manual": self._bool(SCHED_MANUAL.format(key=key)),
                "away": self._bool(SCHED_AWAY.format(key=key)),
                "old_lead": self._value(OLD_LEAD.format(key=key, block=nb)),
                "old_recovering": self._bool(OLD_RECOVERING.format(key=key)),
                "cur_temp": _num(ctl.attributes.get("temperature")) if ctl else None,
                "cur_low": _num(ctl.attributes.get("target_temp_low")) if ctl else None,
                "cur_high": _num(ctl.attributes.get("target_temp_high")) if ctl else None,
            }
        return out

    # ---------------- scorecard ----------------

    def _old_prediction(self, z: dict[str, Any], mode: str, needed: float) -> float | None:
        key = self._schedule_key(z)
        return old_linear_minutes(
            needed,
            self._value(OLD_OUTDOOR),
            self._value(OLD_RATE.format(key=key, mode=mode, part="slope")),
            self._value(OLD_RATE.format(key=key, mode=mode, part="intercept")),
        )

    def _observe_scorecard(self, samples: dict[str, Sample], prev: dict[str, Sample | None]) -> bool:
        started = False
        for z in self.zones:
            name = z[CONF_NAME]
            s = samples[name]
            p = prev.get(name)
            running = self._running(s)
            was_running = p is not None and self._running(p)
            mode, target = self._zone_target(z, s.tin) if s.tin is not None else (None, None)
            old = None
            if mode in ("heat", "cool") and target is not None and s.tin is not None:
                need = (target - s.tin) if mode == "heat" else (s.tin - target)
                old = self._old_prediction(z, mode, need)
            if running and not was_running:
                self._run_start[name] = (s.t, s.tin)
            elif not running:
                self._run_start.pop(name, None)
            rs = self._run_start.get(name)
            before = name in self.scorecard.active
            self.scorecard.observe(name, s.t, s.tin, running, s.aux > 0.5, mode, target,
                                   was_running, old,
                                   run_start=rs[0] if rs else None, tin_at_start=rs[1] if rs else None)
            if not before and name in self.scorecard.active:
                started = True
        return started

    @staticmethod
    def _running(s: Sample) -> bool:
        if s.active is not None:
            return s.active
        return s.hp > 0.5 or s.aux > 0.5 or s.cool > 0.5

    def _inputs_from_sample(self, s: Sample, **override: Any) -> Inputs:
        x = Inputs(
            tout=s.tout if s.tout is not None else 60.0, wind=s.wind, tother=s.tother,
            tbound=s.tbound, solar=dict(s.solar), hp=s.hp, aux=s.aux, cool=s.cool,
            rh=s.rh if s.rh is not None else 50.0, hour=s.hour,
            door=s.door, appliance=s.appliance, twall=s.twall,
        )
        for k, v in override.items():
            setattr(x, k, v)
        return x

    def _zone_target(self, z: dict[str, Any], tin: float) -> tuple[str | None, float | None]:
        """The control thermostat's active mode and setpoint as a recovery target."""
        st = self._state(z.get(CONF_CONTROL_CLIMATE))
        if st is None:
            return None, None
        mode = st.state
        if self.cooling_only and mode in ("heat", "heat_cool", "auto"):
            return mode, None
        if mode == "heat":
            return "heat", _num(st.attributes.get("temperature"))
        if mode == "cool":
            sp = _num(st.attributes.get("temperature"))
            off = self.sp_offsets.get(z[CONF_NAME])
            return "cool", (sp + off.value) if (sp is not None and off is not None) else sp
        if mode == "heat_cool":
            lo = _num(st.attributes.get("target_temp_low"))
            hi = _num(st.attributes.get("target_temp_high"))
            if lo is not None and tin < lo:
                return "heat", lo
            if hi is not None and tin > hi:
                return "cool", hi
            return "heat_cool", None
        return mode, None

    # ---------------- forecast-driven inputs ----------------

    def _forecast(self, samples: dict[str, Sample]) -> Forecast | None:
        if not self.forecast_raw:
            return None
        any_s = next(iter(samples.values()))
        return Forecast.from_ha(
            self.forecast_raw, now=dt_util.utcnow(), station_temp=any_s.tout,
            station_wind=any_s.wind, station_ghi=self._last_ghi,
            lat=self.hass.config.latitude, lon=self.hass.config.longitude,
        )

    def _inputs_fn(
        self, samples: dict[str, Sample], fc: Forecast | None,
        stages: dict[str, dict[str, float]] | None = None,
    ):
        """minute → {zone: Inputs}, following the forecast when one is available."""
        offset = (dt_util.now().utcoffset() or timedelta(0)).total_seconds() / 3600.0
        stages = stages or {}
        flip = self._door_flip()

        def fn(minute: int) -> dict[str, Inputs]:
            w = fc.at(minute) if fc is not None else None
            out = {}
            for n, s in samples.items():
                if w is not None and w["tout"] is not None:
                    tout = w["tout"]
                    wind = w["wind"] if w["wind"] is not None else s.wind
                    solar = facade_irradiance(w["ghi"], w["azimuth"], w["elevation"])
                    hour = hour_of(w["t"], offset)
                else:
                    tout = s.tout if s.tout is not None else 60.0
                    wind = s.wind
                    solar = dict(s.solar)
                    hour = (s.hour + minute / 60.0) % 24
                st = stages.get(n, {})
                door = flip[1] if flip is not None and minute >= flip[0] else s.door
                out[n] = Inputs(
                    tout=tout, wind=wind, tother=s.tother, tbound=s.tbound, solar=solar,
                    hp=st.get("hp", s.hp), aux=st.get("aux", s.aux), cool=st.get("cool", s.cool),
                    rh=s.rh if s.rh is not None else 50.0, hour=hour,
                    door=door, appliance=s.appliance, twall=s.twall,
                )
            return out

        return fn

    @staticmethod
    def _stage(mode: str | None, aux: bool = False) -> dict[str, float]:
        if mode == "heat":
            return {"hp": 1.0, "aux": 1.0 if aux else 0.0, "cool": 0.0}
        if mode == "cool":
            return {"hp": 0.0, "aux": 0.0, "cool": 1.0}
        return {"hp": 0.0, "aux": 0.0, "cool": 0.0}

    def _next_block_target(self, zs: dict[str, Any], tin: float) -> tuple[str | None, float | None, float]:
        """Direction, target and °F still needed for the next block, as Smart Recovery reasons."""
        mode, c, band = zs.get("mode"), zs.get("setpoint"), zs.get("band")
        if mode == "cool" and c is not None:
            return ("cool", c, tin - c) if tin - c > 0.3 else ("cool", c, 0.0)
        if mode == "heat" and c is not None:
            return ("heat", c, c - tin) if c - tin > 0.3 else ("heat", c, 0.0)
        if mode == "heat_cool" and band is not None:
            lo, hi = band
            if tin > hi + 0.3:
                return "cool", hi, tin - hi
            if tin < lo - 0.3:
                return "heat", lo, lo - tin
            return "heat_cool", None, 0.0
        return None, None, 0.0

    def _plan(self, z: dict[str, Any], sched: dict[str, Any], lead: float | None, would: bool) -> list[Setpoint]:
        """Thermostat plan for the predicted path: now → next block (early if recovering)."""
        name = z[CONF_NAME]
        ctl = self._state(z.get(CONF_CONTROL_CLIMATE))
        mode = ctl.state if ctl is not None else "off"
        zs = (sched.get("zones") or {}).get(name, {})
        plans = [self._current_setpoint(z, ctl, zs)]
        if not sched or sched.get("hold") or zs.get("manual") or zs.get("away") or mode == "off":
            return plans
        start = int(sched["minutes_left"])
        if would and lead:
            start = max(0, start - int(lead))
        c, band = zs.get("setpoint"), zs.get("band")
        if mode == "heat" and c is not None:
            plans.append(Setpoint(start, "heat", low=c))
        elif mode == "cool" and c is not None:
            plans.append(Setpoint(start, "cool", high=c))
        elif mode == "heat_cool" and band is not None:
            plans.append(Setpoint(start, "heat_cool", low=band[0], high=band[1]))
        return plans

    # ---------------- return-home planning ----------------

    @staticmethod
    def _block_at(sched: dict[str, Any], epoch: float | None) -> str | None:
        starts = sched.get("starts") or {}
        if epoch is None or not starts:
            return None
        local = dt_util.as_local(datetime.fromtimestamp(epoch, tz=dt_util.UTC))
        tod = local.hour * 60 + local.minute
        order = sorted(starts.items(), key=lambda kv: kv[1])
        cur = order[-1][0]
        for b, m in order:
            if m <= tod:
                cur = b
        return cur

    @staticmethod
    def _block_target(zs: dict[str, Any], block: str | None, tin: float, tout: float | None
                      ) -> tuple[str | None, float | None, float]:
        """(direction, target, °F needed) to be comfortable for `block`, like Smart Recovery."""
        if block is None:
            return None, None, 0.0
        mode = zs.get("mode")
        c = (zs.get("setpoints") or {}).get(block)
        band = (zs.get("bands") or {}).get(block)
        if mode == "heat" and c is not None:
            return "heat", c, max(0.0, c - tin)
        if mode == "cool" and c is not None:
            return "cool", c, max(0.0, tin - c)
        if mode == "heat_cool" and band is not None:
            lo, hi = band
            if tin > hi:
                return "cool", hi, tin - hi
            if tout is not None and tout >= hi:
                return "cool", hi, 0.0
            return "heat", lo, max(0.0, lo - tin)
        return None, None, 0.0

    def _deepest_setback(
        self, samples: dict[str, Sample], fc: Forecast | None,
        targets: dict[str, tuple[str, float, float]], notice_min: float | None,
    ) -> dict[str, float]:
        """Deepest setback per zone that still recovers within `notice_min`, heat pump only.

        targets: zone -> (direction, comfort target, away limit). Zones share
        one depth fraction because the open stair makes them recover together.
        """
        if not targets:
            return {}
        if notice_min is None:
            return {z: lim for z, (_d, _t, lim) in targets.items()}
        horizon = int(min(max(notice_min, 0.0), 1440.0) * 0.85)   # 15 % safety margin
        if horizon <= 0:
            return {z: t for z, (_d, t, _l) in targets.items()}

        def start(f: float) -> dict[str, float]:
            tins = {n: s.tin for n, s in samples.items()}
            tins.update({z: t + f * (lim - t) for z, (_d, t, lim) in targets.items()})
            return tins

        stages = {z: self._stage(d) for z, (d, _t, _l) in targets.items()}
        fn = self._inputs_fn(samples, fc, stages)

        def ok(f: float) -> bool:
            temps, _ = joint_simulate(self.models, start(f), fn, horizon)
            return all((temps[z] >= t - 0.2) if d == "heat" else (temps[z] <= t + 0.2)
                       for z, (d, t, _l) in targets.items())

        if ok(1.0):
            f = 1.0
        else:
            lo, hi = 0.0, 1.0
            for _ in range(6):
                mid = (lo + hi) / 2
                if ok(mid):
                    lo = mid
                else:
                    hi = mid
            f = lo
        return {z: round(t + f * (lim - t), 1) for z, (_d, t, lim) in targets.items()}

    def _return_plan(self, samples: dict[str, Sample], sched: dict[str, Any], fc: Forecast | None,
                     tins: dict[str, float | None], have_all: bool, out: dict[str, Any]) -> None:
        eta = self.eta
        now = dt_util.utcnow().timestamp()

        def iso(ts: float | None) -> str | None:
            return datetime.fromtimestamp(ts, tz=dt_util.UTC).isoformat() if ts else None

        out["_return"] = {
            "someone_home": eta.home, "eta": iso(eta.eta), "minutes": eta.minutes,
            "who": eta.who, "source": eta.source, "detail": eta.detail,
            "candidates": eta.candidates, "flights": [f.to_dict() for f in self.flights],
            "manual_flight": self.manual_flight,
        }
        if eta.home or not have_all or not sched:
            for z in self.zones:
                out[z[CONF_NAME]]["return"] = {"status": "someone home" if eta.home else "no plan"}
            return
        block = self._block_at(sched, eta.eta)
        targets: dict[str, tuple[str | None, float | None, float]] = {}
        for z in self.zones:
            name = z[CONF_NAME]
            zs = sched["zones"].get(name, {})
            targets[name] = self._block_target(zs, block or sched["next_block"], tins[name], samples[name].tout)
        stages = {n: self._stage(d if need > 0 else None) for n, (d, _t, need) in targets.items()}
        fn = self._inputs_fn(samples, fc, stages)

        setback_targets: dict[str, tuple[str, float, float]] = {}
        for z in self.zones:
            name = z[CONF_NAME]
            zs = sched["zones"].get(name, {})
            d, t, _need = targets[name]
            if d == "heat" and t is not None and zs.get("away_heat") is not None:
                setback_targets[name] = ("heat", t, min(zs["away_heat"], t))
            elif d == "cool" and t is not None and zs.get("away_cool") is not None:
                lim = max(zs["away_cool"], t)
                rh = samples[name].rh
                if rh is not None and rh > HUMIDITY_GUARD_RH:
                    lim = min(lim, t + 3.0)       # keep the coil running in a humid empty house
                setback_targets[name] = ("cool", t, lim)
        notice = eta.minutes if eta.eta is not None else None
        setbacks = self._deepest_setback(samples, fc, setback_targets, notice)

        for z in self.zones:
            name = z[CONF_NAME]
            d, t, need = targets[name]
            plan: dict[str, Any] = {
                "status": "planned" if eta.eta else "nobody due home",
                "eta": iso(eta.eta), "who": eta.who, "source": eta.source,
                "block_at_arrival": block, "direction": d if need > 0 else None,
                "target": t, "needed": round(need, 2), "notice_minutes": notice,
                "setback": setbacks.get(name),
                "setback_limit": setback_targets.get(name, (None, None, None))[2],
                "lead": 0, "lead_p90": 0, "start_at": None, "would_start": False,
            }
            if eta.eta is not None and need > 0 and t is not None:
                raw = joint_time_to(self.models, tins, fn, name, t, 1440, draws=20)
                res = scale(raw, self._k(name, d))
                plan["lead_raw"] = raw["minutes"]
                lead90 = res["p90"] or res["minutes"]
                plan.update(lead=res["minutes"], lead_p10=res["p10"], lead_p90=res["p90"])
                if lead90 is not None:
                    start_at = eta.eta - lead90 * 60
                    plan["start_at"] = iso(start_at)
                    plan["would_start"] = (not sched.get("hold")) and now >= start_at
                else:
                    plan["start_at"] = iso(now)
                    plan["would_start"] = not sched.get("hold")
                    plan["unreachable"] = True
            out[name]["return"] = plan

    def _k(self, name: str, mode: str | None) -> float:
        """Recovery self-correction factor for a zone and mode (1.0 = none)."""
        return (self._cal.get(name, {}).get(mode or "", {}) or {}).get("factor", 1.0)

    # ---------------- pre-cool (v0.8) ----------------

    async def _refresh_schedules(self) -> None:
        """Weekly configs of every comfort-block schedule (schedule.get_schedule)."""
        self._schedules_at = time.monotonic()
        ids = sorted({b.get("schedule") for z in self.zones for b in (z.get(CONF_COMFORT_BLOCKS) or [])
                      if b.get("schedule") and self.hass.states.get(b.get("schedule"))})
        if not ids:
            return
        try:
            resp = await self._call(
                "schedule", "get_schedule", {"entity_id": ids}, blocking=True, return_response=True)
        except (HomeAssistantError, ValueError) as err:
            _LOGGER.debug("schedule.get_schedule failed: %s", err)
            return
        self.schedules = {eid: cfg for eid, cfg in (resp or {}).items() if isinstance(cfg, dict)}
        self._outputs_dirty = True

    def _occupied(self) -> bool:
        for eid in self.cfg.get(CONF_OCCUPANCY) or []:
            ent = eid.get("entity") if isinstance(eid, dict) else eid
            if occupancy_on(eid, self._state(ent)):
                return True
        return False

    def _zone_blocks(self, z: dict[str, Any], now: datetime):
        blocks = []
        for b in z.get(CONF_COMFORT_BLOCKS) or []:
            weekly = self.schedules.get(b.get("schedule"))
            sp = self._value(b.get("setpoint"))
            if weekly is None or sp is None:
                continue
            blocks += block_intervals(weekly, sp, now, PRECOOL_LOOKAHEAD_HOURS // 24 + 1, dt_util.get_default_time_zone())
        return blocks

    def _precool_plan(self, samples: dict[str, Sample], fc: Forecast | None,
                      tins: dict[str, float | None], have_all: bool, out: dict[str, Any]) -> None:
        """Pre-cool each comfort-block zone for the next block (occupied) or the arrival (away)."""
        now_dt = dt_util.utcnow()
        now = now_dt.timestamp()
        occupied = self._occupied()
        # Shadow learning (v0.11): plan every night's block as if someone were home.
        plan_occ = occupied or self.plan_as_occupied
        eta = None if plan_occ else (self.eta.eta if self.eta and not self.eta.home else None)

        def iso(ts: float | None) -> str | None:
            return datetime.fromtimestamp(ts, tz=dt_util.UTC).isoformat() if ts else None

        targets: dict[str, Target | None] = {}
        for z in self.zones:
            if z[CONF_NAME] in self.precool_zones:
                targets[z[CONF_NAME]] = next_target(self._zone_blocks(z, now_dt), now, plan_occ, eta)
        stages = {}
        for n, t in targets.items():
            need = (tins.get(n) - t.setpoint) if (t is not None and tins.get(n) is not None) else 0
            stages[n] = self._stage("cool" if need > 0 else None)
        fn = self._inputs_fn(samples, fc, stages)

        for name, tgt in targets.items():
            tin = tins.get(name)
            act = self.precool_active.get(name)
            plan: dict[str, Any] = {
                "occupied": occupied, "planned_as_occupied": plan_occ and not occupied,
                "eta": iso(eta), "who": None if plan_occ else self.eta.who,
                "active": act is not None, "active_since": iso(act["since"]) if act else None,
                "status": "no target" if tgt is None else "planned",
            }
            lead90 = None
            if tgt is not None:
                plan.update(reason=tgt.reason, target=tgt.setpoint, target_at=iso(tgt.at),
                            needed=round((tin - tgt.setpoint), 2) if tin is not None else None)
                if have_all and tin is not None and tin - tgt.setpoint > 0.2:
                    raw = joint_time_to(self.models, tins, fn, name, tgt.setpoint, 1440, draws=20)
                    res = scale(raw, self._k(name, "cool"))
                    lead90 = res["p90"] or res["minutes"]
                    plan.update(lead=res["minutes"], lead_p10=res["p10"], lead_p90=res["p90"], lead_raw=raw["minutes"])
                    if lead90 is None:
                        plan["unreachable"] = True
                elif tin is not None:
                    plan.update(lead=0, lead_p90=0)
            d = decide(now, tgt, tin, lead90 if (tgt is not None and tin is not None and tin - tgt.setpoint > 0.2)
                       else (0 if tgt is not None else None),
                       plan_occ, act["since"] if act else None, act["at"] if act else None)
            plan.update(start_at=iso(d.start_at), would_start=d.would_start, hold=d.hold,
                        release=d.release_reason)
            zo = out.setdefault(name, {})
            zo["precool"] = plan
            # Feed the existing next-block / return entities so dashboards and sensors keep working.
            if tgt is not None and tgt.reason == "schedule":
                zo["next_block"] = {
                    "next_block": "comfort block", "block_end": iso(tgt.at),
                    "minutes_left": round((tgt.at - now) / 60, 1), "direction": "cool",
                    "target": tgt.setpoint, "needed": plan.get("needed"), "lead": plan.get("lead"),
                    "lead_p10": plan.get("lead_p10"), "lead_p90": plan.get("lead_p90"),
                    "start_by": plan["start_at"], "would_start": d.would_start, "blocked_by": None,
                }
            if tgt is not None and tgt.reason == "arrival":
                zo["return"] = {
                    "status": "planned", "eta": iso(eta), "who": self.eta.who, "source": self.eta.source,
                    "direction": "cool", "target": tgt.setpoint, "target_at": iso(tgt.at),
                    "needed": plan.get("needed"), "lead": plan.get("lead"), "lead_p90": plan.get("lead_p90"),
                    "start_at": plan["start_at"], "would_start": d.would_start,
                }

    async def _apply_precool(self, outputs: dict[str, Any]) -> None:
        """Track started requests and, when cooling is live and the model in control, set the target helper."""
        now = dt_util.utcnow().timestamp()
        for z in self.zones:
            name = z[CONF_NAME]
            if name not in self.precool_zones:
                continue
            zo = outputs.get(name) or {}
            plan = zo.get("precool") or {}
            target_at = dt_util.parse_datetime(plan["target_at"]).timestamp() if plan.get("target_at") else None
            act = self.precool_active.get(name)
            if plan.get("release"):
                if act:
                    self._log("precool_end", name, plan["release"])
                self.precool_active.pop(name, None)
                act = None
            elif plan.get("would_start") and act is None and target_at:
                act = {"since": now, "at": target_at, "setpoint": plan.get("target")}
                self.precool_active[name] = act
                self._log("precool_start", name, f"{plan.get('reason')}: {plan.get('target')}° by {plan.get('target_at')}")
            elif act is not None and target_at:
                act.update(at=target_at, setpoint=plan.get("target", act.get("setpoint")))
            control = zo.get("control") or {}
            want = 0.0
            if act is not None and control.get("in_control") and self.live.get("cool"):
                want = float(act.get("setpoint") or 0.0)
            control["precool_request"] = want or None
            eid = z.get(CONF_PRECOOL_TARGET)
            st = self._state(eid)
            if st is None:
                control["precool_helper"] = "helper missing"
            else:
                cur = _num(st.state) or 0.0
                if abs(cur - want) >= 0.25:
                    try:
                        await self._call("input_number", "set_value",
                                                            {"entity_id": eid, "value": want})
                    except HomeAssistantError as err:
                        _LOGGER.warning("thermal_model pre-cool helper write failed for %s: %s", name, err)
            outputs[name] = {**zo, "control": control, "precool": {**plan, "active": act is not None}}

    def _compute_outputs(self, samples: dict[str, Sample], sched: dict[str, Any] | None = None) -> dict[str, Any]:
        sched = sched or {}
        out: dict[str, Any] = {}
        events = list(self.scorecard.events)
        self._cal = {z[CONF_NAME]: {m: recovery_factor(events, z[CONF_NAME], m) for m in self.modes}
                     for z in self.zones}
        tins = {n: s.tin for n, s in samples.items()}
        have_all = all(v is not None and samples[n].tout is not None for n, v in tins.items())
        fc = self._forecast(samples)
        held_fn = self._inputs_fn(samples, fc)
        temp_60: dict[str, float] = {}
        if have_all:
            temp_60, _ = joint_simulate(self.models, tins, held_fn, 60)

        for z in self.zones:
            name = z[CONF_NAME]
            s = samples[name]
            model = self.models[name]
            zo: dict[str, Any] = {
                "tin": s.tin,
                "stage": stage_name(s.hp, s.aux, s.cool),
                "aux_known": s.aux_known,
                "excluded": s.excluded,
                "updates": model.updates,
                "rejected": model.rejected,
                "rmse_1h": model.rmse_1h,
                "samples": {
                    "heat_pump": round(model.hp_samples, 1),
                    "heat_pump_aux": round(model.aux_samples, 1),
                    "cooling": round(model.cool_samples, 1),
                    "idle": round(model.idle_samples, 1),
                },
                "params": model.named_params(),
                "param_std": [round(v, 4) for v in model.param_std()],
                "forecast": fc is not None,
                "recovery_correction": self._cal.get(name),
                "param_history": self.param_history.get(name, []),
            }
            fit_ok = (model.updates >= READY_MIN_UPDATES
                      and model.rmse_1h is not None and model.rmse_1h <= READY_MAX_RMSE)
            zo["heat_ready"] = fit_ok and model.hp_samples + model.aux_samples >= READY_MIN_MODE_SAMPLES
            zo["aux_ready"] = fit_ok and model.aux_samples >= READY_MIN_MODE_SAMPLES / 3
            zo["cool_ready"] = fit_ok and model.cool_samples >= READY_MIN_MODE_SAMPLES
            zo["drift_ready"] = fit_ok
            season_cool = s.tout is not None and s.tout >= 66
            zo["ready"] = zo["cool_ready"] if (season_cool or self.cooling_only) else zo["heat_ready"]
            if s.tin is None or s.tout is None:
                out[name] = zo
                continue
            off = self._inputs_from_sample(s, hp=0.0, aux=0.0, cool=0.0)
            zo["free_float"] = model.free_float(off)
            if name in self.sp_offsets:
                lr = self.sp_offsets[name]
                zo["sp_offset"] = round(lr.value, 2)
                zo["sp_offset_info"] = {"learned": round(lr.offset, 2), "holds_seen": lr.count,
                                        "last_hold": round(lr.last_obs, 2) if lr.last_obs is not None else None}
                if name in self.cal:
                    c = self.cal[name]
                    st = self._state(z.get(CONF_CALIBRATION))
                    zo["sp_offset_info"].update(
                        auto_calibrate=self.autocal.get(name), sensor_offset=_num(st.state) if st else None,
                        last_change=(datetime.fromtimestamp(c["last_change"], tz=dt_util.UTC).isoformat()
                                     if c.get("last_change") else None),
                        waiting_for_new_reading=bool(c.get("pending")),
                        holds_since_change=lr.count - int(c.get("count_at", 0)))
            if model.wall is not None:
                zo["wall_temp"] = self.walls.get(name)
                zo["wall"] = {"tau_in_h": model.wall[0], "tau_out_h": model.wall[1],
                              "heat_soak_per_h": round(model.theta[model_idx("mass")], 3)}
            if z.get(CONF_GEOMETRY):
                zo["physics"] = self._physics(z, model, s, self.gain_excited.get(name, 0.0))
            zo["temp_in_60"] = temp_60.get(name)
            if not self.cooling_only:
                zo["heat_rate"] = model.rate(s.tin, self._inputs_from_sample(s, hp=1.0, aux=0.0, cool=0.0))
                zo["heat_rate_aux"] = model.rate(s.tin, self._inputs_from_sample(s, hp=1.0, aux=1.0, cool=0.0))
            zo["cool_rate"] = model.rate(s.tin, self._inputs_from_sample(s, hp=0.0, aux=0.0, cool=1.0))
            zo["drift_rate"] = model.rate(s.tin, off)

            # ---- time to the thermostat's current setpoint ----
            mode, target = self._zone_target(z, s.tin)
            zo["target_mode"], zo["target"] = mode, target
            if have_all and target is not None and mode in ("heat", "cool"):
                need = (target - s.tin) if mode == "heat" else (s.tin - target)
                if need <= 0.2:
                    zo["time_to_target"] = 0
                else:
                    stages = {}
                    for oz in self.zones:
                        on = oz[CONF_NAME]
                        o_mode = mode if on == name else self._zone_target(oz, tins[on])[0]
                        stages[on] = self._stage(o_mode)
                    fn = self._inputs_fn(samples, fc, stages)
                    raw = joint_time_to(self.models, tins, fn, name, target, 480, draws=20)
                    res = scale(raw, self._k(name, mode))
                    zo["time_to_target_raw"] = raw["minutes"]
                    zo["time_to_target"] = res["minutes"]
                    zo["time_to_target_p10"] = res["p10"]
                    zo["time_to_target_p90"] = res["p90"]
                    if mode == "heat" and self._aux_available(samples, fc):
                        stages_aux = dict(stages)
                        stages_aux[name] = self._stage("heat", aux=True)
                        _, hit = joint_simulate(self.models, tins, self._inputs_fn(samples, fc, stages_aux),
                                                480, stop=(name, target))
                        zo["time_to_target_with_aux"] = hit
            out[name] = zo

        # ---- next schedule block: lead time and would-start (both floors recover together) ----
        if sched and have_all:
            stages: dict[str, dict[str, float]] = {}
            targets: dict[str, tuple[str | None, float | None, float]] = {}
            for z in self.zones:
                name = z[CONF_NAME]
                zs = sched["zones"].get(name, {})
                targets[name] = self._next_block_target(zs, tins[name])
                stages[name] = self._stage(targets[name][0] if targets[name][2] > 0 else None)
            fn = self._inputs_fn(samples, fc, stages)
            for z in self.zones:
                name = z[CONF_NAME]
                zs = sched["zones"].get(name, {})
                d, tgt, need = targets[name]
                zo = out[name]
                blocked = ("hold" if sched["hold"] else "manual" if zs.get("manual")
                           else "away" if zs.get("away")
                           else "off" if zs.get("mode") not in ("heat", "cool", "heat_cool") else None)
                nb = {
                    "block": sched["block"], "next_block": sched["next_block"],
                    "block_end": sched["block_end"], "minutes_left": round(sched["minutes_left"], 1),
                    "direction": d if need > 0 else None, "target": tgt, "needed": round(need, 2),
                    "blocked_by": blocked, "max_lead": sched["max_lead"],
                    "old_lead": zs.get("old_lead"), "old_recovering": zs.get("old_recovering"),
                }
                if need <= 0 or tgt is None:
                    nb.update(lead=0, lead_p10=0, lead_p90=0, would_start=False, start_by=None)
                else:
                    raw = joint_time_to(self.models, tins, fn, name, tgt, 480, draws=20)
                    res = scale(raw, self._k(name, d))
                    nb["lead_raw"] = raw["minutes"]
                    lead_c, lead_90 = res["minutes"], res["p90"] or res["minutes"]
                    nb.update(lead=lead_c, lead_p10=res["p10"], lead_p90=res["p90"])
                    if d == "heat" and self._aux_available(samples, fc):
                        st_aux = dict(stages)
                        st_aux[name] = self._stage("heat", aux=True)
                        _, hit = joint_simulate(self.models, tins, self._inputs_fn(samples, fc, st_aux),
                                                480, stop=(name, tgt))
                        nb["lead_with_aux"] = hit
                    eff = min(lead_90, sched["max_lead"]) if lead_90 is not None else sched["max_lead"]
                    start_by = (dt_util.parse_datetime(sched["block_end"]) - timedelta(minutes=eff))
                    nb["start_by"] = start_by.isoformat()
                    nb["would_start"] = blocked is None and 0 < sched["minutes_left"] <= eff
                zo["next_block"] = nb

        # ---- cost-aware start (Phase 4, shadow) ----
        try:
            self._cost_plan(samples, sched, fc, tins, have_all, out)
        except Exception:  # noqa: BLE001 - never let the planner take the core outputs down
            _LOGGER.exception("cost-aware planner failed")

        # ---- return home (shadow): when to start, and how deep the setback may go ----
        self._return_plan(samples, sched, fc, tins, have_all, out)
        if self.precool_zones:
            try:
                self._precool_plan(samples, fc, tins, have_all, out)
            except Exception:  # noqa: BLE001 - never let the planner take the core outputs down
                _LOGGER.exception("pre-cool planner failed")

        # ---- predicted path: thermostat plan simulated against the forecast ----
        if have_all:
            plans = {}
            for z in self.zones:
                nb = out[z[CONF_NAME]].get("next_block") or {}
                plans[z[CONF_NAME]] = self._plan(z, sched, nb.get("lead_p90") or nb.get("lead"),
                                                 bool(nb.get("would_start")) or bool(
                                                     nb.get("lead") and nb.get("minutes_left") is not None
                                                     and nb.get("lead_p90") is not None))
            sim = thermostat_path(self.models, tins, self._inputs_fn(samples, fc, {}), plans,
                                  PATH_MINUTES, every=PATH_EVERY)
            t0 = dt_util.utcnow().timestamp()
            outdoor = []
            if fc is not None:
                outdoor = [[int((t0 + m * 60) * 1000), round(fc.at(m)["tout"], 1)]
                           for m in range(0, PATH_MINUTES + 1, 30) if fc.at(m)["tout"] is not None]
            for z in self.zones:
                name = z[CONF_NAME]
                pth = sim["path"][name]
                out[name]["path"] = [[int((t0 + m * 60) * 1000), t] for m, t, _ in pth]
                out[name]["path_stage"] = [st for _, _, st in pth]
                out[name]["path_runtime"] = sim["runtime"][name]
                out[name]["path_end"] = pth[-1][1]
                out[name]["path_3h"] = next((t for m, t, _ in pth if m >= 180), pth[-1][1])
                # The 1-hour forecast comes from the thermostat path for every zone. The
                # held-stage simulation keeps whatever stage is running now for the whole hour,
                # so a 10-minute cooling cycle read as a full hour of cooling (a ~4 °F dip), and
                # IR zones, which report no running state, drifted while holding at setpoint.
                # The held-stage value stays as the fallback when there is no path.
                out[name]["temp_in_60"] = next((t for m, t, _ in pth if m >= 60), pth[-1][1])
                out[name]["outdoor_path"] = outdoor

        out["_meta"] = {
            "backfilled_at": self.backfilled_at,
            "backfill_running": self.backfill_running,
            "backfill_summary": self.backfill_summary,
            "forecast": fc is not None,
            "weather_sources": dict(self.weather_sources),
            "shadow_only": self.shadow_only,
            "blocked_writes": list(self.blocked_writes),
            "schedule": {k: v for k, v in sched.items() if k != "zones"},
        }
        return out

    # ---------------- on-demand prediction (service) ----------------

    def predict(
        self, zone: str, target: float, mode: str, max_minutes: int, other_mode: str | None,
    ) -> dict[str, Any]:
        latest = {n: buf[-1] for n, buf in self.buffers.items() if buf}
        if zone not in latest or any(s.tin is None or s.tout is None for s in latest.values()):
            raise ValueError("No current readings for all zones yet")
        tins = {n: s.tin for n, s in latest.items()}

        def stage(m: str | None) -> dict[str, float]:
            return {
                "heat": {"hp": 1.0, "aux": 0.0, "cool": 0.0},
                "heat_aux": {"hp": 1.0, "aux": 1.0, "cool": 0.0},
                "cool": {"hp": 0.0, "aux": 0.0, "cool": 1.0},
                "off": {"hp": 0.0, "aux": 0.0, "cool": 0.0},
            }.get(m or "", {})

        stages = {n: (stage(mode) if n == zone else stage(other_mode)) for n in latest}
        fn = self._inputs_fn(latest, self._forecast(latest), stages)
        res = joint_time_to(self.models, tins, fn, zone, target, max_minutes, draws=30)
        return {
            "zone": zone,
            "mode": mode,
            "from": round(tins[zone], 2),
            "target": target,
            "minutes": res["minutes"],
            "p10": res["p10"],
            "p90": res["p90"],
            "model_ready": self.data.get(zone, {}).get("ready") if self.data else False,
            "forecast": self.forecast_raw is not None,
        }

    # ---------------- backfill from recorder ----------------

    async def async_seed_base_load(self, days: int = 14) -> int:
        """Seed the hourly non-HVAC house load from recorder statistics (hourly means)."""
        from homeassistant.components.recorder import get_instance
        from homeassistant.components.recorder.statistics import statistics_during_period

        house = self.cfg.get(CONF_HOUSE_LOAD)
        hvac = [z.get(CONF_POWER) for z in self.zones if z.get(CONF_POWER)]
        if not house:
            return 0
        ids = {house, *hvac}
        start = dt_util.utcnow() - timedelta(days=days)
        try:
            stats = await get_instance(self.hass).async_add_executor_job(
                statistics_during_period, self.hass, start, None, ids, "hour", None, {"mean"})
        except Exception:  # noqa: BLE001 - statistics are optional
            _LOGGER.debug("base-load seed: statistics unavailable", exc_info=True)
            return 0

        def kw(eid: str) -> float:
            st = self._state(eid)
            unit = str(st.attributes.get("unit_of_measurement") or "W").lower() if st else "w"
            return 1.0 if unit == "kw" else 0.001

        def rows(eid: str) -> dict[float, float]:
            out = {}
            for r in stats.get(eid) or []:
                start_ts = r.get("start")
                ts = start_ts.timestamp() if hasattr(start_ts, "timestamp") else float(start_ts)
                if r.get("mean") is not None:
                    out[ts] = float(r["mean"]) * kw(eid)
            return out

        h_rows = rows(house)
        hv_rows = [rows(e) for e in hvac]
        by_hour: dict[int, list[float]] = {}
        for ts, v in h_rows.items():
            sub = sum(r.get(ts, 0.0) for r in hv_rows)
            hour = dt_util.as_local(dt_util.utc_from_timestamp(ts)).hour
            by_hour.setdefault(hour, []).append(max(0.0, v - sub))
        self.base_load.seed(by_hour)
        self._outputs_dirty = True
        return sum(len(v) for v in by_hour.values())

    def _snapshot_params(self, t: float, models: dict[str, ZoneModel] | None = None,
                         source: str = "live", target: dict[str, list[dict[str, Any]]] | None = None) -> None:
        """Keep one snapshot of the learned curves every PARAM_SNAPSHOT_HOURS."""
        hist = self.param_history if target is None else target
        for name, model in (models or self.models).items():
            snaps = hist.setdefault(name, [])
            if snaps and t - snaps[-1]["t"] < PARAM_SNAPSHOT_HOURS * 3600 - 60:
                continue
            p = model.named_params()
            snaps.append({"t": round(t), "src": source,
                          "p": {k: v for k, v in p.items() if k.startswith(PARAM_SNAPSHOT_KEYS)}})
            cutoff = t - PARAM_HISTORY_DAYS * 86400
            hist[name] = [x for x in snaps if x["t"] >= cutoff]

    async def _fetch_history(self, start: datetime, end: datetime) -> dict[str, list[State]]:
        from homeassistant.components.recorder import get_instance, history

        weather_keys = (CONF_OUTDOOR_TEMP, CONF_WIND, CONF_IRRADIANCE)
        ids: set[str] = {
            e for e in (*(self.cfg.get(k) for k in weather_keys),
                        *(self.cfg.get(k + BACKUP_SUFFIX) for k in weather_keys),
                        self.cfg.get(CONF_DOORS_CLOSED)) if e
        }
        for z in self.zones:
            for key in (CONF_CONTROL_CLIMATE, CONF_EQUIPMENT_CLIMATE, CONF_HISTORY_TEMPERATURE,
                        CONF_TEMPERATURE, CONF_HUMIDITY, CONF_BOUNDARY, CONF_APPLIANCES_OFF):
                if z.get(key):
                    ids.add(z[key])
            ids.update(src["entity"] for src in (z.get(CONF_HEAT_SOURCES) or []) if src.get("entity"))
            if (z.get(CONF_WINDOWS) or {}).get("override"):
                ids.add(z[CONF_WINDOWS]["override"])
        if self.windows:
            ids.update(e for e in (self.cfg.get(CONF_OUTDOOR_HUMIDITY),
                                   self.cfg.get(CONF_OUTDOOR_HUMIDITY + BACKUP_SUFFIX)) if e)
        return await get_instance(self.hass).async_add_executor_job(
            lambda: history.get_significant_states(
                self.hass, start, end, list(ids), None,
                include_start_time_state=True, significant_changes_only=False,
                minimal_response=False, no_attributes=False,
            )
        )

    async def async_rebuild_param_history(self, days: int = BACKFILL_DAYS) -> int:
        """Replay recorder history through fresh copies of the models to recover how
        the curves moved, snapshotting every few hours. The live models are untouched."""
        end = dt_util.utcnow()
        start = end - timedelta(days=days)
        states = await self._fetch_history(start, end)
        fresh = {n: ZoneModel(prior=m.prior, forgetting=m.lam, extras=m.extras, wall=m.wall)
                 for n, m in self.models.items()}
        rebuilt: dict[str, list[dict[str, Any]]] = {n: [] for n in fresh}
        await self.hass.async_add_executor_job(
            lambda: self._replay(states, start, end, models=fresh,
                                 snap=lambda t: self._snapshot_params(t, fresh, "replayed", rebuilt)))
        for name, snaps in rebuilt.items():
            live = [x for x in self.param_history.get(name, []) if x.get("src") == "live"]
            first_live = live[0]["t"] if live else float("inf")
            self.param_history[name] = [x for x in snaps if x["t"] < first_live] + live
        self.param_history_rebuilt = True
        self._outputs_dirty = True
        await self.async_save()
        return sum(len(v) for v in rebuilt.values())

    async def async_backfill(self, days: int = BACKFILL_DAYS) -> dict[str, Any]:
        """Replay recorder history through the learner."""
        if self.backfill_running:
            return {"status": "already_running"}
        self.backfill_running = True
        self._outputs_dirty = True
        try:
            end = dt_util.utcnow()
            start = end - timedelta(days=days)
            states = await self._fetch_history(start, end)
            summary = await self.hass.async_add_executor_job(self._replay, states, start, end)
            self.backfilled_at = dt_util.utcnow().isoformat()
            self.backfill_summary = summary
            await self.async_save()
            _LOGGER.info("Thermal model backfill finished: %s", summary)
            return summary
        finally:
            self.backfill_running = False
            self._outputs_dirty = True
            await self.async_request_refresh()

    def _replay(self, states: dict[str, list[State]], start: datetime, end: datetime,
                models: dict[str, ZoneModel] | None = None, snap: Any = None) -> dict[str, Any]:
        models = models if models is not None else self.models
        lat, lon = self.hass.config.latitude, self.hass.config.longitude

        class Series:
            def __init__(self, sts: list[State]) -> None:
                self.items = sorted(sts or [], key=lambda st: st.last_updated)
                self.i = -1

            def at(self, t: datetime) -> State | None:
                while self.i + 1 < len(self.items) and self.items[self.i + 1].last_updated <= t:
                    self.i += 1
                return self.items[self.i] if self.i >= 0 else None

        series = {eid: Series(sts) for eid, sts in states.items()}

        def get(eid: str | None, t: datetime) -> State | None:
            return series[eid].at(t) if eid and eid in series else None

        def val(eid: str | None, t: datetime) -> float | None:
            st = get(eid, t)
            return _num(st.state) if st else None

        def weather(key: str, t: datetime) -> float | None:
            v = val(self.cfg.get(key), t)
            backup = self.cfg.get(key + BACKUP_SUFFIX)
            return v if v is not None or not backup else val(backup, t)

        bufs: dict[str, deque[Sample]] = {z[CONF_NAME]: deque(maxlen=BUFFER_MINUTES + 10) for z in self.zones}
        rwall: dict[str, tuple[float | None, float | None]] = {z[CONF_NAME]: (None, None) for z in self.zones}
        src_mem: dict[str, list[bool]] = {}
        roff = {n: OffsetLearner() for n in self.sp_offsets}
        rwin = {n: WindowEstimator.from_config(next(z for z in self.zones if z[CONF_NAME] == n).get(CONF_WINDOWS))
                for n in self.windows}
        win_minutes = {n: 0 for n in rwin}
        counts = {z[CONF_NAME]: {"windows": 0, "rejected_before": models[z[CONF_NAME]].rejected}
                  for z in self.zones}
        t = start.replace(second=0, microsecond=0)
        minute = 0
        while t <= end:
            local = dt_util.as_local(t)
            hour = local.hour + local.minute / 60
            tout = weather(CONF_OUTDOOR_TEMP, t)
            wind = weather(CONF_WIND, t) or 0.0
            ghi = weather(CONF_IRRADIANCE, t) or 0.0
            az, el = sun_position(t, lat, lon)
            solar = facade_irradiance(ghi, az, el)
            tins: dict[str, float | None] = {}
            for z in self.zones:
                tin = val(z.get(CONF_TEMPERATURE) or z.get(CONF_HISTORY_TEMPERATURE), t)
                if tin is None:
                    for key in (CONF_EQUIPMENT_CLIMATE, CONF_CONTROL_CLIMATE):
                        st = get(z.get(key), t)
                        if st is not None:
                            tin = _num(st.attributes.get("current_temperature"))
                            if tin is not None:
                                break
                tins[z[CONF_NAME]] = tin
            door = self._door(get(self.cfg.get(CONF_DOORS_CLOSED), t))
            rh_out = weather(CONF_OUTDOOR_HUMIDITY, t) if rwin else None
            for z in self.zones:
                name = z[CONF_NAME]
                rctl = get(z.get(CONF_CONTROL_CLIMATE), t)
                hp, aux, cool, aux_known, active, known = zone_stage(
                    z, get(z.get(CONF_EQUIPMENT_CLIMATE), t), rctl,
                    tins[name], self.cooling_only, self._offset(name, rctl, tins[name], t.timestamp(), roff),
                )
                others = [v for n, v in tins.items() if n != name and v is not None]
                tins[name] = self._corrected(name, t.timestamp(), tins[name])
                rwall[name] = self._step_wall(models[name], *rwall[name], t.timestamp(), tins[name], tout)
                rh = val(z.get(CONF_HUMIDITY), t)
                win_open = self._window_open(name, z, rwin.get(name), t.timestamp(), hour, rctl,
                                             tins[name], tout, rh, rh_out, lambda e: get(e, t))
                if win_open:
                    win_minutes[name] += 1
                too_early = t.timestamp() < self.history_start.get(name, 0.0)
                bufs[name].append(Sample(
                    t=t.timestamp(), tin=tins[name], tout=tout, wind=wind,
                    tother=sum(others) / len(others) if others else None,
                    tbound=val(z.get(CONF_BOUNDARY), t), solar=solar,
                    hp=hp, aux=aux, cool=cool, rh=rh,
                    hour=hour, aux_known=aux_known, excluded=not known or win_open or too_early,
                    door=door, appliance=self._gain_input(z, lambda e: get(e, t), src_mem),
                    active=active, twall=rwall[name][0],
                ))
            minute += 1
            if minute % LEARN_EVERY_MINUTES == 0:
                for name, buf in bufs.items():
                    model = models[name]
                    w = build_window(list(buf), self.window_minutes)
                    if w is None or w.t_end <= model.last_t:
                        continue  # already learned this stretch
                    if model.update(w.tin, w.inputs, w.rate, w.weight):
                        counts[name]["windows"] += 1
                    model.last_t = w.t_end
                    if minute % 30 == 0:
                        err = replay_error(model, list(buf), 60)
                        if err is not None:
                            model.record_rmse(err)
                if snap is not None:
                    snap(t.timestamp())
            t += timedelta(minutes=1)
        if models is self.models:
            # History saw more holds than the live learner: take what it learned.
            for name, lr in roff.items():
                if lr.count > self.sp_offsets[name].count:
                    self.sp_offsets[name] = lr
        return {
            name: {
                "windows_learned": c["windows"],
                "rejected": models[name].rejected - c["rejected_before"],
                "rmse_1h": round(models[name].rmse_1h, 3) if models[name].rmse_1h else None,
                **({"window_open_hours": round(win_minutes[name] / 60, 1)} if name in win_minutes else {}),
            }
            for name, c in counts.items()
        } | {"days": round((end - start).total_seconds() / 86400, 1)}
