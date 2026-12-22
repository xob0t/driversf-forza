#include "accel.h"

#include <algorithm>
#include <cmath>
#include <type_traits>
#include <unordered_map>
#include <unordered_set>
#include <vector>

#if defined(__SSE2__) || defined(_M_X64) || (defined(_M_IX86_FP) && _M_IX86_FP >= 2) || defined(__wasm_simd128__)
#include <emmintrin.h>
#define DSFF_HAS_SSE2 1
#else
#define DSFF_HAS_SSE2 0
#endif

// 1. Exact Loop-Blinn curve triangle rasterization into cov (ch, cw) float32.
static void dash_curves_raster_impl(
    float* cov,
    int32_t ch,
    int32_t cw,
    const double* pts_c,
    const double* uv_c,
    int64_t n_tris,
    int32_t sign
) {
    for (int64_t t = 0; t < n_tris; ++t) {
        const double* p = pts_c + t * 6;
        const double ax = p[0], ay = p[1];
        const double bx = p[2], by = p[3];
        const double cx = p[4], cy = p[5];
        const double d = (by - cy) * (ax - cx) + (cx - bx) * (ay - cy);
        if (!(std::fabs(d) >= 1e-9)) continue;

        const double min_x = std::min(std::min(ax, bx), cx);
        const double max_x = std::max(std::max(ax, bx), cx);
        const double min_y = std::min(std::min(ay, by), cy);
        const double max_y = std::max(std::max(ay, by), cy);

        const int32_t x0 = std::max<int32_t>(0, static_cast<int32_t>(std::floor(min_x)));
        const int32_t y0 = std::max<int32_t>(0, static_cast<int32_t>(std::floor(min_y)));
        const int32_t x1 = std::min<int32_t>(cw, static_cast<int32_t>(std::ceil(max_x)) + 1);
        const int32_t y1 = std::min<int32_t>(ch, static_cast<int32_t>(std::ceil(max_y)) + 1);
        if (x1 <= x0 || y1 <= y0) continue;

        const double* uv = uv_c + t * 6;
        const double u0 = uv[0], v0 = uv[1];
        const double u1 = uv[2], v1 = uv[3];
        const double u2 = uv[4], v2 = uv[5];
        const double by_cy = by - cy;
        const double cx_bx = cx - bx;
        const double cy_ay = cy - ay;
        const double ax_cx = ax - cx;

        for (int32_t y = y0; y < y1; ++y) {
            const double gy = static_cast<double>(y) + 0.5;
            const double gy_cy = gy - cy;
            const double term1_y = cx_bx * gy_cy;
            const double term2_y = ax_cx * gy_cy;
            float* row = cov + static_cast<int64_t>(y) * cw;
            for (int32_t x = x0; x < x1; ++x) {
                const double gx = static_cast<double>(x) + 0.5;
                const double gx_cx = gx - cx;
                const double l1 = (by_cy * gx_cx + term1_y) / d;
                if (!(l1 >= 0.0)) continue;
                const double l2 = (cy_ay * gx_cx + term2_y) / d;
                if (!(l2 >= 0.0)) continue;
                const double l3 = (1.0 - l1) - l2;
                if (!(l3 >= 0.0)) continue;
                const double u = (l1 * u0 + l2 * u1) + l3 * u2;
                const double v = (l1 * v0 + l2 * v1) + l3 * v2;
                const double f = u * u - v;
                if (sign > 0 ? (f <= 0.0) : (f >= 0.0)) {
                    row[x] = 1.0f;
                }
            }
        }
    }
}

DSFF_API void dsff_dash_curves_raster(
    float* cov,
    int32_t ch,
    int32_t cw,
    const double* pts_c,
    const double* uv_c,
    int64_t n_tris
) {
    dash_curves_raster_impl(cov, ch, cw, pts_c, uv_c, n_tris, 1);
}

DSFF_API void dsff_dash_curves_raster_signed(
    float* cov,
    int32_t ch,
    int32_t cw,
    const double* pts_c,
    const double* uv_c,
    int64_t n_tris,
    int32_t sign
) {
    dash_curves_raster_impl(cov, ch, cw, pts_c, uv_c, n_tris, sign);
}

// 2. Exact deduplicated mesh fragment rasterizer (last triangle wins per pixel, row-major pixel order).
// Matches _dedup_mesh_fragments (argsort(flat, kind='stable') keeping last per pixel).
DSFF_API int64_t dsff_dash_mesh_dedup(
    const int64_t* tri_arr,
    int64_t n_tris,
    const double* px,
    const double* py,
    const double* uv,
    int32_t need_uv,
    int32_t mx0,
    int32_t my0,
    int32_t mx1,
    int32_t my1,
    int32_t** ly_out,
    int32_t** lx_out,
    double** u_out,
    double** v_out
) {
    const int32_t mw = mx1 - mx0;
    const int32_t mh = my1 - my0;
    if (mw <= 0 || mh <= 0 || n_tris <= 0) {
        *ly_out = nullptr;
        *lx_out = nullptr;
        *u_out = nullptr;
        *v_out = nullptr;
        return 0;
    }
    const int64_t grid_n = static_cast<int64_t>(mw) * mh;
    uint8_t* hit = static_cast<uint8_t*>(std::calloc(static_cast<size_t>(grid_n), 1));
    if (!hit) return -1;
    double* u_grid = nullptr;
    double* v_grid = nullptr;
    if (need_uv) {
        u_grid = static_cast<double*>(std::malloc(static_cast<size_t>(grid_n) * sizeof(double)));
        v_grid = static_cast<double*>(std::malloc(static_cast<size_t>(grid_n) * sizeof(double)));
        if (!u_grid || !v_grid) {
            std::free(hit);
            std::free(u_grid);
            std::free(v_grid);
            return -1;
        }
    }

    for (int64_t t = 0; t < n_tris; ++t) {
        const int64_t i0 = tri_arr[t * 3 + 0];
        const int64_t i1 = tri_arr[t * 3 + 1];
        const int64_t i2 = tri_arr[t * 3 + 2];
        const double ax = px[i0], ay = py[i0];
        const double bx = px[i1], by = py[i1];
        const double cx = px[i2], cy = py[i2];
        const double dd = (by - cy) * (ax - cx) + (cx - bx) * (ay - cy);
        if (!(std::fabs(dd) >= 1e-9)) continue;

        const int32_t x0 = std::max<int32_t>(mx0, static_cast<int32_t>(std::floor(std::min(std::min(ax, bx), cx))));
        const int32_t y0 = std::max<int32_t>(my0, static_cast<int32_t>(std::floor(std::min(std::min(ay, by), cy))));
        const int32_t x1 = std::min<int32_t>(mx1, static_cast<int32_t>(std::ceil(std::max(std::max(ax, bx), cx))) + 1);
        const int32_t y1 = std::min<int32_t>(my1, static_cast<int32_t>(std::ceil(std::max(std::max(ay, by), cy))) + 1);
        if (x1 <= x0 || y1 <= y0) continue;

        const double inv_dd = 1.0 / dd;
        const double by_cy = by - cy;
        const double cx_bx = cx - bx;
        const double cy_ay = cy - ay;
        const double ax_cx = ax - cx;
        const double u0 = need_uv ? uv[i0 * 2 + 0] : 0.0, v0 = need_uv ? uv[i0 * 2 + 1] : 0.0;
        const double u1 = need_uv ? uv[i1 * 2 + 0] : 0.0, v1 = need_uv ? uv[i1 * 2 + 1] : 0.0;
        const double u2 = need_uv ? uv[i2 * 2 + 0] : 0.0, v2 = need_uv ? uv[i2 * 2 + 1] : 0.0;

        for (int32_t y = y0; y < y1; ++y) {
            const double gy = static_cast<double>(y) + 0.5;
            const double gy_cy = gy - cy;
            const double t1y = cx_bx * gy_cy;
            const double t2y = ax_cx * gy_cy;
            const int64_t row_off = static_cast<int64_t>(y - my0) * mw;
            for (int32_t x = x0; x < x1; ++x) {
                const double gx = static_cast<double>(x) + 0.5;
                const double gx_cx = gx - cx;
                const double l1 = (by_cy * gx_cx + t1y) * inv_dd;
                if (!(l1 >= 0.0)) continue;
                const double l2 = (cy_ay * gx_cx + t2y) * inv_dd;
                if (!(l2 >= 0.0)) continue;
                const double l3 = (1.0 - l1) - l2;
                if (!(l3 >= 0.0)) continue;
                const int64_t idx = row_off + (x - mx0);
                hit[idx] = 1;
                if (need_uv) {
                    u_grid[idx] = (l1 * u0 + l2 * u1) + l3 * u2;
                    v_grid[idx] = (l1 * v0 + l2 * v1) + l3 * v2;
                }
            }
        }
    }

    int64_t count = 0;
    for (int64_t i = 0; i < grid_n; ++i) count += hit[i];
    if (count == 0) {
        std::free(hit);
        std::free(u_grid);
        std::free(v_grid);
        *ly_out = nullptr;
        *lx_out = nullptr;
        *u_out = nullptr;
        *v_out = nullptr;
        return 0;
    }

    int32_t* ly = static_cast<int32_t*>(std::malloc(static_cast<size_t>(count) * sizeof(int32_t)));
    int32_t* lx = static_cast<int32_t*>(std::malloc(static_cast<size_t>(count) * sizeof(int32_t)));
    double* uo = need_uv ? static_cast<double*>(std::malloc(static_cast<size_t>(count) * sizeof(double))) : nullptr;
    double* vo = need_uv ? static_cast<double*>(std::malloc(static_cast<size_t>(count) * sizeof(double))) : nullptr;
    if (!ly || !lx || (need_uv && (!uo || !vo))) {
        std::free(hit);
        std::free(u_grid);
        std::free(v_grid);
        std::free(ly);
        std::free(lx);
        std::free(uo);
        std::free(vo);
        return -1;
    }

    int64_t out_i = 0;
    for (int32_t y = 0; y < mh; ++y) {
        const int64_t row_off = static_cast<int64_t>(y) * mw;
        for (int32_t x = 0; x < mw; ++x) {
            const int64_t idx = row_off + x;
            if (hit[idx]) {
                ly[out_i] = y;
                lx[out_i] = x;
                if (need_uv) {
                    uo[out_i] = u_grid[idx];
                    vo[out_i] = v_grid[idx];
                }
                ++out_i;
            }
        }
    }

    std::free(hit);
    std::free(u_grid);
    std::free(v_grid);
    *ly_out = ly;
    *lx_out = lx;
    *u_out = uo;
    *v_out = vo;
    return count;
}

// 3. Exact bilinear sampling of float32 tex (h, w, ch) at float64 (u, v) -> float64 (n, ch).
// Matches dash_scene.sample_bilinear bit-for-bit.
DSFF_API void dsff_dash_sample_bilinear_f64(
    const float* tex,
    int32_t h,
    int32_t w,
    int32_t ch,
    const double* u,
    const double* v,
    int64_t n,
    double* out
) {
    const double wd = static_cast<double>(w);
    const double hd = static_cast<double>(h);
    const int32_t wm1 = w - 1;
    const int32_t hm1 = h - 1;
    for (int64_t i = 0; i < n; ++i) {
        double uc = u[i];
        uc = uc < 0.0 ? 0.0 : (uc > 1.0 ? 1.0 : uc);
        double vc = v[i];
        vc = vc < 0.0 ? 0.0 : (vc > 1.0 ? 1.0 : vc);
        const double x = uc * wd - 0.5;
        const double y = vc * hd - 0.5;
        const double xf = std::floor(x);
        const double yf = std::floor(y);
        const double fx = x - xf;
        const double fy = y - yf;
        const double gx = 1.0 - fx;
        const double gy = 1.0 - fy;
        int32_t xi = static_cast<int32_t>(xf);
        int32_t yi = static_cast<int32_t>(yf);
        const int32_t x0 = xi < 0 ? 0 : (xi > wm1 ? wm1 : xi);
        const int32_t x1 = (xi + 1) < 0 ? 0 : ((xi + 1) > wm1 ? wm1 : (xi + 1));
        const int32_t y0 = yi < 0 ? 0 : (yi > hm1 ? hm1 : yi);
        const int32_t y1 = (yi + 1) < 0 ? 0 : ((yi + 1) > hm1 ? hm1 : (yi + 1));
        const float* p00 = tex + (static_cast<int64_t>(y0) * w + x0) * ch;
        const float* p01 = tex + (static_cast<int64_t>(y0) * w + x1) * ch;
        const float* p10 = tex + (static_cast<int64_t>(y1) * w + x0) * ch;
        const float* p11 = tex + (static_cast<int64_t>(y1) * w + x1) * ch;
        double* dst = out + i * ch;
        for (int32_t c = 0; c < ch; ++c) {
            double acc = (static_cast<double>(p00[c]) * gx) * gy;
            acc += (static_cast<double>(p01[c]) * fx) * gy;
            acc += (static_cast<double>(p10[c]) * gx) * fy;
            acc += (static_cast<double>(p11[c]) * fx) * fy;
            dst[c] = acc;
        }
    }
}

// 4. Exact float32 (u, v) -> float64 (n, ch) bilinear sampling.
// Matches dash_scene.sample_bilinear(tex, u_f32, v_f32): x is float32, xi is int64,
// so fx = x - xi promotes to float64 and output is float64.
DSFF_API void dsff_dash_sample_bilinear_f32(
    const float* tex,
    int32_t h,
    int32_t w,
    int32_t ch,
    const float* u,
    const float* v,
    int64_t n,
    double* out
) {
    const float wf = static_cast<float>(w);
    const float hf = static_cast<float>(h);
    const int32_t wm1 = w - 1;
    const int32_t hm1 = h - 1;
    for (int64_t i = 0; i < n; ++i) {
        float uc = u[i];
        uc = uc < 0.0f ? 0.0f : (uc > 1.0f ? 1.0f : uc);
        float vc = v[i];
        vc = vc < 0.0f ? 0.0f : (vc > 1.0f ? 1.0f : vc);
        const float x = uc * wf - 0.5f;
        const float y = vc * hf - 0.5f;
        const int32_t xi = static_cast<int32_t>(std::floor(x));
        const int32_t yi = static_cast<int32_t>(std::floor(y));
        const double fx = static_cast<double>(x) - static_cast<double>(xi);
        const double fy = static_cast<double>(y) - static_cast<double>(yi);
        const double gx = 1.0 - fx;
        const double gy = 1.0 - fy;
        const int32_t x0 = xi < 0 ? 0 : (xi > wm1 ? wm1 : xi);
        const int32_t x1 = (xi + 1) < 0 ? 0 : ((xi + 1) > wm1 ? wm1 : (xi + 1));
        const int32_t y0 = yi < 0 ? 0 : (yi > hm1 ? hm1 : yi);
        const int32_t y1 = (yi + 1) < 0 ? 0 : ((yi + 1) > hm1 ? hm1 : (yi + 1));
        const float* p00 = tex + (static_cast<int64_t>(y0) * w + x0) * ch;
        const float* p01 = tex + (static_cast<int64_t>(y0) * w + x1) * ch;
        const float* p10 = tex + (static_cast<int64_t>(y1) * w + x0) * ch;
        const float* p11 = tex + (static_cast<int64_t>(y1) * w + x1) * ch;
        double* dst = out + i * ch;
        for (int32_t c = 0; c < ch; ++c) {
            double acc = (static_cast<double>(p00[c]) * gx) * gy;
            acc += (static_cast<double>(p01[c]) * fx) * gy;
            acc += (static_cast<double>(p10[c]) * gx) * fy;
            acc += (static_cast<double>(p11[c]) * fx) * fy;
            dst[c] = acc;
        }
    }
}

// 5. Fused float32 Porter-Duff source-over blend into strided canvas buffers.
DSFF_API void dsff_dash_blend(
    float* dst_rgb,
    float* dst_alpha,
    int64_t dst_row_stride_px,
    const float* src_rgb,
    int64_t src_rgb_row_stride_px,
    const float* src_a,
    int64_t src_a_row_stride_px,
    int32_t h,
    int32_t w,
    int32_t premul
) {
#if DSFF_HAS_SSE2
    const __m128 vone = _mm_set1_ps(1.0f);
    const __m128 vzero = _mm_setzero_ps();
#endif
    for (int32_t y = 0; y < h; ++y) {
        float* dr = dst_rgb + static_cast<int64_t>(y) * dst_row_stride_px * 3;
        float* da = dst_alpha ? (dst_alpha + static_cast<int64_t>(y) * dst_row_stride_px) : nullptr;
        const float* sr = src_rgb + static_cast<int64_t>(y) * src_rgb_row_stride_px * 3;
        const float* sa = src_a + static_cast<int64_t>(y) * src_a_row_stride_px;
        int32_t x = 0;
        if (premul) {
#if DSFF_HAS_SSE2
            for (; x + 4 <= w; x += 4) {
                const __m128 va = _mm_loadu_ps(sa + x);
                const int64_t x3 = static_cast<int64_t>(x) * 3;
                if (_mm_movemask_ps(_mm_cmpeq_ps(va, vzero)) == 0xF) {
                    const __m128 s0 = _mm_loadu_ps(sr + x3 + 0);
                    const __m128 s1 = _mm_loadu_ps(sr + x3 + 4);
                    const __m128 s2 = _mm_loadu_ps(sr + x3 + 8);
                    const __m128 sz = _mm_and_ps(
                        _mm_and_ps(_mm_cmpeq_ps(s0, vzero), _mm_cmpeq_ps(s1, vzero)),
                        _mm_cmpeq_ps(s2, vzero)
                    );
                    if (_mm_movemask_ps(sz) == 0xF) continue;
                }
                const __m128 vinv = _mm_sub_ps(vone, va);
                const __m128 i0 = _mm_shuffle_ps(vinv, vinv, _MM_SHUFFLE(1, 0, 0, 0));
                const __m128 i1 = _mm_shuffle_ps(vinv, vinv, _MM_SHUFFLE(2, 2, 1, 1));
                const __m128 i2 = _mm_shuffle_ps(vinv, vinv, _MM_SHUFFLE(3, 3, 3, 2));
                _mm_storeu_ps(dr + x3 + 0, _mm_add_ps(_mm_mul_ps(_mm_loadu_ps(dr + x3 + 0), i0), _mm_loadu_ps(sr + x3 + 0)));
                _mm_storeu_ps(dr + x3 + 4, _mm_add_ps(_mm_mul_ps(_mm_loadu_ps(dr + x3 + 4), i1), _mm_loadu_ps(sr + x3 + 4)));
                _mm_storeu_ps(dr + x3 + 8, _mm_add_ps(_mm_mul_ps(_mm_loadu_ps(dr + x3 + 8), i2), _mm_loadu_ps(sr + x3 + 8)));
                if (da) {
                    _mm_storeu_ps(da + x, _mm_add_ps(_mm_mul_ps(_mm_loadu_ps(da + x), vinv), va));
                }
            }
#endif
            for (; x < w; ++x) {
                const float a = sa[x];
                const int64_t x3 = static_cast<int64_t>(x) * 3;
                if (a == 0.0f && sr[x3 + 0] == 0.0f && sr[x3 + 1] == 0.0f && sr[x3 + 2] == 0.0f) continue;
                const float inv = 1.0f - a;
                dr[x3 + 0] = dr[x3 + 0] * inv + sr[x3 + 0];
                dr[x3 + 1] = dr[x3 + 1] * inv + sr[x3 + 1];
                dr[x3 + 2] = dr[x3 + 2] * inv + sr[x3 + 2];
                if (da) da[x] = da[x] * inv + a;
            }
        } else {
#if DSFF_HAS_SSE2
            for (; x + 4 <= w; x += 4) {
                const __m128 va = _mm_loadu_ps(sa + x);
                if (_mm_movemask_ps(_mm_cmpeq_ps(va, vzero)) == 0xF) continue;
                const __m128 vinv = _mm_sub_ps(vone, va);
                const __m128 i0 = _mm_shuffle_ps(vinv, vinv, _MM_SHUFFLE(1, 0, 0, 0));
                const __m128 i1 = _mm_shuffle_ps(vinv, vinv, _MM_SHUFFLE(2, 2, 1, 1));
                const __m128 i2 = _mm_shuffle_ps(vinv, vinv, _MM_SHUFFLE(3, 3, 3, 2));
                const __m128 a0 = _mm_shuffle_ps(va, va, _MM_SHUFFLE(1, 0, 0, 0));
                const __m128 a1 = _mm_shuffle_ps(va, va, _MM_SHUFFLE(2, 2, 1, 1));
                const __m128 a2 = _mm_shuffle_ps(va, va, _MM_SHUFFLE(3, 3, 3, 2));
                const int64_t x3 = static_cast<int64_t>(x) * 3;
                _mm_storeu_ps(
                    dr + x3 + 0,
                    _mm_add_ps(_mm_mul_ps(_mm_loadu_ps(dr + x3 + 0), i0), _mm_mul_ps(_mm_loadu_ps(sr + x3 + 0), a0))
                );
                _mm_storeu_ps(
                    dr + x3 + 4,
                    _mm_add_ps(_mm_mul_ps(_mm_loadu_ps(dr + x3 + 4), i1), _mm_mul_ps(_mm_loadu_ps(sr + x3 + 4), a1))
                );
                _mm_storeu_ps(
                    dr + x3 + 8,
                    _mm_add_ps(_mm_mul_ps(_mm_loadu_ps(dr + x3 + 8), i2), _mm_mul_ps(_mm_loadu_ps(sr + x3 + 8), a2))
                );
                if (da) {
                    _mm_storeu_ps(da + x, _mm_add_ps(_mm_mul_ps(_mm_loadu_ps(da + x), vinv), va));
                }
            }
#endif
            for (; x < w; ++x) {
                const float a = sa[x];
                const float inv = 1.0f - a;
                const int64_t x3 = static_cast<int64_t>(x) * 3;
                dr[x3 + 0] = dr[x3 + 0] * inv + sr[x3 + 0] * a;
                dr[x3 + 1] = dr[x3 + 1] * inv + sr[x3 + 1] * a;
                dr[x3 + 2] = dr[x3 + 2] * inv + sr[x3 + 2] * a;
                if (da) da[x] = da[x] * inv + a;
            }
        }
    }
}

// Helper: exact left-to-right float32 vertical 1D convolution of 1..4 rows simultaneously.
// Preserves bit-identical sum order t = 0..m-1 for each row while loading each p0 row once
// and holding all 4 row accumulators in SSE2 registers (zero mid[] RMW traffic).
static void dash_blur_vert_4rows(
    const float* p0,
    int64_t row_elems,
    const float* k,
    int32_t m,
    int32_t y0,
    int32_t n_rows,  // 1..4
    float* mid0,
    float* mid1,
    float* mid2,
    float* mid3
) {
    float* mids[4] = {mid0, mid1, mid2, mid3};
    int64_t e = 0;
#if DSFF_HAS_SSE2
    const __m128 vzero = _mm_setzero_ps();
    if (n_rows == 4 && m >= 4) {
        const float* base = p0 + static_cast<int64_t>(y0) * row_elems;
        for (; e + 4 <= row_elems; e += 4) {
            __m128 a0 = vzero, a1 = vzero, a2 = vzero, a3 = vzero;
            const float* src = base + e;
            {
                const __m128 v = _mm_loadu_ps(src);
                a0 = _mm_add_ps(a0, _mm_mul_ps(v, _mm_set1_ps(k[0])));
                src += row_elems;
            }
            {
                const __m128 v = _mm_loadu_ps(src);
                a0 = _mm_add_ps(a0, _mm_mul_ps(v, _mm_set1_ps(k[1])));
                a1 = _mm_add_ps(a1, _mm_mul_ps(v, _mm_set1_ps(k[0])));
                src += row_elems;
            }
            {
                const __m128 v = _mm_loadu_ps(src);
                a0 = _mm_add_ps(a0, _mm_mul_ps(v, _mm_set1_ps(k[2])));
                a1 = _mm_add_ps(a1, _mm_mul_ps(v, _mm_set1_ps(k[1])));
                a2 = _mm_add_ps(a2, _mm_mul_ps(v, _mm_set1_ps(k[0])));
                src += row_elems;
            }
            for (int32_t s = 3; s < m; ++s) {
                const __m128 v = _mm_loadu_ps(src);
                a0 = _mm_add_ps(a0, _mm_mul_ps(v, _mm_set1_ps(k[s])));
                a1 = _mm_add_ps(a1, _mm_mul_ps(v, _mm_set1_ps(k[s - 1])));
                a2 = _mm_add_ps(a2, _mm_mul_ps(v, _mm_set1_ps(k[s - 2])));
                a3 = _mm_add_ps(a3, _mm_mul_ps(v, _mm_set1_ps(k[s - 3])));
                src += row_elems;
            }
            {
                const __m128 v = _mm_loadu_ps(src);
                a1 = _mm_add_ps(a1, _mm_mul_ps(v, _mm_set1_ps(k[m - 1])));
                a2 = _mm_add_ps(a2, _mm_mul_ps(v, _mm_set1_ps(k[m - 2])));
                a3 = _mm_add_ps(a3, _mm_mul_ps(v, _mm_set1_ps(k[m - 3])));
                src += row_elems;
            }
            {
                const __m128 v = _mm_loadu_ps(src);
                a2 = _mm_add_ps(a2, _mm_mul_ps(v, _mm_set1_ps(k[m - 1])));
                a3 = _mm_add_ps(a3, _mm_mul_ps(v, _mm_set1_ps(k[m - 2])));
                src += row_elems;
            }
            {
                const __m128 v = _mm_loadu_ps(src);
                a3 = _mm_add_ps(a3, _mm_mul_ps(v, _mm_set1_ps(k[m - 1])));
            }
            _mm_storeu_ps(mid0 + e, a0);
            _mm_storeu_ps(mid1 + e, a1);
            _mm_storeu_ps(mid2 + e, a2);
            _mm_storeu_ps(mid3 + e, a3);
        }
    } else {
        for (; e + 4 <= row_elems; e += 4) {
            for (int32_t r = 0; r < n_rows; ++r) {
                __m128 acc = vzero;
                const float* src = p0 + static_cast<int64_t>(y0 + r) * row_elems + e;
                for (int32_t t = 0; t < m; ++t) {
                    acc = _mm_add_ps(acc, _mm_mul_ps(_mm_loadu_ps(src), _mm_set1_ps(k[t])));
                    src += row_elems;
                }
                _mm_storeu_ps(mids[r] + e, acc);
            }
        }
    }
#endif
    for (; e < row_elems; ++e) {
        for (int32_t r = 0; r < n_rows; ++r) {
            float acc = 0.0f;
            const float* src = p0 + static_cast<int64_t>(y0 + r) * row_elems + e;
            for (int32_t t = 0; t < m; ++t) {
                acc += (*src) * k[t];
                src += row_elems;
            }
            mids[r][e] = acc;
        }
    }
}

