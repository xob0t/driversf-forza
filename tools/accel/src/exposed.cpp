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
    double tu_lo_pad, tu_hi_pad;
    double tv_lo_pad, tv_hi_pad;
    double td_lo_pad, td_hi_pad;
    int32_t cu0, cu1, cv0, cv1;
    int8_t zid;
};

struct ChunkBox {
    double x0, x1, y0, y1, z0, z1;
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
    PodBuf<int32_t> cell_pref;
    PodBuf<double> cell_min_pd;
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
        cell_pref.destroy();
        cell_min_pd.destroy();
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

    // Precompute 3D AABBs per chunk of 32 occluder triangles (sections are spatially coherent).
    constexpr int64_t OCC_CHUNK = 32;
    const int64_t n_chunks = (n_occ + OCC_CHUNK - 1) / OCC_CHUNK;
    PodBuf<ChunkBox> occ_chunks;
    if (!occ_chunks.reserve(n_chunks)) {
        cleanup();
        return -1;
    }
    for (int64_t ch = 0; ch < n_chunks; ++ch) {
        const int64_t s0 = ch * OCC_CHUNK;
        const int64_t s1 = std::min(n_occ, s0 + OCC_CHUNK);
        double x0 = pos_inf, x1 = -pos_inf;
        double y0 = pos_inf, y1 = -pos_inf;
        double z0 = pos_inf, z1 = -pos_inf;
        for (int64_t oi = s0; oi < s1; ++oi) {
            const double* ot = occ_tris + oi * 9;
            for (int c = 0; c < 3; ++c) {
                const double ox = ot[c * 3 + 0], oy = ot[c * 3 + 1], oz = ot[c * 3 + 2];
                if (ox < x0) x0 = ox;
                if (ox > x1) x1 = ox;
                if (oy < y0) y0 = oy;
                if (oy > y1) y1 = oy;
                if (oz < z0) z0 = oz;
                if (oz > z1) z1 = oz;
            }
        }
        occ_chunks.data[ch] = {x0, x1, y0, y1, z0, z1};
    }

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
            occ_chunks.destroy();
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

        const double span_u = (pu_max - pu_min) * inv_cell;
        const double span_v = (pv_max - pv_min) * inv_cell;
        if (!(span_u >= 0.0 && span_v >= 0.0 && span_u < 1e7 && span_v < 1e7)) {
            occ_chunks.destroy();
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
            occ_chunks.destroy();
            cleanup();
            return -2;
        }
        const int64_t n_cells = nu * nv;
        const int64_t pref_stride = nv + 1;
        const int64_t n_pref = (nu + 1) * pref_stride;
        if (!cell_has_p.reserve(n_cells) || !cell_pref.reserve(n_pref) || !cell_min_pd.reserve(n_cells) ||
            !cell_cnt.reserve(n_cells) || !cell_off.reserve(n_cells + 1) || !cell_cur.reserve(n_cells)) {
            occ_chunks.destroy();
            cleanup();
            return -1;
        }
        std::memset(cell_has_p.data, 0, static_cast<size_t>(n_cells));
        std::memset(cell_cnt.data, 0, static_cast<size_t>(n_cells) * sizeof(int64_t));
        for (int64_t c = 0; c < n_cells; ++c) {
            cell_min_pd.data[c] = pos_inf;
        }
        for (int64_t lp = 0; lp < n_ap; ++lp) {
            const int64_t c = p_cu_buf.data[lp] * nv + p_cv_buf.data[lp];
            cell_has_p.data[c] = 1;
            const double pd_v = pd_buf.data[lp];
            if (pd_v < cell_min_pd.data[c]) cell_min_pd.data[c] = pd_v;
        }
        std::memset(cell_pref.data, 0, static_cast<size_t>(pref_stride) * sizeof(int32_t));
        for (int64_t cu = 0; cu < nu; ++cu) {
            int32_t* cur_row = cell_pref.data + (cu + 1) * pref_stride;
            const int32_t* prev_row = cell_pref.data + cu * pref_stride;
            const uint8_t* has_row = cell_has_p.data + cu * nv;
            cur_row[0] = 0;
            int32_t run = 0;
            for (int64_t cv = 0; cv < nv; ++cv) {
                run += has_row[cv];
                cur_row[cv + 1] = prev_row[cv + 1] + run;
            }
        }
        auto rect_has_probe = [&](int64_t cu0, int64_t cu1, int64_t cv0, int64_t cv1) -> bool {
            const int32_t* r0 = cell_pref.data + cu0 * pref_stride;
            const int32_t* r1 = cell_pref.data + (cu1 + 1) * pref_stride;
            return (r1[cv1 + 1] - r0[cv1 + 1] - r1[cv0] + r0[cv0]) > 0;
        };

