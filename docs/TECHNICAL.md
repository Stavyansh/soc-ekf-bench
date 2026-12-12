# soc-ekf-bench: technical details

The short version is in the [main README](../README.md). Paths below are from the repository root.

**Domain:** bms  |  **Level:** 4  |  **Status:** complete (v3): P1–P6 all PASS. Battery data simulated; the C filter also runs on a NUCLEO-G474RE (bench-measured, 2026-12-12).

## Summary
State-of-charge (SOC) estimation for a Li-ion cell: an extended Kalman filter (EKF) on a 2-RC
equivalent-circuit model, tested against a physics-based cell simulation that knows the true SOC.
It is compared with plain coulomb counting and ported to embedded C (float32, no malloc), with tests that
check the C output against the Python version. All results are **simulated**.

## Results at a glance (simulated)
- **Accuracy, 25 °C, with sensor noise:** EKF SOC error RMSE 0.57 % (UDDS) and 0.78 % (US06), worst case 1.4 %, over 10 noise seeds.
- **Current sensor 50 mA off:** coulomb counting drifts to 9.0 % error over a full discharge. The EKF stays within 3.8 %.
- **Told the wrong start (30 % low, at rest):** the EKF corrects it on the first voltage sample. Coulomb counting never does.
- **Embedded C:** matches the Python filter to 6.6e-5 SOC on six test vectors. On a Cortex-M4F the estimator needs 3.1 kB flash and 96 B RAM, with no software double-precision routines linked (built-only).
- **Where it fails, written up below:** no temperature dependence (10 °C: up to 14 % error), and no recovery from a +30 % wrong estimate made under load.

![EKF vs coulomb counting with a 50 mA current-sensor offset](results/stage3_bias.png)
*Pass criterion P4: SOC error with a ±50 mA current-sensor offset (seed 0). Solid lines are the EKF, dashed lines are coulomb counting (CC). The dotted lines mark the ±5 % limit.*

Pass criteria P1–P6 were written in `docs/PLAN.md` before any result existed, and no limit was changed afterwards.
Each failure that came up along the way (EKF v1, C port v2) is kept with its root cause and fix.

## Repository layout
| Path | What |
|---|---|
| `sim/` | Python: truth generation (PyBaMM), ECM fit, sensor model, estimators, tests, C export, demo |
| `model/` | Fitted ECM parameters (`ecm_25C.json`, v3) |
| `c/` | Portable C estimator (`include/`, `src/`), host test harness and ARM size check (`test/`), `Makefile` |
| `test/check_c_vs_python.py` | C-vs-Python comparison (P6) |
| `mcu/` | STM32 project for the NUCLEO-G474RE, serial demo and on-board tests |
| `docs/PLAN.md` | Stages, test protocols, pass criteria |
| `docs/results/` | Plots and metrics JSON, including the superseded v1/v2 results |

## Block diagram
```
 drive cycle current ─► PyBaMM SPMe cell (Chen2020, LG M50) ─► true V, I, T, SOC
                                   │
                         sensor model (noise, bias, 12-bit, 1 Hz)
                                   │
                ┌──────────────────┴──────────────────┐
                ▼                                     ▼
        coulomb counting                EKF on 2-RC ECM (Python, then C)
                └──────────────┬──────────────────────┘
                               ▼
                 SOC error vs truth → plots + pass/fail table
```

## Requirements
Pass criteria are fixed before measuring, in `docs/PLAN.md` (P1 to P6).

## Design
### Stage 1: truth data (`sim/generate_truth.py`, about 20 s to run)
- Cell: PyBaMM SPMe with lumped thermal model, Chen2020 parameters (LG M50 21700, 5.0 Ah nominal).
- **True SOC** = 1 − discharged charge / Q_ref, where Q_ref = 5.144 Ah is the C/20 capacity from 4.2 V
  equilibrium to 2.5 V at 25 °C. The same Q_ref is used at every temperature.
- Tests, each at 10, 25 and 40 °C ambient (OCV test at 25 °C only):

