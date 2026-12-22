#include "accel.h"
#include "body_sky_internal.h"

#include <algorithm>
#include <cmath>

#if defined(_MSC_VER) && defined(_M_X64)
namespace dsff_trim {
void trim_fill_views_avx2(
    const double* tris,
    int64_t n_tris,
    double spacing,
    double inv_px,
    int32_t n_axes,
    const double* axis_vecs,
    int32_t n_views,
    const int32_t* view_axes_idx,
    const double* view_axes_sgn,
    const double* view_x0,
    const double* view_y0,
    const int32_t* view_w,
    const int32_t* view_h,
    double* const* view_bufs
);
}  // namespace dsff_trim
#endif

#if defined(__SSE2__) || defined(_M_X64) || (defined(_M_IX86_FP) && _M_IX86_FP >= 2) || defined(__wasm_simd128__)
#include <emmintrin.h>
#define DSFF_HAS_SSE2 1
#else
#define DSFF_HAS_SSE2 0
#endif

// Stream _surface_points of `tris` directly into all `n_views` depth buffers without allocating
// intermediate point arrays. Matches trim_art._fill_occ_views bit-for-bit.
// view_axes_idx: (n_views, 3) int32 [di, ri, ui]
// view_axes_sgn: (n_views, 3) double [sd, sr, su]
// view_x0, view_y0: (n_views,) double
// view_w, view_h: (n_views,) int32
// view_bufs: (n_views,) double* (each w*h initialized to +inf)
DSFF_API void dsff_trim_fill_views(
    const double* tris,
    int64_t n_tris,
    double spacing,
    double inv_px,
    int32_t n_axes,
    const double* axis_vecs,
    int32_t n_views,
    const int32_t* view_axes_idx,
    const double* view_axes_sgn,
    const double* view_x0,
    const double* view_y0,
    const int32_t* view_w,
    const int32_t* view_h,
    double* const* view_bufs
) {
#if defined(_MSC_VER) && defined(_M_X64)
    if (dsff_sky::cpu_has_avx2()) {
        dsff_trim::trim_fill_views_avx2(
            tris, n_tris, spacing, inv_px, n_axes, axis_vecs, n_views,
            view_axes_idx, view_axes_sgn, view_x0, view_y0, view_w, view_h, view_bufs
        );
        return;
    }
#endif
    const double inv_sp = 1.0 / spacing;
    int8_t ax_kind[32];
    double ax_vx[32], ax_vy[32], ax_vz[32];
    for (int32_t ai = 0; ai < n_axes; ++ai) {
        const double* v = axis_vecs + ai * 3;
        ax_vx[ai] = v[0];
        ax_vy[ai] = v[1];
        ax_vz[ai] = v[2];
        if (v[0] == 1.0 && v[1] == 0.0 && v[2] == 0.0) ax_kind[ai] = 0;
        else if (v[0] == 0.0 && v[1] == 1.0 && v[2] == 0.0) ax_kind[ai] = 1;
        else if (v[0] == 0.0 && v[1] == 0.0 && v[2] == 1.0) ax_kind[ai] = 2;
        else ax_kind[ai] = 3;
    }
    struct ViewInfo {
        int32_t di, ri, ui;
        double neg_sd, sr, su;
        double x0, y0;
        int32_t w, h;
        double* buf;
    };
    ViewInfo views_stack[64];
    ViewInfo* views = n_views <= 64
        ? views_stack
        : static_cast<ViewInfo*>(std::malloc(static_cast<size_t>(n_views) * sizeof(ViewInfo)));
    if (!views) return;
    for (int32_t vi = 0; vi < n_views; ++vi) {
        views[vi].di = view_axes_idx[vi * 3 + 0];
        views[vi].ri = view_axes_idx[vi * 3 + 1];
        views[vi].ui = view_axes_idx[vi * 3 + 2];
        views[vi].neg_sd = -view_axes_sgn[vi * 3 + 0];
        views[vi].sr = view_axes_sgn[vi * 3 + 1];
        views[vi].su = view_axes_sgn[vi * 3 + 2];
        views[vi].x0 = view_x0[vi];
        views[vi].y0 = view_y0[vi];
        views[vi].w = view_w[vi];
        views[vi].h = view_h[vi];
        views[vi].buf = view_bufs[vi];
    }

    alignas(16) double ex_row[402], ey_row[402], ez_row[402];
    alignas(16) double px_row[402], py_row[402], pz_row[402];
    alignas(16) double ax_rows[32][402];
    const double* ax_ptr[32];
    for (int32_t ai = 0; ai < n_axes; ++ai) {
        if (ax_kind[ai] == 0) ax_ptr[ai] = px_row;
        else if (ax_kind[ai] == 1) ax_ptr[ai] = py_row;
        else if (ax_kind[ai] == 2) ax_ptr[ai] = pz_row;
        else ax_ptr[ai] = ax_rows[ai];
    }

    for (int64_t ti = 0; ti < n_tris; ++ti) {
        const double* tr = tris + ti * 9;
        const double* t0 = tr + 0;
        const double* t1 = tr + 3;
        const double* t2 = tr + 6;
        const double d0x = t1[0] - t0[0], d0y = t1[1] - t0[1], d0z = t1[2] - t0[2];
        const double d1x = t2[0] - t1[0], d1y = t2[1] - t1[1], d1z = t2[2] - t1[2];
        const double d2x = t0[0] - t2[0], d2y = t0[1] - t2[1], d2z = t0[2] - t2[2];
        const double l0 = std::sqrt(d0x * d0x + d0y * d0y + d0z * d0z);
        const double l1 = std::sqrt(d1x * d1x + d1y * d1y + d1z * d1z);
        const double l2 = std::sqrt(d2x * d2x + d2y * d2y + d2z * d2z);
        const int k = (l0 >= l1 && l0 >= l2) ? 0 : (l1 >= l2 ? 1 : 2);
        const double* a = tr + k * 3;
        const double* b = tr + ((k + 1) % 3) * 3;
        const double* c = tr + ((k + 2) % 3) * 3;
        const double base = (k == 0) ? l0 : (k == 1 ? l1 : l2);
        const double abx = b[0] - a[0], aby = b[1] - a[1], abz = b[2] - a[2];
        const double acx = c[0] - a[0], acy = c[1] - a[1], acz = c[2] - a[2];
        const double cx = aby * acz - abz * acy;
        const double cy = abz * acx - abx * acz;
        const double cz = abx * acy - aby * acx;
        const double denom = base > 1e-12 ? base : 1e-12;
        const double height = std::sqrt(cx * cx + cy * cy + cz * cz) / denom;
        int32_t k1 = static_cast<int32_t>(std::ceil(base * inv_sp));
        if (k1 < 1) k1 = 1;
        else if (k1 > 400) k1 = 400;
        int32_t k2 = static_cast<int32_t>(std::ceil(height * inv_sp));
        if (k2 < 1) k2 = 1;
        else if (k2 > 400) k2 = 400;
        const double k1_d = static_cast<double>(k1);
        const double k2_d = static_cast<double>(k2);

        // Fast path for tiny triangles (k1 == 1 && k2 == 1): only the 3 vertices (a, b, c) are sampled.
        if (k1 == 1 && k2 == 1) {
            const double pxs[3] = {a[0], b[0], c[0]};
            const double pys[3] = {a[1], b[1], c[1]};
            const double pzs[3] = {a[2], b[2], c[2]};
            double ax3[32][3];
            const double* ap3[32];
            for (int32_t ai = 0; ai < n_axes; ++ai) {
                if (ax_kind[ai] == 0) ap3[ai] = pxs;
                else if (ax_kind[ai] == 1) ap3[ai] = pys;
                else if (ax_kind[ai] == 2) ap3[ai] = pzs;
                else {
                    const double vx = ax_vx[ai], vy = ax_vy[ai], vz = ax_vz[ai];
                    ax3[ai][0] = (pxs[0] * vx + pys[0] * vy) + pzs[0] * vz;
                    ax3[ai][1] = (pxs[1] * vx + pys[1] * vy) + pzs[1] * vz;
                    ax3[ai][2] = (pxs[2] * vx + pys[2] * vy) + pzs[2] * vz;
                    ap3[ai] = ax3[ai];
                }
            }
            for (int32_t vi = 0; vi < n_views; ++vi) {
                const ViewInfo& vw = views[vi];
                const double* r_arr = ap3[vw.ri];
                const double* u_arr = ap3[vw.ui];
                const double* d_arr = ap3[vw.di];
                const double sr = vw.sr, su = vw.su, neg_sd = vw.neg_sd;
                const double x0 = vw.x0, y0 = vw.y0;
                const int32_t w = vw.w, h = vw.h;
                double* buf = vw.buf;
                for (int r = 0; r < 3; ++r) {
                    int32_t ix = static_cast<int32_t>((sr * r_arr[r] - x0) * inv_px);
                    int32_t iy = static_cast<int32_t>((su * u_arr[r] - y0) * inv_px);
                    if (ix < 0) ix = 0;
                    else if (ix >= w) ix = w - 1;
                    if (iy < 0) iy = 0;
                    else if (iy >= h) iy = h - 1;
                    const int64_t flat = static_cast<int64_t>(iy) * w + ix;
                    const double z_val = neg_sd * d_arr[r];
                    if (z_val < buf[flat]) buf[flat] = z_val;
                }
            }
            continue;
        }

        // Check per-view single-pixel convexity: if all 3 vertices map strictly inside the same pixel
        // (with 1e-6 margin away from integer boundaries), every convex sample lands on that exact
        // pixel and the linear depth attains its minimum at one of the 3 vertices.
        int32_t active_views[64];
        int32_t n_active = 0;
        bool use_active = false;
        if (n_views <= 64 && k1 * k2 >= 12) {
            use_active = true;
            const double pxs[3] = {a[0], b[0], c[0]};
            const double pys[3] = {a[1], b[1], c[1]};
            const double pzs[3] = {a[2], b[2], c[2]};
            double ax3[32][3];
            const double* ap3[32];
            for (int32_t ai = 0; ai < n_axes; ++ai) {
                if (ax_kind[ai] == 0) ap3[ai] = pxs;
                else if (ax_kind[ai] == 1) ap3[ai] = pys;
                else if (ax_kind[ai] == 2) ap3[ai] = pzs;
                else {
                    const double vx = ax_vx[ai], vy = ax_vy[ai], vz = ax_vz[ai];
                    ax3[ai][0] = (pxs[0] * vx + pys[0] * vy) + pzs[0] * vz;
                    ax3[ai][1] = (pxs[1] * vx + pys[1] * vy) + pzs[1] * vz;
                    ax3[ai][2] = (pxs[2] * vx + pys[2] * vy) + pzs[2] * vz;
                    ap3[ai] = ax3[ai];
                }
            }
            for (int32_t vi = 0; vi < n_views; ++vi) {
                const ViewInfo& vw = views[vi];
                const double* r_arr = ap3[vw.ri];
                const double* u_arr = ap3[vw.ui];
                const double fx0 = (vw.sr * r_arr[0] - vw.x0) * inv_px;
                const double fx1 = (vw.sr * r_arr[1] - vw.x0) * inv_px;
                const double fx2 = (vw.sr * r_arr[2] - vw.x0) * inv_px;
                const double fy0 = (vw.su * u_arr[0] - vw.y0) * inv_px;
                const double fy1 = (vw.su * u_arr[1] - vw.y0) * inv_px;
                const double fy2 = (vw.su * u_arr[2] - vw.y0) * inv_px;
                const double lo_x = std::min(std::min(fx0, fx1), fx2);
                const double hi_x = std::max(std::max(fx0, fx1), fx2);
                const double lo_y = std::min(std::min(fy0, fy1), fy2);
                const double hi_y = std::max(std::max(fy0, fy1), fy2);
                auto clamp_i = [](double v, int32_t lim) -> int32_t {
                    int32_t i = static_cast<int32_t>(v);
                    return i < 0 ? 0 : (i >= lim ? lim - 1 : i);
                };
                const int32_t ix_lo = clamp_i(lo_x - 1e-6, vw.w);
                const int32_t ix_hi = clamp_i(hi_x + 1e-6, vw.w);
                const int32_t iy_lo = clamp_i(lo_y - 1e-6, vw.h);
                const int32_t iy_hi = clamp_i(hi_y + 1e-6, vw.h);
                if (ix_lo == ix_hi && iy_lo == iy_hi && lo_x > 1e-6 && lo_y > 1e-6) {
                    const double* d_arr = ap3[vw.di];
                    const double z0 = vw.neg_sd * d_arr[0];
                    const double z1 = vw.neg_sd * d_arr[1];
                    const double z2 = vw.neg_sd * d_arr[2];
                    const double zmin = std::min(std::min(z0, z1), z2);
                    const int64_t flat = static_cast<int64_t>(iy_lo) * vw.w + ix_lo;
                    if (zmin < vw.buf[flat]) vw.buf[flat] = zmin;
                } else {
                    active_views[n_active++] = vi;
                }
            }
            if (n_active == 0) continue;
        } else {
            n_active = n_views;
        }

        // Hoist edge-AB points (ab * (rem / k1_d) + a) out of the q loop: eliminates k2*k1 divisions.
        const int32_t n_base = k1 + 1;
        const double ax0 = a[0], ay0 = a[1], az0 = a[2];
        for (int32_t rem = 0; rem < n_base; ++rem) {
            const double sv = static_cast<double>(rem) / k1_d;
            ex_row[rem] = abx * sv + ax0;
            ey_row[rem] = aby * sv + ay0;
            ez_row[rem] = abz * sv + az0;
        }

        uint32_t active_ax_mask = 0;
        if (use_active) {
            for (int32_t av = 0; av < n_active; ++av) {
                const ViewInfo& vw = views[active_views[av]];
                active_ax_mask |= (1u << vw.di) | (1u << vw.ri) | (1u << vw.ui);
            }
        } else {
            active_ax_mask = ~0u;
        }

        for (int32_t q = 0; q <= k2; ++q) {
            const double tv = static_cast<double>(q) / k2_d;
            const double omt = 1.0 - tv;
            const double ctx = c[0] * tv, cty = c[1] * tv, ctz = c[2] * tv;
            const int32_t n_rem = (q == k2) ? 1 : n_base;
            int32_t rem = 0;
#if DSFF_HAS_SSE2
            const __m128d vomt = _mm_set1_pd(omt);
            const __m128d vctx = _mm_set1_pd(ctx);
            const __m128d vcty = _mm_set1_pd(cty);
            const __m128d vctz = _mm_set1_pd(ctz);
            for (; rem + 2 <= n_rem; rem += 2) {
                _mm_storeu_pd(px_row + rem, _mm_add_pd(_mm_mul_pd(_mm_loadu_pd(ex_row + rem), vomt), vctx));
                _mm_storeu_pd(py_row + rem, _mm_add_pd(_mm_mul_pd(_mm_loadu_pd(ey_row + rem), vomt), vcty));
                _mm_storeu_pd(pz_row + rem, _mm_add_pd(_mm_mul_pd(_mm_loadu_pd(ez_row + rem), vomt), vctz));
            }
#endif
            for (; rem < n_rem; ++rem) {
                px_row[rem] = ex_row[rem] * omt + ctx;
                py_row[rem] = ey_row[rem] * omt + cty;
                pz_row[rem] = ez_row[rem] * omt + ctz;
            }
            for (int32_t ai = 0; ai < n_axes; ++ai) {
                if (ax_kind[ai] != 3 || !(active_ax_mask & (1u << ai))) continue;
                const double vx = ax_vx[ai], vy = ax_vy[ai], vz = ax_vz[ai];
                double* dst = ax_rows[ai];
                int32_t r = 0;
#if DSFF_HAS_SSE2
                const __m128d vvx = _mm_set1_pd(vx);
                const __m128d vvy = _mm_set1_pd(vy);
                const __m128d vvz = _mm_set1_pd(vz);
                for (; r + 2 <= n_rem; r += 2) {
                    const __m128d pxy = _mm_add_pd(
                        _mm_mul_pd(_mm_loadu_pd(px_row + r), vvx),
                        _mm_mul_pd(_mm_loadu_pd(py_row + r), vvy)
                    );
                    _mm_storeu_pd(dst + r, _mm_add_pd(pxy, _mm_mul_pd(_mm_loadu_pd(pz_row + r), vvz)));
                }
#endif
                for (; r < n_rem; ++r) {
                    dst[r] = (px_row[r] * vx + py_row[r] * vy) + pz_row[r] * vz;
                }
            }
            for (int32_t av = 0; av < n_active; ++av) {
                const ViewInfo& vw = views[use_active ? active_views[av] : av];
                const double* r_arr = ax_ptr[vw.ri];
                const double* u_arr = ax_ptr[vw.ui];
                const double* d_arr = ax_ptr[vw.di];
                const double sr = vw.sr, su = vw.su, neg_sd = vw.neg_sd;
                const double x0 = vw.x0, y0 = vw.y0;
                const int32_t w = vw.w, h = vw.h;
                double* buf = vw.buf;
                int64_t prev_flat = -1;
                double cur_min = 0.0;
                int32_t r = 0;
#if DSFF_HAS_SSE2
                const __m128d vsr = _mm_set1_pd(sr);
                const __m128d vsu = _mm_set1_pd(su);
                const __m128d vnsd = _mm_set1_pd(neg_sd);
                const __m128d vx0 = _mm_set1_pd(x0);
                const __m128d vy0 = _mm_set1_pd(y0);
                const __m128d vinv = _mm_set1_pd(inv_px);
                for (; r + 2 <= n_rem; r += 2) {
                    const __m128d vix_d = _mm_mul_pd(_mm_sub_pd(_mm_mul_pd(vsr, _mm_loadu_pd(r_arr + r)), vx0), vinv);
                    const __m128d viy_d = _mm_mul_pd(_mm_sub_pd(_mm_mul_pd(vsu, _mm_loadu_pd(u_arr + r)), vy0), vinv);
                    const __m128d vz_d = _mm_mul_pd(vnsd, _mm_loadu_pd(d_arr + r));
                    const __m128i vix = _mm_cvttpd_epi32(vix_d);
                    const __m128i viy = _mm_cvttpd_epi32(viy_d);
                    alignas(16) double zv[2];
                    _mm_store_pd(zv, vz_d);
                    int32_t ix0 = _mm_cvtsi128_si32(vix);
                    int32_t ix1 = _mm_cvtsi128_si32(_mm_srli_si128(vix, 4));
                    int32_t iy0 = _mm_cvtsi128_si32(viy);
                    int32_t iy1 = _mm_cvtsi128_si32(_mm_srli_si128(viy, 4));
                    if (ix0 < 0) ix0 = 0;
                    else if (ix0 >= w) ix0 = w - 1;
                    if (iy0 < 0) iy0 = 0;
                    else if (iy0 >= h) iy0 = h - 1;
                    const int64_t f0 = static_cast<int64_t>(iy0) * w + ix0;
                    if (f0 == prev_flat) {
                        if (zv[0] < cur_min) cur_min = zv[0];
                    } else {
                        if (prev_flat >= 0 && cur_min < buf[prev_flat]) buf[prev_flat] = cur_min;
                        prev_flat = f0;
                        cur_min = zv[0];
                    }
                    if (ix1 < 0) ix1 = 0;
                    else if (ix1 >= w) ix1 = w - 1;
                    if (iy1 < 0) iy1 = 0;
                    else if (iy1 >= h) iy1 = h - 1;
                    const int64_t f1 = static_cast<int64_t>(iy1) * w + ix1;
                    if (f1 == prev_flat) {
                        if (zv[1] < cur_min) cur_min = zv[1];
                    } else {
                        if (prev_flat >= 0 && cur_min < buf[prev_flat]) buf[prev_flat] = cur_min;
                        prev_flat = f1;
                        cur_min = zv[1];
                    }
                }
#endif
                for (; r < n_rem; ++r) {
                    int32_t ix = static_cast<int32_t>((sr * r_arr[r] - x0) * inv_px);
                    int32_t iy = static_cast<int32_t>((su * u_arr[r] - y0) * inv_px);
                    if (ix < 0) ix = 0;
                    else if (ix >= w) ix = w - 1;
                    if (iy < 0) iy = 0;
                    else if (iy >= h) iy = h - 1;
                    const int64_t flat = static_cast<int64_t>(iy) * w + ix;
                    const double z_val = neg_sd * d_arr[r];
                    if (flat == prev_flat) {
                        if (z_val < cur_min) cur_min = z_val;
                    } else {
                        if (prev_flat >= 0 && cur_min < buf[prev_flat]) buf[prev_flat] = cur_min;
                        prev_flat = flat;
                        cur_min = z_val;
                    }
                }
                if (prev_flat >= 0 && cur_min < buf[prev_flat]) buf[prev_flat] = cur_min;
            }
        }
    }
    if (views != views_stack) std::free(views);
}

