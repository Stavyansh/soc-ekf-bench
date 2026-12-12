"""Stage 3: run coulomb counting and the EKF on measured (noisy, quantised) drive-cycle data and score
them against the true SOC. Protocol and pass criteria: docs/PLAN.md (P2-P5), fixed before running.

Usage:  python sim/run_estimators.py            (about a minute on 16 cores)
"""
from __future__ import annotations

import json
import math
import os
from multiprocessing import Pool
from pathlib import Path

import numpy as np

from ecm import ECM, INTERP, load_truth, model_path
from estimators import EKF, CoulombCounter, EKFTuning, Tables, run
from sensors import SensorSpec, measure

ROOT = Path(__file__).resolve().parents[1]
DATA, MODEL, PLOTS = ROOT / "data", ROOT / "model", ROOT / "docs" / "results"
SEEDS = range(10)
CYCLES = ("udds", "us06")
T_SKIP_S = 600              # P2/P4 metrics ignore the first 10 min
P3_OFFSET = -0.30
P4_BIAS_A = 0.050
SPEC = SensorSpec()
FULL_JACOBIAN = os.environ.get("EKF_JACOBIAN", "full") == "full"
# Versions: default = EKF v3. ECM_INTERP=linear -> v2. ECM_INTERP=linear EKF_JACOBIAN=ocv -> v1.


def tuning() -> EKFTuning:
    """Stage 3 tuning rule (PLAN.md), from the sensor spec and the stage 2 fit data only."""
    m2 = json.loads((PLOTS / ("stage2_metrics.json" if INTERP == "pchip" else "stage2_metrics_v2.json")).read_text())
    sigma_model = max(m2["fit"]["fit_rmse_mV_by_level"]) * 1e-3
    lsb_v = SPEC.lsb(SPEC.v_range)
    q_ah = json.loads((DATA / "meta.json").read_text())["q_ref_Ah"]
    r = SPEC.v_sigma ** 2 + lsb_v ** 2 / 12 + sigma_model ** 2
    q_soc = ((SPEC.i_sigma + SPEC.i_offset_spec) * 1.0 / (3600.0 * q_ah)) ** 2
    return EKFTuning(r=r, q_soc=q_soc, q_v=0.0005 ** 2)


_cache: dict = {}


def _setup():
    if "tab" not in _cache:
        _cache["tab"] = Tables.from_ecm(ECM.from_json(model_path(MODEL)))
        _cache["tune"] = tuning()
    return _cache["tab"], _cache["tune"]


def _truth(name: str):
    if name not in _cache:
        _cache[name] = load_truth(DATA / f"{name}.csv")
    return _cache[name]


def metrics(t, err_pct) -> dict:
    m = t >= T_SKIP_S
    bad = np.flatnonzero(np.abs(err_pct) >= 5.0)
    conv = 0.0 if bad.size == 0 else (math.inf if bad[-1] == len(t) - 1 else float(t[bad[-1] + 1]))
    return {"rmse": float(np.sqrt(np.mean(err_pct[m] ** 2))), "max": float(np.max(np.abs(err_pct[m]))),
            "conv_s": conv, "final": float(err_pct[-1])}


