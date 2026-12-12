/*
 * soc_ekf.c - see soc_ekf.h. Line-by-line port of sim/estimators.py (EKF v3).
 * float32 throughout: every constant has an f suffix and only the float maths functions are used,
 * so a Cortex-M4F does everything in its single-precision FPU.
 */
#include "soc_ekf.h"

#include <math.h>

/* Cubic Hermite on one segment of width h at local position t in [0, 1]: value and d/dx. */
static void herm(float y0, float y1, float d0, float d1, float h, float t, float *val, float *der)
{
    float t2 = t * t;
    float t3 = t2 * t;
    if (val != 0) {
        *val = (2.0f * t3 - 3.0f * t2 + 1.0f) * y0 + (t3 - 2.0f * t2 + t) * h * d0
             + (-2.0f * t3 + 3.0f * t2) * y1 + (t3 - t2) * h * d1;
    }
    if (der != 0) {
        *der = (6.0f * t2 - 6.0f * t) * (y0 - y1) / h + (3.0f * t2 - 4.0f * t + 1.0f) * d0
             + (3.0f * t2 - 2.0f * t) * d1;
    }
}

/* OCV and its slope; outside 0..1 the curve continues along its end slope. */
static void ocv_val_der(const soc_ekf_model_t *m, float soc, float *val, float *der)
{
    float x;
    int   j;
    if (soc < 0.0f) {
        if (val != 0) { *val = m->ocv[0] + m->ocv_d[0] * soc; }
        if (der != 0) { *der = m->ocv_d[0]; }
        return;
    }
    if (soc > 1.0f) {
        if (val != 0) { *val = m->ocv[SOC_EKF_OCV_POINTS - 1] + m->ocv_d[SOC_EKF_OCV_POINTS - 1] * (soc - 1.0f); }
        if (der != 0) { *der = m->ocv_d[SOC_EKF_OCV_POINTS - 1]; }
        return;
    }
    if (!(soc >= 0.0f)) {                          /* NaN: never index outside the table */
        if (val != 0) { *val = soc; }
        if (der != 0) { *der = soc; }
        return;
    }
    x = soc * 100.0f;
    j = (int)floorf(x);
    if (j > 99) { j = 99; }
    herm(m->ocv[j], m->ocv[j + 1], m->ocv_d[j], m->ocv_d[j + 1], 0.01f, x - (float)j, val, der);
}

float soc_ekf_ocv(const soc_ekf_model_t *m, float soc)
{
    float v;
    ocv_val_der(m, soc, &v, 0);
    return v;
}

float soc_ekf_docv(const soc_ekf_model_t *m, float soc)
{
    float d;
    ocv_val_der(m, soc, 0, &d);
    return d;
}

float soc_ekf_soc_from_ocv(const soc_ekf_model_t *m, float v)
{
    int   j = 0, it;
    float lo, hi;
    if (v <= m->ocv[0])                      { return 0.0f; }
    if (v >= m->ocv[SOC_EKF_OCV_POINTS - 1]) { return 1.0f; }
    while (m->ocv[j + 1] < v) { j++; }
    lo = (float)j / 100.0f;
    hi = (float)(j + 1) / 100.0f;
    for (it = 0; it < 24; it++) {                  /* monotone segment: bisection */
        float mid = 0.5f * (lo + hi);
        if (soc_ekf_ocv(m, mid) < v) { lo = mid; } else { hi = mid; }
    }
    return 0.5f * (lo + hi);
}

void soc_ekf_params(const soc_ekf_model_t *m, float soc, soc_ekf_params_t *p, soc_ekf_params_t *slope)
{
    const float *ps   = m->param_soc;
    unsigned     last = (unsigned)m->n_param - 1u;
    unsigned     j    = 0u, k;
    const float *a, *b, *da, *db;
    float       *pp   = (float *)p;
    float       *pd   = (float *)slope;
    float        h, t;
    const unsigned n_fields = (unsigned)(sizeof(soc_ekf_params_t) / sizeof(float));

    if (!(soc > ps[0]) || soc >= ps[last]) {       /* held outside the table (NaN -> first row) */
        *p = (soc >= ps[last]) ? m->param[last] : m->param[0];
        if (slope != 0) {
            for (k = 0u; k < n_fields; k++) { pd[k] = 0.0f; }
        }
        return;
    }
    while (ps[j + 1u] <= soc) { j++; }
    h  = ps[j + 1u] - ps[j];
    t  = (soc - ps[j]) / h;
    a  = (const float *)&m->param[j];
    b  = (const float *)&m->param[j + 1u];
    da = (const float *)&m->param_d[j];
    db = (const float *)&m->param_d[j + 1u];
    for (k = 0u; k < n_fields; k++) {
        herm(a[k], b[k], da[k], db[k], h, t, &pp[k], (slope != 0) ? &pd[k] : 0);
    }
}

