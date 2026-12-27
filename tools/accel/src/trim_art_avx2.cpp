#include "accel.h"
#include "body_sky_internal.h"

#if defined(__AVX2__) && DSFF_HAS_X64_AVX2_DISPATCH

#include <immintrin.h>
#include <algorithm>
#include <cmath>

namespace dsff_trim {

static const double* get_div_row(int32_t k) {
    static struct DivTable {
        double v[33][33];
        DivTable() {
            for (int d = 1; d <= 32; ++d) {
                const double dd = static_cast<double>(d);
                for (int r = 0; r <= d; ++r) {
                    v[d][r] = static_cast<double>(r) / dd;
                }
            }
        }
    } tbl;
    return tbl.v[k];
}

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
) {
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

    alignas(32) double ex_row[404], ey_row[404], ez_row[404];
    alignas(32) double px_row[404], py_row[404], pz_row[404];
    alignas(32) double ax_rows[32][404];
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
                    const double zmin = std::min(
                        std::min(vw.neg_sd * d_arr[0], vw.neg_sd * d_arr[1]), vw.neg_sd * d_arr[2]
                    );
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

        const int32_t n_base = k1 + 1;
        const double ax0 = a[0], ay0 = a[1], az0 = a[2];
        const double* div_k1 = (k1 <= 32) ? get_div_row(k1) : nullptr;
        const double* div_k2 = (k2 <= 32) ? get_div_row(k2) : nullptr;
        for (int32_t rem = 0; rem < n_base; ++rem) {
            const double sv = div_k1 ? div_k1[rem] : (static_cast<double>(rem) / k1_d);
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

        const __m256d vinv = _mm256_set1_pd(inv_px);
        for (int32_t q = 0; q <= k2; ++q) {
            const double tv = div_k2 ? div_k2[q] : (static_cast<double>(q) / k2_d);
            const double omt = 1.0 - tv;
            const double ctx = c[0] * tv, cty = c[1] * tv, ctz = c[2] * tv;
            const int32_t n_rem = (q == k2) ? 1 : n_base;
            int32_t rem = 0;
            const __m256d vomt = _mm256_set1_pd(omt);
            const __m256d vctx = _mm256_set1_pd(ctx);
            const __m256d vcty = _mm256_set1_pd(cty);
            const __m256d vctz = _mm256_set1_pd(ctz);
            for (; rem + 4 <= n_rem; rem += 4) {
                _mm256_store_pd(px_row + rem, _mm256_add_pd(_mm256_mul_pd(_mm256_load_pd(ex_row + rem), vomt), vctx));
                _mm256_store_pd(py_row + rem, _mm256_add_pd(_mm256_mul_pd(_mm256_load_pd(ey_row + rem), vomt), vcty));
                _mm256_store_pd(pz_row + rem, _mm256_add_pd(_mm256_mul_pd(_mm256_load_pd(ez_row + rem), vomt), vctz));
            }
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
                const __m256d vvx = _mm256_set1_pd(vx);
                const __m256d vvy = _mm256_set1_pd(vy);
                const __m256d vvz = _mm256_set1_pd(vz);
                for (; r + 4 <= n_rem; r += 4) {
                    const __m256d pxy = _mm256_add_pd(
                        _mm256_mul_pd(_mm256_load_pd(px_row + r), vvx),
                        _mm256_mul_pd(_mm256_load_pd(py_row + r), vvy)
                    );
                    _mm256_store_pd(dst + r, _mm256_add_pd(pxy, _mm256_mul_pd(_mm256_load_pd(pz_row + r), vvz)));
                }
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
                const __m256d vsr = _mm256_set1_pd(sr);
                const __m256d vsu = _mm256_set1_pd(su);
                const __m256d vnsd = _mm256_set1_pd(neg_sd);
                const __m256d vx0 = _mm256_set1_pd(x0);
                const __m256d vy0 = _mm256_set1_pd(y0);
                for (; r + 4 <= n_rem; r += 4) {
                    const __m256d vix_d = _mm256_mul_pd(_mm256_sub_pd(_mm256_mul_pd(vsr, _mm256_load_pd(r_arr + r)), vx0), vinv);
                    const __m256d viy_d = _mm256_mul_pd(_mm256_sub_pd(_mm256_mul_pd(vsu, _mm256_load_pd(u_arr + r)), vy0), vinv);
                    const __m256d vz_d = _mm256_mul_pd(vnsd, _mm256_load_pd(d_arr + r));
                    alignas(16) int32_t ixv[4], iyv[4];
                    alignas(32) double zv[4];
                    _mm_store_si128(reinterpret_cast<__m128i*>(ixv), _mm256_cvttpd_epi32(vix_d));
                    _mm_store_si128(reinterpret_cast<__m128i*>(iyv), _mm256_cvttpd_epi32(viy_d));
                    _mm256_store_pd(zv, vz_d);
                    for (int lane = 0; lane < 4; ++lane) {
                        int32_t ix = ixv[lane];
                        int32_t iy = iyv[lane];
                        if (ix < 0) ix = 0;
                        else if (ix >= w) ix = w - 1;
                        if (iy < 0) iy = 0;
                        else if (iy >= h) iy = h - 1;
                        const int64_t flat = static_cast<int64_t>(iy) * w + ix;
                        if (flat == prev_flat) {
                            if (zv[lane] < cur_min) cur_min = zv[lane];
                        } else {
                            if (prev_flat >= 0 && cur_min < buf[prev_flat]) buf[prev_flat] = cur_min;
                            prev_flat = flat;
                            cur_min = zv[lane];
                        }
                    }
                }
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

}  // namespace dsff_trim

#endif