def job(spec: tuple) -> dict:
    test, cyc, temp, seed, opts = spec
    tab, tune = _setup()
    d = _truth(f"{cyc}_{temp}C")
    if "start_s" in opts:          # P3b: estimator (re)starts mid-drive, under load, RC states unknown
        k0 = int(opts["start_s"])
        d = {k: (v[k0:] - v[k0] if k == "t_s" else v[k0:]) for k, v in d.items()}
    meas = measure(d, SPEC, seed, i_offset=opts.get("bias", 0.0))
    soc0 = tab.soc_from_ocv(float(meas["V_V"][0]))
    if "soc0_offset" in opts:
        soc0 = float(d["soc_true"][0]) + opts["soc0_offset"]
    q = tab.q_ah * opts.get("q_scale", 1.0)
    ekf = run(EKF(tab, tune, soc0, q_ah=q, full_jacobian=FULL_JACOBIAN), meas["I_A"], meas["V_V"])
    cc = run(CoulombCounter(q, soc0), meas["I_A"], meas["V_V"])
    e_ekf, e_cc = (ekf - d["soc_true"]) * 100, (cc - d["soc_true"]) * 100
    out = {"test": test, "cycle": cyc, "temp": temp, "seed": seed, "opts": opts, "soc0": soc0,
           "soc0_true": float(d["soc_true"][0]), "ekf": metrics(d["t_s"], e_ekf), "cc": metrics(d["t_s"], e_cc)}
    if seed == 0:
        out["series"] = {"t": d["t_s"][::10], "true": d["soc_true"][::10], "ekf": ekf[::10], "cc": cc[::10],
                         "t_full": d["t_s"][:1800], "e_ekf_full": e_ekf[:1800], "e_cc_full": e_cc[:1800]}
    return out


def jobs() -> list[tuple]:
    j = []
    for c in CYCLES:
        for s in SEEDS:
            j.append(("P2", c, 25, s, {}))
            j.append(("P3", c, 25, s, {"soc0_offset": P3_OFFSET}))
            j.append(("P3b", c, 25, s, {"soc0_offset": -0.30, "start_s": 3600}))
            j.append(("P3b", c, 25, s, {"soc0_offset": +0.30, "start_s": 3600}))
            j.append(("P4", c, 25, s, {"bias": +P4_BIAS_A}))
            j.append(("P4", c, 25, s, {"bias": -P4_BIAS_A}))
            j.append(("P5", c, 10, s, {}))
            j.append(("P5", c, 40, s, {}))
            j.append(("Q-5%", c, 25, s, {"q_scale": 0.95}))
    return j


def key(r: dict) -> str:
    o = r["opts"]
    extra = f" bias {o['bias']*1e3:+.0f} mA" if "bias" in o else (" Q×0.95" if "q_scale" in o else "")
    if "start_s" in o:
        extra = f" start 1 h, {o['soc0_offset']*100:+.0f} %"
    return f"{r['test']} {r['cycle'].upper()} {r['temp']}C{extra}"


def aggregate(results: list[dict]) -> dict:
    groups: dict[str, list[dict]] = {}
    for r in results:
        groups.setdefault(key(r), []).append(r)
    agg = {}
    for k, rs in groups.items():
        a = {}
        for est in ("ekf", "cc"):
            a[est] = {"rmse_mean": float(np.mean([r[est]["rmse"] for r in rs])),
                      "rmse_worst": float(np.max([r[est]["rmse"] for r in rs])),
                      "max_worst": float(np.max([r[est]["max"] for r in rs])),
                      "conv_worst_s": float(np.max([r[est]["conv_s"] for r in rs])),
                      "final_mean": float(np.mean([r[est]["final"] for r in rs]))}
        a["init_err_mean"] = float(np.mean([(r["soc0"] - r["soc0_true"]) * 100 for r in rs]))
        a["seeds"] = len(rs)
        agg[k] = a
    return agg


def verdicts(agg: dict) -> dict:
    v = {}
    for c in ("UDDS", "US06"):
        a = agg[f"P2 {c} 25C"]["ekf"]
        v[f"P2 {c}"] = {"rmse_worst": a["rmse_worst"], "max_worst": a["max_worst"],
                        "pass": a["rmse_worst"] <= 2.0 and a["max_worst"] <= 5.0}
        a = agg[f"P3 {c} 25C"]["ekf"]
        v[f"P3 {c}"] = {"conv_worst_s": a["conv_worst_s"], "pass": a["conv_worst_s"] <= 600}
        for b in (+50, -50):
            a = agg[f"P4 {c} 25C bias {b:+d} mA"]
            v[f"P4 {c} {b:+d} mA"] = {"ekf_max_worst": a["ekf"]["max_worst"], "cc_final_mean": a["cc"]["final_mean"],
                                      "pass": a["ekf"]["max_worst"] <= 5.0}
    return v


