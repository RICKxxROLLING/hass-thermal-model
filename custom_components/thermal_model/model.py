"""Grey-box thermal model for one HVAC zone. Pure Python, no Home Assistant imports.

The zone obeys a linear-in-parameters heat balance, written as a rate of
indoor temperature change (°F per hour):

    dTin/dt = a·(Tout−Tin) + aw·wind·(Tout−Tin) + g·(Tbound−Tin)
            + door·k·(Tother−Tin) + (1−door)·kc·(Tother−Tin)   interior doors open / closed
            + Σ_f s_f·I_f                      solar on facades E/S/W/N
            + hp·Σ_j h_j·φ_j(Tout)             heat pump capacity curve (hat basis)
            + aux·q_aux                        aux strip boost
            + cool·Σ_j c_j·ψ_j(Tout) + cool·r·(RH−50)/10
            + b0 + b1·sin(2πh/24) + b2·cos(2πh/24)   internal gains
            + ga·appliance                     switchable appliance gain (e.g. a fridge)
            + m·(Twall−Tin)                    heat soak from heavy walls (v0.9)

Twall is a hidden wall-surface temperature for zones with thick masonry. It is
not measured: it lags the room with time constant tau_in and the outdoors with
tau_out (hours), stepped minute by minute from the room's own history, and in
predictions from the simulated room temperature. That gives the fast pull-down,
slow tail and quick rebound after the AC stops that a single air node can't.

hp, aux and cool are the fraction of the window each stage ran (for IR-only
units, `cool` is an effort estimate from the commanded setpoint). `door` is the
fraction of the window the interior doors were open (1.0 when not configured),
`appliance` the fraction a switchable appliance was running (0.0 when not
configured), so zones without those inputs fit exactly as before. The capacity
curves use hat (piecewise-linear) bases over outdoor temperature, so each knot
only learns when the house actually runs near that outdoor temperature, and a
knot learned last January keeps its value until next January.

Parameters are learned by recursive least squares with exponential
forgetting. Covariance is clamped to its prior so directions that are not
excited (a knot out of season) widen back to their prior uncertainty instead
of winding up, while their estimate stays put.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field
from typing import Any

HP_KNOTS: tuple[float, ...] = (10.0, 25.0, 40.0, 55.0, 70.0)
COOL_KNOTS: tuple[float, ...] = (65.0, 75.0, 85.0, 95.0)

FEATURES: tuple[str, ...] = (
    "envelope",          # Tout − Tin
    "wind",              # wind/10 · (Tout − Tin)
    "coupling",          # Tother − Tin
    "boundary",          # Tbound − Tin
    "solar_e",
    "solar_s",
    "solar_w",
    "solar_n",
    *(f"hp_{int(k)}" for k in HP_KNOTS),
    "aux",
    *(f"cool_{int(k)}" for k in COOL_KNOTS),
    "cool_rh",
    "gain",
    "gain_sin",
    "gain_cos",
    # v0.7: appended so stored models keep their learned values (see load_dict)
    "coupling_closed",   # (1 − door) · (Tother − Tin)
    "appliance",         # switchable internal gain
    # v0.9: appended for the same reason
    "mass",              # Twall − Tin, heat soak from the walls
)
IDX = {name: i for i, name in enumerate(FEATURES)}
DIM = len(FEATURES)
BASE_DIM = IDX["coupling_closed"]          # features every zone uses (the v0.6 layout)
OPTIONAL_FEATURES = FEATURES[BASE_DIM:]     # only drawn in parameter samples when a zone uses them

# (prior mean, prior std) per feature, °F/hr per unit of the feature.
DEFAULT_PRIOR: dict[str, tuple[float, float]] = {
    "envelope": (0.04, 0.04),
    "wind": (0.01, 0.02),
    "coupling": (0.10, 0.10),
    "boundary": (0.0, 0.05),
    "solar_e": (0.8, 1.0),
    "solar_s": (0.6, 1.0),
    "solar_w": (0.5, 1.0),
    "solar_n": (0.15, 0.2),   # north glass only sees diffuse light; keep it on a short leash
    "hp_10": (1.2, 1.5),
    "hp_25": (1.6, 1.5),
    "hp_40": (2.2, 1.5),
    "hp_55": (2.8, 1.5),
    "hp_70": (3.2, 1.5),
    "aux": (3.0, 2.0),
    "cool_65": (-3.0, 1.5),
    "cool_75": (-2.6, 1.5),
    "cool_85": (-2.2, 1.5),
    "cool_95": (-1.8, 1.5),
    "cool_rh": (0.1, 0.3),
    "gain": (0.2, 0.5),
    "gain_sin": (0.0, 0.3),
    "gain_cos": (0.0, 0.3),
    "coupling_closed": (0.03, 0.05),
    "appliance": (0.2, 0.3),
    "mass": (0.0, 0.5),
}

# Physical sign constraints applied after each update.
_NONNEG = ("envelope", "wind", "coupling", "boundary", "solar_e", "solar_s",
           "solar_w", "solar_n", "aux", "coupling_closed", "appliance", "mass")
_MIN_HP = 0.2
_MAX_COOL = -0.2
_MAX_SOLAR = 3.0   # °F/h per kW/m²; above this the fit is aliasing time of day


def hat(x: float, knots: tuple[float, ...]) -> list[float]:
    """Piecewise-linear interpolation weights for x over knots (sum to 1)."""
    w = [0.0] * len(knots)
    if x <= knots[0]:
        w[0] = 1.0
        return w
    if x >= knots[-1]:
        w[-1] = 1.0
        return w
    for i in range(len(knots) - 1):
        lo, hi = knots[i], knots[i + 1]
        if lo <= x <= hi:
            f = (x - lo) / (hi - lo)
            w[i] = 1 - f
            w[i + 1] = f
            return w
    return w


@dataclass
class Inputs:
    """Exogenous conditions and HVAC state averaged over a window."""

    tout: float
    wind: float = 0.0                 # mph
    tother: float | None = None
    tbound: float | None = None
    solar: dict[str, float] = field(default_factory=lambda: {"e": 0, "s": 0, "w": 0, "n": 0})
    hp: float = 0.0
    aux: float = 0.0
    cool: float = 0.0
    rh: float = 50.0
    hour: float = 12.0                # local hour of day
    door: float = 1.0                 # interior doors open (fraction of the window)
    appliance: float = 0.0            # switchable appliance running (fraction)
    twall: float | None = None        # hidden wall-surface temperature (zones with a wall node)


def wall_step(twall: float, tin: float, tout: float, tau_in: float, tau_out: float,
              minutes: float = 1.0) -> float:
    """Advance the wall temperature by `minutes` with room and outdoor held."""
    a, b = 1.0 / tau_in, 1.0 / tau_out          # per hour
    eq = (a * tin + b * tout) / (a + b)
    return eq + (twall - eq) * math.exp(-(a + b) * minutes / 60.0)


def features(tin: float, x: Inputs) -> list[float]:
    """Regressor vector for indoor temperature tin under inputs x."""
    d_out = x.tout - tin
    f = [0.0] * DIM
    f[IDX["envelope"]] = d_out
    f[IDX["wind"]] = (x.wind / 10.0) * d_out
    d_other = (x.tother - tin) if x.tother is not None else 0.0
    f[IDX["coupling"]] = x.door * d_other
    f[IDX["coupling_closed"]] = (1.0 - x.door) * d_other
    f[IDX["boundary"]] = (x.tbound - tin) if x.tbound is not None else 0.0
    for k in ("e", "s", "w", "n"):
        f[IDX[f"solar_{k}"]] = x.solar.get(k, 0.0)
    if x.hp:
        for j, wj in enumerate(hat(x.tout, HP_KNOTS)):
            f[IDX[f"hp_{int(HP_KNOTS[j])}"]] = x.hp * wj
    f[IDX["aux"]] = x.aux
    if x.cool:
        for j, wj in enumerate(hat(x.tout, COOL_KNOTS)):
            f[IDX[f"cool_{int(COOL_KNOTS[j])}"]] = x.cool * wj
        f[IDX["cool_rh"]] = x.cool * (x.rh - 50.0) / 10.0
    ang = 2 * math.pi * x.hour / 24
    f[IDX["gain"]] = 1.0
    f[IDX["gain_sin"]] = math.sin(ang)
    f[IDX["gain_cos"]] = math.cos(ang)
    f[IDX["appliance"]] = x.appliance
    f[IDX["mass"]] = (x.twall - tin) if x.twall is not None else 0.0
    return f


def _dot(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b))


def _matvec(m: list[list[float]], v: list[float]) -> list[float]:
    return [_dot(row, v) for row in m]


def _cholesky(m: list[list[float]]) -> list[list[float]]:
    n = len(m)
    low = [[0.0] * n for _ in range(n)]
    for i in range(n):
        for j in range(i + 1):
            s = m[i][j] - sum(low[i][k] * low[j][k] for k in range(j))
            if i == j:
                low[i][j] = math.sqrt(max(s, 1e-12))
            else:
                low[i][j] = s / low[j][j]
    return low


class ZoneModel:
    """Recursive-least-squares thermal model for one zone."""

    def __init__(
        self,
        prior: dict[str, tuple[float, float]] | None = None,
        forgetting: float = 0.99983,   # ≈ 3-week memory at 5-minute updates
        noise_std: float = 0.6,        # °F/hr, rate-estimate noise
        extras: tuple[str, ...] = (),  # optional features this zone actually uses
        wall: tuple[float, float] | None = None,   # (tau_in, tau_out) hours for a wall node
    ) -> None:
        self.prior = {**DEFAULT_PRIOR, **(prior or {})}
        self.extras = tuple(extras)
        self.wall = tuple(wall) if wall else None
        self.lam = forgetting
        self.theta = [self.prior[n][0] for n in FEATURES]
        self.p_max = [(self.prior[n][1] / noise_std) ** 2 for n in FEATURES]
        self.P = [[self.p_max[i] if i == j else 0.0 for j in range(DIM)] for i in range(DIM)]
        self.noise_var = noise_std ** 2      # running residual variance estimate
        self.updates = 0
        self.rejected = 0
        self.weight_sum = 0.0
        self.hp_samples = 0.0
        self.aux_samples = 0.0
        self.cool_samples = 0.0
        self.idle_samples = 0.0
        self.rmse_1h: float | None = None
        self.rmse_count = 0
        self.last_t = 0.0   # epoch seconds of the newest window learned

    # ---------------- learning ----------------

    def _draw(self, rng: random.Random) -> list[float]:
        """Standard normals for a parameter sample. Unused optional features get none, so a
        zone without them consumes the random stream exactly as before v0.7."""
        return [rng.gauss(0, 1) if i < BASE_DIM or FEATURES[i] in self.extras else 0.0
                for i in range(DIM)]

    def rate(self, tin: float, x: Inputs, theta: list[float] | None = None) -> float:
        return _dot(theta or self.theta, features(tin, x))

    def update(self, tin: float, x: Inputs, observed_rate: float, weight: float = 1.0) -> bool:
        """One RLS step. Returns False when the sample was rejected as an outlier."""
        phi = features(tin, x)
        resid = observed_rate - _dot(self.theta, phi)
        if self.updates > 200 and abs(resid) > 4.0 * math.sqrt(self.noise_var):
            self.rejected += 1
            return False
        p_phi = _matvec(self.P, phi)
        denom = self.lam / max(weight, 1e-3) + _dot(phi, p_phi)
        gain = [v / denom for v in p_phi]
        self.theta = [t + g * resid for t, g in zip(self.theta, gain)]
        # P = (P − K φᵀ P) / λ, kept symmetric
        newp = [[(self.P[i][j] - gain[i] * p_phi[j]) / self.lam for j in range(DIM)] for i in range(DIM)]
        for i in range(DIM):
            for j in range(i):
                s = 0.5 * (newp[i][j] + newp[j][i])
                newp[i][j] = newp[j][i] = s
        # Anti-windup: never let a variance exceed its prior; scale its row/column.
        for i in range(DIM):
            if newp[i][i] > self.p_max[i]:
                scale = math.sqrt(self.p_max[i] / newp[i][i])
                for j in range(DIM):
                    newp[i][j] *= scale
                    newp[j][i] *= scale
        self.P = newp
        self._project()
        a = 0.01
        self.noise_var = (1 - a) * self.noise_var + a * resid * resid
        self.updates += 1
        self.weight_sum += weight
        if x.cool > 0.5:
            self.cool_samples += weight
        elif x.aux > 0.2:
            self.aux_samples += weight
        elif x.hp > 0.5:
            self.hp_samples += weight
        elif x.hp + x.cool + x.aux < 0.05:
            self.idle_samples += weight
        return True

    def _project(self) -> None:
        for n in _NONNEG:
            i = IDX[n]
            self.theta[i] = max(self.theta[i], 0.0)
        for face in ("e", "s", "w", "n"):
            i = IDX[f"solar_{face}"]
            self.theta[i] = min(self.theta[i], _MAX_SOLAR)
        for k in HP_KNOTS:
            i = IDX[f"hp_{int(k)}"]
            self.theta[i] = max(self.theta[i], _MIN_HP)
        for k in COOL_KNOTS:
            i = IDX[f"cool_{int(k)}"]
            self.theta[i] = min(self.theta[i], _MAX_COOL)

    def record_rmse(self, err: float) -> None:
        a = 0.02 if self.rmse_count > 50 else 1.0 / (self.rmse_count + 1)
        prev = self.rmse_1h ** 2 if self.rmse_1h is not None else err * err
        self.rmse_1h = math.sqrt((1 - a) * prev + a * err * err)
        self.rmse_count += 1

    # ---------------- prediction ----------------

    def next_wall(self, twall: float | None, tin: float, tout: float, minutes: float = 1.0) -> float | None:
        if twall is None or self.wall is None:
            return twall
        return wall_step(twall, tin, tout, self.wall[0], self.wall[1], minutes)

    def wall_equilibrium(self, tin: float, tout: float) -> float | None:
        if self.wall is None:
            return None
        a, b = 1.0 / self.wall[0], 1.0 / self.wall[1]
        return (a * tin + b * tout) / (a + b)

    def free_float(self, x: Inputs) -> float | None:
        """Temperature the zone settles at with HVAC off and inputs held."""
        off = Inputs(**{**x.__dict__, "hp": 0.0, "aux": 0.0, "cool": 0.0})

        def at(tin: float) -> Inputs:
            if off.twall is None or self.wall is None:
                return off
            # In equilibrium the wall settles too, and its temperature is linear in tin.
            return Inputs(**{**off.__dict__, "twall": self.wall_equilibrium(tin, off.tout)})

        # rate is linear in tin: rate = c0 + c1·tin. Solve rate = 0.
        r0 = self.rate(0.0, at(0.0))
        r1 = self.rate(1.0, at(1.0)) - r0
        if r1 >= -1e-6:
            return None
        t = -r0 / r1
        # Equilibrium must sit between the coldest neighbour and a sun-warmed ceiling;
        # anything else means the fit is not trustworthy yet.
        refs = [v for v in (x.tout, x.tother, x.tbound) if v is not None]
        if not refs or t < min(refs) - 5 or t > max(refs) + 35:
            return None
        return t

    def simulate(self, tin: float, x: Inputs, minutes: int, theta: list[float] | None = None) -> float:
        t, w = tin, x.twall
        for _ in range(minutes):
            xw = x if w is None else Inputs(**{**x.__dict__, "twall": w})
            new = t + self.rate(t, xw, theta) / 60.0
            w = self.next_wall(w, t, x.tout)
            t = new
        return t

    def time_to(
        self, tin: float, target: float, x: Inputs, max_minutes: int = 480,
        theta: list[float] | None = None,
    ) -> int | None:
        """Minutes until tin crosses target with inputs held, or None if never."""
        rising = target > tin
        t, w = tin, x.twall
        for m in range(1, max_minutes + 1):
            xw = x if w is None else Inputs(**{**x.__dict__, "twall": w})
            new = t + self.rate(t, xw, theta) / 60.0
            w = self.next_wall(w, t, x.tout)
            t = new
            if (rising and t >= target) or (not rising and t <= target):
                return m
        return None

    def time_to_with_spread(
        self, tin: float, target: float, x: Inputs, max_minutes: int = 480,
        draws: int = 40, seed: int = 0,
    ) -> dict[str, Any]:
        """Central estimate plus p10/p90 by sampling parameters from N(θ, σ²P)."""
        central = self.time_to(tin, target, x, max_minutes)
        low = _cholesky([[v * self.noise_var for v in row] for row in self.P])
        rng = random.Random(seed)
        results: list[float] = []
        for _ in range(draws):
            z = self._draw(rng)
            th = [self.theta[i] + sum(low[i][k] * z[k] for k in range(i + 1)) for i in range(DIM)]
            m = self.time_to(tin, target, x, max_minutes, th)
            results.append(float(m) if m is not None else float("inf"))
        results.sort()

        def pct(p: float) -> float | None:
            v = results[min(len(results) - 1, int(p * len(results)))]
            return None if math.isinf(v) else v

        return {"minutes": central, "p10": pct(0.1), "p90": pct(0.9)}

    def sample_theta(self, rng: random.Random) -> list[float]:
        low = _cholesky([[v * self.noise_var for v in row] for row in self.P])
        z = self._draw(rng)
        return [self.theta[i] + sum(low[i][k] * z[k] for k in range(i + 1)) for i in range(DIM)]

    def param_std(self) -> list[float]:
        return [math.sqrt(max(self.P[i][i] * self.noise_var, 0.0)) for i in range(DIM)]

    # ---------------- persistence ----------------

    def to_dict(self) -> dict[str, Any]:
        return {
            "theta": self.theta,
            "P": self.P,
            "noise_var": self.noise_var,
            "updates": self.updates,
            "rejected": self.rejected,
            "weight_sum": self.weight_sum,
            "hp_samples": self.hp_samples,
            "aux_samples": self.aux_samples,
            "cool_samples": self.cool_samples,
            "idle_samples": self.idle_samples,
            "rmse_1h": self.rmse_1h,
            "rmse_count": self.rmse_count,
            "last_t": self.last_t,
            "features": list(FEATURES),
        }

    def load_dict(self, data: dict[str, Any]) -> None:
        stored = data.get("features")
        if not isinstance(stored, list) or stored != list(FEATURES[:len(stored)]):
            return  # feature layout changed; start from priors
        n = len(stored)
        # Older layouts are a prefix of this one: keep what was learned and start
        # the appended features at their priors, uncorrelated with the rest.
        self.theta = list(data["theta"]) + self.theta[n:]
        self.P = [list(row) + [0.0] * (DIM - n) for row in data["P"]] + self.P[n:]
        for key in ("noise_var", "updates", "rejected", "weight_sum", "hp_samples",
                    "aux_samples", "cool_samples", "idle_samples", "rmse_1h", "rmse_count", "last_t"):
            if key in data:
                setattr(self, key, data[key])

    def seed_unused(self, name: str) -> bool:
        """Start a feature at this model's prior if it has never been learned.

        A feature that has never had a non-zero input still has no covariance against
        anything else (an input of 0 never couples it), and its value is whatever prior
        the model was first built with. When a zone turns it on later (Beach's wall
        node, v0.9.4; heat sources, v0.10) it starts at the zone's current prior
        instead. Learned features are left alone.
        """
        i = IDX[name]
        untouched = all(self.P[i][j] == 0.0 for j in range(DIM) if j != i)
        if not untouched or self.prior[name][0] == 0.0 or self.theta[i] == self.prior[name][0]:
            return False
        self.theta[i] = self.prior[name][0]
        for j in range(DIM):
            self.P[i][j] = self.P[j][i] = 0.0
        self.P[i][i] = self.p_max[i]
        return True

    def reset_feature(self, name: str) -> None:
        """Forget one learned feature: back to the prior, uncoupled from the rest (v0.10.2)."""
        i = IDX[name]
        self.theta[i] = self.prior[name][0]
        for j in range(DIM):
            self.P[i][j] = self.P[j][i] = 0.0
        self.P[i][i] = self.p_max[i]

    def learned_fraction(self, name: str) -> float:
        """0 = still at its prior spread, 1 = pinned down by data."""
        i = IDX[name]
        return max(0.0, min(1.0, 1.0 - self.P[i][i] / self.p_max[i])) if self.p_max[i] else 0.0

    def named_params(self) -> dict[str, float]:
        return {n: round(self.theta[i], 4) for i, n in enumerate(FEATURES)}


# ---------------- multi-zone simulation ----------------
#
# The Beach stairwell is open top to bottom, so a recovery on one floor drags
# on (or helps) the other. Predictions therefore step every zone together and
# feed each zone the others' simulated temperatures as Tother.
#
# `inputs` may be a fixed {zone: Inputs} or a callable minute -> {zone: Inputs}
# for forecast-driven runs; a callable is re-evaluated every `refresh` minutes.

from collections.abc import Callable

InputsLike = dict[str, "Inputs"] | Callable[[int], dict[str, "Inputs"]]


def _inputs_at(inputs: InputsLike, minute: int, cache: dict) -> dict[str, Inputs]:
    if not callable(inputs):
        return inputs
    key = minute // cache.setdefault("_refresh", 10)
    if cache.get("_key") != key:
        cache["_key"] = key
        cache["_val"] = inputs(minute)
    return cache["_val"]


def _with_other(models: dict[str, ZoneModel], temps: dict[str, float], z: str, x: Inputs) -> Inputs:
    others = [temps[o] for o in models if o != z]
    if not others:
        return x
    return Inputs(**{**x.__dict__, "tother": sum(others) / len(others)})


def _with_wall(walls: dict[str, float | None], z: str, x: Inputs) -> Inputs:
    """Inputs carry the wall temperature at the start of the run; after that the
    simulation's own wall state takes over."""
    if z not in walls:
        walls[z] = x.twall
        return x
    if walls[z] is None:
        return x
    return Inputs(**{**x.__dict__, "twall": walls[z]})


