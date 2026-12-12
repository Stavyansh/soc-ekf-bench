"""Stage 1: generate "truth" data from a physics-based cell model.

PyBaMM (BSD-3) plays the role of a real battery on a test bench. It records what a BMS cannot measure
directly, the true state of charge (SOC), alongside what it can measure (terminal voltage, current,
cell temperature). Later stages only see the measurable channels, through a sensor model.

Cell: Chen2020 parameter set (LG M50 21700, ~5 Ah). Model: SPMe with lumped thermal.
Sign convention (PyBaMM): current > 0 is discharge.

Tests generated:
  ocv_25C.csv            C/20 discharge then C/20 charge: the low-rate reference for the OCV(SOC) curve
  pulse_<T>C.csv         pulse test at 95, 85, ..., 15, 10 % SOC with 1 h rests (for 2-RC fitting):
                         1C and 2C discharge, 0.5C and 1C charge, 10 s each, 40 s rests (pulse set v2)
  <cycle>_<T>C.csv       UDDS / US06 repeated from 90 % SOC down to 10 % SOC (for validation)

True SOC definition:  SOC = SOC0 - (discharged charge) / Q_ref
  Q_ref = charge delivered by a C/20 discharge from 4.2 V-equilibrium (SOC0 = 1) to 2.5 V at 25 C.
  This matches how a BMS defines usable capacity. At other temperatures the same Q_ref is used, so a
  cold cell may reach the voltage limit before SOC = 0.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

import numpy as np
import pybamm

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
PLOTS = ROOT / "docs" / "results"

PARAM_SET = "Chen2020"
TEMPS_C = (10.0, 25.0, 40.0)
V_MIN, V_MAX = 2.5, 4.2
SOC_STOP = 0.10              # drive cycles stop here (BMS would cut off around this)
PULSE_LEVELS = (0.95, 0.85, 0.75, 0.65, 0.55, 0.45, 0.35, 0.25, 0.15, 0.10)
STEP_C_RATE = 0.5            # C-rate used to move between pulse levels
DRIVE_SOC0 = 0.90            # drive cycles start here (see run_drive)
PRE_REST_S = 1800            # rest before a drive cycle starts [s]
DRIVE_CYCLES = ("UDDS", "US06")
# Pulse set v2 (2026-11-27). v1 had only the first two pulses (max 1C discharge, 0.5C charge). The drive
# cycles peak at 1.6C discharge and 0.9C regen, so v1 left the model unfitted above 1C (stage 2 finding).
PULSES = ("Discharge at 1C for 10 seconds", "Rest for 40 seconds",
          "Charge at 0.5C for 10 seconds", "Rest for 40 seconds",
          "Discharge at 2C for 10 seconds", "Rest for 40 seconds",
          "Charge at 1C for 10 seconds", "Rest for 40 seconds")


def model(stop_at_v_max: bool = True) -> pybamm.BaseModel:
    m = pybamm.lithium_ion.SPMe(options={"thermal": "lumped"})
    if not stop_at_v_max:
        # Drive cycles only: keep running through short regen overshoots above V_MAX (see run_drive).
        m.events = [e for e in m.events if not e.name.startswith("Maximum voltage")]
    return m


def params(temp_c: float) -> pybamm.ParameterValues:
    pv = pybamm.ParameterValues(PARAM_SET)
    t_k = temp_c + 273.15
    pv.update({"Ambient temperature [K]": t_k, "Initial temperature [K]": t_k})
    return pv


def extract(sol: pybamm.Solution) -> dict[str, np.ndarray]:
    return {
        "t_s": sol["Time [s]"].entries,
        "I_A": sol["Current [A]"].entries,
        "V_V": sol["Voltage [V]"].entries,
        "T_C": sol["X-averaged cell temperature [C]"].entries,
        "Qdis_Ah": sol["Discharge capacity [A.h]"].entries,
    }


def add_soc(d: dict[str, np.ndarray], q_ref_ah: float, soc0: float = 1.0) -> dict[str, np.ndarray]:
    d["soc_true"] = soc0 - d["Qdis_Ah"] / q_ref_ah
    return d


def resample(d: dict[str, np.ndarray], dt: float = 1.0) -> dict[str, np.ndarray]:
    """Experiments return step boundaries twice; give every file a clean, strictly increasing time grid."""
    t = d["t_s"]
    keep = np.concatenate(([True], np.diff(t) > 1e-9))
    t = t[keep]
    grid = np.arange(0.0, np.floor(t[-1] / dt) * dt + dt / 2, dt)
    out = {"t_s": grid}
    for k, v in d.items():
        if k != "t_s":
            out[k] = np.interp(grid, t, v[keep])
    return out


def save_csv(name: str, d: dict[str, np.ndarray]) -> Path:
    cols = ["t_s", "I_A", "V_V", "T_C", "soc_true"]
    path = DATA / f"{name}.csv"
    header = ",".join(cols)
    np.savetxt(path, np.column_stack([d[c] for c in cols]), delimiter=",", header=header, comments="",
               fmt=["%.1f", "%.5f", "%.6f", "%.4f", "%.7f"])
    return path


def run_ocv() -> tuple[dict[str, np.ndarray], float]:
    exp = pybamm.Experiment(
        [f"Discharge at C/20 until {V_MIN} V", "Rest for 1 hour", f"Charge at C/20 until {V_MAX} V"],
        period="30 seconds",
    )
    sol = pybamm.Simulation(model(), parameter_values=params(25.0), experiment=exp).solve(initial_soc=1.0)
    d = extract(sol)
    q_ref = float(sol.cycles[0].steps[0]["Discharge capacity [A.h]"].entries[-1])
    return add_soc(d, q_ref), q_ref


def run_pulse(temp_c: float, q_ref: float, q_nom: float) -> dict[str, np.ndarray]:
    steps: list[str] = []
    soc = 1.0
    for level in PULSE_LEVELS:
        minutes = (soc - level) * q_nom / (STEP_C_RATE * q_nom) * 60.0  # nominal-capacity based target
        steps += [f"Discharge at {STEP_C_RATE}C for {minutes:.2f} minutes", "Rest for 1 hour",
                  *PULSES]
        soc = level
    exp = pybamm.Experiment(steps, period="1 second")
    sol = pybamm.Simulation(model(), parameter_values=params(temp_c), experiment=exp).solve(initial_soc=1.0)
    return add_soc(extract(sol), q_ref)


def run_drive(cycle: str, temp_c: float, q_ref: float) -> dict[str, np.ndarray]:
    """Full charge -> C/2 discharge of 5 % -> 30 min rest -> drive cycle repeated down to SOC_STOP.

    Regen near full charge: the profiles push up to ~4.5 A (0.9C) back into the cell. At 100 % and even
    95 % SOC that drives the voltage well over 4.2 V (a real BMS would derate regen there). Starting at
    90 % and not stopping at V_MAX keeps the overshoot small (checked 2026-11-27: worst case UDDS 10 C,
    4.243 V peak, 34 s in total above 4.2 V). The overshoot is reported per file in meta.json.
    Only the drive-cycle part is saved, with time re-zeroed; soc_true still counts from the 100 % state.
    """
    prof = np.loadtxt(pybamm.DataLoader().get_data(f"{cycle}.csv"), delimiter=",", comments="#")
    t1, i1 = prof[:, 0], prof[:, 1]
    ah_per_cycle = np.trapezoid(i1, t1) / 3600.0
    n_rep = int(np.ceil((DRIVE_SOC0 - SOC_STOP) * q_ref / ah_per_cycle)) + 1
    period = t1[-1] + 1.0

    i_pre = STEP_C_RATE * q_ref                                   # A
    n_pre = int(round((1.0 - DRIVE_SOC0) * q_ref * 3600.0 / i_pre))  # s at 1 s resolution
    t_start = float(n_pre + PRE_REST_S)
    t = np.concatenate([np.arange(0.0, t_start),
                        *[t1 + t_start + k * period for k in range(n_rep)]])
    i = np.concatenate([np.full(n_pre, i_pre), np.zeros(PRE_REST_S), np.tile(i1, n_rep)])

    pv = params(temp_c)
    pv["Current function [A]"] = pybamm.Interpolant(t, i, pybamm.t, interpolator="linear")
    sim = pybamm.Simulation(model(stop_at_v_max=False), parameter_values=pv)
    t_grid = np.arange(0.0, t[-1] + 1.0, 1.0)
    sol = sim.solve(t_eval=[0.0, t_grid[-1]], t_interp=t_grid, initial_soc=1.0)
    d = add_soc(extract(sol), q_ref)
    start = int(t_start)
    hit = np.flatnonzero(d["soc_true"] <= SOC_STOP)
    stop = int(hit[0]) if hit.size else len(d["t_s"]) - 1
    if not hit.size:
        print(f"  WARNING: {cycle} {temp_c:.0f} C ended at SOC {d['soc_true'][-1]:.3f} "
              f"(V = {d['V_V'][-1]:.3f} V) before reaching {SOC_STOP:.2f}")
    out = {k: v[start: stop + 1].copy() for k, v in d.items()}
    out["t_s"] -= out["t_s"][0]
    return out


def summary(d: dict[str, np.ndarray]) -> dict[str, float]:
    return {
        "duration_h": round(float(d["t_s"][-1]) / 3600.0, 3),
        "soc_end": round(float(d["soc_true"][-1]), 4),
        "V_min": round(float(d["V_V"].min()), 4),
        "V_max": round(float(d["V_V"].max()), 4),
        "I_min_A": round(float(d["I_A"].min()), 3),
        "I_max_A": round(float(d["I_A"].max()), 3),
        "T_max_C": round(float(d["T_C"].max()), 2),
        "s_above_V_MAX": int(np.sum(d["V_V"] > V_MAX + 1e-4)),
        "samples": int(len(d["t_s"])),
    }


def plots(results: dict[str, dict[str, np.ndarray]]) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    ocv = results["ocv_25C"]
    fig, ax = plt.subplots(figsize=(7, 4))
    dis = ocv["I_A"] > 0
    chg = ocv["I_A"] < 0
    ax.plot(ocv["soc_true"][dis] * 100, ocv["V_V"][dis], label="C/20 discharge")
    ax.plot(ocv["soc_true"][chg] * 100, ocv["V_V"][chg], label="C/20 charge")
    ax.set(xlabel="True SOC [%]", ylabel="Voltage [V]", title="Low-rate voltage vs SOC, 25 °C (simulated)")
    ax.grid(alpha=0.3); ax.legend()
    fig.tight_layout(); fig.savefig(PLOTS / "stage1_ocv.png", dpi=130); plt.close(fig)

    p = results["pulse_25C"]
    fig, axs = plt.subplots(3, 1, figsize=(8, 7), sharex=True)
    h = p["t_s"] / 3600
    axs[0].plot(h, p["V_V"]); axs[0].set_ylabel("V [V]")
    axs[1].plot(h, p["I_A"]); axs[1].set_ylabel("I [A] (+ = dis)")
    axs[2].plot(h, p["soc_true"] * 100); axs[2].set_ylabel("True SOC [%]"); axs[2].set_xlabel("Time [h]")
    axs[0].set_title("Pulse test, 25 °C (simulated)")
    for a in axs: a.grid(alpha=0.3)
    fig.tight_layout(); fig.savefig(PLOTS / "stage1_pulse.png", dpi=130); plt.close(fig)

    fig, axs = plt.subplots(3, 2, figsize=(11, 7), sharex="col")
    for col, cyc in enumerate(DRIVE_CYCLES):
        for tc in TEMPS_C:
            d = results[f"{cyc.lower()}_{tc:.0f}C"]
            h = d["t_s"] / 3600
            axs[0, col].plot(h, d["V_V"], lw=0.5, label=f"{tc:.0f} °C")
            axs[1, col].plot(h, d["T_C"], label=f"{tc:.0f} °C")
            axs[2, col].plot(h, d["soc_true"] * 100, label=f"{tc:.0f} °C")
        axs[0, col].set_title(f"{cyc} repeated, 90 % to 10 % SOC (simulated)")
        axs[0, col].set_ylabel("V [V]"); axs[1, col].set_ylabel("Cell T [°C]")
        axs[2, col].set_ylabel("True SOC [%]"); axs[2, col].set_xlabel("Time [h]")
        for a in axs[:, col]: a.grid(alpha=0.3)
        axs[0, col].legend(fontsize=8)
    fig.tight_layout(); fig.savefig(PLOTS / "stage1_drive_cycles.png", dpi=130); plt.close(fig)


def main() -> None:
    DATA.mkdir(exist_ok=True); PLOTS.mkdir(parents=True, exist_ok=True)
    q_nom = float(pybamm.ParameterValues(PARAM_SET)["Nominal cell capacity [A.h]"])
    results: dict[str, dict[str, np.ndarray]] = {}
    meta: dict = {"pybamm_version": pybamm.__version__, "param_set": PARAM_SET, "model": "SPMe, lumped thermal",
                  "q_nominal_Ah": q_nom, "files": {}}

    t0 = time.time()
    ocv, q_ref = run_ocv()
    meta["q_ref_Ah"] = round(q_ref, 5)
    results["ocv_25C"] = resample(ocv, 30.0)
    print(f"OCV test done: Q_ref = {q_ref:.4f} Ah (nominal {q_nom} Ah)  [{time.time() - t0:.1f} s]")

    for tc in TEMPS_C:
        t0 = time.time()
        results[f"pulse_{tc:.0f}C"] = resample(run_pulse(tc, q_ref, q_nom))
        print(f"pulse {tc:.0f} C done  [{time.time() - t0:.1f} s]")
        for cyc in DRIVE_CYCLES:
            t0 = time.time()
            results[f"{cyc.lower()}_{tc:.0f}C"] = run_drive(cyc, tc, q_ref)
            print(f"{cyc} {tc:.0f} C done  [{time.time() - t0:.1f} s]")

    for name, d in results.items():
        save_csv(name, d)
        meta["files"][f"{name}.csv"] = summary(d)
    (DATA / "meta.json").write_text(json.dumps(meta, indent=2))
    plots(results)
    print(json.dumps(meta, indent=2))


if __name__ == "__main__":
    main()
