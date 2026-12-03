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

KWH_PER_F_TO_MJ_PER_K = 3.6 * 1.8
KW_PER_F_TO_W_PER_K = 1000 * 1.8
BTU_PER_KWH = 3412.14


def effective_glass(geom: dict[str, Any]) -> dict[str, float]:
    """Effective glass area per cardinal face, in m² of open glass."""
    out = {f: 0.0 for f in FACES}
    for facing, pair in (geom.get("glass_m2") or {}).items():
        open_, shaded = (list(pair) + [0.0, 0.0])[:2]
        eff = float(open_) + SHADED_FACTOR * float(shaded)
        if facing in CORNERS:
            for f in CORNERS[facing]:
                out[f] += eff / 2
        elif facing in out:
            out[facing] += eff
    return out


def solar_prior(geom: dict[str, Any]) -> dict[str, float]:
    """Starting solar gains per face, from the measured glass."""
    return {f: round(SOLAR_PER_M2 * a, 3) for f, a in effective_glass(geom).items()}


def glass_total(geom: dict[str, Any]) -> float:
    return sum(float(a) + float(b) for a, b in
               ((list(p) + [0.0, 0.0])[:2] for p in (geom.get("glass_m2") or {}).values()))


def heat_capacity_estimate(geom: dict[str, Any]) -> float | None:
    """Effective heat capacity from the air volume, kWh/°F (a starting guess)."""
    vol = geom.get("volume_m3")
    if not vol:
        return None
    return float(vol) * AIR_KJ_PER_M3_K * EFFECTIVE_MASS_FACTOR / KWH_PER_F_TO_MJ_PER_K / 1000


def ua_estimate(geom: dict[str, Any]) -> float | None:
    """Envelope UA from the measured areas, W/K (textbook U-values, a cross-check)."""
    wall = geom.get("exterior_wall_m2")
    if wall is None:
        return None
    glass = glass_total(geom)
    return (U_WALL * max(float(wall) - glass, 0.0) + U_GLASS * glass
            + U_ROOF * float(geom.get("roof_m2") or 0.0))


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
