"""Phase 4 pricing (pure Python)."""

from custom_components.thermal_model.cost import (
    BaseLoad, PowerModel, Tariff, choose_start, price_plan, pv_kw_at,
)


def test_power_model_learns_and_interpolates():
    p = PowerModel()
    assert 2600 < p.watts("heat_pump", 45) < 2800      # default before learning
    for _ in range(60):
        p.update("heat_pump", 32.0, 3500.0)
        p.update("heat_pump", 52.0, 2500.0)
    w = p.watts("heat_pump", 42.0)
    assert 2900 < w < 3100
    assert p.watts("idle", 50) < 100
    q = PowerModel()
    q.load_dict(p.to_dict())
    assert abs(q.watts("heat_pump", 42.0) - w) < 1e-6


def test_solar_surplus_is_valued_at_export_credit():
    power = {"Up": PowerModel()}
    calls = {"Up": ["heat"] * 60}
    tout = [50.0] * 60
    t = Tariff(import_rate=0.20, export_rate=0.05)
    grid = price_plan(calls, {"Up": False}, power, tout, [0.0] * 60, t)
    sun = price_plan(calls, {"Up": False}, power, tout, [10.0] * 60, t)
    assert abs(grid.kwh - sun.kwh) < 1e-9
    assert sun.solar_kwh > 0 and sun.cost < grid.cost and sun.grid_kwh < grid.grid_kwh
    flat = Tariff(import_rate=0.13, export_rate=0.13)
    a = price_plan(calls, {"Up": False}, power, tout, [0.0] * 60, flat)
    b = price_plan(calls, {"Up": False}, power, tout, [10.0] * 60, flat)
    assert abs(a.cost - b.cost) < 1e-9                  # 1:1 net metering: solar timing is free


def test_aux_costs_more_and_choose_start_avoids_aux_then_grid():
    power = {"Up": PowerModel()}
    calls = {"Up": ["heat"] * 30}
    t = Tariff(0.13, 0.13)
    hp = price_plan(calls, {"Up": False}, power, [40.0] * 30, [0.0] * 30, t)
    aux = price_plan(calls, {"Up": True}, power, [40.0] * 30, [0.0] * 30, t)
    assert aux.cost > 3 * hp.cost and aux.aux_minutes == 30
    cands = [
        {"start_minute": 0, "aux_minutes": 0, "grid_kwh": 5.0, "on_time": True},
        {"start_minute": 30, "aux_minutes": 0, "grid_kwh": 5.05, "on_time": True},
        {"start_minute": 60, "aux_minutes": 0, "grid_kwh": 7.0, "on_time": True},
        {"start_minute": 80, "aux_minutes": 20, "grid_kwh": 1.0, "on_time": True},
        {"start_minute": 90, "aux_minutes": 0, "grid_kwh": 0.5, "on_time": False},
    ]
    # aux avoided first, then least grid energy; near-ties go to the later start
    assert choose_start(cands)["start_minute"] == 30
    assert choose_start([c for c in cands if not c["on_time"]]) is None


def test_base_load_and_pv_lookup():
    b = BaseLoad()
    for _ in range(10):
        b.update(13, 1.5)
    assert abs(b.at(13) - 1.5) < 1e-9 and abs(b.at(3) - 1.5) < 1e-9
    hourly = [(0.0, 0.0), (3600.0, 4.0)]
    assert pv_kw_at(hourly, 4000.0) == 4.0 and pv_kw_at(hourly, 99999.0) == 0.0


def test_base_load_seed():
    b = BaseLoad()
    assert not b.seeded()
    b.seed({h: [1.0 + h / 10] for h in range(24)})
    assert b.seeded() and abs(b.at(12) - 2.2) < 1e-9
