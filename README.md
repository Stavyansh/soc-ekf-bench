# Battery fuel gauge with a Kalman filter

How full is a battery? This project estimates the **state of charge (SOC)** of a lithium-ion cell, the percentage your phone shows next to the battery icon.

**The battery is simulated**, so no real cell was used. The filter itself also [runs on a real STM32 board](#on-a-real-board).

![Three batteries draining side by side: the true level, counting only, and the Kalman filter](docs/results/battery.gif)

*A whole discharge in a few seconds. The current sensor is slightly faulty, so counting slowly drifts away from the true level, while the filter stays closer. This is one run; the table below shows the worst of ten.*

## The problem
A battery has no fuel sensor. You can only measure its **voltage**, **current** and **temperature**, and work out how full it is from those.

There are two simple ways, and each has a weakness:

| Way | How it works | What goes wrong |
|---|---|---|
| Count the charge | Note how full it was at the start, then subtract everything that flows out | A wrong start or a slightly faulty sensor, and the error stays or keeps growing |
| Read the voltage | A fuller battery has a higher voltage | Voltage drops while the battery is working, and in some ranges it hardly changes |

## The idea
Use both. An **extended Kalman filter (EKF)** counts the charge, and every second it also checks the voltage:

1. It **predicts** what the voltage should be if its SOC guess is right.
2. It **compares** that with the measured voltage.
3. It **corrects** its guess, a lot when it is unsure and a little when it is confident.

To predict the voltage, the filter uses a small circuit model of the cell: a voltage source, a resistor, and two resistor-capacitor pairs that copy how the voltage sags and recovers slowly.

## How it was tested
A physics simulator ([PyBaMM](https://github.com/pybamm-team/PyBaMM)) plays the part of the real battery. It knows the true SOC, so every estimate can be scored. It is far more detailed than the filter's own model, so the filter is not just checking itself.

The "battery" is then driven like an electric car's, in city and highway traffic, and the sensors are given noise like real ones.

```
 driving current ─► simulated battery ─► noisy voltage and current ─┬─► counting only ─► SOC
                          │                                          └─► Kalman filter ─► SOC
                          └─► true SOC ──────────────────► compare
```

## Results (at 25 °C, city driving)
| Situation | Counting only | Kalman filter |
|---|---|---|
| Normal sensors, worst error | 2.3 % | **0.9 %** |
| Current sensor reads 50 mA too high, worst error | 9.0 % | **3.8 %** |
| Told the battery is 30 % emptier than it is, at rest | never recovers | **corrects at once** |

![Error with a faulty current sensor: dashed lines (counting) drift away, solid lines (filter) stay close](docs/results/stage3_bias.png)

*Error over a full discharge with a faulty current sensor. Dashed lines are counting only, solid lines are the filter.*

The filter was also rewritten in **C** so it can run on a small microcontroller. It needs about 3 kB of program memory and 96 bytes of RAM, and gives the same answers as the Python version.

## On a real board
The C filter runs on a NUCLEO-G474RE (STM32, 170 MHz). One step takes **26 µs**, and over 136,466 samples it matched the Python version within the 0.0001 limit set beforehand.

This is what the board prints over its USB cable (some rows left out):

```
 hour | current A | voltage V | TRUE % | counting % | filter % | cycles
  0.0 |    0.07   |   4.095   |  90.0  |    89.4    |   90.6   | 4543
  2.0 |    2.60   |   3.833   |  66.4  |    63.7    |   64.4   | 4534
  4.0 |    2.40   |   3.619   |  43.3  |    38.7    |   40.4   | 4494
  6.0 |    0.10   |   3.482   |  20.3  |    13.7    |   16.7   | 4355
  6.9 |    8.08   |   3.062   |  10.0  |     2.6    |    8.2   | 3132
```

Settings, build steps and how to check it yourself: [`mcu/README.md`](mcu/README.md).

## Where it fails
- **Hot or cold.** The model was made at 25 °C only. At 10 °C or 40 °C the error reaches about 14 %, and plain counting does better.
- **A confident wrong guess.** If it restarts while the battery is working and guesses 30 % too high, it does not recover.
- **Not tested on a real battery.** Real cells behave less neatly than simulated ones, so expect larger errors.

## Run it
You need Python 3, `gcc` and `make`.

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python sim/generate_truth.py    # make the battery data
.venv/bin/python sim/fit_ecm.py           # build the circuit model
.venv/bin/python sim/run_estimators.py    # compare the filter with counting
make -C c test                            # check the C version against Python
.venv/bin/python sim/demo.py              # watch the estimate live
.venv/bin/python sim/animate.py           # redraw the battery animation
```

`make -C c arm` builds it for a Cortex-M4F chip (needs `arm-none-eabi-gcc`).

## What is where
| Folder | Contents |
|---|---|
| `sim/` | Python: battery data, circuit model, filter and tests |
| `c/` | The filter in C |
| `mcu/` | The STM32 project that runs it on the board |
| `model/` | The fitted circuit values |
| `docs/` | [Technical details](docs/TECHNICAL.md), [test plan](docs/PLAN.md) and result plots |

The pass limits were written down before any results existed and were not changed afterwards. The failures along the way, and their fixes, are in the [technical details](docs/TECHNICAL.md).

## Credits
- [PyBaMM](https://github.com/pybamm-team/PyBaMM) (BSD-3-Clause): the battery simulator.
- Cell data: Chen et al., *J. Electrochem. Soc.* 167, 080534 (2020), included with PyBaMM.
- Driving profiles (UDDS, US06): [pybamm-data](https://github.com/pybamm-team/pybamm-data) (BSD-3-Clause).

## Licence
[MIT](LICENSE). The libraries and data listed under Credits keep their own licences.
