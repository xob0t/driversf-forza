#include "accel.h"

#if defined(__AVX2__) && defined(_MSC_VER) && defined(_M_X64)

#include <immintrin.h>
#include <intrin.h>
#include <algorithm>
#include <cmath>
#include <limits>

namespace dsff_trim {

namespace {

inline float trim_f32_lo(double v) {
    float f = static_cast<float>(v);
    if (!std::isfinite(f)) return f;
    if (std::fabs(f) < 1e-30f) return -1e-30f;
    uint32_t u = 0;
    std::memcpy(&u, &f, 4);
    u = (u & 0x80000000u) ? (u + 2u) : (u - 2u);
    std::memcpy(&f, &u, 4);
    return f;
}

inline float trim_f32_hi(double v) {
    float f = static_cast<float>(v);
    if (!std::isfinite(f)) return f;
    if (std::fabs(f) < 1e-30f) return 1e-30f;
    uint32_t u = 0;
    std::memcpy(&u, &f, 4);
    u = (u & 0x80000000u) ? (u - 2u) : (u + 2u);
    std::memcpy(&f, &u, 4);
    return f;
}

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

inline int32_t clamp_i32(int32_t v, int32_t lim) {
    return v < 0 ? 0 : (v >= lim ? lim - 1 : v);
}

struct TriPrep {
    double a[3], b[3], c[3], ab[3];
    int32_t k1, k2;
    float max_abs;  // < 0 if non-finite
    uint32_t pad;
};

inline double dot_axis(double x, double y, double z, int8_t kind, double vx, double vy, double vz) {
    if (kind == 0) return x;
    if (kind == 1) return y;
    if (kind == 2) return z;
    return (x * vx + y * vy) + z * vz;
}

inline float refresh_tile_max_f32_avx2(
    const float* buf_f32,
    int32_t w,
    int32_t h,
    int32_t tw,
    int32_t tx,
    int32_t ty,
    float* tile_max_f32,
    uint8_t* tile_dirty
) {
    const int32_t tidx = ty * tw + tx;
    const int32_t x0 = tx << 2;
    const int32_t y0 = ty << 2;
    float mx = -std::numeric_limits<float>::infinity();
    if (x0 + 4 <= w && y0 + 4 <= h) {
        const float* r0 = buf_f32 + static_cast<int64_t>(y0) * w + x0;
        const float* r1 = r0 + w;
        const float* r2 = r1 + w;
        const float* r3 = r2 + w;
        __m128 m01 = _mm_max_ps(_mm_loadu_ps(r0), _mm_loadu_ps(r1));
        __m128 m23 = _mm_max_ps(_mm_loadu_ps(r2), _mm_loadu_ps(r3));
        __m128 m = _mm_max_ps(m01, m23);
        m = _mm_max_ps(m, _mm_movehl_ps(m, m));
        m = _mm_max_ss(m, _mm_shuffle_ps(m, m, 1));
        mx = _mm_cvtss_f32(m);
    } else {
        const int32_t x1 = (x0 + 4 < w) ? (x0 + 4) : w;
        const int32_t y1 = (y0 + 4 < h) ? (y0 + 4) : h;
        for (int32_t y = y0; y < y1; ++y) {
            const float* row = buf_f32 + static_cast<int64_t>(y) * w;
            for (int32_t x = x0; x < x1; ++x) {
                if (row[x] > mx) mx = row[x];
            }
        }
    }
    tile_max_f32[tidx] = trim_f32_hi(static_cast<double>(mx));
    tile_dirty[tidx] = 0;
    return tile_max_f32[tidx];
}

inline bool init_view_f32_hiz_avx2(
    const double* buf,
    int32_t w,
    int32_t h,
    int32_t tw,
    int32_t th,
    float* buf_f32,
    float* tile_max_f32,
    uint8_t* tile_dirty,
    uint8_t* tile_inf,
    int32_t* tile_psum
) {
    const float inf_f = std::numeric_limits<float>::infinity();
    const __m256d vpos_lim = _mm256_set1_pd(1e300);
    const __m256d vneg_lim = _mm256_set1_pd(-1e300);
    const int32_t pw = tw + 1;
    std::memset(tile_psum, 0, static_cast<size_t>(pw) * sizeof(int32_t));

    bool any_non_pos_inf = false;
    for (int32_t ty = 0; ty < th; ++ty) {
        const int32_t y0 = ty << 2;
        const bool full_y = (y0 + 4 <= h);
        const int32_t y1 = full_y ? (y0 + 4) : h;
        const int32_t roff = ty * tw;
        uint8_t* out_row = tile_inf + roff;
        float* tmax_row = tile_max_f32 + roff;
        uint8_t* dirty_row = tile_dirty + roff;
        int32_t* ps_cur = tile_psum + static_cast<int64_t>(ty + 1) * pw;
        const int32_t* ps_prev = tile_psum + static_cast<int64_t>(ty) * pw;
        ps_cur[0] = 0;
        int32_t rsum = 0;

        int32_t tx = 0;
        const int32_t full_tw = full_y ? (w >> 2) : 0;
        for (; tx < full_tw; ++tx) {
            const int32_t x0 = tx << 2;
            const int64_t off0 = static_cast<int64_t>(y0) * w + x0;
            const __m256d r0 = _mm256_loadu_pd(buf + off0);
            const __m256d r1 = _mm256_loadu_pd(buf + off0 + w);
            const __m256d r2 = _mm256_loadu_pd(buf + off0 + 2 * w);
            const __m256d r3 = _mm256_loadu_pd(buf + off0 + 3 * w);
            _mm_storeu_ps(buf_f32 + off0, _mm256_cvtpd_ps(r0));
            _mm_storeu_ps(buf_f32 + off0 + w, _mm256_cvtpd_ps(r1));
            _mm_storeu_ps(buf_f32 + off0 + 2 * w, _mm256_cvtpd_ps(r2));
            _mm_storeu_ps(buf_f32 + off0 + 3 * w, _mm256_cvtpd_ps(r3));
            const __m256d mx = _mm256_max_pd(_mm256_max_pd(r0, r1), _mm256_max_pd(r2, r3));
            if (_mm256_movemask_pd(_mm256_cmp_pd(mx, vneg_lim, _CMP_GE_OQ)) == 0) {
                any_non_pos_inf = true;
                out_row[tx] = 0;
                tmax_row[tx] = -inf_f;
                dirty_row[tx] = 0;
            } else {
                const int p0 = _mm256_movemask_pd(_mm256_cmp_pd(r0, vpos_lim, _CMP_GT_OQ));
                const int p1 = _mm256_movemask_pd(_mm256_cmp_pd(r1, vpos_lim, _CMP_GT_OQ));
                const int p2 = _mm256_movemask_pd(_mm256_cmp_pd(r2, vpos_lim, _CMP_GT_OQ));
                const int p3 = _mm256_movemask_pd(_mm256_cmp_pd(r3, vpos_lim, _CMP_GT_OQ));
                const uint32_t pm = static_cast<uint32_t>(p0 | (p1 << 4) | (p2 << 8) | (p3 << 12));
                const uint8_t c = static_cast<uint8_t>(__popcnt(pm));
                if (c < 16) any_non_pos_inf = true;
                out_row[tx] = c;
                tmax_row[tx] = inf_f;
                dirty_row[tx] = 1;
                rsum += 1;
            }
            ps_cur[tx + 1] = ps_prev[tx + 1] + rsum;
        }
        for (; tx < tw; ++tx) {
            const int32_t x0 = tx << 2;
            const int32_t x1 = (x0 + 4 < w) ? (x0 + 4) : w;
            uint8_t c = 0;
            bool any_not_neginf = false;
            for (int32_t y = y0; y < y1; ++y) {
                const double* row = buf + static_cast<int64_t>(y) * w;
                float* frow = buf_f32 + static_cast<int64_t>(y) * w;
                for (int32_t x = x0; x < x1; ++x) {
                    const double v = row[x];
                    if (v > 1e300) {
                        frow[x] = inf_f;
                        ++c;
                        any_not_neginf = true;
                    } else if (v < -1e300) {
                        frow[x] = -inf_f;
                        any_non_pos_inf = true;
                    } else {
                        frow[x] = static_cast<float>(v);
                        any_not_neginf = true;
                        any_non_pos_inf = true;
                    }
                }
            }
            out_row[tx] = c;
            if (!any_not_neginf) {
                tmax_row[tx] = -inf_f;
                dirty_row[tx] = 0;
            } else {
                tmax_row[tx] = inf_f;
                dirty_row[tx] = 1;
                rsum += 1;
            }
            ps_cur[tx + 1] = ps_prev[tx + 1] + rsum;
        }
    }
    return any_non_pos_inf;
}

inline int32_t psum_rect(const int32_t* ps, int32_t pw, int32_t tx0, int32_t ty0, int32_t tx1, int32_t ty1) {
    return ps[(ty1 + 1) * pw + (tx1 + 1)] - ps[ty0 * pw + (tx1 + 1)] - ps[(ty1 + 1) * pw + tx0] + ps[ty0 * pw + tx0];
}

inline __m256d dot_axis_avx2(
    __m256d vx,
    __m256d vy,
    __m256d vz,
    int8_t kind,
    __m256d vax,
    __m256d vay,
    __m256d vaz
) {
    if (kind == 0) return vx;
    if (kind == 1) return vy;
    if (kind == 2) return vz;
    return _mm256_add_pd(_mm256_add_pd(_mm256_mul_pd(vx, vax), _mm256_mul_pd(vy, vay)), _mm256_mul_pd(vz, vaz));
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

    // Step 1: Precompute longest-edge reordering (a, b, c, ab, k1, k2) ONCE across all views.
    TriPrep* prep = static_cast<TriPrep*>(std::malloc(static_cast<size_t>(n_tris) * sizeof(TriPrep)));
    if (!prep) return;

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

        TriPrep& tp = prep[ti];
        tp.a[0] = a[0]; tp.a[1] = a[1]; tp.a[2] = a[2];
        tp.b[0] = b[0]; tp.b[1] = b[1]; tp.b[2] = b[2];
        tp.c[0] = c[0]; tp.c[1] = c[1]; tp.c[2] = c[2];
        tp.ab[0] = abx; tp.ab[1] = aby; tp.ab[2] = abz;
        tp.k1 = k1;
        tp.k2 = k2;
        bool fin = true;
        double ma = 0.0;
        for (int j = 0; j < 9; ++j) {
            if (!std::isfinite(tr[j])) {
                fin = false;
                break;
            }
            const double av = std::fabs(tr[j]);
            if (av > ma) ma = av;
        }
        tp.max_abs = fin ? static_cast<float>(ma) : -1.0f;
    }

