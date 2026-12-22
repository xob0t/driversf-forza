#include "accel.h"
#include "body_sky_internal.h"

#include <algorithm>
#include <cmath>
#include <limits>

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

#if defined(__SSE2__) || defined(_M_X64) || (defined(_M_IX86_FP) && _M_IX86_FP >= 2) || defined(__wasm_simd128__)
#include <emmintrin.h>
#define DSFF_HAS_SSE2 1
#else
#define DSFF_HAS_SSE2 0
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

inline double refresh_tile_min_sse2(
    const double* depth,
    int32_t resolution,
    int32_t tx,
    int32_t ty,
    int32_t tx_cnt,
    double* tile_min,
    uint8_t* tile_dirty
) {
    const int32_t tidx = ty * tx_cnt + tx;
    const int32_t x0 = tx << 3;
    const int32_t y0 = ty << 3;
    const int32_t x1 = (x0 + 8 < resolution) ? (x0 + 8) : resolution;
    const int32_t y1 = (y0 + 8 < resolution) ? (y0 + 8) : resolution;
    double mn = std::numeric_limits<double>::infinity();
#if DSFF_HAS_SSE2
    if (x0 + 8 <= resolution && y0 + 8 <= resolution) {
        const double* row = depth + static_cast<int64_t>(y0) * resolution + x0;
        __m128d m = _mm_min_pd(
            _mm_min_pd(_mm_loadu_pd(row), _mm_loadu_pd(row + 2)),
            _mm_min_pd(_mm_loadu_pd(row + 4), _mm_loadu_pd(row + 6))
        );
        for (int32_t r = 1; r < 8; ++r) {
            row += resolution;
            m = _mm_min_pd(
                m,
                _mm_min_pd(
                    _mm_min_pd(_mm_loadu_pd(row), _mm_loadu_pd(row + 2)),
                    _mm_min_pd(_mm_loadu_pd(row + 4), _mm_loadu_pd(row + 6))
                )
            );
        }
        mn = _mm_cvtsd_f64(_mm_min_sd(m, _mm_unpackhi_pd(m, m)));
    } else
#endif
    {
        for (int32_t y = y0; y < y1; ++y) {
            const double* row = depth + static_cast<int64_t>(y) * resolution;
            for (int32_t x = x0; x < x1; ++x) {
                if (row[x] < mn) mn = row[x];
            }
        }
    }
    tile_min[tidx] = mn;
    tile_dirty[tidx] = 0;
    return mn;
}

