"""v0.10: measured geometry, metered heat sources, workshop migration."""

from __future__ import annotations

import pytest

from custom_components.thermal_model import geometry as geo
from custom_components.thermal_model.const import (
    BEACH_DEFAULTS, BEACH_GEOMETRY_DOWNSTAIRS, BEACH_GEOMETRY_UPSTAIRS, CONF_ZONES,
)
from custom_components.thermal_model.heat_sources import all_metered, source_kw, zone_kw
from custom_components.thermal_model.model import IDX, ZoneModel


def test_effective_glass_splits_corners_and_discounts_shade() -> None:
    g = {"glass_m2": {"e": [2.0, 1.0], "ne": [1.0, 0.0], "w": [0.0, 10.0]}}
    eff = geo.effective_glass(g)
    assert eff["e"] == pytest.approx(2.0 + 0.3 + 0.5)
    assert eff["n"] == pytest.approx(0.5)
    assert eff["w"] == pytest.approx(3.0)
    assert eff["s"] == 0.0


def test_beach_solar_priors_from_scans() -> None:
    up = geo.solar_prior(BEACH_GEOMETRY_UPSTAIRS)
    dn = geo.solar_prior(BEACH_GEOMETRY_DOWNSTAIRS)
    assert up["e"] == pytest.approx(1.2, abs=0.01)          # calibration point
    assert up["w"] > 0.6                                     # west glass was undercounted
    assert dn["e"] < 0.25                                    # all under the covered deck
    assert dn["w"] > dn["e"]


def test_heat_capacity_and_ua_round_trip() -> None:
    c = geo.heat_capacity_estimate(BEACH_GEOMETRY_UPSTAIRS)
    assert 1.0 < c < 2.5                                     # kWh/°F
    g, sd = geo.appliance_prior(BEACH_GEOMETRY_UPSTAIRS)
    assert g == pytest.approx(1 / c, rel=1e-2) and sd == g
    cap, ua = geo.learned_physics(envelope=0.05, appliance=2.0)
    assert cap == pytest.approx(0.5)
    assert ua == pytest.approx(0.05 * 0.5 * 1800)
    assert geo.learned_physics(0.05, 0.0) is None
    assert geo.ua_estimate(BEACH_GEOMETRY_UPSTAIRS) > geo.ua_estimate(BEACH_GEOMETRY_DOWNSTAIRS)


def test_power_source_in_kw() -> None:
    assert source_kw({"entity": "s"}, "1130", False) == (1.13, True)
    assert source_kw({"entity": "s"}, "unavailable", True) == (0.0, False)
    assert source_kw({"entity": "s"}, "-5", False)[0] == 0.0


def test_nox_hysteresis() -> None:
    src = {"entity": "nox", "kw": 3.0, "on_above": 10, "off_below": 4}
    mem: list[bool] = []
    seq = ["1", "8", "12", "7", "5", "3.9", "8"]
    out = [zone_kw([src], [v], mem) for v in seq]
    assert out == [0.0, 0.0, 3.0, 3.0, 3.0, 0.0, 0.0]


def test_binary_and_mixed_sources() -> None:
    srcs = [{"entity": "b", "kw": 2.0}, {"entity": "w"}]
    mem: list[bool] = []
    assert zone_kw(srcs, ["on", "500"], mem) == 2.5
    assert zone_kw(srcs, ["off", None], mem) == 0.0
    assert not all_metered(srcs)
    assert all_metered([{"entity": "w"}, {"entity": "x"}])


def test_seed_unused_restarts_untouched_feature_at_new_prior() -> None:
    m = ZoneModel(prior={"appliance": (0.2, 0.3)}, extras=("appliance",))
    stored = m.to_dict()
    new = ZoneModel(prior={"appliance": (2.0, 2.0)}, extras=("appliance",))
    new.load_dict(stored)
    i = IDX["appliance"]
    assert new.theta[i] == pytest.approx(0.2)
    assert new.seed_unused("appliance")
    assert new.theta[i] == pytest.approx(2.0)
    assert not new.seed_unused("appliance")                  # already at the prior
    new.P[i][0] = new.P[0][i] = 1e-3                         # learned: couples to others
    new.theta[i] = 1.1
    assert not new.seed_unused("appliance")


