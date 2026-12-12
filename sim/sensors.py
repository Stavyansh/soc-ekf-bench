"""Sensor model: what a BMS actually sees of the truth data (stage 3 protocol in docs/PLAN.md).

Noise is added first, then the value is quantised by a 12-bit converter, which clips at its range.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class SensorSpec:
    v_sigma: float = 0.002        # V
    v_range: tuple = (0.0, 5.0)   # V, 12-bit
    i_sigma: float = 0.020        # A
    i_range: tuple = (-25.0, 25.0)  # A, 12-bit
    t_sigma: float = 0.5          # C
    bits: int = 12
    i_offset_spec: float = 0.050  # A, datasheet-style worst-case offset (used for EKF tuning only)

    def lsb(self, rng: tuple) -> float:
        return (rng[1] - rng[0]) / (2 ** self.bits)


def quantise(x: np.ndarray, rng: tuple, bits: int) -> np.ndarray:
    lsb = (rng[1] - rng[0]) / (2 ** bits)
    code = np.clip(np.round((x - rng[0]) / lsb), 0, 2 ** bits - 1)
    return rng[0] + code * lsb


def measure(truth: dict[str, np.ndarray], spec: SensorSpec, seed: int, i_offset: float = 0.0) -> dict[str, np.ndarray]:
    rng = np.random.default_rng(seed)
    n = len(truth["t_s"])
    v = quantise(truth["V_V"] + rng.normal(0.0, spec.v_sigma, n), spec.v_range, spec.bits)
    i = quantise(truth["I_A"] + i_offset + rng.normal(0.0, spec.i_sigma, n), spec.i_range, spec.bits)
    t = np.round(truth["T_C"] + rng.normal(0.0, spec.t_sigma, n), 1)
    return {"t_s": truth["t_s"], "V_V": v, "I_A": i, "T_C": t}
