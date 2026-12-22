#include "accel.h"

#if defined(__AVX2__) && defined(_MSC_VER) && defined(_M_X64)

#include <immintrin.h>
#include <algorithm>
#include <cmath>
#include <limits>

namespace dsff_trim {

namespace {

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

struct ViewInfoAvx2 {
    int32_t di, ri, ui;
    int32_t qx, qy;
    double neg_sd, sr, su;
    double x0, y0;
    int32_t w, h;
    int32_t tw, th;
    double* buf;
    double* tile_max;
    uint8_t* tile_dirty;
    uint8_t* tile_inf;
};

struct QSpecAvx2 {
    int32_t ax;
    double sgn;
    double origin;
    int32_t dim;
};

inline int32_t clamp_i32(int32_t v, int32_t lim) {
    return v < 0 ? 0 : (v >= lim ? lim - 1 : v);
}

inline double refresh_tile_max_avx2(ViewInfoAvx2& vw, int32_t tx, int32_t ty) {
    const int32_t tidx = ty * vw.tw + tx;
    const int32_t x0 = tx << 2;
    const int32_t y0 = ty << 2;
    const int32_t x1 = (x0 + 4 < vw.w) ? (x0 + 4) : vw.w;
    const int32_t y1 = (y0 + 4 < vw.h) ? (y0 + 4) : vw.h;
    double mx = -std::numeric_limits<double>::infinity();
    const double* buf = vw.buf;
    if (x0 + 4 <= vw.w && y0 + 4 <= vw.h) {
        const double* r0 = buf + static_cast<int64_t>(y0) * vw.w + x0;
        const double* r1 = r0 + vw.w;
        const double* r2 = r1 + vw.w;
        const double* r3 = r2 + vw.w;
        __m256d m01 = _mm256_max_pd(_mm256_loadu_pd(r0), _mm256_loadu_pd(r1));
        __m256d m23 = _mm256_max_pd(_mm256_loadu_pd(r2), _mm256_loadu_pd(r3));
        __m256d m4 = _mm256_max_pd(m01, m23);
        const __m128d lo = _mm256_castpd256_pd128(m4);
        const __m128d hi = _mm256_extractf128_pd(m4, 1);
        const __m128d m2 = _mm_max_pd(lo, hi);
        const __m128d m1 = _mm_max_sd(m2, _mm_unpackhi_pd(m2, m2));
        mx = _mm_cvtsd_f64(m1);
    } else {
        for (int32_t y = y0; y < y1; ++y) {
            const double* row = buf + static_cast<int64_t>(y) * vw.w;
            for (int32_t x = x0; x < x1; ++x) {
                if (row[x] > mx) mx = row[x];
            }
        }
    }
    vw.tile_max[tidx] = mx;
    vw.tile_dirty[tidx] = 0;
    return mx;
}

inline void init_tile_inf_avx2(const double* buf, int32_t w, int32_t h, int32_t tw, int32_t th, uint8_t* tile_inf) {
    const __m256d vinf = _mm256_set1_pd(std::numeric_limits<double>::infinity());
    const __m256d vneg_inf = _mm256_set1_pd(-std::numeric_limits<double>::infinity());
    static const uint8_t pop4[16] = {0, 1, 1, 2, 1, 2, 2, 3, 1, 2, 2, 3, 2, 3, 3, 4};
    for (int32_t ty = 0; ty < th; ++ty) {
        const int32_t y0 = ty << 2;
        const int32_t y1 = (y0 + 4 < h) ? (y0 + 4) : h;
        const bool full_y = (y0 + 4 <= h);
        uint8_t* out_row = tile_inf + static_cast<int64_t>(ty) * tw;
        for (int32_t tx = 0; tx < tw; ++tx) {
            const int32_t x0 = tx << 2;
            if (full_y && x0 + 4 <= w) {
                const double* r0 = buf + static_cast<int64_t>(y0) * w + x0;
                const double* r1 = r0 + w;
                const double* r2 = r1 + w;
                const double* r3 = r2 + w;
                auto cnt4 = [&](const double* p) -> uint8_t {
                    const __m256d v = _mm256_loadu_pd(p);
                    const __m256d eq = _mm256_or_pd(_mm256_cmp_pd(v, vinf, _CMP_EQ_OQ), _mm256_cmp_pd(v, vneg_inf, _CMP_EQ_OQ));
                    return pop4[_mm256_movemask_pd(eq)];
                };
                out_row[tx] = static_cast<uint8_t>(cnt4(r0) + cnt4(r1) + cnt4(r2) + cnt4(r3));
            } else {
                const int32_t x1 = (x0 + 4 < w) ? (x0 + 4) : w;
                uint8_t c = 0;
                for (int32_t y = y0; y < y1; ++y) {
                    const double* row = buf + static_cast<int64_t>(y) * w;
                    for (int32_t x = x0; x < x1; ++x) {
                        if (std::isinf(row[x])) ++c;
                    }
                }
                out_row[tx] = c;
            }
        }
    }
}

}  // namespace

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
    if (n_tris <= 0 || n_views <= 0) return;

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

