#include "accel.h"

#include <algorithm>
#include <cmath>
#include <limits>

// Exact C++ translation of convert/damage/exposed.py:_ray_panel_visibility
// (_ray_view_step + _ray_cell_grid) under strict IEEE-754 non-FMA semantics.

namespace {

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

inline int64_t clamp_cell(double v, int64_t hi_excl) {
    const double f = std::floor(v);
    if (!(f >= 0.0)) return 0;
    const double hi_d = static_cast<double>(hi_excl - 1);
    if (f >= hi_d) return hi_excl - 1;
    return static_cast<int64_t>(f);
}

struct Occ2D {
    double tu0, tv0, td0;
    double e1u, e1v, e2u, e2v;
    double d1, d2;
    double inv_det;
    double tu_min, tu_max;
    double tv_min, tv_max;
    int8_t zid;
};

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

    PodBuf<double> nrms;
    PodBuf<double> probes;
    PodBuf<double> dots;
    PodBuf<int64_t> active_tris;
    PodBuf<double> pu_buf;
    PodBuf<double> pv_buf;
    PodBuf<double> pd_buf;
    PodBuf<int64_t> p_cu_buf;
    PodBuf<int64_t> p_cv_buf;
    PodBuf<Occ2D> valid_occ;
    PodBuf<uint8_t> cell_has_p;
    PodBuf<int64_t> cell_cnt;
    PodBuf<int64_t> cell_off;
    PodBuf<int64_t> cell_cur;
    PodBuf<int32_t> cell_occ;

    auto cleanup = [&]() {
        nrms.destroy();
        probes.destroy();
        dots.destroy();
        active_tris.destroy();
        pu_buf.destroy();
        pv_buf.destroy();
        pd_buf.destroy();
        p_cu_buf.destroy();
        p_cv_buf.destroy();
        valid_occ.destroy();
        cell_has_p.destroy();
        cell_cnt.destroy();
        cell_off.destroy();
        cell_cur.destroy();
        cell_occ.destroy();
    };

