#include "body_sky_internal.h"

#if defined(__AVX2__) && defined(_MSC_VER) && defined(_M_X64)

#include <immintrin.h>
#include <intrin.h>
#include <algorithm>
#include <cmath>
#include <cstdlib>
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

inline bool hit_leaf_oct_cert_avx2(
    const LeafOct& lo,
    int32_t oct_idx,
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
    double& tf_lo,
    double& tf_hi,
    double& tb_lo,
    double& tb_hi,
    int32_t& last_front,
    int32_t& last_back
) {
    const __m256 vzero = _mm256_setzero_ps();
    const __m256 vnx = _mm256_loadu_ps(lo.nx);
    const __m256 vny = _mm256_loadu_ps(lo.ny);
    const __m256 vnz = _mm256_loadu_ps(lo.nz);
    const __m256 ndot = _mm256_add_ps(
        _mm256_add_ps(_mm256_mul_ps(vdx, vnx), _mm256_mul_ps(vdy, vny)),
        _mm256_mul_ps(vdz, vnz)
    );
    const __m256 det = _mm256_sub_ps(vzero, ndot);
    const __m256 abs_det = _mm256_andnot_ps(vsign, det);
    const __m256 det_tol = _mm256_loadu_ps(lo.det_tol);
    const __m256 valid = _mm256_cmp_ps(det_tol, vzero, _CMP_GT_OQ);
    const __m256 uncertain = _mm256_and_ps(valid, _mm256_cmp_ps(abs_det, det_tol, _CMP_LE_OQ));
    __m256 m = _mm256_and_ps(valid, _mm256_cmp_ps(abs_det, det_tol, _CMP_GT_OQ));
    uint32_t cert_mask = 0u;
    uint32_t exact_mask = static_cast<uint32_t>(_mm256_movemask_ps(uncertain));
    __m256 dist = vzero;
    __m256 t_tol = vzero;
    if (_mm256_movemask_ps(m)) {
        const __m256 det_sign = _mm256_and_ps(det, vsign);
        const __m256 on_dot = _mm256_add_ps(
            _mm256_add_ps(_mm256_mul_ps(vox, vnx), _mm256_mul_ps(voy, vny)),
            _mm256_mul_ps(voz, vnz)
        );
        dist = _mm256_xor_ps(_mm256_sub_ps(on_dot, _mm256_loadu_ps(lo.d_plane)), det_sign);
        const __m256 oa_l1 = _mm256_add_ps(vo_l1, _mm256_set1_ps(lo.leaf_a_l1));
        const __m256 pos_upper = _mm256_add_ps(oa_l1, oa_l1);
        const __m256 v1e11 = _mm256_set1_ps(1e-11f);
        t_tol = _mm256_add_ps(_mm256_mul_ps(pos_upper, det_tol), v1e11);
        m = _mm256_and_ps(m, _mm256_cmp_ps(dist, _mm256_sub_ps(vzero, t_tol), _CMP_GE_OQ));
        if (tf_hi < 1e4) {
            const __m256 vf = _mm256_set1_ps(static_cast<float>(tf_hi));
            const __m256 f_lim = _mm256_add_ps(_mm256_mul_ps(vf, _mm256_add_ps(abs_det, det_tol)), t_tol);
            const __m256 is_front_m = _mm256_cmp_ps(det, vzero, _CMP_GT_OQ);
            m = _mm256_and_ps(m, _mm256_or_ps(_mm256_andnot_ps(is_front_m, m), _mm256_cmp_ps(dist, f_lim, _CMP_LE_OQ)));
        }
        if (tb_lo > 0.0 && tb_lo < 1e4) {
            const __m256 vb = _mm256_set1_ps(static_cast<float>(tb_lo));
            const __m256 b_lim = _mm256_sub_ps(_mm256_mul_ps(vb, _mm256_sub_ps(abs_det, det_tol)), t_tol);
            const __m256 is_back_m = _mm256_cmp_ps(det, vzero, _CMP_LT_OQ);
            m = _mm256_and_ps(m, _mm256_or_ps(_mm256_andnot_ps(is_back_m, m), _mm256_cmp_ps(dist, b_lim, _CMP_GE_OQ)));
        }
        if (_mm256_movemask_ps(m)) {
            const __m256 tvx = _mm256_sub_ps(vox, _mm256_loadu_ps(lo.ax));
            const __m256 tvy = _mm256_sub_ps(voy, _mm256_loadu_ps(lo.ay));
            const __m256 tvz = _mm256_sub_ps(voz, _mm256_loadu_ps(lo.az));
            const __m256 e2x = _mm256_loadu_ps(lo.e2x);
            const __m256 e2y = _mm256_loadu_ps(lo.e2y);
            const __m256 e2z = _mm256_loadu_ps(lo.e2z);
            const __m256 px = _mm256_sub_ps(_mm256_mul_ps(vdy, e2z), _mm256_mul_ps(vdz, e2y));
            const __m256 py = _mm256_sub_ps(_mm256_mul_ps(vdz, e2x), _mm256_mul_ps(vdx, e2z));
            const __m256 pz = _mm256_sub_ps(_mm256_mul_ps(vdx, e2y), _mm256_mul_ps(vdy, e2x));
            const __m256 u = _mm256_xor_ps(
                _mm256_add_ps(_mm256_add_ps(_mm256_mul_ps(tvx, px), _mm256_mul_ps(tvy, py)), _mm256_mul_ps(tvz, pz)),
                det_sign
            );
            const __m256 uv_tol = _mm256_add_ps(_mm256_add_ps(_mm256_mul_ps(pos_upper, _mm256_loadu_ps(lo.uv_scale)), det_tol), v1e11);
            m = _mm256_and_ps(m, _mm256_cmp_ps(u, _mm256_sub_ps(vzero, uv_tol), _CMP_GE_OQ));
            m = _mm256_and_ps(m, _mm256_cmp_ps(u, _mm256_add_ps(abs_det, uv_tol), _CMP_LE_OQ));
            if (_mm256_movemask_ps(m)) {
                const __m256 e1x = _mm256_loadu_ps(lo.e1x);
                const __m256 e1y = _mm256_loadu_ps(lo.e1y);
                const __m256 e1z = _mm256_loadu_ps(lo.e1z);
                const __m256 qx = _mm256_sub_ps(_mm256_mul_ps(tvy, e1z), _mm256_mul_ps(tvz, e1y));
                const __m256 qy = _mm256_sub_ps(_mm256_mul_ps(tvz, e1x), _mm256_mul_ps(tvx, e1z));
                const __m256 qz = _mm256_sub_ps(_mm256_mul_ps(tvx, e1y), _mm256_mul_ps(tvy, e1x));
                const __m256 v = _mm256_xor_ps(
                    _mm256_add_ps(_mm256_add_ps(_mm256_mul_ps(vdx, qx), _mm256_mul_ps(vdy, qy)), _mm256_mul_ps(vdz, qz)),
                    det_sign
                );
                const __m256 uv_sum = _mm256_add_ps(u, v);
                const __m256 uv_tol2 = _mm256_add_ps(uv_tol, uv_tol);
                m = _mm256_and_ps(m, _mm256_cmp_ps(v, _mm256_sub_ps(vzero, uv_tol), _CMP_GE_OQ));
                m = _mm256_and_ps(m, _mm256_cmp_ps(uv_sum, _mm256_add_ps(abs_det, uv_tol2), _CMP_LE_OQ));
                const uint32_t lm = static_cast<uint32_t>(_mm256_movemask_ps(m));
                if (lm) {
                    const __m256 v125 = _mm256_set1_ps(1.25f);
                    const __m256 det_tol_c = _mm256_mul_ps(det_tol, v125);
                    const __m256 t_tol_c = _mm256_mul_ps(t_tol, v125);
                    const __m256 uv_tol_c = _mm256_mul_ps(uv_tol, v125);
                    const __m256 uv_tol2_c = _mm256_add_ps(uv_tol_c, uv_tol_c);
                    const __m256 tmin_req = _mm256_add_ps(_mm256_mul_ps(_mm256_set1_ps(1e-6f), _mm256_add_ps(abs_det, det_tol_c)), t_tol_c);
                    const __m256 mc = _mm256_and_ps(
                        m,
                        _mm256_and_ps(
                            _mm256_and_ps(_mm256_cmp_ps(abs_det, det_tol_c, _CMP_GT_OQ), _mm256_cmp_ps(dist, tmin_req, _CMP_GT_OQ)),
                            _mm256_and_ps(
                                _mm256_and_ps(_mm256_cmp_ps(u, uv_tol_c, _CMP_GT_OQ), _mm256_cmp_ps(v, uv_tol_c, _CMP_GT_OQ)),
                                _mm256_cmp_ps(uv_sum, _mm256_sub_ps(abs_det, uv_tol2_c), _CMP_LT_OQ)
                            )
                        )
                    );
                    cert_mask = static_cast<uint32_t>(_mm256_movemask_ps(mc));
                    exact_mask |= (lm & ~cert_mask);
                }
            }
        }
    }
    if (cert_mask) {
        alignas(32) float dist_a[8], abs_det_a[8], det_a[8], t_tol_a[8];
        _mm256_store_ps(dist_a, dist);
        _mm256_store_ps(abs_det_a, abs_det);
        _mm256_store_ps(det_a, det);
        _mm256_store_ps(t_tol_a, t_tol);
        while (cert_mask) {
            unsigned long k = 0;
            _BitScanForward(&k, cert_mask);
            cert_mask &= cert_mask - 1u;
            const int32_t ti = lo.start + static_cast<int32_t>(k);
            const double df = static_cast<double>(dist_a[k]);
            const double adf = static_cast<double>(abs_det_a[k]);
            const double dtf = static_cast<double>(lo.det_tol[k]);
            const double ttf = static_cast<double>(t_tol_a[k]);
            const double t_lo = ((df - ttf) / (adf + dtf)) * (1.0 - 1e-5);
            const double t_hi = ((df + ttf) / (adf - dtf)) * (1.0 + 1e-5);
            if (det_a[k] > 0.0f) {
                if (t_lo < tf_lo) tf_lo = t_lo;
                if (t_hi < tf_hi) {
                    tf_hi = t_hi;
                    last_front = oct_idx;
                    if (tf_hi < tb_lo) return true;
                }
            } else {
                if (t_hi > tb_hi) tb_hi = t_hi;
                if (t_lo > tb_lo) {
                    tb_lo = t_lo;
                    last_back = oct_idx;
                    if (tf_hi < tb_lo) return true;
                }
            }
        }
    }
    while (exact_mask) {
        unsigned long k = 0;
        _BitScanForward(&k, exact_mask);
        exact_mask &= exact_mask - 1u;
        const int32_t ti = lo.start + static_cast<int32_t>(k);
        double d = 0.0;
        bool is_front = false;
        if (hit_tri_signed(tdata[ti], orig, dir, t_min, d, is_front)) {
            if (is_front) {
                if (d < tf_lo) tf_lo = d;
                if (d < tf_hi) {
                    tf_hi = d;
                    last_front = oct_idx;
                    if (tf_hi < tb_lo) return true;
                }
            } else {
                if (d > tb_hi) tb_hi = d;
                if (d > tb_lo) {
                    tb_lo = d;
                    last_back = oct_idx;
                    if (tf_hi < tb_lo) return true;
                }
            }
        }
    }
    return false;
}

