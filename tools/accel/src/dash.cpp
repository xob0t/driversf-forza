#include "accel.h"

#include <algorithm>
#include <cmath>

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
    for (int32_t y = 0; y < h; ++y) {
        float* dr = dst_rgb + static_cast<int64_t>(y) * dst_row_stride_px * 3;
        float* da = dst_alpha ? (dst_alpha + static_cast<int64_t>(y) * dst_row_stride_px) : nullptr;
        const float* sr = src_rgb + static_cast<int64_t>(y) * src_rgb_row_stride_px * 3;
        const float* sa = src_a + static_cast<int64_t>(y) * src_a_row_stride_px;
        if (premul) {
            for (int32_t x = 0; x < w; ++x) {
                const float a = sa[x];
                const float inv = 1.0f - a;
                const int64_t x3 = static_cast<int64_t>(x) * 3;
                dr[x3 + 0] = dr[x3 + 0] * inv + sr[x3 + 0];
                dr[x3 + 1] = dr[x3 + 1] * inv + sr[x3 + 1];
                dr[x3 + 2] = dr[x3 + 2] * inv + sr[x3 + 2];
                if (da) da[x] = da[x] * inv + a;
            }
        } else {
            for (int32_t x = 0; x < w; ++x) {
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
    const int64_t row_elems = static_cast<int64_t>(iw) * c1;
    const int64_t out_row_elems = static_cast<int64_t>(ow) * c1;
    const int64_t left_elems = static_cast<int64_t>(left_pad) * c1;
    const int64_t right_elems = static_cast<int64_t>(right_pad) * c1;
    float* row_tmp = static_cast<float*>(std::malloc(static_cast<size_t>(p1w) * c1 * sizeof(float)));
    float* acc_row = (c == 3)
        ? nullptr
        : static_cast<float*>(std::malloc(static_cast<size_t>(out_row_elems) * sizeof(float)));
    if (!row_tmp || (c != 3 && !acc_row)) {
        std::free(row_tmp);
        std::free(acc_row);
        return -1;
    }

    for (int32_t y = 0; y < oh; ++y) {
        if (left_elems) std::memset(row_tmp, 0, static_cast<size_t>(left_elems) * sizeof(float));
        float* mid = row_tmp + left_elems;
        std::memset(mid, 0, static_cast<size_t>(row_elems) * sizeof(float));
        const float* p0_y = p0 + static_cast<int64_t>(y) * row_elems;
        // Outer t, inner SSE2 e: avoids power-of-2 row-stride L1 cache-set thrashing while preserving
        // exact left-to-right float32 sum order.
        for (int32_t t = 0; t < m; ++t) {
            const float kt = k[t];
            const float* src = p0_y + static_cast<int64_t>(t) * row_elems;
            int64_t e = 0;
#if DSFF_HAS_SSE2
            const __m128 vk = _mm_set1_ps(kt);
            for (; e + 16 <= row_elems; e += 16) {
                _mm_storeu_ps(mid + e + 0, _mm_add_ps(_mm_loadu_ps(mid + e + 0), _mm_mul_ps(_mm_loadu_ps(src + e + 0), vk)));
                _mm_storeu_ps(mid + e + 4, _mm_add_ps(_mm_loadu_ps(mid + e + 4), _mm_mul_ps(_mm_loadu_ps(src + e + 4), vk)));
                _mm_storeu_ps(mid + e + 8, _mm_add_ps(_mm_loadu_ps(mid + e + 8), _mm_mul_ps(_mm_loadu_ps(src + e + 8), vk)));
                _mm_storeu_ps(mid + e + 12, _mm_add_ps(_mm_loadu_ps(mid + e + 12), _mm_mul_ps(_mm_loadu_ps(src + e + 12), vk)));
            }
            for (; e + 4 <= row_elems; e += 4) {
                _mm_storeu_ps(mid + e, _mm_add_ps(_mm_loadu_ps(mid + e), _mm_mul_ps(_mm_loadu_ps(src + e), vk)));
            }
#endif
            for (; e < row_elems; ++e) {
                mid[e] += src[e] * kt;
            }
        }
        if (right_elems) std::memset(mid + row_elems, 0, static_cast<size_t>(right_elems) * sizeof(float));

        float* dst_row = out + static_cast<int64_t>(y) * ow * c;
#if DSFF_HAS_SSE2
        const __m128 vzero = _mm_setzero_ps();
#endif
        if (c == 3) {
            // Fused horizontal pass + alpha normalization directly from SSE2 registers (c1 == 4).
            int32_t x = 0;
#if DSFF_HAS_SSE2
            const __m128 veps = _mm_set1_ps(1e-6f);
            for (; x + 4 <= ow; x += 4) {
                __m128 a0 = vzero, a1 = vzero, a2 = vzero, a3 = vzero;
                const float* src = row_tmp + static_cast<int64_t>(x) * 4;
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
                const float* src = row_tmp + static_cast<int64_t>(x) * 4;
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
        } else {
            int64_t oe = 0;
#if DSFF_HAS_SSE2
            for (; oe + 16 <= out_row_elems; oe += 16) {
                __m128 a0 = vzero, a1 = vzero, a2 = vzero, a3 = vzero;
                const float* src = row_tmp + oe;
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
                const float* src = row_tmp + oe;
                for (int32_t t = 0; t < m; ++t) {
                    a0 = _mm_add_ps(a0, _mm_mul_ps(_mm_loadu_ps(src), _mm_set1_ps(k[t])));
                    src += c1;
                }
                _mm_storeu_ps(acc_row + oe, a0);
            }
#endif
            for (; oe < out_row_elems; ++oe) {
                float acc = 0.0f;
                const float* src = row_tmp + oe;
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
        const float* r0 = img + static_cast<int64_t>(y0) * iw * 4;
        const float* r1 = img + static_cast<int64_t>(y1) * iw * 4;
        float* dr = dst_rgb + static_cast<int64_t>(j) * dst_stride_px * 3;
        float* da = dst_alpha ? (dst_alpha + static_cast<int64_t>(j) * dst_stride_px) : nullptr;
        bool row_hit = false;
#if DSFF_HAS_SSE2
        const __m128 vfy = _mm_set1_ps(fy);
        const __m128 vgy = _mm_set1_ps(gy);
        for (int32_t i = 0; i < nu; ++i) {
            const __m128 vfx = _mm_set1_ps(fx[i]);
            const __m128 vgx = _mm_set1_ps(gx[i]);
            const int32_t o0 = x0[i];
            const int32_t o1 = x1[i];
            const __m128 h0 = _mm_add_ps(_mm_mul_ps(_mm_loadu_ps(r0 + o0), vgx), _mm_mul_ps(_mm_loadu_ps(r0 + o1), vfx));
            const __m128 h1 = _mm_add_ps(_mm_mul_ps(_mm_loadu_ps(r1 + o0), vgx), _mm_mul_ps(_mm_loadu_ps(r1 + o1), vfx));
            const __m128 s = _mm_add_ps(_mm_mul_ps(h0, vgy), _mm_mul_ps(h1, vfy));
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
            const float fxi = fx[i], gxi = gx[i];
            const float* p00 = r0 + x0[i];
            const float* p01 = r0 + x1[i];
            const float* p10 = r1 + x0[i];
            const float* p11 = r1 + x1[i];
            const float h0a = p00[3] * gxi + p01[3] * fxi;
            const float h1a = p10[3] * gxi + p11[3] * fxi;
            const float a = (h0a * gy + h1a * fy) * op_a;
            if (a == 0.0f) continue;
            row_hit = true;
            const float s0 = (p00[0] * gxi + p01[0] * fxi) * gy + (p10[0] * gxi + p11[0] * fxi) * fy;
            const float s1 = (p00[1] * gxi + p01[1] * fxi) * gy + (p10[1] * gxi + p11[1] * fxi) * fy;
            const float s2 = (p00[2] * gxi + p01[2] * fxi) * gy + (p10[2] * gxi + p11[2] * fxi) * fy;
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
                const __m128 vfx = _mm_set1_ps(fx[i]);
                const __m128 vgx = _mm_set1_ps(gx[i]);
                const int32_t o0 = sx0[i], o1 = sx1[i];
                const __m128 h0 = _mm_add_ps(_mm_mul_ps(_mm_loadu_ps(r0 + o0), vgx), _mm_mul_ps(_mm_loadu_ps(r0 + o1), vfx));
                const __m128 h1 = _mm_add_ps(_mm_mul_ps(_mm_loadu_ps(r1 + o0), vgx), _mm_mul_ps(_mm_loadu_ps(r1 + o1), vfx));
                const __m128 s = _mm_add_ps(_mm_mul_ps(h0, vgy), _mm_mul_ps(h1, vfy));
                const float sa = _mm_cvtss_f32(_mm_shuffle_ps(s, s, _MM_SHUFFLE(3, 3, 3, 3)));
                const float av = op_is_one ? sa : (sa * op_a);
                const __m128 out_v = _mm_mul_ps(_mm_mul_ps(s, vcol), _mm_set1_ps(av));
                alignas(16) float sc[4];
                _mm_store_ps(sc, out_v);
                const int32_t di = i - cx0;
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
        for (int32_t i = xl; i < xh; ++i) {
            const double u = ((wx[i] * i00 + wy_i10) + 50.0) / 100.0;
            if (!(u >= 0.0 && u <= 1.0)) continue;
            const double vm = ((wx[i] * i01 + wy_i11) + 50.0) / 100.0;
            if (!(vm >= 0.0 && vm <= 1.0)) continue;
            if (j < iy0) iy0 = j;
            iy1 = j + 1;
            if (i < ix0) ix0 = i;
            if (i + 1 > ix1) ix1 = i + 1;
        }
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
            const int32_t xi = static_cast<int32_t>(std::floor(sx));
            const int32_t yi = static_cast<int32_t>(std::floor(sy));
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
            double s3 = (static_cast<double>(p00[3]) * dgx) * dgy;
            s3 += (static_cast<double>(p01[3]) * dfx) * dgy;
            s3 += (static_cast<double>(p10[3]) * dgx) * dfy;
            s3 += (static_cast<double>(p11[3]) * dfx) * dfy;
            const double ai = s3 * dop;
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
#endif
    for (int32_t y = 0; y < h; ++y) {
        const float* s = src + static_cast<int64_t>(y) * src_row_stride_elems;
        uint8_t* d = dst + static_cast<int64_t>(y) * dst_row_stride_elems;
        int64_t i = 0;
#if DSFF_HAS_SSE2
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
            for (int32_t x = 0; x < out_w; ++x) {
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