| File | What | Duration | Used for |
|---|---|---|---|
| `ocv_25C.csv` | C/20 discharge, 1 h rest, C/20 charge | 41.9 h | OCV(SOC) curve |
| `pulse_<T>C.csv` | 1C and 2C discharge, 0.5C and 1C charge pulses (10 s each) at ~95…9 % SOC, 1 h rests | 12.4 h | fitting the ECM |
| `udds_<T>C.csv`, `us06_<T>C.csv` | drive cycle repeated from 90 % to 10 % SOC, −4.5…+8.1 A | 6.9 h / 4.9 h | validating the ECM and the estimators |

- Drive cycles start at 90 %, after a C/2 discharge from full and a 30 min rest. At 100 % the regen pulses
  (up to 0.9C into the cell) push the voltage well over 4.2 V. Remaining overshoot is logged in `data/meta.json`
  (worst: UDDS at 10 °C, 4.243 V peak, 34 s in total above 4.2 V).
- CSVs (11 MB) are not committed. They regenerate exactly from the script and pinned `requirements.txt`
  (checked: two runs gave byte-identical files).

### Stage 2: 2-RC model fit (`sim/fit_ecm.py`, model code in `sim/ecm.py`, result in `model/ecm_25C.json`)
Model: `V = OCV(SOC) − R0·I − η(I) − V1 − V2`, with two RC branches and a Butler–Volmer reaction term
`η = (2RT/F)·asinh(I / I_BV)`.
- **OCV table**: 101 points (1 % SOC steps), the average of the C/20 discharge and charge curves. Check: the
  voltage after each 1 h rest in the pulse test is within 0.5 mV of the table.
- **Parameters** are fitted separately at each of the 10 pulse levels by least squares, using **only the
  25 °C pulse test** (C/2 step, 1 h rest, then 1C and 2C discharge pulses and 0.5C and 1C charge pulses).
  Typical: R0 ≈ 9 mΩ, I_BV ≈ 2.3 A (≈ 22 mΩ at low current), R1 ≈ 9–15 mΩ with τ1 ≈ 16–39 s,
  R2 ≈ 7–15 mΩ with τ2 ≈ 127–540 s.
- **Interpolation (v3)**: the OCV and parameter tables use monotone cubic Hermite (PCHIP) between points, so value
  *and* slope are continuous in SOC. Outside 0–100 % the OCV continues along its end slope. Parameters are held
  outside their table, with zero end slope.
- Charge pulses that went above 4.2 V (two at the 95 % level, one at 85 %) are left out of the fit. They
  break the cell's voltage limit, and a real pulse test would limit them. This changed the fit very little.
- **Model choice was made on fit data only**: the Butler–Volmer variant was used only if it cut the pooled
  pulse-fit RMSE by ≥ 20 % against a fixed-R model. It did (3.27 → 1.76 mV). Both fits are kept in `model/`.
- Discrete RC update uses the exact zero-order-hold form (`a = exp(−dt/τ)`), not forward Euler.
- **History**: v1 used fixed R0 and pulses up to 1C only. It passed P1 (5.3 / 6.3 mV RMSE) but was up to 81 mV
  off on 1.6C spikes, because the cell's effective resistance falls as current rises. v2 added 2C/1C pulses
  and the reaction term (max 17.5 / 15.2 mV). v3 changed only the interpolation (linear → PCHIP; see stage 4).

### Stage 3: estimators (`sim/sensors.py`, `sim/estimators.py`, `sim/run_estimators.py`, about 10 s on 16 cores)
- **Sensor model**, 1 Hz: voltage noise σ = 2 mV and current noise σ = 20 mA, both then put through a 12-bit ADC;
  optional current offset. 10 noise seeds per test. A test passes only if **every** seed passes.
- **Start**: both estimators begin from the OCV table read at the first voltage sample (the cell has rested for 30 min).
- **Coulomb counting** (baseline): SOC −= I·dt / (3600·Q).
- **EKF**: state [SOC, V1, V2] on the stage 2 model, Joseph-form covariance update, scalar arithmetic only
  (written to be ported line by line to C). Tuning comes from the sensor spec and the stage 2 fit data, by a
  rule written down before the first run (`docs/PLAN.md`): σ_y = 4.1 mV, √Q_SOC = 3.8e-6 per step.
