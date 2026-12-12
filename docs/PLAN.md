# Plan and pass criteria (decided 2026-11-27)

## Why this project
Many public "SOC + Kalman filter" projects test the filter on data made by the same model the filter uses,
which hides model error. This one tests against a different, physics-based model and ends in tested C code.

## Idea in one paragraph
A physics-based cell simulator (PyBaMM, Chen2020 parameters for an LG M50 21700 cell) stands in for a real
battery and records the true SOC. The estimator sees only what a BMS would see: noisy, quantised voltage,
current and temperature. A 2-RC equivalent-circuit model is fitted to simulated pulse tests, then an EKF
estimates SOC on drive cycles. The result is scored against the true value, compared with plain coulomb
counting, and ported to C with tests that check C against Python.

## Bases (all licence-checked 2026-11-27)
- PyBaMM 26.11 (BSD-3), used as a library for the truth model. Parameter set Chen2020
  (Chen et al., J. Electrochem. Soc. 167, 080534, 2020).
- Drive cycles UDDS and US06 current profiles from pybamm-team/pybamm-data v1.0.2 (BSD-3),
  downloaded by `pybamm.DataLoader`.
- Not used: HVES LG-HG2 GitHub data (no licence stated). Optional later real-cell check: McMaster LG HG2
  dataset (Kollmeyer, Mendeley Data). Verify the licence on its page before using it.

## Stages
1. **Truth data** _(done 2026-11-27: all 10 runs complete, plots checked. Drive cycles start at 90 %, not 100 %, because regen at full charge overshoots 4.2 V. See README.)_: `sim/generate_truth.py` runs PyBaMM (SPMe + lumped thermal) for:
   C/20 discharge and charge (OCV reference), a pulse test at 10 % SOC steps (for fitting), and
   UDDS/US06 discharges from 90 % to 10 % SOC at 10, 25 and 40 °C ambient. Writes `data/*.csv` and
   plots. True SOC = 1 − discharged charge / C/20 capacity at 25 °C.
2. **ECM fit** _(done 2026-11-27, v2: P1 PASS, 25 °C RMSE 2.7 / 3.4 mV, max 17.5 / 15.2 mV. v1 was fixed-R with pulses ≤ 1C: 5.3 / 6.3 mV, max 81 mV at 1.6C. Fixed by adding 2C/1C pulses and a Butler–Volmer term, chosen by a rule on fit data only.)_: OCV(SOC) table from the C/20 data; R0, R1/C1, R2/C2 against SOC from pulses
   (scipy least squares). Validate on drive cycles that were not used for fitting.
3. **Estimators (Python)** _(done 2026-11-27; superseded by v3 results in README. EKF v1 failed P2 and 3 of 4 P4 cases: its Jacobian had only the OCV slope. v2 has the full dV/dSOC and OCV end segments extended outside 0–100 %; tuning unchanged; P2–P4 PASS for all 10 seeds. Report-only findings: no temperature dependence (10 °C max 12–15 %); restarting mid-drive at +30 % never converges, because the covariance collapses in the flat OCV region. Candidate v3: iterated update or innovation-triggered covariance inflation, with parameters fixed before testing.)_: sensor model (noise, bias, 12-bit quantisation, 1 Hz). Coulomb counting baseline,
   then EKF with state [SOC, V1, V2]. Tests: accuracy, convergence from a wrong start, current-sensor bias,
   capacity error, temperature mismatch.
4. **C port** _(done 2026-11-27. v2: P6 FAIL 1.22e-4, because the OCV slope jumps at grid points. v3 (PCHIP tables, nothing else changed): **P6 PASS**, worst 6.6e-5. Stage 3 rerun on v3: P2–P4 PASS, P2 better (0.57 / 0.78 %). MCU built-only: 3.1 kB flash, 96 B RAM, no soft-double.)_: `c/` (see stage 4 protocol), float32 (Cortex-M4F has a single-precision FPU), fixed sizes, no malloc.
   Host build with gcc, plus an ARM Cortex-M4F build (built-only). A test feeds the same input vectors to C and
   Python and compares the outputs.
5. **Docs** _(done 2026-11-27: README has a results summary, repo layout and next steps; limitations written up)_: README results (all labelled **simulated**) and limitations.
   Optional later: run the C core on the G474 and count cycles with DWT (built-only/bench-measured).

6. **On the board** _(done 2026-12-12, added after stages 1-5)_: the six P6 vectors run on a NUCLEO-G474RE, with the
   same 1e-4 limit against Python. Passed (6.7e-5); see `results/mcu_metrics.json`.

