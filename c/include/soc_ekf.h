/*
 * soc_ekf.h - SOC estimator (extended Kalman filter on a 2-RC ECM with a Butler-Volmer term).
 *
 * Portable C99, float32 only, no dynamic memory, no I/O. Runs unchanged on a PC and on a
 * Cortex-M4F class MCU. Port of sim/estimators.py (EKF v3); see that file for the maths.
 * Tables are interpolated with cubic Hermite polynomials using stored node slopes (PCHIP), so the
 * values and slopes the filter uses are continuous in SOC.
 *
 *   state      x = [SOC, V1, V2]
 *   measure    V = OCV(SOC) - R0*I - A_BV*asinh(I/I_BV) - V1 - V2      (I > 0 = discharge)
 *
 * Usage (once per sample, every dt_s seconds):
 *     soc_ekf_t ekf;
 *     soc_ekf_init(&ekf, &SOC_EKF_MODEL_25C, &SOC_EKF_TUNING_25C,
 *                  soc_ekf_soc_from_ocv(&SOC_EKF_MODEL_25C, v_rest), SOC_EKF_MODEL_25C.q_ah);
 *     for (;;) { soc = soc_ekf_step(&ekf, i_amps, v_volts); }
 */
#ifndef SOC_EKF_H
#define SOC_EKF_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define SOC_EKF_OCV_POINTS        101u   /* OCV at SOC = 0.00, 0.01, ..., 1.00 */
#define SOC_EKF_MAX_PARAM_POINTS  16u

typedef struct {
    float r0;     /* ohm   */
    float r1;     /* ohm   */
    float tau1;   /* s     */
    float r2;     /* ohm   */
    float tau2;   /* s     */
    float i_bv;   /* A, Butler-Volmer scale current (unused when a_bv == 0) */
} soc_ekf_params_t;

typedef struct {
    float            ocv[SOC_EKF_OCV_POINTS];            /* V, strictly increasing           */
    float            ocv_d[SOC_EKF_OCV_POINTS];          /* dOCV/dSOC at the nodes [V]       */
    uint8_t          n_param;                             /* 2..SOC_EKF_MAX_PARAM_POINTS      */
    float            param_soc[SOC_EKF_MAX_PARAM_POINTS]; /* strictly increasing SOC points   */
    soc_ekf_params_t param[SOC_EKF_MAX_PARAM_POINTS];
    soc_ekf_params_t param_d[SOC_EKF_MAX_PARAM_POINTS];  /* d(param)/dSOC at the nodes, 0 at ends */
    float            a_bv;                                /* V (2RT/F); 0 = no reaction term  */
    float            q_ah;                                /* capacity used for fitting [Ah]   */
} soc_ekf_model_t;

typedef struct {
    float r;        /* measurement variance [V^2]        */
    float q_soc;    /* SOC process variance per step     */
    float q_v;      /* RC-state process variance [V^2]   */
    float p0_soc;   /* initial SOC variance              */
    float p0_v;     /* initial RC-state variance [V^2]   */
    float dt_s;     /* sample period [s]                 */
} soc_ekf_tuning_t;

typedef struct {
    const soc_ekf_model_t *m;
    soc_ekf_tuning_t       t;
    float                  q_ah;        /* capacity used for coulomb counting [Ah] */
    float                  x[3];        /* SOC [-], V1 [V], V2 [V]                 */
    float                  P[3][3];
    float                  last_innov;  /* V, for health monitoring                */
    float                  last_s;      /* V^2, innovation variance                */
} soc_ekf_t;

void  soc_ekf_init(soc_ekf_t *e, const soc_ekf_model_t *m, const soc_ekf_tuning_t *t, float soc0, float q_ah);

/* Update with the measurement of this sample, then predict to the next one.
 * Returns the SOC estimate for this sample (0..1, not clamped). */
float soc_ekf_step(soc_ekf_t *e, float i_a, float v_v);

/* Table helpers (also used by tests). */
float soc_ekf_ocv(const soc_ekf_model_t *m, float soc);          /* end segments extended outside 0..1 */
float soc_ekf_docv(const soc_ekf_model_t *m, float soc);         /* V per unit SOC                     */
float soc_ekf_soc_from_ocv(const soc_ekf_model_t *m, float v);   /* clamped to 0..1                    */
void  soc_ekf_params(const soc_ekf_model_t *m, float soc, soc_ekf_params_t *p, soc_ekf_params_t *slope);

#ifdef __cplusplus
}
#endif

#endif /* SOC_EKF_H */
