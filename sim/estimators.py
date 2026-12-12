"""Stage 3 estimators: coulomb counting (baseline) and an extended Kalman filter (EKF) on the 2-RC ECM.

Written with plain scalar arithmetic on purpose: the stage 4 C port (float32, no malloc) follows this
file line by line, so C and Python can be compared sample by sample.

State      x = [SOC, V1, V2]
Predict    SOC+ = SOC - I*dt/(3600*Q)
           Vk+  = a_k*Vk + Rk*(1 - a_k)*I,   a_k = exp(-dt/tau_k)          (k = 1, 2)
           F    = diag(1, a1, a2)
Measure    V    = OCV(SOC) - R0*I - A_BV*asinh(I/I_BV) - V1 - V2
           H    = [dV/dSOC, -1, -1]
           dV/dSOC = dOCV/dSOC - I*dR0/dSOC + A_BV*(I/I_BV^2)/sqrt(1+(I/I_BV)^2) * dI_BV/dSOC
Covariance update uses the Joseph form, which keeps P symmetric and positive in float32.
Parameters are looked up at the current SOC estimate (gain scheduling).

EKF v3 (2026-11-27): the tables use cubic Hermite (PCHIP) interpolation, so H is continuous (see Tables).
EKF v2 (2026-11-27), two fixes so that H is the true derivative of the measurement function everywhere:
(1) the OCV lookup extends its end segments outside 0..1 instead of holding the end value;
(2) H includes the SOC slope of R0 and I_BV, not only the OCV slope. In v1 (OCV slope
only) the filter mis-judged how the voltage moves with SOC between 85 and 95 %, where the OCV is flat
(3-5 mV per %) but the resistance terms change quickly with SOC. Under load the resistance term
outweighed the OCV term, so v1 pushed SOC the wrong way there (stage 3 finding). The RC-branch
parameters' SOC slopes are still left out of F: they act through (1 - a_k), only a few % per step.
Order per sample k: update with (I_k, V_k), report SOC, then predict to k+1 with I_k.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from ecm import A_BV, ECM


def _herm(y0, y1, d0, d1, h, t):
    """Cubic Hermite value and slope on one segment of width h at local position t in [0, 1]."""
    t2 = t * t
    t3 = t2 * t
    val = (2.0 * t3 - 3.0 * t2 + 1.0) * y0 + (t3 - 2.0 * t2 + t) * h * d0 + (-2.0 * t3 + 3.0 * t2) * y1 + (t3 - t2) * h * d1
    der = (6.0 * t2 - 6.0 * t) * (y0 - y1) / h + (3.0 * t2 - 4.0 * t + 1.0) * d0 + (3.0 * t2 - 2.0 * t) * d1
    return val, der


@dataclass
class Tables:
    """Lookup tables in the exact form the C code will use.

    interp "pchip" (v3): cubic Hermite with PCHIP node slopes, value and slope continuous everywhere.
    interp "linear" (v1/v2): linear interpolation, piecewise-constant slopes.
    """
    ocv: list[float]          # OCV at SOC = 0.00, 0.01, ..., 1.00
    p_soc: list[float]        # ascending SOC points of the parameter table
    rows: list[tuple]         # (R0, R1, tau1, R2, tau2, I_BV) per p_soc point
    q_ah: float
    interp: str = "pchip"
    ocv_d: list[float] | None = None   # dOCV/dSOC at the OCV nodes (pchip)
    rows_d: list[tuple] | None = None  # d(row)/dSOC at the parameter nodes (pchip, 0 at both ends)

    @classmethod
    def from_ecm(cls, ecm: ECM) -> "Tables":
        assert np.allclose(ecm.soc_grid, np.linspace(0, 1, 101)), "OCV grid must be 0..1 in 1 % steps"
        assert np.all(np.diff(ecm.ocv) > 0), "OCV table must be strictly increasing"
        i_bv = ecm.i_bv if ecm.i_bv is not None else np.full(len(ecm.p_soc), np.inf)
        rows = [tuple(float(v) for v in ecm.p_table[j]) + (float(i_bv[j]),) for j in range(len(ecm.p_soc))]
        rows_d = [tuple(float(v) for v in ecm.p_d[j]) for j in range(len(ecm.p_soc))]
        return cls([float(v) for v in ecm.ocv], [float(s) for s in ecm.p_soc], rows, float(ecm.q_ah),
                   ecm.interp, [float(v) for v in ecm.ocv_d], rows_d)

    # ---- OCV ---------------------------------------------------------------------------------------
    def _ocv_val_der(self, soc: float) -> tuple[float, float]:
        o, d = self.ocv, self.ocv_d
        if soc < 0.0:                                     # continue along the end slope (v2/v3)
            return o[0] + d[0] * soc, d[0]
        if soc > 1.0:
            return o[100] + d[100] * (soc - 1.0), d[100]
        x = soc * 100.0
        j = min(int(math.floor(x)), 99)
        return _herm(o[j], o[j + 1], d[j], d[j + 1], 0.01, x - j)

    def ocv_at(self, soc: float) -> float:
        """OCV at SOC. Outside 0..1 the curve continues along its end slope, so ocv_at and docv_at
        always agree (EKF v2: a flat OCV outside the table with a non-zero slope in H made the filter
        shrink its covariance without moving the estimate)."""
        if self.interp == "pchip":
            return self._ocv_val_der(soc)[0]
        x = soc * 100.0
        j = min(max(int(math.floor(x)), 0), 99)
        f = x - j
        return self.ocv[j] + f * (self.ocv[j + 1] - self.ocv[j])

    def docv_at(self, soc: float) -> float:
        """dOCV/dSOC [V per unit SOC]."""
        if self.interp == "pchip":
            return self._ocv_val_der(soc)[1]
        j = min(max(int(math.floor(soc * 100.0)), 0), 99)
        return (self.ocv[j + 1] - self.ocv[j]) * 100.0

    def soc_from_ocv(self, v: float) -> float:
        if v <= self.ocv[0]:
            return 0.0
        if v >= self.ocv[100]:
            return 1.0
        j = 0
        while self.ocv[j + 1] < v:
            j += 1
        if self.interp != "pchip":
            return (j + (v - self.ocv[j]) / (self.ocv[j + 1] - self.ocv[j])) / 100.0
        lo, hi = j / 100.0, (j + 1) / 100.0               # PCHIP is monotone here: bisection, 24 halvings
        for _ in range(24):
            mid = 0.5 * (lo + hi)
            if self.ocv_at(mid) < v:
                lo = mid
            else:
                hi = mid
        return 0.5 * (lo + hi)

    # ---- parameters --------------------------------------------------------------------------------
    def _param_seg(self, soc: float) -> int:
        ps, j = self.p_soc, 0
        while ps[j + 1] <= soc:
            j += 1
        return j

    def param_slopes_at(self, soc: float) -> tuple:
        """d(row)/dSOC; zero outside the table (values are held there)."""
        ps, rows = self.p_soc, self.rows
        if soc <= ps[0] or soc >= ps[-1]:
            return (0.0,) * len(rows[0])
        j = self._param_seg(soc)
        h = ps[j + 1] - ps[j]
        if self.interp == "pchip":
            t = (soc - ps[j]) / h
            return tuple(_herm(a, b, da, db, h, t)[1] if not math.isinf(a) else 0.0
                         for a, b, da, db in zip(rows[j], rows[j + 1], self.rows_d[j], self.rows_d[j + 1]))
        return tuple((b - a) / h for a, b in zip(rows[j], rows[j + 1]))

    def params_at(self, soc: float) -> tuple:
        ps, rows = self.p_soc, self.rows
        if soc <= ps[0]:
            return rows[0]
        if soc >= ps[-1]:
            return rows[-1]
        j = self._param_seg(soc)
        h = ps[j + 1] - ps[j]
        t = (soc - ps[j]) / h
        if self.interp == "pchip":
            return tuple(_herm(a, b, da, db, h, t)[0] if not math.isinf(a) else a
                         for a, b, da, db in zip(rows[j], rows[j + 1], self.rows_d[j], self.rows_d[j + 1]))
        return tuple(a + t * (b - a) for a, b in zip(rows[j], rows[j + 1]))


def eta(i: float, i_bv: float) -> float:
    return 0.0 if math.isinf(i_bv) else A_BV * math.asinh(i / i_bv)


def deta_dibv(i: float, i_bv: float) -> float:
    if math.isinf(i_bv):
        return 0.0
    u = i / i_bv
    return -A_BV * (u / i_bv) / math.sqrt(1.0 + u * u)


class CoulombCounter:
    def __init__(self, q_ah: float, soc0: float, dt: float = 1.0):
        self.soc, self.k = soc0, dt / (3600.0 * q_ah)

    def step(self, i: float, v: float) -> float:
        out = self.soc
        self.soc -= i * self.k
        return out


@dataclass
class EKFTuning:
    r: float                  # measurement variance [V^2]
    q_soc: float              # SOC process variance per step
    q_v: float                # RC-state process variance per step [V^2]
    p0: tuple = (0.2 ** 2, 0.010 ** 2, 0.010 ** 2)


class EKF:
    def __init__(self, tab: Tables, tune: EKFTuning, soc0: float, q_ah: float | None = None, dt: float = 1.0,
                 full_jacobian: bool = True):
        self.tab, self.tune, self.dt, self.full = tab, tune, dt, full_jacobian
        self.q_ah = tab.q_ah if q_ah is None else q_ah
        self.x = [soc0, 0.0, 0.0]
        self.P = [[tune.p0[0], 0.0, 0.0], [0.0, tune.p0[1], 0.0], [0.0, 0.0, tune.p0[2]]]

    def step(self, i: float, v: float) -> float:
        tab, P, x = self.tab, self.P, self.x
        # ---- update with the measurement at this sample ----
        r0, r1, t1, r2, t2, ibv = tab.params_at(x[0])
        y_hat = tab.ocv_at(x[0]) - r0 * i - eta(i, ibv) - x[1] - x[2]
        dv = tab.docv_at(x[0])
        if self.full:
            sl = tab.param_slopes_at(x[0])
            dv += -i * sl[0] - deta_dibv(i, ibv) * sl[5]   # V = OCV - R0*I - eta(I_BV)
        h = (dv, -1.0, -1.0)
        ph = [P[r][0] * h[0] + P[r][1] * h[1] + P[r][2] * h[2] for r in range(3)]      # P H^T
        s = h[0] * ph[0] + h[1] * ph[1] + h[2] * ph[2] + self.tune.r
        k = [ph[r] / s for r in range(3)]
        innov = v - y_hat
        for r in range(3):
            x[r] += k[r] * innov
        # Joseph form: P = (I - K H) P (I - K H)^T + K R K^T
        a = [[(1.0 if r == c else 0.0) - k[r] * h[c] for c in range(3)] for r in range(3)]
        ap = [[sum(a[r][m] * P[m][c] for m in range(3)) for c in range(3)] for r in range(3)]
        P = [[sum(ap[r][m] * a[c][m] for m in range(3)) + k[r] * k[c] * self.tune.r for c in range(3)] for r in range(3)]
        soc_out = x[0]
        # ---- predict to the next sample ----
        r0, r1, t1, r2, t2, ibv = tab.params_at(x[0])
        a1, a2 = math.exp(-self.dt / t1), math.exp(-self.dt / t2)
        x[0] -= i * self.dt / (3600.0 * self.q_ah)
        x[1] = a1 * x[1] + r1 * (1.0 - a1) * i
        x[2] = a2 * x[2] + r2 * (1.0 - a2) * i
        f = (1.0, a1, a2)
        q = (self.tune.q_soc, self.tune.q_v, self.tune.q_v)
        self.P = [[f[r] * P[r][c] * f[c] + (q[r] if r == c else 0.0) for c in range(3)] for r in range(3)]
        self.last = (innov, s)
        return soc_out


def run(est, i_meas: np.ndarray, v_meas: np.ndarray) -> np.ndarray:
    out = np.empty(len(i_meas))
    for n, (i, v) in enumerate(zip(i_meas.tolist(), v_meas.tolist())):
        out[n] = est.step(i, v)
    return out
