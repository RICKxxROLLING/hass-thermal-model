"""Learned offset between a room sensor and the unit's own thermostat. Pure Python.

An IR-controlled mini-split (driven through a Cielo bridge) regulates on its own
return-air sensor, high on the wall where the air is warmer, while the room
reading comes from the bridge lower down. So "set 68" may hold the room at 66 or
70 by the bridge's reading. The offset is learned from holds: cool mode with an
unchanged setpoint for an hour, the room reading flat for the last 45 minutes and
within a few degrees of the setpoint. The plateau (median reading) minus the setpoint is one
observation; observations are averaged with a slow EMA.

    room plateau ≈ setpoint + offset

The coordinator uses setpoint + offset wherever it needs the temperature the
room will actually settle at: judging cooling effort from the command, recovery
targets and the scorecard.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from typing import Any

SETTLE_MINUTES = 60      # setpoint unchanged at least this long
FLAT_MINUTES = 45        # room reading flat over this trailing span
FLAT_SPAN = 1.0          # °F: max − min over the flat span (whole-degree sensors flicker by 1)
MAX_GAP = 3.0            # °F: plateaus further from the setpoint are capacity limits, not offset
OBS_EVERY = 30 * 60      # at most one observation per 30 minutes
ALPHA = 0.25
FULL_WEIGHT_AFTER = 3    # observations before the offset is used at full strength
MAX_OFFSET = 4.0


@dataclass
class OffsetLearner:
    offset: float = 0.0
    count: int = 0
    last_obs: float | None = None
    last_t: float = 0.0
    _sp: float | None = None
    _sp_since: float = 0.0
    _readings: deque = field(default_factory=lambda: deque(maxlen=600))   # room for sub-minute refreshes

    @property
    def value(self) -> float:
        """Offset to apply, faded in over the first few observations."""
        return self.offset * min(1.0, self.count / FULL_WEIGHT_AFTER)

    def observe(self, t: float, mode: str | None, setpoint: float | None, tin: float | None) -> float | None:
        """Feed one sample (epoch seconds). Returns a new observation when one is taken."""
        if mode != "cool" or setpoint is None or tin is None:
            self._sp = None
            self._readings.clear()
            return None
        if self._sp != setpoint:
            self._sp, self._sp_since = setpoint, t
            self._readings.clear()
        self._readings.append((t, tin))
        if t - self._sp_since < SETTLE_MINUTES * 60 or t - self.last_t < OBS_EVERY:
            return None
        flat = [v for ts, v in self._readings if ts >= t - FLAT_MINUTES * 60]
        span_ok = self._readings[0][0] <= t - FLAT_MINUTES * 60 + 120
        if not flat or not span_ok or max(flat) - min(flat) > FLAT_SPAN:
            return None
        srt = sorted(flat)
        obs = srt[len(srt) // 2] - setpoint     # median: the tail of a pull-down doesn't bias it
        if abs(obs) > MAX_GAP:
            return None
        self.offset = obs if self.count == 0 else (1 - ALPHA) * self.offset + ALPHA * obs
        self.offset = max(-MAX_OFFSET, min(MAX_OFFSET, self.offset))
        self.count += 1
        self.last_obs, self.last_t = obs, t
        return obs

    def shift(self, delta: float) -> None:
        """The room sensor was recalibrated by `delta`: move what was learned onto the new scale."""
        self.offset = max(-MAX_OFFSET, min(MAX_OFFSET, self.offset + delta))
        if self.last_obs is not None:
            self.last_obs += delta
        self._readings.clear()
        self._sp = None

    def to_dict(self) -> dict[str, Any]:
        return {"offset": self.offset, "count": self.count, "last_obs": self.last_obs, "last_t": self.last_t}

    def load_dict(self, data: dict[str, Any] | None) -> None:
        if not data:
            return
        self.offset = float(data.get("offset") or 0.0)
        self.count = int(data.get("count") or 0)
        self.last_obs = data.get("last_obs")
        self.last_t = float(data.get("last_t") or 0.0)
