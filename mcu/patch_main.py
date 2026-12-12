"""Insert the benchmark code into the CubeMX-generated main.c (inside USER CODE blocks) and copy the
estimator sources from c/ into the project. Run after every CubeMX generation."""
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "mcu" / "soc_bench" / "Core"

for name, sub in (("soc_ekf.c", "Src"), ("soc_ekf_model_25C.c", "Src"), ("soc_ekf.h", "Inc"), ("soc_ekf_model_25C.h", "Inc")):
    shutil.copy(ROOT / "c" / ("src" if sub == "Src" else "include") / name, CORE / sub / name)

INCLUDES = '''#include <string.h>
#include "soc_ekf.h"
#include <stdio.h>
#include <stdlib.h>
#include "soc_ekf_model_25C.h"
#include "demo_data.h"
'''

# Serial protocol (little-endian), one request at a time:
#   'I' float soc0, float q_ah  -> 'K'                         start a new run
#   'S' float amps, float volts -> float soc, uint32 cycles    one estimator step
#   'd'                         -> text table: the stored discharge, run on the board (also at reset)
DEMO = r'''
static void say(const char *s) { HAL_UART_Transmit(&huart2, (uint8_t *)s, strlen(s), 200); }

/* Run the stored 7 h discharge (current sensor reading 50 mA high) through the filter and through
 * plain charge counting, and print one line per 30 simulated minutes. Values are tenths of a percent. */
static void run_demo(void)
{
  static soc_ekf_t e;
  char line[120];
  uint32_t max_cycles = 0;
  float count = DEMO_SOC0;

  say("\r\n--- SOC estimator running on this board (170 MHz) ---\r\n");
  say("city driving, current sensor reads 50 mA too high\r\n\r\n");
  say(" hour | current A | voltage V | TRUE % | counting % | filter % | cycles\r\n");
  soc_ekf_init(&e, &SOC_EKF_MODEL_25C, &SOC_EKF_TUNING_25C, DEMO_SOC0, SOC_EKF_MODEL_25C.q_ah);
  for (uint32_t k = 0; k < DEMO_N; k++)
  {
    float volts = (float)demo_v[k] * (5.0f / 4096.0f);             /* 12-bit ADC codes */
    float amps  = -25.0f + (float)demo_i[k] * (50.0f / 4096.0f);
    float counted = count;
    count -= amps / (3600.0f * SOC_EKF_MODEL_25C.q_ah);
    uint32_t t0 = DWT->CYCCNT;
    float soc = soc_ekf_step(&e, amps, volts);
    uint32_t cycles = DWT->CYCCNT - t0;
    if (cycles > max_cycles) { max_cycles = cycles; }
    if (k % DEMO_EVERY == 0u || k == DEMO_N - 1u)
    {
      int h = (int)(k / 360u), ma = (int)(amps * 100.0f), mv = (int)(volts * 1000.0f);
      int tr = demo_true[(k == DEMO_N - 1u) ? DEMO_TRUE_N - 1u : k / DEMO_EVERY];
      int c = (int)(counted * 1000.0f + 0.5f), f = (int)(soc * 1000.0f + 0.5f);
      snprintf(line, sizeof line, " %2d.%d | %s%3d.%02d   |   %d.%03d   | %3d.%d  |   %3d.%d    |  %3d.%d   | %lu\r\n",
               h / 10, h % 10, ma < 0 ? "-" : " ", abs(ma) / 100, abs(ma) % 100, mv / 1000, mv % 1000,
               tr / 10, tr % 10, c / 10, c % 10, f / 10, f % 10, (unsigned long)cycles);
      say(line);
      HAL_GPIO_TogglePin(LD2_GPIO_Port, LD2_Pin);
    }
  }
  snprintf(line, sizeof line, "\r\n%lu steps done, slowest step %lu cycles. Press d or the black button to repeat.\r\n",
           (unsigned long)DEMO_N, (unsigned long)max_cycles);
  say(line);
}
'''

LOOP = '''  CoreDebug->DEMCR |= CoreDebug_DEMCR_TRCENA_Msk;   /* DWT cycle counter */
  DWT->CYCCNT = 0;
  DWT->CTRL |= DWT_CTRL_CYCCNTENA_Msk;

  run_demo();

  static soc_ekf_t ekf;
  uint8_t cmd;
  float in[2];
  while (1)
  {
    __HAL_UART_CLEAR_OREFLAG(&huart2);
    if (HAL_UART_Receive(&huart2, &cmd, 1, 100) != HAL_OK) { continue; }
    if (cmd == 'd') { run_demo(); continue; }
    if (cmd != 'I' && cmd != 'S') { continue; }
    if (HAL_UART_Receive(&huart2, (uint8_t *)in, sizeof in, 100) != HAL_OK) { continue; }

    if (cmd == 'I')
    {
      uint8_t ok = 'K';
      soc_ekf_init(&ekf, &SOC_EKF_MODEL_25C, &SOC_EKF_TUNING_25C, in[0], in[1]);
      HAL_UART_Transmit(&huart2, &ok, 1, 100);
    }
    else
    {
      uint8_t out[8];
      __disable_irq();                      /* keep SysTick out of the measurement */
      uint32_t t0 = DWT->CYCCNT;
      float soc = soc_ekf_step(&ekf, in[0], in[1]);
      uint32_t cycles = DWT->CYCCNT - t0;
      __enable_irq();
      memcpy(out, &soc, 4);
      memcpy(out + 4, &cycles, 4);
      HAL_UART_Transmit(&huart2, out, sizeof out, 100);
      HAL_GPIO_TogglePin(LD2_GPIO_Port, LD2_Pin);
    }
  }
'''

main = CORE / "Src" / "main.c"
text = main.read_text()
for tag, code in (("Includes", INCLUDES), ("0", DEMO), ("2", LOOP)):
    begin, end = f"/* USER CODE BEGIN {tag} */\n", f"/* USER CODE END {tag} */"
    a = text.index(begin) + len(begin)
    b = text.index(end, a)
    b = text.rfind("\n", 0, b) + 1                 # keep the indentation of the END marker
    text = text[:a] + code + text[b:]
main.write_text(text)
print("patched", main)

# CubeMX only links the files it generated, so add the estimator sources to the IDE project.
project = ROOT / "mcu" / "soc_bench" / "STM32CubeIDE" / ".project"
text = project.read_text()
links = "".join(f"\t\t<link>\n\t\t\t<name>Application/User/Core/{n}</name>\n\t\t\t<type>1</type>\n"
                f"\t\t\t<locationURI>PARENT-1-PROJECT_LOC/Core/Src/{n}</locationURI>\n\t\t</link>\n"
                for n in ("soc_ekf.c", "soc_ekf_model_25C.c") if f"Core/Src/{n}<" not in text)
project.write_text(text.replace("\t</linkedResources>", links + "\t</linkedResources>"))

# Debug configuration at -O2 (CubeMX default is -O0, which makes timing meaningless). Line order in
# .cproject: the Debug configuration comes first, so only its C compiler option is changed.
cproject = project.with_name(".cproject")
text = cproject.read_text()
bare = 'name="Optimization level" superClass="com.st.stm32cube.ide.mcu.gnu.managedbuild.tool.c.compiler.option.optimization.level"/>'
text = text.replace(bare, bare[:-2] + ' useByScannerDiscovery="false" '
                    'value="com.st.stm32cube.ide.mcu.gnu.managedbuild.tool.c.compiler.option.optimization.level.value.o2" valueType="enumerated"/>', 1)
cproject.write_text(text)
