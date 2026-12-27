#include "body_sky_internal.h"

#if defined(__AVX2__) && DSFF_HAS_X64_AVX2_DISPATCH

#include <immintrin.h>
#if defined(_MSC_VER)
#include <intrin.h>
#endif
#include <algorithm>
#include <cmath>
#include <cstdlib>
#include <limits>

namespace dsff_sky {

namespace {

inline uint32_t ctz32(uint32_t x) {
#if defined(_MSC_VER)
    unsigned long idx = 0;
    _BitScanForward(&idx, x);
    return static_cast<uint32_t>(idx);
#else
    return static_cast<uint32_t>(__builtin_ctz(x));
#endif
}

inline uint32_t ctz64(uint64_t x) {
#if defined(_MSC_VER)
    unsigned long idx = 0;
    _BitScanForward64(&idx, x);
    return static_cast<uint32_t>(idx);
#else
    return static_cast<uint32_t>(__builtin_ctzll(x));
#endif
}

inline uint32_t popcnt32(uint32_t x) {
#if defined(_MSC_VER)
    return __popcnt(x);
#else
    return static_cast<uint32_t>(__builtin_popcount(x));
#endif
}

inline uint32_t popcnt64(uint64_t x) {
#if defined(_MSC_VER)
    return static_cast<uint32_t>(__popcnt64(x));
#else
    return static_cast<uint32_t>(__builtin_popcountll(x));
#endif
}

inline __m256 dot3_avx2(__m256 ax, __m256 ay, __m256 az, __m256 bx, __m256 by, __m256 bz) {
    return _mm256_fmadd_ps(az, bz, _mm256_fmadd_ps(ay, by, _mm256_mul_ps(ax, bx)));
}

inline bool hit_leaf_oct_cert_avx2(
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
    double& tf_lo,
    double& tf_hi,
    double& tb_lo,
    double& tb_hi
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
            const uint32_t k = ctz32(cert_mask);
            cert_mask &= cert_mask - 1u;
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
                    if (tf_hi < tb_lo) return true;
                }
            } else {
                if (t_hi > tb_hi) tb_hi = t_hi;
                if (t_lo > tb_lo) {
                    tb_lo = t_lo;
                    if (tf_hi < tb_lo) return true;
                }
            }
        }
    }
    while (exact_mask) {
        const uint32_t k = ctz32(exact_mask);
        exact_mask &= exact_mask - 1u;
        const int32_t ti = lo.start + static_cast<int32_t>(k);
        double d = 0.0;
        bool is_front = false;
        if (hit_tri_signed(tdata[ti], orig, dir, t_min, d, is_front)) {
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
        const uint32_t k = ctz32(mask);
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
            const uint32_t c = ctz32(mask);
            mask &= mask - 1u;
            stack[sp++] = on.child[c];
        }
    }
    return false;
}

// 1-ray-vs-8-child ONode traversal starting from any subtree node `start_node`.
// Uses known dy > 0 + sign-known x/z slab test.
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
    double& tb_hi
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
                        octdata[lf.quad_idx], tdata, orig, dir,
                        vox, voy, voz, vdx, vdy, vdz, vo_l1, vsign,
                        t_min, tf_lo, tf_hi, tb_lo, tb_hi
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
        const uint32_t c0 = ctz32(mask);
        mask &= mask - 1u;
        if (!mask) {
            stack[sp++] = on.child[c0];
            continue;
        }
        const bool far_first = false;
        (void)far_first;
        alignas(32) float dists[8];
        _mm256_store_ps(dists, tmin);
        const uint32_t c1 = ctz32(mask);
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
            const uint32_t c = ctz32(mask);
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

