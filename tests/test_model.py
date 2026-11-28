"""Synthetic-house tests for the pure-Python model core (no Home Assistant needed).

Run with:  python -m pytest tests -q
"""

from __future__ import annotations

import math
import random
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "custom_components"))

from thermal_model.model import (  # noqa: E402
    FEATURES, IDX, Inputs, ZoneModel, features, hat, joint_simulate, joint_time_to,
)
from thermal_model.solar import facade_irradiance, sun_position  # noqa: E402
from thermal_model.windows import Sample, build_window, replay_error  # noqa: E402

LAT, LON = 36.368, -75.827


def true_theta() -> list[float]:
    th = [0.0] * len(FEATURES)
    th[IDX["envelope"]] = 0.05
    th[IDX["wind"]] = 0.015
    th[IDX["coupling"]] = 0.12
    th[IDX["solar_e"]] = 1.4
    th[IDX["solar_s"]] = 0.5
    th[IDX["solar_w"]] = 0.4
    th[IDX["solar_n"]] = 0.1
    th[IDX["hp_10"]] = 0.9
    th[IDX["hp_25"]] = 1.5
    th[IDX["hp_40"]] = 2.3
    th[IDX["hp_55"]] = 3.0
    th[IDX["hp_70"]] = 3.4
    th[IDX["aux"]] = 4.0
    th[IDX["gain"]] = 0.3
    th[IDX["gain_sin"]] = 0.1
    th[IDX["gain_cos"]] = -0.05
    for k, v in (("cool_65", -3.2), ("cool_75", -2.8), ("cool_85", -2.3), ("cool_95", -1.9)):
        th[IDX[k]] = v
    return th


def simulate_house(days: int, seed: int = 1, tout_mean: float = 42.0, aux_known: bool = True):
    """Generate 1-minute samples from a 'true' house under a thermostat."""
    rng = random.Random(seed)
    th = true_theta()
    start = datetime(2026, 12, 1, tzinfo=timezone.utc)
    tin = 66.0
    tother = 65.0
    calling = False
    aux_on = False
    samples: list[Sample] = []
    for m in range(days * 1440):
        now = start + timedelta(minutes=m)
        local_h = (now.hour - 5) % 24 + now.minute / 60
        tout = tout_mean + 9 * math.sin(2 * math.pi * (local_h - 9) / 24) + 3 * math.sin(m / 3000)
        wind = max(0.0, 8 + 6 * math.sin(m / 700) + rng.gauss(0, 1.5))
        az, el = sun_position(now, LAT, LON)
        ghi = max(0.0, 800 * math.sin(math.radians(el))) * (0.6 + 0.4 * math.sin(m / 1900) ** 2)
        solar = facade_irradiance(ghi, az, el)
        setpoint = 69.0 if 6 <= local_h < 22 else 64.0
        if tin < setpoint - 0.5:
            calling = True
        elif tin > setpoint + 0.5:
            calling = False
        aux_on = calling and (setpoint - tin > 2.0 or tout < 22)
        x = Inputs(tout=tout, wind=wind, tother=tother, solar=solar,
                   hp=1.0 if calling else 0.0, aux=1.0 if aux_on else 0.0, hour=local_h)
        rate = sum(a * b for a, b in zip(th, features(tin, x)))
        tin += rate / 60 + rng.gauss(0, 0.004)
        tother += (tin - 1.0 - tother) / 240
        samples.append(Sample(
            t=now.timestamp(), tin=round(tin + rng.gauss(0, 0.03), 1), tout=tout, wind=wind,
            tother=tother, solar=solar, hp=x.hp, aux=x.aux, hour=local_h,
            aux_known=aux_known,
        ))
    return samples


def train(model: ZoneModel, samples: list[Sample], step: int = 5) -> None:
    for i in range(30, len(samples), step):
        w = build_window(samples[: i + 1])
        if w:
            model.update(w.tin, w.inputs, w.rate, w.weight)


