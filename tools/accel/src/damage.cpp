#include "accel.h"

#include <algorithm>
#include <cmath>
#include <cstdlib>

// Exact bit-for-bit native accelerators for damage/ (core.Grid.nearest_arrays,
// uv.Uv1Field._lookup_group, plan.DamagePlan._votes).
// Compiled under strict IEEE-754 semantics (/fp:precise or -fno-fast-math -ffp-contract=off).

namespace {

inline double closest_on_tri(
    double px, double py, double pz,
    double ax, double ay, double az,
    double bx, double by, double bz,
    double cx, double cy, double cz,
    double abx, double aby, double abz,
    double acx, double acy, double acz,
    double& b0, double& b1, double& b2
) {
    const double apx = px - ax, apy = py - ay, apz = pz - az;
    const double d1 = abx * apx + aby * apy + abz * apz;
    const double d2 = acx * apx + acy * apy + acz * apz;
    if (d1 <= 0.0 && d2 <= 0.0) {
        b0 = 1.0;
        b1 = 0.0;
        b2 = 0.0;
    } else {
        const double bpx = px - bx, bpy = py - by, bpz = pz - bz;
        const double d3 = abx * bpx + aby * bpy + abz * bpz;
        const double d4 = acx * bpx + acy * bpy + acz * bpz;
        const double cpx = px - cx, cpy = py - cy, cpz = pz - cz;
        const double d5 = abx * cpx + aby * cpy + abz * cpz;
        const double d6 = acx * cpx + acy * cpy + acz * cpz;
        if (d3 >= 0.0 && d4 <= d3) {
            b0 = 0.0;
            b1 = 1.0;
            b2 = 0.0;
        } else if (d6 >= 0.0 && d5 <= d6) {
            b0 = 0.0;
            b1 = 0.0;
            b2 = 1.0;
        } else {
            const double vc = d1 * d4 - d3 * d2;
            const double vb = d5 * d2 - d1 * d6;
            const double va = d3 * d6 - d5 * d4;
            if (vc <= 0.0 && d1 >= 0.0 && d3 <= 0.0) {
                const double t = (d1 != d3) ? (d1 / (d1 - d3)) : 0.0;
                b0 = 1.0 - t;
                b1 = t;
                b2 = 0.0;
            } else if (vb <= 0.0 && d2 >= 0.0 && d6 <= 0.0) {
                const double t = (d2 != d6) ? (d2 / (d2 - d6)) : 0.0;
                b0 = 1.0 - t;
                b1 = 0.0;
                b2 = t;
            } else {
                const double e = d4 - d3;
                const double f = d5 - d6;
                if (va <= 0.0 && e >= 0.0 && f >= 0.0) {
                    const double ef = e + f;
                    const double t = (ef != 0.0) ? (e / ef) : 0.0;
                    b0 = 0.0;
                    b1 = 1.0 - t;
                    b2 = t;
                } else {
                    const double denom = va + vb + vc;
                    const double v = (denom != 0.0) ? (vb / denom) : 0.0;
                    const double w = (denom != 0.0) ? (vc / denom) : 0.0;
                    b0 = (1.0 - v) - w;
                    b1 = v;
                    b2 = w;
                }
            }
        }
    }
    const double dx = px - ((b0 * ax + b1 * bx) + b2 * cx);
    const double dy = py - ((b0 * ay + b1 * by) + b2 * cy);
    const double dz = pz - ((b0 * az + b1 * bz) + b2 * cz);
    return (dx * dx + dy * dy) + dz * dz;
}

inline double neumaier3(double a, double b, double c) {
    double total = a;
    double comp = 0.0;
    double t = total + b;
    comp += (std::fabs(total) >= std::fabs(b)) ? ((total - t) + b) : ((b - t) + total);
    total = t;
    t = total + c;
    comp += (std::fabs(total) >= std::fabs(c)) ? ((total - t) + c) : ((c - t) + total);
    total = t;
    return (comp != 0.0 && std::isfinite(comp)) ? (total + comp) : total;
}

inline int64_t floor_div4(int64_t x) {
    return (x >= 0) ? (x >> 2) : -((-x + 3) >> 2);
}

struct DistIdx {
    double d;
    int64_t idx;
};

inline bool dist_idx_less(const DistIdx& a, const DistIdx& b) {
    return (a.d < b.d) || (a.d == b.d && a.idx < b.idx);
}

// Keep top `cap` entries sorted by (d, idx) in `top[0..len)`.
// If an entry is rejected (or evicted), track the smallest rejected distance in `min_rej`.
inline void topk_insert(DistIdx* top, int32_t& len, int32_t cap, double d, int64_t idx, double& min_rej) {
    if (len < cap) {
        int32_t pos = len++;
        while (pos > 0 && (d < top[pos - 1].d || (d == top[pos - 1].d && idx < top[pos - 1].idx))) {
            top[pos] = top[pos - 1];
            --pos;
        }
        top[pos] = {d, idx};
        return;
    }
    const DistIdx& last = top[cap - 1];
    if (d > last.d || (d == last.d && idx >= last.idx)) {
        if (d < min_rej) min_rej = d;
        return;
    }
    if (last.d < min_rej) min_rej = last.d;
    int32_t pos = cap - 1;
    while (pos > 0 && (d < top[pos - 1].d || (d == top[pos - 1].d && idx < top[pos - 1].idx))) {
        top[pos] = top[pos - 1];
        --pos;
    }
    top[pos] = {d, idx};
}

inline int64_t lookup_code_bsearch(const int64_t* codes, int64_t n_cells, int64_t target) {
    int64_t lo = 0, hi = n_cells;
    while (lo < hi) {
        const int64_t mid = lo + ((hi - lo) >> 1);
        if (codes[mid] < target) lo = mid + 1;
        else hi = mid;
    }
    return (lo < n_cells && codes[lo] == target) ? lo : -1;
}

struct GridView {
    const double* pts;
    int64_t n_pts;
    double cell;
    int64_t lo0, lo1, lo2;
    int64_t s0, s1, s2;
    const int64_t* ckeys_s;
    const int64_t* codes_s;
    const int64_t* cstart_s;
    const int64_t* ccount_s;
    int64_t n_cells;
    const int64_t* corder;
    const int32_t* dense;
};

struct GridHandle {
    double* pts;
    int64_t* ckeys_s;
    int64_t* codes_s;
    int64_t* cstart_s;
    int64_t* ccount_s;
    int64_t* corder;
    int32_t* dense;
    GridView view;
};

static int32_t* build_dense_table(
    int64_t n_pts,
    int64_t s0,
    int64_t s1,
    int64_t s2,
    const int64_t* codes_s,
    int64_t n_cells
) {
    constexpr int64_t MAX_DENSE = 2000000;
    if (!(n_pts > 256 && s0 > 0 && s1 > 0 && s2 > 0 && s0 <= MAX_DENSE / s1 && s0 * s1 <= MAX_DENSE / s2)) {
        return nullptr;
    }
    const int64_t dense_n = s0 * s1 * s2;
    int32_t* dense = static_cast<int32_t*>(std::malloc(static_cast<size_t>(dense_n) * sizeof(int32_t)));
    if (!dense) return nullptr;
    std::memset(dense, 0xFF, static_cast<size_t>(dense_n) * sizeof(int32_t));
    for (int64_t ci = 0; ci < n_cells; ++ci) {
        const int64_t code = codes_s[ci];
        if (code >= 0 && code < dense_n) dense[code] = static_cast<int32_t>(ci);
    }
    return dense;
}

static int32_t grid_nearest_impl(
    const GridView& g,
    const double* queries,
    int64_t n_q,
    int32_t k,
    double slack,
    double* out_d,
    int64_t* out_i,
    int64_t* out_c,
    uint8_t* out_slow
) {
    if (g.n_pts <= 0 || n_q <= 0 || k <= 0 || !(std::isfinite(g.cell) && g.cell > 0.0)) return -2;
    if (queries == nullptr || out_d == nullptr || out_i == nullptr || out_c == nullptr || out_slow == nullptr) {
        return -2;
    }
    const int64_t n_pts = g.n_pts;
    const double cell = g.cell;
    const double* pts = g.pts;
    const int64_t lo0 = g.lo0, lo1 = g.lo1, lo2 = g.lo2;
    const int64_t s0 = g.s0, s1 = g.s1, s2 = g.s2;
    const int64_t* ckeys_s = g.ckeys_s;
    const int64_t* codes_s = g.codes_s;
    const int64_t* cstart_s = g.cstart_s;
    const int64_t* ccount_s = g.ccount_s;
    const int64_t n_cells = g.n_cells;
    const int64_t* corder = g.corder;
    const int32_t* dense = g.dense;

    const int32_t want = (k < n_pts) ? k : static_cast<int32_t>(n_pts);
    const int32_t cap = (want + 8 < n_pts) ? (want + 8) : static_cast<int32_t>(n_pts);
    if (cap > 128) return -2;  // fallback to Python for unusually large k

    const int64_t hi0 = lo0 + s0 - 1;
    const int64_t hi1 = lo1 + s1 - 1;
    const int64_t hi2 = lo2 + s2 - 1;
    const double inv_cell = 1.0 / cell;
    const double two_slack = 2.0 * slack;

    // Precompute cell distances buffer for rare far-ring fallback.
    PodBuf<int64_t> cell_ring;
    PodBuf<int32_t> far_order;

    for (int64_t qi = 0; qi < n_q; ++qi) {
        const double qx = queries[qi * 3 + 0];
        const double qy = queries[qi * 3 + 1];
        const double qz = queries[qi * 3 + 2];
        out_slow[qi] = 0;
        if (!(std::isfinite(qx) && std::isfinite(qy) && std::isfinite(qz))) {
            out_slow[qi] = 1;
            out_c[qi] = 0;
            continue;
        }

        DistIdx top[128];
        int32_t len = 0;
        double min_rej = HUGE_VAL;
        bool bad = false;

        if (n_pts <= 256) {
            // Direct scan over all points (matches _nearest_direct).
            for (int64_t pi = 0; pi < n_pts; ++pi) {
                const double dx = qx - pts[pi * 3 + 0];
                const double dy = qy - pts[pi * 3 + 1];
                const double dz = qz - pts[pi * 3 + 2];
                const double d2 = (dx * dx + dy * dy) + dz * dz;
                if (!std::isfinite(d2)) {
                    bad = true;
                    break;
                }
                const double d = std::sqrt(d2);
                topk_insert(top, len, cap, d, pi, min_rej);
            }
            if (!bad && len >= want) {
                const double kth_d = top[want - 1].d;
                if (kth_d > 0.0 && std::fabs(kth_d - std::nearbyint(kth_d / cell) * cell) <= slack) {
                    bad = true;
                }
                if (!bad && min_rej - kth_d <= two_slack) {
                    bad = true;
                }
                if (!bad && len > want && (top[want].d - kth_d) <= two_slack) {
                    const int64_t ref = top[want - 1].idx;
                    const double rx = pts[ref * 3 + 0], ry = pts[ref * 3 + 1], rz = pts[ref * 3 + 2];
                    for (int32_t m = 0; m < len; ++m) {
                        if (std::fabs(top[m].d - kth_d) <= two_slack) {
                            const int64_t oi = top[m].idx;
                            if (pts[oi * 3 + 0] != rx || pts[oi * 3 + 1] != ry || pts[oi * 3 + 2] != rz) {
                                bad = true;
                                break;
                            }
                        }
                    }
                }
            }
        } else {
            const int64_t qk0 = static_cast<int64_t>(std::floor(qx * inv_cell));
            const int64_t qk1 = static_cast<int64_t>(std::floor(qy * inv_cell));
            const int64_t qk2 = static_cast<int64_t>(std::floor(qz * inv_cell));
            const int64_t last_ring = std::max(
                std::max(std::llabs(lo0 - qk0), std::llabs(hi0 - qk0)),
                std::max(
                    std::max(std::llabs(lo1 - qk1), std::llabs(hi1 - qk1)),
                    std::max(std::llabs(lo2 - qk2), std::llabs(hi2 - qk2))
                )
            );
            int64_t visited_pts = 0;
            bool stopped = false;

            auto visit_cell = [&](int64_t ci) {
                const int64_t st = cstart_s[ci];
                const int64_t cnt = ccount_s[ci];
                visited_pts += cnt;
                for (int64_t p = st; p < st + cnt; ++p) {
                    const int64_t pi = corder[p];
                    const double dx = qx - pts[pi * 3 + 0];
                    const double dy = qy - pts[pi * 3 + 1];
                    const double dz = qz - pts[pi * 3 + 2];
                    const double d2 = (dx * dx + dy * dy) + dz * dz;
                    if (!std::isfinite(d2)) {
                        bad = true;
                        return;
                    }
                    const double d = std::sqrt(d2);
                    if (d > 0.0 && std::fabs(d - std::nearbyint(d / cell) * cell) <= slack) {
                        bad = true;
                        return;
                    }
                    topk_insert(top, len, cap, d, pi, min_rej);
                }
            };

            auto check_stop = [&](int64_t r) -> bool {
                if (bad) return true;
                if (visited_pts == n_pts) return true;
                if (len < want) return false;
                return top[want - 1].d <= static_cast<double>(r) * cell - slack;
            };

            int64_t max_shell_r = 0;
            // Visit shells r = 0, 1, 2 (and 3 if dense) directly via O(1) cell lookup.
            const int64_t direct_limit = dense ? 3 : 2;
            for (int64_t r = 0; r <= direct_limit && r <= last_ring; ++r) {
                const int64_t x_lo = std::max(lo0, qk0 - r);
                const int64_t x_hi = std::min(hi0, qk0 + r);
                const int64_t y_lo = std::max(lo1, qk1 - r);
                const int64_t y_hi = std::min(hi1, qk1 + r);
                const int64_t z_lo = std::max(lo2, qk2 - r);
                const int64_t z_hi = std::min(hi2, qk2 + r);
                if (x_lo <= x_hi && y_lo <= y_hi && z_lo <= z_hi) {
                    for (int64_t cx = x_lo; cx <= x_hi && !bad; ++cx) {
                        const bool x_edge = (std::llabs(cx - qk0) == r);
                        const int64_t row_x = (cx - lo0) * s1;
                        for (int64_t cy = y_lo; cy <= y_hi && !bad; ++cy) {
                            const bool xy_edge = x_edge || (std::llabs(cy - qk1) == r);
                            const int64_t row_xy = (row_x + (cy - lo1)) * s2;
                            if (xy_edge) {
                                for (int64_t cz = z_lo; cz <= z_hi && !bad; ++cz) {
                                    const int64_t code = row_xy + (cz - lo2);
                                    const int64_t ci = dense ? static_cast<int64_t>(dense[code])
                                                             : lookup_code_bsearch(codes_s, n_cells, code);
                                    if (ci >= 0) visit_cell(ci);
                                }
                            } else {
                                // Only z = qk2 - r and z = qk2 + r lie on shell r.
                                const int64_t zs[2] = {qk2 - r, qk2 + r};
                                for (int zi = 0; zi < 2 && !bad; ++zi) {
                                    const int64_t cz = zs[zi];
                                    if (cz >= z_lo && cz <= z_hi) {
                                        const int64_t code = row_xy + (cz - lo2);
                                        const int64_t ci = dense ? static_cast<int64_t>(dense[code])
                                                                 : lookup_code_bsearch(codes_s, n_cells, code);
                                        if (ci >= 0) visit_cell(ci);
                                    }
                                }
                            }
                        }
                    }
                }
                max_shell_r = r;
                if (check_stop(r)) {
                    stopped = true;
                    break;
                }
            }

            if (!stopped && !bad) {
                // Far-ring traversal over occupied cells beyond max_shell_r, in ascending ring order.
                if (!cell_ring.reserve(n_cells) || !far_order.reserve(n_cells)) {
                    cell_ring.destroy();
                    far_order.destroy();
                    return -1;
                }
                far_order.len = 0;
                for (int64_t ci = 0; ci < n_cells; ++ci) {
                    const int64_t d0 = std::llabs(ckeys_s[ci * 3 + 0] - qk0);
                    const int64_t d1 = std::llabs(ckeys_s[ci * 3 + 1] - qk1);
                    const int64_t d2 = std::llabs(ckeys_s[ci * 3 + 2] - qk2);
                    const int64_t r = std::max(d0, std::max(d1, d2));
                    cell_ring.data[ci] = r;
                    if (r > max_shell_r) {
                        far_order.data[far_order.len++] = static_cast<int32_t>(ci);
                    }
                }
                const int64_t* cr = cell_ring.data;
                std::sort(far_order.data, far_order.data + far_order.len, [cr](int32_t a, int32_t b) {
                    return cr[a] < cr[b];
                });
                int64_t idx_f = 0;
                while (idx_f < far_order.len && !bad) {
                    const int64_t r = cr[far_order.data[idx_f]];
                    // Empty rings max_shell_r+1 .. r-1: if kth_d <= (r - 1) * cell - slack, stop before ring r.
                    if (r > max_shell_r + 1 && check_stop(r - 1)) {
                        break;
                    }
                    while (idx_f < far_order.len && cr[far_order.data[idx_f]] == r && !bad) {
                        visit_cell(far_order.data[idx_f]);
                        ++idx_f;
                    }
                    max_shell_r = r;
                    if (check_stop(r)) break;
                }
            }

            if (!bad && len >= want) {
                const double kth_d = top[want - 1].d;
                if (min_rej - kth_d <= two_slack) {
                    bad = true;
                } else if (len > want && (top[want].d - kth_d) <= two_slack) {
                    const int64_t ref = top[want - 1].idx;
                    const double rx = pts[ref * 3 + 0], ry = pts[ref * 3 + 1], rz = pts[ref * 3 + 2];
                    for (int32_t m = 0; m < len; ++m) {
                        if (std::fabs(top[m].d - kth_d) <= two_slack) {
                            const int64_t oi = top[m].idx;
                            if (pts[oi * 3 + 0] != rx || pts[oi * 3 + 1] != ry || pts[oi * 3 + 2] != rz) {
                                bad = true;
                                break;
                            }
                        }
                    }
                }
            }
        }

        if (bad || len < want) {
            out_slow[qi] = 1;
            out_c[qi] = 0;
        } else {
            out_c[qi] = want;
            const int64_t base = qi * want;
            for (int32_t j = 0; j < want; ++j) {
                out_d[base + j] = top[j].d;
                out_i[base + j] = top[j].idx;
            }
        }
    }

    cell_ring.destroy();
    far_order.destroy();
    return 0;
}

}  // namespace

