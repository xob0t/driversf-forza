#include "accel.h"
#include "body_sky_internal.h"

#include <algorithm>
#include <cmath>
#include <limits>

#if defined(__SSE2__) || defined(_M_X64) || (defined(_M_IX86_FP) && _M_IX86_FP >= 2) || defined(__wasm_simd128__)
#include <emmintrin.h>
#define DSFF_VIS_HAS_SSE2 1
#else
#define DSFF_VIS_HAS_SSE2 0
#endif

#if defined(_MSC_VER) && defined(_M_X64)
namespace dsff_vis {
int32_t visible_triangles_eye_avx2(
    const double* rx,
    const double* ry,
    const double* rz,
    const uint8_t* glass,
    int64_t n_tris,
    int32_t resolution,
    double near_plane,
    double tiny_slack,
    uint8_t* seen
);

int32_t visible_triangles_eyes_avx2(
    const double* pts,
    const uint8_t* glass,
    int64_t n_tris,
    const double* eyes,
    int32_t n_eyes,
    int32_t resolution,
    double near_plane,
    double near_sq,
    double tiny_slack,
    uint8_t* seen
);
}  // namespace dsff_vis
#endif

DSFF_API int32_t dsff_accel_abi_version(void) {
    return DSFF_ACCEL_ABI_VERSION;
}

DSFF_API void dsff_accel_free(void* ptr) {
    std::free(ptr);
}

// Exact bit-for-bit implementation of cockpit.visibility._raster:
DSFF_API void dsff_visibility_raster(
    const double* parts,
    const int64_t* owner,
    int64_t n_parts,
    int32_t resolution,
    double* depth,
    int64_t* ids,
    uint8_t* covered,
    uint8_t* bbox_out
) {
    const double res_d = static_cast<double>(resolution);
    for (int64_t n = 0; n < n_parts; ++n) {
        const double* p = parts + n * 9;
        const double px = p[0], py = p[1], pw = p[2];
        const double qx = p[3], qy = p[4], qw = p[5];
        const double rx = p[6], ry = p[7], rw = p[8];

        if (!(std::isfinite(px) && std::isfinite(py) && std::isfinite(qx) && std::isfinite(qy) &&
              std::isfinite(rx) && std::isfinite(ry))) {
            bbox_out[n] = 0;
            continue;
        }

        const double min_x = std::min(std::min(px, qx), rx);
        const double max_x = std::max(std::max(px, qx), rx);
        const double min_y = std::min(std::min(py, qy), ry);
        const double max_y = std::max(std::max(py, qy), ry);

        const double x0_d = std::max(std::trunc(min_x), 0.0);
        const double x1_d = std::min(std::trunc(max_x) + 1.0, res_d);
        const double y0_d = std::max(std::trunc(min_y), 0.0);
        const double y1_d = std::min(std::trunc(max_y) + 1.0, res_d);

        if (!(x0_d < x1_d && y0_d < y1_d)) {
            bbox_out[n] = 0;
            continue;
        }
        bbox_out[n] = 1;
        const double area = (qx - px) * (ry - py) - (qy - py) * (rx - px);
        if (std::fabs(area) < 1e-12) {
            continue;
        }

        const int32_t x0 = static_cast<int32_t>(x0_d);
        const int32_t x1 = static_cast<int32_t>(x1_d);
        const int32_t y0 = static_cast<int32_t>(y0_d);
        const int32_t y1 = static_cast<int32_t>(y1_d);
        const int64_t own = ids ? owner[n] : 0;
        uint8_t cov = 0;

        for (int32_t y = y0; y < y1; ++y) {
            const double yc = static_cast<double>(y) + 0.5;
            const double ry_yc = ry - yc;
            const double qy_yc = qy - yc;
            const double py_yc = py - yc;
            const int64_t row_base = static_cast<int64_t>(y) * resolution;
            for (int32_t x = x0; x < x1; ++x) {
                const double xc = static_cast<double>(x) + 0.5;
                const double qx_xc = qx - xc;
                const double rx_xc = rx - xc;
                const double px_xc = px - xc;
                const double w0 = (qx_xc * ry_yc - qy_yc * rx_xc) / area;
                if (!(w0 >= 0.0)) continue;
                const double w1 = (rx_xc * py_yc - ry_yc * px_xc) / area;
                if (!(w1 >= 0.0)) continue;
                const double w2 = (1.0 - w0) - w1;
                if (!(w2 >= 0.0)) continue;
                cov = 1;
                const double w = (w0 * pw + w1 * qw) + w2 * rw;
                if (w > 0.0) {
                    const int64_t k = row_base + x;
                    if (w > depth[k]) {
                        depth[k] = w;
                        if (ids) ids[k] = own;
                    }
                }
            }
        }
        if (cov) {
            covered[n] = 1;
        }
    }
}

