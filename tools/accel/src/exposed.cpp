#include "accel.h"

#include <algorithm>
#include <cmath>
#include <limits>

#if defined(__SSE2__) || defined(_M_X64) || defined(__wasm_simd128__)
#include <emmintrin.h>
#define DSFF_HAS_SSE2 1
#else
#define DSFF_HAS_SSE2 0
#endif

// Exact C++ translation of convert/damage/exposed.py:_ray_panel_visibility
// (_ray_view_step + _ray_cell_grid) under strict IEEE-754 non-FMA semantics.

namespace {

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

struct Vec3 {
    double x, y, z;
};

inline Vec3 cross3(Vec3 a, Vec3 b) {
    return {
        a.y * b.z - a.z * b.y,
        a.z * b.x - a.x * b.z,
        a.x * b.y - a.y * b.x,
    };
}

struct ExpTri {
    double p[9];
    double x0, x1, y0, y1, z0, z1;
    int32_t orig_oi;
    int8_t zid;
};

struct ExpBvhNode {
    double x0[2], x1[2];
    double y0[2], y1[2];
    double z0[2], z1[2];
    int32_t child[2];  // >= 0: internal node; < 0: leaf index (~child)
};

struct ExpBvhLeaf {
    int32_t start;
    int32_t count;
};

struct ExpBvhItem {
    double cx, cy, cz;
    double x0, x1, y0, y1, z0, z1;
    int32_t oi;
};

struct ExpBvh {
    PodBuf<ExpBvhNode> nodes;
    PodBuf<ExpBvhLeaf> leaves;
    PodBuf<ExpTri> tris;
    double root_x0 = 0.0, root_x1 = 0.0;
    double root_y0 = 0.0, root_y1 = 0.0;
    double root_z0 = 0.0, root_z1 = 0.0;
    int32_t root = -1;  // >= 0: internal node; < 0: leaf (~root)

    void destroy() {
        nodes.destroy();
        leaves.destroy();
        tris.destroy();
    }

