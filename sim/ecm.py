"""2-RC equivalent-circuit model (ECM) shared by the fitting (stage 2) and the estimators (stage 3).

    terminal voltage  V = OCV(SOC) - R0*I - eta(I) - V1 - V2          (I > 0 is discharge)
    each RC branch    dVk/dt = -Vk/tau_k + I/Ck,  Rk = tau_k/Ck
    optional reaction (Butler-Volmer) term
                      eta(I) = A_BV * asinh(I / I_BV),  A_BV = 2RT/F at 25 C (fixed), I_BV fitted
    eta behaves like a resistance A_BV/I_BV at low current and grows only logarithmically at high
    current. This is the shape of the charge-transfer overpotential in the cell physics; a fixed R0
    cannot follow it (stage 2 v1 finding). It depends only on the measured current, not on the state.

Discrete time, current held constant over a step of dt seconds (zero-order hold):
    Vk[n+1] = a_k*Vk[n] + Rk*(1 - a_k)*I[n],   a_k = exp(-dt/tau_k)
This form is exact for piecewise-constant current, unlike a forward-Euler step.

Tables (v3, default): OCV and parameters are interpolated in SOC with monotone cubic Hermite (PCHIP),
so values and slopes are continuous. OCV continues along its end slopes outside 0..1; parameters are
held outside their table and their end slopes are set to 0, so the slope is continuous there too.
ECM_INTERP=linear (environment) selects the v1/v2 behaviour: linear interpolation, OCV held flat in
the numpy model outside 0..1, parameters held.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from scipy.interpolate import PchipInterpolator
from scipy.signal import lfilter

PARAM_NAMES = ("R0", "R1", "tau1", "R2", "tau2")
BV_NAME = "I_BV"
A_BV = 2 * 8.314462618 * 298.15 / 96485.33212   # 2RT/F at 25 C = 51.38 mV


INTERP = os.environ.get("ECM_INTERP", "pchip")
assert INTERP in ("pchip", "linear"), INTERP


def model_path(model_dir: Path, interp: str = INTERP) -> Path:
    return model_dir / ("ecm_25C.json" if interp == "pchip" else "ecm_25C_v2linear.json")


def pchip_slopes(x: np.ndarray, y: np.ndarray, zero_ends: bool = False) -> np.ndarray:
    """Node slopes of the monotone cubic Hermite (Fritsch-Carlson / scipy PCHIP) interpolant."""
    d = PchipInterpolator(x, y).derivative()(x)
    if zero_ends:
        d[0] = d[-1] = 0.0
    return d


def hermite(x: np.ndarray, y: np.ndarray, d: np.ndarray, q, outside: str):
    """Value and slope of the cubic Hermite through (x, y, d) at q. outside = 'extend' | 'hold'."""
    q = np.asarray(q, dtype=float)
    j = np.clip(np.searchsorted(x, q, side="right") - 1, 0, len(x) - 2)
    h = x[j + 1] - x[j]
    t = (q - x[j]) / h
    t2, t3 = t * t, t * t * t
    val = (2 * t3 - 3 * t2 + 1) * y[j] + (t3 - 2 * t2 + t) * h * d[j] + (-2 * t3 + 3 * t2) * y[j + 1] + (t3 - t2) * h * d[j + 1]
    der = (6 * t2 - 6 * t) * (y[j] - y[j + 1]) / h + (3 * t2 - 4 * t + 1) * d[j] + (3 * t2 - 2 * t) * d[j + 1]
    lo, hi = q < x[0], q > x[-1]
    if outside == "extend":
        val = np.where(lo, y[0] + d[0] * (q - x[0]), np.where(hi, y[-1] + d[-1] * (q - x[-1]), val))
        der = np.where(lo, d[0], np.where(hi, d[-1], der))
    else:
        val = np.where(lo, y[0], np.where(hi, y[-1], val))
        der = np.where(lo | hi, 0.0, der)
    return val, der


def ocv_eval(soc_grid: np.ndarray, ocv: np.ndarray, soc, interp: str = INTERP):
    if interp == "linear":
        return np.interp(soc, soc_grid, ocv)
    return hermite(soc_grid, ocv, pchip_slopes(soc_grid, ocv), soc, "extend")[0]


def load_truth(path: Path) -> dict[str, np.ndarray]:
    a = np.loadtxt(path, delimiter=",", skiprows=1)
    return {"t_s": a[:, 0], "I_A": a[:, 1], "V_V": a[:, 2], "T_C": a[:, 3], "soc_true": a[:, 4]}


def rc_response(i: np.ndarray, r: float, tau: float, dt: float = 1.0, v0: float = 0.0) -> np.ndarray:
    """Voltage across one RC branch for a current sequence (ZOH), starting from v0."""
    a = np.exp(-dt / tau)
    v, _ = lfilter([0.0, r * (1.0 - a)], [1.0, -a], i, zi=[a * v0])
    return v


@dataclass
class ECM:
    soc_grid: np.ndarray      # OCV table x
    ocv: np.ndarray           # OCV table y [V]
    q_ah: float               # capacity used for coulomb counting [Ah]
    p_soc: np.ndarray         # SOC points of the parameter table
    p_table: np.ndarray       # shape (len(p_soc), 5): R0, R1, tau1, R2, tau2
    i_bv: np.ndarray | None = None   # per p_soc point; None = linear model (no reaction term)
    interp: str = INTERP             # "pchip" (v3) or "linear" (v1/v2)
    ocv_d: np.ndarray = field(init=False, repr=False)
    p_d: np.ndarray = field(init=False, repr=False)

    def __post_init__(self):
        self.ocv_d = pchip_slopes(self.soc_grid, self.ocv)
        self.p_d = np.column_stack([pchip_slopes(self.p_soc, c, zero_ends=True) if np.all(np.isfinite(c)) else np.zeros_like(c)
                                    for c in self._cols().T])   # I_BV = inf (no reaction term): slope 0

    def _cols(self) -> np.ndarray:
        i_bv = self.i_bv if self.i_bv is not None else np.full(len(self.p_soc), np.inf)
        return np.column_stack([self.p_table, i_bv])

    # --- lookups --------------------------------------------------------------------------------
    def ocv_at(self, soc):
        if self.interp == "linear":
            return np.interp(soc, self.soc_grid, self.ocv)
        return hermite(self.soc_grid, self.ocv, self.ocv_d, soc, "extend")[0]

    def docv_dsoc(self, soc):
        """dOCV/dSOC, for the EKF Jacobian (linear: slope of the segment, piecewise constant)."""
        if self.interp == "linear":
            slope = np.diff(self.ocv) / np.diff(self.soc_grid)
            idx = np.clip(np.searchsorted(self.soc_grid, soc) - 1, 0, len(slope) - 1)
            return slope[idx]
        return hermite(self.soc_grid, self.ocv, self.ocv_d, soc, "extend")[1]

    def params_at(self, soc) -> dict[str, np.ndarray]:
        names = PARAM_NAMES + ((BV_NAME,) if self.i_bv is not None else ())
        cols = self._cols()
        if self.interp == "linear":
            return {n: np.interp(soc, self.p_soc, cols[:, k]) for k, n in enumerate(names)}
        return {n: hermite(self.p_soc, cols[:, k], self.p_d[:, k], soc, "hold")[0] for k, n in enumerate(names)}

    def eta(self, i, p: dict) -> np.ndarray:
        if self.i_bv is None:
            return np.zeros_like(np.asarray(i, dtype=float))
        return A_BV * np.arcsinh(i / p[BV_NAME])

    # --- open-loop simulation (SOC given) ---------------------------------------------------------
    def simulate_v(self, i: np.ndarray, soc: np.ndarray, dt: float = 1.0) -> np.ndarray:
        """Terminal voltage for a current sequence and a known SOC trajectory (RC states start at 0)."""
        p = self.params_at(soc)
        n = len(i)
        v1 = np.zeros(n); v2 = np.zeros(n)
        a1 = np.exp(-dt / p["tau1"]); a2 = np.exp(-dt / p["tau2"])
        for k in range(n - 1):
            v1[k + 1] = a1[k] * v1[k] + p["R1"][k] * (1 - a1[k]) * i[k]
            v2[k + 1] = a2[k] * v2[k] + p["R2"][k] * (1 - a2[k]) * i[k]
        return self.ocv_at(soc) - p["R0"] * i - self.eta(i, p) - v1 - v2

    # --- persistence ------------------------------------------------------------------------------
    def to_json(self, path: Path, extra: dict | None = None) -> None:
        d = {"q_ah": self.q_ah, "interp": self.interp,
             "soc_grid": np.round(self.soc_grid, 6).tolist(), "ocv_V": np.round(self.ocv, 6).tolist(),
             "param_soc": np.round(self.p_soc, 6).tolist(),
             "params": {n: np.round(self.p_table[:, k], 8).tolist() for k, n in enumerate(PARAM_NAMES)}}
        if self.i_bv is not None:
            d["params"][BV_NAME] = np.round(self.i_bv, 6).tolist()
            d["A_BV_V"] = A_BV
        if extra:
            d.update(extra)
        path.write_text(json.dumps(d, indent=1))

    @classmethod
    def from_json(cls, path: Path) -> "ECM":
        d = json.loads(path.read_text())
        i_bv = np.array(d["params"][BV_NAME]) if BV_NAME in d["params"] else None
        return cls(np.array(d["soc_grid"]), np.array(d["ocv_V"]), d["q_ah"], np.array(d["param_soc"]),
                   np.column_stack([d["params"][n] for n in PARAM_NAMES]), i_bv, d.get("interp", "linear"))