// 6. Exact separable 1D Gaussian blur matching digital_dash._blur left-to-right float32 sum order.
// p0: (ph, iw, c1) float32 where c1 = c + 1; k: (m,) float32; out: (oh, ow, c) float32.
DSFF_API int32_t dsff_dash_blur(
    const float* p0,
    int32_t iw,
    int32_t c,
    const float* k,
    int32_t m,
    int32_t left_pad,
    int32_t right_pad,
    int32_t oh,
    int32_t ow,
    float* out
) {
    const int32_t c1 = c + 1;
    const int32_t p1w = left_pad + iw + right_pad;
    const int64_t p1_elems = static_cast<int64_t>(p1w) * c1;
    const int64_t row_elems = static_cast<int64_t>(iw) * c1;
    const int64_t out_row_elems = static_cast<int64_t>(ow) * c1;
    const int64_t left_elems = static_cast<int64_t>(left_pad) * c1;
    const int64_t right_elems = static_cast<int64_t>(right_pad) * c1;
    float* row_tmp = static_cast<float*>(std::malloc(static_cast<size_t>(p1_elems) * 4 * sizeof(float)));
    const bool fused_horiz = (c == 3 || c == 1);
    float* acc_row = fused_horiz
        ? nullptr
        : static_cast<float*>(std::malloc(static_cast<size_t>(out_row_elems) * sizeof(float)));
    if (!row_tmp || (!fused_horiz && !acc_row)) {
        std::free(row_tmp);
        std::free(acc_row);
        return -1;
    }

    for (int32_t r = 0; r < 4; ++r) {
        float* rt = row_tmp + r * p1_elems;
        if (left_elems) std::memset(rt, 0, static_cast<size_t>(left_elems) * sizeof(float));
        if (right_elems) std::memset(rt + left_elems + row_elems, 0, static_cast<size_t>(right_elems) * sizeof(float));
    }

    for (int32_t y0 = 0; y0 < oh; y0 += 4) {
        const int32_t n_rows = (y0 + 4 <= oh) ? 4 : (oh - y0);
        dash_blur_vert_4rows(
            p0,
            row_elems,
            k,
            m,
            y0,
            n_rows,
            row_tmp + 0 * p1_elems + left_elems,
            row_tmp + 1 * p1_elems + left_elems,
            row_tmp + 2 * p1_elems + left_elems,
            row_tmp + 3 * p1_elems + left_elems
        );

#if DSFF_HAS_SSE2
        const __m128 vzero = _mm_setzero_ps();
        const __m128 veps = _mm_set1_ps(1e-6f);
#endif
        for (int32_t r = 0; r < n_rows; ++r) {
            const float* rt = row_tmp + r * p1_elems;
            float* dst_row = out + static_cast<int64_t>(y0 + r) * ow * c;
            if (c == 3) {
                int32_t x = 0;
#if DSFF_HAS_SSE2
                for (; x + 4 <= ow; x += 4) {
                    __m128 a0 = vzero, a1 = vzero, a2 = vzero, a3 = vzero;
                    const float* src = rt + static_cast<int64_t>(x) * 4;
                    for (int32_t t = 0; t < m; ++t) {
                        const __m128 vk = _mm_set1_ps(k[t]);
                        a0 = _mm_add_ps(a0, _mm_mul_ps(_mm_loadu_ps(src + 0), vk));
                        a1 = _mm_add_ps(a1, _mm_mul_ps(_mm_loadu_ps(src + 4), vk));
                        a2 = _mm_add_ps(a2, _mm_mul_ps(_mm_loadu_ps(src + 8), vk));
                        a3 = _mm_add_ps(a3, _mm_mul_ps(_mm_loadu_ps(src + 12), vk));
                        src += 4;
                    }
                    const __m128 d0 = _mm_max_ps(_mm_shuffle_ps(a0, a0, _MM_SHUFFLE(3, 3, 3, 3)), veps);
                    const __m128 d1 = _mm_max_ps(_mm_shuffle_ps(a1, a1, _MM_SHUFFLE(3, 3, 3, 3)), veps);
                    const __m128 d2 = _mm_max_ps(_mm_shuffle_ps(a2, a2, _MM_SHUFFLE(3, 3, 3, 3)), veps);
                    const __m128 d3 = _mm_max_ps(_mm_shuffle_ps(a3, a3, _MM_SHUFFLE(3, 3, 3, 3)), veps);
                    alignas(16) float r0[4], r1[4], r2[4], r3[4];
                    _mm_store_ps(r0, _mm_div_ps(a0, d0));
                    _mm_store_ps(r1, _mm_div_ps(a1, d1));
                    _mm_store_ps(r2, _mm_div_ps(a2, d2));
                    _mm_store_ps(r3, _mm_div_ps(a3, d3));
                    float* d = dst_row + static_cast<int64_t>(x) * 3;
                    d[0] = r0[0]; d[1] = r0[1]; d[2] = r0[2];
                    d[3] = r1[0]; d[4] = r1[1]; d[5] = r1[2];
                    d[6] = r2[0]; d[7] = r2[1]; d[8] = r2[2];
                    d[9] = r3[0]; d[10] = r3[1]; d[11] = r3[2];
                }
#endif
                for (; x < ow; ++x) {
                    float a0 = 0.0f, a1 = 0.0f, a2 = 0.0f, a3 = 0.0f;
                    const float* src = rt + static_cast<int64_t>(x) * 4;
                    for (int32_t t = 0; t < m; ++t) {
                        const float kt = k[t];
                        a0 += src[0] * kt;
                        a1 += src[1] * kt;
                        a2 += src[2] * kt;
                        a3 += src[3] * kt;
                        src += 4;
                    }
                    const float denom = a3 > 1e-6f ? a3 : 1e-6f;
                    float* d = dst_row + static_cast<int64_t>(x) * 3;
                    d[0] = a0 / denom;
                    d[1] = a1 / denom;
                    d[2] = a2 / denom;
                }
            } else if (c == 1) {
                int32_t x = 0;
#if DSFF_HAS_SSE2
                for (; x + 8 <= ow; x += 8) {
                    __m128 a0 = vzero, a1 = vzero, a2 = vzero, a3 = vzero;
                    const float* src = rt + static_cast<int64_t>(x) * 2;
                    for (int32_t t = 0; t < m; ++t) {
                        const __m128 vk = _mm_set1_ps(k[t]);
                        a0 = _mm_add_ps(a0, _mm_mul_ps(_mm_loadu_ps(src + 0), vk));
                        a1 = _mm_add_ps(a1, _mm_mul_ps(_mm_loadu_ps(src + 4), vk));
                        a2 = _mm_add_ps(a2, _mm_mul_ps(_mm_loadu_ps(src + 8), vk));
                        a3 = _mm_add_ps(a3, _mm_mul_ps(_mm_loadu_ps(src + 12), vk));
                        src += 2;
                    }
                    const __m128 num0 = _mm_shuffle_ps(a0, a1, _MM_SHUFFLE(2, 0, 2, 0));
                    const __m128 den0 = _mm_max_ps(_mm_shuffle_ps(a0, a1, _MM_SHUFFLE(3, 1, 3, 1)), veps);
                    const __m128 num1 = _mm_shuffle_ps(a2, a3, _MM_SHUFFLE(2, 0, 2, 0));
                    const __m128 den1 = _mm_max_ps(_mm_shuffle_ps(a2, a3, _MM_SHUFFLE(3, 1, 3, 1)), veps);
                    _mm_storeu_ps(dst_row + x + 0, _mm_div_ps(num0, den0));
                    _mm_storeu_ps(dst_row + x + 4, _mm_div_ps(num1, den1));
                }
                for (; x + 2 <= ow; x += 2) {
                    __m128 a0 = vzero;
                    const float* src = rt + static_cast<int64_t>(x) * 2;
                    for (int32_t t = 0; t < m; ++t) {
                        a0 = _mm_add_ps(a0, _mm_mul_ps(_mm_loadu_ps(src), _mm_set1_ps(k[t])));
                        src += 2;
                    }
                    alignas(16) float v[4];
                    _mm_store_ps(v, a0);
                    dst_row[x + 0] = v[0] / (v[1] > 1e-6f ? v[1] : 1e-6f);
                    dst_row[x + 1] = v[2] / (v[3] > 1e-6f ? v[3] : 1e-6f);
                }
#endif
                for (; x < ow; ++x) {
                    float a0 = 0.0f, a1 = 0.0f;
                    const float* src = rt + static_cast<int64_t>(x) * 2;
                    for (int32_t t = 0; t < m; ++t) {
                        const float kt = k[t];
                        a0 += src[0] * kt;
                        a1 += src[1] * kt;
                        src += 2;
                    }
                    dst_row[x] = a0 / (a1 > 1e-6f ? a1 : 1e-6f);
                }
            } else {
                int64_t oe = 0;
#if DSFF_HAS_SSE2
                for (; oe + 16 <= out_row_elems; oe += 16) {
                    __m128 a0 = vzero, a1 = vzero, a2 = vzero, a3 = vzero;
                    const float* src = rt + oe;
                    for (int32_t t = 0; t < m; ++t) {
                        const __m128 vk = _mm_set1_ps(k[t]);
                        a0 = _mm_add_ps(a0, _mm_mul_ps(_mm_loadu_ps(src + 0), vk));
                        a1 = _mm_add_ps(a1, _mm_mul_ps(_mm_loadu_ps(src + 4), vk));
                        a2 = _mm_add_ps(a2, _mm_mul_ps(_mm_loadu_ps(src + 8), vk));
                        a3 = _mm_add_ps(a3, _mm_mul_ps(_mm_loadu_ps(src + 12), vk));
                        src += c1;
                    }
                    _mm_storeu_ps(acc_row + oe + 0, a0);
                    _mm_storeu_ps(acc_row + oe + 4, a1);
                    _mm_storeu_ps(acc_row + oe + 8, a2);
                    _mm_storeu_ps(acc_row + oe + 12, a3);
                }
                for (; oe + 4 <= out_row_elems; oe += 4) {
                    __m128 a0 = vzero;
                    const float* src = rt + oe;
                    for (int32_t t = 0; t < m; ++t) {
                        a0 = _mm_add_ps(a0, _mm_mul_ps(_mm_loadu_ps(src), _mm_set1_ps(k[t])));
                        src += c1;
                    }
                    _mm_storeu_ps(acc_row + oe, a0);
                }
#endif
                for (; oe < out_row_elems; ++oe) {
                    float acc = 0.0f;
                    const float* src = rt + oe;
                    for (int32_t t = 0; t < m; ++t) {
                        acc += (*src) * k[t];
                        src += c1;
                    }
                    acc_row[oe] = acc;
                }
                for (int32_t x = 0; x < ow; ++x) {
                    const float* a = acc_row + static_cast<int64_t>(x) * c1;
                    const float denom = a[c] > 1e-6f ? a[c] : 1e-6f;
                    float* d = dst_row + static_cast<int64_t>(x) * c;
                    for (int32_t ch_i = 0; ch_i < c; ++ch_i) {
                        d[ch_i] = a[ch_i] / denom;
                    }
                }
            }
        }
    }

    std::free(row_tmp);
    std::free(acc_row);
    return 0;
}

// 7. Exact float32 separable bilinear sampling for axis-aligned quads (_tex_sample_sep).
DSFF_API int32_t dsff_dash_tex_sample_sep(
    const float* img,
    int32_t ih,
    int32_t iw,
    int32_t ch,
    const float* tu,
    int32_t nu,
    const float* tv,
    int32_t nv,
    float* out
) {
    if (nu <= 0 || nv <= 0) return 0;
    int32_t* x0 = static_cast<int32_t*>(std::malloc(static_cast<size_t>(nu) * sizeof(int32_t)));
    int32_t* x1 = static_cast<int32_t*>(std::malloc(static_cast<size_t>(nu) * sizeof(int32_t)));
    float* fx = static_cast<float*>(std::malloc(static_cast<size_t>(nu) * sizeof(float)));
    float* gx = static_cast<float*>(std::malloc(static_cast<size_t>(nu) * sizeof(float)));
    if (!x0 || !x1 || !fx || !gx) {
        std::free(x0);
        std::free(x1);
        std::free(fx);
        std::free(gx);
        return -1;
    }
    const float wf = static_cast<float>(iw);
    const float hf = static_cast<float>(ih);
    const int32_t wm1 = iw - 1;
    const int32_t hm1 = ih - 1;
    for (int32_t i = 0; i < nu; ++i) {
        float u = tu[i];
        u = u < 0.0f ? 0.0f : (u > 1.0f ? 1.0f : u);
        const float x = u * wf - 0.5f;
        const float xf = std::floor(x);
        const int32_t xi = static_cast<int32_t>(xf);
        x0[i] = xi < 0 ? 0 : (xi > wm1 ? wm1 : xi);
        x1[i] = (xi + 1) < 0 ? 0 : ((xi + 1) > wm1 ? wm1 : (xi + 1));
        fx[i] = x - xf;
        gx[i] = 1.0f - fx[i];
    }
    for (int32_t j = 0; j < nv; ++j) {
        float v = tv[j];
        v = v < 0.0f ? 0.0f : (v > 1.0f ? 1.0f : v);
        const float y = v * hf - 0.5f;
        const float yf = std::floor(y);
        const int32_t yi = static_cast<int32_t>(yf);
        const int32_t y0 = yi < 0 ? 0 : (yi > hm1 ? hm1 : yi);
        const int32_t y1 = (yi + 1) < 0 ? 0 : ((yi + 1) > hm1 ? hm1 : (yi + 1));
        const float fy = y - yf;
        const float gy = 1.0f - fy;
        const float* r0 = img + static_cast<int64_t>(y0) * iw * ch;
        const float* r1 = img + static_cast<int64_t>(y1) * iw * ch;
        float* dst_row = out + static_cast<int64_t>(j) * nu * ch;
        for (int32_t i = 0; i < nu; ++i) {
            const float fxi = fx[i], gxi = gx[i];
            const float* p00 = r0 + static_cast<int64_t>(x0[i]) * ch;
            const float* p01 = r0 + static_cast<int64_t>(x1[i]) * ch;
            const float* p10 = r1 + static_cast<int64_t>(x0[i]) * ch;
            const float* p11 = r1 + static_cast<int64_t>(x1[i]) * ch;
            float* d = dst_row + static_cast<int64_t>(i) * ch;
            for (int32_t c = 0; c < ch; ++c) {
                const float h0 = p00[c] * gxi + p01[c] * fxi;
                const float h1 = p10[c] * gxi + p11[c] * fxi;
                d[c] = h0 * gy + h1 * fy;
            }
        }
    }
    std::free(x0);
    std::free(x1);
    std::free(fx);
    std::free(gx);
    return 0;
}

// 8. Fused sparse Porter-Duff blend into canvas rgb (+ optional alpha).
DSFF_API void dsff_dash_blend_sparse(
    float* dst_rgb,
    float* dst_alpha,
    int64_t dst_h,
    int64_t dst_w,
    int32_t buf_y0,
    int32_t buf_x0,
    const int32_t* py,
    const int32_t* px,
    const float* src_rgb,
    const float* src_cov,
    int64_t n,
    int32_t scalar_src,
    int32_t empty
) {
    if (scalar_src) {
        const float r0 = src_rgb[0], r1 = src_rgb[1], r2 = src_rgb[2];
        const float cov = src_cov[0];
        const float inv = 1.0f - cov;
        if (empty) {
            for (int64_t i = 0; i < n; ++i) {
                const int64_t ry = static_cast<int64_t>(py[i]) - buf_y0;
                const int64_t rx = static_cast<int64_t>(px[i]) - buf_x0;
                if (ry < 0 || ry >= dst_h || rx < 0 || rx >= dst_w) continue;
                const int64_t idx = ry * dst_w + rx;
                dst_rgb[idx * 3 + 0] = r0;
                dst_rgb[idx * 3 + 1] = r1;
                dst_rgb[idx * 3 + 2] = r2;
                if (dst_alpha) dst_alpha[idx] = cov;
            }
        } else {
            for (int64_t i = 0; i < n; ++i) {
                const int64_t ry = static_cast<int64_t>(py[i]) - buf_y0;
                const int64_t rx = static_cast<int64_t>(px[i]) - buf_x0;
                if (ry < 0 || ry >= dst_h || rx < 0 || rx >= dst_w) continue;
                const int64_t idx = ry * dst_w + rx;
                dst_rgb[idx * 3 + 0] = dst_rgb[idx * 3 + 0] * inv + r0;
                dst_rgb[idx * 3 + 1] = dst_rgb[idx * 3 + 1] * inv + r1;
                dst_rgb[idx * 3 + 2] = dst_rgb[idx * 3 + 2] * inv + r2;
                if (dst_alpha) dst_alpha[idx] = dst_alpha[idx] * inv + cov;
            }
        }
    } else if (empty) {
        for (int64_t i = 0; i < n; ++i) {
            const int64_t ry = static_cast<int64_t>(py[i]) - buf_y0;
            const int64_t rx = static_cast<int64_t>(px[i]) - buf_x0;
            if (ry < 0 || ry >= dst_h || rx < 0 || rx >= dst_w) continue;
            const int64_t idx = ry * dst_w + rx;
            dst_rgb[idx * 3 + 0] = src_rgb[i * 3 + 0];
            dst_rgb[idx * 3 + 1] = src_rgb[i * 3 + 1];
            dst_rgb[idx * 3 + 2] = src_rgb[i * 3 + 2];
            if (dst_alpha) dst_alpha[idx] = src_cov[i];
        }
    } else {
        for (int64_t i = 0; i < n; ++i) {
            const int64_t ry = static_cast<int64_t>(py[i]) - buf_y0;
            const int64_t rx = static_cast<int64_t>(px[i]) - buf_x0;
            if (ry < 0 || ry >= dst_h || rx < 0 || rx >= dst_w) continue;
            const int64_t idx = ry * dst_w + rx;
            const float cov = src_cov[i];
            const float inv = 1.0f - cov;
            dst_rgb[idx * 3 + 0] = dst_rgb[idx * 3 + 0] * inv + src_rgb[i * 3 + 0];
            dst_rgb[idx * 3 + 1] = dst_rgb[idx * 3 + 1] * inv + src_rgb[i * 3 + 1];
            dst_rgb[idx * 3 + 2] = dst_rgb[idx * 3 + 2] * inv + src_rgb[i * 3 + 2];
            if (dst_alpha) dst_alpha[idx] = dst_alpha[idx] * inv + cov;
        }
    }
}

// 9. Fused separable bilinear sample + tint + premul + Porter-Duff blend for axis-aligned textured quads.
// Writes directly into dst_rgb (+ optional dst_alpha) starting at (0, 0) with row stride dst_stride_px.
// Sets *hit_y0, *hit_y1 to [first, last+1) row indices where any pixel had a != 0 (both 0 if none).
DSFF_API int32_t dsff_dash_quad_blend_sep(
    float* dst_rgb,
    float* dst_alpha,
    int64_t dst_stride_px,
    const float* img,
    int32_t ih,
    int32_t iw,
    const float* tu,
    int32_t nu,
    const float* tv,
    int32_t nv,
    float c0,
    float c1,
    float c2,
    float op_a,
    int32_t* hit_y0,
    int32_t* hit_y1
) {
    *hit_y0 = 0;
    *hit_y1 = 0;
    if (nu <= 0 || nv <= 0 || op_a == 0.0f) return 0;
    int32_t x0_stk[2048], x1_stk[2048];
    float fx_stk[2048], gx_stk[2048];
    int32_t* x0 = (nu <= 2048) ? x0_stk : static_cast<int32_t*>(std::malloc(static_cast<size_t>(nu) * sizeof(int32_t)));
    int32_t* x1 = (nu <= 2048) ? x1_stk : static_cast<int32_t*>(std::malloc(static_cast<size_t>(nu) * sizeof(int32_t)));
    float* fx = (nu <= 2048) ? fx_stk : static_cast<float*>(std::malloc(static_cast<size_t>(nu) * sizeof(float)));
    float* gx = (nu <= 2048) ? gx_stk : static_cast<float*>(std::malloc(static_cast<size_t>(nu) * sizeof(float)));
    if (!x0 || !x1 || !fx || !gx) {
        if (x0 != x0_stk) std::free(x0);
        if (x1 != x1_stk) std::free(x1);
        if (fx != fx_stk) std::free(fx);
        if (gx != gx_stk) std::free(gx);
        return -1;
    }
    const float wf = static_cast<float>(iw);
    const float hf = static_cast<float>(ih);
    const int32_t wm1 = iw - 1;
    const int32_t hm1 = ih - 1;
    for (int32_t i = 0; i < nu; ++i) {
        float u = tu[i];
        u = u < 0.0f ? 0.0f : (u > 1.0f ? 1.0f : u);
        const float x = u * wf - 0.5f;
        const float xf = std::floor(x);
        const int32_t xi = static_cast<int32_t>(xf);
        x0[i] = (xi < 0 ? 0 : (xi > wm1 ? wm1 : xi)) * 4;
        x1[i] = ((xi + 1) < 0 ? 0 : ((xi + 1) > wm1 ? wm1 : (xi + 1))) * 4;
        fx[i] = x - xf;
        gx[i] = 1.0f - fx[i];
    }
    int32_t min_j = nv;
    int32_t max_j = -1;
    // 2-row horizontal interpolation cache: avoids redundant gathers & horizontal lerps on upsampled quads.
    float* hbuf0 = static_cast<float*>(std::malloc(static_cast<size_t>(nu) * 4 * sizeof(float)));
    float* hbuf1 = static_cast<float*>(std::malloc(static_cast<size_t>(nu) * 4 * sizeof(float)));
    if (!hbuf0 || !hbuf1) {
        std::free(hbuf0);
        std::free(hbuf1);
        if (x0 != x0_stk) std::free(x0);
        if (x1 != x1_stk) std::free(x1);
        if (fx != fx_stk) std::free(fx);
        if (gx != gx_stk) std::free(gx);
        return -1;
    }
    int32_t cy0 = -1, cy1 = -1;
    bool cnz0 = false, cnz1 = false;
    auto fill_hrow = [&](int32_t sy, float* dst) -> bool {
        const float* r = img + static_cast<int64_t>(sy) * iw * 4;
        bool nz = false;
        for (int32_t i = 0; i < nu; ++i) {
            const int32_t o0 = x0[i], o1 = x1[i];
            if (r[o0 + 3] != 0.0f || r[o1 + 3] != 0.0f) nz = true;
#if DSFF_HAS_SSE2
            const __m128 vfx = _mm_set1_ps(fx[i]);
            const __m128 vgx = _mm_set1_ps(gx[i]);
            const __m128 h = _mm_add_ps(_mm_mul_ps(_mm_loadu_ps(r + o0), vgx), _mm_mul_ps(_mm_loadu_ps(r + o1), vfx));
            _mm_storeu_ps(dst + i * 4, h);
#else
            const float fxi = fx[i], gxi = gx[i];
            dst[i * 4 + 0] = r[o0 + 0] * gxi + r[o1 + 0] * fxi;
            dst[i * 4 + 1] = r[o0 + 1] * gxi + r[o1 + 1] * fxi;
            dst[i * 4 + 2] = r[o0 + 2] * gxi + r[o1 + 2] * fxi;
            dst[i * 4 + 3] = r[o0 + 3] * gxi + r[o1 + 3] * fxi;
#endif
        }
        return nz;
    };
#if DSFF_HAS_SSE2
    const __m128 vcol = _mm_set_ps(1.0f, c2, c1, c0);
#endif
    for (int32_t j = 0; j < nv; ++j) {
        float v = tv[j];
        v = v < 0.0f ? 0.0f : (v > 1.0f ? 1.0f : v);
        const float y = v * hf - 0.5f;
        const float yf = std::floor(y);
        const int32_t yi = static_cast<int32_t>(yf);
        const int32_t y0 = yi < 0 ? 0 : (yi > hm1 ? hm1 : yi);
        const int32_t y1 = (yi + 1) < 0 ? 0 : ((yi + 1) > hm1 ? hm1 : (yi + 1));
        const float fy = y - yf;
        const float gy = 1.0f - fy;

        const float* hr0;
        const float* hr1;
        bool nz;
        if (y0 == cy0 && y1 == cy1) {
            hr0 = hbuf0;
            hr1 = hbuf1;
            nz = cnz0 || cnz1;
        } else if (y0 == cy1 && cy1 >= 0) {
            std::swap(hbuf0, hbuf1);
            std::swap(cy0, cy1);
            std::swap(cnz0, cnz1);
            if (y1 == cy0) {
                hr0 = hbuf0;
                hr1 = hbuf0;
                nz = cnz0;
            } else {
                cy1 = y1;
                cnz1 = fill_hrow(y1, hbuf1);
                hr0 = hbuf0;
                hr1 = hbuf1;
                nz = cnz0 || cnz1;
            }
        } else {
            if (y0 != cy0) {
                cy0 = y0;
                cnz0 = fill_hrow(y0, hbuf0);
            }
            hr0 = hbuf0;
            if (y1 == y0) {
                hr1 = hbuf0;
                nz = cnz0;
            } else {
                if (y1 != cy1) {
                    cy1 = y1;
                    cnz1 = fill_hrow(y1, hbuf1);
                }
                hr1 = hbuf1;
                nz = cnz0 || cnz1;
            }
        }
        if (!nz) continue;

        float* dr = dst_rgb + static_cast<int64_t>(j) * dst_stride_px * 3;
        float* da = dst_alpha ? (dst_alpha + static_cast<int64_t>(j) * dst_stride_px) : nullptr;
        bool row_hit = false;
#if DSFF_HAS_SSE2
        const __m128 vfy = _mm_set1_ps(fy);
        const __m128 vgy = _mm_set1_ps(gy);
        for (int32_t i = 0; i < nu; ++i) {
            const float* p0 = hr0 + i * 4;
            const float* p1 = hr1 + i * 4;
            if (p0[3] == 0.0f && p1[3] == 0.0f) continue;
            const __m128 s = _mm_add_ps(_mm_mul_ps(_mm_loadu_ps(p0), vgy), _mm_mul_ps(_mm_loadu_ps(p1), vfy));
            const float sa = _mm_cvtss_f32(_mm_shuffle_ps(s, s, _MM_SHUFFLE(3, 3, 3, 3)));
            const float a = sa * op_a;
            if (a == 0.0f) continue;
            row_hit = true;
            const __m128 src = _mm_mul_ps(_mm_mul_ps(s, vcol), _mm_set1_ps(a));
            alignas(16) float sc[4];
            _mm_store_ps(sc, src);
            const float inv = 1.0f - a;
            const int64_t i3 = static_cast<int64_t>(i) * 3;
            dr[i3 + 0] = dr[i3 + 0] * inv + sc[0];
            dr[i3 + 1] = dr[i3 + 1] * inv + sc[1];
            dr[i3 + 2] = dr[i3 + 2] * inv + sc[2];
            if (da) da[i] = da[i] * inv + a;
        }
#else
        for (int32_t i = 0; i < nu; ++i) {
            const float* p0 = hr0 + i * 4;
            const float* p1 = hr1 + i * 4;
            if (p0[3] == 0.0f && p1[3] == 0.0f) continue;
            const float a = (p0[3] * gy + p1[3] * fy) * op_a;
            if (a == 0.0f) continue;
            row_hit = true;
            const float s0 = p0[0] * gy + p1[0] * fy;
            const float s1 = p0[1] * gy + p1[1] * fy;
            const float s2 = p0[2] * gy + p1[2] * fy;
            const float inv = 1.0f - a;
            const int64_t i3 = static_cast<int64_t>(i) * 3;
            dr[i3 + 0] = dr[i3 + 0] * inv + (s0 * c0) * a;
            dr[i3 + 1] = dr[i3 + 1] * inv + (s1 * c1) * a;
            dr[i3 + 2] = dr[i3 + 2] * inv + (s2 * c2) * a;
            if (da) da[i] = da[i] * inv + a;
        }
#endif
        if (row_hit) {
            if (j < min_j) min_j = j;
            max_j = j;
        }
    }
    std::free(hbuf0);
    std::free(hbuf1);
    if (x0 != x0_stk) std::free(x0);
    if (x1 != x1_stk) std::free(x1);
    if (fx != fx_stk) std::free(fx);
    if (gx != gx_stk) std::free(gx);
    if (max_j >= min_j) {
        *hit_y0 = min_j;
        *hit_y1 = max_j + 1;
    }
    return 0;
}

// 10. Fused bilinear sample + tint + premul + nonzero compaction for _shade_mesh_fragments.
// Matches tex_sample (float64) + float64 tint/premul + cast to float32 bit-for-bit.
DSFF_API int64_t dsff_dash_shade_mesh(
    const int32_t* ly,
    const int32_t* lx,
    const double* u,
    const double* v,
    int64_t n,
    int32_t mx0,
    int32_t my0,
    const float* img,
    int32_t ih,
    int32_t iw,
    int32_t has_xform,
    double pu,
    double pv,
    double su,
    double sv,
    float c0,
    float c1,
    float c2,
    float op_a,
    int32_t** py_out,
    int32_t** px_out,
    float** rgb_out,
    float** cov_out
) {
    *py_out = nullptr;
    *px_out = nullptr;
    *rgb_out = nullptr;
    *cov_out = nullptr;
    if (n <= 0 || op_a == 0.0f) return 0;

    PodBuf<int32_t> py;
    PodBuf<int32_t> px;
    PodBuf<float> rgb;
    PodBuf<float> cov;

    const double wd = static_cast<double>(iw);
    const double hd = static_cast<double>(ih);
    const int32_t wm1 = iw - 1;
    const int32_t hm1 = ih - 1;
    const double dc0 = static_cast<double>(c0);
    const double dc1 = static_cast<double>(c1);
    const double dc2 = static_cast<double>(c2);
    const double dop = static_cast<double>(op_a);

    for (int64_t i = 0; i < n; ++i) {
        double uc = has_xform ? (su * (u[i] + pu)) : u[i];
        double vc = has_xform ? (1.0 - sv * (v[i] + pv)) : (1.0 - v[i]);
        uc = uc < 0.0 ? 0.0 : (uc > 1.0 ? 1.0 : uc);
        vc = vc < 0.0 ? 0.0 : (vc > 1.0 ? 1.0 : vc);
        const double x = uc * wd - 0.5;
        const double y = vc * hd - 0.5;
        const double xf = std::floor(x);
        const double yf = std::floor(y);
        const double fx = x - xf;
        const double fy = y - yf;
        const double gx = 1.0 - fx;
        const double gy = 1.0 - fy;
        const int32_t xi = static_cast<int32_t>(xf);
        const int32_t yi = static_cast<int32_t>(yf);
        const int32_t x0 = xi < 0 ? 0 : (xi > wm1 ? wm1 : xi);
        const int32_t x1 = (xi + 1) < 0 ? 0 : ((xi + 1) > wm1 ? wm1 : (xi + 1));
        const int32_t y0 = yi < 0 ? 0 : (yi > hm1 ? hm1 : yi);
        const int32_t y1 = (yi + 1) < 0 ? 0 : ((yi + 1) > hm1 ? hm1 : (yi + 1));
        const float* p00 = img + (static_cast<int64_t>(y0) * iw + x0) * 4;
        const float* p01 = img + (static_cast<int64_t>(y0) * iw + x1) * 4;
        const float* p10 = img + (static_cast<int64_t>(y1) * iw + x0) * 4;
        const float* p11 = img + (static_cast<int64_t>(y1) * iw + x1) * 4;

        double s3 = (static_cast<double>(p00[3]) * gx) * gy;
        s3 += (static_cast<double>(p01[3]) * fx) * gy;
        s3 += (static_cast<double>(p10[3]) * gx) * fy;
        s3 += (static_cast<double>(p11[3]) * fx) * fy;
        const double cv = s3 * dop;
        if (cv == 0.0) continue;

        double s0 = (static_cast<double>(p00[0]) * gx) * gy;
        s0 += (static_cast<double>(p01[0]) * fx) * gy;
        s0 += (static_cast<double>(p10[0]) * gx) * fy;
        s0 += (static_cast<double>(p11[0]) * fx) * fy;

        double s1 = (static_cast<double>(p00[1]) * gx) * gy;
        s1 += (static_cast<double>(p01[1]) * fx) * gy;
        s1 += (static_cast<double>(p10[1]) * gx) * fy;
        s1 += (static_cast<double>(p11[1]) * fx) * fy;

        double s2 = (static_cast<double>(p00[2]) * gx) * gy;
        s2 += (static_cast<double>(p01[2]) * fx) * gy;
        s2 += (static_cast<double>(p10[2]) * gx) * fy;
        s2 += (static_cast<double>(p11[2]) * fx) * fy;

        if (!py.push(ly[i] + my0) || !px.push(lx[i] + mx0) || !cov.push(static_cast<float>(cv)) ||
            !rgb.reserve(rgb.len + 3)) {
            py.destroy();
            px.destroy();
            rgb.destroy();
            cov.destroy();
            return -1;
        }
        rgb.data[rgb.len++] = static_cast<float>((s0 * dc0) * cv);
        rgb.data[rgb.len++] = static_cast<float>((s1 * dc1) * cv);
        rgb.data[rgb.len++] = static_cast<float>((s2 * dc2) * cv);
    }

    const int64_t cnt = py.len;
    *py_out = py.release();
    *px_out = px.release();
    *rgb_out = rgb.release();
    *cov_out = cov.release();
    return cnt;
}

// 11. Fast strided float32 RGB -> uint8 RGB: (clip(x, 0, 1) * 255 + 0.5).astype(uint8).
DSFF_API void dsff_dash_rgb_to_u8(
    const float* src,
    int64_t src_row_stride_px,
    uint8_t* dst,
    int64_t dst_row_stride_px,
    int32_t h,
    int32_t w
) {
    const int64_t n_floats = static_cast<int64_t>(w) * 3;
    for (int32_t y = 0; y < h; ++y) {
        const float* s = src + static_cast<int64_t>(y) * src_row_stride_px * 3;
        uint8_t* d = dst + static_cast<int64_t>(y) * dst_row_stride_px * 3;
        for (int64_t i = 0; i < n_floats; ++i) {
            float v = s[i];
            v = v < 0.0f ? 0.0f : (v > 1.0f ? 1.0f : v);
            d[i] = static_cast<uint8_t>(v * 255.0f + 0.5f);
        }
    }
}