// Persistent spatial grid handle avoiding repeated dense-table allocation/fill per query batch.
DSFF_API void* dsff_grid_create(
    const double* pts,
    int64_t n_pts,
    double cell,
    int64_t lo0,
    int64_t lo1,
    int64_t lo2,
    int64_t s0,
    int64_t s1,
    int64_t s2,
    const int64_t* ckeys_s,
    const int64_t* codes_s,
    const int64_t* cstart_s,
    const int64_t* ccount_s,
    int64_t n_cells,
    const int64_t* corder
) {
    if (n_pts <= 0 || n_cells < 0 || n_cells > INT32_MAX || !(std::isfinite(cell) && cell > 0.0)) {
        return nullptr;
    }
    if (pts == nullptr || corder == nullptr) return nullptr;
    if (n_cells > 0 && (ckeys_s == nullptr || codes_s == nullptr || cstart_s == nullptr || ccount_s == nullptr)) {
        return nullptr;
    }
    constexpr size_t MAX_SZ = SIZE_MAX / 24;
    if (static_cast<size_t>(n_pts) > MAX_SZ || static_cast<size_t>(n_cells) > MAX_SZ) {
        return nullptr;
    }

    GridHandle* h = static_cast<GridHandle*>(std::calloc(1, sizeof(GridHandle)));
    if (!h) return nullptr;

    const size_t pts_bytes = static_cast<size_t>(n_pts) * 3 * sizeof(double);
    const size_t ord_bytes = static_cast<size_t>(n_pts) * sizeof(int64_t);
    const size_t ck_bytes = static_cast<size_t>(n_cells) * 3 * sizeof(int64_t);
    const size_t c1_bytes = static_cast<size_t>(n_cells) * sizeof(int64_t);

    h->pts = static_cast<double*>(std::malloc(pts_bytes));
    h->corder = static_cast<int64_t*>(std::malloc(ord_bytes));
    if (n_cells > 0) {
        h->ckeys_s = static_cast<int64_t*>(std::malloc(ck_bytes));
        h->codes_s = static_cast<int64_t*>(std::malloc(c1_bytes));
        h->cstart_s = static_cast<int64_t*>(std::malloc(c1_bytes));
        h->ccount_s = static_cast<int64_t*>(std::malloc(c1_bytes));
    }
    if (!h->pts || !h->corder || (n_cells > 0 && (!h->ckeys_s || !h->codes_s || !h->cstart_s || !h->ccount_s))) {
        std::free(h->pts);
        std::free(h->corder);
        std::free(h->ckeys_s);
        std::free(h->codes_s);
        std::free(h->cstart_s);
        std::free(h->ccount_s);
        std::free(h);
        return nullptr;
    }

    std::memcpy(h->pts, pts, pts_bytes);
    std::memcpy(h->corder, corder, ord_bytes);
    if (n_cells > 0) {
        std::memcpy(h->ckeys_s, ckeys_s, ck_bytes);
        std::memcpy(h->codes_s, codes_s, c1_bytes);
        std::memcpy(h->cstart_s, cstart_s, c1_bytes);
        std::memcpy(h->ccount_s, ccount_s, c1_bytes);
    }
    h->dense = build_dense_table(n_pts, s0, s1, s2, h->codes_s, n_cells);
    h->view = {
        h->pts,
        n_pts,
        cell,
        lo0,
        lo1,
        lo2,
        s0,
        s1,
        s2,
        h->ckeys_s,
        h->codes_s,
        h->cstart_s,
        h->ccount_s,
        n_cells,
        h->corder,
        h->dense,
    };
    return h;
}

