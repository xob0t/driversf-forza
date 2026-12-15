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

// Exact bit-for-bit morphological closing over radius (max then min of points within `radius`).
// Uses a 3D spatial cell grid (cell size = margin) with per-cell max/min pruning, matching
// lenses._closing / _neighbours bit-for-bit.
namespace {
struct ClosingItem {
    int32_t cx, cy, cz;
    int64_t orig;
};

struct ClosingRun {
    int32_t cx, cy, cz;
    int32_t start, end;
    double extremum;
};

static inline uint64_t hash_3d(int32_t cx, int32_t cy, int32_t cz) {
    uint64_t h = static_cast<uint64_t>(static_cast<uint32_t>(cx)) * 0x9E3779B185EBCA87ULL;
    h ^= static_cast<uint64_t>(static_cast<uint32_t>(cy)) * 0xC2B2AE3D27D4EB4FULL;
    h ^= static_cast<uint64_t>(static_cast<uint32_t>(cz)) * 0x165667B19E3779F9ULL;
    h ^= h >> 33;
    h *= 0xFF51AFD7ED558CCDULL;
    h ^= h >> 33;
    return h;
}
}  // namespace

DSFF_API int32_t dsff_lenses_closing(
    const double* pos,
    const double* values,
    int64_t n,
    double radius,
    double* out
) {
    if (n <= 0) return 0;
    for (int64_t i = 0; i < n; ++i) {
        if (std::isnan(values[i])) return -2;
    }
    const double inf = HUGE_VAL;
    const double margin = radius * (1.0 + 1e-6);
    const double inv_cell = margin > 0.0 ? (1.0 / margin) : 0.0;

    PodBuf<ClosingItem> items;
    for (int64_t i = 0; i < n; ++i) {
        const double* p = pos + i * 3;
        if (std::isfinite(p[0]) && std::isfinite(p[1]) && std::isfinite(p[2])) {
            ClosingItem it;
            it.cx = static_cast<int32_t>(std::floor(p[0] * inv_cell));
            it.cy = static_cast<int32_t>(std::floor(p[1] * inv_cell));
            it.cz = static_cast<int32_t>(std::floor(p[2] * inv_cell));
            it.orig = i;
            if (!items.push(it)) {
                items.destroy();
                return -1;
            }
        }
    }
    const int64_t nf = items.len;
    if (nf == 0) {
        for (int64_t i = 0; i < n; ++i) out[i] = inf;
        items.destroy();
        return 0;
    }

    std::sort(items.data, items.data + nf, [](const ClosingItem& a, const ClosingItem& b) {
        if (a.cx != b.cx) return a.cx < b.cx;
        if (a.cy != b.cy) return a.cy < b.cy;
        if (a.cz != b.cz) return a.cz < b.cz;
        return a.orig < b.orig;
    });

    double* xs = static_cast<double*>(std::malloc(static_cast<size_t>(nf) * sizeof(double)));
    double* ys = static_cast<double*>(std::malloc(static_cast<size_t>(nf) * sizeof(double)));
    double* zs = static_cast<double*>(std::malloc(static_cast<size_t>(nf) * sizeof(double)));
    double* v0 = static_cast<double*>(std::malloc(static_cast<size_t>(nf) * sizeof(double)));
    double* v1 = static_cast<double*>(std::malloc(static_cast<size_t>(nf) * sizeof(double)));
    double* v2 = static_cast<double*>(std::malloc(static_cast<size_t>(nf) * sizeof(double)));
    if (!xs || !ys || !zs || !v0 || !v1 || !v2) {
        items.destroy();
        std::free(xs);
        std::free(ys);
        std::free(zs);
        std::free(v0);
        std::free(v1);
        std::free(v2);
        return -1;
    }

    PodBuf<ClosingRun> runs;
    int64_t pos_i = 0;
    while (pos_i < nf) {
        int64_t end = pos_i + 1;
        const int32_t cx = items.data[pos_i].cx;
        const int32_t cy = items.data[pos_i].cy;
        const int32_t cz = items.data[pos_i].cz;
        while (end < nf && items.data[end].cx == cx && items.data[end].cy == cy && items.data[end].cz == cz) {
            ++end;
        }
        double cmax = -inf;
        for (int64_t k = pos_i; k < end; ++k) {
            const int64_t idx = items.data[k].orig;
            xs[k] = pos[idx * 3 + 0];
            ys[k] = pos[idx * 3 + 1];
            zs[k] = pos[idx * 3 + 2];
            const double val = values[idx];
            v0[k] = val;
            if (val > cmax || std::isnan(val)) cmax = val;
        }
        ClosingRun r{cx, cy, cz, static_cast<int32_t>(pos_i), static_cast<int32_t>(end), cmax};
        if (!runs.push(r)) {
            runs.destroy();
            items.destroy();
            std::free(xs);
            std::free(ys);
            std::free(zs);
            std::free(v0);
            std::free(v1);
            std::free(v2);
            return -1;
        }
        pos_i = end;
    }

    size_t cap = 16;
    while (cap < static_cast<size_t>(runs.len) * 2) cap <<= 1;
    const size_t mask = cap - 1;
    int32_t* htab = static_cast<int32_t*>(std::malloc(cap * sizeof(int32_t)));
    if (!htab) {
        runs.destroy();
        items.destroy();
        std::free(xs);
        std::free(ys);
        std::free(zs);
        std::free(v0);
        std::free(v1);
        std::free(v2);
        return -1;
    }
    for (size_t i = 0; i < cap; ++i) htab[i] = -1;
    for (int64_t r = 0; r < runs.len; ++r) {
        size_t slot = static_cast<size_t>(hash_3d(runs.data[r].cx, runs.data[r].cy, runs.data[r].cz)) & mask;
        while (htab[slot] != -1) slot = (slot + 1) & mask;
        htab[slot] = static_cast<int32_t>(r);
    }

    auto lookup = [&](int32_t cx, int32_t cy, int32_t cz) -> int32_t {
        size_t slot = static_cast<size_t>(hash_3d(cx, cy, cz)) & mask;
        while (htab[slot] != -1) {
            const int32_t r = htab[slot];
            if (runs.data[r].cx == cx && runs.data[r].cy == cy && runs.data[r].cz == cz) return r;
            slot = (slot + 1) & mask;
        }
        return -1;
    };

    const double r2 = radius * radius;
    const double r2_tol = 1e-12 * r2;

    // Pass 1: dilate (max over neighbours within radius).
    for (int64_t r = 0; r < runs.len; ++r) {
        const ClosingRun& cr = runs.data[r];
        int32_t nbs[27];
        int n_nb = 0;
        for (int dx = -1; dx <= 1; ++dx) {
            for (int dy = -1; dy <= 1; ++dy) {
                for (int dz = -1; dz <= 1; ++dz) {
                    const int32_t nb = lookup(cr.cx + dx, cr.cy + dy, cr.cz + dz);
                    if (nb >= 0) nbs[n_nb++] = nb;
                }
            }
        }
        // Sort neighbor cells descending by cell max so pruning kicks in immediately.
        for (int a = 1; a < n_nb; ++a) {
            const int32_t key = nbs[a];
            const double kv = runs.data[key].extremum;
            int b = a - 1;
            while (b >= 0 && runs.data[nbs[b]].extremum < kv) {
                nbs[b + 1] = nbs[b];
                --b;
            }
            nbs[b + 1] = key;
        }
        for (int32_t i = cr.start; i < cr.end; ++i) {
            const double xi = xs[i], yi = ys[i], zi = zs[i];
            double best = v0[i];
            for (int ni = 0; ni < n_nb; ++ni) {
                const ClosingRun& nr = runs.data[nbs[ni]];
                if (nr.extremum <= best) break;
                for (int32_t j = nr.start; j < nr.end; ++j) {
                    const double val = v0[j];
                    if (val <= best) continue;
                    const double dx = xi - xs[j];
                    const double dy = yi - ys[j];
                    const double dz = zi - zs[j];
                    const double d2 = (dx * dx + dy * dy) + dz * dz;
                    bool near = d2 < r2;
                    if (std::fabs(d2 - r2) <= r2_tol) near = std::sqrt(d2) < radius;
                    if (near) best = val;
                }
            }
            v1[i] = best;
        }
    }

    // Recompute per-cell minimum of v1 for Pass 2.
    for (int64_t r = 0; r < runs.len; ++r) {
        ClosingRun& cr = runs.data[r];
        double cmin = inf;
        for (int32_t k = cr.start; k < cr.end; ++k) {
            if (v1[k] < cmin || std::isnan(v1[k])) cmin = v1[k];
        }
        cr.extremum = cmin;
    }

    // Pass 2: erode (min over neighbours within radius).
    for (int64_t r = 0; r < runs.len; ++r) {
        const ClosingRun& cr = runs.data[r];
        int32_t nbs[27];
        int n_nb = 0;
        for (int dx = -1; dx <= 1; ++dx) {
            for (int dy = -1; dy <= 1; ++dy) {
                for (int dz = -1; dz <= 1; ++dz) {
                    const int32_t nb = lookup(cr.cx + dx, cr.cy + dy, cr.cz + dz);
                    if (nb >= 0) nbs[n_nb++] = nb;
                }
            }
        }
        // Sort neighbor cells ascending by cell min so pruning kicks in immediately.
        for (int a = 1; a < n_nb; ++a) {
            const int32_t key = nbs[a];
            const double kv = runs.data[key].extremum;
            int b = a - 1;
            while (b >= 0 && runs.data[nbs[b]].extremum > kv) {
                nbs[b + 1] = nbs[b];
                --b;
            }
            nbs[b + 1] = key;
        }
        for (int32_t i = cr.start; i < cr.end; ++i) {
            const double xi = xs[i], yi = ys[i], zi = zs[i];
            double best = v1[i];
            for (int ni = 0; ni < n_nb; ++ni) {
                const ClosingRun& nr = runs.data[nbs[ni]];
                if (nr.extremum >= best) break;
                for (int32_t j = nr.start; j < nr.end; ++j) {
                    const double val = v1[j];
                    if (val >= best) continue;
                    const double dx = xi - xs[j];
                    const double dy = yi - ys[j];
                    const double dz = zi - zs[j];
                    const double d2 = (dx * dx + dy * dy) + dz * dz;
                    bool near = d2 < r2;
                    if (std::fabs(d2 - r2) <= r2_tol) near = std::sqrt(d2) < radius;
                    if (near) best = val;
                }
            }
            v2[i] = best;
        }
    }

    for (int64_t i = 0; i < n; ++i) out[i] = inf;
    for (int64_t k = 0; k < nf; ++k) out[items.data[k].orig] = v2[k];

    std::free(htab);
    runs.destroy();
    items.destroy();
    std::free(xs);
    std::free(ys);
    std::free(zs);
    std::free(v0);
    std::free(v1);
    std::free(v2);
    return 0;
}
