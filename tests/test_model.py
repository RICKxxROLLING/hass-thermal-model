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


# ---------------- Phase 2: forecast + thermostat path ----------------

from thermal_model.forecast import Forecast, clear_sky_ghi, cloud_factor  # noqa: E402
from thermal_model.model import Setpoint, thermostat_path  # noqa: E402


def _ha_forecast(start: datetime, temps: list[float], wind=15.0, cloud=0.0) -> list[dict]:
    return [
        {"datetime": (start + timedelta(hours=i)).isoformat(), "temperature": t,
         "wind_speed": wind, "cloud_coverage": cloud}
        for i, t in enumerate(temps)
    ]


def test_forecast_bias_and_scaling():
    now = datetime(2026, 11, 28, 17, 0, tzinfo=timezone.utc)
    fc = Forecast.from_ha(
        _ha_forecast(now, [56, 57, 58, 58, 56, 54, 52, 50]),
        now=now, station_temp=54.0, station_wind=6.0, station_ghi=500.0, lat=LAT, lon=LON,
    )
    a0 = fc.at(0)
    assert abs(a0["tout"] - 54.0) < 0.01          # anchored to the station now
    assert abs(a0["wind"] - 6.0) < 0.01           # forecast wind scaled to station
    a6 = fc.at(360)
    assert abs(a6["tout"] - (52 - 2 * math.exp(-2))) < 0.05   # bias decays
    assert abs(a0["ghi"] - 500.0) < 1e-6
    assert fc.at(600)["ghi"] == 0.0               # after sunset
    assert clear_sky_ghi(45) > clear_sky_ghi(15) > 0
    assert cloud_factor(100) < cloud_factor(50) < cloud_factor(0) == 1.0


def test_forecast_drives_simulation():
    model = ZoneModel()
    train(model, simulate_house(days=10))
    models = {"up": model, "down": model}
    tins = {"up": 63.0, "down": 63.0}
    warm = {z: Inputs(tout=60.0, wind=5, hp=1.0, hour=8) for z in models}
    cold = {z: Inputs(tout=42.0, wind=5, hp=1.0, hour=8) for z in models}
    fast = joint_time_to(models, tins, warm, "up", 68.0, draws=0)["minutes"]
    slow = joint_time_to(models, tins, cold, "up", 68.0, draws=0)["minutes"]
    falling = joint_time_to(models, tins, lambda m: warm if m < 30 else cold, "up", 68.0, draws=0)["minutes"]
    print("fast", fast, "falling", falling, "slow", slow)
    assert fast is not None and slow is not None and falling is not None
    assert fast < falling <= slow


def test_thermostat_path_holds_setpoint():
    model = ZoneModel()
    train(model, simulate_house(days=10))
    models = {"up": model, "down": model}
    x = {z: Inputs(tout=45.0, wind=8, hour=12) for z in models}
    plans = {z: [Setpoint(0, "heat", low=66.0), Setpoint(120, "heat", low=69.0)] for z in models}
    out = thermostat_path(models, {"up": 62.0, "down": 62.0}, x, plans, 360)
    up = out["path"]["up"]
    temps_mid = [t for m, t, _ in up if 90 <= m <= 120]
    temps_end = [t for m, t, _ in up if m >= 300]
    assert all(64.5 < t < 67.5 for t in temps_mid), temps_mid
    assert all(67.5 < t < 70.5 for t in temps_end), temps_end
    assert out["runtime"]["up"]["heat"] > 0


def test_scorecard_head_to_head():
    from thermal_model.scorecard import Scorecard, old_linear_minutes
    sc = Scorecard(min_gap=1.0)
    t = 0.0
    # idle, then the heat pump starts 3 °F below target
    sc.observe("up", t, 66.0, False, False, "heat", 69.0, False, None)
    t += 60
    sc.observe("up", t, 66.0, True, False, "heat", 69.0, False, old_linear_minutes(3.0, 50, 0.1, -2.0))
    assert "up" in sc.active and sc.active["up"].pred_old == 3.0 / 3.0 * 60
    sc.fill_new_prediction("up", 95.0, 110.0)
    tin = 66.0
    for _ in range(100):
        t += 60
        tin += 0.03
        sc.observe("up", t, tin, True, False, "heat", 69.0, True, None)
        if "up" not in sc.active:
            break
    st = sc.stats("up")
    assert st["recoveries"] == 1 and st["head_to_head"] == 1
    assert st["new_wins"] == 1                      # 95 predicted vs ~94 actual beats 60
    assert st["new_median_error"] < st["old_median_error"]
    # A setpoint change mid-run aborts without scoring
    sc.observe("up", t + 60, 60.0, True, False, "heat", 66.0, False, 30.0)
    sc.observe("up", t + 120, 60.5, True, False, "heat", 68.0, True, None)
    assert "up" not in sc.active and sc.stats("up")["recoveries"] == 1


# ---------------- Phase 3: return-home ETA ----------------

def test_eta_flights_and_drives():
    from thermal_model.eta import (
        Flight, Person, apply_tracking, flights_from_events, house_eta, normalise_flight,
    )
    assert normalise_flight("aa 1234") == "AA1234"
    assert normalise_flight("Flight B6-123 to Norfolk") == "B6123"
    now = datetime(2026, 12, 4, 15, 0, tzinfo=timezone.utc).timestamp()
    evs = [
        {"summary": "Flight AA 1234 CLT to ORF", "start": "2026-12-04T14:00:00-05:00",
         "end": "2026-12-04T15:20:00-05:00", "location": "Charlotte"},
        {"summary": "Flight AA 999 ORF to CLT", "start": "2026-12-01T09:00:00-05:00",
         "end": "2026-12-01T10:20:00-05:00"},                       # outbound: not ours
        {"summary": "Dentist", "start": "2026-12-04T09:00:00-05:00", "end": "2026-12-04T10:00:00-05:00"},
    ]
    fl = flights_from_events(evs, ("ORF", "KORF", "NORFOLK"))
    assert [f.number for f in fl] == ["AA1234"]
    # Flightradar24 says it's 25 min late
    sched = fl[0].scheduled_arrival
    apply_tracking(fl[0], [{"flight_number": "AA1234", "time_scheduled_arrival": sched,
                            "time_estimated_arrival": sched + 25 * 60, "airport_destination_code_iata": "ORF"}])
    assert fl[0].tracked and fl[0].arrival == sched + 25 * 60

    far = [Person("Riley", False, None, None, 2400.0), Person("Heather", False, None, None, 2400.0)]
    e = house_eta(now, far, fl, airport_drive_minutes=123)
    assert e.source == "flight"
    assert abs(e.eta - (sched + (25 + 30 + 123) * 60)) < 1

    # Someone driving who'll beat the flight wins
    near = far + [Person("Steve", False, 95.0, 2.0, 140.0)]
    e2 = house_eta(now, near, fl, airport_drive_minutes=123)
    assert e2.who == "Steve" and e2.source == "drive"
    # Stale Waze → distance estimate
    stale = [Person("Steve", False, 95.0, 300.0, 140.0)]
    assert house_eta(now, stale, [], 123).source == "drive_estimate"
    # Deep away with no flight → no ETA; anyone home → home
    assert house_eta(now, far, [], 123).eta is None
    assert house_eta(now, far + [Person("Heather", True)], fl, 123).home