- **EKF v1 → v2.** v1 failed P2 and three of four P4 cases (UDDS RMSE 2.1 %, max error up to 7.0 %). Root cause:
  its measurement Jacobian H used only the OCV slope. Between 85 and 95 % SOC the OCV is flat (2–5 mV per %),
  but the resistance terms also change with SOC. At 88 % SOC and 2.5 A the true sensitivity of the voltage to
  SOC is 0.30 mV per %, not the 2.29 mV per % v1 assumed. v1 trusted the voltage about 8× too much there and
  chased model error. v2 uses the full derivative, checked against finite differences, and extends the OCV
  beyond 0–100 % along its end slope so H stays consistent there too. Tuning unchanged.
- **EKF v2 → v3.** Only the table interpolation changed (linear → PCHIP), because stage 4 showed that a slope
  jumping at every 1 % point makes the filter's gain jump too. Tuning rule, tests and limits unchanged.
  Old numbers: `docs/results/stage3_metrics_ekf_v1.json`, `stage3_metrics_ekf_v2.json`.

### Stage 4: C port (`c/`, one source tree for laptop and microcontroller)
- `c/include/soc_ekf.h`, `c/src/soc_ekf.c`: line-by-line port of EKF v3. C99, float32 only (`-Wdouble-promotion -Werror`),
  no malloc, no I/O, no global state. One `soc_ekf_t` (96 bytes) per cell. Model tables are `const`, so on an MCU
  they live in flash.
- `c/src/soc_ekf_model_25C.c`: tables, node slopes and tuning, **generated** from `model/ecm_25C.json` by `sim/export_c.py`.
- `make test` (laptop): gcc build, unit checks (table monotonic, OCV inverse, slope vs finite difference, out-of-range
  and NaN safety). Then six fixed test vectors go through C (float32) and Python (float64) and are compared (P6).
- `make arm` (Cortex-M4F, `-mfpu=fpv4-sp-d16 -mfloat-abi=hard`): links a minimal program with libm and reports size.
  It fails the build if any software double-precision routine gets linked.
- **To use on a microcontroller**: add `soc_ekf.c` and `soc_ekf_model_25C.c` to the firmware project, call
  `soc_ekf_init()` once with the rested-voltage SOC, then `soc_ekf_step(current_A, voltage_V)` every second.

## Results (label each: simulated / built-only / bench-measured)
- Stage 1 (**simulated**): truth data generated. Plots: `docs/results/stage1_ocv.png`, `stage1_pulse.png`,
  `stage1_drive_cycles.png`.
- Stage 2 (**simulated**): ECM v3 run open-loop on held-out drive cycles, with true SOC given. Full numbers in
  `docs/results/stage2_metrics.json` (v2: `stage2_metrics_v2.json`), plots `stage2_ocv.png`, `stage2_params.png`,
  `stage2_fit_example.png`, `stage2_validation.png`, `stage2_error_vs_current.png`.

| Drive cycle | 10 °C | **25 °C (P1, ≤ 20 mV)** | 40 °C |
|---|---|---|---|
| UDDS voltage RMSE | 19.4 mV | **2.8 mV, PASS** (v2 2.7, v1 5.3) | 13.5 mV |
| US06 voltage RMSE | 21.0 mV | **3.4 mV, PASS** (v2 3.4, v1 6.3) | 16.0 mV |
| UDDS / US06 max error | 50 / 47 mV | 19.4 / 16.1 mV (v2 17.5 / 15.2, v1 81 / 72) | 46 / 49 mV |

  10 and 40 °C use the 25 °C model (P5, report only). At 40 °C the fixed-R variant has the lower RMSE
  (8.9 / 11.1 mV): the reaction term's I_BV changes with temperature, and the model does not include that.

- Stage 3 (**simulated**), EKF v3, worst of 10 seeds. Full numbers in `docs/results/stage3_metrics.json`; plots
  `stage3_accuracy.png`, `stage3_convergence.png`, `stage3_bias.png`, `stage3_mismatch.png`.

