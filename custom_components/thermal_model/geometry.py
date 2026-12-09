"""Measured zone geometry (v0.10): starting values and physical read-outs.

Pure Python, no Home Assistant imports. A zone's ``geometry`` block holds what
the LiDAR scans measured (Beach, 2026-12-03; see docs/beach-room-geometry.md):

    {
        "floor_m2": 102.9, "volume_m3": 337.4,
        "exterior_wall_m2": 135.0,      # gross, glass included
        "roof_m2": 103.0,               # ceiling under the roof (0 for a lower floor)
        "glass_m2": {"e": [18.5, 0.0], "ne": [0.9, 0.0], ...},   # facing: [open, shaded]
    }

Shaded glass (under a covered deck or porch) counts as SHADED_FACTOR of open
glass, and a corner window (ne/se/sw/nw) is split between its two faces.

v0.11.2: optional per-zone construction overrides inside the same block, for
buildings that aren't Beach's insulated wood frame (Figtree Cottage: stone walls,
single glazing, uninsulated metal roof). Absent keys keep the Beach constants:

    "u_wall": 2.0, "u_glass": 5.8, "u_roof": 4.0,   # W/m²K
    "ach": 1.5,                                     # air changes per hour
    "mass_factor": 30.0,                            # effective heat capacity ÷ air
    "roof_solar": 0.07,                             # glass-equivalent m² per m² of roof
    "roof_faces": {"e": 0.5, "w": 0.5},             # where the roof slopes face

Units: the model's appliance coefficient is °F/h per kW of internal gain, so its
inverse is the zone's effective heat capacity in kWh/°F. Envelope (1/h) times
that capacity is the effective UA.
"""

from __future__ import annotations

from typing import Any

FACES = ("e", "s", "w", "n")
CORNERS = {"ne": ("n", "e"), "se": ("s", "e"), "sw": ("s", "w"), "nw": ("n", "w")}

SHADED_FACTOR = 0.3      # covered deck / porch glass vs open glass
# Prior per effective m² of glass. Set so Beach Upstairs east (19.4 effective m²) keeps
# the 1.2 it started with; every other face and zone scales from the measured glass.
SOLAR_PER_M2 = 0.0619

AIR_KJ_PER_M3_K = 1.2 * 1.005    # density × specific heat
# Furniture, drywall and floors vs the air alone. Calibrated on Beach, 2026-12-03: each
# unit's learned heat-pump rate (Downstairs ≈5 °F/h gross on ≈2 kW electric, Upstairs ≈6.5 °F/h
# on ≈3.5 kW) at an assumed COP of 3 gives ≈1.2 and ≈1.6 kWh/°F, about 25× the air in both zones.
# Only a starting value: the metered heat sources measure it properly.
EFFECTIVE_MASS_FACTOR = 25.0
U_WALL = 0.4                     # W/m²K, insulated wood frame
U_GLASS = 3.0                    # W/m²K, double glazing
U_ROOF = 0.3                     # W/m²K, insulated roof/ceiling
INFILTRATION_ACH = 0.5           # air changes per hour (coastal, windy; a starting guess)
AIR_W_PER_M3_K_ACH = 0.335       # ρ·cp / 3600 s

KWH_PER_F_TO_MJ_PER_K = 3.6 * 1.8
KW_PER_F_TO_W_PER_K = 1000 * 1.8
BTU_PER_KWH = 3412.14


def _num(geom: dict[str, Any], key: str, default: float) -> float:
    """A per-zone construction override, or the Beach default when absent."""
    v = geom.get(key)
    return default if v is None else float(v)


def _add_face(out: dict[str, float], facing: str, area: float) -> None:
    if facing in CORNERS:
        for f in CORNERS[facing]:
            out[f] += area / 2
    elif facing in out:
        out[facing] += area


def effective_glass(geom: dict[str, Any]) -> dict[str, float]:
    """Effective glass area per cardinal face, in m² of open glass."""
    out = {f: 0.0 for f in FACES}
    for facing, pair in (geom.get("glass_m2") or {}).items():
        open_, shaded = (list(pair) + [0.0, 0.0])[:2]
        _add_face(out, facing, float(open_) + SHADED_FACTOR * float(shaded))
    return out


def roof_solar_area(geom: dict[str, Any]) -> dict[str, float]:
    """Sun through an uninsulated roof, as glass-equivalent m² per face (v0.11.2).

    roof_m2 × roof_solar, split by roof_faces. Zero unless the zone sets both.
    """
    out = {f: 0.0 for f in FACES}
    k = _num(geom, "roof_solar", 0.0)
    faces = geom.get("roof_faces") or {}
    roof = float(geom.get("roof_m2") or 0.0)
    total = sum(float(v) for v in faces.values())
    if k <= 0 or roof <= 0 or total <= 0:
        return out
    for facing, share in faces.items():
        _add_face(out, facing, roof * k * float(share) / total)
    return out


