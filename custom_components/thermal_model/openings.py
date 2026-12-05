"""Estimated window state for rooms without window sensors (v0.11). Pure Python.

The Figtree main house has crank-out casement windows and no contact sensors. By day the
windows are opened and the bedroom's unit is switched off by hand; at night the room is
closed up and cooled. With the windows open the room's air follows the outdoors, humidity
most of all: a closed concrete room sits 10–20 % RH below the outdoor air, an open one
within a few %. So a room is taken to be open when, by day, its unit is off and both its
temperature and its humidity track the outdoor readings. It is taken to be closed again
once the unit runs and the room pulls away from the outdoors, or once it stops tracking
the outdoors for a long stretch. A manual override (an input_boolean, on = open) wins.

Open minutes are kept out of learning: an open room is a different building.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

TOL_F = 3.0              # °F room vs outdoor while tracking (Cielo reports whole degrees)
TOL_RH = 8.0             # % RH room vs outdoor while tracking
OPEN_AFTER_MIN = 30      # tracking this long (unit off, by day) → open
CLOSE_AFTER_MIN = 30     # unit running and room separated this long → closed
STALE_AFTER_MIN = 180    # not tracking at all this long → closed
DAY_START, DAY_END = 7.0, 21.0


@dataclass
class WindowEstimator:
    tol_f: float = TOL_F
    tol_rh: float = TOL_RH
    is_open: bool = False
    reason: str = "start"
    _open_since: float | None = None      # candidate-open condition first seen
    _close_since: float | None = None     # unit running and separated, first seen
    _stale_since: float | None = None     # not tracking, first seen
    _last: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_config(cls, cfg: dict[str, Any] | None) -> "WindowEstimator":
        cfg = cfg or {}
        return cls(tol_f=float(cfg.get("tolerance_f") or TOL_F), tol_rh=float(cfg.get("tolerance_rh") or TOL_RH))

    def tracking(self, tin: float | None, tout: float | None, rh: float | None, rh_out: float | None) -> bool | None:
        """Room follows the outdoors? None when temperatures are missing."""
        if tin is None or tout is None:
            return None
        if abs(tin - tout) > self.tol_f:
            return False
        if rh is None or rh_out is None:
            # Without humidity only a very close temperature match counts.
            return abs(tin - tout) <= 1.0
        return abs(rh - rh_out) <= self.tol_rh

    def update(self, t: float, hour: float, unit_off: bool | None, tin: float | None, tout: float | None,
               rh: float | None, rh_out: float | None, override: bool = False) -> bool:
        trk = self.tracking(tin, tout, rh, rh_out)
        self._last = {"tracking": trk, "unit_off": unit_off,
                      "delta_f": round(tin - tout, 1) if tin is not None and tout is not None else None,
                      "delta_rh": round(rh - rh_out, 1) if rh is not None and rh_out is not None else None}
        if override:
            self.is_open, self.reason = True, "manual override"
            self._open_since = self._close_since = self._stale_since = None
            return True
        if self.reason == "manual override":
            self.is_open, self.reason = False, "override cleared"
        day = DAY_START <= hour < DAY_END
        if not self.is_open:
            if day and unit_off and trk:
                self._open_since = self._open_since if self._open_since is not None else t
                if t - self._open_since >= OPEN_AFTER_MIN * 60:
                    self.is_open, self.reason = True, "unit off by day and room tracking outdoors"
                    self._close_since = self._stale_since = None
            else:
                self._open_since = None
            return self.is_open
        # Open: close once the unit runs and the room separates, or nothing has tracked for long.
        separated = trk is False
        if unit_off is False and separated:
            self._close_since = self._close_since if self._close_since is not None else t
        else:
            self._close_since = None
        if trk is False:
            self._stale_since = self._stale_since if self._stale_since is not None else t
        elif trk:
            self._stale_since = None
        if self._close_since is not None and t - self._close_since >= CLOSE_AFTER_MIN * 60:
            self.is_open, self.reason = False, "unit running and room separated from outdoors"
        elif self._stale_since is not None and t - self._stale_since >= STALE_AFTER_MIN * 60:
            self.is_open, self.reason = False, "room stopped tracking outdoors"
        if not self.is_open:
            self._open_since = self._close_since = self._stale_since = None
        return self.is_open

    def attributes(self) -> dict[str, Any]:
        return {"reason": self.reason, **self._last, "tolerance_f": self.tol_f, "tolerance_rh": self.tol_rh}

    def to_dict(self) -> dict[str, Any]:
        return {"is_open": self.is_open, "reason": self.reason}

    def load_dict(self, d: dict[str, Any] | None) -> None:
        if d:
            self.is_open = bool(d.get("is_open"))
            self.reason = str(d.get("reason") or "restored")
