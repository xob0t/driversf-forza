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