    bool build(const double* occ_tris, const int8_t* occ_zid, int64_t n_occ) {
        PodBuf<ExpBvhItem> items;
        if (!items.reserve(n_occ) || !tris.reserve(n_occ)) {
            items.destroy();
            return false;
        }
        const double pos_inf = std::numeric_limits<double>::infinity();
        for (int64_t oi = 0; oi < n_occ; ++oi) {
            const double* ot = occ_tris + oi * 9;
            double x0 = ot[0], x1 = ot[0];
            double y0 = ot[1], y1 = ot[1];
            double z0 = ot[2], z1 = ot[2];
            for (int c = 1; c < 3; ++c) {
                const double ox = ot[c * 3 + 0], oy = ot[c * 3 + 1], oz = ot[c * 3 + 2];
                if (ox < x0) x0 = ox;
                if (ox > x1) x1 = ox;
                if (oy < y0) y0 = oy;
                if (oy > y1) y1 = oy;
                if (oz < z0) z0 = oz;
                if (oz > z1) z1 = oz;
            }
            const double span = std::max(x1 - x0, std::max(y1 - y0, z1 - z0));
            const double pad = 1e-4 * span + 1e-6;
            items.data[oi] = {
                0.5 * (x0 + x1),
                0.5 * (y0 + y1),
                0.5 * (z0 + z1),
                x0 - pad,
                x1 + pad,
                y0 - pad,
                y1 + pad,
                z0 - pad,
                z1 + pad,
                static_cast<int32_t>(oi),
            };
        }
        items.len = n_occ;

        struct BuildTask {
            int32_t start;
            int32_t count;
            int32_t parent;  // -1 for root
            int32_t slot;    // 0 or 1
        };
        PodBuf<BuildTask> stack;
        if (!stack.push({0, static_cast<int32_t>(n_occ), -1, 0})) {
            items.destroy();
            stack.destroy();
            return false;
        }

        constexpr int32_t LEAF_MAX = 8;
        while (stack.len > 0) {
            const BuildTask task = stack.data[--stack.len];
            double bx0 = pos_inf, bx1 = -pos_inf;
            double by0 = pos_inf, by1 = -pos_inf;
            double bz0 = pos_inf, bz1 = -pos_inf;
            double cx0 = pos_inf, cx1 = -pos_inf;
            double cy0 = pos_inf, cy1 = -pos_inf;
            double cz0 = pos_inf, cz1 = -pos_inf;
            for (int32_t i = task.start; i < task.start + task.count; ++i) {
                const ExpBvhItem& it = items.data[i];
                if (it.x0 < bx0) bx0 = it.x0;
                if (it.x1 > bx1) bx1 = it.x1;
                if (it.y0 < by0) by0 = it.y0;
                if (it.y1 > by1) by1 = it.y1;
                if (it.z0 < bz0) bz0 = it.z0;
                if (it.z1 > bz1) bz1 = it.z1;
                if (it.cx < cx0) cx0 = it.cx;
                if (it.cx > cx1) cx1 = it.cx;
                if (it.cy < cy0) cy0 = it.cy;
                if (it.cy > cy1) cy1 = it.cy;
                if (it.cz < cz0) cz0 = it.cz;
                if (it.cz > cz1) cz1 = it.cz;
            }
            if (task.parent < 0) {
                root_x0 = bx0; root_x1 = bx1;
                root_y0 = by0; root_y1 = by1;
                root_z0 = bz0; root_z1 = bz1;
            } else {
                ExpBvhNode& pn = nodes.data[task.parent];
                pn.x0[task.slot] = bx0; pn.x1[task.slot] = bx1;
                pn.y0[task.slot] = by0; pn.y1[task.slot] = by1;
                pn.z0[task.slot] = bz0; pn.z1[task.slot] = bz1;
            }

            if (task.count <= LEAF_MAX) {
                const int32_t lid = static_cast<int32_t>(leaves.len);
                const int32_t t_start = static_cast<int32_t>(tris.len);
                for (int32_t i = task.start; i < task.start + task.count; ++i) {
                    const ExpBvhItem& it = items.data[i];
                    ExpTri et{};
                    std::memcpy(et.p, occ_tris + static_cast<int64_t>(it.oi) * 9, 9 * sizeof(double));
                    et.x0 = it.x0; et.x1 = it.x1;
                    et.y0 = it.y0; et.y1 = it.y1;
                    et.z0 = it.z0; et.z1 = it.z1;
                    et.orig_oi = it.oi;
                    et.zid = occ_zid[it.oi];
                    tris.data[tris.len++] = et;
                }
                if (!leaves.push({t_start, task.count})) {
                    items.destroy();
                    stack.destroy();
                    return false;
                }
                if (task.parent < 0) {
                    root = ~lid;
                } else {
                    nodes.data[task.parent].child[task.slot] = ~lid;
                }
                continue;
            }

            // 8-bin Surface Area Heuristic split across all 3 axes (falls back to midpoint if degenerate).
            constexpr int N_BINS = 8;
            int best_axis = -1;
            int best_split_bin = -1;
            double best_cost = pos_inf;
            const double c_lo[3] = {cx0, cy0, cz0};
            const double c_hi[3] = {cx1, cy1, cz1};

            struct Bin {
                double x0, x1, y0, y1, z0, z1;
                int32_t cnt;
            };
            auto box_area = [](double x0, double x1, double y0, double y1, double z0, double z1) -> double {
                const double dx = x1 - x0, dy = y1 - y0, dz = z1 - z0;
                return (dx * dy + dy * dz) + dz * dx;
            };

            for (int axis = 0; axis < 3; ++axis) {
                const double span = c_hi[axis] - c_lo[axis];
                if (!(span > 1e-12)) continue;
                Bin bins[N_BINS];
                for (int b = 0; b < N_BINS; ++b) {
                    bins[b] = {pos_inf, -pos_inf, pos_inf, -pos_inf, pos_inf, -pos_inf, 0};
                }
                const double scale = static_cast<double>(N_BINS) / span;
                const double base_c = c_lo[axis];
                for (int32_t i = task.start; i < task.start + task.count; ++i) {
                    const ExpBvhItem& it = items.data[i];
                    const double c = (axis == 0) ? it.cx : ((axis == 1) ? it.cy : it.cz);
                    int bi = static_cast<int>((c - base_c) * scale);
                    if (bi < 0) bi = 0;
                    else if (bi >= N_BINS) bi = N_BINS - 1;
                    Bin& bn = bins[bi];
                    if (it.x0 < bn.x0) bn.x0 = it.x0;
                    if (it.x1 > bn.x1) bn.x1 = it.x1;
                    if (it.y0 < bn.y0) bn.y0 = it.y0;
                    if (it.y1 > bn.y1) bn.y1 = it.y1;
                    if (it.z0 < bn.z0) bn.z0 = it.z0;
                    if (it.z1 > bn.z1) bn.z1 = it.z1;
                    bn.cnt++;
                }
                double l_area[N_BINS - 1];
                int32_t l_cnt[N_BINS - 1];
                double lx0 = pos_inf, lx1 = -pos_inf, ly0 = pos_inf, ly1 = -pos_inf, lz0 = pos_inf, lz1 = -pos_inf;
                int32_t lc = 0;
                for (int b = 0; b < N_BINS - 1; ++b) {
                    if (bins[b].cnt > 0) {
                        if (bins[b].x0 < lx0) lx0 = bins[b].x0;
                        if (bins[b].x1 > lx1) lx1 = bins[b].x1;
                        if (bins[b].y0 < ly0) ly0 = bins[b].y0;
                        if (bins[b].y1 > ly1) ly1 = bins[b].y1;
                        if (bins[b].z0 < lz0) lz0 = bins[b].z0;
                        if (bins[b].z1 > lz1) lz1 = bins[b].z1;
                        lc += bins[b].cnt;
                    }
                    l_cnt[b] = lc;
                    l_area[b] = (lc > 0) ? box_area(lx0, lx1, ly0, ly1, lz0, lz1) : 0.0;
                }
                double rx0 = pos_inf, rx1 = -pos_inf, ry0 = pos_inf, ry1 = -pos_inf, rz0 = pos_inf, rz1 = -pos_inf;
                int32_t rc = 0;
                for (int b = N_BINS - 1; b >= 1; --b) {
                    if (bins[b].cnt > 0) {
                        if (bins[b].x0 < rx0) rx0 = bins[b].x0;
                        if (bins[b].x1 > rx1) rx1 = bins[b].x1;
                        if (bins[b].y0 < ry0) ry0 = bins[b].y0;
                        if (bins[b].y1 > ry1) ry1 = bins[b].y1;
                        if (bins[b].z0 < rz0) rz0 = bins[b].z0;
                        if (bins[b].z1 > rz1) rz1 = bins[b].z1;
                        rc += bins[b].cnt;
                    }
                    const int32_t n_left = l_cnt[b - 1];
                    if (n_left > 0 && rc > 0) {
                        const double cost = static_cast<double>(n_left) * l_area[b - 1] +
                                            static_cast<double>(rc) * box_area(rx0, rx1, ry0, ry1, rz0, rz1);
                        if (cost < best_cost) {
                            best_cost = cost;
                            best_axis = axis;
                            best_split_bin = b;
                        }
                    }
                }
            }

            ExpBvhItem* beg = items.data + task.start;
            ExpBvhItem* end = beg + task.count;
            int32_t mid = task.start + (task.count >> 1);
            if (best_axis >= 0) {
                const double scale = static_cast<double>(N_BINS) / (c_hi[best_axis] - c_lo[best_axis]);
                const double base_c = c_lo[best_axis];
                ExpBvhItem* part = std::partition(beg, end, [&](const ExpBvhItem& it) {
                    const double c = (best_axis == 0) ? it.cx : ((best_axis == 1) ? it.cy : it.cz);
                    int bi = static_cast<int>((c - base_c) * scale);
                    if (bi < 0) bi = 0;
                    else if (bi >= N_BINS) bi = N_BINS - 1;
                    return bi < best_split_bin;
                });
                const int32_t n_left = static_cast<int32_t>(part - beg);
                if (n_left > 0 && n_left < task.count) {
                    mid = task.start + n_left;
                }
            } else {
                const double ex = cx1 - cx0, ey = cy1 - cy0, ez = cz1 - cz0;
                const int axis = (ex >= ey && ex >= ez) ? 0 : ((ey >= ez) ? 1 : 2);
                ExpBvhItem* midp = items.data + mid;
                if (axis == 0) {
                    std::nth_element(beg, midp, end, [](const ExpBvhItem& a, const ExpBvhItem& b) { return a.cx < b.cx; });
                } else if (axis == 1) {
                    std::nth_element(beg, midp, end, [](const ExpBvhItem& a, const ExpBvhItem& b) { return a.cy < b.cy; });
                } else {
                    std::nth_element(beg, midp, end, [](const ExpBvhItem& a, const ExpBvhItem& b) { return a.cz < b.cz; });
                }
            }

            const int32_t nid = static_cast<int32_t>(nodes.len);
            ExpBvhNode nd{};
            nd.child[0] = -1;
            nd.child[1] = -1;
            if (!nodes.push(nd)) {
                items.destroy();
                stack.destroy();
                return false;
            }
            if (task.parent < 0) {
                root = nid;
            } else {
                nodes.data[task.parent].child[task.slot] = nid;
            }
            if (!stack.push({mid, task.start + task.count - mid, nid, 1}) ||
                !stack.push({task.start, mid - task.start, nid, 0})) {
                items.destroy();
                stack.destroy();
                return false;
            }
        }
        items.destroy();
        stack.destroy();
        return true;
    }
};

static inline bool ray_box_hit_scalar(
    double ox, double oy, double oz,
    double idx, double idy, double idz,
    int zx, int zy, int zz,
    int nx, int ny, int nz,
    double x0, double x1, double y0, double y1, double z0, double z1,
    double tmin, double tmax
) {
    if (zx) {
        if (ox < x0 || ox > x1) return false;
    } else {
        const double tx0 = ((nx ? x1 : x0) - ox) * idx;
        const double tx1 = ((nx ? x0 : x1) - ox) * idx;
        if (tx0 > tmin) tmin = tx0;
        if (tx1 < tmax) tmax = tx1;
        if (tmin > tmax) return false;
    }
    if (zy) {
        if (oy < y0 || oy > y1) return false;
    } else {
        const double ty0 = ((ny ? y1 : y0) - oy) * idy;
        const double ty1 = ((ny ? y0 : y1) - oy) * idy;
        if (ty0 > tmin) tmin = ty0;
        if (ty1 < tmax) tmax = ty1;
        if (tmin > tmax) return false;
    }
    if (zz) {
        if (oz < z0 || oz > z1) return false;
    } else {
        const double tz0 = ((nz ? z1 : z0) - oz) * idz;
        const double tz1 = ((nz ? z0 : z1) - oz) * idz;
        if (tz0 > tmin) tmin = tz0;
        if (tz1 < tmax) tmax = tz1;
        if (tmin > tmax) return false;
    }
    return true;
}

static inline int ray_node_hit2(
    const ExpBvhNode& nd,
    double ox, double oy, double oz,
    double idx, double idy, double idz,
    int zx, int zy, int zz,
    int nx, int ny, int nz,
    double tmin_in, double tmax_in,
    double out_tenter[2]
) {
#if DSFF_HAS_SSE2
    __m128d vtmin = _mm_set1_pd(tmin_in);
    __m128d vtmax = _mm_set1_pd(tmax_in);
    const __m128d vmiss = _mm_set1_pd(1e301);
    if (zx) {
        const __m128d vox = _mm_set1_pd(ox);
        const __m128d ok = _mm_and_pd(_mm_cmpge_pd(vox, _mm_loadu_pd(nd.x0)), _mm_cmple_pd(vox, _mm_loadu_pd(nd.x1)));
        vtmin = _mm_or_pd(_mm_and_pd(ok, vtmin), _mm_andnot_pd(ok, vmiss));
    } else {
        const __m128d vox = _mm_set1_pd(ox);
        const __m128d vidx = _mm_set1_pd(idx);
        const __m128d lo = _mm_loadu_pd(nx ? nd.x1 : nd.x0);
        const __m128d hi = _mm_loadu_pd(nx ? nd.x0 : nd.x1);
        vtmin = _mm_max_pd(vtmin, _mm_mul_pd(_mm_sub_pd(lo, vox), vidx));
        vtmax = _mm_min_pd(vtmax, _mm_mul_pd(_mm_sub_pd(hi, vox), vidx));
    }
    if (zy) {
        const __m128d voy = _mm_set1_pd(oy);
        const __m128d ok = _mm_and_pd(_mm_cmpge_pd(voy, _mm_loadu_pd(nd.y0)), _mm_cmple_pd(voy, _mm_loadu_pd(nd.y1)));
        vtmin = _mm_or_pd(_mm_and_pd(ok, vtmin), _mm_andnot_pd(ok, vmiss));
    } else {
        const __m128d voy = _mm_set1_pd(oy);
        const __m128d vidy = _mm_set1_pd(idy);
        const __m128d lo = _mm_loadu_pd(ny ? nd.y1 : nd.y0);
        const __m128d hi = _mm_loadu_pd(ny ? nd.y0 : nd.y1);
        vtmin = _mm_max_pd(vtmin, _mm_mul_pd(_mm_sub_pd(lo, voy), vidy));
        vtmax = _mm_min_pd(vtmax, _mm_mul_pd(_mm_sub_pd(hi, voy), vidy));
    }
    if (zz) {
        const __m128d voz = _mm_set1_pd(oz);
        const __m128d ok = _mm_and_pd(_mm_cmpge_pd(voz, _mm_loadu_pd(nd.z0)), _mm_cmple_pd(voz, _mm_loadu_pd(nd.z1)));
        vtmin = _mm_or_pd(_mm_and_pd(ok, vtmin), _mm_andnot_pd(ok, vmiss));
    } else {
        const __m128d voz = _mm_set1_pd(oz);
        const __m128d vidz = _mm_set1_pd(idz);
        const __m128d lo = _mm_loadu_pd(nz ? nd.z1 : nd.z0);
        const __m128d hi = _mm_loadu_pd(nz ? nd.z0 : nd.z1);
        vtmin = _mm_max_pd(vtmin, _mm_mul_pd(_mm_sub_pd(lo, voz), vidz));
        vtmax = _mm_min_pd(vtmax, _mm_mul_pd(_mm_sub_pd(hi, voz), vidz));
    }
    const int mask = _mm_movemask_pd(_mm_cmple_pd(vtmin, vtmax));
    if (mask) _mm_storeu_pd(out_tenter, vtmin);
    return mask;
#else
    int mask = 0;
    for (int s = 0; s < 2; ++s) {
        double tmin = tmin_in, tmax = tmax_in;
        if (zx) {
            if (ox < nd.x0[s] || ox > nd.x1[s]) continue;
        } else {
            const double tx0 = ((nx ? nd.x1[s] : nd.x0[s]) - ox) * idx;
            const double tx1 = ((nx ? nd.x0[s] : nd.x1[s]) - ox) * idx;
            if (tx0 > tmin) tmin = tx0;
            if (tx1 < tmax) tmax = tx1;
            if (tmin > tmax) continue;
        }
        if (zy) {
            if (oy < nd.y0[s] || oy > nd.y1[s]) continue;
        } else {
            const double ty0 = ((ny ? nd.y1[s] : nd.y0[s]) - oy) * idy;
            const double ty1 = ((ny ? nd.y0[s] : nd.y1[s]) - oy) * idy;
            if (ty0 > tmin) tmin = ty0;
            if (ty1 < tmax) tmax = ty1;
            if (tmin > tmax) continue;
        }
        if (zz) {
            if (oz < nd.z0[s] || oz > nd.z1[s]) continue;
        } else {
            const double tz0 = ((nz ? nd.z1[s] : nd.z0[s]) - oz) * idz;
            const double tz1 = ((nz ? nd.z0[s] : nd.z1[s]) - oz) * idz;
            if (tz0 > tmin) tmin = tz0;
            if (tz1 < tmax) tmax = tz1;
            if (tmin > tmax) continue;
        }
        out_tenter[s] = tmin;
        mask |= (1 << s);
    }
    return mask;
#endif
}

}  // namespace

