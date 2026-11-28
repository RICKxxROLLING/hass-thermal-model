"""Sampling, learning and prediction loop for the Thermal Model integration.

Shadow mode only: this coordinator reads states and publishes predictions. It
never calls a climate service.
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

from .const import (
    BACKFILL_DAYS, BUFFER_MINUTES, CONF_BOUNDARY, CONF_CONTROL_CLIMATE,
    CONF_EQUIPMENT_CLIMATE, CONF_HISTORY_TEMPERATURE, CONF_HUMIDITY, CONF_IRRADIANCE,
    CONF_NAME, CONF_OUTDOOR_TEMP, CONF_SOLAR_PRIOR, CONF_TEMPERATURE, CONF_WIND,
    CONF_ZONES, DOMAIN, LEARN_EVERY_MINUTES, READY_MAX_RMSE, READY_MIN_MODE_SAMPLES, READY_MIN_UPDATES,
    SAMPLE_SECONDS, SAVE_EVERY_MINUTES, STORAGE_VERSION, WINDOW_MINUTES, ZONE_PRIORS,
)
from .model import Inputs, ZoneModel, joint_simulate, joint_time_to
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
        self.zones: list[dict[str, Any]] = self.cfg[CONF_ZONES]
        self.models: dict[str, ZoneModel] = {}
        for z in self.zones:
            prior = dict(ZONE_PRIORS.get(z[CONF_NAME], {}))
            for face, w in (z.get(CONF_SOLAR_PRIOR) or {}).items():
                prior[f"solar_{face}"] = (float(w), 0.2 if face == "n" else 1.0)
            self.models[z[CONF_NAME]] = ZoneModel(prior=prior)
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

    # ---------------- persistence ----------------

    async def async_load(self) -> None:
        data = await self.store.async_load() or {}
        for name, mdata in (data.get("models") or {}).items():
            if name in self.models:
                self.models[name].load_dict(mdata)
        self.backfilled_at = data.get("backfilled_at")
        self.backfill_summary = data.get("backfill_summary", {})

    def _store_data(self) -> dict[str, Any]:
        return {
            "models": {n: m.to_dict() for n, m in self.models.items()},
            "backfilled_at": self.backfilled_at,
            "backfill_summary": self.backfill_summary,
        }

    async def async_save(self) -> None:
        await self.store.async_save(self._store_data())
        self._last_save = time.monotonic()

    def reset_zone(self, name: str) -> None:
        old = self.models[name]
        self.models[name] = ZoneModel(prior=old.prior, forgetting=old.lam)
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

    def _sample_now(self) -> dict[str, Sample]:
        now = dt_util.utcnow()
        local = dt_util.as_local(now)
        hour = local.hour + local.minute / 60
        tout = self._value(self.cfg.get(CONF_OUTDOOR_TEMP))
        wind = self._value(self.cfg.get(CONF_WIND)) or 0.0
        ghi = self._value(self.cfg.get(CONF_IRRADIANCE)) or 0.0
        az, el = sun_position(now, self.hass.config.latitude, self.hass.config.longitude)
        solar = facade_irradiance(ghi, az, el)
        tins = {z[CONF_NAME]: self._zone_tin(z) for z in self.zones}
        out: dict[str, Sample] = {}
        for z in self.zones:
            name = z[CONF_NAME]
            hp, aux, cool, aux_known = stage_from_states(
                self._state(z.get(CONF_EQUIPMENT_CLIMATE)), self._state(z.get(CONF_CONTROL_CLIMATE))
            )
            others = [v for n, v in tins.items() if n != name and v is not None]
            out[name] = Sample(
                t=now.timestamp(), tin=tins[name], tout=tout, wind=wind,
                tother=sum(others) / len(others) if others else None,
                tbound=self._value(z.get(CONF_BOUNDARY)),
                solar=solar, hp=hp, aux=aux, cool=cool,
                rh=self._value(z.get(CONF_HUMIDITY)), hour=hour, aux_known=aux_known,
            )
        return out

    # ---------------- main loop ----------------

    async def _async_update_data(self) -> dict[str, Any]:
        samples = self._sample_now()
        for name, s in samples.items():
            self.buffers[name].append(s)
        self._tick += 1
        if self._tick % LEARN_EVERY_MINUTES == 0 and not self.backfill_running:
            for name, buf in self.buffers.items():
                model = self.models[name]
                w = build_window(list(buf), WINDOW_MINUTES)
                if w is not None and w.t_end > model.last_t:
                    model.update(w.tin, w.inputs, w.rate, w.weight)
                    model.last_t = w.t_end
                err = replay_error(model, list(buf), 60)
                if err is not None:
                    model.record_rmse(err)
        if self.data is None or self._outputs_dirty or self._tick % LEARN_EVERY_MINUTES == 0:
            self._outputs_dirty = False
            outputs = await self.hass.async_add_executor_job(self._compute_outputs, samples)
        else:
            outputs = self.data
        if time.monotonic() - self._last_save > SAVE_EVERY_MINUTES * 60:
            await self.async_save()
        return outputs

    def _inputs_from_sample(self, s: Sample, **override: Any) -> Inputs:
        x = Inputs(
            tout=s.tout if s.tout is not None else 60.0, wind=s.wind, tother=s.tother,
            tbound=s.tbound, solar=dict(s.solar), hp=s.hp, aux=s.aux, cool=s.cool,
            rh=s.rh if s.rh is not None else 50.0, hour=s.hour,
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
        if mode == "heat":
            return "heat", _num(st.attributes.get("temperature"))
        if mode == "cool":
            return "cool", _num(st.attributes.get("temperature"))
        if mode == "heat_cool":
            lo = _num(st.attributes.get("target_temp_low"))
            hi = _num(st.attributes.get("target_temp_high"))
            if lo is not None and tin < lo:
                return "heat", lo
            if hi is not None and tin > hi:
                return "cool", hi
            return "heat_cool", None
        return mode, None

    def _compute_outputs(self, samples: dict[str, Sample]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        tins = {n: s.tin for n, s in samples.items()}
        have_all = all(v is not None and samples[n].tout is not None for n, v in tins.items())
        held = {n: self._inputs_from_sample(s) for n, s in samples.items()}
        temp_60: dict[str, float] = {}
        if have_all:
            temp_60, _ = joint_simulate(self.models, tins, held, 60)

        for z in self.zones:
            name = z[CONF_NAME]
            s = samples[name]
            model = self.models[name]
            zo: dict[str, Any] = {
                "tin": s.tin,
                "stage": stage_name(s.hp, s.aux, s.cool),
                "aux_known": s.aux_known,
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
            }
            fit_ok = (model.updates >= READY_MIN_UPDATES
                      and model.rmse_1h is not None and model.rmse_1h <= READY_MAX_RMSE)
            zo["heat_ready"] = fit_ok and model.hp_samples + model.aux_samples >= READY_MIN_MODE_SAMPLES
            zo["aux_ready"] = fit_ok and model.aux_samples >= READY_MIN_MODE_SAMPLES / 3
            zo["cool_ready"] = fit_ok and model.cool_samples >= READY_MIN_MODE_SAMPLES
            zo["drift_ready"] = fit_ok
            # Ready = the mode the house is in right now has enough evidence.
            season_cool = s.tout is not None and s.tout >= 66
            zo["ready"] = zo["cool_ready"] if season_cool else zo["heat_ready"]
            if s.tin is None or s.tout is None:
                out[name] = zo
                continue
            off = self._inputs_from_sample(s, hp=0.0, aux=0.0, cool=0.0)
            zo["free_float"] = model.free_float(off)
            zo["temp_in_60"] = temp_60.get(name)
            zo["heat_rate"] = model.rate(s.tin, self._inputs_from_sample(s, hp=1.0, aux=0.0, cool=0.0))
            zo["heat_rate_aux"] = model.rate(s.tin, self._inputs_from_sample(s, hp=1.0, aux=1.0, cool=0.0))
            zo["cool_rate"] = model.rate(s.tin, self._inputs_from_sample(s, hp=0.0, aux=0.0, cool=1.0))
            zo["drift_rate"] = model.rate(s.tin, off)

            mode, target = self._zone_target(z, s.tin)
            zo["target_mode"], zo["target"] = mode, target
            if have_all and target is not None and mode in ("heat", "cool"):
                need = (target - s.tin) if mode == "heat" else (s.tin - target)
                if need <= 0.2:
                    zo["time_to_target"] = 0
                else:
                    sim_inputs = {}
                    for oz in self.zones:
                        on = oz[CONF_NAME]
                        o_mode, _ = self._zone_target(oz, tins[on])
                        if on == name:
                            o_mode = mode
                        sim_inputs[on] = self._inputs_from_sample(
                            samples[on],
                            hp=1.0 if o_mode == "heat" else 0.0,
                            aux=0.0,
                            cool=1.0 if o_mode == "cool" else 0.0,
                        )
                    res = joint_time_to(self.models, tins, sim_inputs, name, target, 480, draws=20)
                    zo["time_to_target"] = res["minutes"]
                    zo["time_to_target_p10"] = res["p10"]
                    zo["time_to_target_p90"] = res["p90"]
                    if mode == "heat":
                        aux_inputs = dict(sim_inputs)
                        aux_inputs[name] = self._inputs_from_sample(samples[name], hp=1.0, aux=1.0, cool=0.0)
                        _, hit = joint_simulate(self.models, tins, aux_inputs, 480, stop=(name, target))
                        zo["time_to_target_with_aux"] = hit
            out[name] = zo
        out["_meta"] = {
            "backfilled_at": self.backfilled_at,
            "backfill_running": self.backfill_running,
            "backfill_summary": self.backfill_summary,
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

        inputs = {}
        for n, s in latest.items():
            override = stage(mode) if n == zone else stage(other_mode)
            inputs[n] = self._inputs_from_sample(s, **override)
        res = joint_time_to(self.models, tins, inputs, zone, target, max_minutes, draws=30)
        return {
            "zone": zone,
            "mode": mode,
            "from": round(tins[zone], 2),
            "target": target,
            "minutes": res["minutes"],
            "p10": res["p10"],
            "p90": res["p90"],
            "model_ready": self.data.get(zone, {}).get("ready") if self.data else False,
        }

    # ---------------- backfill from recorder ----------------

    async def async_backfill(self, days: int = BACKFILL_DAYS) -> dict[str, Any]:
        """Replay recorder history through the learner."""
        from homeassistant.components.recorder import get_instance, history

        if self.backfill_running:
            return {"status": "already_running"}
        self.backfill_running = True
        self._outputs_dirty = True
        try:
            end = dt_util.utcnow()
            start = end - timedelta(days=days)
            ids: set[str] = {
                e for e in (self.cfg.get(CONF_OUTDOOR_TEMP), self.cfg.get(CONF_WIND),
                            self.cfg.get(CONF_IRRADIANCE)) if e
            }
            for z in self.zones:
                for key in (CONF_CONTROL_CLIMATE, CONF_EQUIPMENT_CLIMATE, CONF_HISTORY_TEMPERATURE,
                            CONF_TEMPERATURE, CONF_HUMIDITY, CONF_BOUNDARY):
                    if z.get(key):
                        ids.add(z[key])
            states = await get_instance(self.hass).async_add_executor_job(
                lambda: history.get_significant_states(
                    self.hass, start, end, list(ids), None,
                    include_start_time_state=True, significant_changes_only=False,
                    minimal_response=False, no_attributes=False,
                )
            )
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

    def _replay(self, states: dict[str, list[State]], start: datetime, end: datetime) -> dict[str, Any]:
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

        bufs: dict[str, deque[Sample]] = {z[CONF_NAME]: deque(maxlen=BUFFER_MINUTES + 10) for z in self.zones}
        counts = {z[CONF_NAME]: {"windows": 0, "rejected_before": self.models[z[CONF_NAME]].rejected}
                  for z in self.zones}
        t = start.replace(second=0, microsecond=0)
        minute = 0
        while t <= end:
            local = dt_util.as_local(t)
            hour = local.hour + local.minute / 60
            tout = val(self.cfg.get(CONF_OUTDOOR_TEMP), t)
            wind = val(self.cfg.get(CONF_WIND), t) or 0.0
            ghi = val(self.cfg.get(CONF_IRRADIANCE), t) or 0.0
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
            for z in self.zones:
                name = z[CONF_NAME]
                hp, aux, cool, aux_known = stage_from_states(
                    get(z.get(CONF_EQUIPMENT_CLIMATE), t), get(z.get(CONF_CONTROL_CLIMATE), t)
                )
                others = [v for n, v in tins.items() if n != name and v is not None]
                bufs[name].append(Sample(
                    t=t.timestamp(), tin=tins[name], tout=tout, wind=wind,
                    tother=sum(others) / len(others) if others else None,
                    tbound=val(z.get(CONF_BOUNDARY), t), solar=solar,
                    hp=hp, aux=aux, cool=cool, rh=val(z.get(CONF_HUMIDITY), t),
                    hour=hour, aux_known=aux_known,
                ))
            minute += 1
            if minute % LEARN_EVERY_MINUTES == 0:
                for name, buf in bufs.items():
                    model = self.models[name]
                    w = build_window(list(buf), WINDOW_MINUTES)
                    if w is None or w.t_end <= model.last_t:
                        continue  # already learned this stretch
                    if model.update(w.tin, w.inputs, w.rate, w.weight):
                        counts[name]["windows"] += 1
                    model.last_t = w.t_end
                    if minute % 30 == 0:
                        err = replay_error(model, list(buf), 60)
                        if err is not None:
                            model.record_rmse(err)
            t += timedelta(minutes=1)
        return {
            name: {
                "windows_learned": c["windows"],
                "rejected": self.models[name].rejected - c["rejected_before"],
                "rmse_1h": round(self.models[name].rmse_1h, 3) if self.models[name].rmse_1h else None,
            }
            for name, c in counts.items()
        } | {"days": round((end - start).total_seconds() / 86400, 1)}
