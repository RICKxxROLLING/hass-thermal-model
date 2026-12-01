"""v0.8: pre-cool planning from comfort schedules and arrivals."""

from __future__ import annotations

from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from custom_components.thermal_model.precool import (
    NOT_HOME_GRACE_MIN, Target, block_intervals, decide, next_target,
)

AST = ZoneInfo("America/Puerto_Rico")
EVENING = {d: [{"from": "16:00:00", "to": "20:00:00"}] for d in
           ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")}
NIGHT = {d: [{"from": time(0, 0), "to": time(8, 0)}, {"from": "20:00:00", "to": "24:00:00"}] for d in EVENING}


def at(h: int, m: int = 0, day: int = 8) -> datetime:
    return datetime(2026, 12, day, h, m, tzinfo=AST)


def blocks(now: datetime, night_sp: float = 68.0):
    return block_intervals(EVENING, 72.0, now, 3, AST) + block_intervals(NIGHT, night_sp, now, 3, AST)


# ---------------- intervals ----------------

def test_night_slots_merge_across_midnight() -> None:
    b = block_intervals(NIGHT, 68.0, at(12), 2, AST)
    nights = [(datetime.fromtimestamp(x.start, AST), datetime.fromtimestamp(x.end, AST)) for x in b]
    assert (at(20), at(8, day=9)) in nights          # 20:00–24:00 + 00:00–08:00 is one block


def test_time_objects_and_strings_agree() -> None:
    a = block_intervals({"monday": [{"from": "16:00", "to": "20:00"}]}, 72, at(12, day=7), 1, AST)
    b = block_intervals({"monday": [{"from": time(16), "to": time(20)}]}, 72, at(12, day=7), 1, AST)
    assert [(x.start, x.end) for x in a] == [(x.start, x.end) for x in b]


# ---------------- targets ----------------

def test_occupied_targets_the_next_block() -> None:
    now = at(13)
    t = next_target(blocks(now), now.timestamp(), occupied=True, eta=None)
    assert t.reason == "schedule" and t.setpoint == 72 and t.at == at(16).timestamp()
    now = at(17)                                     # inside the evening block: next is the night
    t = next_target(blocks(now), now.timestamp(), occupied=True, eta=None)
    assert t.setpoint == 68 and t.at == at(20).timestamp()


def test_away_without_eta_has_no_target() -> None:
    now = at(13)
    assert next_target(blocks(now), now.timestamp(), occupied=False, eta=None) is None


def test_arrival_in_a_gap_aims_at_the_next_block() -> None:
    """Riley's flight: lands 14:37, home ~15:52; the evening block starts at 16:00."""
    now = at(10)
    eta = at(15, 52).timestamp()
    t = next_target(blocks(now), now.timestamp(), occupied=False, eta=eta)
    assert t.reason == "arrival" and t.setpoint == 72 and t.at == at(16).timestamp()


def test_arrival_inside_a_block_aims_at_the_arrival() -> None:
    now = at(15)
    eta = at(21, 30).timestamp()
    t = next_target(blocks(now), now.timestamp(), occupied=False, eta=eta)
    assert t.setpoint == 68 and t.at == eta


# ---------------- decisions ----------------

def tgt(h: int = 16, sp: float = 72.0) -> Target:
    return Target(at(h).timestamp(), sp, "schedule", at(h).timestamp())


def test_waits_until_the_lead_then_starts() -> None:
    d = decide(at(14).timestamp(), tgt(), 78.0, 90, True, None, None)
    assert not d.would_start and d.start_at == at(14, 30).timestamp()
    d = decide(at(14, 31).timestamp(), tgt(), 78.0, 90, True, None, None)
    assert d.would_start and not d.hold


def test_no_need_no_start() -> None:
    d = decide(at(15, 50).timestamp(), tgt(), 72.3, 30, True, None, None)
    assert not d.would_start


def test_unreachable_starts_now() -> None:
    d = decide(at(9).timestamp(), tgt(), 90.0, None, True, None, None)
    assert d.would_start and d.start_at == at(9).timestamp()


def test_started_request_is_held_then_released() -> None:
    since, target_at = at(14, 31).timestamp(), at(16).timestamp()
    d = decide(at(15).timestamp(), tgt(), 74.0, 20, True, since, target_at)
    assert d.would_start and d.hold                 # held even though the lead no longer says start
    d = decide(at(16).timestamp(), None, 72.0, None, True, since, target_at)
    assert not d.would_start and "schedule holds" in d.release_reason


def test_arrival_nobody_makes_is_dropped_after_grace() -> None:
    since, target_at = at(15).timestamp(), at(16).timestamp()
    d = decide(at(17).timestamp(), None, 72.0, None, False, since, target_at)
    assert d.hold                                   # flight late: keep the room ready
    later = at(16).timestamp() + (NOT_HOME_GRACE_MIN + 1) * 60
    d = decide(later, None, 72.0, None, False, since, target_at)
    assert not d.would_start and d.release_reason


# ---------------- integration ----------------

@pytest.fixture
def ha(recorder_mock, enable_custom_integrations, hass):
    return hass


async def test_figtree_precool_plan_and_helper(ha, freezer) -> None:
    hass = ha
    from homeassistant.setup import async_setup_component
    from homeassistant.util import dt as dt_util
    from pytest_homeassistant_custom_component.common import MockConfigEntry

    from custom_components.thermal_model.const import DOMAIN, FIGTREE_COTTAGE_DEFAULTS
    from test_figtree import set_figtree_states

    await hass.config.async_set_time_zone("America/Puerto_Rico")
    freezer.move_to(at(13))
    days = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
    assert await async_setup_component(hass, "schedule", {"schedule": {
        "cottage_evening_hours": {"name": "Cottage evening", **{d: [{"from": "16:00:00", "to": "20:00:00"}] for d in days}},
        "cottage_night_hours": {"name": "Cottage night", **{d: [{"from": "00:00:00", "to": "08:00:00"},
                                                                 {"from": "20:00:00", "to": "24:00:00"}] for d in days}},
    }})
    assert await async_setup_component(hass, "input_number", {"input_number": {
        "cottage_evening_setpoint": {"min": 60, "max": 85, "initial": 72},
        "cottage_comfort_setpoint": {"min": 60, "max": 85, "initial": 68},
        "cottage_kitchen_night_setpoint": {"min": 60, "max": 85, "initial": 72},
        "cottage_precool_kitchen": {"min": 0, "max": 85, "initial": 0},
        "cottage_precool_bedroom": {"min": 0, "max": 85, "initial": 0},
    }})
    set_figtree_states(hass)
    hass.states.async_set("person.riley", "home")
    entry = MockConfigEntry(domain=DOMAIN, data=FIGTREE_COTTAGE_DEFAULTS, unique_id=DOMAIN)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    coord = entry.runtime_data
    await coord.async_refresh()
    await hass.async_block_till_done()

    assert coord.precool_zones == ["Cottage Kitchen", "Cottage Bedroom"]
    assert set(coord.schedules) == {"schedule.cottage_evening_hours", "schedule.cottage_night_hours"}
    s = hass.states.get("sensor.thermal_model_cottage_bedroom_pre_cool_start")
    assert s is not None, sorted(e for e in hass.states.async_entity_ids() if "pre" in e)
    assert s.attributes["reason"] == "schedule" and s.attributes["target"] == 72
    assert dt_util.parse_datetime(s.attributes["target_at"]) == at(16)
    assert s.attributes["occupied"] is True

    # Shadow: a started request is tracked, but the helper is never set.
    plan = coord.data["Cottage Bedroom"]["precool"]
    outputs = {"Cottage Bedroom": {"precool": {**plan, "would_start": True, "release": None},
                                   "control": {"in_control": False}}}
    await coord._apply_precool(outputs)
    await hass.async_block_till_done()
    assert "Cottage Bedroom" in coord.precool_active
    assert float(hass.states.get("input_number.cottage_precool_bedroom").state) == 0
    # Live and in control: the helper carries the target; released → back to 0.
    coord.live["cool"] = True
    outputs["Cottage Bedroom"]["control"] = {"in_control": True}
    await coord._apply_precool(outputs)
    await hass.async_block_till_done()
    assert float(hass.states.get("input_number.cottage_precool_bedroom").state) == 72
    outputs["Cottage Bedroom"]["precool"]["release"] = "target time reached, schedule holds the room"
    await coord._apply_precool(outputs)
    await hass.async_block_till_done()
    assert "Cottage Bedroom" not in coord.precool_active
    assert float(hass.states.get("input_number.cottage_precool_bedroom").state) == 0
    assert await hass.config_entries.async_unload(entry.entry_id)
