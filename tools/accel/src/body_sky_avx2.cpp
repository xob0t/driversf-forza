#include "body_sky_internal.h"

#if defined(__AVX2__) && defined(_MSC_VER) && defined(_M_X64)

#include <immintrin.h>
#include <intrin.h>
#include <limits>

namespace dsff_sky {

namespace {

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
    double& max_tb,
    int32_t& last_front,
    int32_t& last_back
) {
    const __m256 vzero = _mm256_setzero_ps();
    const __m256 ndot = _mm256_add_ps(
        _mm256_add_ps(_mm256_mul_ps(vdx, _mm256_loadu_ps(lo.nx)), _mm256_mul_ps(vdy, _mm256_loadu_ps(lo.ny))),
        _mm256_mul_ps(vdz, _mm256_loadu_ps(lo.nz))
    );
    const __m256 det = _mm256_sub_ps(vzero, ndot);
    const __m256 abs_det = _mm256_andnot_ps(vsign, det);
    const __m256 det_tol = _mm256_loadu_ps(lo.det_tol);
    const __m256 valid = _mm256_cmp_ps(det_tol, vzero, _CMP_GT_OQ);
    const __m256 uncertain = _mm256_and_ps(valid, _mm256_cmp_ps(abs_det, det_tol, _CMP_LE_OQ));
    __m256 m = _mm256_and_ps(valid, _mm256_cmp_ps(abs_det, det_tol, _CMP_GT_OQ));
    if (_mm256_movemask_ps(m)) {
        const __m256 det_sign = _mm256_and_ps(det, vsign);
        const __m256 e2x = _mm256_loadu_ps(lo.e2x);
        const __m256 e2y = _mm256_loadu_ps(lo.e2y);
        const __m256 e2z = _mm256_loadu_ps(lo.e2z);
        const __m256 px = _mm256_sub_ps(_mm256_mul_ps(vdy, e2z), _mm256_mul_ps(vdz, e2y));
        const __m256 py = _mm256_sub_ps(_mm256_mul_ps(vdz, e2x), _mm256_mul_ps(vdx, e2z));
        const __m256 pz = _mm256_sub_ps(_mm256_mul_ps(vdx, e2y), _mm256_mul_ps(vdy, e2x));

        const __m256 tvx = _mm256_sub_ps(vox, _mm256_loadu_ps(lo.ax));
        const __m256 tvy = _mm256_sub_ps(voy, _mm256_loadu_ps(lo.ay));
        const __m256 tvz = _mm256_sub_ps(voz, _mm256_loadu_ps(lo.az));
        const __m256 u = _mm256_xor_ps(
            _mm256_add_ps(_mm256_add_ps(_mm256_mul_ps(tvx, px), _mm256_mul_ps(tvy, py)), _mm256_mul_ps(tvz, pz)),
            det_sign
        );

        const __m256 tv_l1 = _mm256_add_ps(
            _mm256_add_ps(_mm256_andnot_ps(vsign, tvx), _mm256_andnot_ps(vsign, tvy)),
            _mm256_andnot_ps(vsign, tvz)
        );
        const __m256 pos_scale = _mm256_add_ps(_mm256_add_ps(tv_l1, _mm256_loadu_ps(lo.a_l1)), vo_l1);
        const __m256 v1e5 = _mm256_set1_ps(1e-5f);
        const __m256 v1e11 = _mm256_set1_ps(1e-11f);
        const __m256 e2_l1 = _mm256_loadu_ps(lo.e2_l1);
        const __m256 u_tol = _mm256_add_ps(_mm256_add_ps(_mm256_mul_ps(_mm256_mul_ps(v1e5, pos_scale), e2_l1), det_tol), v1e11);

        m = _mm256_and_ps(m, _mm256_cmp_ps(u, _mm256_sub_ps(vzero, u_tol), _CMP_GE_OQ));
        m = _mm256_and_ps(m, _mm256_cmp_ps(u, _mm256_add_ps(abs_det, u_tol), _CMP_LE_OQ));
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

            const __m256 e1_l1 = _mm256_loadu_ps(lo.e1_l1);
            const __m256 v_tol = _mm256_add_ps(_mm256_add_ps(_mm256_mul_ps(_mm256_mul_ps(v1e5, pos_scale), e1_l1), det_tol), v1e11);
            m = _mm256_and_ps(m, _mm256_cmp_ps(v, _mm256_sub_ps(vzero, v_tol), _CMP_GE_OQ));
            m = _mm256_and_ps(m, _mm256_cmp_ps(_mm256_add_ps(u, v), _mm256_add_ps(abs_det, _mm256_add_ps(u_tol, v_tol)), _CMP_LE_OQ));
            if (_mm256_movemask_ps(m)) {
                const __m256 dist = _mm256_xor_ps(
                    _mm256_add_ps(_mm256_add_ps(_mm256_mul_ps(e2x, qx), _mm256_mul_ps(e2y, qy)), _mm256_mul_ps(e2z, qz)),
                    det_sign
                );
                const __m256 t_tol = _mm256_add_ps(
                    _mm256_mul_ps(_mm256_mul_ps(_mm256_mul_ps(v1e5, pos_scale), e1_l1), e2_l1),
                    v1e11
                );
                m = _mm256_and_ps(m, _mm256_cmp_ps(dist, _mm256_sub_ps(vzero, t_tol), _CMP_GE_OQ));
            }
        }
    }
    uint32_t mask = static_cast<uint32_t>(_mm256_movemask_ps(_mm256_or_ps(m, uncertain)));
    while (mask) {
        unsigned long k = 0;
        _BitScanForward(&k, mask);
        mask &= mask - 1u;
        const int32_t ti = lo.tri_idx[k];
        if (ti < 0) continue;
        double d = 0.0;
        bool is_front = false;
        if (hit_tri_signed(tdata[ti], orig, dir, t_min, d, is_front)) {
            if (is_front) {
                if (d < min_tf) {
                    min_tf = d;
                    last_front = ti;
                    if (min_tf < max_tb) return true;
                }
            } else {
                if (d > max_tb) {
                    max_tb = d;
                    last_back = ti;
                    if (min_tf < max_tb) return true;
                }
            }
        }
    }
    return false;
}

