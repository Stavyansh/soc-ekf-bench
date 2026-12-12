"""Stage 2: fit the 2-RC ECM to the 25 C pulse test, then validate it on drive cycles it has not seen.

1. OCV(SOC): average of the C/20 discharge and C/20 charge curves. At C/20 the IR drop is nearly the
   same size in both directions, so the average cancels most of it. Checked against the voltage at the
   end of each 1 h rest in the pulse test.
2. Per pulse level: least-squares fit of (R0, R1, tau1, R2, tau2[, I_BV]) on the window
   [C/2 step-down -> 1 h rest -> 1C dis -> 0.5C chg -> 2C dis -> 1C chg pulses, 40 s rests].
   The long step and rest expose the slow RC branch, and the pulses expose R0 and the fast branch.
   Two model variants are fitted: "linear" (fixed R0) and "bv" (R0 plus a Butler-Volmer term).
   Selection rule, fixed before validation: use "bv" only if it lowers the pooled pulse-fit RMSE by
   at least SELECT_GAIN; otherwise keep the simpler linear model. Validation data never picks the model.
   Fit v3 (2026-11-27): a charge pulse whose voltage went above V_MAX (4.2 V) is left out of the fit,
   together with its 40 s rest. Such a point breaks the cell's own voltage limit, and real pulse-test
   procedures voltage-limit it. In v2 the 95 % level was fitted with two such pulses (up to 4.27 V); its
   parameters came out far from every other level (59 vs ~31 mOhm), which destabilised the EKF near
   90 % SOC (stage 3 finding).
3. Validation (pass criterion P1): run the ECM open-loop on UDDS and US06 at 25 C with the true SOC
   and compare its voltage with the PyBaMM voltage. Same check at 10 and 40 C is reported only (P5).
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
from scipy.optimize import least_squares

from ecm import A_BV, BV_NAME, ECM, INTERP, PARAM_NAMES, load_truth, model_path, ocv_eval, rc_response

ROOT = Path(__file__).resolve().parents[1]
DATA, MODEL, PLOTS = ROOT / "data", ROOT / "model", ROOT / "docs" / "results"
SOC_GRID = np.round(np.arange(0.0, 1.0 + 1e-9, 0.01), 2)  # 101 points: small enough for a C table
P1_RMSE_LIMIT_V = 0.020
SELECT_GAIN = 0.20          # bv must cut the pooled pulse-fit RMSE by >= 20 % to be chosen
V_MAX = 4.2                 # cell upper voltage limit; charge pulses that exceed it are not fitted
PULSE_SET_LEN_S = 200       # 4 pulses x (10 s + 40 s rest), pulse set v2

LB = np.array([1e-4, 1e-4, 1.0, 1e-4, 100.0, 0.05])      # R0, R1, tau1, R2, tau2, I_BV
UB = np.array([0.2, 0.2, 100.0, 0.2, 5000.0, 500.0])
X0 = np.array([0.02, 0.01, 10.0, 0.01, 600.0, 5.0])
XS = np.array([0.01, 0.01, 10.0, 0.01, 500.0, 5.0])


def build_ocv(ocv_run: dict[str, np.ndarray]) -> tuple[np.ndarray, dict]:
    def branch(mask):
        s, v = ocv_run["soc_true"][mask], ocv_run["V_V"][mask]
        o = np.argsort(s)
        return s[o], v[o]

    s_d, v_d = branch(ocv_run["I_A"] > 1e-3)
    s_c, v_c = branch(ocv_run["I_A"] < -1e-3)
    dis = np.interp(SOC_GRID, s_d, v_d)
    chg = np.interp(SOC_GRID, s_c, v_c)
    ocv = 0.5 * (dis + chg)
    # The C/20 charge has no CV phase, so it stops at ~98.7 % SOC. Above that, use the discharge curve
    # shifted by half the last measured charge/discharge gap.
    top = SOC_GRID > s_c.max()
    if np.any(top):
        k = np.flatnonzero(~top)[-1]
        ocv[top] = dis[top] + 0.5 * (chg[k] - dis[k])
    info = {"charge_soc_max": round(float(s_c.max()), 4),
            "half_gap_mV_mean": round(float(np.mean(0.5 * (chg - dis)[~top]) * 1e3), 2)}
    return ocv, info


def find_windows(p: dict[str, np.ndarray]) -> list[tuple[int, int, int]]:
    """(window start, first pulse start, window end) for every pulse level."""
    i = p["I_A"]
    rising = np.flatnonzero((i[1:] > 4.9) & (i[:-1] <= 4.9)) + 1
    starts = [ps for ps in rising if ps > 1800 and np.all(np.abs(i[ps - 1800:ps]) < 1e-3)]  # after the 1 h rest
    out = []
    for ps in starts:
        k = ps - 1
        while k > 0 and abs(i[k]) < 1e-3:   # back through the 1 h rest
            k -= 1
        while k > 0 and i[k] > 1e-3:        # back through the C/2 step-down
            k -= 1
        out.append((k, int(ps), min(int(ps) + PULSE_SET_LEN_S + 2, len(i) - 1)))
    return out


def valid_mask(i: np.ndarray, v: np.ndarray) -> np.ndarray:
    """False for samples of a charge pulse that exceeded V_MAX and for the rest that follows it."""
    ok = np.ones(len(i), dtype=bool)
    k = 0
    while k < len(i):
        if i[k] < -1e-3:
            e = k
            while e < len(i) and i[e] < -1e-3:
                e += 1
            if v[k:e].max() > V_MAX + 1e-4:
                r = e
                while r < len(i) and abs(i[r]) < 1e-3:
                    r += 1
                ok[k:r] = False
            k = e
        else:
            k += 1
    return ok


def fit_window(ocv_fn, i, v, soc, bv: bool) -> tuple[np.ndarray, np.ndarray]:
    """Returns fitted parameters and the residual vector (over the samples used for fitting)."""
    ocv = ocv_fn(soc)
    n = 6 if bv else 5
    ok = valid_mask(i, v)

    def resid(x):
        r0, r1, t1, r2, t2 = x[:5]
        eta = A_BV * np.arcsinh(i / x[5]) if bv else 0.0
        return (ocv - r0 * i - eta - rc_response(i, r1, t1) - rc_response(i, r2, t2) - v)[ok]

    res = least_squares(resid, X0[:n], bounds=(LB[:n], UB[:n]), x_scale=XS[:n])
    return res.x, res.fun


def fit_variant(ocv_fn, table, pulse, windows, bv: bool) -> tuple[ECM, np.ndarray, float]:
    rows, all_res = [], []
    for ws, ps, we in windows:
        sl = slice(ws, we)
        x, r = fit_window(ocv_fn, pulse["I_A"][sl], pulse["V_V"][sl], pulse["soc_true"][sl], bv)
        rows.append((float(pulse["soc_true"][ps]), *x, float(np.sqrt(np.mean(r ** 2)))))
        all_res.append(r)
    rows.sort()                                   # ascending SOC
    p_soc = np.array([r[0] for r in rows])
    p_table = np.array([r[1:6] for r in rows])
    i_bv = np.array([r[6] for r in rows]) if bv else None
    level_rmse = np.array([r[-1] for r in rows])
    pooled = float(np.sqrt(np.mean(np.concatenate(all_res) ** 2)))
    return ECM(SOC_GRID, table, 0.0, p_soc, p_table, i_bv), level_rmse, pooled


def current_bins(ecm, d) -> list[dict]:
    e = (ecm.simulate_v(d["I_A"], d["soc_true"]) - d["V_V"]) * 1e3
    edges = [-5.0, -2.5, -0.5, 0.5, 2.5, 5.0, 6.5, 8.2]
    out = []
    for lo, hi in zip(edges[:-1], edges[1:]):
        m = (d["I_A"] >= lo) & (d["I_A"] < hi)
        out.append({"I_lo": lo, "I_hi": hi, "n": int(m.sum()), "mean_mV": round(float(e[m].mean()), 2),
                    "rms_mV": round(float(np.sqrt((e[m] ** 2).mean())), 2), "max_abs_mV": round(float(np.abs(e[m]).max()), 2)})
    return out


def err_stats(e: np.ndarray) -> dict[str, float]:
    return {"rmse_mV": round(float(np.sqrt(np.mean(e ** 2))) * 1e3, 2),
            "max_abs_mV": round(float(np.max(np.abs(e))) * 1e3, 2),
            "mean_mV": round(float(np.mean(e)) * 1e3, 2)}


def main() -> None:
    MODEL.mkdir(exist_ok=True); PLOTS.mkdir(parents=True, exist_ok=True)
    meta = json.loads((DATA / "meta.json").read_text())
    q_ref = meta["q_ref_Ah"]

    ocv_run = load_truth(DATA / "ocv_25C.csv")
    ocv_table, ocv_info = build_ocv(ocv_run)
    ocv_fn = lambda s: ocv_eval(SOC_GRID, ocv_table, s)   # same OCV interpolation as the ECM and EKF

    pulse = load_truth(DATA / "pulse_25C.csv")
    windows = find_windows(pulse)
    # OCV check: voltage at the end of each 1 h rest vs the table
    rest_end = np.array([ps - 1 for _, ps, _ in windows])
    rest_err_mV = (pulse["V_V"][rest_end] - ocv_fn(pulse["soc_true"][rest_end])) * 1e3

    variants = {}
    for name, bv in (("linear", False), ("bv", True)):
        e, lr, pooled = fit_variant(ocv_fn, ocv_table, pulse, windows, bv)
        e.q_ah = q_ref
        variants[name] = (e, lr, pooled)
    chosen = "bv" if variants["bv"][2] <= (1 - SELECT_GAIN) * variants["linear"][2] else "linear"
    ecm, fit_rmse, _ = variants[chosen]
    p_soc, p_table = ecm.p_soc, ecm.p_table
    for name, (e, _, _) in variants.items():
        sfx = "" if INTERP == "pchip" else "_v2linear"
        e.to_json(MODEL / f"ecm_25C_{name}{sfx}.json", extra={"source": f"fit to pulse_25C.csv by sim/fit_ecm.py, variant {name}, interp {INTERP}"})

    # --- validation on held-out drive cycles ------------------------------------------------------
    val = {}
    sims = {}
    val_other = {}
    bins = {}
    other = "linear" if chosen == "bv" else "bv"
    for cyc in ("udds", "us06"):
        for tc in (10, 25, 40):
            d = load_truth(DATA / f"{cyc}_{tc}C.csv")
            v_model = ecm.simulate_v(d["I_A"], d["soc_true"])
            sims[f"{cyc}_{tc}C"] = (d, v_model)
            val[f"{cyc}_{tc}C"] = err_stats(v_model - d["V_V"])
            val_other[f"{cyc}_{tc}C"] = err_stats(variants[other][0].simulate_v(d["I_A"], d["soc_true"]) - d["V_V"])
            if tc == 25:
                bins[cyc] = {n: current_bins(variants[n][0], d) for n in variants}
    p1 = {k: val[k]["rmse_mV"] <= P1_RMSE_LIMIT_V * 1e3 for k in ("udds_25C", "us06_25C")}

    metrics = {
        "label": "simulated",
        "ocv": {**ocv_info, "rest_end_minus_table_mV": np.round(rest_err_mV, 2).tolist()},
        "pulse_set": "v2 (1C, 2C discharge; 0.5C, 1C charge)",
        "selection": {"rule": f"bv if pooled fit RMSE <= {1 - SELECT_GAIN:.2f} x linear",
                      "pooled_fit_rmse_mV": {n: round(v[2] * 1e3, 3) for n, v in variants.items()},
                      "chosen": chosen},
        "fit": {"levels_soc": np.round(p_soc, 4).tolist(),
                **({BV_NAME: np.round(ecm.i_bv, 4).tolist()} if ecm.i_bv is not None else {}),
                "fit_rmse_mV_by_level": np.round(fit_rmse * 1e3, 2).tolist(),
                **{n: np.round(p_table[:, k], 6).tolist() for k, n in enumerate(PARAM_NAMES)}},
        "validation": val,
        f"validation_{other}_for_comparison": val_other,
        "error_by_current_25C": bins,
        "P1": {"limit_mV": P1_RMSE_LIMIT_V * 1e3, "pass": p1, "overall": all(p1.values())},
    }
    metrics["interp"] = INTERP
    ecm.to_json(model_path(MODEL), extra={"source": f"fit to pulse_25C.csv by sim/fit_ecm.py, chosen variant {chosen}, interp {INTERP}"})
    if INTERP == "pchip":
        (PLOTS / "stage2_metrics.json").write_text(json.dumps(metrics, indent=1))
        make_plots(ecm, ocv_run, pulse, windows, rest_end, sims, bins)
    else:
        (PLOTS / "stage2_metrics_v2.json").write_text(json.dumps(metrics, indent=1))

    print(f"pooled pulse-fit RMSE: linear {variants['linear'][2]*1e3:.3f} mV, bv {variants['bv'][2]*1e3:.3f} mV -> chosen: {chosen}")

    print(f"OCV: charge branch ends at SOC {ocv_info['charge_soc_max']}, mean half-gap {ocv_info['half_gap_mV_mean']} mV")
    print("rest-end voltage minus OCV table [mV]:", np.round(rest_err_mV, 1))
    print(f"{'SOC':>6} " + " ".join(f"{n:>9}" for n in PARAM_NAMES) + ("      I_BV" if ecm.i_bv is not None else "") + "   fit RMSE")
    for j, r in enumerate(p_table):
        bvs = f" {ecm.i_bv[j]:8.2f}A" if ecm.i_bv is not None else ""
        print(f"{p_soc[j]:6.3f} {r[0]*1e3:7.2f}mΩ {r[1]*1e3:7.2f}mΩ {r[2]:8.1f}s {r[3]*1e3:7.2f}mΩ {r[4]:8.0f}s{bvs}   {fit_rmse[j]*1e3:.2f} mV")
    print(f"\nValidation (ECM open-loop vs PyBaMM, true SOC given), chosen = {chosen}  [{other} in brackets]:")
    for k, s in val.items():
        o = val_other[k]
        print(f"  {k:9s} RMSE {s['rmse_mV']:6.2f} [{o['rmse_mV']:6.2f}] mV  max {s['max_abs_mV']:6.2f} [{o['max_abs_mV']:6.2f}] mV  mean {s['mean_mV']:+6.2f} mV")
    print("\n25 C error by current band (rms / max mV):")
    for cyc, bb in bins.items():
        for j, b in enumerate(bb[chosen]):
            o = bb[other][j]
            print(f"  {cyc} [{b['I_lo']:5.1f},{b['I_hi']:4.1f}) A n={b['n']:5d}: {chosen} {b['rms_mV']:5.1f}/{b['max_abs_mV']:5.1f}   {other} {o['rms_mV']:5.1f}/{o['max_abs_mV']:5.1f}")
    print(f"\nP1 (25 C RMSE <= {P1_RMSE_LIMIT_V*1e3:.0f} mV): {p1} -> {'PASS' if all(p1.values()) else 'FAIL'}")


def make_plots(ecm, ocv_run, pulse, windows, rest_end, sims, bins) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig, ax = plt.subplots(figsize=(7, 4))
    for mask, lab in ((ocv_run["I_A"] > 1e-3, "C/20 discharge"), (ocv_run["I_A"] < -1e-3, "C/20 charge")):
        ax.plot(ocv_run["soc_true"][mask] * 100, ocv_run["V_V"][mask], lw=0.8, alpha=0.6, label=lab)
    ax.plot(ecm.soc_grid * 100, ecm.ocv, "k", lw=1.2, label="OCV table (average)")
    ax.plot(pulse["soc_true"][rest_end] * 100, pulse["V_V"][rest_end], "o", ms=4, label="end of 1 h rest (pulse test)")
    ax.set(xlabel="True SOC [%]", ylabel="V [V]", title="OCV table, 25 °C (simulated)")
    ax.grid(alpha=0.3); ax.legend(fontsize=8)
    fig.tight_layout(); fig.savefig(PLOTS / "stage2_ocv.png", dpi=130); plt.close(fig)

    fig, axs = plt.subplots(1, 2, figsize=(10, 3.6))
    s = ecm.p_soc * 100
    for k, n in ((0, "R0"), (1, "R1"), (3, "R2")):
        axs[0].plot(s, ecm.p_table[:, k] * 1e3, "o-", label=n)
    axs[0].set(xlabel="SOC [%]", ylabel="mΩ", title="Resistances (fit, 25 °C)")
    for k, n in ((2, "tau1"), (4, "tau2")):
        axs[1].semilogy(s, ecm.p_table[:, k], "o-", label=n)
    axs[1].set(xlabel="SOC [%]", ylabel="s", title="Time constants (fit, 25 °C)")
    for a in axs: a.grid(alpha=0.3, which="both"); a.legend()
    fig.tight_layout(); fig.savefig(PLOTS / "stage2_params.png", dpi=130); plt.close(fig)

    ws, ps, we = sorted(windows, key=lambda w: abs(pulse["soc_true"][w[1]] - 0.55))[0]
    sl = slice(ws, we)
    vm = ecm.simulate_v(pulse["I_A"][sl], pulse["soc_true"][sl])
    t = pulse["t_s"][sl] - pulse["t_s"][ws]
    fig, axs = plt.subplots(1, 2, figsize=(11, 3.8))
    for a, lo in ((axs[0], 0), (axs[1], ps - ws - 5)):
        a.plot(t[lo:], pulse["V_V"][sl][lo:], label="PyBaMM (truth)")
        a.plot(t[lo:], vm[lo:], "--", label="2-RC ECM")
        a.set(xlabel="Time in window [s]", ylabel="V [V]"); a.grid(alpha=0.3); a.legend(fontsize=8)
    axs[0].set_title(f"Fit window at {pulse['soc_true'][ps]*100:.0f} % SOC (step, rest, pulses)")
    axs[1].set_title("Zoom on the pulses")
    fig.tight_layout(); fig.savefig(PLOTS / "stage2_fit_example.png", dpi=130); plt.close(fig)

    fig, axs = plt.subplots(2, 2, figsize=(12, 6))
    for col, cyc in enumerate(("udds", "us06")):
        d, vm = sims[f"{cyc}_25C"]
        mid = int(np.argmin(np.abs(d["soc_true"] - 0.5)))
        z = slice(mid, mid + 600)
        axs[0, col].plot(d["t_s"][z], d["V_V"][z], lw=0.9, label="PyBaMM (truth)")
        axs[0, col].plot(d["t_s"][z], vm[z], "--", lw=0.9, label="2-RC ECM")
        axs[0, col].set(title=f"{cyc.upper()} 25 °C, 10 min near 50 % SOC (held out)", xlabel="t [s]", ylabel="V [V]")
        axs[0, col].legend(fontsize=8)
        for tc, colr in ((10, "tab:blue"), (40, "tab:green"), (25, "tab:orange")):   # 25 C (the fit temperature) on top
            d2, vm2 = sims[f"{cyc}_{tc}C"]
            axs[1, col].plot(d2["soc_true"] * 100, (vm2 - d2["V_V"]) * 1e3, lw=0.4, color=colr, label=f"{tc} °C")
        axs[1, col].axhline(20, color="r", ls=":", lw=1); axs[1, col].axhline(-20, color="r", ls=":", lw=1)
        axs[1, col].set(xlabel="True SOC [%]", ylabel="ECM − truth [mV]", title="Voltage error over the run (25 °C model)")
        axs[1, col].invert_xaxis(); axs[1, col].legend(fontsize=8)
        for a in axs[:, col]: a.grid(alpha=0.3)
    fig.tight_layout(); fig.savefig(PLOTS / "stage2_validation.png", dpi=130); plt.close(fig)

    fig, axs = plt.subplots(1, 2, figsize=(11, 3.8), sharey=True)
    for a, cyc in zip(axs, ("udds", "us06")):
        names = list(bins[cyc])
        labels = [f"{b['I_lo']:g}…{b['I_hi']:g}" for b in bins[cyc][names[0]]]
        x = np.arange(len(labels)); w = 0.38
        for j, n in enumerate(names):
            a.bar(x + (j - 0.5) * w, [b["max_abs_mV"] for b in bins[cyc][n]], w, label=f"{n}: max |error|", alpha=0.85)
        a.axhline(20, color="r", ls=":", lw=1)
        a.set_xticks(x, labels, rotation=30); a.set(xlabel="Current band [A] (+ = discharge)", title=f"{cyc.upper()} 25 °C (held out)")
        a.grid(alpha=0.3, axis="y"); a.legend(fontsize=8)
    axs[0].set_ylabel("max |ECM − truth| [mV]")
    fig.tight_layout(); fig.savefig(PLOTS / "stage2_error_vs_current.png", dpi=130); plt.close(fig)


if __name__ == "__main__":
    main()