DSFF_API int32_t dsff_exposed_ray_visibility(
    const double* tris,
    int64_t n_tris,
    const double* occ_tris,
    const int8_t* occ_zid,
    int64_t n_occ,
    const double* dirs,
    int32_t n_dirs,
    int32_t n_zones,
    double ray_eps,
    double ray_cell,
    double* best_miss,
    double* best_panel
) {
    if (n_tris < 0 || n_occ < 0 || n_dirs < 0 || n_zones < 0 ||
        !(std::isfinite(ray_eps) && ray_eps >= 0.0) || !(std::isfinite(ray_cell) && ray_cell > 0.0)) {
        return -2;
    }
    if (n_tris == 0) return 0;
    if (!tris || !best_miss || (n_zones > 0 && !best_panel)) return -2;

    for (int64_t i = 0; i < n_tris; ++i) best_miss[i] = 0.0;
    const int64_t panel_len = n_tris * static_cast<int64_t>(n_zones);
    for (int64_t i = 0; i < panel_len; ++i) best_panel[i] = 0.0;

    if (n_occ == 0) {
        for (int64_t i = 0; i < n_tris; ++i) best_miss[i] = 1.0;
        return 0;
    }
    if (!occ_tris || !occ_zid || (n_dirs > 0 && !dirs)) return -2;
    if (n_dirs == 0) return 0;

    for (int64_t i = 0; i < n_tris * 9; ++i) {
        if (!std::isfinite(tris[i])) return -2;
    }
    for (int64_t i = 0; i < n_occ * 9; ++i) {
        if (!std::isfinite(occ_tris[i])) return -2;
    }
    for (int64_t i = 0; i < static_cast<int64_t>(n_dirs) * 3; ++i) {
        if (!std::isfinite(dirs[i])) return -2;
    }

    // Track which zones actually appear among occluders for exact dominance skipping.
    uint64_t occ_zmask = 0;
    for (int64_t oi = 0; oi < n_occ; ++oi) {
        const int8_t z = occ_zid[oi];
        if (z >= 0 && z < n_zones && z < 64) {
            occ_zmask |= (1ULL << static_cast<uint32_t>(z));
        }
    }
    const bool can_zskip = (n_zones <= 64);

    PodBuf<double> nrms;
    PodBuf<double> probes;
    ExpBvh bvh;

    auto cleanup = [&]() {
        nrms.destroy();
        probes.destroy();
        bvh.destroy();
    };

    const int64_t n_probes_max = n_tris * 7;
    if (!nrms.reserve(n_tris * 3) || !probes.reserve(n_probes_max * 3)) {
        cleanup();
        return -1;
    }
    if (!bvh.build(occ_tris, occ_zid, n_occ)) {
        cleanup();
        return -1;
    }

    // Precompute triangle unit normals and 7 interior barycentric probes per triangle.
    for (int64_t t = 0; t < n_tris; ++t) {
        const double* tr = tris + t * 9;
        const double p0x = tr[0], p0y = tr[1], p0z = tr[2];
        const double p1x = tr[3], p1y = tr[4], p1z = tr[5];
        const double p2x = tr[6], p2y = tr[7], p2z = tr[8];

        const double e1x = p1x - p0x, e1y = p1y - p0y, e1z = p1z - p0z;
        const double e2x = p2x - p0x, e2y = p2y - p0y, e2z = p2z - p0z;
        const double cx = e1y * e2z - e1z * e2y;
        const double cy = e1z * e2x - e1x * e2z;
        const double cz = e1x * e2y - e1y * e2x;
        const double clen = std::sqrt((cx * cx + cy * cy) + cz * cz);
        const double denom = clen > 1e-12 ? clen : 1e-12;
        nrms.data[t * 3 + 0] = cx / denom;
        nrms.data[t * 3 + 1] = cy / denom;
        nrms.data[t * 3 + 2] = cz / denom;

        const double mx = ((p0x + p1x) + p2x) / 3.0;
        const double my = ((p0y + p1y) + p2y) / 3.0;
        const double mz = ((p0z + p1z) + p2z) / 3.0;

        double* pr = probes.data + t * 21;
        pr[0] = mx; pr[1] = my; pr[2] = mz;
        pr[3] = p0x + (mx - p0x) * 0.25;
        pr[4] = p0y + (my - p0y) * 0.25;
        pr[5] = p0z + (mz - p0z) * 0.25;
        pr[6] = p1x + (mx - p1x) * 0.25;
        pr[7] = p1y + (my - p1y) * 0.25;
        pr[8] = p1z + (mz - p1z) * 0.25;
        pr[9] = p2x + (mx - p2x) * 0.25;
        pr[10] = p2y + (my - p2y) * 0.25;
        pr[11] = p2z + (mz - p2z) * 0.25;
        const double m01x = 0.5 * (p0x + p1x), m01y = 0.5 * (p0y + p1y), m01z = 0.5 * (p0z + p1z);
        const double m12x = 0.5 * (p1x + p2x), m12y = 0.5 * (p1y + p2y), m12z = 0.5 * (p1z + p2z);
        const double m20x = 0.5 * (p2x + p0x), m20y = 0.5 * (p2y + p0y), m20z = 0.5 * (p2z + p0z);
        pr[12] = m01x + (mx - m01x) * 0.25;
        pr[13] = m01y + (my - m01y) * 0.25;
        pr[14] = m01z + (mz - m01z) * 0.25;
        pr[15] = m12x + (mx - m12x) * 0.25;
        pr[16] = m12y + (my - m12y) * 0.25;
        pr[17] = m12z + (mz - m12z) * 0.25;
        pr[18] = m20x + (mx - m20x) * 0.25;
        pr[19] = m20y + (my - m20y) * 0.25;
        pr[20] = m20z + (mz - m20z) * 0.25;
    }

    const double pos_inf = std::numeric_limits<double>::infinity();
    const ExpBvhNode* nodes = bvh.nodes.data;
    const ExpBvhLeaf* leaves = bvh.leaves.data;
    const ExpTri* btris = bvh.tris.data;
    const int32_t root = bvh.root;
    const double tmin_ray = ray_eps - 1e-4;

    auto is_dominated = [&](int64_t tid, double dot_t) -> bool {
        if (!can_zskip || dot_t > best_miss[tid]) return false;
        const double* bp = best_panel + tid * static_cast<int64_t>(n_zones);
        uint64_t m = occ_zmask;
        for (int32_t z = 0; m && z < n_zones; ++z, m >>= 1) {
            if ((m & 1ULL) && dot_t > bp[z]) return false;
        }
        return true;
    };

    for (int32_t di = 0; di < n_dirs; ++di) {
        const Vec3 d{dirs[di * 3 + 0], dirs[di * 3 + 1], dirs[di * 3 + 2]};
        const Vec3 ref = (std::fabs(d.y) < 0.99) ? Vec3{0.0, 1.0, 0.0} : Vec3{0.0, 0.0, 1.0};
        Vec3 u = cross3(ref, d);
        const double ulen = std::sqrt((u.x * u.x + u.y * u.y) + u.z * u.z);
        if (!(ulen > 0.0)) {
            cleanup();
            return -2;
        }
        u.x /= ulen;
        u.y /= ulen;
        u.z /= ulen;
        const Vec3 v = cross3(d, u);

        const int zx = (d.x == 0.0) ? 1 : 0;
        const int zy = (d.y == 0.0) ? 1 : 0;
        const int zz = (d.z == 0.0) ? 1 : 0;
        const int nx = (d.x < 0.0) ? 1 : 0;
        const int ny = (d.y < 0.0) ? 1 : 0;
        const int nz = (d.z < 0.0) ? 1 : 0;
        const double idx = zx ? 0.0 : (1.0 / d.x);
        const double idy = zy ? 0.0 : (1.0 / d.y);
        const double idz = zz ? 0.0 : (1.0 / d.z);

        for (int64_t tid = 0; tid < n_tris; ++tid) {
            const double dot_t =
                (nrms.data[tid * 3 + 0] * d.x + nrms.data[tid * 3 + 1] * d.y) + nrms.data[tid * 3 + 2] * d.z;
            if (!(dot_t > 1e-3)) continue;
            if (is_dominated(tid, dot_t)) continue;

            const double* pr = probes.data + tid * 21;
            for (int k = 0; k < 7; ++k) {
                const double px = pr[k * 3 + 0], py = pr[k * 3 + 1], pz = pr[k * 3 + 2];
                if (!ray_box_hit_scalar(
                        px, py, pz, idx, idy, idz, zx, zy, zz, nx, ny, nz,
                        bvh.root_x0, bvh.root_x1, bvh.root_y0, bvh.root_y1, bvh.root_z0, bvh.root_z1,
                        tmin_ray, 1e300)) {
                    if (dot_t > best_miss[tid]) best_miss[tid] = dot_t;
                    if (is_dominated(tid, dot_t)) break;
                    continue;
                }

                const double pu_l = (px * u.x + py * u.y) + pz * u.z;
                const double pv_l = (px * v.x + py * v.y) + pz * v.z;
                const double pd_l = (px * d.x + py * d.y) + pz * d.z;
                const double pd_thresh = pd_l + ray_eps;

                double best_dist = pos_inf;
                double tmax_ray = 1e300;
                int32_t best_oi = INT32_MAX;
                int8_t best_zid = -1;

                int32_t st_node[128];
                double st_t[128];
                int sp = 0;
                st_node[sp] = root;
                st_t[sp] = tmin_ray;
                ++sp;

                while (sp > 0) {
                    --sp;
                    if (st_t[sp] > tmax_ray) continue;
                    const int32_t cur = st_node[sp];
                    if (cur < 0) {
                        const ExpBvhLeaf& lf = leaves[~cur];
                        for (int32_t li = lf.start; li < lf.start + lf.count; ++li) {
                            const ExpTri& tr = btris[li];
                            if (!ray_box_hit_scalar(
                                    px, py, pz, idx, idy, idz, zx, zy, zz, nx, ny, nz,
                                    tr.x0, tr.x1, tr.y0, tr.y1, tr.z0, tr.z1, tmin_ray, tmax_ray)) {
                                continue;
                            }
                            const double* ot = tr.p;
                            const double td0 = (ot[0] * d.x + ot[1] * d.y) + ot[2] * d.z;
                            const double td1 = (ot[3] * d.x + ot[4] * d.y) + ot[5] * d.z;
                            const double td2 = (ot[6] * d.x + ot[7] * d.y) + ot[8] * d.z;
                            const double td_min = std::min(td0, std::min(td1, td2));
                            const double td_max = std::max(td0, std::max(td1, td2));
                            const double d_pad = 1e-5 * (td_max - td_min) + 1e-11;
                            if (td_max + d_pad <= pd_thresh || ((td_min - d_pad) - pd_l) > best_dist) continue;

                            const double tu0 = (ot[0] * u.x + ot[1] * u.y) + ot[2] * u.z;
                            const double tu1 = (ot[3] * u.x + ot[4] * u.y) + ot[5] * u.z;
                            const double tu2 = (ot[6] * u.x + ot[7] * u.y) + ot[8] * u.z;
                            const double tu_min = std::min(tu0, std::min(tu1, tu2));
                            const double tu_max = std::max(tu0, std::max(tu1, tu2));
                            const double u_pad = 1e-5 * (tu_max - tu_min) + 1e-11;
                            if (pu_l < tu_min - u_pad || pu_l > tu_max + u_pad) continue;

                            const double tv0 = (ot[0] * v.x + ot[1] * v.y) + ot[2] * v.z;
                            const double tv1 = (ot[3] * v.x + ot[4] * v.y) + ot[5] * v.z;
                            const double tv2 = (ot[6] * v.x + ot[7] * v.y) + ot[8] * v.z;
                            const double tv_min = std::min(tv0, std::min(tv1, tv2));
                            const double tv_max = std::max(tv0, std::max(tv1, tv2));
                            const double v_pad = 1e-5 * (tv_max - tv_min) + 1e-11;
                            if (pv_l < tv_min - v_pad || pv_l > tv_max + v_pad) continue;

                            const double e1u = tu1 - tu0, e1v = tv1 - tv0;
                            const double e2u = tu2 - tu0, e2v = tv2 - tv0;
                            const double det = e1u * e2v - e1v * e2u;
                            if (!(std::fabs(det) > 1e-12)) continue;
                            const double inv_det = 1.0 / det;
                            const double ru = pu_l - tu0;
                            const double rv = pv_l - tv0;
                            const double b1 = (ru * e2v - rv * e2u) * inv_det;
                            if (!(b1 >= -1e-6)) continue;
                            const double b2 = (e1u * rv - e1v * ru) * inv_det;
                            if (!(b2 >= -1e-6 && b1 + b2 <= 1.0 + 1e-6)) continue;
                            const double hit_d = (td0 + b1 * (td1 - td0)) + b2 * (td2 - td0);
                            if (hit_d > pd_thresh) {
                                const double dist = hit_d - pd_l;
                                if (dist < best_dist || (dist == best_dist && tr.orig_oi < best_oi)) {
                                    best_dist = dist;
                                    best_oi = tr.orig_oi;
                                    best_zid = tr.zid;
                                    tmax_ray = dist + 1e-4;
                                }
                            }
                        }
                    } else {
                        const ExpBvhNode& nd = nodes[cur];
                        double te[2];
                        const int mask = ray_node_hit2(
                            nd, px, py, pz, idx, idy, idz, zx, zy, zz, nx, ny, nz, tmin_ray, tmax_ray, te
                        );
                        if (mask == 3) {
                            if (te[0] <= te[1]) {
                                st_node[sp] = nd.child[1]; st_t[sp] = te[1]; ++sp;
                                st_node[sp] = nd.child[0]; st_t[sp] = te[0]; ++sp;
                            } else {
                                st_node[sp] = nd.child[0]; st_t[sp] = te[0]; ++sp;
                                st_node[sp] = nd.child[1]; st_t[sp] = te[1]; ++sp;
                            }
                        } else if (mask == 1) {
                            st_node[sp] = nd.child[0]; st_t[sp] = te[0]; ++sp;
                        } else if (mask == 2) {
                            st_node[sp] = nd.child[1]; st_t[sp] = te[1]; ++sp;
                        }
                    }
                }

                if (std::isinf(best_dist)) {
                    if (dot_t > best_miss[tid]) best_miss[tid] = dot_t;
                } else if (best_zid >= 0 && best_zid < n_zones) {
                    double& slot = best_panel[tid * static_cast<int64_t>(n_zones) + best_zid];
                    if (dot_t > slot) slot = dot_t;
                }
                if (is_dominated(tid, dot_t)) break;
            }
        }
    }

    cleanup();
    return 0;
}

