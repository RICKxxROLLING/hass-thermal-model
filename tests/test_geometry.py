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


# ---------------- v0.11.2: per-zone construction overrides, roof sun ----------------

from custom_components.thermal_model.const import (  # noqa: E402
    FIGTREE_COTTAGE_DEFAULTS, FIGTREE_COTTAGE_GEOMETRY_BEDROOM, FIGTREE_COTTAGE_GEOMETRY_KITCHEN,
)


def test_beach_unchanged_without_overrides() -> None:
    """No override keys: the Beach constants, so Beach's numbers don't move."""
    g = dict(BEACH_GEOMETRY_UPSTAIRS)
    glass = geo.glass_total(g)
    expect = (geo.U_WALL * (g["exterior_wall_m2"] - glass) + geo.U_GLASS * glass
              + geo.U_ROOF * g["roof_m2"] + geo.AIR_W_PER_M3_K_ACH * geo.INFILTRATION_ACH * g["volume_m3"])
    assert geo.ua_estimate(g) == pytest.approx(expect)
    assert geo.roof_solar_area(g) == {"e": 0.0, "s": 0.0, "w": 0.0, "n": 0.0}
    assert geo.solar_prior(g)["e"] == pytest.approx(1.2, abs=0.01)
    for key in ("u_wall", "u_glass", "u_roof", "ach", "mass_factor", "roof_solar", "roof_faces"):
        assert key not in g


def test_overrides_change_ua_and_capacity() -> None:
    base = {"floor_m2": 20, "volume_m3": 60, "exterior_wall_m2": 40, "roof_m2": 25,
            "glass_m2": {"s": [4.0, 0.0]}}
    heavy = dict(base, u_wall=2.0, u_glass=5.8, u_roof=4.0, ach=1.5, mass_factor=50.0)
    assert geo.ua_estimate(heavy) == pytest.approx(
        2.0 * 36 + 5.8 * 4 + 4.0 * 25 + 0.335 * 1.5 * 60)
    assert geo.heat_capacity_estimate(heavy) == pytest.approx(geo.heat_capacity_estimate(base) * 2)


def test_roof_sun_split_by_faces() -> None:
    g = {"roof_m2": 40.0, "roof_solar": 0.1, "roof_faces": {"e": 1, "w": 1}, "glass_m2": {"s": [2.0, 0.0]}}
    r = geo.roof_solar_area(g)
    assert r["e"] == pytest.approx(2.0) and r["w"] == pytest.approx(2.0) and r["s"] == 0.0
    p = geo.solar_prior(g)
    assert p["e"] == pytest.approx(round(geo.SOLAR_PER_M2 * 2.0, 3))
    assert p["s"] == pytest.approx(round(geo.SOLAR_PER_M2 * 2.0, 3))
    assert geo.roof_solar_area(dict(g, roof_faces={"se": 1}))["s"] == pytest.approx(2.0)


def test_figtree_cottage_geometry() -> None:
    zones = {z["name"]: z for z in FIGTREE_COTTAGE_DEFAULTS[CONF_ZONES]}
    assert zones["Cottage Kitchen"]["geometry"] == FIGTREE_COTTAGE_GEOMETRY_KITCHEN
    assert zones["Cottage Bedroom"]["geometry"] == FIGTREE_COTTAGE_GEOMETRY_BEDROOM
    k, b = FIGTREE_COTTAGE_GEOMETRY_KITCHEN, FIGTREE_COTTAGE_GEOMETRY_BEDROOM
    # stone + metal roof: several times Beach's insulated-frame UA for the same areas
    for g in (k, b):
        plain = {key: v for key, v in g.items()
                 if key not in ("u_wall", "u_glass", "u_roof", "ach", "mass_factor", "roof_solar", "roof_faces")}
        assert geo.ua_estimate(g) > 4 * geo.ua_estimate(plain)
        assert 250 < geo.ua_estimate(g) < 400
    # capacity near the learned cooling-rate check (≈0.6 and ≈0.46 kWh/°F)
    assert 0.4 < geo.heat_capacity_estimate(k) < 0.8
    assert 0.3 < geo.heat_capacity_estimate(b) < 0.7
    # the roof slopes face east and west and dominate the Kitchen's west and the Bedroom's east
    assert geo.solar_prior(k)["w"] > 0 and geo.solar_prior(b)["e"] > 0
    assert geo.solar_prior(k)["s"] > geo.solar_prior(k)["n"]
