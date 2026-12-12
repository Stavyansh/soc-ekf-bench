"""Stage 4, criterion P6: run the C estimator (float32) on every test vector and compare it with the
Python reference (float64, EKF v3). Also scores both against the true SOC, so you can see the C port
reaches the same conclusions. Usage: check_c_vs_python.py <path to soc_ekf_test binary>
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
VEC = ROOT / "build" / "vectors"
OUT = ROOT / "docs" / "results" / "stage4_metrics.json"
P6_LIMIT = 1e-4
T_SKIP_S = 600


def score(est: np.ndarray, true: np.ndarray) -> dict:
    e = (est - true)[T_SKIP_S:] * 100
    return {"rmse_pct": round(float(np.sqrt(np.mean(e ** 2))), 4), "max_pct": round(float(np.max(np.abs(e))), 4)}


def main(binary: str) -> int:
    index = json.loads((VEC / "index.json").read_text())
    rows, worst = {}, 0.0
    for name in index:
        out = VEC / f"{name}.c.csv"
        subprocess.run([binary, str(VEC / f"{name}.in.csv"), str(out)], check=True, capture_output=True)
        c = np.loadtxt(out)
        ref = np.loadtxt(VEC / f"{name}.ref.csv", delimiter=",")
        true, py = ref[:, 0], ref[:, 1]
        assert len(c) == len(py), f"{name}: {len(c)} C samples vs {len(py)} Python samples"
        diff = np.abs(c - py)
        worst = max(worst, float(diff.max()))
        rows[name] = {"samples": int(len(c)), "max_abs_dsoc": float(diff.max()), "rms_dsoc": float(np.sqrt(np.mean(diff ** 2))),
                      "t_of_max_s": int(np.argmax(diff)), "python": score(py, true), "c": score(c, true)}
    verdict = worst <= P6_LIMIT
    OUT.write_text(json.dumps({"label": "simulated (C on laptop, float32)", "P6_limit": P6_LIMIT,
                               "P6_worst": worst, "P6_pass": verdict, "vectors": rows}, indent=1))
    print(f"\n{'vector':22s} {'samples':>7} {'max|ΔSOC|':>10} {'rms|ΔSOC|':>10} | {'Py rmse/max %':>15} {'C rmse/max %':>15}")
    for n, r in rows.items():
        print(f"{n:22s} {r['samples']:7d} {r['max_abs_dsoc']:10.2e} {r['rms_dsoc']:10.2e} | "
              f"{r['python']['rmse_pct']:6.3f} /{r['python']['max_pct']:6.3f} {r['c']['rmse_pct']:6.3f} /{r['c']['max_pct']:6.3f}")
    print(f"\nP6 (max |ΔSOC| <= {P6_LIMIT:g}): worst {worst:.2e} -> {'PASS' if verdict else 'FAIL'}")
    return 0 if verdict else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
