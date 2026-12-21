#pragma once

#include "accel.h"

#include <cmath>
#include <cstdint>

#if defined(__SSE2__) || defined(_M_X64) || (defined(_M_IX86_FP) && _M_IX86_FP >= 2) || defined(__wasm_simd128__)
#include <emmintrin.h>
#define DSFF_SKY_HAS_SSE2 1
#else
#define DSFF_SKY_HAS_SSE2 0
#endif

namespace dsff_sky {

struct Vec3 {
    double x, y, z;
};

inline Vec3 sub3(Vec3 a, Vec3 b) { return {a.x - b.x, a.y - b.y, a.z - b.z}; }

inline Vec3 cross3(Vec3 a, Vec3 b) {
    return {
        a.y * b.z - a.z * b.y,
        a.z * b.x - a.x * b.z,
        a.x * b.y - a.y * b.x,
    };
}

inline double dot3(Vec3 a, Vec3 b) { return a.x * b.x + a.y * b.y + a.z * b.z; }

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

inline double dot3_comp(Vec3 a, Vec3 b) {
    return neumaier3(a.x * b.x, a.y * b.y, a.z * b.z);
}

struct CompactTri {
    Vec3 a, e1, e2;
    Vec3 n;
    double n_tol;
};

struct LeafSpan {
    int32_t start;
    int32_t count;
    int32_t quad_idx;  // >= 0: LeafQuad (SSE2) or LeafOct (AVX2) index; < 0: exact loop
};

// 4-triangle SoA float32 leaf for conservative SSE2/WASM-SIMD128 pre-filtering.
struct alignas(16) LeafQuad {
    float nx[4], ny[4], nz[4];
    float det_tol[4];
    float ax[4], ay[4], az[4];
    float e2x[4], e2y[4], e2z[4];
    float a_l1[4];
    float e2_l1[4];
    float e1x[4], e1y[4], e1z[4];
    float e1_l1[4];
    int32_t tri_idx[4];
};

// 8-triangle SoA float32 leaf for conservative AVX2 pre-filtering.
struct alignas(32) LeafOct {
    float nx[8], ny[8], nz[8];
    float det_tol[8];
    float ax[8], ay[8], az[8];
    float e2x[8], e2y[8], e2z[8];
    float a_l1[8];
    float e2_l1[8];
    float e1x[8], e1y[8], e1z[8];
    float e1_l1[8];
    int32_t tri_idx[8];
};

// 4-wide BVH node with conservative float32 child AABBs (SoA).
// child[k] >= 0: internal QNode index; < 0 (and != CHILD_EMPTY): leaf ~child[k] in leaves[].
struct alignas(16) QNode {
    float lx[4], hx[4];
    float ly[4], hy[4];
    float lz[4], hz[4];
    int32_t child[4];
    int32_t valid_mask;
};

// 8-wide BVH node with conservative float32 child AABBs (SoA) for AVX2 single-ray traversal.
struct alignas(32) ONode {
    float lx[8], hx[8];
    float ly[8], hy[8];
    float lz[8], hz[8];
    int32_t child[8];
    int32_t valid_mask;
};

constexpr int32_t CHILD_EMPTY = INT32_MIN;

struct SkyBvhView {
    const CompactTri* tris;
    int64_t n_tris;
    const ONode* onodes;
    const LeafSpan* leaves;
    const LeafOct* octs;
    int32_t root;
};

inline bool hit_tri_signed(
    const CompactTri& t, Vec3 orig, Vec3 dir, double t_min, double& dist_out, bool& is_front
) {
    const Vec3 pvec = cross3(dir, t.e2);
    const double det = dot3(t.e1, pvec);
    if (!(std::fabs(det) > 1e-12)) return false;
    const double inv_det = 1.0 / det;
    const Vec3 tvec = sub3(orig, t.a);
    const double u = dot3(tvec, pvec) * inv_det;
    if (u < 0.0 || u > 1.0) return false;
    const Vec3 qvec = cross3(tvec, t.e1);
    const double v = dot3(dir, qvec) * inv_det;
    if (v < 0.0 || u + v > 1.0) return false;
    const double dist = dot3(t.e2, qvec) * inv_det;
    if (dist < t_min) return false;
    dist_out = dist;
    is_front = (det > 0.0);
    return true;
}

inline bool hit_tri_ray_exact(
    const CompactTri& t,
    Vec3 orig,
    Vec3 dir,
    double t_min,
    double t_max,
    bool two_sided,
    bool compensated_dot,
    bool inclusive_max
) {
    const Vec3 pvec = cross3(dir, t.e2);
    const double det = compensated_dot ? dot3_comp(t.e1, pvec) : dot3(t.e1, pvec);
    if (two_sided) {
        if (!(std::fabs(det) >= 1e-12)) return false;
    } else {
        if (!(det > 1e-12)) return false;
    }
    const double inv_det = 1.0 / det;
    const Vec3 tvec = sub3(orig, t.a);
    const double u = inv_det * (compensated_dot ? dot3_comp(tvec, pvec) : dot3(tvec, pvec));
    if (!(u >= 0.0 && u <= 1.0)) return false;
    const Vec3 qvec = cross3(tvec, t.e1);
    const double v = inv_det * (compensated_dot ? dot3_comp(dir, qvec) : dot3(dir, qvec));
    if (!(v >= 0.0 && u + v <= 1.0)) return false;
    const double dist = inv_det * (compensated_dot ? dot3_comp(t.e2, qvec) : dot3(t.e2, qvec));
    if (!(dist > t_min)) return false;
    return inclusive_max ? (dist <= t_max) : (dist < t_max);
}

#if DSFF_SKY_HAS_SSE2
inline bool hit_leaf_quad_sse2(
    const LeafQuad& lq,
    const CompactTri* tdata,
    Vec3 orig,
    Vec3 dir,
    __m128 vox,
    __m128 voy,
    __m128 voz,
    __m128 vdx,
    __m128 vdy,
    __m128 vdz,
    __m128 vo_l1,
    __m128 vsign,
    double t_min,
    double& min_tf,
    double& max_tb,
    int32_t& last_front,
    int32_t& last_back
) {
    const __m128 ndot = _mm_add_ps(
        _mm_add_ps(_mm_mul_ps(vdx, _mm_loadu_ps(lq.nx)), _mm_mul_ps(vdy, _mm_loadu_ps(lq.ny))),
        _mm_mul_ps(vdz, _mm_loadu_ps(lq.nz))
    );
    const __m128 det = _mm_sub_ps(_mm_setzero_ps(), ndot);
    const __m128 abs_det = _mm_andnot_ps(vsign, det);
    const __m128 det_tol = _mm_loadu_ps(lq.det_tol);
    const __m128 vzero = _mm_setzero_ps();
    const __m128 valid = _mm_cmpgt_ps(det_tol, vzero);
    const __m128 uncertain = _mm_and_ps(valid, _mm_cmple_ps(abs_det, det_tol));
    __m128 m = _mm_and_ps(valid, _mm_cmpgt_ps(abs_det, det_tol));
    if (_mm_movemask_ps(m)) {
        const __m128 det_sign = _mm_and_ps(det, vsign);
        const __m128 e2x = _mm_loadu_ps(lq.e2x);
        const __m128 e2y = _mm_loadu_ps(lq.e2y);
        const __m128 e2z = _mm_loadu_ps(lq.e2z);
        const __m128 px = _mm_sub_ps(_mm_mul_ps(vdy, e2z), _mm_mul_ps(vdz, e2y));
        const __m128 py = _mm_sub_ps(_mm_mul_ps(vdz, e2x), _mm_mul_ps(vdx, e2z));
        const __m128 pz = _mm_sub_ps(_mm_mul_ps(vdx, e2y), _mm_mul_ps(vdy, e2x));

        const __m128 tvx = _mm_sub_ps(vox, _mm_loadu_ps(lq.ax));
        const __m128 tvy = _mm_sub_ps(voy, _mm_loadu_ps(lq.ay));
        const __m128 tvz = _mm_sub_ps(voz, _mm_loadu_ps(lq.az));
        const __m128 u = _mm_xor_ps(
            _mm_add_ps(_mm_add_ps(_mm_mul_ps(tvx, px), _mm_mul_ps(tvy, py)), _mm_mul_ps(tvz, pz)),
            det_sign
        );

        const __m128 tv_l1 = _mm_add_ps(
            _mm_add_ps(_mm_andnot_ps(vsign, tvx), _mm_andnot_ps(vsign, tvy)),
            _mm_andnot_ps(vsign, tvz)
        );
        const __m128 pos_scale = _mm_add_ps(_mm_add_ps(tv_l1, _mm_loadu_ps(lq.a_l1)), vo_l1);
        const __m128 v1e5 = _mm_set1_ps(1e-5f);
        const __m128 v1e11 = _mm_set1_ps(1e-11f);
        const __m128 e2_l1 = _mm_loadu_ps(lq.e2_l1);
        const __m128 u_tol = _mm_add_ps(_mm_add_ps(_mm_mul_ps(_mm_mul_ps(v1e5, pos_scale), e2_l1), det_tol), v1e11);

        m = _mm_and_ps(m, _mm_cmpge_ps(u, _mm_sub_ps(vzero, u_tol)));
        m = _mm_and_ps(m, _mm_cmple_ps(u, _mm_add_ps(abs_det, u_tol)));
        if (_mm_movemask_ps(m)) {
            const __m128 e1x = _mm_loadu_ps(lq.e1x);
            const __m128 e1y = _mm_loadu_ps(lq.e1y);
            const __m128 e1z = _mm_loadu_ps(lq.e1z);
            const __m128 qx = _mm_sub_ps(_mm_mul_ps(tvy, e1z), _mm_mul_ps(tvz, e1y));
            const __m128 qy = _mm_sub_ps(_mm_mul_ps(tvz, e1x), _mm_mul_ps(tvx, e1z));
            const __m128 qz = _mm_sub_ps(_mm_mul_ps(tvx, e1y), _mm_mul_ps(tvy, e1x));
            const __m128 v = _mm_xor_ps(
                _mm_add_ps(_mm_add_ps(_mm_mul_ps(vdx, qx), _mm_mul_ps(vdy, qy)), _mm_mul_ps(vdz, qz)),
                det_sign
            );

            const __m128 e1_l1 = _mm_loadu_ps(lq.e1_l1);
            const __m128 v_tol = _mm_add_ps(_mm_add_ps(_mm_mul_ps(_mm_mul_ps(v1e5, pos_scale), e1_l1), det_tol), v1e11);
            m = _mm_and_ps(m, _mm_cmpge_ps(v, _mm_sub_ps(vzero, v_tol)));
            m = _mm_and_ps(m, _mm_cmple_ps(_mm_add_ps(u, v), _mm_add_ps(abs_det, _mm_add_ps(u_tol, v_tol))));
            if (_mm_movemask_ps(m)) {
                const __m128 dist = _mm_xor_ps(
                    _mm_add_ps(_mm_add_ps(_mm_mul_ps(e2x, qx), _mm_mul_ps(e2y, qy)), _mm_mul_ps(e2z, qz)),
                    det_sign
                );
                const __m128 t_tol = _mm_add_ps(_mm_mul_ps(_mm_mul_ps(_mm_mul_ps(v1e5, pos_scale), e1_l1), e2_l1), v1e11);
                m = _mm_and_ps(m, _mm_cmpge_ps(dist, _mm_sub_ps(vzero, t_tol)));
            }
        }
    }
    const int mask = _mm_movemask_ps(_mm_or_ps(m, uncertain));
    if (!mask) return false;

    for (int k = 0; k < 4; ++k) {
        if (mask & (1 << k)) {
            const int32_t ti = lq.tri_idx[k];
            double d = 0.0;
            bool is_front = false;
            if (ti >= 0 && hit_tri_signed(tdata[ti], orig, dir, t_min, d, is_front)) {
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
    }
    return false;
}
#endif

bool cpu_has_avx2();

#if defined(_MSC_VER) && defined(_M_X64)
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
);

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
);
#endif

}  // namespace dsff_sky
