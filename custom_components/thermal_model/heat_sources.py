"""Internal heat sources per zone (v0.10). Pure Python, no Home Assistant imports.

A zone's ``heat_sources`` list feeds the model's ``appliance`` input as kW:

    {"entity": "sensor.laundry_power", "name": "Laundry"}
        a power sensor in W: kW = W / 1000
    {"entity": "binary_sensor.x", "kw": 3.0}
        on/off: kW = 3.0 while "on"
    {"entity": "sensor.nox_index", "kw": 3.0, "on_above": 10, "off_below": 4}
        a numeric signal with hysteresis: on above on_above, off again below off_below.
        Used for the gas range (NOx index), so history replays see it too.

The learned coefficient is °F/h per kW. For a metered source that is 1 / heat
capacity; for a nominal one (`kw`) it also absorbs how far the real output is
from the nominal value.
"""

from __future__ import annotations

from typing import Any


def _num(v: Any) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f else None


def source_kw(src: dict[str, Any], state: str | None, was_on: bool) -> tuple[float, bool]:
    """(kW now, on) for one source from its entity's state string."""
    nominal = src.get("kw")
    if nominal is None:
        w = _num(state)
        return (max(w, 0.0) / 1000.0 if w is not None else 0.0), bool(w and w > 0)
    if "on_above" in src:
        v = _num(state)
        if v is None:
            on = False
        elif was_on:
            on = v >= float(src.get("off_below", src["on_above"]))
        else:
            on = v > float(src["on_above"])
    else:
        on = state == "on"
    return (float(nominal) if on else 0.0), on


def zone_kw(sources: list[dict[str, Any]], states: list[str | None], mem: list[bool]) -> float:
    """Total kW for a zone. ``mem`` holds each source's on/off and is updated in place."""
    total = 0.0
    for i, (src, st) in enumerate(zip(sources, states)):
        kw, on = source_kw(src, st, mem[i] if i < len(mem) else False)
        if i < len(mem):
            mem[i] = on
        else:
            mem.append(on)
        total += kw
    return round(total, 3)


def all_metered(sources: list[dict[str, Any]]) -> bool:
    """True when every source reports real watts (so its coefficient is physical)."""
    return bool(sources) and all(s.get("kw") is None for s in sources)