def test_migration_makes_workshop_boundary_only() -> None:
    from custom_components.thermal_model import migrate_zones
    import copy
    old = copy.deepcopy(BEACH_DEFAULTS)
    for z in old[CONF_ZONES]:
        for r in z.get("rooms", []):
            if r["name"] == "Basement":
                r["weight_scale"] = 0.1
    new = migrate_zones(old)
    rooms = [r for z in new[CONF_ZONES] for r in z.get("rooms", []) if r["name"] == "Basement"]
    assert rooms and rooms[0]["weight_scale"] == 0.0 and rooms[0]["freeze_below"] == 45
    assert old != new                                        # input untouched


# ---------------- v0.10.2: heat-pump ratings as the watt reference ----------------
from custom_components.thermal_model.const import BEACH_EQUIPMENT_DOWNSTAIRS, BEACH_EQUIPMENT_UPSTAIRS


def test_rated_capacity_curve() -> None:
    eq = BEACH_EQUIPMENT_DOWNSTAIRS
    assert geo.hp_capacity_kw(eq, 47) == pytest.approx(22800 / 3412.14)
    assert geo.hp_capacity_kw(eq, 17) == pytest.approx(14400 / 3412.14)
    mid = geo.hp_capacity_kw(eq, 32)
    assert geo.hp_capacity_kw(eq, 17) < mid < geo.hp_capacity_kw(eq, 47)
    assert geo.hp_capacity_kw(eq, 55) > geo.hp_capacity_kw(eq, 47)        # extrapolates upward
    assert geo.hp_capacity_kw(BEACH_EQUIPMENT_UPSTAIRS, 0) >= 0.0


def test_capacity_from_heat_pump_weights_learned_knots() -> None:
    eq = BEACH_EQUIPMENT_UPSTAIRS
    cap40 = geo.hp_capacity_kw(eq, 40)
    cap55 = geo.hp_capacity_kw(eq, 55)
    knots = [(10, 3.0, 0.0), (25, 0.0, 0.9), (40, cap40 / 1.5, 0.9), (55, cap55 / 1.5, 0.9), (70, 1.0, 1.0)]
    c, used = geo.capacity_from_heat_pump(knots, eq)
    assert c == pytest.approx(1.5)
    assert [u['outdoor_f'] for u in used] == [40, 55]
    # Beach as learned on 2026-12-04: one weak knot doesn't swing it
    c_dn, _ = geo.capacity_from_heat_pump([(40, 1.27, 0.9), (55, 3.93, 0.9)], BEACH_EQUIPMENT_DOWNSTAIRS)
    assert 2.2 < c_dn < 2.8
    assert geo.capacity_from_heat_pump([(40, 5.0, 0.1)], eq)[0] is None


def test_plausible_rejects_runaway_values() -> None:
    c_geo = geo.heat_capacity_estimate(BEACH_GEOMETRY_DOWNSTAIRS)
    assert geo.plausible(c_geo * 1.4, c_geo)
    assert not geo.plausible(c_geo * 35, c_geo)          # the v0.10.0 Downstairs reading
    assert not geo.plausible(None, c_geo)


def test_reset_feature_and_learned_fraction() -> None:
    m = ZoneModel(prior={"appliance": (0.8, 0.8)}, extras=("appliance",))
    i = IDX["appliance"]
    m.theta[i] = 0.024
    m.P[i][i] = m.p_max[i] * 0.03
    m.P[i][0] = m.P[0][i] = 1e-4
    assert m.learned_fraction("appliance") == pytest.approx(0.97)
    m.reset_feature("appliance")
    assert m.theta[i] == pytest.approx(0.8)
    assert m.learned_fraction("appliance") == 0.0
    assert m.P[i][0] == 0.0
