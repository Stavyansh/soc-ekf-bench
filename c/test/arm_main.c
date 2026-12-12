/*
 * Minimal Cortex-M4F program, only so the linker pulls in everything the estimator needs
 * (including libm). Built and size-checked by `make arm`; never flashed in this project.
 * The volatile inputs stand in for ADC readings at 1 Hz.
 */
#include "soc_ekf.h"
#include "soc_ekf_model_25C.h"

volatile float g_i_a = 1.0f;
volatile float g_v_v = 3.7f;
volatile float g_soc;

int main(void)
{
    static soc_ekf_t ekf;   /* static: lives in .bss, not on the stack */
    soc_ekf_init(&ekf, &SOC_EKF_MODEL_25C, &SOC_EKF_TUNING_25C,
                 soc_ekf_soc_from_ocv(&SOC_EKF_MODEL_25C, g_v_v), SOC_EKF_MODEL_25C.q_ah);
    for (;;) {
        g_soc = soc_ekf_step(&ekf, g_i_a, g_v_v);
    }
}
