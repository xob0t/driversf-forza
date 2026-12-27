#pragma once

#include "accel.h"

#include <cmath>
#include <cstddef>
#include <cstdint>
#include <limits>

#if defined(__SSE2__) || defined(_M_X64) || (defined(_M_IX86_FP) && _M_IX86_FP >= 2) || defined(__wasm_simd128__)
#include <emmintrin.h>
#define DSFF_SKY_HAS_SSE2 1
#else
#define DSFF_SKY_HAS_SSE2 0
#endif

#if (defined(_MSC_VER) && defined(_M_X64)) || ((defined(__GNUC__) || defined(__clang__)) && defined(__x86_64__))
#define DSFF_HAS_X64_AVX2_DISPATCH 1
#else
#define DSFF_HAS_X64_AVX2_DISPATCH 0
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

// Exact IEEE-754 float32 reciprocal for BVH slab tests: maps ±0.0 to +inf (matching
// non-negative quadrant classification `d < 0.0`) and preserves ±inf when |1/d| overflows
// float32, avoiding artificial 1e18 truncation on axis-parallel and near-parallel rays.
inline float safe_inv_dir(double d) {
    constexpr float inf = std::numeric_limits<float>::infinity();
    if (d == 0.0) return inf;
    const double inv = 1.0 / d;
    if (!std::isfinite(inv)) return (d < 0.0) ? -inf : inf;
    return static_cast<float>(inv);
}