inline void raster_one_sse2(
    const double p[3][3],
    int64_t tri_idx,
    bool unclipped,
    bool already_seen,
    int32_t resolution,
    double res_d,
    double slack_mul,
    int32_t tx_cnt,
    double* depth,
    int64_t* ids,
    double* tile_min,
    uint8_t* tile_dirty,
    uint8_t* tile_zeros,
    uint8_t& hit_slot,
    int64_t& last_k_slot,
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

    if (already_seen || unclipped) {
        const int32_t tx0 = x0 >> 3;
        const int32_t tx1 = (x1 - 1) >> 3;
        const int32_t ty0 = y0 >> 3;
        const int32_t ty1 = (y1 - 1) >> 3;
        if ((tx1 - tx0 + 1) * (ty1 - ty0 + 1) <= 64) {
            const double slack_guard = slack_mul * (1.0 - 1e-12);
            bool occluded = true;
            for (int32_t ty = ty0; ty <= ty1 && occluded; ++ty) {
                const int32_t roff = ty * tx_cnt;
                for (int32_t tx = tx0; tx <= tx1; ++tx) {
                    const int32_t tidx = roff + tx;
                    if (tile_zeros[tidx] != 0) {
                        occluded = false;
                        break;
                    }
                    double tmin = tile_min[tidx];
                    bool rej = already_seen
                        ? (w_max_pad <= tmin)
                        : ((w_max_pad <= tmin) && (w_max < tmin * slack_guard));
                    if (!rej) {
                        if (tile_dirty[tidx]) {
                            tmin = refresh_tile_min_sse2(depth, resolution, tx, ty, tx_cnt, tile_min, tile_dirty);
                            rej = already_seen
                                ? (w_max_pad <= tmin)
                                : ((w_max_pad <= tmin) && (w_max < tmin * slack_guard));
                        }
                        if (!rej) {
                            occluded = false;
                            break;
                        }
                    }
                }
            }
            if (occluded) return;
        }
    }

    if (!already_seen) {
        const double cx_raw = (px + qx + r_x) / 3.0;
        const double cy_raw = (py + qy + r_y) / 3.0;
        if (cx_raw > -1.0 && cx_raw < res_d && cy_raw > -1.0 && cy_raw < res_d) {
            last_k_slot = static_cast<int64_t>(static_cast<int32_t>(cy_raw)) * resolution +
                          static_cast<int64_t>(static_cast<int32_t>(cx_raw));
            last_w_slot = w_max;
        }
    }

    const double area = (qx - px) * (r_y - py) - (qy - py) * (r_x - px);
    if (std::fabs(area) < 1e-12) return;

    const bool pos_area = area > 0.0;
    const double area_lim = area * (1.0 + 1e-12);

    if (x1 - x0 == 1 && y1 - y0 == 1) {
        const int64_t k = static_cast<int64_t>(y0) * resolution + x0;
        if (already_seen && w_max_pad <= depth[k]) return;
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
#if DSFF_HAS_SSE2
        const __m128d vw01 = _mm_div_pd(_mm_set_pd(e1, e0), _mm_set1_pd(area));
        const double w0 = _mm_cvtsd_f64(vw01);
        const double w1 = _mm_cvtsd_f64(_mm_unpackhi_pd(vw01, vw01));
#else
        const double w0 = e0 / area;
        const double w1 = e1 / area;
#endif
        const double w2 = (1.0 - w0) - w1;
        if (!(w2 >= 0.0)) return;
        hit_slot = 1;
        const double w = (w0 * pw + w1 * qw) + w2 * r_w;
        if (w > depth[k]) {
            const int32_t tidx = (y0 >> 3) * tx_cnt + (x0 >> 3);
            if (depth[k] == 0.0) --tile_zeros[tidx];
            depth[k] = w;
            ids[k] = tri_idx;
            tile_dirty[tidx] = 1;
        }
        return;
    }

    const bool use_scan = (x1 - x0 >= 8 && y1 - y0 >= 2);
    double sgn = 0.0, sa0 = 0.0, sa1 = 0.0, sa2 = 0.0;
    double inv_a0 = 0.0, inv_a1 = 0.0, inv_a2 = 0.0, edge_eps = 0.0;
    if (use_scan) {
        const double a0 = qy - r_y;
        const double a1 = r_y - py;
        const double a2 = py - qy;
        sgn = pos_area ? 1.0 : -1.0;
        sa0 = sgn * a0;
        sa1 = sgn * a1;
        sa2 = sgn * a2;
        inv_a0 = std::fabs(sa0) > 1e-12 ? 1.0 / a0 : 0.0;
        inv_a1 = std::fabs(sa1) > 1e-12 ? 1.0 / a1 : 0.0;
        inv_a2 = std::fabs(sa2) > 1e-12 ? 1.0 / a2 : 0.0;
        edge_eps = 1e-9 * std::fabs(area);
    }
#if DSFF_HAS_SSE2
    const __m128d varea = _mm_set1_pd(area);
    const bool maybe_sse2 = (x1 - x0 >= 2);
    __m128d vpx, vqx, vrx, vpw, vqw, vrw, varea_lim, vw_max_pad, vzero, vone, vstep;
    if (maybe_sse2) {
        vpx = _mm_set1_pd(px);
        vqx = _mm_set1_pd(qx);
        vrx = _mm_set1_pd(r_x);
        vpw = _mm_set1_pd(pw);
        vqw = _mm_set1_pd(qw);
        vrw = _mm_set1_pd(r_w);
        varea_lim = _mm_set1_pd(area_lim);
        vw_max_pad = _mm_set1_pd(w_max_pad);
        vzero = _mm_setzero_pd();
        vone = _mm_set1_pd(1.0);
        vstep = _mm_set_pd(1.5, 0.5);
    }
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
        int64_t* irow = ids + row_base;
        const int64_t t_row_off = static_cast<int64_t>(y >> 3) * tx_cnt;
        uint8_t* dirty_row = tile_dirty + t_row_off;
        uint8_t* zeros_row = tile_zeros + t_row_off;
        int32_t x = xl;
#if DSFF_HAS_SSE2
        if (maybe_sse2 && xh - xl >= 2) {
            const __m128d vry_yc = _mm_set1_pd(ry_yc);
            const __m128d vqy_yc = _mm_set1_pd(qy_yc);
            const __m128d vpy_yc = _mm_set1_pd(py_yc);
            for (; x + 2 <= xh; x += 2) {
                const bool skip_cov = (cov != 0) || already_seen;
                __m128d vd = _mm_loadu_pd(drow + x);
                int dmask = 3;
                if (skip_cov) {
                    dmask = _mm_movemask_pd(_mm_cmplt_pd(vd, vw_max_pad));
                    if (!dmask) continue;
                }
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
                int win = m & _mm_movemask_pd(_mm_cmpgt_pd(w, vd));
                if (win) {
                    alignas(16) double wv[2];
                    _mm_store_pd(wv, w);
                    if (win & 1) {
                        const int32_t tx = x >> 3;
                        if (drow[x] == 0.0) --zeros_row[tx];
                        drow[x] = wv[0];
                        irow[x] = tri_idx;
                        dirty_row[tx] = 1;
                    }
                    if (win & 2) {
                        const int32_t tx = (x + 1) >> 3;
                        if (drow[x + 1] == 0.0) --zeros_row[tx];
                        drow[x + 1] = wv[1];
                        irow[x + 1] = tri_idx;
                        dirty_row[tx] = 1;
                    }
                }
            }
        }
#endif
        for (; x < xh; ++x) {
            if ((cov || already_seen) && w_max_pad <= drow[x]) continue;
            const double xc = static_cast<double>(x) + 0.5;
            const double qx_xc = qx - xc;
            const double rx_xc = r_x - xc;
            const double e0 = qx_xc * ry_yc - qy_yc * rx_xc;
            if (pos_area ? !(e0 >= 0.0) : !(e0 <= 0.0)) continue;
            const double px_xc = px - xc;
            const double e1 = rx_xc * py_yc - ry_yc * px_xc;
            if (pos_area ? !(e1 >= 0.0) : !(e1 <= 0.0)) continue;
            if (pos_area ? (e0 + e1 > area_lim) : (e0 + e1 < area_lim)) continue;
#if DSFF_HAS_SSE2
            const __m128d vw01 = _mm_div_pd(_mm_set_pd(e1, e0), varea);
            const double w0 = _mm_cvtsd_f64(vw01);
            const double w1 = _mm_cvtsd_f64(_mm_unpackhi_pd(vw01, vw01));
#else
            const double w0 = e0 / area;
            const double w1 = e1 / area;
#endif
            const double w2 = (1.0 - w0) - w1;
            if (!(w2 >= 0.0)) continue;
            cov = 1;
            const double w = (w0 * pw + w1 * qw) + w2 * r_w;
            if (w > drow[x]) {
                const int32_t tx = x >> 3;
                if (drow[x] == 0.0) --zeros_row[tx];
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
    const uint8_t* glass,
    int64_t n_tris,
    int32_t resolution,
    double near_plane,
    double tiny_slack,
    uint8_t* seen,
    double* depth,
    int64_t* ids,
    double* tile_min,
    uint8_t* tile_dirty,
    uint8_t* tile_zeros,
    const uint8_t* tile_zeros_init,
    PodBuf<int32_t> face_tris[6],
    PodBuf<uint8_t>& hit_f,
    PodBuf<int64_t>& last_k_f,
    PodBuf<double>& last_w_f
) {
    const int64_t npix = static_cast<int64_t>(resolution) * resolution;
    const int32_t tx_cnt = (resolution + 7) >> 3;
    const int32_t ty_cnt = (resolution + 7) >> 3;
    const int32_t n_tiles = tx_cnt * ty_cnt;
    const double half = static_cast<double>(resolution) * 0.5;
    const double res_d = static_cast<double>(resolution);
    const double frust_mul = 1.0 + 2.0 / half;
    const double slack_mul = 1.0 - tiny_slack;
    constexpr int faces[6][2] = {{0, 1}, {0, -1}, {1, 1}, {1, -1}, {2, 1}, {2, -1}};
    const double* coords[3] = {rx, ry, rz};

    for (int f = 0; f < 6; ++f) {
        face_tris[f].len = 0;
        if (!face_tris[f].reserve(n_tris / 2 + 64)) return -1;
    }

    for (int64_t t = 0; t < n_tris; ++t) {
        if (glass[t]) continue;
        const int64_t o = t * 3;
        const double x0 = rx[o + 0], x1 = rx[o + 1], x2 = rx[o + 2];
        const double y0 = ry[o + 0], y1 = ry[o + 1], y2 = ry[o + 2];
        const double z0 = rz[o + 0], z1 = rz[o + 1], z2 = rz[o + 2];
        const int32_t ti = static_cast<int32_t>(t);

        auto test_face = [&](int f, double a0, double a1, double a2,
                             double u0, double u1, double u2,
                             double v0, double v1, double v2) -> bool {
            const double amax = std::max(std::max(a0, a1), a2);
            if (amax < near_plane) return true;
            const double amin = std::min(std::min(a0, a1), a2);
            if (amin >= near_plane) {
                const double zm0 = a0 * frust_mul, zm1 = a1 * frust_mul, zm2 = a2 * frust_mul;
                if ((u0 < -zm0 && u1 < -zm1 && u2 < -zm2) ||
                    (u0 > zm0 && u1 > zm1 && u2 > zm2) ||
                    (v0 < -zm0 && v1 < -zm1 && v2 < -zm2) ||
                    (v0 > zm0 && v1 > zm1 && v2 > zm2)) {
                    return true;
                }
            }
            return face_tris[f].push(ti);
        };

        if (!test_face(0, x0, x1, x2, y0, y1, y2, z0, z1, z2)) return -1;
        if (!test_face(1, -x0, -x1, -x2, y0, y1, y2, z0, z1, z2)) return -1;
        if (!test_face(2, y0, y1, y2, x0, x1, x2, z0, z1, z2)) return -1;
        if (!test_face(3, -y0, -y1, -y2, x0, x1, x2, z0, z1, z2)) return -1;
        if (!test_face(4, z0, z1, z2, x0, x1, x2, y0, y1, y2)) return -1;
        if (!test_face(5, -z0, -z1, -z2, x0, x1, x2, y0, y1, y2)) return -1;
    }

#if DSFF_HAS_SSE2
    const __m128d vhalf = _mm_set1_pd(half);
    const __m128d vone2 = _mm_set1_pd(1.0);
#endif

    for (int f = 0; f < 6; ++f) {
        const int64_t nf = face_tris[f].len;
        if (nf == 0) continue;
        if (!hit_f.reserve(nf) || !last_k_f.reserve(nf) || !last_w_f.reserve(nf)) return -1;

        const int axis = faces[f][0];
        const int sign = faces[f][1];
        const int u_axis = (axis == 0) ? 1 : 0;
        const int v_axis = (axis == 2) ? 1 : 2;
        const double* u_all = coords[u_axis];
        const double* v_all = coords[v_axis];
        const double* a_all = coords[axis];

        std::memset(depth, 0, static_cast<size_t>(npix) * sizeof(double));
        for (int64_t i = 0; i < npix; ++i) ids[i] = -1;
        std::memset(tile_min, 0, static_cast<size_t>(n_tiles) * sizeof(double));
        std::memset(tile_dirty, 0, static_cast<size_t>(n_tiles));
        std::memcpy(tile_zeros, tile_zeros_init, static_cast<size_t>(n_tiles));

        const int32_t* fdata = face_tris[f].data;
        uint8_t* hdata = hit_f.data;
        int64_t* lkdata = last_k_f.data;
        double* lwdata = last_w_f.data;

        for (int64_t i = 0; i < nf; ++i) {
            const int64_t t = fdata[i];
            hdata[i] = 0;
            lkdata[i] = -1;
            const bool already_seen = (seen[t] != 0);
            const int64_t o = t * 3;
            const double z0 = sign == 1 ? a_all[o + 0] : -a_all[o + 0];
            const double z1 = sign == 1 ? a_all[o + 1] : -a_all[o + 1];
            const double z2 = sign == 1 ? a_all[o + 2] : -a_all[o + 2];
            const double u0 = u_all[o + 0], u1 = u_all[o + 1], u2 = u_all[o + 2];
            const double v0 = v_all[o + 0], v1 = v_all[o + 1], v2 = v_all[o + 2];

            if (std::min(std::min(z0, z1), z2) >= near_plane) {
#if DSFF_HAS_SSE2
                const __m128d uv0 = _mm_div_pd(_mm_mul_pd(vhalf, _mm_set_pd(v0, u0)), _mm_set1_pd(z0));
                const __m128d uv1 = _mm_div_pd(_mm_mul_pd(vhalf, _mm_set_pd(v1, u1)), _mm_set1_pd(z1));
                const __m128d uv2 = _mm_div_pd(_mm_mul_pd(vhalf, _mm_set_pd(v2, u2)), _mm_set1_pd(z2));
                const __m128d w01 = _mm_div_pd(vone2, _mm_set_pd(z1, z0));
                double p[3][3] = {
                    {half + _mm_cvtsd_f64(uv0), half - _mm_cvtsd_f64(_mm_unpackhi_pd(uv0, uv0)), _mm_cvtsd_f64(w01)},
                    {half + _mm_cvtsd_f64(uv1), half - _mm_cvtsd_f64(_mm_unpackhi_pd(uv1, uv1)), _mm_cvtsd_f64(_mm_unpackhi_pd(w01, w01))},
                    {half + _mm_cvtsd_f64(uv2), half - _mm_cvtsd_f64(_mm_unpackhi_pd(uv2, uv2)), 1.0 / z2},
                };
#else
                double p[3][3] = {
                    {half + half * u0 / z0, half - half * v0 / z0, 1.0 / z0},
                    {half + half * u1 / z1, half - half * v1 / z1, 1.0 / z1},
                    {half + half * u2 / z2, half - half * v2 / z2, 1.0 / z2},
                };
#endif
                raster_one_sse2(
                    p, t, true, already_seen, resolution, res_d, slack_mul, tx_cnt,
                    depth, ids, tile_min, tile_dirty, tile_zeros, hdata[i], lkdata[i], lwdata[i]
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
                        p, t, false, already_seen, resolution, res_d, slack_mul, tx_cnt,
                        depth, ids, tile_min, tile_dirty, tile_zeros, hdata[i], lkdata[i], lwdata[i]
                    );
                }
            }
        }

        for (int64_t k = 0; k < npix; ++k) {
            const int64_t tid = ids[k];
            if (tid >= 0) seen[tid] = 1;
        }
        for (int64_t i = 0; i < nf; ++i) {
            const int64_t k = lkdata[i];
            if (k >= 0 && !hdata[i] && lwdata[i] >= depth[k] * slack_mul) {
                seen[fdata[i]] = 1;
            }
        }
    }
    return 0;
}

}  // namespace

