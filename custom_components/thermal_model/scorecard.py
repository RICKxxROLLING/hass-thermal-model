"""Head-to-head recovery scorecard: new model vs the old linear rate model.

A recovery starts when a zone's equipment switches on with the zone at least
`min_gap` away from its setpoint. The setpoint change and the equipment report
can land a few minutes apart (HomeKit vs the ecobee cloud poll), so a run that
started up to `start_window` minutes ago still qualifies, timed from when it
actually began. Both models' predictions are frozen when it's picked up.

It counts as reached when the zone gets within `reach_tol` of the setpoint, or
when the equipment shuts off within `stop_tol` of it — the ecobee stops on its
own reading, which the cloud often reports a few tenths short. Switching the zone
off within `stop_tol` also counts: IR units (Cielo) have no running report, and the
learning-test scripts turn them off the moment the room reaches target. Pure Python.
"""

from __future__ import annotations

import statistics
from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class Recovery:
    zone: str
    t0: float
    mode: str               # heat / cool
    tin0: float
    target: float
    pred_new: float | None = None
    pred_new_p90: float | None = None
    pred_raw: float | None = None      # before the self-correction (calibration.py)
    pred_old: float | None = None
    aux_minutes: int = 0
    actual: float | None = None
    outcome: str = "running"   # running / reached / aborted


@dataclass
class Scorecard:
    keep: int = 60
    min_gap: float = 1.0
    max_minutes: float = 600
    start_window: float = 6.0
    reach_tol: float = 0.2
    stop_tol: float = 0.6
    active: dict[str, Recovery] = field(default_factory=dict)
    events: list[dict[str, Any]] = field(default_factory=list)

    def observe(
        self, zone: str, now: float, tin: float | None, running: bool, aux: bool,
        mode: str | None, target: float | None, was_running: bool,
        old_prediction: float | None,
        run_start: float | None = None, tin_at_start: float | None = None,
    ) -> None:
        """Feed one 1-minute observation for a zone."""
        rec = self.active.get(zone)
        if rec is not None:
            if tin is not None and mode != rec.mode and mode not in ("heat", "cool"):
                # Switched off (by a script or person) at the moment it got there: the
                # IR units have no running report, so the off command is the stop.
                gap = (rec.target - tin) if rec.mode == "heat" else (tin - rec.target)
                if gap <= self.stop_tol:
                    rec.actual = (now - rec.t0) / 60.0
                    self._finish(zone, now, "reached")
                    return
            if tin is None or mode != rec.mode or target is None or abs(target - rec.target) > 0.5:
                self._finish(zone, now, "aborted")
                return
            if aux:
                rec.aux_minutes += 1
            gap = (rec.target - tin) if rec.mode == "heat" else (tin - rec.target)
            stopped = was_running and not running
            reached = gap <= self.reach_tol or (stopped and gap <= self.stop_tol)
            if reached:
                rec.actual = (now - rec.t0) / 60.0
                self._finish(zone, now, "reached")
            elif (now - rec.t0) / 60.0 > self.max_minutes:
                self._finish(zone, now, "aborted")
            return
        if not running or tin is None or target is None or mode not in ("heat", "cool"):
            return
        t0, tin0 = now, tin
        if was_running:
            # Already running: only pick it up if it began moments ago (late setpoint report).
            if run_start is None or (now - run_start) / 60.0 > self.start_window:
                return
            t0 = run_start
            tin0 = tin_at_start if tin_at_start is not None else tin
        gap = (target - tin0) if mode == "heat" else (tin0 - target)
        if gap < self.min_gap:
            return
        self.active[zone] = Recovery(zone=zone, t0=t0, mode=mode, tin0=tin0, target=target,
                                     pred_old=old_prediction)

    def fill_new_prediction(self, zone: str, minutes: float | None, p90: float | None,
                            raw: float | None = None) -> None:
        rec = self.active.get(zone)
        if rec is not None and rec.pred_new is None and minutes is not None:
            rec.pred_new = minutes
            rec.pred_new_p90 = p90
            rec.pred_raw = raw if raw is not None else minutes

    def _finish(self, zone: str, now: float, outcome: str) -> None:
        rec = self.active.pop(zone)
        rec.outcome = outcome
        if outcome == "reached":
            self.events.append(asdict(rec))
            self.events = self.events[-self.keep:]

    def stats(self, zone: str, events: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        evs = [e for e in (self.events if events is None else events) if e["zone"] == zone and e["outcome"] == "reached"]
        new_err = [abs(e["pred_new"] - e["actual"]) for e in evs if e["pred_new"] is not None]
        old_err = [abs(e["pred_old"] - e["actual"]) for e in evs if e["pred_old"] is not None]
        both = [e for e in evs if e["pred_new"] is not None and e["pred_old"] is not None]
        wins = sum(1 for e in both if abs(e["pred_new"] - e["actual"]) < abs(e["pred_old"] - e["actual"]))

        def p90(v: list[float]) -> float | None:
            if not v:
                return None
            v = sorted(v)
            return round(v[min(len(v) - 1, int(0.9 * len(v)))], 1)

        active = self.active.get(zone)
        return {
            "recoveries": len(evs),
            "new_median_error": round(statistics.median(new_err), 1) if new_err else None,
            "old_median_error": round(statistics.median(old_err), 1) if old_err else None,
            "new_p90_error": p90(new_err),
            "old_p90_error": p90(old_err),
            "new_wins": wins,
            "head_to_head": len(both),
            "running": asdict(active) if active else None,
            "last": [
                {k: (round(v, 1) if isinstance(v, float) else v) for k, v in e.items()
                 if k in ("t0", "mode", "tin0", "target", "actual", "pred_new", "pred_raw", "pred_old",
                          "aux_minutes")}
                for e in evs[-8:]
            ],
        }

    def to_dict(self) -> dict[str, Any]:
        return {"events": self.events}

    def load_dict(self, data: dict[str, Any] | None) -> None:
        self.events = list((data or {}).get("events", []))[-self.keep:]


def old_linear_minutes(
    needed: float, outdoor: float | None, slope: float | None, intercept: float | None,
) -> float | None:
    """The retired Smart Recovery estimate: needed ÷ |slope·outdoor + intercept| (floor 0.2 °F/h)."""
    if needed <= 0:
        return 0.0
    if outdoor is None or slope is None or intercept is None:
        return None
    rate = abs(slope * outdoor + intercept)
    return needed / max(rate, 0.2) * 60.0