def joint_simulate(
    models: dict[str, ZoneModel],
    tins: dict[str, float],
    inputs: InputsLike,
    minutes: int,
    thetas: dict[str, list[float]] | None = None,
    stop: tuple[str, float] | None = None,
    refresh: int = 10,
) -> tuple[dict[str, float], int | None]:
    """Step all zones together for up to `minutes`.

    Returns (final temperatures, minute at which zone `stop[0]` crossed
    `stop[1]`, or None).
    """
    temps = dict(tins)
    hit: int | None = None
    rising = None
    cache: dict = {"_refresh": refresh}
    walls: dict[str, float | None] = {}
    if stop is not None:
        rising = stop[1] > temps[stop[0]]
    for m in range(1, minutes + 1):
        xs = _inputs_at(inputs, m - 1, cache)
        new = {}
        for z, model in models.items():
            x = _with_wall(walls, z, _with_other(models, temps, z, xs[z]))
            th = thetas.get(z) if thetas else None
            new[z] = temps[z] + model.rate(temps[z], x, th) / 60.0
            walls[z] = model.next_wall(x.twall, temps[z], x.tout)
        temps = new
        if stop is not None and hit is None:
            t = temps[stop[0]]
            if (rising and t >= stop[1]) or (not rising and t <= stop[1]):
                hit = m
                break
    return temps, hit


