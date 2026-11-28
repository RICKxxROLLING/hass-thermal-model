"""Hourly forecast → minute-by-minute exogenous inputs. Pure Python.

The forecast (met.no via Home Assistant) is bias-corrected toward what the
on-site station reads right now: the temperature offset decays over a few
hours, and forecast wind (10 m, open exposure) is scaled to the station's
sheltered average. Irradiance comes from a clear-sky model (Haurwitz) times a
cloud factor (Kasten–Czeplak), blended from the measured value over the first
hour.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from .solar import sun_position


def clear_sky_ghi(elevation_deg: float) -> float:
    """Haurwitz clear-sky global horizontal irradiance, W/m²."""
    if elevation_deg <= 0:
        return 0.0
    cz = math.sin(math.radians(elevation_deg))
    return 1098.0 * cz * math.exp(-0.057 / max(cz, 1e-3))


def cloud_factor(cloud_pct: float | None) -> float:
    if cloud_pct is None:
        return 0.75
    c = max(0.0, min(1.0, cloud_pct / 100.0))
    return 1.0 - 0.75 * c ** 3.4


@dataclass
class HourPoint:
    t: float          # epoch seconds
    temp: float | None
    wind: float | None
    cloud: float | None


class Forecast:
    """Interpolated, bias-corrected view of an hourly forecast."""

    TEMP_BIAS_TAU_H = 3.0

    def __init__(
        self,
        points: list[HourPoint],
        now: datetime,
        station_temp: float | None,
        station_wind: float | None,
        station_ghi: float | None,
        lat: float,
        lon: float,
    ) -> None:
        self.points = sorted([p for p in points if p.temp is not None], key=lambda p: p.t)
        self.t0 = now.timestamp()
        self.lat, self.lon = lat, lon
        f_now = self._interp(self.t0)
        self.temp_bias = (
            (station_temp - f_now.temp)
            if station_temp is not None and f_now is not None and f_now.temp is not None
            else 0.0
        )
        if station_wind is not None and f_now is not None and f_now.wind:
            self.wind_scale = max(0.15, min(1.5, station_wind / max(f_now.wind, 0.5)))
        else:
            self.wind_scale = 0.35
        self.station_ghi = station_ghi
        self.station_temp = station_temp
        self.station_wind = station_wind

    @classmethod
    def from_ha(cls, forecast: list[dict], **kw) -> Forecast:
        pts = []
        for f in forecast or []:
            try:
                dt = datetime.fromisoformat(str(f["datetime"]))
            except (KeyError, ValueError):
                continue
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            pts.append(HourPoint(
                t=dt.timestamp(),
                temp=_f(f.get("temperature")),
                wind=_f(f.get("wind_speed")),
                cloud=_f(f.get("cloud_coverage")),
            ))
        return cls(pts, **kw)

    def _interp(self, t: float) -> HourPoint | None:
        pts = self.points
        if not pts:
            return None
        if t <= pts[0].t:
            return pts[0]
        if t >= pts[-1].t:
            return pts[-1]
        for a, b in zip(pts, pts[1:]):
            if a.t <= t <= b.t:
                f = (t - a.t) / (b.t - a.t)

                def lerp(x, y):
                    if x is None:
                        return y
                    if y is None:
                        return x
                    return x + (y - x) * f

                return HourPoint(t, lerp(a.temp, b.temp), lerp(a.wind, b.wind), lerp(a.cloud, b.cloud))
        return pts[-1]

    def at(self, minutes_ahead: float) -> dict[str, float | None]:
        """Outdoor temp, wind and GHI at now + minutes_ahead."""
        t = self.t0 + minutes_ahead * 60
        p = self._interp(t)
        h = minutes_ahead / 60.0
        if p is None or p.temp is None:
            temp = self.station_temp
            wind = self.station_wind
            cloud = None
        else:
            temp = p.temp + self.temp_bias * math.exp(-h / self.TEMP_BIAS_TAU_H)
            wind = (p.wind * self.wind_scale) if p.wind is not None else self.station_wind
            cloud = p.cloud
        when = datetime.fromtimestamp(t, tz=timezone.utc)
        az, el = sun_position(when, self.lat, self.lon)
        model_ghi = clear_sky_ghi(el) * cloud_factor(cloud)
        if self.station_ghi is not None and h < 1.0:
            w = h  # 0 → measured, 1 h → forecast model
            ghi = (1 - w) * self.station_ghi + w * model_ghi if el > 0 else 0.0
        else:
            ghi = model_ghi
        return {"tout": temp, "wind": wind, "ghi": ghi, "azimuth": az, "elevation": el, "t": t}


def _f(v) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def hour_of(t: float, utc_offset_hours: float) -> float:
    """Local hour of day for an epoch time, given the zone's UTC offset."""
    dt = datetime.fromtimestamp(t, tz=timezone.utc) + timedelta(hours=utc_offset_hours)
    return dt.hour + dt.minute / 60
