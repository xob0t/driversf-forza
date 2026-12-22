#include "accel.h"

#include <algorithm>
#include <cmath>
#include <cstdlib>
#if defined(__SSE2__) || defined(_M_X64) || (defined(_M_IX86_FP) && _M_IX86_FP >= 2) || defined(__wasm_simd128__)
#include <emmintrin.h>
#define DSFF_PLATES_SSE2 1
#else
#define DSFF_PLATES_SSE2 0
#endif

// Exact bit-for-bit replacement for convert/plates.py:depth_map rasterizer.
// v: (n_tris, 3, 3) float64 view_coords (s, y, d)
// tri_cls, tri_feat: (n_tris,) int8
// depth: (height*width,) float64 initialized to +inf
// cls, feat: (height*width,) int8 initialized to 0
// sec: (height*width,) int32 initialized to -1 (receives winning tri index!)
// wrote: (n_tris,) uint8 initialized to 0 (set to 1 whenever tri i strictly beats depth[cell])
DSFF_API void dsff_plates_depth_map(
    const double* v,
    const int8_t* tri_cls,
    const int8_t* tri_feat,
    int64_t n_tris,
    double s0,
    double y1,
    double px_size,
    int32_t width,
    int32_t height,
    double* depth,
    int8_t* cls_out,
    int8_t* feat_out,
    int32_t* sec_out,
    uint8_t* wrote_out
) {
    const double wd = static_cast<double>(width);
    const double hd = static_cast<double>(height);
    for (int64_t t = 0; t < n_tris; ++t) {
        const double* tv = v + t * 9;
        const double q0 = (tv[0] - s0) / px_size;
        const double r0 = (y1 - tv[1]) / px_size;
        const double v0z = tv[2];
        const double q1 = (tv[3] - s0) / px_size;
        const double r1 = (y1 - tv[4]) / px_size;
        const double v1z = tv[5];
        const double q2 = (tv[6] - s0) / px_size;
        const double r2 = (y1 - tv[7]) / px_size;
        const double v2z = tv[8];

        const double area = (q1 - q0) * (r2 - r0) - (r1 - r0) * (q2 - q0);
        if (std::fabs(area) < 1e-9) continue;

        const double cx0_d = std::max(std::trunc(std::min(std::min(q0, q1), q2)), 0.0);
        const double cx1_d = std::min(std::trunc(std::max(std::max(q0, q1), q2)) + 1.0, wd);
        const double cy0_d = std::max(std::trunc(std::min(std::min(r0, r1), r2)), 0.0);
        const double cy1_d = std::min(std::trunc(std::max(std::max(r0, r1), r2)) + 1.0, hd);
        if (!(cx0_d < cx1_d && cy0_d < cy1_d)) continue;

        const int32_t cx0 = static_cast<int32_t>(cx0_d);
        const int32_t cx1 = static_cast<int32_t>(cx1_d);
        const int32_t cy0 = static_cast<int32_t>(cy0_d);
        const int32_t cy1 = static_cast<int32_t>(cy1_d);
        const int8_t tc = tri_cls[t];
        const int8_t tf = tri_feat[t];
        const int32_t t32 = static_cast<int32_t>(t);
        uint8_t did_write = 0;

        for (int32_t py = cy0; py < cy1; ++py) {
            const double ys = static_cast<double>(py) + 0.5;
            const double r2_ys = r2 - ys;
            const double r1_ys = r1 - ys;
            const double r0_ys = r0 - ys;
            const int64_t row_off = static_cast<int64_t>(py) * width;
            for (int32_t px = cx0; px < cx1; ++px) {
                const double xs = static_cast<double>(px) + 0.5;
                const double w0 = ((q1 - xs) * r2_ys - r1_ys * (q2 - xs)) / area;
                if (!(w0 >= -1e-6)) continue;
                const double w1 = ((q2 - xs) * r0_ys - r2_ys * (q0 - xs)) / area;
                if (!(w1 >= -1e-6)) continue;
                const double w2 = (1.0 - w0) - w1;
                if (!(w2 >= -1e-6)) continue;
                const double d = (w0 * v0z + w1 * v1z) + w2 * v2z;
                const int64_t cell = row_off + px;
                if (d < depth[cell]) {
                    depth[cell] = d;
                    cls_out[cell] = tc;
                    feat_out[cell] = tf;
                    sec_out[cell] = t32;
                    did_write = 1;
                }
            }
        }
        if (did_write) wrote_out[t] = 1;
    }
}