## Stage 3 protocol (fixed 2026-11-27, before any estimator was run)
- **Sensor model** (1 Hz): voltage σ = 2 mV then 12-bit over 0–5 V (1.22 mV LSB); current σ = 20 mA then
  12-bit over ±25 A (12.2 mA LSB), plus an optional offset; temperature σ = 0.5 °C (not used by the EKF).
  10 noise seeds per test. A test passes only if it passes for **every** seed.
- **Initial SOC**: the drive data starts after a 30 min rest, so both estimators start from the OCV table
  inverted at the first measured voltage (what a BMS does at wake-up). P3 overrides this with true − 30 %.
- **EKF tuning rule** (from the sensor spec and the stage 2 fit data, never from drive cycles):
  - R = σ_v² + LSB_v²/12 + σ_model², with σ_model = the worst per-level pulse-fit RMSE of the chosen ECM.
  - Q_SOC = ((σ_i + 50 mA offset spec)·dt / (3600·Q))², Q_V1 = Q_V2 = (0.5 mV)².
  - P0 = diag(0.2², (10 mV)², (10 mV)²), the same for every test, including P3.
- **Metrics**: SOC error = estimate − truth in percentage points. P2/P4 RMSE and max are taken over t ≥ 10 min.
  P3 convergence time = the first time after which |error| < 5 % for the rest of the run.
- If a test fails, the failure is reported. Any re-tuning is a documented v2 with its reason, the same way as stage 2.

## Stage 4 protocol (fixed 2026-11-27, before the C code was written)
- One C source tree for both targets: C99, float32 only (`-Wdouble-promotion -Werror`), no malloc, no stdio
  in the core, model tables as `const` (flash on an MCU). Model tables are generated from `model/ecm_25C.json`.
- **Host (laptop)**: gcc build plus unit checks. Then the end-to-end test vectors: the same measured inputs go
  through Python (float64, reference) and C (float32). Vectors, all seed 0: P2 UDDS, P2 US06, P3 UDDS (−30 % start),
  P4 US06 +50 mA, P5 UDDS 10 °C, P3b UDDS +30 % mid-drive (stress case, SOC estimate above 100 %).
  **P6: max |ΔSOC| ≤ 1e-4 over all vectors.**
- **MCU (built-only)**: compile for Cortex-M4F (`-mcpu=cortex-m4 -mfpu=fpv4-sp-d16 -mfloat-abi=hard`). Report flash
  and RAM size, and check that no software double-precision routines (`__aeabi_d*`) are linked in. Nothing is
  flashed or timed on hardware in this stage.

## v3 change (decided 2026-11-27, after P6 failed; before any v3 result)
- **What changes:** only the interpolation of the OCV table and the parameter table. Linear interpolation is
  replaced by monotone cubic Hermite (PCHIP, Fritsch–Carlson) through the same points. OCV(SOC) and the parameters,
  and so the Jacobian H, become continuous with a continuous slope (C¹). Outside 0–100 % the OCV continues along
  its end slope. Parameters are held outside their table, with zero end slope so H stays continuous there too.
- **Why:** with linear tables H jumps at every grid point, so float32 vs float64 rounding near a point changes the
  gain (stage 4 finding). A jumping gain is also poor filter behaviour on its own.
- **What does not change:** data, fit method and windows, model-selection rule, tuning rule, sensor model, seeds,
  test vectors, all limits P1–P6. Every stage from 2 on is rerun. v2 results are kept in `*_v2.json`, and
  `ECM_INTERP=linear` reproduces v2 (with `EKF_JACOBIAN=ocv`, v1).

## Pass criteria (fixed before measuring; drafts, may be tightened, never loosened after seeing results)
| # | Test | Pass |
|---|---|---|
| P1 | ECM voltage error on a held-out drive cycle, 25 °C | RMSE ≤ 20 mV |
| P2 | EKF SOC error on UDDS and US06, 25 °C, with sensor noise | RMSE ≤ 2 %, max ≤ 5 % (after first 10 min) |
| P3 | Convergence from 30 % wrong initial SOC | \|error\| < 5 % within 10 min |
| P4 | 50 mA current-sensor bias over a full discharge | EKF max ≤ 5 %; coulomb-counting drift reported |
| P5 | Model fitted at 25 °C, run at 10 °C and 40 °C | report only (known limitation) |
| P6 | C (float32) vs Python (float64), all test vectors | max \|ΔSOC\| ≤ 1e-4 |

## Working rules
- Every result is **simulated** unless it ran on hardware.
- PyBaMM, Chen2020 and pybamm-data are credited in the README.
