"""Phase 5: switch-over readiness and live control decisions. Pure Python.

The model never touches a thermostat directly. When Riley flips a mode to live,
it takes over exactly the decisions the old automations make today:

* schedule recovery — turning on `input_boolean.hvac_<floor>_recovering`, which
  Apply Schedule already turns into the next block's setpoints (Smart Recovery's
  own start branch stands down while the model is in control of that floor);
* return home — turning a floor's away flag off ahead of the earliest ETA, and
  back on if nobody turns up.

Anything wrong (model drifting, sensors missing, integration down) drops the
floor out of control, and Smart Recovery's existing logic takes over again.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass
from typing import Any

READY_MIN_RECOVERIES = 15
READY_MAX_MEDIAN = 15.0        # minutes
READY_MAX_P90 = 30.0           # minutes
READY_MAX_RMSE = 1.0           # °F, 1-hour-ahead
FALLBACK_MAX_RMSE = 1.5        # °F: worse than this and the model hands back control
RETURN_GRACE_MINUTES = 90      # re-arm away if nobody is home this long after the ETA


def _p90(v: list[float]) -> float | None:
    if not v:
        return None
    v = sorted(v)
    return v[min(len(v) - 1, int(0.9 * len(v)))]


def mode_readiness(events: list[dict[str, Any]], mode: str, rmse: dict[str, float | None]) -> dict[str, Any]:
    """Whether the model has earned control of `mode` ("heat" or "cool").

    Counts scored recoveries on both floors in that mode. Aux is never a gate:
    heat recoveries with or without aux count the same.
    """
    evs = [e for e in events if e.get("outcome") == "reached" and e.get("mode") == mode
           and e.get("pred_new") is not None and e.get("actual") is not None]
    errs = [abs(e["pred_new"] - e["actual"]) for e in evs]
    med = statistics.median(errs) if errs else None
    p90 = _p90(errs)
    worst_rmse = max((r for r in rmse.values() if r is not None), default=None)
    checks = {
        "recoveries": len(evs) >= READY_MIN_RECOVERIES,
        "median": med is not None and med <= READY_MAX_MEDIAN,
        "p90": p90 is not None and p90 <= READY_MAX_P90,
        "rmse": worst_rmse is not None and worst_rmse <= READY_MAX_RMSE,
    }
    return {
        "ready": all(checks.values()),
        "recoveries": len(evs),
        "needs_recoveries": READY_MIN_RECOVERIES,
        "median_error": round(med, 1) if med is not None else None,
        "needs_median_below": READY_MAX_MEDIAN,
        "p90_error": round(p90, 1) if p90 is not None else None,
        "needs_p90_below": READY_MAX_P90,
        "worst_rmse": round(worst_rmse, 3) if worst_rmse is not None else None,
        "needs_rmse_below": READY_MAX_RMSE,
        "checks": checks,
        "aux_recoveries": sum(1 for e in evs if (e.get("aux_minutes") or 0) > 0),
    }


@dataclass
class ZoneControlInput:
    direction: str | None          # heat / cool for the next block (or the return), None if nothing to do
    live_heat: bool
    live_cool: bool
    tin: float | None
    rmse: float | None
    drift_ready: bool
    thermostat_mode: str | None    # heat / cool / heat_cool / off
    recovering: bool
    manual: bool
    away: bool
    hold: bool


def in_control(z: ZoneControlInput) -> tuple[bool, str]:
    """Is the model in charge of this floor right now, and why (not)."""
    if not (z.live_heat or z.live_cool):
        return False, "shadow"
    ok, why = _healthy(z)
    if not ok:
        return False, why
    if z.direction is None:
        return True, "in control (nothing to recover)"
    if (z.direction == "heat" and not z.live_heat) or (z.direction == "cool" and not z.live_cool):
        return False, f"{z.direction}ing is still shadow"
    return True, "in control"


def _healthy(z: ZoneControlInput) -> tuple[bool, str]:
    if z.tin is None:
        return False, "fallback: no indoor temperature"
    if not z.drift_ready:
        return False, "fallback: model not fitted"
    if z.rmse is None or z.rmse > FALLBACK_MAX_RMSE:
        return False, f"fallback: 1-hour error {z.rmse} °F above {FALLBACK_MAX_RMSE}"
    if z.thermostat_mode not in ("heat", "cool", "heat_cool"):
        return False, f"thermostat {z.thermostat_mode}"
    return True, "in control"


def should_start_recovery(z: ZoneControlInput, decision_now: bool) -> bool:
    """Turn the floor's recovering flag on now? Mirrors Smart Recovery's own conditions."""
    ok, _ = in_control(z)
    return (ok and z.direction is not None and decision_now and not z.recovering
            and not z.manual and not z.away and not z.hold)


def should_release_away(z: ZoneControlInput, return_would_start: bool, someone_home: bool) -> bool:
    """Lift this floor's away setback ahead of someone's return?"""
    ok, _ = in_control(z)
    return ok and z.away and not z.hold and return_would_start and not someone_home


def should_rearm_away(released_eta: float | None, now: float, someone_home: bool, away: bool) -> bool:
    """The model lifted away for a return that hasn't happened: put the setback back."""
    if released_eta is None or someone_home or away:
        return False
    return now > released_eta + RETURN_GRACE_MINUTES * 60


SETBACK_RAISE_MAX = 18.0


def setback_raise(z: ZoneControlInput, ok: bool, someone_home: bool, setback: float | None,
                  limit: float | None) -> float:
    """Live dynamic setback: how far to pull the away setpoint toward comfort.

    Signed, as `input_number.hvac_<floor>_setback_raise` holds it: positive raises
    the away heat setpoint, negative lowers the away cool setpoint. The away limits
    themselves (60/78) are never written: the schedule script adds this on top of
    them only while the floor's Model in control sensor is on, so any dropout
    falls straight back to the plain limits. Never deeper than the limit.
    """
    if not (ok and z.away and not someone_home and not z.manual and not z.hold):
        return 0.0
    if setback is None or limit is None or z.direction not in ("heat", "cool"):
        return 0.0
    if (z.direction == "heat" and not z.live_heat) or (z.direction == "cool" and not z.live_cool):
        return 0.0
    if z.direction == "heat":
        r = max(0.0, setback - limit)
    else:
        r = min(0.0, setback - limit)
    r = max(-SETBACK_RAISE_MAX, min(SETBACK_RAISE_MAX, r))
    return round(r * 2) / 2