inline bool hit_leaf_oct_any_avx2(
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
    const __m256 ndot = _mm256_add_ps(
        _mm256_add_ps(_mm256_mul_ps(vdx, _mm256_loadu_ps(lo.nx)), _mm256_mul_ps(vdy, _mm256_loadu_ps(lo.ny))),
        _mm256_mul_ps(vdz, _mm256_loadu_ps(lo.nz))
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
        const __m256 e2x = _mm256_loadu_ps(lo.e2x);
        const __m256 e2y = _mm256_loadu_ps(lo.e2y);
        const __m256 e2z = _mm256_loadu_ps(lo.e2z);
        const __m256 px = _mm256_sub_ps(_mm256_mul_ps(vdy, e2z), _mm256_mul_ps(vdz, e2y));
        const __m256 py = _mm256_sub_ps(_mm256_mul_ps(vdz, e2x), _mm256_mul_ps(vdx, e2z));
        const __m256 pz = _mm256_sub_ps(_mm256_mul_ps(vdx, e2y), _mm256_mul_ps(vdy, e2x));

        const __m256 tvx = _mm256_sub_ps(vox, _mm256_loadu_ps(lo.ax));
        const __m256 tvy = _mm256_sub_ps(voy, _mm256_loadu_ps(lo.ay));
        const __m256 tvz = _mm256_sub_ps(voz, _mm256_loadu_ps(lo.az));
        const __m256 u = _mm256_xor_ps(
            _mm256_add_ps(_mm256_add_ps(_mm256_mul_ps(tvx, px), _mm256_mul_ps(tvy, py)), _mm256_mul_ps(tvz, pz)),
            det_sign
        );

        const __m256 tv_l1 = _mm256_add_ps(
            _mm256_add_ps(_mm256_andnot_ps(vsign, tvx), _mm256_andnot_ps(vsign, tvy)),
            _mm256_andnot_ps(vsign, tvz)
        );
        const __m256 pos_scale = _mm256_add_ps(_mm256_add_ps(tv_l1, _mm256_loadu_ps(lo.a_l1)), vo_l1);
        const __m256 v2e5 = _mm256_set1_ps(2e-5f);
        const __m256 v1e11 = _mm256_set1_ps(1e-11f);
        const __m256 e2_l1 = _mm256_loadu_ps(lo.e2_l1);
        const __m256 u_tol = _mm256_add_ps(_mm256_add_ps(_mm256_mul_ps(_mm256_mul_ps(v2e5, pos_scale), e2_l1), det_tol), v1e11);

        m = _mm256_and_ps(m, _mm256_cmp_ps(u, _mm256_sub_ps(vzero, u_tol), _CMP_GE_OQ));
        m = _mm256_and_ps(m, _mm256_cmp_ps(u, _mm256_add_ps(abs_det, u_tol), _CMP_LE_OQ));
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

            const __m256 e1_l1 = _mm256_loadu_ps(lo.e1_l1);
            const __m256 v_tol = _mm256_add_ps(_mm256_add_ps(_mm256_mul_ps(_mm256_mul_ps(v2e5, pos_scale), e1_l1), det_tol), v1e11);
            m = _mm256_and_ps(m, _mm256_cmp_ps(v, _mm256_sub_ps(vzero, v_tol), _CMP_GE_OQ));
            m = _mm256_and_ps(m, _mm256_cmp_ps(_mm256_add_ps(u, v), _mm256_add_ps(abs_det, _mm256_add_ps(u_tol, v_tol)), _CMP_LE_OQ));
            if (_mm256_movemask_ps(m)) {
                const __m256 dist = _mm256_xor_ps(
                    _mm256_add_ps(_mm256_add_ps(_mm256_mul_ps(e2x, qx), _mm256_mul_ps(e2y, qy)), _mm256_mul_ps(e2z, qz)),
                    det_sign
                );
                const __m256 t_tol = _mm256_add_ps(
                    _mm256_mul_ps(_mm256_mul_ps(_mm256_mul_ps(v2e5, pos_scale), e1_l1), e2_l1),
                    _mm256_add_ps(
                        _mm256_mul_ps(det_tol, _mm256_set1_ps(std::fabs(f_tmin) + (has_tmax ? std::fabs(f_tmax) : 0.0f) + 1.0f)),
                        v1e11
                    )
                );
                m = _mm256_and_ps(m, _mm256_cmp_ps(dist, _mm256_sub_ps(_mm256_mul_ps(_mm256_set1_ps(f_tmin), abs_det), t_tol), _CMP_GE_OQ));
                if (has_tmax) {
                    m = _mm256_and_ps(m, _mm256_cmp_ps(dist, _mm256_add_ps(_mm256_mul_ps(_mm256_set1_ps(f_tmax), abs_det), t_tol), _CMP_LE_OQ));
                }
            }
        }
    }
    uint32_t mask = static_cast<uint32_t>(_mm256_movemask_ps(_mm256_or_ps(m, uncertain)));
    while (mask) {
        unsigned long k = 0;
        _BitScanForward(&k, mask);
        mask &= mask - 1u;
        const int32_t ti = lo.tri_idx[k];
        if (ti >= 0 &&
            hit_tri_ray_exact(tdata[ti], orig, dir, t_min, t_max, two_sided, compensated_dot, inclusive_max)) {
            last_hit = ti;
            return true;
        }
    }
    return false;
}