// 12. Fast 2x2 box-filter + float32 RGB -> uint8 RGB for Canvas._write_image (ss=2, alpha=False).
DSFF_API void dsff_dash_write_image_ss2(
    const float* src,
    int64_t src_row_stride_px,
    uint8_t* dst,
    int64_t dst_row_stride_px,
    int32_t out_h,
    int32_t out_w
) {
    for (int32_t y = 0; y < out_h; ++y) {
        const float* r0 = src + static_cast<int64_t>(y * 2) * src_row_stride_px * 3;
        const float* r1 = src + static_cast<int64_t>(y * 2 + 1) * src_row_stride_px * 3;
        uint8_t* d = dst + static_cast<int64_t>(y) * dst_row_stride_px * 3;
        for (int32_t x = 0; x < out_w; ++x) {
            const int64_t sx0 = static_cast<int64_t>(x * 2) * 3;
            const int64_t sx1 = sx0 + 3;
            const int64_t dx = static_cast<int64_t>(x) * 3;
            for (int c = 0; c < 3; ++c) {
                float v = ((r0[sx0 + c] + r0[sx1 + c]) + r1[sx0 + c]) + r1[sx1 + c];
                v *= 0.25f;
                v = v < 0.0f ? 0.0f : (v > 1.0f ? 1.0f : v);
                d[dx + c] = static_cast<uint8_t>(v * 255.0f + 0.5f);
            }
        }
    }
}

// 13. Per-frame RPM diff accumulator for digital_dash._accumulate_rpm_events.
// Returns 1 if any pixel overflowed (cnt == changes and chg == true), else 0.
DSFF_API int32_t dsff_dash_rpm_diff(
    int32_t k,
    int64_t n,
    int32_t changes,
    uint8_t thresh,
    float inv255,
    const uint8_t* crop,
    const uint8_t* prev,
    const uint8_t* base,
    uint8_t* cur,
    int32_t* ev_step,
    float* ev_col,
    int32_t* count,
    uint8_t* flicker,
    uint8_t* ov_flags
) {
    int32_t has_ov = 0;
    const int th = static_cast<int>(thresh);
    int64_t i = 0;
#if DSFF_HAS_SSE2
    const __m128i vzero_i = _mm_setzero_si128();
    while (i + 16 <= n) {
        // Fast-skip 16-pixel runs where ov_flags[i..i+15]==0 and crop[3*i..3*i+47]==prev[3*i..3*i+47].
        const __m128i ov16 = _mm_loadu_si128(reinterpret_cast<const __m128i*>(ov_flags + i));
        if (_mm_movemask_epi8(_mm_cmpeq_epi8(ov16, vzero_i)) == 0xFFFF) {
            const int64_t b = i * 3;
            const __m128i eq0 = _mm_cmpeq_epi8(
                _mm_loadu_si128(reinterpret_cast<const __m128i*>(crop + b)),
                _mm_loadu_si128(reinterpret_cast<const __m128i*>(prev + b))
            );
            const __m128i eq1 = _mm_cmpeq_epi8(
                _mm_loadu_si128(reinterpret_cast<const __m128i*>(crop + b + 16)),
                _mm_loadu_si128(reinterpret_cast<const __m128i*>(prev + b + 16))
            );
            const __m128i eq2 = _mm_cmpeq_epi8(
                _mm_loadu_si128(reinterpret_cast<const __m128i*>(crop + b + 32)),
                _mm_loadu_si128(reinterpret_cast<const __m128i*>(prev + b + 32))
            );
            if (_mm_movemask_epi8(_mm_and_si128(_mm_and_si128(eq0, eq1), eq2)) == 0xFFFF) {
                i += 16;
                continue;
            }
        }
        const int64_t end = i + 16;
        for (; i < end; ++i) {
            const int64_t i3 = i * 3;
            const uint8_t c0 = crop[i3 + 0];
            const uint8_t c1 = crop[i3 + 1];
            const uint8_t c2 = crop[i3 + 2];
            const uint8_t was_ov = ov_flags[i];
            if (!was_ov && c0 == prev[i3 + 0] && c1 == prev[i3 + 1] && c2 == prev[i3 + 2]) {
                continue;
            }
            if (was_ov) ov_flags[i] = 0;

            const uint8_t b0 = base[i3 + 0];
            const uint8_t b1 = base[i3 + 1];
            const uint8_t b2 = base[i3 + 2];
            const int db0 = c0 > b0 ? (c0 - b0) : (b0 - c0);
            const int db1 = c1 > b1 ? (c1 - b1) : (b1 - c1);
            const int db2 = c2 > b2 ? (c2 - b2) : (b2 - c2);
            const bool on = (db0 >= th) || (db1 >= th) || (db2 >= th);
            const int32_t cnt = count[i];
            if (cnt > 0 && !on) {
                flicker[i] = 1;
            }
            const uint8_t u0 = cur[i3 + 0];
            const uint8_t u1 = cur[i3 + 1];
            const uint8_t u2 = cur[i3 + 2];
            const int du0 = c0 > u0 ? (c0 - u0) : (u0 - c0);
            const int du1 = c1 > u1 ? (c1 - u1) : (u1 - c1);
            const int du2 = c2 > u2 ? (c2 - u2) : (u2 - c2);
            const bool chg = on && ((du0 >= th) || (du1 >= th) || (du2 >= th));
            if (chg) {
                if (cnt < changes) {
                    ev_step[static_cast<int64_t>(cnt) * n + i] = k;
                    float* ec = ev_col + (static_cast<int64_t>(cnt) * n + i) * 3;
                    ec[0] = static_cast<float>(c0) * inv255;
                    ec[1] = static_cast<float>(c1) * inv255;
                    ec[2] = static_cast<float>(c2) * inv255;
                    count[i] = cnt + 1;
                } else {
                    ov_flags[i] = 1;
                    has_ov = 1;
                }
                cur[i3 + 0] = c0;
                cur[i3 + 1] = c1;
                cur[i3 + 2] = c2;
            } else if (on && cnt > 0) {
                float* ec = ev_col + (static_cast<int64_t>(cnt - 1) * n + i) * 3;
                ec[0] = static_cast<float>(c0) * inv255;
                ec[1] = static_cast<float>(c1) * inv255;
                ec[2] = static_cast<float>(c2) * inv255;
            }
        }
    }
#endif
    for (; i < n; ++i) {
        const int64_t i3 = i * 3;
        const uint8_t c0 = crop[i3 + 0];
        const uint8_t c1 = crop[i3 + 1];
        const uint8_t c2 = crop[i3 + 2];
        const uint8_t was_ov = ov_flags[i];
        if (!was_ov && c0 == prev[i3 + 0] && c1 == prev[i3 + 1] && c2 == prev[i3 + 2]) {
            continue;
        }
        if (was_ov) ov_flags[i] = 0;

        const uint8_t b0 = base[i3 + 0];
        const uint8_t b1 = base[i3 + 1];
        const uint8_t b2 = base[i3 + 2];
        const int db0 = c0 > b0 ? (c0 - b0) : (b0 - c0);
        const int db1 = c1 > b1 ? (c1 - b1) : (b1 - c1);
        const int db2 = c2 > b2 ? (c2 - b2) : (b2 - c2);
        const bool on = (db0 >= th) || (db1 >= th) || (db2 >= th);
        const int32_t cnt = count[i];
        if (cnt > 0 && !on) {
            flicker[i] = 1;
        }
        const uint8_t u0 = cur[i3 + 0];
        const uint8_t u1 = cur[i3 + 1];
        const uint8_t u2 = cur[i3 + 2];
        const int du0 = c0 > u0 ? (c0 - u0) : (u0 - c0);
        const int du1 = c1 > u1 ? (c1 - u1) : (u1 - c1);
        const int du2 = c2 > u2 ? (c2 - u2) : (u2 - c2);
        const bool chg = on && ((du0 >= th) || (du1 >= th) || (du2 >= th));
        if (chg) {
            if (cnt < changes) {
                ev_step[static_cast<int64_t>(cnt) * n + i] = k;
                float* ec = ev_col + (static_cast<int64_t>(cnt) * n + i) * 3;
                ec[0] = static_cast<float>(c0) * inv255;
                ec[1] = static_cast<float>(c1) * inv255;
                ec[2] = static_cast<float>(c2) * inv255;
                count[i] = cnt + 1;
            } else {
                ov_flags[i] = 1;
                has_ov = 1;
            }
            cur[i3 + 0] = c0;
            cur[i3 + 1] = c1;
            cur[i3 + 2] = c2;
        } else if (on && cnt > 0) {
            float* ec = ev_col + (static_cast<int64_t>(cnt - 1) * n + i) * 3;
            ec[0] = static_cast<float>(c0) * inv255;
            ec[1] = static_cast<float>(c1) * inv255;
            ec[2] = static_cast<float>(c2) * inv255;
        }
    }
    return has_ov;
}

// 14. Exact C++ translation of dash_scene.py:Canvas._quad_layer_box.
// Returns:
//   0  -> empty quad (nothing drawn; outputs untouched/null)
//   1  -> non-empty quad; if *is_const_out == 1 (axis-aligned untextured), rgb_out/a_out are null
//         and caller broadcasts (c0*op_a, c1*op_a, c2*op_a) and op_a over (*out_h, *out_w);
//         else *rgb_out has (*out_h * *out_w * 3) float32 and *a_out has (*out_h * *out_w) float32
//         allocated with malloc (free via dsff_accel_free).
//  -1  -> allocation failure
//  -2  -> invalid arguments
DSFF_API int32_t dsff_dash_quad_layer_box(
    int32_t x0,
    int32_t x1,
    int32_t y0,
    int32_t y1,
    double a00,
    double a01,
    double a10,
    double a11,
    double tx,
    double ty,
    double ox,
    double oy,
    double scale,
    double pres_w,
    double pres_h,
    float c0,
    float c1,
    float c2,
    float op_a,
    const float* img,
    int32_t ih,
    int32_t iw,
    int32_t has_xform,
    double pu,
    double pv,
    double su,
    double sv,
    int32_t* out_y0,
    int32_t* out_x0,
    int32_t* out_h,
    int32_t* out_w,
    int32_t* is_const_out,
    float** rgb_out,
    float** a_out
) {
    if (!out_y0 || !out_x0 || !out_h || !out_w || !is_const_out || !rgb_out || !a_out) return -2;
    *out_y0 = 0;
    *out_x0 = 0;
    *out_h = 0;
    *out_w = 0;
    *is_const_out = 0;
    *rgb_out = nullptr;
    *a_out = nullptr;
    if (x1 <= x0 || y1 <= y0 || op_a == 0.0f || !(scale > 0.0)) return 0;
    if (img && (ih <= 0 || iw <= 0)) return -2;

    const double det = a00 * a11 - a01 * a10;
    if (det == 0.0 || !std::isfinite(det)) return -2;
    const double inv_det = 1.0 / det;
    const double i00 = a11 * inv_det;
    const double i01 = -a01 * inv_det;
    const double i10 = -a10 * inv_det;
    const double i11 = a00 * inv_det;

    const int32_t bw = x1 - x0;
    const int32_t bh = y1 - y0;
    double wx_stk[2048], wy_stk[2048];
    double* wx = (bw <= 2048) ? wx_stk : static_cast<double*>(std::malloc(static_cast<size_t>(bw) * sizeof(double)));
    double* wy = (bh <= 2048) ? wy_stk : static_cast<double*>(std::malloc(static_cast<size_t>(bh) * sizeof(double)));
    if (!wx || !wy) {
        if (wx != wx_stk) std::free(wx);
        if (wy != wy_stk) std::free(wy);
        return -1;
    }
    const double hw = pres_w * 0.5;
    const double hh = pres_h * 0.5;
    for (int32_t i = 0; i < bw; ++i) {
        wx[i] = (static_cast<double>(x0 + i) + 0.5 + ox) / scale - hw - tx;
    }
    for (int32_t j = 0; j < bh; ++j) {
        wy[j] = hh - (static_cast<double>(y0 + j) + 0.5 + oy) / scale - ty;
    }

    auto free_wxy = [&]() {
        if (wx != wx_stk) std::free(wx);
        if (wy != wy_stk) std::free(wy);
    };

    if (i01 == 0.0 && i10 == 0.0) {
        int32_t ix0 = bw, ix1 = 0;
        for (int32_t i = 0; i < bw; ++i) {
            const double u = (wx[i] * i00 + 50.0) / 100.0;
            if (u >= 0.0 && u <= 1.0) {
                if (i < ix0) ix0 = i;
                ix1 = i + 1;
            }
        }
        int32_t iy0 = bh, iy1 = 0;
        for (int32_t j = 0; j < bh; ++j) {
            const double v = (wy[j] * i11 + 50.0) / 100.0;
            if (v >= 0.0 && v <= 1.0) {
                if (j < iy0) iy0 = j;
                iy1 = j + 1;
            }
        }
        if (ix0 >= ix1 || iy0 >= iy1) {
            free_wxy();
            return 0;
        }
        const int32_t nx0 = x0 + ix0;
        const int32_t ny0 = y0 + iy0;
        const int32_t nu = ix1 - ix0;
        const int32_t nv = iy1 - iy0;
        if (!img) {
            free_wxy();
            *out_y0 = ny0;
            *out_x0 = nx0;
            *out_h = nv;
            *out_w = nu;
            *is_const_out = 1;
            return 1;
        }

        int32_t sx0_stk[2048], sx1_stk[2048];
        float fx_stk[2048], gx_stk[2048];
        int32_t sy0_stk[2048], sy1_stk[2048];
        float fy_stk[2048], gy_stk[2048];
        int32_t* sx0 = (nu <= 2048) ? sx0_stk : static_cast<int32_t*>(std::malloc(static_cast<size_t>(nu) * sizeof(int32_t)));
        int32_t* sx1 = (nu <= 2048) ? sx1_stk : static_cast<int32_t*>(std::malloc(static_cast<size_t>(nu) * sizeof(int32_t)));
        float* fx = (nu <= 2048) ? fx_stk : static_cast<float*>(std::malloc(static_cast<size_t>(nu) * sizeof(float)));
        float* gx = (nu <= 2048) ? gx_stk : static_cast<float*>(std::malloc(static_cast<size_t>(nu) * sizeof(float)));
        int32_t* sy0 = (nv <= 2048) ? sy0_stk : static_cast<int32_t*>(std::malloc(static_cast<size_t>(nv) * sizeof(int32_t)));
        int32_t* sy1 = (nv <= 2048) ? sy1_stk : static_cast<int32_t*>(std::malloc(static_cast<size_t>(nv) * sizeof(int32_t)));
        float* fy = (nv <= 2048) ? fy_stk : static_cast<float*>(std::malloc(static_cast<size_t>(nv) * sizeof(float)));
        float* gy = (nv <= 2048) ? gy_stk : static_cast<float*>(std::malloc(static_cast<size_t>(nv) * sizeof(float)));
        auto free_sep = [&]() {
            if (sx0 != sx0_stk) std::free(sx0);
            if (sx1 != sx1_stk) std::free(sx1);
            if (fx != fx_stk) std::free(fx);
            if (gx != gx_stk) std::free(gx);
            if (sy0 != sy0_stk) std::free(sy0);
            if (sy1 != sy1_stk) std::free(sy1);
            if (fy != fy_stk) std::free(fy);
            if (gy != gy_stk) std::free(gy);
        };
        if (!sx0 || !sx1 || !fx || !gx || !sy0 || !sy1 || !fy || !gy) {
            free_sep();
            free_wxy();
            return -1;
        }
        const float wf = static_cast<float>(iw);
        const float hf = static_cast<float>(ih);
        const int32_t wm1 = iw - 1;
        const int32_t hm1 = ih - 1;
        const float fpu = static_cast<float>(pu);
        const float fpv = static_cast<float>(pv);
        const float fsu = static_cast<float>(su);
        const float fsv = static_cast<float>(sv);
        for (int32_t i = 0; i < nu; ++i) {
            const float uf = static_cast<float>((wx[ix0 + i] * i00 + 50.0) / 100.0);
            float u = has_xform ? (fsu * (uf + fpu)) : uf;
            u = u < 0.0f ? 0.0f : (u > 1.0f ? 1.0f : u);
            const float x = u * wf - 0.5f;
            const float xf = std::floor(x);
            const int32_t xi = static_cast<int32_t>(xf);
            sx0[i] = (xi < 0 ? 0 : (xi > wm1 ? wm1 : xi)) * 4;
            sx1[i] = ((xi + 1) < 0 ? 0 : ((xi + 1) > wm1 ? wm1 : (xi + 1))) * 4;
            fx[i] = x - xf;
            gx[i] = 1.0f - fx[i];
        }
        for (int32_t j = 0; j < nv; ++j) {
            const float vf = static_cast<float>((wy[iy0 + j] * i11 + 50.0) / 100.0);
            float v = has_xform ? (1.0f - fsv * (vf + fpv)) : (1.0f - vf);
            v = v < 0.0f ? 0.0f : (v > 1.0f ? 1.0f : v);
            const float y = v * hf - 0.5f;
            const float yf = std::floor(y);
            const int32_t yi = static_cast<int32_t>(yf);
            sy0[j] = yi < 0 ? 0 : (yi > hm1 ? hm1 : yi);
            sy1[j] = (yi + 1) < 0 ? 0 : ((yi + 1) > hm1 ? hm1 : (yi + 1));
            fy[j] = y - yf;
            gy[j] = 1.0f - fy[j];
        }
        const bool op_is_one = (op_a == 1.0f);
        // Pass 1: find tight bounding box of nonzero alpha by scanning inwards from all 4 borders.
        auto pixel_nz = [&](int32_t j, int32_t i) -> bool {
            const float* r0 = img + static_cast<int64_t>(sy0[j]) * iw * 4;
            const float* r1 = img + static_cast<int64_t>(sy1[j]) * iw * 4;
            const float fxi = fx[i], gxi = gx[i];
            const float h0a = r0[sx0[i] + 3] * gxi + r0[sx1[i] + 3] * fxi;
            const float h1a = r1[sx0[i] + 3] * gxi + r1[sx1[i] + 3] * fxi;
            const float sa = h0a * gy[j] + h1a * fy[j];
            return (op_is_one ? sa : (sa * op_a)) != 0.0f;
        };
        int32_t cy0 = nv, cy1 = 0, cx0 = nu, cx1 = 0;
        for (int32_t j = 0; j < nv; ++j) {
            bool found = false;
            for (int32_t i = 0; i < nu; ++i) {
                if (pixel_nz(j, i)) {
                    cy0 = j;
                    if (i < cx0) cx0 = i;
                    if (i + 1 > cx1) cx1 = i + 1;
                    found = true;
                    break;
                }
            }
            if (found) break;
        }
        if (cy0 >= nv) {
            free_sep();
            free_wxy();
            return 0;
        }
        for (int32_t j = nv - 1; j >= cy0; --j) {
            bool found = false;
            for (int32_t i = nu - 1; i >= 0; --i) {
                if (pixel_nz(j, i)) {
                    cy1 = j + 1;
                    if (i < cx0) cx0 = i;
                    if (i + 1 > cx1) cx1 = i + 1;
                    found = true;
                    break;
                }
            }
            if (found) break;
        }
        for (int32_t j = cy0; j < cy1; ++j) {
            for (int32_t i = 0; i < cx0; ++i) {
                if (pixel_nz(j, i)) {
                    cx0 = i;
                    break;
                }
            }
            for (int32_t i = nu - 1; i >= cx1; --i) {
                if (pixel_nz(j, i)) {
                    cx1 = i + 1;
                    break;
                }
            }
            if (cx0 == 0 && cx1 == nu) break;
        }
        if (cy0 >= cy1 || cx0 >= cx1) {
            free_sep();
            free_wxy();
            return 0;
        }
        const int32_t ch = cy1 - cy0;
        const int32_t cw = cx1 - cx0;
        const size_t npix = static_cast<size_t>(ch) * static_cast<size_t>(cw);
        float* rgb = static_cast<float*>(std::malloc(npix * 3 * sizeof(float)));
        float* alpha = static_cast<float*>(std::malloc(npix * sizeof(float)));
        if (!rgb || !alpha) {
            std::free(rgb);
            std::free(alpha);
            free_sep();
            free_wxy();
            return -1;
        }
#if DSFF_HAS_SSE2
        const __m128 vcol = _mm_set_ps(1.0f, c2, c1, c0);
#endif
        for (int32_t j = cy0; j < cy1; ++j) {
            const float* r0 = img + static_cast<int64_t>(sy0[j]) * iw * 4;
            const float* r1 = img + static_cast<int64_t>(sy1[j]) * iw * 4;
            const float fyj = fy[j], gyj = gy[j];
            float* dr = rgb + static_cast<int64_t>(j - cy0) * cw * 3;
            float* da = alpha + static_cast<int64_t>(j - cy0) * cw;
#if DSFF_HAS_SSE2
            const __m128 vfy = _mm_set1_ps(fyj);
            const __m128 vgy = _mm_set1_ps(gyj);
            for (int32_t i = cx0; i < cx1; ++i) {
                const int32_t o0 = sx0[i], o1 = sx1[i];
                const int32_t di = i - cx0;
                if (r0[o0 + 3] == 0.0f && r0[o1 + 3] == 0.0f && r1[o0 + 3] == 0.0f && r1[o1 + 3] == 0.0f) {
                    dr[di * 3 + 0] = 0.0f;
                    dr[di * 3 + 1] = 0.0f;
                    dr[di * 3 + 2] = 0.0f;
                    da[di] = 0.0f;
                    continue;
                }
                const __m128 vfx = _mm_set1_ps(fx[i]);
                const __m128 vgx = _mm_set1_ps(gx[i]);
                const __m128 h0 = _mm_add_ps(_mm_mul_ps(_mm_loadu_ps(r0 + o0), vgx), _mm_mul_ps(_mm_loadu_ps(r0 + o1), vfx));
                const __m128 h1 = _mm_add_ps(_mm_mul_ps(_mm_loadu_ps(r1 + o0), vgx), _mm_mul_ps(_mm_loadu_ps(r1 + o1), vfx));
                const __m128 s = _mm_add_ps(_mm_mul_ps(h0, vgy), _mm_mul_ps(h1, vfy));
                const float sa = _mm_cvtss_f32(_mm_shuffle_ps(s, s, _MM_SHUFFLE(3, 3, 3, 3)));
                const float av = op_is_one ? sa : (sa * op_a);
                const __m128 out_v = _mm_mul_ps(_mm_mul_ps(s, vcol), _mm_set1_ps(av));
                alignas(16) float sc[4];
                _mm_store_ps(sc, out_v);
                dr[di * 3 + 0] = sc[0];
                dr[di * 3 + 1] = sc[1];
                dr[di * 3 + 2] = sc[2];
                da[di] = av;
            }
#else
            for (int32_t i = cx0; i < cx1; ++i) {
                const float fxi = fx[i], gxi = gx[i];
                const float* p00 = r0 + sx0[i];
                const float* p01 = r0 + sx1[i];
                const float* p10 = r1 + sx0[i];
                const float* p11 = r1 + sx1[i];
                const float s0 = (p00[0] * gxi + p01[0] * fxi) * gyj + (p10[0] * gxi + p11[0] * fxi) * fyj;
                const float s1 = (p00[1] * gxi + p01[1] * fxi) * gyj + (p10[1] * gxi + p11[1] * fxi) * fyj;
                const float s2 = (p00[2] * gxi + p01[2] * fxi) * gyj + (p10[2] * gxi + p11[2] * fxi) * fyj;
                const float s3 = (p00[3] * gxi + p01[3] * fxi) * gyj + (p10[3] * gxi + p11[3] * fxi) * fyj;
                const float av = op_is_one ? s3 : (s3 * op_a);
                const int32_t di = i - cx0;
                dr[di * 3 + 0] = (s0 * c0) * av;
                dr[di * 3 + 1] = (s1 * c1) * av;
                dr[di * 3 + 2] = (s2 * c2) * av;
                da[di] = av;
            }
#endif
        }
        free_sep();
        free_wxy();
        *out_y0 = ny0 + cy0;
        *out_x0 = nx0 + cx0;
        *out_h = ch;
        *out_w = cw;
        *is_const_out = 0;
        *rgb_out = rgb;
        *a_out = alpha;
        return 1;
    }

    // Rotated / sheared quad branch.
    // Helper: tight conservative x-span [xl, xh) on row j where 0 <= u <= 1 and 0 <= vm <= 1.
    const double du_dx = i00 / (scale * 100.0);
    const double dv_dx = i01 / (scale * 100.0);
    auto row_x_span = [&](int32_t j, int32_t& xl, int32_t& xh) -> bool {
        double lo = 0.0, hi = static_cast<double>(bw - 1);
        const double u0 = ((wx[0] * i00 + wy[j] * i10) + 50.0) / 100.0;
        const double v0 = ((wx[0] * i01 + wy[j] * i11) + 50.0) / 100.0;
        if (std::fabs(du_dx) > 1e-15) {
            double a = (0.0 - u0) / du_dx;
            double b = (1.0 - u0) / du_dx;
            if (a > b) std::swap(a, b);
            if (a - 2.0 > lo) lo = a - 2.0;
            if (b + 2.0 < hi) hi = b + 2.0;
        } else if (u0 < -1e-6 || u0 > 1.0 + 1e-6) {
            return false;
        }
        if (std::fabs(dv_dx) > 1e-15) {
            double a = (0.0 - v0) / dv_dx;
            double b = (1.0 - v0) / dv_dx;
            if (a > b) std::swap(a, b);
            if (a - 2.0 > lo) lo = a - 2.0;
            if (b + 2.0 < hi) hi = b + 2.0;
        } else if (v0 < -1e-6 || v0 > 1.0 + 1e-6) {
            return false;
        }
        if (lo > hi) return false;
        xl = static_cast<int32_t>(std::floor(lo));
        xh = static_cast<int32_t>(std::ceil(hi)) + 1;
        if (xl < 0) xl = 0;
        if (xh > bw) xh = bw;
        return xl < xh;
    };

    int32_t iy0 = bh, iy1 = 0, ix0 = bw, ix1 = 0;
    for (int32_t j = 0; j < bh; ++j) {
        int32_t xl, xh;
        if (!row_x_span(j, xl, xh)) continue;
        const double wy_i10 = wy[j] * i10;
        const double wy_i11 = wy[j] * i11;
        int32_t first_i = xh;
        for (int32_t i = xl; i < xh; ++i) {
            const double u = ((wx[i] * i00 + wy_i10) + 50.0) / 100.0;
            if (!(u >= 0.0 && u <= 1.0)) continue;
            const double vm = ((wx[i] * i01 + wy_i11) + 50.0) / 100.0;
            if (!(vm >= 0.0 && vm <= 1.0)) continue;
            first_i = i;
            break;
        }
        if (first_i >= xh) continue;
        int32_t last_i = first_i;
        for (int32_t i = xh - 1; i > first_i; --i) {
            const double u = ((wx[i] * i00 + wy_i10) + 50.0) / 100.0;
            if (!(u >= 0.0 && u <= 1.0)) continue;
            const double vm = ((wx[i] * i01 + wy_i11) + 50.0) / 100.0;
            if (!(vm >= 0.0 && vm <= 1.0)) continue;
            last_i = i;
            break;
        }
        if (j < iy0) iy0 = j;
        iy1 = j + 1;
        if (first_i < ix0) ix0 = first_i;
        if (last_i + 1 > ix1) ix1 = last_i + 1;
    }
    if (iy0 >= iy1 || ix0 >= ix1) {
        free_wxy();
        return 0;
    }

    const int32_t ch = iy1 - iy0;
    const int32_t cw = ix1 - ix0;
    const size_t npix = static_cast<size_t>(ch) * static_cast<size_t>(cw);
    float* rgb = static_cast<float*>(std::calloc(npix * 3, sizeof(float)));
    float* alpha = static_cast<float*>(std::calloc(npix, sizeof(float)));
    if (!rgb || !alpha) {
        std::free(rgb);
        std::free(alpha);
        free_wxy();
        return -1;
    }

    const float wf = static_cast<float>(iw);
    const float hf = static_cast<float>(ih);
    const int32_t wm1 = iw - 1;
    const int32_t hm1 = ih - 1;
    const float fpu = static_cast<float>(pu);
    const float fpv = static_cast<float>(pv);
    const float fsu = static_cast<float>(su);
    const float fsv = static_cast<float>(sv);
    const double dc0 = static_cast<double>(c0);
    const double dc1 = static_cast<double>(c1);
    const double dc2 = static_cast<double>(c2);
    const double dop = static_cast<double>(op_a);
    const float cr0 = c0 * op_a;
    const float cr1 = c1 * op_a;
    const float cr2 = c2 * op_a;

    for (int32_t j = iy0; j < iy1; ++j) {
        int32_t xl, xh;
        if (!row_x_span(j, xl, xh)) continue;
        if (xl < ix0) xl = ix0;
        if (xh > ix1) xh = ix1;
        const double wy_i10 = wy[j] * i10;
        const double wy_i11 = wy[j] * i11;
        float* dr = rgb + static_cast<int64_t>(j - iy0) * cw * 3;
        float* da = alpha + static_cast<int64_t>(j - iy0) * cw;
        for (int32_t i = xl; i < xh; ++i) {
            const double u = ((wx[i] * i00 + wy_i10) + 50.0) / 100.0;
            if (!(u >= 0.0 && u <= 1.0)) continue;
            const double vm = ((wx[i] * i01 + wy_i11) + 50.0) / 100.0;
            if (!(vm >= 0.0 && vm <= 1.0)) continue;
            const int32_t di = i - ix0;
            if (!img) {
                dr[di * 3 + 0] = cr0;
                dr[di * 3 + 1] = cr1;
                dr[di * 3 + 2] = cr2;
                da[di] = op_a;
                continue;
            }
            const float uf = static_cast<float>(u);
            const float vf = static_cast<float>(vm);
            float uc = has_xform ? (fsu * (uf + fpu)) : uf;
            float vc = has_xform ? (1.0f - fsv * (vf + fpv)) : (1.0f - vf);
            uc = uc < 0.0f ? 0.0f : (uc > 1.0f ? 1.0f : uc);
            vc = vc < 0.0f ? 0.0f : (vc > 1.0f ? 1.0f : vc);
            const float sx = uc * wf - 0.5f;
            const float sy = vc * hf - 0.5f;
            const int32_t xi = (sx < 0.0f) ? -1 : static_cast<int32_t>(sx);
            const int32_t yi = (sy < 0.0f) ? -1 : static_cast<int32_t>(sy);
            const double dfx = static_cast<double>(sx) - static_cast<double>(xi);
            const double dfy = static_cast<double>(sy) - static_cast<double>(yi);
            const double dgx = 1.0 - dfx;
            const double dgy = 1.0 - dfy;
            const int32_t rx0 = xi < 0 ? 0 : (xi > wm1 ? wm1 : xi);
            const int32_t rx1 = (xi + 1) < 0 ? 0 : ((xi + 1) > wm1 ? wm1 : (xi + 1));
            const int32_t ry0 = yi < 0 ? 0 : (yi > hm1 ? hm1 : yi);
            const int32_t ry1 = (yi + 1) < 0 ? 0 : ((yi + 1) > hm1 ? hm1 : (yi + 1));
            const float* p00 = img + (static_cast<int64_t>(ry0) * iw + rx0) * 4;
            const float* p01 = img + (static_cast<int64_t>(ry0) * iw + rx1) * 4;
            const float* p10 = img + (static_cast<int64_t>(ry1) * iw + rx0) * 4;
            const float* p11 = img + (static_cast<int64_t>(ry1) * iw + rx1) * 4;
            if (p00[3] == 0.0f && p01[3] == 0.0f && p10[3] == 0.0f && p11[3] == 0.0f) continue;
            double s3 = (static_cast<double>(p00[3]) * dgx) * dgy;
            s3 += (static_cast<double>(p01[3]) * dfx) * dgy;
            s3 += (static_cast<double>(p10[3]) * dgx) * dfy;
            s3 += (static_cast<double>(p11[3]) * dfx) * dfy;
            const double ai = s3 * dop;
            if (ai == 0.0) continue;
#if DSFF_HAS_SSE2
            const __m128d vdgx = _mm_set1_pd(dgx);
            const __m128d vdfx = _mm_set1_pd(dfx);
            const __m128d vdgy = _mm_set1_pd(dgy);
            const __m128d vdfy = _mm_set1_pd(dfy);
            const __m128d a00 = _mm_cvtps_pd(_mm_loadu_ps(p00));
            const __m128d a01 = _mm_cvtps_pd(_mm_loadu_ps(p01));
            const __m128d a10 = _mm_cvtps_pd(_mm_loadu_ps(p10));
            const __m128d a11 = _mm_cvtps_pd(_mm_loadu_ps(p11));
            __m128d s01 = _mm_mul_pd(_mm_mul_pd(a00, vdgx), vdgy);
            s01 = _mm_add_pd(s01, _mm_mul_pd(_mm_mul_pd(a01, vdfx), vdgy));
            s01 = _mm_add_pd(s01, _mm_mul_pd(_mm_mul_pd(a10, vdgx), vdfy));
            s01 = _mm_add_pd(s01, _mm_mul_pd(_mm_mul_pd(a11, vdfx), vdfy));
            const __m128d vres01 = _mm_mul_pd(_mm_mul_pd(s01, _mm_set_pd(dc1, dc0)), _mm_set1_pd(ai));
            alignas(16) double r01[2];
            _mm_store_pd(r01, vres01);
            double s2 = (static_cast<double>(p00[2]) * dgx) * dgy;
            s2 += (static_cast<double>(p01[2]) * dfx) * dgy;
            s2 += (static_cast<double>(p10[2]) * dgx) * dfy;
            s2 += (static_cast<double>(p11[2]) * dfx) * dfy;
            dr[di * 3 + 0] = static_cast<float>(r01[0]);
            dr[di * 3 + 1] = static_cast<float>(r01[1]);
            dr[di * 3 + 2] = static_cast<float>((s2 * dc2) * ai);
            da[di] = static_cast<float>(ai);
#else
            double s0 = (static_cast<double>(p00[0]) * dgx) * dgy;
            s0 += (static_cast<double>(p01[0]) * dfx) * dgy;
            s0 += (static_cast<double>(p10[0]) * dgx) * dfy;
            s0 += (static_cast<double>(p11[0]) * dfx) * dfy;
            double s1 = (static_cast<double>(p00[1]) * dgx) * dgy;
            s1 += (static_cast<double>(p01[1]) * dfx) * dgy;
            s1 += (static_cast<double>(p10[1]) * dgx) * dfy;
            s1 += (static_cast<double>(p11[1]) * dfx) * dfy;
            double s2 = (static_cast<double>(p00[2]) * dgx) * dgy;
            s2 += (static_cast<double>(p01[2]) * dfx) * dgy;
            s2 += (static_cast<double>(p10[2]) * dgx) * dfy;
            s2 += (static_cast<double>(p11[2]) * dfx) * dfy;
            dr[di * 3 + 0] = static_cast<float>((s0 * dc0) * ai);
            dr[di * 3 + 1] = static_cast<float>((s1 * dc1) * ai);
            dr[di * 3 + 2] = static_cast<float>((s2 * dc2) * ai);
            da[di] = static_cast<float>(ai);
#endif
        }
    }

    free_wxy();
    *out_y0 = y0 + iy0;
    *out_x0 = x0 + ix0;
    *out_h = ch;
    *out_w = cw;
    *is_const_out = 0;
    *rgb_out = rgb;
    *a_out = alpha;
    return 1;
}