    // Allocate reusable per-view scratch buffers (L2-resident for a single view!).
    int64_t max_npix = 0;
    int64_t max_ntiles = 0;
    int64_t max_npsum = 0;
    for (int32_t vi = 0; vi < n_views; ++vi) {
        const int64_t np = static_cast<int64_t>(view_w[vi]) * view_h[vi];
        const int32_t tw_v = (view_w[vi] + 3) >> 2;
        const int32_t th_v = (view_h[vi] + 3) >> 2;
        const int64_t nt = static_cast<int64_t>(tw_v) * th_v;
        const int64_t nps = static_cast<int64_t>(tw_v + 1) * (th_v + 1);
        if (np > max_npix) max_npix = np;
        if (nt > max_ntiles) max_ntiles = nt;
        if (nps > max_npsum) max_npsum = nps;
    }

    const bool use_sort_hiz = (n_tris >= 64 && max_npix > 0 && max_npix <= (1 << 24));
    float* buf_f32 = use_sort_hiz ? static_cast<float*>(std::malloc(static_cast<size_t>(max_npix) * sizeof(float))) : nullptr;
    float* tile_max_f32 = use_sort_hiz ? static_cast<float*>(std::malloc(static_cast<size_t>(max_ntiles) * sizeof(float))) : nullptr;
    uint8_t* tile_dirty = use_sort_hiz ? static_cast<uint8_t*>(std::malloc(static_cast<size_t>(max_ntiles))) : nullptr;
    uint8_t* tile_inf = use_sort_hiz ? static_cast<uint8_t*>(std::malloc(static_cast<size_t>(max_ntiles))) : nullptr;
    int32_t* tile_psum = use_sort_hiz ? static_cast<int32_t*>(std::malloc(static_cast<size_t>(max_npsum) * sizeof(int32_t))) : nullptr;
    double* tri_zmin = use_sort_hiz ? static_cast<double*>(std::malloc(static_cast<size_t>(n_tris) * sizeof(double))) : nullptr;
    int32_t* active_tris = use_sort_hiz ? static_cast<int32_t*>(std::malloc(static_cast<size_t>(n_tris) * sizeof(int32_t))) : nullptr;
    int32_t* sorted_tris = use_sort_hiz ? static_cast<int32_t*>(std::malloc(static_cast<size_t>(n_tris) * sizeof(int32_t))) : nullptr;
    const bool hiz_avail = (buf_f32 && tile_max_f32 && tile_dirty && tile_inf && tile_psum && tri_zmin && active_tris && sorted_tris);