namespace {

inline float vis_f32_lo(double v) {
    float f = static_cast<float>(v);
    if (!std::isfinite(f)) return f;
    if (std::fabs(f) < 1e-30f) return -1e-30f;
    uint32_t u = 0;
    std::memcpy(&u, &f, 4);
    u = (u & 0x80000000u) ? (u + 2u) : (u - 2u);
    std::memcpy(&f, &u, 4);
    return f;
}

inline float vis_f32_hi(double v) {
    float f = static_cast<float>(v);
    if (!std::isfinite(f)) return f;
    if (std::fabs(f) < 1e-30f) return 1e-30f;
    uint32_t u = 0;
    std::memcpy(&u, &f, 4);
    u = (u & 0x80000000u) ? (u - 2u) : (u + 2u);
    std::memcpy(&f, &u, 4);
    return f;
}

inline uint32_t f32_bits(float v) {
    uint32_t u = 0;
    std::memcpy(&u, &v, 4);
    return u;
}

struct FaceEntry {
    int32_t tri_idx;
    uint16_t bin;
    uint16_t clipped;
};

inline uint16_t depth_bin(double z_min, double near_plane, uint32_t near_bits) {
    const float fz = static_cast<float>(z_min > near_plane ? z_min : near_plane);
    const uint32_t u = f32_bits(fz);
    if (u <= near_bits) return 0;
    const uint32_t b = (u - near_bits) >> 18;
    return static_cast<uint16_t>(b < 255u ? b : 255u);
}

inline float refresh_tile_min_4x4_sse2(
    const double* depth,
    int32_t resolution,
    int32_t tx,
    int32_t ty,
    int32_t tx_cnt,
    float* tile_min_f32,
    uint8_t* tile_dirty
) {
    const int32_t tidx = ty * tx_cnt + tx;
    const int32_t x0 = tx << 2;
    const int32_t y0 = ty << 2;
    double mn = std::numeric_limits<double>::infinity();
#if DSFF_VIS_HAS_SSE2
    if (x0 + 4 <= resolution && y0 + 4 <= resolution) {
        const double* r0 = depth + static_cast<int64_t>(y0) * resolution + x0;
        const double* r1 = r0 + resolution;
        const double* r2 = r1 + resolution;
        const double* r3 = r2 + resolution;
        __m128d m = _mm_min_pd(_mm_loadu_pd(r0), _mm_loadu_pd(r0 + 2));
        m = _mm_min_pd(m, _mm_min_pd(_mm_loadu_pd(r1), _mm_loadu_pd(r1 + 2)));
        m = _mm_min_pd(m, _mm_min_pd(_mm_loadu_pd(r2), _mm_loadu_pd(r2 + 2)));
        m = _mm_min_pd(m, _mm_min_pd(_mm_loadu_pd(r3), _mm_loadu_pd(r3 + 2)));
        mn = _mm_cvtsd_f64(_mm_min_sd(m, _mm_unpackhi_pd(m, m)));
    } else
#endif
    {
        const int32_t x1 = (x0 + 4 < resolution) ? (x0 + 4) : resolution;
        const int32_t y1 = (y0 + 4 < resolution) ? (y0 + 4) : resolution;
        for (int32_t y = y0; y < y1; ++y) {
            const double* row = depth + static_cast<int64_t>(y) * resolution;
            for (int32_t x = x0; x < x1; ++x) {
                if (row[x] < mn) mn = row[x];
            }
        }
    }
    const float fmn = vis_f32_lo(mn);
    tile_min_f32[tidx] = fmn;
    tile_dirty[tidx] = 0;
    return fmn;
}

inline bool tile_hiz_occluded_4x4_sse2(
    int32_t x0,
    int32_t x1,
    int32_t y0,
    int32_t y1,
    float fw_max_hi,
    float fw_hi,
    bool skip_slack,
    float f_slack_guard,
    int32_t resolution,
    int32_t tx_cnt,
    const double* depth,
    float* tile_min_f32,
    uint8_t* tile_dirty,
    const uint8_t* tile_zeros
) {
    const int32_t tx0 = x0 >> 2;
    const int32_t tx1 = (x1 - 1) >> 2;
    const int32_t ty0 = y0 >> 2;
    const int32_t ty1 = (y1 - 1) >> 2;
    if ((tx1 - tx0 + 1) * (ty1 - ty0 + 1) > 256) return false;
    for (int32_t ty = ty0; ty <= ty1; ++ty) {
        const int32_t roff = ty * tx_cnt;
        for (int32_t tx = tx0; tx <= tx1; ++tx) {
            const int32_t tidx = roff + tx;
            if (tile_zeros[tidx] != 0) return false;
            float tmin = tile_min_f32[tidx];
            bool rej = skip_slack
                ? (fw_max_hi < tmin)
                : ((fw_max_hi < tmin) && (fw_hi < tmin * f_slack_guard));
            if (!rej) {
                if (tile_dirty[tidx]) {
                    tmin = refresh_tile_min_4x4_sse2(depth, resolution, tx, ty, tx_cnt, tile_min_f32, tile_dirty);
                    rej = skip_slack
                        ? (fw_max_hi < tmin)
                        : ((fw_max_hi < tmin) && (fw_hi < tmin * f_slack_guard));
                }
                if (!rej) return false;
            }
        }
    }
    return true;
}

inline void raster_one_sse2(
    const double p[3][3],
    int32_t tri_idx,
    bool unclipped,
    bool already_seen,
    bool hiz_checked,
    int32_t resolution,
    double res_d,
    double slack_mul,
    float f_slack_guard,
    int32_t tx_cnt,
    double* depth,
    int32_t* ids,
    float* tile_min_f32,
    uint8_t* tile_dirty,
    uint8_t* tile_zeros,
    uint8_t& hit_slot,
    int32_t& last_k_slot,
    double& last_w_slot
) {
    const double px = p[0][0], py = p[0][1], pw = p[0][2];
    const double qx = p[1][0], qy = p[1][1], qw = p[1][2];
    const double r_x = p[2][0], r_y = p[2][1], r_w = p[2][2];

    const double min_x = std::min(std::min(px, qx), r_x);
    const double max_x = std::max(std::max(px, qx), r_x);
    if (!(max_x > -1.0 && min_x < res_d)) return;
    const double min_y = std::min(std::min(py, qy), r_y);
    const double max_y = std::max(std::max(py, qy), r_y);
    if (!(max_y > -1.0 && min_y < res_d)) return;

    const int32_t x0 = (min_x <= 0.0) ? 0 : static_cast<int32_t>(min_x);
    const int32_t x1 = (max_x >= res_d - 1.0) ? resolution : (max_x < 0.0 ? 1 : (static_cast<int32_t>(max_x) + 1));
    const int32_t y0 = (min_y <= 0.0) ? 0 : static_cast<int32_t>(min_y);
    const int32_t y1 = (max_y >= res_d - 1.0) ? resolution : (max_y < 0.0 ? 1 : (static_cast<int32_t>(max_y) + 1));
    if (!(x0 < x1 && y0 < y1)) return;

    const double w_max = std::max(std::max(pw, qw), r_w);
    const double w_max_pad = w_max * (1.0 + 1e-12);

    bool skip_cov_always = already_seen;
    if (!already_seen) {
        const double cx_raw = (px + qx + r_x) / 3.0;
        const double cy_raw = (py + qy + r_y) / 3.0;
        if (cx_raw > -1.0 && cx_raw < res_d && cy_raw > -1.0 && cy_raw < res_d) {
            const int32_t ck = static_cast<int32_t>(cy_raw) * resolution + static_cast<int32_t>(cx_raw);
            last_k_slot = ck;
            last_w_slot = w_max;
            if (unclipped && w_max < depth[ck] * slack_mul) {
                skip_cov_always = true;
            }
        } else if (unclipped) {
            skip_cov_always = true;
        }
    }

    if (!hiz_checked && (skip_cov_always || unclipped)) {
        const float fw_max_hi = vis_f32_hi(w_max_pad);
        const float fw_hi = vis_f32_hi(w_max);
        if (tile_hiz_occluded_4x4_sse2(
                x0, x1, y0, y1, fw_max_hi, fw_hi, skip_cov_always, f_slack_guard,
                resolution, tx_cnt, depth, tile_min_f32, tile_dirty, tile_zeros
            )) {
            return;
        }
    }

    if (x1 - x0 == 1 && y1 - y0 == 1) {
        const int64_t k = static_cast<int64_t>(y0) * resolution + x0;
        if (skip_cov_always && w_max_pad < depth[k]) return;
        const double area = (qx - px) * (r_y - py) - (qy - py) * (r_x - px);
        if (std::fabs(area) < 1e-12) return;
        const bool pos_area = area > 0.0;
        const double area_lim = area * (1.0 + 1e-12);
        const double xc = static_cast<double>(x0) + 0.5;
        const double yc = static_cast<double>(y0) + 0.5;
        const double qx_xc = qx - xc;
        const double rx_xc = r_x - xc;
        const double ry_yc = r_y - yc;
        const double qy_yc = qy - yc;
        const double e0 = qx_xc * ry_yc - qy_yc * rx_xc;
        if (pos_area ? !(e0 >= 0.0) : !(e0 <= 0.0)) return;
        const double e1 = rx_xc * (py - yc) - ry_yc * (px - xc);
        if (pos_area ? !(e1 >= 0.0) : !(e1 <= 0.0)) return;
        if (pos_area ? (e0 + e1 > area_lim) : (e0 + e1 < area_lim)) return;
        const double w0 = e0 / area;
        const double w1 = e1 / area;
        const double w2 = (1.0 - w0) - w1;
        if (!(w2 >= 0.0)) return;
        hit_slot = 1;
        const double w = (w0 * pw + w1 * qw) + w2 * r_w;
        const double dk = depth[k];
        if (w > dk || (w == dk && tri_idx < ids[k])) {
            const int32_t tidx = (y0 >> 2) * tx_cnt + (x0 >> 2);
            if (dk == 0.0) --tile_zeros[tidx];
            depth[k] = w;
            ids[k] = tri_idx;
            tile_dirty[tidx] = 1;
        }
        return;
    }

    const double area = (qx - px) * (r_y - py) - (qy - py) * (r_x - px);
    if (std::fabs(area) < 1e-12) return;

    const bool pos_area = area > 0.0;
    const double area_lim = area * (1.0 + 1e-12);
    const double a0 = qy - r_y;
    const double a1 = r_y - py;
    const double a2 = py - qy;

    const bool use_scan = (x1 - x0 >= 8 && y1 - y0 >= 2);
    double sgn = 0.0, sa0 = 0.0, sa1 = 0.0, sa2 = 0.0;
    double inv_a0 = 0.0, inv_a1 = 0.0, inv_a2 = 0.0, edge_eps = 0.0;
    if (use_scan) {
        sgn = pos_area ? 1.0 : -1.0;
        sa0 = sgn * a0;
        sa1 = sgn * a1;
        sa2 = sgn * a2;
        inv_a0 = std::fabs(sa0) > 1e-12 ? 1.0 / a0 : 0.0;
        inv_a1 = std::fabs(sa1) > 1e-12 ? 1.0 / a1 : 0.0;
        inv_a2 = std::fabs(sa2) > 1e-12 ? 1.0 / a2 : 0.0;
        edge_eps = 1e-9 * std::fabs(area);
    }

#if DSFF_VIS_HAS_SSE2
    const bool use_sse2 = (x1 - x0 >= 2);
    double dw_de0 = 0.0, dw_de1 = 0.0, dw_dx = 0.0;
    bool use_w_interp = false;
    if (use_sse2) {
        const double inv_area = 1.0 / area;
        dw_de0 = (pw - r_w) * inv_area;
        dw_de1 = (qw - r_w) * inv_area;
        dw_dx = dw_de0 * a0 + dw_de1 * a1;
        use_w_interp = std::isfinite(dw_dx) && (std::fabs(dw_dx) * 256.0 < 1e3 * (w_max + 1.0));
    }
    const double w_tol = 1e-7 * (w_max + 1.0);
    const __m128d vpx = _mm_set1_pd(px);
    const __m128d vqx = _mm_set1_pd(qx);
    const __m128d vrx = _mm_set1_pd(r_x);
    const __m128d vpw = _mm_set1_pd(pw);
    const __m128d vqw = _mm_set1_pd(qw);
    const __m128d vrw = _mm_set1_pd(r_w);
    const __m128d varea = _mm_set1_pd(area);
    const __m128d varea_lim = _mm_set1_pd(area_lim);
    const __m128d vw_max_pad = _mm_set1_pd(w_max_pad);
    const __m128d vzero = _mm_setzero_pd();
    const __m128d vone = _mm_set1_pd(1.0);
    const __m128d vstep = _mm_set_pd(1.5, 0.5);
    const __m128d vdw_step2 = _mm_set1_pd(2.0 * dw_dx);
    const __m128d vdw_lane = _mm_set_pd(dw_dx, 0.0);
#endif
    uint8_t cov = 0;

    for (int32_t y = y0; y < y1; ++y) {
        const double yc = static_cast<double>(y) + 0.5;
        const double ry_yc = r_y - yc;
        const double qy_yc = qy - yc;
        const double py_yc = py - yc;
        int32_t xl = x0;
        int32_t xh = x1;
        if (use_scan) {
            const double b0 = qx * ry_yc - qy_yc * r_x;
            const double b1 = r_x * py_yc - ry_yc * px;
            const double b2 = area - b0 - b1;
            double f_lo = static_cast<double>(xl);
            double f_hi = static_cast<double>(xh);
            if (inv_a0 != 0.0) {
                const double cut = -b0 * inv_a0;
                if (sa0 > 0.0) {
                    if (cut - 2.0 > f_lo) f_lo = cut - 2.0;
                } else {
                    if (cut + 2.0 < f_hi) f_hi = cut + 2.0;
                }
            } else if (sgn * b0 < -edge_eps) {
                continue;
            }
            if (inv_a1 != 0.0) {
                const double cut = -b1 * inv_a1;
                if (sa1 > 0.0) {
                    if (cut - 2.0 > f_lo) f_lo = cut - 2.0;
                } else {
                    if (cut + 2.0 < f_hi) f_hi = cut + 2.0;
                }
            } else if (sgn * b1 < -edge_eps) {
                continue;
            }
            if (inv_a2 != 0.0) {
                const double cut = -b2 * inv_a2;
                if (sa2 > 0.0) {
                    if (cut - 2.0 > f_lo) f_lo = cut - 2.0;
                } else {
                    if (cut + 2.0 < f_hi) f_hi = cut + 2.0;
                }
            } else if (sgn * b2 < -edge_eps) {
                continue;
            }
            if (!(f_lo < f_hi)) continue;
            xl = static_cast<int32_t>(f_lo);
            xh = static_cast<int32_t>(f_hi) + 1;
            if (xl < x0) xl = x0;
            if (xh > x1) xh = x1;
            if (xl >= xh) continue;
        }
        const int64_t row_base = static_cast<int64_t>(y) * resolution;
        double* drow = depth + row_base;
        int32_t* irow = ids + row_base;
        const int64_t t_row_off = static_cast<int64_t>(y >> 2) * tx_cnt;
        uint8_t* dirty_row = tile_dirty + t_row_off;
        uint8_t* zeros_row = tile_zeros + t_row_off;
        int32_t x = xl;

#if DSFF_VIS_HAS_SSE2
        if (xh - xl >= 2) {
            const __m128d vry_yc = _mm_set1_pd(ry_yc);
            const __m128d vqy_yc = _mm_set1_pd(qy_yc);
            const __m128d vpy_yc = _mm_set1_pd(py_yc);
            __m128d vw_hi = vw_max_pad;
            if (use_w_interp) {
                const double xc0 = static_cast<double>(xl) + 0.5;
                const double e0_0 = (qx - xc0) * ry_yc - qy_yc * (r_x - xc0);
                const double e1_0 = (r_x - xc0) * py_yc - ry_yc * (px - xc0);
                const double w0_hi = r_w + (e0_0 * dw_de0 + e1_0 * dw_de1) + w_tol;
                vw_hi = _mm_add_pd(_mm_set1_pd(w0_hi), vdw_lane);
            }
            for (; x + 2 <= xh; x += 2) {
                const bool skip_cov = (cov != 0) || skip_cov_always;
                const __m128d vd = _mm_loadu_pd(drow + x);
                int dmask = 3;
                if (skip_cov) {
                    const __m128d vcmp_w = use_w_interp ? vw_hi : vw_max_pad;
                    dmask = _mm_movemask_pd(_mm_cmple_pd(vd, vcmp_w));
                    if (!dmask) {
                        if (use_w_interp) vw_hi = _mm_add_pd(vw_hi, vdw_step2);
                        continue;
                    }
                }
                if (use_w_interp) vw_hi = _mm_add_pd(vw_hi, vdw_step2);

                const __m128d vxc = _mm_add_pd(_mm_set1_pd(static_cast<double>(x)), vstep);
                const __m128d qx_xc = _mm_sub_pd(vqx, vxc);
                const __m128d rx_xc = _mm_sub_pd(vrx, vxc);
                const __m128d e0 = _mm_sub_pd(_mm_mul_pd(qx_xc, vry_yc), _mm_mul_pd(vqy_yc, rx_xc));
                int m = dmask & _mm_movemask_pd(pos_area ? _mm_cmpge_pd(e0, vzero) : _mm_cmple_pd(e0, vzero));
                if (!m) continue;
                const __m128d px_xc = _mm_sub_pd(vpx, vxc);
                const __m128d e1 = _mm_sub_pd(_mm_mul_pd(rx_xc, vpy_yc), _mm_mul_pd(vry_yc, px_xc));
                m &= _mm_movemask_pd(pos_area ? _mm_cmpge_pd(e1, vzero) : _mm_cmple_pd(e1, vzero));
                if (!m) continue;
                const __m128d e01 = _mm_add_pd(e0, e1);
                m &= _mm_movemask_pd(pos_area ? _mm_cmple_pd(e01, varea_lim) : _mm_cmpge_pd(e01, varea_lim));
                if (!m) continue;
                const __m128d w0 = _mm_div_pd(e0, varea);
                const __m128d w1 = _mm_div_pd(e1, varea);
                const __m128d w2 = _mm_sub_pd(_mm_sub_pd(vone, w0), w1);
                m &= _mm_movemask_pd(_mm_cmpge_pd(w2, vzero));
                if (!m) continue;
                cov = 1;
                const __m128d w = _mm_add_pd(
                    _mm_add_pd(_mm_mul_pd(w0, vpw), _mm_mul_pd(w1, vqw)),
                    _mm_mul_pd(w2, vrw)
                );
                const int win = m & _mm_movemask_pd(_mm_cmpge_pd(w, vd));
                if (win) {
                    alignas(16) double wv[2];
                    _mm_store_pd(wv, w);
                    for (int l = 0; l < 2; ++l) {
                        if (win & (1 << l)) {
                            const int32_t xl_i = x + l;
                            const double dk = drow[xl_i];
                            if (wv[l] > dk || (wv[l] == dk && tri_idx < irow[xl_i])) {
                                const int32_t tx = xl_i >> 2;
                                if (dk == 0.0) --zeros_row[tx];
                                drow[xl_i] = wv[l];
                                irow[xl_i] = tri_idx;
                                dirty_row[tx] = 1;
                            }
                        }
                    }
                }
            }
        }
#endif
        for (; x < xh; ++x) {
            if ((cov || skip_cov_always) && w_max_pad < drow[x]) continue;
            const double xc = static_cast<double>(x) + 0.5;
            const double qx_xc = qx - xc;
            const double rx_xc = r_x - xc;
            const double e0 = qx_xc * ry_yc - qy_yc * rx_xc;
            if (pos_area ? !(e0 >= 0.0) : !(e0 <= 0.0)) continue;
            const double px_xc = px - xc;
            const double e1 = rx_xc * py_yc - ry_yc * px_xc;
            if (pos_area ? !(e1 >= 0.0) : !(e1 <= 0.0)) continue;
            if (pos_area ? (e0 + e1 > area_lim) : (e0 + e1 < area_lim)) continue;
            const double w0 = e0 / area;
            const double w1 = e1 / area;
            const double w2 = (1.0 - w0) - w1;
            if (!(w2 >= 0.0)) continue;
            cov = 1;
            const double w = (w0 * pw + w1 * qw) + w2 * r_w;
            const double dk = drow[x];
            if (w > dk || (w == dk && tri_idx < irow[x])) {
                const int32_t tx = x >> 2;
                if (dk == 0.0) --zeros_row[tx];
                drow[x] = w;
                irow[x] = tri_idx;
                dirty_row[tx] = 1;
            }
        }
    }
    if (cov) hit_slot = 1;
}

inline int32_t run_eye_6faces_sse2(
    const double* rx,
    const double* ry,
    const double* rz,
    const int32_t* tri_map,
    const uint8_t* glass,
    int64_t n_active,
    int32_t resolution,
    double near_plane,
    double tiny_slack,
    uint8_t* seen,
    double* depth,
    int32_t* ids,
    float* tile_min_f32,
    uint8_t* tile_dirty,
    uint8_t* tile_zeros,
    const uint8_t* tile_zeros_init,
    PodBuf<FaceEntry> face_tris[6],
    PodBuf<FaceEntry>& sorted_tris,
    PodBuf<uint8_t>& hit_f,
    PodBuf<int32_t>& last_k_f,
    PodBuf<double>& last_w_f
) {
    const int64_t npix = static_cast<int64_t>(resolution) * resolution;
    const int32_t tx_cnt = (resolution + 3) >> 2;
    const int32_t ty_cnt = (resolution + 3) >> 2;
    const int32_t n_tiles = tx_cnt * ty_cnt;
    const double half = static_cast<double>(resolution) * 0.5;
    const float f_half = static_cast<float>(half);
    const double res_d = static_cast<double>(resolution);
    const float f_res = static_cast<float>(resolution);
    const double frust_mul = 1.0 + 2.0 / half;
    const double slack_mul = 1.0 - tiny_slack;
    const float f_slack_guard = vis_f32_lo(slack_mul * (1.0 - 1e-12));
    const bool can_kill = (slack_mul > 1e-3 && n_tiles <= 16384);
    const float inv_slack_kill = can_kill ? (1.0f / static_cast<float>(slack_mul * (1.0 - 1e-3))) : 0.0f;
    const uint32_t near_bits = f32_bits(static_cast<float>(near_plane > 1e-30 ? near_plane : 1e-30));
    constexpr int faces[6][2] = {{0, 1}, {0, -1}, {1, 1}, {1, -1}, {2, 1}, {2, -1}};
    const double* coords[3] = {rx, ry, rz};
    float unseen_tile_wmin_buf[4096];
    float unseen_tile_wkill_buf[4096];
    float* unseen_tile_wmin = (n_tiles <= 4096)
        ? unseen_tile_wmin_buf
        : (can_kill ? static_cast<float*>(std::malloc(static_cast<size_t>(n_tiles) * sizeof(float))) : nullptr);
    float* unseen_tile_wkill = (n_tiles <= 4096)
        ? unseen_tile_wkill_buf
        : (can_kill ? static_cast<float*>(std::malloc(static_cast<size_t>(n_tiles) * sizeof(float))) : nullptr);
    const bool use_unseen_tiles_avail = can_kill && unseen_tile_wmin && unseen_tile_wkill;

    for (int f = 0; f < 6; ++f) {
        face_tris[f].len = 0;
        if (!face_tris[f].reserve(n_active / 2 + 64)) return -1;
    }

    int64_t unseen_cnt[6] = {0, 0, 0, 0, 0, 0};
    double unseen_zmax[6] = {0.0, 0.0, 0.0, 0.0, 0.0, 0.0};

    for (int64_t i = 0; i < n_active; ++i) {
        if (!tri_map && glass[i]) continue;
        const int64_t o = i * 3;
        const double x0 = rx[o + 0], x1 = rx[o + 1], x2 = rx[o + 2];
        const double y0 = ry[o + 0], y1 = ry[o + 1], y2 = ry[o + 2];
        const double z0 = rz[o + 0], z1 = rz[o + 1], z2 = rz[o + 2];
        const int32_t ci = static_cast<int32_t>(i);
        const int32_t orig_t = tri_map ? tri_map[ci] : ci;
        const uint16_t bin_base = seen[orig_t] ? 0u : 256u;

        auto test_face = [&](int f, double a0, double a1, double a2,
                             double amin, double amax,
                             double u0, double u1, double u2,
                             double v0, double v1, double v2) -> bool {
            if (amax < near_plane) return true;
            uint16_t clipped = 1;
            if (amin >= near_plane) {
                clipped = 0;
                const double zm0 = a0 * frust_mul, zm1 = a1 * frust_mul, zm2 = a2 * frust_mul;
                if ((u0 < -zm0 && u1 < -zm1 && u2 < -zm2) ||
                    (u0 > zm0 && u1 > zm1 && u2 > zm2) ||
                    (v0 < -zm0 && v1 < -zm1 && v2 < -zm2) ||
                    (v0 > zm0 && v1 > zm1 && v2 > zm2)) {
                    return true;
                }
            }
            if (bin_base != 0u) {
                ++unseen_cnt[f];
                if (amax > unseen_zmax[f]) unseen_zmax[f] = amax;
            }
            return face_tris[f].push({ci, static_cast<uint16_t>(bin_base + depth_bin(amin, near_plane, near_bits)), clipped});
        };

        const double xmin = std::min(std::min(x0, x1), x2), xmax = std::max(std::max(x0, x1), x2);
        const double ymin = std::min(std::min(y0, y1), y2), ymax = std::max(std::max(y0, y1), y2);
        const double zmin = std::min(std::min(z0, z1), z2), zmax = std::max(std::max(z0, z1), z2);

        if (!test_face(0, x0, x1, x2, xmin, xmax, y0, y1, y2, z0, z1, z2)) return -1;
        if (!test_face(1, -x0, -x1, -x2, -xmax, -xmin, y0, y1, y2, z0, z1, z2)) return -1;
        if (!test_face(2, y0, y1, y2, ymin, ymax, x0, x1, x2, z0, z1, z2)) return -1;
        if (!test_face(3, -y0, -y1, -y2, -ymax, -ymin, x0, x1, x2, z0, z1, z2)) return -1;
        if (!test_face(4, z0, z1, z2, zmin, zmax, x0, x1, x2, y0, y1, y2)) return -1;
        if (!test_face(5, -z0, -z1, -z2, -zmax, -zmin, x0, x1, x2, y0, y1, y2)) return -1;
    }

#if DSFF_VIS_HAS_SSE2
    const __m128 vfhalf = _mm_set1_ps(f_half);
    const __m128 vfone = _mm_set1_ps(1.0f);
#endif

    for (int f = 0; f < 6; ++f) {
        const int64_t nf = face_tris[f].len;
        if (nf == 0 || unseen_cnt[f] == 0) continue;
        const double face_unseen_zmax = unseen_zmax[f] * (1.0 + 1e-9) + 1e-9;
        if (!sorted_tris.reserve(nf) || !hit_f.reserve(nf) || !last_k_f.reserve(nf) || !last_w_f.reserve(nf)) return -1;

        int64_t counts[512];
        std::memset(counts, 0, sizeof(counts));
        const FaceEntry* fe = face_tris[f].data;
        for (int64_t i = 0; i < nf; ++i) counts[fe[i].bin]++;
        int64_t sum = 0;
        for (int b = 0; b < 512; ++b) {
            const int64_t c = counts[b];
            counts[b] = sum;
            sum += c;
        }
        const int64_t unseen_start = counts[256];
        FaceEntry* fdata = sorted_tris.data;
        for (int64_t i = 0; i < nf; ++i) {
            fdata[counts[fe[i].bin]++] = fe[i];
        }

        const int axis = faces[f][0];
        const int sign = faces[f][1];
        const int u_axis = (axis == 0) ? 1 : 0;
        const int v_axis = (axis == 2) ? 1 : 2;
        const double* u_all = coords[u_axis];
        const double* v_all = coords[v_axis];
        const double* a_all = coords[axis];

        bool use_unseen_mask = false;
        int32_t alive_tiles = 0;
        const int32_t cx_cnt = (tx_cnt + 3) >> 2;
        const int32_t cy_cnt = (ty_cnt + 3) >> 2;
        const int32_t n_c16 = cx_cnt * cy_cnt;
        uint8_t c16_alive[256];
        float c16_wmin[256];
        if (use_unseen_tiles_avail && unseen_start > 0 && (nf - unseen_start) * 2 <= nf && n_c16 <= 256) {
            use_unseen_mask = true;
            const float inf_f = std::numeric_limits<float>::infinity();
            for (int32_t t = 0; t < n_tiles; ++t) {
                unseen_tile_wmin[t] = inf_f;
                unseen_tile_wkill[t] = 0.0f;
            }
            std::memset(c16_alive, 0, static_cast<size_t>(n_c16));
            for (int32_t c = 0; c < n_c16; ++c) c16_wmin[c] = inf_f;
            auto stamp_bbox = [&](int32_t fx0, int32_t fx1, int32_t fy0, int32_t fy1, float fw_lo, float fw_kill) -> bool {
                const int32_t tx0 = fx0 >> 2;
                const int32_t tx1 = (fx1 - 1) >> 2;
                const int32_t ty0 = fy0 >> 2;
                const int32_t ty1 = (fy1 - 1) >> 2;
                if ((tx1 - tx0 + 1) * (ty1 - ty0 + 1) > 1024) return false;
                for (int32_t ty = ty0; ty <= ty1; ++ty) {
                    const int32_t roff = ty * tx_cnt;
                    const int32_t croff = (ty >> 2) * cx_cnt;
                    for (int32_t tx = tx0; tx <= tx1; ++tx) {
                        const int32_t tidx = roff + tx;
                        const int32_t cidx = croff + (tx >> 2);
                        if (unseen_tile_wkill[tidx] == 0.0f) {
                            ++alive_tiles;
                            ++c16_alive[cidx];
                        }
                        if (fw_lo < unseen_tile_wmin[tidx]) unseen_tile_wmin[tidx] = fw_lo;
                        if (fw_lo < c16_wmin[cidx]) c16_wmin[cidx] = fw_lo;
                        if (fw_kill > unseen_tile_wkill[tidx]) unseen_tile_wkill[tidx] = fw_kill;
                    }
                }
                return true;
            };
            for (int64_t i = unseen_start; i < nf; ++i) {
                const int32_t ci = fdata[i].tri_idx;
                const int64_t o = static_cast<int64_t>(ci) * 3;
                const double z0 = sign == 1 ? a_all[o + 0] : -a_all[o + 0];
                const double z1 = sign == 1 ? a_all[o + 1] : -a_all[o + 1];
                const double z2 = sign == 1 ? a_all[o + 2] : -a_all[o + 2];
                const double u0 = u_all[o + 0], u1 = u_all[o + 1], u2 = u_all[o + 2];
                const double v0 = v_all[o + 0], v1 = v_all[o + 1], v2 = v_all[o + 2];
                if (!fdata[i].clipped) {
#if DSFF_VIS_HAS_SSE2
                    const __m128 fz = _mm_setr_ps(static_cast<float>(z0), static_cast<float>(z1), static_cast<float>(z2), 1.0f);
                    const __m128 finvz = _mm_div_ps(vfone, fz);
                    const __m128 fu = _mm_setr_ps(static_cast<float>(u0), static_cast<float>(u1), static_cast<float>(u2), 0.0f);
                    const __m128 fv = _mm_setr_ps(static_cast<float>(v0), static_cast<float>(v1), static_cast<float>(v2), 0.0f);
                    const __m128 fpx = _mm_add_ps(vfhalf, _mm_mul_ps(_mm_mul_ps(vfhalf, fu), finvz));
                    const __m128 fpy = _mm_sub_ps(vfhalf, _mm_mul_ps(_mm_mul_ps(vfhalf, fv), finvz));
                    alignas(16) float px_a[4], py_a[4], iw_a[4];
                    _mm_store_ps(px_a, fpx);
                    _mm_store_ps(py_a, fpy);
                    _mm_store_ps(iw_a, finvz);
#else
                    const float iw_a[3] = {1.0f / static_cast<float>(z0), 1.0f / static_cast<float>(z1), 1.0f / static_cast<float>(z2)};
                    const float px_a[3] = {
                        f_half + f_half * static_cast<float>(u0) * iw_a[0],
                        f_half + f_half * static_cast<float>(u1) * iw_a[1],
                        f_half + f_half * static_cast<float>(u2) * iw_a[2],
                    };
                    const float py_a[3] = {
                        f_half - f_half * static_cast<float>(v0) * iw_a[0],
                        f_half - f_half * static_cast<float>(v1) * iw_a[1],
                        f_half - f_half * static_cast<float>(v2) * iw_a[2],
                    };
#endif
                    const float fmin_x = std::min(std::min(px_a[0], px_a[1]), px_a[2]) - 1e-2f;
                    const float fmax_x = std::max(std::max(px_a[0], px_a[1]), px_a[2]) + 1e-2f;
                    if (!(fmax_x > -1.0f && fmin_x < f_res)) continue;
                    const float fmin_y = std::min(std::min(py_a[0], py_a[1]), py_a[2]) - 1e-2f;
                    const float fmax_y = std::max(std::max(py_a[0], py_a[1]), py_a[2]) + 1e-2f;
                    if (!(fmax_y > -1.0f && fmin_y < f_res)) continue;
                    const int32_t fx0 = (fmin_x <= 0.0f) ? 0 : static_cast<int32_t>(fmin_x);
                    const int32_t fx1 = (fmax_x >= f_res - 1.0f) ? resolution : (fmax_x < 0.0f ? 1 : (static_cast<int32_t>(fmax_x) + 1));
                    const int32_t fy0 = (fmin_y <= 0.0f) ? 0 : static_cast<int32_t>(fmin_y);
                    const int32_t fy1 = (fmax_y >= f_res - 1.0f) ? resolution : (fmax_y < 0.0f ? 1 : (static_cast<int32_t>(fmax_y) + 1));
                    if (!(fx0 < fx1 && fy0 < fy1)) continue;
                    const float fw_min = std::min(std::min(iw_a[0], iw_a[1]), iw_a[2]);
                    const float fw_max = std::max(std::max(iw_a[0], iw_a[1]), iw_a[2]);
                    const float fw_lo = std::max(0.0f, fw_min * (1.0f - 1e-3f) - 1e-5f);
                    const float fw_kill = (fw_max * (1.0f + 1e-3f) + 1e-5f) * inv_slack_kill;
                    if (!stamp_bbox(fx0, fx1, fy0, fy1, fw_lo, fw_kill)) {
                        use_unseen_mask = false;
                        break;
                    }
                } else {
                    const double face[3][3] = {{u0, v0, z0}, {u1, v1, z1}, {u2, v2, z2}};
                    const bool ins[3] = {z0 >= near_plane, z1 >= near_plane, z2 >= near_plane};
                    double poly[4][3];
                    int np = 0;
                    for (int k = 0; k < 3; ++k) {
                        const int j = (k + 1) % 3;
                        if (ins[k]) {
                            poly[np][0] = face[k][0]; poly[np][1] = face[k][1]; poly[np][2] = face[k][2];
                            ++np;
                        }
                        if (ins[k] != ins[j]) {
                            const double frac = (near_plane - face[k][2]) / (face[j][2] - face[k][2]);
                            poly[np][0] = face[k][0] + (face[j][0] - face[k][0]) * frac;
                            poly[np][1] = face[k][1] + (face[j][1] - face[k][1]) * frac;
                            poly[np][2] = face[k][2] + (face[j][2] - face[k][2]) * frac;
                            ++np;
                        }
                    }
                    for (int k = 1; k < np - 1; ++k) {
                        const double* q0 = poly[0];
                        const double* q1 = poly[k];
                        const double* q2 = poly[k + 1];
                        const double px0 = half + half * q0[0] / q0[2], py0 = half - half * q0[1] / q0[2], pw0 = 1.0 / q0[2];
                        const double px1 = half + half * q1[0] / q1[2], py1 = half - half * q1[1] / q1[2], pw1 = 1.0 / q1[2];
                        const double px2 = half + half * q2[0] / q2[2], py2 = half - half * q2[1] / q2[2], pw2 = 1.0 / q2[2];
                        const double min_x = std::min(std::min(px0, px1), px2);
                        const double max_x = std::max(std::max(px0, px1), px2);
                        if (!(max_x > -1.0 && min_x < res_d)) continue;
                        const double min_y = std::min(std::min(py0, py1), py2);
                        const double max_y = std::max(std::max(py0, py1), py2);
                        if (!(max_y > -1.0 && min_y < res_d)) continue;
                        const int32_t fx0 = (min_x <= 0.0) ? 0 : static_cast<int32_t>(min_x);
                        const int32_t fx1 = (max_x >= res_d - 1.0) ? resolution : (max_x < 0.0 ? 1 : (static_cast<int32_t>(max_x) + 1));
                        const int32_t fy0 = (min_y <= 0.0) ? 0 : static_cast<int32_t>(min_y);
                        const int32_t fy1 = (max_y >= res_d - 1.0) ? resolution : (max_y < 0.0 ? 1 : (static_cast<int32_t>(max_y) + 1));
                        if (!(fx0 < fx1 && fy0 < fy1)) continue;
                        const float fw_min = static_cast<float>(std::min(std::min(pw0, pw1), pw2));
                        const float fw_max = static_cast<float>(std::max(std::max(pw0, pw1), pw2));
                        const float fw_lo = std::max(0.0f, fw_min * (1.0f - 1e-3f) - 1e-5f);
                        const float fw_kill = (fw_max * (1.0f + 1e-3f) + 1e-5f) * inv_slack_kill;
                        if (!stamp_bbox(fx0, fx1, fy0, fy1, fw_lo, fw_kill)) {
                            use_unseen_mask = false;
                            break;
                        }
                    }
                    if (!use_unseen_mask) break;
                }
            }
            if (use_unseen_mask && alive_tiles == 0) continue;
        }

        std::memset(depth, 0, static_cast<size_t>(npix) * sizeof(double));
        std::memset(ids, 0xFF, static_cast<size_t>(npix) * sizeof(int32_t));
        std::memset(tile_min_f32, 0, static_cast<size_t>(n_tiles) * sizeof(float));
        std::memset(tile_dirty, 0, static_cast<size_t>(n_tiles));
        std::memcpy(tile_zeros, tile_zeros_init, static_cast<size_t>(n_tiles));

        uint8_t* hdata = hit_f.data;
        int32_t* lkdata = last_k_f.data;
        double* lwdata = last_w_f.data;

        int64_t processed = 0;
        for (int64_t i = 0; i < nf; ++i) {
            if (use_unseen_mask && alive_tiles == 0) {
                break;
            }
            processed = i + 1;
            const int32_t ci = fdata[i].tri_idx;
            const int32_t orig_t = tri_map ? tri_map[ci] : ci;
            hdata[i] = 0;
            lkdata[i] = -1;
            const bool already_seen = (seen[orig_t] != 0);
            const int64_t o = static_cast<int64_t>(ci) * 3;
            const double z0 = sign == 1 ? a_all[o + 0] : -a_all[o + 0];
            const double z1 = sign == 1 ? a_all[o + 1] : -a_all[o + 1];
            const double z2 = sign == 1 ? a_all[o + 2] : -a_all[o + 2];
            if (already_seen && std::min(std::min(z0, z1), z2) > face_unseen_zmax) continue;
            const double u0 = u_all[o + 0], u1 = u_all[o + 1], u2 = u_all[o + 2];
            const double v0 = v_all[o + 0], v1 = v_all[o + 1], v2 = v_all[o + 2];

            if (!fdata[i].clipped) {
#if DSFF_VIS_HAS_SSE2
                const __m128 fz = _mm_setr_ps(static_cast<float>(z0), static_cast<float>(z1), static_cast<float>(z2), 1.0f);
                const __m128 finvz = _mm_div_ps(vfone, fz);
                const __m128 fu = _mm_setr_ps(static_cast<float>(u0), static_cast<float>(u1), static_cast<float>(u2), 0.0f);
                const __m128 fv = _mm_setr_ps(static_cast<float>(v0), static_cast<float>(v1), static_cast<float>(v2), 0.0f);
                const __m128 fpx = _mm_add_ps(vfhalf, _mm_mul_ps(_mm_mul_ps(vfhalf, fu), finvz));
                const __m128 fpy = _mm_sub_ps(vfhalf, _mm_mul_ps(_mm_mul_ps(vfhalf, fv), finvz));
                alignas(16) float px_a[4], py_a[4], iw_a[4];
                _mm_store_ps(px_a, fpx);
                _mm_store_ps(py_a, fpy);
                _mm_store_ps(iw_a, finvz);
#else
                const float iw_a[3] = {1.0f / static_cast<float>(z0), 1.0f / static_cast<float>(z1), 1.0f / static_cast<float>(z2)};
                const float px_a[3] = {
                    f_half + f_half * static_cast<float>(u0) * iw_a[0],
                    f_half + f_half * static_cast<float>(u1) * iw_a[1],
                    f_half + f_half * static_cast<float>(u2) * iw_a[2],
                };
                const float py_a[3] = {
                    f_half - f_half * static_cast<float>(v0) * iw_a[0],
                    f_half - f_half * static_cast<float>(v1) * iw_a[1],
                    f_half - f_half * static_cast<float>(v2) * iw_a[2],
                };
#endif
                const float fmin_x = std::min(std::min(px_a[0], px_a[1]), px_a[2]) - 1e-2f;
                const float fmax_x = std::max(std::max(px_a[0], px_a[1]), px_a[2]) + 1e-2f;
                if (!(fmax_x > -1.0f && fmin_x < f_res)) continue;
                const float fmin_y = std::min(std::min(py_a[0], py_a[1]), py_a[2]) - 1e-2f;
                const float fmax_y = std::max(std::max(py_a[0], py_a[1]), py_a[2]) + 1e-2f;
                if (!(fmax_y > -1.0f && fmin_y < f_res)) continue;

                const int32_t fx0 = (fmin_x <= 0.0f) ? 0 : static_cast<int32_t>(fmin_x);
                const int32_t fx1 = (fmax_x >= f_res - 1.0f) ? resolution : (fmax_x < 0.0f ? 1 : (static_cast<int32_t>(fmax_x) + 1));
                const int32_t fy0 = (fmin_y <= 0.0f) ? 0 : static_cast<int32_t>(fmin_y);
                const int32_t fy1 = (fmax_y >= f_res - 1.0f) ? resolution : (fmax_y < 0.0f ? 1 : (static_cast<int32_t>(fmax_y) + 1));
                if (!(fx0 < fx1 && fy0 < fy1)) continue;

                const float fw_max = std::max(std::max(iw_a[0], iw_a[1]), iw_a[2]);
                const float fw_hi = fw_max * (1.0f + 1e-3f) + 1e-5f;
                if (use_unseen_mask) {
                    const int32_t tx0 = fx0 >> 2;
                    const int32_t tx1 = (fx1 - 1) >> 2;
                    const int32_t ty0 = fy0 >> 2;
                    const int32_t ty1 = (fy1 - 1) >> 2;
                    const int32_t n_ft = (tx1 - tx0 + 1) * (ty1 - ty0 + 1);
                    bool need_raster = false;
                    if (n_ft > 64) {
                        const int32_t cx0 = tx0 >> 2, cx1 = tx1 >> 2;
                        const int32_t cy0 = ty0 >> 2, cy1 = ty1 >> 2;
                        for (int32_t cy = cy0; cy <= cy1 && !need_raster; ++cy) {
                            const int32_t croff = cy * cx_cnt;
                            for (int32_t cx = cx0; cx <= cx1; ++cx) {
                                const int32_t cidx = croff + cx;
                                if (c16_alive[cidx] == 0) continue;
                                if (already_seen && fw_hi < c16_wmin[cidx]) continue;
                                need_raster = true;
                                break;
                            }
                        }
                    } else {
                        for (int32_t ty = ty0; ty <= ty1 && !need_raster; ++ty) {
                            const int32_t roff = ty * tx_cnt;
                            const int32_t croff = (ty >> 2) * cx_cnt;
                            for (int32_t tx = tx0; tx <= tx1; ++tx) {
                                const int32_t tidx = roff + tx;
                                const float wkill = unseen_tile_wkill[tidx];
                                if (wkill == 0.0f) continue;
                                if (already_seen && fw_hi < unseen_tile_wmin[tidx]) continue;
                                if (tile_zeros[tidx] == 0) {
                                    float tmin = tile_min_f32[tidx];
                                    if (tile_dirty[tidx]) {
                                        tmin = refresh_tile_min_4x4_sse2(depth, resolution, tx, ty, tx_cnt, tile_min_f32, tile_dirty);
                                    }
                                    if (tmin > wkill) {
                                        unseen_tile_wkill[tidx] = 0.0f;
                                        --alive_tiles;
                                        --c16_alive[croff + (tx >> 2)];
                                        continue;
                                    }
                                    const float lim = already_seen ? tmin : (tmin * f_slack_guard);
                                    if (fw_hi < lim) continue;
                                }
                                need_raster = true;
                                break;
                            }
                        }
                    }
                    if (!need_raster) continue;
                } else if (tile_hiz_occluded_4x4_sse2(
                        fx0, fx1, fy0, fy1, fw_hi, fw_hi, already_seen, f_slack_guard,
                        resolution, tx_cnt, depth, tile_min_f32, tile_dirty, tile_zeros
                    )) {
                    continue;
                }

                double p[3][3] = {
                    {half + half * u0 / z0, half - half * v0 / z0, 1.0 / z0},
                    {half + half * u1 / z1, half - half * v1 / z1, 1.0 / z1},
                    {half + half * u2 / z2, half - half * v2 / z2, 1.0 / z2},
                };
                raster_one_sse2(
                    p, orig_t, true, already_seen, true, resolution, res_d, slack_mul, f_slack_guard, tx_cnt,
                    depth, ids, tile_min_f32, tile_dirty, tile_zeros, hdata[i], lkdata[i], lwdata[i]
                );
            } else {
                const double face[3][3] = {{u0, v0, z0}, {u1, v1, z1}, {u2, v2, z2}};
                const bool ins[3] = {z0 >= near_plane, z1 >= near_plane, z2 >= near_plane};
                double poly[4][3];
                int np = 0;
                for (int k = 0; k < 3; ++k) {
                    const int j = (k + 1) % 3;
                    if (ins[k]) {
                        poly[np][0] = face[k][0];
                        poly[np][1] = face[k][1];
                        poly[np][2] = face[k][2];
                        ++np;
                    }
                    if (ins[k] != ins[j]) {
                        const double frac = (near_plane - face[k][2]) / (face[j][2] - face[k][2]);
                        poly[np][0] = face[k][0] + (face[j][0] - face[k][0]) * frac;
                        poly[np][1] = face[k][1] + (face[j][1] - face[k][1]) * frac;
                        poly[np][2] = face[k][2] + (face[j][2] - face[k][2]) * frac;
                        ++np;
                    }
                }
                for (int k = 1; k < np - 1; ++k) {
                    const double* q0 = poly[0];
                    const double* q1 = poly[k];
                    const double* q2 = poly[k + 1];
                    double p[3][3] = {
                        {half + half * q0[0] / q0[2], half - half * q0[1] / q0[2], 1.0 / q0[2]},
                        {half + half * q1[0] / q1[2], half - half * q1[1] / q1[2], 1.0 / q1[2]},
                        {half + half * q2[0] / q2[2], half - half * q2[1] / q2[2], 1.0 / q2[2]},
                    };
                    raster_one_sse2(
                        p, orig_t, false, already_seen, false, resolution, res_d, slack_mul, f_slack_guard, tx_cnt,
                        depth, ids, tile_min_f32, tile_dirty, tile_zeros, hdata[i], lkdata[i], lwdata[i]
                    );
                }
            }
        }

        if (processed > unseen_start) {
            for (int64_t k = 0; k < npix; ++k) {
                const int32_t tid = ids[k];
                if (tid >= 0) seen[tid] = 1;
            }
            for (int64_t i = unseen_start; i < processed; ++i) {
                const int32_t k = lkdata[i];
                if (k >= 0 && !hdata[i] && lwdata[i] >= depth[k] * slack_mul) {
                    const int32_t ci = fdata[i].tri_idx;
                    seen[tri_map ? tri_map[ci] : ci] = 1;
                }
            }
        }
    }
    if (unseen_tile_wmin != unseen_tile_wmin_buf) std::free(unseen_tile_wmin);
    if (unseen_tile_wkill != unseen_tile_wkill_buf) std::free(unseen_tile_wkill);
    return 0;
}

}  // namespace

