"""v0.9: hidden wall node for heavy masonry (heat soak)."""

from __future__ import annotations

import random

import pytest

from custom_components.thermal_model.model import (
    FEATURES, Inputs, ZoneModel, joint_simulate, wall_step,
)
from custom_components.thermal_model.windows import Sample, replay_error

TAU_IN, TAU_OUT = 8.0, 30.0


def test_wall_step_relaxes_toward_weighted_mean() -> None:
    w = wall_step(85.0, 75.0, 85.0, TAU_IN, TAU_OUT, minutes=60 * 400)
    a, b = 1 / TAU_IN, 1 / TAU_OUT
    assert w == pytest.approx((a * 75 + b * 85) / (a + b), abs=1e-6)
    # one hour moves it only a little: the wall is slow
    one = wall_step(85.0, 75.0, 85.0, TAU_IN, TAU_OUT, minutes=60)
    assert 83.5 < one < 85.0


def _truth(tin, tw, tout, cool, k=0.3, cap=-6.0, env=0.1):
    return env * (tout - tin) + k * (tw - tin) + cap * cool + 0.5


def _run(minutes, cool_on, tin=84.0, tw=84.0, tout=85.0):
    """Ground-truth two-node cottage: AC cools the air, the wall soaks heat back."""
    out = []
    for m in range(minutes):
        cool = 1.0 if cool_on(m) else 0.0
        out.append((m, tin, tw, cool))
        r = _truth(tin, tw, tout, cool)
        tw = wall_step(tw, tin, tout, TAU_IN, TAU_OUT, 1)
        tin += r / 60
    return out


def test_learns_heat_soak_and_predicts_rebound() -> None:
    rng = random.Random(3)
    m = ZoneModel(prior={"mass": (0.2, 0.3)}, extras=("mass",), wall=(TAU_IN, TAU_OUT))
    one = ZoneModel()
    # many cool-down/rebound cycles
    for _ in range(40):
        start = 78 + rng.random() * 8
        trace = _run(240, lambda mm: mm < 90, tin=start, tw=start + rng.random() * 2)
        for i in range(0, len(trace) - 40, 10):
            (_, t0, w0, c0), (_, t1, _, _) = trace[i], trace[i + 40]
            rate = (t1 - t0) / (40 / 60) + rng.gauss(0, 0.1)
            cool = sum(c for *_, c in trace[i:i + 40]) / 40
            x = Inputs(tout=85.0, cool=cool, twall=w0)
            m.update(t0, x, rate)
            one.update(t0, Inputs(tout=85.0, cool=cool), rate)
    assert m.named_params()["mass"] > 0.1
    # Rebound: 60 minutes after the AC stops, with the wall still warm
    trace = _run(150, lambda mm: mm < 90)
    _, t90, w90, _ = trace[90]
    _, t150, _, _ = trace[149]
    p_wall = m.simulate(t90, Inputs(tout=85.0, twall=w90), 59)
    p_one = one.simulate(t90, Inputs(tout=85.0), 59)
    assert abs(p_wall - t150) < abs(p_one - t150)
    assert abs(p_wall - t150) < 0.5


def test_no_wall_is_unchanged() -> None:
    """Zones without a wall node: same features, same random draws, same predictions."""
    m = ZoneModel()
    assert m.wall is None
    x = Inputs(tout=90.0, cool=1.0)
    assert m.simulate(80.0, x, 30) == m.simulate(80.0, Inputs(tout=90.0, cool=1.0, twall=None), 30)
    assert FEATURES[-1] == "mass"
    assert m._draw(random.Random(1)) == ZoneModel(extras=())._draw(random.Random(1))


def test_joint_simulation_carries_wall_state() -> None:
    m = ZoneModel(prior={"mass": (0.5, 0.01)}, extras=("mass",), wall=(TAU_IN, TAU_OUT))
    models = {"a": m}
    # AC off, room cooler than the warm wall: the room warms faster than with the wall at room temp
    warm, _ = joint_simulate(models, {"a": 75.0}, {"a": Inputs(tout=75.0, twall=85.0)}, 60)
    flat, _ = joint_simulate(models, {"a": 75.0}, {"a": Inputs(tout=75.0, twall=75.0)}, 60)
    assert warm["a"] > flat["a"] + 1.0


def test_free_float_includes_wall_equilibrium() -> None:
    m = ZoneModel(prior={"mass": (0.5, 0.01), "gain": (0.0, 0.001), "gain_sin": (0.0, 0.001),
                         "gain_cos": (0.0, 0.001)}, extras=("mass",), wall=(TAU_IN, TAU_OUT))
    ff = m.free_float(Inputs(tout=80.0, twall=90.0, hour=6.0))
    # with no gains the room and wall both settle at outdoor
    assert ff == pytest.approx(80.0, abs=0.3)


def test_replay_error_steps_the_wall() -> None:
    m = ZoneModel(prior={"mass": (0.5, 0.01)}, extras=("mass",), wall=(TAU_IN, TAU_OUT))
    t0 = 1_700_000_000.0
    samples = [Sample(t=t0 + i * 60, tin=75.0 + i * 0.05, tout=80.0, twall=85.0) for i in range(61)]
    err = replay_error(m, samples, 60)
    assert err is not None


def test_seed_unused_starts_a_new_wall_at_the_zone_prior_but_keeps_learned_values():
    from custom_components.thermal_model.model import IDX, ZoneModel
    stored = ZoneModel().to_dict()                     # e.g. Beach before v0.9.4: mass never used
    m = ZoneModel(prior={"mass": (0.5, 0.5)}, extras=("mass",), wall=(2.0, 30.0))
    m.load_dict(stored)
    assert m.theta[IDX["mass"]] == 0.0
    assert m.seed_unused("mass") and m.theta[IDX["mass"]] == 0.5
    assert not m.seed_unused("mass")                   # only once
    learned = ZoneModel(prior={"mass": (0.27, 0.25)}, extras=("mass",), wall=(8.0, 30.0))
    learned.theta[IDX["mass"]] = 0.31
    learned.P[IDX["mass"]][0] = learned.P[0][IDX["mass"]] = 0.01
    assert not learned.seed_unused("mass") and learned.theta[IDX["mass"]] == 0.31