    // Pre-project all triangle corners onto non-cardinal axes used by >= 2 views ONCE.
    int32_t ax_use[32];
    std::memset(ax_use, 0, sizeof(ax_use));
    for (int32_t vi = 0; vi < n_views; ++vi) {
        ax_use[view_axes_idx[vi * 3 + 0]]++;
        ax_use[view_axes_idx[vi * 3 + 1]]++;
        ax_use[view_axes_idx[vi * 3 + 2]]++;
    }
    int32_t ax_slot[32];
    int32_t n_cached_axes = 0;
    for (int32_t ai = 0; ai < n_axes && ai < 32; ++ai) {
        if (ax_kind[ai] == 3 && ax_use[ai] >= 2) {
            ax_slot[ai] = n_cached_axes++;
        } else {
            ax_slot[ai] = -1;
        }
    }
    double* ax_proj_buf = (n_cached_axes > 0 && n_tris >= 64)
        ? static_cast<double*>(std::malloc(static_cast<size_t>(n_cached_axes) * static_cast<size_t>(n_tris) * 3u * sizeof(double)))
        : nullptr;
    if (ax_proj_buf) {
        for (int32_t ai = 0; ai < n_axes && ai < 32; ++ai) {
            const int32_t sl = ax_slot[ai];
            if (sl < 0) continue;
            double* dst = ax_proj_buf + static_cast<size_t>(sl) * static_cast<size_t>(n_tris) * 3u;
            const double vx = ax_vx[ai], vy = ax_vy[ai], vz = ax_vz[ai];
            for (int64_t ti = 0; ti < n_tris; ++ti) {
                const TriPrep& tp = prep[ti];
                dst[ti * 3 + 0] = (tp.a[0] * vx + tp.a[1] * vy) + tp.a[2] * vz;
                dst[ti * 3 + 1] = (tp.b[0] * vx + tp.b[1] * vy) + tp.b[2] * vz;
                dst[ti * 3 + 2] = (tp.c[0] * vx + tp.c[1] * vy) + tp.c[2] * vz;
            }
        }
    }

    const __m256 vlane8 = _mm256_setr_ps(0.0f, 1.0f, 2.0f, 3.0f, 4.0f, 5.0f, 6.0f, 7.0f);
    const __m256 vsign_f = _mm256_set1_ps(-0.0f);
    const __m256i vzero_i = _mm256_setzero_si256();
    const __m128 vlane4 = _mm_setr_ps(0.0f, 1.0f, 2.0f, 3.0f);
    const __m128 vsign_f4 = _mm_set1_ps(-0.0f);