// Batch classify_texels over all n_tris of one subsection.
// every: (M, ncols) int16 where ncols is 4 or 6; offsets: (n_tris + 1,) int64.
// scale_lut: (256,) double mapping raw int 0..255 -> fm.scale_texels(val, scale).
// out_cls: (n_tris,) int8: 0=None, 1=ART, 2=METAL, 3=DETAIL, 4=GREY.
DSFF_API int32_t dsff_trim_classify_batch(
    const int16_t* every,
    int32_t ncols,
    const int64_t* offsets,
    int64_t n_tris,
    int32_t alpha_opaque,
    double art_min_opaque,
    double art_min_level,
    double detail_min_level,
    double detail_min_spread,
    double grey_min_level,
    int32_t is_metal_word,
    double metal_max_chroma,
    double metal_max_spread,
    double metal_max_level,
    const double* scale_lut,
    int8_t* out_cls
) {
    PodBuf<double> hi_buf;
    PodBuf<double> sp_buf;
    for (int64_t k = 0; k < n_tris; ++k) {
        const int64_t s = offsets[k];
        const int64_t e = offsets[k + 1];
        const int64_t total = e - s;
        if (total <= 0) {
            out_cls[k] = 0;
            continue;
        }
        int64_t n_op = 0;
        double sum_raw[3] = {0.0, 0.0, 0.0};
        double sum_sc[3] = {0.0, 0.0, 0.0};
        for (int64_t i = s; i < e; ++i) {
            const int16_t* row = every + i * ncols;
            if (row[3] >= alpha_opaque) {
                ++n_op;
                const int r0 = row[0], r1 = row[1], r2 = row[2];
                sum_raw[0] += r0;
                sum_raw[1] += r1;
                sum_raw[2] += r2;
                sum_sc[0] += scale_lut[r0 < 0 ? 0 : (r0 > 255 ? 255 : r0)];
                sum_sc[1] += scale_lut[r1 < 0 ? 0 : (r1 > 255 ? 255 : r1)];
                sum_sc[2] += scale_lut[r2 < 0 ? 0 : (r2 > 255 ? 255 : r2)];
            }
        }
        if (n_op == 0 || static_cast<double>(n_op) < art_min_opaque * static_cast<double>(total)) {
            out_cls[k] = 0;
            continue;
        }
        const double n_op_d = static_cast<double>(n_op);
        const double m_raw0 = sum_raw[0] / n_op_d;
        const double m_raw1 = sum_raw[1] / n_op_d;
        const double m_raw2 = sum_raw[2] / n_op_d;
        const double raw_max = std::max(std::max(m_raw0, m_raw1), m_raw2);

        if (raw_max >= art_min_level) {
            bool metal = is_metal_word != 0;
            if (!metal) {
                const double raw_min = std::min(std::min(m_raw0, m_raw1), m_raw2);
                if ((raw_max - raw_min) <= metal_max_chroma && raw_max < metal_max_level) {
                    double lum_sum = 0.0;
                    for (int64_t i = s; i < e; ++i) {
                        const int16_t* row = every + i * ncols;
                        if (row[3] >= alpha_opaque) {
                            lum_sum += (row[0] * 0.299 + row[1] * 0.587) + row[2] * 0.114;
                        }
                    }
                    const double lum_mean = lum_sum / n_op_d;
                    double var_sum = 0.0;
                    for (int64_t i = s; i < e; ++i) {
                        const int16_t* row = every + i * ncols;
                        if (row[3] >= alpha_opaque) {
                            const double lum = (row[0] * 0.299 + row[1] * 0.587) + row[2] * 0.114;
                            const double diff = lum - lum_mean;
                            var_sum += diff * diff;
                        }
                    }
                    if (std::sqrt(var_sum / n_op_d) <= metal_max_spread) {
                        metal = true;
                    }
                }
            }
            if (metal) {
                out_cls[k] = 2; // METAL
                continue;
            }
        }

        const double level = std::max(std::max(sum_sc[0] / n_op_d, sum_sc[1] / n_op_d), sum_sc[2] / n_op_d);
        if (level >= art_min_level) {
            out_cls[k] = 1; // ART
            continue;
        }

        if (ncols >= 6) {
            hi_buf.len = 0;
            sp_buf.len = 0;
            if (!hi_buf.reserve(n_op) || !sp_buf.reserve(n_op)) {
                hi_buf.destroy();
                sp_buf.destroy();
                return -1;
            }
            for (int64_t i = s; i < e; ++i) {
                const int16_t* row = every + i * ncols;
                if (row[3] >= alpha_opaque) {
                    const int r4 = row[4], r5 = row[5];
                    const double hv = scale_lut[r4 < 0 ? 0 : (r4 > 255 ? 255 : r4)];
                    const double lv = scale_lut[r5 < 0 ? 0 : (r5 > 255 ? 255 : r5)];
                    hi_buf.data[hi_buf.len++] = hv;
                    sp_buf.data[sp_buf.len++] = hv - lv;
                }
            }
            auto median_of = [](double* arr, int64_t len) -> double {
                const int64_t mid = len / 2;
                std::nth_element(arr, arr + mid, arr + len);
                if (len & 1) return arr[mid];
                const double upper = arr[mid];
                double lower = arr[0];
                for (int64_t i = 1; i < mid; ++i) {
                    if (arr[i] > lower) lower = arr[i];
                }
                return 0.5 * (lower + upper);
            };
            if (median_of(hi_buf.data, hi_buf.len) >= detail_min_level &&
                median_of(sp_buf.data, sp_buf.len) >= detail_min_spread) {
                out_cls[k] = 3; // DETAIL
                continue;
            }
        }

        out_cls[k] = (level >= grey_min_level) ? 4 : 0; // GREY or None
    }
    hi_buf.destroy();
    sp_buf.destroy();
    return 0;
}
