#include "accel.h"

#include <cmath>
#include <algorithm>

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
    const int64_t npix = static_cast<int64_t>(resolution) * resolution;
    double* depth = static_cast<double*>(std::malloc(static_cast<size_t>(npix) * sizeof(double)));
    int64_t* ids = static_cast<int64_t*>(std::malloc(static_cast<size_t>(npix) * sizeof(int64_t)));
    uint8_t* hit = static_cast<uint8_t*>(std::malloc(static_cast<size_t>(n_tris)));
    int64_t* last_k = static_cast<int64_t*>(std::malloc(static_cast<size_t>(n_tris) * sizeof(int64_t)));
    double* last_w = static_cast<double*>(std::malloc(static_cast<size_t>(n_tris) * sizeof(double)));
    if (!depth || !ids || !hit || !last_k || !last_w) {
        std::free(depth);
        std::free(ids);
        std::free(hit);
        std::free(last_k);
        std::free(last_w);
        return -1;
    }

    const double* coords[3] = {rx, ry, rz};
    const double half = static_cast<double>(resolution) * 0.5;
    const double res_d = static_cast<double>(resolution);
    const double frust_mul = 1.0 + 2.0 / half;
    const double slack_mul = 1.0 - tiny_slack;
    constexpr int faces[6][2] = {{0, 1}, {0, -1}, {1, 1}, {1, -1}, {2, 1}, {2, -1}};

    auto raster_one = [&](const double p[3][3], int64_t tri_idx) {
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
        // Track last bbox-valid part's centroid pixel + max w for tiny-triangle test.
        // Match std::trunc(c) in [0, res_d) exactly: trunc(x) == 0 for x in (-1, 1).
        const double cx_raw = (px + qx + r_x) / 3.0;
        const double cy_raw = (py + qy + r_y) / 3.0;
        if (cx_raw > -1.0 && cx_raw < res_d && cy_raw > -1.0 && cy_raw < res_d) {
            last_k[tri_idx] = static_cast<int64_t>(static_cast<int32_t>(cy_raw)) * resolution +
                              static_cast<int64_t>(static_cast<int32_t>(cx_raw));
            last_w[tri_idx] = w_max;
        }

        const double area = (qx - px) * (r_y - py) - (qy - py) * (r_x - px);
        if (std::fabs(area) < 1e-12) return;

        const bool pos_area = area > 0.0;
        const double area_lim = area * (1.0 + 1e-12);
        const double w_max_pad = w_max * (1.0 + 1e-12);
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
            for (int32_t x = xl; x < xh; ++x) {
                if (cov && w_max_pad <= drow[x]) continue;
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
                    drow[x] = w;
                    irow[x] = tri_idx;
                }
            }
        }
        if (cov) hit[tri_idx] = 1;
    };

    for (int f = 0; f < 6; ++f) {
        const int axis = faces[f][0];
        const int sign = faces[f][1];
        const int u_axis = (axis == 0) ? 1 : 0;
        const int v_axis = (axis == 2) ? 1 : 2;
        const double* u_all = coords[u_axis];
        const double* v_all = coords[v_axis];
        const double* a_all = coords[axis];

        std::memset(depth, 0, static_cast<size_t>(npix) * sizeof(double));
        for (int64_t i = 0; i < npix; ++i) ids[i] = -1;
        std::memset(hit, 0, static_cast<size_t>(n_tris));
        for (int64_t i = 0; i < n_tris; ++i) last_k[i] = -1;

        for (int64_t t = 0; t < n_tris; ++t) {
            if (glass[t]) continue;
            const int64_t o = t * 3;
            const double z0 = sign == 1 ? a_all[o + 0] : -a_all[o + 0];
            const double z1 = sign == 1 ? a_all[o + 1] : -a_all[o + 1];
            const double z2 = sign == 1 ? a_all[o + 2] : -a_all[o + 2];
            if (std::max(std::max(z0, z1), z2) < near_plane) continue;

            const double u0 = u_all[o + 0], u1 = u_all[o + 1], u2 = u_all[o + 2];
            const double v0 = v_all[o + 0], v1 = v_all[o + 1], v2 = v_all[o + 2];

            if (std::min(std::min(z0, z1), z2) >= near_plane) {
                const double zm0 = z0 * frust_mul, zm1 = z1 * frust_mul, zm2 = z2 * frust_mul;
                if ((u0 < -zm0 && u1 < -zm1 && u2 < -zm2) ||
                    (u0 > zm0 && u1 > zm1 && u2 > zm2) ||
                    (v0 < -zm0 && v1 < -zm1 && v2 < -zm2) ||
                    (v0 > zm0 && v1 > zm1 && v2 > zm2)) {
                    continue;
                }
#if DSFF_HAS_SSE2
                const __m128d vhalf = _mm_set1_pd(half);
                const __m128d uv0 = _mm_div_pd(_mm_mul_pd(vhalf, _mm_set_pd(v0, u0)), _mm_set1_pd(z0));
                const __m128d uv1 = _mm_div_pd(_mm_mul_pd(vhalf, _mm_set_pd(v1, u1)), _mm_set1_pd(z1));
                const __m128d uv2 = _mm_div_pd(_mm_mul_pd(vhalf, _mm_set_pd(v2, u2)), _mm_set1_pd(z2));
                const __m128d w01 = _mm_div_pd(_mm_set1_pd(1.0), _mm_set_pd(z1, z0));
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
                raster_one(p, t);
            } else {
                // Near-plane Sutherland-Hodgman clip, exact match to _clip_near_many.
                const double face[3][3] = {{u0, v0, z0}, {u1, v1, z1}, {u2, v2, z2}};
                const bool ins[3] = {z0 >= near_plane, z1 >= near_plane, z2 >= near_plane};
                double poly[4][3];
                int np = 0;
                for (int i = 0; i < 3; ++i) {
                    const int j = (i + 1) % 3;
                    if (ins[i]) {
                        poly[np][0] = face[i][0];
                        poly[np][1] = face[i][1];
                        poly[np][2] = face[i][2];
                        ++np;
                    }
                    if (ins[i] != ins[j]) {
                        const double frac = (near_plane - face[i][2]) / (face[j][2] - face[i][2]);
                        poly[np][0] = face[i][0] + (face[j][0] - face[i][0]) * frac;
                        poly[np][1] = face[i][1] + (face[j][1] - face[i][1]) * frac;
                        poly[np][2] = face[i][2] + (face[j][2] - face[i][2]) * frac;
                        ++np;
                    }
                }
                for (int i = 1; i < np - 1; ++i) {
                    const double* q0 = poly[0];
                    const double* q1 = poly[i];
                    const double* q2 = poly[i + 1];
                    double p[3][3] = {
                        {half + half * q0[0] / q0[2], half - half * q0[1] / q0[2], 1.0 / q0[2]},
                        {half + half * q1[0] / q1[2], half - half * q1[1] / q1[2], 1.0 / q1[2]},
                        {half + half * q2[0] / q2[2], half - half * q2[1] / q2[2], 1.0 / q2[2]},
                    };
                    raster_one(p, t);
                }
            }
        }

        for (int64_t k = 0; k < npix; ++k) {
            const int64_t tid = ids[k];
            if (tid >= 0) seen[tid] = 1;
        }
        for (int64_t t = 0; t < n_tris; ++t) {
            const int64_t k = last_k[t];
            if (k >= 0 && !hit[t] && last_w[t] >= depth[k] * slack_mul) {
                seen[t] = 1;
            }
        }
    }

    std::free(depth);
    std::free(ids);
    std::free(hit);
    std::free(last_k);
    std::free(last_w);
    return 0;
}
