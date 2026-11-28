"""Recovery scoring edge cases seen at Beach on 2026-11-28."""

from custom_components.thermal_model.scorecard import Scorecard


def test_setpoint_reported_after_equipment_start_still_counts():
    # 15:51 case: heat on at 64.2 while the target still read 63.3; 66.8 arrived a minute later.
    sc = Scorecard()
    t = 0.0
    sc.observe("Up", t, 64.2, True, False, "heat_cool", None, False, None, run_start=t, tin_at_start=64.2)
    assert "Up" not in sc.active
    sc.observe("Up", t + 60, 64.3, True, False, "heat", 66.8, True, 20.0, run_start=t, tin_at_start=64.2)
    rec = sc.active["Up"]
    assert rec.t0 == t and rec.tin0 == 64.2
    sc.fill_new_prediction("Up", 18, 22)
    sc.observe("Up", t + 21 * 60, 66.7, True, False, "heat", 66.8, True, None)
    assert sc.stats("Up")["recoveries"] == 1


def test_equipment_stopping_just_short_of_setpoint_counts():
    # 17:42 case: heated 66.1 → 70; the ecobee stopped while the cloud read 69.7.
    sc = Scorecard()
    sc.observe("Up", 0, 66.1, True, False, "heat", 70.0, False, 45.0)
    sc.fill_new_prediction("Up", 44, 50)
    for m, tin in ((10, 67.5), (20, 69.2), (26, 69.7)):
        sc.observe("Up", m * 60, tin, True, False, "heat", 70.0, True, None)
    sc.observe("Up", 27 * 60, 69.7, False, False, "heat", 70.0, True, None)
    st = sc.stats("Up")
    assert st["recoveries"] == 1 and st["last"][0]["actual"] == 27.0


def test_late_pickup_window_and_far_stop():
    sc = Scorecard()
    # run began 10 min ago: too late to pick up
    sc.observe("Up", 600, 64.0, True, False, "heat", 67.0, True, None, run_start=0, tin_at_start=64.0)
    assert "Up" not in sc.active
    # stopping 1.5° short doesn't count; it keeps waiting
    sc.observe("Dn", 0, 62.0, True, False, "heat", 66.0, False, None)
    sc.observe("Dn", 600, 64.5, False, False, "heat", 66.0, True, None)
    assert "Dn" in sc.active
