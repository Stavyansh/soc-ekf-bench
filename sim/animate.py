"""Animated battery picture for the README: true SOC vs counting only vs Kalman filter.

Scenario P4 (seed 0): UDDS city driving at 25 C, current sensor reading 50 mA too high. Simulated.
Needs data/ (sim/generate_truth.py) and the model (sim/fit_ecm.py).
Usage: python sim/animate.py  ->  docs/results/battery.gif
"""
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from matplotlib.patches import FancyBboxPatch, Rectangle
from PIL import Image

from estimators import EKF, CoulombCounter, run
from run_estimators import P4_BIAS_A, PLOTS, SPEC, _setup, _truth
from sensors import measure

SURFACE, INK, MUTED, GRID = "#fcfcfb", "#0b0b0b", "#52514e", "#e4e3df"
TRUE_C, CC_C, EKF_C = "#8a8984", "#eb6834", "#2a78d6"

tab, tune = _setup()
d = _truth("udds_25C")
meas = measure(d, SPEC, 0, i_offset=P4_BIAS_A)
soc0 = tab.soc_from_ocv(float(meas["V_V"][0]))
ekf = run(EKF(tab, tune, soc0), meas["I_A"], meas["V_V"]) * 100
cc = run(CoulombCounter(tab.q_ah, soc0), meas["I_A"], meas["V_V"]) * 100
true = d["soc_true"] * 100
hours = d["t_s"] / 3600

fig = plt.figure(figsize=(7.6, 5.6), dpi=100, facecolor=SURFACE)
top = fig.add_axes([0, 0.36, 1, 0.64]); top.set(xlim=(0, 3), ylim=(0, 1)); top.axis("off")
top.text(1.5, 0.955, "City driving with a faulty current sensor (reads 50 mA too high)", ha="center", color=INK, fontsize=12.5)
top.text(1.5, 0.885, "simulated", ha="center", color=MUTED, fontsize=10)

fills, values, notes = [], [], []
for x, (name, colour) in enumerate((("True level", TRUE_C), ("Counting only", CC_C), ("Kalman filter", EKF_C))):
    left = x + 0.31
    top.add_patch(Rectangle((left + 0.13, 0.69), 0.12, 0.035, color=MUTED, lw=0))
    top.add_patch(FancyBboxPatch((left, 0.19), 0.38, 0.50, boxstyle="round,pad=0.012,rounding_size=0.03",
                                 fc="none", ec=MUTED, lw=2))
    fills.append(top.add_patch(Rectangle((left + 0.02, 0.205), 0.34, 0.0, color=colour, lw=0)))
    top.text(x + 0.5, 0.77, name, ha="center", color=INK, fontsize=12)
    values.append(top.text(x + 0.5, 0.09, "", ha="center", color=INK, fontsize=19, fontweight="bold"))
    notes.append(top.text(x + 0.5, 0.015, "", ha="center", color=MUTED, fontsize=10))

ax = fig.add_axes([0.09, 0.09, 0.87, 0.21], facecolor=SURFACE)
ax.set(xlim=(0, hours[-1]), ylim=(-10, 3))
ax.set_title("Error against the true level (% points)", loc="left", color=MUTED, fontsize=10)
ax.set_xlabel("hours of driving", color=MUTED, fontsize=9)
ax.axhline(0, color=TRUE_C, lw=1)
ax.grid(color=GRID, lw=0.8); ax.tick_params(colors=MUTED, labelsize=9, length=0)
for s in ax.spines.values():
    s.set_visible(False)
line_cc, = ax.plot([], [], color=CC_C, lw=2, label="Counting only")
line_ekf, = ax.plot([], [], color=EKF_C, lw=2, label="Kalman filter")
ax.legend(loc="lower left", frameon=False, fontsize=9, labelcolor=INK)

frames = []
for k in np.linspace(0, len(true) - 1, 90).astype(int):
    for fill, value, v in zip(fills, values, (true[k], cc[k], ekf[k])):
        fill.set_height(0.47 * min(max(v, 0), 100) / 100)
        value.set_text(f"{v:.1f} %")
    notes[0].set_text("what is really left")
    notes[1].set_text(f"off by {abs(cc[k] - true[k]):.1f} points")
    notes[2].set_text(f"off by {abs(ekf[k] - true[k]):.1f} points")
    line_cc.set_data(hours[:k + 1:30], (cc - true)[:k + 1:30])
    line_ekf.set_data(hours[:k + 1:30], (ekf - true)[:k + 1:30])
    fig.canvas.draw()
    frames.append(Image.fromarray(np.asarray(fig.canvas.buffer_rgba())[..., :3].copy()))

frames = [f.quantize(colors=64, dither=Image.Dither.NONE) for f in frames]
frames[0].save(PLOTS / "battery.gif", save_all=True, append_images=frames[1:],
               duration=[110] * (len(frames) - 1) + [3000], loop=0, optimize=True)
frames[-1].convert("RGB").save(PLOTS.parents[1] / "build" / "battery_last.png")
print(f"end: true {true[-1]:.1f}, counting {cc[-1]:.1f}, filter {ekf[-1]:.1f}; "
      f"worst counting {np.abs(cc - true).max():.1f}, filter {np.abs(ekf - true)[600:].max():.1f}")
