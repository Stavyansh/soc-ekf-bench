"""Ask the board for its demo table and check every row against the laptop (Python, 64-bit).
Usage: python mcu/verify_demo.py /dev/ttyACM0"""
import re
import sys
from pathlib import Path

import serial

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "sim"))
from estimators import EKF, CoulombCounter, run               # noqa: E402
from run_estimators import P4_BIAS_A, SPEC, _setup, _truth    # noqa: E402
from sensors import measure                                   # noqa: E402

with serial.Serial(sys.argv[1] if len(sys.argv) > 1 else "/dev/ttyACM0", 115200, timeout=3) as s:
    s.reset_input_buffer()
    s.write(b"d")
    text = ""
    while "Press d" not in text:
        line = s.readline().decode(errors="replace")
        assert line, "board stopped answering; is soc_bench flashed?"
        text += line
print(text)

tab, tune = _setup()
d = _truth("udds_25C")
meas = measure(d, SPEC, 0, i_offset=P4_BIAS_A)
soc0 = tab.soc_from_ocv(float(meas["V_V"][0]))
ekf = run(EKF(tab, tune, soc0), meas["I_A"], meas["V_V"]) * 100
cc = run(CoulombCounter(tab.q_ah, soc0), meas["I_A"], meas["V_V"]) * 100
n = len(ekf)
steps = [*range(0, n, 1800), n - 1]
rows = [l.split("|") for l in text.splitlines() if re.match(r"\s*\d+\.\d \|", l)]
assert len(rows) == len(steps), f"expected {len(steps)} rows, got {len(rows)}"
worst_f = max(abs(float(r[5]) - ekf[k]) for r, k in zip(rows, steps))
worst_c = max(abs(float(r[4]) - cc[k]) for r, k in zip(rows, steps))
ok = worst_f <= 0.06 and worst_c <= 0.06          # board prints one decimal: 0.05 is rounding
print(f"checked {len(rows)} rows against the laptop: filter differs by at most {worst_f:.3f} points, "
      f"counting by at most {worst_c:.3f} -> {'PASS' if ok else 'FAIL'}")
sys.exit(0 if ok else 1)