def plots(results: list[dict]) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    s0 = {key(r): r["series"] for r in results if r["seed"] == 0}

    fig, axs = plt.subplots(2, 2, figsize=(12, 6.5), sharex="col")
    for col, c in enumerate(("UDDS", "US06")):
        s = s0[f"P2 {c} 25C"]; h = s["t"] / 3600
        axs[0, col].plot(h, s["true"] * 100, "k", lw=1.5, label="true")
        axs[0, col].plot(h, s["ekf"] * 100, lw=1, label="EKF")
        axs[0, col].plot(h, s["cc"] * 100, "--", lw=1, label="coulomb counting")
        axs[0, col].set(ylabel="SOC [%]", title=f"{c} 25 °C, seed 0 (simulated)"); axs[0, col].legend(fontsize=8)
        axs[1, col].plot(h, (s["ekf"] - s["true"]) * 100, lw=0.8, label="EKF")
        axs[1, col].plot(h, (s["cc"] - s["true"]) * 100, "--", lw=0.8, label="coulomb counting")
        for y, st in ((2, ":"), (-2, ":"), (5, "-"), (-5, "-")):
            axs[1, col].axhline(y, color="r", ls=st, lw=0.6)
        axs[1, col].set(xlabel="Time [h]", ylabel="SOC error [% pts]", ylim=(-6, 6)); axs[1, col].legend(fontsize=8)
        for a in axs[:, col]: a.grid(alpha=0.3)
    fig.tight_layout(); fig.savefig(PLOTS / "stage3_accuracy.png", dpi=130); plt.close(fig)

    fig, axs = plt.subplots(1, 2, figsize=(12, 3.8), sharey=True)
    for a, c in zip(axs, ("UDDS", "US06")):
        for r in results:
            if r["seed"] != 0:
                continue
            if key(r) == f"P3 {c} 25C":
                s = r["series"]
                a.plot(s["t_full"] / 60, s["e_ekf_full"], label="EKF, P3: −30 % at rest")
                a.plot(s["t_full"] / 60, s["e_cc_full"], "--", color="grey", label="coulomb counting, P3")
            for off in (-30, +30):
                if key(r) == f"P3b {c} 25C start 1 h, {off:+d} %":
                    s = r["series"]
                    a.plot(s["t_full"] / 60, s["e_ekf_full"], label=f"EKF, P3b: {off:+d} % mid-drive")
        a.axhspan(-5, 5, color="g", alpha=0.08); a.axvline(10, color="r", ls=":", lw=1)
        a.set(xlabel="Time after (re)start [min]", ylim=(-35, 35), title=f"Wrong initial SOC, {c} 25 °C, seed 0"); a.grid(alpha=0.3); a.legend(fontsize=7)
    axs[0].set_ylabel("SOC error [% pts]")
    fig.tight_layout(); fig.savefig(PLOTS / "stage3_convergence.png", dpi=130); plt.close(fig)

    fig, axs = plt.subplots(1, 2, figsize=(12, 3.8), sharey=True)
    for a, c in zip(axs, ("UDDS", "US06")):
        for b, colr in ((+50, "tab:red"), (-50, "tab:blue")):
            s = s0[f"P4 {c} 25C bias {b:+d} mA"]; h = s["t"] / 3600
            a.plot(h, (s["ekf"] - s["true"]) * 100, color=colr, lw=0.9, label=f"EKF, {b:+d} mA")
            a.plot(h, (s["cc"] - s["true"]) * 100, "--", color=colr, lw=0.9, label=f"CC, {b:+d} mA")
        a.axhline(5, color="k", ls=":", lw=0.6); a.axhline(-5, color="k", ls=":", lw=0.6)
        a.set(xlabel="Time [h]", title=f"P4: current-sensor offset, {c} 25 °C"); a.grid(alpha=0.3); a.legend(fontsize=7)
    axs[0].set_ylabel("SOC error [% pts]")
    fig.tight_layout(); fig.savefig(PLOTS / "stage3_bias.png", dpi=130); plt.close(fig)

    fig, axs = plt.subplots(1, 2, figsize=(12, 3.8), sharey=True)
    for a, c in zip(axs, ("UDDS", "US06")):
        for name, lab in ((f"P5 {c} 10C", "10 °C"), (f"P2 {c} 25C", "25 °C"), (f"P5 {c} 40C", "40 °C"), (f"Q-5% {c} 25C Q×0.95", "25 °C, Q 5 % low")):
            s = s0[name]
            a.plot(s["true"] * 100, (s["ekf"] - s["true"]) * 100, lw=0.8, label=lab)
        a.axhline(5, color="r", ls=":", lw=0.6); a.axhline(-5, color="r", ls=":", lw=0.6)
        a.invert_xaxis(); a.set(xlabel="True SOC [%]", title=f"EKF with the 25 °C model, {c}"); a.grid(alpha=0.3); a.legend(fontsize=8)
    axs[0].set_ylabel("SOC error [% pts]")
    fig.tight_layout(); fig.savefig(PLOTS / "stage3_mismatch.png", dpi=130); plt.close(fig)


