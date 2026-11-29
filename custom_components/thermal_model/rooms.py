"""Room priority: a weighted comfort temperature per zone (Phase 3.5, shadow).

The ecobee averages whichever sensors its comfort setting includes. This module
works out which rooms matter *right now* — who is home, who is asleep, where
someone has just been — and computes the temperature of those rooms. The
difference between that and the ecobee's own average is the setpoint shift that
would make the thermostat serve the priority rooms.

Pure Python, no Home Assistant imports, so it is unit-testable.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

ROLE_COMFORT = "comfort"        # counts toward the comfort temperature
ROLE_THERMOSTAT = "thermostat"  # the thermostat's own sensor: reported, never weighted
ROLE_BOUNDARY = "boundary"      # unconditioned neighbour (workshop): reported, never weighted

W_PRIORITY = 3.0     # a bedroom being slept in, or a room someone is in
W_NORMAL = 1.0       # an ordinary comfort room
W_BACKGROUND = 0.25  # an empty room: kept slightly in the mix so it can't drift unchecked
W_FREEZE = 6.0       # a room below its freeze guard outranks everything

OCCUPIED_RECENT_MIN = 30          # day: occupancy seen this recently counts as "in use"
MOTION_BEDROOM_NIGHT_HOURS = 12   # night: a motion-based bedroom seen within this counts as slept in

MAX_SHIFT = 3.0      # °F, never move a setpoint further than this
DEADBAND = 0.3       # °F, ignore smaller differences
STEP = 0.5           # °F, ecobee setpoints are in half degrees


@dataclass
class Room:
    name: str
    temperature: str
    occupancy: str | None = None
    occupancy_fallback: str | None = None                 # used only while `occupancy` is unavailable
    role: str = ROLE_COMFORT
    sleepers: list[str] = field(default_factory=list)   # people whose bedroom this is
    motion_bedroom: bool = False                          # bedroom whose use is detected by motion
    toggle: bool = False                                  # bedroom marked in use by a dashboard switch
    weight_scale: float = 1.0                             # multiplies the room's weight (e.g. 0.1 for a utility space)
    freeze_below: float | None = None                     # below this °F the room jumps to top priority

    @property
    def bedroom(self) -> bool:
        return bool(self.sleepers) or self.motion_bedroom or self.toggle

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Room":
        return cls(
            name=d["name"], temperature=d["temperature"], occupancy=d.get("occupancy"),
            occupancy_fallback=d.get("occupancy_fallback"),
            role=d.get("role", ROLE_COMFORT), sleepers=list(d.get("sleepers") or []),
            motion_bedroom=bool(d.get("motion_bedroom")),
            toggle=bool(d.get("toggle")),
            weight_scale=float(d.get("weight_scale", 1.0)),
            freeze_below=d.get("freeze_below"),
        )


@dataclass
class RoomReading:
    temp: float | None
    occupied: bool = False
    last_seen: float | None = None   # epoch seconds occupancy was last on


def room_weights(
    rooms: list[Room], readings: dict[str, RoomReading], now: float,
    block: str | None, home: set[str], anyone_home: bool,
    toggled: set[str] | None = None,
) -> tuple[dict[str, float], dict[str, str], str]:
    """Weight and reason for each comfort room, and the overall regime.

    Regimes:
      away  — nobody home: plain average of comfort rooms
      sleep — sleep block: bedrooms in use get priority, others background
      day   — any other block: rooms in use now get priority, empty bedrooms background
    """
    weights: dict[str, float] = {}
    reasons: dict[str, str] = {}
    toggled = toggled or set()
    usable = [r for r in rooms if r.role == ROLE_COMFORT
              and readings.get(r.name) is not None and readings[r.name].temp is not None]

    if not anyone_home:
        regime = "away"
    elif block == "sleep":
        regime = "sleep"
    else:
        regime = "day"

    for r in usable:
        rd = readings[r.name]
        seen_min = (now - rd.last_seen) / 60 if rd.last_seen is not None else None
        if regime == "away":
            w, why = W_NORMAL, "nobody home"
        elif regime == "sleep":
            if r.sleepers and home.intersection(r.sleepers):
                w, why = W_PRIORITY, f"{', '.join(sorted(home.intersection(r.sleepers)))} home, asleep"
            elif r.toggle and r.name in toggled:
                w, why = W_PRIORITY, "marked in use"
            elif r.motion_bedroom and (rd.occupied or (
                    seen_min is not None and seen_min <= MOTION_BEDROOM_NIGHT_HOURS * 60)):
                w, why = W_PRIORITY, "motion tonight"
            else:
                w, why = W_BACKGROUND, "empty at night" if r.bedroom else "not a bedroom"
        else:
            if rd.occupied or (seen_min is not None and seen_min <= OCCUPIED_RECENT_MIN):
                w, why = W_PRIORITY, "in use"
            elif r.bedroom:
                w, why = W_BACKGROUND, "bedroom, empty"
            else:
                w, why = W_NORMAL, "living space"
        weights[r.name] = w
        reasons[r.name] = why

    # Nothing prioritised (e.g. asleep but no bedroom matched): fall back to a plain average.
    if weights and max(weights.values()) <= W_BACKGROUND:
        for n in weights:
            weights[n] = W_NORMAL
            reasons[n] += " (fallback: equal)"
    for r in usable:
        if r.freeze_below is not None and readings[r.name].temp < r.freeze_below:
            weights[r.name] = W_FREEZE
            reasons[r.name] = f"freeze guard: below {r.freeze_below:g}°"
        elif r.weight_scale != 1.0:
            weights[r.name] *= r.weight_scale
            reasons[r.name] += f" (×{r.weight_scale:g})"
    return weights, reasons, regime


def comfort_temperature(weights: dict[str, float], readings: dict[str, RoomReading]) -> float | None:
    total = sum(weights.values())
    if total <= 0:
        return None
    return sum(w * readings[n].temp for n, w in weights.items()) / total


def setpoint_shift(ecobee_avg: float | None, comfort: float | None) -> float:
    """How far to move both setpoints so the thermostat serves the priority rooms.

    Priority rooms colder than the ecobee average → positive shift (heat more,
    cool less); warmer → negative.
    """
    if ecobee_avg is None or comfort is None:
        return 0.0
    diff = ecobee_avg - comfort
    if abs(diff) < DEADBAND:
        return 0.0
    diff = max(-MAX_SHIFT, min(MAX_SHIFT, diff))
    return round(diff / STEP) * STEP


class RoomOffsets:
    """Learned offset of each room from the zone temperature, per HVAC mode.

    An exponentially weighted mean of (room − zone) over minutes spent in each
    mode, so the model knows e.g. that Riley's room runs 1.5° warm while heating
    but matches the zone when idle. Time constant ≈ 2 days of minutes in that mode.
    """

    MODES = ("heat", "cool", "idle")
    TAU_MINUTES = 2880.0

    def __init__(self) -> None:
        self.mean: dict[str, dict[str, float]] = {}
        self.n: dict[str, dict[str, float]] = {}

    def update(self, room: str, mode: str, room_temp: float | None, zone_temp: float | None) -> None:
        if room_temp is None or zone_temp is None or mode not in self.MODES:
            return
        d = room_temp - zone_temp
        if abs(d) > 15:      # sensor glitch
            return
        n = self.n.setdefault(room, {}).get(mode, 0.0)
        m = self.mean.setdefault(room, {}).get(mode, d)
        alpha = max(1.0 / (n + 1.0), 1.0 / self.TAU_MINUTES)
        self.mean[room][mode] = m + alpha * (d - m)
        self.n[room][mode] = n + 1.0

    def get(self, room: str, mode: str) -> float | None:
        return self.mean.get(room, {}).get(mode)

    def minutes(self, room: str, mode: str) -> float:
        return self.n.get(room, {}).get(mode, 0.0)

    def to_dict(self) -> dict[str, Any]:
        return {"mean": self.mean, "n": self.n}

    def load_dict(self, d: dict[str, Any] | None) -> None:
        if d:
            self.mean = {k: dict(v) for k, v in (d.get("mean") or {}).items()}
            self.n = {k: dict(v) for k, v in (d.get("n") or {}).items()}
