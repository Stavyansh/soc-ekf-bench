"""Write mcu/soc_bench/soc_bench.ioc from ST's NUCLEO-G474RE board file in the CubeMX install.

Board file gives 170 MHz from HSI. Changed here: PLL fed by the 24 MHz crystal (HSE), SWD selected
as the debug port, USART2 (ST-Link virtual COM port) at 115200 baud, LD2, STM32CubeIDE toolchain.
"""
from pathlib import Path

BOARD = Path.home() / "STM32CubeMX/db/plugins/boardmanager/boards/M42_Nucleo_NUCLEO-G474RE_STM32G474RE_Board.ioc"
OUT = Path(__file__).parent / "soc_bench" / "soc_bench.ioc"

kv = dict(line.split("=", 1) for line in BOARD.read_text().splitlines() if "=" in line)
for k in ("BSP_IP_NAME", "board", "boardIOC", "Mcu.IP3"):
    kv.pop(k, None)
kv.update({
    "Mcu.IP3": "USART2", "Mcu.IPNb": "4",
    "Mcu.Pin11": "PA5", "Mcu.PinsNb": "12",
    "PA5.GPIO_Label": "LD2", "PA5.GPIOParameters": "GPIO_Label", "PA5.Locked": "true", "PA5.Signal": "GPIO_Output",
    # USB serial: USART2 on PA2/PA3
    "PA2.GPIO_Label": "USART2_TX [STLINKV3E_VCP_RX]", "PA2.Signal": "USART2_TX", "PA2.Mode": "Asynchronous",
    "PA3.GPIO_Label": "USART2_RX [STLINKV3E_VCP_TX]", "PA3.Signal": "USART2_RX", "PA3.Mode": "Asynchronous",
    "USART2.IPParameters": "VirtualMode-Asynchronous", "USART2.VirtualMode-Asynchronous": "VM_ASYNC",
    # debug port
    "PA13.Mode": "Serial_Wire", "PA14.Mode": "Serial_Wire",
    # clock: 24 MHz crystal / 6 * 85 / 2 = 170 MHz
    "PF0-OSC_IN.Mode": "HSE-External-Oscillator", "PF1-OSC_OUT.Mode": "HSE-External-Oscillator",
    "RCC.PLLSourceVirtual": "RCC_PLLSOURCE_HSE", "RCC.PLLM": "RCC_PLLM_DIV6",
    "RCC.IPParameters": kv["RCC.IPParameters"] + ",PLLSourceVirtual",
    "ProjectManager.ProjectName": "soc_bench", "ProjectManager.ProjectFileName": "soc_bench.ioc",
    "ProjectManager.TargetToolchain": "STM32CubeIDE", "ProjectManager.CompilerLinker": "GCC",
    "ProjectManager.LibraryCopy": "1", "ProjectManager.MainLocation": "Core/Src",
    "ProjectManager.DeviceId": "STM32G474RETx",
    "ProjectManager.functionlistsort": "1-SystemClock_Config-RCC-false-HAL-false,2-MX_GPIO_Init-GPIO-false-HAL-true,3-MX_USART2_UART_Init-USART2-false-HAL-true",
})
OUT.write_text("#MicroXplorer Configuration settings - do not modify\n" + "".join(f"{k}={v}\n" for k, v in sorted(kv.items())))
print("wrote", OUT)