def main() -> None:
    tune = tuning()
    with Pool(min(16, os.cpu_count() or 1)) as pool:
        results = pool.map(job, jobs(), chunksize=1)
    agg = aggregate(results)
    v = verdicts(agg)
    out = {"label": "simulated", "tuning": {"R_V2": tune.r, "sigma_y_mV": math.sqrt(tune.r) * 1e3,
                                            "Q_soc": tune.q_soc, "Q_v_V2": tune.q_v, "P0": tune.p0},
           "sensor_spec": SPEC.__dict__, "seeds": len(SEEDS), "aggregate": agg, "verdicts": v,
           "all_pass": all(x["pass"] for x in v.values())}
    version = {("pchip", True): "v3", ("linear", True): "v2", ("linear", False): "v1"}.get((INTERP, FULL_JACOBIAN), "other")
    out["ekf_version"] = {"v3": "v3 (full Jacobian, PCHIP tables)", "v2": "v2 (full Jacobian, linear tables)",
                          "v1": "v1 (OCV-slope Jacobian, linear tables)"}.get(version, f"{INTERP}, jacobian full={FULL_JACOBIAN}")
    name = "stage3_metrics.json" if version == "v3" else f"stage3_metrics_ekf_{version}.json"
    (PLOTS / name).write_text(json.dumps(out, indent=1, default=str))
    if version == "v3":
        plots(results)

    print(f"Tuning: sigma_y = {math.sqrt(tune.r)*1e3:.2f} mV, sqrt(Q_soc) = {math.sqrt(tune.q_soc):.2e} per step")
    print(f"\n{'test (worst of 10 seeds unless noted)':38s} {'EKF rmse':>9} {'EKF max':>8} {'EKF conv':>9} | {'CC rmse':>8} {'CC max':>7} {'CC final(mean)':>14} | init err")
    for k, a in agg.items():
        e, c = a["ekf"], a["cc"]
        print(f"{k:38s} {e['rmse_worst']:8.2f}% {e['max_worst']:7.2f}% {e['conv_worst_s']:8.0f}s | {c['rmse_worst']:7.2f}% {c['max_worst']:6.2f}% {c['final_mean']:+13.2f}% | {a['init_err_mean']:+.2f}%")
    print()
    for k, x in v.items():
        print(f"{k:16s} {'PASS' if x['pass'] else 'FAIL'}  {({kk: round(vv, 2) for kk, vv in x.items() if kk != 'pass'})}")
    print("\nALL PASS" if out["all_pass"] else "\nNOT ALL PASS")


if __name__ == "__main__":
    main()
