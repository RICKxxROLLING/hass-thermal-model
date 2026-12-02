"""Turn 1-minute samples into regression windows. Pure Python.

A window is ~20 minutes of samples. Its indoor temperature rate is the least
squares slope across all samples (which beats sensor quantization and the
ecobee's ~3-minute reporting), and its inputs are averages over the window.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from .model import Inputs


@dataclass
class Sample:
    t: float                 # epoch seconds
    tin: float | None
    tout: float | None
    wind: float = 0.0
    tother: float | None = None
    tbound: float | None = None
    solar: dict[str, float] = field(default_factory=dict)
    hp: float = 0.0
    aux: float = 0.0
    cool: float = 0.0
    rh: float | None = None
    hour: float = 12.0
    aux_known: bool = True
    excluded: bool = False   # door/window open, manual hold, etc.
    door: float = 1.0        # interior doors open (1.0 when not configured)
    appliance: float = 0.0   # switchable appliance running (0.0 when not configured)
    active: bool | None = None   # equipment called for (scorecard); None = from the stage
    twall: float | None = None   # hidden wall temperature (zones with a wall node)


@dataclass
class Window:
    tin: float
    inputs: Inputs
    rate: float              # °F/hr
    weight: float
    t_end: float


def _mean(vals: list[float]) -> float | None:
    vals = [v for v in vals if v is not None]
    return sum(vals) / len(vals) if vals else None


def build_window(
    samples: list[Sample],
    window_minutes: int = 20,
    min_samples: int = 12,
) -> Window | None:
    """Build a regression window from the trailing window_minutes of samples."""
    if not samples:
        return None
    t_end = samples[-1].t
    win = [s for s in samples if s.t >= t_end - window_minutes * 60 and s.tin is not None]
    if len(win) < min_samples or any(s.excluded for s in win):
        return None
    if any(s.tout is None for s in win):
        return None
    span = win[-1].t - win[0].t
    if span < (window_minutes - 3) * 60:
        return None

    ts = [(s.t - win[0].t) / 3600.0 for s in win]
    ys = [s.tin for s in win]
    tm = sum(ts) / len(ts)
    ym = sum(ys) / len(ys)
    sxx = sum((t - tm) ** 2 for t in ts)
    if sxx <= 0:
        return None
    slope = sum((t - tm) * (y - ym) for t, y in zip(ts, ys)) / sxx

    hp = _mean([s.hp for s in win]) or 0.0
    aux = _mean([s.aux for s in win]) or 0.0
    cool = _mean([s.cool for s in win]) or 0.0
    solar = {k: _mean([s.solar.get(k, 0.0) for s in win]) or 0.0 for k in ("e", "s", "w", "n")}
    hours = [s.hour for s in win]
    # circular mean of hour so windows spanning midnight behave
    ang = math.atan2(sum(math.sin(2 * math.pi * h / 24) for h in hours),
                     sum(math.cos(2 * math.pi * h / 24) for h in hours))
    hour = (ang * 24 / (2 * math.pi)) % 24

    inputs = Inputs(
        tout=_mean([s.tout for s in win]),
        wind=_mean([s.wind for s in win]) or 0.0,
        tother=_mean([s.tother for s in win]),
        tbound=_mean([s.tbound for s in win]),
        solar=solar,
        hp=hp,
        aux=aux,
        cool=cool,
        rh=_mean([s.rh for s in win]) or 50.0,
        hour=hour,
        door=_mean([s.door for s in win]),
        appliance=_mean([s.appliance for s in win]) or 0.0,
        twall=_mean([s.twall for s in win]),
    )

    weight = 1.0
    # A stage that started or stopped inside the window: the air handler and
    # duct lag make the first few minutes unrepresentative.
    def changed(attr: str) -> bool:
        vals = [getattr(s, attr) > 0.5 for s in win]
        return any(a != b for a, b in zip(vals, vals[1:]))

    if changed("hp") or changed("cool") or changed("aux"):
        weight *= 0.4
    # Heating with unknown aux status (HomeKit-only history): learn, but softly.
    if hp > 0.05 and not all(s.aux_known for s in win):
        weight *= 0.4
    return Window(tin=ym, inputs=inputs, rate=slope, weight=weight, t_end=t_end)


def replay_error(
    model, samples: list[Sample], horizon_minutes: int = 60
) -> float | None:
    """Simulate the last horizon from its start using recorded inputs; return error °F."""
    if len(samples) < 2:
        return None
    t_end = samples[-1].t
    start_t = t_end - horizon_minutes * 60
    seg = [s for s in samples if s.t >= start_t - 30]
    if not seg or seg[0].t > start_t + 120 or seg[0].tin is None or seg[-1].tin is None:
        return None
    if any(s.excluded or s.tout is None for s in seg):
        return None
    tin = seg[0].tin
    wall = seg[0].twall
    for prev, cur in zip(seg, seg[1:]):
        dt_min = (cur.t - prev.t) / 60.0
        x = Inputs(
            tout=prev.tout, wind=prev.wind, tother=prev.tother, tbound=prev.tbound,
            solar={k: prev.solar.get(k, 0.0) for k in ("e", "s", "w", "n")},
            hp=prev.hp, aux=prev.aux, cool=prev.cool,
            rh=prev.rh if prev.rh is not None else 50.0, hour=prev.hour,
            door=prev.door, appliance=prev.appliance, twall=wall,
        )
        new = tin + model.rate(tin, x) * dt_min / 60.0
        wall = model.next_wall(wall, tin, prev.tout, dt_min) if hasattr(model, "next_wall") else wall
        tin = new
    return tin - seg[-1].tin
