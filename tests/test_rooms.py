"""Room-priority weighting (pure Python)."""

from custom_components.thermal_model.rooms import (
    W_BACKGROUND, W_PRIORITY, Room, RoomOffsets, RoomReading, comfort_temperature,
    room_weights, setpoint_shift,
)

NOW = 1_000_000.0
ROOMS = [
    Room("Thermostat", "s.t", "b.t", role="thermostat"),
    Room("Alex", "s.a", "b.a", motion_bedroom=True),
    Room("Guest", "s.g", "b.g", toggle=True),
    Room("Office", "s.o", "b.o"),
    Room("Riley", "s.r", "b.r", sleepers=["Riley"]),
    Room("Basement", "s.b", "b.b", role="boundary"),
]


def readings(**kw):
    base = {"Thermostat": 60.0, "Alex": 61.0, "Guest": 61.5, "Office": 62.0, "Riley": 64.0, "Basement": 55.0}
    return {n: RoomReading(temp=t, **kw.get(n, {})) for n, t in base.items()}


def test_sleep_prioritises_home_sleeper_and_skips_non_comfort():
    w, why, regime = room_weights(ROOMS, readings(), NOW, "sleep", {"Riley"}, True)
    assert regime == "sleep"
    assert "Thermostat" not in w and "Basement" not in w
    assert w["Riley"] == W_PRIORITY and w["Alex"] == W_BACKGROUND and w["Office"] == W_BACKGROUND


def test_alex_counts_at_night_when_motion_seen_this_evening():
    r = readings(Alex={"last_seen": NOW - 3 * 3600})
    w, why, _ = room_weights(ROOMS, r, NOW, "sleep", {"Riley"}, True)
    assert w["Alex"] == W_PRIORITY and why["Alex"] == "motion tonight"
    r = readings(Alex={"last_seen": NOW - 20 * 3600})
    w, _, _ = room_weights(ROOMS, r, NOW, "sleep", {"Riley"}, True)
    assert w["Alex"] == W_BACKGROUND


def test_day_prioritises_room_in_use():
    r = readings(Office={"occupied": True})
    w, _, regime = room_weights(ROOMS, r, NOW, "day", {"Riley"}, True)
    assert regime == "day" and w["Office"] == W_PRIORITY
    assert w["Riley"] == W_BACKGROUND and w["Alex"] == W_BACKGROUND


def test_away_is_plain_average_and_fallback_when_nothing_matches():
    w, _, regime = room_weights(ROOMS, readings(), NOW, "sleep", set(), False)
    assert regime == "away" and set(w.values()) == {1.0}
    # asleep, but the sleeper isn't home and Alex is quiet → fall back to equal weights
    w, why, _ = room_weights(ROOMS, readings(), NOW, "sleep", {"Heather"}, True)
    assert set(w.values()) == {1.0} and "fallback" in why["Riley"]


def test_comfort_and_shift():
    r = readings()
    w, _, _ = room_weights(ROOMS, r, NOW, "sleep", {"Riley"}, True)
    c = comfort_temperature(w, r)
    assert 63.0 < c < 64.0
    # ecobee average 62.3, Riley's room warmer → turn the heat down
    assert setpoint_shift(62.3, c) < 0
    assert setpoint_shift(62.0, 62.2) == 0.0           # deadband
    assert setpoint_shift(60.0, 66.0) == -3.0          # clamped
    assert setpoint_shift(62.0, 60.6) == 1.5           # half-degree steps


def test_room_offsets_learn_per_mode():
    o = RoomOffsets()
    for _ in range(200):
        o.update("Riley", "heat", 64.0, 62.5)
        o.update("Riley", "idle", 62.6, 62.5)
    assert abs(o.get("Riley", "heat") - 1.5) < 0.01
    assert abs(o.get("Riley", "idle") - 0.1) < 0.01
    o2 = RoomOffsets()
    o2.load_dict(o.to_dict())
    assert o2.get("Riley", "heat") == o.get("Riley", "heat")


def test_low_weight_room_and_freeze_guard():
    rooms = [Room("Office", "s.o", "b.o"), Room("Riley", "s.r", "b.r", sleepers=["Riley"]),
             Room("Basement", "s.b", "b.b", weight_scale=0.1, freeze_below=45)]
    r = {"Office": RoomReading(62.0), "Riley": RoomReading(63.0), "Basement": RoomReading(58.0)}
    w, why, _ = room_weights(rooms, r, NOW, "day", set(), False)       # away: plain average, basement ×0.1
    share = w["Basement"] / sum(w.values())
    assert 0.03 < share < 0.06 and "×0.1" in why["Basement"]
    r["Basement"] = RoomReading(41.0)
    w, why, _ = room_weights(rooms, r, NOW, "day", set(), False)
    assert w["Basement"] / sum(w.values()) > 0.7 and "freeze guard" in why["Basement"]


def test_toggle_bedroom_only_counts_when_switched_on():
    w, why, _ = room_weights(ROOMS, readings(), NOW, "sleep", {"Riley"}, True)
    assert w["Guest"] == W_BACKGROUND
    w, why, _ = room_weights(ROOMS, readings(), NOW, "sleep", {"Riley"}, True, toggled={"Guest"})
    assert w["Guest"] == W_PRIORITY and why["Guest"] == "marked in use"
