"""Phase 4: cost-aware recovery start (shadow).

Learns what each HVAC stage draws (by outdoor temperature) from the zone power
meters, estimates the house's non-HVAC base load by hour, and scores candidate
recovery start times. Beach has no battery and a flat Dominion rate with 1:1
export credit, so money doesn't separate the options; the planner ranks them by
(1) fewest aux-strip minutes, then (2) least grid energy, i.e. the most HVAC
energy covered by forecast solar surplus. Dollars are still reported.

Pure Python, no Home Assistant imports.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

STAGES = ("heat_pump", "heat_pump_aux", "cooling", "idle")
BIN_F = 5.0
BIN_MIN, BIN_MAX = -10.0, 110.0

# Starting guesses (W) until the meters teach us better. Heat-pump draw rises as it
# gets colder; aux strips add a large constant.
DEFAULT_W = {
    "heat_pump": lambda tout: 2600.0 + max(0.0, 50.0 - tout) * 25.0,
    "heat_pump_aux": lambda tout: 2600.0 + max(0.0, 50.0 - tout) * 25.0 + 9600.0,
    "cooling": lambda tout: 2200.0 + max(0.0, tout - 75.0) * 30.0,
    "idle": lambda tout: 15.0,
}
MIN_BIN_MINUTES = 30.0     # a bin is trusted once it has this many minutes of samples
TAU_MINUTES = 600.0        # EWMA memory per bin


def _bin(tout: float) -> int:
    t = min(BIN_MAX, max(BIN_MIN, tout))
    return int((t - BIN_MIN) // BIN_F)


def _bin_centre(i: int) -> float:
    return BIN_MIN + (i + 0.5) * BIN_F


class PowerModel:
    """Watts drawn per stage, binned by outdoor temperature, for one zone."""

    def __init__(self) -> None:
        self.w: dict[str, dict[int, float]] = {s: {} for s in STAGES}
        self.n: dict[str, dict[int, float]] = {s: {} for s in STAGES}

    def update(self, stage: str, tout: float | None, watts: float | None) -> None:
        if stage not in STAGES or tout is None or watts is None or watts < 0 or watts > 30000:
            return
        b = _bin(tout)
        n = self.n[stage].get(b, 0.0)
        m = self.w[stage].get(b, watts)
        alpha = max(1.0 / (n + 1.0), 1.0 / TAU_MINUTES)
        self.w[stage][b] = m + alpha * (watts - m)
        self.n[stage][b] = n + 1.0

    def watts(self, stage: str, tout: float) -> float:
        """Learned draw, interpolated between trusted bins; default curve where unknown."""
        if stage not in STAGES:
            return 0.0
        trusted = sorted(b for b, n in self.n[stage].items() if n >= MIN_BIN_MINUTES)
        if not trusted:
            return DEFAULT_W[stage](tout)
        x = min(BIN_MAX, max(BIN_MIN, tout))
        pts = [(_bin_centre(b), self.w[stage][b]) for b in trusted]
        if x <= pts[0][0]:
            # extrapolate with the default curve's slope from the nearest learned point
            return max(0.0, pts[0][1] + DEFAULT_W[stage](x) - DEFAULT_W[stage](pts[0][0]))
        if x >= pts[-1][0]:
            return max(0.0, pts[-1][1] + DEFAULT_W[stage](x) - DEFAULT_W[stage](pts[-1][0]))
        for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
            if x0 <= x <= x1:
                return y0 + (y1 - y0) * (x - x0) / (x1 - x0)
        return pts[-1][1]

    def learned(self) -> dict[str, dict[str, float]]:
        out: dict[str, dict[str, float]] = {}
        for s in STAGES:
            out[s] = {f"{_bin_centre(b):.0f}": round(self.w[s][b]) for b in sorted(self.w[s])
                      if self.n[s].get(b, 0) >= MIN_BIN_MINUTES}
        return out

    def to_dict(self) -> dict[str, Any]:
        return {"w": {s: {str(k): v for k, v in d.items()} for s, d in self.w.items()},
                "n": {s: {str(k): v for k, v in d.items()} for s, d in self.n.items()}}

    def load_dict(self, d: dict[str, Any] | None) -> None:
        if not d:
            return
        for key, target in (("w", self.w), ("n", self.n)):
            for s, bins in (d.get(key) or {}).items():
                if s in target:
                    target[s] = {int(k): float(v) for k, v in bins.items()}


class BaseLoad:
    """House load excluding HVAC, by local hour of day (kW)."""

    def __init__(self) -> None:
        self.kw: dict[int, float] = {}
        self.n: dict[int, float] = {}

    def update(self, hour: int, kw: float | None) -> None:
        if kw is None or kw < 0 or kw > 60:
            return
        n = self.n.get(hour, 0.0)
        m = self.kw.get(hour, kw)
        alpha = max(1.0 / (n + 1.0), 1.0 / (60.0 * 7))   # ~a week of that hour
        self.kw[hour] = m + alpha * (kw - m)
        self.n[hour] = n + 1.0

    def seeded(self) -> bool:
        return sum(1 for h in range(24) if self.n.get(h, 0) >= 30) >= 20

    def seed(self, by_hour: dict[int, list[float]]) -> None:
        """Replace hours with history means (worth ~a week of live minutes each)."""
        for h, vals in by_hour.items():
            vals = [v for v in vals if v is not None and 0 <= v <= 60]
            if vals:
                self.kw[h] = sum(vals) / len(vals)
                self.n[h] = float(60 * 7)

    def at(self, hour: int) -> float:
        if hour in self.kw:
            return self.kw[hour]
        return sum(self.kw.values()) / len(self.kw) if self.kw else 1.0

    def to_dict(self) -> dict[str, Any]:
        return {"kw": {str(k): v for k, v in self.kw.items()}, "n": {str(k): v for k, v in self.n.items()}}

    def load_dict(self, d: dict[str, Any] | None) -> None:
        if d:
            self.kw = {int(k): float(v) for k, v in (d.get("kw") or {}).items()}
            self.n = {int(k): float(v) for k, v in (d.get("n") or {}).items()}


@dataclass
class Tariff:
    import_rate: float          # $/kWh
    export_rate: float          # $/kWh credited for exported solar
    co2_g_per_kwh: float | None = None   # grid intensity (current)


@dataclass
class PlanCost:
    kwh: float
    solar_kwh: float
    cost: float
    co2_kg: float | None
    aux_minutes: int
    runtime_minutes: int

    @property
    def grid_kwh(self) -> float:
        return self.kwh - self.solar_kwh

    def as_dict(self) -> dict[str, Any]:
        return {
            "kwh": round(self.kwh, 2), "solar_kwh": round(self.solar_kwh, 2),
            "grid_kwh": round(self.grid_kwh, 2),
            "cost": round(self.cost, 3),
            "co2_kg": round(self.co2_kg, 2) if self.co2_kg is not None else None,
            "aux_minutes": self.aux_minutes, "runtime_minutes": self.runtime_minutes,
        }


def price_calls(
    calls: list[str | None], aux: bool, tout_at, surplus_kw_at, power: PowerModel, tariff: Tariff,
) -> PlanCost:
    """Energy and cost of one zone's simulated calls, minute by minute.

    `tout_at(m)` and `surplus_kw_at(m)` give outdoor temperature and the solar
    surplus available to this zone at minute m. Surplus first covers the HVAC
    draw (valued at the export credit it gives up), the remainder is imported.
    """
    kwh = solar = cost = 0.0
    co2 = 0.0 if tariff.co2_g_per_kwh is not None else None
    aux_min = run = 0
    for m, call in enumerate(calls):
        tout = tout_at(m)
        if call == "heat":
            stage = "heat_pump_aux" if aux else "heat_pump"
            aux_min += 1 if aux else 0
        elif call == "cool":
            stage = "cooling"
        else:
            stage = "idle"
        if call:
            run += 1
        k = power.watts(stage, tout) / 1000.0 / 60.0     # kWh this minute
        s = min(k, max(0.0, surplus_kw_at(m)) / 60.0)
        kwh += k
        solar += s
        cost += s * tariff.export_rate + (k - s) * tariff.import_rate
        if co2 is not None:
            co2 += (k - s) * tariff.co2_g_per_kwh / 1000.0
    return PlanCost(kwh, solar, cost, co2, aux_min, run)


def choose_start(candidates: list[dict[str, Any]], tolerance_kwh: float = 0.1) -> dict[str, Any] | None:
    """Best on-time candidate: fewest aux minutes, then least grid energy.

    Grid-energy ties within `tolerance_kwh` go to the later start (less time held
    at the comfort setpoint, closer to what Smart Recovery does today).
    """
    ok = [c for c in candidates if c.get("on_time")]
    if not ok:
        return None
    least_aux = min(c["aux_minutes"] for c in ok)
    ok = [c for c in ok if c["aux_minutes"] == least_aux]
    best = min(c["grid_kwh"] for c in ok)
    near = [c for c in ok if c["grid_kwh"] <= best + tolerance_kwh]
    return max(near, key=lambda c: c["start_minute"])


def price_plan(
    calls: dict[str, list[str | None]], aux: dict[str, bool], power: dict[str, PowerModel],
    tout: list[float], surplus_kw: list[float], tariff: Tariff,
) -> PlanCost:
    """Price every zone's simulated calls together, sharing one solar surplus."""
    kwh = solar = cost = 0.0
    co2 = 0.0 if tariff.co2_g_per_kwh is not None else None
    aux_min = run = 0
    minutes = min(len(tout), *(len(c) for c in calls.values())) if calls else 0
    for m in range(minutes):
        k = 0.0
        for z, zc in calls.items():
            call = zc[m]
            if call == "heat":
                stage = "heat_pump_aux" if aux.get(z) else "heat_pump"
                aux_min += 1 if aux.get(z) else 0
            elif call == "cool":
                stage = "cooling"
            else:
                stage = "idle"
            run += 1 if call else 0
            k += power[z].watts(stage, tout[m]) / 60000.0
        s = min(k, max(0.0, surplus_kw[m]) / 60.0)
        kwh += k
        solar += s
        cost += s * tariff.export_rate + (k - s) * tariff.import_rate
        if co2 is not None:
            co2 += (k - s) * tariff.co2_g_per_kwh / 1000.0
    return PlanCost(kwh, solar, cost, co2, aux_min, run)


def pv_kw_at(hourly: list[tuple[float, float]], epoch: float) -> float:
    """Solar forecast (kW, hourly averages keyed by period start epoch)."""
    for start, kw in hourly:
        if start <= epoch < start + 3600:
            return kw
    return 0.0