def joint_time_to(
    models: dict[str, ZoneModel],
    tins: dict[str, float],
    inputs: InputsLike,
    zone: str,
    target: float,
    max_minutes: int = 480,
    draws: int = 30,
    seed: int = 0,
) -> dict[str, Any]:
    """Minutes for `zone` to reach `target`, with p10/p90 from parameter draws."""
    _, central = joint_simulate(models, tins, inputs, max_minutes, stop=(zone, target))
    rng = random.Random(seed)
    res: list[float] = []
    for _ in range(draws):
        thetas = {z: m.sample_theta(rng) for z, m in models.items()}
        _, hit = joint_simulate(models, tins, inputs, max_minutes, thetas, stop=(zone, target))
        res.append(float(hit) if hit is not None else math.inf)
    res.sort()

    def pct(p: float) -> float | None:
        if not res:
            return None
        v = res[min(len(res) - 1, int(p * len(res)))]
        return None if math.isinf(v) else v

    return {"minutes": central, "p10": pct(0.1), "p90": pct(0.9)}


@dataclass
class Setpoint:
    """What a thermostat is asked to do from minute `start` onward."""

    start: int
    mode: str              # heat / cool / heat_cool / off
    low: float | None = None
    high: float | None = None
    aux: bool = False      # allow aux strips while heating