DSFF_API int32_t dsff_grid_nearest_handle(
    const void* handle,
    const double* queries,
    int64_t n_q,
    int32_t k,
    double slack,
    double* out_d,
    int64_t* out_i,
    int64_t* out_c,
    uint8_t* out_slow
) {
    if (!handle) return -2;
    const GridHandle* h = static_cast<const GridHandle*>(handle);
    return grid_nearest_impl(h->view, queries, n_q, k, slack, out_d, out_i, out_c, out_slow);
}

DSFF_API void dsff_grid_destroy(void* handle) {
    if (!handle) return;
    GridHandle* h = static_cast<GridHandle*>(handle);
    std::free(h->dense);
    std::free(h->ccount_s);
    std::free(h->cstart_s);
    std::free(h->codes_s);
    std::free(h->ckeys_s);
    std::free(h->corder);
    std::free(h->pts);
    std::free(h);
}

// 1. Exact k-nearest on a 3D spatial grid matching damage.core.Grid.nearest_arrays.
// pts: (n_pts, 3) float64
// ckeys_s: (n_cells, 3) int64 (in sorted code order)
// codes_s: (n_cells,) int64 (strictly increasing linear cell codes)
// cstart_s, ccount_s: (n_cells,) int64 (slices into corder, in sorted code order)
// corder: (n_pts,) int64
// queries: (n_q, 3) float64
// out_d: (n_q * want,) float64; out_i: (n_q * want,) int64; out_c: (n_q,) int64; out_slow: (n_q,) uint8
DSFF_API int32_t dsff_grid_nearest(
    const double* pts,
    int64_t n_pts,
    double cell,
    double slack,
    int64_t lo0,
    int64_t lo1,
    int64_t lo2,
    int64_t s0,
    int64_t s1,
    int64_t s2,
    const int64_t* ckeys_s,
    const int64_t* codes_s,
    const int64_t* cstart_s,
    const int64_t* ccount_s,
    int64_t n_cells,
    const int64_t* corder,
    const double* queries,
    int64_t n_q,
    int32_t k,
    double* out_d,
    int64_t* out_i,
    int64_t* out_c,
    uint8_t* out_slow
) {
    if (n_pts <= 0 || n_q <= 0 || k <= 0 || !(std::isfinite(cell) && cell > 0.0)) return -2;
    const int32_t want = (k < n_pts) ? k : static_cast<int32_t>(n_pts);
    const int32_t cap = (want + 8 < n_pts) ? (want + 8) : static_cast<int32_t>(n_pts);
    if (cap > 128) return -2;

    int32_t* dense = build_dense_table(n_pts, s0, s1, s2, codes_s, n_cells);
    const GridView gv{
        pts, n_pts, cell, lo0, lo1, lo2, s0, s1, s2, ckeys_s, codes_s, cstart_s, ccount_s, n_cells, corder, dense,
    };
    const int32_t rc = grid_nearest_impl(gv, queries, n_q, k, slack, out_d, out_i, out_c, out_slow);
    std::free(dense);
    return rc;
}