// Exact C++ translation of convert/damage/exposed.py:smooth_labels.
// Preserves exact edge insertion order, float64 summation order, dict/Counter tie-breaking,
// and stable patch area sorting.
DSFF_API int32_t dsff_exposed_smooth_labels(
    int32_t* labels,
    const double* areas,
    const int64_t* corners,
    int64_t n,
    int32_t passes,
    double island_area,
    int32_t island_triangles,
    double island_area_max,
    int32_t* merged_out
) {
    if (n < 0 || passes < 0 || !merged_out) return -2;
    *merged_out = 0;
    if (n == 0) return 0;
    if (!labels || !areas || !corners) return -2;
    if (n > INT32_MAX) return -2;

    struct CornerKey {
        int64_t v[3];
    };
    auto key_eq = [](const CornerKey& a, const CornerKey& b) -> bool {
        return a.v[0] == b.v[0] && a.v[1] == b.v[1] && a.v[2] == b.v[2];
    };
    auto key_lt = [](const CornerKey& a, const CornerKey& b) -> bool {
        if (a.v[0] != b.v[0]) return a.v[0] < b.v[0];
        if (a.v[1] != b.v[1]) return a.v[1] < b.v[1];
        return a.v[2] < b.v[2];
    };

    struct EdgeRec {
        CornerKey lo;
        CornerKey hi;
        int64_t order;
        int32_t tri;
    };
    struct EdgeGroup {
        int64_t first_order;
        int32_t ts[4];
        int32_t cnt;
    };
    struct PatchRec {
        double area;
        int64_t start;
        int32_t len;
    };
    struct LabelWeight {
        int32_t label;
        double w;
    };
    struct LabelCount {
        int32_t label;
        int32_t cnt;
    };

    PodBuf<EdgeRec> edges;
    PodBuf<EdgeGroup> groups;
    PodBuf<int64_t> nbr_off;
    PodBuf<int64_t> nbr_cur;
    PodBuf<int32_t> nbr_data;
    PodBuf<int32_t> scratch_labels;
    PodBuf<int32_t> comp;
    PodBuf<int32_t> dfs_stack;
    PodBuf<int32_t> member_pool;
    PodBuf<PatchRec> patches;
    PodBuf<LabelWeight> w_map;
    PodBuf<LabelCount> c_map;

    auto cleanup = [&]() {
        edges.destroy();
        groups.destroy();
        nbr_off.destroy();
        nbr_cur.destroy();
        nbr_data.destroy();
        scratch_labels.destroy();
        comp.destroy();
        dfs_stack.destroy();
        member_pool.destroy();
        patches.destroy();
        w_map.destroy();
        c_map.destroy();
    };

    if (!edges.reserve(n * 3)) {
        cleanup();
        return -1;
    }

    static constexpr int EDGE_PAIRS[3][2] = {{0, 1}, {1, 2}, {2, 0}};
    for (int64_t t = 0; t < n; ++t) {
        const int64_t* cbase = corners + t * 9;
        for (int e = 0; e < 3; ++e) {
            const int a = EDGE_PAIRS[e][0];
            const int b = EDGE_PAIRS[e][1];
            const CornerKey ka{{cbase[a * 3 + 0], cbase[a * 3 + 1], cbase[a * 3 + 2]}};
            const CornerKey kb{{cbase[b * 3 + 0], cbase[b * 3 + 1], cbase[b * 3 + 2]}};
            if (key_eq(ka, kb)) continue;
            EdgeRec rec;
            if (key_lt(ka, kb)) {
                rec.lo = ka;
                rec.hi = kb;
            } else {
                rec.lo = kb;
                rec.hi = ka;
            }
            rec.order = t * 3 + e;
            rec.tri = static_cast<int32_t>(t);
            edges.data[edges.len++] = rec;
        }
    }

    std::sort(edges.data, edges.data + edges.len, [&](const EdgeRec& a, const EdgeRec& b) {
        if (!key_eq(a.lo, b.lo)) return key_lt(a.lo, b.lo);
        if (!key_eq(a.hi, b.hi)) return key_lt(a.hi, b.hi);
        return a.order < b.order;
    });

    for (int64_t i = 0; i < edges.len;) {
        int64_t j = i + 1;
        while (j < edges.len && key_eq(edges.data[i].lo, edges.data[j].lo) &&
               key_eq(edges.data[i].hi, edges.data[j].hi)) {
            ++j;
        }
        const int64_t cnt = j - i;
        if (cnt >= 2 && cnt <= 4) {
            EdgeGroup g{};
            g.first_order = edges.data[i].order;
            g.cnt = static_cast<int32_t>(cnt);
            for (int64_t k = 0; k < cnt; ++k) {
                g.ts[k] = edges.data[i + k].tri;
            }
            if (!groups.push(g)) {
                cleanup();
                return -1;
            }
        }
        i = j;
    }
    edges.destroy();

    std::sort(groups.data, groups.data + groups.len, [](const EdgeGroup& a, const EdgeGroup& b) {
        return a.first_order < b.first_order;
    });

    if (!nbr_off.reserve(n + 1) || !nbr_cur.reserve(n)) {
        cleanup();
        return -1;
    }
    std::memset(nbr_off.data, 0, static_cast<size_t>(n + 1) * sizeof(int64_t));
    for (int64_t gi = 0; gi < groups.len; ++gi) {
        const EdgeGroup& g = groups.data[gi];
        for (int32_t ia = 0; ia < g.cnt; ++ia) {
            const int32_t a = g.ts[ia];
            int64_t add = 0;
            for (int32_t ib = 0; ib < g.cnt; ++ib) {
                if (g.ts[ib] != a) ++add;
            }
            nbr_off.data[a + 1] += add;
        }
    }
    for (int64_t t = 0; t < n; ++t) {
        nbr_cur.data[t] = nbr_off.data[t];
        nbr_off.data[t + 1] += nbr_off.data[t];
    }
    const int64_t total_nbrs = nbr_off.data[n];
    if (total_nbrs > 0 && !nbr_data.reserve(total_nbrs)) {
        cleanup();
        return -1;
    }
    for (int64_t gi = 0; gi < groups.len; ++gi) {
        const EdgeGroup& g = groups.data[gi];
        for (int32_t ia = 0; ia < g.cnt; ++ia) {
            const int32_t a = g.ts[ia];
            for (int32_t ib = 0; ib < g.cnt; ++ib) {
                const int32_t b = g.ts[ib];
                if (b != a) {
                    nbr_data.data[nbr_cur.data[a]++] = b;
                }
            }
        }
    }
    groups.destroy();
    nbr_cur.destroy();

    if (passes > 0) {
        if (!scratch_labels.reserve(n)) {
            cleanup();
            return -1;
        }
        int32_t* cur_lbl = labels;
        int32_t* nxt_lbl = scratch_labels.data;
        for (int32_t pass = 0; pass < passes; ++pass) {
            std::memcpy(nxt_lbl, cur_lbl, static_cast<size_t>(n) * sizeof(int32_t));
            for (int64_t t = 0; t < n; ++t) {
                const int64_t beg = nbr_off.data[t];
                const int64_t end = nbr_off.data[t + 1];
                if (beg == end) continue;
                const int32_t lt = cur_lbl[t];
                bool same = true;
                for (int64_t p = beg; p < end; ++p) {
                    if (cur_lbl[nbr_data.data[p]] != lt) {
                        same = false;
                        break;
                    }
                }
                if (same) continue;
                w_map.len = 0;
                if (!w_map.push({lt, areas[t]})) {
                    cleanup();
                    return -1;
                }
                for (int64_t p = beg; p < end; ++p) {
                    const int32_t u = nbr_data.data[p];
                    const int32_t lu = cur_lbl[u];
                    int64_t slot = -1;
                    for (int64_t k = 0; k < w_map.len; ++k) {
                        if (w_map.data[k].label == lu) {
                            slot = k;
                            break;
                        }
                    }
                    if (slot >= 0) {
                        w_map.data[slot].w += areas[u];
                    } else if (!w_map.push({lu, areas[u]})) {
                        cleanup();
                        return -1;
                    }
                }
                int32_t best_lbl = w_map.data[0].label;
                double best_w = w_map.data[0].w;
                for (int64_t k = 1; k < w_map.len; ++k) {
                    if (w_map.data[k].w > best_w) {
                        best_w = w_map.data[k].w;
                        best_lbl = w_map.data[k].label;
                    }
                }
                nxt_lbl[t] = best_lbl;
            }
            std::swap(cur_lbl, nxt_lbl);
        }
        if (cur_lbl != labels) {
            std::memcpy(labels, cur_lbl, static_cast<size_t>(n) * sizeof(int32_t));
        }
    }

    if (!comp.reserve(n) || !dfs_stack.reserve(n) || !member_pool.reserve(n)) {
        cleanup();
        return -1;
    }

    int32_t merged = 0;
    for (int round = 0; round < 12; ++round) {
        std::memset(comp.data, 0xFF, static_cast<size_t>(n) * sizeof(int32_t));
        patches.len = 0;
        member_pool.len = 0;

        for (int64_t t = 0; t < n; ++t) {
            if (comp.data[t] >= 0) continue;
            const int32_t cid = static_cast<int32_t>(patches.len);
            const int32_t lt = labels[t];
            comp.data[t] = cid;
            dfs_stack.len = 0;
            dfs_stack.data[dfs_stack.len++] = static_cast<int32_t>(t);
            const int64_t m_start = member_pool.len;
            double area_sum = 0.0;
            while (dfs_stack.len > 0) {
                const int32_t x = dfs_stack.data[--dfs_stack.len];
                member_pool.data[member_pool.len++] = x;
                area_sum += areas[x];
                const int64_t beg = nbr_off.data[x];
                const int64_t end = nbr_off.data[x + 1];
                for (int64_t p = beg; p < end; ++p) {
                    const int32_t u = nbr_data.data[p];
                    if (comp.data[u] < 0 && labels[u] == lt) {
                        comp.data[u] = cid;
                        dfs_stack.data[dfs_stack.len++] = u;
                    }
                }
            }
            if (!patches.push({area_sum, m_start, static_cast<int32_t>(member_pool.len - m_start)})) {
                cleanup();
                return -1;
            }
        }

        std::stable_sort(patches.data, patches.data + patches.len, [](const PatchRec& a, const PatchRec& b) {
            return a.area < b.area;
        });

        int32_t changed = 0;
        for (int64_t pi = 0; pi < patches.len; ++pi) {
            const PatchRec& pr = patches.data[pi];
            if (pr.area >= island_area_max) break;
            if (pr.area >= island_area && pr.len > island_triangles) continue;
            const int32_t own = labels[member_pool.data[pr.start]];
            c_map.len = 0;
            for (int32_t mi = 0; mi < pr.len; ++mi) {
                const int32_t x = member_pool.data[pr.start + mi];
                const int64_t beg = nbr_off.data[x];
                const int64_t end = nbr_off.data[x + 1];
                for (int64_t p = beg; p < end; ++p) {
                    const int32_t lu = labels[nbr_data.data[p]];
                    if (lu == own) continue;
                    int64_t slot = -1;
                    for (int64_t k = 0; k < c_map.len; ++k) {
                        if (c_map.data[k].label == lu) {
                            slot = k;
                            break;
                        }
                    }
                    if (slot >= 0) {
                        c_map.data[slot].cnt++;
                    } else if (!c_map.push({lu, 1})) {
                        cleanup();
                        return -1;
                    }
                }
            }
            if (c_map.len == 0) continue;
            int32_t best_lbl = c_map.data[0].label;
            int32_t best_cnt = c_map.data[0].cnt;
            for (int64_t k = 1; k < c_map.len; ++k) {
                if (c_map.data[k].cnt > best_cnt) {
                    best_cnt = c_map.data[k].cnt;
                    best_lbl = c_map.data[k].label;
                }
            }
            for (int32_t mi = 0; mi < pr.len; ++mi) {
                labels[member_pool.data[pr.start + mi]] = best_lbl;
            }
            ++changed;
        }
        merged += changed;
        if (changed == 0) break;
    }

    cleanup();
    *merged_out = merged;
    return 0;
}

