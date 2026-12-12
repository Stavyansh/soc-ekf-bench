"""Run the six P6 test vectors through the estimator on the NUCLEO-G474RE and compare with the
laptop. Needs build/vectors (make -C c test) and pyserial.  Usage: python mcu/bench.py /dev/ttyACM0
"""
import json
import struct
import sys
from pathlib import Path

import numpy as np
import serial

ROOT = Path(__file__).resolve().parents[1]
VEC = ROOT / "build" / "vectors"
F_CPU = 170e6


def main(port: str) -> int:
    rows, worst_py, worst_c, all_cyc = {}, 0.0, 0.0, []
    with serial.Serial(port, 115200, timeout=1) as s:
        s.reset_input_buffer()
        for name in json.loads((VEC / "index.json").read_text()):
            data = np.loadtxt(VEC / f"{name}.in.csv", delimiter=",")
            (soc0, q), samples = data[0], data[1:]
            s.write(b"I" + struct.pack("<ff", soc0, q))
            assert s.read(1) == b"K", "board did not answer; is soc_bench flashed?"
            soc, cyc = np.empty(len(samples), np.float32), np.empty(len(samples), np.uint32)
            for k, (i, v) in enumerate(samples):
                s.write(b"S" + struct.pack("<ff", i, v))
                reply = s.read(8)
                assert len(reply) == 8, f"no reply at sample {k} of {name}"
                soc[k], cyc[k] = struct.unpack("<fI", reply)
            py = np.loadtxt(VEC / f"{name}.ref.csv", delimiter=",")[:, 1]
            pc = np.loadtxt(VEC / f"{name}.c.csv")
            d_py, d_c = float(np.abs(soc - py).max()), float(np.abs(soc - pc).max())
            worst_py, worst_c = max(worst_py, d_py), max(worst_c, d_c)
            all_cyc.append(cyc)
            rows[name] = {"samples": len(samples), "max_abs_dsoc_vs_python": d_py, "max_abs_dsoc_vs_laptop_c": d_c,
                          "cycles_mean": float(cyc.mean()), "cycles_max": int(cyc.max())}
            print(f"{name:22s} {len(samples):6d} samples | vs Python {d_py:.2e} | vs laptop C {d_c:.2e} | "
                  f"cycles mean {cyc.mean():.0f} max {cyc.max()}", flush=True)
    cyc = np.concatenate(all_cyc)
    out = {"label": "bench-measured timing and outputs on NUCLEO-G474RE at 170 MHz; inputs are simulated",
           "samples": int(cyc.size), "worst_vs_python": worst_py, "worst_vs_laptop_c": worst_c,
           "pass_1e-4_vs_python": worst_py <= 1e-4, "cycles_mean": float(cyc.mean()), "cycles_max": int(cyc.max()),
           "us_mean": float(cyc.mean() / F_CPU * 1e6), "us_max": float(cyc.max() / F_CPU * 1e6), "vectors": rows}
    (ROOT / "docs" / "results" / "mcu_metrics.json").write_text(json.dumps(out, indent=1))
    print(f"\nworst vs Python {worst_py:.2e} (limit 1e-4) | step time mean {out['us_mean']:.1f} us, max {out['us_max']:.1f} us")
    return 0 if worst_py <= 1e-4 else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "/dev/ttyACM0"))