// 2. Exact UV1 closest-triangle scoring + Neumaier3 interpolation matching damage.uv.Uv1Field._lookup_group.
// corners: (n_tris, 9) [ax,ay,az,bx,by,bz,cx,cy,cz]
// edges: (n_tris, 6) [abx,aby,abz,acx,acy,acz]
// tnormals: (n_tris, 3) [nx,ny,nz]
// tuvs: (n_tris, 6) [u0,u1,u2,v0,v1,v2]
// q_pts: (n_q, 3); has_nrm: (n_q,) uint8; nrm_pts: (n_q, 3)
// tri_idx: (sum(lens),) int64; lens: (n_q,) int64
// out_u, out_v: (n_q,) float64; out_tri: (n_q,) int64; out_bad: (n_q,) uint8
DSFF_API int32_t dsff_uv1_lookup(
    const double* corners,
    const double* edges,
    const double* tnormals,
    const double* tuvs,
    int64_t n_tris,
    const double* q_pts,
    const uint8_t* has_nrm,
    const double* nrm_pts,
    const int64_t* tri_idx,
    const int64_t* lens,
    int64_t n_q,
    double facing_weight,
    double* out_u,
    double* out_v,
    int64_t* out_tri,
    uint8_t* out_bad
) {
    if (n_q <= 0) return 0;
    if (n_tris <= 0) return -2;

    int64_t pos = 0;
    for (int64_t qi = 0; qi < n_q; ++qi) {
        const int64_t cnt = lens[qi];
        const double px = q_pts[qi * 3 + 0];
        const double py = q_pts[qi * 3 + 1];
        const double pz = q_pts[qi * 3 + 2];
        const bool has = has_nrm[qi] != 0;
        const double nx = nrm_pts[qi * 3 + 0];
        const double ny = nrm_pts[qi * 3 + 1];
        const double nz = nrm_pts[qi * 3 + 2];

        double best_score = HUGE_VAL;
        double wb0 = 0.0, wb1 = 0.0, wb2 = 0.0;
        int64_t win_t = -1;
        bool bad = (cnt <= 0);

        for (int64_t c = 0; c < cnt; ++c) {
            const int64_t ti = tri_idx[pos + c];
            const double* co = corners + ti * 9;
            const double* ed = edges + ti * 6;
            const double* tn = tnormals + ti * 3;
            double b0, b1, b2;
            const double d = closest_on_tri(
                px, py, pz,
                co[0], co[1], co[2],
                co[3], co[4], co[5],
                co[6], co[7], co[8],
                ed[0], ed[1], ed[2],
                ed[3], ed[4], ed[5],
                b0, b1, b2
            );
            const double dot = (nx * tn[0] + ny * tn[1]) + nz * tn[2];
            const double score = std::sqrt(d) + (has ? facing_weight * (1.0 - dot) : 0.0);
            if (!std::isfinite(score)) {
                bad = true;
            } else if (win_t < 0 || score < best_score) {
                best_score = score;
                win_t = ti;
                wb0 = b0;
                wb1 = b1;
                wb2 = b2;
            }
        }
        pos += cnt;

        if (bad || win_t < 0) {
            out_bad[qi] = 1;
            out_tri[qi] = -1;
            out_u[qi] = 0.0;
            out_v[qi] = 0.0;
        } else {
            out_bad[qi] = 0;
            out_tri[qi] = win_t;
            const double* uv = tuvs + win_t * 6;
            out_u[qi] = neumaier3(wb0 * uv[0], wb1 * uv[1], wb2 * uv[2]);
            out_v[qi] = neumaier3(wb0 * uv[3], wb1 * uv[4], wb2 * uv[5]);
        }
    }
    return 0;
}