// Fused per-eye 6-face cockpit visibility pass matching visibility.visible_triangles bit-for-bit.
// rx, ry, rz: (T, 3) float64 eye-relative triangle coords; glass: (T,) uint8; seen: (T,) uint8 in/out.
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
    if (n_tris <= 0 || resolution <= 0) return 0;
    if (n_tris > INT32_MAX) return -2;
#if defined(_MSC_VER) && defined(_M_X64)
    if (dsff_sky::cpu_has_avx2()) {
        return dsff_vis::visible_triangles_eye_avx2(
            rx, ry, rz, glass, n_tris, resolution, near_plane, tiny_slack, seen
        );
    }
#endif
    const int64_t npix = static_cast<int64_t>(resolution) * resolution;
    const int32_t tx_cnt = (resolution + 7) >> 3;
    const int32_t ty_cnt = (resolution + 7) >> 3;
    const int32_t n_tiles = tx_cnt * ty_cnt;

    double* depth = static_cast<double*>(std::malloc(static_cast<size_t>(npix) * sizeof(double)));
    int64_t* ids = static_cast<int64_t*>(std::malloc(static_cast<size_t>(npix) * sizeof(int64_t)));
    double* tile_min = static_cast<double*>(std::malloc(static_cast<size_t>(n_tiles) * sizeof(double)));
    uint8_t* tile_dirty = static_cast<uint8_t*>(std::malloc(static_cast<size_t>(n_tiles)));
    uint8_t* tile_zeros = static_cast<uint8_t*>(std::malloc(static_cast<size_t>(n_tiles)));
    uint8_t* tile_zeros_init = static_cast<uint8_t*>(std::malloc(static_cast<size_t>(n_tiles)));
    PodBuf<int32_t> face_tris[6];
    PodBuf<uint8_t> hit_f;
    PodBuf<int64_t> last_k_f;
    PodBuf<double> last_w_f;

    int32_t rc = -1;
    if (depth && ids && tile_min && tile_dirty && tile_zeros && tile_zeros_init) {
        for (int32_t ty = 0; ty < ty_cnt; ++ty) {
            const int32_t th_i = ((ty << 3) + 8 <= resolution) ? 8 : (resolution - (ty << 3));
            for (int32_t tx = 0; tx < tx_cnt; ++tx) {
                const int32_t tw_i = ((tx << 3) + 8 <= resolution) ? 8 : (resolution - (tx << 3));
                tile_zeros_init[ty * tx_cnt + tx] = static_cast<uint8_t>(tw_i * th_i);
            }
        }
        rc = run_eye_6faces_sse2(
            rx, ry, rz, glass, n_tris, resolution, near_plane, tiny_slack, seen,
            depth, ids, tile_min, tile_dirty, tile_zeros, tile_zeros_init, face_tris, hit_f, last_k_f, last_w_f
        );
    }
    for (int f = 0; f < 6; ++f) face_tris[f].destroy();
    hit_f.destroy();
    last_k_f.destroy();
    last_w_f.destroy();
    std::free(depth);
    std::free(ids);
    std::free(tile_min);
    std::free(tile_dirty);
    std::free(tile_zeros);
    std::free(tile_zeros_init);
    return rc;
}