DSFF_API int32_t dsff_visible_triangles_eye(
    const double* rx,
    const double* ry,
    const double* rz,
    const uint8_t* glass,
    int64_t n_tris,
    int32_t resolution,
    double near_plane,
    double tiny_slack,
    uint8_t* seen
) {
    if (n_tris <= 0) return 0;
    if (resolution <= 0 || resolution > 4096 || !(near_plane > 0.0)) return -2;

#if defined(_MSC_VER) && defined(_M_X64)
    if (dsff_sky::cpu_has_avx2()) {
        return dsff_vis::visible_triangles_eye_avx2(
            rx, ry, rz, glass, n_tris, resolution, near_plane, tiny_slack, seen
        );
    }
#endif

    const int64_t npix = static_cast<int64_t>(resolution) * resolution;
    const int32_t tx_cnt = (resolution + 3) >> 2;
    const int32_t ty_cnt = (resolution + 3) >> 2;
    const int32_t n_tiles = tx_cnt * ty_cnt;

    double* depth = static_cast<double*>(std::malloc(static_cast<size_t>(npix) * sizeof(double)));
    int32_t* ids = static_cast<int32_t*>(std::malloc(static_cast<size_t>(npix) * sizeof(int32_t)));
    float* tile_min_f32 = static_cast<float*>(std::malloc(static_cast<size_t>(n_tiles) * sizeof(float)));
    uint8_t* tile_dirty = static_cast<uint8_t*>(std::malloc(static_cast<size_t>(n_tiles)));
    uint8_t* tile_zeros = static_cast<uint8_t*>(std::malloc(static_cast<size_t>(n_tiles)));
    uint8_t* tile_zeros_init = static_cast<uint8_t*>(std::malloc(static_cast<size_t>(n_tiles)));
    PodBuf<FaceEntry> face_tris[6];
    PodBuf<FaceEntry> sorted_tris;
    PodBuf<uint8_t> hit_f;
    PodBuf<int32_t> last_k_f;
    PodBuf<double> last_w_f;

    int32_t rc = -1;
    if (depth && ids && tile_min_f32 && tile_dirty && tile_zeros && tile_zeros_init) {
        for (int32_t ty = 0; ty < ty_cnt; ++ty) {
            const int32_t th_i = ((ty << 2) + 4 <= resolution) ? 4 : (resolution - (ty << 2));
            for (int32_t tx = 0; tx < tx_cnt; ++tx) {
                const int32_t tw_i = ((tx << 2) + 4 <= resolution) ? 4 : (resolution - (tx << 2));
                tile_zeros_init[ty * tx_cnt + tx] = static_cast<uint8_t>(tw_i * th_i);
            }
        }
        rc = run_eye_6faces_sse2(
            rx, ry, rz, nullptr, glass, n_tris, resolution, near_plane, tiny_slack, seen,
            depth, ids, tile_min_f32, tile_dirty, tile_zeros, tile_zeros_init,
            face_tris, sorted_tris, hit_f, last_k_f, last_w_f
        );
    }

    for (int f = 0; f < 6; ++f) face_tris[f].destroy();
    sorted_tris.destroy();
    hit_f.destroy();
    last_k_f.destroy();
    last_w_f.destroy();
    std::free(depth);
    std::free(ids);
    std::free(tile_min_f32);
    std::free(tile_dirty);
    std::free(tile_zeros);
    std::free(tile_zeros_init);
    return rc;
}