// Smooth right-handed orthonormal tangent basis (Duff et al. 2017 / Frisvad 2012)
// with its single singularity at n = (0, -1, 0), where no cosine-hemisphere ray
// points above the horizon (d_y <= 0). For n_y < 0, evaluates 1 + n_y = (n_x^2 + n_z^2) / (1 - n_y)
// to avoid catastrophic cancellation near n_y = -1. Matches vertices._tangent_basis IEEE-754 order.
inline void build_tangent_basis(
    double nx, double ny, double nz,
    double& tx, double& ty, double& tz,
    double& btx, double& bty, double& btz
) {
    if (ny >= 0.0) {
        const double a = -1.0 / (1.0 + ny);
        const double b = (nx * nz) * a;
        tx = 1.0 + (nx * nx) * a;
        ty = -nx;
        tz = b;
        btx = -b;
        bty = nz;
        btz = -(1.0 + (nz * nz) * a);
    } else {
        const double r2 = nx * nx + nz * nz;
        if (r2 > 1e-24) {
            const double a = -(1.0 - ny) / r2;
            const double b = (nx * nz) * a;
            tx = 1.0 + (nx * nx) * a;
            ty = -nx;
            tz = b;
            btx = -b;
            bty = nz;
            btz = -(1.0 + (nz * nz) * a);
        } else {
            tx = 1.0;
            ty = 0.0;
            tz = 0.0;
            btx = 0.0;
            bty = 0.0;
            btz = 1.0;
        }
    }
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

inline double dot3_comp(Vec3 a, Vec3 b) {
    return neumaier3(a.x * b.x, a.y * b.y, a.z * b.z);
}

// Hot 72-byte triangle for exact Möller-Trumbore confirmation.
// Cold vertex B/C coordinates live in separate TriBC array (only read by transformed hub-frame queries).
struct CompactTri {
    Vec3 a, e1, e2;
};

struct TriBC {
    Vec3 b, c;
};

struct LeafSpan {
    int32_t start;
    int32_t count;
    int32_t quad_idx;  // >= 0: LeafQuad (SSE2) or LeafOct (AVX2) index; < 0: exact loop
};

// 4-triangle SoA float32 leaf for conservative SSE2/WASM-SIMD128 pre-filtering (all loads use _mm_loadu_ps).
// Phase-1 plane-distance fields (nx, ny, nz, d_plane, det_tol, leaf_a_l1) come first.
struct LeafQuad {
    float nx[4], ny[4], nz[4];
    float d_plane[4];  // a . n
    float det_tol[4];  // 2e-6 * e1_l1 * e2_l1 + 1e-11
    float ax[4], ay[4], az[4];
    float uv_scale[4];  // 2e-6 * max(e1_l1, e2_l1)
    float e2x[4], e2y[4], e2z[4];
    float e1x[4], e1y[4], e1z[4];
    float leaf_a_l1;
    int32_t start;
};

// 8-triangle SoA float32 leaf for conservative AVX2 pre-filtering (448 bytes total, 160-byte Phase 1;
// stored in PodBuf via realloc so no over-alignment; all SIMD loads use _mm256_loadu_ps).
struct LeafOct {
    float nx[8], ny[8], nz[8];
    float d_plane[8];  // a . n
    float det_tol[8];  // 2e-6 * e1_l1 * e2_l1 + 1e-11
    float ax[8], ay[8], az[8];
    float uv_scale[8];  // 2e-6 * max(e1_l1, e2_l1)
    float e2x[8], e2y[8], e2z[8];
    float e1x[8], e1y[8], e1z[8];
    float leaf_a_l1;
    int32_t start;
};

// 4-wide BVH node with conservative float32 child AABBs (SoA; all loads use _mm_loadu_ps).
// child[k] >= 0: internal QNode index; < 0 (and != CHILD_EMPTY): leaf ~child[k] in leaves[].
struct QNode {
    float lx[4], hx[4];
    float ly[4], hy[4];
    float lz[4], hz[4];
    int32_t child[4];
    int32_t valid_mask;
};

// 8-wide BVH node with conservative float32 child AABBs (SoA, 256 bytes, 32-byte-offset float[8] arrays;
// stored in PodBuf via realloc so no over-alignment; all SIMD loads use _mm256_loadu_ps).
struct ONode {
    float hy[8];
    float lx[8], hx[8];
    float ly[8];
    float lz[8], hz[8];
    int32_t child[8];
    int32_t valid_mask;
    int32_t n_children;
};

static_assert(offsetof(ONode, hy) % 32 == 0, "ONode::hy must be 32-byte aligned");
static_assert(offsetof(ONode, lx) % 32 == 0, "ONode::lx must be 32-byte aligned");
static_assert(offsetof(ONode, hx) % 32 == 0, "ONode::hx must be 32-byte aligned");
static_assert(offsetof(ONode, ly) % 32 == 0, "ONode::ly must be 32-byte aligned");
static_assert(offsetof(ONode, lz) % 32 == 0, "ONode::lz must be 32-byte aligned");
static_assert(offsetof(ONode, hz) % 32 == 0, "ONode::hz must be 32-byte aligned");
static_assert(offsetof(LeafOct, nx) % 32 == 0, "LeafOct::nx must be 32-byte aligned");
static_assert(offsetof(LeafOct, e1z) % 32 == 0, "LeafOct::e1z must be 32-byte aligned");

constexpr int32_t CHILD_EMPTY = INT32_MIN;

struct SkyBvhView {
    const CompactTri* tris;
    const TriBC* tri_bc;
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

inline bool hit_tri_ray_exact_hub(
    const CompactTri& t,
    const TriBC& bc,
    Vec3 orig_hub,
    Vec3 dir_hub,
    Vec3 hub,
    double side,
    double t_min,
    double t_max,
    bool two_sided,
    bool compensated_dot,
    bool inclusive_max
) {
    const Vec3 a{(t.a.x - hub.x) * side, t.a.y - hub.y, (t.a.z - hub.z) * side};
    const Vec3 b{(bc.b.x - hub.x) * side, bc.b.y - hub.y, (bc.b.z - hub.z) * side};
    const Vec3 c{(bc.c.x - hub.x) * side, bc.c.y - hub.y, (bc.c.z - hub.z) * side};
    const Vec3 e1 = sub3(b, a);
    const Vec3 e2 = sub3(c, a);
    const Vec3 pvec = cross3(dir_hub, e2);
    const double det = compensated_dot ? dot3_comp(e1, pvec) : dot3(e1, pvec);
    if (two_sided) {
        if (!(std::fabs(det) >= 1e-12)) return false;
    } else {
        if (!(det > 1e-12)) return false;
    }
    const double inv_det = 1.0 / det;
    const Vec3 tvec = sub3(orig_hub, a);
    const double u = inv_det * (compensated_dot ? dot3_comp(tvec, pvec) : dot3(tvec, pvec));
    if (!(u >= 0.0 && u <= 1.0)) return false;
    const Vec3 qvec = cross3(tvec, e1);
    const double v = inv_det * (compensated_dot ? dot3_comp(dir_hub, qvec) : dot3(dir_hub, qvec));
    if (!(v >= 0.0 && u + v <= 1.0)) return false;
    const double dist = inv_det * (compensated_dot ? dot3_comp(e2, qvec) : dot3(e2, qvec));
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
    double& max_tb
) {
    const __m128 vnx = _mm_loadu_ps(lq.nx);
    const __m128 vny = _mm_loadu_ps(lq.ny);
    const __m128 vnz = _mm_loadu_ps(lq.nz);
    const __m128 ndot = _mm_add_ps(
        _mm_add_ps(_mm_mul_ps(vdx, vnx), _mm_mul_ps(vdy, vny)),
        _mm_mul_ps(vdz, vnz)
    );
    const __m128 vzero = _mm_setzero_ps();
    const __m128 det = _mm_sub_ps(vzero, ndot);
    const __m128 abs_det = _mm_andnot_ps(vsign, det);
    const __m128 det_tol = _mm_loadu_ps(lq.det_tol);
    const __m128 valid = _mm_cmpgt_ps(det_tol, vzero);
    const __m128 uncertain = _mm_and_ps(valid, _mm_cmple_ps(abs_det, det_tol));
    __m128 m = _mm_and_ps(valid, _mm_cmpgt_ps(abs_det, det_tol));
    if (_mm_movemask_ps(m)) {
        // Phase 1: plane-distance & min_tf/max_tb cull using precomputed d_plane = a . n
        // without loading ax/ay/az/e2/e1 cache lines.
        const __m128 det_sign = _mm_and_ps(det, vsign);
        const __m128 on_dot = _mm_add_ps(
            _mm_add_ps(_mm_mul_ps(vox, vnx), _mm_mul_ps(voy, vny)),
            _mm_mul_ps(voz, vnz)
        );
        const __m128 dist = _mm_xor_ps(_mm_sub_ps(on_dot, _mm_loadu_ps(lq.d_plane)), det_sign);
        const __m128 oa_l1 = _mm_add_ps(vo_l1, _mm_set1_ps(lq.leaf_a_l1));
        const __m128 pos_upper = _mm_add_ps(oa_l1, oa_l1);
        const __m128 v1e11 = _mm_set1_ps(1e-11f);
        const __m128 t_tol = _mm_add_ps(_mm_mul_ps(pos_upper, det_tol), v1e11);
        m = _mm_and_ps(m, _mm_cmpge_ps(dist, _mm_sub_ps(vzero, t_tol)));
        if (min_tf < 1e4) {
            const __m128 vf = _mm_set1_ps(static_cast<float>(min_tf));
            const __m128 f_lim = _mm_add_ps(_mm_mul_ps(vf, _mm_add_ps(abs_det, det_tol)), t_tol);
            const __m128 is_front_m = _mm_cmpgt_ps(det, vzero);
            m = _mm_and_ps(m, _mm_or_ps(_mm_andnot_ps(is_front_m, m), _mm_cmple_ps(dist, f_lim)));
        }
        if (max_tb > 0.0 && max_tb < 1e4) {
            const __m128 vb = _mm_set1_ps(static_cast<float>(max_tb));
            const __m128 b_lim = _mm_sub_ps(_mm_mul_ps(vb, _mm_sub_ps(abs_det, det_tol)), t_tol);
            const __m128 is_back_m = _mm_cmplt_ps(det, vzero);
            m = _mm_and_ps(m, _mm_or_ps(_mm_andnot_ps(is_back_m, m), _mm_cmpge_ps(dist, b_lim)));
        }
        if (_mm_movemask_ps(m)) {
            const __m128 tvx = _mm_sub_ps(vox, _mm_loadu_ps(lq.ax));
            const __m128 tvy = _mm_sub_ps(voy, _mm_loadu_ps(lq.ay));
            const __m128 tvz = _mm_sub_ps(voz, _mm_loadu_ps(lq.az));
            const __m128 e2x = _mm_loadu_ps(lq.e2x);
            const __m128 e2y = _mm_loadu_ps(lq.e2y);
            const __m128 e2z = _mm_loadu_ps(lq.e2z);
            const __m128 px = _mm_sub_ps(_mm_mul_ps(vdy, e2z), _mm_mul_ps(vdz, e2y));
            const __m128 py = _mm_sub_ps(_mm_mul_ps(vdz, e2x), _mm_mul_ps(vdx, e2z));
            const __m128 pz = _mm_sub_ps(_mm_mul_ps(vdx, e2y), _mm_mul_ps(vdy, e2x));
            const __m128 u = _mm_xor_ps(
                _mm_add_ps(_mm_add_ps(_mm_mul_ps(tvx, px), _mm_mul_ps(tvy, py)), _mm_mul_ps(tvz, pz)),
                det_sign
            );
            const __m128 uv_tol = _mm_add_ps(_mm_add_ps(_mm_mul_ps(pos_upper, _mm_loadu_ps(lq.uv_scale)), det_tol), v1e11);
            m = _mm_and_ps(m, _mm_cmpge_ps(u, _mm_sub_ps(vzero, uv_tol)));
            m = _mm_and_ps(m, _mm_cmple_ps(u, _mm_add_ps(abs_det, uv_tol)));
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
                m = _mm_and_ps(m, _mm_cmpge_ps(v, _mm_sub_ps(vzero, uv_tol)));
                m = _mm_and_ps(m, _mm_cmple_ps(_mm_add_ps(u, v), _mm_add_ps(abs_det, _mm_add_ps(uv_tol, uv_tol))));
            }
        }
    }
    const int mask = _mm_movemask_ps(_mm_or_ps(m, uncertain));
    if (!mask) return false;

    for (int k = 0; k < 4; ++k) {
        if (mask & (1 << k)) {
            const int32_t ti = lq.start + k;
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
    }
    return false;
}
#endif

bool cpu_has_avx2();

#if DSFF_HAS_X64_AVX2_DISPATCH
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
);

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
    float f_tmin_cert,
    float f_tmax_cert,
    bool can_f32_leaf,
    bool two_sided,
    bool compensated_dot,
    bool inclusive_max,
    int32_t& last_hit
);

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
);
#endif

}  // namespace dsff_sky