inline bool solid_hit_avx2(
    const SkyBvhView& view,
    Vec3 orig,
    Vec3 dir,
    float ox,
    float oy,
    float oz,
    float o_l1,
    bool orig_ok_f32,
    double t_min,
    int32_t& last_front,
    int32_t& last_back
) {
    if (view.root == CHILD_EMPTY) return false;
    const CompactTri* tdata = view.tris;
    double min_tf = std::numeric_limits<double>::infinity();
    double max_tb = -1.0;

    if (last_front >= 0) {
        double d = 0.0;
        bool is_front = false;
        if (hit_tri_signed(tdata[last_front], orig, dir, t_min, d, is_front)) {
            if (is_front) min_tf = d;
            else max_tb = d;
        }
    }
    if (last_back >= 0 && last_back != last_front) {
        double d = 0.0;
        bool is_front = false;
        if (hit_tri_signed(tdata[last_back], orig, dir, t_min, d, is_front)) {
            if (is_front) {
                if (d < min_tf) min_tf = d;
            } else {
                if (d > max_tb) max_tb = d;
            }
        }
    }
    if (min_tf < max_tb) return true;

    const ONode* odata = view.onodes;
    const LeafSpan* ldata = view.leaves;
    const LeafOct* octdata = view.octs;

    const double invd0 = std::fabs(dir.x) > 1e-18 ? 1.0 / dir.x : (dir.x < 0.0 ? -1e18 : 1e18);
    const double invd1 = std::fabs(dir.y) > 1e-18 ? 1.0 / dir.y : (dir.y < 0.0 ? -1e18 : 1e18);
    const double invd2 = std::fabs(dir.z) > 1e-18 ? 1.0 / dir.z : (dir.z < 0.0 ? -1e18 : 1e18);

    const __m256 vox = _mm256_set1_ps(ox);
    const __m256 voy = _mm256_set1_ps(oy);
    const __m256 voz = _mm256_set1_ps(oz);
    const __m256 vix = _mm256_set1_ps(static_cast<float>(invd0));
    const __m256 viy = _mm256_set1_ps(static_cast<float>(invd1));
    const __m256 viz = _mm256_set1_ps(static_cast<float>(invd2));
    const __m256 vdx = _mm256_set1_ps(static_cast<float>(dir.x));
    const __m256 vdy = _mm256_set1_ps(static_cast<float>(dir.y));
    const __m256 vdz = _mm256_set1_ps(static_cast<float>(dir.z));
    const __m256 vo_l1 = _mm256_set1_ps(o_l1);
    const __m256 vzero = _mm256_setzero_ps();
    const __m256 v2e4 = _mm256_set1_ps(2e-4f);
    const __m256 vabs = _mm256_set1_ps(1e-4f);
    const __m256 vsign = _mm256_set1_ps(-0.0f);

    int32_t stack[256];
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
                        max_tb,
                        last_front,
                        last_back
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
                            last_front = i;
                            if (min_tf < max_tb) return true;
                        }
                    } else {
                        if (d > max_tb) {
                            max_tb = d;
                            last_back = i;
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
        if (!mask) continue;
        if ((mask & (mask - 1u)) == 0u) {
            unsigned long idx = 0;
            _BitScanForward(&idx, mask);
            stack[sp++] = on.child[idx];
            continue;
        }
        alignas(32) float dists[8];
        _mm256_store_ps(dists, tmin);
        int32_t hch[8];
        float hd[8];
        int nh = 0;
        while (mask) {
            unsigned long c = 0;
            _BitScanForward(&c, mask);
            mask &= mask - 1u;
            hch[nh] = on.child[c];
            hd[nh++] = dists[c];
        }
        if (nh == 2) {
            if (hd[0] < hd[1]) {
                stack[sp++] = hch[1];
                stack[sp++] = hch[0];
            } else {
                stack[sp++] = hch[0];
                stack[sp++] = hch[1];
            }
        } else {
            for (int i = 1; i < nh; ++i) {
                const int32_t kc = hch[i];
                const float kd = hd[i];
                int j = i - 1;
                while (j >= 0 && hd[j] < kd) {
                    hch[j + 1] = hch[j];
                    hd[j + 1] = hd[j];
                    --j;
                }
                hch[j + 1] = kc;
                hd[j + 1] = kd;
            }
            for (int i = 0; i < nh; ++i) {
                stack[sp++] = hch[i];
            }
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
    int64_t v_begin,
    int64_t v_end,
    const double* hemi,
    int32_t n_rays,
    double normal_eps,
    double* sky_out
) {
    const double inv_rays = 1.0 / static_cast<double>(n_rays);
    constexpr double T_MIN = 1e-6;
    int32_t last_front_arr[64];
    int32_t last_back_arr[64];
    for (int i = 0; i < 64; ++i) {
        last_front_arr[i] = -1;
        last_back_arr[i] = -1;
    }

    for (int64_t vi = v_begin; vi < v_end; ++vi) {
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
        const float ox = static_cast<float>(orig.x);
        const float oy = static_cast<float>(orig.y);
        const float oz = static_cast<float>(orig.z);
        const double o_l1_d = std::fabs(orig.x) + std::fabs(orig.y) + std::fabs(orig.z);
        const bool orig_ok_f32 = o_l1_d < 1e4;
        const float o_l1 = static_cast<float>(o_l1_d);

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
        for (int32_t r = 0; r < n_rays; ++r) {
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
            int32_t& lf = last_front_arr[r & 63];
            int32_t& lb = last_back_arr[r & 63];
            if (!solid_hit_avx2(view, orig, dir, ox, oy, oz, o_l1, orig_ok_f32, T_MIN, lf, lb)) {
                ++open_sky;
            }
        }
        sky_out[vi] = static_cast<double>(open_sky) * inv_rays;
    }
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
    const CompactTri* tdata = view.tris;
    const ONode* odata = view.onodes;
    const LeafSpan* ldata = view.leaves;
    const LeafOct* octdata = view.octs;

    const float ox = static_cast<float>(orig.x);
    const float oy = static_cast<float>(orig.y);
    const float oz = static_cast<float>(orig.z);
    const double o_l1_d = std::fabs(orig.x) + std::fabs(orig.y) + std::fabs(orig.z);
    const double invd0 = std::fabs(dir.x) > 1e-18 ? 1.0 / dir.x : (dir.x < 0.0 ? -1e18 : 1e18);
    const double invd1 = std::fabs(dir.y) > 1e-18 ? 1.0 / dir.y : (dir.y < 0.0 ? -1e18 : 1e18);
    const double invd2 = std::fabs(dir.z) > 1e-18 ? 1.0 / dir.z : (dir.z < 0.0 ? -1e18 : 1e18);

    const __m256 vox = _mm256_set1_ps(ox);
    const __m256 voy = _mm256_set1_ps(oy);
    const __m256 voz = _mm256_set1_ps(oz);
    const __m256 vix = _mm256_set1_ps(static_cast<float>(invd0));
    const __m256 viy = _mm256_set1_ps(static_cast<float>(invd1));
    const __m256 viz = _mm256_set1_ps(static_cast<float>(invd2));
    const __m256 vdx = _mm256_set1_ps(static_cast<float>(dir.x));
    const __m256 vdy = _mm256_set1_ps(static_cast<float>(dir.y));
    const __m256 vdz = _mm256_set1_ps(static_cast<float>(dir.z));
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
                if (hit_leaf_oct_any_avx2(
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
                if (hit_tri_ray_exact(tdata[i], orig, dir, t_min, t_max, two_sided, compensated_dot, inclusive_max)) {
                    last_hit = i;
                    return true;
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

        if (has_tmax) tmax = _mm256_min_ps(tmax, vtmax);
        const __m256 tmax_abs = _mm256_andnot_ps(vsign, tmax);
        const __m256 tmax_pad = _mm256_add_ps(_mm256_add_ps(tmax, _mm256_mul_ps(tmax_abs, v2e4)), vabs);
        uint32_t mask = static_cast<uint32_t>(_mm256_movemask_ps(_mm256_cmp_ps(tmax_pad, tmin, _CMP_GE_OQ))) &
                        static_cast<uint32_t>(on.valid_mask);
        if (!mask) continue;
        if ((mask & (mask - 1u)) == 0u) {
            unsigned long idx = 0;
            _BitScanForward(&idx, mask);
            stack[sp++] = on.child[idx];
            continue;
        }
        alignas(32) float dists[8];
        _mm256_store_ps(dists, tmin);
        int32_t hch[8];
        float hd[8];
        int nh = 0;
        while (mask) {
            unsigned long c = 0;
            _BitScanForward(&c, mask);
            mask &= mask - 1u;
            hch[nh] = on.child[c];
            hd[nh++] = dists[c];
        }
        if (nh == 2) {
            if (hd[0] < hd[1]) {
                stack[sp++] = hch[1];
                stack[sp++] = hch[0];
            } else {
                stack[sp++] = hch[0];
                stack[sp++] = hch[1];
            }
        } else {
            for (int i = 1; i < nh; ++i) {
                const int32_t kc = hch[i];
                const float kd = hd[i];
                int j = i - 1;
                while (j >= 0 && hd[j] < kd) {
                    hch[j + 1] = hch[j];
                    hd[j + 1] = hd[j];
                    --j;
                }
                hch[j + 1] = kc;
                hd[j + 1] = kd;
            }
            for (int i = 0; i < nh; ++i) {
                stack[sp++] = hch[i];
            }
        }
    }
    return false;
}

}  // namespace dsff_sky

#endif