    ViewInfoAvx2 views_stack[64];
    ViewInfoAvx2* views = n_views <= 64
        ? views_stack
        : static_cast<ViewInfoAvx2*>(std::malloc(static_cast<size_t>(n_views) * sizeof(ViewInfoAvx2)));
    if (!views) return;

    QSpecAvx2 qspecs[64];
    int32_t n_q = 0;
    bool use_q_dedup = (n_views <= 64);
    auto find_or_add_q = [&](int32_t ax, double sgn, double origin, int32_t dim) -> int32_t {
        if (!use_q_dedup) return -1;
        for (int32_t i = 0; i < n_q; ++i) {
            if (qspecs[i].ax == ax && qspecs[i].sgn == sgn && qspecs[i].origin == origin && qspecs[i].dim == dim) {
                return i;
            }
        }
        if (n_q >= 64) {
            use_q_dedup = false;
            return -1;
        }
        qspecs[n_q] = {ax, sgn, origin, dim};
        return n_q++;
    };

    int64_t total_tiles = 0;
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
        views[vi].tw = (views[vi].w + 3) >> 2;
        views[vi].th = (views[vi].h + 3) >> 2;
        views[vi].buf = view_bufs[vi];
        views[vi].qx = find_or_add_q(views[vi].ri, views[vi].sr, views[vi].x0, views[vi].w);
        views[vi].qy = find_or_add_q(views[vi].ui, views[vi].su, views[vi].y0, views[vi].h);
        total_tiles += static_cast<int64_t>(views[vi].tw) * views[vi].th;
    }

    const bool use_hiz = (n_tris >= 512 && n_views <= 64 && total_tiles > 0 && total_tiles <= (1 << 22));
    double* tile_max_buf = nullptr;
    uint8_t* tile_dirty_buf = nullptr;
    uint8_t* tile_inf_buf = nullptr;
    if (use_hiz) {
        tile_max_buf = static_cast<double*>(std::malloc(static_cast<size_t>(total_tiles) * sizeof(double)));
        tile_dirty_buf = static_cast<uint8_t*>(std::malloc(static_cast<size_t>(total_tiles)));
        tile_inf_buf = static_cast<uint8_t*>(std::malloc(static_cast<size_t>(total_tiles)));
        if (tile_max_buf && tile_dirty_buf && tile_inf_buf) {
            const double inf_d = std::numeric_limits<double>::infinity();
            for (int64_t i = 0; i < total_tiles; ++i) tile_max_buf[i] = inf_d;
            std::memset(tile_dirty_buf, 1, static_cast<size_t>(total_tiles));
            int64_t off = 0;
            for (int32_t vi = 0; vi < n_views; ++vi) {
                ViewInfoAvx2& vw = views[vi];
                vw.tile_max = tile_max_buf + off;
                vw.tile_dirty = tile_dirty_buf + off;
                vw.tile_inf = tile_inf_buf + off;
                init_tile_inf_avx2(vw.buf, vw.w, vw.h, vw.tw, vw.th, vw.tile_inf);
                off += static_cast<int64_t>(vw.tw) * vw.th;
            }
        } else {
            std::free(tile_max_buf);
            std::free(tile_dirty_buf);
            std::free(tile_inf_buf);
            tile_max_buf = nullptr;
            tile_dirty_buf = nullptr;
            tile_inf_buf = nullptr;
        }
    }
    const bool hiz_on = (tile_max_buf != nullptr);

    alignas(32) double ex_row[404], ey_row[404], ez_row[404];
    alignas(32) double px_row[404], py_row[404], pz_row[404];
    alignas(32) double ax_rows[32][404];
    alignas(32) int32_t q_rows[64][408];
    const double* ax_ptr[32];
    for (int32_t ai = 0; ai < n_axes; ++ai) {
        if (ax_kind[ai] == 0) ax_ptr[ai] = px_row;
        else if (ax_kind[ai] == 1) ax_ptr[ai] = py_row;
        else if (ax_kind[ai] == 2) ax_ptr[ai] = pz_row;
        else ax_ptr[ai] = ax_rows[ai];
    }

    const __m256d vinv = _mm256_set1_pd(inv_px);
    const __m128i vzero_i = _mm_setzero_si128();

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
                ViewInfoAvx2& vw = views[vi];
                const double* r_arr = ap3[vw.ri];
                const double* u_arr = ap3[vw.ui];
                const double* d_arr = ap3[vw.di];
                const double sr = vw.sr, su = vw.su, neg_sd = vw.neg_sd;
                const double x0 = vw.x0, y0 = vw.y0;
                const int32_t w = vw.w, h = vw.h;
                double* buf = vw.buf;
                for (int r = 0; r < 3; ++r) {
                    const int32_t ix = clamp_i32(static_cast<int32_t>((sr * r_arr[r] - x0) * inv_px), w);
                    const int32_t iy = clamp_i32(static_cast<int32_t>((su * u_arr[r] - y0) * inv_px), h);
                    const int64_t flat = static_cast<int64_t>(iy) * w + ix;
                    const double z_val = neg_sd * d_arr[r];
                    if (z_val < buf[flat]) {
                        if (hiz_on) {
                            const int32_t tidx = (iy >> 2) * vw.tw + (ix >> 2);
                            if (std::isinf(buf[flat])) --vw.tile_inf[tidx];
                            vw.tile_dirty[tidx] = 1;
                        }
                        buf[flat] = z_val;
                    }
                }
            }
            continue;
        }

        int32_t active_views[64];
        int32_t n_active = 0;
        bool use_active = false;
        if (n_views <= 64 && (k1 * k2 >= 8)) {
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
                ViewInfoAvx2& vw = views[vi];
                const double* r_arr = ap3[vw.ri];
                const double* u_arr = ap3[vw.ui];
                const double* d_arr = ap3[vw.di];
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
                const double z0 = vw.neg_sd * d_arr[0];
                const double z1 = vw.neg_sd * d_arr[1];
                const double z2 = vw.neg_sd * d_arr[2];
                const double zmin = std::min(std::min(z0, z1), z2);

                const int32_t ix_lo = clamp_i32(static_cast<int32_t>(lo_x - 1e-6), vw.w);
                const int32_t ix_hi = clamp_i32(static_cast<int32_t>(hi_x + 1e-6), vw.w);
                const int32_t iy_lo = clamp_i32(static_cast<int32_t>(lo_y - 1e-6), vw.h);
                const int32_t iy_hi = clamp_i32(static_cast<int32_t>(hi_y + 1e-6), vw.h);
                if (ix_lo == ix_hi && iy_lo == iy_hi && lo_x > 1e-6 && lo_y > 1e-6) {
                    const int64_t flat = static_cast<int64_t>(iy_lo) * vw.w + ix_lo;
                    if (zmin < vw.buf[flat]) {
                        if (hiz_on) {
                            const int32_t tidx = (iy_lo >> 2) * vw.tw + (ix_lo >> 2);
                            if (std::isinf(vw.buf[flat])) --vw.tile_inf[tidx];
                            vw.tile_dirty[tidx] = 1;
                        }
                        vw.buf[flat] = zmin;
                    }
                    continue;
                }
                if (hiz_on && std::isfinite(lo_x) && std::isfinite(hi_x) && std::isfinite(lo_y) &&
                    std::isfinite(hi_y) && std::isfinite(zmin)) {
                    const double zabs = std::max(std::max(std::fabs(z0), std::fabs(z1)), std::fabs(z2));
                    const double z_lo = zmin - 1e-9 * (1.0 + zabs);
                    const double bx0_d = lo_x - 1e-4;
                    const double bx1_d = hi_x + 1e-4;
                    const double by0_d = lo_y - 1e-4;
                    const double by1_d = hi_y + 1e-4;
                    const int32_t bx0 = (bx0_d <= 0.0) ? 0 : (bx0_d >= vw.w - 1 ? vw.w - 1 : static_cast<int32_t>(bx0_d));
                    const int32_t bx1 = (bx1_d <= 0.0) ? 0 : (bx1_d >= vw.w - 1 ? vw.w - 1 : static_cast<int32_t>(bx1_d) + 1);
                    const int32_t by0 = (by0_d <= 0.0) ? 0 : (by0_d >= vw.h - 1 ? vw.h - 1 : static_cast<int32_t>(by0_d));
                    const int32_t by1 = (by1_d <= 0.0) ? 0 : (by1_d >= vw.h - 1 ? vw.h - 1 : static_cast<int32_t>(by1_d) + 1);
                    const int32_t tx0 = bx0 >> 2, tx1 = (bx1 < vw.w ? bx1 : vw.w - 1) >> 2;
                    const int32_t ty0 = by0 >> 2, ty1 = (by1 < vw.h ? by1 : vw.h - 1) >> 2;
                    if ((tx1 - tx0 + 1) * (ty1 - ty0 + 1) <= 64) {
                        bool occluded = true;
                        for (int32_t ty = ty0; ty <= ty1 && occluded; ++ty) {
                            const int32_t roff = ty * vw.tw;
                            for (int32_t tx = tx0; tx <= tx1; ++tx) {
                                const int32_t tidx = roff + tx;
                                if (vw.tile_inf[tidx] != 0) {
                                    occluded = false;
                                    break;
                                }
                                double tmax = vw.tile_max[tidx];
                                if (z_lo < tmax) {
                                    if (vw.tile_dirty[tidx]) {
                                        tmax = refresh_tile_max_avx2(vw, tx, ty);
                                    }
                                    if (z_lo < tmax) {
                                        occluded = false;
                                        break;
                                    }
                                }
                            }
                        }
                        if (occluded) continue;
                    }
                }
                active_views[n_active++] = vi;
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
        uint64_t active_q_mask = 0;
        if (use_active) {
            for (int32_t av = 0; av < n_active; ++av) {
                const ViewInfoAvx2& vw = views[active_views[av]];
                active_ax_mask |= (1u << vw.di) | (1u << vw.ri) | (1u << vw.ui);
                if (use_q_dedup) active_q_mask |= (1ULL << vw.qx) | (1ULL << vw.qy);
            }
        } else {
            active_ax_mask = ~0u;
            active_q_mask = (n_q == 64) ? ~0ULL : ((1ULL << n_q) - 1ULL);
        }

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

            if (use_q_dedup) {
                for (int32_t qi = 0; qi < n_q; ++qi) {
                    if (!(active_q_mask & (1ULL << qi))) continue;
                    const QSpecAvx2& qs = qspecs[qi];
                    const double* src = ax_ptr[qs.ax];
                    int32_t* dst = q_rows[qi];
                    const double sgn = qs.sgn, orig = qs.origin;
                    const int32_t dim = qs.dim;
                    const __m256d vsgn = _mm256_set1_pd(sgn);
                    const __m256d vorig = _mm256_set1_pd(orig);
                    const __m128i vmax_i = _mm_set1_epi32(dim - 1);
                    int32_t r = 0;
                    for (; r + 4 <= n_rem; r += 4) {
                        const __m256d vf = _mm256_mul_pd(
                            _mm256_sub_pd(_mm256_mul_pd(vsgn, _mm256_load_pd(src + r)), vorig), vinv
                        );
                        __m128i vi = _mm256_cvttpd_epi32(vf);
                        vi = _mm_max_epi32(vzero_i, _mm_min_epi32(vmax_i, vi));
                        _mm_store_si128(reinterpret_cast<__m128i*>(dst + r), vi);
                    }
                    for (; r < n_rem; ++r) {
                        dst[r] = clamp_i32(static_cast<int32_t>((sgn * src[r] - orig) * inv_px), dim);
                    }
                }
                for (int32_t av = 0; av < n_active; ++av) {
                    ViewInfoAvx2& vw = views[use_active ? active_views[av] : av];
                    const int32_t* ix_arr = q_rows[vw.qx];
                    const int32_t* iy_arr = q_rows[vw.qy];
                    const double* d_arr = ax_ptr[vw.di];
                    const double neg_sd = vw.neg_sd;
                    const int32_t w = vw.w, tw = vw.tw;
                    double* buf = vw.buf;
                    uint8_t* dirty = vw.tile_dirty;
                    uint8_t* infc = vw.tile_inf;
                    int64_t prev_flat = -1;
                    int32_t prev_tidx = 0;
                    double cur_min = 0.0;
                    if (hiz_on) {
                        for (int32_t r = 0; r < n_rem; ++r) {
                            const int32_t ix = ix_arr[r];
                            const int32_t iy = iy_arr[r];
                            const int64_t flat = static_cast<int64_t>(iy) * w + ix;
                            const double z_val = neg_sd * d_arr[r];
                            if (flat == prev_flat) {
                                if (z_val < cur_min) cur_min = z_val;
                            } else {
                                if (prev_flat >= 0 && cur_min < buf[prev_flat]) {
                                    if (std::isinf(buf[prev_flat])) --infc[prev_tidx];
                                    dirty[prev_tidx] = 1;
                                    buf[prev_flat] = cur_min;
                                }
                                prev_flat = flat;
                                prev_tidx = (iy >> 2) * tw + (ix >> 2);
                                cur_min = z_val;
                            }
                        }
                        if (prev_flat >= 0 && cur_min < buf[prev_flat]) {
                            if (std::isinf(buf[prev_flat])) --infc[prev_tidx];
                            dirty[prev_tidx] = 1;
                            buf[prev_flat] = cur_min;
                        }
                    } else {
                        for (int32_t r = 0; r < n_rem; ++r) {
                            const int64_t flat = static_cast<int64_t>(iy_arr[r]) * w + ix_arr[r];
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
            } else {
                for (int32_t av = 0; av < n_active; ++av) {
                    ViewInfoAvx2& vw = views[use_active ? active_views[av] : av];
                    const double* r_arr = ax_ptr[vw.ri];
                    const double* u_arr = ax_ptr[vw.ui];
                    const double* d_arr = ax_ptr[vw.di];
                    const double sr = vw.sr, su = vw.su, neg_sd = vw.neg_sd;
                    const double x0 = vw.x0, y0 = vw.y0;
                    const int32_t w = vw.w, h = vw.h;
                    double* buf = vw.buf;
                    int64_t prev_flat = -1;
                    double cur_min = 0.0;
                    for (int32_t r = 0; r < n_rem; ++r) {
                        const int32_t ix = clamp_i32(static_cast<int32_t>((sr * r_arr[r] - x0) * inv_px), w);
                        const int32_t iy = clamp_i32(static_cast<int32_t>((su * u_arr[r] - y0) * inv_px), h);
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
    }

    std::free(tile_max_buf);
    std::free(tile_dirty_buf);
    std::free(tile_inf_buf);
    if (views != views_stack) std::free(views);
}

}  // namespace dsff_trim

#endif