def thermostat_path(
    models: dict[str, ZoneModel],
    tins: dict[str, float],
    inputs: InputsLike,
    plans: dict[str, list[Setpoint]],
    minutes: int,
    every: int = 10,
    hysteresis: float = 0.5,
    refresh: int = 10,
    record_calls: bool = False,
) -> dict[str, Any]:
    """Simulate every zone under its thermostat plan with simple on/off control.

    Returns per-zone [minute, temperature, stage] samples every `every`
    minutes and minutes of runtime per stage; with `record_calls`, also the
    call (None/"heat"/"cool") and temperature for every minute.
    """
    temps = dict(tins)
    calling = {z: None for z in models}  # None / "heat" / "cool"
    path = {z: [[0, round(temps[z], 2), "idle"]] for z in models}
    runtime = {z: {"heat": 0, "cool": 0} for z in models}
    calls: dict[str, list[str | None]] = {z: [] for z in models}
    minute_temps: dict[str, list[float]] = {z: [] for z in models}
    cache: dict = {"_refresh": refresh}
    walls: dict[str, float | None] = {}
    for m in range(1, minutes + 1):
        xs = _inputs_at(inputs, m - 1, cache)
        new = {}
        for z, model in models.items():
            sp = None
            for p in plans.get(z, []):
                if p.start <= m - 1:
                    sp = p
            t = temps[z]
            call = calling[z]
            if sp is None or sp.mode == "off":
                call = None
            else:
                lo = sp.low if sp.mode in ("heat", "heat_cool") else None
                hi = sp.high if sp.mode in ("cool", "heat_cool") else None
                if call == "heat" and (lo is None or t >= lo + hysteresis):
                    call = None
                if call == "cool" and (hi is None or t <= hi - hysteresis):
                    call = None
                if call is None:
                    if lo is not None and t <= lo - hysteresis:
                        call = "heat"
                    elif hi is not None and t >= hi + hysteresis:
                        call = "cool"
            calling[z] = call
            x = _with_wall(walls, z, _with_other(models, temps, z, xs[z]))
            x = Inputs(**{**x.__dict__,
                          "hp": 1.0 if call == "heat" else 0.0,
                          "aux": 1.0 if call == "heat" and sp is not None and sp.aux else 0.0,
                          "cool": 1.0 if call == "cool" else 0.0})
            if call:
                runtime[z][call] += 1
            new[z] = t + model.rate(t, x) / 60.0
            walls[z] = model.next_wall(x.twall, t, x.tout)
            if record_calls:
                calls[z].append(call)
                minute_temps[z].append(new[z])
        temps = new
        if m % every == 0:
            for z in models:
                path[z].append([m, round(temps[z], 2), calling[z] or "idle"])
    out = {"path": path, "runtime": runtime}
    if record_calls:
        out["calls"] = calls
        out["temps"] = minute_temps
    return out
