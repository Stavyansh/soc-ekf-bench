/*
 * Host test harness for soc_ekf (laptop only; uses stdio).
 *   soc_ekf_test --unit                 unit checks on the tables and helpers, exit code 0 = pass
 *   soc_ekf_test <in.csv> <out.csv>     run the EKF over a test vector (see sim/export_c.py)
 */
#include <math.h>
#include <stdio.h>
#include <string.h>

#include "soc_ekf.h"
#include "soc_ekf_model_25C.h"

static int failures = 0;

static void check(int ok, const char *what, double value)
{
    printf("  [%s] %s (%.3g)\n", ok ? "ok" : "FAIL", what, value);
    if (!ok) { failures++; }
}

static int unit(void)
{
    const soc_ekf_model_t *m = &SOC_EKF_MODEL_25C;
    soc_ekf_params_t p, sl;
    float worst = 0.0f;
    int k, mono = 1;

    printf("unit checks:\n");
    for (k = 0; k + 1 < (int)SOC_EKF_OCV_POINTS; k++) { if (!(m->ocv[k + 1] > m->ocv[k])) { mono = 0; } }
    check(mono, "OCV table strictly increasing", (double)mono);

    for (k = 0; k <= 1000; k++) {
        float s = (float)k / 1000.0f;
        float d = fabsf(soc_ekf_soc_from_ocv(m, soc_ekf_ocv(m, s)) - s);
        if (d > worst) { worst = d; }
    }
    check(worst < 1e-5f, "soc_from_ocv(ocv(s)) round trip, max |error|", (double)worst);

    worst = 0.0f;
    for (k = -150; k <= 1150; k++) {               /* also outside 0..1: end segments extended */
        /* Step 1e-3: with a 1e-4 step float32 rounding of OCV (~2.4e-7 V) gives ~1e-3 V/unit of noise,
         * which is ~2 % of the slope in the flattest part (90 % SOC). The cubic tables are C1, so the
         * step may cross a grid point. */
        float s = (float)k / 1000.0f + 0.0005f;
        float fd = (soc_ekf_ocv(m, s + 1e-3f) - soc_ekf_ocv(m, s - 1e-3f)) / 2e-3f;
        float d = fabsf(fd - soc_ekf_docv(m, s)) / fabsf(soc_ekf_docv(m, s));
        if (d > worst) { worst = d; }
    }
    check(worst < 1e-2f, "docv matches finite difference of ocv (-15..115 %), max rel. error", (double)worst);

    soc_ekf_params(m, -0.5f, &p, &sl);
    check(memcmp(&p, &m->param[0], sizeof p) == 0 && sl.r0 == 0.0f && sl.i_bv == 0.0f,
          "parameters held at first row below the table, zero slope", 0.0);
    soc_ekf_params(m, 1.5f, &p, &sl);
    check(memcmp(&p, &m->param[m->n_param - 1u], sizeof p) == 0 && sl.r0 == 0.0f,
          "parameters held at last row above the table, zero slope", 0.0);

    (void)soc_ekf_ocv(m, NAN);                     /* must not index outside the table */
    check(1, "ocv(NaN) does not crash", 0.0);

    printf("  sizeof(soc_ekf_t) = %u bytes RAM per estimator, model tables = %u bytes const\n",
           (unsigned)sizeof(soc_ekf_t), (unsigned)sizeof(soc_ekf_model_t));
    return failures == 0 ? 0 : 1;
}

static int run_vector(const char *in_path, const char *out_path)
{
    FILE *in = fopen(in_path, "r"), *out;
    float soc0, q_ah, i_a, v_v;
    soc_ekf_t ekf;
    long n = 0;

    if (in == NULL) { fprintf(stderr, "cannot open %s\n", in_path); return 2; }
    if (fscanf(in, "%f,%f", &soc0, &q_ah) != 2) { fprintf(stderr, "bad header in %s\n", in_path); fclose(in); return 2; }
    out = fopen(out_path, "w");
    if (out == NULL) { fprintf(stderr, "cannot open %s\n", out_path); fclose(in); return 2; }

    soc_ekf_init(&ekf, &SOC_EKF_MODEL_25C, &SOC_EKF_TUNING_25C, soc0, q_ah);
    while (fscanf(in, "%f,%f", &i_a, &v_v) == 2) {
        fprintf(out, "%.9g\n", (double)soc_ekf_step(&ekf, i_a, v_v));
        n++;
    }
    fclose(in);
    fclose(out);
    printf("%s: %ld samples\n", in_path, n);
    return 0;
}

int main(int argc, char **argv)
{
    if (argc == 2 && strcmp(argv[1], "--unit") == 0) { return unit(); }
    if (argc == 3) { return run_vector(argv[1], argv[2]); }
    fprintf(stderr, "usage: %s --unit | <in.csv> <out.csv>\n", argv[0]);
    return 2;
}
