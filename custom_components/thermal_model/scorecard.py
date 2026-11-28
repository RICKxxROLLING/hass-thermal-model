"""Head-to-head recovery scorecard: new model vs the old linear rate model.

A recovery starts when a zone's equipment switches on with the zone at least
SCORECARD_MIN_GAP away from its setpoint. At that moment both models'
predictions of the run time are frozen; when the zone reaches the setpoint the
actual time is recorded and each model's error scored. Pure Python.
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
    pred_old: float | None = None
    aux_minutes: int = 0
    actual: float | None = None
    outcome: str = "running"   # running / reached / aborted


@dataclass
class Scorecard:
    keep: int = 60
    min_gap: float = 1.0
    max_minutes: float = 600
    active: dict[str, Recovery] = field(default_factory=dict)
    events: list[dict[str, Any]] = field(default_factory=list)

    def observe(
        self, zone: str, now: float, tin: float | None, running: bool, aux: bool,
        mode: str | None, target: float | None, was_running: bool,
        old_prediction: float | None,
    ) -> None:
        """Feed one 1-minute observation for a zone."""
        rec = self.active.get(zone)
        if rec is not None:
            if tin is None or mode != rec.mode or target is None or abs(target - rec.target) > 0.5:
                self._finish(zone, now, "aborted")
                return
            if aux:
                rec.aux_minutes += 1
            reached = (tin >= rec.target - 0.2) if rec.mode == "heat" else (tin <= rec.target + 0.2)
            if reached:
                rec.actual = (now - rec.t0) / 60.0
                self._finish(zone, now, "reached")
            elif (now - rec.t0) / 60.0 > self.max_minutes:
                self._finish(zone, now, "aborted")
            return
        if not running or was_running or tin is None or target is None or mode not in ("heat", "cool"):
            return
        gap = (target - tin) if mode == "heat" else (tin - target)
        if gap < self.min_gap:
            return
        self.active[zone] = Recovery(zone=zone, t0=now, mode=mode, tin0=tin, target=target,
                                     pred_old=old_prediction)

    def fill_new_prediction(self, zone: str, minutes: float | None, p90: float | None) -> None:
        rec = self.active.get(zone)
        if rec is not None and rec.pred_new is None and minutes is not None:
            rec.pred_new = minutes
            rec.pred_new_p90 = p90

    def _finish(self, zone: str, now: float, outcome: str) -> None:
        rec = self.active.pop(zone)
        rec.outcome = outcome
        if outcome == "reached":
            self.events.append(asdict(rec))
            self.events = self.events[-self.keep:]

    def stats(self, zone: str) -> dict[str, Any]:
        evs = [e for e in self.events if e["zone"] == zone and e["outcome"] == "reached"]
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
                 if k in ("t0", "mode", "tin0", "target", "actual", "pred_new", "pred_old", "aux_minutes")}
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
