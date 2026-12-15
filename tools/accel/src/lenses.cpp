#include "accel.h"

#include <algorithm>
#include <cmath>

// Exact bit-for-bit sparse Moller-Trumbore intersection matching lenses._intersect_sparse.
// origins, dirs: (n, 3) float64
// v0, e1, e2, lo, hi: (m, 3) float64
// Returns hit count (>= 0) or -1 on allocation failure. Output buffers freed via dsff_accel_free.
DSFF_API int64_t dsff_lenses_intersect(
    const double* origins,
    const double* dirs,
    int64_t n,
    const double* v0,
    const double* e1,
    const double* e2,
    const double* lo,
    const double* hi,
    int64_t m,
    double ray_depth,
    double group_margin,
    int64_t** ray_idx_out,
    int64_t** tri_idx_out,
    double** t_out,
    double** u_out,
    double** v_out
) {
    if (n <= 0 || m <= 0) {
        *ray_idx_out = nullptr;
        *tri_idx_out = nullptr;
        *t_out = nullptr;
        *u_out = nullptr;
        *v_out = nullptr;
        return 0;
    }

    // Compute global ray segment bounds across all finite ray endpoints.
    double u_lo[3] = {1e300, 1e300, 1e300};
    double u_hi[3] = {-1e300, -1e300, -1e300};
    bool has_fin = false;
    for (int64_t i = 0; i < n; ++i) {
        const double* o = origins + i * 3;
        const double* d = dirs + i * 3;
        if (std::isfinite(o[0]) && std::isfinite(o[1]) && std::isfinite(o[2])) {
            has_fin = true;
            for (int a = 0; a < 3; ++a) {
                if (o[a] < u_lo[a]) u_lo[a] = o[a];
                if (o[a] > u_hi[a]) u_hi[a] = o[a];
            }
        }
        const double ex = o[0] + d[0] * ray_depth;
        const double ey = o[1] + d[1] * ray_depth;
        const double ez = o[2] + d[2] * ray_depth;
        if (std::isfinite(ex) && std::isfinite(ey) && std::isfinite(ez)) {
            has_fin = true;
            const double ep[3] = {ex, ey, ez};
            for (int a = 0; a < 3; ++a) {
                if (ep[a] < u_lo[a]) u_lo[a] = ep[a];
                if (ep[a] > u_hi[a]) u_hi[a] = ep[a];
            }
        }
    }
    for (int a = 0; a < 3; ++a) {
        u_lo[a] -= group_margin;
        u_hi[a] += group_margin;
    }

    // Filter candidate triangles intersecting global ray AABB (or with non-finite bounds).
    PodBuf<int64_t> cand;
    PodBuf<uint8_t> cand_odd;
    for (int64_t j = 0; j < m; ++j) {
        const double* lj = lo + j * 3;
        const double* hj = hi + j * 3;
        const bool is_odd = !(std::isfinite(lj[0]) && std::isfinite(lj[1]) && std::isfinite(lj[2]) &&
                              std::isfinite(hj[0]) && std::isfinite(hj[1]) && std::isfinite(hj[2]));
        bool keep = is_odd;
        if (!keep && has_fin) {
            keep = (hj[0] >= u_lo[0] && hj[1] >= u_lo[1] && hj[2] >= u_lo[2] &&
                    lj[0] <= u_hi[0] && lj[1] <= u_hi[1] && lj[2] <= u_hi[2]);
        }
        if (keep) {
            if (!cand.push(j) || !cand_odd.push(is_odd ? 1 : 0)) {
                cand.destroy();
                cand_odd.destroy();
                return -1;
            }
        }
    }

    if (cand.len == 0) {
        cand.destroy();
        cand_odd.destroy();
        *ray_idx_out = nullptr;
        *tri_idx_out = nullptr;
        *t_out = nullptr;
        *u_out = nullptr;
        *v_out = nullptr;
        return 0;
    }

    PodBuf<int64_t> out_i, out_j;
    PodBuf<double> out_t, out_u, out_v;
    PodBuf<int64_t> grp_cands;
    constexpr int64_t RAY_GROUP = 32;

    for (int64_t g0 = 0; g0 < n; g0 += RAY_GROUP) {
        const int64_t g1 = std::min(n, g0 + RAY_GROUP);
        double g_lo[3] = {1e300, 1e300, 1e300};
        double g_hi[3] = {-1e300, -1e300, -1e300};
        bool g_fin = false;
        for (int64_t i = g0; i < g1; ++i) {
            const double* o = origins + i * 3;
            const double* d = dirs + i * 3;
            if (std::isfinite(o[0]) && std::isfinite(o[1]) && std::isfinite(o[2])) {
                g_fin = true;
                for (int a = 0; a < 3; ++a) {
                    if (o[a] < g_lo[a]) g_lo[a] = o[a];
                    if (o[a] > g_hi[a]) g_hi[a] = o[a];
                }
            }
            const double ep[3] = {o[0] + d[0] * ray_depth, o[1] + d[1] * ray_depth, o[2] + d[2] * ray_depth};
            if (std::isfinite(ep[0]) && std::isfinite(ep[1]) && std::isfinite(ep[2])) {
                g_fin = true;
                for (int a = 0; a < 3; ++a) {
                    if (ep[a] < g_lo[a]) g_lo[a] = ep[a];
                    if (ep[a] > g_hi[a]) g_hi[a] = ep[a];
                }
            }
        }
        for (int a = 0; a < 3; ++a) {
            g_lo[a] -= group_margin;
            g_hi[a] += group_margin;
        }

        grp_cands.len = 0;
        for (int64_t c = 0; c < cand.len; ++c) {
            const int64_t j = cand.data[c];
            bool keep = cand_odd.data[c] != 0;
            if (!keep && g_fin) {
                const double* lj = lo + j * 3;
                const double* hj = hi + j * 3;
                keep = (hj[0] >= g_lo[0] && hj[1] >= g_lo[1] && hj[2] >= g_lo[2] &&
                        lj[0] <= g_hi[0] && lj[1] <= g_hi[1] && lj[2] <= g_hi[2]);
            }
            if (keep) {
                if (!grp_cands.push(j)) {
                    cand.destroy();
                    cand_odd.destroy();
                    grp_cands.destroy();
                    out_i.destroy();
                    out_j.destroy();
                    out_t.destroy();
                    out_u.destroy();
                    out_v.destroy();
                    return -1;
                }
            }
        }
        if (grp_cands.len == 0) continue;

        for (int64_t i = g0; i < g1; ++i) {
            const double ox = origins[i * 3 + 0];
            const double oy = origins[i * 3 + 1];
            const double oz = origins[i * 3 + 2];
            const double dx = dirs[i * 3 + 0];
            const double dy = dirs[i * 3 + 1];
            const double dz = dirs[i * 3 + 2];
            const double ex = ox + dx * ray_depth;
            const double ey = oy + dy * ray_depth;
            const double ez = oz + dz * ray_depth;
            const bool r_fin = std::isfinite(ox) && std::isfinite(oy) && std::isfinite(oz) &&
                               std::isfinite(ex) && std::isfinite(ey) && std::isfinite(ez);
            const double rlo0 = std::min(ox, ex) - group_margin;
            const double rlo1 = std::min(oy, ey) - group_margin;
            const double rlo2 = std::min(oz, ez) - group_margin;
            const double rhi0 = std::max(ox, ex) + group_margin;
            const double rhi1 = std::max(oy, ey) + group_margin;
            const double rhi2 = std::max(oz, ez) + group_margin;

            for (int64_t gc = 0; gc < grp_cands.len; ++gc) {
                const int64_t j = grp_cands.data[gc];
                if (r_fin) {
                    const double* lj = lo + j * 3;
                    const double* hj = hi + j * 3;
                    if (hj[0] < rlo0 || lj[0] > rhi0 ||
                        hj[1] < rlo1 || lj[1] > rhi1 ||
                        hj[2] < rlo2 || lj[2] > rhi2) {
                        continue;
                    }
                }
                const double ax = e1[j * 3 + 0], ay = e1[j * 3 + 1], az = e1[j * 3 + 2];
                const double bx = e2[j * 3 + 0], by = e2[j * 3 + 1], bz = e2[j * 3 + 2];
                const double px = dy * bz - dz * by;
                const double py = dz * bx - dx * bz;
                const double pz = dx * by - dy * bx;
                const double det = (ax * px + ay * py) + az * pz;
                if (!(std::fabs(det) > 1e-12)) continue;
                const double inv = 1.0 / det;
                const double sx = ox - v0[j * 3 + 0];
                const double sy = oy - v0[j * 3 + 1];
                const double sz = oz - v0[j * 3 + 2];
                const double u = ((sx * px + sy * py) + sz * pz) * inv;
                if (!(u >= 0.0 && u <= 1.0)) continue;
                const double qx = sy * az - sz * ay;
                const double qy = sz * ax - sx * az;
                const double qz = sx * ay - sy * ax;
                const double v = ((dx * qx + dy * qy) + dz * qz) * inv;
                if (!(v >= 0.0 && (u + v) <= 1.0)) continue;
                const double t = ((bx * qx + by * qy) + bz * qz) * inv;
                if (!(t > 0.0 && t <= ray_depth)) continue;

                if (!out_i.push(i) || !out_j.push(j) || !out_t.push(t) || !out_u.push(u) || !out_v.push(v)) {
                    cand.destroy();
                    cand_odd.destroy();
                    grp_cands.destroy();
                    out_i.destroy();
                    out_j.destroy();
                    out_t.destroy();
                    out_u.destroy();
                    out_v.destroy();
                    return -1;
                }
            }
        }
    }

    cand.destroy();
    cand_odd.destroy();
    grp_cands.destroy();
    const int64_t hits = out_i.len;
    *ray_idx_out = out_i.release();
    *tri_idx_out = out_j.release();
    *t_out = out_t.release();
    *u_out = out_u.release();
    *v_out = out_v.release();
    return hits;
}