// 15. Exact batch C++ translation of digital_dash.py:_edge_tjunction_hits.
// edges: (n_edges, 4) float64 [ax, ay, bx, by]
// xs, ys: (n_pts,) float64 sorted by x; orig_ids: (n_pts,) int32
// ys_y, xs_y: optional (n_pts,) float64 sorted by y; orig_y: optional (n_pts,) int32
// offsets_out: (n_edges + 1,) int64 (caller allocated)
// hit_x_out, hit_y_out: malloc'd output arrays (free via dsff_accel_free); returns total hit count or < 0 on error.
DSFF_API int64_t dsff_dash_tjunction_hits(
    const double* edges,
    int64_t n_edges,
    const double* xs,
    const double* ys,
    const int32_t* orig_ids,
    const double* ys_y,
    const double* xs_y,
    const int32_t* orig_y,
    int64_t n_pts,
    int64_t* offsets_out,
    double** hit_x_out,
    double** hit_y_out
) {
    if (!offsets_out || !hit_x_out || !hit_y_out || n_edges < 0 || n_pts < 0) return -2;
    *hit_x_out = nullptr;
    *hit_y_out = nullptr;
    offsets_out[0] = 0;
    if (n_edges == 0) return 0;
    if (!edges) return -2;
    if (n_pts == 0) {
        for (int64_t e = 0; e < n_edges; ++e) offsets_out[e + 1] = 0;
        return 0;
    }
    if (!xs || !ys || !orig_ids) return -2;
    const bool has_y = (ys_y != nullptr && xs_y != nullptr && orig_y != nullptr);

    struct TjHit {
        double t;
        int32_t orig_id;
        double cx;
        double cy;
    };
    PodBuf<TjHit> ehits;
    PodBuf<double> hx;
    PodBuf<double> hy;

    for (int64_t e = 0; e < n_edges; ++e) {
        const double ax = edges[e * 4 + 0];
        const double ay = edges[e * 4 + 1];
        const double bx = edges[e * 4 + 2];
        const double by = edges[e * 4 + 3];
        const double dx = bx - ax;
        const double dy = by - ay;
        const double seg2 = dx * dx + dy * dy;
        if (seg2 < 1e-12) {
            offsets_out[e + 1] = hx.len;
            continue;
        }
        const double seg = std::sqrt(seg2);
        const double xlo = (ax <= bx) ? ax : bx;
        const double xhi = (ax <= bx) ? bx : ax;
        const double ylo = (ay <= by) ? ay : by;
        const double yhi = (ay <= by) ? by : ay;

        ehits.len = 0;
        if (has_y && std::fabs(dy) < std::fabs(dx)) {
            const int64_t lo_i = std::lower_bound(ys_y, ys_y + n_pts, ylo - 1e-6) - ys_y;
            const int64_t hi_i = std::upper_bound(ys_y, ys_y + n_pts, yhi + 1e-6) - ys_y;
            const double xlo_t = xlo - 1e-6;
            const double xhi_t = xhi + 1e-6;
            for (int64_t k = lo_i; k < hi_i; ++k) {
                const double cx = xs_y[k];
                if (cx < xlo_t || cx > xhi_t) continue;
                const double cy = ys_y[k];
                if (std::fabs((cx - ax) * dy - (cy - ay) * dx) / seg >= 1e-5) continue;
                const double t = ((cx - ax) * dx + (cy - ay) * dy) / seg2;
                if (t > 1e-5 && t < 1.0 - 1e-5) {
                    if (!ehits.push({t, orig_y[k], cx, cy})) {
                        ehits.destroy();
                        hx.destroy();
                        hy.destroy();
                        return -1;
                    }
                }
            }
        } else {
            const int64_t lo_i = std::lower_bound(xs, xs + n_pts, xlo - 1e-6) - xs;
            const int64_t hi_i = std::upper_bound(xs, xs + n_pts, xhi + 1e-6) - xs;
            const double ylo_t = ylo - 1e-6;
            const double yhi_t = yhi + 1e-6;
            for (int64_t k = lo_i; k < hi_i; ++k) {
                const double cy = ys[k];
                if (cy < ylo_t || cy > yhi_t) continue;
                const double cx = xs[k];
                if (std::fabs((cx - ax) * dy - (cy - ay) * dx) / seg >= 1e-5) continue;
                const double t = ((cx - ax) * dx + (cy - ay) * dy) / seg2;
                if (t > 1e-5 && t < 1.0 - 1e-5) {
                    if (!ehits.push({t, orig_ids[k], cx, cy})) {
                        ehits.destroy();
                        hx.destroy();
                        hy.destroy();
                        return -1;
                    }
                }
            }
        }

        if (ehits.len > 1) {
            std::sort(ehits.data, ehits.data + ehits.len, [](const TjHit& a, const TjHit& b) {
                if (a.t != b.t) return a.t < b.t;
                if (a.orig_id != b.orig_id) return a.orig_id < b.orig_id;
                if (a.cx != b.cx) return a.cx < b.cx;
                return a.cy < b.cy;
            });
        }
        for (int64_t j = 0; j < ehits.len; ++j) {
            if (!hx.push(ehits.data[j].cx) || !hy.push(ehits.data[j].cy)) {
                ehits.destroy();
                hx.destroy();
                hy.destroy();
                return -1;
            }
        }
        offsets_out[e + 1] = hx.len;
    }

    ehits.destroy();
    const int64_t total = hx.len;
    *hit_x_out = hx.release();
    *hit_y_out = hy.release();
    return total;
}

// 16. Exact bit-for-bit replacement for dash_scene.edram_to_srgb_u8 (supports strided 3D RGB slices).
// src: (h, w, ch) with row stride src_row_stride_elems; lut: (lut_size,) uint8; dst: (h, w, ch) with dst_row_stride_elems.
DSFF_API int32_t dsff_dash_edram_to_srgb_u8(
    const float* src,
    int64_t src_row_stride_elems,
    int32_t h,
    int64_t row_elems,
    const uint8_t* lut,
    int32_t lut_size,
    uint8_t* dst,
    int64_t dst_row_stride_elems
) {
    if (h < 0 || row_elems < 0 || lut_size <= 0) return -2;
    if (h == 0 || row_elems == 0) return 0;
    if (!src || !lut || !dst) return -2;
    const float scale = static_cast<float>(lut_size - 1);
#if DSFF_HAS_SSE2
    const __m128 vzero = _mm_setzero_ps();
    const __m128 vone = _mm_set1_ps(1.0f);
    const __m128 vscale = _mm_set1_ps(scale);
    const __m128 vhalf = _mm_set1_ps(0.5f);
    const __m128i vlut0 = _mm_set1_epi8(static_cast<char>(lut[0]));
#endif
    for (int32_t y = 0; y < h; ++y) {
        const float* s = src + static_cast<int64_t>(y) * src_row_stride_elems;
        uint8_t* d = dst + static_cast<int64_t>(y) * dst_row_stride_elems;
        int64_t i = 0;
#if DSFF_HAS_SSE2
        for (; i + 16 <= row_elems; i += 16) {
            __m128 v0 = _mm_loadu_ps(s + i + 0);
            __m128 v1 = _mm_loadu_ps(s + i + 4);
            __m128 v2 = _mm_loadu_ps(s + i + 8);
            __m128 v3 = _mm_loadu_ps(s + i + 12);
            const __m128 z = _mm_and_ps(
                _mm_and_ps(_mm_cmpeq_ps(v0, vzero), _mm_cmpeq_ps(v1, vzero)),
                _mm_and_ps(_mm_cmpeq_ps(v2, vzero), _mm_cmpeq_ps(v3, vzero))
            );
            if (_mm_movemask_ps(z) == 0xF) {
                _mm_storeu_si128(reinterpret_cast<__m128i*>(d + i), vlut0);
                continue;
            }
            v0 = _mm_min_ps(_mm_max_ps(v0, vzero), vone);
            v1 = _mm_min_ps(_mm_max_ps(v1, vzero), vone);
            v2 = _mm_min_ps(_mm_max_ps(v2, vzero), vone);
            v3 = _mm_min_ps(_mm_max_ps(v3, vzero), vone);
            alignas(16) int32_t iv[16];
            _mm_store_si128(reinterpret_cast<__m128i*>(iv + 0), _mm_cvttps_epi32(_mm_add_ps(_mm_mul_ps(v0, vscale), vhalf)));
            _mm_store_si128(reinterpret_cast<__m128i*>(iv + 4), _mm_cvttps_epi32(_mm_add_ps(_mm_mul_ps(v1, vscale), vhalf)));
            _mm_store_si128(reinterpret_cast<__m128i*>(iv + 8), _mm_cvttps_epi32(_mm_add_ps(_mm_mul_ps(v2, vscale), vhalf)));
            _mm_store_si128(reinterpret_cast<__m128i*>(iv + 12), _mm_cvttps_epi32(_mm_add_ps(_mm_mul_ps(v3, vscale), vhalf)));
            for (int k = 0; k < 16; ++k) d[i + k] = lut[iv[k]];
        }
        for (; i + 4 <= row_elems; i += 4) {
            __m128 v = _mm_loadu_ps(s + i);
            v = _mm_min_ps(_mm_max_ps(v, vzero), vone);
            const __m128i idx = _mm_cvttps_epi32(_mm_add_ps(_mm_mul_ps(v, vscale), vhalf));
            alignas(16) int32_t iv[4];
            _mm_store_si128(reinterpret_cast<__m128i*>(iv), idx);
            d[i + 0] = lut[iv[0]];
            d[i + 1] = lut[iv[1]];
            d[i + 2] = lut[iv[2]];
            d[i + 3] = lut[iv[3]];
        }
#endif
        for (; i < row_elems; ++i) {
            float v = s[i];
            if (!(v >= 0.0f)) v = 0.0f;
            else if (v > 1.0f) v = 1.0f;
            const int32_t idx = static_cast<int32_t>(v * scale + 0.5f);
            d[i] = lut[idx];
        }
    }
    return 0;
}

// 17. Exact 2x2 box-filter float32 downsample matching digital_dash._downsample_canvas (ss=2).
// src: (out_h*2, out_w*2, ch) with row stride src_row_stride_px * ch; dst: (out_h, out_w, ch) contiguous.
DSFF_API int32_t dsff_dash_downsample_2x2(
    const float* src,
    int64_t src_row_stride_px,
    int32_t out_h,
    int32_t out_w,
    int32_t ch,
    float* dst
) {
    if (out_h < 0 || out_w < 0 || ch <= 0) return -2;
    if (out_h == 0 || out_w == 0) return 0;
    if (!src || !dst) return -2;
    const int64_t stride = src_row_stride_px * ch;
    for (int32_t y = 0; y < out_h; ++y) {
        const float* r0 = src + static_cast<int64_t>(y * 2) * stride;
        const float* r1 = r0 + stride;
        float* d = dst + static_cast<int64_t>(y) * out_w * ch;
        if (ch == 3) {
            int32_t x = 0;
#if DSFF_HAS_SSE2
            const __m128 vq = _mm_set1_ps(0.25f);
            // Process 4 output pixels (12 floats = 3 XMMs) per iteration from 8 input pixels (24 floats).
            for (; x + 4 <= out_w; x += 4) {
                const int64_t sx = static_cast<int64_t>(x * 2) * 3;
                const int64_t dx = static_cast<int64_t>(x) * 3;
                // Pixel 0: sx+0..2 + sx+3..5, Pixel 1: sx+6..8 + sx+9..11, etc.
                // Load pairs (a0, a1) per pixel (3 floats + 1 extra lane, safe because x+4 <= out_w => sx+24 <= 2*out_w*3).
                // For pixel 3 (sx+18..23), sx+21..24 would read 1 float past end on last pixel, so do x+5 <= out_w for SSE2.
                if (x + 5 > out_w) break;
                auto box1 = [&](const float* p0, const float* p1) -> __m128 {
                    const __m128 a = _mm_add_ps(_mm_loadu_ps(p0), _mm_loadu_ps(p0 + 3));
                    const __m128 b = _mm_add_ps(_mm_add_ps(a, _mm_loadu_ps(p1)), _mm_loadu_ps(p1 + 3));
                    return _mm_mul_ps(b, vq);
                };
                const __m128 v0 = box1(r0 + sx + 0, r1 + sx + 0);
                const __m128 v1 = box1(r0 + sx + 6, r1 + sx + 6);
                const __m128 v2 = box1(r0 + sx + 12, r1 + sx + 12);
                const __m128 v3 = box1(r0 + sx + 18, r1 + sx + 18);
                // Store 3 floats each (overlapping storeu_ps by 1 float, safe since dx+16 <= out_w*3 when x+5 <= out_w).
                _mm_storeu_ps(d + dx + 0, v0);
                _mm_storeu_ps(d + dx + 3, v1);
                _mm_storeu_ps(d + dx + 6, v2);
                _mm_storeu_ps(d + dx + 9, v3);
            }
#endif
            for (; x < out_w; ++x) {
                const int64_t sx0 = static_cast<int64_t>(x * 2) * 3;
                const int64_t sx1 = sx0 + 3;
                const int64_t dx = static_cast<int64_t>(x) * 3;
                // Match dash_scene._downsample_canvas (tail != ()): (((r00 + r01) + r10) + r11) * 0.25f
                d[dx + 0] = (((r0[sx0 + 0] + r0[sx1 + 0]) + r1[sx0 + 0]) + r1[sx1 + 0]) * 0.25f;
                d[dx + 1] = (((r0[sx0 + 1] + r0[sx1 + 1]) + r1[sx0 + 1]) + r1[sx1 + 1]) * 0.25f;
                d[dx + 2] = (((r0[sx0 + 2] + r0[sx1 + 2]) + r1[sx0 + 2]) + r1[sx1 + 2]) * 0.25f;
            }
        } else {
            for (int32_t x = 0; x < out_w; ++x) {
                const int64_t sx0 = static_cast<int64_t>(x * 2) * ch;
                const int64_t sx1 = sx0 + ch;
                const int64_t dx = static_cast<int64_t>(x) * ch;
                for (int32_t c = 0; c < ch; ++c) {
                    d[dx + c] = ((r0[sx0 + c] + r0[sx1 + c]) + (r1[sx0 + c] + r1[sx1 + c])) * 0.25f;
                }
            }
        }
    }
    return 0;
}

// 18. Exact fused static_detail kernel: replaces 2 full _blur passes + Python prep with 1 fused blur.
// Matches digital_dash.static_detail(base, ev_step, shown, c) bit-for-bit.
DSFF_API int32_t dsff_dash_static_detail(
    const float* base,
    int32_t h,
    int32_t w,
    int32_t base_ch,
    const int32_t* ev_step0,
    const uint8_t* shown,
    const float* k,
    int32_t m,
    float detail_thresh,
    uint8_t* out
) {
    if (h < 0 || w < 0 || base_ch < 3 || m <= 0 || (m & 1) == 0) return -2;
    if (h == 0 || w == 0) return 0;
    if (!base || !ev_step0 || !shown || !k || !out) return -2;

    std::memset(out, 0, static_cast<size_t>(h) * static_cast<size_t>(w));

    int32_t ly0 = h, ly1 = 0, lx0 = w, lx1 = 0;
    for (int32_t y = 0; y < h; ++y) {
        const int32_t* er = ev_step0 + static_cast<int64_t>(y) * w;
        int32_t first_x = -1, last_x = -1;
        for (int32_t x = 0; x < w; ++x) {
            if (er[x] >= 0) {
                first_x = x;
                break;
            }
        }
        if (first_x < 0) continue;
        for (int32_t x = w - 1; x >= first_x; --x) {
            if (er[x] >= 0) {
                last_x = x;
                break;
            }
        }
        if (y < ly0) ly0 = y;
        ly1 = y + 1;
        if (first_x < lx0) lx0 = first_x;
        if (last_x + 1 > lx1) lx1 = last_x + 1;
    }
    if (ly0 >= ly1 || lx0 >= lx1) return 0;

    const int32_t r = (m - 1) / 2;
    const int32_t oy0 = std::max<int32_t>(0, ly0 - r);
    const int32_t oy1 = std::min<int32_t>(h, ly1 + r);
    const int32_t ox0 = std::max<int32_t>(0, lx0 - r);
    const int32_t ox1 = std::min<int32_t>(w, lx1 + r);
    const int32_t iy0 = std::max<int32_t>(0, oy0 - r);
    const int32_t iy1 = std::min<int32_t>(h, oy1 + r);
    const int32_t ix0 = std::max<int32_t>(0, ox0 - r);
    const int32_t ix1 = std::min<int32_t>(w, ox1 + r);

    const int32_t oh = oy1 - oy0;
    const int32_t ow = ox1 - ox0;
    const int32_t ih = iy1 - iy0;
    const int32_t iw = ix1 - ix0;
    const int32_t top_pad = r - (oy0 - iy0);
    const int32_t bot_pad = r - (iy1 - oy1);
    const int32_t left_pad = r - (ox0 - ix0);
    const int32_t right_pad = r - (ix1 - ox1);

    const int32_t ph = top_pad + ih + bot_pad;
    const int32_t p1w = left_pad + iw + right_pad;
    const int64_t row_elems = static_cast<int64_t>(iw) * 2;
    const int64_t p1_elems = static_cast<int64_t>(p1w) * 2;
    const int64_t left_elems = static_cast<int64_t>(left_pad) * 2;
    const int64_t right_elems = static_cast<int64_t>(right_pad) * 2;

    float* p0 = static_cast<float*>(std::calloc(static_cast<size_t>(ph) * static_cast<size_t>(row_elems), sizeof(float)));
    float* row_tmp = static_cast<float*>(std::malloc(static_cast<size_t>(p1_elems) * 4 * sizeof(float)));
    float* h_ones = static_cast<float*>(std::malloc(static_cast<size_t>(ow) * sizeof(float)));
    if (!p0 || !row_tmp || !h_ones) {
        std::free(p0);
        std::free(row_tmp);
        std::free(h_ones);
        return -1;
    }

    std::vector<int32_t> blk_lo(static_cast<size_t>((row_elems + 3) / 4), ph);
    std::vector<int32_t> blk_hi(static_cast<size_t>((row_elems + 3) / 4), -1);
    for (int32_t y = 0; y < ih; ++y) {
        const int32_t gy = iy0 + y;
        const int32_t py = top_pad + y;
        const int32_t* er = ev_step0 + static_cast<int64_t>(gy) * w + ix0;
        const float* br = base + (static_cast<int64_t>(gy) * w + ix0) * base_ch;
        float* dst = p0 + static_cast<int64_t>(py) * row_elems;
        for (int32_t x = 0; x < iw; ++x) {
            if (er[x] >= 0) {
                const float* px = br + static_cast<int64_t>(x) * base_ch;
                dst[x * 2 + 0] = (px[0] * 0.299f + px[1] * 0.587f) + px[2] * 0.114f;
                dst[x * 2 + 1] = 1.0f;
                const size_t bi = static_cast<size_t>((x * 2) >> 2);
                if (py < blk_lo[bi]) blk_lo[bi] = py;
                if (py > blk_hi[bi]) blk_hi[bi] = py;
            }
        }
    }

    for (int32_t ri = 0; ri < 4; ++ri) {
        float* rt = row_tmp + ri * p1_elems;
        if (left_elems) std::memset(rt, 0, static_cast<size_t>(left_elems) * sizeof(float));
        if (right_elems) std::memset(rt + left_elems + row_elems, 0, static_cast<size_t>(right_elems) * sizeof(float));
    }

    std::vector<float> v_ones(static_cast<size_t>(oh));
    for (int32_t y = 0; y < oh; ++y) {
        float acc = 0.0f;
        for (int32_t t = 0; t < m; ++t) {
            const int32_t py = y + t;
            if (py >= top_pad && py < top_pad + ih) {
                acc += k[t];
            }
        }
        v_ones[static_cast<size_t>(y)] = acc;
    }

    // Precompute per-row candidate span [cand_x0[y], cand_x1[y]) where shown && ev_step0 < 0.
    std::vector<int32_t> cand_x0(static_cast<size_t>(oh), ow);
    std::vector<int32_t> cand_x1(static_cast<size_t>(oh), 0);
    for (int32_t y = 0; y < oh; ++y) {
        const int32_t gy = oy0 + y;
        const uint8_t* sh_row = shown + static_cast<int64_t>(gy) * w + ox0;
        const int32_t* ev_row = ev_step0 + static_cast<int64_t>(gy) * w + ox0;
        int32_t first_c = -1, last_c = -1;
        for (int32_t x = 0; x < ow; ++x) {
            if (sh_row[x] && ev_row[x] < 0) {
                first_c = x;
                break;
            }
        }
        if (first_c < 0) continue;
        for (int32_t x = ow - 1; x >= first_c; --x) {
            if (sh_row[x] && ev_row[x] < 0) {
                last_c = x;
                break;
            }
        }
        cand_x0[static_cast<size_t>(y)] = first_c;
        cand_x1[static_cast<size_t>(y)] = last_c + 1;
    }

#if DSFF_HAS_SSE2
    const __m128 vzero = _mm_setzero_ps();
#endif
    std::vector<int32_t> nz_pref(static_cast<size_t>(p1w) + 1);
    for (int32_t y0 = 0; y0 < oh; y0 += 4) {
        const int32_t n_rows = (y0 + 4 <= oh) ? 4 : (oh - y0);
        int32_t blk_cx0 = ow, blk_cx1 = 0;
        for (int32_t ri = 0; ri < n_rows; ++ri) {
            const int32_t cx0 = cand_x0[static_cast<size_t>(y0 + ri)];
            const int32_t cx1 = cand_x1[static_cast<size_t>(y0 + ri)];
            if (cx0 < cx1) {
                if (cx0 < blk_cx0) blk_cx0 = cx0;
                if (cx1 > blk_cx1) blk_cx1 = cx1;
            }
        }
        if (blk_cx0 >= blk_cx1) continue;
        // Columns in [0, iw) needed by horizontal convolution over x in [blk_cx0, blk_cx1).
        const int32_t col_x0 = std::max<int32_t>(0, blk_cx0 - left_pad);
        const int32_t col_x1 = std::min<int32_t>(iw, blk_cx1 + m - 1 - left_pad);
        const int64_t e_start = (static_cast<int64_t>(col_x0) * 2) & ~int64_t{3};
        const int64_t e_end = std::min<int64_t>(row_elems, ((static_cast<int64_t>(col_x1) * 2) + 3) & ~int64_t{3});
        float* mids[4] = {
            row_tmp + 0 * p1_elems + left_elems,
            row_tmp + 1 * p1_elems + left_elems,
            row_tmp + 2 * p1_elems + left_elems,
            row_tmp + 3 * p1_elems + left_elems,
        };
        int64_t e = e_start;
#if DSFF_HAS_SSE2
        for (; e + 4 <= e_end; e += 4) {
            const size_t bi = static_cast<size_t>(e >> 2);
            const int32_t blo = blk_lo[bi];
            const int32_t bhi = blk_hi[bi];
            if (bhi < y0 || blo >= y0 + n_rows - 1 + m) {
                for (int32_t r_i = 0; r_i < n_rows; ++r_i) _mm_storeu_ps(mids[r_i] + e, vzero);
                continue;
            }
            const int32_t s_lo = std::max<int32_t>(0, blo - y0);
            const int32_t s_hi = std::min<int32_t>(m + n_rows - 1, bhi - y0 + 1);
            if (n_rows == 4 && m >= 4) {
                __m128 a0 = vzero, a1 = vzero, a2 = vzero, a3 = vzero;
                const float* src = p0 + static_cast<int64_t>(y0 + s_lo) * row_elems + e;
                for (int32_t s = s_lo; s < s_hi; ++s) {
                    const __m128 v = _mm_loadu_ps(src);
                    if (s < m) a0 = _mm_add_ps(a0, _mm_mul_ps(v, _mm_set1_ps(k[s])));
                    if (s >= 1 && s - 1 < m) a1 = _mm_add_ps(a1, _mm_mul_ps(v, _mm_set1_ps(k[s - 1])));
                    if (s >= 2 && s - 2 < m) a2 = _mm_add_ps(a2, _mm_mul_ps(v, _mm_set1_ps(k[s - 2])));
                    if (s >= 3) a3 = _mm_add_ps(a3, _mm_mul_ps(v, _mm_set1_ps(k[s - 3])));
                    src += row_elems;
                }
                _mm_storeu_ps(mids[0] + e, a0);
                _mm_storeu_ps(mids[1] + e, a1);
                _mm_storeu_ps(mids[2] + e, a2);
                _mm_storeu_ps(mids[3] + e, a3);
            } else {
                for (int32_t r_i = 0; r_i < n_rows; ++r_i) {
                    __m128 acc = vzero;
                    const int32_t t0 = std::max<int32_t>(0, blo - (y0 + r_i));
                    const int32_t t1 = std::min<int32_t>(m, bhi - (y0 + r_i) + 1);
                    const float* src = p0 + static_cast<int64_t>(y0 + r_i + t0) * row_elems + e;
                    for (int32_t t = t0; t < t1; ++t) {
                        acc = _mm_add_ps(acc, _mm_mul_ps(_mm_loadu_ps(src), _mm_set1_ps(k[t])));
                        src += row_elems;
                    }
                    _mm_storeu_ps(mids[r_i] + e, acc);
                }
            }
        }
#endif
        for (; e < e_end; ++e) {
            for (int32_t r_i = 0; r_i < n_rows; ++r_i) {
                float acc = 0.0f;
                const float* src = p0 + static_cast<int64_t>(y0 + r_i) * row_elems + e;
                for (int32_t t = 0; t < m; ++t) {
                    acc += (*src) * k[t];
                    src += row_elems;
                }
                mids[r_i][e] = acc;
            }
        }

        for (int32_t ri = 0; ri < n_rows; ++ri) {
            const int32_t y = y0 + ri;
            const int32_t rx0 = cand_x0[static_cast<size_t>(y)];
            const int32_t rx1 = cand_x1[static_cast<size_t>(y)];
            if (rx0 >= rx1) continue;
            const int32_t gy = oy0 + y;
            const float* rt = row_tmp + ri * p1_elems;
            const uint8_t* sh_row = shown + static_cast<int64_t>(gy) * w + ox0;
            const int32_t* ev_row = ev_step0 + static_cast<int64_t>(gy) * w + ox0;
            const float* br_row = base + (static_cast<int64_t>(gy) * w + ox0) * base_ch;
            uint8_t* out_row = out + static_cast<int64_t>(gy) * w + ox0;

            const float vo = v_ones[static_cast<size_t>(y)];
            float h_inner = 0.0f;
            for (int32_t t = 0; t < m; ++t) h_inner += vo * k[t];
            if (h_inner < 1e-6f) h_inner = 1e-6f;
            const int32_t x_in0 = std::min<int32_t>(rx1, std::max<int32_t>(rx0, left_pad));
            const int32_t x_in1 = std::max<int32_t>(x_in0, std::min<int32_t>(rx1, left_pad + iw - m + 1));
            for (int32_t x = rx0; x < x_in0; ++x) {
                float acc = 0.0f;
                for (int32_t t = 0; t < m; ++t) {
                    const int32_t px = x + t;
                    if (px >= left_pad && px < left_pad + iw) acc += vo * k[t];
                }
                h_ones[x] = acc > 1e-6f ? acc : 1e-6f;
            }
            for (int32_t x = x_in0; x < x_in1; ++x) h_ones[x] = h_inner;
            for (int32_t x = x_in1; x < rx1; ++x) {
                float acc = 0.0f;
                for (int32_t t = 0; t < m; ++t) {
                    const int32_t px = x + t;
                    if (px >= left_pad && px < left_pad + iw) acc += vo * k[t];
                }
                h_ones[x] = acc > 1e-6f ? acc : 1e-6f;
            }

            // Prefix count of nonzero vertical-blur lit weights over [rx0, rx1 + m - 1).
            const int32_t p_lo = rx0;
            const int32_t p_hi = rx1 + m - 1;
            int32_t acc_nz = 0;
            nz_pref[static_cast<size_t>(p_lo)] = 0;
            for (int32_t px = p_lo; px < p_hi; ++px) {
                if (rt[static_cast<int64_t>(px) * 2 + 1] != 0.0f) ++acc_nz;
                nz_pref[static_cast<size_t>(px) + 1] = acc_nz;
            }
            if (acc_nz == 0) continue;

            int32_t x = rx0;
#if DSFF_HAS_SSE2
            for (; x + 8 <= rx1; x += 8) {
                if (nz_pref[static_cast<size_t>(x + 7 + m)] == nz_pref[static_cast<size_t>(x)]) continue;
                bool any_cand = false;
                for (int32_t j = 0; j < 8; ++j) {
                    if (sh_row[x + j] && ev_row[x + j] < 0) {
                        any_cand = true;
                        break;
                    }
                }
                if (!any_cand) continue;
                __m128 a0 = vzero, a1 = vzero, a2 = vzero, a3 = vzero;
                const float* src = rt + static_cast<int64_t>(x) * 2;
                for (int32_t t = 0; t < m; ++t) {
                    const __m128 vk = _mm_set1_ps(k[t]);
                    a0 = _mm_add_ps(a0, _mm_mul_ps(_mm_loadu_ps(src + 0), vk));
                    a1 = _mm_add_ps(a1, _mm_mul_ps(_mm_loadu_ps(src + 4), vk));
                    a2 = _mm_add_ps(a2, _mm_mul_ps(_mm_loadu_ps(src + 8), vk));
                    a3 = _mm_add_ps(a3, _mm_mul_ps(_mm_loadu_ps(src + 12), vk));
                    src += 2;
                }
                alignas(16) float v[16];
                _mm_store_ps(v + 0, a0);
                _mm_store_ps(v + 4, a1);
                _mm_store_ps(v + 8, a2);
                _mm_store_ps(v + 12, a3);
                for (int32_t j = 0; j < 8; ++j) {
                    const int32_t xj = x + j;
                    if (!sh_row[xj] || ev_row[xj] >= 0) continue;
                    const float acc_lum = v[j * 2 + 0];
                    const float acc_lit = v[j * 2 + 1];
                    if ((acc_lit / h_ones[xj]) <= 0.01f) continue;
                    const float near_v = acc_lum / (acc_lit > 1e-6f ? acc_lit : 1e-6f);
                    const float* px = br_row + static_cast<int64_t>(xj) * base_ch;
                    const float lum = (px[0] * 0.299f + px[1] * 0.587f) + px[2] * 0.114f;
                    if (std::fabs(lum - near_v) >= detail_thresh) {
                        out_row[xj] = 1;
                    }
                }
            }
#endif
            for (; x < rx1; ++x) {
                if (!sh_row[x] || ev_row[x] >= 0) continue;
                if (nz_pref[static_cast<size_t>(x + m)] == nz_pref[static_cast<size_t>(x)]) continue;
                float acc_lum = 0.0f, acc_lit = 0.0f;
                const float* src = rt + static_cast<int64_t>(x) * 2;
                for (int32_t t = 0; t < m; ++t) {
                    const float kt = k[t];
                    acc_lum += src[0] * kt;
                    acc_lit += src[1] * kt;
                    src += 2;
                }
                if ((acc_lit / h_ones[x]) <= 0.01f) continue;
                const float near_v = acc_lum / (acc_lit > 1e-6f ? acc_lit : 1e-6f);
                const float* px = br_row + static_cast<int64_t>(x) * base_ch;
                const float lum = (px[0] * 0.299f + px[1] * 0.587f) + px[2] * 0.114f;
                if (std::fabs(lum - near_v) >= detail_thresh) {
                    out_row[x] = 1;
                }
            }
        }
    }

    std::free(p0);
    std::free(row_tmp);
    std::free(h_ones);
    return 0;
}

