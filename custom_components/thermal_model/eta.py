"""Return-home ETA: who gets home first, and when. Pure Python.

Sources, earliest wins:
- Drive: each away person's live Waze drive time; if Waze is stale or can't
  route, a great-circle fallback. Beyond ~600 mi a person counts as "deep
  away" (no drive ETA: they would have to fly).
- Flight: a flight into the home airport (calendar event or entered on the
  dashboard), using Flightradar24's estimated/real arrival when tracked, then
  a landing buffer plus the live airport→home drive.
"""

from __future__ import annotations

import math
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any

DEEP_AWAY_KM = 965.0          # ~600 mi
FALLBACK_MPH = 50.0
WAZE_MAX_AGE_MIN = 45.0

# e.g. "AA 1234", "B6123", "UA2010"; IATA airline designators are 2 chars
FLIGHT_RE = re.compile(r"\b([A-Z]{2}|[A-Z][0-9]|[0-9][A-Z])\s?([0-9]{1,4})\b")


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def fallback_drive_minutes(km: float) -> float:
    """Road distance ≈ 1.25 × great circle, at FALLBACK_MPH, plus 10 min."""
    return km * 1.25 / 1.609 / FALLBACK_MPH * 60 + 10


@dataclass
class Flight:
    number: str
    scheduled_arrival: float | None = None   # epoch seconds
    estimated_arrival: float | None = None
    real_arrival: float | None = None
    destination: str | None = None
    source: str = "manual"                   # manual / calendar
    title: str | None = None
    tracked: bool = False

    @property
    def arrival(self) -> float | None:
        return self.real_arrival or self.estimated_arrival or self.scheduled_arrival

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        for k in ("scheduled_arrival", "estimated_arrival", "real_arrival"):
            if d[k]:
                d[k] = datetime.fromtimestamp(d[k], tz=timezone.utc).isoformat()
        return d


def normalise_flight(text: str | None) -> str | None:
    if not text:
        return None
    m = FLIGHT_RE.search(text.upper().replace("-", " "))
    return f"{m.group(1)}{m.group(2)}" if m else None


def flights_from_events(events: list[dict], airports: tuple[str, ...]) -> list[Flight]:
    """Flights into one of `airports` from calendar events.

    An event counts when its title has a flight number and its title,
    location or description names an arrival airport (code or city). The
    event end is taken as the scheduled arrival.
    """
    out: list[Flight] = []
    keys = [a.upper() for a in airports]
    for ev in events or []:
        summary = str(ev.get("summary") or "")
        text = " ".join(str(ev.get(k) or "") for k in ("summary", "location", "description")).upper()
        num = normalise_flight(summary)
        if not num or not any(re.search(rf"\b{re.escape(k)}\b", text) for k in keys):
            continue
        # The airport must be the destination when the title says "A to B" / "A → B" / "A - B".
        dest_ok = True
        m = re.search(r"(?:\bTO\b|→|->|–|—|\s-\s)\s*([A-Z ]+)", summary.upper())
        if m:
            dest_ok = any(k in m.group(1) for k in keys)
        if not dest_ok:
            continue
        end = ev.get("end")
        try:
            dt = datetime.fromisoformat(str(end))
        except (TypeError, ValueError):
            continue
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        out.append(Flight(number=num, scheduled_arrival=dt.timestamp(), source="calendar", title=summary))
    return out


def apply_tracking(flight: Flight, tracked: list[dict]) -> Flight:
    """Overlay Flightradar24 tracked-flight times onto a flight with the same number."""
    for f in tracked or []:
        num = normalise_flight(str(f.get("flight_number") or f.get("callsign") or ""))
        if num != flight.number:
            continue
        flight.tracked = True
        for src, dst in (("time_scheduled_arrival", "scheduled_arrival"),
                         ("time_estimated_arrival", "estimated_arrival"),
                         ("time_real_arrival", "real_arrival")):
            v = f.get(src)
            if isinstance(v, (int, float)) and v > 0:
                setattr(flight, dst, float(v))
        flight.destination = f.get("airport_destination_code_iata") or flight.destination
        break
    return flight


@dataclass
class Person:
    name: str
    home: bool
    waze_minutes: float | None = None
    waze_age_minutes: float | None = None
    distance_km: float | None = None


@dataclass
class Eta:
    home: bool = False                 # someone is already home
    eta: float | None = None           # epoch seconds
    minutes: float | None = None
    who: str | None = None
    source: str | None = None          # drive / drive_estimate / flight
    detail: dict[str, Any] = field(default_factory=dict)
    candidates: list[dict[str, Any]] = field(default_factory=list)


def house_eta(
    now: float,
    people: list[Person],
    flights: list[Flight],
    airport_drive_minutes: float | None,
    landing_buffer: float = 30.0,
    airport_fallback_minutes: float = 120.0,
) -> Eta:
    if any(p.home for p in people):
        return Eta(home=True, who=next(p.name for p in people if p.home))
    cands: list[dict[str, Any]] = []
    for p in people:
        if (p.waze_minutes is not None and (p.waze_age_minutes or 0) <= WAZE_MAX_AGE_MIN
                and (p.distance_km is None or p.distance_km < DEEP_AWAY_KM)):
            cands.append({"who": p.name, "source": "drive", "eta": now + p.waze_minutes * 60,
                          "detail": {"waze_minutes": round(p.waze_minutes, 1)}})
        elif p.distance_km is not None and p.distance_km < DEEP_AWAY_KM:
            m = fallback_drive_minutes(p.distance_km)
            cands.append({"who": p.name, "source": "drive_estimate", "eta": now + m * 60,
                          "detail": {"distance_km": round(p.distance_km, 1), "minutes": round(m, 1)}})
    drive = airport_drive_minutes if airport_drive_minutes is not None else airport_fallback_minutes
    for f in flights:
        arr = f.arrival
        if arr is None:
            continue
        home_at = arr + (landing_buffer + drive) * 60
        # Ignore flights whose travellers should already be home, and far-future ones.
        if home_at < now - 30 * 60 or home_at > now + 72 * 3600:
            continue
        cands.append({"who": "flight " + f.number, "source": "flight", "eta": max(home_at, now),
                      "detail": {**f.to_dict(), "landing_buffer": landing_buffer,
                                 "airport_drive_minutes": round(drive, 1)}})
    if not cands:
        return Eta(home=False)
    cands.sort(key=lambda c: c["eta"])
    best = cands[0]
    return Eta(
        home=False, eta=best["eta"], minutes=round((best["eta"] - now) / 60, 1),
        who=best["who"], source=best["source"], detail=best["detail"],
        candidates=[{**c, "eta": datetime.fromtimestamp(c["eta"], tz=timezone.utc).isoformat()}
                    for c in cands[:6]],
    )
