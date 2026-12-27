#include "accel.h"
#include "body_sky_internal.h"

#include <algorithm>
#include <atomic>
#include <cmath>
#include <limits>
#if !defined(__EMSCRIPTEN__)
#include <mutex>
#endif

#if defined(_MSC_VER) && defined(_M_X64)
#include <intrin.h>
#endif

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

namespace dsff_sky {

bool cpu_has_avx2() {
#if defined(_MSC_VER) && defined(_M_X64)
    static const bool detected = []() -> bool {
#if defined(_WIN32)
        char env_buf[8] = {};
        const DWORD env_len = GetEnvironmentVariableA(
            "DSFF_ACCEL_NO_AVX2", env_buf, static_cast<DWORD>(sizeof(env_buf))
        );
        if (env_len > 0 && (env_len >= sizeof(env_buf) || env_buf[0] != '0')) {
            return false;
        }
#endif
        int regs[4] = {0, 0, 0, 0};
        __cpuid(regs, 0);
        if (regs[0] < 7) return false;
        __cpuid(regs, 1);
        const bool osxsave = (regs[2] & (1 << 27)) != 0;
        const bool avx = (regs[2] & (1 << 28)) != 0;
        if (!osxsave || !avx) return false;
        const uint64_t xcr0 = _xgetbv(0);
        if ((xcr0 & 0x6ULL) != 0x6ULL) return false;
        __cpuidex(regs, 7, 0);
        return (regs[1] & (1 << 5)) != 0;
    }();
    return detected;
#elif (defined(__GNUC__) || defined(__clang__)) && defined(__x86_64__)
    static const bool detected = []() -> bool {
        const char* env = std::getenv("DSFF_ACCEL_NO_AVX2");
        if (env != nullptr && env[0] != '\0' && (env[0] != '0' || env[1] != '\0')) {
            return false;
        }
        __builtin_cpu_init();
        return __builtin_cpu_supports("avx2") != 0;
    }();
    return detected;
#else
    return false;
#endif
}

}  // namespace dsff_sky

namespace {

using dsff_sky::CompactTri;
using dsff_sky::LeafOct;
using dsff_sky::LeafQuad;
using dsff_sky::LeafSpan;
using dsff_sky::ONode;
using dsff_sky::QNode;
using dsff_sky::SkyBvhView;
using dsff_sky::TriBC;
using dsff_sky::Vec3;
using dsff_sky::cross3;
using dsff_sky::dot3;
using dsff_sky::hit_tri_ray_exact;
using dsff_sky::hit_tri_ray_exact_hub;
using dsff_sky::hit_tri_signed;
using dsff_sky::sub3;
#if DSFF_HAS_SSE2
using dsff_sky::hit_leaf_quad_sse2;
#endif

inline int portable_ctz32(uint32_t x) {
#if defined(_MSC_VER) && defined(_M_X64)
    unsigned long idx = 0;
    _BitScanForward(&idx, x);
    return static_cast<int>(idx);
#elif defined(__GNUC__) || defined(__clang__)
    return __builtin_ctz(x);
#else
    int n = 0;
    while ((x & 1u) == 0u) {
        x >>= 1;
        ++n;
    }
    return n;
#endif
}

inline int portable_popcnt4(uint32_t m) {
    int c = 0;
    while (m) {
        m &= m - 1u;
        ++c;
    }
    return c;
}

inline uint32_t morton_expand10(uint32_t v) {
    v = (v | (v << 16)) & 0x030000FFu;
    v = (v | (v << 8)) & 0x0300F00Fu;
    v = (v | (v << 4)) & 0x030C30C3u;
    v = (v | (v << 2)) & 0x09249249u;
    return v;
}

// Fast O(N) 3-pass 10-bit radix sort of query vertices along a 3D Morton Z-order curve
// to keep BVH cache lines and last_front/last_back hit caches hot across adjacent vertices.
static int64_t* build_morton_order(const double* pts, const int64_t* idx_map, int64_t n) {
    if (n < 512) return nullptr;
    double lo[3] = {1e300, 1e300, 1e300};
    double hi[3] = {-1e300, -1e300, -1e300};
    bool any = false;
    for (int64_t i = 0; i < n; ++i) {
        const int64_t v = idx_map ? idx_map[i] : i;
        const double x = pts[v * 3 + 0];
        const double y = pts[v * 3 + 1];
        const double z = pts[v * 3 + 2];
        if (!(std::isfinite(x) && std::isfinite(y) && std::isfinite(z))) continue;
        any = true;
        if (x < lo[0]) lo[0] = x;
        if (y < lo[1]) lo[1] = y;
        if (z < lo[2]) lo[2] = z;
        if (x > hi[0]) hi[0] = x;
        if (y > hi[1]) hi[1] = y;
        if (z > hi[2]) hi[2] = z;
    }
    if (!any) return nullptr;
    const double sx = (hi[0] > lo[0]) ? (1023.0 / (hi[0] - lo[0])) : 0.0;
    const double sy = (hi[1] > lo[1]) ? (1023.0 / (hi[1] - lo[1])) : 0.0;
    const double sz = (hi[2] > lo[2]) ? (1023.0 / (hi[2] - lo[2])) : 0.0;

    size_t codes_bytes = 0, ord_bytes = 0;
    if (!dsff_mul_size(static_cast<uint64_t>(n), sizeof(uint32_t), codes_bytes) ||
        !dsff_mul_size(static_cast<uint64_t>(n), sizeof(int64_t), ord_bytes)) {
        return nullptr;
    }
    uint32_t* codes = static_cast<uint32_t*>(std::malloc(codes_bytes));
    int64_t* ord_a = static_cast<int64_t*>(std::malloc(ord_bytes));
    int64_t* ord_b = static_cast<int64_t*>(std::malloc(ord_bytes));
    if (!codes || !ord_a || !ord_b) {
        std::free(codes);
        std::free(ord_a);
        std::free(ord_b);
        return nullptr;
    }
    for (int64_t i = 0; i < n; ++i) {
        const int64_t v = idx_map ? idx_map[i] : i;
        const double x = pts[v * 3 + 0];
        const double y = pts[v * 3 + 1];
        const double z = pts[v * 3 + 2];
        uint32_t code = 0x3FFFFFFFu;
        if (std::isfinite(x) && std::isfinite(y) && std::isfinite(z)) {
            int ix = static_cast<int>((x - lo[0]) * sx);
            int iy = static_cast<int>((y - lo[1]) * sy);
            int iz = static_cast<int>((z - lo[2]) * sz);
            if (ix < 0) ix = 0; else if (ix > 1023) ix = 1023;
            if (iy < 0) iy = 0; else if (iy > 1023) iy = 1023;
            if (iz < 0) iz = 0; else if (iz > 1023) iz = 1023;
            code = morton_expand10(static_cast<uint32_t>(ix)) |
                   (morton_expand10(static_cast<uint32_t>(iy)) << 1) |
                   (morton_expand10(static_cast<uint32_t>(iz)) << 2);
        }
        codes[i] = code;
        ord_a[i] = i;
    }
    int64_t counts[1024];
    int64_t* src = ord_a;
    int64_t* dst = ord_b;
    for (int shift = 0; shift < 30; shift += 10) {
        std::memset(counts, 0, sizeof(counts));
        for (int64_t i = 0; i < n; ++i) {
            counts[(codes[src[i]] >> shift) & 1023u]++;
        }
        int64_t sum = 0;
        for (int b = 0; b < 1024; ++b) {
            const int64_t c = counts[b];
            counts[b] = sum;
            sum += c;
        }
        for (int64_t i = 0; i < n; ++i) {
            const int64_t idx = src[i];
            dst[counts[(codes[idx] >> shift) & 1023u]++] = idx;
        }
        std::swap(src, dst);
    }
    std::free(codes);
    if (src == ord_a) {
        std::free(ord_b);
        return ord_a;
    }
    std::free(ord_a);
    return ord_b;
}

inline void build_coherent_ray_order_4(const double* hemi, int32_t n_rays, int32_t* order) {
    for (int32_t i = 0; i < n_rays; ++i) order[i] = i;
    if (n_rays <= 4) return;
    std::sort(order, order + n_rays, [hemi](int32_t a, int32_t b) {
        return hemi[a * 3 + 2] > hemi[b * 3 + 2];
    });
    auto az_cmp = [hemi](int32_t a, int32_t b) {
        const double aa = std::atan2(hemi[a * 3 + 1], hemi[a * 3 + 0]);
        const double ab = std::atan2(hemi[b * 3 + 1], hemi[b * 3 + 0]);
        return aa < ab;
    };
    int32_t pos = 4;
    int32_t band = 12;
    while (pos < n_rays) {
        const int32_t end = (pos + band < n_rays) ? (pos + band) : n_rays;
        std::sort(order + pos, order + end, az_cmp);
        pos = end;
        band += 8;
    }
}

struct FAabb {
    float lo[3], hi[3];

    static FAabb empty() { return {{1e30f, 1e30f, 1e30f}, {-1e30f, -1e30f, -1e30f}}; }

    void grow(const FAabb& b) {
        if (b.lo[0] < lo[0]) lo[0] = b.lo[0];
        if (b.lo[1] < lo[1]) lo[1] = b.lo[1];
        if (b.lo[2] < lo[2]) lo[2] = b.lo[2];
        if (b.hi[0] > hi[0]) hi[0] = b.hi[0];
        if (b.hi[1] > hi[1]) hi[1] = b.hi[1];
        if (b.hi[2] > hi[2]) hi[2] = b.hi[2];
    }

