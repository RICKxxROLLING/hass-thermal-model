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
