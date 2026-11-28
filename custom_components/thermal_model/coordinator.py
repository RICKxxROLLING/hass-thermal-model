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

from homeassistant.exceptions import HomeAssistantError, TemplateError
from homeassistant.helpers.template import Template

from .const import (
    BEACH_DEFAULTS, BLOCKS, CONF_FORECAST, CONF_OPENINGS, CONF_SCHEDULE_KEY, FORECAST_REFRESH_MINUTES,
    NEXT_BLOCK, OLD_LEAD, OLD_OUTDOOR, OLD_RATE, OLD_RECOVERING, PATH_EVERY, PATH_MINUTES,
    SCHED_AUTO_BAND, SCHED_AWAY, SCHED_BLOCK, SCHED_HOLD, SCHED_MANUAL, SCHED_MAX_LEAD,
    SCHED_SETPOINT, SCORECARD_KEEP, SCORECARD_MAX_MINUTES, SCORECARD_MIN_GAP,
    BACKFILL_DAYS, BUFFER_MINUTES, CONF_BOUNDARY, CONF_CONTROL_CLIMATE,
    CONF_EQUIPMENT_CLIMATE, CONF_HISTORY_TEMPERATURE, CONF_HUMIDITY, CONF_IRRADIANCE,
    CONF_NAME, CONF_OUTDOOR_TEMP, CONF_SOLAR_PRIOR, CONF_TEMPERATURE, CONF_WIND,
    CONF_ZONES, DOMAIN, LEARN_EVERY_MINUTES, READY_MAX_RMSE, READY_MIN_MODE_SAMPLES, READY_MIN_UPDATES,
    SAMPLE_SECONDS, SAVE_EVERY_MINUTES, STORAGE_VERSION, WINDOW_MINUTES, ZONE_PRIORS,
)
from .forecast import Forecast, hour_of
from .model import Inputs, Setpoint, ZoneModel, joint_simulate, joint_time_to, thermostat_path
from .scorecard import Scorecard, old_linear_minutes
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
        # Entries created before v0.2 have no forecast key; give them the Beach default.
        self.cfg.setdefault(CONF_FORECAST, BEACH_DEFAULTS[CONF_FORECAST])
        self.cfg.setdefault(CONF_OPENINGS, [])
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
        self.forecast_raw: list[dict] | None = None
        self._forecast_at = 0.0
        self._last_ghi: float | None = None
        self.schedule: dict[str, Any] = {}
        self.scorecard = Scorecard(keep=SCORECARD_KEEP, min_gap=SCORECARD_MIN_GAP,
                                   max_minutes=SCORECARD_MAX_MINUTES)

    # ---------------- persistence ----------------

    async def async_load(self) -> None:
        data = await self.store.async_load() or {}
        for name, mdata in (data.get("models") or {}).items():
            if name in self.models:
                self.models[name].load_dict(mdata)
        self.backfilled_at = data.get("backfilled_at")
        self.backfill_summary = data.get("backfill_summary", {})
        self.scorecard.load_dict(data.get("scorecard"))

    def _store_data(self) -> dict[str, Any]:
        return {
            "models": {n: m.to_dict() for n, m in self.models.items()},
            "backfilled_at": self.backfilled_at,
            "backfill_summary": self.backfill_summary,
            "scorecard": self.scorecard.to_dict(),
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
        self._last_ghi = ghi
        az, el = sun_position(now, self.hass.config.latitude, self.hass.config.longitude)
        solar = facade_irradiance(ghi, az, el)
        tins = {z[CONF_NAME]: self._zone_tin(z) for z in self.zones}
        opened = any(
            (st := self._state(e)) is not None and st.state == "on"
            for e in (self.cfg.get(CONF_OPENINGS) or [])
        )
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
                excluded=opened,
            )
        return out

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
                w = build_window(list(buf), WINDOW_MINUTES)
                if w is not None and w.t_end > model.last_t:
                    model.update(w.tin, w.inputs, w.rate, w.weight)
                    model.last_t = w.t_end
                err = replay_error(model, list(buf), 60)
                if err is not None:
                    model.record_rmse(err)

        new_recovery = self._observe_scorecard(samples, prev)

        if time.monotonic() - self._forecast_at > FORECAST_REFRESH_MINUTES * 60 or self.forecast_raw is None:
            await self._refresh_forecast()

        if self.data is None or self._outputs_dirty or learn_tick or new_recovery:
            self._outputs_dirty = False
            self.schedule = self._read_schedule()
            outputs = await self.hass.async_add_executor_job(self._compute_outputs, samples, self.schedule)
            for z in self.zones:
                zo = outputs.get(z[CONF_NAME], {})
                self.scorecard.fill_new_prediction(
                    z[CONF_NAME], zo.get("time_to_target"), zo.get("time_to_target_p90"))
            for name in self.models:
                if name in outputs:
                    outputs[name]["scorecard"] = self.scorecard.stats(name)
        else:
            outputs = self.data
        if time.monotonic() - self._last_save > SAVE_EVERY_MINUTES * 60:
            await self.async_save()
        return outputs

    # ---------------- forecast ----------------

    async def _refresh_forecast(self) -> None:
        entity = self.cfg.get(CONF_FORECAST)
        self._forecast_at = time.monotonic()
        if not entity or self.hass.states.get(entity) is None:
            return
        try:
            resp = await self.hass.services.async_call(
                "weather", "get_forecasts", {"entity_id": entity, "type": "hourly"},
                blocking=True, return_response=True,
            )
        except (HomeAssistantError, ValueError) as err:
            _LOGGER.debug("Forecast fetch failed: %s", err)
            return
        fc = (resp or {}).get(entity, {}).get("forecast")
        if fc:
            self.forecast_raw = fc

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
        out: dict[str, Any] = {
            "block": block,
            "next_block": nb,
            "block_end": end.isoformat(),
            "minutes_left": max(0.0, (end - now).total_seconds() / 60.0),
            "hold": self._bool(SCHED_HOLD),
            "max_lead": self._value(SCHED_MAX_LEAD) or 120.0,
            "zones": {},
        }
        for z in self.zones:
            key = self._schedule_key(z)
            ctl = self._state(z.get(CONF_CONTROL_CLIMATE))
            mode = ctl.state if ctl is not None else None
            band = None
            if mode == "heat_cool":
                try:
                    raw = Template(SCHED_AUTO_BAND.format(key=key, block=nb), self.hass).async_render(
                        parse_result=False)
                    lo, hi = (float(v) for v in str(raw).split(","))
                    band = (lo, hi)
                except (TemplateError, ValueError, TypeError) as err:
                    _LOGGER.debug("auto_band render failed for %s: %s", key, err)
            out["zones"][z[CONF_NAME]] = {
                "key": key,
                "mode": mode,
                "setpoint": self._value(SCHED_SETPOINT.format(key=key, block=nb)),
                "band": band,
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
            running = s.hp > 0.5 or s.aux > 0.5 or s.cool > 0.5
            was_running = p is not None and (p.hp > 0.5 or p.aux > 0.5 or p.cool > 0.5)
            mode, target = self._zone_target(z, s.tin) if s.tin is not None else (None, None)
            old = None
            if mode in ("heat", "cool") and target is not None and s.tin is not None:
                need = (target - s.tin) if mode == "heat" else (s.tin - target)
                old = self._old_prediction(z, mode, need)
            before = name in self.scorecard.active
            self.scorecard.observe(name, s.t, s.tin, running, s.aux > 0.5, mode, target,
                                   was_running, old)
            if not before and name in self.scorecard.active:
                started = True
        return started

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
                out[n] = Inputs(
                    tout=tout, wind=wind, tother=s.tother, tbound=s.tbound, solar=solar,
                    hp=st.get("hp", s.hp), aux=st.get("aux", s.aux), cool=st.get("cool", s.cool),
                    rh=s.rh if s.rh is not None else 50.0, hour=hour,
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
        cur = Setpoint(0, mode, low=zs.get("cur_temp") if mode == "heat" else zs.get("cur_low"),
                       high=zs.get("cur_temp") if mode == "cool" else zs.get("cur_high"))
        plans = [cur]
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

    def _compute_outputs(self, samples: dict[str, Sample], sched: dict[str, Any] | None = None) -> dict[str, Any]:
        sched = sched or {}
        out: dict[str, Any] = {}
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
            }
            fit_ok = (model.updates >= READY_MIN_UPDATES
                      and model.rmse_1h is not None and model.rmse_1h <= READY_MAX_RMSE)
            zo["heat_ready"] = fit_ok and model.hp_samples + model.aux_samples >= READY_MIN_MODE_SAMPLES
            zo["aux_ready"] = fit_ok and model.aux_samples >= READY_MIN_MODE_SAMPLES / 3
            zo["cool_ready"] = fit_ok and model.cool_samples >= READY_MIN_MODE_SAMPLES
            zo["drift_ready"] = fit_ok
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
                    res = joint_time_to(self.models, tins, fn, name, target, 480, draws=20)
                    zo["time_to_target"] = res["minutes"]
                    zo["time_to_target_p10"] = res["p10"]
                    zo["time_to_target_p90"] = res["p90"]
                    if mode == "heat":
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
                    res = joint_time_to(self.models, tins, fn, name, tgt, 480, draws=20)
                    lead_c, lead_90 = res["minutes"], res["p90"] or res["minutes"]
                    nb.update(lead=lead_c, lead_p10=res["p10"], lead_p90=res["p90"])
                    if d == "heat":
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
                out[name]["outdoor_path"] = outdoor

        out["_meta"] = {
            "backfilled_at": self.backfilled_at,
            "backfill_running": self.backfill_running,
            "backfill_summary": self.backfill_summary,
            "forecast": fc is not None,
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
