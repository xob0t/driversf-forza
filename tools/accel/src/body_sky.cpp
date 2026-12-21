#include "accel.h"

#include <algorithm>
#include <atomic>
#include <cmath>
#include <limits>

#if defined(__SSE2__) || defined(_M_X64) || (defined(_M_IX86_FP) && _M_IX86_FP >= 2) || defined(__wasm_simd128__)
#include <emmintrin.h>
#define DSFF_HAS_SSE2 1
#else
#define DSFF_HAS_SSE2 0
#endif

#if !defined(__EMSCRIPTEN__)
#if defined(_WIN32)
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#define DSFF_HAS_THREADS 1
#else
#include <pthread.h>
#define DSFF_HAS_THREADS 1
#endif
#else
#define DSFF_HAS_THREADS 0
#endif

// Solid entry-before-exit cosine-weighted sky visibility for vehicle bodies (#597, #895).
// For each vertex (p, n), traces cosine-weighted hemisphere rays `hemi` (n_rays, 3)
// from origin `p + normal_eps * unit(n)`. Rays with d.y <= 0 hit the ground plane (0);
// rays with d.y > 0 are occluded iff they enter a front face (det > 1e-12) and later
// exit a back face (det < -1e-12) with min_t_front < max_t_back (both >= 1e-6). This
// ignores coarse inward-facing underside/inner liners poking outside curved outer skins
// (lone front hits with open sky beyond, or grazing backface then poking liner [B, F])
// while preserving occlusion from every real solid occluder ([F, B]).
// Exact bit-for-bit parity with forza2dsf.vertices._body_sky_py: the BVH4 float32 boxes
// and float32 4-triangle leaf pre-filter are strictly conservative pruning filters; every
// surviving triangle is tested with exact double-precision Moller-Trumbore.

namespace {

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

struct Aabb {
    double lo[3], hi[3];

    static Aabb empty() { return {{1e300, 1e300, 1e300}, {-1e300, -1e300, -1e300}}; }

    void grow(Vec3 p) {
        if (p.x < lo[0]) lo[0] = p.x;
        if (p.y < lo[1]) lo[1] = p.y;
        if (p.z < lo[2]) lo[2] = p.z;
        if (p.x > hi[0]) hi[0] = p.x;
        if (p.y > hi[1]) hi[1] = p.y;
        if (p.z > hi[2]) hi[2] = p.z;
    }

    void grow(const Aabb& b) {
        for (int a = 0; a < 3; ++a) {
            if (b.lo[a] < lo[a]) lo[a] = b.lo[a];
            if (b.hi[a] > hi[a]) hi[a] = b.hi[a];
        }
    }

    double half_area() const {
        const double dx = hi[0] - lo[0];
        const double dy = hi[1] - lo[1];
        const double dz = hi[2] - lo[2];
        if (dx < 0.0 || dy < 0.0 || dz < 0.0) return 0.0;
        return dx * dy + dy * dz + dz * dx;
    }
};

struct FAabb {
    float lo[3], hi[3];

    static FAabb empty() { return {{1e30f, 1e30f, 1e30f}, {-1e30f, -1e30f, -1e30f}}; }

    void grow(const FAabb& b) {
        for (int a = 0; a < 3; ++a) {
            if (b.lo[a] < lo[a]) lo[a] = b.lo[a];
            if (b.hi[a] > hi[a]) hi[a] = b.hi[a];
        }
    }

