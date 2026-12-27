#include "accel.h"

#include <algorithm>
#include <cmath>
#include <cstdlib>
#include <limits>

#if defined(__SSE2__) || defined(_M_X64) || defined(__wasm_simd128__)
#include <emmintrin.h>
#define DSFF_HAS_SSE2 1
#else
#define DSFF_HAS_SSE2 0
#endif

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
    const double* pts_ord;  // optional (n_pts * 3) reordered by corder for sequential L1 loads
    const double* pts_x;    // optional SoA (n_pts)
    const double* pts_y;
    const double* pts_z;
    const double* pts_ord_x;  // optional SoA reordered by corder
    const double* pts_ord_y;
    const double* pts_ord_z;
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
    double* pts_ord;
    double* pts_x;
    double* pts_y;
    double* pts_z;
    double* pts_ord_x;
    double* pts_ord_y;
    double* pts_ord_z;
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

// Single-query exact k-nearest using squared-distance top-k during scanning (sqrt only at shell stop & finalization).
// Returns: 0 = ok (top[0..want) populated with sqrt distances & sorted by (d, idx)), 1 = slow/ambiguous, -1 = OOM.
static inline int32_t grid_nearest_one(
    const GridView& g,
    double qx,
    double qy,
    double qz,
    int32_t want,
    int32_t cap,
    double slack,
    double inv_cell,
    double two_slack,
    int64_t hi0,
    int64_t hi1,
    int64_t hi2,
    PodBuf<int64_t>& cell_ring,
    PodBuf<int32_t>& far_order,
    DistIdx* top
) {
    if (!(std::isfinite(qx) && std::isfinite(qy) && std::isfinite(qz))) {
        return 1;
    }
    const int64_t n_pts = g.n_pts;
    const double cell = g.cell;
    const double* pts = g.pts;
    const double* pts_ord = g.pts_ord;
    const int64_t lo0 = g.lo0, lo1 = g.lo1, lo2 = g.lo2;
    const int64_t s1 = g.s1, s2 = g.s2;
    const int64_t* ckeys_s = g.ckeys_s;
    const int64_t* codes_s = g.codes_s;
    const int64_t* cstart_s = g.cstart_s;
    const int64_t* ccount_s = g.ccount_s;
    const int64_t n_cells = g.n_cells;
    const int64_t* corder = g.corder;
    const int32_t* dense = g.dense;

    int32_t len = 0;
    double min_rej_d2 = HUGE_VAL;
    bool bad = false;

    if (n_pts <= 256) {
#if DSFF_HAS_SSE2
        if (g.pts_x) {
            const double* px_a = g.pts_x;
            const double* py_a = g.pts_y;
            const double* pz_a = g.pts_z;
            const __m128d vqx = _mm_set1_pd(qx);
            const __m128d vqy = _mm_set1_pd(qy);
            const __m128d vqz = _mm_set1_pd(qz);
            const __m128d vhuge = _mm_set1_pd(HUGE_VAL);
            __m128d vmin_rej = _mm_set1_pd(min_rej_d2);
            int64_t pi = 0;
            for (; pi + 1 < n_pts; pi += 2) {
                const __m128d dx = _mm_sub_pd(vqx, _mm_loadu_pd(px_a + pi));
                const __m128d dy = _mm_sub_pd(vqy, _mm_loadu_pd(py_a + pi));
                const __m128d dz = _mm_sub_pd(vqz, _mm_loadu_pd(pz_a + pi));
                const __m128d d2v = _mm_add_pd(_mm_add_pd(_mm_mul_pd(dx, dx), _mm_mul_pd(dy, dy)), _mm_mul_pd(dz, dz));
                if (_mm_movemask_pd(_mm_cmplt_pd(d2v, vhuge)) != 3) {
                    bad = true;
                    break;
                }
                if (len == cap) {
                    const __m128d vth = _mm_set1_pd(top[cap - 1].d);
                    if (_mm_movemask_pd(_mm_cmple_pd(d2v, vth)) == 0) {
                        vmin_rej = _mm_min_pd(vmin_rej, d2v);
                        continue;
                    }
                }
                alignas(16) double d2_arr[2];
                _mm_store_pd(d2_arr, d2v);
                for (int lane = 0; lane < 2; ++lane) {
                    const double d2 = d2_arr[lane];
                    if (len < cap || d2 <= top[cap - 1].d) {
                        topk_insert(top, len, cap, d2, pi + lane, min_rej_d2);
                    } else if (d2 < min_rej_d2) {
                        min_rej_d2 = d2;
                    }
                }
            }
            alignas(16) double mr[2];
            _mm_store_pd(mr, vmin_rej);
            if (mr[0] < min_rej_d2) min_rej_d2 = mr[0];
            if (mr[1] < min_rej_d2) min_rej_d2 = mr[1];
            if (!bad && pi < n_pts) {
                const double dx = qx - px_a[pi];
                const double dy = qy - py_a[pi];
                const double dz = qz - pz_a[pi];
                const double d2 = (dx * dx + dy * dy) + dz * dz;
                if (!std::isfinite(d2)) {
                    bad = true;
                } else if (len < cap || d2 <= top[cap - 1].d) {
                    topk_insert(top, len, cap, d2, pi, min_rej_d2);
                } else if (d2 < min_rej_d2) {
                    min_rej_d2 = d2;
                }
            }
        } else
#endif
        for (int64_t pi = 0; pi < n_pts; ++pi) {
            const double dx = qx - pts[pi * 3 + 0];
            const double dy = qy - pts[pi * 3 + 1];
            const double dz = qz - pts[pi * 3 + 2];
            const double d2 = (dx * dx + dy * dy) + dz * dz;
            if (!std::isfinite(d2)) {
                bad = true;
                break;
            }
            if (len < cap || d2 <= top[cap - 1].d) {
                topk_insert(top, len, cap, d2, pi, min_rej_d2);
            } else if (d2 < min_rej_d2) {
                min_rej_d2 = d2;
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
#if DSFF_HAS_SSE2
            if (g.pts_ord_x) {
                const double* px_a = g.pts_ord_x + st;
                const double* py_a = g.pts_ord_y + st;
                const double* pz_a = g.pts_ord_z + st;
                const int64_t* co = corder + st;
                const __m128d vqx = _mm_set1_pd(qx);
                const __m128d vqy = _mm_set1_pd(qy);
                const __m128d vqz = _mm_set1_pd(qz);
                const __m128d vhuge = _mm_set1_pd(HUGE_VAL);
                __m128d vmin_rej = _mm_set1_pd(min_rej_d2);
                int64_t j = 0;
                for (; j + 1 < cnt; j += 2) {
                    const __m128d dx = _mm_sub_pd(vqx, _mm_loadu_pd(px_a + j));
                    const __m128d dy = _mm_sub_pd(vqy, _mm_loadu_pd(py_a + j));
                    const __m128d dz = _mm_sub_pd(vqz, _mm_loadu_pd(pz_a + j));
                    const __m128d d2v = _mm_add_pd(_mm_add_pd(_mm_mul_pd(dx, dx), _mm_mul_pd(dy, dy)), _mm_mul_pd(dz, dz));
                    if (_mm_movemask_pd(_mm_cmplt_pd(d2v, vhuge)) != 3) {
                        bad = true;
                        return;
                    }
                    if (len == cap) {
                        const __m128d vth = _mm_set1_pd(top[cap - 1].d);
                        if (_mm_movemask_pd(_mm_cmple_pd(d2v, vth)) == 0) {
                            vmin_rej = _mm_min_pd(vmin_rej, d2v);
                            continue;
                        }
                    }
                    alignas(16) double d2_arr[2];
                    _mm_store_pd(d2_arr, d2v);
                    for (int lane = 0; lane < 2; ++lane) {
                        const double d2 = d2_arr[lane];
                        if (len < cap || d2 <= top[cap - 1].d) {
                            topk_insert(top, len, cap, d2, co[j + lane], min_rej_d2);
                        } else if (d2 < min_rej_d2) {
                            min_rej_d2 = d2;
                        }
                    }
                }
                alignas(16) double mr[2];
                _mm_store_pd(mr, vmin_rej);
                if (mr[0] < min_rej_d2) min_rej_d2 = mr[0];
                if (mr[1] < min_rej_d2) min_rej_d2 = mr[1];
                if (j < cnt) {
                    const double dx = qx - px_a[j];
                    const double dy = qy - py_a[j];
                    const double dz = qz - pz_a[j];
                    const double d2 = (dx * dx + dy * dy) + dz * dz;
                    if (!std::isfinite(d2)) {
                        bad = true;
                        return;
                    }
                    if (len < cap || d2 <= top[cap - 1].d) {
                        topk_insert(top, len, cap, d2, co[j], min_rej_d2);
                    } else if (d2 < min_rej_d2) {
                        min_rej_d2 = d2;
                    }
                }
                return;
            }
#endif
            if (pts_ord) {
                const double* po = pts_ord + st * 3;
                const int64_t* co = corder + st;
                for (int64_t j = 0; j < cnt; ++j) {
                    const double dx = qx - po[j * 3 + 0];
                    const double dy = qy - po[j * 3 + 1];
                    const double dz = qz - po[j * 3 + 2];
                    const double d2 = (dx * dx + dy * dy) + dz * dz;
                    if (!std::isfinite(d2)) {
                        bad = true;
                        return;
                    }
                    if (len < cap || d2 <= top[cap - 1].d) {
                        topk_insert(top, len, cap, d2, co[j], min_rej_d2);
                    } else if (d2 < min_rej_d2) {
                        min_rej_d2 = d2;
                    }
                }
            } else {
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
                    if (len < cap || d2 <= top[cap - 1].d) {
                        topk_insert(top, len, cap, d2, pi, min_rej_d2);
                    } else if (d2 < min_rej_d2) {
                        min_rej_d2 = d2;
                    }
                }
            }
        };

        auto check_stop = [&](int64_t r) -> bool {
            if (bad) return true;
            if (visited_pts == n_pts) return true;
            if (len < want) return false;
            const double kth_d = std::sqrt(top[want - 1].d);
            const double r_bound = static_cast<double>(r) * cell;
            if (kth_d > 0.0 && std::fabs(kth_d - r_bound) <= slack) {
                bad = true;
                return true;
            }
            return kth_d <= r_bound - slack;
        };

        int64_t max_shell_r = 0;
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
            if (!cell_ring.reserve(n_cells) || !far_order.reserve(n_cells)) {
                return -1;
            }
            // If we already have `want` points, any cell at ring r > floor((kth_d + slack) / cell) + 1
            // can never be visited before check_stop terminates.
            int64_t r_cap = last_ring;
            if (len >= want) {
                const double kth_d = std::sqrt(top[want - 1].d);
                const double r_lim_d = std::floor((kth_d + slack) * inv_cell) + 2.0;
                if (std::isfinite(r_lim_d) && r_lim_d < static_cast<double>(r_cap)) {
                    r_cap = static_cast<int64_t>(r_lim_d);
                }
            }
            far_order.len = 0;
            int64_t max_r_found = max_shell_r;
            for (int64_t ci = 0; ci < n_cells; ++ci) {
                const int64_t d0 = std::llabs(ckeys_s[ci * 3 + 0] - qk0);
                const int64_t d1 = std::llabs(ckeys_s[ci * 3 + 1] - qk1);
                const int64_t d2 = std::llabs(ckeys_s[ci * 3 + 2] - qk2);
                const int64_t r = std::max(d0, std::max(d1, d2));
                cell_ring.data[ci] = r;
                if (r > max_shell_r && r <= r_cap) {
                    far_order.data[far_order.len++] = static_cast<int32_t>(ci);
                    if (r > max_r_found) max_r_found = r;
                }
            }
            const int64_t* cr = cell_ring.data;
            if (far_order.len > 1) {
                std::sort(far_order.data, far_order.data + far_order.len, [cr](int32_t a, int32_t b) {
                    return cr[a] < cr[b];
                });
            }
            int64_t idx_f = 0;
            while (idx_f < far_order.len && !bad) {
                const int64_t r = cr[far_order.data[idx_f]];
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
            (void)max_r_found;
        }
    }

    if (bad || len < want) return 1;

    // Convert top[0..len) from squared distance to exact Euclidean distance and restore (d, idx) order.
    for (int32_t j = 0; j < len; ++j) {
        top[j].d = std::sqrt(top[j].d);
    }
    for (int32_t i = 1; i < len; ++i) {
        const DistIdx key = top[i];
        int32_t j = i - 1;
        while (j >= 0 && dist_idx_less(key, top[j])) {
            top[j + 1] = top[j];
            --j;
        }
        top[j + 1] = key;
    }

    const double kth_d = top[want - 1].d;
    const double min_rej = (min_rej_d2 < HUGE_VAL) ? std::sqrt(min_rej_d2) : HUGE_VAL;
    if (kth_d > 0.0 && std::fabs(kth_d - std::nearbyint(kth_d / cell) * cell) <= slack) {
        return 1;
    }
    if (min_rej - kth_d <= two_slack) {
        return 1;
    }
    if (len > want && (top[want].d - kth_d) <= two_slack) {
        const int64_t ref = top[want - 1].idx;
        const double rx = pts[ref * 3 + 0], ry = pts[ref * 3 + 1], rz = pts[ref * 3 + 2];
        for (int32_t m = 0; m < len; ++m) {
            if (std::fabs(top[m].d - kth_d) <= two_slack) {
                const int64_t oi = top[m].idx;
                if (pts[oi * 3 + 0] != rx || pts[oi * 3 + 1] != ry || pts[oi * 3 + 2] != rz) {
                    return 1;
                }
            }
        }
    }
    return 0;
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
    const int32_t want = (k < n_pts) ? k : static_cast<int32_t>(n_pts);
    const int32_t cap = (want + 8 < n_pts) ? (want + 8) : static_cast<int32_t>(n_pts);
    if (cap > 128) return -2;

    const int64_t hi0 = g.lo0 + g.s0 - 1;
    const int64_t hi1 = g.lo1 + g.s1 - 1;
    const int64_t hi2 = g.lo2 + g.s2 - 1;
    const double inv_cell = 1.0 / g.cell;
    const double two_slack = 2.0 * slack;

    PodBuf<int64_t> cell_ring;
    PodBuf<int32_t> far_order;

    for (int64_t qi = 0; qi < n_q; ++qi) {
        DistIdx top[128];
        const int32_t rc = grid_nearest_one(
            g,
            queries[qi * 3 + 0],
            queries[qi * 3 + 1],
            queries[qi * 3 + 2],
            want,
            cap,
            slack,
            inv_cell,
            two_slack,
            hi0,
            hi1,
            hi2,
            cell_ring,
            far_order,
            top
        );
        if (rc < 0) {
            cell_ring.destroy();
            far_order.destroy();
            return rc;
        }
        if (rc != 0) {
            out_slow[qi] = 1;
            out_c[qi] = 0;
        } else {
            out_slow[qi] = 0;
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
    size_t pts_bytes = 0, axis_bytes = 0, ord_bytes = 0, ck_bytes = 0, c1_bytes = 0;
    if (!dsff_mul_size(static_cast<uint64_t>(n_pts), 3u * sizeof(double), pts_bytes) ||
        !dsff_mul_size(static_cast<uint64_t>(n_pts), sizeof(double), axis_bytes) ||
        !dsff_mul_size(static_cast<uint64_t>(n_pts), sizeof(int64_t), ord_bytes) ||
        !dsff_mul_size(static_cast<uint64_t>(n_cells), 3u * sizeof(int64_t), ck_bytes) ||
        !dsff_mul_size(static_cast<uint64_t>(n_cells), sizeof(int64_t), c1_bytes)) {
        return nullptr;
    }
    for (int64_t p = 0; p < n_pts; ++p) {
        const int64_t pi = corder[p];
        if (pi < 0 || pi >= n_pts) return nullptr;
    }
    for (int64_t c = 0; c < n_cells; ++c) {
        const int64_t st = cstart_s[c];
        const int64_t cn = ccount_s[c];
        if (st < 0 || cn < 0 || st > n_pts || cn > n_pts - st) return nullptr;
    }

    GridHandle* h = static_cast<GridHandle*>(std::calloc(1, sizeof(GridHandle)));
    if (!h) return nullptr;

    h->pts = static_cast<double*>(std::malloc(pts_bytes));
    h->pts_ord = static_cast<double*>(std::malloc(pts_bytes));
    h->pts_x = static_cast<double*>(std::malloc(axis_bytes));
    h->pts_y = static_cast<double*>(std::malloc(axis_bytes));
    h->pts_z = static_cast<double*>(std::malloc(axis_bytes));
    h->pts_ord_x = static_cast<double*>(std::malloc(axis_bytes));
    h->pts_ord_y = static_cast<double*>(std::malloc(axis_bytes));
    h->pts_ord_z = static_cast<double*>(std::malloc(axis_bytes));
    h->corder = static_cast<int64_t*>(std::malloc(ord_bytes));
    if (n_cells > 0) {
        h->ckeys_s = static_cast<int64_t*>(std::malloc(ck_bytes));
        h->codes_s = static_cast<int64_t*>(std::malloc(c1_bytes));
        h->cstart_s = static_cast<int64_t*>(std::malloc(c1_bytes));
        h->ccount_s = static_cast<int64_t*>(std::malloc(c1_bytes));
    }
    if (!h->pts || !h->pts_ord || !h->pts_x || !h->pts_y || !h->pts_z ||
        !h->pts_ord_x || !h->pts_ord_y || !h->pts_ord_z || !h->corder ||
        (n_cells > 0 && (!h->ckeys_s || !h->codes_s || !h->cstart_s || !h->ccount_s))) {
        std::free(h->pts);
        std::free(h->pts_ord);
        std::free(h->pts_x);
        std::free(h->pts_y);
        std::free(h->pts_z);
        std::free(h->pts_ord_x);
        std::free(h->pts_ord_y);
        std::free(h->pts_ord_z);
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
    for (int64_t p = 0; p < n_pts; ++p) {
        h->pts_x[p] = pts[p * 3 + 0];
        h->pts_y[p] = pts[p * 3 + 1];
        h->pts_z[p] = pts[p * 3 + 2];
        const int64_t pi = corder[p];
        const double ox = pts[pi * 3 + 0];
        const double oy = pts[pi * 3 + 1];
        const double oz = pts[pi * 3 + 2];
        h->pts_ord[p * 3 + 0] = ox;
        h->pts_ord[p * 3 + 1] = oy;
        h->pts_ord[p * 3 + 2] = oz;
        h->pts_ord_x[p] = ox;
        h->pts_ord_y[p] = oy;
        h->pts_ord_z[p] = oz;
    }
    if (n_cells > 0) {
        std::memcpy(h->ckeys_s, ckeys_s, ck_bytes);
        std::memcpy(h->codes_s, codes_s, c1_bytes);
        std::memcpy(h->cstart_s, cstart_s, c1_bytes);
        std::memcpy(h->ccount_s, ccount_s, c1_bytes);
    }
    h->dense = build_dense_table(n_pts, s0, s1, s2, h->codes_s, n_cells);
    h->view = {
        h->pts,
        h->pts_ord,
        h->pts_x,
        h->pts_y,
        h->pts_z,
        h->pts_ord_x,
        h->pts_ord_y,
        h->pts_ord_z,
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
    std::free(h->pts_ord_z);
    std::free(h->pts_ord_y);
    std::free(h->pts_ord_x);
    std::free(h->pts_z);
    std::free(h->pts_y);
    std::free(h->pts_x);
    std::free(h->pts_ord);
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
        pts, nullptr, nullptr, nullptr, nullptr, nullptr, nullptr, nullptr,
        n_pts, cell, lo0, lo1, lo2, s0, s1, s2, ckeys_s, codes_s, cstart_s, ccount_s, n_cells, corder, dense,
    };
    const int32_t rc = grid_nearest_impl(gv, queries, n_q, k, slack, out_d, out_i, out_c, out_slow);
    std::free(dense);
    return rc;
}

// 2b. Persistent-GridHandle fused nearest-k + UV1 closest-triangle scoring + Neumaier3 interpolation.
// Reuses GridHandle's prebuilt dense table & corder-contiguous points without intermediate (n_q, k) buffers.
DSFF_API int32_t dsff_uv1_lookup_handle(
    const void* grid_handle,
    const int64_t* grid_values,
    const double* corners,
    const double* edges,
    const double* tnormals,
    const double* tuvs,
    int64_t n_tris,
    const double* q_pts,
    const uint8_t* has_nrm,
    const double* nrm_pts,
    int64_t n_q,
    int32_t k,
    double slack,
    double facing_weight,
    double* out_u,
    double* out_v,
    int64_t* out_tri,
    uint8_t* out_bad
) {
    if (n_q <= 0) return 0;
    if (!grid_handle || !grid_values || !corners || !edges || !tnormals || !tuvs || n_tris <= 0 ||
        !q_pts || !has_nrm || !nrm_pts || !out_u || !out_v || !out_tri || !out_bad || k <= 0) {
        return -2;
    }
    const GridHandle* gh = static_cast<const GridHandle*>(grid_handle);
    const GridView& g = gh->view;
    if (g.n_pts <= 0 || !(std::isfinite(g.cell) && g.cell > 0.0)) return -2;
    const int32_t want = (k < g.n_pts) ? k : static_cast<int32_t>(g.n_pts);
    const int32_t cap = (want + 8 < g.n_pts) ? (want + 8) : static_cast<int32_t>(g.n_pts);
    if (cap > 128) return -2;

    const int64_t hi0 = g.lo0 + g.s0 - 1;
    const int64_t hi1 = g.lo1 + g.s1 - 1;
    const int64_t hi2 = g.lo2 + g.s2 - 1;
    const double inv_cell = 1.0 / g.cell;
    const double two_slack = 2.0 * slack;

    PodBuf<int64_t> cell_ring;
    PodBuf<int32_t> far_order;

    for (int64_t qi = 0; qi < n_q; ++qi) {
        const double px = q_pts[qi * 3 + 0];
        const double py = q_pts[qi * 3 + 1];
        const double pz = q_pts[qi * 3 + 2];
        DistIdx top[128];
        const int32_t rc = grid_nearest_one(
            g, px, py, pz, want, cap, slack, inv_cell, two_slack, hi0, hi1, hi2, cell_ring, far_order, top
        );
        if (rc < 0) {
            cell_ring.destroy();
            far_order.destroy();
            return rc;
        }
        if (rc != 0) {
            out_bad[qi] = 1;
            out_tri[qi] = -1;
            out_u[qi] = 0.0;
            out_v[qi] = 0.0;
            continue;
        }

        bool has_inner_tie = false;
        for (int32_t j = 0; j + 1 < want; ++j) {
            if (top[j + 1].d - top[j].d <= two_slack) {
                has_inner_tie = true;
                break;
            }
        }

        const bool has = has_nrm[qi] != 0;
        const double nx = nrm_pts[qi * 3 + 0];
        const double ny = nrm_pts[qi * 3 + 1];
        const double nz = nrm_pts[qi * 3 + 2];

        double best_score = HUGE_VAL;
        double wb0 = 0.0, wb1 = 0.0, wb2 = 0.0;
        int64_t win_t = -1;
        bool bad = false;
        bool score_tied = false;

        for (int32_t c = 0; c < want; ++c) {
            const int64_t ti = grid_values[top[c].idx];
            if (ti < 0 || ti >= n_tris) {
                bad = true;
                break;
            }
            const double* co = corners + ti * 9;
            const double* ed = edges + ti * 6;
            const double* tn = tnormals + ti * 3;
            const double dot = (nx * tn[0] + ny * tn[1]) + nz * tn[2];
            const double pen = has ? facing_weight * (1.0 - dot) : 0.0;
            if (win_t >= 0 && std::isfinite(pen) &&
                std::isfinite(((co[0] + co[1]) + (co[2] + co[3])) + ((co[4] + co[5]) + ((co[6] + co[7]) + co[8])))) {
                const double xlo = std::min(co[0], std::min(co[3], co[6]));
                const double xhi = std::max(co[0], std::max(co[3], co[6]));
                const double ylo = std::min(co[1], std::min(co[4], co[7]));
                const double yhi = std::max(co[1], std::max(co[4], co[7]));
                const double zlo = std::min(co[2], std::min(co[5], co[8]));
                const double zhi = std::max(co[2], std::max(co[5], co[8]));
                const double bx = (px < xlo) ? (xlo - px) : ((px > xhi) ? (px - xhi) : 0.0);
                const double by = (py < ylo) ? (ylo - py) : ((py > yhi) ? (py - yhi) : 0.0);
                const double bz = (pz < zlo) ? (zlo - pz) : ((pz > zhi) ? (pz - zhi) : 0.0);
                const double d_box2 = (bx * bx + by * by) + bz * bz;
                const double budget = (best_score - pen) + (has_inner_tie ? 1e-10 : 1e-11);
                if (budget <= 0.0 || d_box2 > budget * budget) {
                    continue;
                }
            }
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
            const double score = std::sqrt(d) + pen;
            if (!std::isfinite(score)) {
                bad = true;
            } else if (win_t < 0 || score < best_score) {
                if (has_inner_tie && win_t >= 0 && (best_score - score) <= 1e-12 && ti != win_t) {
                    score_tied = true;
                } else {
                    score_tied = false;
                }
                best_score = score;
                win_t = ti;
                wb0 = b0;
                wb1 = b1;
                wb2 = b2;
            } else if (has_inner_tie && (score - best_score) <= 1e-12 && ti != win_t) {
                score_tied = true;
            }
        }

        if (bad || score_tied || win_t < 0) {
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

    cell_ring.destroy();
    far_order.destroy();
    return 0;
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
            const double dot = (nx * tn[0] + ny * tn[1]) + nz * tn[2];
            const double pen = has ? facing_weight * (1.0 - dot) : 0.0;
            if (win_t >= 0 && std::isfinite(pen) &&
                std::isfinite(((co[0] + co[1]) + (co[2] + co[3])) + ((co[4] + co[5]) + ((co[6] + co[7]) + co[8])))) {
                const double xlo = std::min(co[0], std::min(co[3], co[6]));
                const double xhi = std::max(co[0], std::max(co[3], co[6]));
                const double ylo = std::min(co[1], std::min(co[4], co[7]));
                const double yhi = std::max(co[1], std::max(co[4], co[7]));
                const double zlo = std::min(co[2], std::min(co[5], co[8]));
                const double zhi = std::max(co[2], std::max(co[5], co[8]));
                const double bx = (px < xlo) ? (xlo - px) : ((px > xhi) ? (px - xhi) : 0.0);
                const double by = (py < ylo) ? (ylo - py) : ((py > yhi) ? (py - yhi) : 0.0);
                const double bz = (pz < zlo) ? (zlo - pz) : ((pz > zhi) ? (pz - zhi) : 0.0);
                const double d_box2 = (bx * bx + by * by) + bz * bz;
                const double budget = (best_score - pen) + 1e-11;
                if (budget <= 0.0 || d_box2 > budget * budget) {
                    continue;
                }
            }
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
            const double score = std::sqrt(d) + pen;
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

namespace {

inline int64_t floor_div_pow2(int64_t x, int shift) {
    if (shift == 0) return x;
    const int64_t mask = (static_cast<int64_t>(1) << shift) - 1;
    return (x >= 0) ? (x >> shift) : -((-x + mask) >> shift);
}

struct VotesIndex {
    const double* corners = nullptr;
    const double* edges = nullptr;
    const double* tnormals = nullptr;
    const int64_t* lo = nullptr;
    const int64_t* hi = nullptr;
    const int32_t* rank = nullptr;
    const int32_t* pair_id = nullptr;
    int64_t n_tris = 0;

    int shift = 0;
    bool use_blocks = false;
    bool all_finite = false;
    double max_tn_norm = 0.0;
    int64_t blo_min[3] = {0, 0, 0};
    int64_t bs0 = 0, bs1 = 0, bs2 = 0;
    int32_t* blk_head = nullptr;
    int32_t* blk_items = nullptr;
    double* tbox = nullptr;  // (n_tris * 6): xlo, xhi, ylo, yhi, zlo, zhi

    void destroy_blocks() {
        std::free(blk_head);
        std::free(blk_items);
        std::free(tbox);
        blk_head = nullptr;
        blk_items = nullptr;
        tbox = nullptr;
        use_blocks = false;
        all_finite = false;
        max_tn_norm = 0.0;
    }

    bool build_blocks() {
        if (n_tris <= 0) return true;
        size_t tbox_bytes = 0;
        if (!dsff_mul_size(static_cast<uint64_t>(n_tris), 6u * sizeof(double), tbox_bytes)) return false;
        tbox = static_cast<double*>(std::malloc(tbox_bytes));
        if (!tbox) return false;
        bool fin = true;
        double tn_max = 0.0;
        for (int64_t t = 0; t < n_tris; ++t) {
            const double* co = corners + t * 9;
            const double* tn = tnormals + t * 3;
            double* tb = tbox + t * 6;
            tb[0] = std::min(co[0], std::min(co[3], co[6]));
            tb[1] = std::max(co[0], std::max(co[3], co[6]));
            tb[2] = std::min(co[1], std::min(co[4], co[7]));
            tb[3] = std::max(co[1], std::max(co[4], co[7]));
            tb[4] = std::min(co[2], std::min(co[5], co[8]));
            tb[5] = std::max(co[2], std::max(co[5], co[8]));
            const double tn_l2 = (tn[0] * tn[0] + tn[1] * tn[1]) + tn[2] * tn[2];
            if (std::isfinite(tn_l2)) {
                const double tn_l = std::sqrt(tn_l2);
                if (tn_l > tn_max) tn_max = tn_l;
            }
            if (fin) {
                for (int k = 0; k < 9; ++k) {
                    if (!std::isfinite(co[k])) {
                        fin = false;
                        break;
                    }
                }
                if (fin && !(std::isfinite(tn[0]) && std::isfinite(tn[1]) && std::isfinite(tn[2]))) {
                    fin = false;
                }
            }
        }
        all_finite = fin;
        max_tn_norm = tn_max;
        constexpr int64_t MAX_BLOCKS = 262144;
        const int64_t max_refs = std::max<int64_t>(n_tris * 12, 65536);

        // Pick finest power-of-2 block shift (0 -> 1x1x1, 1 -> 2x2x2, 2 -> 4x4x4) that fits memory & ref budget.
        for (int s = 0; s <= 2; ++s) {
            int64_t bmin[3] = {
                floor_div_pow2(lo[0], s),
                floor_div_pow2(lo[1], s),
                floor_div_pow2(lo[2], s),
            };
            int64_t bmax[3] = {
                floor_div_pow2(hi[0], s),
                floor_div_pow2(hi[1], s),
                floor_div_pow2(hi[2], s),
            };
            for (int64_t t = 1; t < n_tris; ++t) {
                for (int a = 0; a < 3; ++a) {
                    const int64_t bl = floor_div_pow2(lo[t * 3 + a], s);
                    const int64_t bh = floor_div_pow2(hi[t * 3 + a], s);
                    if (bl < bmin[a]) bmin[a] = bl;
                    if (bh > bmax[a]) bmax[a] = bh;
                }
            }
            const int64_t s0 = bmax[0] - bmin[0] + 1;
            const int64_t s1 = bmax[1] - bmin[1] + 1;
            const int64_t s2 = bmax[2] - bmin[2] + 1;
            if (!(s0 > 0 && s1 > 0 && s2 > 0 && s0 <= MAX_BLOCKS / s1 && s0 * s1 <= MAX_BLOCKS / s2)) {
                continue;
            }
            int64_t total_refs = 0;
            bool too_many = false;
            for (int64_t t = 0; t < n_tris; ++t) {
                const int64_t dx = floor_div_pow2(hi[t * 3 + 0], s) - floor_div_pow2(lo[t * 3 + 0], s) + 1;
                const int64_t dy = floor_div_pow2(hi[t * 3 + 1], s) - floor_div_pow2(lo[t * 3 + 1], s) + 1;
                const int64_t dz = floor_div_pow2(hi[t * 3 + 2], s) - floor_div_pow2(lo[t * 3 + 2], s) + 1;
                total_refs += dx * dy * dz;
                if (s < 2 && total_refs > max_refs) {
                    too_many = true;
                    break;
                }
            }
            if (too_many) continue;

            const int64_t n_blocks = s0 * s1 * s2;
            size_t head_bytes = 0, items_bytes = 0, cur_bytes = 0;
            if (total_refs > INT32_MAX ||
                !dsff_mul_size(static_cast<uint64_t>(n_blocks + 1), sizeof(int32_t), head_bytes) ||
                !dsff_mul_size(static_cast<uint64_t>(total_refs > 0 ? total_refs : 1), sizeof(int32_t), items_bytes) ||
                !dsff_mul_size(static_cast<uint64_t>(n_blocks), sizeof(int32_t), cur_bytes)) {
                destroy_blocks();
                return false;
            }
            blk_head = static_cast<int32_t*>(std::calloc(static_cast<size_t>(n_blocks + 1), sizeof(int32_t)));
            if (!blk_head) {
                destroy_blocks();
                return false;
            }
            for (int64_t t = 0; t < n_tris; ++t) {
                const int64_t x0 = floor_div_pow2(lo[t * 3 + 0], s) - bmin[0];
                const int64_t x1 = floor_div_pow2(hi[t * 3 + 0], s) - bmin[0];
                const int64_t y0 = floor_div_pow2(lo[t * 3 + 1], s) - bmin[1];
                const int64_t y1 = floor_div_pow2(hi[t * 3 + 1], s) - bmin[1];
                const int64_t z0 = floor_div_pow2(lo[t * 3 + 2], s) - bmin[2];
                const int64_t z1 = floor_div_pow2(hi[t * 3 + 2], s) - bmin[2];
                for (int64_t bx = x0; bx <= x1; ++bx) {
                    for (int64_t by = y0; by <= y1; ++by) {
                        const int64_t base = (bx * s1 + by) * s2;
                        for (int64_t bz = z0; bz <= z1; ++bz) {
                            blk_head[base + bz + 1]++;
                        }
                    }
                }
            }
            int64_t running = 0;
            for (int64_t b = 1; b <= n_blocks; ++b) {
                running += blk_head[b];
                if (running > INT32_MAX) {
                    destroy_blocks();
                    return false;
                }
                blk_head[b] = static_cast<int32_t>(running);
            }
            blk_items = static_cast<int32_t*>(std::malloc(items_bytes));
            int32_t* blk_cur = static_cast<int32_t*>(std::malloc(cur_bytes));
            if (!blk_items || !blk_cur) {
                std::free(blk_cur);
                destroy_blocks();
                return false;
            }
            std::memcpy(blk_cur, blk_head, static_cast<size_t>(n_blocks) * sizeof(int32_t));
            for (int64_t t = 0; t < n_tris; ++t) {
                const int64_t x0 = floor_div_pow2(lo[t * 3 + 0], s) - bmin[0];
                const int64_t x1 = floor_div_pow2(hi[t * 3 + 0], s) - bmin[0];
                const int64_t y0 = floor_div_pow2(lo[t * 3 + 1], s) - bmin[1];
                const int64_t y1 = floor_div_pow2(hi[t * 3 + 1], s) - bmin[1];
                const int64_t z0 = floor_div_pow2(lo[t * 3 + 2], s) - bmin[2];
                const int64_t z1 = floor_div_pow2(hi[t * 3 + 2], s) - bmin[2];
                for (int64_t bx = x0; bx <= x1; ++bx) {
                    for (int64_t by = y0; by <= y1; ++by) {
                        const int64_t base = (bx * s1 + by) * s2;
                        for (int64_t bz = z0; bz <= z1; ++bz) {
                            blk_items[blk_cur[base + bz]++] = static_cast<int32_t>(t);
                        }
                    }
                }
            }
            std::free(blk_cur);
            shift = s;
            blo_min[0] = bmin[0];
            blo_min[1] = bmin[1];
            blo_min[2] = bmin[2];
            bs0 = s0;
            bs1 = s1;
            bs2 = s2;
            use_blocks = true;
            return true;
        }
        return true;
    }
};

struct DamageVotesHandle {
    double* corners;
    double* edges;
    double* tnormals;
    int64_t* lo;
    int64_t* hi;
    int32_t* rank;
    int32_t* pair_id;
    VotesIndex index;
};

static int32_t damage_votes_query_impl(
    const VotesIndex& vi,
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
    if (vi.n_tris <= 0 || !(std::isfinite(cell) && cell > 0.0)) {
        for (int64_t i = 0; i < n_q; ++i) {
            out_pair[i] = -1;
            out_slow[i] = 0;
        }
        return 0;
    }

    uint32_t* seen_gen = nullptr;
    if (vi.use_blocks) {
        seen_gen = static_cast<uint32_t*>(std::calloc(static_cast<size_t>(vi.n_tris), sizeof(uint32_t)));
        if (!seen_gen) return -1;
    }

    const double* corners = vi.corners;
    const double* edges = vi.edges;
    const double* tnormals = vi.tnormals;
    const int64_t* lo = vi.lo;
    const int64_t* hi = vi.hi;
    const int32_t* rank = vi.rank;
    const int32_t* pair_id = vi.pair_id;
    const int64_t n_tris = vi.n_tris;
    const int shift = vi.shift;
    const bool use_blocks = vi.use_blocks;
    const int64_t blo0 = vi.blo_min[0], blo1 = vi.blo_min[1], blo2 = vi.blo_min[2];
    const int64_t bs0 = vi.bs0, bs1 = vi.bs1, bs2 = vi.bs2;
    const int32_t* blk_head = vi.blk_head;
    const int32_t* blk_items = vi.blk_items;

    struct VoteCand {
        double score;
        int32_t rank;
        int32_t pair;
        int32_t dlo;
        int32_t dhi;
    };
    struct DefCand {
        int32_t t;
        int32_t dlo;
        int32_t dhi;
        double d_box2;
        double pen;
    };
    PodBuf<VoteCand> cands;
    PodBuf<VoteCand> active;
    PodBuf<DefCand> deferred;
    const double* tbox = vi.tbox;
    const bool tri_fin = vi.all_finite && (tbox != nullptr);
    const bool fw_nonneg = std::isfinite(facing_weight) && facing_weight >= 0.0;
    const double inf_d = std::numeric_limits<double>::infinity();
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
        const bool can_reject = tri_fin && (!has || (std::isfinite(nx) && std::isfinite(ny) && std::isfinite(nz)));
        const bool can_blk_reject = can_reject && fw_nonneg;
        double min_pen = 0.0;
        if (can_blk_reject && has) {
            const double n_norm = std::sqrt((nx * nx + ny * ny) + nz * nz);
            const double p_lo = facing_weight * (1.0 - n_norm * vi.max_tn_norm);
            if (p_lo < 0.0) min_pen = p_lo;
        }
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
        deferred.len = 0;
        if (use_blocks) {
            if (++gen == 0) {
                std::memset(seen_gen, 0, static_cast<size_t>(n_tris) * sizeof(uint32_t));
                gen = 1;
            }
        }

        // Exact top-3 upper bound guaranteed to appear in `scored` at every possible stopping ring >= min_r.
        double top3[3] = {inf_d, inf_d, inf_d};
        auto insert_top3 = [&](double s, int32_t mult) {
            if (!(s < top3[2])) return;
            const int32_t reps = mult > 3 ? 3 : mult;
            for (int32_t r = 0; r < reps; ++r) {
                if (s < top3[0]) {
                    top3[2] = top3[1];
                    top3[1] = top3[0];
                    top3[0] = s;
                } else if (s < top3[1]) {
                    top3[2] = top3[1];
                    top3[1] = s;
                } else if (s < top3[2]) {
                    top3[2] = s;
                } else {
                    break;
                }
            }
        };
        auto add_top3_cand = [&](double score, int32_t dlo_c, int32_t dhi_c, int32_t min_r) {
            if (dlo_c <= min_r) {
                const int32_t m_min = ((dhi_c < min_r) ? dhi_c : min_r) - dlo_c + 1;
                if (m_min > 0) insert_top3(score, m_min);
            } else if (score >= limit[dlo_c - 1] - 1e-12) {
                insert_top3(score, 1);
            }
        };
        auto rebuild_top3 = [&](int32_t min_r) {
            top3[0] = top3[1] = top3[2] = inf_d;
            for (int64_t c = 0; c < cands.len; ++c) {
                const VoteCand& vc = cands.data[c];
                add_top3_cand(vc.score, vc.dlo, vc.dhi, min_r);
            }
        };

        bool bad = false;
        int32_t stop_r = -1;
        int32_t prev_rmax = -1;

        for (int step = 0; step < 5; ++step) {
            const int32_t rmax = RMAX_STEPS[step];
            const int32_t min_r = prev_rmax + 1;
            const double lim_rmax = limit[rmax];
            if (step > 0 && cands.len > 0) {
                rebuild_top3(min_r);
            }

            // Drain any deferred triangles that could now contribute at this rmax,
            // permanently dropping any whose AABB lower bound already exceeds top3[2].
            if (deferred.len > 0) {
                int64_t keep_n = 0;
                for (int64_t di = 0; di < deferred.len && !bad; ++di) {
                    const DefCand dc = deferred.data[di];
                    if (top3[2] < inf_d) {
                        const double p_bud = (top3[2] - dc.pen) + 1e-9;
                        if (p_bud < 0.0 || dc.d_box2 > p_bud * p_bud) {
                            continue;
                        }
                    }
                    const double s_bud = (lim_rmax - dc.pen) + 1e-9;
                    if (s_bud < 0.0 || dc.d_box2 > s_bud * s_bud) {
                        deferred.data[keep_n++] = dc;
                        continue;
                    }
                    const int64_t t = dc.t;
                    const double* co = corners + t * 9;
                    const double* ed = edges + t * 6;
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
                    const double score = std::sqrt(d) + dc.pen;
                    if (!std::isfinite(score)) {
                        bad = true;
                        break;
                    }
                    cands.push({score, rank[t], pair_id[t], dc.dlo, dc.dhi});
                    add_top3_cand(score, dc.dlo, dc.dhi, min_r);
                }
                deferred.len = keep_n;
                if (bad) break;
            }

            auto eval_tri = [&](int64_t t) {
                if (use_blocks) {
                    if (seen_gen[t] == gen) return;
                }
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
                    seen_gen[t] = gen;
                }
                const double* tn = tnormals + t * 3;
                const double dot = (nx * tn[0] + ny * tn[1]) + nz * tn[2];
                const double pen = has ? facing_weight * (1.0 - dot) : 0.0;
                const int64_t dmax = std::max(
                    std::max(std::llabs(dl0), std::llabs(dh0)),
                    std::max(std::max(std::llabs(dl1), std::llabs(dh1)), std::max(std::llabs(dl2), std::llabs(dh2)))
                );
                const int32_t dhi_c = dmax > 7 ? 7 : static_cast<int32_t>(dmax);
                if (can_reject) {
                    const double* tb = tbox + t * 6;
                    const double bx = (px < tb[0]) ? (tb[0] - px) : ((px > tb[1]) ? (px - tb[1]) : 0.0);
                    const double by = (py < tb[2]) ? (tb[2] - py) : ((py > tb[3]) ? (py - tb[3]) : 0.0);
                    const double bz = (pz < tb[4]) ? (tb[4] - pz) : ((pz > tb[5]) ? (pz - tb[5]) : 0.0);
                    const double d_box2 = (bx * bx + by * by) + bz * bz;
                    if (top3[2] < inf_d) {
                        const double p_bud = (top3[2] - pen) + 1e-9;
                        if (p_bud < 0.0 || d_box2 > p_bud * p_bud) {
                            return;
                        }
                    }
                    const double s_bud = (lim_rmax - pen) + 1e-9;
                    if (s_bud < 0.0 || d_box2 > s_bud * s_bud) {
                        deferred.push({static_cast<int32_t>(t), static_cast<int32_t>(dmin), dhi_c, d_box2, pen});
                        return;
                    }
                }
                const double* co = corners + t * 9;
                const double* ed = edges + t * 6;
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
                const double score = std::sqrt(d) + pen;
                if (!std::isfinite(score)) {
                    bad = true;
                    return;
                }
                const int32_t dlo_c = static_cast<int32_t>(dmin);
                cands.push({score, rank[t], pair_id[t], dlo_c, dhi_c});
                add_top3_cand(score, dlo_c, dhi_c, min_r);
            };

            if (use_blocks) {
                const int64_t bx0 = std::max<int64_t>(0, floor_div_pow2(qk0 - rmax, shift) - blo0);
                const int64_t bx1 = std::min<int64_t>(bs0 - 1, floor_div_pow2(qk0 + rmax, shift) - blo0);
                const int64_t by0 = std::max<int64_t>(0, floor_div_pow2(qk1 - rmax, shift) - blo1);
                const int64_t by1 = std::min<int64_t>(bs1 - 1, floor_div_pow2(qk1 + rmax, shift) - blo1);
                const int64_t bz0 = std::max<int64_t>(0, floor_div_pow2(qk2 - rmax, shift) - blo2);
                const int64_t bz1 = std::min<int64_t>(bs2 - 1, floor_div_pow2(qk2 + rmax, shift) - blo2);

                // Strictly interior blocks whose every cell had distance <= prev_rmax are already scanned.
                const int64_t blk_w = static_cast<int64_t>(1) << shift;
                int64_t sx0 = 1, sx1 = 0, sy0 = 1, sy1 = 0, sz0 = 1, sz1 = 0;
                if (prev_rmax >= 0) {
                    sx0 = floor_div_pow2(qk0 - prev_rmax + blk_w - 1, shift) - blo0;
                    sx1 = floor_div_pow2(qk0 + prev_rmax - (blk_w - 1), shift) - blo0;
                    sy0 = floor_div_pow2(qk1 - prev_rmax + blk_w - 1, shift) - blo1;
                    sy1 = floor_div_pow2(qk1 + prev_rmax - (blk_w - 1), shift) - blo1;
                    sz0 = floor_div_pow2(qk2 - prev_rmax + blk_w - 1, shift) - blo2;
                    sz1 = floor_div_pow2(qk2 + prev_rmax - (blk_w - 1), shift) - blo2;
                }
                const bool has_skip = (sx0 <= sx1 && sy0 <= sy1 && sz0 <= sz1);

                for (int64_t bx = bx0; bx <= bx1 && !bad; ++bx) {
                    const double x_lo = static_cast<double>((blo0 + bx) * blk_w) * cell;
                    const double x_hi = static_cast<double>((blo0 + bx + 1) * blk_w) * cell;
                    const double dx_b = (px < x_lo) ? (x_lo - px) : ((px > x_hi) ? (px - x_hi) : 0.0);
                    const double dx_b2 = dx_b * dx_b;
                    if (can_blk_reject && top3[2] < inf_d) {
                        const double b_bud = (top3[2] - min_pen) + 1e-9;
                        if (b_bud < 0.0 || dx_b2 > b_bud * b_bud) continue;
                    }
                    const bool in_x = has_skip && (bx >= sx0 && bx <= sx1);
                    for (int64_t by = by0; by <= by1 && !bad; ++by) {
                        const double y_lo = static_cast<double>((blo1 + by) * blk_w) * cell;
                        const double y_hi = static_cast<double>((blo1 + by + 1) * blk_w) * cell;
                        const double dy_b = (py < y_lo) ? (y_lo - py) : ((py > y_hi) ? (py - y_hi) : 0.0);
                        const double dxy_b2 = dx_b2 + dy_b * dy_b;
                        if (can_blk_reject && top3[2] < inf_d) {
                            const double b_bud = (top3[2] - min_pen) + 1e-9;
                            if (b_bud < 0.0 || dxy_b2 > b_bud * b_bud) continue;
                        }
                        const bool in_xy = in_x && (by >= sy0 && by <= sy1);
                        const int64_t base = (bx * bs1 + by) * bs2;
                        for (int64_t bz = bz0; bz <= bz1 && !bad; ++bz) {
                            if (in_xy && bz >= sz0 && bz <= sz1) continue;
                            const int64_t bid = base + bz;
                            const int32_t st = blk_head[bid];
                            const int32_t en = blk_head[bid + 1];
                            if (st >= en) continue;
                            if (can_blk_reject && top3[2] < inf_d) {
                                const double z_lo = static_cast<double>((blo2 + bz) * blk_w) * cell;
                                const double z_hi = static_cast<double>((blo2 + bz + 1) * blk_w) * cell;
                                const double dz_b = (pz < z_lo) ? (z_lo - pz) : ((pz > z_hi) ? (pz - z_hi) : 0.0);
                                const double b_bud = (top3[2] - min_pen) + 1e-9;
                                if (b_bud < 0.0 || (dxy_b2 + dz_b * dz_b) > b_bud * b_bud) continue;
                            }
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
            prev_rmax = rmax;
            if (stop_r >= 0) break;
        }

        if (bad) {
            out_slow[qi] = 1;
            continue;
        }

        // Complete sparse queries (stop_r < 0) in C++ by evaluating remaining deferred
        // triangles within ring 7 against top3[2], avoiding the pure-Python _vote fallback.
        if (stop_r < 0 && deferred.len > 0) {
            rebuild_top3(7);
            for (int64_t di = 0; di < deferred.len && !bad; ++di) {
                const DefCand dc = deferred.data[di];
                if (top3[2] < inf_d) {
                    const double p_bud = (top3[2] - dc.pen) + 1e-9;
                    if (p_bud < 0.0 || dc.d_box2 > p_bud * p_bud) {
                        continue;
                    }
                }
                const int64_t t = dc.t;
                const double* co = corners + t * 9;
                const double* ed = edges + t * 6;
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
                const double score = std::sqrt(d) + dc.pen;
                if (!std::isfinite(score)) {
                    bad = true;
                    break;
                }
                cands.push({score, rank[t], pair_id[t], dc.dlo, dc.dhi});
                const int32_t m7 = dc.dhi - dc.dlo + 1;
                if (m7 > 0) insert_top3(score, m7);
            }
            if (bad) {
                out_slow[qi] = 1;
                continue;
            }
        }

        const int32_t final_r = (stop_r >= 0) ? stop_r : 7;
        const bool filter_lim = (stop_r >= 0);
        const double lim_s = limit[final_r];
        active.len = 0;
        for (int64_t c = 0; c < cands.len; ++c) {
            const VoteCand& vc = cands.data[c];
            if ((!filter_lim || vc.score <= lim_s) && vc.dlo <= final_r) {
                const int32_t m = ((vc.dhi < final_r) ? vc.dhi : final_r) - vc.dlo + 1;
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
    deferred.destroy();
    std::free(seen_gen);
    return 0;
}

}  // namespace

// Persistent handle for DamagePlan._votes avoiding repeated CSR block-index builds across queries.
DSFF_API void* dsff_damage_votes_create(
    const double* corners,
    const double* edges,
    const double* tnormals,
    const int64_t* lo,
    const int64_t* hi,
    const int32_t* rank,
    const int32_t* pair_id,
    int64_t n_tris
) {
    if (n_tris < 0 || n_tris > INT32_MAX) return nullptr;
    if (n_tris > 0 && (!corners || !edges || !tnormals || !lo || !hi || !rank || !pair_id)) return nullptr;

    DamageVotesHandle* h = static_cast<DamageVotesHandle*>(std::calloc(1, sizeof(DamageVotesHandle)));
    if (!h) return nullptr;
    if (n_tris > 0) {
        size_t c_bytes = 0, e_bytes = 0, n_bytes = 0, lh_bytes = 0, i32_bytes = 0;
        if (!dsff_mul_size(static_cast<uint64_t>(n_tris), 9u * sizeof(double), c_bytes) ||
            !dsff_mul_size(static_cast<uint64_t>(n_tris), 6u * sizeof(double), e_bytes) ||
            !dsff_mul_size(static_cast<uint64_t>(n_tris), 3u * sizeof(double), n_bytes) ||
            !dsff_mul_size(static_cast<uint64_t>(n_tris), 3u * sizeof(int64_t), lh_bytes) ||
            !dsff_mul_size(static_cast<uint64_t>(n_tris), sizeof(int32_t), i32_bytes)) {
            std::free(h);
            return nullptr;
        }
        h->corners = static_cast<double*>(std::malloc(c_bytes));
        h->edges = static_cast<double*>(std::malloc(e_bytes));
        h->tnormals = static_cast<double*>(std::malloc(n_bytes));
        h->lo = static_cast<int64_t*>(std::malloc(lh_bytes));
        h->hi = static_cast<int64_t*>(std::malloc(lh_bytes));
        h->rank = static_cast<int32_t*>(std::malloc(i32_bytes));
        h->pair_id = static_cast<int32_t*>(std::malloc(i32_bytes));
        if (!h->corners || !h->edges || !h->tnormals || !h->lo || !h->hi || !h->rank || !h->pair_id) {
            std::free(h->corners);
            std::free(h->edges);
            std::free(h->tnormals);
            std::free(h->lo);
            std::free(h->hi);
            std::free(h->rank);
            std::free(h->pair_id);
            std::free(h);
            return nullptr;
        }
        std::memcpy(h->corners, corners, c_bytes);
        std::memcpy(h->edges, edges, e_bytes);
        std::memcpy(h->tnormals, tnormals, n_bytes);
        std::memcpy(h->lo, lo, lh_bytes);
        std::memcpy(h->hi, hi, lh_bytes);
        std::memcpy(h->rank, rank, i32_bytes);
        std::memcpy(h->pair_id, pair_id, i32_bytes);
    }
    h->index.corners = h->corners;
    h->index.edges = h->edges;
    h->index.tnormals = h->tnormals;
    h->index.lo = h->lo;
    h->index.hi = h->hi;
    h->index.rank = h->rank;
    h->index.pair_id = h->pair_id;
    h->index.n_tris = n_tris;
    if (!h->index.build_blocks()) {
        std::free(h->corners);
        std::free(h->edges);
        std::free(h->tnormals);
        std::free(h->lo);
        std::free(h->hi);
        std::free(h->rank);
        std::free(h->pair_id);
        std::free(h);
        return nullptr;
    }
    return h;
}

DSFF_API int32_t dsff_damage_votes_query(
    const void* handle,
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
    if (!handle) return -2;
    const DamageVotesHandle* h = static_cast<const DamageVotesHandle*>(handle);
    return damage_votes_query_impl(
        h->index, q_pts, has_nrm, nrm_pts, n_q, cell, facing_weight, has_reach, reach, out_pair, out_slow
    );
}

DSFF_API void dsff_damage_votes_destroy(void* handle) {
    if (!handle) return;
    DamageVotesHandle* h = static_cast<DamageVotesHandle*>(handle);
    h->index.destroy_blocks();
    std::free(h->pair_id);
    std::free(h->rank);
    std::free(h->hi);
    std::free(h->lo);
    std::free(h->tnormals);
    std::free(h->edges);
    std::free(h->corners);
    std::free(h);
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
    VotesIndex vi;
    vi.corners = corners;
    vi.edges = edges;
    vi.tnormals = tnormals;
    vi.lo = lo;
    vi.hi = hi;
    vi.rank = rank;
    vi.pair_id = pair_id;
    vi.n_tris = n_tris;
    if (!vi.build_blocks()) return -1;
    const int32_t rc = damage_votes_query_impl(
        vi, q_pts, has_nrm, nrm_pts, n_q, cell, facing_weight, has_reach, reach, out_pair, out_slow
    );
    vi.destroy_blocks();
    return rc;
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

// Exact bit-for-bit C++ replacement for convert/damage/plan.py:_write_normal_deltas.
// buf: vertex buffer bytes (modified in-place at v_arr[i] * stride + o5 + 2..3).
// tri_loc: (n_tris * 3) int32 local indices into 0..nv-1.
// pos, dmg: (nv * 3) float64; v_arr: (nv,) int64 vertex indices into buf.
DSFF_API int32_t dsff_damage_normal_deltas(
    uint8_t* buf,
    int64_t buf_len,
    int32_t stride,
    int32_t o5,
    const int32_t* tri_loc,
    int64_t n_tris,
    const int64_t* v_arr,
    const double* pos,
    const double* dmg,
    int64_t nv,
    int32_t same_pos
) {
    if (nv < 0 || n_tris < 0 || stride <= 0 || o5 < 0 || o5 + 4 > stride) return -2;
    if (nv == 0) return 0;
    if (!buf || !v_arr || !pos || !dmg || (n_tris > 0 && !tri_loc)) return -2;

    size_t n_bytes = 0;
    if (!dsff_mul_size(static_cast<uint64_t>(nv), 3u * sizeof(double), n_bytes)) return -1;
    double* n0 = static_cast<double*>(std::calloc(static_cast<size_t>(nv) * 3u, sizeof(double)));
    double* n1 = same_pos ? nullptr : static_cast<double*>(std::calloc(static_cast<size_t>(nv) * 3u, sizeof(double)));
    if (!n0 || (!same_pos && !n1)) {
        std::free(n0);
        std::free(n1);
        return -1;
    }

    for (int64_t t = 0; t < n_tris; ++t) {
        const int32_t a = tri_loc[t * 3 + 0];
        const int32_t b = tri_loc[t * 3 + 1];
        const int32_t c = tri_loc[t * 3 + 2];
        if (a < 0 || a >= nv || b < 0 || b >= nv || c < 0 || c >= nv) {
            std::free(n0);
            std::free(n1);
            return -2;
        }
        const double* pa = pos + static_cast<int64_t>(a) * 3;
        const double* pb = pos + static_cast<int64_t>(b) * 3;
        const double* pc = pos + static_cast<int64_t>(c) * 3;
        const double e1x = pb[0] - pa[0], e1y = pb[1] - pa[1], e1z = pb[2] - pa[2];
        const double e2x = pc[0] - pa[0], e2y = pc[1] - pa[1], e2z = pc[2] - pa[2];
        const double fx = e1y * e2z - e1z * e2y;
        const double fy = e1z * e2x - e1x * e2z;
        const double fz = e1x * e2y - e1y * e2x;
        n0[static_cast<int64_t>(a) * 3 + 0] += fx;
        n0[static_cast<int64_t>(a) * 3 + 1] += fy;
        n0[static_cast<int64_t>(a) * 3 + 2] += fz;
        n0[static_cast<int64_t>(b) * 3 + 0] += fx;
        n0[static_cast<int64_t>(b) * 3 + 1] += fy;
        n0[static_cast<int64_t>(b) * 3 + 2] += fz;
        n0[static_cast<int64_t>(c) * 3 + 0] += fx;
        n0[static_cast<int64_t>(c) * 3 + 1] += fy;
        n0[static_cast<int64_t>(c) * 3 + 2] += fz;

        if (!same_pos) {
            const double* da = dmg + static_cast<int64_t>(a) * 3;
            const double* db = dmg + static_cast<int64_t>(b) * 3;
            const double* dc = dmg + static_cast<int64_t>(c) * 3;
            const double d1x = db[0] - da[0], d1y = db[1] - da[1], d1z = db[2] - da[2];
            const double d2x = dc[0] - da[0], d2y = dc[1] - da[1], d2z = dc[2] - da[2];
            const double gx = d1y * d2z - d1z * d2y;
            const double gy = d1z * d2x - d1x * d2z;
            const double gz = d1x * d2y - d1y * d2x;
            n1[static_cast<int64_t>(a) * 3 + 0] += gx;
            n1[static_cast<int64_t>(a) * 3 + 1] += gy;
            n1[static_cast<int64_t>(a) * 3 + 2] += gz;
            n1[static_cast<int64_t>(b) * 3 + 0] += gx;
            n1[static_cast<int64_t>(b) * 3 + 1] += gy;
            n1[static_cast<int64_t>(b) * 3 + 2] += gz;
            n1[static_cast<int64_t>(c) * 3 + 0] += gx;
            n1[static_cast<int64_t>(c) * 3 + 1] += gy;
            n1[static_cast<int64_t>(c) * 3 + 2] += gz;
        }
    }

    static constexpr double PI = 3.141592653589793238462643383279502884;
    static constexpr double TWO_PI = 2.0 * PI;
    double sn_sin[256], sn_cos[256];
    for (int b = 0; b < 256; ++b) {
        const double ang = (static_cast<double>(b) / 255.0) * TWO_PI - PI;
        sn_sin[b] = std::sin(ang);
        sn_cos[b] = std::cos(ang);
    }

    auto py_mod_two_pi = [](double x) -> double {
        double r = std::fmod(x, TWO_PI);
        if (r < 0.0) r += TWO_PI;
        if (r >= TWO_PI) r = 0.0;
        return r;
    };

    for (int64_t i = 0; i < nv; ++i) {
        const int64_t off = v_arr[i] * static_cast<int64_t>(stride) + static_cast<int64_t>(o5);
        if (off < 0 || off + 4 > buf_len) {
            std::free(n0);
            std::free(n1);
            return -2;
        }
        const double x0 = n0[i * 3 + 0], y0 = n0[i * 3 + 1], z0 = n0[i * 3 + 2];
        const double l0 = std::sqrt((x0 * x0 + y0 * y0) + z0 * z0);
        double l1 = l0;
        double x1 = x0, y1 = y0, z1 = z0;
        if (!same_pos) {
            x1 = n1[i * 3 + 0];
            y1 = n1[i * 3 + 1];
            z1 = n1[i * 3 + 2];
            l1 = std::sqrt((x1 * x1 + y1 * y1) + z1 * z1);
        }
        if (!(l0 > 1e-12 && (same_pos || l1 > 1e-12))) {
            buf[off + 2] = 128;
            buf[off + 3] = 128;
            continue;
        }
        const uint8_t b0 = buf[off + 0];
        const uint8_t b1 = buf[off + 1];
        const double a0 = (static_cast<double>(b0) / 255.0) * TWO_PI - PI;
        const double a1 = (static_cast<double>(b1) / 255.0) * TWO_PI - PI;
        const double sa0 = sn_sin[b0];
        double vnx = sa0 * sn_sin[b1];
        double vny = sn_cos[b0];
        double vnz = sa0 * sn_cos[b1];
        if (!same_pos) {
            const double il0 = 1.0 / l0;
            const double il1 = 1.0 / l1;
            const double f0x = x0 * il0, f0y = y0 * il0, f0z = z0 * il0;
            const double f1x = x1 * il1, f1y = y1 * il1, f1z = z1 * il1;
            const double cx = f0y * f1z - f0z * f1y;
            const double cy = f0z * f1x - f0x * f1z;
            const double cz = f0x * f1y - f0y * f1x;
            const double s = std::sqrt((cx * cx + cy * cy) + cz * cz);
            if (s >= 1e-9) {
                const double cr = (f0x * f1x + f0y * f1y) + f0z * f1z;
                const double omc = 1.0 - cr;
                const double kx = cx / s, ky = cy / s, kz = cz / s;
                const double kd = (kx * vnx + ky * vny) + kz * vnz;
                const double nx_r = vnx * cr + (ky * vnz - kz * vny) * s + kx * kd * omc;
                const double ny_r = vny * cr + (kz * vnx - kx * vnz) * s + ky * kd * omc;
                const double nz_r = vnz * cr + (kx * vny - ky * vnx) * s + kz * kd * omc;
                vnx = nx_r;
                vny = ny_r;
                vnz = nz_r;
            }
        }
        const double ny_c = (vny < -1.0) ? -1.0 : ((vny > 1.0) ? 1.0 : vny);
        const double dp = py_mod_two_pi((std::acos(ny_c) - a0) + PI) - PI;
        const double da = py_mod_two_pi((std::atan2(vnx, vnz) - a1) + PI) - PI;
        double r0 = std::nearbyint(((dp + PI) / TWO_PI) * 255.0);
        if (r0 < 0.0) r0 = 0.0;
        else if (r0 > 255.0) r0 = 255.0;
        double r1 = std::nearbyint(((da + PI) / TWO_PI) * 255.0);
        if (r1 < 0.0) r1 = 0.0;
        else if (r1 > 255.0) r1 = 255.0;
        buf[off + 2] = static_cast<uint8_t>(r0);
        buf[off + 3] = static_cast<uint8_t>(r1);
    }

    std::free(n0);
    std::free(n1);
    return 0;
}

// Exact bit-for-bit replacement for convert/damage/plan.py:_pin_weights_batch / _pin_weight.
// Uses a 3D cell grid (cell = seam_reach) + SSE2 squared-distance scan over the 27 neighbor cells.
DSFF_API int32_t dsff_pin_weights(
    const double* pts,
    int64_t n_pts,
    const double* queries,
    int64_t n_q,
    double seam_reach,
    double* out_w
) {
    if (n_q < 0 || n_pts < 0 || !(std::isfinite(seam_reach) && seam_reach > 0.0)) return -2;
    if (n_q == 0) return 0;
    if (!queries || !out_w) return -2;
    if (n_pts == 0) {
        for (int64_t i = 0; i < n_q; ++i) out_w[i] = 1.0;
        return 0;
    }
    if (!pts) return -2;

    const double inv_r = 1.0 / seam_reach;
    const double r2_max = seam_reach * seam_reach;

    struct PinKey {
        int32_t cx, cy, cz;
        int32_t idx;
    };
    struct PinRun {
        int32_t cx, cy, cz;
        int32_t start, end;
    };

    if (n_pts > INT32_MAX) return -2;
    size_t items_bytes = 0, coord_bytes = 0;
    if (!dsff_mul_size(static_cast<uint64_t>(n_pts), sizeof(PinKey), items_bytes) ||
        !dsff_mul_size(static_cast<uint64_t>(n_pts), sizeof(double), coord_bytes)) {
        return -1;
    }
    PinKey* items = static_cast<PinKey*>(std::malloc(items_bytes));
    double* px = static_cast<double*>(std::malloc(coord_bytes));
    double* py = static_cast<double*>(std::malloc(coord_bytes));
    double* pz = static_cast<double*>(std::malloc(coord_bytes));
    if (!items || !px || !py || !pz) {
        std::free(items);
        std::free(px);
        std::free(py);
        std::free(pz);
        return -1;
    }
    for (int64_t i = 0; i < n_pts; ++i) {
        items[i].cx = static_cast<int32_t>(std::floor(pts[i * 3 + 0] * inv_r));
        items[i].cy = static_cast<int32_t>(std::floor(pts[i * 3 + 1] * inv_r));
        items[i].cz = static_cast<int32_t>(std::floor(pts[i * 3 + 2] * inv_r));
        items[i].idx = static_cast<int32_t>(i);
    }
    std::sort(items, items + n_pts, [](const PinKey& a, const PinKey& b) {
        if (a.cx != b.cx) return a.cx < b.cx;
        if (a.cy != b.cy) return a.cy < b.cy;
        return a.cz < b.cz;
    });

    PodBuf<PinRun> runs;
    for (int64_t i = 0; i < n_pts;) {
        const int32_t cx = items[i].cx, cy = items[i].cy, cz = items[i].cz;
        int64_t j = i + 1;
        while (j < n_pts && items[j].cx == cx && items[j].cy == cy && items[j].cz == cz) ++j;
        for (int64_t k = i; k < j; ++k) {
            const int32_t orig = items[k].idx;
            px[k] = pts[orig * 3 + 0];
            py[k] = pts[orig * 3 + 1];
            pz[k] = pts[orig * 3 + 2];
        }
        if (!runs.push({cx, cy, cz, static_cast<int32_t>(i), static_cast<int32_t>(j)})) {
            runs.destroy();
            std::free(items);
            std::free(px);
            std::free(py);
            std::free(pz);
            return -1;
        }
        i = j;
    }
    std::free(items);

    auto hash3 = [](int32_t cx, int32_t cy, int32_t cz) -> uint64_t {
        uint64_t h = static_cast<uint64_t>(static_cast<uint32_t>(cx)) * 0x9E3779B185EBCA87ULL;
        h ^= static_cast<uint64_t>(static_cast<uint32_t>(cy)) * 0xC2B2AE3D27D4EB4FULL;
        h ^= static_cast<uint64_t>(static_cast<uint32_t>(cz)) * 0x165667B19E3779F9ULL;
        h ^= h >> 33;
        h *= 0xFF51AFD7ED558CCDULL;
        h ^= h >> 33;
        return h;
    };

    size_t cap = 16;
    if (!dsff_pow2_cap(static_cast<uint64_t>(runs.len) * 2u, sizeof(int32_t), cap, 16u)) {
        runs.destroy();
        std::free(px);
        std::free(py);
        std::free(pz);
        return -1;
    }
    const size_t mask = cap - 1;
    int32_t* htab = static_cast<int32_t*>(std::malloc(cap * sizeof(int32_t)));
    if (!htab) {
        runs.destroy();
        std::free(px);
        std::free(py);
        std::free(pz);
        return -1;
    }
    for (size_t i = 0; i < cap; ++i) htab[i] = -1;
    for (int64_t r = 0; r < runs.len; ++r) {
        size_t slot = static_cast<size_t>(hash3(runs.data[r].cx, runs.data[r].cy, runs.data[r].cz)) & mask;
        while (htab[slot] != -1) slot = (slot + 1) & mask;
        htab[slot] = static_cast<int32_t>(r);
    }

    auto lookup = [&](int32_t cx, int32_t cy, int32_t cz) -> int32_t {
        size_t slot = static_cast<size_t>(hash3(cx, cy, cz)) & mask;
        while (htab[slot] != -1) {
            const int32_t r = htab[slot];
            if (runs.data[r].cx == cx && runs.data[r].cy == cy && runs.data[r].cz == cz) return r;
            slot = (slot + 1) & mask;
        }
        return -1;
    };

    for (int64_t qi = 0; qi < n_q; ++qi) {
        const double qx = queries[qi * 3 + 0];
        const double qy = queries[qi * 3 + 1];
        const double qz = queries[qi * 3 + 2];
        const int32_t cx = static_cast<int32_t>(std::floor(qx * inv_r));
        const int32_t cy = static_cast<int32_t>(std::floor(qy * inv_r));
        const int32_t cz = static_cast<int32_t>(std::floor(qz * inv_r));

        double best2 = r2_max;
#if DSFF_HAS_SSE2
        const __m128d vqx = _mm_set1_pd(qx);
        const __m128d vqy = _mm_set1_pd(qy);
        const __m128d vqz = _mm_set1_pd(qz);
        __m128d vbest = _mm_set1_pd(r2_max);
#endif
        bool any_cell = false;
        for (int dx = -1; dx <= 1; ++dx) {
            for (int dy = -1; dy <= 1; ++dy) {
                for (int dz = -1; dz <= 1; ++dz) {
                    const int32_t r = lookup(cx + dx, cy + dy, cz + dz);
                    if (r < 0) continue;
                    any_cell = true;
                    const int32_t st = runs.data[r].start;
                    const int32_t en = runs.data[r].end;
                    int32_t k = st;
#if DSFF_HAS_SSE2
                    for (; k + 1 < en; k += 2) {
                        const __m128d ex = _mm_sub_pd(_mm_loadu_pd(px + k), vqx);
                        const __m128d ey = _mm_sub_pd(_mm_loadu_pd(py + k), vqy);
                        const __m128d ez = _mm_sub_pd(_mm_loadu_pd(pz + k), vqz);
                        const __m128d d2 = _mm_add_pd(_mm_add_pd(_mm_mul_pd(ex, ex), _mm_mul_pd(ey, ey)), _mm_mul_pd(ez, ez));
                        vbest = _mm_min_pd(vbest, d2);
                    }
#endif
                    for (; k < en; ++k) {
                        const double ex = px[k] - qx;
                        const double ey = py[k] - qy;
                        const double ez = pz[k] - qz;
                        const double d2 = (ex * ex + ey * ey) + ez * ez;
                        if (d2 < best2) best2 = d2;
                    }
                }
            }
        }
        if (!any_cell) {
            out_w[qi] = 1.0;
            continue;
        }
#if DSFF_HAS_SSE2
        alignas(16) double b_arr[2];
        _mm_store_pd(b_arr, vbest);
        if (b_arr[0] < best2) best2 = b_arr[0];
        if (b_arr[1] < best2) best2 = b_arr[1];
#endif
        if (best2 >= r2_max) {
            out_w[qi] = 1.0;
        } else {
            const double t = std::sqrt(best2) * inv_r;
            out_w[qi] = t * t * (3.0 - 2.0 * t);
        }
    }

    std::free(htab);
    runs.destroy();
    std::free(px);
    std::free(py);
    std::free(pz);
    return 0;
}