    float half_area() const {
        const float dx = hi[0] - lo[0];
        const float dy = hi[1] - lo[1];
        const float dz = hi[2] - lo[2];
        if (dx < 0.0f || dy < 0.0f || dz < 0.0f) return 0.0f;
        return dx * dy + dy * dz + dz * dx;
    }
};

// Fast branch-light conservative float32 rounding (2 ULPs outward, no CRT nextafter call).
inline float f32_lo(double v) {
    float f = static_cast<float>(v);
    if (!std::isfinite(f)) return f;
    if (std::fabs(f) < 1e-30f) return -1e-30f;
    uint32_t u = 0;
    std::memcpy(&u, &f, 4);
    u = (u & 0x80000000u) ? (u + 2u) : (u - 2u);
    std::memcpy(&f, &u, 4);
    return f;
}

inline float f32_hi(double v) {
    float f = static_cast<float>(v);
    if (!std::isfinite(f)) return f;
    if (std::fabs(f) < 1e-30f) return 1e-30f;
    uint32_t u = 0;
    std::memcpy(&u, &f, 4);
    u = (u & 0x80000000u) ? (u - 2u) : (u + 2u);
    std::memcpy(&f, &u, 4);
    return f;
}

struct BuildPrim {
    FAabb fbox;
    float cent[3];
    int32_t orig_idx;
};

struct BvhNode {
    FAabb box;
    int32_t left;
    int32_t start;
    int32_t count;
};

constexpr int32_t QCHILD_EMPTY = dsff_sky::CHILD_EMPTY;

#if DSFF_HAS_SSE2
template <bool TRANSFORMED>
inline bool hit_leaf_quad_any_sse2(
    const LeafQuad& lq,
    const CompactTri* tdata,
    const TriBC* tri_bc,
    Vec3 orig_exact,
    Vec3 dir_exact,
    Vec3 hub,
    double side,
    __m128 vox,
    __m128 voy,
    __m128 voz,
    __m128 vdx,
    __m128 vdy,
    __m128 vdz,
    __m128 vo_l1,
    __m128 vsign,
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
    __m128 m = two_sided
        ? _mm_and_ps(valid, _mm_cmpgt_ps(abs_det, det_tol))
        : _mm_and_ps(valid, _mm_cmpgt_ps(det, det_tol));
    if (_mm_movemask_ps(m)) {
        const __m128 det_sign = _mm_and_ps(det, vsign);
        const __m128 on_dot = _mm_add_ps(
            _mm_add_ps(_mm_mul_ps(vox, vnx), _mm_mul_ps(voy, vny)),
            _mm_mul_ps(voz, vnz)
        );
        const __m128 dist = _mm_xor_ps(_mm_sub_ps(on_dot, _mm_loadu_ps(lq.d_plane)), det_sign);
        const __m128 oa_l1 = _mm_add_ps(vo_l1, _mm_set1_ps(lq.leaf_a_l1));
        const __m128 pos_upper = _mm_add_ps(oa_l1, oa_l1);
        const __m128 v1e11 = _mm_set1_ps(1e-11f);
        const __m128 t_tol = _mm_add_ps(
            _mm_mul_ps(pos_upper, det_tol),
            _mm_add_ps(_mm_mul_ps(det_tol, _mm_set1_ps(std::fabs(f_tmin) + (has_tmax ? std::fabs(f_tmax) : 0.0f) + 1.0f)), v1e11)
        );
        m = _mm_and_ps(m, _mm_cmpge_ps(dist, _mm_sub_ps(_mm_mul_ps(_mm_set1_ps(f_tmin), abs_det), t_tol)));
        if (has_tmax) {
            m = _mm_and_ps(m, _mm_cmple_ps(dist, _mm_add_ps(_mm_mul_ps(_mm_set1_ps(f_tmax), abs_det), t_tol)));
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
                const __m128 uv_sum = _mm_add_ps(u, v);
                m = _mm_and_ps(m, _mm_cmpge_ps(v, _mm_sub_ps(vzero, uv_tol)));
                m = _mm_and_ps(m, _mm_cmple_ps(uv_sum, _mm_add_ps(abs_det, _mm_add_ps(uv_tol, uv_tol))));
                if constexpr (!TRANSFORMED) {
                    if (_mm_movemask_ps(m)) {
                        const __m128 v125 = _mm_set1_ps(1.25f);
                        const __m128 dt_c = _mm_mul_ps(det_tol, v125);
                        const __m128 tt_c = _mm_mul_ps(t_tol, v125);
                        const __m128 uvt_c = _mm_mul_ps(uv_tol, v125);
                        const __m128 uvt2_c = _mm_add_ps(uvt_c, uvt_c);
                        const __m128 det_for_tmin = (f_tmin_cert >= 0.0f)
                            ? _mm_add_ps(abs_det, dt_c)
                            : _mm_sub_ps(abs_det, dt_c);
                        const __m128 tmin_c = _mm_add_ps(_mm_mul_ps(_mm_set1_ps(f_tmin_cert), det_for_tmin), tt_c);
                        __m128 mc = _mm_and_ps(
                            m,
                            _mm_and_ps(
                                _mm_and_ps(
                                    two_sided ? _mm_cmpgt_ps(abs_det, dt_c) : _mm_cmpgt_ps(det, dt_c),
                                    _mm_cmpgt_ps(dist, tmin_c)
                                ),
                                _mm_and_ps(
                                    _mm_and_ps(_mm_cmpgt_ps(u, uvt_c), _mm_cmpgt_ps(v, uvt_c)),
                                    _mm_cmplt_ps(uv_sum, _mm_sub_ps(abs_det, uvt2_c))
                                )
                            )
                        );
                        if (has_tmax) {
                            const __m128 det_for_tmax = (f_tmax_cert >= 0.0f)
                                ? _mm_sub_ps(abs_det, dt_c)
                                : _mm_add_ps(abs_det, dt_c);
                            const __m128 tmax_c = _mm_sub_ps(_mm_mul_ps(_mm_set1_ps(f_tmax_cert), det_for_tmax), tt_c);
                            mc = _mm_and_ps(mc, _mm_cmplt_ps(dist, tmax_c));
                        }
                        const int cm = _mm_movemask_ps(mc);
                        if (cm) {
                            last_hit = lq.start + portable_ctz32(static_cast<uint32_t>(cm));
                            return true;
                        }
                    }
                }
            }
        }
    }
    const int mask = _mm_movemask_ps(_mm_or_ps(m, uncertain));
    if (!mask) return false;
    for (int k = 0; k < 4; ++k) {
        if (mask & (1 << k)) {
            const int32_t ti = lq.start + k;
            const bool hit = TRANSFORMED
                ? hit_tri_ray_exact_hub(tdata[ti], tri_bc[ti], orig_exact, dir_exact, hub, side, t_min, t_max, two_sided, compensated_dot, inclusive_max)
                : hit_tri_ray_exact(tdata[ti], orig_exact, dir_exact, t_min, t_max, two_sided, compensated_dot, inclusive_max);
            if (hit) {
                last_hit = ti;
                return true;
            }
        }
    }
    return false;
}
#endif

struct SkyBvh {
    PodBuf<CompactTri> tris;
    PodBuf<TriBC> tri_bc;
    PodBuf<BvhNode> nodes;
    PodBuf<QNode> qnodes;
    PodBuf<ONode> onodes;
    PodBuf<LeafSpan> leaves;
    PodBuf<LeafQuad> quads;
    PodBuf<LeafOct> octs;
    int32_t root = QCHILD_EMPTY;
    bool use_avx2 = false;

    void destroy() {
        tris.destroy();
        tri_bc.destroy();
        nodes.destroy();
        qnodes.destroy();
        onodes.destroy();
        leaves.destroy();
        quads.destroy();
        octs.destroy();
        root = QCHILD_EMPTY;
        use_avx2 = false;
    }

    SkyBvhView view() const {
        return {tris.data, tri_bc.data, tris.len, onodes.data, leaves.data, octs.data, root};
    }

    bool build(const double* raw_tris, int64_t n_tris) {
        use_avx2 = dsff_sky::cpu_has_avx2();
        if (n_tris <= 0) return true;
        PodBuf<BuildPrim> prims;
        if (!prims.reserve(n_tris)) {
            prims.destroy();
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
            const double ax = p[0], ay = p[1], az = p[2];
            const double bx = p[3], by = p[4], bz = p[5];
            const double cx = p[6], cy = p[7], cz = p[8];
            const double lo0 = std::min(ax, std::min(bx, cx));
            const double lo1 = std::min(ay, std::min(by, cy));
            const double lo2 = std::min(az, std::min(bz, cz));
            const double hi0 = std::max(ax, std::max(bx, cx));
            const double hi1 = std::max(ay, std::max(by, cy));
            const double hi2 = std::max(az, std::max(bz, cz));
            BuildPrim bp;
            bp.fbox = {
                {f32_lo(lo0), f32_lo(lo1), f32_lo(lo2)},
                {f32_hi(hi0), f32_hi(hi1), f32_hi(hi2)},
            };
            bp.cent[0] = static_cast<float>((ax + bx + cx) * (1.0 / 3.0));
            bp.cent[1] = static_cast<float>((ay + by + cy) * (1.0 / 3.0));
            bp.cent[2] = static_cast<float>((az + bz + cz) * (1.0 / 3.0));
            bp.orig_idx = static_cast<int32_t>(i);
            prims.data[prims.len++] = bp;
        }
        const int32_t count = static_cast<int32_t>(prims.len);
        if (count == 0) {
            prims.destroy();
            return true;
        }
        if (!nodes.reserve(static_cast<int64_t>(count) * 2) || !nodes.push({})) {
            prims.destroy();
            return false;
        }
        const int32_t leaf_limit = use_avx2 ? 8 : 4;
        bool ok = build_node(prims.data, 0, 0, count, 0, leaf_limit);
        if (ok) {
            if (!tris.reserve(count) || !tri_bc.reserve(count)) {
                ok = false;
            } else {
                CompactTri* tdst = tris.data;
                TriBC* bcdst = tri_bc.data;
                for (int32_t i = 0; i < count; ++i) {
                    const double* p = raw_tris + static_cast<int64_t>(prims.data[i].orig_idx) * 9;
                    const Vec3 a{p[0], p[1], p[2]};
                    const Vec3 b{p[3], p[4], p[5]};
                    const Vec3 c{p[6], p[7], p[8]};
                    tdst[i] = {a, sub3(b, a), sub3(c, a)};
                    bcdst[i] = {b, c};
                }
                tris.len = count;
                tri_bc.len = count;
            }
        }
        prims.destroy();
        if (!ok) return false;

        if (!leaves.reserve(nodes.len / 2 + 16)) {
            return false;
        }
        if (use_avx2) {
            if (!onodes.reserve(nodes.len / 4 + 16) || !octs.reserve(nodes.len / 2 + 16)) {
                return false;
            }
            root = collapse_oct(0);
        } else {
            if (!qnodes.reserve(nodes.len / 2 + 16) || !quads.reserve(nodes.len / 2 + 16)) {
                return false;
            }
            root = collapse_node(0);
        }
        nodes.destroy();
        return root != QCHILD_EMPTY;
    }

