"""Sun position and facade irradiance. Pure Python, no Home Assistant imports.

Sun position uses the NOAA general solar position equations (accuracy ~0.5°,
plenty for a heat-gain regressor). Facade irradiance splits the measured
global horizontal irradiance (GHI, W/m²) into an approximate beam component on
each vertical facade plus a share of diffuse light.
"""

from __future__ import annotations

import math
from datetime import datetime, timezone

# Facade outward normals, degrees clockwise from true north.
FACADES: dict[str, float] = {"e": 90.0, "s": 180.0, "w": 270.0, "n": 0.0}


def sun_position(when: datetime, lat: float, lon: float) -> tuple[float, float]:
    """Return (azimuth_deg, elevation_deg) of the sun at a UTC-aware time."""
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    when = when.astimezone(timezone.utc)
    doy = when.timetuple().tm_yday
    hour = when.hour + when.minute / 60 + when.second / 3600
    gamma = 2 * math.pi / 365 * (doy - 1 + (hour - 12) / 24)
    eqtime = 229.18 * (
        0.000075
        + 0.001868 * math.cos(gamma)
        - 0.032077 * math.sin(gamma)
        - 0.014615 * math.cos(2 * gamma)
        - 0.040849 * math.sin(2 * gamma)
    )
    decl = (
        0.006918
        - 0.399912 * math.cos(gamma)
        + 0.070257 * math.sin(gamma)
        - 0.006758 * math.cos(2 * gamma)
        + 0.000907 * math.sin(2 * gamma)
        - 0.002697 * math.cos(3 * gamma)
        + 0.00148 * math.sin(3 * gamma)
    )
    time_offset = eqtime + 4 * lon  # minutes
    tst = hour * 60 + time_offset
    ha = math.radians(tst / 4 - 180)
    phi = math.radians(lat)
    cos_zen = math.sin(phi) * math.sin(decl) + math.cos(phi) * math.cos(decl) * math.cos(ha)
    cos_zen = max(-1.0, min(1.0, cos_zen))
    zen = math.acos(cos_zen)
    elevation = 90 - math.degrees(zen)
    sin_zen = math.sin(zen)
    if sin_zen < 1e-6:
        return 180.0, elevation
    cos_az = (math.sin(decl) - math.sin(phi) * cos_zen) / (math.cos(phi) * sin_zen)
    cos_az = max(-1.0, min(1.0, cos_az))
    az = math.degrees(math.acos(cos_az))
    if ha > 0:
        az = 360 - az
    return az, elevation


def facade_irradiance(ghi: float, azimuth: float, elevation: float) -> dict[str, float]:
    """Approximate irradiance on each vertical facade, in kW/m².

    The beam fraction of GHI is projected onto each facade by the incidence
    angle. A fixed 30 % of GHI is treated as diffuse and half of it reaches any
    vertical surface. The learner fits a gain per facade, so absolute accuracy
    here matters less than getting the shape across the day right.
    """
    out = {k: 0.0 for k in FACADES}
    if ghi is None or ghi <= 0 or elevation <= 0:
        return out
    ghi_kw = ghi / 1000.0
    diffuse = 0.3 * ghi_kw
    beam_h = ghi_kw - diffuse
    sin_el = max(math.sin(math.radians(elevation)), 0.15)
    dni = min(beam_h / sin_el, 1.0)
    cos_el = math.cos(math.radians(elevation))
    for name, normal in FACADES.items():
        inc = cos_el * math.cos(math.radians(azimuth - normal))
        out[name] = max(inc, 0.0) * dni + 0.5 * diffuse
    return out