def solar_prior(geom: dict[str, Any]) -> dict[str, float]:
    """Starting solar gains per face, from the measured glass (and roof, where set)."""
    glass, roof = effective_glass(geom), roof_solar_area(geom)
    return {f: round(SOLAR_PER_M2 * (glass[f] + roof[f]), 3) for f in FACES}


def glass_total(geom: dict[str, Any]) -> float:
    return sum(float(a) + float(b) for a, b in
               ((list(p) + [0.0, 0.0])[:2] for p in (geom.get("glass_m2") or {}).values()))


def heat_capacity_estimate(geom: dict[str, Any]) -> float | None:
    """Effective heat capacity from the air volume, kWh/°F (a starting guess)."""
    vol = geom.get("volume_m3")
    if not vol:
        return None
    mass = _num(geom, "mass_factor", EFFECTIVE_MASS_FACTOR)
    return float(vol) * AIR_KJ_PER_M3_K * mass / KWH_PER_F_TO_MJ_PER_K / 1000


def ua_estimate(geom: dict[str, Any]) -> float | None:
    """Envelope UA from the measured areas plus air leakage, W/K (textbook values, a cross-check)."""
    wall = geom.get("exterior_wall_m2")
    if wall is None:
        return None
    glass = glass_total(geom)
    return (_num(geom, "u_wall", U_WALL) * max(float(wall) - glass, 0.0)
            + _num(geom, "u_glass", U_GLASS) * glass
            + _num(geom, "u_roof", U_ROOF) * float(geom.get("roof_m2") or 0.0)
            + AIR_W_PER_M3_K_ACH * _num(geom, "ach", INFILTRATION_ACH) * float(geom.get("volume_m3") or 0.0))


def appliance_prior(geom: dict[str, Any]) -> tuple[float, float] | None:
    """Starting °F/h per kW of internal gain: 1 / heat capacity, with a wide spread."""
    c = heat_capacity_estimate(geom)
    if not c:
        return None
    g = round(1.0 / c, 3)
    return (g, g)


def learned_physics(envelope: float, appliance: float) -> tuple[float, float] | None:
    """(heat capacity kWh/°F, UA W/K) from the learned envelope and gain coefficients."""
    if appliance <= 1e-6:
        return None
    c = 1.0 / appliance
    return c, envelope * c * KW_PER_F_TO_W_PER_K


# ---------------- v0.10.2: rated heat-pump capacity as the watt reference ----------------
SANITY = 3.0          # a learned capacity more than 3× from the geometry estimate is not trusted
MIN_LEARNED = 0.3     # a heat-pump knot must be at least this well learned to count
GAIN_EXCITED_MIN = 600.0   # minutes of a heat source above 0.5 kW before its coefficient is trusted


def hp_capacity_kw(eq: dict[str, Any], tout: float) -> float | None:
    """Rated heating capacity (kW) at an outdoor temperature, linear between rated points."""
    pts = sorted((float(t), float(b)) for t, b in (eq.get("hp_capacity_btuh") or {}).items())
    if not pts:
        return None
    if len(pts) == 1:
        return pts[0][1] / BTU_PER_KWH
    if tout <= pts[0][0]:
        (t0, b0), (t1, b1) = pts[0], pts[1]
    elif tout >= pts[-1][0]:
        (t0, b0), (t1, b1) = pts[-2], pts[-1]
    else:
        i = next(k for k in range(1, len(pts)) if pts[k][0] >= tout)
        (t0, b0), (t1, b1) = pts[i - 1], pts[i]
    b = b0 + (b1 - b0) * (tout - t0) / (t1 - t0)
    return max(b, 0.0) / BTU_PER_KWH


def capacity_from_heat_pump(knots: list[tuple[float, float, float]], eq: dict[str, Any]) -> tuple[float | None, list[dict]]:
    """Heat capacity (kWh/°F) from the learned heat-pump rate at each knot.

    knots: (outdoor °F, learned °F/h at full run, learned fraction). Each well-learned knot
    says rate = rated kW / C; C comes from the weighted least-squares fit through the
    origin (1/C = Σ f·kW·rate / Σ f·kW²), so one poorly fitted knot can't dominate. Knots
    above 55 °F are skipped: heating there is rare, short and outside the rated points.
    """
    used, num, den = [], 0.0, 0.0
    for t, rate, frac in knots:
        cap = hp_capacity_kw(eq, t)
        if t > 55 or frac < MIN_LEARNED or rate <= 0.2 or not cap:
            continue
        used.append({"outdoor_f": t, "rated_kw": round(cap, 2), "learned_f_per_h": round(rate, 2),
                     "learned_fraction": round(frac, 2), "capacity_kwh_f": round(cap / rate, 3)})
        num += frac * cap * rate
        den += frac * cap * cap
    return (den / num if num > 0 else None), used


def plausible(c: float | None, c_geo: float | None) -> bool:
    return bool(c) and (not c_geo or 1 / SANITY <= c / c_geo <= SANITY)