// 19. Exact C++ translation of digital_dash._partition_component + _insert_tjunctions + 3D lifting + _oriented_fan.
namespace {

struct Pt2 {
    double x;
    double y;
};

struct Tri2D {
    double ax, ay, bx, by, cx, cy, d;
    double xlo, xhi, ylo, yhi;
};

struct HalfEdge {
    double a, b, c;
};

static inline double poly_area_2d(const std::vector<Pt2>& poly) {
    const size_t n = poly.size();
    double s = 0.0;
    for (size_t i = 0; i < n; ++i) {
        const Pt2& p0 = poly[i];
        const Pt2& p1 = poly[(i + 1 < n) ? (i + 1) : 0];
        s += p0.x * p1.y - p1.x * p0.y;
    }
    return 0.5 * s;
}

static inline void poly_bbox_2d(const std::vector<Pt2>& poly, double& x0, double& x1, double& y0, double& y1) {
    x0 = x1 = poly[0].x;
    y0 = y1 = poly[0].y;
    for (size_t i = 1; i < poly.size(); ++i) {
        const double x = poly[i].x;
        const double y = poly[i].y;
        if (x < x0) x0 = x;
        else if (x > x1) x1 = x;
        if (y < y0) y0 = y;
        else if (y > y1) y1 = y;
    }
}

static inline std::vector<Pt2> clean_poly_2d(const std::vector<Pt2>& pts) {
    std::vector<Pt2> out;
    out.reserve(pts.size());
    for (const Pt2& pt : pts) {
        if (out.empty() || std::fabs(pt.x - out.back().x) > 1e-9 || std::fabs(pt.y - out.back().y) > 1e-9) {
            out.push_back(pt);
        }
    }
    if (out.size() > 1 && std::fabs(out.front().x - out.back().x) <= 1e-9 &&
        std::fabs(out.front().y - out.back().y) <= 1e-9) {
        out.pop_back();
    }
    if (out.size() < 3) out.clear();
    return out;
}

static inline bool pt_le(const Pt2& a, const Pt2& b) {
    return (a.x < b.x) || (a.x == b.x && a.y <= b.y);
}

static void clip_halfplane_2d(
    const std::vector<Pt2>& poly,
    double a,
    double b,
    double c,
    std::vector<Pt2>& pos_out,
    std::vector<Pt2>& neg_out
) {
    pos_out.clear();
    neg_out.clear();
    const size_t n = poly.size();
    if (n == 0) return;
    constexpr double eps = 1e-9;
    double vals_stk[64];
    std::vector<double> vals_heap;
    double* vals = (n <= 64) ? vals_stk : (vals_heap.resize(n), vals_heap.data());
    bool all_pos = true;
    bool all_neg = true;
    for (size_t i = 0; i < n; ++i) {
        const double v = a * poly[i].x + b * poly[i].y + c;
        vals[i] = v;
        if (v < -eps) all_pos = false;
        if (v > eps) all_neg = false;
    }
    if (all_pos) {
        pos_out = poly;
        return;
    }
    if (all_neg) {
        neg_out = poly;
        return;
    }
    std::vector<Pt2> pos, neg;
    pos.reserve(n + 2);
    neg.reserve(n + 2);
    for (size_t i = 0; i < n; ++i) {
        const Pt2& p0 = poly[i];
        const double v0 = vals[i];
        const size_t nxt = (i + 1 < n) ? (i + 1) : 0;
        const Pt2& p1 = poly[nxt];
        const double v1 = vals[nxt];
        if (v0 >= -eps) pos.push_back(p0);
        if (v0 <= eps) neg.push_back(p0);
        if ((v0 > eps && v1 < -eps) || (v0 < -eps && v1 > eps)) {
            Pt2 mid;
            if (pt_le(p0, p1)) {
                const double t = v0 / (v0 - v1);
                mid = {p0.x + t * (p1.x - p0.x), p0.y + t * (p1.y - p0.y)};
            } else {
                const double t = v1 / (v1 - v0);
                mid = {p1.x + t * (p0.x - p1.x), p1.y + t * (p0.y - p1.y)};
            }
            pos.push_back(mid);
            neg.push_back(mid);
        }
    }
    pos_out = clean_poly_2d(pos);
    neg_out = clean_poly_2d(neg);
}

static void clip_axis_2d(
    const std::vector<Pt2>& poly,
    int axis,
    double cut,
    std::vector<Pt2>& pos_out,
    std::vector<Pt2>& neg_out
) {
    pos_out.clear();
    neg_out.clear();
    constexpr double eps = 1e-9;
    const size_t n = poly.size();
    double lo = (axis == 0) ? poly[0].x : poly[0].y;
    double hi = lo;
    for (size_t i = 1; i < n; ++i) {
        const double val = (axis == 0) ? poly[i].x : poly[i].y;
        if (val < lo) lo = val;
        else if (val > hi) hi = val;
    }
    if (lo >= cut - eps) {
        pos_out = poly;
        return;
    }
    if (hi <= cut + eps) {
        neg_out = poly;
        return;
    }
    std::vector<Pt2> pos, neg;
    pos.reserve(n + 2);
    neg.reserve(n + 2);
    for (size_t i = 0; i < n; ++i) {
        const Pt2& p0 = poly[i];
        const double v0 = ((axis == 0) ? p0.x : p0.y) - cut;
        const size_t nxt = (i + 1 < n) ? (i + 1) : 0;
        const Pt2& p1 = poly[nxt];
        const double v1 = ((axis == 0) ? p1.x : p1.y) - cut;
        if (v0 >= -eps) pos.push_back(p0);
        if (v0 <= eps) neg.push_back(p0);
        if ((v0 > eps && v1 < -eps) || (v0 < -eps && v1 > eps)) {
            Pt2 mid;
            if (pt_le(p0, p1)) {
                const double t = v0 / (v0 - v1);
                mid = {p0.x + t * (p1.x - p0.x), p0.y + t * (p1.y - p0.y)};
            } else {
                const double t = v1 / (v1 - v0);
                mid = {p1.x + t * (p0.x - p1.x), p1.y + t * (p0.y - p1.y)};
            }
            pos.push_back(mid);
            neg.push_back(mid);
        }
    }
    pos_out = clean_poly_2d(pos);
    neg_out = clean_poly_2d(neg);
}

static std::vector<HalfEdge> build_cutter_edges(const std::vector<Pt2>& cutter_in) {
    std::vector<Pt2> cutter = cutter_in;
    if (poly_area_2d(cutter) < 0.0) std::reverse(cutter.begin(), cutter.end());
    std::vector<HalfEdge> edges;
    edges.reserve(cutter.size());
    const size_t m = cutter.size();
    for (size_t i = 0; i < m; ++i) {
        const Pt2& p0 = cutter[i];
        const Pt2& p1 = cutter[(i + 1 < m) ? (i + 1) : 0];
        const double a = -(p1.y - p0.y);
        const double b = p1.x - p0.x;
        const double ln = std::hypot(a, b);
        if (ln > 1e-12) {
            edges.push_back({a / ln, b / ln, -(a * p0.x + b * p0.y) / ln});
        }
    }
    return edges;
}

static void split_by_convex_2d(
    const std::vector<std::vector<Pt2>>& polys,
    double cx0,
    double cx1,
    double cy0,
    double cy1,
    const std::vector<HalfEdge>& edges,
    std::vector<std::vector<Pt2>>& inside_all,
    std::vector<std::vector<Pt2>>& outside_all
) {
    inside_all.clear();
    outside_all.clear();
    const double cx0_p = cx0 + 1e-9;
    const double cx1_m = cx1 - 1e-9;
    const double cy0_p = cy0 + 1e-9;
    const double cy1_m = cy1 - 1e-9;
    std::vector<Pt2> cur, next_cur, out;
    std::vector<std::vector<Pt2>> outs;
    for (const auto& poly : polys) {
        double px0, px1, py0, py1;
        poly_bbox_2d(poly, px0, px1, py0, py1);
        if (px1 <= cx0_p || px0 >= cx1_m || py1 <= cy0_p || py0 >= cy1_m) {
            outside_all.push_back(poly);
            continue;
        }
        cur = poly;
        outs.clear();
        for (const HalfEdge& e : edges) {
            clip_halfplane_2d(cur, e.a, e.b, e.c, next_cur, out);
            cur.swap(next_cur);
            if (!out.empty() && std::fabs(poly_area_2d(out)) > 1e-7) {
                outs.push_back(std::move(out));
            }
            if (cur.empty()) break;
        }
        if (!cur.empty() && std::fabs(poly_area_2d(cur)) > 1e-7) {
            inside_all.push_back(std::move(cur));
            for (auto& o : outs) outside_all.push_back(std::move(o));
        } else {
            outside_all.push_back(poly);
        }
    }
}

static inline Tri2D make_tri_2d(double ax, double ay, double bx, double by, double cx, double cy, double d) {
    const double m0 = std::max(std::fabs(bx - ax), std::fabs(cx - ax));
    const double m1 = std::max(std::fabs(by - ay), std::fabs(cy - ay));
    const double pad = 1e-3 * std::max(std::max(m0, m1), 1.0);
    return {
        ax, ay, bx, by, cx, cy, d,
        std::min(std::min(ax, bx), cx) - pad,
        std::max(std::max(ax, bx), cx) + pad,
        std::min(std::min(ay, by), cy) - pad,
        std::max(std::max(ay, by), cy) + pad
    };
}

static inline bool point_in_tris_2d(double x, double y, const Tri2D* tris, int32_t n_tris) {
    for (int32_t i = 0; i < n_tris; ++i) {
        const Tri2D& t = tris[i];
        if (x < t.xlo || x > t.xhi || y < t.ylo || y > t.yhi) continue;
        const double l1 = ((t.by - t.cy) * (x - t.cx) + (t.cx - t.bx) * (y - t.cy)) / t.d;
        const double l2 = ((t.cy - t.ay) * (x - t.cx) + (t.ax - t.cx) * (y - t.cy)) / t.d;
        if (l1 >= -1e-6 && l2 >= -1e-6 && 1.0 - l1 - l2 >= -1e-6) return true;
    }
    return false;
}

static bool rect_covered_2d(
    double rx0,
    double rx1,
    double ry0,
    double ry1,
    double pad,
    const std::vector<Tri2D>& tris,
    const int32_t* offs,
    int32_t n_groups
) {
    if (n_groups <= 0) return false;
    const double x0 = rx0 - pad, x1 = rx1 + pad, y0 = ry0 - pad, y1 = ry1 + pad;
    for (int32_t g = 0; g < n_groups; ++g) {
        const int32_t a = offs[g], b = offs[g + 1];
        const Tri2D* ptr = tris.data() + a;
        const int32_t cnt = b - a;
        if (point_in_tris_2d(x0, y0, ptr, cnt) &&
            point_in_tris_2d(x1, y0, ptr, cnt) &&
            point_in_tris_2d(x1, y1, ptr, cnt) &&
            point_in_tris_2d(x0, y1, ptr, cnt)) {
            return true;
        }
    }
    return false;
}

struct RoundKey {
    int64_t x;
    int64_t y;
    bool operator==(const RoundKey& o) const { return x == o.x && y == o.y; }
};

static inline uint64_t mix64(uint64_t z) {
    z = (z ^ (z >> 30)) * 0xBF58476D1CE4E5B9ULL;
    z = (z ^ (z >> 27)) * 0x94D049BB133111EBULL;
    return z ^ (z >> 31);
}

struct RoundKeyHash {
    size_t operator()(const RoundKey& k) const {
        return static_cast<size_t>(mix64(static_cast<uint64_t>(k.x)) ^ mix64(static_cast<uint64_t>(k.y) + 0x9E3779B97F4A7C15ULL));
    }
};

static inline RoundKey make_rkey(double x, double y) {
    return {static_cast<int64_t>(std::nearbyint(x * 1e6)), static_cast<int64_t>(std::nearbyint(y * 1e6))};
}

struct EdgeKey {
    uint64_t a, b, c, d;
    bool operator==(const EdgeKey& o) const { return a == o.a && b == o.b && c == o.c && d == o.d; }
};

struct EdgeKeyHash {
    size_t operator()(const EdgeKey& k) const {
        uint64_t h = mix64(k.a);
        h = mix64(h ^ (k.b + 0x9E3779B97F4A7C15ULL));
        h = mix64(h ^ (k.c + 0x517CC1B727220A95ULL));
        h = mix64(h ^ (k.d + 0x94D049BB133111EBULL));
        return static_cast<size_t>(h);
    }
};

static inline uint64_t dbl_bits(double v) {
    if (v == 0.0) v = 0.0;
    uint64_t u;
    std::memcpy(&u, &v, sizeof(u));
    return u;
}

static inline EdgeKey make_ekey(double ax, double ay, double bx, double by) {
    return {dbl_bits(ax), dbl_bits(ay), dbl_bits(bx), dbl_bits(by)};
}

struct PieceRec {
    std::vector<Pt2> poly;
    int32_t tri_idx;
    int32_t kind;  // 0 = STATIC, 1 = RPM, 2 = DIG
    int32_t idx;
};

}  // namespace