| Test | UDDS: EKF | UDDS: coulomb counting | US06: EKF | US06: coulomb counting | Result |
|---|---|---|---|---|---|
| P2 accuracy, 25 °C (RMSE ≤ 2 %, max ≤ 5 %) | 0.57 % / 0.93 % | 2.28 % / 2.33 % | 0.78 % / 1.43 % | 1.80 % / 1.86 % | **PASS** |
| P3 start 30 % low, at rest (< 5 % within 10 min) | 0 s | never | 0 s | never | **PASS** |
| P4 +50 mA current offset (max ≤ 5 %) | 3.80 % | 9.03 % | 2.93 % | 6.60 % | **PASS** |
| P4 −50 mA current offset (max ≤ 5 %) | 3.45 % | 7.55 % | 2.55 % | 5.99 % | **PASS** |
| Capacity 5 % low (report) | max 2.57 % | max 6.53 % | max 2.73 % | max 6.05 % | report |
| P5 10 °C with 25 °C model (report) | max 13.7 % | max 2.7 % | max 12.4 % | max 2.3 % | report |
| P5 40 °C with 25 °C model (report) | max 8.3 % | max 1.9 % | max 12.8 % | max 1.9 % | report |
| P3b restart mid-drive, −30 % (report) | 0 s | never | 483 s | never | report |
| P3b restart mid-drive, +30 % (report) | **never** (max 20.5 %) | never | **never** (max 19.1 %) | never | report |

  P2 history (worst RMSE UDDS / US06): v1 2.12 / 2.69 % (FAIL), v2 0.95 / 1.16 %, v3 0.57 / 0.78 %.
  How to read this: with a perfect current sensor and a correct start, coulomb counting is already accurate. The
  EKF earns its place when something is wrong: sensor offset, capacity error, wrong start. It is worse than
  coulomb counting at 10 and 40 °C because its model has no temperature dependence.
  P3 passes in 0 s because the run starts at rest, so the first voltage reading fixes the wrong start.
  P3b (added after the protocol was fixed, so report only) restarts the estimator under load one hour in.

- Stage 4, laptop (**simulated** inputs, C on the laptop), EKF v3. Full numbers in `docs/results/stage4_metrics.json`.

| Vector (seed 0) | max \|C − Python\| SOC (v3) | (v2) | SOC error vs truth, v3: Python · C (RMSE / max) |
|---|---|---|---|
| P2 UDDS 25 °C | 1.4e-5 | 1.22e-4 | 0.519 / 0.905 % · 0.519 / 0.904 % |
| P2 US06 25 °C | 6.6e-5 | 7.0e-5 | 0.693 / 1.296 % · 0.693 / 1.296 % |
| P3 UDDS, start −30 % | 1.6e-5 | 8.6e-5 | 0.499 / 0.898 % · 0.498 / 0.897 % |
| P4 US06 +50 mA | 2.2e-5 | 4.7e-6 | 2.178 / 2.775 % · 2.177 / 2.775 % |
| P5 UDDS 10 °C | 3.7e-5 | 7.2e-6 | 10.766 / 11.953 % · 10.767 / 11.955 % |
| P3b UDDS +30 % mid-drive | 3.4e-5 | 2.3e-5 | 11.308 / 20.227 % · 11.309 / 20.228 % |

  **P6 (max |ΔSOC| ≤ 1e-4): PASS**, worst 6.6e-5 (v2: FAIL, 1.22e-4). In v2 the OCV slope in the Jacobian was
  piecewise constant and jumped at every 1 % grid point. While the estimate sat on a grid point, float32 vs float64
  rounding decided which slope was used, so C and Python ran with different gains for 37–62 steps (checked on three
  vectors: each divergence started within 0.04 %-pts of a grid point). v3's continuous slope removes the jump; the
  largest gap shrank 9× on the vector that failed. The limit was never changed.