// Exact bit-for-bit replacement for convert/damage/exposed.py:zone_votes.
// Evaluates centroid + _tri_samples(ZONE_STEP) in registers without materializing sample arrays.
DSFF_API int32_t dsff_exposed_zone_votes(
    const double* tris,
    int64_t n_tris,
    int32_t n_zones,
    const int32_t* z_axis,
    const int32_t* z_across0,
    const int32_t* z_across1,
    const double* z_sign,
    const double* z_clearance,
    const uint8_t* z_has_reach,
    const double* z_reach,
    const int64_t* z_off,
    const int64_t* z_len,
    const int64_t* cell_codes,
    const double* cell_d0,
    double bay_cell,
    double zone_step,
    double zone_share,
    int32_t* out_zone
) {
    if (n_tris < 0 || n_zones < 0 || n_zones > 32 || !(std::isfinite(bay_cell) && bay_cell > 0.0) ||
        !(std::isfinite(zone_step) && zone_step > 0.0)) {
        return -2;
    }
    if (n_tris == 0) return 0;
    if (!tris || !out_zone) return -2;
    if (n_zones > 0 && (!z_axis || !z_across0 || !z_across1 || !z_sign || !z_clearance ||
                        !z_has_reach || !z_reach || !z_off || !z_len)) {
        return -2;
    }

    auto cell_code = [](int64_t kx, int64_t ky) -> int64_t {
        return (kx + (static_cast<int64_t>(1) << 30)) * (static_cast<int64_t>(1) << 31) +
               (ky + (static_cast<int64_t>(1) << 30));
    };

    auto zone_of_pt = [&](double q0, double q1, double q2) -> int32_t {
        const double q[3] = {q0, q1, q2};
        for (int32_t z = 0; z < n_zones; ++z) {
            const int64_t cnt = z_len[z];
            if (cnt <= 0) continue;
            const int64_t kx = static_cast<int64_t>(std::floor(q[z_across0[z]] / bay_cell));
            const int64_t ky = static_cast<int64_t>(std::floor(q[z_across1[z]] / bay_cell));
            const int64_t qk = cell_code(kx, ky);
            const int64_t* codes = cell_codes + z_off[z];
            int64_t lo = 0, hi = cnt;
            while (lo < hi) {
                const int64_t mid = lo + ((hi - lo) >> 1);
                if (codes[mid] < qk) lo = mid + 1;
                else hi = mid;
            }
            if (lo < cnt && codes[lo] == qk) {
                const double d = z_sign[z] * q[z_axis[z]] - cell_d0[z_off[z] + lo];
                if (d > z_clearance[z] && (!z_has_reach[z] || d < z_reach[z])) {
                    return z;
                }
            }
        }
        return -1;
    };

    for (int64_t t = 0; t < n_tris; ++t) {
        const double* tr = tris + t * 9;
        for (int k = 0; k < 9; ++k) {
            if (!std::isfinite(tr[k])) return -2;
        }
        const double p0x = tr[0], p0y = tr[1], p0z = tr[2];
        const double p1x = tr[3], p1y = tr[4], p1z = tr[5];
        const double p2x = tr[6], p2y = tr[7], p2z = tr[8];

        const double e01x = p1x - p0x, e01y = p1y - p0y, e01z = p1z - p0z;
        const double e12x = p2x - p1x, e12y = p2y - p1y, e12z = p2z - p1z;
        const double e20x = p0x - p2x, e20y = p0y - p2y, e20z = p0z - p2z;
        const double d01 = std::sqrt((e01x * e01x + e01y * e01y) + e01z * e01z);
        const double d12 = std::sqrt((e12x * e12x + e12y * e12y) + e12z * e12z);
        const double d20 = std::sqrt((e20x * e20x + e20y * e20y) + e20z * e20z);
        const double longest = std::max(std::max(d01, d12), d20);
        const double ratio = longest / zone_step;
        if (std::fabs(ratio - std::nearbyint(ratio)) <= 1e-12) {
            out_zone[t] = -2;  // exact-integer boundary: let Python math.dist decide this triangle
            continue;
        }
        int32_t n = static_cast<int32_t>(std::ceil(ratio));
        if (n < 1) n = 1;
        else if (n > 40) n = 40;

        int32_t counts[32];
        int32_t first_at[32];
        for (int32_t z = 0; z < n_zones; ++z) {
            counts[z] = 0;
            first_at[z] = INT32_MAX;
        }
        int32_t sample_idx = 0;

        // Sample 0: centroid (compensated sum / 3.0)
        const double cx = neumaier3(p0x, p1x, p2x) / 3.0;
        const double cy = neumaier3(p0y, p1y, p2y) / 3.0;
        const double cz = neumaier3(p0z, p1z, p2z) / 3.0;
        {
            const int32_t z = zone_of_pt(cx, cy, cz);
            if (z >= 0) {
                counts[z]++;
                first_at[z] = sample_idx;
            }
            ++sample_idx;
        }

        const double inv_n = static_cast<double>(n);
        for (int32_t i = 0; i <= n; ++i) {
            const double a = static_cast<double>(i) / inv_n;
            for (int32_t j = 0; j <= n - i; ++j) {
                const double b = static_cast<double>(j) / inv_n;
                const double w0 = (1.0 - a) - b;
                const double qx = (p0x * w0 + p1x * a) + p2x * b;
                const double qy = (p0y * w0 + p1y * a) + p2y * b;
                const double qz = (p0z * w0 + p1z * a) + p2z * b;
                const int32_t z = zone_of_pt(qx, qy, qz);
                if (z >= 0) {
                    if (counts[z] == 0) first_at[z] = sample_idx;
                    counts[z]++;
                }
                ++sample_idx;
            }
        }

        int32_t best_z = -1;
        int32_t best_c = 0;
        int32_t best_first = INT32_MAX;
        for (int32_t z = 0; z < n_zones; ++z) {
            const int32_t c = counts[z];
            if (c > best_c || (c > 0 && c == best_c && first_at[z] < best_first)) {
                best_c = c;
                best_z = z;
                best_first = first_at[z];
            }
        }
        if (best_z >= 0 && static_cast<double>(best_c) >= zone_share * static_cast<double>(sample_idx)) {
            out_zone[t] = best_z;
        } else {
            out_zone[t] = -1;
        }
    }
    return 0;
}