    bool build_node(
        BuildPrim* prims,
        int32_t ni,
        int32_t start,
        int32_t count,
        int depth,
        int32_t leaf_limit
    ) {
        FAabb box = FAabb::empty();
        float clo[3] = {1e30f, 1e30f, 1e30f};
        float chi[3] = {-1e30f, -1e30f, -1e30f};
        for (int32_t i = start; i < start + count; ++i) {
            const BuildPrim& t = prims[i];
            box.grow(t.fbox);
            if (t.cent[0] < clo[0]) clo[0] = t.cent[0];
            if (t.cent[1] < clo[1]) clo[1] = t.cent[1];
            if (t.cent[2] < clo[2]) clo[2] = t.cent[2];
            if (t.cent[0] > chi[0]) chi[0] = t.cent[0];
            if (t.cent[1] > chi[1]) chi[1] = t.cent[1];
            if (t.cent[2] > chi[2]) chi[2] = t.cent[2];
        }
        nodes.data[ni].box = box;
        if (count <= leaf_limit || depth >= 56) {
            nodes.data[ni].left = -1;
            nodes.data[ni].start = start;
            nodes.data[ni].count = count;
            return true;
        }

        int32_t mid = start;
        if (count > 12) {
            const int bins = (count > 256) ? 12 : ((count > 64) ? 8 : 6);
            FAabb bin_box[3][12];
            int32_t bin_cnt[3][12];
            float span[3];
            float scale[3];
            bool active[3];
            for (int a = 0; a < 3; ++a) {
                span[a] = chi[a] - clo[a];
                active[a] = (span[a] > 1e-12f);
                scale[a] = active[a] ? (static_cast<float>(bins) / span[a]) : 0.0f;
                if (active[a]) {
                    for (int b = 0; b < bins; ++b) {
                        bin_box[a][b] = FAabb::empty();
                        bin_cnt[a][b] = 0;
                    }
                }
            }
            if (active[0] || active[1] || active[2]) {
                for (int32_t i = start; i < start + count; ++i) {
                    const BuildPrim& t = prims[i];
                    if (active[0]) {
                        int b = static_cast<int>((t.cent[0] - clo[0]) * scale[0]);
                        if (b < 0) b = 0;
                        else if (b >= bins) b = bins - 1;
                        bin_box[0][b].grow(t.fbox);
                        bin_cnt[0][b]++;
                    }
                    if (active[1]) {
                        int b = static_cast<int>((t.cent[1] - clo[1]) * scale[1]);
                        if (b < 0) b = 0;
                        else if (b >= bins) b = bins - 1;
                        bin_box[1][b].grow(t.fbox);
                        bin_cnt[1][b]++;
                    }
                    if (active[2]) {
                        int b = static_cast<int>((t.cent[2] - clo[2]) * scale[2]);
                        if (b < 0) b = 0;
                        else if (b >= bins) b = bins - 1;
                        bin_box[2][b].grow(t.fbox);
                        bin_cnt[2][b]++;
                    }
                }
                int best_axis = -1;
                float best_split = 0.0f;
                float best_cost = 1e30f;
                for (int a = 0; a < 3; ++a) {
                    if (!active[a]) continue;
                    FAabb rbox[11];
                    int32_t rcnt[11];
                    FAabb acc = FAabb::empty();
                    int32_t ac = 0;
                    for (int b = bins - 1; b >= 1; --b) {
                        acc.grow(bin_box[a][b]);
                        ac += bin_cnt[a][b];
                        rbox[b - 1] = acc;
                        rcnt[b - 1] = ac;
                    }
                    acc = FAabb::empty();
                    ac = 0;
                    for (int b = 0; b < bins - 1; ++b) {
                        acc.grow(bin_box[a][b]);
                        ac += bin_cnt[a][b];
                        if (ac == 0 || rcnt[b] == 0) continue;
                        const float cost = acc.half_area() * static_cast<float>(ac) +
                                           rbox[b].half_area() * static_cast<float>(rcnt[b]);
                        if (cost < best_cost) {
                            best_cost = cost;
                            best_axis = a;
                            best_split = clo[a] + span[a] * (static_cast<float>(b + 1) / static_cast<float>(bins));
                        }
                    }
                }
                if (best_axis >= 0) {
                    BuildPrim* p = std::partition(
                        prims + start,
                        prims + start + count,
                        [best_axis, best_split](const BuildPrim& bp) { return bp.cent[best_axis] < best_split; }
                    );
                    mid = static_cast<int32_t>(p - prims);
                }
            }
        }
        if (mid == start || mid == start + count) {
            int axis = 0;
            float best_span = chi[0] - clo[0];
            for (int a = 1; a < 3; ++a) {
                const float sp = chi[a] - clo[a];
                if (sp > best_span) {
                    best_span = sp;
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
                prims + start,
                prims + mid,
                prims + start + count,
                [axis](const BuildPrim& ia, const BuildPrim& ib) { return ia.cent[axis] < ib.cent[axis]; }
            );
        }

        const int32_t left = static_cast<int32_t>(nodes.len);
        nodes.data[ni].left = left;
        nodes.data[ni].start = 0;
        nodes.data[ni].count = 0;
        if (!nodes.push({}) || !nodes.push({})) return false;
        return build_node(prims, left, start, mid - start, depth + 1, leaf_limit) &&
               build_node(prims, left + 1, mid, start + count - mid, depth + 1, leaf_limit);
    }

    int32_t make_leaf_oct(int32_t start, int32_t count) {
        int32_t oidx = -1;
        if (count >= 1 && count <= 8) {
            bool can_f32 = true;
            LeafOct lo{};
            lo.start = start;
            float max_a_l1 = 0.0f;
            for (int k = 0; k < 8; ++k) {
                if (k < count) {
                    const CompactTri& t = tris.data[start + k];
                    const double a_l1 = std::fabs(t.a.x) + std::fabs(t.a.y) + std::fabs(t.a.z);
                    const double e1_l1 = std::fabs(t.e1.x) + std::fabs(t.e1.y) + std::fabs(t.e1.z);
                    const double e2_l1 = std::fabs(t.e2.x) + std::fabs(t.e2.y) + std::fabs(t.e2.z);
                    if (a_l1 > 1e4 || e1_l1 > 1e4 || e2_l1 > 1e4) {
                        can_f32 = false;
                        break;
                    }
                    if (static_cast<float>(a_l1) > max_a_l1) max_a_l1 = static_cast<float>(a_l1);
                    const Vec3 n = cross3(t.e1, t.e2);
                    const double n_l1 = std::fabs(n.x) + std::fabs(n.y) + std::fabs(n.z);
                    if (n_l1 == 0.0) {
                        lo.nx[k] = 0.0f;
                        lo.ny[k] = 0.0f;
                        lo.nz[k] = 0.0f;
                        lo.d_plane[k] = 0.0f;
                        lo.det_tol[k] = -1.0f;
                        continue;
                    }
                    lo.nx[k] = static_cast<float>(n.x);
                    lo.ny[k] = static_cast<float>(n.y);
                    lo.nz[k] = static_cast<float>(n.z);
                    lo.d_plane[k] = static_cast<float>(dot3(t.a, n));
                    lo.ax[k] = static_cast<float>(t.a.x);
                    lo.ay[k] = static_cast<float>(t.a.y);
                    lo.az[k] = static_cast<float>(t.a.z);
                    lo.e1x[k] = static_cast<float>(t.e1.x);
                    lo.e1y[k] = static_cast<float>(t.e1.y);
                    lo.e1z[k] = static_cast<float>(t.e1.z);
                    lo.e2x[k] = static_cast<float>(t.e2.x);
                    lo.e2y[k] = static_cast<float>(t.e2.y);
                    lo.e2z[k] = static_cast<float>(t.e2.z);
                    lo.uv_scale[k] = static_cast<float>(2e-6 * (e1_l1 > e2_l1 ? e1_l1 : e2_l1));
                    lo.det_tol[k] = static_cast<float>(2e-6 * n_l1 + 1e-12);
                } else {
                    lo.nx[k] = 0.0f;
                    lo.ny[k] = 0.0f;
                    lo.nz[k] = 0.0f;
                    lo.d_plane[k] = 0.0f;
                    lo.det_tol[k] = -1.0f;
                }
            }
            lo.leaf_a_l1 = max_a_l1;
            if (can_f32) {
                oidx = static_cast<int32_t>(octs.len);
                if (!octs.push(lo)) return QCHILD_EMPTY;
            }
        }
        const int32_t li = static_cast<int32_t>(leaves.len);
        if (!leaves.push({start, count, oidx})) return QCHILD_EMPTY;
        return ~li;
    }

    int32_t make_leaf(int32_t start, int32_t count) {
        int32_t qidx = -1;
#if DSFF_HAS_SSE2
        if (count >= 1 && count <= 4) {
            bool can_f32 = true;
            LeafQuad lq{};
            lq.start = start;
            float max_a_l1 = 0.0f;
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
                    if (static_cast<float>(a_l1) > max_a_l1) max_a_l1 = static_cast<float>(a_l1);
                    const Vec3 n = cross3(t.e1, t.e2);
                    const double n_l1 = std::fabs(n.x) + std::fabs(n.y) + std::fabs(n.z);
                    if (n_l1 == 0.0) {
                        lq.nx[k] = 0.0f;
                        lq.ny[k] = 0.0f;
                        lq.nz[k] = 0.0f;
                        lq.d_plane[k] = 0.0f;
                        lq.det_tol[k] = -1.0f;
                        continue;
                    }
                    lq.nx[k] = static_cast<float>(n.x);
                    lq.ny[k] = static_cast<float>(n.y);
                    lq.nz[k] = static_cast<float>(n.z);
                    lq.d_plane[k] = static_cast<float>(dot3(t.a, n));
                    lq.ax[k] = static_cast<float>(t.a.x);
                    lq.ay[k] = static_cast<float>(t.a.y);
                    lq.az[k] = static_cast<float>(t.a.z);
                    lq.e1x[k] = static_cast<float>(t.e1.x);
                    lq.e1y[k] = static_cast<float>(t.e1.y);
                    lq.e1z[k] = static_cast<float>(t.e1.z);
                    lq.e2x[k] = static_cast<float>(t.e2.x);
                    lq.e2y[k] = static_cast<float>(t.e2.y);
                    lq.e2z[k] = static_cast<float>(t.e2.z);
                    lq.uv_scale[k] = static_cast<float>(2e-6 * (e1_l1 > e2_l1 ? e1_l1 : e2_l1));
                    lq.det_tol[k] = static_cast<float>(2e-6 * n_l1 + 1e-12);
                } else {
                    lq.nx[k] = 0.0f;
                    lq.ny[k] = 0.0f;
                    lq.nz[k] = 0.0f;
                    lq.d_plane[k] = 0.0f;
                    lq.det_tol[k] = -1.0f;
                }
            }
            lq.leaf_a_l1 = max_a_l1;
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

    int32_t collapse_oct(int32_t bi) {
        const BvhNode& bn = nodes.data[bi];
        if (bn.left < 0) {
            return make_leaf_oct(bn.start, bn.count);
        }
        int32_t ch[8] = {bn.left, bn.left + 1, -1, -1, -1, -1, -1, -1};
        int nc = 2;
        while (nc < 8) {
            int pick = -1;
            float best_area = -1.0f;
            for (int i = 0; i < nc; ++i) {
                if (nodes.data[ch[i]].left >= 0) {
                    const float area = nodes.data[ch[i]].box.half_area();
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
        const int32_t oi = static_cast<int32_t>(onodes.len);
        if (!onodes.push({})) return QCHILD_EMPTY;
        onodes.data[oi].valid_mask = (1 << nc) - 1;
        onodes.data[oi].n_children = nc;
        for (int i = 0; i < 8; ++i) {
            if (i < nc) {
                const FAabb& b = nodes.data[ch[i]].box;
                onodes.data[oi].lx[i] = b.lo[0];
                onodes.data[oi].hx[i] = b.hi[0];
                onodes.data[oi].ly[i] = b.lo[1];
                onodes.data[oi].hy[i] = b.hi[1];
                onodes.data[oi].lz[i] = b.lo[2];
                onodes.data[oi].hz[i] = b.hi[2];
                const int32_t sub = collapse_oct(ch[i]);
                if (sub == QCHILD_EMPTY) return QCHILD_EMPTY;
                onodes.data[oi].child[i] = sub;
            } else {
                onodes.data[oi].lx[i] = 1e30f;
                onodes.data[oi].hx[i] = -1e30f;
                onodes.data[oi].ly[i] = 1e30f;
                onodes.data[oi].hy[i] = -1e30f;
                onodes.data[oi].lz[i] = 1e30f;
                onodes.data[oi].hz[i] = -1e30f;
                onodes.data[oi].child[i] = QCHILD_EMPTY;
            }
        }
        return oi;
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
            float best_area = -1.0f;
            for (int i = 0; i < nc; ++i) {
                if (nodes.data[ch[i]].left >= 0) {
                    const float area = nodes.data[ch[i]].box.half_area();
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
                const FAabb& b = nodes.data[ch[i]].box;
                qnodes.data[qi].lx[i] = b.lo[0];
                qnodes.data[qi].hx[i] = b.hi[0];
                qnodes.data[qi].ly[i] = b.lo[1];
                qnodes.data[qi].hy[i] = b.hi[1];
                qnodes.data[qi].lz[i] = b.lo[2];
                qnodes.data[qi].hz[i] = b.hi[2];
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

#if DSFF_HAS_SSE2
    bool solid_hit_one_from_sse2(
        int32_t start_node,
        Vec3 orig,
        Vec3 dir,
        float fdx,
        float fdy,
        float fdz,
        float fix,
        float fiy,
        float fiz,
        __m128 vox,
        __m128 voy,
        __m128 voz,
        __m128 vo_l1,
        bool orig_ok_f32,
        double t_min,
        double& min_tf,
        double& max_tb,
        int32_t& last_front,
        int32_t& last_back
    ) const {
        if (start_node == QCHILD_EMPTY) return false;
        const QNode* qdata = qnodes.data;
        const LeafSpan* ldata = leaves.data;
        const LeafQuad* quaddata = quads.data;
        const CompactTri* tdata = tris.data;

        const __m128 vix = _mm_set1_ps(fix);
        const __m128 viy = _mm_set1_ps(fiy);
        const __m128 viz = _mm_set1_ps(fiz);
        const __m128 vdx = _mm_set1_ps(fdx);
        const __m128 vdy = _mm_set1_ps(fdy);
        const __m128 vdz = _mm_set1_ps(fdz);
        const __m128 vzero = _mm_setzero_ps();
        const __m128 v2e4 = _mm_set1_ps(2e-4f);
        const __m128 vabs = _mm_set1_ps(1e-4f);
        const __m128 vsign = _mm_set1_ps(-0.0f);

        int32_t stack[192];
        int sp = 0;
        stack[sp++] = start_node;
        while (sp > 0) {
            const int32_t cur = stack[--sp];
            if (cur < 0) {
                const LeafSpan& lf = ldata[~cur];
                if (orig_ok_f32 && lf.quad_idx >= 0) {
                    const double prev_tf = min_tf;
                    const double prev_tb = max_tb;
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
                            max_tb
                        )) {
                        (void)prev_tf;
                        (void)prev_tb;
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
            const QNode& qn = qdata[cur];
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
            const int mask = _mm_movemask_ps(_mm_cmpge_ps(tmax_pad, tmin)) & qn.valid_mask;
            if (!mask) continue;
            if ((mask & (mask - 1)) == 0) {
                stack[sp++] = qn.child[portable_ctz32(static_cast<uint32_t>(mask))];
                continue;
            }
            alignas(16) float dists[4];
            _mm_store_ps(dists, tmin);
            int32_t hch[4];
            float hd[4];
            int nh = 0;
            for (int c = 0; c < 4; ++c) {
                if (mask & (1 << c)) {
                    hch[nh] = qn.child[c];
                    hd[nh++] = dists[c];
                }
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
                for (int i = 0; i < nh; ++i) stack[sp++] = hch[i];
            }
        }
        return false;
    }

    void solid_hit_packet_sse2(
        Vec3 orig,
        __m128 vox,
        __m128 voy,
        __m128 voz,
        __m128 vo_l1,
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
        double* r_min_tf,
        double* r_max_tb,
        uint32_t& alive,
        int32_t* last_front,
        int32_t* last_back
    ) const {
        if (root == QCHILD_EMPTY || !alive) return;
        if ((alive & (alive - 1u)) == 0u) {
            const int k = portable_ctz32(alive);
            const int32_t ro = r_orig[k];
            if (solid_hit_one_from_sse2(
                    root, orig, r_dir[k], r_dx[k], r_dy[k], r_dz[k], r_ix[k], r_iy[k], r_iz[k],
                    vox, voy, voz, vo_l1, orig_ok_f32, t_min,
                    r_min_tf[k], r_max_tb[k], last_front[ro], last_back[ro]
                )) {
                alive = 0u;
            }
            return;
        }
        const QNode* qdata = qnodes.data;
        const LeafSpan* ldata = leaves.data;
        const LeafQuad* quaddata = quads.data;
        const CompactTri* tdata = tris.data;
        const __m128 vzero = _mm_setzero_ps();
        const __m128 v2e4 = _mm_set1_ps(2e-4f);
        const __m128 vabs = _mm_set1_ps(1e-4f);
        const __m128 vsign = _mm_set1_ps(-0.0f);
        const __m128 v1e11 = _mm_set1_ps(1e-11f);

        struct StackItem {
            int32_t node;
            uint32_t mask;
        };
        StackItem stack[256];
        int sp = 0;
        stack[sp++] = {root, alive};

        while (sp > 0 && alive) {
            const StackItem item = stack[--sp];
            uint32_t mask = item.mask & alive;
            if (!mask) continue;
            if ((mask & (mask - 1u)) == 0u) {
                const int k = portable_ctz32(mask);
                const int32_t ro = r_orig[k];
                if (solid_hit_one_from_sse2(
                        item.node, orig, r_dir[k], r_dx[k], r_dy[k], r_dz[k], r_ix[k], r_iy[k], r_iz[k],
                        vox, voy, voz, vo_l1, orig_ok_f32, t_min,
                        r_min_tf[k], r_max_tb[k], last_front[ro], last_back[ro]
                    )) {
                    alive &= ~(1u << k);
                }
                continue;
            }
            const int32_t cur = item.node;
            if (cur < 0) {
                const LeafSpan& lf = ldata[~cur];
                if (orig_ok_f32 && lf.quad_idx >= 0) {
                    const LeafQuad& lq = quaddata[lf.quad_idx];
                    const __m128 vnx = _mm_loadu_ps(lq.nx);
                    const __m128 vny = _mm_loadu_ps(lq.ny);
                    const __m128 vnz = _mm_loadu_ps(lq.nz);
                    const __m128 det_tol = _mm_loadu_ps(lq.det_tol);
                    const __m128 valid = _mm_cmpgt_ps(det_tol, vzero);
                    const __m128 on_dot_m_d = _mm_sub_ps(
                        _mm_add_ps(_mm_add_ps(_mm_mul_ps(vox, vnx), _mm_mul_ps(voy, vny)), _mm_mul_ps(voz, vnz)),
                        _mm_loadu_ps(lq.d_plane)
                    );
                    const __m128 oa_l1 = _mm_add_ps(vo_l1, _mm_set1_ps(lq.leaf_a_l1));
                    const __m128 pos_upper = _mm_add_ps(oa_l1, oa_l1);
                    const __m128 t_tol = _mm_add_ps(_mm_mul_ps(pos_upper, det_tol), v1e11);
                    const __m128 neg_t_tol = _mm_sub_ps(vzero, t_tol);

                    uint8_t p1_tri_mask[32];
                    uint8_t unc_tri_mask[32];
                    uint32_t p2_rays = 0u;
                    uint32_t unc_rays = 0u;
                    uint32_t rm = mask;
                    while (rm) {
                        const int k = portable_ctz32(rm);
                        rm &= rm - 1u;
                        const __m128 vdx = _mm_set1_ps(r_dx[k]);
                        const __m128 vdy = _mm_set1_ps(r_dy[k]);
                        const __m128 vdz = _mm_set1_ps(r_dz[k]);
                        const __m128 det = _mm_sub_ps(
                            vzero,
                            _mm_add_ps(_mm_add_ps(_mm_mul_ps(vdx, vnx), _mm_mul_ps(vdy, vny)), _mm_mul_ps(vdz, vnz))
                        );
                        const __m128 abs_det = _mm_andnot_ps(vsign, det);
                        const uint8_t um = static_cast<uint8_t>(
                            _mm_movemask_ps(_mm_and_ps(valid, _mm_cmple_ps(abs_det, det_tol)))
                        );
                        unc_tri_mask[k] = um;
                        if (um) unc_rays |= (1u << k);
                        __m128 m = _mm_and_ps(valid, _mm_cmpgt_ps(abs_det, det_tol));
                        if (_mm_movemask_ps(m)) {
                            const __m128 det_sign = _mm_and_ps(det, vsign);
                            const __m128 dist = _mm_xor_ps(on_dot_m_d, det_sign);
                            m = _mm_and_ps(m, _mm_cmpge_ps(dist, neg_t_tol));
                            if (r_min_tf[k] < 1e4) {
                                const __m128 vf = _mm_set1_ps(static_cast<float>(r_min_tf[k]));
                                const __m128 f_lim = _mm_add_ps(_mm_mul_ps(vf, _mm_add_ps(abs_det, det_tol)), t_tol);
                                const __m128 is_front_m = _mm_cmpgt_ps(det, vzero);
                                m = _mm_and_ps(m, _mm_or_ps(_mm_andnot_ps(is_front_m, m), _mm_cmple_ps(dist, f_lim)));
                            }
                            if (r_max_tb[k] > 0.0 && r_max_tb[k] < 1e4) {
                                const __m128 vb = _mm_set1_ps(static_cast<float>(r_max_tb[k]));
                                const __m128 b_lim = _mm_sub_ps(_mm_mul_ps(vb, _mm_sub_ps(abs_det, det_tol)), t_tol);
                                const __m128 is_back_m = _mm_cmplt_ps(det, vzero);
                                m = _mm_and_ps(m, _mm_or_ps(_mm_andnot_ps(is_back_m, m), _mm_cmpge_ps(dist, b_lim)));
                            }
                            const uint8_t pm = static_cast<uint8_t>(_mm_movemask_ps(m));
                            p1_tri_mask[k] = pm;
                            if (pm) p2_rays |= (1u << k);
                        } else {
                            p1_tri_mask[k] = 0;
                        }
                    }
                    if (p2_rays) {
                        const __m128 tvx = _mm_sub_ps(vox, _mm_loadu_ps(lq.ax));
                        const __m128 tvy = _mm_sub_ps(voy, _mm_loadu_ps(lq.ay));
                        const __m128 tvz = _mm_sub_ps(voz, _mm_loadu_ps(lq.az));
                        const __m128 e2x = _mm_loadu_ps(lq.e2x);
                        const __m128 e2y = _mm_loadu_ps(lq.e2y);
                        const __m128 e2z = _mm_loadu_ps(lq.e2z);
                        const __m128 ux = _mm_sub_ps(_mm_mul_ps(e2y, tvz), _mm_mul_ps(e2z, tvy));
                        const __m128 uy = _mm_sub_ps(_mm_mul_ps(e2z, tvx), _mm_mul_ps(e2x, tvz));
                        const __m128 uz = _mm_sub_ps(_mm_mul_ps(e2x, tvy), _mm_mul_ps(e2y, tvx));
                        const __m128 uv_tol = _mm_add_ps(_mm_add_ps(_mm_mul_ps(pos_upper, _mm_loadu_ps(lq.uv_scale)), det_tol), v1e11);
                        const __m128 neg_uv_tol = _mm_sub_ps(vzero, uv_tol);
                        const __m128 uv_tol2 = _mm_add_ps(uv_tol, uv_tol);
                        bool have_vvec = false;
                        __m128 vx = vzero, vy = vzero, vz = vzero;
                        uint32_t pmr = p2_rays;
                        while (pmr) {
                            const int k = portable_ctz32(pmr);
                            pmr &= pmr - 1u;
                            const __m128 vdx = _mm_set1_ps(r_dx[k]);
                            const __m128 vdy = _mm_set1_ps(r_dy[k]);
                            const __m128 vdz = _mm_set1_ps(r_dz[k]);
                            const __m128 det = _mm_sub_ps(
                                vzero,
                                _mm_add_ps(_mm_add_ps(_mm_mul_ps(vdx, vnx), _mm_mul_ps(vdy, vny)), _mm_mul_ps(vdz, vnz))
                            );
                            const __m128 abs_det = _mm_andnot_ps(vsign, det);
                            const __m128 det_sign = _mm_and_ps(det, vsign);
                            const __m128 u = _mm_xor_ps(
                                _mm_add_ps(_mm_add_ps(_mm_mul_ps(vdx, ux), _mm_mul_ps(vdy, uy)), _mm_mul_ps(vdz, uz)),
                                det_sign
                            );
                            uint32_t tm = static_cast<uint32_t>(
                                _mm_movemask_ps(_mm_and_ps(_mm_cmpge_ps(u, neg_uv_tol), _mm_cmple_ps(u, _mm_add_ps(abs_det, uv_tol))))
                            ) & static_cast<uint32_t>(p1_tri_mask[k]);
                            if (tm) {
                                if (!have_vvec) {
                                    const __m128 e1x = _mm_loadu_ps(lq.e1x);
                                    const __m128 e1y = _mm_loadu_ps(lq.e1y);
                                    const __m128 e1z = _mm_loadu_ps(lq.e1z);
                                    vx = _mm_sub_ps(_mm_mul_ps(tvy, e1z), _mm_mul_ps(tvz, e1y));
                                    vy = _mm_sub_ps(_mm_mul_ps(tvz, e1x), _mm_mul_ps(tvx, e1z));
                                    vz = _mm_sub_ps(_mm_mul_ps(tvx, e1y), _mm_mul_ps(tvy, e1x));
                                    have_vvec = true;
                                }
                                const __m128 v = _mm_xor_ps(
                                    _mm_add_ps(_mm_add_ps(_mm_mul_ps(vdx, vx), _mm_mul_ps(vdy, vy)), _mm_mul_ps(vdz, vz)),
                                    det_sign
                                );
                                tm &= static_cast<uint32_t>(
                                    _mm_movemask_ps(_mm_and_ps(_mm_cmpge_ps(v, neg_uv_tol), _mm_cmple_ps(_mm_add_ps(u, v), _mm_add_ps(abs_det, uv_tol2))))
                                );
                            }
                            tm |= static_cast<uint32_t>(unc_tri_mask[k]);
                            unc_rays &= ~(1u << k);
                            const int32_t ro = r_orig[k];
                            while (tm) {
                                const int c = portable_ctz32(tm);
                                tm &= tm - 1u;
                                const int32_t ti = lq.start + c;
                                double d = 0.0;
                                bool is_front = false;
                                if (hit_tri_signed(tdata[ti], orig, r_dir[k], t_min, d, is_front)) {
                                    if (is_front) {
                                        if (d < r_min_tf[k]) {
                                            r_min_tf[k] = d;
                                            last_front[ro] = ti;
                                            if (r_min_tf[k] < r_max_tb[k]) {
                                                alive &= ~(1u << k);
                                                break;
                                            }
                                        }
                                    } else {
                                        if (d > r_max_tb[k]) {
                                            r_max_tb[k] = d;
                                            last_back[ro] = ti;
                                            if (r_min_tf[k] < r_max_tb[k]) {
                                                alive &= ~(1u << k);
                                                break;
                                            }
                                        }
                                    }
                                }
                            }
                        }
                    }
                    while (unc_rays) {
                        const int k = portable_ctz32(unc_rays);
                        unc_rays &= unc_rays - 1u;
                        uint32_t tm = static_cast<uint32_t>(unc_tri_mask[k]);
                        const int32_t ro = r_orig[k];
                        while (tm) {
                            const int c = portable_ctz32(tm);
                            tm &= tm - 1u;
                            const int32_t ti = lq.start + c;
                            double d = 0.0;
                            bool is_front = false;
                            if (hit_tri_signed(tdata[ti], orig, r_dir[k], t_min, d, is_front)) {
                                if (is_front) {
                                    if (d < r_min_tf[k]) {
                                        r_min_tf[k] = d;
                                        last_front[ro] = ti;
                                        if (r_min_tf[k] < r_max_tb[k]) {
                                            alive &= ~(1u << k);
                                            break;
                                        }
                                    }
                                } else {
                                    if (d > r_max_tb[k]) {
                                        r_max_tb[k] = d;
                                        last_back[ro] = ti;
                                        if (r_min_tf[k] < r_max_tb[k]) {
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
                    const int k = portable_ctz32(rm);
                    rm &= rm - 1u;
                    const int32_t ro = r_orig[k];
                    for (int32_t i = lf.start; i < end; ++i) {
                        double d = 0.0;
                        bool is_front = false;
                        if (hit_tri_signed(tdata[i], orig, r_dir[k], t_min, d, is_front)) {
                            if (is_front) {
                                if (d < r_min_tf[k]) {
                                    r_min_tf[k] = d;
                                    last_front[ro] = i;
                                    if (r_min_tf[k] < r_max_tb[k]) {
                                        alive &= ~(1u << k);
                                        break;
                                    }
                                }
                            } else {
                                if (d > r_max_tb[k]) {
                                    r_max_tb[k] = d;
                                    last_back[ro] = i;
                                    if (r_min_tf[k] < r_max_tb[k]) {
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
            const QNode& qn = qdata[cur];
            const __m128 dhy = _mm_sub_ps(_mm_loadu_ps(qn.hy), voy);
            const uint32_t vmask =
                static_cast<uint32_t>(_mm_movemask_ps(_mm_cmpge_ps(dhy, _mm_set1_ps(-2e-4f)))) &
                static_cast<uint32_t>(qn.valid_mask);
            if (!vmask) continue;
            const __m128 dlx = _mm_sub_ps(_mm_loadu_ps(qn.lx), vox);
            const __m128 dhx = _mm_sub_ps(_mm_loadu_ps(qn.hx), vox);
            const __m128 dly = _mm_sub_ps(_mm_loadu_ps(qn.ly), voy);
            const __m128 dlz = _mm_sub_ps(_mm_loadu_ps(qn.lz), voz);
            const __m128 dhz = _mm_sub_ps(_mm_loadu_ps(qn.hz), voz);

            uint32_t child_masks[4] = {0, 0, 0, 0};
            uint32_t any_child = 0u;
            uint32_t rm = mask;
            while (rm) {
                const int k = portable_ctz32(rm);
                rm &= rm - 1u;
                const __m128 vix = _mm_set1_ps(r_ix[k]);
                const __m128 viy = _mm_set1_ps(r_iy[k]);
                const __m128 viz = _mm_set1_ps(r_iz[k]);
                const __m128 tx0 = _mm_mul_ps(dlx, vix);
                const __m128 tx1 = _mm_mul_ps(dhx, vix);
                __m128 tmin = _mm_max_ps(vzero, _mm_min_ps(tx0, tx1));
                __m128 tmax = _mm_max_ps(tx0, tx1);
                const __m128 ty0 = _mm_mul_ps(dly, viy);
                const __m128 ty1 = _mm_mul_ps(dhy, viy);
                tmin = _mm_max_ps(tmin, _mm_min_ps(ty0, ty1));
                tmax = _mm_min_ps(tmax, _mm_max_ps(ty0, ty1));
                const __m128 tz0 = _mm_mul_ps(dlz, viz);
                const __m128 tz1 = _mm_mul_ps(dhz, viz);
                tmin = _mm_max_ps(tmin, _mm_min_ps(tz0, tz1));
                tmax = _mm_min_ps(tmax, _mm_max_ps(tz0, tz1));
                const __m128 tmax_abs = _mm_andnot_ps(vsign, tmax);
                const __m128 tmax_pad = _mm_add_ps(_mm_add_ps(tmax, _mm_mul_ps(tmax_abs, v2e4)), vabs);
                uint32_t cm = static_cast<uint32_t>(_mm_movemask_ps(_mm_cmpge_ps(tmax_pad, tmin))) & vmask;
                any_child |= cm;
                const uint32_t bit = 1u << k;
                if (cm & 1u) child_masks[0] |= bit;
                if (cm & 2u) child_masks[1] |= bit;
                if (cm & 4u) child_masks[2] |= bit;
                if (cm & 8u) child_masks[3] |= bit;
            }
            if (!any_child) continue;
            const __m128 cx = _mm_add_ps(dlx, dhx);
            const __m128 cy = _mm_add_ps(dly, dhy);
            const __m128 cz = _mm_add_ps(dlz, dhz);
            alignas(16) float cdist2[4];
            _mm_store_ps(cdist2, _mm_add_ps(_mm_add_ps(_mm_mul_ps(cx, cx), _mm_mul_ps(cy, cy)), _mm_mul_ps(cz, cz)));
            int32_t hch[4];
            uint32_t hm[4];
            float hd[4];
            int nh = 0;
            for (int c = 0; c < 4; ++c) {
                if (any_child & (1u << c)) {
                    const float dc = cdist2[c];
                    int j = nh++;
                    while (j > 0 && hd[j - 1] < dc) {
                        hd[j] = hd[j - 1];
                        hch[j] = hch[j - 1];
                        hm[j] = hm[j - 1];
                        --j;
                    }
                    hd[j] = dc;
                    hch[j] = qn.child[c];
                    hm[j] = child_masks[c];
                }
            }
            for (int i = 0; i < nh; ++i) stack[sp++] = {hch[i], hm[i]};
        }
    }
#endif

    bool solid_hit_scalar(
        Vec3 orig,
        Vec3 dir,
        float ox,
        float oy,
        float oz,
        double t_min,
        double& min_tf,
        double& max_tb,
        int32_t& last_front,
        int32_t& last_back
    ) const {
        if (root == QCHILD_EMPTY) return false;
        const CompactTri* tdata = tris.data;
        const QNode* qdata = qnodes.data;
        const LeafSpan* ldata = leaves.data;
        const double invd0 = std::fabs(dir.x) > 1e-18 ? 1.0 / dir.x : (dir.x < 0.0 ? -1e18 : 1e18);
        const double invd1 = std::fabs(dir.y) > 1e-18 ? 1.0 / dir.y : (dir.y < 0.0 ? -1e18 : 1e18);
        const double invd2 = std::fabs(dir.z) > 1e-18 ? 1.0 / dir.z : (dir.z < 0.0 ? -1e18 : 1e18);
        const float ix = static_cast<float>(invd0);
        const float iy = static_cast<float>(invd1);
        const float iz = static_cast<float>(invd2);

        int32_t stack[192];
        int sp = 0;
        stack[sp++] = root;
        while (sp > 0) {
            const int32_t cur = stack[--sp];
            if (cur < 0) {
                const LeafSpan& lf = ldata[~cur];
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
            float dists[4];
            int mask = 0;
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
            int32_t hch[4];
            float hd[4];
            int nh = 0;
            for (int c = 0; c < 4; ++c) {
                if (mask & (1 << c)) {
                    hch[nh] = qn.child[c];
                    hd[nh++] = dists[c];
                }
            }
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
                for (int i = 0; i < nh; ++i) stack[sp++] = hch[i];
            }
        }
        return false;
    }

    template <bool TRANSFORMED>
    bool any_hit_ray_impl(
        Vec3 orig_exact,
        Vec3 dir_exact,
        Vec3 orig_bvh,
        Vec3 dir_bvh,
        Vec3 hub,
        double side,
        double t_min,
        double t_max,
        bool two_sided,
        bool compensated_dot,
        bool inclusive_max,
        int32_t& last_hit
    ) const {
        if (root == QCHILD_EMPTY) return false;
        if (!(std::isfinite(orig_exact.x) && std::isfinite(orig_exact.y) && std::isfinite(orig_exact.z) &&
              std::isfinite(dir_exact.x) && std::isfinite(dir_exact.y) && std::isfinite(dir_exact.z))) {
            return false;
        }
        if (std::isnan(t_max) || !(t_max > t_min)) return false;
        if (dir_exact.x == 0.0 && dir_exact.y == 0.0 && dir_exact.z == 0.0) return false;

        const CompactTri* tdata = tris.data;
        const TriBC* bcdata = tri_bc.data;
        if (last_hit >= 0) {
            const bool h = TRANSFORMED
                ? hit_tri_ray_exact_hub(tdata[last_hit], bcdata[last_hit], orig_exact, dir_exact, hub, side, t_min, t_max, two_sided, compensated_dot, inclusive_max)
                : hit_tri_ray_exact(tdata[last_hit], orig_exact, dir_exact, t_min, t_max, two_sided, compensated_dot, inclusive_max);
            if (h) return true;
        }

        const double o_l1_d = std::fabs(orig_bvh.x) + std::fabs(orig_bvh.y) + std::fabs(orig_bvh.z);
        if (!(o_l1_d < 1e4)) {
            for (int64_t i = 0; i < tris.len; ++i) {
                const bool h = TRANSFORMED
                    ? hit_tri_ray_exact_hub(tdata[i], bcdata[i], orig_exact, dir_exact, hub, side, t_min, t_max, two_sided, compensated_dot, inclusive_max)
                    : hit_tri_ray_exact(tdata[i], orig_exact, dir_exact, t_min, t_max, two_sided, compensated_dot, inclusive_max);
                if (h) {
                    last_hit = static_cast<int32_t>(i);
                    return true;
                }
            }
            return false;
        }

        const QNode* qdata = qnodes.data;
        const LeafSpan* ldata = leaves.data;
        const LeafQuad* quaddata = quads.data;
        const float ox = static_cast<float>(orig_bvh.x);
        const float oy = static_cast<float>(orig_bvh.y);
        const float oz = static_cast<float>(orig_bvh.z);
        const double invd0 = std::fabs(dir_bvh.x) > 1e-18 ? 1.0 / dir_bvh.x : (dir_bvh.x < 0.0 ? -1e18 : 1e18);
        const double invd1 = std::fabs(dir_bvh.y) > 1e-18 ? 1.0 / dir_bvh.y : (dir_bvh.y < 0.0 ? -1e18 : 1e18);
        const double invd2 = std::fabs(dir_bvh.z) > 1e-18 ? 1.0 / dir_bvh.z : (dir_bvh.z < 0.0 ? -1e18 : 1e18);
        const float ix = static_cast<float>(invd0);
        const float iy = static_cast<float>(invd1);
        const float iz = static_cast<float>(invd2);
        const bool has_tmax = std::isfinite(t_max) && t_max < 1e29 && t_max > -1e29;
        const float f_tmin = f32_lo(t_min);
        const float f_tmin_cert = f32_hi(t_min);
        const float f_tmax_hi = has_tmax ? f32_hi(t_max) : 1e38f;
        const float f_tmax = has_tmax ? (f_tmax_hi + std::fabs(f_tmax_hi) * 2e-4f + 1e-4f) : 1e38f;
        const float f_tmax_cert = has_tmax ? f32_lo(t_max) : 1e38f;
        const float f_tmin_slab = (t_min < 0.0)
            ? (std::isfinite(f_tmin) ? (f_tmin - std::fabs(f_tmin) * 2e-4f - 1e-4f) : -1e38f)
            : 0.0f;
        const double d_l1_d = std::fabs(dir_bvh.x) + std::fabs(dir_bvh.y) + std::fabs(dir_bvh.z);
        const bool can_f32_leaf = (d_l1_d > 1e-3 && d_l1_d < 1e4 && std::fabs(t_min) < 1e4 && (!has_tmax || std::fabs(f_tmax) < 1e4f));

#if DSFF_HAS_X64_AVX2_DISPATCH
        if (use_avx2) {
            if (TRANSFORMED) {
                return dsff_sky::any_hit_ray_transformed_avx2(
                    view(), orig_exact, dir_exact, orig_bvh, dir_bvh, hub, side,
                    t_min, t_max, has_tmax, f_tmin, f_tmax, f_tmin_cert, f_tmax_cert, can_f32_leaf,
                    two_sided, compensated_dot, inclusive_max, last_hit
                );
            }
            return dsff_sky::any_hit_ray_avx2(
                view(), orig_exact, dir_exact, t_min, t_max, has_tmax, f_tmin, f_tmax,
                f_tmin_cert, f_tmax_cert, can_f32_leaf, two_sided, compensated_dot, inclusive_max, last_hit
            );
        }
#endif

#if DSFF_HAS_SSE2
        const __m128 vox = _mm_set1_ps(ox);
        const __m128 voy = _mm_set1_ps(oy);
        const __m128 voz = _mm_set1_ps(oz);
        const __m128 vix = _mm_set1_ps(ix);
        const __m128 viy = _mm_set1_ps(iy);
        const __m128 viz = _mm_set1_ps(iz);
        const __m128 vdx = _mm_set1_ps(static_cast<float>(dir_bvh.x));
        const __m128 vdy = _mm_set1_ps(static_cast<float>(dir_bvh.y));
        const __m128 vdz = _mm_set1_ps(static_cast<float>(dir_bvh.z));
        const __m128 vo_l1 = _mm_set1_ps(static_cast<float>(o_l1_d));
        const __m128 vtmin_slab = _mm_set1_ps(f_tmin_slab);
        const __m128 v2e4 = _mm_set1_ps(2e-4f);
        const __m128 vabs = _mm_set1_ps(1e-4f);
        const __m128 vsign = _mm_set1_ps(-0.0f);
        const __m128 vtmax = _mm_set1_ps(f_tmax);
#else
        (void)quaddata;
        (void)f_tmin;
        (void)f_tmin_cert;
        (void)f_tmax_cert;
        (void)can_f32_leaf;
#endif

        int32_t stack[192];
        int sp = 0;
        stack[sp++] = root;

        while (sp > 0) {
            const int32_t cur = stack[--sp];
            if (cur < 0) {
                const LeafSpan& lf = ldata[~cur];
#if DSFF_HAS_SSE2
                if (can_f32_leaf && lf.quad_idx >= 0) {
                    if (hit_leaf_quad_any_sse2<TRANSFORMED>(
                            quaddata[lf.quad_idx],
                            tdata,
                            bcdata,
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
#endif
                const int32_t end = lf.start + lf.count;
                for (int32_t i = lf.start; i < end; ++i) {
                    const bool h = TRANSFORMED
                        ? hit_tri_ray_exact_hub(tdata[i], bcdata[i], orig_exact, dir_exact, hub, side, t_min, t_max, two_sided, compensated_dot, inclusive_max)
                        : hit_tri_ray_exact(tdata[i], orig_exact, dir_exact, t_min, t_max, two_sided, compensated_dot, inclusive_max);
                    if (h) {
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
            __m128 tmin = _mm_max_ps(vtmin_slab, _mm_min_ps(tx0, tx1));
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
                stack[sp++] = qn.child[portable_ctz32(static_cast<uint32_t>(mask))];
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
                if (tn < f_tmin_slab) tn = f_tmin_slab;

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
            for (int c = 0; c < 4; ++c) {
                if (mask & (1 << c)) {
                    hch[nh] = qn.child[c];
                    hd[nh++] = dists[c];
                }
            }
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
            } else if (nh > 2) {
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
        return any_hit_ray_impl<false>(
            orig, dir, orig, dir, {0.0, 0.0, 0.0}, 1.0,
            t_min, t_max, two_sided, compensated_dot, inclusive_max, last_hit
        );
    }

    bool any_hit_ray_transformed(
        Vec3 orig_hub,
        Vec3 dir_hub,
        Vec3 hub,
        double side,
        double t_min,
        double t_max,
        bool two_sided,
        bool compensated_dot,
        bool inclusive_max,
        int32_t& last_hit
    ) const {
        const Vec3 orig_body{orig_hub.x * side + hub.x, orig_hub.y + hub.y, orig_hub.z * side + hub.z};
        const Vec3 dir_body{dir_hub.x * side, dir_hub.y, dir_hub.z * side};
        return any_hit_ray_impl<true>(
            orig_hub, dir_hub, orig_body, dir_body, hub, side,
            t_min, t_max, two_sided, compensated_dot, inclusive_max, last_hit
        );
    }
};

static int32_t body_sky_query_range_impl(
    const SkyBvh& bvh,
    const SkyBvh* extra_bvh,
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
    if (extra_bvh) {
        if (extra_bvh->root == QCHILD_EMPTY) {
            extra_bvh = nullptr;
        } else if (bvh.root == QCHILD_EMPTY) {
            return body_sky_query_range_impl(
                *extra_bvh, nullptr, pts, nrm, idx_map, order, v_begin, v_end, hemi, n_rays, normal_eps, sky_out
            );
        }
    }
#if DSFF_HAS_X64_AVX2_DISPATCH
    if (bvh.use_avx2 && (!extra_bvh || extra_bvh->use_avx2)) {
        if (extra_bvh) {
            return dsff_sky::query_range_union_avx2(
                bvh.view(), extra_bvh->view(), pts, nrm, v_end - v_begin, hemi, n_rays, normal_eps, sky_out
            );
        }
        return dsff_sky::query_range_avx2(
            bvh.view(), pts, nrm, idx_map, order, v_begin, v_end, hemi, n_rays, normal_eps, sky_out
        );
    }
#endif
    const double inv_rays = 1.0 / static_cast<double>(n_rays);
    constexpr double T_MIN = 1e-6;
    const double inf_d = std::numeric_limits<double>::infinity();

    int32_t order_stack[256];
    int32_t lf_stack[256], lb_stack[256], lf_e_stack[256], lb_e_stack[256];
    size_t ray_bytes = 0;
    if (n_rays > 256 && !dsff_mul_size(static_cast<uint64_t>(n_rays), sizeof(int32_t), ray_bytes)) {
        return -1;
    }
    int32_t* ray_order = n_rays <= 256 ? order_stack : static_cast<int32_t*>(std::malloc(ray_bytes));
    int32_t* last_front = n_rays <= 256 ? lf_stack : static_cast<int32_t*>(std::malloc(ray_bytes));
    int32_t* last_back = n_rays <= 256 ? lb_stack : static_cast<int32_t*>(std::malloc(ray_bytes));
    int32_t* lf_e = n_rays <= 256 ? lf_e_stack : static_cast<int32_t*>(std::malloc(ray_bytes));
    int32_t* lb_e = n_rays <= 256 ? lb_e_stack : static_cast<int32_t*>(std::malloc(ray_bytes));
    if (!ray_order || !last_front || !last_back || !lf_e || !lb_e) {
        if (ray_order != order_stack) std::free(ray_order);
        if (last_front != lf_stack) std::free(last_front);
        if (last_back != lb_stack) std::free(last_back);
        if (lf_e != lf_e_stack) std::free(lf_e);
        if (lb_e != lb_e_stack) std::free(lb_e);
        return -1;
    }
    build_coherent_ray_order_4(hemi, n_rays, ray_order);
    for (int32_t r = 0; r < n_rays; ++r) {
        last_front[r] = -1;
        last_back[r] = -1;
        lf_e[r] = -1;
        lb_e[r] = -1;
    }

#if DSFF_HAS_SSE2
    Vec3 r_dir[32];
    float r_dx[32], r_dy[32], r_dz[32];
    float r_ix[32], r_iy[32], r_iz[32];
    int32_t r_orig[32];
    double r_min_tf[32], r_max_tb[32];
    const CompactTri* base_tdata = bvh.tris.data;
#endif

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
        const float ox = static_cast<float>(orig.x);
        const float oy = static_cast<float>(orig.y);
        const float oz = static_cast<float>(orig.z);
        const double o_l1_d = std::fabs(orig.x) + std::fabs(orig.y) + std::fabs(orig.z);
        const bool orig_ok_f32 = o_l1_d < 1e4;
        const float o_l1 = static_cast<float>(o_l1_d);

        double tx, ty, tz, btx, bty, btz;
        dsff_sky::build_tangent_basis(nx, ny, nz, tx, ty, tz, btx, bty, btz);

        int32_t open_sky = 0;
#if DSFF_HAS_SSE2
        const __m128 vox = _mm_set1_ps(ox);
        const __m128 voy = _mm_set1_ps(oy);
        const __m128 voz = _mm_set1_ps(oz);
        const __m128 vo_l1 = _mm_set1_ps(o_l1);
        int32_t na = 0;
        auto flush_sse2 = [&]() {
            if (na == 0) return;
            uint32_t alive = (na == 32) ? 0xFFFFFFFFu : ((1u << na) - 1u);
            if (extra_bvh) {
                extra_bvh->solid_hit_packet_sse2(
                    orig, vox, voy, voz, vo_l1, orig_ok_f32, T_MIN,
                    r_dir, r_dx, r_dy, r_dz, r_ix, r_iy, r_iz, r_orig,
                    r_min_tf, r_max_tb, alive, lf_e, lb_e
                );
            }
            if (alive) {
                bvh.solid_hit_packet_sse2(
                    orig, vox, voy, voz, vo_l1, orig_ok_f32, T_MIN,
                    r_dir, r_dx, r_dy, r_dz, r_ix, r_iy, r_iz, r_orig,
                    r_min_tf, r_max_tb, alive, last_front, last_back
                );
            }
            open_sky += portable_popcnt4(alive);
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
            double min_tf = inf_d;
            double max_tb = -1.0;
            if (!extra_bvh) {
                const int32_t lf = last_front[r];
                if (lf >= 0) {
                    double d = 0.0;
                    bool is_front = false;
                    if (hit_tri_signed(base_tdata[lf], orig, dir, T_MIN, d, is_front)) {
                        if (is_front) min_tf = d;
                        else max_tb = d;
                    }
                }
                const int32_t lb = last_back[r];
                if (lb >= 0 && lb != lf) {
                    double d = 0.0;
                    bool is_front = false;
                    if (hit_tri_signed(base_tdata[lb], orig, dir, T_MIN, d, is_front)) {
                        if (is_front) {
                            if (d < min_tf) min_tf = d;
                        } else {
                            if (d > max_tb) max_tb = d;
                        }
                    }
                }
                if (min_tf < max_tb) continue;
            }
            r_dir[na] = dir;
            r_dx[na] = static_cast<float>(dir.x);
            r_dy[na] = static_cast<float>(dir.y);
            r_dz[na] = static_cast<float>(dir.z);
            r_ix[na] = static_cast<float>(std::fabs(dir.x) > 1e-18 ? 1.0 / dir.x : (dir.x < 0.0 ? -1e18 : 1e18));
            r_iy[na] = static_cast<float>(std::fabs(dir.y) > 1e-18 ? 1.0 / dir.y : (dir.y < 0.0 ? -1e18 : 1e18));
            r_iz[na] = static_cast<float>(std::fabs(dir.z) > 1e-18 ? 1.0 / dir.z : (dir.z < 0.0 ? -1e18 : 1e18));
            r_orig[na] = r;
            r_min_tf[na] = min_tf;
            r_max_tb[na] = max_tb;
            if (++na == 32) flush_sse2();
        }
        flush_sse2();
#else
        (void)o_l1;
        (void)orig_ok_f32;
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
            double min_tf = inf_d;
            double max_tb = -1.0;
            bool blocked = false;
            if (extra_bvh) {
                int32_t dlf = -1, dlb = -1;
                blocked = extra_bvh->solid_hit_scalar(orig, dir, ox, oy, oz, T_MIN, min_tf, max_tb, dlf, dlb);
            }
            if (!blocked) {
                int32_t& lf = last_front[r];
                int32_t& lb = last_back[r];
                blocked = bvh.solid_hit_scalar(orig, dir, ox, oy, oz, T_MIN, min_tf, max_tb, lf, lb);
            }
            if (!blocked) ++open_sky;
        }
#endif
        sky_out[vi] = static_cast<double>(open_sky) * inv_rays;
    }

    if (ray_order != order_stack) std::free(ray_order);
    if (last_front != lf_stack) std::free(last_front);
    if (last_back != lb_stack) std::free(last_back);
    if (lf_e != lf_e_stack) std::free(lf_e);
    if (lb_e != lb_e_stack) std::free(lb_e);
    return 0;
}

#if DSFF_HAS_THREADS
struct BodySkyWorkerCtx {
    const SkyBvh* bvh;
    const double* pts;
    const double* nrm;
    const int64_t* idx_map;
    const int64_t* order;
    int64_t n_pts;
    const double* hemi;
    int32_t n_rays;
    double normal_eps;
    double* sky_out;
    std::atomic<int64_t>* cursor;
    std::atomic<int32_t>* status;
};

static void body_sky_worker_run(BodySkyWorkerCtx* ctx) {
    constexpr int64_t CHUNK = 256;
    while (ctx->status->load(std::memory_order_relaxed) == 0) {
        const int64_t beg = ctx->cursor->fetch_add(CHUNK, std::memory_order_relaxed);
        if (beg >= ctx->n_pts) break;
        const int64_t end = (beg + CHUNK < ctx->n_pts) ? (beg + CHUNK) : ctx->n_pts;
        const int32_t rc = body_sky_query_range_impl(
            *ctx->bvh, nullptr, ctx->pts, ctx->nrm, ctx->idx_map, ctx->order, beg, end,
            ctx->hemi, ctx->n_rays, ctx->normal_eps, ctx->sky_out
        );
        if (rc != 0) {
            ctx->status->store(rc, std::memory_order_relaxed);
            break;
        }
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

static inline uint64_t hash_vert6(const double* p, const double* n) {
    uint64_t b[6];
    std::memcpy(&b[0], p, 24);
    std::memcpy(&b[3], n, 24);
    uint64_t h = 14695981039346656037ULL;
    for (int i = 0; i < 6; ++i) {
        h ^= b[i];
        h *= 1099511628211ULL;
    }
    h ^= h >> 33;
    h *= 0xFF51AFD7ED558CCDULL;
    h ^= h >> 33;
    return h;
}

static inline uint64_t canon_bits(double v) {
    if (v == 0.0) return 0ULL;
    uint64_t bits = 0;
    std::memcpy(&bits, &v, 8);
    return bits;
}

static int32_t body_sky_dispatch(
    const SkyBvh& bvh,
    const double* pts,
    const double* nrm,
    const int64_t* idx_map,
    int64_t n_work,
    const double* hemi,
    int32_t n_rays,
    double normal_eps,
    double* out,
    int32_t threads
) {
    int64_t* morton_order = build_morton_order(pts, idx_map, n_work);
#if DSFF_HAS_THREADS
    if (threads > 1 && n_work >= 512) {
        int32_t n_workers = threads > 32 ? 32 : threads;
        const int64_t max_w = n_work / 256;
        if (max_w < n_workers) n_workers = static_cast<int32_t>(max_w);
        if (n_workers > 1) {
            std::atomic<int64_t> cursor(0);
            std::atomic<int32_t> status(0);
            BodySkyWorkerCtx ctx{
                &bvh, pts, nrm, idx_map, morton_order, n_work, hemi, n_rays, normal_eps, out, &cursor, &status
            };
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
            std::free(morton_order);
            return status.load(std::memory_order_relaxed);
        }
    }
#else
    (void)threads;
#endif
    const int32_t rc = body_sky_query_range_impl(
        bvh, nullptr, pts, nrm, idx_map, morton_order, 0, n_work, hemi, n_rays, normal_eps, out
    );
    std::free(morton_order);
    return rc;
}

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

    if (n_pts >= 256 && n_pts <= (1LL << 26)) {
        int32_t ptab[1024];
        std::memset(ptab, -1, sizeof(ptab));
        bool has_dup = false;
        auto probe_v = [&](int64_t v) -> bool {
            const double* pv = pts + v * 3;
            const double* nv = nrm + v * 3;
            size_t slot = static_cast<size_t>(hash_vert6(pv, nv)) & 1023u;
            while (ptab[slot] != -1) {
                const int64_t uv = ptab[slot];
                if (uv == v) return false;
                if (std::memcmp(pts + uv * 3, pv, 24) == 0 && std::memcmp(nrm + uv * 3, nv, 24) == 0) {
                    return true;
                }
                slot = (slot + 1u) & 1023u;
            }
            ptab[slot] = static_cast<int32_t>(v);
            return false;
        };
        const int64_t pref = n_pts < 256 ? n_pts : 256;
        for (int64_t v = 0; v < pref && !has_dup; ++v) has_dup = probe_v(v);
        if (!has_dup && n_pts > 256) {
            const int64_t step = (n_pts - 256) / 256;
            const int64_t stride = step > 1 ? step : 1;
            for (int64_t v = 256; v < n_pts && !has_dup; v += stride) has_dup = probe_v(v);
        }
        if (has_dup) {
            size_t cap = 512;
            size_t uniq_idx_bytes = 0, dup_map_bytes = 0;
            if (dsff_pow2_cap(static_cast<uint64_t>(n_pts) * 2u, sizeof(int32_t), cap, 512u) &&
                dsff_mul_size(static_cast<uint64_t>(n_pts), sizeof(int64_t), uniq_idx_bytes) &&
                dsff_mul_size(static_cast<uint64_t>(n_pts), sizeof(int32_t), dup_map_bytes)) {
                const size_t mask = cap - 1u;
                int32_t* htab = static_cast<int32_t*>(std::malloc(cap * sizeof(int32_t)));
                int64_t* uniq_idx = static_cast<int64_t*>(std::malloc(uniq_idx_bytes));
                int32_t* dup_map = static_cast<int32_t*>(std::malloc(dup_map_bytes));
                if (htab && uniq_idx && dup_map) {
                    std::memset(htab, -1, cap * sizeof(int32_t));
                    int64_t n_uniq = 0;
                    for (int64_t v = 0; v < n_pts; ++v) {
                        const double* pv = pts + v * 3;
                        const double* nv = nrm + v * 3;
                        size_t slot = static_cast<size_t>(hash_vert6(pv, nv)) & mask;
                        int32_t found = -1;
                        while (htab[slot] != -1) {
                            const int32_t u = htab[slot];
                            const int64_t uv = uniq_idx[u];
                            if (std::memcmp(pts + uv * 3, pv, 24) == 0 && std::memcmp(nrm + uv * 3, nv, 24) == 0) {
                                found = u;
                                break;
                            }
                            slot = (slot + 1u) & mask;
                        }
                        if (found >= 0) {
                            dup_map[v] = found;
                        } else {
                            const int32_t u = static_cast<int32_t>(n_uniq);
                            htab[slot] = u;
                            uniq_idx[n_uniq++] = v;
                            dup_map[v] = u;
                        }
                    }
                    std::free(htab);
                    size_t uniq_sky_bytes = 0;
                    if (n_uniq < n_pts && dsff_mul_size(static_cast<uint64_t>(n_uniq), sizeof(double), uniq_sky_bytes)) {
                        double* uniq_sky = static_cast<double*>(std::malloc(uniq_sky_bytes));
                        if (uniq_sky) {
                            const int32_t rc = body_sky_dispatch(
                                bvh, pts, nrm, uniq_idx, n_uniq, hemi, n_rays, normal_eps, uniq_sky, threads
                            );
                            if (rc == 0) {
                                for (int64_t v = 0; v < n_pts; ++v) {
                                    sky_out[v] = uniq_sky[dup_map[v]];
                                }
                            }
                            std::free(uniq_sky);
                            std::free(uniq_idx);
                            std::free(dup_map);
                            return rc;
                        }
                    }
                    std::free(uniq_idx);
                    std::free(dup_map);
                } else {
                    std::free(htab);
                    std::free(uniq_idx);
                    std::free(dup_map);
                }
            }
        }
    }

    return body_sky_dispatch(bvh, pts, nrm, nullptr, n_pts, hemi, n_rays, normal_eps, sky_out, threads);
}

struct SkyBvhCacheSlot {
    int64_t n_tris = 0;
    uint64_t hash = 0;
    uint64_t stamp = 0;
    double* tris_copy = nullptr;
    SkyBvh bvh;
};

constexpr int SKY_CACHE_SLOTS = 2;
SkyBvhCacheSlot g_sky_cache[SKY_CACHE_SLOTS];
uint64_t g_sky_cache_clock = 0;
#if !defined(__EMSCRIPTEN__)
std::mutex g_sky_cache_mu;
#endif

inline uint64_t sky_fnv1a(const void* data, size_t len) {
    const uint64_t* p64 = static_cast<const uint64_t*>(data);
    const size_t n64 = len / 8;
    uint64_t h = 14695981039346656037ULL;
    for (size_t i = 0; i < n64; ++i) {
        h ^= p64[i];
        h *= 1099511628211ULL;
    }
    return h;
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

DSFF_API int32_t dsff_body_sky_bvh_query_union(
    const void* base_handle,
    const void* extra_handle,
    const double* pts,
    const double* nrm,
    int64_t n_pts,
    const double* hemi,
    int32_t n_rays,
    double normal_eps,
    double* sky_out
) {
    if (!base_handle || !extra_handle) return -2;
    if (n_rays <= 0 || n_rays > (INT32_MAX / 3) || !(std::isfinite(normal_eps) && normal_eps >= 0.0) ||
        hemi == nullptr) {
        return -2;
    }
    for (int64_t i = 0; i < static_cast<int64_t>(n_rays) * 3; ++i) {
        if (!std::isfinite(hemi[i])) return -2;
    }
    if (n_pts <= 0) return 0;
    if (pts == nullptr || nrm == nullptr || sky_out == nullptr) return -2;
    return body_sky_query_range_impl(
        *static_cast<const SkyBvh*>(base_handle),
        static_cast<const SkyBvh*>(extra_handle),
        pts, nrm, nullptr, nullptr, 0, n_pts, hemi, n_rays, normal_eps, sky_out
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

DSFF_API int32_t dsff_ray_hits_bvh_transformed(
    const void* handle,
    const double* origins,
    const double* dirs,
    int64_t n_rays,
    double t_min,
    const double* t_max,
    int32_t two_sided,
    int32_t compensated_dot,
    int32_t inclusive_max,
    double hub_x,
    double hub_y,
    double hub_z,
    double side,
    uint8_t* hits_out
) {
    if (!handle || n_rays < 0 || std::isnan(t_min)) return -2;
    if (!(side == 1.0 || side == -1.0)) return -2;
    if (n_rays == 0) return 0;
    if (origins == nullptr || dirs == nullptr || hits_out == nullptr) return -2;
    const SkyBvh& bvh = *static_cast<const SkyBvh*>(handle);
    const bool ts = (two_sided != 0);
    const bool cd = (compensated_dot != 0);
    const bool im = (inclusive_max != 0);
    const Vec3 hub{hub_x, hub_y, hub_z};
    const double inf_d = std::numeric_limits<double>::infinity();
    int32_t last_hit = -1;
    for (int64_t r = 0; r < n_rays; ++r) {
        const Vec3 orig{origins[r * 3 + 0], origins[r * 3 + 1], origins[r * 3 + 2]};
        const Vec3 dir{dirs[r * 3 + 0], dirs[r * 3 + 1], dirs[r * 3 + 2]};
        const double tmax_r = t_max ? t_max[r] : inf_d;
        hits_out[r] = bvh.any_hit_ray_transformed(orig, dir, hub, side, t_min, tmax_r, ts, cd, im, last_hit) ? 1 : 0;
    }
    return 0;
}

DSFF_API int64_t dsff_dedup_pos_nrm(
    const double* pts,
    const double* nrm,
    int64_t n_pts,
    int64_t* first_out,
    int64_t* inv_out
) {
    if (n_pts < 0 || n_pts > (1LL << 28)) return -2;
    if (n_pts == 0) return 0;
    if (!pts || !nrm || !first_out || !inv_out) return -2;

    size_t cap = 64;
    size_t canon_bytes = 0;
    if (!dsff_pow2_cap(static_cast<uint64_t>(n_pts) * 2u, sizeof(int32_t), cap, 64u) ||
        !dsff_mul_size(static_cast<uint64_t>(n_pts) * 6u, sizeof(uint64_t), canon_bytes)) {
        return -1;
    }
    const size_t mask = cap - 1u;

    int32_t* htab = static_cast<int32_t*>(std::malloc(cap * sizeof(int32_t)));
    uint64_t* canon = static_cast<uint64_t*>(std::malloc(canon_bytes));
    if (!htab || !canon) {
        std::free(htab);
        std::free(canon);
        return -1;
    }
    std::memset(htab, -1, cap * sizeof(int32_t));

    int64_t n_uniq = 0;
    for (int64_t v = 0; v < n_pts; ++v) {
        const double* pv = pts + v * 3;
        const double* nv = nrm + v * 3;
        const uint64_t k0 = canon_bits(pv[0]);
        const uint64_t k1 = canon_bits(pv[1]);
        const uint64_t k2 = canon_bits(pv[2]);
        const uint64_t k3 = canon_bits(nv[0]);
        const uint64_t k4 = canon_bits(nv[1]);
        const uint64_t k5 = canon_bits(nv[2]);
        uint64_t h = 14695981039346656037ULL;
        h ^= k0; h *= 1099511628211ULL;
        h ^= k1; h *= 1099511628211ULL;
        h ^= k2; h *= 1099511628211ULL;
        h ^= k3; h *= 1099511628211ULL;
        h ^= k4; h *= 1099511628211ULL;
        h ^= k5; h *= 1099511628211ULL;
        h ^= h >> 33;
        h *= 0xFF51AFD7ED558CCDULL;
        h ^= h >> 33;

        size_t slot = static_cast<size_t>(h) & mask;
        int32_t found = -1;
        while (htab[slot] != -1) {
            const int32_t u = htab[slot];
            const uint64_t* ku = canon + static_cast<size_t>(u) * 6u;
            if (ku[0] == k0 && ku[1] == k1 && ku[2] == k2 && ku[3] == k3 && ku[4] == k4 && ku[5] == k5) {
                found = u;
                break;
            }
            slot = (slot + 1u) & mask;
        }
        if (found >= 0) {
            inv_out[v] = found;
        } else {
            const int32_t u = static_cast<int32_t>(n_uniq);
            htab[slot] = u;
            uint64_t* ku = canon + static_cast<size_t>(u) * 6u;
            ku[0] = k0; ku[1] = k1; ku[2] = k2; ku[3] = k3; ku[4] = k4; ku[5] = k5;
            first_out[n_uniq++] = v;
            inv_out[v] = u;
        }
    }

    std::free(htab);
    std::free(canon);
    return n_uniq;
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

    if (n_tris >= 256 && n_tris <= 250000) {
        const size_t t_bytes = static_cast<size_t>(n_tris) * 9u * sizeof(double);
        const uint64_t h = sky_fnv1a(tris, t_bytes);
#if !defined(__EMSCRIPTEN__)
        std::lock_guard<std::mutex> lock(g_sky_cache_mu);
#endif
        for (int s = 0; s < SKY_CACHE_SLOTS; ++s) {
            if (g_sky_cache[s].n_tris == n_tris && g_sky_cache[s].hash == h && g_sky_cache[s].tris_copy &&
                std::memcmp(g_sky_cache[s].tris_copy, tris, t_bytes) == 0) {
                g_sky_cache[s].stamp = ++g_sky_cache_clock;
                return body_sky_query_impl(
                    g_sky_cache[s].bvh, pts, nrm, n_pts, hemi, n_rays, normal_eps, sky_out, threads
                );
            }
        }
        int victim = 0;
        for (int s = 1; s < SKY_CACHE_SLOTS; ++s) {
            if (g_sky_cache[s].stamp < g_sky_cache[victim].stamp) victim = s;
        }
        SkyBvhCacheSlot& slot = g_sky_cache[victim];
        slot.bvh.destroy();
        std::free(slot.tris_copy);
        slot.tris_copy = nullptr;
        slot.n_tris = 0;
        slot.hash = 0;
        if (!slot.bvh.build(tris, n_tris)) return -1;
        slot.tris_copy = static_cast<double*>(std::malloc(t_bytes));
        if (slot.tris_copy) {
            std::memcpy(slot.tris_copy, tris, t_bytes);
            slot.n_tris = n_tris;
            slot.hash = h;
            slot.stamp = ++g_sky_cache_clock;
        }
        return body_sky_query_impl(slot.bvh, pts, nrm, n_pts, hemi, n_rays, normal_eps, sky_out, threads);
    }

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