void soc_ekf_init(soc_ekf_t *e, const soc_ekf_model_t *m, const soc_ekf_tuning_t *t, float soc0, float q_ah)
{
    int r, c;
    e->m = m;
    e->t = *t;
    e->q_ah = q_ah;
    e->x[0] = soc0;
    e->x[1] = 0.0f;
    e->x[2] = 0.0f;
    for (r = 0; r < 3; r++) {
        for (c = 0; c < 3; c++) { e->P[r][c] = 0.0f; }
    }
    e->P[0][0] = t->p0_soc;
    e->P[1][1] = t->p0_v;
    e->P[2][2] = t->p0_v;
    e->last_innov = 0.0f;
    e->last_s = 0.0f;
}

float soc_ekf_step(soc_ekf_t *e, float i_a, float v_v)
{
    const soc_ekf_model_t *m = e->m;
    soc_ekf_params_t p, sl;
    float h[3], ph[3], k[3], a[3][3], ap[3][3], f[3], q[3];
    float eta = 0.0f, deta_dibv = 0.0f, y_hat, s, innov, dv, soc_out, a1, a2;
    int r, c, n;

    /* ---- update with the measurement at this sample ---- */
    soc_ekf_params(m, e->x[0], &p, &sl);
    if (m->a_bv != 0.0f) {
        float u = i_a / p.i_bv;
        eta = m->a_bv * asinhf(u);
        deta_dibv = -m->a_bv * (u / p.i_bv) / sqrtf(1.0f + u * u);
    }
    y_hat = soc_ekf_ocv(m, e->x[0]) - p.r0 * i_a - eta - e->x[1] - e->x[2];
    dv = soc_ekf_docv(m, e->x[0]) - i_a * sl.r0 - deta_dibv * sl.i_bv;
    h[0] = dv;
    h[1] = -1.0f;
    h[2] = -1.0f;

    for (r = 0; r < 3; r++) {
        ph[r] = e->P[r][0] * h[0] + e->P[r][1] * h[1] + e->P[r][2] * h[2];      /* P H^T */
    }
    s = h[0] * ph[0] + h[1] * ph[1] + h[2] * ph[2] + e->t.r;
    for (r = 0; r < 3; r++) { k[r] = ph[r] / s; }
    innov = v_v - y_hat;
    for (r = 0; r < 3; r++) { e->x[r] += k[r] * innov; }

    /* Joseph form: P = (I - K H) P (I - K H)^T + K R K^T */
    for (r = 0; r < 3; r++) {
        for (c = 0; c < 3; c++) { a[r][c] = ((r == c) ? 1.0f : 0.0f) - k[r] * h[c]; }
    }
    for (r = 0; r < 3; r++) {
        for (c = 0; c < 3; c++) {
            float acc = 0.0f;
            for (n = 0; n < 3; n++) { acc += a[r][n] * e->P[n][c]; }
            ap[r][c] = acc;
        }
    }
    for (r = 0; r < 3; r++) {
        for (c = 0; c < 3; c++) {
            float acc = 0.0f;
            for (n = 0; n < 3; n++) { acc += ap[r][n] * a[c][n]; }
            e->P[r][c] = acc + k[r] * k[c] * e->t.r;
        }
    }
    soc_out = e->x[0];
    e->last_innov = innov;
    e->last_s = s;

    /* ---- predict to the next sample ---- */
    soc_ekf_params(m, e->x[0], &p, 0);
    a1 = expf(-e->t.dt_s / p.tau1);
    a2 = expf(-e->t.dt_s / p.tau2);
    e->x[0] -= i_a * e->t.dt_s / (3600.0f * e->q_ah);
    e->x[1] = a1 * e->x[1] + p.r1 * (1.0f - a1) * i_a;
    e->x[2] = a2 * e->x[2] + p.r2 * (1.0f - a2) * i_a;
    f[0] = 1.0f; f[1] = a1; f[2] = a2;
    q[0] = e->t.q_soc; q[1] = e->t.q_v; q[2] = e->t.q_v;
    for (r = 0; r < 3; r++) {
        for (c = 0; c < 3; c++) {
            e->P[r][c] = f[r] * e->P[r][c] * f[c] + ((r == c) ? q[r] : 0.0f);
        }
    }
    return soc_out;
}