// Fused multi-eye cockpit visibility pass: takes (T, 3, 3) world-space triangles and (E, 3) eyes,
// computes exact (pts - eye) + near_sq check + 6-face frustum-bucketed Hi-Z rasterization in C++.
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
    if (n_tris <= 0 || n_eyes <= 0 || resolution <= 0) return 0;
    if (n_tris > INT32_MAX || !pts || !glass || !eyes || !seen) return -2;
#if defined(_MSC_VER) && defined(_M_X64)
    if (dsff_sky::cpu_has_avx2()) {
        return dsff_vis::visible_triangles_eyes_avx2(
            pts, glass, n_tris, eyes, n_eyes, resolution, near_plane, near_sq, tiny_slack, seen
        );
    }
#endif
    const int64_t npix = static_cast<int64_t>(resolution) * resolution;
    const int32_t tx_cnt = (resolution + 7) >> 3;
    const int32_t ty_cnt = (resolution + 7) >> 3;
    const int32_t n_tiles = tx_cnt * ty_cnt;

    double* rx = static_cast<double*>(std::malloc(static_cast<size_t>(n_tris) * 3u * sizeof(double)));
    double* ry = static_cast<double*>(std::malloc(static_cast<size_t>(n_tris) * 3u * sizeof(double)));
    double* rz = static_cast<double*>(std::malloc(static_cast<size_t>(n_tris) * 3u * sizeof(double)));
    double* depth = static_cast<double*>(std::malloc(static_cast<size_t>(npix) * sizeof(double)));
    int64_t* ids = static_cast<int64_t*>(std::malloc(static_cast<size_t>(npix) * sizeof(int64_t)));
    double* tile_min = static_cast<double*>(std::malloc(static_cast<size_t>(n_tiles) * sizeof(double)));
    uint8_t* tile_dirty = static_cast<uint8_t*>(std::malloc(static_cast<size_t>(n_tiles)));
    uint8_t* tile_zeros = static_cast<uint8_t*>(std::malloc(static_cast<size_t>(n_tiles)));
    uint8_t* tile_zeros_init = static_cast<uint8_t*>(std::malloc(static_cast<size_t>(n_tiles)));
    PodBuf<int32_t> face_tris[6];
    PodBuf<uint8_t> hit_f;
    PodBuf<int64_t> last_k_f;
    PodBuf<double> last_w_f;

    int32_t rc = 0;
    if (!rx || !ry || !rz || !depth || !ids || !tile_min || !tile_dirty || !tile_zeros || !tile_zeros_init) {
        rc = -1;
    } else {
        for (int32_t ty = 0; ty < ty_cnt; ++ty) {
            const int32_t th_i = ((ty << 3) + 8 <= resolution) ? 8 : (resolution - (ty << 3));
            for (int32_t tx = 0; tx < tx_cnt; ++tx) {
                const int32_t tw_i = ((tx << 3) + 8 <= resolution) ? 8 : (resolution - (tx << 3));
                tile_zeros_init[ty * tx_cnt + tx] = static_cast<uint8_t>(tw_i * th_i);
            }
        }
        for (int32_t e = 0; e < n_eyes; ++e) {
            const double ex = eyes[e * 3 + 0];
            const double ey = eyes[e * 3 + 1];
            const double ez = eyes[e * 3 + 2];
            for (int64_t t = 0; t < n_tris; ++t) {
                const double* tp = pts + t * 9;
                const int64_t o = t * 3;
                const double x0 = tp[0] - ex, y0 = tp[1] - ey, z0 = tp[2] - ez;
                const double x1 = tp[3] - ex, y1 = tp[4] - ey, z1 = tp[5] - ez;
                const double x2 = tp[6] - ex, y2 = tp[7] - ey, z2 = tp[8] - ez;
                rx[o + 0] = x0; rx[o + 1] = x1; rx[o + 2] = x2;
                ry[o + 0] = y0; ry[o + 1] = y1; ry[o + 2] = y2;
                rz[o + 0] = z0; rz[o + 1] = z1; rz[o + 2] = z2;
                if (!seen[t]) {
                    const double d0 = (x0 * x0 + y0 * y0) + z0 * z0;
                    const double d1 = (x1 * x1 + y1 * y1) + z1 * z1;
                    const double d2 = (x2 * x2 + y2 * y2) + z2 * z2;
                    if (d0 < near_sq || d1 < near_sq || d2 < near_sq) {
                        seen[t] = 1;
                    }
                }
            }
            rc = run_eye_6faces_sse2(
                rx, ry, rz, glass, n_tris, resolution, near_plane, tiny_slack, seen,
                depth, ids, tile_min, tile_dirty, tile_zeros, tile_zeros_init, face_tris, hit_f, last_k_f, last_w_f
            );
            if (rc != 0) break;
        }
    }

    for (int f = 0; f < 6; ++f) face_tris[f].destroy();
    hit_f.destroy();
    last_k_f.destroy();
    last_w_f.destroy();
    std::free(rx);
    std::free(ry);
    std::free(rz);
    std::free(depth);
    std::free(ids);
    std::free(tile_min);
    std::free(tile_dirty);
    std::free(tile_zeros);
    std::free(tile_zeros_init);
    return rc;
}