    // Step 2: Process ONE VIEW at a time (L2-resident depth buffer + front-to-back 256-bin sort + 4x4 Hi-Z).
    for (int32_t vi = 0; vi < n_views; ++vi) {
        const int32_t di = view_axes_idx[vi * 3 + 0];
        const int32_t ri = view_axes_idx[vi * 3 + 1];
        const int32_t ui = view_axes_idx[vi * 3 + 2];
        const double neg_sd = -view_axes_sgn[vi * 3 + 0];
        const double sr = view_axes_sgn[vi * 3 + 1];
        const double su = view_axes_sgn[vi * 3 + 2];
        const double x0 = view_x0[vi];
        const double y0 = view_y0[vi];
        const int32_t w = view_w[vi];
        const int32_t h = view_h[vi];
        const int32_t tw = (w + 3) >> 2;
        const int32_t th = (h + 3) >> 2;
        double* buf = view_bufs[vi];

        const int8_t dk = ax_kind[di], rk = ax_kind[ri], uk = ax_kind[ui];
        const double dvx = ax_vx[di], dvy = ax_vy[di], dvz = ax_vz[di];
        const double rvx = ax_vx[ri], rvy = ax_vy[ri], rvz = ax_vz[ri];
        const double uvx = ax_vx[ui], uvy = ax_vy[ui], uvz = ax_vz[ui];
        const double* d_proj = (ax_proj_buf && ax_slot[di] >= 0) ? (ax_proj_buf + static_cast<size_t>(ax_slot[di]) * static_cast<size_t>(n_tris) * 3u) : nullptr;
        const double* r_proj = (ax_proj_buf && ax_slot[ri] >= 0) ? (ax_proj_buf + static_cast<size_t>(ax_slot[ri]) * static_cast<size_t>(n_tris) * 3u) : nullptr;
        const double* u_proj = (ax_proj_buf && ax_slot[ui] >= 0) ? (ax_proj_buf + static_cast<size_t>(ax_slot[ui]) * static_cast<size_t>(n_tris) * 3u) : nullptr;

        auto load_tri_axis = [&](int64_t ti, const TriPrep& tp, const double* cached, int8_t kind, double vx, double vy, double vz, double& oa, double& ob, double& oc) {
            if (cached) {
                oa = cached[ti * 3 + 0];
                ob = cached[ti * 3 + 1];
                oc = cached[ti * 3 + 2];
            } else if (kind < 3) {
                oa = tp.a[kind];
                ob = tp.b[kind];
                oc = tp.c[kind];
            } else {
                oa = (tp.a[0] * vx + tp.a[1] * vy) + tp.a[2] * vz;
                ob = (tp.b[0] * vx + tp.b[1] * vy) + tp.b[2] * vz;
                oc = (tp.c[0] * vx + tp.c[1] * vy) + tp.c[2] * vz;
            }
        };

        const bool hiz_on = hiz_avail;
        const int32_t pw = tw + 1;
        bool sparse_view = false;
        int64_t n_active = n_tris;
        if (hiz_on) {
            const bool has_non_pos_inf = init_view_f32_hiz_avx2(buf, w, h, tw, th, buf_f32, tile_max_f32, tile_dirty, tile_inf, tile_psum);
            const int32_t active_tile_cnt = tile_psum[th * pw + tw];
            if (active_tile_cnt == 0) continue;
            sparse_view = has_non_pos_inf && (active_tile_cnt < (tw * th));

            // O(1) 2D tile-mask pre-cull + front-to-back 256-bin bucket sort (bit-exact: min is associative/commutative).
            double gz_min = 1e300, gz_max = -1e300;
            n_active = 0;
            if (sparse_view) {
                for (int64_t ti = 0; ti < n_tris; ++ti) {
                    const TriPrep& tp = prep[ti];
                    if (tp.max_abs >= 0.0f) {
                        double ra, rb, rc, ua, ub, uc;
                        load_tri_axis(ti, tp, r_proj, rk, rvx, rvy, rvz, ra, rb, rc);
                        load_tri_axis(ti, tp, u_proj, uk, uvx, uvy, uvz, ua, ub, uc);
                        const double fx_a = (sr * ra - x0) * inv_px;
                        const double fx_b = (sr * rb - x0) * inv_px;
                        const double fx_c = (sr * rc - x0) * inv_px;
                        const double fy_a = (su * ua - y0) * inv_px;
                        const double fy_b = (su * ub - y0) * inv_px;
                        const double fy_c = (su * uc - y0) * inv_px;
                        const double lo_x = std::min(std::min(fx_a, fx_b), fx_c) - 1e-4;
                        const double hi_x = std::max(std::max(fx_a, fx_b), fx_c) + 1e-4;
                        const double lo_y = std::min(std::min(fy_a, fy_b), fy_c) - 1e-4;
                        const double hi_y = std::max(std::max(fy_a, fy_b), fy_c) + 1e-4;
                        const int32_t bx0 = (lo_x <= 0.0) ? 0 : (lo_x >= w - 1 ? w - 1 : static_cast<int32_t>(lo_x));
                        const int32_t bx1 = (hi_x <= 0.0) ? 0 : (hi_x >= w - 1 ? w - 1 : static_cast<int32_t>(hi_x) + 1);
                        const int32_t by0 = (lo_y <= 0.0) ? 0 : (lo_y >= h - 1 ? h - 1 : static_cast<int32_t>(lo_y));
                        const int32_t by1 = (hi_y <= 0.0) ? 0 : (hi_y >= h - 1 ? h - 1 : static_cast<int32_t>(hi_y) + 1);
                        const int32_t tx0 = bx0 >> 2, tx1 = (bx1 < w ? bx1 : w - 1) >> 2;
                        const int32_t ty0 = by0 >> 2, ty1 = (by1 < h ? by1 : h - 1) >> 2;
                        if (psum_rect(tile_psum, pw, tx0, ty0, tx1, ty1) == 0) continue;
                    }
                    double da, db, dc;
                    load_tri_axis(ti, tp, d_proj, dk, dvx, dvy, dvz, da, db, dc);
                    const double z0 = neg_sd * da;
                    const double z1 = neg_sd * db;
                    const double z2 = neg_sd * dc;
                    const double zm = std::min(std::min(z0, z1), z2);
                    active_tris[n_active] = static_cast<int32_t>(ti);
                    tri_zmin[n_active] = zm;
                    ++n_active;
                    if (std::isfinite(zm)) {
                        if (zm < gz_min) gz_min = zm;
                        if (zm > gz_max) gz_max = zm;
                    }
                }
            } else {
                for (int64_t ti = 0; ti < n_tris; ++ti) {
                    const TriPrep& tp = prep[ti];
                    double da, db, dc;
                    load_tri_axis(ti, tp, d_proj, dk, dvx, dvy, dvz, da, db, dc);
                    const double z0 = neg_sd * da;
                    const double z1 = neg_sd * db;
                    const double z2 = neg_sd * dc;
                    const double zm = std::min(std::min(z0, z1), z2);
                    active_tris[n_active] = static_cast<int32_t>(ti);
                    tri_zmin[n_active] = zm;
                    ++n_active;
                    if (std::isfinite(zm)) {
                        if (zm < gz_min) gz_min = zm;
                        if (zm > gz_max) gz_max = zm;
                    }
                }
            }
            if (n_active == 0) continue;
            int64_t counts[256];
            std::memset(counts, 0, sizeof(counts));
            const double span = gz_max - gz_min;
            const double bscale = (span > 1e-12) ? (255.0 / span) : 0.0;
            for (int64_t ai = 0; ai < n_active; ++ai) {
                const double zm = tri_zmin[ai];
                int b = 255;
                if (std::isfinite(zm)) {
                    b = static_cast<int>((zm - gz_min) * bscale);
                    if (b < 0) b = 0;
                    else if (b > 255) b = 255;
                }
                counts[b]++;
            }
            int64_t sum = 0;
            for (int b = 0; b < 256; ++b) {
                const int64_t c = counts[b];
                counts[b] = sum;
                sum += c;
            }
            for (int64_t ai = 0; ai < n_active; ++ai) {
                const double zm = tri_zmin[ai];
                int b = 255;
                if (std::isfinite(zm)) {
                    b = static_cast<int>((zm - gz_min) * bscale);
                    if (b < 0) b = 0;
                    else if (b > 255) b = 255;
                }
                sorted_tris[counts[b]++] = active_tris[ai];
            }
        }

        const __m256i vw_max_i = _mm256_set1_epi32(w - 1);
        const __m256i vh_max_i = _mm256_set1_epi32(h - 1);
        const __m256i vw_stride_i = _mm256_set1_epi32(w);
        const __m128i vw_max_128 = _mm_set1_epi32(w - 1);
        const __m128i vh_max_128 = _mm_set1_epi32(h - 1);
        const __m128i vzero_128 = _mm_setzero_si128();
        const __m256d vsr_d = _mm256_set1_pd(sr);
        const __m256d vsu_d = _mm256_set1_pd(su);
        const __m256d vneg_sd_d = _mm256_set1_pd(neg_sd);
        const __m256d vx0_d = _mm256_set1_pd(x0);
        const __m256d vy0_d = _mm256_set1_pd(y0);
        const __m256d vinv_px_d = _mm256_set1_pd(inv_px);
        const __m256d vrvx_d = _mm256_set1_pd(rvx), vrvy_d = _mm256_set1_pd(rvy), vrvz_d = _mm256_set1_pd(rvz);
        const __m256d vuvx_d = _mm256_set1_pd(uvx), vuvy_d = _mm256_set1_pd(uvy), vuvz_d = _mm256_set1_pd(uvz);
        const __m256d vdvx_d = _mm256_set1_pd(dvx), vdvy_d = _mm256_set1_pd(dvy), vdvz_d = _mm256_set1_pd(dvz);

        auto commit_point = [&](double px, double py, double pz) {
            const double rv = dot_axis(px, py, pz, rk, rvx, rvy, rvz);
            const double uv = dot_axis(px, py, pz, uk, uvx, uvy, uvz);
            const double dv = dot_axis(px, py, pz, dk, dvx, dvy, dvz);
            const int32_t ix = clamp_i32(static_cast<int32_t>((sr * rv - x0) * inv_px), w);
            const int32_t iy = clamp_i32(static_cast<int32_t>((su * uv - y0) * inv_px), h);
            const int64_t flat = static_cast<int64_t>(iy) * w + ix;
            const double z_val = neg_sd * dv;
            const double old_z = buf[flat];
            if (z_val < old_z) {
                if (hiz_on) {
                    const int32_t tidx = (iy >> 2) * tw + (ix >> 2);
                    if (old_z > 1e300) --tile_inf[tidx];
                    tile_dirty[tidx] = 1;
                    buf_f32[flat] = static_cast<float>(z_val);
                }
                buf[flat] = z_val;
            }
        };

        alignas(32) double sv_buf[404];
        const __m256d vlane4_d = _mm256_setr_pd(0.0, 1.0, 2.0, 3.0);
        const __m256d vfour_d = _mm256_set1_pd(4.0);

        for (int64_t oi = 0; oi < n_active; ++oi) {
            const int64_t ti = hiz_on ? static_cast<int64_t>(sorted_tris[oi]) : oi;
            const TriPrep& tp = prep[ti];
            const int32_t k1 = tp.k1;
            const int32_t k2 = tp.k2;

            // Load pre-projected 3 corners for this view.
            double ra, rb, rc, ua, ub, uc, da, db, dc;
            load_tri_axis(ti, tp, r_proj, rk, rvx, rvy, rvz, ra, rb, rc);
            load_tri_axis(ti, tp, u_proj, uk, uvx, uvy, uvz, ua, ub, uc);
            load_tri_axis(ti, tp, d_proj, dk, dvx, dvy, dvz, da, db, dc);
            const double za = neg_sd * da;
            const double zb = neg_sd * db;
            const double zc = neg_sd * dc;

            const double fx_a = (sr * ra - x0) * inv_px;
            const double fx_b = (sr * rb - x0) * inv_px;
            const double fx_c = (sr * rc - x0) * inv_px;
            const double fy_a = (su * ua - y0) * inv_px;
            const double fy_b = (su * ub - y0) * inv_px;
            const double fy_c = (su * uc - y0) * inv_px;

            if (k1 == 1 && k2 == 1) {
                const int32_t ix0 = clamp_i32(static_cast<int32_t>(fx_a), w);
                const int32_t iy0 = clamp_i32(static_cast<int32_t>(fy_a), h);
                const int64_t f0 = static_cast<int64_t>(iy0) * w + ix0;
                if (za < buf[f0]) {
                    if (hiz_on) {
                        const int32_t tidx = (iy0 >> 2) * tw + (ix0 >> 2);
                        if (buf[f0] > 1e300) --tile_inf[tidx];
                        tile_dirty[tidx] = 1;
                        buf_f32[f0] = static_cast<float>(za);
                    }
                    buf[f0] = za;
                }
                const int32_t ix1 = clamp_i32(static_cast<int32_t>(fx_b), w);
                const int32_t iy1 = clamp_i32(static_cast<int32_t>(fy_b), h);
                const int64_t f1 = static_cast<int64_t>(iy1) * w + ix1;
                if (zb < buf[f1]) {
                    if (hiz_on) {
                        const int32_t tidx = (iy1 >> 2) * tw + (ix1 >> 2);
                        if (buf[f1] > 1e300) --tile_inf[tidx];
                        tile_dirty[tidx] = 1;
                        buf_f32[f1] = static_cast<float>(zb);
                    }
                    buf[f1] = zb;
                }
                const int32_t ix2 = clamp_i32(static_cast<int32_t>(fx_c), w);
                const int32_t iy2 = clamp_i32(static_cast<int32_t>(fy_c), h);
                const int64_t f2 = static_cast<int64_t>(iy2) * w + ix2;
                if (zc < buf[f2]) {
                    if (hiz_on) {
                        const int32_t tidx = (iy2 >> 2) * tw + (ix2 >> 2);
                        if (buf[f2] > 1e300) --tile_inf[tidx];
                        tile_dirty[tidx] = 1;
                        buf_f32[f2] = static_cast<float>(zc);
                    }
                    buf[f2] = zc;
                }
                continue;
            }

            const double lo_x = std::min(std::min(fx_a, fx_b), fx_c);
            const double hi_x = std::max(std::max(fx_a, fx_b), fx_c);
            const double lo_y = std::min(std::min(fy_a, fy_b), fy_c);
            const double hi_y = std::max(std::max(fy_a, fy_b), fy_c);
            const double zmin = std::min(std::min(za, zb), zc);

            const int32_t ix_lo = clamp_i32(static_cast<int32_t>(lo_x - 1e-6), w);
            const int32_t ix_hi = clamp_i32(static_cast<int32_t>(hi_x + 1e-6), w);
            const int32_t iy_lo = clamp_i32(static_cast<int32_t>(lo_y - 1e-6), h);
            const int32_t iy_hi = clamp_i32(static_cast<int32_t>(hi_y + 1e-6), h);
            if (ix_lo == ix_hi && iy_lo == iy_hi && lo_x > 1e-6 && lo_y > 1e-6) {
                const int64_t flat = static_cast<int64_t>(iy_lo) * w + ix_lo;
                if (zmin < buf[flat]) {
                    if (hiz_on) {
                        const int32_t tidx = (iy_lo >> 2) * tw + (ix_lo >> 2);
                        if (buf[flat] > 1e300) --tile_inf[tidx];
                        tile_dirty[tidx] = 1;
                        buf_f32[flat] = static_cast<float>(zmin);
                    }
                    buf[flat] = zmin;
                }
                continue;
            }

            // 4x4 float32 Hi-Z check (kills ~80-90% of triangles under front-to-back order!).
            const double zabs = std::max(std::max(std::fabs(za), std::fabs(zb)), std::fabs(zc));
            bool any_inf_bbox = true;
            if (hiz_on && tp.max_abs >= 0.0f && std::isfinite(lo_x) && std::isfinite(hi_x) &&
                std::isfinite(lo_y) && std::isfinite(hi_y) && std::isfinite(zmin)) {
                const float z_lo_f = trim_f32_lo(zmin - 1e-9 * (1.0 + zabs));
                const double bx0_d = lo_x - 1e-4;
                const double bx1_d = hi_x + 1e-4;
                const double by0_d = lo_y - 1e-4;
                const double by1_d = hi_y + 1e-4;
                const int32_t bx0 = (bx0_d <= 0.0) ? 0 : (bx0_d >= w - 1 ? w - 1 : static_cast<int32_t>(bx0_d));
                const int32_t bx1 = (bx1_d <= 0.0) ? 0 : (bx1_d >= w - 1 ? w - 1 : static_cast<int32_t>(bx1_d) + 1);
                const int32_t by0 = (by0_d <= 0.0) ? 0 : (by0_d >= h - 1 ? h - 1 : static_cast<int32_t>(by0_d));
                const int32_t by1 = (by1_d <= 0.0) ? 0 : (by1_d >= h - 1 ? h - 1 : static_cast<int32_t>(by1_d) + 1);
                const int32_t tx0 = bx0 >> 2, tx1 = (bx1 < w ? bx1 : w - 1) >> 2;
                const int32_t ty0 = by0 >> 2, ty1 = (by1 < h ? by1 : h - 1) >> 2;
                if ((tx1 - tx0 + 1) * (ty1 - ty0 + 1) <= 2048) {
                    bool occluded = true;
                    any_inf_bbox = false;
                    for (int32_t ty = ty0; ty <= ty1; ++ty) {
                        const int32_t roff = ty * tw;
                        for (int32_t tx = tx0; tx <= tx1; ++tx) {
                            const int32_t tidx = roff + tx;
                            if (tile_inf[tidx] != 0) {
                                occluded = false;
                                any_inf_bbox = true;
                                break;
                            }
                            float tmax = tile_max_f32[tidx];
                            if (z_lo_f < tmax) {
                                if (tile_dirty[tidx]) {
                                    tmax = refresh_tile_max_f32_avx2(buf_f32, w, h, tw, tx, ty, tile_max_f32, tile_dirty);
                                }
                                if (z_lo_f < tmax) {
                                    occluded = false;
                                }
                            }
                        }
                        if (any_inf_bbox) break;
                    }
                    if (occluded) continue;
                }
            }

            // Surviving triangle: precompute sv[0..k1] once (eliminates inner-loop double divisions!).
            const double k1_d = static_cast<double>(k1);
            const double k2_d = static_cast<double>(k2);
            const double* sv_arr = (k1 <= 32) ? get_div_row(k1) : sv_buf;
            if (k1 > 32) {
                const __m256d vk1 = _mm256_set1_pd(k1_d);
                __m256d vr = vlane4_d;
                int32_t r = 0;
                for (; r + 4 <= k1 + 1; r += 4) {
                    _mm256_store_pd(sv_buf + r, _mm256_div_pd(vr, vk1));
                    vr = _mm256_add_pd(vr, vfour_d);
                }
                for (; r <= k1; ++r) sv_buf[r] = static_cast<double>(r) / k1_d;
            }
            const double* div_k2 = (k2 <= 32) ? get_div_row(k2) : nullptr;
            const double ax0 = tp.a[0], ay0 = tp.a[1], az0 = tp.a[2];
            const double abx = tp.ab[0], aby = tp.ab[1], abz = tp.ab[2];
            const double cx0 = tp.c[0], cy0 = tp.c[1], cz0 = tp.c[2];
            const __m256d vax0 = _mm256_set1_pd(ax0), vay0 = _mm256_set1_pd(ay0), vaz0 = _mm256_set1_pd(az0);
            const __m256d vabx = _mm256_set1_pd(abx), vaby = _mm256_set1_pd(aby), vabz = _mm256_set1_pd(abz);

            auto commit4_avx2 = [&](int32_t r0, __m256d vomt, __m256d vctx, __m256d vcty, __m256d vctz) {
                const __m256d vsv = _mm256_loadu_pd(sv_arr + r0);
                const __m256d vpx = _mm256_add_pd(_mm256_mul_pd(_mm256_add_pd(_mm256_mul_pd(vabx, vsv), vax0), vomt), vctx);
                const __m256d vpy = _mm256_add_pd(_mm256_mul_pd(_mm256_add_pd(_mm256_mul_pd(vaby, vsv), vay0), vomt), vcty);
                const __m256d vpz = _mm256_add_pd(_mm256_mul_pd(_mm256_add_pd(_mm256_mul_pd(vabz, vsv), vaz0), vomt), vctz);
                const __m256d vrv = dot_axis_avx2(vpx, vpy, vpz, rk, vrvx_d, vrvy_d, vrvz_d);
                const __m256d vuv = dot_axis_avx2(vpx, vpy, vpz, uk, vuvx_d, vuvy_d, vuvz_d);
                const __m256d vdv = dot_axis_avx2(vpx, vpy, vpz, dk, vdvx_d, vdvy_d, vdvz_d);
                const __m256d vfx = _mm256_mul_pd(_mm256_sub_pd(_mm256_mul_pd(vsr_d, vrv), vx0_d), vinv_px_d);
                const __m256d vfy = _mm256_mul_pd(_mm256_sub_pd(_mm256_mul_pd(vsu_d, vuv), vy0_d), vinv_px_d);
                const __m256d vz = _mm256_mul_pd(vneg_sd_d, vdv);
                __m128i vix = _mm256_cvttpd_epi32(vfx);
                __m128i viy = _mm256_cvttpd_epi32(vfy);
                vix = _mm_max_epi32(vzero_128, _mm_min_epi32(vw_max_128, vix));
                viy = _mm_max_epi32(vzero_128, _mm_min_epi32(vh_max_128, viy));
                alignas(16) int32_t ixa[4], iya[4];
                alignas(32) double za4[4];
                _mm_store_si128(reinterpret_cast<__m128i*>(ixa), vix);
                _mm_store_si128(reinterpret_cast<__m128i*>(iya), viy);
                _mm256_store_pd(za4, vz);
                for (int l = 0; l < 4; ++l) {
                    const int32_t ix = ixa[l];
                    const int32_t iy = iya[l];
                    const int64_t flat = static_cast<int64_t>(iy) * w + ix;
                    const double zv = za4[l];
                    const double old_z = buf[flat];
                    if (zv < old_z) {
                        if (hiz_on) {
                            const int32_t tidx = (iy >> 2) * tw + (ix >> 2);
                            if (old_z > 1e300) --tile_inf[tidx];
                            tile_dirty[tidx] = 1;
                            buf_f32[flat] = static_cast<float>(zv);
                        }
                        buf[flat] = zv;
                    }
                }
            };

            const double max_xy = std::max(
                std::max(std::fabs(lo_x), std::fabs(hi_x)),
                std::max(std::fabs(lo_y), std::fabs(hi_y))
            );
            const float xy_tol = static_cast<float>(2e-5 * (max_xy + static_cast<double>(tp.max_abs) * inv_px + 1.0) + 1e-4);
            const float z_tol = static_cast<float>(5e-5 * (static_cast<double>(tp.max_abs) + zabs + 1.0) + 1e-5);
            const int32_t n_base = k1 + 1;
            const bool can_f32 = hiz_on && (sparse_view || !any_inf_bbox) && tp.max_abs >= 0.0f && tp.max_abs < 1e4f &&
                                 (k1 >= 2 || k2 >= 2) && xy_tol < 0.25f && std::isfinite(z_tol) && max_xy < 1e5;

            if (can_f32) {
                const double fx_ab = fx_b - fx_a;
                const double fy_ab = fy_b - fy_a;
                const double z_ab = zb - za;
                const __m256 vz_tol = _mm256_set1_ps(z_tol);
                const __m256 vxy_tol = _mm256_set1_ps(xy_tol);
                const __m256 vx_min_b = _mm256_set1_ps(1.0f - xy_tol);
                const __m256 vx_max_b = _mm256_set1_ps(static_cast<float>(w - 1) + xy_tol);
                const __m256 vy_min_b = _mm256_set1_ps(1.0f - xy_tol);
                const __m256 vy_max_b = _mm256_set1_ps(static_cast<float>(h - 1) + xy_tol);
                const __m128 vz_tol4 = _mm_set1_ps(z_tol);
                const __m128 vxy_tol4 = _mm_set1_ps(xy_tol);
                const __m128 vx_min_b4 = _mm_set1_ps(1.0f - xy_tol);
                const __m128 vx_max_b4 = _mm_set1_ps(static_cast<float>(w - 1) + xy_tol);
                const __m128 vy_min_b4 = _mm_set1_ps(1.0f - xy_tol);
                const __m128 vy_max_b4 = _mm_set1_ps(static_cast<float>(h - 1) + xy_tol);
                const float f_xmin_s = 1.0f - xy_tol;
                const float f_xmax_s = static_cast<float>(w - 1) + xy_tol;
                const float f_ymin_s = 1.0f - xy_tol;
                const float f_ymax_s = static_cast<float>(h - 1) + xy_tol;

                for (int32_t q = 0; q <= k2; ++q) {
                    const double tv = div_k2 ? div_k2[q] : (static_cast<double>(q) / k2_d);
                    const double omt = 1.0 - tv;
                    const double ctx = cx0 * tv, cty = cy0 * tv, ctz = cz0 * tv;
                    if (q == k2) {
                        commit_point(ax0 * omt + ctx, ay0 * omt + cty, az0 * omt + ctz);
                        continue;
                    }
                    const double row_fx0 = omt * fx_a + tv * fx_c;
                    const double row_fy0 = omt * fy_a + tv * fy_c;
                    if (sparse_view) {
                        const double row_fx1 = omt * fx_b + tv * fx_c;
                        const double row_fy1 = omt * fy_b + tv * fy_c;
                        const double rlx = (row_fx0 < row_fx1 ? row_fx0 : row_fx1) - 1e-4;
                        const double rhx = (row_fx0 > row_fx1 ? row_fx0 : row_fx1) + 1e-4;
                        const double rly = (row_fy0 < row_fy1 ? row_fy0 : row_fy1) - 1e-4;
                        const double rhy = (row_fy0 > row_fy1 ? row_fy0 : row_fy1) + 1e-4;
                        const int32_t rbx0 = (rlx <= 0.0) ? 0 : (rlx >= w - 1 ? w - 1 : static_cast<int32_t>(rlx));
                        const int32_t rbx1 = (rhx <= 0.0) ? 0 : (rhx >= w - 1 ? w - 1 : static_cast<int32_t>(rhx) + 1);
                        const int32_t rby0 = (rly <= 0.0) ? 0 : (rly >= h - 1 ? h - 1 : static_cast<int32_t>(rly));
                        const int32_t rby1 = (rhy <= 0.0) ? 0 : (rhy >= h - 1 ? h - 1 : static_cast<int32_t>(rhy) + 1);
                        if (psum_rect(tile_psum, pw, rbx0 >> 2, rby0 >> 2, (rbx1 < w ? rbx1 : w - 1) >> 2, (rby1 < h ? rby1 : h - 1) >> 2) == 0) {
                            continue;
                        }
                    }
                    const float rfx0 = static_cast<float>(row_fx0);
                    const float rfy0 = static_cast<float>(row_fy0);
                    const float rfz0 = static_cast<float>(omt * za + tv * zc);
                    const float dfx = static_cast<float>(omt * fx_ab / k1_d);
                    const float dfy = static_cast<float>(omt * fy_ab / k1_d);
                    const float dfz = static_cast<float>(omt * z_ab / k1_d);

                    int32_t rem = 0;
                    if (n_base >= 8) {
                        const __m256d vomt = _mm256_set1_pd(omt);
                        const __m256d vctx = _mm256_set1_pd(ctx), vcty = _mm256_set1_pd(cty), vctz = _mm256_set1_pd(ctz);
                        __m256 vfx = _mm256_add_ps(_mm256_set1_ps(rfx0), _mm256_mul_ps(vlane8, _mm256_set1_ps(dfx)));
                        __m256 vfy = _mm256_add_ps(_mm256_set1_ps(rfy0), _mm256_mul_ps(vlane8, _mm256_set1_ps(dfy)));
                        __m256 vfz = _mm256_add_ps(_mm256_set1_ps(rfz0), _mm256_mul_ps(vlane8, _mm256_set1_ps(dfz)));
                        const __m256 vdfx8 = _mm256_set1_ps(8.0f * dfx);
                        const __m256 vdfy8 = _mm256_set1_ps(8.0f * dfy);
                        const __m256 vdfz8 = _mm256_set1_ps(8.0f * dfz);
                        for (; rem + 8 <= n_base; rem += 8) {
                            __m256i vix = _mm256_cvttps_epi32(vfx);
                            __m256i viy = _mm256_cvttps_epi32(vfy);
                            vix = _mm256_max_epi32(vzero_i, _mm256_min_epi32(vw_max_i, vix));
                            viy = _mm256_max_epi32(vzero_i, _mm256_min_epi32(vh_max_i, viy));
                            const __m256i vflat = _mm256_add_epi32(_mm256_mullo_epi32(viy, vw_stride_i), vix);
                            const __m256 vbuf = _mm256_i32gather_ps(buf_f32, vflat, 4);

                            const __m256 hit_z = _mm256_cmp_ps(_mm256_sub_ps(vfz, vz_tol), vbuf, _CMP_LE_OQ);
                            const __m256 rx_dist = _mm256_andnot_ps(vsign_f, _mm256_sub_ps(vfx, _mm256_round_ps(vfx, _MM_FROUND_TO_NEAREST_INT | _MM_FROUND_NO_EXC)));
                            const __m256 ry_dist = _mm256_andnot_ps(vsign_f, _mm256_sub_ps(vfy, _mm256_round_ps(vfy, _MM_FROUND_TO_NEAREST_INT | _MM_FROUND_NO_EXC)));
                            const __m256 near_x = _mm256_and_ps(
                                _mm256_and_ps(_mm256_cmp_ps(vfx, vx_min_b, _CMP_GE_OQ), _mm256_cmp_ps(vfx, vx_max_b, _CMP_LE_OQ)),
                                _mm256_cmp_ps(rx_dist, vxy_tol, _CMP_LE_OQ)
                            );
                            const __m256 near_y = _mm256_and_ps(
                                _mm256_and_ps(_mm256_cmp_ps(vfy, vy_min_b, _CMP_GE_OQ), _mm256_cmp_ps(vfy, vy_max_b, _CMP_LE_OQ)),
                                _mm256_cmp_ps(ry_dist, vxy_tol, _CMP_LE_OQ)
                            );
                            uint32_t m = static_cast<uint32_t>(_mm256_movemask_ps(_mm256_or_ps(hit_z, _mm256_or_ps(near_x, near_y))));
                            vfx = _mm256_add_ps(vfx, vdfx8);
                            vfy = _mm256_add_ps(vfy, vdfy8);
                            vfz = _mm256_add_ps(vfz, vdfz8);
                            if (!m) continue;
                            if (__popcnt(m) >= 5) {
                                commit4_avx2(rem, vomt, vctx, vcty, vctz);
                                commit4_avx2(rem + 4, vomt, vctx, vcty, vctz);
                                continue;
                            }
                            while (m) {
                                unsigned long l = 0;
                                _BitScanForward(&l, m);
                                m &= m - 1u;
                                const double sv = sv_arr[rem + static_cast<int32_t>(l)];
                                const double px = (abx * sv + ax0) * omt + ctx;
                                const double py = (aby * sv + ay0) * omt + cty;
                                const double pz = (abz * sv + az0) * omt + ctz;
                                commit_point(px, py, pz);
                            }
                        }
                    }
                    if (rem + 4 <= n_base) {
                        const float f_rem = static_cast<float>(rem);
                        const __m128 vfx4 = _mm_add_ps(_mm_set1_ps(rfx0 + f_rem * dfx), _mm_mul_ps(vlane4, _mm_set1_ps(dfx)));
                        const __m128 vfy4 = _mm_add_ps(_mm_set1_ps(rfy0 + f_rem * dfy), _mm_mul_ps(vlane4, _mm_set1_ps(dfy)));
                        const __m128 vfz4 = _mm_add_ps(_mm_set1_ps(rfz0 + f_rem * dfz), _mm_mul_ps(vlane4, _mm_set1_ps(dfz)));
                        __m128i vix4 = _mm_max_epi32(vzero_128, _mm_min_epi32(vw_max_128, _mm_cvttps_epi32(vfx4)));
                        __m128i viy4 = _mm_max_epi32(vzero_128, _mm_min_epi32(vh_max_128, _mm_cvttps_epi32(vfy4)));
                        alignas(16) int32_t ixa[4], iya[4];
                        _mm_store_si128(reinterpret_cast<__m128i*>(ixa), vix4);
                        _mm_store_si128(reinterpret_cast<__m128i*>(iya), viy4);
                        const __m128 vbuf4 = _mm_setr_ps(
                            buf_f32[static_cast<int64_t>(iya[0]) * w + ixa[0]],
                            buf_f32[static_cast<int64_t>(iya[1]) * w + ixa[1]],
                            buf_f32[static_cast<int64_t>(iya[2]) * w + ixa[2]],
                            buf_f32[static_cast<int64_t>(iya[3]) * w + ixa[3]]
                        );
                        const __m128 hit_z4 = _mm_cmple_ps(_mm_sub_ps(vfz4, vz_tol4), vbuf4);
                        const __m128 rx_d4 = _mm_andnot_ps(vsign_f4, _mm_sub_ps(vfx4, _mm_round_ps(vfx4, _MM_FROUND_TO_NEAREST_INT | _MM_FROUND_NO_EXC)));
                        const __m128 ry_d4 = _mm_andnot_ps(vsign_f4, _mm_sub_ps(vfy4, _mm_round_ps(vfy4, _MM_FROUND_TO_NEAREST_INT | _MM_FROUND_NO_EXC)));
                        const __m128 nx4 = _mm_and_ps(_mm_and_ps(_mm_cmpge_ps(vfx4, vx_min_b4), _mm_cmple_ps(vfx4, vx_max_b4)), _mm_cmple_ps(rx_d4, vxy_tol4));
                        const __m128 ny4 = _mm_and_ps(_mm_and_ps(_mm_cmpge_ps(vfy4, vy_min_b4), _mm_cmple_ps(vfy4, vy_max_b4)), _mm_cmple_ps(ry_d4, vxy_tol4));
                        uint32_t m4 = static_cast<uint32_t>(_mm_movemask_ps(_mm_or_ps(hit_z4, _mm_or_ps(nx4, ny4))));
                        if (m4 == 0xFu) {
                            const __m256d vomt = _mm256_set1_pd(omt);
                            const __m256d vctx = _mm256_set1_pd(ctx), vcty = _mm256_set1_pd(cty), vctz = _mm256_set1_pd(ctz);
                            commit4_avx2(rem, vomt, vctx, vcty, vctz);
                        } else {
                            while (m4) {
                                unsigned long l = 0;
                                _BitScanForward(&l, m4);
                                m4 &= m4 - 1u;
                                const double sv = sv_arr[rem + static_cast<int32_t>(l)];
                                commit_point((abx * sv + ax0) * omt + ctx, (aby * sv + ay0) * omt + cty, (abz * sv + az0) * omt + ctz);
                            }
                        }
                        rem += 4;
                    }
                    for (; rem < n_base; ++rem) {
                        const float f_rem = static_cast<float>(rem);
                        const float sfx = rfx0 + f_rem * dfx;
                        const float sfy = rfy0 + f_rem * dfy;
                        const float sfz = rfz0 + f_rem * dfz;
                        const int32_t ix = clamp_i32(static_cast<int32_t>(sfx), w);
                        const int32_t iy = clamp_i32(static_cast<int32_t>(sfy), h);
                        if (sfz - z_tol <= buf_f32[static_cast<int64_t>(iy) * w + ix] ||
                            (sfx >= f_xmin_s && sfx <= f_xmax_s && std::fabs(sfx - std::nearbyintf(sfx)) <= xy_tol) ||
                            (sfy >= f_ymin_s && sfy <= f_ymax_s && std::fabs(sfy - std::nearbyintf(sfy)) <= xy_tol)) {
                            const double sv = sv_arr[rem];
                            commit_point((abx * sv + ax0) * omt + ctx, (aby * sv + ay0) * omt + cty, (abz * sv + az0) * omt + ctz);
                        }
                    }
                }
            } else {
                for (int32_t q = 0; q <= k2; ++q) {
                    const double tv = div_k2 ? div_k2[q] : (static_cast<double>(q) / k2_d);
                    const double omt = 1.0 - tv;
                    const double ctx = cx0 * tv, cty = cy0 * tv, ctz = cz0 * tv;
                    if (q == k2) {
                        commit_point(ax0 * omt + ctx, ay0 * omt + cty, az0 * omt + ctz);
                        continue;
                    }
                    int32_t rem = 0;
                    if (n_base >= 4) {
                        const __m256d vomt = _mm256_set1_pd(omt);
                        const __m256d vctx = _mm256_set1_pd(ctx), vcty = _mm256_set1_pd(cty), vctz = _mm256_set1_pd(ctz);
                        for (; rem + 4 <= n_base; rem += 4) {
                            commit4_avx2(rem, vomt, vctx, vcty, vctz);
                        }
                    }
                    for (; rem < n_base; ++rem) {
                        const double sv = sv_arr[rem];
                        const double px = (abx * sv + ax0) * omt + ctx;
                        const double py = (aby * sv + ay0) * omt + cty;
                        const double pz = (abz * sv + az0) * omt + ctz;
                        commit_point(px, py, pz);
                    }
                }
            }
        }
    }

    std::free(ax_proj_buf);
    std::free(buf_f32);
    std::free(tile_max_f32);
    std::free(tile_dirty);
    std::free(tile_inf);
    std::free(tile_psum);
    std::free(tri_zmin);
    std::free(active_tris);
    std::free(sorted_tris);
    std::free(prep);
}

}  // namespace dsff_trim

#endif