DSFF_API int64_t dsff_dash_partition_component(
    const double* tri_rt,
    const double* tri_p3,
    int32_t n_tris,
    int32_t is_planar,
    const double* coef,
    const double* towards_eye,
    const double* fs_tris,
    const int32_t* fs_offs,
    int32_t n_fs,
    const double* fn_tris,
    const int32_t* fn_offs,
    int32_t n_fn,
    const double* dig_boxes,
    int32_t n_digs,
    const double* seg_pts,
    const int32_t* seg_poly_offs,
    const int32_t* seg_uv_idx,
    int32_t n_seg_polys,
    const double* row_ys,
    const int32_t* row_offs,
    int32_t n_rows,
    const double* run_xs,
    const int32_t* run_uv_idx,
    int32_t cell_px,
    int32_t** poly_offs_out,
    int32_t** piece_kind_out,
    int32_t** piece_idx_out,
    uint8_t** piece_flip_out,
    double** pts_2d_out,
    double** pts_3d_out
) {
    if (!poly_offs_out || !piece_kind_out || !piece_idx_out || !piece_flip_out || !pts_2d_out || !pts_3d_out) {
        return -2;
    }
    *poly_offs_out = nullptr;
    *piece_kind_out = nullptr;
    *piece_idx_out = nullptr;
    *piece_flip_out = nullptr;
    *pts_2d_out = nullptr;
    *pts_3d_out = nullptr;
    if (n_tris < 0 || n_fs < 0 || n_fn < 0 || n_digs < 0 || n_seg_polys < 0 || n_rows < 0) return -2;
    if (n_tris == 0) {
        int32_t* po = static_cast<int32_t*>(std::malloc(sizeof(int32_t)));
        if (!po) return -1;
        po[0] = 0;
        *poly_offs_out = po;
        return 0;
    }

    std::vector<Tri2D> comp_tris_2d;
    comp_tris_2d.reserve(static_cast<size_t>(n_tris));
    for (int32_t i = 0; i < n_tris; ++i) {
        const double* tr = tri_rt + static_cast<int64_t>(i) * 6;
        const double d = (tr[3] - tr[5]) * (tr[0] - tr[4]) + (tr[4] - tr[2]) * (tr[1] - tr[5]);
        if (std::fabs(d) > 1e-12) {
            comp_tris_2d.push_back(make_tri_2d(tr[0], tr[1], tr[2], tr[3], tr[4], tr[5], d));
        }
    }
    std::vector<Tri2D> fs_vec, fn_vec;
    std::vector<int32_t> fs_new_offs(static_cast<size_t>(n_fs) + 1, 0);
    std::vector<int32_t> fn_new_offs(static_cast<size_t>(n_fn) + 1, 0);
    for (int32_t g = 0; g < n_fs; ++g) {
        for (int32_t t = fs_offs[g]; t < fs_offs[g + 1]; ++t) {
            const double* tr = fs_tris + static_cast<int64_t>(t) * 7;
            fs_vec.push_back(make_tri_2d(tr[0], tr[1], tr[2], tr[3], tr[4], tr[5], tr[6]));
        }
        fs_new_offs[static_cast<size_t>(g) + 1] = static_cast<int32_t>(fs_vec.size());
    }
    for (int32_t g = 0; g < n_fn; ++g) {
        for (int32_t t = fn_offs[g]; t < fn_offs[g + 1]; ++t) {
            const double* tr = fn_tris + static_cast<int64_t>(t) * 7;
            fn_vec.push_back(make_tri_2d(tr[0], tr[1], tr[2], tr[3], tr[4], tr[5], tr[6]));
        }
        fn_new_offs[static_cast<size_t>(g) + 1] = static_cast<int32_t>(fn_vec.size());
    }

    const int32_t total_runs = (n_rows > 0) ? row_offs[n_rows] : 0;
    std::vector<uint8_t> is_interior_run(static_cast<size_t>(total_runs), 0);
    std::vector<PieceRec> pieces;

    if (is_planar && n_rows > 0) {
        struct BBox4 { double x0, x1, y0, y1; };
        std::vector<BBox4> seg_boxes;
        seg_boxes.reserve(static_cast<size_t>(n_seg_polys));
        for (int32_t s = 0; s < n_seg_polys; ++s) {
            const int32_t a = seg_poly_offs[s], b = seg_poly_offs[s + 1];
            if (a >= b) continue;
            double x0 = seg_pts[a * 2], x1 = x0, y0 = seg_pts[a * 2 + 1], y1 = y0;
            for (int32_t p = a + 1; p < b; ++p) {
                const double x = seg_pts[p * 2], y = seg_pts[p * 2 + 1];
                if (x < x0) x0 = x; else if (x > x1) x1 = x;
                if (y < y0) y0 = y; else if (y > y1) y1 = y;
            }
            seg_boxes.push_back({x0, x1, y0, y1});
        }
        const double pad_near = static_cast<double>(cell_px);
        for (int32_t r = 0; r < n_rows; ++r) {
            const double y0 = row_ys[r * 2 + 0], y1 = row_ys[r * 2 + 1];
            for (int32_t ri = row_offs[r]; ri < row_offs[r + 1]; ++ri) {
                const double x0 = run_xs[ri * 2 + 0], x1 = run_xs[ri * 2 + 1];
                if (rect_covered_2d(x0, x1, y0, y1, 0.0, fs_vec, fs_new_offs.data(), n_fs)) continue;
                if (!point_in_tris_2d(x0, y0, comp_tris_2d.data(), static_cast<int32_t>(comp_tris_2d.size())) ||
                    !point_in_tris_2d(x1, y0, comp_tris_2d.data(), static_cast<int32_t>(comp_tris_2d.size())) ||
                    !point_in_tris_2d(x1, y1, comp_tris_2d.data(), static_cast<int32_t>(comp_tris_2d.size())) ||
                    !point_in_tris_2d(x0, y1, comp_tris_2d.data(), static_cast<int32_t>(comp_tris_2d.size()))) {
                    continue;
                }
                bool hit = false;
                for (int32_t di = 0; di < n_digs; ++di) {
                    const double* db = dig_boxes + di * 4;
                    if (db[0] < x1 && x0 < db[1] && db[2] < y1 && y0 < db[3]) { hit = true; break; }
                }
                if (hit) continue;
                for (const BBox4& sb : seg_boxes) {
                    if (sb.x0 < x1 && x0 < sb.x1 && sb.y0 < y1 && y0 < sb.y1) { hit = true; break; }
                }
                if (hit) continue;
                is_interior_run[static_cast<size_t>(ri)] = 1;
                if (!rect_covered_2d(x0, x1, y0, y1, pad_near, fn_vec, fn_new_offs.data(), n_fn)) {
                    pieces.push_back({{{x0, y0}, {x1, y0}, {x1, y1}, {x0, y1}}, -1, 1, run_uv_idx[ri]});
                }
            }
        }
    }

    struct PrepDig {
        double x0, x1, y0, y1;
        int32_t dig_idx;
        std::vector<HalfEdge> edges;
    };
    std::vector<PrepDig> prep_digs;
    prep_digs.reserve(static_cast<size_t>(n_digs));
    for (int32_t di = 0; di < n_digs; ++di) {
        const double x0 = dig_boxes[di * 4 + 0];
        const double x1 = dig_boxes[di * 4 + 1];
        const double y0 = dig_boxes[di * 4 + 2];
        const double y1 = dig_boxes[di * 4 + 3];
        if (rect_covered_2d(x0, x1, y0, y1, 0.0, fs_vec, fs_new_offs.data(), n_fs)) continue;
        std::vector<Pt2> box = {{x0, y0}, {x1, y0}, {x1, y1}, {x0, y1}};
        prep_digs.push_back({x0, x1, y0, y1, di, build_cutter_edges(box)});
    }

    struct PrepSeg {
        double x0, x1, y0, y1;
        int32_t uv_idx;
        bool emit_near;
        std::vector<HalfEdge> edges;
    };
    std::vector<PrepSeg> prep_segs;
    prep_segs.reserve(static_cast<size_t>(n_seg_polys));
    const double pad_near = static_cast<double>(cell_px);
    for (int32_t s = 0; s < n_seg_polys; ++s) {
        const int32_t a = seg_poly_offs[s], b = seg_poly_offs[s + 1];
        if (b - a < 3) continue;
        std::vector<Pt2> sc;
        sc.reserve(static_cast<size_t>(b - a));
        for (int32_t p = a; p < b; ++p) sc.push_back({seg_pts[p * 2], seg_pts[p * 2 + 1]});
        if (std::fabs(poly_area_2d(sc)) < 1e-7) continue;
        double sx0, sx1, sy0, sy1;
        poly_bbox_2d(sc, sx0, sx1, sy0, sy1);
        if (rect_covered_2d(sx0, sx1, sy0, sy1, 0.0, fs_vec, fs_new_offs.data(), n_fs)) continue;
        const bool emit_near = !rect_covered_2d(sx0, sx1, sy0, sy1, pad_near, fn_vec, fn_new_offs.data(), n_fn);
        prep_segs.push_back({sx0, sx1, sy0, sy1, seg_uv_idx[s], emit_near, build_cutter_edges(sc)});
    }

    struct PrepRun {
        double rx0, rx1;
        int32_t uv_idx;
        bool emit_here;
    };
    struct PrepRow {
        double y0, y1;
        std::vector<PrepRun> runs;
    };
    std::vector<int32_t> row_order(static_cast<size_t>(n_rows));
    for (int32_t r = 0; r < n_rows; ++r) row_order[static_cast<size_t>(r)] = r;
    std::sort(row_order.begin(), row_order.end(), [&](int32_t a, int32_t b) {
        if (row_ys[a * 2] != row_ys[b * 2]) return row_ys[a * 2] < row_ys[b * 2];
        return row_ys[a * 2 + 1] < row_ys[b * 2 + 1];
    });
    std::vector<PrepRow> prep_rows;
    prep_rows.reserve(static_cast<size_t>(n_rows));
    for (int32_t r : row_order) {
        const double y0 = row_ys[r * 2 + 0], y1 = row_ys[r * 2 + 1];
        std::vector<int32_t> r_idx;
        for (int32_t ri = row_offs[r]; ri < row_offs[r + 1]; ++ri) r_idx.push_back(ri);
        std::sort(r_idx.begin(), r_idx.end(), [&](int32_t a, int32_t b) {
            if (run_xs[a * 2] != run_xs[b * 2]) return run_xs[a * 2] < run_xs[b * 2];
            return run_xs[a * 2 + 1] < run_xs[b * 2 + 1];
        });
        PrepRow pr;
        pr.y0 = y0;
        pr.y1 = y1;
        for (int32_t ri : r_idx) {
            const double rx0 = run_xs[ri * 2 + 0], rx1 = run_xs[ri * 2 + 1];
            if (rect_covered_2d(rx0, rx1, y0, y1, 0.0, fs_vec, fs_new_offs.data(), n_fs)) continue;
            const bool emit_here = !is_interior_run[static_cast<size_t>(ri)] &&
                !rect_covered_2d(rx0, rx1, y0, y1, pad_near, fn_vec, fn_new_offs.data(), n_fn);
            pr.runs.push_back({rx0, rx1, run_uv_idx[ri], emit_here});
        }
        if (!pr.runs.empty()) prep_rows.push_back(std::move(pr));
    }

    auto find_prep_row = [&](double y0, double y1) -> const PrepRow* {
        size_t lo = 0, hi = prep_rows.size();
        while (lo < hi) {
            const size_t mid = (lo + hi) >> 1;
            if (prep_rows[mid].y0 < y0 || (prep_rows[mid].y0 == y0 && prep_rows[mid].y1 < y1)) lo = mid + 1;
            else hi = mid;
        }
        if (lo < prep_rows.size() && prep_rows[lo].y0 == y0 && prep_rows[lo].y1 == y1) return &prep_rows[lo];
        return nullptr;
    };

    std::vector<std::vector<Pt2>> rem, ins, next_rem;
    std::vector<double> ys_cuts;
    for (int32_t ti = 0; ti < n_tris; ++ti) {
        const double* tr = tri_rt + static_cast<int64_t>(ti) * 6;
        std::vector<Pt2> T = {{tr[0], tr[1]}, {tr[2], tr[3]}, {tr[4], tr[5]}};
        const double area = poly_area_2d(T);
        if (std::fabs(area) < 1e-7) continue;
        if (area < 0.0) std::swap(T[0], T[2]);
        double tx0, tx1, ty0, ty1;
        poly_bbox_2d(T, tx0, tx1, ty0, ty1);

        rem.clear();
        rem.push_back(std::move(T));

        for (const PrepDig& dg : prep_digs) {
            if (dg.x1 <= tx0 + 1e-9 || dg.x0 >= tx1 - 1e-9 || dg.y1 <= ty0 + 1e-9 || dg.y0 >= ty1 - 1e-9) continue;
            split_by_convex_2d(rem, dg.x0, dg.x1, dg.y0, dg.y1, dg.edges, ins, next_rem);
            rem.swap(next_rem);
            for (auto& g : ins) pieces.push_back({std::move(g), ti, 2, dg.dig_idx});
            if (rem.empty()) break;
        }
        if (!rem.empty()) {
            for (const PrepSeg& sg : prep_segs) {
                if (sg.x1 <= tx0 + 1e-9 || sg.x0 >= tx1 - 1e-9 || sg.y1 <= ty0 + 1e-9 || sg.y0 >= ty1 - 1e-9) continue;
                split_by_convex_2d(rem, sg.x0, sg.x1, sg.y0, sg.y1, sg.edges, ins, next_rem);
                rem.swap(next_rem);
                if (sg.emit_near) {
                    for (auto& g : ins) pieces.push_back({std::move(g), ti, 1, sg.uv_idx});
                }
                if (rem.empty()) break;
            }
        }
        if (!prep_rows.empty() && !rem.empty()) {
            double rx0 = rem[0][0].x, rx1 = rx0, ry0 = rem[0][0].y, ry1 = ry0;
            for (const auto& p : rem) {
                for (const Pt2& pt : p) {
                    if (pt.x < rx0) rx0 = pt.x; else if (pt.x > rx1) rx1 = pt.x;
                    if (pt.y < ry0) ry0 = pt.y; else if (pt.y > ry1) ry1 = pt.y;
                }
            }
            ys_cuts.clear();
            for (const PrepRow& pr : prep_rows) {
                if (pr.y1 <= ry0 + 1e-9 || pr.y0 >= ry1 - 1e-9) continue;
                bool any_x = false;
                for (const PrepRun& rn : pr.runs) {
                    if (rn.rx1 > rx0 + 1e-9 && rn.rx0 < rx1 - 1e-9) { any_x = true; break; }
                }
                if (any_x) {
                    ys_cuts.push_back(pr.y0);
                    ys_cuts.push_back(pr.y1);
                }
            }
            if (!ys_cuts.empty()) {
                std::sort(ys_cuts.begin(), ys_cuts.end());
                ys_cuts.erase(std::unique(ys_cuts.begin(), ys_cuts.end()), ys_cuts.end());

                struct PolySpan {
                    std::vector<Pt2> poly;
                    double lo, hi;
                };
                std::vector<PolySpan> cur_y;
                cur_y.reserve(rem.size());
                for (auto& p : rem) {
                    double lo = p[0].y, hi = lo;
                    for (size_t i = 1; i < p.size(); ++i) {
                        if (p[i].y < lo) lo = p[i].y; else if (p[i].y > hi) hi = p[i].y;
                    }
                    cur_y.push_back({std::move(p), lo, hi});
                }
                std::vector<std::pair<std::pair<double, double>, std::vector<std::vector<Pt2>>>> bands;
                std::vector<std::vector<Pt2>> rem_out;
                std::vector<Pt2> p_ab, p_bl;
                for (size_t yi = 0; yi < ys_cuts.size(); ++yi) {
                    const double ycut = ys_cuts[yi];
                    std::vector<std::vector<Pt2>> below;
                    std::vector<PolySpan> above;
                    for (auto& item : cur_y) {
                        if (item.lo >= ycut - 1e-9) {
                            above.push_back(std::move(item));
                        } else if (item.hi <= ycut + 1e-9) {
                            below.push_back(std::move(item.poly));
                        } else {
                            clip_axis_2d(item.poly, 1, ycut, p_ab, p_bl);
                            if (!p_bl.empty()) below.push_back(std::move(p_bl));
                            if (!p_ab.empty()) above.push_back({std::move(p_ab), ycut, item.hi});
                        }
                    }
                    if (yi == 0) {
                        for (auto& b : below) rem_out.push_back(std::move(b));
                    } else {
                        bands.push_back({{ys_cuts[yi - 1], ycut}, std::move(below)});
                    }
                    cur_y.swap(above);
                    if (cur_y.empty()) break;
                }
                for (auto& item : cur_y) rem_out.push_back(std::move(item.poly));

                std::vector<Pt2> r_part, l_part, rr_part, in_part;
                for (auto& band : bands) {
                    if (band.second.empty()) continue;
                    const PrepRow* pr = find_prep_row(band.first.first, band.first.second);
                    if (!pr) {
                        for (auto& p : band.second) rem_out.push_back(std::move(p));
                        continue;
                    }
                    std::vector<PolySpan> cur_x;
                    cur_x.reserve(band.second.size());
                    double bx0 = 1e300, bx1 = -1e300;
                    for (auto& p : band.second) {
                        double lo = p[0].x, hi = lo;
                        for (size_t i = 1; i < p.size(); ++i) {
                            if (p[i].x < lo) lo = p[i].x; else if (p[i].x > hi) hi = p[i].x;
                        }
                        if (lo < bx0) bx0 = lo;
                        if (hi > bx1) bx1 = hi;
                        cur_x.push_back({std::move(p), lo, hi});
                    }
                    for (const PrepRun& rn : pr->runs) {
                        if (rn.rx1 <= bx0 + 1e-9 || rn.rx0 >= bx1 - 1e-9) continue;
                        std::vector<PolySpan> next_b;
                        for (auto& item : cur_x) {
                            if (item.hi <= rn.rx0 + 1e-9 || item.lo >= rn.rx1 - 1e-9) {
                                next_b.push_back(std::move(item));
                                continue;
                            }
                            clip_axis_2d(item.poly, 0, rn.rx0, r_part, l_part);
                            if (!l_part.empty()) next_b.push_back({std::move(l_part), item.lo, rn.rx0});
                            if (!r_part.empty()) {
                                clip_axis_2d(r_part, 0, rn.rx1, rr_part, in_part);
                                if (!rr_part.empty()) next_b.push_back({std::move(rr_part), rn.rx1, item.hi});
                                if (!in_part.empty() && rn.emit_here && std::fabs(poly_area_2d(in_part)) > 1e-7) {
                                    pieces.push_back({std::move(in_part), ti, 1, rn.uv_idx});
                                }
                            }
                        }
                        cur_x.swap(next_b);
                        if (cur_x.empty()) break;
                    }
                    for (auto& item : cur_x) rem_out.push_back(std::move(item.poly));
                }
                rem.swap(rem_out);
            }
        }
        for (auto& g : rem) {
            if (std::fabs(poly_area_2d(g)) > 1e-7) {
                pieces.push_back({std::move(g), ti, 0, 0});
            }
        }
    }

    if ((n_digs > 0 || n_seg_polys > 0 || n_rows > 0) && !pieces.empty()) {
        std::vector<Pt2> pts_all;
        std::unordered_set<RoundKey, RoundKeyHash> seen_pts;
        seen_pts.reserve(pieces.size() * 4);
        for (const PieceRec& pr : pieces) {
            for (const Pt2& pt : pr.poly) {
                const RoundKey rk = make_rkey(pt.x, pt.y);
                if (seen_pts.insert(rk).second) pts_all.push_back(pt);
            }
        }
        if (!pts_all.empty()) {
            const size_t np = pts_all.size();
            struct IdxPt { double p, s; int32_t orig; };
            std::vector<IdxPt> idx_x(np), idx_y(np);
            for (size_t i = 0; i < np; ++i) {
                idx_x[i] = {pts_all[i].x, pts_all[i].y, static_cast<int32_t>(i)};
                idx_y[i] = {pts_all[i].y, pts_all[i].x, static_cast<int32_t>(i)};
            }
            auto cmp_ps = [](const IdxPt& a, const IdxPt& b) {
                if (a.p != b.p) return a.p < b.p;
                if (a.s != b.s) return a.s < b.s;
                return a.orig < b.orig;
            };
            std::sort(idx_x.begin(), idx_x.end(), cmp_ps);
            std::sort(idx_y.begin(), idx_y.end(), cmp_ps);

            struct TjHit { double t; int32_t orig; double cx, cy; };
            std::vector<TjHit> ehits;
            std::unordered_map<EdgeKey, std::vector<Pt2>, EdgeKeyHash> edge_cache;
            edge_cache.reserve(pieces.size() * 4);

            auto scan_edge = [&](double ax, double ay, double bx, double by) -> const std::vector<Pt2>& {
                const EdgeKey ek = make_ekey(ax, ay, bx, by);
                auto it = edge_cache.find(ek);
                if (it != edge_cache.end()) return it->second;
                const EdgeKey rk = make_ekey(bx, by, ax, ay);
                auto rit = edge_cache.find(rk);
                if (rit != edge_cache.end()) {
                    std::vector<Pt2> rev = rit->second;
                    if (rev.size() > 1) std::reverse(rev.begin(), rev.end());
                    return edge_cache.emplace(ek, std::move(rev)).first->second;
                }
                std::vector<Pt2> res;
                const double dx = bx - ax, dy = by - ay;
                const double seg2 = dx * dx + dy * dy;
                if (seg2 >= 1e-12) {
                    const double seg = std::sqrt(seg2);
                    const double xlo = (ax <= bx) ? ax : bx;
                    const double xhi = (ax <= bx) ? bx : ax;
                    const double ylo = (ay <= by) ? ay : by;
                    const double yhi = (ay <= by) ? by : ay;
                    ehits.clear();
                    const bool use_y = (std::fabs(dy) < std::fabs(dx));
                    const auto& arr = use_y ? idx_y : idx_x;
                    const double p_lo = (use_y ? ylo : xlo) - 1e-6;
                    const double p_hi = (use_y ? yhi : xhi) + 1e-6;
                    const double s_lo = (use_y ? xlo : ylo) - 1e-6;
                    const double s_hi = (use_y ? xhi : yhi) + 1e-6;
                    auto lo_it = std::lower_bound(arr.begin(), arr.end(), p_lo,
                        [](const IdxPt& a, double v) { return a.p < v; });
                    auto hi_it = std::upper_bound(arr.begin(), arr.end(), p_hi,
                        [](double v, const IdxPt& a) { return v < a.p; });
                    if (lo_it < hi_it && lo_it->p == (hi_it - 1)->p) {
                        lo_it = std::lower_bound(lo_it, hi_it, s_lo,
                            [](const IdxPt& a, double v) { return a.s < v; });
                        hi_it = std::upper_bound(lo_it, hi_it, s_hi,
                            [](double v, const IdxPt& a) { return v < a.s; });
                    }
                    for (auto cit = lo_it; cit < hi_it; ++cit) {
                        if (cit->s < s_lo || cit->s > s_hi) continue;
                        const double cx = use_y ? cit->s : cit->p;
                        const double cy = use_y ? cit->p : cit->s;
                        if (std::fabs((cx - ax) * dy - (cy - ay) * dx) / seg >= 1e-5) continue;
                        const double t = ((cx - ax) * dx + (cy - ay) * dy) / seg2;
                        if (t > 1e-5 && t < 1.0 - 1e-5) {
                            ehits.push_back({t, cit->orig, cx, cy});
                        }
                    }
                    if (ehits.size() > 1) {
                        std::sort(ehits.begin(), ehits.end(), [](const TjHit& a, const TjHit& b) {
                            if (a.t != b.t) return a.t < b.t;
                            if (a.orig != b.orig) return a.orig < b.orig;
                            if (a.cx != b.cx) return a.cx < b.cx;
                            return a.cy < b.cy;
                        });
                    }
                    res.reserve(ehits.size());
                    for (const TjHit& h : ehits) res.push_back({h.cx, h.cy});
                }
                return edge_cache.emplace(ek, std::move(res)).first->second;
            };

            for (PieceRec& pr : pieces) {
                std::vector<Pt2> new_poly;
                const size_t n = pr.poly.size();
                new_poly.reserve(n + 4);
                for (size_t i = 0; i < n; ++i) {
                    const Pt2& a = pr.poly[i];
                    const Pt2& b = pr.poly[(i + 1 < n) ? (i + 1) : 0];
                    new_poly.push_back(a);
                    const std::vector<Pt2>& hits = scan_edge(a.x, a.y, b.x, b.y);
                    for (const Pt2& h : hits) new_poly.push_back(h);
                }
                pr.poly.swap(new_poly);
            }
        }
    }

    const int64_t n_pieces = static_cast<int64_t>(pieces.size());
    int64_t total_verts = 0;
    for (const PieceRec& pr : pieces) total_verts += static_cast<int64_t>(pr.poly.size());

    int32_t* po = static_cast<int32_t*>(std::malloc(static_cast<size_t>(n_pieces + 1) * sizeof(int32_t)));
    int32_t* pk = n_pieces ? static_cast<int32_t*>(std::malloc(static_cast<size_t>(n_pieces) * sizeof(int32_t))) : nullptr;
    int32_t* pi = n_pieces ? static_cast<int32_t*>(std::malloc(static_cast<size_t>(n_pieces) * sizeof(int32_t))) : nullptr;
    uint8_t* pf = n_pieces ? static_cast<uint8_t*>(std::malloc(static_cast<size_t>(n_pieces) * sizeof(uint8_t))) : nullptr;
    double* p2 = total_verts ? static_cast<double*>(std::malloc(static_cast<size_t>(total_verts) * 2 * sizeof(double))) : nullptr;
    double* p3 = total_verts ? static_cast<double*>(std::malloc(static_cast<size_t>(total_verts) * 3 * sizeof(double))) : nullptr;
    if (!po || (n_pieces && (!pk || !pi || !pf)) || (total_verts && (!p2 || !p3))) {
        std::free(po);
        std::free(pk);
        std::free(pi);
        std::free(pf);
        std::free(p2);
        std::free(p3);
        return -1;
    }

    struct Pt3 { double x, y, z; };
    std::unordered_map<RoundKey, Pt3, RoundKeyHash> pt_cache;
    if (is_planar) pt_cache.reserve(static_cast<size_t>(total_verts));
    const double c00 = is_planar ? coef[0] : 0.0, c01 = is_planar ? coef[1] : 0.0, c02 = is_planar ? coef[2] : 0.0;
    const double c10 = is_planar ? coef[3] : 0.0, c11 = is_planar ? coef[4] : 0.0, c12 = is_planar ? coef[5] : 0.0;
    const double c20 = is_planar ? coef[6] : 0.0, c21 = is_planar ? coef[7] : 0.0, c22 = is_planar ? coef[8] : 0.0;
    const double te0 = towards_eye[0], te1 = towards_eye[1], te2 = towards_eye[2];

    int32_t v_cur = 0;
    po[0] = 0;
    for (int64_t idx = 0; idx < n_pieces; ++idx) {
        const PieceRec& pr = pieces[static_cast<size_t>(idx)];
        const int32_t n = static_cast<int32_t>(pr.poly.size());
        const int32_t v_start = v_cur;
        for (int32_t j = 0; j < n; ++j) {
            const double x = pr.poly[static_cast<size_t>(j)].x;
            const double y = pr.poly[static_cast<size_t>(j)].y;
            p2[static_cast<int64_t>(v_cur) * 2 + 0] = x;
            p2[static_cast<int64_t>(v_cur) * 2 + 1] = y;
            double ox, oy, oz;
            if (is_planar) {
                const RoundKey rk = make_rkey(x, y);
                auto it = pt_cache.find(rk);
                if (it != pt_cache.end()) {
                    ox = it->second.x;
                    oy = it->second.y;
                    oz = it->second.z;
                } else {
                    ox = x * c00 + y * c10 + c20;
                    oy = x * c01 + y * c11 + c21;
                    oz = x * c02 + y * c12 + c22;
                    pt_cache.emplace(rk, Pt3{ox, oy, oz});
                }
            } else {
                const double* tr = tri_rt + static_cast<int64_t>(pr.tri_idx) * 6;
                const double* tp = tri_p3 + static_cast<int64_t>(pr.tri_idx) * 9;
                const double ax = tr[0], ay = tr[1], bx = tr[2], by = tr[3], cx = tr[4], cy = tr[5];
                const double d = (by - cy) * (ax - cx) + (cx - bx) * (ay - cy);
                const double l1 = ((by - cy) * (x - cx) + (cx - bx) * (y - cy)) / d;
                const double l2 = ((cy - ay) * (x - cx) + (ax - cx) * (y - cy)) / d;
                const double l3 = 1.0 - l1 - l2;
                ox = l1 * tp[0] + l2 * tp[3] + l3 * tp[6];
                oy = l1 * tp[1] + l2 * tp[4] + l3 * tp[7];
                oz = l1 * tp[2] + l2 * tp[5] + l3 * tp[8];
            }
            p3[static_cast<int64_t>(v_cur) * 3 + 0] = ox;
            p3[static_cast<int64_t>(v_cur) * 3 + 1] = oy;
            p3[static_cast<int64_t>(v_cur) * 3 + 2] = oz;
            ++v_cur;
        }
        po[idx + 1] = v_cur;
        pk[idx] = pr.kind;
        pi[idx] = pr.idx;
        uint8_t flip = 0;
        const double* a = p3 + static_cast<int64_t>(v_start) * 3;
        for (int32_t m = 1; m < n - 1; ++m) {
            const double* b = p3 + static_cast<int64_t>(v_start + m) * 3;
            const double* c = p3 + static_cast<int64_t>(v_start + m + 1) * 3;
            const double ux = b[0] - a[0], uy = b[1] - a[1], uz = b[2] - a[2];
            const double vx = c[0] - a[0], vy = c[1] - a[1], vz = c[2] - a[2];
            const double nx = uy * vz - uz * vy;
            const double ny = uz * vx - ux * vz;
            const double nz = ux * vy - uy * vx;
            if (nx * nx + ny * ny + nz * nz > 1e-20) {
                if (nx * te0 + ny * te1 + nz * te2 < 0.0) flip = 1;
                break;
            }
        }
        pf[idx] = flip;
    }

    *poly_offs_out = po;
    *piece_kind_out = pk;
    *piece_idx_out = pi;
    *piece_flip_out = pf;
    *pts_2d_out = p2;
    *pts_3d_out = p3;
    return n_pieces;
}

// 20. Exact diagnostic luminance mean & 95th percentile for digital_dash.build_plan.
// Matches:
//   big = np.repeat(np.repeat(shown, scale, 0), scale, 1)[:h, :w]
//   lum = base_img[:bh, :bw, :3][big].astype(float32) * float32(1/255) @ [0.299, 0.587, 0.114] * 255
//   mean = float(lum.mean()), p95 = float(np.percentile(lum, 95))
// Uses a 256-bin pass to isolate the exact p95 bucket(s) and std::nth_element on only that bucket.
// Returns count of shown pixels (0 if none), or < 0 on error.
DSFF_API int64_t dsff_dash_luminance_stats(
    const uint8_t* base_rgb,
    int32_t base_h,
    int32_t base_w,
    int32_t base_ch,
    const uint8_t* shown,
    int32_t shown_h,
    int32_t shown_w,
    int32_t scale,
    double* mean_out,
    double* p95_out
) {
    if (!base_rgb || !shown || !mean_out || !p95_out || base_h < 0 || base_w < 0 || base_ch < 3 ||
        shown_h < 0 || shown_w < 0 || scale <= 0) {
        return -2;
    }
    const int32_t bh = std::min<int32_t>(base_h, shown_h * scale);
    const int32_t bw = std::min<int32_t>(base_w, shown_w * scale);
    if (bh <= 0 || bw <= 0) return 0;

    const float inv255 = static_cast<float>(1.0 / 255.0);
    float lr[256], lg[256], lb[256];
    for (int i = 0; i < 256; ++i) {
        const float f = static_cast<float>(i) * inv255;
        lr[i] = f * 0.299f;
        lg[i] = f * 0.587f;
        lb[i] = f * 0.114f;
    }

    int64_t hist[257] = {};
    int64_t count = 0;
    double sum_lum = 0.0;
    for (int32_t sy = 0; sy < shown_h; ++sy) {
        const int32_t y0 = sy * scale;
        if (y0 >= bh) break;
        const int32_t y1 = std::min<int32_t>(bh, y0 + scale);
        const uint8_t* sh_row = shown + static_cast<int64_t>(sy) * shown_w;
        int32_t sx0 = 0;
        while (sx0 < shown_w && !sh_row[sx0]) ++sx0;
        if (sx0 >= shown_w) continue;
        int32_t sx1 = shown_w;
        while (sx1 > sx0 && !sh_row[sx1 - 1]) --sx1;
        for (int32_t y = y0; y < y1; ++y) {
            const uint8_t* rgb_row = base_rgb + static_cast<int64_t>(y) * base_w * base_ch;
            for (int32_t sx = sx0; sx < sx1; ++sx) {
                if (!sh_row[sx]) continue;
                const int32_t x0 = sx * scale;
                if (x0 >= bw) break;
                const int32_t x1 = std::min<int32_t>(bw, x0 + scale);
                for (int32_t x = x0; x < x1; ++x) {
                    const uint8_t* px = rgb_row + static_cast<int64_t>(x) * base_ch;
                    const float lum = ((lr[px[0]] + lg[px[1]]) + lb[px[2]]) * 255.0f;
                    int32_t b = static_cast<int32_t>(lum);
                    if (b < 0) b = 0;
                    else if (b > 256) b = 256;
                    ++hist[b];
                    sum_lum += static_cast<double>(lum);
                    ++count;
                }
            }
        }
    }
    if (count == 0) return 0;
    *mean_out = sum_lum / static_cast<double>(count);

    // Exact linear-interpolation percentile index for q = 0.95 (matches np.percentile(..., 95)).
    const double pos = 0.95 * static_cast<double>(count - 1);
    const int64_t idx_lo = static_cast<int64_t>(std::floor(pos));
    const int64_t idx_hi = static_cast<int64_t>(std::ceil(pos));
    const double frac = pos - static_cast<double>(idx_lo);

    int32_t bin_lo = 0, bin_hi = 0;
    int64_t pref = 0, base_lo = 0, base_hi = 0;
    for (int32_t b = 0; b <= 256; ++b) {
        if (pref <= idx_lo && idx_lo < pref + hist[b]) {
            bin_lo = b;
            base_lo = pref;
        }
        if (pref <= idx_hi && idx_hi < pref + hist[b]) {
            bin_hi = b;
            base_hi = pref;
            break;
        }
        pref += hist[b];
    }

    std::vector<float> vals_lo, vals_hi;
    vals_lo.reserve(static_cast<size_t>(hist[bin_lo]));
    if (bin_hi != bin_lo) vals_hi.reserve(static_cast<size_t>(hist[bin_hi]));
    const int32_t est_min = bin_lo - 2;
    const int32_t est_max = bin_hi + 2;
    for (int32_t sy = 0; sy < shown_h; ++sy) {
        const int32_t y0 = sy * scale;
        if (y0 >= bh) break;
        const int32_t y1 = std::min<int32_t>(bh, y0 + scale);
        const uint8_t* sh_row = shown + static_cast<int64_t>(sy) * shown_w;
        int32_t sx0 = 0;
        while (sx0 < shown_w && !sh_row[sx0]) ++sx0;
        if (sx0 >= shown_w) continue;
        int32_t sx1 = shown_w;
        while (sx1 > sx0 && !sh_row[sx1 - 1]) --sx1;
        for (int32_t y = y0; y < y1; ++y) {
            const uint8_t* rgb_row = base_rgb + static_cast<int64_t>(y) * base_w * base_ch;
            for (int32_t sx = sx0; sx < sx1; ++sx) {
                if (!sh_row[sx]) continue;
                const int32_t x0 = sx * scale;
                if (x0 >= bw) break;
                const int32_t x1 = std::min<int32_t>(bw, x0 + scale);
                for (int32_t x = x0; x < x1; ++x) {
                    const uint8_t* px = rgb_row + static_cast<int64_t>(x) * base_ch;
                    const int32_t est = (77 * px[0] + 150 * px[1] + 29 * px[2]) >> 8;
                    if (est < est_min || est > est_max) continue;
                    const float lum = ((lr[px[0]] + lg[px[1]]) + lb[px[2]]) * 255.0f;
                    int32_t b = static_cast<int32_t>(lum);
                    if (b < 0) b = 0;
                    else if (b > 256) b = 256;
                    if (b == bin_lo) vals_lo.push_back(lum);
                    else if (b == bin_hi) vals_hi.push_back(lum);
                }
            }
        }
    }

    const size_t k_lo = static_cast<size_t>(idx_lo - base_lo);
    std::nth_element(vals_lo.begin(), vals_lo.begin() + static_cast<ptrdiff_t>(k_lo), vals_lo.end());
    const double v_lo = static_cast<double>(vals_lo[k_lo]);
    double v_hi = v_lo;
    if (idx_hi != idx_lo) {
        if (bin_hi == bin_lo) {
            const size_t k_hi = static_cast<size_t>(idx_hi - base_lo);
            std::nth_element(
                vals_lo.begin() + static_cast<ptrdiff_t>(k_lo + 1),
                vals_lo.begin() + static_cast<ptrdiff_t>(k_hi),
                vals_lo.end()
            );
            v_hi = static_cast<double>(vals_lo[k_hi]);
        } else {
            const size_t k_hi = static_cast<size_t>(idx_hi - base_hi);
            std::nth_element(vals_hi.begin(), vals_hi.begin() + static_cast<ptrdiff_t>(k_hi), vals_hi.end());
            v_hi = static_cast<double>(vals_hi[k_hi]);
        }
    }
    *p95_out = v_lo + frac * (v_hi - v_lo);
    return count;
}

// ============================================================================
// Wave 2 Track 3 Dash Accelerators
// ============================================================================

