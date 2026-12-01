"""Recovery self-correction: scale recovery-time predictions by how the last few really went.

The physics model learns its heat-pump and cooling output slowly (it needs many
20-minute running windows). Scored recoveries tell us much sooner whether it is
running pessimistic or optimistic, so each zone and mode keeps a factor:

    factor = median(actual / raw prediction) over the last `CAL_LAST` recoveries,
             shrunk toward 1.0 while there are only a few of them, clamped.

The factor only ever scales the *output* (recovery leads, time to target, the
solar-aware start window). It is never fed back into the model's learning, and
it is always measured against the model's *raw* prediction. So as the physics
learning catches up, the raw predictions get closer to the actual times, the
ratio drifts back toward 1.0 and the correction fades away on its own. Only the
most recent recoveries count, so an old bias rolls off quickly. Pure Python.
"""

from __future__ import annotations

import math
import statistics
from typing import Any

CAL_LAST = 8            # recoveries per zone and mode that count
CAL_MIN_PRED = 5.0      # minutes: very short predictions are too noisy to learn from
CAL_PRIOR = 2.0         # pseudo-recoveries at factor 1.0 (shrinkage while n is small)
CAL_MIN, CAL_MAX = 0.4, 1.6


def raw_prediction(e: dict[str, Any]) -> float | None:
    """The uncorrected prediction for a scored recovery.

    Before v0.6.2 nothing was corrected, so `pred_new` is already raw there.
    """
    return e["pred_raw"] if "pred_raw" in e else e.get("pred_new")


def recovery_factor(events: list[dict[str, Any]], zone: str, mode: str) -> dict[str, Any]:
    logs: list[float] = []
    for e in events:
        if e.get("zone") != zone or e.get("mode") != mode or e.get("outcome") != "reached":
            continue
        raw, actual = raw_prediction(e), e.get("actual")
        if raw is None or actual is None or raw < CAL_MIN_PRED or actual <= 0:
            continue
        logs.append(math.log(actual / raw))
    logs = logs[-CAL_LAST:]
    n = len(logs)
    if n == 0:
        return {"factor": 1.0, "n": 0, "observed_ratio": None}
    med = statistics.median(logs)
    factor = math.exp(med * n / (n + CAL_PRIOR))
    return {
        "factor": round(min(CAL_MAX, max(CAL_MIN, factor)), 3),
        "n": n,
        "observed_ratio": round(math.exp(med), 3),
    }


def scale(res: dict[str, Any], factor: float, keys: tuple[str, ...] = ("minutes", "p10", "p90")) -> dict[str, Any]:
    out = dict(res)
    for k in keys:
        v = out.get(k)
        if isinstance(v, (int, float)):
            out[k] = round(v * factor, 1)
    return out


def walk_forward(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Every stored recovery re-scored with the correction it would have had at the time.

    Each run is corrected only by the runs that finished before it (same zone and
    mode), never by itself or later ones, so the error stays an honest
    out-of-sample number. Runs scored live after v0.6.2 already carry exactly
    this, so the result is the same for them; older runs get it retroactively.
    """
    out = []
    for i, e in enumerate(events):
        raw = raw_prediction(e)
        if raw is None or e.get("outcome") != "reached":
            out.append(e)
            continue
        f = recovery_factor(events[:i], e.get("zone"), e.get("mode"))["factor"]
        out.append({**e, "pred_raw": raw, "pred_new": round(raw * f, 1), "factor_used": f})
    return out