inline bool hit_leaf_oct_exact_avx2(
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
    const __m256 vnx = _mm256_loadu_ps(lo.nx);
    const __m256 vny = _mm256_loadu_ps(lo.ny);
    const __m256 vnz = _mm256_loadu_ps(lo.nz);
    const __m256 ndot = _mm256_add_ps(
        _mm256_add_ps(_mm256_mul_ps(vdx, vnx), _mm256_mul_ps(vdy, vny)),
        _mm256_mul_ps(vdz, vnz)
    );
    const __m256 det = _mm256_sub_ps(vzero, ndot);
    const __m256 abs_det = _mm256_andnot_ps(vsign, det);
    const __m256 det_tol = _mm256_loadu_ps(lo.det_tol);
    const __m256 valid = _mm256_cmp_ps(det_tol, vzero, _CMP_GT_OQ);
    const __m256 uncertain = _mm256_and_ps(valid, _mm256_cmp_ps(abs_det, det_tol, _CMP_LE_OQ));
    __m256 m = _mm256_and_ps(valid, _mm256_cmp_ps(abs_det, det_tol, _CMP_GT_OQ));
    if (_mm256_movemask_ps(m)) {
        const __m256 det_sign = _mm256_and_ps(det, vsign);
        const __m256 on_dot = _mm256_add_ps(
            _mm256_add_ps(_mm256_mul_ps(vox, vnx), _mm256_mul_ps(voy, vny)),
            _mm256_mul_ps(voz, vnz)
        );
        const __m256 dist = _mm256_xor_ps(_mm256_sub_ps(on_dot, _mm256_loadu_ps(lo.d_plane)), det_sign);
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
            const __m256 tvx = _mm256_sub_ps(vox, _mm256_loadu_ps(lo.ax));
            const __m256 tvy = _mm256_sub_ps(voy, _mm256_loadu_ps(lo.ay));
            const __m256 tvz = _mm256_sub_ps(voz, _mm256_loadu_ps(lo.az));
            const __m256 e2x = _mm256_loadu_ps(lo.e2x);
            const __m256 e2y = _mm256_loadu_ps(lo.e2y);
            const __m256 e2z = _mm256_loadu_ps(lo.e2z);
            const __m256 px = _mm256_sub_ps(_mm256_mul_ps(vdy, e2z), _mm256_mul_ps(vdz, e2y));
            const __m256 py = _mm256_sub_ps(_mm256_mul_ps(vdz, e2x), _mm256_mul_ps(vdx, e2z));
            const __m256 pz = _mm256_sub_ps(_mm256_mul_ps(vdx, e2y), _mm256_mul_ps(vdy, e2x));
            const __m256 u = _mm256_xor_ps(
                _mm256_add_ps(_mm256_add_ps(_mm256_mul_ps(tvx, px), _mm256_mul_ps(tvy, py)), _mm256_mul_ps(tvz, pz)),
                det_sign
            );
            const __m256 uv_tol = _mm256_add_ps(_mm256_add_ps(_mm256_mul_ps(pos_upper, _mm256_loadu_ps(lo.uv_scale)), det_tol), v1e11);
            m = _mm256_and_ps(m, _mm256_cmp_ps(u, _mm256_sub_ps(vzero, uv_tol), _CMP_GE_OQ));
            m = _mm256_and_ps(m, _mm256_cmp_ps(u, _mm256_add_ps(abs_det, uv_tol), _CMP_LE_OQ));
            if (_mm256_movemask_ps(m)) {
                const __m256 e1x = _mm256_loadu_ps(lo.e1x);
                const __m256 e1y = _mm256_loadu_ps(lo.e1y);
                const __m256 e1z = _mm256_loadu_ps(lo.e1z);
                const __m256 qx = _mm256_sub_ps(_mm256_mul_ps(tvy, e1z), _mm256_mul_ps(tvz, e1y));
                const __m256 qy = _mm256_sub_ps(_mm256_mul_ps(tvz, e1x), _mm256_mul_ps(tvx, e1z));
                const __m256 qz = _mm256_sub_ps(_mm256_mul_ps(tvx, e1y), _mm256_mul_ps(tvy, e1x));
                const __m256 v = _mm256_xor_ps(
                    _mm256_add_ps(_mm256_add_ps(_mm256_mul_ps(vdx, qx), _mm256_mul_ps(vdy, qy)), _mm256_mul_ps(vdz, qz)),
                    det_sign
                );
                const __m256 uv_sum = _mm256_add_ps(u, v);
                m = _mm256_and_ps(m, _mm256_cmp_ps(v, _mm256_sub_ps(vzero, uv_tol), _CMP_GE_OQ));
                m = _mm256_and_ps(m, _mm256_cmp_ps(uv_sum, _mm256_add_ps(abs_det, _mm256_add_ps(uv_tol, uv_tol)), _CMP_LE_OQ));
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

// Exact double fallback for the <0.01% of rays whose certified front/back intervals overlap.
inline bool solid_hit_one_exact_avx2(
    const SkyBvhView& view,
    Vec3 orig,
    Vec3 dir,
    float fdx,
    float fdy,
    float fdz,
    float fix,
    float fiy,
    float fiz,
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

    // build_node caps binary BVH depth at 56, so collapse_oct produces at most 56 internal
    // ONode levels with up to 8 children pushed per level (+7 net): worst-case sp = 1 + 7 * 56 = 393.
    constexpr int OCT_STACK_CAP = 512;
    static_assert(OCT_STACK_CAP >= 1 + 7 * 56, "ONode stack must cover binary depth 56 worst case");

    int32_t stack[OCT_STACK_CAP];
    int sp = 0;
    stack[sp++] = view.root;
    while (sp > 0) {
        const int32_t cur = stack[--sp];
        if (cur < 0) {
            const LeafSpan& lf = ldata[~cur];
            if (orig_ok_f32 && lf.quad_idx >= 0) {
                if (hit_leaf_oct_exact_avx2(
                        octdata[lf.quad_idx], tdata, orig, dir,
                        vox, voy, voz, vdx, vdy, vdz, vo_l1, vsign,
                        t_min, min_tf, max_tb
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
        const __m256 tx0 = _mm256_mul_ps(_mm256_sub_ps(_mm256_loadu_ps(on.lx), vox), vix);
        const __m256 tx1 = _mm256_mul_ps(_mm256_sub_ps(_mm256_loadu_ps(on.hx), vox), vix);
        __m256 tmin = _mm256_max_ps(vzero, _mm256_min_ps(tx0, tx1));
        __m256 tmax = _mm256_max_ps(tx0, tx1);
        const __m256 ty0 = _mm256_mul_ps(_mm256_sub_ps(_mm256_loadu_ps(on.ly), voy), viy);
        const __m256 ty1 = _mm256_mul_ps(_mm256_sub_ps(_mm256_loadu_ps(on.hy), voy), viy);
        tmin = _mm256_max_ps(tmin, _mm256_min_ps(ty0, ty1));
        tmax = _mm256_min_ps(tmax, _mm256_max_ps(ty0, ty1));
        const __m256 tz0 = _mm256_mul_ps(_mm256_sub_ps(_mm256_loadu_ps(on.lz), voz), viz);
        const __m256 tz1 = _mm256_mul_ps(_mm256_sub_ps(_mm256_loadu_ps(on.hz), voz), viz);
        tmin = _mm256_max_ps(tmin, _mm256_min_ps(tz0, tz1));
        tmax = _mm256_min_ps(tmax, _mm256_max_ps(tz0, tz1));
        const __m256 tmax_abs = _mm256_andnot_ps(vsign, tmax);
        const __m256 tmax_pad = _mm256_add_ps(_mm256_add_ps(tmax, _mm256_mul_ps(tmax_abs, v2e4)), vabs);
        uint32_t mask = static_cast<uint32_t>(_mm256_movemask_ps(_mm256_cmp_ps(tmax_pad, tmin, _CMP_GE_OQ))) &
                        static_cast<uint32_t>(on.valid_mask);
        while (mask) {
            unsigned long c = 0;
            _BitScanForward(&c, mask);
            mask &= mask - 1u;
            stack[sp++] = on.child[c];
        }
    }
    return false;
}

// 1-ray-vs-8-child ONode traversal starting from any subtree node `start_node`.
// Uses known dy > 0 + sign-known x/z slab test and flips to farthest-first once tf_hi < 1e4!
inline bool solid_hit_one_from_avx2(
    const SkyBvhView& view,
    int32_t start_node,
    Vec3 orig,
    Vec3 dir,
    float fdx,
    float fdy,
    float fdz,
    float fix,
    float fiy,
    float fiz,
    __m256 vox,
    __m256 voy,
    __m256 voz,
    __m256 vo_l1,
    bool orig_ok_f32,
    double t_min,
    double& tf_lo,
    double& tf_hi,
    double& tb_lo,
    double& tb_hi,
    int32_t& last_front,
    int32_t& last_back
) {
    if (start_node == CHILD_EMPTY) return false;
    const ONode* odata = view.onodes;
    const LeafSpan* ldata = view.leaves;
    const LeafOct* octdata = view.octs;
    const CompactTri* tdata = view.tris;

    const bool neg_x = (fix < 0.0f);
    const bool neg_z = (fiz < 0.0f);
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

    constexpr int OCT_STACK_CAP = 512;
    static_assert(OCT_STACK_CAP >= 1 + 7 * 56, "ONode stack must cover binary depth 56 worst case");

    int32_t stack[OCT_STACK_CAP];
    int sp = 0;
    stack[sp++] = start_node;

    while (sp > 0) {
        const int32_t cur = stack[--sp];
        if (cur < 0) {
            const LeafSpan& lf = ldata[~cur];
            if (orig_ok_f32 && lf.quad_idx >= 0) {
                if (hit_leaf_oct_cert_avx2(
                        octdata[lf.quad_idx], lf.quad_idx, tdata, orig, dir,
                        vox, voy, voz, vdx, vdy, vdz, vo_l1, vsign,
                        t_min, tf_lo, tf_hi, tb_lo, tb_hi, last_front, last_back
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
                        if (d < tf_lo) tf_lo = d;
                        if (d < tf_hi) {
                            tf_hi = d;
                            if (tf_hi < tb_lo) return true;
                        }
                    } else {
                        if (d > tb_hi) tb_hi = d;
                        if (d > tb_lo) {
                            tb_lo = d;
                            if (tf_hi < tb_lo) return true;
                        }
                    }
                }
            }
            continue;
        }

        const ONode& on = odata[cur];
        // Sign-known slab test: dy > 0 always, sign(dx) and sign(dz) known -> zero per-axis min/max!
        const __m256 tx_n = _mm256_mul_ps(_mm256_sub_ps(_mm256_loadu_ps(neg_x ? on.hx : on.lx), vox), vix);
        const __m256 tx_f = _mm256_mul_ps(_mm256_sub_ps(_mm256_loadu_ps(neg_x ? on.lx : on.hx), vox), vix);
        const __m256 ty_n = _mm256_mul_ps(_mm256_sub_ps(_mm256_loadu_ps(on.ly), voy), viy);
        const __m256 ty_f = _mm256_mul_ps(_mm256_sub_ps(_mm256_loadu_ps(on.hy), voy), viy);
        const __m256 tz_n = _mm256_mul_ps(_mm256_sub_ps(_mm256_loadu_ps(neg_z ? on.hz : on.lz), voz), viz);
        const __m256 tz_f = _mm256_mul_ps(_mm256_sub_ps(_mm256_loadu_ps(neg_z ? on.lz : on.hz), voz), viz);

        const __m256 tmin = _mm256_max_ps(_mm256_max_ps(vzero, tx_n), _mm256_max_ps(ty_n, tz_n));
        const __m256 tmax = _mm256_min_ps(tx_f, _mm256_min_ps(ty_f, tz_f));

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
        const bool far_first = false;
        (void)far_first;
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

// Origin-Shared Multi-Ray Mask Traversal over 8-wide ONode + LeafOct:
// - Keeps all <= 32 upward rays of vertex O in a SINGLE BVH traversal (visits upper nodes ONCE!)
// - 1-instruction `dhy >= -2e-4` pre-cull kills all ONode children below orig.y before any slab test
// - Branchless 8-rays-vs-1-child AVX2 slab test when active rays >= 4
// - Certified float32 interior hits in LeafOct eliminate ~95% of CompactTri loads & double MT calls
inline void solid_hit_packet_avx2(
    const SkyBvhView& view,
    Vec3 orig,
    __m256 vox,
    __m256 voy,
    __m256 voz,
    __m256 vo_l1,
    bool orig_ok_f32,
    double t_min,
    const Vec3* r_dir,
    const float* r_dx,
    const float* r_dy,
    const float* r_dz,
    const float* r_ix,
    const float* r_iy,
    const float* r_iz,
    const int32_t* r_orig,
    double* r_tf_lo,
    double* r_tf_hi,
    double* r_tb_lo,
    double* r_tb_hi,
    uint32_t& alive,
    int32_t* last_front,
    int32_t* last_back
) {
    if (view.root == CHILD_EMPTY || !alive) return;

    if ((alive & (alive - 1u)) == 0u) {
        unsigned long k = 0;
        _BitScanForward(&k, alive);
        const int32_t ro = r_orig[k];
        if (solid_hit_one_from_avx2(
                view, view.root, orig, r_dir[k],
                r_dx[k], r_dy[k], r_dz[k], r_ix[k], r_iy[k], r_iz[k],
                vox, voy, voz, vo_l1, orig_ok_f32, t_min,
                r_tf_lo[k], r_tf_hi[k], r_tb_lo[k], r_tb_hi[k], last_front[ro], last_back[ro]
            )) {
            alive = 0u;
        }
        return;
    }

    const ONode* odata = view.onodes;
    const LeafSpan* ldata = view.leaves;
    const LeafOct* octdata = view.octs;
    const CompactTri* tdata = view.tris;

    const __m256 vzero = _mm256_setzero_ps();
    const __m256 v2e4 = _mm256_set1_ps(2e-4f);
    const __m256 vabs = _mm256_set1_ps(1e-4f);
    const __m256 vneg_pad = _mm256_set1_ps(-2e-4f);
    const __m256 vsign = _mm256_set1_ps(-0.0f);
    const __m256 v1e11 = _mm256_set1_ps(1e-11f);
    const __m256 vtmin_f = _mm256_set1_ps(1e-6f);

    struct StackItem {
        int32_t node;
        uint32_t mask;
    };
    constexpr int OCT_STACK_CAP = 512;
    static_assert(OCT_STACK_CAP >= 1 + 7 * 56, "ONode stack must cover binary depth 56 worst case");
    StackItem stack[OCT_STACK_CAP];
    int sp = 0;
    stack[sp++] = {view.root, alive};

    while (sp > 0 && alive) {
        const StackItem item = stack[--sp];
        uint32_t mask = item.mask & alive;
        if (!mask) continue;

        if ((mask & (mask - 1u)) == 0u) {
            unsigned long k = 0;
            _BitScanForward(&k, mask);
            const int32_t ro = r_orig[k];
            if (solid_hit_one_from_avx2(
                    view, item.node, orig, r_dir[k],
                    r_dx[k], r_dy[k], r_dz[k], r_ix[k], r_iy[k], r_iz[k],
                    vox, voy, voz, vo_l1, orig_ok_f32, t_min,
                    r_tf_lo[k], r_tf_hi[k], r_tb_lo[k], r_tb_hi[k], last_front[ro], last_back[ro]
                )) {
                alive &= ~(1u << k);
            }
            continue;
        }

        const int32_t cur = item.node;
        if (cur < 0) {
            const LeafSpan& lf = ldata[~cur];
            if (orig_ok_f32 && lf.quad_idx >= 0) {
                const int32_t oct_idx = lf.quad_idx;
                const LeafOct& lo = octdata[oct_idx];
                const __m256 vnx = _mm256_loadu_ps(lo.nx);
                const __m256 vny = _mm256_loadu_ps(lo.ny);
                const __m256 vnz = _mm256_loadu_ps(lo.nz);
                const __m256 det_tol = _mm256_loadu_ps(lo.det_tol);
                const __m256 valid = _mm256_cmp_ps(det_tol, vzero, _CMP_GT_OQ);
                const __m256 on_dot_m_d = _mm256_sub_ps(
                    _mm256_add_ps(_mm256_add_ps(_mm256_mul_ps(vox, vnx), _mm256_mul_ps(voy, vny)), _mm256_mul_ps(voz, vnz)),
                    _mm256_loadu_ps(lo.d_plane)
                );
                const __m256 oa_l1 = _mm256_add_ps(vo_l1, _mm256_set1_ps(lo.leaf_a_l1));
                const __m256 pos_upper = _mm256_add_ps(oa_l1, oa_l1);
                const __m256 t_tol = _mm256_add_ps(_mm256_mul_ps(pos_upper, det_tol), v1e11);
                const __m256 neg_t_tol = _mm256_sub_ps(vzero, t_tol);

                bool have_uvec = false;
                bool have_vvec = false;
                bool have_ttol = false;
                __m256 tvx = vzero, tvy = vzero, tvz = vzero;
                __m256 ux = vzero, uy = vzero, uz = vzero;
                __m256 vx = vzero, vy = vzero, vz = vzero;
                __m256 uv_tol = vzero, neg_uv_tol = vzero, uv_tol2 = vzero;
                __m256 uv_tol_c = vzero, uv_tol2_c = vzero, det_tol_c = vzero, t_tol_c = vzero;
                alignas(32) float t_tol_a[8];

                uint32_t rm = mask;
                while (rm) {
                    unsigned long k = 0;
                    _BitScanForward(&k, rm);
                    rm &= rm - 1u;
                    const __m256 vdx = _mm256_set1_ps(r_dx[k]);
                    const __m256 vdy = _mm256_set1_ps(r_dy[k]);
                    const __m256 vdz = _mm256_set1_ps(r_dz[k]);
                    const __m256 ndot = _mm256_add_ps(
                        _mm256_add_ps(_mm256_mul_ps(vdx, vnx), _mm256_mul_ps(vdy, vny)),
                        _mm256_mul_ps(vdz, vnz)
                    );
                    const __m256 det = _mm256_sub_ps(vzero, ndot);
                    const __m256 abs_det = _mm256_andnot_ps(vsign, det);
                    uint32_t exact_m = static_cast<uint32_t>(
                        _mm256_movemask_ps(_mm256_and_ps(valid, _mm256_cmp_ps(abs_det, det_tol, _CMP_LE_OQ)))
                    );
                    uint32_t cert_m = 0u;
                    __m256 dist = vzero;

                    __m256 m = _mm256_and_ps(valid, _mm256_cmp_ps(abs_det, det_tol, _CMP_GT_OQ));
                    if (_mm256_movemask_ps(m)) {
                        const __m256 det_sign = _mm256_and_ps(det, vsign);
                        dist = _mm256_xor_ps(on_dot_m_d, det_sign);
                        m = _mm256_and_ps(m, _mm256_cmp_ps(dist, neg_t_tol, _CMP_GE_OQ));
                        const double cur_tf = r_tf_hi[k];
                        if (cur_tf < 1e4) {
                            const __m256 vf = _mm256_set1_ps(static_cast<float>(cur_tf));
                            const __m256 f_lim = _mm256_add_ps(_mm256_mul_ps(vf, _mm256_add_ps(abs_det, det_tol)), t_tol);
                            const __m256 is_front_m = _mm256_cmp_ps(det, vzero, _CMP_GT_OQ);
                            m = _mm256_and_ps(m, _mm256_or_ps(_mm256_andnot_ps(is_front_m, m), _mm256_cmp_ps(dist, f_lim, _CMP_LE_OQ)));
                        }
                        const double cur_tb = r_tb_lo[k];
                        if (cur_tb > 0.0 && cur_tb < 1e4) {
                            const __m256 vb = _mm256_set1_ps(static_cast<float>(cur_tb));
                            const __m256 b_lim = _mm256_sub_ps(_mm256_mul_ps(vb, _mm256_sub_ps(abs_det, det_tol)), t_tol);
                            const __m256 is_back_m = _mm256_cmp_ps(det, vzero, _CMP_LT_OQ);
                            m = _mm256_and_ps(m, _mm256_or_ps(_mm256_andnot_ps(is_back_m, m), _mm256_cmp_ps(dist, b_lim, _CMP_GE_OQ)));
                        }
                        uint32_t pm = static_cast<uint32_t>(_mm256_movemask_ps(m));
                        if (pm) {
                            if (!have_uvec) {
                                tvx = _mm256_sub_ps(vox, _mm256_loadu_ps(lo.ax));
                                tvy = _mm256_sub_ps(voy, _mm256_loadu_ps(lo.ay));
                                tvz = _mm256_sub_ps(voz, _mm256_loadu_ps(lo.az));
                                const __m256 e2x = _mm256_loadu_ps(lo.e2x);
                                const __m256 e2y = _mm256_loadu_ps(lo.e2y);
                                const __m256 e2z = _mm256_loadu_ps(lo.e2z);
                                ux = _mm256_sub_ps(_mm256_mul_ps(e2y, tvz), _mm256_mul_ps(e2z, tvy));
                                uy = _mm256_sub_ps(_mm256_mul_ps(e2z, tvx), _mm256_mul_ps(e2x, tvz));
                                uz = _mm256_sub_ps(_mm256_mul_ps(e2x, tvy), _mm256_mul_ps(e2y, tvx));
                                uv_tol = _mm256_add_ps(_mm256_add_ps(_mm256_mul_ps(pos_upper, _mm256_loadu_ps(lo.uv_scale)), det_tol), v1e11);
                                neg_uv_tol = _mm256_sub_ps(vzero, uv_tol);
                                uv_tol2 = _mm256_add_ps(uv_tol, uv_tol);
                                const __m256 v125 = _mm256_set1_ps(1.25f);
                                uv_tol_c = _mm256_mul_ps(uv_tol, v125);
                                uv_tol2_c = _mm256_add_ps(uv_tol_c, uv_tol_c);
                                det_tol_c = _mm256_mul_ps(det_tol, v125);
                                t_tol_c = _mm256_mul_ps(t_tol, v125);
                                have_uvec = true;
                            }
                            const __m256 u = _mm256_xor_ps(
                                _mm256_add_ps(_mm256_add_ps(_mm256_mul_ps(vdx, ux), _mm256_mul_ps(vdy, uy)), _mm256_mul_ps(vdz, uz)),
                                det_sign
                            );
                            const __m256 mu = _mm256_and_ps(
                                _mm256_cmp_ps(u, neg_uv_tol, _CMP_GE_OQ),
                                _mm256_cmp_ps(u, _mm256_add_ps(abs_det, uv_tol), _CMP_LE_OQ)
                            );
                            uint32_t tm = static_cast<uint32_t>(_mm256_movemask_ps(mu)) & pm;
                            if (tm) {
                                if (!have_vvec) {
                                    const __m256 e1x = _mm256_loadu_ps(lo.e1x);
                                    const __m256 e1y = _mm256_loadu_ps(lo.e1y);
                                    const __m256 e1z = _mm256_loadu_ps(lo.e1z);
                                    vx = _mm256_sub_ps(_mm256_mul_ps(tvy, e1z), _mm256_mul_ps(tvz, e1y));
                                    vy = _mm256_sub_ps(_mm256_mul_ps(tvz, e1x), _mm256_mul_ps(tvx, e1z));
                                    vz = _mm256_sub_ps(_mm256_mul_ps(tvx, e1y), _mm256_mul_ps(tvy, e1x));
                                    have_vvec = true;
                                }
                                const __m256 v = _mm256_xor_ps(
                                    _mm256_add_ps(_mm256_add_ps(_mm256_mul_ps(vdx, vx), _mm256_mul_ps(vdy, vy)), _mm256_mul_ps(vdz, vz)),
                                    det_sign
                                );
                                const __m256 uv_sum = _mm256_add_ps(u, v);
                                const __m256 mv = _mm256_and_ps(
                                    _mm256_cmp_ps(v, neg_uv_tol, _CMP_GE_OQ),
                                    _mm256_cmp_ps(uv_sum, _mm256_add_ps(abs_det, uv_tol2), _CMP_LE_OQ)
                                );
                                tm &= static_cast<uint32_t>(_mm256_movemask_ps(mv));
                                if (tm) {
                                    const __m256 tmin_req = _mm256_add_ps(_mm256_mul_ps(vtmin_f, _mm256_add_ps(abs_det, det_tol_c)), t_tol_c);
                                    const __m256 mc = _mm256_and_ps(
                                        _mm256_and_ps(_mm256_cmp_ps(abs_det, det_tol_c, _CMP_GT_OQ), _mm256_cmp_ps(dist, tmin_req, _CMP_GT_OQ)),
                                        _mm256_and_ps(
                                            _mm256_and_ps(_mm256_cmp_ps(u, uv_tol_c, _CMP_GT_OQ), _mm256_cmp_ps(v, uv_tol_c, _CMP_GT_OQ)),
                                            _mm256_cmp_ps(uv_sum, _mm256_sub_ps(abs_det, uv_tol2_c), _CMP_LT_OQ)
                                        )
                                    );
                                    cert_m = tm & static_cast<uint32_t>(_mm256_movemask_ps(mc));
                                    exact_m |= (tm & ~cert_m);
                                }
                            }
                        }
                    }
                    if (!cert_m && !exact_m) continue;
                    const int32_t ro = r_orig[k];
                    bool killed = false;
                    if (cert_m) {
                        if (!have_ttol) {
                            _mm256_store_ps(t_tol_a, t_tol);
                            have_ttol = true;
                        }
                        alignas(32) float dist_a[8], abs_det_a[8], det_a[8];
                        _mm256_store_ps(dist_a, dist);
                        _mm256_store_ps(abs_det_a, abs_det);
                        _mm256_store_ps(det_a, det);
                        while (cert_m) {
                            unsigned long c = 0;
                            _BitScanForward(&c, cert_m);
                            cert_m &= cert_m - 1u;
                            const double df = static_cast<double>(dist_a[c]);
                            const double adf = static_cast<double>(abs_det_a[c]);
                            const double dtf = static_cast<double>(lo.det_tol[c]);
                            const double ttf = static_cast<double>(t_tol_a[c]);
                            const double t_lo = ((df - ttf) / (adf + dtf)) * (1.0 - 1e-5);
                            const double t_hi = ((df + ttf) / (adf - dtf)) * (1.0 + 1e-5);
                            if (det_a[c] > 0.0f) {
                                if (t_lo < r_tf_lo[k]) r_tf_lo[k] = t_lo;
                                if (t_hi < r_tf_hi[k]) {
                                    r_tf_hi[k] = t_hi;
                                    last_front[ro] = oct_idx;
                                    if (r_tf_hi[k] < r_tb_lo[k]) {
                                        alive &= ~(1u << k);
                                        killed = true;
                                        break;
                                    }
                                }
                            } else {
                                if (t_hi > r_tb_hi[k]) r_tb_hi[k] = t_hi;
                                if (t_lo > r_tb_lo[k]) {
                                    r_tb_lo[k] = t_lo;
                                    last_back[ro] = oct_idx;
                                    if (r_tf_hi[k] < r_tb_lo[k]) {
                                        alive &= ~(1u << k);
                                        killed = true;
                                        break;
                                    }
                                }
                            }
                        }
                    }
                    if (killed) continue;
                    while (exact_m) {
                        unsigned long c = 0;
                        _BitScanForward(&c, exact_m);
                        exact_m &= exact_m - 1u;
                        const int32_t ti = lo.start + static_cast<int32_t>(c);
                        double d = 0.0;
                        bool is_front = false;
                        if (hit_tri_signed(tdata[ti], orig, r_dir[k], t_min, d, is_front)) {
                            if (is_front) {
                                if (d < r_tf_lo[k]) r_tf_lo[k] = d;
                                if (d < r_tf_hi[k]) {
                                    r_tf_hi[k] = d;
                                    last_front[ro] = oct_idx;
                                    if (r_tf_hi[k] < r_tb_lo[k]) {
                                        alive &= ~(1u << k);
                                        break;
                                    }
                                }
                            } else {
                                if (d > r_tb_hi[k]) r_tb_hi[k] = d;
                                if (d > r_tb_lo[k]) {
                                    r_tb_lo[k] = d;
                                    last_back[ro] = oct_idx;
                                    if (r_tf_hi[k] < r_tb_lo[k]) {
                                        alive &= ~(1u << k);
                                        break;
                                    }
                                }
                            }
                        }
                    }
                }
                continue;
            }
            const int32_t end = lf.start + lf.count;
            uint32_t rm = mask;
            while (rm) {
                unsigned long k = 0;
                _BitScanForward(&k, rm);
                rm &= rm - 1u;
                for (int32_t i = lf.start; i < end; ++i) {
                    double d = 0.0;
                    bool is_front = false;
                    if (hit_tri_signed(tdata[i], orig, r_dir[k], t_min, d, is_front)) {
                        if (is_front) {
                            if (d < r_tf_lo[k]) r_tf_lo[k] = d;
                            if (d < r_tf_hi[k]) {
                                r_tf_hi[k] = d;
                                if (r_tf_hi[k] < r_tb_lo[k]) {
                                    alive &= ~(1u << k);
                                    break;
                                }
                            }
                        } else {
                            if (d > r_tb_hi[k]) r_tb_hi[k] = d;
                            if (d > r_tb_lo[k]) {
                                r_tb_lo[k] = d;
                                if (r_tf_hi[k] < r_tb_lo[k]) {
                                    alive &= ~(1u << k);
                                    break;
                                }
                            }
                        }
                    }
                }
            }
            continue;
        }

        // Internal ONode: shift child AABBs by origin O ONCE, then 1-instruction dy>0 pre-cull!
        const ONode& on = odata[cur];
        const __m256 dhy = _mm256_sub_ps(_mm256_loadu_ps(on.hy), voy);
        const uint32_t y_vmask =
            static_cast<uint32_t>(_mm256_movemask_ps(_mm256_cmp_ps(dhy, vneg_pad, _CMP_GE_OQ))) &
            static_cast<uint32_t>(on.valid_mask);
        if (!y_vmask) continue;

        const __m256 dlx = _mm256_sub_ps(_mm256_loadu_ps(on.lx), vox);
        const __m256 dhx = _mm256_sub_ps(_mm256_loadu_ps(on.hx), vox);
        const __m256 dly = _mm256_sub_ps(_mm256_loadu_ps(on.ly), voy);
        const __m256 dlz = _mm256_sub_ps(_mm256_loadu_ps(on.lz), voz);
        const __m256 dhz = _mm256_sub_ps(_mm256_loadu_ps(on.hz), voz);

        uint32_t child_masks[8] = {0, 0, 0, 0, 0, 0, 0, 0};
        uint32_t any_child = 0u;
        const int n_active = static_cast<int>(__popcnt(mask));
        int active_g[4];
        int ng = 0;
        if (n_active >= 4) {
            if (mask & 0x000000FFu) active_g[ng++] = 0;
            if (mask & 0x0000FF00u) active_g[ng++] = 1;
            if (mask & 0x00FF0000u) active_g[ng++] = 2;
            if (mask & 0xFF000000u) active_g[ng++] = 3;
        }
        const int n_cand = static_cast<int>(__popcnt(y_vmask));
        if (n_active >= 4 && ng * n_cand <= n_active * 2) {
            alignas(32) float dlx_a[8], dhx_a[8], dly_a[8], dhy_a[8], dlz_a[8], dhz_a[8];
            _mm256_store_ps(dlx_a, dlx);
            _mm256_store_ps(dhx_a, dhx);
            _mm256_store_ps(dly_a, dly);
            _mm256_store_ps(dhy_a, dhy);
            _mm256_store_ps(dlz_a, dlz);
            _mm256_store_ps(dhz_a, dhz);
            uint32_t ym = y_vmask;
            while (ym) {
                unsigned long c = 0;
                _BitScanForward(&c, ym);
                ym &= ym - 1u;
                const __m256 clx = _mm256_set1_ps(dlx_a[c]);
                const __m256 chx = _mm256_set1_ps(dhx_a[c]);
                const __m256 cly = _mm256_set1_ps(dly_a[c]);
                const __m256 chy = _mm256_set1_ps(dhy_a[c]);
                const __m256 clz = _mm256_set1_ps(dlz_a[c]);
                const __m256 chz = _mm256_set1_ps(dhz_a[c]);
                uint32_t cm = 0u;
                for (int gi = 0; gi < ng; ++gi) {
                    const int off = active_g[gi] * 8;
                    const __m256 vix = _mm256_loadu_ps(r_ix + off);
                    const __m256 viy = _mm256_loadu_ps(r_iy + off);
                    const __m256 viz = _mm256_loadu_ps(r_iz + off);
                    const __m256 tx0 = _mm256_mul_ps(clx, vix);
                    const __m256 tx1 = _mm256_mul_ps(chx, vix);
                    __m256 tmin = _mm256_max_ps(vzero, _mm256_min_ps(tx0, tx1));
                    __m256 tmax = _mm256_max_ps(tx0, tx1);
                    // dy > 0 always -> ty_n = cly * viy, ty_f = chy * viy (no min/max!)
                    tmin = _mm256_max_ps(tmin, _mm256_mul_ps(cly, viy));
                    tmax = _mm256_min_ps(tmax, _mm256_mul_ps(chy, viy));
                    const __m256 tz0 = _mm256_mul_ps(clz, viz);
                    const __m256 tz1 = _mm256_mul_ps(chz, viz);
                    tmin = _mm256_max_ps(tmin, _mm256_min_ps(tz0, tz1));
                    tmax = _mm256_min_ps(tmax, _mm256_max_ps(tz0, tz1));
                    const __m256 tmax_abs = _mm256_andnot_ps(vsign, tmax);
                    const __m256 tmax_pad = _mm256_add_ps(_mm256_add_ps(tmax, _mm256_mul_ps(tmax_abs, v2e4)), vabs);
                    const uint32_t mm = static_cast<uint32_t>(_mm256_movemask_ps(_mm256_cmp_ps(tmax_pad, tmin, _CMP_GE_OQ)));
                    cm |= (mm << off);
                }
                cm &= mask;
                if (cm) {
                    child_masks[c] = cm;
                    any_child |= (1u << c);
                }
            }
        } else {
            uint32_t rm = mask;
            while (rm) {
                unsigned long k = 0;
                _BitScanForward(&k, rm);
                rm &= rm - 1u;
                const __m256 vix = _mm256_set1_ps(r_ix[k]);
                const __m256 viy = _mm256_set1_ps(r_iy[k]);
                const __m256 viz = _mm256_set1_ps(r_iz[k]);
                const __m256 tx0 = _mm256_mul_ps(dlx, vix);
                const __m256 tx1 = _mm256_mul_ps(dhx, vix);
                __m256 tmin = _mm256_max_ps(vzero, _mm256_min_ps(tx0, tx1));
                __m256 tmax = _mm256_max_ps(tx0, tx1);
                tmin = _mm256_max_ps(tmin, _mm256_mul_ps(dly, viy));
                tmax = _mm256_min_ps(tmax, _mm256_mul_ps(dhy, viy));
                const __m256 tz0 = _mm256_mul_ps(dlz, viz);
                const __m256 tz1 = _mm256_mul_ps(dhz, viz);
                tmin = _mm256_max_ps(tmin, _mm256_min_ps(tz0, tz1));
                tmax = _mm256_min_ps(tmax, _mm256_max_ps(tz0, tz1));
                const __m256 tmax_abs = _mm256_andnot_ps(vsign, tmax);
                const __m256 tmax_pad = _mm256_add_ps(_mm256_add_ps(tmax, _mm256_mul_ps(tmax_abs, v2e4)), vabs);
                uint32_t cm = static_cast<uint32_t>(_mm256_movemask_ps(_mm256_cmp_ps(tmax_pad, tmin, _CMP_GE_OQ))) & y_vmask;
                any_child |= cm;
                const uint32_t bit = 1u << k;
                while (cm) {
                    unsigned long c = 0;
                    _BitScanForward(&c, cm);
                    cm &= cm - 1u;
                    child_masks[c] |= bit;
                }
            }
        }
        if (!any_child) continue;

        // Order hit children nearest-first from origin O (front+back of thin panels live adjacent!).
        const __m256 cx = _mm256_add_ps(dlx, dhx);
        const __m256 cy = _mm256_add_ps(dly, dhy);
        const __m256 cz = _mm256_add_ps(dlz, dhz);
        alignas(32) float cdist2[8];
        _mm256_store_ps(cdist2, _mm256_add_ps(_mm256_add_ps(_mm256_mul_ps(cx, cx), _mm256_mul_ps(cy, cy)), _mm256_mul_ps(cz, cz)));

        int32_t hch[8];
        uint32_t hm[8];
        float hd[8];
        int nh = 0;
        while (any_child) {
            unsigned long c = 0;
            _BitScanForward(&c, any_child);
            any_child &= any_child - 1u;
            const float dc = cdist2[c];
            const int32_t ch = on.child[c];
            const uint32_t cm = child_masks[c];
            int j = nh++;
            while (j > 0 && hd[j - 1] < dc) {
                hd[j] = hd[j - 1];
                hch[j] = hch[j - 1];
                hm[j] = hm[j - 1];
                --j;
            }
            hd[j] = dc;
            hch[j] = ch;
            hm[j] = cm;
        }
        for (int i = 0; i < nh; ++i) {
            stack[sp++] = {hch[i], hm[i]};
        }
    }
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
    float f_tmin_cert,
    float f_tmax_cert,
    bool two_sided,
    bool compensated_dot,
    bool inclusive_max,
    int32_t& last_hit
) {
    const __m256 vzero = _mm256_setzero_ps();
    const __m256 vnx = _mm256_loadu_ps(lo.nx);
    const __m256 vny = _mm256_loadu_ps(lo.ny);
    const __m256 vnz = _mm256_loadu_ps(lo.nz);
    const __m256 ndot = _mm256_add_ps(
        _mm256_add_ps(_mm256_mul_ps(vdx, vnx), _mm256_mul_ps(vdy, vny)),
        _mm256_mul_ps(vdz, vnz)
    );
    const __m256 det = _mm256_sub_ps(vzero, ndot);
    const __m256 abs_det = _mm256_andnot_ps(vsign, det);
    const __m256 det_tol = _mm256_loadu_ps(lo.det_tol);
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
        const __m256 dist = _mm256_xor_ps(_mm256_sub_ps(on_dot, _mm256_loadu_ps(lo.d_plane)), det_sign);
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
            const __m256 tvx = _mm256_sub_ps(vox, _mm256_loadu_ps(lo.ax));
            const __m256 tvy = _mm256_sub_ps(voy, _mm256_loadu_ps(lo.ay));
            const __m256 tvz = _mm256_sub_ps(voz, _mm256_loadu_ps(lo.az));
            const __m256 e2x = _mm256_loadu_ps(lo.e2x);
            const __m256 e2y = _mm256_loadu_ps(lo.e2y);
            const __m256 e2z = _mm256_loadu_ps(lo.e2z);
            const __m256 px = _mm256_sub_ps(_mm256_mul_ps(vdy, e2z), _mm256_mul_ps(vdz, e2y));
            const __m256 py = _mm256_sub_ps(_mm256_mul_ps(vdz, e2x), _mm256_mul_ps(vdx, e2z));
            const __m256 pz = _mm256_sub_ps(_mm256_mul_ps(vdx, e2y), _mm256_mul_ps(vdy, e2x));
            const __m256 u = _mm256_xor_ps(
                _mm256_add_ps(_mm256_add_ps(_mm256_mul_ps(tvx, px), _mm256_mul_ps(tvy, py)), _mm256_mul_ps(tvz, pz)),
                det_sign
            );
            const __m256 uv_tol = _mm256_add_ps(_mm256_add_ps(_mm256_mul_ps(pos_upper, _mm256_loadu_ps(lo.uv_scale)), det_tol), v1e11);
            m = _mm256_and_ps(m, _mm256_cmp_ps(u, _mm256_sub_ps(vzero, uv_tol), _CMP_GE_OQ));
            m = _mm256_and_ps(m, _mm256_cmp_ps(u, _mm256_add_ps(abs_det, uv_tol), _CMP_LE_OQ));
            if (_mm256_movemask_ps(m)) {
                const __m256 e1x = _mm256_loadu_ps(lo.e1x);
                const __m256 e1y = _mm256_loadu_ps(lo.e1y);
                const __m256 e1z = _mm256_loadu_ps(lo.e1z);
                const __m256 qx = _mm256_sub_ps(_mm256_mul_ps(tvy, e1z), _mm256_mul_ps(tvz, e1y));
                const __m256 qy = _mm256_sub_ps(_mm256_mul_ps(tvz, e1x), _mm256_mul_ps(tvx, e1z));
                const __m256 qz = _mm256_sub_ps(_mm256_mul_ps(tvx, e1y), _mm256_mul_ps(tvy, e1x));
                const __m256 v = _mm256_xor_ps(
                    _mm256_add_ps(_mm256_add_ps(_mm256_mul_ps(vdx, qx), _mm256_mul_ps(vdy, qy)), _mm256_mul_ps(vdz, qz)),
                    det_sign
                );
                const __m256 uv_sum = _mm256_add_ps(u, v);
                m = _mm256_and_ps(m, _mm256_cmp_ps(v, _mm256_sub_ps(vzero, uv_tol), _CMP_GE_OQ));
                m = _mm256_and_ps(m, _mm256_cmp_ps(uv_sum, _mm256_add_ps(abs_det, _mm256_add_ps(uv_tol, uv_tol)), _CMP_LE_OQ));
                if constexpr (!TRANSFORMED) {
                    if (_mm256_movemask_ps(m)) {
                        const __m256 v125 = _mm256_set1_ps(1.25f);
                        const __m256 dt_c = _mm256_mul_ps(det_tol, v125);
                        const __m256 tt_c = _mm256_mul_ps(t_tol, v125);
                        const __m256 uvt_c = _mm256_mul_ps(uv_tol, v125);
                        const __m256 uvt2_c = _mm256_add_ps(uvt_c, uvt_c);
                        const __m256 det_for_tmin = (f_tmin_cert >= 0.0f)
                            ? _mm256_add_ps(abs_det, dt_c)
                            : _mm256_sub_ps(abs_det, dt_c);
                        const __m256 tmin_c = _mm256_add_ps(_mm256_mul_ps(_mm256_set1_ps(f_tmin_cert), det_for_tmin), tt_c);
                        __m256 mc = _mm256_and_ps(
                            m,
                            _mm256_and_ps(
                                _mm256_and_ps(
                                    two_sided ? _mm256_cmp_ps(abs_det, dt_c, _CMP_GT_OQ) : _mm256_cmp_ps(det, dt_c, _CMP_GT_OQ),
                                    _mm256_cmp_ps(dist, tmin_c, _CMP_GT_OQ)
                                ),
                                _mm256_and_ps(
                                    _mm256_and_ps(_mm256_cmp_ps(u, uvt_c, _CMP_GT_OQ), _mm256_cmp_ps(v, uvt_c, _CMP_GT_OQ)),
                                    _mm256_cmp_ps(uv_sum, _mm256_sub_ps(abs_det, uvt2_c), _CMP_LT_OQ)
                                )
                            )
                        );
                        if (has_tmax) {
                            const __m256 det_for_tmax = (f_tmax_cert >= 0.0f)
                                ? _mm256_sub_ps(abs_det, dt_c)
                                : _mm256_add_ps(abs_det, dt_c);
                            const __m256 tmax_c = _mm256_sub_ps(_mm256_mul_ps(_mm256_set1_ps(f_tmax_cert), det_for_tmax), tt_c);
                            mc = _mm256_and_ps(mc, _mm256_cmp_ps(dist, tmax_c, _CMP_LT_OQ));
                        }
                        const uint32_t cm = static_cast<uint32_t>(_mm256_movemask_ps(mc));
                        if (cm) {
                            unsigned long ck = 0;
                            _BitScanForward(&ck, cm);
                            last_hit = lo.start + static_cast<int32_t>(ck);
                            return true;
                        }
                    }
                }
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
    float f_tmin_cert,
    float f_tmax_cert,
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
    const float f_tmin_slab = (t_min < 0.0)
        ? (std::isfinite(f_tmin) ? (f_tmin - std::fabs(f_tmin) * 2e-4f - 1e-4f) : -1e38f)
        : 0.0f;
    const __m256 vtmin_slab = _mm256_set1_ps(f_tmin_slab);
    const __m256 v2e4 = _mm256_set1_ps(2e-4f);
    const __m256 vabs = _mm256_set1_ps(1e-4f);
    const __m256 vsign = _mm256_set1_ps(-0.0f);
    const __m256 vtmax = _mm256_set1_ps(f_tmax);

    constexpr int OCT_STACK_CAP = 512;
    static_assert(OCT_STACK_CAP >= 1 + 7 * 56, "ONode stack must cover binary depth 56 worst case");
    int32_t stack[OCT_STACK_CAP];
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
                        f_tmin_cert,
                        f_tmax_cert,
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
        const __m256 tx0 = _mm256_mul_ps(_mm256_sub_ps(_mm256_loadu_ps(on.lx), vox), vix);
        const __m256 tx1 = _mm256_mul_ps(_mm256_sub_ps(_mm256_loadu_ps(on.hx), vox), vix);
        __m256 tmin = _mm256_max_ps(vtmin_slab, _mm256_min_ps(tx0, tx1));
        __m256 tmax = _mm256_max_ps(tx0, tx1);

        const __m256 ty0 = _mm256_mul_ps(_mm256_sub_ps(_mm256_loadu_ps(on.ly), voy), viy);
        const __m256 ty1 = _mm256_mul_ps(_mm256_sub_ps(_mm256_loadu_ps(on.hy), voy), viy);
        tmin = _mm256_max_ps(tmin, _mm256_min_ps(ty0, ty1));
        tmax = _mm256_min_ps(tmax, _mm256_max_ps(ty0, ty1));

        const __m256 tz0 = _mm256_mul_ps(_mm256_sub_ps(_mm256_loadu_ps(on.lz), voz), viz);
        const __m256 tz1 = _mm256_mul_ps(_mm256_sub_ps(_mm256_loadu_ps(on.hz), voz), viz);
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

int32_t query_range_avx2(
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
    const CompactTri* tdata = view.tris;

    int32_t order_stack[256];
    int32_t lf_stack[256];
    int32_t lb_stack[256];
    size_t ray_bytes = 0;
    if (n_rays > 256 && !dsff_mul_size(static_cast<uint64_t>(n_rays), sizeof(int32_t), ray_bytes)) {
        return -1;
    }
    int32_t* ray_order = n_rays <= 256 ? order_stack : static_cast<int32_t*>(std::malloc(ray_bytes));
    int32_t* last_front = n_rays <= 256 ? lf_stack : static_cast<int32_t*>(std::malloc(ray_bytes));
    int32_t* last_back = n_rays <= 256 ? lb_stack : static_cast<int32_t*>(std::malloc(ray_bytes));
    if (!ray_order || !last_front || !last_back) {
        if (ray_order != order_stack) std::free(ray_order);
        if (last_front != lf_stack) std::free(last_front);
        if (last_back != lb_stack) std::free(last_back);
        return -1;
    }
    build_coherent_ray_order(hemi, n_rays, ray_order);
    for (int32_t r = 0; r < n_rays; ++r) {
        last_front[r] = -1;
        last_back[r] = -1;
    }

    Vec3 r_dir[32];
    alignas(32) float r_dx[32], r_dy[32], r_dz[32];
    alignas(32) float r_ix[32], r_iy[32], r_iz[32];
    int32_t r_orig[32];
    double r_tf_lo[32], r_tf_hi[32], r_tb_lo[32], r_tb_hi[32];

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

        double tx, ty, tz, btx, bty, btz;
        build_tangent_basis(nx, ny, nz, tx, ty, tz, btx, bty, btz);

        int32_t open_sky = 0;
        int32_t na = 0;

        auto flush_packet = [&]() {
            if (na == 0) return;
            const int32_t pad_end = (na + 7) & ~7;
            for (int32_t p = na; p < pad_end; ++p) {
                r_ix[p] = 1.0f;
                r_iy[p] = 1.0f;
                r_iz[p] = 1.0f;
            }
            uint32_t alive = (na == 32) ? 0xFFFFFFFFu : ((1u << na) - 1u);
            solid_hit_packet_avx2(
                view, orig, vox, voy, voz, vo_l1, orig_ok_f32, T_MIN,
                r_dir, r_dx, r_dy, r_dz, r_ix, r_iy, r_iz, r_orig,
                r_tf_lo, r_tf_hi, r_tb_lo, r_tb_hi, alive, last_front, last_back
            );
            uint32_t chk = alive;
            while (chk) {
                unsigned long k = 0;
                _BitScanForward(&k, chk);
                chk &= chk - 1u;
                if (r_tf_lo[k] < r_tb_hi[k]) {
                    double mtf = inf_d, mtb = -1.0;
                    if (solid_hit_one_exact_avx2(
                            view, orig, r_dir[k], r_dx[k], r_dy[k], r_dz[k],
                            r_ix[k], r_iy[k], r_iz[k], vox, voy, voz, vo_l1,
                            orig_ok_f32, T_MIN, mtf, mtb
                        )) {
                        alive &= ~(1u << k);
                    }
                }
            }
            open_sky += static_cast<int32_t>(__popcnt(alive));
            na = 0;
        };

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

            double tf_lo_i = inf_d, tf_hi_i = inf_d;
            double tb_lo_i = -1.0, tb_hi_i = -1.0;
            const float fdx = static_cast<float>(dir.x);
            const float fdy = static_cast<float>(dir.y);
            const float fdz = static_cast<float>(dir.z);
            const int32_t lf = last_front[r];
            const int32_t lb = last_back[r];
            if (orig_ok_f32 && lf >= 0 && lb >= 0) {
                const __m256 vdx = _mm256_set1_ps(fdx);
                const __m256 vdy = _mm256_set1_ps(fdy);
                const __m256 vdz = _mm256_set1_ps(fdz);
                const __m256 vsign = _mm256_set1_ps(-0.0f);
                int32_t dummy_f = lf, dummy_b = lb;
                if (hit_leaf_oct_cert_avx2(
                        view.octs[lf], lf, tdata, orig, dir,
                        vox, voy, voz, vdx, vdy, vdz, vo_l1, vsign,
                        T_MIN, tf_lo_i, tf_hi_i, tb_lo_i, tb_hi_i, dummy_f, dummy_b
                    )) {
                    continue;
                }
                if (tf_hi_i < inf_d) {
                    if (lb != lf) {
                        if (hit_leaf_oct_cert_avx2(
                                view.octs[lb], lb, tdata, orig, dir,
                                vox, voy, voz, vdx, vdy, vdz, vo_l1, vsign,
                                T_MIN, tf_lo_i, tf_hi_i, tb_lo_i, tb_hi_i, dummy_f, dummy_b
                            )) {
                            continue;
                        }
                        if (tb_lo_i < 0.0) last_back[r] = -1;
                    }
                } else {
                    last_front[r] = -1;
                }
            }

            r_dir[na] = dir;
            r_dx[na] = fdx;
            r_dy[na] = fdy;
            r_dz[na] = fdz;
            r_ix[na] = static_cast<float>(std::fabs(dir.x) > 1e-18 ? 1.0 / dir.x : (dir.x < 0.0 ? -1e18 : 1e18));
            r_iy[na] = static_cast<float>(std::fabs(dir.y) > 1e-18 ? 1.0 / dir.y : 1e18);
            r_iz[na] = static_cast<float>(std::fabs(dir.z) > 1e-18 ? 1.0 / dir.z : (dir.z < 0.0 ? -1e18 : 1e18));
            r_orig[na] = r;
            r_tf_lo[na] = tf_lo_i;
            r_tf_hi[na] = tf_hi_i;
            r_tb_lo[na] = tb_lo_i;
            r_tb_hi[na] = tb_hi_i;
            if (++na == 32) flush_packet();
        }
        flush_packet();
        sky_out[vi] = static_cast<double>(open_sky) * inv_rays;
    }

    if (ray_order != order_stack) std::free(ray_order);
    if (last_front != lf_stack) std::free(last_front);
    if (last_back != lb_stack) std::free(last_back);
    return 0;
}

int32_t query_range_union_avx2(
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
    int32_t order_stack[256];
    int32_t lf_b_stack[256], lb_b_stack[256];
    int32_t lf_e_stack[256], lb_e_stack[256];
    size_t ray_bytes = 0;
    if (n_rays > 256 && !dsff_mul_size(static_cast<uint64_t>(n_rays), sizeof(int32_t), ray_bytes)) {
        return -1;
    }
    int32_t* ray_order = n_rays <= 256 ? order_stack : static_cast<int32_t*>(std::malloc(ray_bytes));
    int32_t* lf_b = n_rays <= 256 ? lf_b_stack : static_cast<int32_t*>(std::malloc(ray_bytes));
    int32_t* lb_b = n_rays <= 256 ? lb_b_stack : static_cast<int32_t*>(std::malloc(ray_bytes));
    int32_t* lf_e = n_rays <= 256 ? lf_e_stack : static_cast<int32_t*>(std::malloc(ray_bytes));
    int32_t* lb_e = n_rays <= 256 ? lb_e_stack : static_cast<int32_t*>(std::malloc(ray_bytes));
    if (!ray_order || !lf_b || !lb_b || !lf_e || !lb_e) {
        if (ray_order != order_stack) std::free(ray_order);
        if (lf_b != lf_b_stack) std::free(lf_b);
        if (lb_b != lb_b_stack) std::free(lb_b);
        if (lf_e != lf_e_stack) std::free(lf_e);
        if (lb_e != lb_e_stack) std::free(lb_e);
        return -1;
    }
    build_coherent_ray_order(hemi, n_rays, ray_order);
    for (int32_t r = 0; r < n_rays; ++r) {
        lf_b[r] = -1; lb_b[r] = -1;
        lf_e[r] = -1; lb_e[r] = -1;
    }

    Vec3 r_dir[32];
    alignas(32) float r_dx[32], r_dy[32], r_dz[32];
    alignas(32) float r_ix[32], r_iy[32], r_iz[32];
    int32_t r_orig[32];
    double r_tf_lo[32], r_tf_hi[32], r_tb_lo[32], r_tb_hi[32];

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

        double tx, ty, tz, btx, bty, btz;
        build_tangent_basis(nx, ny, nz, tx, ty, tz, btx, bty, btz);

        int32_t open_sky = 0;
        int32_t na = 0;

        auto flush_union = [&]() {
            if (na == 0) return;
            const int32_t pad_end = (na + 7) & ~7;
            for (int32_t p = na; p < pad_end; ++p) {
                r_ix[p] = 1.0f;
                r_iy[p] = 1.0f;
                r_iz[p] = 1.0f;
            }
            uint32_t alive = (na == 32) ? 0xFFFFFFFFu : ((1u << na) - 1u);
            solid_hit_packet_avx2(
                extra_view, orig, vox, voy, voz, vo_l1, orig_ok_f32, T_MIN,
                r_dir, r_dx, r_dy, r_dz, r_ix, r_iy, r_iz, r_orig,
                r_tf_lo, r_tf_hi, r_tb_lo, r_tb_hi, alive, lf_e, lb_e
            );
            if (alive) {
                solid_hit_packet_avx2(
                    base_view, orig, vox, voy, voz, vo_l1, orig_ok_f32, T_MIN,
                    r_dir, r_dx, r_dy, r_dz, r_ix, r_iy, r_iz, r_orig,
                    r_tf_lo, r_tf_hi, r_tb_lo, r_tb_hi, alive, lf_b, lb_b
                );
            }
            uint32_t chk = alive;
            while (chk) {
                unsigned long k = 0;
                _BitScanForward(&k, chk);
                chk &= chk - 1u;
                if (r_tf_lo[k] < r_tb_hi[k]) {
                    double mtf = inf_d, mtb = -1.0;
                    bool blk = solid_hit_one_exact_avx2(
                        extra_view, orig, r_dir[k], r_dx[k], r_dy[k], r_dz[k],
                        r_ix[k], r_iy[k], r_iz[k], vox, voy, voz, vo_l1,
                        orig_ok_f32, T_MIN, mtf, mtb
                    );
                    if (!blk) {
                        blk = solid_hit_one_exact_avx2(
                            base_view, orig, r_dir[k], r_dx[k], r_dy[k], r_dz[k],
                            r_ix[k], r_iy[k], r_iz[k], vox, voy, voz, vo_l1,
                            orig_ok_f32, T_MIN, mtf, mtb
                        );
                    }
                    if (blk) alive &= ~(1u << k);
                }
            }
            open_sky += static_cast<int32_t>(__popcnt(alive));
            na = 0;
        };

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
            double tf_lo_i = inf_d, tf_hi_i = inf_d;
            double tb_lo_i = -1.0, tb_hi_i = -1.0;
            const float fdx = static_cast<float>(dir.x);
            const float fdy = static_cast<float>(dir.y);
            const float fdz = static_cast<float>(dir.z);
            const int32_t lfe = lf_e[r], lbe = lb_e[r];
            const int32_t lfb = lf_b[r], lbb = lb_b[r];
            if (orig_ok_f32 && ((lfe >= 0 && lbe >= 0) || (lfb >= 0 && lbb >= 0))) {
                const __m256 vdx = _mm256_set1_ps(fdx);
                const __m256 vdy = _mm256_set1_ps(fdy);
                const __m256 vdz = _mm256_set1_ps(fdz);
                const __m256 vsign = _mm256_set1_ps(-0.0f);
                if (lfe >= 0 && lbe >= 0) {
                    int32_t df = lfe, db = lbe;
                    if (hit_leaf_oct_cert_avx2(extra_view.octs[lfe], lfe, extra_view.tris, orig, dir,
                            vox, voy, voz, vdx, vdy, vdz, vo_l1, vsign,
                            T_MIN, tf_lo_i, tf_hi_i, tb_lo_i, tb_hi_i, df, db)) {
                        continue;
                    }
                    if (tf_hi_i < inf_d) {
                        if (lbe != lfe && hit_leaf_oct_cert_avx2(extra_view.octs[lbe], lbe, extra_view.tris, orig, dir,
                                vox, voy, voz, vdx, vdy, vdz, vo_l1, vsign,
                                T_MIN, tf_lo_i, tf_hi_i, tb_lo_i, tb_hi_i, df, db)) {
                            continue;
                        }
                        if (lbe != lfe && tb_lo_i < 0.0) lb_e[r] = -1;
                    } else {
                        lf_e[r] = -1;
                    }
                }
                if (lfb >= 0 && lbb >= 0) {
                    int32_t df = lfb, db = lbb;
                    const double prev_tf = tf_hi_i;
                    if (hit_leaf_oct_cert_avx2(base_view.octs[lfb], lfb, base_view.tris, orig, dir,
                            vox, voy, voz, vdx, vdy, vdz, vo_l1, vsign,
                            T_MIN, tf_lo_i, tf_hi_i, tb_lo_i, tb_hi_i, df, db)) {
                        continue;
                    }
                    if (tf_hi_i < prev_tf || tf_hi_i < inf_d) {
                        if (lbb != lfb && hit_leaf_oct_cert_avx2(base_view.octs[lbb], lbb, base_view.tris, orig, dir,
                                vox, voy, voz, vdx, vdy, vdz, vo_l1, vsign,
                                T_MIN, tf_lo_i, tf_hi_i, tb_lo_i, tb_hi_i, df, db)) {
                            continue;
                        }
                        if (lbb != lfb && tb_lo_i < 0.0) lb_b[r] = -1;
                    } else {
                        lf_b[r] = -1;
                    }
                }
            }
            r_dir[na] = dir;
            r_dx[na] = fdx;
            r_dy[na] = fdy;
            r_dz[na] = fdz;
            r_ix[na] = static_cast<float>(std::fabs(dir.x) > 1e-18 ? 1.0 / dir.x : (dir.x < 0.0 ? -1e18 : 1e18));
            r_iy[na] = static_cast<float>(std::fabs(dir.y) > 1e-18 ? 1.0 / dir.y : 1e18);
            r_iz[na] = static_cast<float>(std::fabs(dir.z) > 1e-18 ? 1.0 / dir.z : (dir.z < 0.0 ? -1e18 : 1e18));
            r_orig[na] = r;
            r_tf_lo[na] = tf_lo_i;
            r_tf_hi[na] = tf_hi_i;
            r_tb_lo[na] = tb_lo_i;
            r_tb_hi[na] = tb_hi_i;
            if (++na == 32) flush_union();
        }
        flush_union();
        sky_out[v] = static_cast<double>(open_sky) * inv_rays;
    }

    if (ray_order != order_stack) std::free(ray_order);
    if (lf_b != lf_b_stack) std::free(lf_b);
    if (lb_b != lb_b_stack) std::free(lb_b);
    if (lf_e != lf_e_stack) std::free(lf_e);
    if (lb_e != lb_e_stack) std::free(lb_e);
    return 0;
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
    float f_tmin_cert,
    float f_tmax_cert,
    bool can_f32_leaf,
    bool two_sided,
    bool compensated_dot,
    bool inclusive_max,
    int32_t& last_hit
) {
    return any_hit_ray_avx2_impl<false>(
        view, orig, dir, orig, dir, {0.0, 0.0, 0.0}, 1.0,
        t_min, t_max, has_tmax, f_tmin, f_tmax, f_tmin_cert, f_tmax_cert, can_f32_leaf,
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
    float f_tmin_cert,
    float f_tmax_cert,
    bool can_f32_leaf,
    bool two_sided,
    bool compensated_dot,
    bool inclusive_max,
    int32_t& last_hit
) {
    return any_hit_ray_avx2_impl<true>(
        view, orig_hub, dir_hub, orig_body, dir_body, hub, side,
        t_min, t_max, has_tmax, f_tmin, f_tmax, f_tmin_cert, f_tmax_cert, can_f32_leaf,
        two_sided, compensated_dot, inclusive_max, last_hit
    );
}

}  // namespace dsff_sky

#endif