def test_hat_partition_of_unity():
    for x in (0, 10, 17, 40, 63.3, 70, 90):
        w = hat(x, (10.0, 25.0, 40.0, 55.0, 70.0))
        assert abs(sum(w) - 1) < 1e-9


def test_sun_position_corolla_noon():
    # Winter solstice local noon (~17:05 UTC): sun due south, ~30° high.
    az, el = sun_position(datetime(2026, 12, 21, 17, 5, tzinfo=timezone.utc), LAT, LON)
    assert 170 < az < 190
    assert 27 < el < 33
    # Morning sun favours the east facade
    az, el = sun_position(datetime(2026, 12, 21, 14, 0, tzinfo=timezone.utc), LAT, LON)
    f = facade_irradiance(500, az, el)
    assert f["e"] > f["w"]


def test_learns_heating_house():
    samples = simulate_house(days=14)
    model = ZoneModel()
    train(model, samples)
    th = true_theta()
    hp40 = model.theta[IDX["hp_40"]]
    aux = model.theta[IDX["aux"]]
    env = model.theta[IDX["envelope"]]
    print("learned", {k: round(v, 3) for k, v in model.named_params().items()})
    assert abs(hp40 - th[IDX["hp_40"]]) < 0.6, hp40
    assert abs(aux - th[IDX["aux"]]) < 1.2, aux
    assert abs(env - th[IDX["envelope"]]) < 0.03, env

    # 1-hour replay error on fresh data
    test = simulate_house(days=2, seed=7)
    errs = []
    for i in range(120, len(test), 30):
        e = replay_error(model, test[: i + 1], 60)
        if e is not None:
            errs.append(e)
    rmse = math.sqrt(sum(e * e for e in errs) / len(errs))
    print("1h replay RMSE", round(rmse, 3), "n", len(errs))
    assert rmse < 0.7


def test_time_to_heat_matches_truth():
    samples = simulate_house(days=14)
    model = ZoneModel()
    train(model, samples)
    truth = ZoneModel()
    truth.theta = true_theta()
    x = Inputs(tout=40.0, wind=8, hp=1.0, hour=6.0)
    tins = {"up": 63.0, "down": 63.0}
    inputs = {"up": x, "down": x}
    learned = joint_time_to({"up": model, "down": model}, tins, inputs, "up", 69.0, draws=20)
    _, real = joint_simulate({"up": truth, "down": truth}, tins, inputs, 480, stop=("up", 69.0))
    print("joint time to heat 63→69 learned", learned, "true", real)
    assert learned["minutes"] is not None and real is not None
    assert abs(learned["minutes"] - real) <= max(15, 0.2 * real)
    assert learned["p10"] is None or learned["p10"] <= learned["minutes"] + 1
    assert learned["p90"] is None or learned["p90"] >= learned["minutes"] - 1
    # Aux shortens it
    xa = Inputs(**{**x.__dict__, "aux": 1.0})
    with_aux = joint_time_to({"up": model, "down": model}, tins, {"up": xa, "down": xa}, "up", 69.0, draws=5)
    assert with_aux["minutes"] < learned["minutes"]


def test_free_float_and_persistence():
    model = ZoneModel()
    train(model, simulate_house(days=5))
    x = Inputs(tout=50.0, wind=5, tother=62.0, hour=3.0)
    ff = model.free_float(x)
    assert ff is not None and 45 < ff < 70
    clone = ZoneModel()
    clone.load_dict(model.to_dict())
    assert clone.theta == model.theta
    assert clone.free_float(x) == ff


def test_out_of_season_knot_keeps_value():
    model = ZoneModel()
    train(model, simulate_house(days=10, tout_mean=30))
    cold_knot = model.theta[IDX["hp_25"]]
    # Then a long warm spell where the 25 °F knot never runs
    train(model, simulate_house(days=10, seed=3, tout_mean=62))
    assert abs(model.theta[IDX["hp_25"]] - cold_knot) < 0.25