- Stage 4, microcontroller (**built-only**, Cortex-M4F, arm-none-eabi-gcc 13.2, `-O2`), EKF v3: estimator code +
  tables 3,128 B flash (step function 908 B, model tables with slopes 1,652 B), 96 B RAM per estimator. Whole test
  program with libm: 6,860 B text, 676 B RAM. No software-double routines linked: all maths runs on the
  single-precision FPU.
- Stage 5, on the board (**bench-measured** timing and outputs, **simulated** inputs, added 2026-12-12):
  NUCLEO-G474RE at 170 MHz, `-O2`. All six test vectors sent over serial: worst difference 6.7e-5 SOC from
  Python and 7.6e-6 from the C build on the laptop. One `soc_ekf_step` takes about 4,400 cycles (26 µs), at
  most 4,568 (26.9 µs). Numbers: `results/mcu_metrics.json`; how to repeat: [`../mcu/README.md`](../mcu/README.md).

## Known limitations
- The "real battery" is a physics model, not a cell on a bench. It has a different structure from the
  ECM inside the EKF (so the test is not circular), but it is still a model.
- SPMe has no voltage hysteresis, which real cells show. The estimator will look better here than on a real cell.
- Drive cycles allow brief regen overshoot above 4.2 V (worst 4.243 V), where a real BMS would derate regen.
- The ECM has no temperature dependence (≈ 20 mV RMSE at 10 °C, ≈ 15 mV at 40 °C with the 25 °C model).
- The 1C charge pulse at 95 % SOC reaches 4.27 V in the pulse test (simulated only; a real test would limit it).
- **The EKF has no temperature dependence**: at 10 °C its SOC error reaches 12–14 %. A real BMS needs
  temperature-indexed tables (fit the 10 °C and 40 °C pulse tests that already exist in `data/`).
- **The EKF does not recover from a large over-estimate made under load (P3b +30 %).** Its first update moves the
  estimate into the flat 85–95 % OCV region, and its covariance collapses to ±0.2 % (measured on v2; v3 behaves the same). For the next 10 min the
  measurements disagree by 3–8 σ, and a plain EKF ignores that. Known remedies: an iterated update, or raising
  the covariance again when the normalised innovation stays large. Not implemented yet.
- Truth, sensors and model are all simulated. Only the board's timing and outputs are bench-measured; no battery was measured.

## Reproduce
```
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python sim/generate_truth.py
.venv/bin/python sim/fit_ecm.py
.venv/bin/python sim/run_estimators.py              # EKF v3 (default)
ECM_INTERP=linear .venv/bin/python sim/fit_ecm.py && ECM_INTERP=linear .venv/bin/python sim/run_estimators.py   # reproduces v2 (add EKF_JACOBIAN=ocv for v1)
make -C c test                                        # C on the laptop vs Python (P6)
make -C c arm                                         # Cortex-M4F build, size report (needs arm-none-eabi-gcc)
.venv/bin/python sim/demo.py                          # C estimator vs truth vs plain counting, printed every 30 min
```

## Credits
- [PyBaMM](https://github.com/pybamm-team/PyBaMM) (BSD-3-Clause) is used as the cell simulator.
- Cell parameters: Chen et al., "Development of Experimental Techniques for Parameterization of Multi-scale
  Lithium-ion Battery Models", J. Electrochem. Soc. 167, 080534 (2020), as shipped with PyBaMM (`Chen2020`).
- UDDS and US06 current profiles: [pybamm-team/pybamm-data](https://github.com/pybamm-team/pybamm-data) (BSD-3-Clause).
- Added in this project: sensor model, ECM parameter fitting (incl. Butler–Volmer term), coulomb counting baseline,
  EKF (Python and portable C), C-vs-Python test harness, Cortex-M4F build check and results.

## Next steps
None of these are done yet. Each would follow the same rule: pass criteria fixed before the first run.
- Temperature-indexed tables, fitted from the 10 °C and 40 °C pulse tests that are already in `data/`.
- Recovery from a wrong estimate made under load (P3b +30 %): an iterated update, or covariance inflation driven by the normalised innovation.
- Hysteresis in the model, then a test against real cell data (a public dataset or a bench test).
