"""Phase 5 readiness and live-control decisions (pure Python)."""

from custom_components.thermal_model.control import (
    RETURN_GRACE_MINUTES, ZoneControlInput, in_control, mode_readiness, should_rearm_away,
    should_release_away, should_start_recovery,
)


def ev(mode, pred, actual, aux=0):
    return {"outcome": "reached", "mode": mode, "pred_new": pred, "actual": actual, "aux_minutes": aux}


def test_readiness_needs_15_recoveries_and_ignores_aux():
    rmse = {"Upstairs": 0.5, "Downstairs": 0.4}
    evs = [ev("heat", 60, 60 + (i % 5) * 3) for i in range(14)]
    assert not mode_readiness(evs, "heat", rmse)["ready"]
    evs.append(ev("heat", 50, 55))
    r = mode_readiness(evs, "heat", rmse)
    assert r["ready"] and r["recoveries"] == 15 and r["aux_recoveries"] == 0
    assert not mode_readiness(evs, "cool", rmse)["ready"]            # each mode on its own
    assert not mode_readiness(evs, "heat", {"Upstairs": 1.3, "Downstairs": 0.4})["ready"]
    bad = evs + [ev("heat", 30, 120)] * 3                            # p90 blows past 30 min
    assert not mode_readiness(bad, "heat", rmse)["ready"]


def zone(**kw):
    base = dict(direction="heat", live_heat=True, live_cool=False, tin=62.0, rmse=0.5, drift_ready=True,
                thermostat_mode="heat", recovering=False, manual=False, away=False, hold=False)
    base.update(kw)
    return ZoneControlInput(**base)


def test_in_control_and_fallbacks():
    assert in_control(zone()) == (True, "in control")
    assert in_control(zone(live_heat=False))[0] is False                       # shadow
    assert in_control(zone(direction="cool"))[0] is False                      # cooling still shadow
    assert "fallback" in in_control(zone(rmse=2.0))[1]
    assert "fallback" in in_control(zone(tin=None))[1]
    assert in_control(zone(thermostat_mode="off"))[0] is False


def test_start_recovery_respects_schedule_flags():
    assert should_start_recovery(zone(), True)
    assert not should_start_recovery(zone(), False)
    for flag in ("recovering", "manual", "away", "hold"):
        assert not should_start_recovery(zone(**{flag: True}), True)
    assert not should_start_recovery(zone(live_heat=False), True)


def test_return_release_and_rearm():
    z = zone(away=True)
    assert should_release_away(z, True, someone_home=False)
    assert not should_release_away(z, False, someone_home=False)
    assert not should_release_away(zone(away=True, live_heat=False), True, someone_home=False)
    eta = 1_000_000.0
    assert not should_rearm_away(eta, eta + 60, someone_home=False, away=False)
    assert should_rearm_away(eta, eta + RETURN_GRACE_MINUTES * 60 + 1, someone_home=False, away=False)
    assert not should_rearm_away(eta, eta + 99999, someone_home=True, away=False)


def test_setback_raise_only_when_away_live_and_never_deeper():
    from custom_components.thermal_model.control import setback_raise
    zi = zone
    away = zi(direction="heat", away=True)
    assert setback_raise(away, True, False, 64.3, 60.0) == 4.5          # pull 60 up toward comfort
    assert setback_raise(away, True, False, 58.0, 60.0) == 0.0          # never deeper than the limit
    assert setback_raise(away, True, True, 64.0, 60.0) == 0.0           # someone home
    assert setback_raise(away, False, False, 64.0, 60.0) == 0.0         # not in control
    assert setback_raise(zi(direction="heat", away=False), True, False, 64.0, 60.0) == 0.0
    assert setback_raise(zi(direction="heat", away=True, live_heat=False), True, False, 64.0, 60.0) == 0.0
    cool = zi(direction="cool", away=True, live_cool=True)
    assert setback_raise(cool, True, False, 75.0, 78.0) == -3.0         # lower the away cool setpoint
    assert setback_raise(cool, True, False, 80.0, 78.0) == 0.0
    assert setback_raise(zi(direction=None, away=True), True, False, 64.0, 60.0) == 0.0