// Exact bit-for-bit replacement for convert/damage/exposed.py:zone_maps (_samples_of + _zone_map_from_points).
// tris: (n_tris, 3, 3) float64 placed corners; across0, across1, axis in {0,1,2}.
// Allocates sorted (codes_out, kx_out, ky_out, d0_out) owned by caller (free via dsff_accel_free).
// Returns cell count (>= 0), -1 on OOM, -2 on invalid/non-finite args, -3 on exact integer-ratio boundary fallback.
DSFF_API int64_t dsff_exposed_zone_map(
    const double* tris,
    int64_t n_tris,
    int32_t across0,
    int32_t across1,
    int32_t axis,
    double sign,
    int32_t is_inner,
    double bay_cell,
    double sample_step,
    int64_t** codes_out,
    int64_t** kx_out,
    int64_t** ky_out,
    double** d0_out
) {
    if (n_tris < 0 || across0 < 0 || across0 > 2 || across1 < 0 || across1 > 2 || axis < 0 || axis > 2 ||
        !(std::isfinite(bay_cell) && bay_cell > 0.0) || !(std::isfinite(sample_step) && sample_step > 0.0) ||
        !codes_out || !kx_out || !ky_out || !d0_out) {
        return -2;
    }
    *codes_out = nullptr;
    *kx_out = nullptr;
    *ky_out = nullptr;
    *d0_out = nullptr;
    if (n_tris == 0) return 0;
    if (!tris) return -2;

    const double pos_inf = std::numeric_limits<double>::infinity();
    double a0_min = pos_inf, a0_max = -pos_inf;
    double a1_min = pos_inf, a1_max = -pos_inf;
    for (int64_t t = 0; t < n_tris; ++t) {
        const double* tr = tris + t * 9;
        for (int k = 0; k < 9; ++k) {
            if (!std::isfinite(tr[k])) return -2;
        }
        for (int c = 0; c < 3; ++c) {
            const double v0 = tr[c * 3 + across0];
            const double v1 = tr[c * 3 + across1];
            if (v0 < a0_min) a0_min = v0;
            if (v0 > a0_max) a0_max = v0;
            if (v1 < a1_min) a1_min = v1;
            if (v1 > a1_max) a1_max = v1;
        }
    }

    const int64_t kx0 = static_cast<int64_t>(std::floor(a0_min / bay_cell)) - 1;
    const int64_t kx1 = static_cast<int64_t>(std::floor(a0_max / bay_cell)) + 1;
    const int64_t ky0 = static_cast<int64_t>(std::floor(a1_min / bay_cell)) - 1;
    const int64_t ky1 = static_cast<int64_t>(std::floor(a1_max / bay_cell)) + 1;
    const int64_t nx = kx1 - kx0 + 1;
    const int64_t ny = ky1 - ky0 + 1;
    if (nx <= 0 || ny <= 0 || nx > 2000000 / ny) {
        return -3;  // huge bbox: let Python sparse fallback handle it
    }
    const int64_t total_cells = nx * ny;
    double* grid = static_cast<double*>(std::malloc(static_cast<size_t>(total_cells) * sizeof(double)));
    uint8_t* seen = static_cast<uint8_t*>(std::calloc(static_cast<size_t>(total_cells), 1));
    if (!grid || !seen) {
        std::free(grid);
        std::free(seen);
        return -1;
    }

    for (int64_t t = 0; t < n_tris; ++t) {
        const double* tr = tris + t * 9;
        const double p0x = tr[0], p0y = tr[1], p0z = tr[2];
        const double p1x = tr[3], p1y = tr[4], p1z = tr[5];
        const double p2x = tr[6], p2y = tr[7], p2z = tr[8];

        const double e01x = p1x - p0x, e01y = p1y - p0y, e01z = p1z - p0z;
        const double e12x = p2x - p1x, e12y = p2y - p1y, e12z = p2z - p1z;
        const double e20x = p0x - p2x, e20y = p0y - p2y, e20z = p0z - p2z;
        const double d01 = std::sqrt((e01x * e01x + e01y * e01y) + e01z * e01z);
        const double d12 = std::sqrt((e12x * e12x + e12y * e12y) + e12z * e12z);
        const double d20 = std::sqrt((e20x * e20x + e20y * e20y) + e20z * e20z);
        double longest = std::max(std::max(d01, d12), d20);
        double ratio = longest / sample_step;
        if (ratio > 0.0 && std::fabs(ratio - std::nearbyint(ratio)) <= 1e-12) {
            auto exact_d = [](double dx, double dy, double dz) -> double {
                const double ax = std::fabs(dx), ay = std::fabs(dy), az = std::fabs(dz);
                const double m = std::max(std::max(ax, ay), az);
                if (!(m > 0.0)) return 0.0;
                const double sx = ax / m, sy = ay / m, sz = az / m;
                return m * std::sqrt((sx * sx + sy * sy) + sz * sz);
            };
            longest = std::max(
                std::max(exact_d(e01x, e01y, e01z), exact_d(e12x, e12y, e12z)),
                exact_d(e20x, e20y, e20z)
            );
            ratio = longest / sample_step;
        }
        int32_t n = static_cast<int32_t>(std::ceil(ratio));
        if (n < 1) n = 1;
        else if (n > 40) n = 40;

        const double p0a0 = tr[across0], p1a0 = tr[3 + across0], p2a0 = tr[6 + across0];
        const double p0a1 = tr[across1], p1a1 = tr[3 + across1], p2a1 = tr[6 + across1];
        const double p0ax = tr[axis], p1ax = tr[3 + axis], p2ax = tr[6 + axis];
        const double inv_n = static_cast<double>(n);

        for (int32_t i = 0; i <= n; ++i) {
            const double a = static_cast<double>(i) / inv_n;
            for (int32_t j = 0; j <= n - i; ++j) {
                const double b = static_cast<double>(j) / inv_n;
                const double w0 = (1.0 - a) - b;
                const double q0 = (p0a0 * w0 + p1a0 * a) + p2a0 * b;
                const double q1 = (p0a1 * w0 + p1a1 * a) + p2a1 * b;
                const double qx = (p0ax * w0 + p1ax * a) + p2ax * b;
                const int64_t cx = static_cast<int64_t>(std::floor(q0 / bay_cell)) - kx0;
                const int64_t cy = static_cast<int64_t>(std::floor(q1 / bay_cell)) - ky0;
                if (cx < 0 || cx >= nx || cy < 0 || cy >= ny) {
                    std::free(grid);
                    std::free(seen);
                    return -3;
                }
                const int64_t cell = cx * ny + cy;
                const double d = sign * qx;
                if (!seen[cell]) {
                    seen[cell] = 1;
                    grid[cell] = d;
                } else if (is_inner ? (d > grid[cell]) : (d < grid[cell])) {
                    grid[cell] = d;
                }
            }
        }
    }

    int64_t count = 0;
    for (int64_t c = 0; c < total_cells; ++c) {
        if (seen[c]) ++count;
    }
    int64_t* codes = static_cast<int64_t*>(std::malloc(static_cast<size_t>(count > 0 ? count : 1) * sizeof(int64_t)));
    int64_t* kxs = static_cast<int64_t*>(std::malloc(static_cast<size_t>(count > 0 ? count : 1) * sizeof(int64_t)));
    int64_t* kys = static_cast<int64_t*>(std::malloc(static_cast<size_t>(count > 0 ? count : 1) * sizeof(int64_t)));
    double* d0s = static_cast<double*>(std::malloc(static_cast<size_t>(count > 0 ? count : 1) * sizeof(double)));
    if (!codes || !kxs || !kys || !d0s) {
        std::free(codes);
        std::free(kxs);
        std::free(kys);
        std::free(d0s);
        std::free(grid);
        std::free(seen);
        return -1;
    }

    // Row-major iteration over (kx, ky) already produces strictly increasing cell_code!
    int64_t out_i = 0;
    for (int64_t ix = 0; ix < nx; ++ix) {
        const int64_t kx = kx0 + ix;
        const int64_t base_code = (kx + (static_cast<int64_t>(1) << 30)) * (static_cast<int64_t>(1) << 31);
        const int64_t row = ix * ny;
        for (int64_t iy = 0; iy < ny; ++iy) {
            if (!seen[row + iy]) continue;
            const int64_t ky = ky0 + iy;
            codes[out_i] = base_code + (ky + (static_cast<int64_t>(1) << 30));
            kxs[out_i] = kx;
            kys[out_i] = ky;
            d0s[out_i] = grid[row + iy];
            ++out_i;
        }
    }

    std::free(grid);
    std::free(seen);
    *codes_out = codes;
    *kx_out = kxs;
    *ky_out = kys;
    *d0_out = d0s;
    return count;
}
