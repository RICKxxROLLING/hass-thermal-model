"""Recovery self-correction."""

from custom_components.thermal_model.calibration import recovery_factor, scale, walk_forward
from custom_components.thermal_model.scorecard import Scorecard


def ev(zone, mode, raw, actual, new=None, t0=0):
    e = {"zone": zone, "mode": mode, "pred_new": raw if new is None else new, "actual": actual,
         "outcome": "reached", "t0": t0}
    if new is not None:
        e["pred_raw"] = raw
    return e


def test_factor_learns_pessimism_and_shrinks_with_few_runs():
    one = recovery_factor([ev("Up", "heat", 40, 20)], "Up", "heat")
    many = recovery_factor([ev("Up", "heat", 40, 20)] * 8, "Up", "heat")
    assert 0.5 < one["factor"] < many["factor"] + 0.3
    assert abs(many["factor"] - 0.5 * 1) < 0.1   # 8 runs at half: close to 0.5
    assert recovery_factor([], "Up", "heat")["factor"] == 1.0
    assert recovery_factor([ev("Up", "cool", 40, 20)], "Up", "heat")["n"] == 0


def test_fades_when_raw_model_catches_up():
    old = [ev("Up", "heat", 40, 20)] * 8
    # physics learning caught up: raw predictions now match reality
    caught_up = old + [ev("Up", "heat", 20, 20, new=10)] * 8
    assert recovery_factor(caught_up, "Up", "heat")["factor"] == 1.0


def test_clamped_and_ignores_tiny_predictions():
    assert recovery_factor([ev("Up", "heat", 100, 5)] * 8, "Up", "heat")["factor"] == 0.4
    assert recovery_factor([ev("Up", "heat", 3, 30)], "Up", "heat")["n"] == 0


def test_walk_forward_never_uses_the_run_itself():
    evs = [ev("Up", "heat", 40, 20, t0=i) for i in range(3)]
    wf = walk_forward(evs)
    assert wf[0]["pred_new"] == 40 and wf[0]["factor_used"] == 1.0
    assert wf[1]["pred_new"] < 40 and wf[2]["pred_new"] < wf[1]["pred_new"]


def test_scale_and_scorecard_keep_raw():
    assert scale({"minutes": 40, "p10": None, "p90": 50}, 0.5) == {"minutes": 20.0, "p10": None, "p90": 25.0}
    sc = Scorecard()
    sc.observe("Up", 0, 66.0, True, False, "heat", 70.0, False, 40.0)
    sc.fill_new_prediction("Up", 25, 30, raw=40)
    assert sc.active["Up"].pred_raw == 40 and sc.active["Up"].pred_new == 25
