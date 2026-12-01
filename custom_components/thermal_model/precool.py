"""Pre-cool planning from a comfort schedule and an arrival ETA. Pure Python.

A zone has comfort blocks: a weekly schedule (when the block applies) and a
setpoint. Blocks only apply while the place is occupied. The planner finds the
next moment a block's setpoint will be wanted and by when cooling must start
to have the room there on time:

* occupied now: the next block that starts after now (e.g. 72 °F at 16:00,
  68 °F at 20:00). The block that is already running is the controller's job.
* away, with an ETA: the block running when the traveller gets home, aimed at
  the arrival time; or, arriving in a gap between blocks, the next block's
  start (arrive 15:52, evening block at 16:00 → 72 °F by 16:00).

The lead time comes from the thermal model (joint simulation, p90, self-
corrected); this module only turns intervals, an ETA and a lead into a
decision, and keeps a started request alive until someone is home (or, if the
traveller doesn't turn up, a grace period after the target time).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, tzinfo
from typing import Any

DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
NOT_HOME_GRACE_MIN = 90        # keep a started arrival pre-cool this long after the target time
MIN_NEED = 0.5                 # °F above the target before pre-cooling is worth starting


@dataclass
class Block:
    start: float       # epoch seconds
    end: float
    setpoint: float


def _as_time(v: Any) -> tuple[time, bool]:
    """(time, is_end_of_day) from a schedule slot value: time or 'HH:MM[:SS]' string ('24:00' = midnight next day)."""
    if isinstance(v, time):
        return v, v == time.max
    s = str(v)
    if s.startswith("24:"):
        return time(0, 0), True
    parts = [int(p) for p in s.split(":")]
    return time(parts[0], parts[1], parts[2] if len(parts) > 2 else 0), False


def block_intervals(weekly: dict[str, list[dict[str, Any]]], setpoint: float, start: datetime,
                    days: int, tz: tzinfo) -> list[Block]:
    """Concrete intervals of a weekly schedule from `start`'s date for `days` days (plus the day before),
    contiguous slots merged (20:00–24:00 + 00:00–08:00 becomes one night)."""
    out: list[Block] = []
    d0: date = start.astimezone(tz).date() - timedelta(days=1)
    for i in range(days + 2):
        day = d0 + timedelta(days=i)
        for slot in weekly.get(DAYS[day.weekday()], []) or []:
            t_from, _ = _as_time(slot.get("from"))
            t_to, eod = _as_time(slot.get("to"))
            a = datetime.combine(day, t_from, tz)
            b = datetime.combine(day + timedelta(days=1), time(0, 0), tz) if eod else datetime.combine(day, t_to, tz)
            if b > a:
                out.append(Block(a.timestamp(), b.timestamp(), setpoint))
    out.sort(key=lambda x: x.start)
    merged: list[Block] = []
    for blk in out:
        if merged and blk.start <= merged[-1].end + 1 and blk.setpoint == merged[-1].setpoint:
            merged[-1].end = max(merged[-1].end, blk.end)
        else:
            merged.append(blk)
    return merged


@dataclass
class Target:
    at: float            # epoch the room should be at `setpoint`
    setpoint: float
    reason: str          # "schedule" (occupied) / "arrival"
    block_start: float


def next_target(blocks: list[Block], now: float, occupied: bool, eta: float | None) -> Target | None:
    """The next setpoint the zone must hit, and when."""
    blocks = sorted(blocks, key=lambda b: b.start)
    if occupied:
        for b in blocks:
            if b.start > now:
                return Target(b.start, b.setpoint, "schedule", b.start)
        return None
    if eta is None:
        return None
    for b in blocks:
        if b.end > eta:
            at = max(b.start, eta)
            return Target(at, b.setpoint, "arrival", b.start)
    return None


@dataclass
class Decision:
    start_at: float | None
    would_start: bool
    hold: bool          # an already-started request stays on
    release_reason: str | None = None


def decide(now: float, target: Target | None, tin: float | None, lead_minutes: float | None,
           occupied: bool, active_since: float | None, active_target_at: float | None) -> Decision:
    """Start, keep or drop a pre-cool request.

    A request starts once `now` reaches target.at − lead and the room still needs
    cooling. Once started it is kept until the target time has come with someone
    home (the schedule then holds the room), or — for an arrival nobody makes —
    until NOT_HOME_GRACE_MIN after the target time.
    """
    if active_since is not None and active_target_at is not None:
        if occupied and now >= active_target_at:
            return Decision(None, False, False, "target time reached, schedule holds the room")
        if not occupied and now > active_target_at + NOT_HOME_GRACE_MIN * 60:
            return Decision(None, False, False, "nobody arrived within the grace period")
    if target is None or tin is None:
        held = active_since is not None
        return Decision(None, held, held)
    need = tin - target.setpoint
    if lead_minutes is None:
        start_at = now          # can't reach it in the horizon: start as soon as it matters
    else:
        start_at = target.at - lead_minutes * 60
    if active_since is not None:
        return Decision(start_at, True, True)
    would = need > MIN_NEED and now >= start_at and now < target.at + NOT_HOME_GRACE_MIN * 60
    return Decision(start_at, would, False)
