"""Demo: run the C estimator (build/host/soc_ekf_test) on a simulated drive and print it next to the truth.

Usage:  make -C c host && .venv/bin/python sim/demo.py
Everything here is simulated: PyBaMM plays the battery, sensors.py adds noise/offset, C does the estimating.
"""
from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path

import numpy as np

import run_estimators as R

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "build" / "host" / "soc_ekf_test"

SCENARIOS = [
    ("UDDS city driving, 25 °C, current sensor reads 50 mA too high", "udds", 25, {"bias": 0.050}),
    ("UDDS city driving, 25 °C, estimator told the battery is 30 % emptier than it is", "udds", 25, {"soc0_offset": -0.30}),
]


def run_c(i: np.ndarray, v: np.ndarray, soc0: float, q_ah: float) -> np.ndarray:
    with tempfile.TemporaryDirectory() as td:
        src, out = Path(td) / "in.csv", Path(td) / "out.csv"
        with open(src, "w") as fh:
            fh.write(f"{soc0:.9g},{q_ah:.9g}\n")
            np.savetxt(fh, np.column_stack([i, v]), delimiter=",", fmt="%.9g")
        subprocess.run([str(BIN), str(src), str(out)], check=True, capture_output=True)
        return np.loadtxt(out)


def main() -> None:
    tab, _ = R._setup()
    for title, cyc, temp, opts in SCENARIOS:
        d = R._truth(f"{cyc}_{temp}C")
        meas = R.measure(d, R.SPEC, seed=0, i_offset=opts.get("bias", 0.0))
        soc0 = tab.soc_from_ocv(float(meas["V_V"][0])) + opts.get("soc0_offset", 0.0)
        ekf = run_c(meas["I_A"], meas["V_V"], soc0, tab.q_ah)
        cc = soc0 - np.concatenate(([0.0], np.cumsum(meas["I_A"][:-1]))) / (3600.0 * tab.q_ah)
        print(f"\n=== {title} ===")
        print(f"{'time':>6} | {'true SOC':>8} | {'EKF (C code)':>12} {'error':>7} | {'counting only':>13} {'error':>7}")
        rows = list(range(0, len(d["t_s"]), 1800)) + [len(d["t_s"]) - 1]
        for k in rows:
            t = d["t_s"][k]
            print(f"{int(t // 3600)}h{int(t % 3600 // 60):02d}m | {d['soc_true'][k]*100:7.1f}% | {ekf[k]*100:11.1f}% "
                  f"{(ekf[k]-d['soc_true'][k])*100:+6.1f}% | {cc[k]*100:12.1f}% {(cc[k]-d['soc_true'][k])*100:+6.1f}%")
        e1, e2 = np.abs(ekf - d["soc_true"])[600:] * 100, np.abs(cc - d["soc_true"])[600:] * 100
        print(f"worst error after the first 10 min:  EKF {e1.max():.1f} %   counting only {e2.max():.1f} %")


if __name__ == "__main__":
    main()