    float half_area() const {
        const float dx = hi[0] - lo[0];
        const float dy = hi[1] - lo[1];
        const float dz = hi[2] - lo[2];
        if (dx < 0.0f || dy < 0.0f || dz < 0.0f) return 0.0f;
        return dx * dy + dy * dz + dz * dx;
    }
};

struct BuildTri {
    Vec3 a, e1, e2;
    float c[3];
    FAabb fbox;
    Aabb box;
};

struct CompactTri {
    Vec3 a, e1, e2;
    Vec3 n;        // cross3(e1, e2): det = -dot(dir, n) up to rounding
    double n_tol;  // conservative backface rejection threshold
};

struct BvhNode {
    Aabb box;
    int32_t left;   // >= 0: left child index (right = left + 1); < 0: leaf
    int32_t start;  // leaf range start in compact_tris[]
    int32_t count;  // leaf triangle count
};

// 4-triangle SoA float32 leaf for conservative SSE2 pre-filtering before exact double check.
// Ordered hot-to-cold: backface test (nx, ny, nz, det_tol) sits in the first 64-byte cache line.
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

struct LeafSpan {
    int32_t start;
    int32_t count;
    int32_t quad_idx;  // >= 0: LeafQuad index for SSE2 pre-filter; < 0: exact loop
};

// 4-wide BVH node with conservative float32 child AABBs (SoA for SSE2 4-box test).
// child[k] >= 0: internal QNode index; < 0 (and != INT32_MIN): leaf ~child[k] in leaves[];
// valid_mask has bit k set iff child[k] != QCHILD_EMPTY.
struct alignas(16) QNode {
    float lx[4], hx[4];
    float ly[4], hy[4];
    float lz[4], hz[4];
    int32_t child[4];
    int32_t valid_mask;
};

constexpr int32_t QCHILD_EMPTY = INT32_MIN;

inline float f32_lo(double v) {
    float f = static_cast<float>(v);
    if (static_cast<double>(f) > v) f = std::nextafter(f, -std::numeric_limits<float>::infinity());
    return std::nextafter(f, -std::numeric_limits<float>::infinity());
}

inline float f32_hi(double v) {
    float f = static_cast<float>(v);
    if (static_cast<double>(f) < v) f = std::nextafter(f, std::numeric_limits<float>::infinity());
    return std::nextafter(f, std::numeric_limits<float>::infinity());
}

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

#if DSFF_HAS_SSE2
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
    // Exact det = -dot(dir, n). Unused lanes have det_tol = -1.0f (< 0).
    const __m128 ndot = _mm_add_ps(
        _mm_add_ps(_mm_mul_ps(vdx, _mm_loadu_ps(lq.nx)), _mm_mul_ps(vdy, _mm_loadu_ps(lq.ny))),
        _mm_mul_ps(vdz, _mm_loadu_ps(lq.nz))
    );
    const __m128 det = _mm_sub_ps(_mm_setzero_ps(), ndot);
    const __m128 abs_det = _mm_andnot_ps(vsign, det);
    const __m128 det_tol = _mm_loadu_ps(lq.det_tol);
    const __m128 vzero = _mm_setzero_ps();
    const __m128 valid = _mm_cmpgt_ps(det_tol, vzero);
    // Keep lanes where |det| <= det_tol unconditionally so sign flips near parallel never prune exact hits.
    const __m128 uncertain = _mm_and_ps(valid, _mm_cmple_ps(abs_det, det_tol));
    __m128 m = _mm_and_ps(valid, _mm_cmpgt_ps(abs_det, det_tol));
    if (_mm_movemask_ps(m)) {
        const __m128 det_sign = _mm_and_ps(det, vsign);
        const __m128 e2x = _mm_loadu_ps(lq.e2x);
        const __m128 e2y = _mm_loadu_ps(lq.e2y);
        const __m128 e2z = _mm_loadu_ps(lq.e2z);
        // pvec = cross(dir, e2)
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

struct SkyBvh {
    PodBuf<CompactTri> tris;
    PodBuf<BvhNode> nodes;
    PodBuf<QNode> qnodes;
    PodBuf<LeafSpan> leaves;
    PodBuf<LeafQuad> quads;
    int32_t root = QCHILD_EMPTY;

    void destroy() {
        tris.destroy();
        nodes.destroy();
        qnodes.destroy();
        leaves.destroy();
        quads.destroy();
    }

    bool build(const double* raw_tris, int64_t n_tris) {
        if (n_tris <= 0) return true;
        PodBuf<BuildTri> btris;
        PodBuf<int32_t> order;
        if (!btris.reserve(n_tris) || !order.reserve(n_tris)) {
            btris.destroy();
            order.destroy();
            return false;
        }
        for (int64_t i = 0; i < n_tris; ++i) {
            const double* p = raw_tris + i * 9;
            bool ok = true;
            for (int k = 0; k < 9; ++k) {
                if (!std::isfinite(p[k])) {
                    ok = false;
                    break;
                }
            }
            if (!ok) continue;
            const Vec3 a{p[0], p[1], p[2]};
            const Vec3 b{p[3], p[4], p[5]};
            const Vec3 c{p[6], p[7], p[8]};
            Aabb box = Aabb::empty();
            box.grow(a);
            box.grow(b);
            box.grow(c);
            FAabb fbox{
                {static_cast<float>(box.lo[0]), static_cast<float>(box.lo[1]), static_cast<float>(box.lo[2])},
                {static_cast<float>(box.hi[0]), static_cast<float>(box.hi[1]), static_cast<float>(box.hi[2])},
            };
            const int32_t idx = static_cast<int32_t>(btris.len);
            if (!btris.push({
                    a,
                    sub3(b, a),
                    sub3(c, a),
                    {
                        static_cast<float>((a.x + b.x + c.x) * (1.0 / 3.0)),
                        static_cast<float>((a.y + b.y + c.y) * (1.0 / 3.0)),
                        static_cast<float>((a.z + b.z + c.z) * (1.0 / 3.0)),
                    },
                    fbox,
                    box,
                }) ||
                !order.push(idx)) {
                btris.destroy();
                order.destroy();
                return false;
            }
        }
        const int32_t count = static_cast<int32_t>(btris.len);
        if (count == 0) {
            btris.destroy();
            order.destroy();
            return true;
        }
        if (!nodes.reserve(static_cast<int64_t>(count) * 2) || !nodes.push({})) {
            btris.destroy();
            order.destroy();
            return false;
        }
        bool ok = build_node(btris.data, order.data, 0, 0, count, 0);
        if (ok) {
            if (!tris.reserve(count)) {
                ok = false;
            } else {
                for (int32_t i = 0; i < count; ++i) {
                    const BuildTri& bt = btris.data[order.data[i]];
                    const Vec3 n = cross3(bt.e1, bt.e2);
                    const double n_mag = std::fabs(n.x) + std::fabs(n.y) + std::fabs(n.z);
                    tris.push({bt.a, bt.e1, bt.e2, n, 1e-6 * n_mag + 1e-11});
                }
            }
        }
        btris.destroy();
        order.destroy();
        if (!ok) return false;

        if (!qnodes.reserve(nodes.len / 2 + 16) || !leaves.reserve(nodes.len / 2 + 16) ||
            !quads.reserve(nodes.len / 2 + 16)) {
            return false;
        }
        root = collapse_node(0);
        nodes.destroy();
        return root != QCHILD_EMPTY;
    }

    bool build_node(const BuildTri* btris, int32_t* order, int32_t ni, int32_t start, int32_t count, int depth) {
        Aabb box = Aabb::empty();
        float clo[3] = {1e30f, 1e30f, 1e30f};
        float chi[3] = {-1e30f, -1e30f, -1e30f};
        for (int32_t i = start; i < start + count; ++i) {
            const BuildTri& t = btris[order[i]];
            box.grow(t.box);
            for (int a = 0; a < 3; ++a) {
                if (t.c[a] < clo[a]) clo[a] = t.c[a];
                if (t.c[a] > chi[a]) chi[a] = t.c[a];
            }
        }
        nodes.data[ni].box = box;
        if (count <= 4 || depth >= 56) {
            nodes.data[ni].left = -1;
            nodes.data[ni].start = start;
            nodes.data[ni].count = count;
            return true;
        }

        int32_t mid = start;
        {
            constexpr int BINS = 12;
            int best_axis = -1;
            float best_split = 0.0f;
            float best_cost = 1e30f;
            for (int axis = 0; axis < 3; ++axis) {
                const float lo = clo[axis];
                const float span = chi[axis] - lo;
                if (!(span > 1e-12f)) continue;
                FAabb bin_box[BINS];
                int32_t bin_cnt[BINS];
                for (int b = 0; b < BINS; ++b) {
                    bin_box[b] = FAabb::empty();
                    bin_cnt[b] = 0;
                }
                const float scale = static_cast<float>(BINS) / span;
                for (int32_t i = start; i < start + count; ++i) {
                    const BuildTri& t = btris[order[i]];
                    int b = static_cast<int>((t.c[axis] - lo) * scale);
                    if (b < 0) b = 0;
                    if (b >= BINS) b = BINS - 1;
                    bin_box[b].grow(t.fbox);
                    bin_cnt[b]++;
                }
                FAabb rbox[BINS - 1];
                int32_t rcnt[BINS - 1];
                FAabb acc = FAabb::empty();
                int32_t ac = 0;
                for (int b = BINS - 1; b >= 1; --b) {
                    acc.grow(bin_box[b]);
                    ac += bin_cnt[b];
                    rbox[b - 1] = acc;
                    rcnt[b - 1] = ac;
                }
                acc = FAabb::empty();
                ac = 0;
                for (int b = 0; b < BINS - 1; ++b) {
                    acc.grow(bin_box[b]);
                    ac += bin_cnt[b];
                    if (ac == 0 || rcnt[b] == 0) continue;
                    const float cost = acc.half_area() * static_cast<float>(ac) +
                                       rbox[b].half_area() * static_cast<float>(rcnt[b]);
                    if (cost < best_cost) {
                        best_cost = cost;
                        best_axis = axis;
                        best_split = lo + span * (static_cast<float>(b + 1) / static_cast<float>(BINS));
                    }
                }
            }

            if (best_axis >= 0) {
                int32_t* p = std::partition(
                    order + start,
                    order + start + count,
                    [btris, best_axis, best_split](int32_t idx) { return btris[idx].c[best_axis] < best_split; }
                );
                mid = static_cast<int32_t>(p - order);
            }
            if (mid == start || mid == start + count) {
                int axis = 0;
                float best_span = chi[0] - clo[0];
                for (int a = 1; a < 3; ++a) {
                    const float span = chi[a] - clo[a];
                    if (span > best_span) {
                        best_span = span;
                        axis = a;
                    }
                }
                if (!(best_span > 1e-12f)) {
                    nodes.data[ni].left = -1;
                    nodes.data[ni].start = start;
                    nodes.data[ni].count = count;
                    return true;
                }
                mid = start + count / 2;
                std::nth_element(
                    order + start,
                    order + mid,
                    order + start + count,
                    [btris, axis](int32_t ia, int32_t ib) { return btris[ia].c[axis] < btris[ib].c[axis]; }
                );
            }
        }

        const int32_t left = static_cast<int32_t>(nodes.len);
        nodes.data[ni].left = left;
        nodes.data[ni].start = 0;
        nodes.data[ni].count = 0;
        if (!nodes.push({}) || !nodes.push({})) return false;
        return build_node(btris, order, left, start, mid - start, depth + 1) &&
               build_node(btris, order, left + 1, mid, start + count - mid, depth + 1);
    }

    int32_t make_leaf(int32_t start, int32_t count) {
        int32_t qidx = -1;
#if DSFF_HAS_SSE2
        if (count >= 1 && count <= 4) {
            bool can_f32 = true;
            LeafQuad lq{};
            for (int k = 0; k < 4; ++k) {
                if (k < count) {
                    const CompactTri& t = tris.data[start + k];
                    const double a_l1 = std::fabs(t.a.x) + std::fabs(t.a.y) + std::fabs(t.a.z);
                    const double e1_l1 = std::fabs(t.e1.x) + std::fabs(t.e1.y) + std::fabs(t.e1.z);
                    const double e2_l1 = std::fabs(t.e2.x) + std::fabs(t.e2.y) + std::fabs(t.e2.z);
                    if (a_l1 > 1e4 || e1_l1 > 1e4 || e2_l1 > 1e4) {
                        can_f32 = false;
                        break;
                    }
                    lq.nx[k] = static_cast<float>(t.n.x);
                    lq.ny[k] = static_cast<float>(t.n.y);
                    lq.nz[k] = static_cast<float>(t.n.z);
                    lq.ax[k] = static_cast<float>(t.a.x);
                    lq.ay[k] = static_cast<float>(t.a.y);
                    lq.az[k] = static_cast<float>(t.a.z);
                    lq.e1x[k] = static_cast<float>(t.e1.x);
                    lq.e1y[k] = static_cast<float>(t.e1.y);
                    lq.e1z[k] = static_cast<float>(t.e1.z);
                    lq.e2x[k] = static_cast<float>(t.e2.x);
                    lq.e2y[k] = static_cast<float>(t.e2.y);
                    lq.e2z[k] = static_cast<float>(t.e2.z);
                    lq.a_l1[k] = static_cast<float>(a_l1);
                    lq.e1_l1[k] = static_cast<float>(e1_l1);
                    lq.e2_l1[k] = static_cast<float>(e2_l1);
                    lq.det_tol[k] = static_cast<float>(1e-5 * e1_l1 * e2_l1 + 1e-11);
                    lq.tri_idx[k] = start + k;
                } else {
                    lq.nx[k] = 0.0f;
                    lq.ny[k] = 0.0f;
                    lq.nz[k] = 0.0f;
                    lq.det_tol[k] = -1.0f;
                    lq.tri_idx[k] = -1;
                }
            }
            if (can_f32) {
                qidx = static_cast<int32_t>(quads.len);
                if (!quads.push(lq)) return QCHILD_EMPTY;
            }
        }
#endif
        const int32_t li = static_cast<int32_t>(leaves.len);
        if (!leaves.push({start, count, qidx})) return QCHILD_EMPTY;
        return ~li;
    }

    int32_t collapse_node(int32_t bi) {
        const BvhNode& bn = nodes.data[bi];
        if (bn.left < 0) {
            return make_leaf(bn.start, bn.count);
        }
        int32_t ch[4] = {bn.left, bn.left + 1, -1, -1};
        int nc = 2;
        while (nc < 4) {
            int pick = -1;
            double best_area = -1.0;
            for (int i = 0; i < nc; ++i) {
                if (nodes.data[ch[i]].left >= 0) {
                    const double area = nodes.data[ch[i]].box.half_area();
                    if (area > best_area) {
                        best_area = area;
                        pick = i;
                    }
                }
            }
            if (pick < 0) break;
            const int32_t exp = ch[pick];
            ch[pick] = nodes.data[exp].left;
            ch[nc++] = nodes.data[exp].left + 1;
        }
        const int32_t qi = static_cast<int32_t>(qnodes.len);
        if (!qnodes.push({})) return QCHILD_EMPTY;
        qnodes.data[qi].valid_mask = (1 << nc) - 1;
        for (int i = 0; i < 4; ++i) {
            if (i < nc) {
                const Aabb& b = nodes.data[ch[i]].box;
                qnodes.data[qi].lx[i] = f32_lo(b.lo[0]);
                qnodes.data[qi].hx[i] = f32_hi(b.hi[0]);
                qnodes.data[qi].ly[i] = f32_lo(b.lo[1]);
                qnodes.data[qi].hy[i] = f32_hi(b.hi[1]);
                qnodes.data[qi].lz[i] = f32_lo(b.lo[2]);
                qnodes.data[qi].hz[i] = f32_hi(b.hi[2]);
                const int32_t sub = collapse_node(ch[i]);
                if (sub == QCHILD_EMPTY) return QCHILD_EMPTY;
                qnodes.data[qi].child[i] = sub;
            } else {
                qnodes.data[qi].lx[i] = 1e30f;
                qnodes.data[qi].hx[i] = -1e30f;
                qnodes.data[qi].ly[i] = 1e30f;
                qnodes.data[qi].hy[i] = -1e30f;
                qnodes.data[qi].lz[i] = 1e30f;
                qnodes.data[qi].hz[i] = -1e30f;
                qnodes.data[qi].child[i] = QCHILD_EMPTY;
            }
        }
        return qi;
    }

    bool solid_hit(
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
    ) const {
        if (root == QCHILD_EMPTY) return false;
        const CompactTri* tdata = tris.data;
        double min_tf = std::numeric_limits<double>::infinity();
        double max_tb = -1.0;
        if (last_front >= 0) {
            double d = 0.0;
            bool is_front = false;
            if (hit_tri_signed(tdata[last_front], orig, dir, t_min, d, is_front)) {
                if (is_front) {
                    min_tf = d;
                } else {
                    max_tb = d;
                }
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

        const QNode* qdata = qnodes.data;
        const LeafSpan* ldata = leaves.data;
        const LeafQuad* quaddata = quads.data;

        const double invd0 = std::fabs(dir.x) > 1e-18 ? 1.0 / dir.x : (dir.x < 0.0 ? -1e18 : 1e18);
        const double invd1 = std::fabs(dir.y) > 1e-18 ? 1.0 / dir.y : (dir.y < 0.0 ? -1e18 : 1e18);
        const double invd2 = std::fabs(dir.z) > 1e-18 ? 1.0 / dir.z : (dir.z < 0.0 ? -1e18 : 1e18);
        const float ix = static_cast<float>(invd0);
        const float iy = static_cast<float>(invd1);
        const float iz = static_cast<float>(invd2);

#if DSFF_HAS_SSE2
        const __m128 vox = _mm_set1_ps(ox);
        const __m128 voy = _mm_set1_ps(oy);
        const __m128 voz = _mm_set1_ps(oz);
        const __m128 vix = _mm_set1_ps(ix);
        const __m128 viy = _mm_set1_ps(iy);
        const __m128 viz = _mm_set1_ps(iz);
        const __m128 vdx = _mm_set1_ps(static_cast<float>(dir.x));
        const __m128 vdy = _mm_set1_ps(static_cast<float>(dir.y));
        const __m128 vdz = _mm_set1_ps(static_cast<float>(dir.z));
        const __m128 vo_l1 = _mm_set1_ps(o_l1);
        const __m128 vzero = _mm_setzero_ps();
        const __m128 v2e4 = _mm_set1_ps(2e-4f);
        const __m128 vabs = _mm_set1_ps(1e-4f);
        const __m128 vsign = _mm_set1_ps(-0.0f);
#else
        (void)o_l1;
        (void)orig_ok_f32;
        (void)quaddata;
#endif

        int32_t stack[192];
        int sp = 0;
        stack[sp++] = root;

        while (sp > 0) {
            const int32_t cur = stack[--sp];
            if (cur < 0) {
                const LeafSpan& lf = ldata[~cur];
#if DSFF_HAS_SSE2
                if (orig_ok_f32 && lf.quad_idx >= 0) {
                    if (hit_leaf_quad_sse2(
                            quaddata[lf.quad_idx],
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
#endif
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
            const QNode& qn = qdata[cur];
            alignas(16) float dists[4];
            int mask = 0;

#if DSFF_HAS_SSE2
            const __m128 tx0 = _mm_mul_ps(_mm_sub_ps(_mm_loadu_ps(qn.lx), vox), vix);
            const __m128 tx1 = _mm_mul_ps(_mm_sub_ps(_mm_loadu_ps(qn.hx), vox), vix);
            __m128 tmin = _mm_max_ps(vzero, _mm_min_ps(tx0, tx1));
            __m128 tmax = _mm_max_ps(tx0, tx1);

            const __m128 ty0 = _mm_mul_ps(_mm_sub_ps(_mm_loadu_ps(qn.ly), voy), viy);
            const __m128 ty1 = _mm_mul_ps(_mm_sub_ps(_mm_loadu_ps(qn.hy), voy), viy);
            tmin = _mm_max_ps(tmin, _mm_min_ps(ty0, ty1));
            tmax = _mm_min_ps(tmax, _mm_max_ps(ty0, ty1));

            const __m128 tz0 = _mm_mul_ps(_mm_sub_ps(_mm_loadu_ps(qn.lz), voz), viz);
            const __m128 tz1 = _mm_mul_ps(_mm_sub_ps(_mm_loadu_ps(qn.hz), voz), viz);
            tmin = _mm_max_ps(tmin, _mm_min_ps(tz0, tz1));
            tmax = _mm_min_ps(tmax, _mm_max_ps(tz0, tz1));

            const __m128 tmax_abs = _mm_andnot_ps(vsign, tmax);
            const __m128 tmax_pad = _mm_add_ps(_mm_add_ps(tmax, _mm_mul_ps(tmax_abs, v2e4)), vabs);
            const __m128 hit = _mm_cmpge_ps(tmax_pad, tmin);
            mask = _mm_movemask_ps(hit) & qn.valid_mask;
            if (!mask) continue;
            if ((mask & (mask - 1)) == 0) {
                const int idx = (mask & 1) ? 0 : ((mask & 2) ? 1 : ((mask & 4) ? 2 : 3));
                stack[sp++] = qn.child[idx];
                continue;
            }
            _mm_store_ps(dists, tmin);
#else
            for (int c = 0; c < 4; ++c) {
                if (qn.child[c] == QCHILD_EMPTY) continue;
                const float tx0 = (qn.lx[c] - ox) * ix;
                const float tx1 = (qn.hx[c] - ox) * ix;
                float tn = tx0 < tx1 ? tx0 : tx1;
                float tf = tx0 > tx1 ? tx0 : tx1;
                if (tn < 0.0f) tn = 0.0f;

                const float ty0 = (qn.ly[c] - oy) * iy;
                const float ty1 = (qn.hy[c] - oy) * iy;
                const float tyn = ty0 < ty1 ? ty0 : ty1;
                const float tyf = ty0 > ty1 ? ty0 : ty1;
                if (tyn > tn) tn = tyn;
                if (tyf < tf) tf = tyf;

                const float tz0 = (qn.lz[c] - oz) * iz;
                const float tz1 = (qn.hz[c] - oz) * iz;
                const float tzn = tz0 < tz1 ? tz0 : tz1;
                const float tzf = tz0 > tz1 ? tz0 : tz1;
                if (tzn > tn) tn = tzn;
                if (tzf < tf) tf = tzf;

                if (tf + std::fabs(tf) * 2e-4f + 1e-4f >= tn) {
                    mask |= (1 << c);
                    dists[c] = tn;
                }
            }
            if (!mask) continue;
#endif

            int32_t hch[4];
            float hd[4];
            int nh = 0;
            if ((mask & 1) && qn.child[0] != QCHILD_EMPTY) {
                hch[nh] = qn.child[0];
                hd[nh++] = dists[0];
            }
            if ((mask & 2) && qn.child[1] != QCHILD_EMPTY) {
                hch[nh] = qn.child[1];
                hd[nh++] = dists[1];
            }
            if ((mask & 4) && qn.child[2] != QCHILD_EMPTY) {
                hch[nh] = qn.child[2];
                hd[nh++] = dists[2];
            }
            if ((mask & 8) && qn.child[3] != QCHILD_EMPTY) {
                hch[nh] = qn.child[3];
                hd[nh++] = dists[3];
            }
            if (nh == 0) continue;
            if (nh == 1) {
                stack[sp++] = hch[0];
            } else if (nh == 2) {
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

    bool any_hit_ray(
        Vec3 orig,
        Vec3 dir,
        double t_min,
        double t_max,
        bool two_sided,
        bool compensated_dot,
        bool inclusive_max,
        int32_t& last_hit
    ) const {
        if (root == QCHILD_EMPTY) return false;
        if (!(std::isfinite(orig.x) && std::isfinite(orig.y) && std::isfinite(orig.z) &&
              std::isfinite(dir.x) && std::isfinite(dir.y) && std::isfinite(dir.z))) {
            return false;
        }
        if (std::isnan(t_max) || !(t_max > t_min)) return false;
        if (dir.x == 0.0 && dir.y == 0.0 && dir.z == 0.0) return false;

        const CompactTri* tdata = tris.data;
        if (last_hit >= 0 &&
            hit_tri_ray_exact(tdata[last_hit], orig, dir, t_min, t_max, two_sided, compensated_dot, inclusive_max)) {
            return true;
        }

        const double o_l1_d = std::fabs(orig.x) + std::fabs(orig.y) + std::fabs(orig.z);
        if (!(o_l1_d < 1e4)) {
            for (int64_t i = 0; i < tris.len; ++i) {
                if (hit_tri_ray_exact(tdata[i], orig, dir, t_min, t_max, two_sided, compensated_dot, inclusive_max)) {
                    last_hit = static_cast<int32_t>(i);
                    return true;
                }
            }
            return false;
        }

        const QNode* qdata = qnodes.data;
        const LeafSpan* ldata = leaves.data;
        const float ox = static_cast<float>(orig.x);
        const float oy = static_cast<float>(orig.y);
        const float oz = static_cast<float>(orig.z);
        const double invd0 = std::fabs(dir.x) > 1e-18 ? 1.0 / dir.x : (dir.x < 0.0 ? -1e18 : 1e18);
        const double invd1 = std::fabs(dir.y) > 1e-18 ? 1.0 / dir.y : (dir.y < 0.0 ? -1e18 : 1e18);
        const double invd2 = std::fabs(dir.z) > 1e-18 ? 1.0 / dir.z : (dir.z < 0.0 ? -1e18 : 1e18);
        const float ix = static_cast<float>(invd0);
        const float iy = static_cast<float>(invd1);
        const float iz = static_cast<float>(invd2);
        const bool has_tmax = std::isfinite(t_max) && t_max < 1e29;
        const float f_tmax = has_tmax ? (f32_hi(t_max) * (1.0f + 2e-4f) + 1e-4f) : 1e38f;

#if DSFF_HAS_SSE2
        const __m128 vox = _mm_set1_ps(ox);
        const __m128 voy = _mm_set1_ps(oy);
        const __m128 voz = _mm_set1_ps(oz);
        const __m128 vix = _mm_set1_ps(ix);
        const __m128 viy = _mm_set1_ps(iy);
        const __m128 viz = _mm_set1_ps(iz);
        const __m128 vzero = _mm_setzero_ps();
        const __m128 v2e4 = _mm_set1_ps(2e-4f);
        const __m128 vabs = _mm_set1_ps(1e-4f);
        const __m128 vsign = _mm_set1_ps(-0.0f);
        const __m128 vtmax = _mm_set1_ps(f_tmax);
#endif

        int32_t stack[192];
        int sp = 0;
        stack[sp++] = root;

        while (sp > 0) {
            const int32_t cur = stack[--sp];
            if (cur < 0) {
                const LeafSpan& lf = ldata[~cur];
                const int32_t end = lf.start + lf.count;
                for (int32_t i = lf.start; i < end; ++i) {
                    if (hit_tri_ray_exact(
                            tdata[i], orig, dir, t_min, t_max, two_sided, compensated_dot, inclusive_max
                        )) {
                        last_hit = i;
                        return true;
                    }
                }
                continue;
            }
            const QNode& qn = qdata[cur];
            alignas(16) float dists[4];
            int mask = 0;

#if DSFF_HAS_SSE2
            const __m128 tx0 = _mm_mul_ps(_mm_sub_ps(_mm_loadu_ps(qn.lx), vox), vix);
            const __m128 tx1 = _mm_mul_ps(_mm_sub_ps(_mm_loadu_ps(qn.hx), vox), vix);
            __m128 tmin = _mm_max_ps(vzero, _mm_min_ps(tx0, tx1));
            __m128 tmax = _mm_max_ps(tx0, tx1);

            const __m128 ty0 = _mm_mul_ps(_mm_sub_ps(_mm_loadu_ps(qn.ly), voy), viy);
            const __m128 ty1 = _mm_mul_ps(_mm_sub_ps(_mm_loadu_ps(qn.hy), voy), viy);
            tmin = _mm_max_ps(tmin, _mm_min_ps(ty0, ty1));
            tmax = _mm_min_ps(tmax, _mm_max_ps(ty0, ty1));

            const __m128 tz0 = _mm_mul_ps(_mm_sub_ps(_mm_loadu_ps(qn.lz), voz), viz);
            const __m128 tz1 = _mm_mul_ps(_mm_sub_ps(_mm_loadu_ps(qn.hz), voz), viz);
            tmin = _mm_max_ps(tmin, _mm_min_ps(tz0, tz1));
            tmax = _mm_min_ps(tmax, _mm_max_ps(tz0, tz1));

            const __m128 tmax_abs = _mm_andnot_ps(vsign, tmax);
            const __m128 tmax_pad = _mm_add_ps(_mm_add_ps(tmax, _mm_mul_ps(tmax_abs, v2e4)), vabs);
            __m128 hit = _mm_cmpge_ps(tmax_pad, tmin);
            if (has_tmax) {
                hit = _mm_and_ps(hit, _mm_cmple_ps(tmin, vtmax));
            }
            mask = _mm_movemask_ps(hit) & qn.valid_mask;
            if (!mask) continue;
            if ((mask & (mask - 1)) == 0) {
                const int idx = (mask & 1) ? 0 : ((mask & 2) ? 1 : ((mask & 4) ? 2 : 3));
                stack[sp++] = qn.child[idx];
                continue;
            }
            _mm_store_ps(dists, tmin);
#else
            for (int c = 0; c < 4; ++c) {
                if (qn.child[c] == QCHILD_EMPTY) continue;
                const float tx0 = (qn.lx[c] - ox) * ix;
                const float tx1 = (qn.hx[c] - ox) * ix;
                float tn = tx0 < tx1 ? tx0 : tx1;
                float tf = tx0 > tx1 ? tx0 : tx1;
                if (tn < 0.0f) tn = 0.0f;

                const float ty0 = (qn.ly[c] - oy) * iy;
                const float ty1 = (qn.hy[c] - oy) * iy;
                const float tyn = ty0 < ty1 ? ty0 : ty1;
                const float tyf = ty0 > ty1 ? ty0 : ty1;
                if (tyn > tn) tn = tyn;
                if (tyf < tf) tf = tyf;

                const float tz0 = (qn.lz[c] - oz) * iz;
                const float tz1 = (qn.hz[c] - oz) * iz;
                const float tzn = tz0 < tz1 ? tz0 : tz1;
                const float tzf = tz0 > tz1 ? tz0 : tz1;
                if (tzn > tn) tn = tzn;
                if (tzf < tf) tf = tzf;

                if (tf + std::fabs(tf) * 2e-4f + 1e-4f >= tn && (!has_tmax || tn <= f_tmax)) {
                    mask |= (1 << c);
                    dists[c] = tn;
                }
            }
            if (!mask) continue;
#endif

            int32_t hch[4];
            float hd[4];
            int nh = 0;
            if ((mask & 1) && qn.child[0] != QCHILD_EMPTY) {
                hch[nh] = qn.child[0];
                hd[nh++] = dists[0];
            }
            if ((mask & 2) && qn.child[1] != QCHILD_EMPTY) {
                hch[nh] = qn.child[1];
                hd[nh++] = dists[1];
            }
            if ((mask & 4) && qn.child[2] != QCHILD_EMPTY) {
                hch[nh] = qn.child[2];
                hd[nh++] = dists[2];
            }
            if ((mask & 8) && qn.child[3] != QCHILD_EMPTY) {
                hch[nh] = qn.child[3];
                hd[nh++] = dists[3];
            }
            if (nh == 0) continue;
            if (nh == 1) {
                stack[sp++] = hch[0];
            } else if (nh == 2) {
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
};

static void body_sky_query_range(
    const SkyBvh& bvh,
    const double* pts,
    const double* nrm,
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

    for (int64_t v = v_begin; v < v_end; ++v) {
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
            if (!bvh.solid_hit(orig, dir, ox, oy, oz, o_l1, orig_ok_f32, T_MIN, lf, lb)) {
                ++open_sky;
            }
        }
        sky_out[v] = static_cast<double>(open_sky) * inv_rays;
    }
}

#if DSFF_HAS_THREADS
struct BodySkyWorkerCtx {
    const SkyBvh* bvh;
    const double* pts;
    const double* nrm;
    int64_t n_pts;
    const double* hemi;
    int32_t n_rays;
    double normal_eps;
    double* sky_out;
    std::atomic<int64_t>* cursor;
};

static void body_sky_worker_run(BodySkyWorkerCtx* ctx) {
    constexpr int64_t CHUNK = 256;
    while (true) {
        const int64_t beg = ctx->cursor->fetch_add(CHUNK, std::memory_order_relaxed);
        if (beg >= ctx->n_pts) break;
        const int64_t end = (beg + CHUNK < ctx->n_pts) ? (beg + CHUNK) : ctx->n_pts;
        body_sky_query_range(
            *ctx->bvh, ctx->pts, ctx->nrm, beg, end, ctx->hemi, ctx->n_rays, ctx->normal_eps, ctx->sky_out
        );
    }
}

#if defined(_WIN32)
static DWORD WINAPI body_sky_win32_entry(LPVOID param) {
    body_sky_worker_run(static_cast<BodySkyWorkerCtx*>(param));
    return 0;
}
#else
static void* body_sky_pthread_entry(void* param) {
    body_sky_worker_run(static_cast<BodySkyWorkerCtx*>(param));
    return nullptr;
}
#endif
#endif

static int32_t body_sky_query_impl(
    const SkyBvh& bvh,
    const double* pts,
    const double* nrm,
    int64_t n_pts,
    const double* hemi,
    int32_t n_rays,
    double normal_eps,
    double* sky_out,
    int32_t threads
) {
    if (n_rays <= 0 || n_rays > (INT32_MAX / 3) || !(std::isfinite(normal_eps) && normal_eps >= 0.0) ||
        hemi == nullptr) {
        return -2;
    }
    for (int64_t i = 0; i < static_cast<int64_t>(n_rays) * 3; ++i) {
        if (!std::isfinite(hemi[i])) return -2;
    }
    if (n_pts <= 0) return 0;
    if (pts == nullptr || nrm == nullptr || sky_out == nullptr) return -2;

#if DSFF_HAS_THREADS
    if (threads > 1 && n_pts >= 512) {
        int32_t n_workers = threads > 32 ? 32 : threads;
        const int64_t max_w = n_pts / 256;
        if (max_w < n_workers) n_workers = static_cast<int32_t>(max_w);
        if (n_workers > 1) {
            std::atomic<int64_t> cursor(0);
            BodySkyWorkerCtx ctx{&bvh, pts, nrm, n_pts, hemi, n_rays, normal_eps, sky_out, &cursor};
#if defined(_WIN32)
            HANDLE handles[31];
            int32_t started = 0;
            for (int32_t w = 1; w < n_workers; ++w) {
                HANDLE h = CreateThread(nullptr, 0, body_sky_win32_entry, &ctx, 0, nullptr);
                if (h) handles[started++] = h;
            }
            body_sky_worker_run(&ctx);
            if (started > 0) {
                WaitForMultipleObjects(static_cast<DWORD>(started), handles, TRUE, INFINITE);
                for (int32_t i = 0; i < started; ++i) CloseHandle(handles[i]);
            }
#else
            pthread_t handles[31];
            int32_t started = 0;
            for (int32_t w = 1; w < n_workers; ++w) {
                if (pthread_create(&handles[started], nullptr, body_sky_pthread_entry, &ctx) == 0) {
                    ++started;
                }
            }
            body_sky_worker_run(&ctx);
            for (int32_t i = 0; i < started; ++i) pthread_join(handles[i], nullptr);
#endif
            return 0;
        }
    }
#else
    (void)threads;
#endif
    body_sky_query_range(bvh, pts, nrm, 0, n_pts, hemi, n_rays, normal_eps, sky_out);
    return 0;
}

}  // namespace

DSFF_API void* dsff_body_sky_bvh_create(const double* tris, int64_t n_tris) {
    if (n_tris < 0 || n_tris > (INT32_MAX / 2) || (n_tris > 0 && tris == nullptr)) {
        return nullptr;
    }
    SkyBvh* bvh = static_cast<SkyBvh*>(std::calloc(1, sizeof(SkyBvh)));
    if (!bvh) return nullptr;
    bvh->root = QCHILD_EMPTY;
    if (!bvh->build(tris, n_tris)) {
        bvh->destroy();
        std::free(bvh);
        return nullptr;
    }
    return bvh;
}

DSFF_API void dsff_body_sky_bvh_destroy(void* handle) {
    if (!handle) return;
    SkyBvh* bvh = static_cast<SkyBvh*>(handle);
    bvh->destroy();
    std::free(bvh);
}

DSFF_API int32_t dsff_body_sky_bvh_query(
    const void* handle,
    const double* pts,
    const double* nrm,
    int64_t n_pts,
    const double* hemi,
    int32_t n_rays,
    double normal_eps,
    double* sky_out
) {
    if (!handle) return -2;
    return body_sky_query_impl(
        *static_cast<const SkyBvh*>(handle), pts, nrm, n_pts, hemi, n_rays, normal_eps, sky_out, 1
    );
}

DSFF_API int32_t dsff_body_sky_bvh_query_mt(
    const void* handle,
    const double* pts,
    const double* nrm,
    int64_t n_pts,
    const double* hemi,
    int32_t n_rays,
    double normal_eps,
    int32_t threads,
    double* sky_out
) {
    if (!handle) return -2;
    return body_sky_query_impl(
        *static_cast<const SkyBvh*>(handle), pts, nrm, n_pts, hemi, n_rays, normal_eps, sky_out, threads
    );
}

DSFF_API int32_t dsff_ray_hits_bvh(
    const void* handle,
    const double* origins,
    const double* dirs,
    int64_t n_rays,
    double t_min,
    const double* t_max,
    int32_t two_sided,
    int32_t compensated_dot,
    int32_t inclusive_max,
    uint8_t* hits_out
) {
    if (!handle || n_rays < 0 || std::isnan(t_min)) return -2;
    if (n_rays == 0) return 0;
    if (origins == nullptr || dirs == nullptr || hits_out == nullptr) return -2;
    const SkyBvh& bvh = *static_cast<const SkyBvh*>(handle);
    const bool ts = (two_sided != 0);
    const bool cd = (compensated_dot != 0);
    const bool im = (inclusive_max != 0);
    const double inf_d = std::numeric_limits<double>::infinity();
    int32_t last_hit = -1;
    for (int64_t r = 0; r < n_rays; ++r) {
        const Vec3 orig{origins[r * 3 + 0], origins[r * 3 + 1], origins[r * 3 + 2]};
        const Vec3 dir{dirs[r * 3 + 0], dirs[r * 3 + 1], dirs[r * 3 + 2]};
        const double tmax_r = t_max ? t_max[r] : inf_d;
        hits_out[r] = bvh.any_hit_ray(orig, dir, t_min, tmax_r, ts, cd, im, last_hit) ? 1 : 0;
    }
    return 0;
}

DSFF_API int32_t dsff_body_sky_mt(
    const double* pts,
    const double* nrm,
    int64_t n_pts,
    const double* tris,
    int64_t n_tris,
    const double* hemi,
    int32_t n_rays,
    double normal_eps,
    int32_t threads,
    double* sky_out
) {
    if (n_rays <= 0 || n_rays > (INT32_MAX / 3) || n_tris < 0 || n_tris > (INT32_MAX / 2) ||
        !(std::isfinite(normal_eps) && normal_eps >= 0.0) || hemi == nullptr) {
        return -2;
    }
    for (int64_t i = 0; i < static_cast<int64_t>(n_rays) * 3; ++i) {
        if (!std::isfinite(hemi[i])) return -2;
    }
    if (n_pts <= 0) return 0;
    if (pts == nullptr || nrm == nullptr || sky_out == nullptr || (n_tris > 0 && tris == nullptr)) return -2;

    void* handle = dsff_body_sky_bvh_create(tris, n_tris);
    if (!handle) return -1;
    const int32_t rc = body_sky_query_impl(
        *static_cast<const SkyBvh*>(handle), pts, nrm, n_pts, hemi, n_rays, normal_eps, sky_out, threads
    );
    dsff_body_sky_bvh_destroy(handle);
    return rc;
}

DSFF_API int32_t dsff_body_sky(
    const double* pts,
    const double* nrm,
    int64_t n_pts,
    const double* tris,
    int64_t n_tris,
    const double* hemi,
    int32_t n_rays,
    double normal_eps,
    double* sky_out
) {
    return dsff_body_sky_mt(pts, nrm, n_pts, tris, n_tris, hemi, n_rays, normal_eps, 1, sky_out);
}