    const int64_t n_probes_max = n_tris * 7;
    if (!nrms.reserve(n_tris * 3) || !probes.reserve(n_probes_max * 3) || !dots.reserve(n_tris) ||
        !active_tris.reserve(n_tris) || !pu_buf.reserve(n_probes_max) || !pv_buf.reserve(n_probes_max) ||
        !pd_buf.reserve(n_probes_max) || !p_cu_buf.reserve(n_probes_max) || !p_cv_buf.reserve(n_probes_max)) {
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
        // Probe 0: centroid
        pr[0] = mx;
        pr[1] = my;
        pr[2] = mz;
        // Probes 1..3: corners pulled 25% towards centroid
        pr[3] = p0x + (mx - p0x) * 0.25;
        pr[4] = p0y + (my - p0y) * 0.25;
        pr[5] = p0z + (mz - p0z) * 0.25;
        pr[6] = p1x + (mx - p1x) * 0.25;
        pr[7] = p1y + (my - p1y) * 0.25;
        pr[8] = p1z + (mz - p1z) * 0.25;
        pr[9] = p2x + (mx - p2x) * 0.25;
        pr[10] = p2y + (my - p2y) * 0.25;
        pr[11] = p2z + (mz - p2z) * 0.25;
        // Probes 4..6: edge midpoints pulled 25% towards centroid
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

    const double inv_cell = 1.0 / ray_cell;
    const double pos_inf = std::numeric_limits<double>::infinity();

    for (int32_t di = 0; di < n_dirs; ++di) {
        const Vec3 d{dirs[di * 3 + 0], dirs[di * 3 + 1], dirs[di * 3 + 2]};
        int64_t n_active = 0;
        for (int64_t t = 0; t < n_tris; ++t) {
            const double dt = (nrms.data[t * 3 + 0] * d.x + nrms.data[t * 3 + 1] * d.y) + nrms.data[t * 3 + 2] * d.z;
            dots.data[t] = dt;
            if (dt > 1e-3) {
                active_tris.data[n_active++] = t;
            }
        }
        if (n_active == 0) continue;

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

        const int64_t n_ap = n_active * 7;
        double pu_min = pos_inf, pu_max = -pos_inf;
        double pv_min = pos_inf, pv_max = -pos_inf;
        double pd_min = pos_inf;
        for (int64_t ai = 0; ai < n_active; ++ai) {
            const int64_t tid = active_tris.data[ai];
            const double* pr = probes.data + tid * 21;
            const int64_t base = ai * 7;
            for (int k = 0; k < 7; ++k) {
                const double px = pr[k * 3 + 0], py = pr[k * 3 + 1], pz = pr[k * 3 + 2];
                const double pu = (px * u.x + py * u.y) + pz * u.z;
                const double pv = (px * v.x + py * v.y) + pz * v.z;
                const double pd = (px * d.x + py * d.y) + pz * d.z;
                pu_buf.data[base + k] = pu;
                pv_buf.data[base + k] = pv;
                pd_buf.data[base + k] = pd;
                if (pu < pu_min) pu_min = pu;
                if (pu > pu_max) pu_max = pu;
                if (pv < pv_min) pv_min = pv;
                if (pv > pv_max) pv_max = pv;
                if (pd < pd_min) pd_min = pd;
            }
        }

        valid_occ.len = 0;
        const double pd_cut = pd_min + ray_eps;
        for (int64_t oi = 0; oi < n_occ; ++oi) {
            const double* ot = occ_tris + oi * 9;
            double tu[3], tv[3], td[3];
            for (int c = 0; c < 3; ++c) {
                const double ox = ot[c * 3 + 0], oy = ot[c * 3 + 1], oz = ot[c * 3 + 2];
                tu[c] = (ox * u.x + oy * u.y) + oz * u.z;
                tv[c] = (ox * v.x + oy * v.y) + oz * v.z;
                td[c] = (ox * d.x + oy * d.y) + oz * d.z;
            }
            const double tu_min = std::min(std::min(tu[0], tu[1]), tu[2]);
            const double tu_max = std::max(std::max(tu[0], tu[1]), tu[2]);
            if (tu_max < pu_min || tu_min > pu_max) continue;
            const double tv_min = std::min(std::min(tv[0], tv[1]), tv[2]);
            const double tv_max = std::max(std::max(tv[0], tv[1]), tv[2]);
            if (tv_max < pv_min || tv_min > pv_max) continue;
            const double td_max = std::max(std::max(td[0], td[1]), td[2]);
            if (!(td_max > pd_cut)) continue;

            const double e1u = tu[1] - tu[0], e1v = tv[1] - tv[0];
            const double e2u = tu[2] - tu[0], e2v = tv[2] - tv[0];
            const double det = e1u * e2v - e1v * e2u;
            if (!(std::fabs(det) > 1e-12)) continue;

            if (!valid_occ.push({
                    tu[0],
                    tv[0],
                    td[0],
                    e1u,
                    e1v,
                    e2u,
                    e2v,
                    td[1] - td[0],
                    td[2] - td[0],
                    1.0 / det,
                    tu_min,
                    tu_max,
                    tv_min,
                    tv_max,
                    occ_zid[oi],
                })) {
                cleanup();
                return -1;
            }
        }

        if (valid_occ.len == 0) {
            for (int64_t ai = 0; ai < n_active; ++ai) {
                const int64_t tid = active_tris.data[ai];
                const double dt = dots.data[tid];
                if (dt > best_miss[tid]) best_miss[tid] = dt;
            }
            continue;
        }

        const double span_u = (pu_max - pu_min) * inv_cell;
        const double span_v = (pv_max - pv_min) * inv_cell;
        if (!(span_u >= 0.0 && span_v >= 0.0 && span_u < 1e7 && span_v < 1e7)) {
            cleanup();
            return -2;
        }
        int64_t max_cu = 0, max_cv = 0;
        for (int64_t lp = 0; lp < n_ap; ++lp) {
            const int64_t cu = static_cast<int64_t>(std::floor((pu_buf.data[lp] - pu_min) * inv_cell));
            const int64_t cv = static_cast<int64_t>(std::floor((pv_buf.data[lp] - pv_min) * inv_cell));
            p_cu_buf.data[lp] = cu;
            p_cv_buf.data[lp] = cv;
            if (cu > max_cu) max_cu = cu;
            if (cv > max_cv) max_cv = cv;
        }
        const int64_t nu = max_cu + 1;
        const int64_t nv = max_cv + 1;
        constexpr int64_t MAX_GRID_CELLS = 4000000;
        if (nu <= 0 || nv <= 0 || nu > MAX_GRID_CELLS / nv) {
            cleanup();
            return -2;
        }
        const int64_t n_cells = nu * nv;
        if (!cell_has_p.reserve(n_cells) || !cell_cnt.reserve(n_cells) ||
            !cell_off.reserve(n_cells + 1) || !cell_cur.reserve(n_cells)) {
            cleanup();
            return -1;
        }
        std::memset(cell_has_p.data, 0, static_cast<size_t>(n_cells));
        std::memset(cell_cnt.data, 0, static_cast<size_t>(n_cells) * sizeof(int64_t));
        for (int64_t lp = 0; lp < n_ap; ++lp) {
            cell_has_p.data[p_cu_buf.data[lp] * nv + p_cv_buf.data[lp]] = 1;
        }

        int64_t total_refs = 0;
        for (int64_t oi = 0; oi < valid_occ.len; ++oi) {
            const Occ2D& o = valid_occ.data[oi];
            const int64_t cu0 = clamp_cell((o.tu_min - pu_min) * inv_cell, nu);
            const int64_t cu1 = clamp_cell((o.tu_max - pu_min) * inv_cell, nu);
            const int64_t cv0 = clamp_cell((o.tv_min - pv_min) * inv_cell, nv);
            const int64_t cv1 = clamp_cell((o.tv_max - pv_min) * inv_cell, nv);
            for (int64_t cu = cu0; cu <= cu1; ++cu) {
                const int64_t row = cu * nv;
                for (int64_t cv = cv0; cv <= cv1; ++cv) {
                    if (cell_has_p.data[row + cv]) {
                        ++cell_cnt.data[row + cv];
                        ++total_refs;
                    }
                }
            }
        }

        cell_off.data[0] = 0;
        for (int64_t c = 0; c < n_cells; ++c) {
            cell_cur.data[c] = cell_off.data[c];
            cell_off.data[c + 1] = cell_off.data[c] + cell_cnt.data[c];
        }
        if (total_refs > 0 && !cell_occ.reserve(total_refs)) {
            cleanup();
            return -1;
        }
        for (int64_t oi = 0; oi < valid_occ.len; ++oi) {
            const Occ2D& o = valid_occ.data[oi];
            const int64_t cu0 = clamp_cell((o.tu_min - pu_min) * inv_cell, nu);
            const int64_t cu1 = clamp_cell((o.tu_max - pu_min) * inv_cell, nu);
            const int64_t cv0 = clamp_cell((o.tv_min - pv_min) * inv_cell, nv);
            const int64_t cv1 = clamp_cell((o.tv_max - pv_min) * inv_cell, nv);
            const int32_t oi32 = static_cast<int32_t>(oi);
            for (int64_t cu = cu0; cu <= cu1; ++cu) {
                const int64_t row = cu * nv;
                for (int64_t cv = cv0; cv <= cv1; ++cv) {
                    if (cell_has_p.data[row + cv]) {
                        cell_occ.data[cell_cur.data[row + cv]++] = oi32;
                    }
                }
            }
        }

        const Occ2D* occ_arr = valid_occ.data;
        const int32_t* occ_idx_arr = cell_occ.data;
        for (int64_t ai = 0; ai < n_active; ++ai) {
            const int64_t tid = active_tris.data[ai];
            const double dot_t = dots.data[tid];
            const int64_t base = ai * 7;
            for (int k = 0; k < 7; ++k) {
                const int64_t lp = base + k;
                const int64_t cell = p_cu_buf.data[lp] * nv + p_cv_buf.data[lp];
                const int64_t beg = cell_off.data[cell];
                const int64_t end = cell_off.data[cell + 1];
                if (beg == end) {
                    if (dot_t > best_miss[tid]) best_miss[tid] = dot_t;
                    continue;
                }
                const double pu_l = pu_buf.data[lp];
                const double pv_l = pv_buf.data[lp];
                const double pd_l = pd_buf.data[lp];
                const double pd_thresh = pd_l + ray_eps;
                double best_dist = pos_inf;
                int8_t best_zid = -1;
                for (int64_t r = beg; r < end; ++r) {
                    const Occ2D& o = occ_arr[occ_idx_arr[r]];
                    const double ru = pu_l - o.tu0;
                    const double rv = pv_l - o.tv0;
                    const double b1 = (ru * o.e2v - rv * o.e2u) * o.inv_det;
                    if (!(b1 >= -1e-6)) continue;
                    const double b2 = (o.e1u * rv - o.e1v * ru) * o.inv_det;
                    if (!(b2 >= -1e-6 && b1 + b2 <= 1.0 + 1e-6)) continue;
                    const double hit_d = (o.td0 + b1 * o.d1) + b2 * o.d2;
                    if (hit_d > pd_thresh) {
                        const double dist = hit_d - pd_l;
                        if (dist < best_dist) {
                            best_dist = dist;
                            best_zid = o.zid;
                        }
                    }
                }
                if (std::isinf(best_dist)) {
                    if (dot_t > best_miss[tid]) best_miss[tid] = dot_t;
                } else if (best_zid >= 0 && best_zid < n_zones) {
                    double& slot = best_panel[tid * static_cast<int64_t>(n_zones) + best_zid];
                    if (dot_t > slot) slot = dot_t;
                }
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
