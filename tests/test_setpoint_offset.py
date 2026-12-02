"""v0.9.1: learned offset between the room reading and the unit's own thermostat."""

from __future__ import annotations

from homeassistant.core import State

from custom_components.thermal_model.coordinator import commanded_stage
from custom_components.thermal_model.setpoint_offset import FULL_WEIGHT_AFTER, OffsetLearner


def _hold(lr: OffsetLearner, t0: float, sp: float, plateau: float, minutes: int = 120,
          pull: float = 6.0) -> float:
    """Pull down from plateau+pull to the plateau over 30 min, then hold flat."""
    t = t0
    for m in range(minutes):
        tin = round(max(plateau, plateau + pull - m * pull / 30))
        lr.observe(t, "cool", sp, tin)
        t += 60
    return t


def test_learns_plateau_above_setpoint() -> None:
    lr = OffsetLearner()
    t = _hold(lr, 0, 68, 70)
    assert lr.count >= 1 and lr.last_obs == 2.0
    for _ in range(4):
        lr.observe(t, "off", 68, 75)      # off between runs resets the hold
        t = _hold(lr, t + 3600, 68, 70)
    assert abs(lr.offset - 2.0) < 0.01 and lr.value == lr.offset


def test_fades_in_and_ignores_capacity_limits() -> None:
    lr = OffsetLearner()
    _hold(lr, 0, 68, 69, minutes=91)       # exactly one observation
    assert lr.count == 1 and lr.value == 1.0 / FULL_WEIGHT_AFTER
    stuck = OffsetLearner()
    _hold(stuck, 0, 75, 81)                # afternoon: unit flat out, room stuck 6 °F high
    assert stuck.count == 0


def test_no_observation_while_still_pulling_down() -> None:
    lr = OffsetLearner()
    t = 0.0
    for m in range(120):
        lr.observe(t, "cool", 68, 84 - m * 0.1)   # still falling
        t += 60
    assert lr.count == 0


def test_commanded_stage_uses_offset() -> None:
    ctl = State("climate.x", "cool", {"temperature": 68})
    # room reads 70: with a +2 offset the unit is at its own setpoint → throttling, effort unknown
    assert commanded_stage(ctl, 70.0, 2.0) == (0.0, False, False)
    # without the offset it would have been counted as flat out
    assert commanded_stage(ctl, 70.0, 0.0)[0] == 1.0
    assert commanded_stage(ctl, 72.0, 2.0)[0] == 1.0