        valid_occ.len = 0;
        int64_t total_refs = 0;
        const double pd_cut = pd_min + ray_eps;
        for (int64_t ch = 0; ch < n_chunks; ++ch) {
            const ChunkBox& cb = occ_chunks.data[ch];
            const double cu_min = ((u.x >= 0.0 ? cb.x0 : cb.x1) * u.x + (u.y >= 0.0 ? cb.y0 : cb.y1) * u.y) + (u.z >= 0.0 ? cb.z0 : cb.z1) * u.z;
            const double cu_max = ((u.x >= 0.0 ? cb.x1 : cb.x0) * u.x + (u.y >= 0.0 ? cb.y1 : cb.y0) * u.y) + (u.z >= 0.0 ? cb.z1 : cb.z0) * u.z;
            if (cu_max < pu_min - 1e-9 || cu_min > pu_max + 1e-9) continue;
            const double cv_min = ((v.x >= 0.0 ? cb.x0 : cb.x1) * v.x + (v.y >= 0.0 ? cb.y0 : cb.y1) * v.y) + (v.z >= 0.0 ? cb.z0 : cb.z1) * v.z;
            const double cv_max = ((v.x >= 0.0 ? cb.x1 : cb.x0) * v.x + (v.y >= 0.0 ? cb.y1 : cb.y0) * v.y) + (v.z >= 0.0 ? cb.z1 : cb.z0) * v.z;
            if (cv_max < pv_min - 1e-9 || cv_min > pv_max + 1e-9) continue;
            const double cd_max = ((d.x >= 0.0 ? cb.x1 : cb.x0) * d.x + (d.y >= 0.0 ? cb.y1 : cb.y0) * d.y) + (d.z >= 0.0 ? cb.z1 : cb.z0) * d.z;
            if (cd_max <= pd_cut - 1e-9) continue;
            const int64_t ch_cu0 = clamp_cell((cu_min - pu_min) * inv_cell, nu);
            const int64_t ch_cu1 = clamp_cell((cu_max - pu_min) * inv_cell, nu);
            const int64_t ch_cv0 = clamp_cell((cv_min - pv_min) * inv_cell, nv);
            const int64_t ch_cv1 = clamp_cell((cv_max - pv_min) * inv_cell, nv);
            if (!rect_has_probe(ch_cu0, ch_cu1, ch_cv0, ch_cv1)) continue;

            const int64_t s0 = ch * OCC_CHUNK;
            const int64_t s1 = std::min(n_occ, s0 + OCC_CHUNK);
            for (int64_t oi = s0; oi < s1; ++oi) {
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
                const double td_min = std::min(std::min(td[0], td[1]), td[2]);
                const double td_max = std::max(std::max(td[0], td[1]), td[2]);
                if (!(td_max > pd_cut)) continue;

                const int64_t cu0 = clamp_cell((tu_min - pu_min) * inv_cell, nu);
                const int64_t cu1 = clamp_cell((tu_max - pu_min) * inv_cell, nu);
                const int64_t cv0 = clamp_cell((tv_min - pv_min) * inv_cell, nv);
                const int64_t cv1 = clamp_cell((tv_max - pv_min) * inv_cell, nv);
                if (!rect_has_probe(cu0, cu1, cv0, cv1)) continue;

                const double e1u = tu[1] - tu[0], e1v = tv[1] - tv[0];
                const double e2u = tu[2] - tu[0], e2v = tv[2] - tv[0];
                const double det = e1u * e2v - e1v * e2u;
                if (!(std::fabs(det) > 1e-12)) continue;

                const double u_pad = 1e-5 * (tu_max - tu_min) + 1e-11;
                const double v_pad = 1e-5 * (tv_max - tv_min) + 1e-11;
                const double d_pad = 1e-5 * (td_max - td_min) + 1e-11;
                const double td_hi_pad = td_max + d_pad;
                int64_t added = 0;
                for (int64_t cu = cu0; cu <= cu1; ++cu) {
                    const int64_t row = cu * nv;
                    for (int64_t cv = cv0; cv <= cv1; ++cv) {
                        const int64_t c = row + cv;
                        if (cell_has_p.data[c] && td_hi_pad > cell_min_pd.data[c] + ray_eps) {
                            ++cell_cnt.data[c];
                            ++added;
                        }
                    }
                }
                if (added == 0) continue;
                total_refs += added;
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
                        tu_min - u_pad,
                        tu_max + u_pad,
                        tv_min - v_pad,
                        tv_max + v_pad,
                        td_min - d_pad,
                        td_hi_pad,
                        static_cast<int32_t>(cu0),
                        static_cast<int32_t>(cu1),
                        static_cast<int32_t>(cv0),
                        static_cast<int32_t>(cv1),
                        occ_zid[oi],
                    })) {
                    occ_chunks.destroy();
                    cleanup();
                    return -1;
                }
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

        cell_off.data[0] = 0;
        for (int64_t c = 0; c < n_cells; ++c) {
            cell_cur.data[c] = cell_off.data[c];
            cell_off.data[c + 1] = cell_off.data[c] + cell_cnt.data[c];
        }
        if (total_refs > 0 && !cell_occ.reserve(total_refs)) {
            occ_chunks.destroy();
            cleanup();
            return -1;
        }
        for (int64_t oi = 0; oi < valid_occ.len; ++oi) {
            const Occ2D& o = valid_occ.data[oi];
            const int32_t oi32 = static_cast<int32_t>(oi);
            for (int64_t cu = o.cu0; cu <= o.cu1; ++cu) {
                const int64_t row = cu * nv;
                for (int64_t cv = o.cv0; cv <= o.cv1; ++cv) {
                    const int64_t c = row + cv;
                    if (cell_has_p.data[c] && o.td_hi_pad > cell_min_pd.data[c] + ray_eps) {
                        cell_occ.data[cell_cur.data[c]++] = oi32;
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
                    if (pu_l < o.tu_lo_pad || pu_l > o.tu_hi_pad ||
                        pv_l < o.tv_lo_pad || pv_l > o.tv_hi_pad ||
                        o.td_hi_pad <= pd_thresh ||
                        (o.td_lo_pad - pd_l) >= best_dist) {
                        continue;
                    }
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

    occ_chunks.destroy();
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
