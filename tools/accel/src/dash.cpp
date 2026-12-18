#include "accel.h"

#include <algorithm>
#include <cmath>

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
    float* acc_row = static_cast<float*>(std::malloc(static_cast<size_t>(out_row_elems) * sizeof(float)));
    if (!row_tmp || !acc_row) {
        std::free(row_tmp);
        std::free(acc_row);
        return -1;
    }

    for (int32_t y = 0; y < oh; ++y) {
        if (left_elems) std::memset(row_tmp, 0, static_cast<size_t>(left_elems) * sizeof(float));
        float* mid = row_tmp + left_elems;
        std::memset(mid, 0, static_cast<size_t>(row_elems) * sizeof(float));
        for (int32_t t = 0; t < m; ++t) {
            const float kt = k[t];
            const float* src = p0 + static_cast<int64_t>(y + t) * row_elems;
            for (int64_t e = 0; e < row_elems; ++e) {
                mid[e] += src[e] * kt;
            }
        }
        if (right_elems) std::memset(mid + row_elems, 0, static_cast<size_t>(right_elems) * sizeof(float));

        // Outer t, inner e: preserves exact left-to-right float32 sum order while enabling SIMD across x.
        std::memset(acc_row, 0, static_cast<size_t>(out_row_elems) * sizeof(float));
        for (int32_t t = 0; t < m; ++t) {
            const float kt = k[t];
            const float* src = row_tmp + static_cast<int64_t>(t) * c1;
            for (int64_t e = 0; e < out_row_elems; ++e) {
                acc_row[e] += src[e] * kt;
            }
        }

        float* dst_row = out + static_cast<int64_t>(y) * ow * c;
        for (int32_t x = 0; x < ow; ++x) {
            const float* a = acc_row + static_cast<int64_t>(x) * c1;
            const float denom = a[c] > 1e-6f ? a[c] : 1e-6f;
            float* d = dst_row + static_cast<int64_t>(x) * c;
            for (int32_t ch_i = 0; ch_i < c; ++ch_i) {
                d[ch_i] = a[ch_i] / denom;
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
    int32_t min_j = nv;
    int32_t max_j = -1;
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
        for (int32_t i = 0; i < nu; ++i) {
            const float fxi = fx[i], gxi = gx[i];
            const float* p00 = r0 + static_cast<int64_t>(x0[i]) * 4;
            const float* p01 = r0 + static_cast<int64_t>(x1[i]) * 4;
            const float* p10 = r1 + static_cast<int64_t>(x0[i]) * 4;
            const float* p11 = r1 + static_cast<int64_t>(x1[i]) * 4;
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
        if (row_hit) {
            if (j < min_j) min_j = j;
            max_j = j;
        }
    }
    std::free(x0);
    std::free(x1);
    std::free(fx);
    std::free(gx);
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
    for (int64_t i = 0; i < n; ++i) {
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