// Exact bit-for-bit replacement for plates.py:rest.
// Grid search for plates.rest: finds (best_ti, best_bi, lo_best, gaps_best) minimizing
// mean(minimum(rel - lo, opening)) + 1e-4 * (abs(tilt) + bend).
// Returns 0 on success, -1 on allocation failure, -2 when top-2 scores are within 1e-12 (fallback to NumPy).
DSFF_API int32_t dsff_plates_rest(
    const double* d,
    const double* y,
    const double* s,
    int64_t n,
    const double* t_vals,
    const double* abs_t,
    int32_t nt,
    const double* b_vals,
    int32_t nb,
    double opening,
    int32_t* best_ti_out,
    int32_t* best_bi_out,
    double* lo_best_out,
    double* gaps_best_out
) {
    if (n <= 0 || nt <= 0 || nb <= 0) return -2;
    const double n_d = static_cast<double>(n);
    double best_score = HUGE_VAL;
    double second_score = HUGE_VAL;
    int32_t best_ti = 0;
    int32_t best_bi = 0;
    double stk_base[512];
    double stk_rel[512];
    double* base = (n <= 512) ? stk_base : static_cast<double*>(std::malloc(static_cast<size_t>(n) * sizeof(double)));
    double* rel = (n <= 512) ? stk_rel : static_cast<double*>(std::malloc(static_cast<size_t>(n) * sizeof(double)));
    if (!base || !rel) {
        if (base != stk_base) std::free(base);
        if (rel != stk_rel) std::free(rel);
        return -1;
    }

#if DSFF_PLATES_SSE2
    const __m128d v_open = _mm_set1_pd(opening);
#endif

    for (int32_t ti = 0; ti < nt; ++ti) {
        const double tv = t_vals[ti];
        const double atv = abs_t[ti];
        int64_t k = 0;
#if DSFF_PLATES_SSE2
        const __m128d v_tv = _mm_set1_pd(tv);
        for (; k + 1 < n; k += 2) {
            const __m128d vd = _mm_loadu_pd(d + k);
            const __m128d vy = _mm_loadu_pd(y + k);
            _mm_storeu_pd(base + k, _mm_sub_pd(vd, _mm_mul_pd(v_tv, vy)));
        }
#endif
        for (; k < n; ++k) {
            base[k] = d[k] - tv * y[k];
        }
        for (int32_t bi = 0; bi < nb; ++bi) {
            const double bv = b_vals[bi];
            double lo = HUGE_VAL;
            int64_t j = 0;
#if DSFF_PLATES_SSE2
            const __m128d v_bv = _mm_set1_pd(bv);
            __m128d v_lo = _mm_set1_pd(HUGE_VAL);
            for (; j + 1 < n; j += 2) {
                const __m128d vb = _mm_loadu_pd(base + j);
                const __m128d vs = _mm_loadu_pd(s + j);
                const __m128d vr = _mm_sub_pd(vb, _mm_mul_pd(v_bv, vs));
                _mm_storeu_pd(rel + j, vr);
                v_lo = _mm_min_pd(v_lo, vr);
            }
            alignas(16) double lo_pair[2];
            _mm_store_pd(lo_pair, v_lo);
            lo = (lo_pair[0] < lo_pair[1]) ? lo_pair[0] : lo_pair[1];
#endif
            for (; j < n; ++j) {
                const double rv = base[j] - bv * s[j];
                rel[j] = rv;
                if (rv < lo) lo = rv;
            }
            double total = 0.0;
            j = 0;
#if DSFF_PLATES_SSE2
            const __m128d v_lo_s = _mm_set1_pd(lo);
            __m128d v_sum0 = _mm_setzero_pd();
            __m128d v_sum1 = _mm_setzero_pd();
            for (; j + 3 < n; j += 4) {
                const __m128d g0 = _mm_min_pd(_mm_sub_pd(_mm_loadu_pd(rel + j), v_lo_s), v_open);
                const __m128d g1 = _mm_min_pd(_mm_sub_pd(_mm_loadu_pd(rel + j + 2), v_lo_s), v_open);
                v_sum0 = _mm_add_pd(v_sum0, g0);
                v_sum1 = _mm_add_pd(v_sum1, g1);
            }
            for (; j + 1 < n; j += 2) {
                const __m128d g0 = _mm_min_pd(_mm_sub_pd(_mm_loadu_pd(rel + j), v_lo_s), v_open);
                v_sum0 = _mm_add_pd(v_sum0, g0);
            }
            alignas(16) double sp[2];
            _mm_store_pd(sp, _mm_add_pd(v_sum0, v_sum1));
            total = sp[0] + sp[1];
#endif
            for (; j < n; ++j) {
                double g = rel[j] - lo;
                if (g > opening) g = opening;
                total += g;
            }
            const double sc = total / n_d + 1e-4 * (atv + bv);
            if (sc < best_score) {
                second_score = best_score;
                best_score = sc;
                best_ti = ti;
                best_bi = bi;
            } else if (sc < second_score) {
                second_score = sc;
            }
        }
    }

    if (second_score - best_score <= 1e-12 * (1.0 + std::fabs(best_score))) {
        if (base != stk_base) std::free(base);
        if (rel != stk_rel) std::free(rel);
        return -2;
    }

    const double tv = t_vals[best_ti];
    const double bv = b_vals[best_bi];
    double lo_best = HUGE_VAL;
    for (int64_t k = 0; k < n; ++k) {
        const double rv = (d[k] - tv * y[k]) - bv * s[k];
        rel[k] = rv;
        if (rv < lo_best) lo_best = rv;
    }
    for (int64_t k = 0; k < n; ++k) {
        double g = rel[k] - lo_best;
        if (g > opening) g = opening;
        gaps_best_out[k] = g;
    }
    *best_ti_out = best_ti;
    *best_bi_out = best_bi;
    *lo_best_out = lo_best;

    if (base != stk_base) std::free(base);
    if (rel != stk_rel) std::free(rel);
    return 0;
}