namespace {

static void dash_curves_raster_u8(
    uint8_t* cov,
    int32_t ch,
    int32_t cw,
    const double* pts_c,
    const double* uv_c,
    int64_t n_tris,
    int32_t sign
) {
    for (int64_t t = 0; t < n_tris; ++t) {
        const double* p = pts_c + t * 6;
        const double ax = p[0], ay = p[1];
        const double bx = p[2], by = p[3];
        const double cx = p[4], cy = p[5];
        const double d = (by - cy) * (ax - cx) + (cx - bx) * (ay - cy);
        if (!(std::fabs(d) >= 1e-9)) continue;

        const double min_x = std::min(std::min(ax, bx), cx);
        const double max_x = std::max(std::max(ax, bx), cx);
        const double min_y = std::min(std::min(ay, by), cy);
        const double max_y = std::max(std::max(ay, by), cy);

        const int32_t x0 = std::max<int32_t>(0, static_cast<int32_t>(std::floor(min_x)));
        const int32_t y0 = std::max<int32_t>(0, static_cast<int32_t>(std::floor(min_y)));
        const int32_t x1 = std::min<int32_t>(cw, static_cast<int32_t>(std::ceil(max_x)) + 1);
        const int32_t y1 = std::min<int32_t>(ch, static_cast<int32_t>(std::ceil(max_y)) + 1);
        if (x1 <= x0 || y1 <= y0) continue;

        const double* uv = uv_c + t * 6;
        const double u0 = uv[0], v0 = uv[1];
        const double u1 = uv[2], v1 = uv[3];
        const double u2 = uv[4], v2 = uv[5];
        const double by_cy = by - cy;
        const double cx_bx = cx - bx;
        const double cy_ay = cy - ay;
        const double ax_cx = ax - cx;

        for (int32_t y = y0; y < y1; ++y) {
            const double gy = static_cast<double>(y) + 0.5;
            const double gy_cy = gy - cy;
            const double term1_y = cx_bx * gy_cy;
            const double term2_y = ax_cx * gy_cy;
            uint8_t* row = cov + static_cast<int64_t>(y) * cw;
            for (int32_t x = x0; x < x1; ++x) {
                if (row[x]) continue;
                const double gx = static_cast<double>(x) + 0.5;
                const double gx_cx = gx - cx;
                const double l1 = (by_cy * gx_cx + term1_y) / d;
                if (!(l1 >= 0.0)) continue;
                const double l2 = (cy_ay * gx_cx + term2_y) / d;
                if (!(l2 >= 0.0)) continue;
                const double l3 = (1.0 - l1) - l2;
                if (!(l3 >= 0.0)) continue;
                const double u = (l1 * u0 + l2 * u1) + l3 * u2;
                const double v = (l1 * v0 + l2 * v1) + l3 * v2;
                const double f = u * u - v;
                if (sign > 0 ? (f <= 0.0) : (f >= 0.0)) {
                    row[x] = 1;
                }
            }
        }
    }
}

struct CcRun {
    int32_t r;
    int32_t x0;
    int32_t x1;
    int32_t parent;
};

static inline int32_t cc_find(std::vector<CcRun>& runs, int32_t i) {
    while (runs[static_cast<size_t>(i)].parent != i) {
        const int32_t p = runs[static_cast<size_t>(i)].parent;
        runs[static_cast<size_t>(i)].parent = runs[static_cast<size_t>(p)].parent;
        i = runs[static_cast<size_t>(i)].parent;
    }
    return i;
}

static int32_t cc_label_8conn(
    const uint8_t* mask,
    int32_t h,
    int32_t w,
    int32_t* labels_out,  // optional (h * w), filled with -1 / label
    std::vector<int32_t>& boxes_out  // 4 ints per label: (x0, x1, y0, y1)
) {
    if (labels_out) {
        const int64_t total = static_cast<int64_t>(h) * w;
        for (int64_t i = 0; i < total; ++i) labels_out[i] = -1;
    }
    boxes_out.clear();
    if (h <= 0 || w <= 0) return 0;

    std::vector<CcRun> runs;
    std::vector<int32_t> row_start(static_cast<size_t>(h) + 1, 0);
    for (int32_t y = 0; y < h; ++y) {
        row_start[static_cast<size_t>(y)] = static_cast<int32_t>(runs.size());
        const uint8_t* row = mask + static_cast<int64_t>(y) * w;
        int32_t x = 0;
        while (x < w) {
            while (x < w && !row[x]) ++x;
            if (x >= w) break;
            const int32_t x0 = x;
            while (x < w && row[x]) ++x;
            const int32_t idx = static_cast<int32_t>(runs.size());
            runs.push_back({y, x0, x, idx});
        }
    }
    row_start[static_cast<size_t>(h)] = static_cast<int32_t>(runs.size());
    const int32_t n_runs = static_cast<int32_t>(runs.size());
    if (n_runs == 0) return 0;

    for (int32_t y = 1; y < h; ++y) {
        int32_t pi = row_start[static_cast<size_t>(y - 1)];
        const int32_t p1 = row_start[static_cast<size_t>(y)];
        int32_t ci = p1;
        const int32_t c1 = row_start[static_cast<size_t>(y + 1)];
        while (pi < p1 && ci < c1) {
            const CcRun& pr = runs[static_cast<size_t>(pi)];
            const CcRun& cr = runs[static_cast<size_t>(ci)];
            if (pr.x0 <= cr.x1 && cr.x0 <= pr.x1) {
                const int32_t ra = cc_find(runs, pi);
                const int32_t rb = cc_find(runs, ci);
                if (ra != rb) {
                    if (ra < rb) runs[static_cast<size_t>(rb)].parent = ra;
                    else runs[static_cast<size_t>(ra)].parent = rb;
                }
            }
            if (pr.x1 < cr.x1) ++pi;
            else ++ci;
        }
    }

    std::vector<int32_t> root_to_lab(static_cast<size_t>(n_runs), -1);
    int32_t n_labs = 0;
    for (int32_t i = 0; i < n_runs; ++i) {
        const int32_t rt = cc_find(runs, i);
        int32_t lab = root_to_lab[static_cast<size_t>(rt)];
        const CcRun& run = runs[static_cast<size_t>(i)];
        if (lab < 0) {
            lab = n_labs++;
            root_to_lab[static_cast<size_t>(rt)] = lab;
            boxes_out.push_back(run.x0);
            boxes_out.push_back(run.x1);
            boxes_out.push_back(run.r);
            boxes_out.push_back(run.r + 1);
        } else {
            int32_t* b = &boxes_out[static_cast<size_t>(lab) * 4];
            if (run.x0 < b[0]) b[0] = run.x0;
            if (run.x1 > b[1]) b[1] = run.x1;
            if (run.r + 1 > b[3]) b[3] = run.r + 1;
        }
        if (labels_out) {
            int32_t* dst = labels_out + static_cast<int64_t>(run.r) * w;
            for (int32_t x = run.x0; x < run.x1; ++x) dst[x] = lab;
        }
    }
    return n_labs;
}

}  // namespace

// 21. Exact fused Canvas.triangles + 4x4 coverage downsample + constant-RGB blend.
// Replaces float32 (bh, bw) allocation, mask float conversion, np.maximum, 4x4 mean, and broadcast blend.
// Returns 0 on success, -1 on OOM, -2 on invalid arguments.
DSFF_API int32_t dsff_dash_triangles_blend(
    float* dst_rgb,
    float* dst_alpha,
    int64_t dst_row_stride_px,
    int32_t h,
    int32_t w,
    int32_t empty,
    const double* pos_pts,
    const double* pos_uv,
    int64_t n_pos,
    const double* neg_pts,
    const double* neg_uv,
    int64_t n_neg,
    const uint8_t* mask_u8,
    float r,
    float g,
    float b,
    float a_total
) {
    if (h < 0 || w < 0 || dst_row_stride_px < w) return -2;
    if (h == 0 || w == 0) return 0;
    if (!dst_rgb) return -2;

    const int32_t bh = h * 4;
    const int32_t bw = w * 4;
    const size_t n_sub = static_cast<size_t>(bh) * static_cast<size_t>(bw);

    const uint8_t* cov_ro = mask_u8;
    uint8_t* cov_owned = nullptr;
    if (n_pos > 0 || n_neg > 0) {
        if (mask_u8) {
            cov_owned = static_cast<uint8_t*>(std::malloc(n_sub));
            if (!cov_owned) return -1;
            std::memcpy(cov_owned, mask_u8, n_sub);
        } else {
            cov_owned = static_cast<uint8_t*>(std::calloc(n_sub, 1));
            if (!cov_owned) return -1;
        }
        if (n_pos > 0 && pos_pts && pos_uv) {
            dash_curves_raster_u8(cov_owned, bh, bw, pos_pts, pos_uv, n_pos, 1);
        }
        if (n_neg > 0 && neg_pts && neg_uv) {
            dash_curves_raster_u8(cov_owned, bh, bw, neg_pts, neg_uv, n_neg, -1);
        }
        cov_ro = cov_owned;
    }
    if (!cov_ro) return 0;

    for (int32_t oy = 0; oy < h; ++oy) {
        const uint8_t* c0 = cov_ro + static_cast<int64_t>(oy * 4 + 0) * bw;
        const uint8_t* c1 = c0 + bw;
        const uint8_t* c2 = c1 + bw;
        const uint8_t* c3 = c2 + bw;
        float* dr = dst_rgb + static_cast<int64_t>(oy) * dst_row_stride_px * 3;
        float* da = dst_alpha ? (dst_alpha + static_cast<int64_t>(oy) * dst_row_stride_px) : nullptr;
        for (int32_t ox = 0; ox < w; ++ox) {
            const int32_t sx = ox * 4;
            uint32_t w0, w1, w2, w3;
            std::memcpy(&w0, c0 + sx, 4);
            std::memcpy(&w1, c1 + sx, 4);
            std::memcpy(&w2, c2 + sx, 4);
            std::memcpy(&w3, c3 + sx, 4);
            if ((w0 | w1 | w2 | w3) == 0u) continue;
            int cnt = 0;
            cnt += (c0[sx + 0] != 0) + (c0[sx + 1] != 0) + (c0[sx + 2] != 0) + (c0[sx + 3] != 0);
            cnt += (c1[sx + 0] != 0) + (c1[sx + 1] != 0) + (c1[sx + 2] != 0) + (c1[sx + 3] != 0);
            cnt += (c2[sx + 0] != 0) + (c2[sx + 1] != 0) + (c2[sx + 2] != 0) + (c2[sx + 3] != 0);
            cnt += (c3[sx + 0] != 0) + (c3[sx + 1] != 0) + (c3[sx + 2] != 0) + (c3[sx + 3] != 0);
            const float a = (static_cast<float>(cnt) * 0.0625f) * a_total;
            const int64_t ox3 = static_cast<int64_t>(ox) * 3;
            if (empty) {
                dr[ox3 + 0] = r * a;
                dr[ox3 + 1] = g * a;
                dr[ox3 + 2] = b * a;
                if (da) da[ox] = a;
            } else {
                const float inv = 1.0f - a;
                dr[ox3 + 0] = dr[ox3 + 0] * inv + r * a;
                dr[ox3 + 1] = dr[ox3 + 1] * inv + g * a;
                dr[ox3 + 2] = dr[ox3 + 2] * inv + b * a;
                if (da) da[ox] = da[ox] * inv + a;
            }
        }
    }

    std::free(cov_owned);
    return 0;
}

// 22. Exact fused direct quad rasterizer + Porter-Duff source-over blend into Canvas buffers.
// Avoids intermediate (H, W, 3) + (H, W) layer allocations and zero-alpha blending for uncached quads.
// Writes into dst_rgb / dst_alpha starting at buffer origin (buf_x0, buf_y0) with stride dst_stride_px.
// Sets *hit_y0, *hit_y1 in canvas coordinates [first, last+1) where any pixel was written (0, 0 if none).
DSFF_API int32_t dsff_dash_quad_blend_direct(
    float* dst_rgb,
    float* dst_alpha,
    int64_t dst_stride_px,
    int32_t buf_x0,
    int32_t buf_y0,
    int32_t x0,
    int32_t x1,
    int32_t y0,
    int32_t y1,
    double a00,
    double a01,
    double a10,
    double a11,
    double tx,
    double ty,
    double ox,
    double oy,
    double scale,
    double pres_w,
    double pres_h,
    float c0,
    float c1,
    float c2,
    float op_a,
    int32_t square_alpha,
    int32_t empty,
    const float* img,
    int32_t ih,
    int32_t iw,
    int32_t tx0,
    int32_t tx1,
    int32_t ty0,
    int32_t ty1,
    int32_t has_xform,
    double pu,
    double pv,
    double su,
    double sv,
    int32_t* hit_y0,
    int32_t* hit_y1
) {
    if (!dst_rgb || !hit_y0 || !hit_y1) return -2;
    *hit_y0 = 0;
    *hit_y1 = 0;
    if (x1 <= x0 || y1 <= y0 || op_a == 0.0f || !(scale > 0.0)) return 0;
    if (img) {
        if (ih <= 0 || iw <= 0) return -2;
        if (tx1 <= tx0 || ty1 <= ty0) return 0;
        if (tx0 < 0) tx0 = 0;
        if (tx1 > iw) tx1 = iw;
        if (ty0 < 0) ty0 = 0;
        if (ty1 > ih) ty1 = ih;
    }

    const double det = a00 * a11 - a01 * a10;
    if (det == 0.0 || !std::isfinite(det)) return -2;
    const double inv_det = 1.0 / det;
    const double i00 = a11 * inv_det;
    const double i01 = -a01 * inv_det;
    const double i10 = -a10 * inv_det;
    const double i11 = a00 * inv_det;

    const int32_t bw = x1 - x0;
    const int32_t bh = y1 - y0;
    double wx_stk[2048], wy_stk[2048];
    double* wx = (bw <= 2048) ? wx_stk : static_cast<double*>(std::malloc(static_cast<size_t>(bw) * sizeof(double)));
    double* wy = (bh <= 2048) ? wy_stk : static_cast<double*>(std::malloc(static_cast<size_t>(bh) * sizeof(double)));
    if (!wx || !wy) {
        if (wx != wx_stk) std::free(wx);
        if (wy != wy_stk) std::free(wy);
        return -1;
    }
    const double hw = pres_w * 0.5;
    const double hh = pres_h * 0.5;
    for (int32_t i = 0; i < bw; ++i) {
        wx[i] = (static_cast<double>(x0 + i) + 0.5 + ox) / scale - hw - tx;
    }
    for (int32_t j = 0; j < bh; ++j) {
        wy[j] = hh - (static_cast<double>(y0 + j) + 0.5 + oy) / scale - ty;
    }
    auto free_wxy = [&]() {
        if (wx != wx_stk) std::free(wx);
        if (wy != wy_stk) std::free(wy);
    };

    if (i01 == 0.0 && i10 == 0.0) {
        int32_t ix0 = bw, ix1 = 0;
        for (int32_t i = 0; i < bw; ++i) {
            const double u = (wx[i] * i00 + 50.0) / 100.0;
            if (u >= 0.0 && u <= 1.0) {
                if (i < ix0) ix0 = i;
                ix1 = i + 1;
            }
        }
        int32_t iy0 = bh, iy1 = 0;
        for (int32_t j = 0; j < bh; ++j) {
            const double v = (wy[j] * i11 + 50.0) / 100.0;
            if (v >= 0.0 && v <= 1.0) {
                if (j < iy0) iy0 = j;
                iy1 = j + 1;
            }
        }
        if (ix0 >= ix1 || iy0 >= iy1) {
            free_wxy();
            return 0;
        }
        const int32_t nx0 = x0 + ix0;
        const int32_t ny0 = y0 + iy0;
        const int32_t nu = ix1 - ix0;
        const int32_t nv = iy1 - iy0;

        if (!img) {
            const float eff_a = square_alpha ? (op_a * op_a) : op_a;
            const float pr0 = c0 * eff_a, pr1 = c1 * eff_a, pr2 = c2 * eff_a;
            const float inv = 1.0f - eff_a;
            for (int32_t j = 0; j < nv; ++j) {
                const int64_t row_off = static_cast<int64_t>(ny0 + j - buf_y0) * dst_stride_px + (nx0 - buf_x0);
                float* dr = dst_rgb + row_off * 3;
                float* da = dst_alpha ? (dst_alpha + row_off) : nullptr;
                if (empty) {
                    for (int32_t i = 0; i < nu; ++i) {
                        dr[i * 3 + 0] = pr0;
                        dr[i * 3 + 1] = pr1;
                        dr[i * 3 + 2] = pr2;
                        if (da) da[i] = eff_a;
                    }
                } else {
                    for (int32_t i = 0; i < nu; ++i) {
                        dr[i * 3 + 0] = dr[i * 3 + 0] * inv + pr0;
                        dr[i * 3 + 1] = dr[i * 3 + 1] * inv + pr1;
                        dr[i * 3 + 2] = dr[i * 3 + 2] * inv + pr2;
                        if (da) da[i] = da[i] * inv + eff_a;
                    }
                }
            }
            free_wxy();
            *hit_y0 = ny0;
            *hit_y1 = ny0 + nv;
            return 0;
        }

        int32_t sx0_stk[2048], sx1_stk[2048];
        float fx_stk[2048], gx_stk[2048];
        int32_t* sx0 = (nu <= 2048) ? sx0_stk : static_cast<int32_t*>(std::malloc(static_cast<size_t>(nu) * sizeof(int32_t)));
        int32_t* sx1 = (nu <= 2048) ? sx1_stk : static_cast<int32_t*>(std::malloc(static_cast<size_t>(nu) * sizeof(int32_t)));
        float* fx = (nu <= 2048) ? fx_stk : static_cast<float*>(std::malloc(static_cast<size_t>(nu) * sizeof(float)));
        float* gx = (nu <= 2048) ? gx_stk : static_cast<float*>(std::malloc(static_cast<size_t>(nu) * sizeof(float)));
        float* hbuf0 = static_cast<float*>(std::malloc(static_cast<size_t>(nu) * 4 * sizeof(float)));
        float* hbuf1 = static_cast<float*>(std::malloc(static_cast<size_t>(nu) * 4 * sizeof(float)));
        auto free_sep = [&]() {
            if (sx0 != sx0_stk) std::free(sx0);
            if (sx1 != sx1_stk) std::free(sx1);
            if (fx != fx_stk) std::free(fx);
            if (gx != gx_stk) std::free(gx);
            std::free(hbuf0);
            std::free(hbuf1);
        };
        if (!sx0 || !sx1 || !fx || !gx || !hbuf0 || !hbuf1) {
            free_sep();
            free_wxy();
            return -1;
        }
        const float wf = static_cast<float>(iw);
        const float hf = static_cast<float>(ih);
        const int32_t wm1 = iw - 1;
        const int32_t hm1 = ih - 1;
        const float fpu = static_cast<float>(pu);
        const float fpv = static_cast<float>(pv);
        const float fsu = static_cast<float>(su);
        const float fsv = static_cast<float>(sv);
        for (int32_t i = 0; i < nu; ++i) {
            const float uf = static_cast<float>((wx[ix0 + i] * i00 + 50.0) / 100.0);
            float u = has_xform ? (fsu * (uf + fpu)) : uf;
            u = u < 0.0f ? 0.0f : (u > 1.0f ? 1.0f : u);
            const float x = u * wf - 0.5f;
            const float xf = std::floor(x);
            const int32_t xi = static_cast<int32_t>(xf);
            sx0[i] = (xi < 0 ? 0 : (xi > wm1 ? wm1 : xi)) * 4;
            sx1[i] = ((xi + 1) < 0 ? 0 : ((xi + 1) > wm1 ? wm1 : (xi + 1))) * 4;
            fx[i] = x - xf;
            gx[i] = 1.0f - fx[i];
        }
        // Clip horizontal range to texture's non-zero alpha columns [tx0, tx1).
        const int32_t tx0_4 = tx0 * 4;
        const int32_t tx1_4 = tx1 * 4;
        int32_t c_lo = nu, c_hi = 0;
        for (int32_t i = 0; i < nu; ++i) {
            if (sx1[i] >= tx0_4 && sx0[i] < tx1_4) {
                if (i < c_lo) c_lo = i;
                c_hi = i + 1;
            }
        }
        if (c_lo >= c_hi) {
            free_sep();
            free_wxy();
            return 0;
        }
        const int32_t nx_eff = nx0 + c_lo;
        const int32_t nu_eff = c_hi - c_lo;
        const int32_t* sx0_e = sx0 + c_lo;
        const int32_t* sx1_e = sx1 + c_lo;
        const float* fx_e = fx + c_lo;
        const float* gx_e = gx + c_lo;
        int32_t cy0 = -1, cy1 = -1;
        bool cnz0 = false, cnz1 = false;
        auto fill_hrow = [&](int32_t sy, float* dst) -> bool {
            const float* r = img + static_cast<int64_t>(sy) * iw * 4;
            bool nz = false;
            for (int32_t i = 0; i < nu_eff; ++i) {
                const int32_t o0 = sx0_e[i], o1 = sx1_e[i];
                if (r[o0 + 3] != 0.0f || r[o1 + 3] != 0.0f) nz = true;
#if DSFF_HAS_SSE2
                const __m128 h = _mm_add_ps(
                    _mm_mul_ps(_mm_loadu_ps(r + o0), _mm_set1_ps(gx_e[i])),
                    _mm_mul_ps(_mm_loadu_ps(r + o1), _mm_set1_ps(fx_e[i]))
                );
                _mm_storeu_ps(dst + i * 4, h);
#else
                const float fxi = fx_e[i], gxi = gx_e[i];
                dst[i * 4 + 0] = r[o0 + 0] * gxi + r[o1 + 0] * fxi;
                dst[i * 4 + 1] = r[o0 + 1] * gxi + r[o1 + 1] * fxi;
                dst[i * 4 + 2] = r[o0 + 2] * gxi + r[o1 + 2] * fxi;
                dst[i * 4 + 3] = r[o0 + 3] * gxi + r[o1 + 3] * fxi;
#endif
            }
            return nz;
        };
        const bool op_is_one = (op_a == 1.0f);
        int32_t min_j = nv, max_j = -1;
#if DSFF_HAS_SSE2
        const __m128 vcol = _mm_set_ps(1.0f, c2, c1, c0);
#endif
        for (int32_t j = 0; j < nv; ++j) {
            const float vf = static_cast<float>((wy[iy0 + j] * i11 + 50.0) / 100.0);
            float v = has_xform ? (1.0f - fsv * (vf + fpv)) : (1.0f - vf);
            v = v < 0.0f ? 0.0f : (v > 1.0f ? 1.0f : v);
            const float y = v * hf - 0.5f;
            const float yf = std::floor(y);
            const int32_t yi = static_cast<int32_t>(yf);
            const int32_t sy0 = yi < 0 ? 0 : (yi > hm1 ? hm1 : yi);
            const int32_t sy1 = (yi + 1) < 0 ? 0 : ((yi + 1) > hm1 ? hm1 : (yi + 1));
            if (sy1 < ty0 || sy0 >= ty1) continue;
            const float fyj = y - yf;
            const float gyj = 1.0f - fyj;

            const float* hr0;
            const float* hr1;
            bool nz;
            if (sy0 == cy0 && sy1 == cy1) {
                hr0 = hbuf0; hr1 = hbuf1; nz = cnz0 || cnz1;
            } else if (sy0 == cy1 && cy1 >= 0) {
                std::swap(hbuf0, hbuf1); std::swap(cy0, cy1); std::swap(cnz0, cnz1);
                if (sy1 == cy0) {
                    hr0 = hbuf0; hr1 = hbuf0; nz = cnz0;
                } else {
                    cy1 = sy1; cnz1 = fill_hrow(sy1, hbuf1);
                    hr0 = hbuf0; hr1 = hbuf1; nz = cnz0 || cnz1;
                }
            } else {
                if (sy0 != cy0) { cy0 = sy0; cnz0 = fill_hrow(sy0, hbuf0); }
                hr0 = hbuf0;
                if (sy1 == sy0) {
                    hr1 = hbuf0; nz = cnz0;
                } else {
                    if (sy1 != cy1) { cy1 = sy1; cnz1 = fill_hrow(sy1, hbuf1); }
                    hr1 = hbuf1; nz = cnz0 || cnz1;
                }
            }
            if (!nz) continue;

            const int64_t row_off = static_cast<int64_t>(ny0 + j - buf_y0) * dst_stride_px + (nx_eff - buf_x0);
            float* dr = dst_rgb + row_off * 3;
            float* da = dst_alpha ? (dst_alpha + row_off) : nullptr;
            bool row_hit = false;
#if DSFF_HAS_SSE2
            const __m128 vfy = _mm_set1_ps(fyj);
            const __m128 vgy = _mm_set1_ps(gyj);
            auto blend_row = [&](auto is_empty_tag, auto has_da_tag) {
                constexpr bool kEmpty = decltype(is_empty_tag)::value;
                constexpr bool kHasDa = decltype(has_da_tag)::value;
                for (int32_t i = 0; i < nu_eff; ++i) {
                    const float* p0 = hr0 + i * 4;
                    const float* p1 = hr1 + i * 4;
                    if (p0[3] == 0.0f && p1[3] == 0.0f) continue;
                    const __m128 s = _mm_add_ps(_mm_mul_ps(_mm_loadu_ps(p0), vgy), _mm_mul_ps(_mm_loadu_ps(p1), vfy));
                    const float sa = _mm_cvtss_f32(_mm_shuffle_ps(s, s, _MM_SHUFFLE(3, 3, 3, 3)));
                    float av = op_is_one ? sa : (sa * op_a);
                    if (square_alpha) av = av * av;
                    if (av == 0.0f) continue;
                    row_hit = true;
                    const __m128 src = _mm_mul_ps(_mm_mul_ps(s, vcol), _mm_set1_ps(av));
                    float* dpx = dr + static_cast<int64_t>(i) * 3;
                    if constexpr (kEmpty) {
                        _mm_storel_pi(reinterpret_cast<__m64*>(dpx), src);
                        _mm_store_ss(dpx + 2, _mm_movehl_ps(src, src));
                        if constexpr (kHasDa) da[i] = av;
                    } else {
                        const float inv = 1.0f - av;
                        const __m128 vinv = _mm_set1_ps(inv);
                        const __m128 vd = _mm_set_ps(0.0f, dpx[2], dpx[1], dpx[0]);
                        const __m128 res = _mm_add_ps(_mm_mul_ps(vd, vinv), src);
                        _mm_storel_pi(reinterpret_cast<__m64*>(dpx), res);
                        _mm_store_ss(dpx + 2, _mm_movehl_ps(res, res));
                        if constexpr (kHasDa) da[i] = da[i] * inv + av;
                    }
                }
            };
            if (empty) {
                if (da) blend_row(std::true_type{}, std::true_type{});
                else blend_row(std::true_type{}, std::false_type{});
            } else {
                if (da) blend_row(std::false_type{}, std::true_type{});
                else blend_row(std::false_type{}, std::false_type{});
            }
#else
            for (int32_t i = 0; i < nu_eff; ++i) {
                const float* p0 = hr0 + i * 4;
                const float* p1 = hr1 + i * 4;
                if (p0[3] == 0.0f && p1[3] == 0.0f) continue;
                const float sa = p0[3] * gyj + p1[3] * fyj;
                float av = op_is_one ? sa : (sa * op_a);
                if (square_alpha) av = av * av;
                if (av == 0.0f) continue;
                row_hit = true;
                const float s0 = p0[0] * gyj + p1[0] * fyj;
                const float s1 = p0[1] * gyj + p1[1] * fyj;
                const float s2 = p0[2] * gyj + p1[2] * fyj;
                const int64_t i3 = static_cast<int64_t>(i) * 3;
                if (empty) {
                    dr[i3 + 0] = (s0 * c0) * av;
                    dr[i3 + 1] = (s1 * c1) * av;
                    dr[i3 + 2] = (s2 * c2) * av;
                    if (da) da[i] = av;
                } else {
                    const float inv = 1.0f - av;
                    dr[i3 + 0] = dr[i3 + 0] * inv + (s0 * c0) * av;
                    dr[i3 + 1] = dr[i3 + 1] * inv + (s1 * c1) * av;
                    dr[i3 + 2] = dr[i3 + 2] * inv + (s2 * c2) * av;
                    if (da) da[i] = da[i] * inv + av;
                }
            }
#endif
            if (row_hit) {
                if (j < min_j) min_j = j;
                max_j = j;
            }
        }
        free_sep();
        free_wxy();
        if (max_j >= min_j) {
            *hit_y0 = ny0 + min_j;
            *hit_y1 = ny0 + max_j + 1;
        }
        return 0;
    }

    // Rotated / sheared direct blend branch (zero allocation, clips to texture non-zero alpha box).
    // Only clip an edge when the corresponding texture border is transparent (otherwise clamping
    // maps out-of-range xform UVs onto the opaque border texel!).
    double u_min_clip = 0.0, u_max_clip = 1.0;
    double v_min_clip = 0.0, v_max_clip = 1.0;
    if (img) {
        const double uc_lo = (tx0 > 0) ? std::max(0.0, (static_cast<double>(tx0) - 1.5) / static_cast<double>(iw)) : -1e9;
        const double uc_hi = (tx1 < iw) ? std::min(1.0, (static_cast<double>(tx1) + 1.5) / static_cast<double>(iw)) : 1e9;
        const double vc_lo = (ty0 > 0) ? std::max(0.0, (static_cast<double>(ty0) - 1.5) / static_cast<double>(ih)) : -1e9;
        const double vc_hi = (ty1 < ih) ? std::min(1.0, (static_cast<double>(ty1) + 1.5) / static_cast<double>(ih)) : 1e9;
        if (!has_xform) {
            if (tx0 > 0) u_min_clip = uc_lo;
            if (tx1 < iw) u_max_clip = uc_hi;
            if (ty1 < ih) v_min_clip = std::max(0.0, 1.0 - vc_hi);
            if (ty0 > 0) v_max_clip = std::min(1.0, 1.0 - vc_lo);
        } else {
            if (su > 1e-12) {
                if (tx0 > 0) u_min_clip = std::max(0.0, uc_lo / su - pu - 1e-4);
                if (tx1 < iw) u_max_clip = std::min(1.0, uc_hi / su - pu + 1e-4);
            } else if (su < -1e-12) {
                if (tx1 < iw) u_min_clip = std::max(0.0, uc_hi / su - pu - 1e-4);
                if (tx0 > 0) u_max_clip = std::min(1.0, uc_lo / su - pu + 1e-4);
            }
            if (sv > 1e-12) {
                if (ty1 < ih) v_min_clip = std::max(0.0, (1.0 - vc_hi) / sv - pv - 1e-4);
                if (ty0 > 0) v_max_clip = std::min(1.0, (1.0 - vc_lo) / sv - pv + 1e-4);
            } else if (sv < -1e-12) {
                if (ty0 > 0) v_min_clip = std::max(0.0, (1.0 - vc_lo) / sv - pv - 1e-4);
                if (ty1 < ih) v_max_clip = std::min(1.0, (1.0 - vc_hi) / sv - pv + 1e-4);
            }
        }
        if (u_min_clip > u_max_clip || v_min_clip > v_max_clip) {
            free_wxy();
            return 0;
        }
    }
    const double du_dx = i00 / (scale * 100.0);
    const double dv_dx = i01 / (scale * 100.0);
    auto row_x_span = [&](int32_t j, int32_t& xl, int32_t& xh) -> bool {
        double lo = 0.0, hi = static_cast<double>(bw - 1);
        const double u0 = ((wx[0] * i00 + wy[j] * i10) + 50.0) / 100.0;
        const double v0 = ((wx[0] * i01 + wy[j] * i11) + 50.0) / 100.0;
        if (std::fabs(du_dx) > 1e-15) {
            double a = (u_min_clip - u0) / du_dx;
            double b = (u_max_clip - u0) / du_dx;
            if (a > b) std::swap(a, b);
            if (a - 2.0 > lo) lo = a - 2.0;
            if (b + 2.0 < hi) hi = b + 2.0;
        } else if (u0 < u_min_clip - 1e-6 || u0 > u_max_clip + 1e-6) {
            return false;
        }
        if (std::fabs(dv_dx) > 1e-15) {
            double a = (v_min_clip - v0) / dv_dx;
            double b = (v_max_clip - v0) / dv_dx;
            if (a > b) std::swap(a, b);
            if (a - 2.0 > lo) lo = a - 2.0;
            if (b + 2.0 < hi) hi = b + 2.0;
        } else if (v0 < v_min_clip - 1e-6 || v0 > v_max_clip + 1e-6) {
            return false;
        }
        if (lo > hi) return false;
        xl = static_cast<int32_t>(std::floor(lo));
        xh = static_cast<int32_t>(std::ceil(hi)) + 1;
        if (xl < 0) xl = 0;
        if (xh > bw) xh = bw;
        return xl < xh;
    };

    const float wf = static_cast<float>(iw);
    const float hf = static_cast<float>(ih);
    const int32_t wm1 = iw - 1;
    const int32_t hm1 = ih - 1;
    const float fpu = static_cast<float>(pu);
    const float fpv = static_cast<float>(pv);
    const float fsu = static_cast<float>(su);
    const float fsv = static_cast<float>(sv);
    const double dc0 = static_cast<double>(c0);
    const double dc1 = static_cast<double>(c1);
    const double dc2 = static_cast<double>(c2);
    const double dop = static_cast<double>(op_a);
    const float eff_u = square_alpha ? (op_a * op_a) : op_a;
    const float cr0 = c0 * eff_u;
    const float cr1 = c1 * eff_u;
    const float cr2 = c2 * eff_u;
    const float inv_u = 1.0f - eff_u;
    int32_t min_j = bh, max_j = -1;

    for (int32_t j = 0; j < bh; ++j) {
        int32_t xl, xh;
        if (!row_x_span(j, xl, xh)) continue;
        const double wy_i10 = wy[j] * i10;
        const double wy_i11 = wy[j] * i11;
        const int64_t row_base = static_cast<int64_t>(y0 + j - buf_y0) * dst_stride_px + (x0 - buf_x0);
        float* dr = dst_rgb + row_base * 3;
        float* da = dst_alpha ? (dst_alpha + row_base) : nullptr;
        bool row_hit = false;
        for (int32_t i = xl; i < xh; ++i) {
            const double u = ((wx[i] * i00 + wy_i10) + 50.0) / 100.0;
            if (!(u >= 0.0 && u <= 1.0)) continue;
            const double vm = ((wx[i] * i01 + wy_i11) + 50.0) / 100.0;
            if (!(vm >= 0.0 && vm <= 1.0)) continue;
            const int64_t i3 = static_cast<int64_t>(i) * 3;
            if (!img) {
                row_hit = true;
                if (empty) {
                    dr[i3 + 0] = cr0;
                    dr[i3 + 1] = cr1;
                    dr[i3 + 2] = cr2;
                    if (da) da[i] = eff_u;
                } else {
                    dr[i3 + 0] = dr[i3 + 0] * inv_u + cr0;
                    dr[i3 + 1] = dr[i3 + 1] * inv_u + cr1;
                    dr[i3 + 2] = dr[i3 + 2] * inv_u + cr2;
                    if (da) da[i] = da[i] * inv_u + eff_u;
                }
                continue;
            }
            const float uf = static_cast<float>(u);
            const float vf = static_cast<float>(vm);
            float uc = has_xform ? (fsu * (uf + fpu)) : uf;
            float vc = has_xform ? (1.0f - fsv * (vf + fpv)) : (1.0f - vf);
            uc = uc < 0.0f ? 0.0f : (uc > 1.0f ? 1.0f : uc);
            vc = vc < 0.0f ? 0.0f : (vc > 1.0f ? 1.0f : vc);
            const float sx = uc * wf - 0.5f;
            const float sy = vc * hf - 0.5f;
            const int32_t xi = (sx < 0.0f) ? -1 : static_cast<int32_t>(sx);
            const int32_t yi = (sy < 0.0f) ? -1 : static_cast<int32_t>(sy);
            const int32_t rx0 = xi < 0 ? 0 : (xi > wm1 ? wm1 : xi);
            const int32_t rx1 = (xi + 1) < 0 ? 0 : ((xi + 1) > wm1 ? wm1 : (xi + 1));
            const int32_t ry0 = yi < 0 ? 0 : (yi > hm1 ? hm1 : yi);
            const int32_t ry1 = (yi + 1) < 0 ? 0 : ((yi + 1) > hm1 ? hm1 : (yi + 1));
            const float* p00 = img + (static_cast<int64_t>(ry0) * iw + rx0) * 4;
            const float* p01 = img + (static_cast<int64_t>(ry0) * iw + rx1) * 4;
            const float* p10 = img + (static_cast<int64_t>(ry1) * iw + rx0) * 4;
            const float* p11 = img + (static_cast<int64_t>(ry1) * iw + rx1) * 4;
            if (p00[3] == 0.0f && p01[3] == 0.0f && p10[3] == 0.0f && p11[3] == 0.0f) continue;
            const double dfx = static_cast<double>(sx) - static_cast<double>(xi);
            const double dfy = static_cast<double>(sy) - static_cast<double>(yi);
            const double dgx = 1.0 - dfx;
            const double dgy = 1.0 - dfy;
            double s3 = (static_cast<double>(p00[3]) * dgx) * dgy;
            s3 += (static_cast<double>(p01[3]) * dfx) * dgy;
            s3 += (static_cast<double>(p10[3]) * dgx) * dfy;
            s3 += (static_cast<double>(p11[3]) * dfx) * dfy;
            double ai = s3 * dop;
            if (square_alpha) ai = ai * ai;
            if (ai == 0.0) continue;
            row_hit = true;
            const float af = static_cast<float>(ai);
#if DSFF_HAS_SSE2
            const __m128d vdgx = _mm_set1_pd(dgx);
            const __m128d vdfx = _mm_set1_pd(dfx);
            const __m128d vdgy = _mm_set1_pd(dgy);
            const __m128d vdfy = _mm_set1_pd(dfy);
            const __m128d a00v = _mm_cvtps_pd(_mm_loadu_ps(p00));
            const __m128d a01v = _mm_cvtps_pd(_mm_loadu_ps(p01));
            const __m128d a10v = _mm_cvtps_pd(_mm_loadu_ps(p10));
            const __m128d a11v = _mm_cvtps_pd(_mm_loadu_ps(p11));
            __m128d s01 = _mm_mul_pd(_mm_mul_pd(a00v, vdgx), vdgy);
            s01 = _mm_add_pd(s01, _mm_mul_pd(_mm_mul_pd(a01v, vdfx), vdgy));
            s01 = _mm_add_pd(s01, _mm_mul_pd(_mm_mul_pd(a10v, vdgx), vdfy));
            s01 = _mm_add_pd(s01, _mm_mul_pd(_mm_mul_pd(a11v, vdfx), vdfy));
            const __m128d vres01 = _mm_mul_pd(_mm_mul_pd(s01, _mm_set_pd(dc1, dc0)), _mm_set1_pd(ai));
            alignas(16) double r01[2];
            _mm_store_pd(r01, vres01);
            double s2 = (static_cast<double>(p00[2]) * dgx) * dgy;
            s2 += (static_cast<double>(p01[2]) * dfx) * dgy;
            s2 += (static_cast<double>(p10[2]) * dgx) * dfy;
            s2 += (static_cast<double>(p11[2]) * dfx) * dfy;
            const float sr0 = static_cast<float>(r01[0]);
            const float sr1 = static_cast<float>(r01[1]);
            const float sr2 = static_cast<float>((s2 * dc2) * ai);
#else
            double s0 = (static_cast<double>(p00[0]) * dgx) * dgy;
            s0 += (static_cast<double>(p01[0]) * dfx) * dgy;
            s0 += (static_cast<double>(p10[0]) * dgx) * dfy;
            s0 += (static_cast<double>(p11[0]) * dfx) * dfy;
            double s1 = (static_cast<double>(p00[1]) * dgx) * dgy;
            s1 += (static_cast<double>(p01[1]) * dfx) * dgy;
            s1 += (static_cast<double>(p10[1]) * dgx) * dfy;
            s1 += (static_cast<double>(p11[1]) * dfx) * dfy;
            double s2 = (static_cast<double>(p00[2]) * dgx) * dgy;
            s2 += (static_cast<double>(p01[2]) * dfx) * dgy;
            s2 += (static_cast<double>(p10[2]) * dgx) * dfy;
            s2 += (static_cast<double>(p11[2]) * dfx) * dfy;
            const float sr0 = static_cast<float>((s0 * dc0) * ai);
            const float sr1 = static_cast<float>((s1 * dc1) * ai);
            const float sr2 = static_cast<float>((s2 * dc2) * ai);
#endif
            if (empty) {
                dr[i3 + 0] = sr0;
                dr[i3 + 1] = sr1;
                dr[i3 + 2] = sr2;
                if (da) da[i] = af;
            } else {
                const float inv = 1.0f - af;
                dr[i3 + 0] = dr[i3 + 0] * inv + sr0;
                dr[i3 + 1] = dr[i3 + 1] * inv + sr1;
                dr[i3 + 2] = dr[i3 + 2] * inv + sr2;
                if (da) da[i] = da[i] * inv + af;
            }
        }
        if (row_hit) {
            if (j < min_j) min_j = j;
            max_j = j;
        }
    }
    free_wxy();
    if (max_j >= min_j) {
        *hit_y0 = y0 + min_j;
        *hit_y1 = y0 + max_j + 1;
    }
    return 0;
}