// Origin-Shared 64-Ray Quadrant Mask Traversal over 8-wide ONode + LeafOct:
// - Keeps up to 64 upward rays of vertex O (sharing one XZ quadrant, preserving hemi order) in ONE traversal
// - Uniform quadrant (neg_x, neg_z) enables quadrant half-space cull + branchless sign-known slab tests
// - Adaptive 8-rays-vs-1-child / 8-rays-vs-1-tri transposition when SIMD work <= 1-ray-vs-8-lane work
// - Pre-oriented 1-ray-vs-8-tri LeafOct eliminates det_sign XOR & dist checks per ray; exact double tie-break intact
inline void solid_hit_packet_avx2(
    const SkyBvhView& view,
    Vec3 orig,
    __m256 vox,
    __m256 voy,
    __m256 voz,
    __m256 vo_l1,
    float o_l1_f,
    bool orig_ok_f32,
    double t_min,
    bool neg_x,
    bool neg_z,
    const Vec3* r_dir,
    const float* r_dx,
    const float* r_dy,
    const float* r_dz,
    const float* r_ix,
    const float* r_iy,
    const float* r_iz,
    double* r_tf_lo,
    double* r_tf_hi,
    double* r_tb_lo,
    double* r_tb_hi,
    uint64_t& alive
) {
    if (view.root == CHILD_EMPTY || !alive) return;

    if ((alive & (alive - 1ULL)) == 0ULL) {
        const uint32_t k = ctz64(alive);
        if (solid_hit_one_from_avx2(
                view, view.root, orig, r_dir[k],
                r_dx[k], r_dy[k], r_dz[k], r_ix[k], r_iy[k], r_iz[k],
                vox, voy, voz, vo_l1, orig_ok_f32, t_min,
                r_tf_lo[k], r_tf_hi[k], r_tb_lo[k], r_tb_hi[k]
            )) {
            alive = 0ULL;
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
    const __m256 vsign = _mm256_set1_ps(-0.0f);
    const __m256 v1e11 = _mm256_set1_ps(1e-11f);
    const __m256 vtmin_f = _mm256_set1_ps(1e-6f);
    const __m256 v125 = _mm256_set1_ps(1.25f);

    const float base_eps_f = 1e-4f + 2e-5f * o_l1_f;
    const __m256 vpos_pad = _mm256_set1_ps(base_eps_f);
    const __m256 vneg_pad = _mm256_set1_ps(-base_eps_f);
    const float fox = static_cast<float>(orig.x);
    const float foy = static_cast<float>(orig.y);
    const float foz = static_cast<float>(orig.z);

    struct StackItem {
        int32_t node;
        uint64_t mask;
    };
    constexpr int OCT_STACK_CAP = 512;
    static_assert(OCT_STACK_CAP >= 1 + 7 * 56, "ONode stack must cover binary depth 56 worst case");
    StackItem stack[OCT_STACK_CAP];
    int sp = 0;
    stack[sp++] = {view.root, alive};

    while (sp > 0 && alive) {
        const StackItem item = stack[--sp];
        uint64_t mask = item.mask & alive;
        if (!mask) continue;

        if ((mask & (mask - 1ULL)) == 0ULL) {
            const uint32_t k = ctz64(mask);
            if (solid_hit_one_from_avx2(
                    view, item.node, orig, r_dir[k],
                    r_dx[k], r_dy[k], r_dz[k], r_ix[k], r_iy[k], r_iz[k],
                    vox, voy, voz, vo_l1, orig_ok_f32, t_min,
                    r_tf_lo[k], r_tf_hi[k], r_tb_lo[k], r_tb_hi[k]
                )) {
                alive &= ~(1ULL << k);
            }
            continue;
        }

        const int32_t cur = item.node;
        if (cur < 0) {
            const LeafSpan& lf = ldata[~cur];
            if (orig_ok_f32 && lf.quad_idx >= 0) {
                const LeafOct& lo = octdata[lf.quad_idx];
                const __m256 vnx_r = _mm256_loadu_ps(lo.nx);
                const __m256 vny_r = _mm256_loadu_ps(lo.ny);
                const __m256 vnz_r = _mm256_loadu_ps(lo.nz);
                const __m256 det_tol = _mm256_loadu_ps(lo.det_tol);
                const __m256 valid = _mm256_cmp_ps(det_tol, vzero, _CMP_GT_OQ);
                const __m256 on_dot_m_d = _mm256_sub_ps(
                    dot3_avx2(vox, voy, voz, vnx_r, vny_r, vnz_r), _mm256_loadu_ps(lo.d_plane)
                );
                const __m256 oa_l1 = _mm256_add_ps(vo_l1, _mm256_set1_ps(lo.leaf_a_l1));
                const __m256 pos_upper = _mm256_add_ps(oa_l1, oa_l1);
                const __m256 t_tol = _mm256_fmadd_ps(pos_upper, det_tol, v1e11);
                const __m256 uv_tol = _mm256_add_ps(
                    _mm256_fmadd_ps(pos_upper, _mm256_loadu_ps(lo.uv_scale), det_tol), v1e11
                );

                int r_groups[8];
                int nrg = 0;
                for (int g = 0; g < 8; ++g) {
                    if ((mask >> (g * 8)) & 0xFFULL) r_groups[nrg++] = g;
                }
                const int n_rays_leaf = static_cast<int>(popcnt64(mask));
                const int n_tris_leaf = lf.count;

                if (n_rays_leaf >= 4 && nrg * n_tris_leaf <= n_rays_leaf) {
                    alignas(32) float on_a[8], ttol_a[8], uvtol_a[8];
                    _mm256_store_ps(on_a, on_dot_m_d);
                    _mm256_store_ps(ttol_a, t_tol);
                    _mm256_store_ps(uvtol_a, uv_tol);

                    for (int c = 0; c < n_tris_leaf; ++c) {
                        const float dtf = lo.det_tol[c];
                        if (!(dtf > 0.0f)) continue;
                        const float on_c = on_a[c];
                        const float ttf = ttol_a[c];
                        const float uvf = uvtol_a[c];
                        const bool near_plane = std::fabs(on_c) <= ttf;
                        const float sgn = (on_c >= 0.0f) ? 1.0f : -1.0f;
                        const __m256 tnx = _mm256_set1_ps(-sgn * lo.nx[c]);
                        const __m256 tny = _mm256_set1_ps(-sgn * lo.ny[c]);
                        const __m256 tnz = _mm256_set1_ps(-sgn * lo.nz[c]);
                        const __m256 vdt = _mm256_set1_ps(dtf);
                        const float abs_on = std::fabs(on_c);
                        const bool is_front_tri = (on_c >= 0.0f);
                        bool have_u = false;
                        bool have_v = false;
                        __m256 tux = vzero, tuy = vzero, tuz = vzero;
                        __m256 tvx_b = vzero, tvy_b = vzero, tvz_b = vzero;
                        float tvx_s = 0.0f, tvy_s = 0.0f, tvz_s = 0.0f;
                        const __m256 vuv = _mm256_set1_ps(uvf);
                        const __m256 vneg_uv = _mm256_set1_ps(-uvf);
                        const __m256 vuv2 = _mm256_set1_ps(uvf + uvf);
                        const float dtf_c = dtf * 1.25f;
                        const float ttf_c = ttf * 1.25f;
                        const float uvf_c = uvf * 1.25f;

                        for (int gi = 0; gi < nrg; ++gi) {
                            const int off = r_groups[gi] * 8;
                            const uint32_t gmask = static_cast<uint32_t>((mask >> off) & 0xFFULL) &
                                                   static_cast<uint32_t>((alive >> off) & 0xFFULL);
                            if (!gmask) continue;
                            const __m256 vdx = _mm256_loadu_ps(r_dx + off);
                            const __m256 vdy = _mm256_loadu_ps(r_dy + off);
                            const __m256 vdz = _mm256_loadu_ps(r_dz + off);
                            const __m256 odet = dot3_avx2(vdx, vdy, vdz, tnx, tny, tnz);
                            const __m256 abs_det = _mm256_andnot_ps(vsign, odet);
                            uint32_t exact_rm = static_cast<uint32_t>(
                                _mm256_movemask_ps(_mm256_cmp_ps(abs_det, vdt, _CMP_LE_OQ))
                            ) & gmask;
                            if (!near_plane) {
                                const uint32_t pm = static_cast<uint32_t>(
                                    _mm256_movemask_ps(_mm256_cmp_ps(odet, vdt, _CMP_GT_OQ))
                                ) & gmask;
                                if (pm) {
                                    if (!have_u) {
                                        tvx_s = fox - lo.ax[c];
                                        tvy_s = foy - lo.ay[c];
                                        tvz_s = foz - lo.az[c];
                                        const float e2x = lo.e2x[c], e2y = lo.e2y[c], e2z = lo.e2z[c];
                                        tux = _mm256_set1_ps(sgn * (e2y * tvz_s - e2z * tvy_s));
                                        tuy = _mm256_set1_ps(sgn * (e2z * tvx_s - e2x * tvz_s));
                                        tuz = _mm256_set1_ps(sgn * (e2x * tvy_s - e2y * tvx_s));
                                        have_u = true;
                                    }
                                    const __m256 u = dot3_avx2(vdx, vdy, vdz, tux, tuy, tuz);
                                    const __m256 mu = _mm256_and_ps(
                                        _mm256_cmp_ps(u, vneg_uv, _CMP_GE_OQ),
                                        _mm256_cmp_ps(u, _mm256_add_ps(odet, vuv), _CMP_LE_OQ)
                                    );
                                    uint32_t tm = static_cast<uint32_t>(_mm256_movemask_ps(mu)) & pm;
                                    if (tm) {
                                        if (!have_v) {
                                            const float e1x = lo.e1x[c], e1y = lo.e1y[c], e1z = lo.e1z[c];
                                            tvx_b = _mm256_set1_ps(sgn * (tvy_s * e1z - tvz_s * e1y));
                                            tvy_b = _mm256_set1_ps(sgn * (tvz_s * e1x - tvx_s * e1z));
                                            tvz_b = _mm256_set1_ps(sgn * (tvx_s * e1y - tvy_s * e1x));
                                            have_v = true;
                                        }
                                        const __m256 v = dot3_avx2(vdx, vdy, vdz, tvx_b, tvy_b, tvz_b);
                                        const __m256 uv_sum = _mm256_add_ps(u, v);
                                        const __m256 mv = _mm256_and_ps(
                                            _mm256_cmp_ps(v, vneg_uv, _CMP_GE_OQ),
                                            _mm256_cmp_ps(uv_sum, _mm256_add_ps(odet, vuv2), _CMP_LE_OQ)
                                        );
                                        tm &= static_cast<uint32_t>(_mm256_movemask_ps(mv));
                                        if (tm) {
                                            const __m256 vdt_c = _mm256_set1_ps(dtf_c);
                                            const __m256 vuv_c = _mm256_set1_ps(uvf_c);
                                            const __m256 vuv2_c = _mm256_set1_ps(uvf_c + uvf_c);
                                            const __m256 tmin_req = _mm256_fmadd_ps(
                                                vtmin_f, _mm256_add_ps(odet, vdt_c), _mm256_set1_ps(ttf_c)
                                            );
                                            const __m256 mc = _mm256_and_ps(
                                                _mm256_and_ps(
                                                    _mm256_cmp_ps(odet, vdt_c, _CMP_GT_OQ),
                                                    _mm256_cmp_ps(_mm256_set1_ps(abs_on), tmin_req, _CMP_GT_OQ)
                                                ),
                                                _mm256_and_ps(
                                                    _mm256_and_ps(
                                                        _mm256_cmp_ps(u, vuv_c, _CMP_GT_OQ),
                                                        _mm256_cmp_ps(v, vuv_c, _CMP_GT_OQ)
                                                    ),
                                                    _mm256_cmp_ps(uv_sum, _mm256_sub_ps(odet, vuv2_c), _CMP_LT_OQ)
                                                )
                                            );
                                            uint32_t cert_rm = tm & static_cast<uint32_t>(_mm256_movemask_ps(mc));
                                            exact_rm |= (tm & ~cert_rm);
                                            if (cert_rm) {
                                                alignas(32) float odet_a[8];
                                                _mm256_store_ps(odet_a, odet);
                                                const double df = static_cast<double>(abs_on);
                                                const double dtf_d = static_cast<double>(dtf);
                                                const double ttf_d = static_cast<double>(ttf);
                                                while (cert_rm) {
                                                    const uint32_t rj = ctz32(cert_rm);
                                                    cert_rm &= cert_rm - 1u;
                                                    const uint32_t rk = static_cast<uint32_t>(off) + rj;
                                                    const double adf = static_cast<double>(odet_a[rj]);
                                                    const double t_lo = ((df - ttf_d) / (adf + dtf_d)) * (1.0 - 1e-5);
                                                    const double t_hi = ((df + ttf_d) / (adf - dtf_d)) * (1.0 + 1e-5);
                                                    if (is_front_tri) {
                                                        if (t_lo < r_tf_lo[rk]) r_tf_lo[rk] = t_lo;
                                                        if (t_hi < r_tf_hi[rk]) {
                                                            r_tf_hi[rk] = t_hi;
                                                            if (r_tf_hi[rk] < r_tb_lo[rk]) alive &= ~(1ULL << rk);
                                                        }
                                                    } else {
                                                        if (t_hi > r_tb_hi[rk]) r_tb_hi[rk] = t_hi;
                                                        if (t_lo > r_tb_lo[rk]) {
                                                            r_tb_lo[rk] = t_lo;
                                                            if (r_tf_hi[rk] < r_tb_lo[rk]) alive &= ~(1ULL << rk);
                                                        }
                                                    }
                                                }
                                            }
                                        }
                                    }
                                }
                            } else {
                                exact_rm = gmask;
                            }
                            while (exact_rm) {
                                const uint32_t rj = ctz32(exact_rm);
                                exact_rm &= exact_rm - 1u;
                                const uint32_t rk = static_cast<uint32_t>(off) + rj;
                                if (!(alive & (1ULL << rk))) continue;
                                double d = 0.0;
                                bool is_front = false;
                                if (hit_tri_signed(tdata[lo.start + c], orig, r_dir[rk], t_min, d, is_front)) {
                                    if (is_front) {
                                        if (d < r_tf_lo[rk]) r_tf_lo[rk] = d;
                                        if (d < r_tf_hi[rk]) {
                                            r_tf_hi[rk] = d;
                                            if (r_tf_hi[rk] < r_tb_lo[rk]) alive &= ~(1ULL << rk);
                                        }
                                    } else {
                                        if (d > r_tb_hi[rk]) r_tb_hi[rk] = d;
                                        if (d > r_tb_lo[rk]) {
                                            r_tb_lo[rk] = d;
                                            if (r_tf_hi[rk] < r_tb_lo[rk]) alive &= ~(1ULL << rk);
                                        }
                                    }
                                }
                            }
                        }
                        if (!(mask & alive)) break;
                    }
                    continue;
                }

                // Pre-orient all 8 triangles ONCE per leaf by sign(on_dot_m_d) so det_sign XOR
                // and dist >= -t_tol disappear from the per-ray loop.
                const __m256 on_sign = _mm256_and_ps(on_dot_m_d, vsign);
                const __m256 abs_on_v = _mm256_andnot_ps(vsign, on_dot_m_d);
                const __m256 near_plane_v = _mm256_and_ps(valid, _mm256_cmp_ps(abs_on_v, t_tol, _CMP_LE_OQ));
                const uint32_t near_plane_m = static_cast<uint32_t>(_mm256_movemask_ps(near_plane_v));
                const __m256 far_valid = _mm256_andnot_ps(near_plane_v, valid);
                const __m256 neg_on_sign = _mm256_xor_ps(on_sign, vsign);
                const __m256 vnx_o = _mm256_xor_ps(vnx_r, neg_on_sign);
                const __m256 vny_o = _mm256_xor_ps(vny_r, neg_on_sign);
                const __m256 vnz_o = _mm256_xor_ps(vnz_r, neg_on_sign);
                const uint32_t front_tri_m = static_cast<uint32_t>(
                    _mm256_movemask_ps(_mm256_cmp_ps(on_dot_m_d, vzero, _CMP_GE_OQ))
                );

                bool have_uvec = false;
                bool have_vvec = false;
                bool have_cert_buf = false;
                __m256 tvx = vzero, tvy = vzero, tvz = vzero;
                __m256 ux = vzero, uy = vzero, uz = vzero;
                __m256 vx = vzero, vy = vzero, vz = vzero;
                __m256 neg_uv_tol = vzero, uv_tol2 = vzero;
                __m256 uv_tol_c = vzero, uv_tol2_c = vzero, det_tol_c = vzero, t_tol_c = vzero;
                alignas(32) float abs_on_a[8], t_tol_a[8];

                uint64_t rm = mask;
                while (rm) {
                    const uint32_t k = ctz64(rm);
                    rm &= rm - 1ULL;
                    const __m256 vdx = _mm256_set1_ps(r_dx[k]);
                    const __m256 vdy = _mm256_set1_ps(r_dy[k]);
                    const __m256 vdz = _mm256_set1_ps(r_dz[k]);
                    const __m256 odet = dot3_avx2(vdx, vdy, vdz, vnx_o, vny_o, vnz_o);
                    const __m256 abs_det = _mm256_andnot_ps(vsign, odet);
                    uint32_t exact_m = near_plane_m | static_cast<uint32_t>(
                        _mm256_movemask_ps(_mm256_and_ps(far_valid, _mm256_cmp_ps(abs_det, det_tol, _CMP_LE_OQ)))
                    );
                    uint32_t cert_m = 0u;
                    const uint32_t pm = static_cast<uint32_t>(
                        _mm256_movemask_ps(_mm256_and_ps(far_valid, _mm256_cmp_ps(odet, det_tol, _CMP_GT_OQ)))
                    );
                    if (pm) {
                        if (!have_uvec) {
                            tvx = _mm256_sub_ps(vox, _mm256_loadu_ps(lo.ax));
                            tvy = _mm256_sub_ps(voy, _mm256_loadu_ps(lo.ay));
                            tvz = _mm256_sub_ps(voz, _mm256_loadu_ps(lo.az));
                            const __m256 e2x = _mm256_loadu_ps(lo.e2x);
                            const __m256 e2y = _mm256_loadu_ps(lo.e2y);
                            const __m256 e2z = _mm256_loadu_ps(lo.e2z);
                            ux = _mm256_xor_ps(_mm256_fmsub_ps(e2y, tvz, _mm256_mul_ps(e2z, tvy)), on_sign);
                            uy = _mm256_xor_ps(_mm256_fmsub_ps(e2z, tvx, _mm256_mul_ps(e2x, tvz)), on_sign);
                            uz = _mm256_xor_ps(_mm256_fmsub_ps(e2x, tvy, _mm256_mul_ps(e2y, tvx)), on_sign);
                            neg_uv_tol = _mm256_sub_ps(vzero, uv_tol);
                            uv_tol2 = _mm256_add_ps(uv_tol, uv_tol);
                            uv_tol_c = _mm256_mul_ps(uv_tol, v125);
                            uv_tol2_c = _mm256_add_ps(uv_tol_c, uv_tol_c);
                            det_tol_c = _mm256_mul_ps(det_tol, v125);
                            t_tol_c = _mm256_mul_ps(t_tol, v125);
                            have_uvec = true;
                        }
                        const __m256 u = dot3_avx2(vdx, vdy, vdz, ux, uy, uz);
                        const __m256 mu = _mm256_and_ps(
                            _mm256_cmp_ps(u, neg_uv_tol, _CMP_GE_OQ),
                            _mm256_cmp_ps(u, _mm256_add_ps(odet, uv_tol), _CMP_LE_OQ)
                        );
                        uint32_t tm = static_cast<uint32_t>(_mm256_movemask_ps(mu)) & pm;
                        if (tm) {
                            if (!have_vvec) {
                                const __m256 e1x = _mm256_loadu_ps(lo.e1x);
                                const __m256 e1y = _mm256_loadu_ps(lo.e1y);
                                const __m256 e1z = _mm256_loadu_ps(lo.e1z);
                                vx = _mm256_xor_ps(_mm256_fmsub_ps(tvy, e1z, _mm256_mul_ps(tvz, e1y)), on_sign);
                                vy = _mm256_xor_ps(_mm256_fmsub_ps(tvz, e1x, _mm256_mul_ps(tvx, e1z)), on_sign);
                                vz = _mm256_xor_ps(_mm256_fmsub_ps(tvx, e1y, _mm256_mul_ps(tvy, e1x)), on_sign);
                                have_vvec = true;
                            }
                            const __m256 v = dot3_avx2(vdx, vdy, vdz, vx, vy, vz);
                            const __m256 uv_sum = _mm256_add_ps(u, v);
                            const __m256 mv = _mm256_and_ps(
                                _mm256_cmp_ps(v, neg_uv_tol, _CMP_GE_OQ),
                                _mm256_cmp_ps(uv_sum, _mm256_add_ps(odet, uv_tol2), _CMP_LE_OQ)
                            );
                            tm &= static_cast<uint32_t>(_mm256_movemask_ps(mv));
                            if (tm) {
                                const __m256 tmin_req = _mm256_fmadd_ps(
                                    vtmin_f, _mm256_add_ps(odet, det_tol_c), t_tol_c
                                );
                                const __m256 mc = _mm256_and_ps(
                                    _mm256_and_ps(
                                        _mm256_cmp_ps(odet, det_tol_c, _CMP_GT_OQ),
                                        _mm256_cmp_ps(abs_on_v, tmin_req, _CMP_GT_OQ)
                                    ),
                                    _mm256_and_ps(
                                        _mm256_and_ps(
                                            _mm256_cmp_ps(u, uv_tol_c, _CMP_GT_OQ),
                                            _mm256_cmp_ps(v, uv_tol_c, _CMP_GT_OQ)
                                        ),
                                        _mm256_cmp_ps(uv_sum, _mm256_sub_ps(odet, uv_tol2_c), _CMP_LT_OQ)
                                    )
                                );
                                cert_m = tm & static_cast<uint32_t>(_mm256_movemask_ps(mc));
                                exact_m |= (tm & ~cert_m);
                            }
                        }
                    }
                    if (!cert_m && !exact_m) continue;
                    bool killed = false;
                    if (cert_m) {
                        if (!have_cert_buf) {
                            _mm256_store_ps(abs_on_a, abs_on_v);
                            _mm256_store_ps(t_tol_a, t_tol);
                            have_cert_buf = true;
                        }
                        alignas(32) float odet_a[8];
                        _mm256_store_ps(odet_a, odet);
                        while (cert_m) {
                            const uint32_t c = ctz32(cert_m);
                            cert_m &= cert_m - 1u;
                            const double df = static_cast<double>(abs_on_a[c]);
                            const double adf = static_cast<double>(odet_a[c]);
                            const double dtf = static_cast<double>(lo.det_tol[c]);
                            const double ttf = static_cast<double>(t_tol_a[c]);
                            const double t_lo = ((df - ttf) / (adf + dtf)) * (1.0 - 1e-5);
                            const double t_hi = ((df + ttf) / (adf - dtf)) * (1.0 + 1e-5);
                            if (front_tri_m & (1u << c)) {
                                if (t_lo < r_tf_lo[k]) r_tf_lo[k] = t_lo;
                                if (t_hi < r_tf_hi[k]) {
                                    r_tf_hi[k] = t_hi;
                                    if (r_tf_hi[k] < r_tb_lo[k]) {
                                        alive &= ~(1ULL << k);
                                        killed = true;
                                        break;
                                    }
                                }
                            } else {
                                if (t_hi > r_tb_hi[k]) r_tb_hi[k] = t_hi;
                                if (t_lo > r_tb_lo[k]) {
                                    r_tb_lo[k] = t_lo;
                                    if (r_tf_hi[k] < r_tb_lo[k]) {
                                        alive &= ~(1ULL << k);
                                        killed = true;
                                        break;
                                    }
                                }
                            }
                        }
                    }
                    if (killed) continue;
                    while (exact_m) {
                        const uint32_t c = ctz32(exact_m);
                        exact_m &= exact_m - 1u;
                        const int32_t ti = lo.start + static_cast<int32_t>(c);
                        double d = 0.0;
                        bool is_front = false;
                        if (hit_tri_signed(tdata[ti], orig, r_dir[k], t_min, d, is_front)) {
                            if (is_front) {
                                if (d < r_tf_lo[k]) r_tf_lo[k] = d;
                                if (d < r_tf_hi[k]) {
                                    r_tf_hi[k] = d;
                                    if (r_tf_hi[k] < r_tb_lo[k]) {
                                        alive &= ~(1ULL << k);
                                        break;
                                    }
                                }
                            } else {
                                if (d > r_tb_hi[k]) r_tb_hi[k] = d;
                                if (d > r_tb_lo[k]) {
                                    r_tb_lo[k] = d;
                                    if (r_tf_hi[k] < r_tb_lo[k]) {
                                        alive &= ~(1ULL << k);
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
            uint64_t rm = mask;
            while (rm) {
                const uint32_t k = ctz64(rm);
                rm &= rm - 1ULL;
                for (int32_t i = lf.start; i < end; ++i) {
                    double d = 0.0;
                    bool is_front = false;
                    if (hit_tri_signed(tdata[i], orig, r_dir[k], t_min, d, is_front)) {
                        if (is_front) {
                            if (d < r_tf_lo[k]) r_tf_lo[k] = d;
                            if (d < r_tf_hi[k]) {
                                r_tf_hi[k] = d;
                                if (r_tf_hi[k] < r_tb_lo[k]) {
                                    alive &= ~(1ULL << k);
                                    break;
                                }
                            }
                        } else {
                            if (d > r_tb_hi[k]) r_tb_hi[k] = d;
                            if (d > r_tb_lo[k]) {
                                r_tb_lo[k] = d;
                                if (r_tf_hi[k] < r_tb_lo[k]) {
                                    alive &= ~(1ULL << k);
                                    break;
                                }
                            }
                        }
                    }
                }
            }
            continue;
        }

        // Internal ONode: shift child AABBs by origin O ONCE, then conservative 8-child
        // quadrant half-space cull before sign-known slab tests.
        const ONode& on = odata[cur];
        const __m256 dhy = _mm256_sub_ps(_mm256_loadu_ps(on.hy), voy);
        __m256 f_ok = _mm256_cmp_ps(dhy, vneg_pad, _CMP_NLT_UQ);
        uint32_t cand_mask = static_cast<uint32_t>(_mm256_movemask_ps(f_ok)) & static_cast<uint32_t>(on.valid_mask);
        if (!cand_mask) continue;

        const __m256 dlx = _mm256_sub_ps(_mm256_loadu_ps(on.lx), vox);
        const __m256 dhx = _mm256_sub_ps(_mm256_loadu_ps(on.hx), vox);
        const __m256 dlz = _mm256_sub_ps(_mm256_loadu_ps(on.lz), voz);
        const __m256 dhz = _mm256_sub_ps(_mm256_loadu_ps(on.hz), voz);

        if (orig_ok_f32) {
            f_ok = _mm256_and_ps(
                f_ok,
                neg_x ? _mm256_cmp_ps(dlx, vpos_pad, _CMP_NGT_UQ) : _mm256_cmp_ps(dhx, vneg_pad, _CMP_NLT_UQ)
            );
            f_ok = _mm256_and_ps(
                f_ok,
                neg_z ? _mm256_cmp_ps(dlz, vpos_pad, _CMP_NGT_UQ) : _mm256_cmp_ps(dhz, vneg_pad, _CMP_NLT_UQ)
            );
            cand_mask = static_cast<uint32_t>(_mm256_movemask_ps(f_ok)) & static_cast<uint32_t>(on.valid_mask);
            if (!cand_mask) continue;
        }

        const __m256 dly = _mm256_sub_ps(_mm256_loadu_ps(on.ly), voy);
        const __m256 dlx_n = neg_x ? dhx : dlx;
        const __m256 dlx_f = neg_x ? dlx : dhx;
        const __m256 dlz_n = neg_z ? dhz : dlz;
        const __m256 dlz_f = neg_z ? dlz : dhz;

        uint64_t child_masks[8] = {};
        uint32_t any_child = 0u;
        const int n_active = static_cast<int>(popcnt64(mask));
        int active_g[8];
        int ng = 0;
        if (n_active >= 4) {
            for (int g = 0; g < 8; ++g) {
                if ((mask >> (g * 8)) & 0xFFULL) active_g[ng++] = g;
            }
        }
        const int n_cand = static_cast<int>(popcnt32(cand_mask));
        if (n_active >= 4 && ng * n_cand <= n_active) {
            alignas(32) float nx_a[8], fx_a[8], dly_a[8], dhy_a[8], nz_a[8], fz_a[8];
            _mm256_store_ps(nx_a, dlx_n);
            _mm256_store_ps(fx_a, dlx_f);
            _mm256_store_ps(dly_a, dly);
            _mm256_store_ps(dhy_a, dhy);
            _mm256_store_ps(nz_a, dlz_n);
            _mm256_store_ps(fz_a, dlz_f);
            uint32_t ym = cand_mask;
            while (ym) {
                const uint32_t c = ctz32(ym);
                ym &= ym - 1u;
                const __m256 cnx = _mm256_set1_ps(nx_a[c]);
                const __m256 cfx = _mm256_set1_ps(fx_a[c]);
                const __m256 cly = _mm256_set1_ps(dly_a[c]);
                const __m256 chy = _mm256_set1_ps(dhy_a[c]);
                const __m256 cnz = _mm256_set1_ps(nz_a[c]);
                const __m256 cfz = _mm256_set1_ps(fz_a[c]);
                uint64_t cm = 0ULL;
                for (int gi = 0; gi < ng; ++gi) {
                    const int off = active_g[gi] * 8;
                    const __m256 vix = _mm256_loadu_ps(r_ix + off);
                    const __m256 viy = _mm256_loadu_ps(r_iy + off);
                    const __m256 viz = _mm256_loadu_ps(r_iz + off);
                    const __m256 tmin = _mm256_max_ps(
                        _mm256_max_ps(vzero, _mm256_mul_ps(cnx, vix)),
                        _mm256_max_ps(_mm256_mul_ps(cly, viy), _mm256_mul_ps(cnz, viz))
                    );
                    const __m256 tmax = _mm256_min_ps(
                        _mm256_mul_ps(cfx, vix),
                        _mm256_min_ps(_mm256_mul_ps(chy, viy), _mm256_mul_ps(cfz, viz))
                    );
                    const __m256 tmax_pad = _mm256_add_ps(
                        _mm256_fmadd_ps(_mm256_andnot_ps(vsign, tmax), v2e4, tmax), vabs
                    );
                    const uint64_t mm = static_cast<uint64_t>(
                        static_cast<uint32_t>(_mm256_movemask_ps(_mm256_cmp_ps(tmax_pad, tmin, _CMP_GE_OQ)))
                    );
                    cm |= (mm << off);
                }
                cm &= mask;
                if (cm) {
                    child_masks[c] = cm;
                    any_child |= (1u << c);
                }
            }
        } else {
            uint64_t rm = mask;
            while (rm) {
                const uint32_t k = ctz64(rm);
                rm &= rm - 1ULL;
                const __m256 vix = _mm256_set1_ps(r_ix[k]);
                const __m256 viy = _mm256_set1_ps(r_iy[k]);
                const __m256 viz = _mm256_set1_ps(r_iz[k]);
                const __m256 tmin = _mm256_max_ps(
                    _mm256_max_ps(vzero, _mm256_mul_ps(dlx_n, vix)),
                    _mm256_max_ps(_mm256_mul_ps(dly, viy), _mm256_mul_ps(dlz_n, viz))
                );
                const __m256 tmax = _mm256_min_ps(
                    _mm256_mul_ps(dlx_f, vix),
                    _mm256_min_ps(_mm256_mul_ps(dhy, viy), _mm256_mul_ps(dlz_f, viz))
                );
                const __m256 tmax_pad = _mm256_add_ps(
                    _mm256_fmadd_ps(_mm256_andnot_ps(vsign, tmax), v2e4, tmax), vabs
                );
                uint32_t cm = static_cast<uint32_t>(_mm256_movemask_ps(_mm256_cmp_ps(tmax_pad, tmin, _CMP_GE_OQ))) & cand_mask;
                any_child |= cm;
                const uint64_t bit = 1ULL << k;
                while (cm) {
                    const uint32_t c = ctz32(cm);
                    cm &= cm - 1u;
                    child_masks[c] |= bit;
                }
            }
        }
        if (!any_child) continue;
        if ((any_child & (any_child - 1u)) == 0u) {
            const uint32_t c0 = ctz32(any_child);
            stack[sp++] = {on.child[c0], child_masks[c0]};
            continue;
        }

        // Order hit children nearest-first from origin O (front+back of thin panels live adjacent).
        const __m256 cx = _mm256_add_ps(dlx, dhx);
        const __m256 cy = _mm256_add_ps(dly, dhy);
        const __m256 cz = _mm256_add_ps(dlz, dhz);
        alignas(32) float cdist2[8];
        _mm256_store_ps(cdist2, _mm256_fmadd_ps(cz, cz, _mm256_fmadd_ps(cy, cy, _mm256_mul_ps(cx, cx))));

        int32_t hch[8];
        uint64_t hm[8];
        float hd[8];
        int nh = 0;
        while (any_child) {
            const uint32_t c = ctz32(any_child);
            any_child &= any_child - 1u;
            const float dc = cdist2[c];
            const int32_t ch = on.child[c];
            const uint64_t cm = child_masks[c];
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
                            const uint32_t ck = ctz32(cm);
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
        const uint32_t k = ctz32(mask);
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
        const uint32_t c0 = ctz32(mask);
        mask &= mask - 1u;
        if (!mask) {
            stack[sp++] = on.child[c0];
            continue;
        }
        alignas(32) float dists[8];
        _mm256_store_ps(dists, tmin);
        const uint32_t c1 = ctz32(mask);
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
            const uint32_t c = ctz32(mask);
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

template <bool HAS_EXTRA>
int32_t query_range_avx2_impl(
    const SkyBvhView& base_view,
    const SkyBvhView* extra_view,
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

    Vec3 q_dirs[4][256];

    alignas(32) float r_dx[64], r_dy[64], r_dz[64];
    alignas(32) float r_ix[64], r_iy[64], r_iz[64];
    double r_tf_lo[64], r_tf_hi[64], r_tb_lo[64], r_tb_hi[64];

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
        const float o_l1_f = static_cast<float>(o_l1_d);
        const __m256 vox = _mm256_set1_ps(static_cast<float>(orig.x));
        const __m256 voy = _mm256_set1_ps(static_cast<float>(orig.y));
        const __m256 voz = _mm256_set1_ps(static_cast<float>(orig.z));
        const __m256 vo_l1 = _mm256_set1_ps(o_l1_f);

        double tx, ty, tz, btx, bty, btz;
        build_tangent_basis(nx, ny, nz, tx, ty, tz, btx, bty, btz);

        int32_t open_sky = 0;

        for (int32_t r0 = 0; r0 < n_rays; r0 += 256) {
            const int32_t r1 = (r0 + 256 < n_rays) ? (r0 + 256) : n_rays;
            int32_t q_cnt[4] = {};
            for (int32_t r = r0; r < r1; ++r) {
                const double hu = hemi[r * 3 + 0];
                const double hv = hemi[r * 3 + 1];
                const double hw = hemi[r * 3 + 2];
                const double dy = (hu * ty + hv * bty) + hw * ny;
                if (!(dy > 0.0)) continue;
                const Vec3 d{
                    (hu * tx + hv * btx) + hw * nx,
                    dy,
                    (hu * tz + hv * btz) + hw * nz,
                };
                const int q = (d.x < 0.0 ? 1 : 0) | (d.z < 0.0 ? 2 : 0);
                q_dirs[q][q_cnt[q]++] = d;
            }

            // Flush <= 64-ray packets directly per XZ quadrant, preserving hemi's coherent 2D ordering.
            for (int q = 0; q < 4; ++q) {
                const int32_t qn = q_cnt[q];
                if (!qn) continue;
                const bool neg_x = (q & 1) != 0;
                const bool neg_z = ((q >> 1) & 1) != 0;
                for (int32_t p0 = 0; p0 < qn; p0 += 64) {
                    const int32_t na = (p0 + 64 < qn) ? 64 : (qn - p0);
                    const Vec3* p_dir = q_dirs[q] + p0;
                    for (int32_t k = 0; k < na; ++k) {
                        const Vec3& d = p_dir[k];
                        r_dx[k] = static_cast<float>(d.x);
                        r_dy[k] = static_cast<float>(d.y);
                        r_dz[k] = static_cast<float>(d.z);
                        r_ix[k] = static_cast<float>(std::fabs(d.x) > 1e-18 ? 1.0 / d.x : (d.x < 0.0 ? -1e18 : 1e18));
                        r_iy[k] = static_cast<float>(std::fabs(d.y) > 1e-18 ? 1.0 / d.y : 1e18);
                        r_iz[k] = static_cast<float>(std::fabs(d.z) > 1e-18 ? 1.0 / d.z : (d.z < 0.0 ? -1e18 : 1e18));
                        r_tf_lo[k] = inf_d;
                        r_tf_hi[k] = inf_d;
                        r_tb_lo[k] = -1.0;
                        r_tb_hi[k] = -1.0;
                    }
                    const int32_t pad_end = (na + 7) & ~7;
                    for (int32_t p = na; p < pad_end; ++p) {
                        r_dx[p] = 0.0f;
                        r_dy[p] = 1.0f;
                        r_dz[p] = 0.0f;
                        r_ix[p] = neg_x ? -1.0f : 1.0f;
                        r_iy[p] = 1.0f;
                        r_iz[p] = neg_z ? -1.0f : 1.0f;
                    }
                    uint64_t alive = (na == 64) ? ~0ULL : ((1ULL << na) - 1ULL);
                    if constexpr (HAS_EXTRA) {
                        solid_hit_packet_avx2(
                            *extra_view, orig, vox, voy, voz, vo_l1, o_l1_f, orig_ok_f32, T_MIN,
                            neg_x, neg_z, p_dir, r_dx, r_dy, r_dz, r_ix, r_iy, r_iz,
                            r_tf_lo, r_tf_hi, r_tb_lo, r_tb_hi, alive
                        );
                    }
                    if (alive) {
                        solid_hit_packet_avx2(
                            base_view, orig, vox, voy, voz, vo_l1, o_l1_f, orig_ok_f32, T_MIN,
                            neg_x, neg_z, p_dir, r_dx, r_dy, r_dz, r_ix, r_iy, r_iz,
                            r_tf_lo, r_tf_hi, r_tb_lo, r_tb_hi, alive
                        );
                    }
                    uint64_t chk = alive;
                    while (chk) {
                        const uint32_t k = ctz64(chk);
                        chk &= chk - 1ULL;
                        if (r_tf_lo[k] < r_tb_hi[k]) {
                            double mtf = inf_d, mtb = -1.0;
                            bool blk = false;
                            if constexpr (HAS_EXTRA) {
                                blk = solid_hit_one_exact_avx2(
                                    *extra_view, orig, p_dir[k], r_dx[k], r_dy[k], r_dz[k],
                                    r_ix[k], r_iy[k], r_iz[k], vox, voy, voz, vo_l1,
                                    orig_ok_f32, T_MIN, mtf, mtb
                                );
                            }
                            if (!blk) {
                                blk = solid_hit_one_exact_avx2(
                                    base_view, orig, p_dir[k], r_dx[k], r_dy[k], r_dz[k],
                                    r_ix[k], r_iy[k], r_iz[k], vox, voy, voz, vo_l1,
                                    orig_ok_f32, T_MIN, mtf, mtb
                                );
                            }
                            if (blk) alive &= ~(1ULL << k);
                        }
                    }
                    open_sky += static_cast<int32_t>(popcnt64(alive));
                }
            }
        }
        sky_out[vi] = static_cast<double>(open_sky) * inv_rays;
    }

    return 0;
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
    return query_range_avx2_impl<false>(
        view, nullptr, pts, nrm, idx_map, order, v_begin, v_end, hemi, n_rays, normal_eps, sky_out
    );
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
    return query_range_avx2_impl<true>(
        base_view, &extra_view, pts, nrm, nullptr, nullptr, 0, n_pts, hemi, n_rays, normal_eps, sky_out
    );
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
