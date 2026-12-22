#include "body_sky_internal.h"

#if defined(__AVX2__) && defined(_MSC_VER) && defined(_M_X64)

#include <immintrin.h>
#include <intrin.h>
#include <algorithm>
#include <cmath>
#include <limits>

namespace dsff_sky {

namespace {

inline void build_coherent_ray_order(const double* hemi, int32_t n_rays, int32_t* order) {
    for (int32_t i = 0; i < n_rays; ++i) order[i] = i;
    if (n_rays <= 8) return;
    std::sort(order, order + n_rays, [hemi](int32_t a, int32_t b) {
        return hemi[a * 3 + 2] > hemi[b * 3 + 2];
    });
    auto az_cmp = [hemi](int32_t a, int32_t b) {
        const double aa = std::atan2(hemi[a * 3 + 1], hemi[a * 3 + 0]);
        const double ab = std::atan2(hemi[b * 3 + 1], hemi[b * 3 + 0]);
        return aa < ab;
    };
    int32_t pos = 8;
    int32_t band = 24;
    while (pos < n_rays) {
        const int32_t end = (pos + band < n_rays) ? (pos + band) : n_rays;
        std::sort(order + pos, order + end, az_cmp);
        pos = end;
        band += 16;
    }
}

inline bool hit_leaf_oct_avx2(
    const LeafOct& lo,
    const CompactTri* tdata,
    Vec3 orig,
    Vec3 dir,
    __m256 vox,
    __m256 voy,
    __m256 voz,
    __m256 vdx,
    __m256 vdy,
    __m256 vdz,
    __m256 vo_l1,
    __m256 vsign,
    double t_min,
    double& min_tf,
    double& max_tb
) {
    const __m256 vzero = _mm256_setzero_ps();
    const __m256 vnx = _mm256_load_ps(lo.nx);
    const __m256 vny = _mm256_load_ps(lo.ny);
    const __m256 vnz = _mm256_load_ps(lo.nz);
    const __m256 ndot = _mm256_add_ps(
        _mm256_add_ps(_mm256_mul_ps(vdx, vnx), _mm256_mul_ps(vdy, vny)),
        _mm256_mul_ps(vdz, vnz)
    );
    const __m256 det = _mm256_sub_ps(vzero, ndot);
    const __m256 abs_det = _mm256_andnot_ps(vsign, det);
    const __m256 det_tol = _mm256_load_ps(lo.det_tol);
    const __m256 valid = _mm256_cmp_ps(det_tol, vzero, _CMP_GT_OQ);
    const __m256 uncertain = _mm256_and_ps(valid, _mm256_cmp_ps(abs_det, det_tol, _CMP_LE_OQ));
    __m256 m = _mm256_and_ps(valid, _mm256_cmp_ps(abs_det, det_tol, _CMP_GT_OQ));
    if (_mm256_movemask_ps(m)) {
        // Phase 1: plane-distance + min_tf/max_tb cull using precomputed d_plane = a . n
        // without touching ax/ay/az/e2/e1 cache lines unless a triangle survives.
        const __m256 det_sign = _mm256_and_ps(det, vsign);
        const __m256 on_dot = _mm256_add_ps(
            _mm256_add_ps(_mm256_mul_ps(vox, vnx), _mm256_mul_ps(voy, vny)),
            _mm256_mul_ps(voz, vnz)
        );
        const __m256 dist = _mm256_xor_ps(_mm256_sub_ps(on_dot, _mm256_load_ps(lo.d_plane)), det_sign);
        const __m256 oa_l1 = _mm256_add_ps(vo_l1, _mm256_set1_ps(lo.leaf_a_l1));
        const __m256 pos_upper = _mm256_add_ps(oa_l1, oa_l1);
        const __m256 v1e11 = _mm256_set1_ps(1e-11f);
        const __m256 t_tol = _mm256_add_ps(_mm256_mul_ps(pos_upper, det_tol), v1e11);
        m = _mm256_and_ps(m, _mm256_cmp_ps(dist, _mm256_sub_ps(vzero, t_tol), _CMP_GE_OQ));
        if (min_tf < 1e4) {
            const __m256 vf = _mm256_set1_ps(static_cast<float>(min_tf));
            const __m256 f_lim = _mm256_add_ps(_mm256_mul_ps(vf, _mm256_add_ps(abs_det, det_tol)), t_tol);
            const __m256 is_front_m = _mm256_cmp_ps(det, vzero, _CMP_GT_OQ);
            m = _mm256_and_ps(m, _mm256_or_ps(_mm256_andnot_ps(is_front_m, m), _mm256_cmp_ps(dist, f_lim, _CMP_LE_OQ)));
        }
        if (max_tb > 0.0 && max_tb < 1e4) {
            const __m256 vb = _mm256_set1_ps(static_cast<float>(max_tb));
            const __m256 b_lim = _mm256_sub_ps(_mm256_mul_ps(vb, _mm256_sub_ps(abs_det, det_tol)), t_tol);
            const __m256 is_back_m = _mm256_cmp_ps(det, vzero, _CMP_LT_OQ);
            m = _mm256_and_ps(m, _mm256_or_ps(_mm256_andnot_ps(is_back_m, m), _mm256_cmp_ps(dist, b_lim, _CMP_GE_OQ)));
        }
        if (_mm256_movemask_ps(m)) {
            const __m256 tvx = _mm256_sub_ps(vox, _mm256_load_ps(lo.ax));
            const __m256 tvy = _mm256_sub_ps(voy, _mm256_load_ps(lo.ay));
            const __m256 tvz = _mm256_sub_ps(voz, _mm256_load_ps(lo.az));
            const __m256 e2x = _mm256_load_ps(lo.e2x);
            const __m256 e2y = _mm256_load_ps(lo.e2y);
            const __m256 e2z = _mm256_load_ps(lo.e2z);
            const __m256 px = _mm256_sub_ps(_mm256_mul_ps(vdy, e2z), _mm256_mul_ps(vdz, e2y));
            const __m256 py = _mm256_sub_ps(_mm256_mul_ps(vdz, e2x), _mm256_mul_ps(vdx, e2z));
            const __m256 pz = _mm256_sub_ps(_mm256_mul_ps(vdx, e2y), _mm256_mul_ps(vdy, e2x));
            const __m256 u = _mm256_xor_ps(
                _mm256_add_ps(_mm256_add_ps(_mm256_mul_ps(tvx, px), _mm256_mul_ps(tvy, py)), _mm256_mul_ps(tvz, pz)),
                det_sign
            );
            const __m256 uv_tol = _mm256_add_ps(_mm256_add_ps(_mm256_mul_ps(pos_upper, _mm256_load_ps(lo.uv_scale)), det_tol), v1e11);
            m = _mm256_and_ps(m, _mm256_cmp_ps(u, _mm256_sub_ps(vzero, uv_tol), _CMP_GE_OQ));
            m = _mm256_and_ps(m, _mm256_cmp_ps(u, _mm256_add_ps(abs_det, uv_tol), _CMP_LE_OQ));
            if (_mm256_movemask_ps(m)) {
                const __m256 e1x = _mm256_load_ps(lo.e1x);
                const __m256 e1y = _mm256_load_ps(lo.e1y);
                const __m256 e1z = _mm256_load_ps(lo.e1z);
                const __m256 qx = _mm256_sub_ps(_mm256_mul_ps(tvy, e1z), _mm256_mul_ps(tvz, e1y));
                const __m256 qy = _mm256_sub_ps(_mm256_mul_ps(tvz, e1x), _mm256_mul_ps(tvx, e1z));
                const __m256 qz = _mm256_sub_ps(_mm256_mul_ps(tvx, e1y), _mm256_mul_ps(tvy, e1x));
                const __m256 v = _mm256_xor_ps(
                    _mm256_add_ps(_mm256_add_ps(_mm256_mul_ps(vdx, qx), _mm256_mul_ps(vdy, qy)), _mm256_mul_ps(vdz, qz)),
                    det_sign
                );
                m = _mm256_and_ps(m, _mm256_cmp_ps(v, _mm256_sub_ps(vzero, uv_tol), _CMP_GE_OQ));
                m = _mm256_and_ps(m, _mm256_cmp_ps(_mm256_add_ps(u, v), _mm256_add_ps(abs_det, _mm256_add_ps(uv_tol, uv_tol)), _CMP_LE_OQ));
            }
        }
    }
    uint32_t mask = static_cast<uint32_t>(_mm256_movemask_ps(_mm256_or_ps(m, uncertain)));
    while (mask) {
        unsigned long k = 0;
        _BitScanForward(&k, mask);
        mask &= mask - 1u;
        const int32_t ti = lo.start + static_cast<int32_t>(k);
        double d = 0.0;
        bool is_front = false;
        if (hit_tri_signed(tdata[ti], orig, dir, t_min, d, is_front)) {
            if (is_front) {
                if (d < min_tf) {
                    min_tf = d;
                    if (min_tf < max_tb) return true;
                }
            } else {
                if (d > max_tb) {
                    max_tb = d;
                    if (min_tf < max_tb) return true;
                }
            }
        }
    }
    return false;
}

// Pure 1-ray-vs-8-child ONode traversal: 100% lane utilization at every node and leaf.
inline bool solid_hit_one_avx2(
    const SkyBvhView& view,
    Vec3 orig,
    Vec3 dir,
    __m256 vox,
    __m256 voy,
    __m256 voz,
    __m256 vo_l1,
    bool orig_ok_f32,
    double t_min,
    double& min_tf,
    double& max_tb
) {
    if (view.root == CHILD_EMPTY) return false;
    const ONode* odata = view.onodes;
    const LeafSpan* ldata = view.leaves;
    const LeafOct* octdata = view.octs;
    const CompactTri* tdata = view.tris;

    const float fdx = static_cast<float>(dir.x);
    const float fdy = static_cast<float>(dir.y);
    const float fdz = static_cast<float>(dir.z);
    const float fix = static_cast<float>(std::fabs(dir.x) > 1e-18 ? 1.0 / dir.x : (dir.x < 0.0 ? -1e18 : 1e18));
    const float fiy = static_cast<float>(std::fabs(dir.y) > 1e-18 ? 1.0 / dir.y : (dir.y < 0.0 ? -1e18 : 1e18));
    const float fiz = static_cast<float>(std::fabs(dir.z) > 1e-18 ? 1.0 / dir.z : (dir.z < 0.0 ? -1e18 : 1e18));

    const __m256 vix = _mm256_set1_ps(fix);
    const __m256 viy = _mm256_set1_ps(fiy);
    const __m256 viz = _mm256_set1_ps(fiz);
    const __m256 vdx = _mm256_set1_ps(fdx);
    const __m256 vdy = _mm256_set1_ps(fdy);
    const __m256 vdz = _mm256_set1_ps(fdz);
    const __m256 vzero = _mm256_setzero_ps();
    const __m256 v2e4 = _mm256_set1_ps(2e-4f);
    const __m256 vabs = _mm256_set1_ps(1e-4f);
    const __m256 vsign = _mm256_set1_ps(-0.0f);

    int32_t stack[192];
    int sp = 0;
    stack[sp++] = view.root;

    while (sp > 0) {
        const int32_t cur = stack[--sp];
        if (cur < 0) {
            const LeafSpan& lf = ldata[~cur];
            if (orig_ok_f32 && lf.quad_idx >= 0) {
                if (hit_leaf_oct_avx2(
                        octdata[lf.quad_idx],
                        tdata,
                        orig,
                        dir,
                        vox,
                        voy,
                        voz,
                        vdx,
                        vdy,
                        vdz,
                        vo_l1,
                        vsign,
                        t_min,
                        min_tf,
                        max_tb
                    )) {
                    return true;
                }
                continue;
            }
            const int32_t end = lf.start + lf.count;
            for (int32_t i = lf.start; i < end; ++i) {
                double d = 0.0;
                bool is_front = false;
                if (hit_tri_signed(tdata[i], orig, dir, t_min, d, is_front)) {
                    if (is_front) {
                        if (d < min_tf) {
                            min_tf = d;
                            if (min_tf < max_tb) return true;
                        }
                    } else {
                        if (d > max_tb) {
                            max_tb = d;
                            if (min_tf < max_tb) return true;
                        }
                    }
                }
            }
            continue;
        }

        const ONode& on = odata[cur];
        const __m256 tx0 = _mm256_mul_ps(_mm256_sub_ps(_mm256_load_ps(on.lx), vox), vix);
        const __m256 tx1 = _mm256_mul_ps(_mm256_sub_ps(_mm256_load_ps(on.hx), vox), vix);
        __m256 tmin = _mm256_max_ps(vzero, _mm256_min_ps(tx0, tx1));
        __m256 tmax = _mm256_max_ps(tx0, tx1);

        const __m256 ty0 = _mm256_mul_ps(_mm256_sub_ps(_mm256_load_ps(on.ly), voy), viy);
        const __m256 ty1 = _mm256_mul_ps(_mm256_sub_ps(_mm256_load_ps(on.hy), voy), viy);
        tmin = _mm256_max_ps(tmin, _mm256_min_ps(ty0, ty1));
        tmax = _mm256_min_ps(tmax, _mm256_max_ps(ty0, ty1));

        const __m256 tz0 = _mm256_mul_ps(_mm256_sub_ps(_mm256_load_ps(on.lz), voz), viz);
        const __m256 tz1 = _mm256_mul_ps(_mm256_sub_ps(_mm256_load_ps(on.hz), voz), viz);
        tmin = _mm256_max_ps(tmin, _mm256_min_ps(tz0, tz1));
        tmax = _mm256_min_ps(tmax, _mm256_max_ps(tz0, tz1));

        const __m256 tmax_abs = _mm256_andnot_ps(vsign, tmax);
        const __m256 tmax_pad = _mm256_add_ps(_mm256_add_ps(tmax, _mm256_mul_ps(tmax_abs, v2e4)), vabs);
        uint32_t mask = static_cast<uint32_t>(_mm256_movemask_ps(_mm256_cmp_ps(tmax_pad, tmin, _CMP_GE_OQ))) &
                        static_cast<uint32_t>(on.valid_mask);
        if (!mask) continue;
        unsigned long c0 = 0;
        _BitScanForward(&c0, mask);
        mask &= mask - 1u;
        if (!mask) {
            stack[sp++] = on.child[c0];
            continue;
        }
        alignas(32) float dists[8];
        _mm256_store_ps(dists, tmin);
        unsigned long c1 = 0;
        _BitScanForward(&c1, mask);
        mask &= mask - 1u;
        if (!mask) {
            if (dists[c0] < dists[c1]) {
                stack[sp++] = on.child[c1];
                stack[sp++] = on.child[c0];
            } else {
                stack[sp++] = on.child[c0];
                stack[sp++] = on.child[c1];
            }
            continue;
        }
        int32_t hch[8];
        float hd[8];
        if (dists[c0] >= dists[c1]) {
            hch[0] = on.child[c0]; hd[0] = dists[c0];
            hch[1] = on.child[c1]; hd[1] = dists[c1];
        } else {
            hch[0] = on.child[c1]; hd[0] = dists[c1];
            hch[1] = on.child[c0]; hd[1] = dists[c0];
        }
        int nh = 2;
        while (mask) {
            unsigned long c = 0;
            _BitScanForward(&c, mask);
            mask &= mask - 1u;
            const float dc = dists[c];
            const int32_t ch = on.child[c];
            int j = nh++;
            while (j > 0 && hd[j - 1] < dc) {
                hd[j] = hd[j - 1];
                hch[j] = hch[j - 1];
                --j;
            }
            hd[j] = dc;
            hch[j] = ch;
        }
        for (int i = 0; i < nh; ++i) {
            stack[sp++] = hch[i];
        }
    }
    return false;
}

template <bool TRANSFORMED>
inline bool hit_leaf_oct_any_avx2_impl(
    const LeafOct& lo,
    const CompactTri* tdata,
    const TriBC* tri_bc,
    Vec3 orig_exact,
    Vec3 dir_exact,
    Vec3 hub,
    double side,
    __m256 vox,
    __m256 voy,
    __m256 voz,
    __m256 vdx,
    __m256 vdy,
    __m256 vdz,
    __m256 vo_l1,
    __m256 vsign,
    double t_min,
    double t_max,
    bool has_tmax,
    float f_tmin,
    float f_tmax,
    bool two_sided,
    bool compensated_dot,
    bool inclusive_max,
    int32_t& last_hit
) {
    const __m256 vzero = _mm256_setzero_ps();
    const __m256 vnx = _mm256_load_ps(lo.nx);
    const __m256 vny = _mm256_load_ps(lo.ny);
    const __m256 vnz = _mm256_load_ps(lo.nz);
    const __m256 ndot = _mm256_add_ps(
        _mm256_add_ps(_mm256_mul_ps(vdx, vnx), _mm256_mul_ps(vdy, vny)),
        _mm256_mul_ps(vdz, vnz)
    );
    const __m256 det = _mm256_sub_ps(vzero, ndot);
    const __m256 abs_det = _mm256_andnot_ps(vsign, det);
    const __m256 det_tol = _mm256_load_ps(lo.det_tol);
    const __m256 valid = _mm256_cmp_ps(det_tol, vzero, _CMP_GT_OQ);
    const __m256 uncertain = _mm256_and_ps(valid, _mm256_cmp_ps(abs_det, det_tol, _CMP_LE_OQ));
    __m256 m = two_sided
        ? _mm256_and_ps(valid, _mm256_cmp_ps(abs_det, det_tol, _CMP_GT_OQ))
        : _mm256_and_ps(valid, _mm256_cmp_ps(det, det_tol, _CMP_GT_OQ));
    if (_mm256_movemask_ps(m)) {
        const __m256 det_sign = _mm256_and_ps(det, vsign);
        const __m256 on_dot = _mm256_add_ps(
            _mm256_add_ps(_mm256_mul_ps(vox, vnx), _mm256_mul_ps(voy, vny)),
            _mm256_mul_ps(voz, vnz)
        );
        const __m256 dist = _mm256_xor_ps(_mm256_sub_ps(on_dot, _mm256_load_ps(lo.d_plane)), det_sign);
        const __m256 oa_l1 = _mm256_add_ps(vo_l1, _mm256_set1_ps(lo.leaf_a_l1));
        const __m256 pos_upper = _mm256_add_ps(oa_l1, oa_l1);
        const __m256 v1e11 = _mm256_set1_ps(1e-11f);
        const __m256 t_tol = _mm256_add_ps(
            _mm256_mul_ps(pos_upper, det_tol),
            _mm256_add_ps(
                _mm256_mul_ps(det_tol, _mm256_set1_ps(std::fabs(f_tmin) + (has_tmax ? std::fabs(f_tmax) : 0.0f) + 1.0f)),
                v1e11
            )
        );
        m = _mm256_and_ps(m, _mm256_cmp_ps(dist, _mm256_sub_ps(_mm256_mul_ps(_mm256_set1_ps(f_tmin), abs_det), t_tol), _CMP_GE_OQ));
        if (has_tmax) {
            m = _mm256_and_ps(m, _mm256_cmp_ps(dist, _mm256_add_ps(_mm256_mul_ps(_mm256_set1_ps(f_tmax), abs_det), t_tol), _CMP_LE_OQ));
        }
        if (_mm256_movemask_ps(m)) {
            const __m256 tvx = _mm256_sub_ps(vox, _mm256_load_ps(lo.ax));
            const __m256 tvy = _mm256_sub_ps(voy, _mm256_load_ps(lo.ay));
            const __m256 tvz = _mm256_sub_ps(voz, _mm256_load_ps(lo.az));
            const __m256 e2x = _mm256_load_ps(lo.e2x);
            const __m256 e2y = _mm256_load_ps(lo.e2y);
            const __m256 e2z = _mm256_load_ps(lo.e2z);
            const __m256 px = _mm256_sub_ps(_mm256_mul_ps(vdy, e2z), _mm256_mul_ps(vdz, e2y));
            const __m256 py = _mm256_sub_ps(_mm256_mul_ps(vdz, e2x), _mm256_mul_ps(vdx, e2z));
            const __m256 pz = _mm256_sub_ps(_mm256_mul_ps(vdx, e2y), _mm256_mul_ps(vdy, e2x));
            const __m256 u = _mm256_xor_ps(
                _mm256_add_ps(_mm256_add_ps(_mm256_mul_ps(tvx, px), _mm256_mul_ps(tvy, py)), _mm256_mul_ps(tvz, pz)),
                det_sign
            );
            const __m256 uv_tol = _mm256_add_ps(_mm256_add_ps(_mm256_mul_ps(pos_upper, _mm256_load_ps(lo.uv_scale)), det_tol), v1e11);
            m = _mm256_and_ps(m, _mm256_cmp_ps(u, _mm256_sub_ps(vzero, uv_tol), _CMP_GE_OQ));
            m = _mm256_and_ps(m, _mm256_cmp_ps(u, _mm256_add_ps(abs_det, uv_tol), _CMP_LE_OQ));
            if (_mm256_movemask_ps(m)) {
                const __m256 e1x = _mm256_load_ps(lo.e1x);
                const __m256 e1y = _mm256_load_ps(lo.e1y);
                const __m256 e1z = _mm256_load_ps(lo.e1z);
                const __m256 qx = _mm256_sub_ps(_mm256_mul_ps(tvy, e1z), _mm256_mul_ps(tvz, e1y));
                const __m256 qy = _mm256_sub_ps(_mm256_mul_ps(tvz, e1x), _mm256_mul_ps(tvx, e1z));
                const __m256 qz = _mm256_sub_ps(_mm256_mul_ps(tvx, e1y), _mm256_mul_ps(tvy, e1x));
                const __m256 v = _mm256_xor_ps(
                    _mm256_add_ps(_mm256_add_ps(_mm256_mul_ps(vdx, qx), _mm256_mul_ps(vdy, qy)), _mm256_mul_ps(vdz, qz)),
                    det_sign
                );
                m = _mm256_and_ps(m, _mm256_cmp_ps(v, _mm256_sub_ps(vzero, uv_tol), _CMP_GE_OQ));
                m = _mm256_and_ps(m, _mm256_cmp_ps(_mm256_add_ps(u, v), _mm256_add_ps(abs_det, _mm256_add_ps(uv_tol, uv_tol)), _CMP_LE_OQ));
            }
        }
    }
    uint32_t mask = static_cast<uint32_t>(_mm256_movemask_ps(_mm256_or_ps(m, uncertain)));
    while (mask) {
        unsigned long k = 0;
        _BitScanForward(&k, mask);
        mask &= mask - 1u;
        const int32_t ti = lo.start + static_cast<int32_t>(k);
        const bool hit = TRANSFORMED
            ? hit_tri_ray_exact_hub(tdata[ti], tri_bc[ti], orig_exact, dir_exact, hub, side, t_min, t_max, two_sided, compensated_dot, inclusive_max)
            : hit_tri_ray_exact(tdata[ti], orig_exact, dir_exact, t_min, t_max, two_sided, compensated_dot, inclusive_max);
        if (hit) {
            last_hit = ti;
            return true;
        }
    }
    return false;
}

template <bool TRANSFORMED>
inline bool any_hit_ray_avx2_impl(
    const SkyBvhView& view,
    Vec3 orig_exact,
    Vec3 dir_exact,
    Vec3 orig_bvh,
    Vec3 dir_bvh,
    Vec3 hub,
    double side,
    double t_min,
    double t_max,
    bool has_tmax,
    float f_tmin,
    float f_tmax,
    bool can_f32_leaf,
    bool two_sided,
    bool compensated_dot,
    bool inclusive_max,
    int32_t& last_hit
) {
    const CompactTri* tdata = view.tris;
    const TriBC* tri_bc = view.tri_bc;
    const ONode* odata = view.onodes;
    const LeafSpan* ldata = view.leaves;
    const LeafOct* octdata = view.octs;

    const float ox = static_cast<float>(orig_bvh.x);
    const float oy = static_cast<float>(orig_bvh.y);
    const float oz = static_cast<float>(orig_bvh.z);
    const double o_l1_d = std::fabs(orig_bvh.x) + std::fabs(orig_bvh.y) + std::fabs(orig_bvh.z);
    const double invd0 = std::fabs(dir_bvh.x) > 1e-18 ? 1.0 / dir_bvh.x : (dir_bvh.x < 0.0 ? -1e18 : 1e18);
    const double invd1 = std::fabs(dir_bvh.y) > 1e-18 ? 1.0 / dir_bvh.y : (dir_bvh.y < 0.0 ? -1e18 : 1e18);
    const double invd2 = std::fabs(dir_bvh.z) > 1e-18 ? 1.0 / dir_bvh.z : (dir_bvh.z < 0.0 ? -1e18 : 1e18);

    const __m256 vox = _mm256_set1_ps(ox);
    const __m256 voy = _mm256_set1_ps(oy);
    const __m256 voz = _mm256_set1_ps(oz);
    const __m256 vix = _mm256_set1_ps(static_cast<float>(invd0));
    const __m256 viy = _mm256_set1_ps(static_cast<float>(invd1));
    const __m256 viz = _mm256_set1_ps(static_cast<float>(invd2));
    const __m256 vdx = _mm256_set1_ps(static_cast<float>(dir_bvh.x));
    const __m256 vdy = _mm256_set1_ps(static_cast<float>(dir_bvh.y));
    const __m256 vdz = _mm256_set1_ps(static_cast<float>(dir_bvh.z));
    const __m256 vo_l1 = _mm256_set1_ps(static_cast<float>(o_l1_d));
    const __m256 vzero = _mm256_setzero_ps();
    const __m256 v2e4 = _mm256_set1_ps(2e-4f);
    const __m256 vabs = _mm256_set1_ps(1e-4f);
    const __m256 vsign = _mm256_set1_ps(-0.0f);
    const __m256 vtmax = _mm256_set1_ps(f_tmax);

    int32_t stack[256];
    int sp = 0;
    stack[sp++] = view.root;

    while (sp > 0) {
        const int32_t cur = stack[--sp];
        if (cur < 0) {
            const LeafSpan& lf = ldata[~cur];
            if (can_f32_leaf && lf.quad_idx >= 0) {
                if (hit_leaf_oct_any_avx2_impl<TRANSFORMED>(
                        octdata[lf.quad_idx],
                        tdata,
                        tri_bc,
                        orig_exact,
                        dir_exact,
                        hub,
                        side,
                        vox,
                        voy,
                        voz,
                        vdx,
                        vdy,
                        vdz,
                        vo_l1,
                        vsign,
                        t_min,
                        t_max,
                        has_tmax,
                        f_tmin,
                        f_tmax,
                        two_sided,
                        compensated_dot,
                        inclusive_max,
                        last_hit
                    )) {
                    return true;
                }
                continue;
            }
            const int32_t end = lf.start + lf.count;
            for (int32_t i = lf.start; i < end; ++i) {
                const bool hit = TRANSFORMED
                    ? hit_tri_ray_exact_hub(tdata[i], tri_bc[i], orig_exact, dir_exact, hub, side, t_min, t_max, two_sided, compensated_dot, inclusive_max)
                    : hit_tri_ray_exact(tdata[i], orig_exact, dir_exact, t_min, t_max, two_sided, compensated_dot, inclusive_max);
                if (hit) {
                    last_hit = i;
                    return true;
                }
            }
            continue;
        }
        const ONode& on = odata[cur];
        const __m256 tx0 = _mm256_mul_ps(_mm256_sub_ps(_mm256_load_ps(on.lx), vox), vix);
        const __m256 tx1 = _mm256_mul_ps(_mm256_sub_ps(_mm256_load_ps(on.hx), vox), vix);
        __m256 tmin = _mm256_max_ps(vzero, _mm256_min_ps(tx0, tx1));
        __m256 tmax = _mm256_max_ps(tx0, tx1);

        const __m256 ty0 = _mm256_mul_ps(_mm256_sub_ps(_mm256_load_ps(on.ly), voy), viy);
        const __m256 ty1 = _mm256_mul_ps(_mm256_sub_ps(_mm256_load_ps(on.hy), voy), viy);
        tmin = _mm256_max_ps(tmin, _mm256_min_ps(ty0, ty1));
        tmax = _mm256_min_ps(tmax, _mm256_max_ps(ty0, ty1));

        const __m256 tz0 = _mm256_mul_ps(_mm256_sub_ps(_mm256_load_ps(on.lz), voz), viz);
        const __m256 tz1 = _mm256_mul_ps(_mm256_sub_ps(_mm256_load_ps(on.hz), voz), viz);
        tmin = _mm256_max_ps(tmin, _mm256_min_ps(tz0, tz1));
        tmax = _mm256_min_ps(tmax, _mm256_max_ps(tz0, tz1));

        if (has_tmax) tmax = _mm256_min_ps(tmax, vtmax);
        const __m256 tmax_abs = _mm256_andnot_ps(vsign, tmax);
        const __m256 tmax_pad = _mm256_add_ps(_mm256_add_ps(tmax, _mm256_mul_ps(tmax_abs, v2e4)), vabs);
        uint32_t mask = static_cast<uint32_t>(_mm256_movemask_ps(_mm256_cmp_ps(tmax_pad, tmin, _CMP_GE_OQ))) &
                        static_cast<uint32_t>(on.valid_mask);
        if (!mask) continue;
        unsigned long c0 = 0;
        _BitScanForward(&c0, mask);
        mask &= mask - 1u;
        if (!mask) {
            stack[sp++] = on.child[c0];
            continue;
        }
        alignas(32) float dists[8];
        _mm256_store_ps(dists, tmin);
        unsigned long c1 = 0;
        _BitScanForward(&c1, mask);
        mask &= mask - 1u;
        if (!mask) {
            if (dists[c0] < dists[c1]) {
                stack[sp++] = on.child[c1];
                stack[sp++] = on.child[c0];
            } else {
                stack[sp++] = on.child[c0];
                stack[sp++] = on.child[c1];
            }
            continue;
        }
        int32_t hch[8];
        float hd[8];
        if (dists[c0] >= dists[c1]) {
            hch[0] = on.child[c0]; hd[0] = dists[c0];
            hch[1] = on.child[c1]; hd[1] = dists[c1];
        } else {
            hch[0] = on.child[c1]; hd[0] = dists[c1];
            hch[1] = on.child[c0]; hd[1] = dists[c0];
        }
        int nh = 2;
        while (mask) {
            unsigned long c = 0;
            _BitScanForward(&c, mask);
            mask &= mask - 1u;
            const float dc = dists[c];
            const int32_t ch = on.child[c];
            int j = nh++;
            while (j > 0 && hd[j - 1] < dc) {
                hd[j] = hd[j - 1];
                hch[j] = hch[j - 1];
                --j;
            }
            hd[j] = dc;
            hch[j] = ch;
        }
        for (int i = 0; i < nh; ++i) {
            stack[sp++] = hch[i];
        }
    }
    return false;
}

}  // namespace

void query_range_avx2(
    const SkyBvhView& view,
    const double* pts,
    const double* nrm,
    const int64_t* idx_map,
    const int64_t* order,
    int64_t v_begin,
    int64_t v_end,
    const double* hemi,
    int32_t n_rays,
    double normal_eps,
    double* sky_out
) {
    constexpr double T_MIN = 1e-6;
    const double inf_d = std::numeric_limits<double>::infinity();
    const double inv_rays = 1.0 / static_cast<double>(n_rays);
    int32_t order_stack[128];
    int32_t* ray_order = n_rays <= 128
        ? order_stack
        : static_cast<int32_t*>(std::malloc(static_cast<size_t>(n_rays) * sizeof(int32_t)));
    if (!ray_order) return;
    build_coherent_ray_order(hemi, n_rays, ray_order);

    for (int64_t oi = v_begin; oi < v_end; ++oi) {
        const int64_t vi = order ? order[oi] : oi;
        const int64_t v = idx_map ? idx_map[vi] : vi;
        const double px = pts[v * 3 + 0];
        const double py = pts[v * 3 + 1];
        const double pz = pts[v * 3 + 2];
        double nx = nrm[v * 3 + 0];
        double ny = nrm[v * 3 + 1];
        double nz = nrm[v * 3 + 2];
        if (!(std::isfinite(px) && std::isfinite(py) && std::isfinite(pz) &&
              std::isfinite(nx) && std::isfinite(ny) && std::isfinite(nz))) {
            sky_out[vi] = 0.0;
            continue;
        }
        const double nl = std::sqrt(nx * nx + ny * ny + nz * nz);
        if (!(nl > 0.0)) {
            sky_out[vi] = 0.0;
            continue;
        }
        nx /= nl;
        ny /= nl;
        nz /= nl;

        const Vec3 orig{px + nx * normal_eps, py + ny * normal_eps, pz + nz * normal_eps};
        const double o_l1_d = std::fabs(orig.x) + std::fabs(orig.y) + std::fabs(orig.z);
        const bool orig_ok_f32 = o_l1_d < 1e4;
        const __m256 vox = _mm256_set1_ps(static_cast<float>(orig.x));
        const __m256 voy = _mm256_set1_ps(static_cast<float>(orig.y));
        const __m256 voz = _mm256_set1_ps(static_cast<float>(orig.z));
        const __m256 vo_l1 = _mm256_set1_ps(static_cast<float>(o_l1_d));

        const double hx = std::fabs(nx) < 0.9 ? 1.0 : 0.0;
        const double hy = std::fabs(nx) < 0.9 ? 0.0 : 1.0;
        double tx = -nz * hy;
        double ty = nz * hx;
        double tz = nx * hy - ny * hx;
        const double tl = std::sqrt(tx * tx + ty * ty + tz * tz);
        tx /= tl;
        ty /= tl;
        tz /= tl;
        const double btx = ny * tz - nz * ty;
        const double bty = nz * tx - nx * tz;
        const double btz = nx * ty - ny * tx;

        int32_t open_sky = 0;
        for (int32_t ri = 0; ri < n_rays; ++ri) {
            const int32_t r = ray_order[ri];
            const double hu = hemi[r * 3 + 0];
            const double hv = hemi[r * 3 + 1];
            const double hw = hemi[r * 3 + 2];
            const double dy = (hu * ty + hv * bty) + hw * ny;
            if (!(dy > 0.0)) continue;
            const Vec3 dir{
                (hu * tx + hv * btx) + hw * nx,
                dy,
                (hu * tz + hv * btz) + hw * nz,
            };
            double min_tf = inf_d;
            double max_tb = -1.0;
            if (!solid_hit_one_avx2(view, orig, dir, vox, voy, voz, vo_l1, orig_ok_f32, T_MIN, min_tf, max_tb)) {
                ++open_sky;
            }
        }
        sky_out[vi] = static_cast<double>(open_sky) * inv_rays;
    }

    if (ray_order != order_stack) std::free(ray_order);
}

void query_range_union_avx2(
    const SkyBvhView& base_view,
    const SkyBvhView& extra_view,
    const double* pts,
    const double* nrm,
    int64_t n_pts,
    const double* hemi,
    int32_t n_rays,
    double normal_eps,
    double* sky_out
) {
    constexpr double T_MIN = 1e-6;
    const double inf_d = std::numeric_limits<double>::infinity();
    const double inv_rays = 1.0 / static_cast<double>(n_rays);
    int32_t order_stack[128];
    int32_t* ray_order = n_rays <= 128
        ? order_stack
        : static_cast<int32_t*>(std::malloc(static_cast<size_t>(n_rays) * sizeof(int32_t)));
    if (!ray_order) return;
    build_coherent_ray_order(hemi, n_rays, ray_order);

    for (int64_t v = 0; v < n_pts; ++v) {
        const double px = pts[v * 3 + 0];
        const double py = pts[v * 3 + 1];
        const double pz = pts[v * 3 + 2];
        double nx = nrm[v * 3 + 0];
        double ny = nrm[v * 3 + 1];
        double nz = nrm[v * 3 + 2];
        if (!(std::isfinite(px) && std::isfinite(py) && std::isfinite(pz) &&
              std::isfinite(nx) && std::isfinite(ny) && std::isfinite(nz))) {
            sky_out[v] = 0.0;
            continue;
        }
        const double nl = std::sqrt(nx * nx + ny * ny + nz * nz);
        if (!(nl > 0.0)) {
            sky_out[v] = 0.0;
            continue;
        }
        nx /= nl;
        ny /= nl;
        nz /= nl;

        const Vec3 orig{px + nx * normal_eps, py + ny * normal_eps, pz + nz * normal_eps};
        const double o_l1_d = std::fabs(orig.x) + std::fabs(orig.y) + std::fabs(orig.z);
        const bool orig_ok_f32 = o_l1_d < 1e4;
        const __m256 vox = _mm256_set1_ps(static_cast<float>(orig.x));
        const __m256 voy = _mm256_set1_ps(static_cast<float>(orig.y));
        const __m256 voz = _mm256_set1_ps(static_cast<float>(orig.z));
        const __m256 vo_l1 = _mm256_set1_ps(static_cast<float>(o_l1_d));

        const double hx = std::fabs(nx) < 0.9 ? 1.0 : 0.0;
        const double hy = std::fabs(nx) < 0.9 ? 0.0 : 1.0;
        double tx = -nz * hy;
        double ty = nz * hx;
        double tz = nx * hy - ny * hx;
        const double tl = std::sqrt(tx * tx + ty * ty + tz * tz);
        tx /= tl;
        ty /= tl;
        tz /= tl;
        const double btx = ny * tz - nz * ty;
        const double bty = nz * tx - nx * tz;
        const double btz = nx * ty - ny * tx;

        int32_t open_sky = 0;
        for (int32_t ri = 0; ri < n_rays; ++ri) {
            const int32_t r = ray_order[ri];
            const double hu = hemi[r * 3 + 0];
            const double hv = hemi[r * 3 + 1];
            const double hw = hemi[r * 3 + 2];
            const double dy = (hu * ty + hv * bty) + hw * ny;
            if (!(dy > 0.0)) continue;
            const Vec3 dir{
                (hu * tx + hv * btx) + hw * nx,
                dy,
                (hu * tz + hv * btz) + hw * nz,
            };
            double min_tf = inf_d;
            double max_tb = -1.0;
            bool blocked = solid_hit_one_avx2(extra_view, orig, dir, vox, voy, voz, vo_l1, orig_ok_f32, T_MIN, min_tf, max_tb);
            if (!blocked) {
                blocked = solid_hit_one_avx2(base_view, orig, dir, vox, voy, voz, vo_l1, orig_ok_f32, T_MIN, min_tf, max_tb);
            }
            if (!blocked) ++open_sky;
        }
        sky_out[v] = static_cast<double>(open_sky) * inv_rays;
    }

    if (ray_order != order_stack) std::free(ray_order);
}

bool any_hit_ray_avx2(
    const SkyBvhView& view,
    Vec3 orig,
    Vec3 dir,
    double t_min,
    double t_max,
    bool has_tmax,
    float f_tmin,
    float f_tmax,
    bool can_f32_leaf,
    bool two_sided,
    bool compensated_dot,
    bool inclusive_max,
    int32_t& last_hit
) {
    return any_hit_ray_avx2_impl<false>(
        view, orig, dir, orig, dir, {0.0, 0.0, 0.0}, 1.0,
        t_min, t_max, has_tmax, f_tmin, f_tmax, can_f32_leaf,
        two_sided, compensated_dot, inclusive_max, last_hit
    );
}

bool any_hit_ray_transformed_avx2(
    const SkyBvhView& view,
    Vec3 orig_hub,
    Vec3 dir_hub,
    Vec3 orig_body,
    Vec3 dir_body,
    Vec3 hub,
    double side,
    double t_min,
    double t_max,
    bool has_tmax,
    float f_tmin,
    float f_tmax,
    bool can_f32_leaf,
    bool two_sided,
    bool compensated_dot,
    bool inclusive_max,
    int32_t& last_hit
) {
    return any_hit_ray_avx2_impl<true>(
        view, orig_hub, dir_hub, orig_body, dir_body, hub, side,
        t_min, t_max, has_tmax, f_tmin, f_tmax, can_f32_leaf,
        two_sided, compensated_dot, inclusive_max, last_hit
    );
}

}  // namespace dsff_sky

#endif