// 23. Exact ROI Gaussian blur without Python p0 allocation/padding, optional weight multiply on output.
// a: (h, w, c) float32; weight: (h, w) float32; k: (m,) float32; out: (oh, ow, c) float32.
DSFF_API int32_t dsff_dash_blur_roi(
    const float* a,
    int64_t a_row_stride_elems,
    const float* weight,
    int64_t w_row_stride,
    int32_t c,
    const float* k,
    int32_t m,
    int32_t iy0,
    int32_t iy1,
    int32_t ix0,
    int32_t ix1,
    int32_t oy0,
    int32_t oy1,
    int32_t ox0,
    int32_t ox1,
    int32_t top_pad,
    int32_t bot_pad,
    int32_t left_pad,
    int32_t right_pad,
    int32_t mul_w_out,
    float* out
) {
    const int32_t ih = iy1 - iy0;
    const int32_t iw = ix1 - ix0;
    const int32_t oh = oy1 - oy0;
    const int32_t ow = ox1 - ox0;
    if (ih <= 0 || iw <= 0 || oh <= 0 || ow <= 0 || c <= 0 || m <= 0) return -2;
    if (!a || !weight || !k || !out) return -2;

    const int32_t c1 = c + 1;
    const int32_t ph = top_pad + ih + bot_pad;
    const int64_t row_elems = static_cast<int64_t>(iw) * c1;
    float* p0 = static_cast<float*>(std::malloc(static_cast<size_t>(ph) * static_cast<size_t>(row_elems) * sizeof(float)));
    if (!p0) return -1;

    if (top_pad > 0) {
        std::memset(p0, 0, static_cast<size_t>(top_pad) * static_cast<size_t>(row_elems) * sizeof(float));
    }
    if (bot_pad > 0) {
        std::memset(
            p0 + static_cast<int64_t>(top_pad + ih) * row_elems,
            0,
            static_cast<size_t>(bot_pad) * static_cast<size_t>(row_elems) * sizeof(float)
        );
    }
    for (int32_t y = 0; y < ih; ++y) {
        const float* a_row = a + static_cast<int64_t>(iy0 + y) * a_row_stride_elems + static_cast<int64_t>(ix0) * c;
        const float* w_row = weight + static_cast<int64_t>(iy0 + y) * w_row_stride + ix0;
        float* dst = p0 + static_cast<int64_t>(top_pad + y) * row_elems;
        if (c == 3) {
            for (int32_t x = 0; x < iw; ++x) {
                const float wv = w_row[x];
                const float* ap = a_row + static_cast<int64_t>(x) * 3;
                float* dp = dst + static_cast<int64_t>(x) * 4;
                dp[0] = ap[0] * wv;
                dp[1] = ap[1] * wv;
                dp[2] = ap[2] * wv;
                dp[3] = wv;
            }
        } else {
            for (int32_t x = 0; x < iw; ++x) {
                const float wv = w_row[x];
                const float* ap = a_row + static_cast<int64_t>(x) * c;
                float* dp = dst + static_cast<int64_t>(x) * c1;
                for (int32_t ch = 0; ch < c; ++ch) dp[ch] = ap[ch] * wv;
                dp[c] = wv;
            }
        }
    }

    const int32_t rc = dsff_dash_blur(p0, iw, c, k, m, left_pad, right_pad, oh, ow, out);
    std::free(p0);
    if (rc != 0) return rc;

    if (mul_w_out) {
        for (int32_t y = 0; y < oh; ++y) {
            const float* w_row = weight + static_cast<int64_t>(oy0 + y) * w_row_stride + ox0;
            float* d_row = out + static_cast<int64_t>(y) * ow * c;
            if (c == 3) {
                for (int32_t x = 0; x < ow; ++x) {
                    const float wv = w_row[x];
                    float* dp = d_row + static_cast<int64_t>(x) * 3;
                    dp[0] *= wv;
                    dp[1] *= wv;
                    dp[2] *= wv;
                }
            } else {
                for (int32_t x = 0; x < ow; ++x) {
                    const float wv = w_row[x];
                    float* dp = d_row + static_cast<int64_t>(x) * c;
                    for (int32_t ch = 0; ch < c; ++ch) dp[ch] *= wv;
                }
            }
        }
    }
    return 0;
}

// 24. Exact 8-connected components matching digital_dash._labels & _components.
// labels_out may be null (for _components). boxes_out allocated with malloc (4 * n_labs int32: x0, x1, y0, y1).
DSFF_API int32_t dsff_dash_cc_labels(
    const uint8_t* mask,
    int32_t h,
    int32_t w,
    int32_t* labels_out,
    int32_t** boxes_out
) {
    if (!boxes_out || h < 0 || w < 0) return -2;
    *boxes_out = nullptr;
    if (h == 0 || w == 0) return 0;
    if (!mask) return -2;

    std::vector<int32_t> boxes;
    const int32_t n_labs = cc_label_8conn(mask, h, w, labels_out, boxes);
    if (n_labs == 0) return 0;
    int32_t* buf = static_cast<int32_t*>(std::malloc(boxes.size() * sizeof(int32_t)));
    if (!buf) return -1;
    std::memcpy(buf, boxes.data(), boxes.size() * sizeof(int32_t));
    *boxes_out = buf;
    return n_labs;
}

// 25. Exact C++ translation of digital_dash._segment_labels (1-px 4-neighbor erode + 8-CC + 2x 4-neighbor dilate + bboxes).
DSFF_API int32_t dsff_dash_segment_labels(
    const uint8_t* mask,
    int32_t h,
    int32_t w,
    int32_t* labels_out,
    int32_t** boxes_out
) {
    if (!labels_out || !boxes_out || h < 0 || w < 0) return -2;
    *boxes_out = nullptr;
    if (h == 0 || w == 0) return 0;
    if (!mask) return -2;

    const size_t total = static_cast<size_t>(h) * static_cast<size_t>(w);
    uint8_t* core = static_cast<uint8_t*>(std::calloc(total, 1));
    int32_t* tmp_lab = static_cast<int32_t*>(std::malloc(total * sizeof(int32_t)));
    if (!core || !tmp_lab) {
        std::free(core);
        std::free(tmp_lab);
        return -1;
    }

    // 4-neighbor erosion (border pixels are 0 because padded with 0).
    for (int32_t y = 1; y < h - 1; ++y) {
        const uint8_t* r_up = mask + static_cast<int64_t>(y - 1) * w;
        const uint8_t* r_mid = mask + static_cast<int64_t>(y) * w;
        const uint8_t* r_dn = mask + static_cast<int64_t>(y + 1) * w;
        uint8_t* dst = core + static_cast<int64_t>(y) * w;
        for (int32_t x = 1; x < w - 1; ++x) {
            if (r_mid[x] && r_up[x] && r_dn[x] && r_mid[x - 1] && r_mid[x + 1]) {
                dst[x] = 1;
            }
        }
    }

    std::vector<int32_t> boxes;
    const int32_t n_labs = cc_label_8conn(core, h, w, labels_out, boxes);
    std::free(core);
    if (n_labs == 0) {
        std::free(tmp_lab);
        return 0;
    }

    // 2 rounds of 4-neighbor dilation inside mask in exact order: dy=-1 (up), dy=+1 (down), dx=-1 (left), dx=+1 (right).
    // Note: Python checks (grown < 0) & (shifted >= 0) sequentially across the 4 directions within each round!
    for (int round = 0; round < 2; ++round) {
        std::memcpy(tmp_lab, labels_out, total * sizeof(int32_t));
        for (int32_t y = 0; y < h; ++y) {
            const uint8_t* mrow = mask + static_cast<int64_t>(y) * w;
            int32_t* grow = tmp_lab + static_cast<int64_t>(y) * w;
            const int32_t* l_mid = labels_out + static_cast<int64_t>(y) * w;
            const int32_t* l_up = (y > 0) ? (labels_out + static_cast<int64_t>(y - 1) * w) : nullptr;
            const int32_t* l_dn = (y + 1 < h) ? (labels_out + static_cast<int64_t>(y + 1) * w) : nullptr;
            for (int32_t x = 0; x < w; ++x) {
                if (!mrow[x] || grow[x] >= 0) continue;
                // Direction order matching ((-1, 0), (1, 0), (0, -1), (0, 1)):
                // shifted[yd, xd] = labels[ys, xs]:
                //   dy = -1 => yd = 1..h, ys = 0..h-1 => l_up[x]
                //   dy = +1 => yd = 0..h-1, ys = 1..h => l_dn[x]
                //   dx = -1 => xd = 1..w, xs = 0..w-1 => l_mid[x - 1]
                //   dx = +1 => xd = 0..w-1, xs = 1..w => l_mid[x + 1]
                if (l_up && l_up[x] >= 0) { grow[x] = l_up[x]; continue; }
                if (l_dn && l_dn[x] >= 0) { grow[x] = l_dn[x]; continue; }
                if (x > 0 && l_mid[x - 1] >= 0) { grow[x] = l_mid[x - 1]; continue; }
                if (x + 1 < w && l_mid[x + 1] >= 0) { grow[x] = l_mid[x + 1]; continue; }
            }
        }
        std::memcpy(labels_out, tmp_lab, total * sizeof(int32_t));
    }
    std::free(tmp_lab);

    // Recompute tight bounding boxes after dilation.
    boxes.assign(static_cast<size_t>(n_labs) * 4, 0);
    for (int32_t i = 0; i < n_labs; ++i) {
        boxes[static_cast<size_t>(i) * 4 + 0] = w;
        boxes[static_cast<size_t>(i) * 4 + 1] = 0;
        boxes[static_cast<size_t>(i) * 4 + 2] = h;
        boxes[static_cast<size_t>(i) * 4 + 3] = 0;
    }
    for (int32_t y = 0; y < h; ++y) {
        const int32_t* row = labels_out + static_cast<int64_t>(y) * w;
        for (int32_t x = 0; x < w; ++x) {
            const int32_t lab = row[x];
            if (lab < 0) continue;
            int32_t* b = &boxes[static_cast<size_t>(lab) * 4];
            if (x < b[0]) b[0] = x;
            if (x + 1 > b[1]) b[1] = x + 1;
            if (y < b[2]) b[2] = y;
            if (y + 1 > b[3]) b[3] = y + 1;
        }
    }
    int32_t* buf = static_cast<int32_t*>(std::malloc(boxes.size() * sizeof(int32_t)));
    if (!buf) return -1;
    std::memcpy(buf, boxes.data(), boxes.size() * sizeof(int32_t));
    *boxes_out = buf;
    return n_labs;
}

// 26. Exact C++ translation of digital_dash._hull (Andrew's monotone chain on column-extreme corners or centres).
// Returns number of hull vertices; writes (x, y) pairs into pts_out (malloc'd, free via dsff_accel_free).
DSFF_API int32_t dsff_dash_hull(
    const uint8_t* group,
    int32_t gh,
    int32_t gw,
    int32_t x0,
    int32_t y0,
    int32_t corners,
    double** pts_out
) {
    if (!pts_out || gh < 0 || gw < 0) return -2;
    *pts_out = nullptr;
    if (gh == 0 || gw == 0) return 0;
    if (!group) return -2;

    std::vector<std::pair<double, double>> pts;
    pts.reserve(static_cast<size_t>(gw) * 4);
    for (int32_t x = 0; x < gw; ++x) {
        int32_t y_lo = -1, y_hi = -1;
        for (int32_t y = 0; y < gh; ++y) {
            if (group[static_cast<int64_t>(y) * gw + x]) {
                y_lo = y;
                break;
            }
        }
        if (y_lo < 0) continue;
        for (int32_t y = gh - 1; y >= y_lo; --y) {
            if (group[static_cast<int64_t>(y) * gw + x]) {
                y_hi = y;
                break;
            }
        }
        if (corners) {
            const double xx = static_cast<double>(x0 + x);
            const double y0d = static_cast<double>(y0 + y_lo);
            const double y1d = static_cast<double>(y0 + y_hi + 1);
            pts.push_back({xx, y0d});
            pts.push_back({xx + 1.0, y0d});
            pts.push_back({xx, y1d});
            pts.push_back({xx + 1.0, y1d});
        } else {
            const double xx = static_cast<double>(x0 + x) + 0.5;
            const double y0d = static_cast<double>(y0 + y_lo) + 0.5;
            pts.push_back({xx, y0d});
            if (y_hi != y_lo) {
                pts.push_back({xx, static_cast<double>(y0 + y_hi) + 0.5});
            }
        }
    }
    if (pts.empty()) return 0;
    std::sort(pts.begin(), pts.end());
    pts.erase(std::unique(pts.begin(), pts.end()), pts.end());
    if (pts.size() < 3) {
        double* buf = static_cast<double*>(std::malloc(pts.size() * 2 * sizeof(double)));
        if (!buf) return -1;
        for (size_t i = 0; i < pts.size(); ++i) {
            buf[i * 2 + 0] = pts[i].first;
            buf[i * 2 + 1] = pts[i].second;
        }
        *pts_out = buf;
        return static_cast<int32_t>(pts.size());
    }

    auto build_half = [](const std::vector<std::pair<double, double>>& src, bool rev) {
        std::vector<std::pair<double, double>> out;
        out.reserve(src.size());
        const size_t n = src.size();
        for (size_t idx = 0; idx < n; ++idx) {
            const auto& q = src[rev ? (n - 1 - idx) : idx];
            while (out.size() >= 2) {
                const auto& o = out[out.size() - 2];
                const auto& a = out[out.size() - 1];
                if ((a.first - o.first) * (q.second - o.second) - (a.second - o.second) * (q.first - o.first) <= 0.0) {
                    out.pop_back();
                } else {
                    break;
                }
            }
            out.push_back(q);
        }
        return out;
    };
    auto lower = build_half(pts, false);
    auto upper = build_half(pts, true);
    const size_t total = (lower.size() - 1) + (upper.size() - 1);
    double* buf = static_cast<double*>(std::malloc(total * 2 * sizeof(double)));
    if (!buf) return -1;
    size_t k = 0;
    for (size_t i = 0; i + 1 < lower.size(); ++i) {
        buf[k * 2 + 0] = lower[i].first;
        buf[k * 2 + 1] = lower[i].second;
        ++k;
    }
    for (size_t i = 0; i + 1 < upper.size(); ++i) {
        buf[k * 2 + 0] = upper[i].first;
        buf[k * 2 + 1] = upper[i].second;
        ++k;
    }
    *pts_out = buf;
    return static_cast<int32_t>(total);
}

// 27. Fused ss=2 box-filter + optional alpha unpremultiply + exact LUT/linear uint8 quantization.
// Matches Canvas._write_image(ss=2, alpha=..., srgb=...) bit-for-bit without allocating temp strips.
DSFF_API int32_t dsff_dash_write_image_ss2_lut(
    const float* src_rgb,
    int64_t src_rgb_stride_px,
    const float* src_alpha,
    int64_t src_alpha_stride_px,
    uint8_t* dst,
    int64_t dst_stride_px,
    int32_t dst_ch,
    int32_t out_h,
    int32_t out_w,
    const uint8_t* lut,
    int32_t lut_size
) {
    if (out_h < 0 || out_w < 0) return -2;
    if (out_h == 0 || out_w == 0) return 0;
    if (!src_rgb || !dst) return -2;
    const bool has_alpha = (src_alpha != nullptr);
    if (has_alpha ? (dst_ch != 4) : (dst_ch != 3)) return -2;
    if (lut && lut_size <= 0) return -2;

    const float scale = lut ? static_cast<float>(lut_size - 1) : 255.0f;
    const uint8_t z_byte = lut ? lut[0] : 0;
    auto quant = [&](float v) -> uint8_t {
        if (v < 0.0f) v = 0.0f;
        else if (v > 1.0f) v = 1.0f;
        const int32_t iv = static_cast<int32_t>(v * scale + 0.5f);
        return lut ? lut[iv] : static_cast<uint8_t>(iv);
    };

    for (int32_t y = 0; y < out_h; ++y) {
        const float* r0 = src_rgb + static_cast<int64_t>(y * 2) * src_rgb_stride_px * 3;
        const float* r1 = r0 + src_rgb_stride_px * 3;
        uint8_t* d = dst + static_cast<int64_t>(y) * dst_stride_px * dst_ch;
        if (!has_alpha) {
            int32_t x = 0;
#if DSFF_HAS_SSE2
            const __m128 vzero = _mm_setzero_ps();
            const __m128 vone = _mm_set1_ps(1.0f);
            const __m128 vq = _mm_set1_ps(0.25f);
            const __m128 vscale = _mm_set1_ps(scale);
            const __m128 vhalf = _mm_set1_ps(0.5f);
            for (; x + 5 <= out_w; x += 4) {
                const int64_t sx = static_cast<int64_t>(x * 2) * 3;
                const int64_t dx = static_cast<int64_t>(x) * 3;
                // Quick-skip 4 output pixels (24 floats per row) if all zero.
                const __m128 z0 = _mm_and_ps(
                    _mm_and_ps(_mm_cmpeq_ps(_mm_loadu_ps(r0 + sx + 0), vzero), _mm_cmpeq_ps(_mm_loadu_ps(r0 + sx + 4), vzero)),
                    _mm_and_ps(_mm_cmpeq_ps(_mm_loadu_ps(r0 + sx + 8), vzero), _mm_cmpeq_ps(_mm_loadu_ps(r0 + sx + 12), vzero))
                );
                const __m128 z1 = _mm_and_ps(
                    _mm_and_ps(_mm_cmpeq_ps(_mm_loadu_ps(r0 + sx + 16), vzero), _mm_cmpeq_ps(_mm_loadu_ps(r0 + sx + 20), vzero)),
                    _mm_and_ps(_mm_cmpeq_ps(_mm_loadu_ps(r1 + sx + 0), vzero), _mm_cmpeq_ps(_mm_loadu_ps(r1 + sx + 4), vzero))
                );
                const __m128 z2 = _mm_and_ps(
                    _mm_and_ps(_mm_cmpeq_ps(_mm_loadu_ps(r1 + sx + 8), vzero), _mm_cmpeq_ps(_mm_loadu_ps(r1 + sx + 12), vzero)),
                    _mm_and_ps(_mm_cmpeq_ps(_mm_loadu_ps(r1 + sx + 16), vzero), _mm_cmpeq_ps(_mm_loadu_ps(r1 + sx + 20), vzero))
                );
                if (_mm_movemask_ps(_mm_and_ps(_mm_and_ps(z0, z1), z2)) == 0xF) {
                    for (int k = 0; k < 12; ++k) d[dx + k] = z_byte;
                    continue;
                }
                auto box1 = [&](const float* p0, const float* p1, uint8_t* dp) {
                    const __m128 a = _mm_add_ps(_mm_loadu_ps(p0), _mm_loadu_ps(p0 + 3));
                    const __m128 b = _mm_add_ps(_mm_add_ps(a, _mm_loadu_ps(p1)), _mm_loadu_ps(p1 + 3));
                    __m128 v = _mm_mul_ps(b, vq);
                    v = _mm_min_ps(_mm_max_ps(v, vzero), vone);
                    alignas(16) int32_t iv[4];
                    _mm_store_si128(reinterpret_cast<__m128i*>(iv), _mm_cvttps_epi32(_mm_add_ps(_mm_mul_ps(v, vscale), vhalf)));
                    if (lut) {
                        dp[0] = lut[iv[0]];
                        dp[1] = lut[iv[1]];
                        dp[2] = lut[iv[2]];
                    } else {
                        dp[0] = static_cast<uint8_t>(iv[0]);
                        dp[1] = static_cast<uint8_t>(iv[1]);
                        dp[2] = static_cast<uint8_t>(iv[2]);
                    }
                };
                box1(r0 + sx + 0, r1 + sx + 0, d + dx + 0);
                box1(r0 + sx + 6, r1 + sx + 6, d + dx + 3);
                box1(r0 + sx + 12, r1 + sx + 12, d + dx + 6);
                box1(r0 + sx + 18, r1 + sx + 18, d + dx + 9);
            }
#endif
            for (; x < out_w; ++x) {
                const int64_t sx0 = static_cast<int64_t>(x * 2) * 3;
                const int64_t sx1 = sx0 + 3;
                const int64_t dx = static_cast<int64_t>(x) * 3;
                const float v0 = (((r0[sx0 + 0] + r0[sx1 + 0]) + r1[sx0 + 0]) + r1[sx1 + 0]) * 0.25f;
                const float v1 = (((r0[sx0 + 1] + r0[sx1 + 1]) + r1[sx0 + 1]) + r1[sx1 + 1]) * 0.25f;
                const float v2 = (((r0[sx0 + 2] + r0[sx1 + 2]) + r1[sx0 + 2]) + r1[sx1 + 2]) * 0.25f;
                d[dx + 0] = quant(v0);
                d[dx + 1] = quant(v1);
                d[dx + 2] = quant(v2);
            }
        } else {
            const float* a0 = src_alpha + static_cast<int64_t>(y * 2) * src_alpha_stride_px;
            const float* a1 = a0 + src_alpha_stride_px;
            for (int32_t x = 0; x < out_w; ++x) {
                const int64_t asx = static_cast<int64_t>(x * 2);
                const float av = ((a0[asx] + a0[asx + 1]) + (a1[asx] + a1[asx + 1])) * 0.25f;
                const int64_t dx = static_cast<int64_t>(x) * 4;
                if (av <= 1e-6f) {
                    d[dx + 0] = z_byte;
                    d[dx + 1] = z_byte;
                    d[dx + 2] = z_byte;
                    const float ac = av < 0.0f ? 0.0f : (av > 1.0f ? 1.0f : av);
                    d[dx + 3] = static_cast<uint8_t>(ac * 255.0f + 0.5f);
                    continue;
                }
                const int64_t sx0 = asx * 3;
                const int64_t sx1 = sx0 + 3;
                const float v0 = ((((r0[sx0 + 0] + r0[sx1 + 0]) + r1[sx0 + 0]) + r1[sx1 + 0]) * 0.25f) / av;
                const float v1 = ((((r0[sx0 + 1] + r0[sx1 + 1]) + r1[sx0 + 1]) + r1[sx1 + 1]) * 0.25f) / av;
                const float v2 = ((((r0[sx0 + 2] + r0[sx1 + 2]) + r1[sx0 + 2]) + r1[sx1 + 2]) * 0.25f) / av;
                d[dx + 0] = quant(v0);
                d[dx + 1] = quant(v1);
                d[dx + 2] = quant(v2);
                const float ac = av > 1.0f ? 1.0f : av;
                d[dx + 3] = static_cast<uint8_t>(ac * 255.0f + 0.5f);
            }
        }
    }
    return 0;
}