// 3. Exact triangle-box Chebyshev-ring panel voting matching damage.plan.DamagePlan._votes.
// corners: (n_tris, 9); edges: (n_tris, 6); tnormals: (n_tris, 3)
// lo, hi: (n_tris, 3) int64; rank, pair_id: (n_tris,) int32
// q_pts: (n_q, 3); has_nrm: (n_q,) uint8; nrm_pts: (n_q, 3)
// out_pair: (n_q,) int32 (-1 if None); out_slow: (n_q,) uint8 (1 if fallback to _vote needed)
DSFF_API int32_t dsff_damage_votes(
    const double* corners,
    const double* edges,
    const double* tnormals,
    const int64_t* lo,
    const int64_t* hi,
    const int32_t* rank,
    const int32_t* pair_id,
    int64_t n_tris,
    const double* q_pts,
    const uint8_t* has_nrm,
    const double* nrm_pts,
    int64_t n_q,
    double cell,
    double facing_weight,
    int32_t has_reach,
    double reach,
    int32_t* out_pair,
    uint8_t* out_slow
) {
    if (n_q <= 0) return 0;
    if (n_tris <= 0 || !(std::isfinite(cell) && cell > 0.0)) {
        for (int64_t i = 0; i < n_q; ++i) {
            out_pair[i] = -1;
            out_slow[i] = 0;
        }
        return 0;
    }

    // Build a coarse 4x4x4-cell block CSR index over the triangles' cell bounding boxes.
    int64_t blo_min[3] = {floor_div4(lo[0]), floor_div4(lo[1]), floor_div4(lo[2])};
    int64_t bhi_max[3] = {floor_div4(hi[0]), floor_div4(hi[1]), floor_div4(hi[2])};
    for (int64_t t = 1; t < n_tris; ++t) {
        for (int a = 0; a < 3; ++a) {
            const int64_t bl = floor_div4(lo[t * 3 + a]);
            const int64_t bh = floor_div4(hi[t * 3 + a]);
            if (bl < blo_min[a]) blo_min[a] = bl;
            if (bh > bhi_max[a]) bhi_max[a] = bh;
        }
    }
    const int64_t bs0 = bhi_max[0] - blo_min[0] + 1;
    const int64_t bs1 = bhi_max[1] - blo_min[1] + 1;
    const int64_t bs2 = bhi_max[2] - blo_min[2] + 1;
    constexpr int64_t MAX_BLOCKS = 262144;
    const bool use_blocks = (bs0 > 0 && bs1 > 0 && bs2 > 0 && bs0 <= MAX_BLOCKS / bs1 && bs0 * bs1 <= MAX_BLOCKS / bs2);
    int64_t n_blocks = use_blocks ? (bs0 * bs1 * bs2) : 0;

    int32_t* blk_head = nullptr;
    int32_t* blk_items = nullptr;
    uint32_t* seen_gen = nullptr;
    if (use_blocks) {
        blk_head = static_cast<int32_t*>(std::calloc(static_cast<size_t>(n_blocks + 1), sizeof(int32_t)));
        seen_gen = static_cast<uint32_t*>(std::calloc(static_cast<size_t>(n_tris), sizeof(uint32_t)));
        if (!blk_head || !seen_gen) {
            std::free(blk_head);
            std::free(seen_gen);
            return -1;
        }
        int64_t total_refs = 0;
        for (int64_t t = 0; t < n_tris; ++t) {
            const int64_t x0 = floor_div4(lo[t * 3 + 0]) - blo_min[0];
            const int64_t x1 = floor_div4(hi[t * 3 + 0]) - blo_min[0];
            const int64_t y0 = floor_div4(lo[t * 3 + 1]) - blo_min[1];
            const int64_t y1 = floor_div4(hi[t * 3 + 1]) - blo_min[1];
            const int64_t z0 = floor_div4(lo[t * 3 + 2]) - blo_min[2];
            const int64_t z1 = floor_div4(hi[t * 3 + 2]) - blo_min[2];
            total_refs += (x1 - x0 + 1) * (y1 - y0 + 1) * (z1 - z0 + 1);
            for (int64_t bx = x0; bx <= x1; ++bx) {
                for (int64_t by = y0; by <= y1; ++by) {
                    const int64_t base = (bx * bs1 + by) * bs2;
                    for (int64_t bz = z0; bz <= z1; ++bz) {
                        blk_head[base + bz + 1]++;
                    }
                }
            }
        }
        for (int64_t b = 1; b <= n_blocks; ++b) {
            blk_head[b] += blk_head[b - 1];
        }
        blk_items = static_cast<int32_t*>(std::malloc(static_cast<size_t>(total_refs > 0 ? total_refs : 1) * sizeof(int32_t)));
        int32_t* blk_cur = static_cast<int32_t*>(std::malloc(static_cast<size_t>(n_blocks) * sizeof(int32_t)));
        if (!blk_items || !blk_cur) {
            std::free(blk_head);
            std::free(blk_items);
            std::free(blk_cur);
            std::free(seen_gen);
            return -1;
        }
        std::memcpy(blk_cur, blk_head, static_cast<size_t>(n_blocks) * sizeof(int32_t));
        for (int64_t t = 0; t < n_tris; ++t) {
            const int64_t x0 = floor_div4(lo[t * 3 + 0]) - blo_min[0];
            const int64_t x1 = floor_div4(hi[t * 3 + 0]) - blo_min[0];
            const int64_t y0 = floor_div4(lo[t * 3 + 1]) - blo_min[1];
            const int64_t y1 = floor_div4(hi[t * 3 + 1]) - blo_min[1];
            const int64_t z0 = floor_div4(lo[t * 3 + 2]) - blo_min[2];
            const int64_t z1 = floor_div4(hi[t * 3 + 2]) - blo_min[2];
            for (int64_t bx = x0; bx <= x1; ++bx) {
                for (int64_t by = y0; by <= y1; ++by) {
                    const int64_t base = (bx * bs1 + by) * bs2;
                    for (int64_t bz = z0; bz <= z1; ++bz) {
                        blk_items[blk_cur[base + bz]++] = static_cast<int32_t>(t);
                    }
                }
            }
        }
        std::free(blk_cur);
    }

    struct VoteCand {
        double score;
        int32_t rank;
        int32_t pair;
        int32_t dlo;
        int32_t dhi;
    };
    PodBuf<VoteCand> cands;
    PodBuf<VoteCand> active;
    uint32_t gen = 0;
    const double inv_cell = 1.0 / cell;
    double limit[8];
    for (int r = 0; r < 8; ++r) limit[r] = static_cast<double>(r) * cell;
    static const int32_t RMAX_STEPS[5] = {0, 1, 2, 3, 7};

    for (int64_t qi = 0; qi < n_q; ++qi) {
        const double px = q_pts[qi * 3 + 0];
        const double py = q_pts[qi * 3 + 1];
        const double pz = q_pts[qi * 3 + 2];
        const bool has = has_nrm[qi] != 0;
        const double nx = nrm_pts[qi * 3 + 0];
        const double ny = nrm_pts[qi * 3 + 1];
        const double nz = nrm_pts[qi * 3 + 2];
        out_pair[qi] = -1;
        out_slow[qi] = 0;
        if (!(std::isfinite(px) && std::isfinite(py) && std::isfinite(pz))) {
            out_slow[qi] = 1;
            continue;
        }
        const int64_t qk0 = static_cast<int64_t>(std::floor(px * inv_cell));
        const int64_t qk1 = static_cast<int64_t>(std::floor(py * inv_cell));
        const int64_t qk2 = static_cast<int64_t>(std::floor(pz * inv_cell));

        cands.len = 0;
        if (use_blocks) {
            if (++gen == 0) {
                std::memset(seen_gen, 0, static_cast<size_t>(n_tris) * sizeof(uint32_t));
                gen = 1;
            }
        }

        bool bad = false;
        int32_t stop_r = -1;
        int32_t prev_rmax = -1;

        for (int step = 0; step < 5; ++step) {
            const int32_t rmax = RMAX_STEPS[step];
            const double lim_rmax = limit[rmax];

            auto eval_tri = [&](int64_t t) {
                const int64_t dl0 = lo[t * 3 + 0] - qk0;
                const int64_t dh0 = qk0 - hi[t * 3 + 0];
                const int64_t dl1 = lo[t * 3 + 1] - qk1;
                const int64_t dh1 = qk1 - hi[t * 3 + 1];
                const int64_t dl2 = lo[t * 3 + 2] - qk2;
                const int64_t dh2 = qk2 - hi[t * 3 + 2];
                const int64_t dmin = std::max<int64_t>(
                    0, std::max(std::max(dl0, dh0), std::max(std::max(dl1, dh1), std::max(dl2, dh2)))
                );
                if (dmin > rmax) return;
                if (!use_blocks && dmin <= prev_rmax) return;
                if (use_blocks) {
                    if (seen_gen[t] == gen) return;
                    seen_gen[t] = gen;
                }
                const int64_t dmax = std::max(
                    std::max(std::llabs(dl0), std::llabs(dh0)),
                    std::max(std::max(std::llabs(dl1), std::llabs(dh1)), std::max(std::llabs(dl2), std::llabs(dh2)))
                );
                const double* co = corners + t * 9;
                const double* ed = edges + t * 6;
                const double* tn = tnormals + t * 3;
                double b0, b1, b2;
                const double d = closest_on_tri(
                    px, py, pz,
                    co[0], co[1], co[2],
                    co[3], co[4], co[5],
                    co[6], co[7], co[8],
                    ed[0], ed[1], ed[2],
                    ed[3], ed[4], ed[5],
                    b0, b1, b2
                );
                const double dot = (nx * tn[0] + ny * tn[1]) + nz * tn[2];
                const double score = std::sqrt(d) + (has ? facing_weight * (1.0 - dot) : 0.0);
                if (!std::isfinite(score)) {
                    bad = true;
                    return;
                }
                const int32_t dhi_c = dmax > 7 ? 7 : static_cast<int32_t>(dmax);
                cands.push({score, rank[t], pair_id[t], static_cast<int32_t>(dmin), dhi_c});
            };

            if (use_blocks) {
                const int64_t bx0 = std::max<int64_t>(0, floor_div4(qk0 - rmax) - blo_min[0]);
                const int64_t bx1 = std::min<int64_t>(bs0 - 1, floor_div4(qk0 + rmax) - blo_min[0]);
                const int64_t by0 = std::max<int64_t>(0, floor_div4(qk1 - rmax) - blo_min[1]);
                const int64_t by1 = std::min<int64_t>(bs1 - 1, floor_div4(qk1 + rmax) - blo_min[1]);
                const int64_t bz0 = std::max<int64_t>(0, floor_div4(qk2 - rmax) - blo_min[2]);
                const int64_t bz1 = std::min<int64_t>(bs2 - 1, floor_div4(qk2 + rmax) - blo_min[2]);
                for (int64_t bx = bx0; bx <= bx1 && !bad; ++bx) {
                    for (int64_t by = by0; by <= by1 && !bad; ++by) {
                        const int64_t base = (bx * bs1 + by) * bs2;
                        for (int64_t bz = bz0; bz <= bz1 && !bad; ++bz) {
                            const int64_t bid = base + bz;
                            const int32_t st = blk_head[bid];
                            const int32_t en = blk_head[bid + 1];
                            for (int32_t p = st; p < en && !bad; ++p) {
                                eval_tri(blk_items[p]);
                            }
                        }
                    }
                }
            } else {
                for (int64_t t = 0; t < n_tris && !bad; ++t) {
                    eval_tri(t);
                }
            }
            if (bad) break;

            // Check stop rings r = prev_rmax + 1 .. rmax.
            // Because we checked prev_rmax earlier and none stopped, only r > prev_rmax can stop now.
            for (int32_t r = prev_rmax + 1; r <= rmax; ++r) {
                const double lim_r = limit[r];
                int32_t cnt_r = 0;
                for (int64_t c = 0; c < cands.len; ++c) {
                    const VoteCand& vc = cands.data[c];
                    if (vc.score <= lim_r && vc.dlo <= r) {
                        const int32_t m = ((vc.dhi < r) ? vc.dhi : r) - vc.dlo + 1;
                        if (m > 0) {
                            cnt_r += m;
                            if (cnt_r >= 3) break;
                        }
                    }
                }
                if (cnt_r >= 3) {
                    stop_r = r;
                    break;
                }
            }
            (void)lim_rmax;
            prev_rmax = rmax;
            if (stop_r >= 0) break;
        }

        if (bad || stop_r < 0) {
            out_slow[qi] = 1;
            continue;
        }

        const double lim_s = limit[stop_r];
        active.len = 0;
        for (int64_t c = 0; c < cands.len; ++c) {
            const VoteCand& vc = cands.data[c];
            if (vc.score <= lim_s && vc.dlo <= stop_r) {
                const int32_t m = ((vc.dhi < stop_r) ? vc.dhi : stop_r) - vc.dlo + 1;
                if (m > 0) {
                    active.push({vc.score, vc.rank, vc.pair, m, 0});
                }
            }
        }
        std::sort(active.data, active.data + active.len, [](const VoteCand& a, const VoteCand& b) {
            return (a.score < b.score) || (a.score == b.score && a.rank < b.rank);
        });

        int32_t v_pair[3];
        double v_weight[3];
        int32_t n_pairs = 0;
        int32_t taken = 0;
        for (int64_t c = 0; c < active.len && taken < 3; ++c) {
            const VoteCand& vc = active.data[c];
            const int32_t take = std::min<int32_t>(vc.dlo, 3 - taken);
            taken += take;
            if (has_reach && vc.score > reach) continue;
            const double w = 1.0 / (vc.score + 0.005);
            for (int32_t rep = 0; rep < take; ++rep) {
                int32_t slot = -1;
                for (int32_t k = 0; k < n_pairs; ++k) {
                    if (v_pair[k] == vc.pair) {
                        slot = k;
                        break;
                    }
                }
                if (slot < 0) {
                    v_pair[n_pairs] = vc.pair;
                    v_weight[n_pairs] = w;
                    ++n_pairs;
                } else {
                    v_weight[slot] += w;
                }
            }
        }
        if (n_pairs > 0) {
            int32_t best_k = 0;
            for (int32_t k = 1; k < n_pairs; ++k) {
                if (v_weight[k] > v_weight[best_k]) best_k = k;
            }
            out_pair[qi] = v_pair[best_k];
        }
    }

    cands.destroy();
    active.destroy();
    std::free(blk_head);
    std::free(blk_items);
    std::free(seen_gen);
    return 0;
}