DSFF_API int32_t dsff_visible_triangles_eyes(
    const double* pts,
    const uint8_t* glass,
    int64_t n_tris,
    const double* eyes,
    int32_t n_eyes,
    int32_t resolution,
    double near_plane,
    double near_sq,
    double tiny_slack,
    uint8_t* seen
) {
    if (n_tris <= 0 || n_eyes <= 0) return 0;
    if (resolution <= 0 || resolution > 4096 || !(near_plane > 0.0)) return -2;

#if defined(_MSC_VER) && defined(_M_X64)
    if (dsff_sky::cpu_has_avx2()) {
        return dsff_vis::visible_triangles_eyes_avx2(
            pts, glass, n_tris, eyes, n_eyes, resolution, near_plane, near_sq, tiny_slack, seen
        );
    }
#endif

    const int64_t npix = static_cast<int64_t>(resolution) * resolution;
    const int32_t tx_cnt = (resolution + 3) >> 2;
    const int32_t ty_cnt = (resolution + 3) >> 2;
    const int32_t n_tiles = tx_cnt * ty_cnt;

    int64_t n_opaque = 0;
    for (int64_t t = 0; t < n_tris; ++t) {
        if (!glass[t]) {
            ++n_opaque;
        } else if (!seen[t]) {
            const double* tp = pts + t * 9;
            for (int32_t e = 0; e < n_eyes; ++e) {
                const double ex = eyes[e * 3 + 0], ey = eyes[e * 3 + 1], ez = eyes[e * 3 + 2];
                const double dx0 = tp[0] - ex, dy0 = tp[1] - ey, dz0 = tp[2] - ez;
                const double dx1 = tp[3] - ex, dy1 = tp[4] - ey, dz1 = tp[5] - ez;
                const double dx2 = tp[6] - ex, dy2 = tp[7] - ey, dz2 = tp[8] - ez;
                if ((dx0 * dx0 + dy0 * dy0) + dz0 * dz0 < near_sq ||
                    (dx1 * dx1 + dy1 * dy1) + dz1 * dz1 < near_sq ||
                    (dx2 * dx2 + dy2 * dy2) + dz2 * dz2 < near_sq) {
                    seen[t] = 1;
                    break;
                }
            }
        }
    }
    if (n_opaque == 0) return 0;

    int32_t* tri_map = static_cast<int32_t*>(std::malloc(static_cast<size_t>(n_opaque) * sizeof(int32_t)));
    double* src_x = static_cast<double*>(std::malloc(static_cast<size_t>(n_opaque) * 3u * sizeof(double)));
    double* src_y = static_cast<double*>(std::malloc(static_cast<size_t>(n_opaque) * 3u * sizeof(double)));
    double* src_z = static_cast<double*>(std::malloc(static_cast<size_t>(n_opaque) * 3u * sizeof(double)));
    double* rx = static_cast<double*>(std::malloc(static_cast<size_t>(n_opaque) * 3u * sizeof(double)));
    double* ry = static_cast<double*>(std::malloc(static_cast<size_t>(n_opaque) * 3u * sizeof(double)));
    double* rz = static_cast<double*>(std::malloc(static_cast<size_t>(n_opaque) * 3u * sizeof(double)));
    double* depth = static_cast<double*>(std::malloc(static_cast<size_t>(npix) * sizeof(double)));
    int32_t* ids = static_cast<int32_t*>(std::malloc(static_cast<size_t>(npix) * sizeof(int32_t)));
    float* tile_min_f32 = static_cast<float*>(std::malloc(static_cast<size_t>(n_tiles) * sizeof(float)));
    uint8_t* tile_dirty = static_cast<uint8_t*>(std::malloc(static_cast<size_t>(n_tiles)));
    uint8_t* tile_zeros = static_cast<uint8_t*>(std::malloc(static_cast<size_t>(n_tiles)));
    uint8_t* tile_zeros_init = static_cast<uint8_t*>(std::malloc(static_cast<size_t>(n_tiles)));
    PodBuf<FaceEntry> face_tris[6];
    PodBuf<FaceEntry> sorted_tris;
    PodBuf<uint8_t> hit_f;
    PodBuf<int32_t> last_k_f;
    PodBuf<double> last_w_f;

    int32_t rc = 0;
    if (!tri_map || !src_x || !src_y || !src_z || !rx || !ry || !rz || !depth || !ids ||
        !tile_min_f32 || !tile_dirty || !tile_zeros || !tile_zeros_init) {
        rc = -1;
    } else {
        int64_t ci = 0;
        for (int64_t t = 0; t < n_tris; ++t) {
            if (glass[t]) continue;
            tri_map[ci] = static_cast<int32_t>(t);
            const double* tp = pts + t * 9;
            const int64_t o = ci * 3;
            src_x[o + 0] = tp[0]; src_y[o + 0] = tp[1]; src_z[o + 0] = tp[2];
            src_x[o + 1] = tp[3]; src_y[o + 1] = tp[4]; src_z[o + 1] = tp[5];
            src_x[o + 2] = tp[6]; src_y[o + 2] = tp[7]; src_z[o + 2] = tp[8];
            ++ci;
        }
        for (int32_t ty = 0; ty < ty_cnt; ++ty) {
            const int32_t th_i = ((ty << 2) + 4 <= resolution) ? 4 : (resolution - (ty << 2));
            for (int32_t tx = 0; tx < tx_cnt; ++tx) {
                const int32_t tw_i = ((tx << 2) + 4 <= resolution) ? 4 : (resolution - (tx << 2));
                tile_zeros_init[ty * tx_cnt + tx] = static_cast<uint8_t>(tw_i * th_i);
            }
        }
        const int64_t n_verts = n_opaque * 3;
        for (int32_t e = 0; e < n_eyes; ++e) {
            const double ex = eyes[e * 3 + 0];
            const double ey = eyes[e * 3 + 1];
            const double ez = eyes[e * 3 + 2];
            int64_t v = 0;
#if DSFF_VIS_HAS_SSE2
            const __m128d vex = _mm_set1_pd(ex);
            const __m128d vey = _mm_set1_pd(ey);
            const __m128d vez = _mm_set1_pd(ez);
            for (; v + 2 <= n_verts; v += 2) {
                _mm_storeu_pd(rx + v, _mm_sub_pd(_mm_loadu_pd(src_x + v), vex));
                _mm_storeu_pd(ry + v, _mm_sub_pd(_mm_loadu_pd(src_y + v), vey));
                _mm_storeu_pd(rz + v, _mm_sub_pd(_mm_loadu_pd(src_z + v), vez));
            }
#endif
            for (; v < n_verts; ++v) {
                rx[v] = src_x[v] - ex;
                ry[v] = src_y[v] - ey;
                rz[v] = src_z[v] - ez;
            }
            for (int64_t i = 0; i < n_opaque; ++i) {
                const int32_t orig_t = tri_map[i];
                if (!seen[orig_t]) {
                    const int64_t o = i * 3;
                    const double d0 = (rx[o + 0] * rx[o + 0] + ry[o + 0] * ry[o + 0]) + rz[o + 0] * rz[o + 0];
                    const double d1 = (rx[o + 1] * rx[o + 1] + ry[o + 1] * ry[o + 1]) + rz[o + 1] * rz[o + 1];
                    const double d2 = (rx[o + 2] * rx[o + 2] + ry[o + 2] * ry[o + 2]) + rz[o + 2] * rz[o + 2];
                    if (d0 < near_sq || d1 < near_sq || d2 < near_sq) {
                        seen[orig_t] = 1;
                    }
                }
            }
            rc = run_eye_6faces_sse2(
                rx, ry, rz, tri_map, nullptr, n_opaque, resolution, near_plane, tiny_slack, seen,
                depth, ids, tile_min_f32, tile_dirty, tile_zeros, tile_zeros_init,
                face_tris, sorted_tris, hit_f, last_k_f, last_w_f
            );
            if (rc != 0) break;
        }
    }

    for (int f = 0; f < 6; ++f) face_tris[f].destroy();
    sorted_tris.destroy();
    hit_f.destroy();
    last_k_f.destroy();
    last_w_f.destroy();
    std::free(tri_map);
    std::free(src_x);
    std::free(src_y);
    std::free(src_z);
    std::free(rx);
    std::free(ry);
    std::free(rz);
    std::free(depth);
    std::free(ids);
    std::free(tile_min_f32);
    std::free(tile_dirty);
    std::free(tile_zeros);
    std::free(tile_zeros_init);
    return rc;
}