// Exact bit-for-bit implementation of DamagePlan._border_motion's 27-neighbor spatial search.
// pts: (n_pts, 3) float64; pair_ids: (n_pts,) int32; seam_border: float64.
// out_best_m: (n_pts,) int32: >= 0 nearest rigid index with different pair, -1 none, -2 tie/boundary fallback.
DSFF_API int32_t dsff_border_motion(
    const double* pts,
    const int32_t* pair_ids,
    int64_t n_pts,
    double seam_border,
    int32_t* out_best_m
) {
    if (n_pts <= 0) return 0;
    if (!(std::isfinite(seam_border) && seam_border > 0.0)) return -2;

    PodBuf<int64_t> keys;
    if (!keys.reserve(n_pts * 3)) return -1;
    int64_t lo0 = INT64_MAX, lo1 = INT64_MAX, lo2 = INT64_MAX;
    int64_t hi0 = INT64_MIN, hi1 = INT64_MIN, hi2 = INT64_MIN;
    for (int64_t i = 0; i < n_pts; ++i) {
        const double x = pts[i * 3 + 0];
        const double y = pts[i * 3 + 1];
        const double z = pts[i * 3 + 2];
        if (!(std::isfinite(x) && std::isfinite(y) && std::isfinite(z))) {
            keys.destroy();
            return -2;
        }
        const int64_t kx = static_cast<int64_t>(std::floor(x / seam_border));
        const int64_t ky = static_cast<int64_t>(std::floor(y / seam_border));
        const int64_t kz = static_cast<int64_t>(std::floor(z / seam_border));
        keys.data[i * 3 + 0] = kx;
        keys.data[i * 3 + 1] = ky;
        keys.data[i * 3 + 2] = kz;
        if (kx < lo0) lo0 = kx;
        if (ky < lo1) lo1 = ky;
        if (kz < lo2) lo2 = kz;
        if (kx > hi0) hi0 = kx;
        if (ky > hi1) hi1 = ky;
        if (kz > hi2) hi2 = kz;
    }

    const int64_t s0 = hi0 - lo0 + 1;
    const int64_t s1 = hi1 - lo1 + 1;
    const int64_t s2 = hi2 - lo2 + 1;
    if (s0 <= 0 || s1 <= 0 || s2 <= 0) {
        keys.destroy();
        return -2;
    }
    if (s0 > INT64_MAX / s1 || s0 * s1 > INT64_MAX / s2) {
        keys.destroy();
        return -2;
    }

    struct CellItem {
        int64_t code;
        int32_t idx;
    };
    PodBuf<CellItem> items;
    if (!items.reserve(n_pts)) {
        keys.destroy();
        return -1;
    }
    for (int64_t i = 0; i < n_pts; ++i) {
        const int64_t c0 = keys.data[i * 3 + 0] - lo0;
        const int64_t c1 = keys.data[i * 3 + 1] - lo1;
        const int64_t c2 = keys.data[i * 3 + 2] - lo2;
        items.data[i] = {(c0 * s1 + c1) * s2 + c2, static_cast<int32_t>(i)};
    }
    std::sort(items.data, items.data + n_pts, [](const CellItem& a, const CellItem& b) {
        return (a.code < b.code) || (a.code == b.code && a.idx < b.idx);
    });

    PodBuf<int64_t> c_code;
    PodBuf<int32_t> c_start;
    PodBuf<int32_t> c_count;
    if (!c_code.reserve(n_pts) || !c_start.reserve(n_pts) || !c_count.reserve(n_pts)) {
        keys.destroy();
        items.destroy();
        c_code.destroy();
        c_start.destroy();
        c_count.destroy();
        return -1;
    }
    int64_t n_cells = 0;
    for (int64_t i = 0; i < n_pts;) {
        const int64_t code = items.data[i].code;
        int64_t j = i + 1;
        while (j < n_pts && items.data[j].code == code) ++j;
        c_code.data[n_cells] = code;
        c_start.data[n_cells] = static_cast<int32_t>(i);
        c_count.data[n_cells] = static_cast<int32_t>(j - i);
        ++n_cells;
        i = j;
    }

    const int64_t total_grid = s0 * s1 * s2;
    int32_t* dense = nullptr;
    if (total_grid <= 2000000) {
        dense = static_cast<int32_t*>(std::malloc(static_cast<size_t>(total_grid) * sizeof(int32_t)));
        if (dense) {
            std::fill(dense, dense + total_grid, -1);
            for (int64_t c = 0; c < n_cells; ++c) {
                dense[c_code.data[c]] = static_cast<int32_t>(c);
            }
        }
    }

    constexpr double TOL = 1e-12;
    const double lim_hi = seam_border + TOL;
    const double lim_hi2 = lim_hi * lim_hi;

    for (int64_t i = 0; i < n_pts; ++i) {
        const double px = pts[i * 3 + 0];
        const double py = pts[i * 3 + 1];
        const double pz = pts[i * 3 + 2];
        const int32_t pi = pair_ids[i];
        const int64_t kx = keys.data[i * 3 + 0];
        const int64_t ky = keys.data[i * 3 + 1];
        const int64_t kz = keys.data[i * 3 + 2];

        double best_d = HUGE_VAL;
        int32_t best_m = -1;
        bool ambig = false;

        for (int dx = -1; dx <= 1 && !ambig; ++dx) {
            const int64_t nx = kx + dx;
            if (nx < lo0 || nx > hi0) continue;
            const int64_t xoff = (nx - lo0) * s1;
            for (int dy = -1; dy <= 1 && !ambig; ++dy) {
                const int64_t ny = ky + dy;
                if (ny < lo1 || ny > hi1) continue;
                const int64_t xyoff = (xoff + (ny - lo1)) * s2;
                for (int dz = -1; dz <= 1; ++dz) {
                    const int64_t nz = kz + dz;
                    if (nz < lo2 || nz > hi2) continue;
                    const int64_t code = xyoff + (nz - lo2);
                    int32_t ci = -1;
                    if (dense) {
                        ci = dense[code];
                    } else {
                        const int64_t* it = std::lower_bound(c_code.data, c_code.data + n_cells, code);
                        if (it != c_code.data + n_cells && *it == code) {
                            ci = static_cast<int32_t>(it - c_code.data);
                        }
                    }
                    if (ci < 0) continue;
                    const int32_t st = c_start.data[ci];
                    const int32_t en = st + c_count.data[ci];
                    for (int32_t pos = st; pos < en; ++pos) {
                        const int32_t m = items.data[pos].idx;
                        if (pair_ids[m] == pi) continue;
                        const double ex = pts[m * 3 + 0] - px;
                        const double ey = pts[m * 3 + 1] - py;
                        const double ez = pts[m * 3 + 2] - pz;
                        const double d2 = ex * ex + ey * ey + ez * ez;
                        if (d2 > lim_hi2) continue;
                        const double d = std::sqrt(d2);
                        if (std::fabs(d - seam_border) <= TOL) {
                            ambig = true;
                            break;
                        }
                        if (d <= seam_border) {
                            if (best_m >= 0 && std::fabs(d - best_d) <= TOL && pair_ids[m] != pair_ids[best_m]) {
                                ambig = true;
                                break;
                            }
                            if (best_m < 0 || d < best_d) {
                                best_d = d;
                                best_m = m;
                            }
                        }
                    }
                    if (ambig) break;
                }
            }
        }
        out_best_m[i] = ambig ? -2 : best_m;
    }

    std::free(dense);
    keys.destroy();
    items.destroy();
    c_code.destroy();
    c_start.destroy();
    c_count.destroy();
    return 0;
}
