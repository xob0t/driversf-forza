#include "accel.h"
#include "body_sky_internal.h"

#include <algorithm>
#include <cmath>
#include <limits>
#if !defined(__EMSCRIPTEN__)
#include <mutex>
#endif

#if defined(__SSE2__) || defined(_M_X64) || (defined(_M_IX86_FP) && _M_IX86_FP >= 2) || defined(__wasm_simd128__)
#include <emmintrin.h>
#define DSFF_HAS_SSE2 1
#else
#define DSFF_HAS_SSE2 0
#endif

namespace dsff_wheels {

struct Interval {
    double lo, hi;
};

struct alignas(32) TurnONode {
    float lo_x[8], hi_x[8], rmin2[8], rmax2[8], lo_y[8], hi_y[8], lo_z[8], hi_z[8];
    int32_t child[8];
    int32_t valid_mask;
};

struct alignas(32) TurnLeafOct {
    float lo_x[8], hi_x[8], rmin2[8], rmax2[8], lo_y[8], hi_y[8], lo_z[8], hi_z[8];
    int32_t start;
    int32_t count;
    int32_t valid_mask;
};

struct alignas(32) TurnTriSoa {
    double e0[4], e1[4], e2[4];
    double c0[4], c1[4], c2[4];
};

#if defined(_MSC_VER) && defined(_M_X64)
bool visit_turn_bvh_avx2(
    const double* ray,
    const TurnONode* ndata,
    const TurnLeafOct* ldata,
    const double* lb,
    const TurnTriSoa* lt,
    int64_t n_tris,
    int32_t root,
    PodBuf<Interval>& hits,
    bool& full_cover
);

void march_wheel_rays_avx2(
    const double* pts,
    const double* nrm,
    int64_t n_pts,
    const double* hemi,
    int32_t n_rays,
    double h,
    double inv_h,
    double lo0,
    double lo1,
    double lo2,
    double d0_d,
    double d1_d,
    double d2_d,
    int64_t b2,
    int64_t bs0,
    const uint64_t* bricks,
    int32_t skip_end,
    int32_t n_ticks,
    double sky_side,
    double* vis_out,
    bool per_ray
);

int64_t wheel_side_depth_scatter_avx2(
    const double* tc,
    int64_t mt,
    const double* w0_arr,
    const double* w1_arr,
    const double* w2_arr,
    int64_t ns,
    int32_t all_in,
    const uint8_t* needed_flat,
    double* depth_flat,
    int32_t n_grid,
    double oz,
    double oy,
    double inv_cell,
    double cz,
    double cy,
    double r2,
    double face,
    double outboard,
    double lo0,
    double lo1,
    double lo2,
    double hi0,
    double hi1,
    double hi2
);

int32_t voxelize_wheel_tris_avx2(
    const double* tri,
    int64_t n_tri,
    double h,
    double lo0,
    double lo1,
    double lo2,
    int64_t d0,
    int64_t d1,
    int64_t d2,
    int64_t b2,
    int64_t bs0,
    uint64_t* bricks
);
#endif

}  // namespace dsff_wheels

namespace {

using dsff_wheels::Interval;
using dsff_wheels::TurnLeafOct;
using dsff_wheels::TurnONode;
using dsff_wheels::TurnTriSoa;

// Reusable 4x4x4 brick bitset scratch buffer (eliminates repeated ~10 MB calloc/free page faults).
PodBuf<uint64_t> g_wheel_bricks;
#if !defined(__EMSCRIPTEN__)
std::mutex g_wheel_bricks_mu;
#endif

inline float turn_f32_lo(double v) {
    float f = static_cast<float>(v);
    if (!std::isfinite(f)) return f;
    if (std::fabs(f) < 1e-30f) return -1e-30f;
    uint32_t u = 0;
    std::memcpy(&u, &f, 4);
    u = (u & 0x80000000u) ? (u + 2u) : (u - 2u);
    std::memcpy(&f, &u, 4);
    return f;
}

inline float turn_f32_hi(double v) {
    float f = static_cast<float>(v);
    if (!std::isfinite(f)) return f;
    if (std::fabs(f) < 1e-30f) return 1e-30f;
    uint32_t u = 0;
    std::memcpy(&u, &f, 4);
    u = (u & 0x80000000u) ? (u - 2u) : (u + 2u);
    std::memcpy(&f, &u, 4);
    return f;
}

inline bool merge_hits_check_full(PodBuf<Interval>& hits) {
    if (hits.len <= 1) {
        return hits.len == 1 && hits.data[0].lo <= -1.0 && hits.data[0].hi >= 1.0;
    }
    std::sort(hits.data, hits.data + hits.len, [](Interval a, Interval b) { return a.lo < b.lo; });
    int64_t out = 0;
    Interval span = hits.data[0];
    for (int64_t i = 1; i < hits.len; ++i) {
        const Interval nx = hits.data[i];
        if (nx.lo <= span.hi) {
            if (nx.hi > span.hi) span.hi = nx.hi;
        } else {
            hits.data[out++] = span;
            span = nx;
        }
    }
    hits.data[out++] = span;
    hits.len = out;
    return out == 1 && hits.data[0].lo <= -1.0 && hits.data[0].hi >= 1.0;
}

}  // namespace

// Exact bit-for-bit implementation of forza2dsf.wheels.wheel_sky ray-marching + voxelization
// over deduplicated (pts, nrm), using a cache-resident 4x4x4 1-bit brick bitset and SIMD ray marching.
static int32_t march_wheel(
    const double* pts, const double* nrm, int64_t n_pts,
    const double* tri, int64_t n_tri, const double* hemi, int32_t n_rays,
    double h, int32_t skip_voxels, int32_t block_steps, double sky_side,
    double* vis_out, bool per_ray
) {
    if (n_pts <= 0) return 0;
    if (!(std::isfinite(h) && h > 0.0) || n_rays <= 0 || skip_voxels < 0 || block_steps < 0) return -2;

    for (int64_t i = 0; i < n_pts * 3; ++i) {
        if (!std::isfinite(pts[i])) return -2;
    }
    for (int64_t i = 0; i < n_tri * 9; ++i) {
        if (!std::isfinite(tri[i])) return -2;
    }
    for (int32_t i = 0; i < n_rays * 3; ++i) {
        if (!std::isfinite(hemi[i])) return -2;
    }

    double lo[3] = {pts[0], pts[1], pts[2]};
    double hi[3] = {pts[0], pts[1], pts[2]};
    for (int64_t i = 1; i < n_pts; ++i) {
        for (int a = 0; a < 3; ++a) {
            const double v = pts[i * 3 + a];
            if (v < lo[a]) lo[a] = v;
            if (v > hi[a]) hi[a] = v;
        }
    }
    for (int64_t i = 0; i < n_tri * 3; ++i) {
        for (int a = 0; a < 3; ++a) {
            const double v = tri[i * 3 + a];
            if (v < lo[a]) lo[a] = v;
            if (v > hi[a]) hi[a] = v;
        }
    }

    int32_t dims[3];
    for (int a = 0; a < 3; ++a) {
        const double lo_a = lo[a] - 2.0 * h;
        const double hi_a = hi[a] + 2.0 * h;
        const double span = (hi_a - lo_a) / h;
        if (!std::isfinite(span) || span < 0.0 || span > 4094.0) return -2;
        lo[a] = lo_a;
        dims[a] = static_cast<int32_t>(std::ceil(span)) + 1;
        if (dims[a] <= 0) return -2;
    }
    const int64_t d0 = dims[0], d1 = dims[1], d2 = dims[2];
    constexpr int64_t MAX_GRID_CELLS = 64LL * 1024LL * 1024LL;
    if (d0 > MAX_GRID_CELLS / d1 || d0 * d1 > MAX_GRID_CELLS / d2) return -2;

    // 4x4x4 1-bit brick layout: 8x smaller than uint8_t grid -> fits in L2 cache.
    const int64_t b0 = (d0 + 3) >> 2;
    const int64_t b1 = (d1 + 3) >> 2;
    const int64_t b2 = (d2 + 3) >> 2;
    const int64_t bs0 = b1 * b2;
    const int64_t brick_n = b0 * bs0;

#if !defined(__EMSCRIPTEN__)
    std::lock_guard<std::mutex> lock(g_wheel_bricks_mu);
#endif
    if (!g_wheel_bricks.reserve(brick_n)) return -1;
    uint64_t* bricks = g_wheel_bricks.data;
    std::memset(bricks, 0, static_cast<size_t>(brick_n) * sizeof(uint64_t));

    // Sample triangles at half-voxel spacing into 4x4x4 brick bitset, matching wheels.py exactly.
    const double d0_d = static_cast<double>(d0);
    const double d1_d = static_cast<double>(d1);
    const double d2_d = static_cast<double>(d2);
    const int64_t grid_n = d0 * d1 * d2;
    bool vox_done = false;
#if defined(_MSC_VER) && defined(_M_X64)
    if (dsff_sky::cpu_has_avx2()) {
        const int32_t vrc = dsff_wheels::voxelize_wheel_tris_avx2(
            tri, n_tri, h, lo[0], lo[1], lo[2], d0, d1, d2, b2, bs0, bricks
        );
        if (vrc != 0) return vrc;
        vox_done = true;
    }
#endif
    if (!vox_done) {
        alignas(16) double fv_stack[260];
        double* fv_heap = nullptr;
        int32_t fv_cap = 260;
#if DSFF_HAS_SSE2
        const __m128d svlo0 = _mm_set1_pd(lo[0]);
        const __m128d svlo1 = _mm_set1_pd(lo[1]);
        const __m128d svlo2 = _mm_set1_pd(lo[2]);
        const __m128d svh = _mm_set1_pd(h);
        const __m128d svzero = _mm_setzero_pd();
        const __m128d svd0 = _mm_set1_pd(d0_d);
        const __m128d svd1 = _mm_set1_pd(d1_d);
        const __m128d svd2 = _mm_set1_pd(d2_d);
#endif
        for (int64_t t = 0; t < n_tri; ++t) {
            const double* a = tri + t * 9;
            const double* b = a + 3;
            const double* c = a + 6;
            const double ba[3] = {b[0] - a[0], b[1] - a[1], b[2] - a[2]};
            const double cb[3] = {c[0] - b[0], c[1] - b[1], c[2] - b[2]};
            const double ca[3] = {c[0] - a[0], c[1] - a[1], c[2] - a[2]};
            const double l_ba = std::sqrt(ba[0] * ba[0] + ba[1] * ba[1] + ba[2] * ba[2]);
            const double l_cb = std::sqrt(cb[0] * cb[0] + cb[1] * cb[1] + cb[2] * cb[2]);
            const double l_ca = std::sqrt(ca[0] * ca[0] + ca[1] * ca[1] + ca[2] * ca[2]);
            const double longest = std::max(std::max(l_ba, l_cb), l_ca);
            const double raw_steps = longest / (0.5 * h);
            if (!std::isfinite(raw_steps) || raw_steps > 16384.0) {
                std::free(fv_heap);
                return -2;
            }
            const int32_t steps = std::max<int32_t>(1, static_cast<int32_t>(std::ceil(raw_steps)));
            const double steps_d = static_cast<double>(steps);
            double* fv_arr = fv_stack;
            if (steps + 4 > fv_cap) {
                double* nf = static_cast<double*>(std::realloc(fv_heap, static_cast<size_t>(steps + 4) * sizeof(double)));
                if (!nf) {
                    std::free(fv_heap);
                    return -1;
                }
                fv_heap = nf;
                fv_cap = steps + 4;
            }
            if (steps + 4 > 260) fv_arr = fv_heap;
            for (int32_t jj = 0; jj <= steps; ++jj) {
                fv_arr[jj] = static_cast<double>(jj) / steps_d;
            }
#if DSFF_HAS_SSE2
            const __m128d vca0 = _mm_set1_pd(ca[0]);
            const __m128d vca1 = _mm_set1_pd(ca[1]);
            const __m128d vca2 = _mm_set1_pd(ca[2]);
#endif
            for (int32_t ii = 0; ii <= steps; ++ii) {
                const double fu = fv_arr[ii];
                const double bx0 = fu * ba[0] + a[0];
                const double by0 = fu * ba[1] + a[1];
                const double bz0 = fu * ba[2] + a[2];
                const int32_t lim = steps - ii;
                int32_t jj = 0;
#if DSFF_HAS_SSE2
                if (lim >= 1) {
                    const __m128d vbx0 = _mm_set1_pd(bx0);
                    const __m128d vby0 = _mm_set1_pd(by0);
                    const __m128d vbz0 = _mm_set1_pd(bz0);
                    for (; jj + 2 <= lim + 1; jj += 2) {
                        const __m128d vfv = _mm_loadu_pd(fv_arr + jj);
                        const __m128d u0 = _mm_div_pd(_mm_sub_pd(_mm_add_pd(vbx0, _mm_mul_pd(vfv, vca0)), svlo0), svh);
                        const __m128d u1 = _mm_div_pd(_mm_sub_pd(_mm_add_pd(vby0, _mm_mul_pd(vfv, vca1)), svlo1), svh);
                        const __m128d u2 = _mm_div_pd(_mm_sub_pd(_mm_add_pd(vbz0, _mm_mul_pd(vfv, vca2)), svlo2), svh);
                        const __m128d ok = _mm_and_pd(
                            _mm_and_pd(_mm_cmpge_pd(u0, svzero), _mm_cmplt_pd(u0, svd0)),
                            _mm_and_pd(
                                _mm_and_pd(_mm_cmpge_pd(u1, svzero), _mm_cmplt_pd(u1, svd1)),
                                _mm_and_pd(_mm_cmpge_pd(u2, svzero), _mm_cmplt_pd(u2, svd2))
                            )
                        );
                        const int om = _mm_movemask_pd(ok);
                        if (om == 3) {
                            const __m128i k0v = _mm_cvttpd_epi32(u0);
                            const __m128i k1v = _mm_cvttpd_epi32(u1);
                            const __m128i k2v = _mm_cvttpd_epi32(u2);
                            const int64_t k0a = _mm_cvtsi128_si32(k0v);
                            const int64_t k1a = _mm_cvtsi128_si32(k1v);
                            const int64_t k2a = _mm_cvtsi128_si32(k2v);
                            bricks[(k0a >> 2) * bs0 + (k1a >> 2) * b2 + (k2a >> 2)] |=
                                (1ULL << (((k0a & 3) << 4) | ((k1a & 3) << 2) | (k2a & 3)));
                            const int64_t k0b = _mm_cvtsi128_si32(_mm_srli_si128(k0v, 4));
                            const int64_t k1b = _mm_cvtsi128_si32(_mm_srli_si128(k1v, 4));
                            const int64_t k2b = _mm_cvtsi128_si32(_mm_srli_si128(k2v, 4));
                            bricks[(k0b >> 2) * bs0 + (k1b >> 2) * b2 + (k2b >> 2)] |=
                                (1ULL << (((k0b & 3) << 4) | ((k1b & 3) << 2) | (k2b & 3)));
                        } else {
                            alignas(16) double u0v[2], u1v[2], u2v[2];
                            _mm_store_pd(u0v, u0);
                            _mm_store_pd(u1v, u1);
                            _mm_store_pd(u2v, u2);
                            for (int l = 0; l < 2; ++l) {
                                if (om & (1 << l)) {
                                    const int64_t k0 = static_cast<int64_t>(u0v[l]);
                                    const int64_t k1 = static_cast<int64_t>(u1v[l]);
                                    const int64_t k2 = static_cast<int64_t>(u2v[l]);
                                    bricks[(k0 >> 2) * bs0 + (k1 >> 2) * b2 + (k2 >> 2)] |=
                                        (1ULL << (((k0 & 3) << 4) | ((k1 & 3) << 2) | (k2 & 3)));
                                } else {
                                    const int64_t k0 = static_cast<int64_t>(std::floor(u0v[l]));
                                    const int64_t k1 = static_cast<int64_t>(std::floor(u1v[l]));
                                    const int64_t k2 = static_cast<int64_t>(std::floor(u2v[l]));
                                    const int64_t cell = (k0 * d1 + k1) * d2 + k2;
                                    if (cell >= 0 && cell < grid_n) {
                                        const int64_t c0 = cell / (d1 * d2);
                                        const int64_t rem = cell - c0 * (d1 * d2);
                                        const int64_t c1 = rem / d2;
                                        const int64_t c2 = rem - c1 * d2;
                                        bricks[(c0 >> 2) * bs0 + (c1 >> 2) * b2 + (c2 >> 2)] |=
                                            (1ULL << (((c0 & 3) << 4) | ((c1 & 3) << 2) | (c2 & 3)));
                                    }
                                }
                            }
                        }
                    }
                }
#endif
                for (; jj <= lim; ++jj) {
                    const double fv = fv_arr[jj];
                    const double u0 = (bx0 + fv * ca[0] - lo[0]) / h;
                    const double u1 = (by0 + fv * ca[1] - lo[1]) / h;
                    const double u2 = (bz0 + fv * ca[2] - lo[2]) / h;
                    if (u0 >= 0.0 && u0 < d0_d && u1 >= 0.0 && u1 < d1_d && u2 >= 0.0 && u2 < d2_d) {
                        const int64_t k0 = static_cast<int64_t>(u0);
                        const int64_t k1 = static_cast<int64_t>(u1);
                        const int64_t k2 = static_cast<int64_t>(u2);
                        const int64_t bidx = (k0 >> 2) * bs0 + (k1 >> 2) * b2 + (k2 >> 2);
                        const int bit = static_cast<int>(((k0 & 3) << 4) | ((k1 & 3) << 2) | (k2 & 3));
                        bricks[bidx] |= (1ULL << bit);
                    } else {
                        const int64_t k0 = static_cast<int64_t>(std::floor(u0));
                        const int64_t k1 = static_cast<int64_t>(std::floor(u1));
                        const int64_t k2 = static_cast<int64_t>(std::floor(u2));
                        const int64_t cell = (k0 * d1 + k1) * d2 + k2;
                        if (cell >= 0 && cell < grid_n) {
                            const int64_t c0 = cell / (d1 * d2);
                            const int64_t rem = cell - c0 * (d1 * d2);
                            const int64_t c1 = rem / d2;
                            const int64_t c2 = rem - c1 * d2;
                            const int64_t bidx = (c0 >> 2) * bs0 + (c1 >> 2) * b2 + (c2 >> 2);
                            const int bit = static_cast<int>(((c0 & 3) << 4) | ((c1 & 3) << 2) | (c2 & 3));
                            bricks[bidx] |= (1ULL << bit);
                        }
                    }
                }
            }
        }
        std::free(fv_heap);
    }

    const double dx_len = d0_d * h;
    const double dy_len = d1_d * h;
    const double dz_len = d2_d * h;
    const double length = std::sqrt(dx_len * dx_len + dy_len * dy_len + dz_len * dz_len);
    const double skip_dist = static_cast<double>(skip_voxels) * h;
    int32_t n_ticks = 0;
    int32_t skip_end = -1;
    double travelled = 0.0;
    while (travelled < length) {
        if (skip_end < 0 && travelled >= skip_dist) skip_end = n_ticks;
        ++n_ticks;
        travelled += h;
    }
    if (skip_end < 0) skip_end = n_ticks;
    const double inv_h = 1.0 / h;
    const double lo0 = lo[0], lo1 = lo[1], lo2 = lo[2];

#if defined(_MSC_VER) && defined(_M_X64)
    if (dsff_sky::cpu_has_avx2()) {
        dsff_wheels::march_wheel_rays_avx2(
            pts, nrm, n_pts, hemi, n_rays, h, inv_h, lo0, lo1, lo2,
            d0_d, d1_d, d2_d, b2, bs0, bricks, skip_end, n_ticks, sky_side, vis_out, per_ray
        );
        return 0;
    }
#endif

#if DSFF_HAS_SSE2
    const __m128d vlo0 = _mm_set1_pd(lo0);
    const __m128d vlo1 = _mm_set1_pd(lo1);
    const __m128d vlo2 = _mm_set1_pd(lo2);
    const __m128d vinv_h = _mm_set1_pd(inv_h);
    const __m128d vd0 = _mm_set1_pd(d0_d);
    const __m128d vd1 = _mm_set1_pd(d1_d);
    const __m128d vd2 = _mm_set1_pd(d2_d);
    const __m128d vzero = _mm_setzero_pd();
#endif

    for (int64_t v = 0; v < n_pts; ++v) {
        const double px0 = pts[v * 3 + 0];
        const double py0 = pts[v * 3 + 1];
        const double pz0 = pts[v * 3 + 2];
        const double nx = nrm[v * 3 + 0];
        const double ny = nrm[v * 3 + 1];
        const double nz = nrm[v * 3 + 2];

        const double hx = std::fabs(nx) < 0.9 ? 1.0 : 0.0;
        const double hy = std::fabs(nx) < 0.9 ? 0.0 : 1.0;
        double tx = -nz * hy;
        double ty = nz * hx;
        double tz = nx * hy - ny * hx;
        const double t_len = std::sqrt(tx * tx + ty * ty + tz * tz);
        tx /= t_len;
        ty /= t_len;
        tz /= t_len;
        const double btx = ny * tz - nz * ty;
        const double bty = nz * tx - nx * tz;
        const double btz = nx * ty - ny * tx;

        const double base_x = px0 + nx * h;
        const double base_y = py0 + ny * h;
        const double base_z = pz0 + nz * h;

        double light_sum = 0.0;
#if DSFF_HAS_SSE2
        alignas(16) double sx_a[2], sy_a[2], sz_a[2];
        int32_t r_idx[2];
        int np = 0;
        auto flush2 = [&]() {
            if (np == 0) return;
            if (np == 1) { sx_a[1] = 0.0; sy_a[1] = 0.0; sz_a[1] = 0.0; }
            __m128d cx = _mm_set1_pd(base_x);
            __m128d cy = _mm_set1_pd(base_y);
            __m128d cz = _mm_set1_pd(base_z);
            const __m128d stx = _mm_load_pd(sx_a);
            const __m128d sty = _mm_load_pd(sy_a);
            const __m128d stz = _mm_load_pd(sz_a);
            int active = (1 << np) - 1;
            double rl[2] = {0.0, 0.0};

            int32_t s = 0;
            for (; s < skip_end && active; ++s) {
                const __m128d ux = _mm_mul_pd(_mm_sub_pd(cx, vlo0), vinv_h);
                const __m128d uy = _mm_mul_pd(_mm_sub_pd(cy, vlo1), vinv_h);
                const __m128d uz = _mm_mul_pd(_mm_sub_pd(cz, vlo2), vinv_h);
                const __m128d front = _mm_cmpge_pd(ux, vd0);
                const __m128d oob = _mm_or_pd(
                    _mm_or_pd(_mm_cmplt_pd(ux, vzero), front),
                    _mm_or_pd(
                        _mm_or_pd(_mm_cmplt_pd(uy, vzero), _mm_cmpge_pd(uy, vd1)),
                        _mm_or_pd(_mm_cmplt_pd(uz, vzero), _mm_cmpge_pd(uz, vd2))
                    )
                );
                const int om = _mm_movemask_pd(oob) & active;
                if (om) {
                    const int fm = _mm_movemask_pd(front);
                    if (om & 1) { rl[0] = (fm & 1) ? 1.0 : sky_side; active &= ~1; }
                    if (om & 2) { rl[1] = (fm & 2) ? 1.0 : sky_side; active &= ~2; }
                    if (!active) break;
                }
                cx = _mm_add_pd(cx, stx);
                cy = _mm_add_pd(cy, sty);
                cz = _mm_add_pd(cz, stz);
            }
            for (; s < n_ticks && active; ++s) {
                const __m128d ux = _mm_mul_pd(_mm_sub_pd(cx, vlo0), vinv_h);
                const __m128d uy = _mm_mul_pd(_mm_sub_pd(cy, vlo1), vinv_h);
                const __m128d uz = _mm_mul_pd(_mm_sub_pd(cz, vlo2), vinv_h);
                const __m128d front = _mm_cmpge_pd(ux, vd0);
                const __m128d oob = _mm_or_pd(
                    _mm_or_pd(_mm_cmplt_pd(ux, vzero), front),
                    _mm_or_pd(
                        _mm_or_pd(_mm_cmplt_pd(uy, vzero), _mm_cmpge_pd(uy, vd1)),
                        _mm_or_pd(_mm_cmplt_pd(uz, vzero), _mm_cmpge_pd(uz, vd2))
                    )
                );
                const int om = _mm_movemask_pd(oob) & active;
                if (om) {
                    const int fm = _mm_movemask_pd(front);
                    if (om & 1) { rl[0] = (fm & 1) ? 1.0 : sky_side; active &= ~1; }
                    if (om & 2) { rl[1] = (fm & 2) ? 1.0 : sky_side; active &= ~2; }
                    if (!active) break;
                }
                const __m128i ixv = _mm_cvttpd_epi32(ux);
                const __m128i iyv = _mm_cvttpd_epi32(uy);
                const __m128i izv = _mm_cvttpd_epi32(uz);
                if (active & 1) {
                    const int32_t ix = _mm_cvtsi128_si32(ixv);
                    const int32_t iy = _mm_cvtsi128_si32(iyv);
                    const int32_t iz = _mm_cvtsi128_si32(izv);
                    const uint64_t bval = bricks[
                        static_cast<int64_t>(ix >> 2) * bs0 + static_cast<int64_t>(iy >> 2) * b2 + (iz >> 2)
                    ];
                    if (bval && ((bval >> (((ix & 3) << 4) | ((iy & 3) << 2) | (iz & 3))) & 1ULL)) active &= ~1;
                }
                if (active & 2) {
                    const int32_t ix = _mm_cvtsi128_si32(_mm_srli_si128(ixv, 4));
                    const int32_t iy = _mm_cvtsi128_si32(_mm_srli_si128(iyv, 4));
                    const int32_t iz = _mm_cvtsi128_si32(_mm_srli_si128(izv, 4));
                    const uint64_t bval = bricks[
                        static_cast<int64_t>(ix >> 2) * bs0 + static_cast<int64_t>(iy >> 2) * b2 + (iz >> 2)
                    ];
                    if (bval && ((bval >> (((ix & 3) << 4) | ((iy & 3) << 2) | (iz & 3))) & 1ULL)) active &= ~2;
                }
                if (!active) break;
                cx = _mm_add_pd(cx, stx);
                cy = _mm_add_pd(cy, sty);
                cz = _mm_add_pd(cz, stz);
            }
            for (int k = 0; k < np; ++k) {
                if (per_ray) vis_out[v * n_rays + r_idx[k]] = rl[k];
                light_sum += rl[k];
            }
            np = 0;
        };

        for (int32_t r = 0; r < n_rays; ++r) {
            const double hu = hemi[r * 3 + 0];
            const double hv = hemi[r * 3 + 1];
            const double hw = hemi[r * 3 + 2];
            const double dir_x = (hu * tx + hv * btx) + hw * nx;
            if (per_ray) vis_out[v * n_rays + r] = 0.0;
            if (!(dir_x >= 0.0)) continue;
            const double dir_y = (hu * ty + hv * bty) + hw * ny;
            const double dir_z = (hu * tz + hv * btz) + hw * nz;
            sx_a[np] = dir_x * h;
            sy_a[np] = dir_y * h;
            sz_a[np] = dir_z * h;
            r_idx[np] = r;
            if (++np == 2) flush2();
        }
        flush2();
#else
        for (int32_t r = 0; r < n_rays; ++r) {
            const double hu = hemi[r * 3 + 0];
            const double hv = hemi[r * 3 + 1];
            const double hw = hemi[r * 3 + 2];
            const double dir_x = (hu * tx + hv * btx) + hw * nx;
            const int64_t index = v * n_rays + r;
            if (per_ray) vis_out[index] = 0.0;
            if (!(dir_x >= 0.0)) continue;
            const double dir_y = (hu * ty + hv * bty) + hw * ny;
            const double dir_z = (hu * tz + hv * btz) + hw * nz;
            const double step_x = dir_x * h;
            const double step_y = dir_y * h;
            const double step_z = dir_z * h;
            double cur_x = base_x, cur_y = base_y, cur_z = base_z;
            double ray_light = 0.0;
            int32_t s = 0;
            for (; s < skip_end; ++s) {
                const double ux = (cur_x - lo0) * inv_h;
                const double uy = (cur_y - lo1) * inv_h;
                const double uz = (cur_z - lo2) * inv_h;
                if (ux < 0.0 || ux >= d0_d || uy < 0.0 || uy >= d1_d || uz < 0.0 || uz >= d2_d) {
                    ray_light = (ux >= d0_d) ? 1.0 : sky_side;
                    s = n_ticks;
                    break;
                }
                cur_x += step_x; cur_y += step_y; cur_z += step_z;
            }
            for (; s < n_ticks; ++s) {
                const double ux = (cur_x - lo0) * inv_h;
                const double uy = (cur_y - lo1) * inv_h;
                const double uz = (cur_z - lo2) * inv_h;
                if (ux < 0.0 || ux >= d0_d || uy < 0.0 || uy >= d1_d || uz < 0.0 || uz >= d2_d) {
                    ray_light = (ux >= d0_d) ? 1.0 : sky_side;
                    break;
                }
                const int64_t ix = static_cast<int64_t>(ux);
                const int64_t iy = static_cast<int64_t>(uy);
                const int64_t iz = static_cast<int64_t>(uz);
                const uint64_t bval = bricks[(ix >> 2) * bs0 + (iy >> 2) * b2 + (iz >> 2)];
                if (bval && ((bval >> (((ix & 3) << 4) | ((iy & 3) << 2) | (iz & 3))) & 1ULL)) {
                    break;
                }
                cur_x += step_x; cur_y += step_y; cur_z += step_z;
            }
            if (per_ray) vis_out[index] = ray_light;
            light_sum += ray_light;
        }
#endif
        if (!per_ray) vis_out[v] = light_sum / static_cast<double>(n_rays);
    }
    return 0;
}

DSFF_API int32_t dsff_wheel_sky(
    const double* pts,
    const double* nrm,
    int64_t n_pts,
    const double* tri,
    int64_t n_tri,
    const double* hemi,
    int32_t n_rays,
    double h,
    int32_t skip_voxels,
    int32_t block_steps,
    double sky_side,
    double* vis_out
) {
    return march_wheel(pts, nrm, n_pts, tri, n_tri, hemi, n_rays, h, skip_voxels,
                       block_steps, sky_side, vis_out, false);
}

DSFF_API int32_t dsff_wheel_rays(
    const double* pts,
    const double* nrm,
    int64_t n_pts,
    const double* tri,
    int64_t n_tri,
    const double* hemi,
    int32_t n_rays,
    double h,
    int32_t skip_voxels,
    int32_t block_steps,
    double sky_side,
    double* vis_out
) {
    return march_wheel(pts, nrm, n_pts, tri, n_tri, hemi, n_rays, h, skip_voxels,
                       block_steps, sky_side, vis_out, true);
}

namespace {

struct Quadratic {
    double a, b, c;
    double eval(double t) const { return (a * t + b) * t + c; }

    bool split_or_const(double* cuts, int& count) const {
        const double disc = b * b - 4.0 * a * c;
        if (disc < 0.0) return true;
        const double abs_b = std::fabs(b);
        const double sum_ac = a + c;
        const double guard = abs_b * (1.0 + 1e-12) + 1e-12;
        if (c > 0.0 && sum_ac > guard && (a <= 0.0 || abs_b >= 2.0 * a * (1.0 + 1e-12))) {
            return true;
        }
        if (c < 0.0 && sum_ac < -guard && (a >= 0.0 || abs_b >= -2.0 * a * (1.0 + 1e-12))) {
            return true;
        }
        const double q = -0.5 * (b + std::copysign(std::sqrt(disc), b));
        if (std::abs(q) < std::abs(a)) cuts[count++] = q / a;
        if (std::abs(c) < std::abs(q)) cuts[count++] = c / q;
        return false;
    }
};

inline bool triangle_turn(
    double x,
    double y,
    double z,
    double dx,
    double dy,
    double zdx,
    double zdy,
    double moment,
    const double* tri,
    PodBuf<Interval>& hits,
    bool& full_cover
) {
    Quadratic tests[4];
    double cuts[10] = {-1.0, 1.0};
    int count = 2;
    bool can_pos = true;
    bool can_neg = true;

    {
        const double* e = tri + 18;
        const double* c = e + 3;
        const double base = (c[0] - x) * e[0] + c[1] * e[1] + c[2] * e[2];
        const double cosine = -y * e[1] - z * e[2];
        const double sine = z * e[1] - y * e[2];
        const double qa = base - cosine;
        const double qb = 2.0 * sine;
        const double qc = base + cosine;
        tests[3] = {qa, qb, qc};
        const int prev = count;
        if (tests[3].split_or_const(cuts, count)) {
            if (qc > 0.0) can_neg = false;
            else if (qc < 0.0) can_pos = false;
        } else if (count == prev) {
            const double abs_b = std::fabs(qb);
            if (qc > 0.0 && qa + qc > abs_b) can_neg = false;
            else if (qc < 0.0 && qa + qc < -abs_b) can_pos = false;
        }
    }

    for (int k = 0; k < 3; ++k) {
        const double* e = tri + 6 * k;
        const double* c = e + 3;
        const double base = dx * c[0] - zdy * e[0];
        const double cosine = dy * c[1] + zdx * e[1] + moment * e[2];
        const double sine = dy * c[2] - moment * e[1] + zdx * e[2];
        const double qa = base - cosine;
        const double qb = 2.0 * sine;
        const double qc = base + cosine;
        tests[k] = {qa, qb, qc};
        const int prev = count;
        if (tests[k].split_or_const(cuts, count)) {
            if (qc > 0.0) {
                can_neg = false;
                if (!can_pos) return true;
            } else if (qc < 0.0) {
                can_pos = false;
                if (!can_neg) return true;
            }
        } else if (count == prev) {
            const double abs_b = std::fabs(qb);
            if (qc > 0.0 && qa + qc > abs_b) {
                can_neg = false;
                if (!can_pos) return true;
            } else if (qc < 0.0 && qa + qc < -abs_b) {
                can_pos = false;
                if (!can_neg) return true;
            }
        }
    }
    if (count == 2) {
        const double a = tests[0].c, b = tests[1].c, c = tests[2].c, d = tests[3].c;
        if (((a >= 0 && b >= 0 && c >= 0 && d >= 0) || (a <= 0 && b <= 0 && c <= 0 && d <= 0)) && a + b + c != 0) {
            full_cover = true;
            if (!hits.push({-1.0, 1.0})) return false;
        }
        return true;
    }
    for (int i = 2; i < count; ++i) {
        const double key = cuts[i];
        int j = i - 1;
        while (j >= 0 && cuts[j] > key) {
            cuts[j + 1] = cuts[j];
            --j;
        }
        cuts[j + 1] = key;
    }
    for (int k = 1; k < count; ++k) {
        if (cuts[k] == cuts[k - 1]) continue;
        const double t = (cuts[k - 1] + cuts[k]) * 0.5;
        const double a = tests[0].eval(t), b = tests[1].eval(t);
        const double c = tests[2].eval(t), d = tests[3].eval(t);
        if (((a >= 0 && b >= 0 && c >= 0 && d >= 0) || (a <= 0 && b <= 0 && c <= 0 && d <= 0)) && a + b + c != 0 &&
            !hits.push({cuts[k - 1], cuts[k]})) {
            return false;
        }
    }
    return true;
}

bool visit_turn(
    const double* ray,
    const double* bounds,
    const double* tri,
    int64_t n,
    PodBuf<Interval>& hits,
    bool& full_cover
) {
    const double x = ray[0], y = ray[1], z = ray[2], dx = ray[3], dy = ray[4];
    const double ydx = y * dx;
    const double z2 = z * z;
    const double dx2 = dx * dx;
    const double zdx = z * dx;
    const double zdy = z * dy;
    const bool dx_nz = (dx != 0.0);
    const double moment = x * dy - ydx;

    int64_t stack[64];
    int sp = 0;
    stack[sp++] = 1;
    int64_t next_merge = 8;
    while (sp > 0) {
        const int64_t node = stack[--sp];
        const double* box = bounds + node * 4;
        if (x > box[1]) continue;
        const double d0 = box[0] - x;
        const double a = ydx + dy * (d0 > 0.0 ? d0 : 0.0);
        const double b = ydx + dy * (box[1] - x);
        const double ab_max = a > -b ? a : -b;
        const double near_r = ab_max > 0.0 ? ab_max : 0.0;
        if (near_r * near_r > (box[3] - z2) * dx2) continue;
        if (dx_nz) {
            const double far_r = -a > b ? -a : b;
            if (far_r * far_r < (box[2] - z2) * dx2) continue;
        }
        if (node >= n) {
            if (!triangle_turn(x, y, z, dx, dy, zdx, zdy, moment, tri + (node - n) * 24, hits, full_cover)) {
                return false;
            }
            if (full_cover) return true;
            if (hits.len >= next_merge) {
                if (merge_hits_check_full(hits)) {
                    full_cover = true;
                    return true;
                }
                next_merge = hits.len + 8;
            }
        } else {
            stack[sp++] = 2 * node + 1;
            stack[sp++] = 2 * node;
        }
    }
    return true;
}

#if DSFF_HAS_SSE2
inline int prune_covered_4_sse2(
    int mask,
    __m128 a,
    __m128 b,
    __m128 vly,
    __m128 vhy,
    __m128 vlz,
    __m128 vhz,
    __m128 vzdx,
    bool zdx_pos,
    __m128 c_hi_in,
    __m128 vzero,
    __m128 vsign,
    const PodBuf<Interval>& hits
) {
    if (!mask || hits.len == 0) return mask;
    const __m128 vrel = _mm_set1_ps(2e-4f);
    const __m128 vabs = _mm_set1_ps(1e-6f);
    const __m128 v1e12 = _mm_set1_ps(1e-12f);
    const __m128 vbig = _mm_set1_ps(1e20f);

    const __m128 lya = _mm_mul_ps(vly, a);
    const __m128 hya = _mm_mul_ps(vhy, a);
    const __m128 lyb = _mm_mul_ps(vly, b);
    const __m128 hyb = _mm_mul_ps(vhy, b);
    const __m128 ty_min = _mm_min_ps(_mm_min_ps(lya, hya), _mm_min_ps(lyb, hyb));
    const __m128 tz_c_min = _mm_mul_ps(zdx_pos ? vlz : vhz, vzdx);
    const __m128 c_lo_raw = _mm_add_ps(ty_min, tz_c_min);

    const __m128 lza = _mm_mul_ps(vlz, a);
    const __m128 hza = _mm_mul_ps(vhz, a);
    const __m128 lzb = _mm_mul_ps(vlz, b);
    const __m128 hzb = _mm_mul_ps(vhz, b);
    const __m128 tz_min = _mm_min_ps(_mm_min_ps(lza, hza), _mm_min_ps(lzb, hzb));
    const __m128 tz_max = _mm_max_ps(_mm_max_ps(lza, hza), _mm_max_ps(lzb, hzb));
    const __m128 ty_s_hi = _mm_mul_ps(zdx_pos ? vhy : vly, vzdx);
    const __m128 ty_s_lo = _mm_mul_ps(zdx_pos ? vly : vhy, vzdx);
    const __m128 s_lo_raw = _mm_sub_ps(tz_min, ty_s_hi);
    const __m128 s_hi_raw = _mm_sub_ps(tz_max, ty_s_lo);

    const __m128 sc_mag = _mm_max_ps(
        _mm_max_ps(_mm_andnot_ps(vsign, s_lo_raw), _mm_andnot_ps(vsign, s_hi_raw)),
        _mm_max_ps(_mm_andnot_ps(vsign, c_lo_raw), _mm_andnot_ps(vsign, c_hi_in))
    );
    const __m128 pad = _mm_add_ps(_mm_mul_ps(sc_mag, vrel), vabs);
    const __m128 c_lo = _mm_max_ps(vzero, _mm_sub_ps(c_lo_raw, pad));
    const __m128 c_hi = _mm_max_ps(v1e12, _mm_add_ps(c_hi_in, pad));
    const __m128 s_lo = _mm_sub_ps(s_lo_raw, pad);
    const __m128 s_hi = _mm_add_ps(s_hi_raw, pad);

    const __m128 s_lo_pos = _mm_cmpge_ps(s_lo, vzero);
    const __m128 c_for_lo = _mm_or_ps(_mm_and_ps(s_lo_pos, c_hi), _mm_andnot_ps(s_lo_pos, c_lo));
    const __m128 s_hi_neg = _mm_cmple_ps(s_hi, vzero);
    const __m128 c_for_hi = _mm_or_ps(_mm_and_ps(s_hi_neg, c_hi), _mm_andnot_ps(s_hi_neg, c_lo));

    const __m128 d_lo = _mm_add_ps(_mm_sqrt_ps(_mm_add_ps(_mm_mul_ps(s_lo, s_lo), _mm_mul_ps(c_for_lo, c_for_lo))), c_for_lo);
    const __m128 d_hi = _mm_add_ps(_mm_sqrt_ps(_mm_add_ps(_mm_mul_ps(s_hi, s_hi), _mm_mul_ps(c_for_hi, c_for_hi))), c_for_hi);

    const __m128 ok_box = _mm_and_ps(
        _mm_and_ps(_mm_cmpgt_ps(d_lo, v1e12), _mm_cmpgt_ps(d_hi, v1e12)),
        _mm_cmplt_ps(vhy, vbig)
    );
    const __m128 t_pad = _mm_set1_ps(5e-4f);
    const __m128 vt_lo = _mm_sub_ps(_mm_div_ps(s_lo, d_lo), t_pad);
    const __m128 vt_hi = _mm_add_ps(_mm_div_ps(s_hi, d_hi), t_pad);

    __m128 covered = vzero;
    for (int64_t hi_i = 0; hi_i < hits.len; ++hi_i) {
        const __m128 vh_lo = _mm_set1_ps(static_cast<float>(hits.data[hi_i].lo));
        const __m128 vh_hi = _mm_set1_ps(static_cast<float>(hits.data[hi_i].hi));
        covered = _mm_or_ps(
            covered,
            _mm_and_ps(_mm_cmple_ps(vh_lo, vt_lo), _mm_cmple_ps(vt_hi, vh_hi))
        );
    }
    const int cov_m = _mm_movemask_ps(_mm_and_ps(ok_box, covered));
    return mask & ~cov_m;
}
#endif

struct TurnBuildNode {
    double box[8];  // lo_x, hi_x, rmin2, rmax2, lo_y, hi_y, lo_z, hi_z
    int32_t left;
    int32_t start;
    int32_t count;
};

struct alignas(16) TurnQNode {
    float lo_x[4], hi_x[4], rmin2[4], rmax2[4], lo_y[4], hi_y[4], lo_z[4], hi_z[4];
    int32_t child[4];
    int32_t valid_mask;
};

constexpr int32_t TURN_CHILD_EMPTY = INT32_MIN;

struct alignas(16) TurnLeaf {
    float lo_x[4], hi_x[4], rmin2[4], rmax2[4], lo_y[4], hi_y[4], lo_z[4], hi_z[4];
    int32_t start;
    int32_t count;
    int32_t valid_mask;
};

struct TurnBvh {
    PodBuf<TurnQNode> qnodes;
    PodBuf<TurnLeaf> leaves;
    PodBuf<TurnONode> onodes;
    PodBuf<TurnLeafOct> oleaves;
    PodBuf<double> leaf_bounds;
    PodBuf<float> leaf_lo_y;
    PodBuf<float> leaf_hi_y;
    PodBuf<float> leaf_lo_z;
    PodBuf<float> leaf_hi_z;
    PodBuf<double> leaf_tris;
    PodBuf<TurnTriSoa> leaf_tris_soa;
    int32_t root = TURN_CHILD_EMPTY;
    bool use_avx2 = false;

    void destroy() {
        qnodes.destroy();
        leaves.destroy();
        onodes.destroy();
        oleaves.destroy();
        leaf_bounds.destroy();
        leaf_lo_y.destroy();
        leaf_hi_y.destroy();
        leaf_lo_z.destroy();
        leaf_hi_z.destroy();
        leaf_tris.destroy();
        leaf_tris_soa.destroy();
        root = TURN_CHILD_EMPTY;
        use_avx2 = false;
    }

    bool build(const double* src_bounds, const double* src_tris, int64_t n) {
        use_avx2 = dsff_sky::cpu_has_avx2();
        PodBuf<int32_t> order;
        PodBuf<TurnBuildNode> bnodes;
        PodBuf<float> cx, cr, fx0, fx1, fr0, fr1, fly, fhy, flz, fhz, fcz;
        auto cleanup = [&]() {
            order.destroy();
            bnodes.destroy();
            cx.destroy();
            cr.destroy();
            fx0.destroy();
            fx1.destroy();
            fr0.destroy();
            fr1.destroy();
            fly.destroy();
            fhy.destroy();
            flz.destroy();
            fhz.destroy();
            fcz.destroy();
        };
        if (!order.reserve(n) || !bnodes.reserve(n * 2 + 4) || !cx.reserve(n) || !cr.reserve(n) ||
            !fx0.reserve(n) || !fx1.reserve(n) || !fr0.reserve(n) || !fr1.reserve(n) ||
            !fly.reserve(n) || !fhy.reserve(n) || !flz.reserve(n) || !fhz.reserve(n) || !fcz.reserve(n)) {
            cleanup();
            return false;
        }
        for (int64_t i = 0; i < n; ++i) {
            const double* b = src_bounds + i * 4;
            const double* st = src_tris + i * 24;
            order.data[i] = static_cast<int32_t>(i);
            const float x0 = turn_f32_lo(b[0]);
            const float x1 = turn_f32_hi(b[1]);
            const float r0 = b[2] > 0.0 ? std::sqrt(static_cast<float>(b[2])) : 0.0f;
            const float r1 = b[3] > 0.0 ? std::sqrt(static_cast<float>(b[3])) : 0.0f;
            fx0.data[i] = x0;
            fx1.data[i] = x1;
            fr0.data[i] = r0;
            fr1.data[i] = r1;
            cx.data[i] = 0.5f * (x0 + x1);
            cr.data[i] = 0.5f * (r0 + r1);
            // Recover exact Y and Z bounds of triangle (A, B, C) from edges + plane vertex A.
            const double edge_l1 = std::fabs(st[0]) + std::fabs(st[1]) + std::fabs(st[2]) +
                                   std::fabs(st[6]) + std::fabs(st[7]) + std::fabs(st[8]) +
                                   std::fabs(st[12]) + std::fabs(st[13]) + std::fabs(st[14]);
            const double close_err = std::fabs(st[0] + st[6] + st[12]) +
                                     std::fabs(st[1] + st[7] + st[13]) +
                                     std::fabs(st[2] + st[8] + st[14]);
            if (close_err <= 1e-6 * (1.0 + edge_l1)) {
                const double ay = st[22];
                const double by = ay + st[1];
                const double cy = ay - st[13];
                const double ly = std::min(ay, std::min(by, cy));
                const double hy = std::max(ay, std::max(by, cy));
                const double az = st[23];
                const double bz = az + st[2];
                const double cz = az - st[14];
                const double lz = std::min(az, std::min(bz, cz));
                const double hz = std::max(az, std::max(bz, cz));
                fly.data[i] = turn_f32_lo(ly - 1e-6 * (1.0 + std::fabs(ly)));
                fhy.data[i] = turn_f32_hi(hy + 1e-6 * (1.0 + std::fabs(hy)));
                flz.data[i] = turn_f32_lo(lz - 1e-6 * (1.0 + std::fabs(lz)));
                fhz.data[i] = turn_f32_hi(hz + 1e-6 * (1.0 + std::fabs(hz)));
                fcz.data[i] = 0.5f * (flz.data[i] + fhz.data[i]);
            } else {
                fly.data[i] = -1e30f;
                fhy.data[i] = 1e30f;
                flz.data[i] = -1e30f;
                fhz.data[i] = 1e30f;
                fcz.data[i] = 0.0f;
            }
        }
        order.len = n;
        if (!bnodes.push({})) {
            cleanup();
            return false;
        }
        const int32_t leaf_limit = use_avx2 ? 8 : 4;
        const bool ok = build_node(
            bnodes, order.data, src_bounds, fx0.data, fx1.data, fr0.data, fr1.data, cx.data, cr.data,
            fly.data, fhy.data, flz.data, fhz.data, fcz.data,
            0, 0, static_cast<int32_t>(n), 0, leaf_limit
        );
        if (!ok) {
            cleanup();
            return false;
        }
        if (!leaf_bounds.reserve(n * 4) || !leaf_lo_y.reserve(n) || !leaf_hi_y.reserve(n) ||
            !leaf_lo_z.reserve(n) || !leaf_hi_z.reserve(n)) {
            cleanup();
            return false;
        }
        if (use_avx2) {
            if (!leaf_tris_soa.reserve(n) || !onodes.reserve(bnodes.len / 4 + 16) || !oleaves.reserve(bnodes.len / 2 + 16)) {
                cleanup();
                return false;
            }
            for (int64_t i = 0; i < n; ++i) {
                const int32_t idx = order.data[i];
                std::memcpy(leaf_bounds.data + i * 4, src_bounds + static_cast<int64_t>(idx) * 4, 4 * sizeof(double));
                leaf_lo_y.data[i] = fly.data[idx];
                leaf_hi_y.data[i] = fhy.data[idx];
                leaf_lo_z.data[i] = flz.data[idx];
                leaf_hi_z.data[i] = fhz.data[idx];
                const double* st = src_tris + static_cast<int64_t>(idx) * 24;
                TurnTriSoa soa{};
                for (int k = 0; k < 4; ++k) {
                    soa.e0[k] = st[k * 6 + 0];
                    soa.e1[k] = st[k * 6 + 1];
                    soa.e2[k] = st[k * 6 + 2];
                    soa.c0[k] = st[k * 6 + 3];
                    soa.c1[k] = st[k * 6 + 4];
                    soa.c2[k] = st[k * 6 + 5];
                }
                leaf_tris_soa.data[i] = soa;
            }
            leaf_bounds.len = n * 4;
            leaf_lo_y.len = n;
            leaf_hi_y.len = n;
            leaf_lo_z.len = n;
            leaf_hi_z.len = n;
            leaf_tris_soa.len = n;
            root = collapse_oct(bnodes.data, 0);
        } else {
            if (!leaf_tris.reserve(n * 24) || !qnodes.reserve(bnodes.len / 2 + 16) || !leaves.reserve(bnodes.len / 2 + 16)) {
                cleanup();
                return false;
            }
            for (int64_t i = 0; i < n; ++i) {
                const int32_t idx = order.data[i];
                std::memcpy(leaf_bounds.data + i * 4, src_bounds + static_cast<int64_t>(idx) * 4, 4 * sizeof(double));
                leaf_lo_y.data[i] = fly.data[idx];
                leaf_hi_y.data[i] = fhy.data[idx];
                leaf_lo_z.data[i] = flz.data[idx];
                leaf_hi_z.data[i] = fhz.data[idx];
                std::memcpy(leaf_tris.data + i * 24, src_tris + static_cast<int64_t>(idx) * 24, 24 * sizeof(double));
            }
            leaf_bounds.len = n * 4;
            leaf_lo_y.len = n;
            leaf_hi_y.len = n;
            leaf_lo_z.len = n;
            leaf_hi_z.len = n;
            leaf_tris.len = n * 24;
            root = collapse(bnodes.data, 0);
        }
        cleanup();
        return root != TURN_CHILD_EMPTY;
    }

    static bool build_node(
        PodBuf<TurnBuildNode>& bnodes,
        int32_t* order,
        const double* src_bounds,
        const float* fx0,
        const float* fx1,
        const float* fr0,
        const float* fr1,
        const float* cx,
        const float* cr,
        const float* fly,
        const float* fhy,
        const float* flz,
        const float* fhz,
        const float* fcz,
        int32_t ni,
        int32_t start,
        int32_t count,
        int depth,
        int32_t leaf_limit
    ) {
        double lo_x = 1e300, hi_x = -1e300, rmin2 = 1e300, rmax2 = -1e300;
        float lo_y = 1e30f, hi_y = -1e30f, lo_z = 1e30f, hi_z = -1e30f;
        float cx_lo = 1e30f, cx_hi = -1e30f, cr_lo = 1e30f, cr_hi = -1e30f;
        float hy_lo = 1e30f, hy_hi = -1e30f, cz_lo = 1e30f, cz_hi = -1e30f;
        for (int32_t i = start; i < start + count; ++i) {
            const int32_t idx = order[i];
            const double* b = src_bounds + static_cast<int64_t>(idx) * 4;
            if (b[0] < lo_x) lo_x = b[0];
            if (b[1] > hi_x) hi_x = b[1];
            if (b[2] < rmin2) rmin2 = b[2];
            if (b[3] > rmax2) rmax2 = b[3];
            if (fly[idx] < lo_y) lo_y = fly[idx];
            if (fhy[idx] > hi_y) hi_y = fhy[idx];
            if (flz[idx] < lo_z) lo_z = flz[idx];
            if (fhz[idx] > hi_z) hi_z = fhz[idx];
            const float vx = cx[idx];
            const float vr = cr[idx];
            const float vy = fhy[idx];
            const float vz = fcz[idx];
            if (vx < cx_lo) cx_lo = vx;
            if (vx > cx_hi) cx_hi = vx;
            if (vr < cr_lo) cr_lo = vr;
            if (vr > cr_hi) cr_hi = vr;
            if (vy < hy_lo) hy_lo = vy;
            if (vy > hy_hi) hy_hi = vy;
            if (vz < cz_lo) cz_lo = vz;
            if (vz > cz_hi) cz_hi = vz;
        }
        TurnBuildNode& nd = bnodes.data[ni];
        nd.box[0] = lo_x;
        nd.box[1] = hi_x;
        nd.box[2] = rmin2;
        nd.box[3] = rmax2;
        nd.box[4] = static_cast<double>(lo_y);
        nd.box[5] = static_cast<double>(hi_y);
        nd.box[6] = static_cast<double>(lo_z);
        nd.box[7] = static_cast<double>(hi_z);
        if (count <= leaf_limit || depth >= 48) {
            nd.left = -1;
            nd.start = start;
            nd.count = count;
            return true;
        }

        int32_t mid = start;
        if (count > 16) {
            constexpr int BINS = 8;
            int best_axis = -1;
            float best_split = 0.0f;
            float best_cost = 1e30f;
            const int n_axes = (count > 32) ? 4 : 3;
            for (int axis = 0; axis < n_axes; ++axis) {
                const float lo = (axis == 0) ? cx_lo : ((axis == 1) ? cr_lo : ((axis == 2) ? hy_lo : cz_lo));
                const float hi = (axis == 0) ? cx_hi : ((axis == 1) ? cr_hi : ((axis == 2) ? hy_hi : cz_hi));
                const float span = hi - lo;
                if (!(span > 1e-12f) || span > 1e20f) continue;
                const float* key = (axis == 0) ? cx : ((axis == 1) ? cr : ((axis == 2) ? fhy : fcz));
                float bx0[BINS], bx1[BINS], br0[BINS], br1[BINS], bly[BINS], bhy[BINS], blz[BINS], bhz[BINS];
                int32_t bcnt[BINS];
                for (int b = 0; b < BINS; ++b) {
                    bx0[b] = 1e30f; bx1[b] = -1e30f; br0[b] = 1e30f; br1[b] = -1e30f;
                    bly[b] = 1e30f; bhy[b] = -1e30f; blz[b] = 1e30f; bhz[b] = -1e30f; bcnt[b] = 0;
                }
                const float scale = static_cast<float>(BINS) / span;
                for (int32_t i = start; i < start + count; ++i) {
                    const int32_t idx = order[i];
                    int b = static_cast<int>((key[idx] - lo) * scale);
                    if (b < 0) b = 0;
                    if (b >= BINS) b = BINS - 1;
                    if (fx0[idx] < bx0[b]) bx0[b] = fx0[idx];
                    if (fx1[idx] > bx1[b]) bx1[b] = fx1[idx];
                    if (fr0[idx] < br0[b]) br0[b] = fr0[idx];
                    if (fr1[idx] > br1[b]) br1[b] = fr1[idx];
                    if (fly[idx] < bly[b]) bly[b] = fly[idx];
                    if (fhy[idx] > bhy[b]) bhy[b] = fhy[idx];
                    if (flz[idx] < blz[b]) blz[b] = flz[idx];
                    if (fhz[idx] > bhz[b]) bhz[b] = fhz[idx];
                    bcnt[b]++;
                }
                float rx0[BINS - 1], rx1[BINS - 1], rr0[BINS - 1], rr1[BINS - 1];
                float rly[BINS - 1], rhy[BINS - 1], rlz[BINS - 1], rhz[BINS - 1];
                int32_t rcnt[BINS - 1];
                float ax0 = 1e30f, ax1 = -1e30f, ar0 = 1e30f, ar1 = -1e30f;
                float aly = 1e30f, ahy = -1e30f, alz = 1e30f, ahz = -1e30f;
                int32_t ac = 0;
                for (int b = BINS - 1; b >= 1; --b) {
                    if (bcnt[b] > 0) {
                        if (bx0[b] < ax0) ax0 = bx0[b];
                        if (bx1[b] > ax1) ax1 = bx1[b];
                        if (br0[b] < ar0) ar0 = br0[b];
                        if (br1[b] > ar1) ar1 = br1[b];
                        if (bly[b] < aly) aly = bly[b];
                        if (bhy[b] > ahy) ahy = bhy[b];
                        if (blz[b] < alz) alz = blz[b];
                        if (bhz[b] > ahz) ahz = bhz[b];
                        ac += bcnt[b];
                    }
                    rx0[b - 1] = ax0; rx1[b - 1] = ax1; rr0[b - 1] = ar0; rr1[b - 1] = ar1;
                    rly[b - 1] = aly; rhy[b - 1] = ahy; rlz[b - 1] = alz; rhz[b - 1] = ahz; rcnt[b - 1] = ac;
                }
                ax0 = 1e30f; ax1 = -1e30f; ar0 = 1e30f; ar1 = -1e30f;
                aly = 1e30f; ahy = -1e30f; alz = 1e30f; ahz = -1e30f; ac = 0;
                for (int b = 0; b < BINS - 1; ++b) {
                    if (bcnt[b] > 0) {
                        if (bx0[b] < ax0) ax0 = bx0[b];
                        if (bx1[b] > ax1) ax1 = bx1[b];
                        if (br0[b] < ar0) ar0 = br0[b];
                        if (br1[b] > ar1) ar1 = br1[b];
                        if (bly[b] < aly) aly = bly[b];
                        if (bhy[b] > ahy) ahy = bhy[b];
                        if (blz[b] < alz) alz = blz[b];
                        if (bhz[b] > ahz) ahz = bhz[b];
                        ac += bcnt[b];
                    }
                    if (ac == 0 || rcnt[b] == 0) continue;
                    const float lyz = (ahy < 1e20f && aly > -1e20f) ? (0.4f * ((ahy - aly) + (ahz - alz))) : 0.0f;
                    const float ryz = (rhy[b] < 1e20f && rly[b] > -1e20f) ? (0.4f * ((rhy[b] - rly[b]) + (rhz[b] - rlz[b]))) : 0.0f;
                    const float lc = (2.0f * (ax1 - ax0) + (ar1 - ar0) + lyz) * static_cast<float>(ac);
                    const float rc = (2.0f * (rx1[b] - rx0[b]) + (rr1[b] - rr0[b]) + ryz) * static_cast<float>(rcnt[b]);
                    if (lc + rc < best_cost) {
                        best_cost = lc + rc;
                        best_axis = axis;
                        best_split = lo + span * (static_cast<float>(b + 1) / static_cast<float>(BINS));
                    }
                }
            }
            if (best_axis >= 0) {
                const float* key = (best_axis == 0) ? cx : ((best_axis == 1) ? cr : ((best_axis == 2) ? fhy : fcz));
                int32_t* p = std::partition(order + start, order + start + count, [key, best_split](int32_t idx) {
                    return key[idx] < best_split;
                });
                mid = static_cast<int32_t>(p - order);
            }
        }
        if (mid == start || mid == start + count) {
            const float span_x = cx_hi - cx_lo;
            const float span_r = cr_hi - cr_lo;
            if (!(span_x > 1e-12f || span_r > 1e-12f)) {
                bnodes.data[ni].left = -1;
                bnodes.data[ni].start = start;
                bnodes.data[ni].count = count;
                return true;
            }
            const float* key = span_x >= span_r ? cx : cr;
            mid = start + count / 2;
            std::nth_element(order + start, order + mid, order + start + count, [key](int32_t a, int32_t b) {
                return key[a] < key[b];
            });
        }

        const int32_t left = static_cast<int32_t>(bnodes.len);
        bnodes.data[ni].left = left;
        bnodes.data[ni].start = 0;
        bnodes.data[ni].count = 0;
        if (!bnodes.push({}) || !bnodes.push({})) return false;
        return build_node(bnodes, order, src_bounds, fx0, fx1, fr0, fr1, cx, cr, fly, fhy, flz, fhz, fcz, left, start, mid - start, depth + 1, leaf_limit) &&
               build_node(bnodes, order, src_bounds, fx0, fx1, fr0, fr1, cx, cr, fly, fhy, flz, fhz, fcz, left + 1, mid, start + count - mid, depth + 1, leaf_limit);
    }

    int32_t collapse_oct(const TurnBuildNode* bnodes, int32_t bi) {
        const TurnBuildNode& bn = bnodes[bi];
        if (bn.left < 0) {
            const int32_t li = static_cast<int32_t>(oleaves.len);
            TurnLeafOct lf{};
            lf.start = bn.start;
            lf.count = bn.count;
            if (bn.count <= 8) {
                lf.valid_mask = (1 << bn.count) - 1;
                for (int c = 0; c < 8; ++c) {
                    if (c < bn.count) {
                        const double* b = leaf_bounds.data + static_cast<int64_t>(bn.start + c) * 4;
                        lf.lo_x[c] = turn_f32_lo(b[0]);
                        lf.hi_x[c] = turn_f32_hi(b[1]);
                        lf.rmin2[c] = turn_f32_lo(b[2]);
                        lf.rmax2[c] = turn_f32_hi(b[3]);
                        lf.lo_y[c] = leaf_lo_y.data[bn.start + c];
                        lf.hi_y[c] = leaf_hi_y.data[bn.start + c];
                        lf.lo_z[c] = leaf_lo_z.data[bn.start + c];
                        lf.hi_z[c] = leaf_hi_z.data[bn.start + c];
                    } else {
                        lf.lo_x[c] = 1e30f;
                        lf.hi_x[c] = -1e30f;
                        lf.rmin2[c] = 1e30f;
                        lf.rmax2[c] = -1e30f;
                        lf.lo_y[c] = 1e30f;
                        lf.hi_y[c] = -1e30f;
                        lf.lo_z[c] = 1e30f;
                        lf.hi_z[c] = -1e30f;
                    }
                }
            } else {
                lf.valid_mask = -1;
            }
            if (!oleaves.push(lf)) return TURN_CHILD_EMPTY;
            return ~li;
        }
        int32_t ch[8] = {bn.left, bn.left + 1, -1, -1, -1, -1, -1, -1};
        int nc = 2;
        while (nc < 8) {
            int pick = -1;
            double best_perim = -1.0;
            for (int i = 0; i < nc; ++i) {
                if (bnodes[ch[i]].left >= 0) {
                    const double* b = bnodes[ch[i]].box;
                    const double r0 = b[2] > 0.0 ? std::sqrt(b[2]) : 0.0;
                    const double r1 = b[3] > 0.0 ? std::sqrt(b[3]) : 0.0;
                    const double perim = 2.0 * (b[1] - b[0]) + (r1 - r0);
                    if (perim > best_perim) {
                        best_perim = perim;
                        pick = i;
                    }
                }
            }
            if (pick < 0) break;
            const int32_t exp = ch[pick];
            ch[pick] = bnodes[exp].left;
            ch[nc++] = bnodes[exp].left + 1;
        }
        std::sort(ch, ch + nc, [bnodes](int32_t a, int32_t b) {
            return bnodes[a].box[2] < bnodes[b].box[2];
        });
        const int32_t oi = static_cast<int32_t>(onodes.len);
        if (!onodes.push({})) return TURN_CHILD_EMPTY;
        onodes.data[oi].valid_mask = (1 << nc) - 1;
        for (int c = 0; c < 8; ++c) {
            if (c < nc) {
                const double* b = bnodes[ch[c]].box;
                onodes.data[oi].lo_x[c] = turn_f32_lo(b[0]);
                onodes.data[oi].hi_x[c] = turn_f32_hi(b[1]);
                onodes.data[oi].rmin2[c] = turn_f32_lo(b[2]);
                onodes.data[oi].rmax2[c] = turn_f32_hi(b[3]);
                onodes.data[oi].lo_y[c] = static_cast<float>(b[4]);
                onodes.data[oi].hi_y[c] = static_cast<float>(b[5]);
                onodes.data[oi].lo_z[c] = static_cast<float>(b[6]);
                onodes.data[oi].hi_z[c] = static_cast<float>(b[7]);
                const int32_t sub = collapse_oct(bnodes, ch[c]);
                if (sub == TURN_CHILD_EMPTY) return TURN_CHILD_EMPTY;
                onodes.data[oi].child[c] = sub;
            } else {
                onodes.data[oi].lo_x[c] = 1e30f;
                onodes.data[oi].hi_x[c] = -1e30f;
                onodes.data[oi].rmin2[c] = 1e30f;
                onodes.data[oi].rmax2[c] = -1e30f;
                onodes.data[oi].lo_y[c] = 1e30f;
                onodes.data[oi].hi_y[c] = -1e30f;
                onodes.data[oi].lo_z[c] = 1e30f;
                onodes.data[oi].hi_z[c] = -1e30f;
                onodes.data[oi].child[c] = TURN_CHILD_EMPTY;
            }
        }
        return oi;
    }

    int32_t collapse(const TurnBuildNode* bnodes, int32_t bi) {
        const TurnBuildNode& bn = bnodes[bi];
        if (bn.left < 0) {
            const int32_t li = static_cast<int32_t>(leaves.len);
            TurnLeaf lf{};
            lf.start = bn.start;
            lf.count = bn.count;
            if (bn.count <= 4) {
                lf.valid_mask = (1 << bn.count) - 1;
                for (int c = 0; c < 4; ++c) {
                    if (c < bn.count) {
                        const double* b = leaf_bounds.data + static_cast<int64_t>(bn.start + c) * 4;
                        lf.lo_x[c] = turn_f32_lo(b[0]);
                        lf.hi_x[c] = turn_f32_hi(b[1]);
                        lf.rmin2[c] = turn_f32_lo(b[2]);
                        lf.rmax2[c] = turn_f32_hi(b[3]);
                        lf.lo_y[c] = leaf_lo_y.data[bn.start + c];
                        lf.hi_y[c] = leaf_hi_y.data[bn.start + c];
                        lf.lo_z[c] = leaf_lo_z.data[bn.start + c];
                        lf.hi_z[c] = leaf_hi_z.data[bn.start + c];
                    } else {
                        lf.lo_x[c] = 1e30f;
                        lf.hi_x[c] = -1e30f;
                        lf.rmin2[c] = 1e30f;
                        lf.rmax2[c] = -1e30f;
                        lf.lo_y[c] = 1e30f;
                        lf.hi_y[c] = -1e30f;
                        lf.lo_z[c] = 1e30f;
                        lf.hi_z[c] = -1e30f;
                    }
                }
            } else {
                lf.valid_mask = -1;
            }
            if (!leaves.push(lf)) return TURN_CHILD_EMPTY;
            return ~li;
        }
        int32_t ch[4] = {bn.left, bn.left + 1, -1, -1};
        int nc = 2;
        while (nc < 4) {
            int pick = -1;
            double best_perim = -1.0;
            for (int i = 0; i < nc; ++i) {
                if (bnodes[ch[i]].left >= 0) {
                    const double* b = bnodes[ch[i]].box;
                    const double r0 = b[2] > 0.0 ? std::sqrt(b[2]) : 0.0;
                    const double r1 = b[3] > 0.0 ? std::sqrt(b[3]) : 0.0;
                    const double perim = 2.0 * (b[1] - b[0]) + (r1 - r0);
                    if (perim > best_perim) {
                        best_perim = perim;
                        pick = i;
                    }
                }
            }
            if (pick < 0) break;
            const int32_t exp = ch[pick];
            ch[pick] = bnodes[exp].left;
            ch[nc++] = bnodes[exp].left + 1;
        }
        std::sort(ch, ch + nc, [bnodes](int32_t a, int32_t b) {
            return bnodes[a].box[2] < bnodes[b].box[2];
        });
        const int32_t qi = static_cast<int32_t>(qnodes.len);
        if (!qnodes.push({})) return TURN_CHILD_EMPTY;
        qnodes.data[qi].valid_mask = (1 << nc) - 1;
        for (int c = 0; c < 4; ++c) {
            if (c < nc) {
                const double* b = bnodes[ch[c]].box;
                qnodes.data[qi].lo_x[c] = turn_f32_lo(b[0]);
                qnodes.data[qi].hi_x[c] = turn_f32_hi(b[1]);
                qnodes.data[qi].rmin2[c] = turn_f32_lo(b[2]);
                qnodes.data[qi].rmax2[c] = turn_f32_hi(b[3]);
                qnodes.data[qi].lo_y[c] = static_cast<float>(b[4]);
                qnodes.data[qi].hi_y[c] = static_cast<float>(b[5]);
                qnodes.data[qi].lo_z[c] = static_cast<float>(b[6]);
                qnodes.data[qi].hi_z[c] = static_cast<float>(b[7]);
                const int32_t sub = collapse(bnodes, ch[c]);
                if (sub == TURN_CHILD_EMPTY) return TURN_CHILD_EMPTY;
                qnodes.data[qi].child[c] = sub;
            } else {
                qnodes.data[qi].lo_x[c] = 1e30f;
                qnodes.data[qi].hi_x[c] = -1e30f;
                qnodes.data[qi].rmin2[c] = 1e30f;
                qnodes.data[qi].rmax2[c] = -1e30f;
                qnodes.data[qi].lo_y[c] = 1e30f;
                qnodes.data[qi].hi_y[c] = -1e30f;
                qnodes.data[qi].lo_z[c] = 1e30f;
                qnodes.data[qi].hi_z[c] = -1e30f;
                qnodes.data[qi].child[c] = TURN_CHILD_EMPTY;
            }
        }
        return qi;
    }

    bool visit(const double* ray, PodBuf<Interval>& hits, bool& full_cover) const {
#if defined(_MSC_VER) && defined(_M_X64)
        if (use_avx2) {
            return dsff_wheels::visit_turn_bvh_avx2(
                ray, onodes.data, oleaves.data, leaf_bounds.data, leaf_tris_soa.data,
                leaf_tris_soa.len, root, hits, full_cover
            );
        }
#endif
        const double x = ray[0], y = ray[1], z = ray[2], dx = ray[3], dy = ray[4];
        const double ydx = y * dx;
        const double z2 = z * z;
        const double dx2 = dx * dx;
        const double zdx = z * dx;
        const double zdy = z * dy;
        const bool dx_nz = (dx != 0.0);
        const double moment = x * dy - ydx;

        const TurnQNode* ndata = qnodes.data;
        const TurnLeaf* ldata = leaves.data;
        const double* lb = leaf_bounds.data;
        const double* lt = leaf_tris.data;

        const double ray_mag = std::fabs(x) + std::fabs(y) + std::fabs(z) + std::fabs(dx) + std::fabs(dy);
        if (!(ray_mag < 1e4)) {
            const int64_t n = leaf_bounds.len / 4;
            int64_t next_merge = 8;
            for (int64_t k = 0; k < n; ++k) {
                const double* tb = lb + k * 4;
                if (x > tb[1]) continue;
                const double td0 = tb[0] - x;
                const double ta = ydx + dy * (td0 > 0.0 ? td0 : 0.0);
                const double tb_v = ydx + dy * (tb[1] - x);
                const double tab = ta > -tb_v ? ta : -tb_v;
                const double tnear = tab > 0.0 ? tab : 0.0;
                if (tnear * tnear > (tb[3] - z2) * dx2) continue;
                if (dx_nz) {
                    const double tfar = -ta > tb_v ? -ta : tb_v;
                    if (tfar * tfar < (tb[2] - z2) * dx2) continue;
                }
                if (!triangle_turn(x, y, z, dx, dy, zdx, zdy, moment, lt + k * 24, hits, full_cover)) {
                    return false;
                }
                if (full_cover) return true;
                if (hits.len >= next_merge) {
                    if (merge_hits_check_full(hits)) {
                        full_cover = true;
                        return true;
                    }
                    next_merge = hits.len + 8;
                }
            }
            return true;
        }

        const float fx = static_cast<float>(x);
        const float fydx = static_cast<float>(ydx);
        const float fdy = static_cast<float>(dy);
        const float fz2 = static_cast<float>(z2);
        const float fdx2 = static_cast<float>(dx2);
        const float fzdx = static_cast<float>(zdx);
        const bool dx_pos = (dx > 0.0);
        const bool zdx_pos = (zdx >= 0.0);
        const float eps_x = std::fabs(fx) * 1e-5f + 1e-5f;
        // Over upper half-turn theta in [-pi/2, pi/2], d_y(theta) = dy*cos(theta) >= 0 and
        // p_y(theta) = y*cos(theta) - z*sin(theta) >= py_min -> any hit must have hi_y >= py_min.
        const double py_min = (y >= 0.0) ? -std::fabs(z) : -std::sqrt(y * y + z * z);
        const float f_pymin = turn_f32_lo(py_min) - (std::fabs(static_cast<float>(py_min)) * 1e-5f + 1e-5f);

#if DSFF_HAS_SSE2
        const __m128 vx = _mm_set1_ps(fx);
        const __m128 vx_lo = _mm_set1_ps(fx - eps_x);
        const __m128 vpymin = _mm_set1_ps(f_pymin);
        const __m128 vydx = _mm_set1_ps(fydx);
        const __m128 vdy = _mm_set1_ps(fdy);
        const __m128 vz2 = _mm_set1_ps(fz2);
        const __m128 vdx2 = _mm_set1_ps(fdx2);
        const __m128 vzdx = _mm_set1_ps(fzdx);
        const __m128 vzero = _mm_setzero_ps();
        const __m128 vsign = _mm_set1_ps(-0.0f);
        const __m128 vrel = _mm_set1_ps(5e-5f);
        const __m128 vabs = _mm_set1_ps(1e-7f);
#else
        (void)fzdx;
        (void)dx_pos;
        (void)zdx_pos;
#endif

        int32_t stack[192];
        int sp = 0;
        stack[sp++] = root;
        while (sp > 0) {
            const int32_t cur = stack[--sp];
            if (cur < 0) {
                const TurnLeaf& lf = ldata[~cur];
#if DSFF_HAS_SSE2
                if (lf.valid_mask >= 0) {
                    const __m128 vlo = _mm_loadu_ps(lf.lo_x);
                    const __m128 vhi = _mm_loadu_ps(lf.hi_x);
                    const __m128 vhy = _mm_loadu_ps(lf.hi_y);
                    __m128 ok = _mm_and_ps(_mm_cmple_ps(vx_lo, vhi), _mm_cmple_ps(vpymin, vhy));
                    int lmask = _mm_movemask_ps(ok) & lf.valid_mask;
                    if (!lmask) continue;
                    const __m128 d0 = _mm_max_ps(vzero, _mm_sub_ps(vlo, vx));
                    const __m128 a = _mm_add_ps(vydx, _mm_mul_ps(vdy, d0));
                    const __m128 b = _mm_add_ps(vydx, _mm_mul_ps(vdy, _mm_sub_ps(vhi, vx)));
                    const __m128 neg_b = _mm_sub_ps(vzero, b);
                    const __m128 near_r = _mm_max_ps(vzero, _mm_max_ps(a, neg_b));
                    const __m128 near2 = _mm_mul_ps(near_r, near_r);
                    const __m128 rmax_rhs = _mm_mul_ps(_mm_sub_ps(_mm_loadu_ps(lf.rmax2), vz2), vdx2);
                    const __m128 rmax_pad = _mm_add_ps(_mm_mul_ps(_mm_max_ps(near2, _mm_andnot_ps(vsign, rmax_rhs)), vrel), vabs);
                    ok = _mm_and_ps(ok, _mm_cmple_ps(near2, _mm_add_ps(rmax_rhs, rmax_pad)));
                    __m128 vly = vzero, vlz = vzero, vhz = vzero, cos_lhs = vzero;
                    if (dx_nz) {
                        const __m128 neg_a = _mm_sub_ps(vzero, a);
                        const __m128 far_r = _mm_max_ps(neg_a, b);
                        const __m128 far2 = _mm_mul_ps(far_r, far_r);
                        const __m128 rmin_rhs = _mm_mul_ps(_mm_sub_ps(_mm_loadu_ps(lf.rmin2), vz2), vdx2);
                        const __m128 rmin_pad = _mm_add_ps(_mm_mul_ps(_mm_max_ps(far2, _mm_andnot_ps(vsign, rmin_rhs)), vrel), vabs);
                        ok = _mm_and_ps(ok, _mm_cmpge_ps(_mm_add_ps(far2, rmin_pad), rmin_rhs));
                        if (dx_pos) {
                            vly = _mm_loadu_ps(lf.lo_y);
                            vlz = _mm_loadu_ps(lf.lo_z);
                            vhz = _mm_loadu_ps(lf.hi_z);
                            const __m128 ty_max = _mm_max_ps(
                                _mm_max_ps(_mm_mul_ps(vly, a), _mm_mul_ps(vhy, a)),
                                _mm_max_ps(_mm_mul_ps(vly, b), _mm_mul_ps(vhy, b))
                            );
                            const __m128 tz_max = _mm_mul_ps(zdx_pos ? vhz : vlz, vzdx);
                            cos_lhs = _mm_add_ps(ty_max, tz_max);
                            const __m128 cos_pad = _mm_add_ps(
                                _mm_mul_ps(_mm_max_ps(_mm_andnot_ps(vsign, ty_max), _mm_andnot_ps(vsign, tz_max)), vrel),
                                vabs
                            );
                            ok = _mm_and_ps(ok, _mm_cmpge_ps(_mm_add_ps(cos_lhs, cos_pad), vzero));
                        }
                    }
                    lmask = _mm_movemask_ps(ok) & lf.valid_mask;
                    if (lmask && dx_pos && hits.len > 0) {
                        lmask = prune_covered_4_sse2(lmask, a, b, vly, vhy, vlz, vhz, vzdx, zdx_pos, cos_lhs, vzero, vsign, hits);
                    }
                    if (!lmask) continue;
                    for (int c = 0; c < lf.count; ++c) {
                        if (!(lmask & (1 << c))) continue;
                        const int32_t k = lf.start + c;
                        const double* tb = lb + static_cast<int64_t>(k) * 4;
                        if (x > tb[1]) continue;
                        const double td0 = tb[0] - x;
                        const double ta = ydx + dy * (td0 > 0.0 ? td0 : 0.0);
                        const double tb_v = ydx + dy * (tb[1] - x);
                        const double tab = ta > -tb_v ? ta : -tb_v;
                        const double tnear = tab > 0.0 ? tab : 0.0;
                        if (tnear * tnear > (tb[3] - z2) * dx2) continue;
                        if (dx_nz) {
                            const double tfar = -ta > tb_v ? -ta : tb_v;
                            if (tfar * tfar < (tb[2] - z2) * dx2) continue;
                        }
                        const int64_t prev_len = hits.len;
                        if (!triangle_turn(x, y, z, dx, dy, zdx, zdy, moment, lt + static_cast<int64_t>(k) * 24, hits, full_cover)) {
                            return false;
                        }
                        if (full_cover) return true;
                        if (hits.len > prev_len) {
                            if (merge_hits_check_full(hits)) {
                                full_cover = true;
                                return true;
                            }
                        }
                    }
                    continue;
                }
#endif
                const int32_t end = lf.start + lf.count;
                for (int32_t k = lf.start; k < end; ++k) {
                    const double* tb = lb + static_cast<int64_t>(k) * 4;
                    if (x > tb[1]) continue;
                    const double td0 = tb[0] - x;
                    const double ta = ydx + dy * (td0 > 0.0 ? td0 : 0.0);
                    const double tb_v = ydx + dy * (tb[1] - x);
                    const double tab = ta > -tb_v ? ta : -tb_v;
                    const double tnear = tab > 0.0 ? tab : 0.0;
                    if (tnear * tnear > (tb[3] - z2) * dx2) continue;
                    if (dx_nz) {
                        const double tfar = -ta > tb_v ? -ta : tb_v;
                        if (tfar * tfar < (tb[2] - z2) * dx2) continue;
                    }
                    const int64_t prev_len = hits.len;
                    if (!triangle_turn(x, y, z, dx, dy, zdx, zdy, moment, lt + static_cast<int64_t>(k) * 24, hits, full_cover)) {
                        return false;
                    }
                    if (full_cover) return true;
                    if (hits.len > prev_len) {
                        if (merge_hits_check_full(hits)) {
                            full_cover = true;
                            return true;
                        }
                    }
                }
                continue;
            }
            const TurnQNode& nd = ndata[cur];
            int mask = 0;
#if DSFF_HAS_SSE2
            const __m128 vlo = _mm_loadu_ps(nd.lo_x);
            const __m128 vhi = _mm_loadu_ps(nd.hi_x);
            const __m128 vhy = _mm_loadu_ps(nd.hi_y);
            __m128 ok = _mm_and_ps(_mm_cmple_ps(vx_lo, vhi), _mm_cmple_ps(vpymin, vhy));
            if (!(_mm_movemask_ps(ok) & nd.valid_mask)) continue;
            const __m128 d0 = _mm_max_ps(vzero, _mm_sub_ps(vlo, vx));
            const __m128 a = _mm_add_ps(vydx, _mm_mul_ps(vdy, d0));
            const __m128 b = _mm_add_ps(vydx, _mm_mul_ps(vdy, _mm_sub_ps(vhi, vx)));
            const __m128 neg_b = _mm_sub_ps(vzero, b);
            const __m128 near_r = _mm_max_ps(vzero, _mm_max_ps(a, neg_b));
            const __m128 near2 = _mm_mul_ps(near_r, near_r);
            const __m128 rmax_rhs = _mm_mul_ps(_mm_sub_ps(_mm_loadu_ps(nd.rmax2), vz2), vdx2);
            const __m128 rmax_pad = _mm_add_ps(_mm_mul_ps(_mm_max_ps(near2, _mm_andnot_ps(vsign, rmax_rhs)), vrel), vabs);
            ok = _mm_and_ps(ok, _mm_cmple_ps(near2, _mm_add_ps(rmax_rhs, rmax_pad)));
            __m128 vly = vzero, vlz = vzero, vhz = vzero, cos_lhs = vzero;
            if (dx_nz) {
                const __m128 neg_a = _mm_sub_ps(vzero, a);
                const __m128 far_r = _mm_max_ps(neg_a, b);
                const __m128 far2 = _mm_mul_ps(far_r, far_r);
                const __m128 rmin_rhs = _mm_mul_ps(_mm_sub_ps(_mm_loadu_ps(nd.rmin2), vz2), vdx2);
                const __m128 rmin_pad = _mm_add_ps(_mm_mul_ps(_mm_max_ps(far2, _mm_andnot_ps(vsign, rmin_rhs)), vrel), vabs);
                ok = _mm_and_ps(ok, _mm_cmpge_ps(_mm_add_ps(far2, rmin_pad), rmin_rhs));
                if (dx_pos) {
                    vly = _mm_loadu_ps(nd.lo_y);
                    vlz = _mm_loadu_ps(nd.lo_z);
                    vhz = _mm_loadu_ps(nd.hi_z);
                    const __m128 ty_max = _mm_max_ps(
                        _mm_max_ps(_mm_mul_ps(vly, a), _mm_mul_ps(vhy, a)),
                        _mm_max_ps(_mm_mul_ps(vly, b), _mm_mul_ps(vhy, b))
                    );
                    const __m128 tz_max = _mm_mul_ps(zdx_pos ? vhz : vlz, vzdx);
                    cos_lhs = _mm_add_ps(ty_max, tz_max);
                    const __m128 cos_pad = _mm_add_ps(
                        _mm_mul_ps(_mm_max_ps(_mm_andnot_ps(vsign, ty_max), _mm_andnot_ps(vsign, tz_max)), vrel),
                        vabs
                    );
                    ok = _mm_and_ps(ok, _mm_cmpge_ps(_mm_add_ps(cos_lhs, cos_pad), vzero));
                }
            }
            mask = _mm_movemask_ps(ok) & nd.valid_mask;
            if (mask && dx_pos && hits.len > 0) {
                mask = prune_covered_4_sse2(mask, a, b, vly, vhy, vlz, vhz, vzdx, zdx_pos, cos_lhs, vzero, vsign, hits);
            }
#else
            for (int c = 0; c < 4; ++c) {
                if (nd.child[c] == TURN_CHILD_EMPTY) continue;
                if (fx - eps_x > nd.hi_x[c]) continue;
                const float d0 = nd.lo_x[c] - fx;
                const float a = fydx + fdy * (d0 > 0.0f ? d0 : 0.0f);
                const float b = fydx + fdy * (nd.hi_x[c] - fx);
                const float ab_max = a > -b ? a : -b;
                const float near_r = ab_max > 0.0f ? ab_max : 0.0f;
                const float near2 = near_r * near_r;
                const float rmax_rhs = (nd.rmax2[c] - fz2) * fdx2;
                const float rmax_pad = std::max(near2, std::fabs(rmax_rhs)) * 5e-4f + 1e-4f;
                if (near2 > rmax_rhs + rmax_pad) continue;
                if (dx_nz) {
                    const float far_r = -a > b ? -a : b;
                    const float far2 = far_r * far_r;
                    const float rmin_rhs = (nd.rmin2[c] - fz2) * fdx2;
                    const float rmin_pad = std::max(far2, std::fabs(rmin_rhs)) * 5e-4f + 1e-4f;
                    if (far2 + rmin_pad < rmin_rhs) continue;
                }
                mask |= (1 << c);
            }
#endif
            if (mask & 8) stack[sp++] = nd.child[3];
            if (mask & 4) stack[sp++] = nd.child[2];
            if (mask & 2) stack[sp++] = nd.child[1];
            if (mask & 1) stack[sp++] = nd.child[0];
        }
        return true;
    }
};

struct TurnBvhCacheSlot {
    int64_t n = 0;
    uint64_t hash = 0;
    uint64_t stamp = 0;
    double* bounds_copy = nullptr;
    double* tris_copy = nullptr;
    TurnBvh bvh;
};

constexpr int TURN_CACHE_SLOTS = 8;
TurnBvhCacheSlot g_turn_cache[TURN_CACHE_SLOTS];
uint64_t g_turn_cache_clock = 0;
#if !defined(__EMSCRIPTEN__)
std::mutex g_turn_cache_mu;
#endif

inline uint64_t fnv1a_bytes(const void* data, size_t len, uint64_t seed = 14695981039346656037ULL) {
    const uint64_t* p64 = static_cast<const uint64_t*>(data);
    const size_t n64 = len / 8;
    const size_t step = n64 > 2048 ? (n64 / 2048) : 1;
    uint64_t h = seed ^ static_cast<uint64_t>(len);
    for (size_t i = 0; i < n64; i += step) {
        h ^= p64[i];
        h *= 1099511628211ULL;
    }
    if (n64 > 0) {
        h ^= p64[n64 - 1];
        h *= 1099511628211ULL;
    }
    return h;
}

}  // namespace

// rays: (R,5) in the upward frame, bounds: (2*N,4), tri: (N,4,6)
DSFF_API int32_t dsff_wheel_turn(const double* rays, int64_t nr, const double* bounds,
                                const double* tri, int64_t n, double* blocked) {
    if (n <= 0) return -2;
    if (nr <= 0) return 0;
    const double* leaf_bounds = bounds + n * 4;
    const bool use_cache = (n >= 32 && n <= 120000);
    TurnBvh local_bvh;
    const TurnBvh* active_bvh = nullptr;
    bool use_bvh = false;
#if !defined(__EMSCRIPTEN__)
    std::unique_lock<std::mutex> lock(g_turn_cache_mu, std::defer_lock);
#endif

    if (use_cache) {
        const size_t b_bytes = static_cast<size_t>(n) * 4u * sizeof(double);
        const size_t t_bytes = static_cast<size_t>(n) * 24u * sizeof(double);
        uint64_t h = fnv1a_bytes(leaf_bounds, b_bytes);
        h = fnv1a_bytes(tri, t_bytes, h);
#if !defined(__EMSCRIPTEN__)
        lock.lock();
#endif
        int hit_slot = -1;
        for (int s = 0; s < TURN_CACHE_SLOTS; ++s) {
            if (g_turn_cache[s].n == n && g_turn_cache[s].hash == h &&
                g_turn_cache[s].bounds_copy && g_turn_cache[s].tris_copy &&
                std::memcmp(g_turn_cache[s].bounds_copy, leaf_bounds, b_bytes) == 0 &&
                std::memcmp(g_turn_cache[s].tris_copy, tri, t_bytes) == 0) {
                hit_slot = s;
                break;
            }
        }
        if (hit_slot >= 0) {
            g_turn_cache[hit_slot].stamp = ++g_turn_cache_clock;
            active_bvh = &g_turn_cache[hit_slot].bvh;
            use_bvh = true;
        } else {
            int victim = 0;
            for (int s = 1; s < TURN_CACHE_SLOTS; ++s) {
                if (g_turn_cache[s].stamp < g_turn_cache[victim].stamp) victim = s;
            }
            TurnBvhCacheSlot& slot = g_turn_cache[victim];
            slot.bvh.destroy();
            std::free(slot.bounds_copy);
            std::free(slot.tris_copy);
            slot.bounds_copy = nullptr;
            slot.tris_copy = nullptr;
            slot.n = 0;
            slot.hash = 0;
            if (slot.bvh.build(leaf_bounds, tri, n)) {
                slot.bounds_copy = static_cast<double*>(std::malloc(b_bytes));
                slot.tris_copy = static_cast<double*>(std::malloc(t_bytes));
                if (slot.bounds_copy && slot.tris_copy) {
                    std::memcpy(slot.bounds_copy, leaf_bounds, b_bytes);
                    std::memcpy(slot.tris_copy, tri, t_bytes);
                    slot.n = n;
                    slot.hash = h;
                    slot.stamp = ++g_turn_cache_clock;
                } else {
                    std::free(slot.bounds_copy);
                    std::free(slot.tris_copy);
                    slot.bounds_copy = nullptr;
                    slot.tris_copy = nullptr;
                }
                active_bvh = &slot.bvh;
                use_bvh = true;
            }
        }
    } else if (n >= 32) {
        if (local_bvh.build(leaf_bounds, tri, n)) {
            active_bvh = &local_bvh;
            use_bvh = true;
        }
    }

    PodBuf<Interval> hits;
    const double full_angle = 2.0 * (std::atan(1.0) - std::atan(-1.0));
    for (int64_t i = 0; i < nr; ++i) {
        hits.len = 0;
        bool full_cover = false;
        const bool ok = use_bvh
            ? active_bvh->visit(rays + i * 5, hits, full_cover)
            : visit_turn(rays + i * 5, bounds, tri, n, hits, full_cover);
        if (!ok) {
            hits.destroy();
            local_bvh.destroy();
            return -1;
        }
        if (full_cover) {
            blocked[i] = full_angle;
            continue;
        }
        blocked[i] = 0.0;
        if (!hits.len) continue;
        std::sort(hits.data, hits.data + hits.len,
                  [](Interval a, Interval b) { return a.lo < b.lo; });
        Interval span = hits.data[0];
        for (int64_t j = 1; j < hits.len; ++j) {
            const Interval next = hits.data[j];
            if (next.lo <= span.hi) span.hi = std::max(span.hi, next.hi);
            else {
                blocked[i] += 2.0 * (std::atan(span.hi) - std::atan(span.lo));
                span = next;
            }
        }
        blocked[i] += 2.0 * (std::atan(span.hi) - std::atan(span.lo));
    }
    hits.destroy();
    local_bvh.destroy();
    return 0;
}

DSFF_API void* dsff_wheel_turn_bvh_create(const double* bounds, const double* tri, int64_t n) {
    if (n <= 0 || !bounds || !tri) return nullptr;
    TurnBvh* bvh = static_cast<TurnBvh*>(std::calloc(1, sizeof(TurnBvh)));
    if (!bvh) return nullptr;
    bvh->root = TURN_CHILD_EMPTY;
    if (!bvh->build(bounds + n * 4, tri, n)) {
        bvh->destroy();
        std::free(bvh);
        return nullptr;
    }
    return bvh;
}

DSFF_API void dsff_wheel_turn_bvh_destroy(void* handle) {
    if (!handle) return;
    TurnBvh* bvh = static_cast<TurnBvh*>(handle);
    bvh->destroy();
    std::free(bvh);
}

DSFF_API int32_t dsff_wheel_turn_bvh_query(const void* handle, const double* rays, int64_t nr, double* blocked) {
    if (!handle) return -2;
    if (nr <= 0) return 0;
    if (!rays || !blocked) return -2;
    const TurnBvh* bvh = static_cast<const TurnBvh*>(handle);
    PodBuf<Interval> hits;
    const double full_angle = 2.0 * (std::atan(1.0) - std::atan(-1.0));
    for (int64_t i = 0; i < nr; ++i) {
        hits.len = 0;
        bool full_cover = false;
        if (!bvh->visit(rays + i * 5, hits, full_cover)) {
            hits.destroy();
            return -1;
        }
        if (full_cover) {
            blocked[i] = full_angle;
            continue;
        }
        blocked[i] = 0.0;
        if (!hits.len) continue;
        std::sort(hits.data, hits.data + hits.len,
                  [](Interval a, Interval b) { return a.lo < b.lo; });
        Interval span = hits.data[0];
        for (int64_t j = 1; j < hits.len; ++j) {
            const Interval next = hits.data[j];
            if (next.lo <= span.hi) span.hi = std::max(span.hi, next.hi);
            else {
                blocked[i] += 2.0 * (std::atan(span.hi) - std::atan(span.lo));
                span = next;
            }
        }
        blocked[i] += 2.0 * (std::atan(span.hi) - std::atan(span.lo));
    }
    hits.destroy();
    return 0;
}

// Exact replacement for wheels._scatter_depth_needed and _scatter_depth_full.
// Uses transposed w0/w1/w2 + SIMD (AVX2 4-wide / SSE2 2-wide) and exact trunc-in-[0, n_grid) instead of std::floor.
DSFF_API int64_t dsff_wheel_side_depth_scatter(
    const double* tc,
    int64_t mt,
    const double* w,
    int64_t ns,
    int32_t all_in,
    const uint8_t* needed_flat,
    double* depth_flat,
    int32_t n_grid,
    double oz,
    double oy,
    double inv_cell,
    double cz,
    double cy,
    double r2,
    double face,
    double outboard,
    double lo0,
    double lo1,
    double lo2,
    double hi0,
    double hi1,
    double hi2
) {
    if (n_grid <= 0) return -2;
    if (mt <= 0 || ns <= 0) return 0;

    // Transpose (ns, 3) -> 3 contiguous arrays once for all mt triangles.
    double w0_stack[4096], w1_stack[4096], w2_stack[4096];
    double* w0_arr = w0_stack;
    double* w1_arr = w1_stack;
    double* w2_arr = w2_stack;
    double* w_heap = nullptr;
    if (ns > 4096) {
        w_heap = static_cast<double*>(std::malloc(static_cast<size_t>(ns) * 3u * sizeof(double)));
        if (!w_heap) return -1;
        w0_arr = w_heap;
        w1_arr = w_heap + ns;
        w2_arr = w_heap + ns * 2;
    }
    for (int64_t s = 0; s < ns; ++s) {
        w0_arr[s] = w[s * 3 + 0];
        w1_arr[s] = w[s * 3 + 1];
        w2_arr[s] = w[s * 3 + 2];
    }

#if defined(_MSC_VER) && defined(_M_X64)
    if (dsff_sky::cpu_has_avx2()) {
        const int64_t res = dsff_wheels::wheel_side_depth_scatter_avx2(
            tc, mt, w0_arr, w1_arr, w2_arr, ns, all_in, needed_flat, depth_flat, n_grid,
            oz, oy, inv_cell, cz, cy, r2, face, outboard, lo0, lo1, lo2, hi0, hi1, hi2
        );
        std::free(w_heap);
        return res;
    }
#endif

    const double ng_d = static_cast<double>(n_grid);
    int64_t cnt = 0;
#if DSFF_HAS_SSE2
    const __m128d voz = _mm_set1_pd(oz);
    const __m128d voy = _mm_set1_pd(oy);
    const __m128d vinv = _mm_set1_pd(inv_cell);
    const __m128d vzero = _mm_setzero_pd();
    const __m128d vng = _mm_set1_pd(ng_d);
#endif

    for (int64_t t = 0; t < mt; ++t) {
        const double* tr = tc + t * 9;
        const double t0x = tr[0], t0y = tr[1], t0z = tr[2];
        const double t1x = tr[3], t1y = tr[4], t1z = tr[5];
        const double t2x = tr[6], t2y = tr[7], t2z = tr[8];
        int64_t s = 0;
#if DSFF_HAS_SSE2
        const __m128d vt0z = _mm_set1_pd(t0z), vt1z = _mm_set1_pd(t1z), vt2z = _mm_set1_pd(t2z);
        const __m128d vt0y = _mm_set1_pd(t0y), vt1y = _mm_set1_pd(t1y), vt2y = _mm_set1_pd(t2y);
        if (needed_flat) {
            const double t_max_x = std::max(std::max(t0x * outboard, t1x * outboard), t2x * outboard);
            const double t_min_z = std::min(std::min(t0z, t1z), t2z);
            const double t_max_z = std::max(std::max(t0z, t1z), t2z);
            const double t_min_y = std::min(std::min(t0y, t1y), t2y);
            const double t_max_y = std::max(std::max(t0y, t1y), t2y);
            int32_t fi0 = static_cast<int32_t>(std::floor((t_min_z - oz) * inv_cell));
            int32_t fi1 = static_cast<int32_t>(std::floor((t_max_z - oz) * inv_cell));
            int32_t ui0 = static_cast<int32_t>(std::floor((t_min_y - oy) * inv_cell));
            int32_t ui1 = static_cast<int32_t>(std::floor((t_max_y - oy) * inv_cell));
            if (fi1 < 0 || fi0 >= n_grid || ui1 < 0 || ui0 >= n_grid) continue;
            if (fi0 < 0) fi0 = 0;
            if (fi1 >= n_grid) fi1 = n_grid - 1;
            if (ui0 < 0) ui0 = 0;
            if (ui1 >= n_grid) ui1 = n_grid - 1;
            if (ns >= 4 && static_cast<int64_t>(fi1 - fi0 + 1) * (ui1 - ui0 + 1) <= 256) {
                bool any_can_update = false;
                for (int32_t fi = fi0; fi <= fi1 && !any_can_update; ++fi) {
                    const double* drow = depth_flat + static_cast<int64_t>(fi) * n_grid;
                    for (int32_t ui = ui0; ui <= ui1; ++ui) {
                        if (t_max_x > drow[ui]) {
                            any_can_update = true;
                            break;
                        }
                    }
                }
                if (!any_can_update) continue;
            }
            for (; s + 2 <= ns; s += 2) {
                const __m128d vw0 = _mm_loadu_pd(w0_arr + s);
                const __m128d vw1 = _mm_loadu_pd(w1_arr + s);
                const __m128d vw2 = _mm_loadu_pd(w2_arr + s);
                const __m128d pz = _mm_add_pd(_mm_add_pd(_mm_mul_pd(vw0, vt0z), _mm_mul_pd(vw1, vt1z)), _mm_mul_pd(vw2, vt2z));
                const __m128d fz = _mm_mul_pd(_mm_sub_pd(pz, voz), vinv);
                const __m128d okz = _mm_and_pd(_mm_cmpge_pd(fz, vzero), _mm_cmplt_pd(fz, vng));
                if (!_mm_movemask_pd(okz)) continue;
                const __m128d py = _mm_add_pd(_mm_add_pd(_mm_mul_pd(vw0, vt0y), _mm_mul_pd(vw1, vt1y)), _mm_mul_pd(vw2, vt2y));
                const __m128d fy = _mm_mul_pd(_mm_sub_pd(py, voy), vinv);
                const __m128d ok = _mm_and_pd(okz, _mm_and_pd(_mm_cmpge_pd(fy, vzero), _mm_cmplt_pd(fy, vng)));
                const int om = _mm_movemask_pd(ok);
                if (!om) continue;
                const __m128i fiv = _mm_cvttpd_epi32(fz);
                const __m128i uiv = _mm_cvttpd_epi32(fy);
                alignas(16) double pzv[2], pyv[2];
                _mm_store_pd(pzv, pz);
                _mm_store_pd(pyv, py);
                for (int lane = 0; lane < 2; ++lane) {
                    if (!(om & (1 << lane))) continue;
                    const int32_t fi = lane == 0 ? _mm_cvtsi128_si32(fiv) : _mm_cvtsi128_si32(_mm_srli_si128(fiv, 4));
                    const int32_t ui = lane == 0 ? _mm_cvtsi128_si32(uiv) : _mm_cvtsi128_si32(_mm_srli_si128(uiv, 4));
                    const int64_t flat = static_cast<int64_t>(fi) * n_grid + ui;
                    if (!needed_flat[flat]) continue;
                    const int64_t si = s + lane;
                    const double px = (w0_arr[si] * t0x + w1_arr[si] * t1x) + w2_arr[si] * t2x;
                    if (!all_in) {
                        if (px < lo0 || px > hi0 || pyv[lane] < lo1 || pyv[lane] > hi1 || pzv[lane] < lo2 || pzv[lane] > hi2) continue;
                    }
                    const double x = px * outboard;
                    if (x > depth_flat[flat]) {
                        const double dz = pzv[lane] - cz;
                        const double dy = pyv[lane] - cy;
                        if (!((dz * dz + dy * dy < r2) && (x < face))) {
                            depth_flat[flat] = x;
                        }
                    }
                }
            }
        } else {
            const __m128d vt0x = _mm_set1_pd(t0x), vt1x = _mm_set1_pd(t1x), vt2x = _mm_set1_pd(t2x);
            for (; s + 2 <= ns; s += 2) {
                const __m128d vw0 = _mm_loadu_pd(w0_arr + s);
                const __m128d vw1 = _mm_loadu_pd(w1_arr + s);
                const __m128d vw2 = _mm_loadu_pd(w2_arr + s);
                const __m128d px = _mm_add_pd(_mm_add_pd(_mm_mul_pd(vw0, vt0x), _mm_mul_pd(vw1, vt1x)), _mm_mul_pd(vw2, vt2x));
                const __m128d py = _mm_add_pd(_mm_add_pd(_mm_mul_pd(vw0, vt0y), _mm_mul_pd(vw1, vt1y)), _mm_mul_pd(vw2, vt2y));
                const __m128d pz = _mm_add_pd(_mm_add_pd(_mm_mul_pd(vw0, vt0z), _mm_mul_pd(vw1, vt1z)), _mm_mul_pd(vw2, vt2z));
                const __m128d fz = _mm_mul_pd(_mm_sub_pd(pz, voz), vinv);
                const __m128d fy = _mm_mul_pd(_mm_sub_pd(py, voy), vinv);
                const int om = _mm_movemask_pd(_mm_and_pd(
                    _mm_and_pd(_mm_cmpge_pd(fz, vzero), _mm_cmplt_pd(fz, vng)),
                    _mm_and_pd(_mm_cmpge_pd(fy, vzero), _mm_cmplt_pd(fy, vng))
                ));
                const __m128i fiv = _mm_cvttpd_epi32(fz);
                const __m128i uiv = _mm_cvttpd_epi32(fy);
                alignas(16) double pxv[2], pyv[2], pzv[2];
                _mm_store_pd(pxv, px);
                _mm_store_pd(pyv, py);
                _mm_store_pd(pzv, pz);
                for (int lane = 0; lane < 2; ++lane) {
                    if (!all_in) {
                        if (pxv[lane] < lo0 || pxv[lane] > hi0 || pyv[lane] < lo1 || pyv[lane] > hi1 || pzv[lane] < lo2 || pzv[lane] > hi2) continue;
                    }
                    ++cnt;
                    if (!(om & (1 << lane))) continue;
                    const int32_t fi = lane == 0 ? _mm_cvtsi128_si32(fiv) : _mm_cvtsi128_si32(_mm_srli_si128(fiv, 4));
                    const int32_t ui = lane == 0 ? _mm_cvtsi128_si32(uiv) : _mm_cvtsi128_si32(_mm_srli_si128(uiv, 4));
                    const int64_t flat = static_cast<int64_t>(fi) * n_grid + ui;
                    const double x = pxv[lane] * outboard;
                    if (x > depth_flat[flat]) {
                        const double dz = pzv[lane] - cz;
                        const double dy = pyv[lane] - cy;
                        if (!((dz * dz + dy * dy < r2) && (x < face))) {
                            depth_flat[flat] = x;
                        }
                    }
                }
            }
        }
#endif
        for (; s < ns; ++s) {
            const double w0 = w0_arr[s], w1 = w1_arr[s], w2 = w2_arr[s];
            const double pz = (w0 * t0z + w1 * t1z) + w2 * t2z;
            const double py = (w0 * t0y + w1 * t1y) + w2 * t2y;
            if (needed_flat) {
                const double fz = (pz - oz) * inv_cell;
                if (!(fz >= 0.0 && fz < ng_d)) continue;
                const double fy = (py - oy) * inv_cell;
                if (!(fy >= 0.0 && fy < ng_d)) continue;
                const int64_t flat = static_cast<int64_t>(static_cast<int32_t>(fz)) * n_grid + static_cast<int32_t>(fy);
                if (!needed_flat[flat]) continue;
                const double px = (w0 * t0x + w1 * t1x) + w2 * t2x;
                if (!all_in) {
                    if (px < lo0 || px > hi0 || py < lo1 || py > hi1 || pz < lo2 || pz > hi2) continue;
                }
                const double x = px * outboard;
                if (x > depth_flat[flat]) {
                    const double dz = pz - cz;
                    const double dy = py - cy;
                    if (!((dz * dz + dy * dy < r2) && (x < face))) {
                        depth_flat[flat] = x;
                    }
                }
            } else {
                const double px = (w0 * t0x + w1 * t1x) + w2 * t2x;
                if (!all_in) {
                    if (px < lo0 || px > hi0 || py < lo1 || py > hi1 || pz < lo2 || pz > hi2) continue;
                }
                ++cnt;
                const double fz = (pz - oz) * inv_cell;
                if (!(fz >= 0.0 && fz < ng_d)) continue;
                const double fy = (py - oy) * inv_cell;
                if (!(fy >= 0.0 && fy < ng_d)) continue;
                const int64_t flat = static_cast<int64_t>(static_cast<int32_t>(fz)) * n_grid + static_cast<int32_t>(fy);
                const double x = px * outboard;
                if (x > depth_flat[flat]) {
                    const double dz = pz - cz;
                    const double dy = py - cy;
                    if (!((dz * dz + dy * dy < r2) && (x < face))) {
                        depth_flat[flat] = x;
                    }
                }
            }
        }
    }
    std::free(w_heap);
    return cnt;
}

// Exact bit-for-bit implementation of forza2dsf.wheels.face_raster.
DSFF_API int32_t dsff_wheel_face_raster(
    const double* tris,
    int64_t n_tris,
    double cy,
    double cz,
    const double* radii,
    int32_t n_radii,
    const double* cos_a,
    const double* sin_a,
    int32_t angles,
    double edge_eps,
    int64_t* index_out,
    double* weights_out
) {
    if (n_tris < 0 || n_radii < 0 || angles <= 0) return -2;
    const int64_t total_cells = static_cast<int64_t>(n_radii) * angles;
    for (int64_t i = 0; i < total_cells; ++i) {
        index_out[i] = -1;
        weights_out[i * 3 + 0] = 0.0;
        weights_out[i * 3 + 1] = 0.0;
        weights_out[i * 3 + 2] = 0.0;
    }
    if (n_tris == 0 || n_radii == 0) return 0;

    PodBuf<double> depth;
    if (!depth.reserve(total_cells)) return -1;
    const double inf = HUGE_VAL;
    for (int64_t i = 0; i < total_cells; ++i) depth.data[i] = inf;

    constexpr double TWO_PI = 6.283185307179586476925286766559;
    const double inv_2pi = static_cast<double>(angles) / TWO_PI;

    for (int64_t t = 0; t < n_tris; ++t) {
        const double* tr = tris + t * 9;
        bool finite = true;
        for (int k = 0; k < 9; ++k) {
            if (!std::isfinite(tr[k])) {
                finite = false;
                break;
            }
        }
        if (!finite) continue;
        const double x0 = tr[0], x1 = tr[3], x2 = tr[6];
        const double y0 = tr[1] - cy, y1 = tr[4] - cy, y2 = tr[7] - cy;
        const double z0 = tr[2] - cz, z1 = tr[5] - cz, z2 = tr[8] - cz;
        const double dz12 = z1 - z2;
        const double dy21 = y2 - y1;
        const double dz20 = z2 - z0;
        const double dy02 = y0 - y2;
        const double d = dz12 * (y0 - y2) + dy21 * (z0 - z2);
        if (!(std::fabs(d) > 1e-12)) continue;

        const double lo_y = std::min(y0, std::min(y1, y2));
        const double hi_y = std::max(y0, std::max(y1, y2));
        const double lo_z = std::min(z0, std::min(z1, z2));
        const double hi_z = std::max(z0, std::max(z1, z2));
        const double ny = std::max(0.0, std::max(lo_y, -hi_y));
        const double nz = std::max(0.0, std::max(lo_z, -hi_z));
        const double fy = std::max(std::fabs(lo_y), std::fabs(hi_y));
        const double fz = std::max(std::fabs(lo_z), std::fabs(hi_z));
        const double near_r = std::hypot(ny, nz);
        const double far_r = std::hypot(fy, fz);

        bool full_circle = (lo_y <= 0.0 && hi_y >= 0.0 && lo_z <= 0.0 && hi_z >= 0.0);
        int32_t a_start = 0, a_count = angles;
        if (!full_circle) {
            const double c_y[4] = {lo_y, hi_y, lo_y, hi_y};
            const double c_z[4] = {lo_z, lo_z, hi_z, hi_z};
            double ang[4];
            for (int i = 0; i < 4; ++i) {
                double a = std::atan2(c_z[i], c_y[i]);
                if (a < 0.0) a += TWO_PI;
                ang[i] = a;
            }
            std::sort(ang, ang + 4);
            double max_gap = (ang[0] + TWO_PI) - ang[3];
            int gap_idx = 3;
            for (int i = 0; i < 3; ++i) {
                const double g = ang[i + 1] - ang[i];
                if (g > max_gap) {
                    max_gap = g;
                    gap_idx = i;
                }
            }
            if (max_gap < 1e-4) {
                full_circle = true;
            } else {
                const double arc_lo = ang[(gap_idx + 1) & 3];
                const double arc_span = TWO_PI - max_gap;
                int32_t i0 = static_cast<int32_t>(std::floor(arc_lo * inv_2pi)) - 1;
                int32_t i1 = static_cast<int32_t>(std::ceil((arc_lo + arc_span) * inv_2pi)) + 1;
                if (i1 - i0 >= angles) {
                    full_circle = true;
                } else {
                    a_start = i0;
                    a_count = i1 - i0 + 1;
                }
            }
        }

        const double neg_eps = -edge_eps;
#if DSFF_HAS_SSE2
        const __m128d vdz12 = _mm_set1_pd(dz12);
        const __m128d vdy21 = _mm_set1_pd(dy21);
        const __m128d vdz20 = _mm_set1_pd(dz20);
        const __m128d vdy02 = _mm_set1_pd(dy02);
        const __m128d vy2 = _mm_set1_pd(y2);
        const __m128d vz2 = _mm_set1_pd(z2);
        const __m128d vd = _mm_set1_pd(d);
        const __m128d vneps = _mm_set1_pd(neg_eps);
        const __m128d vone = _mm_set1_pd(1.0);
#endif
        for (int32_t k = 0; k < n_radii; ++k) {
            const double r = radii[k];
            if (r < near_r || r > far_r) continue;
            const int64_t row_off = static_cast<int64_t>(k) * angles;
            if (full_circle) {
                int32_t a = 0;
#if DSFF_HAS_SSE2
                const __m128d vr = _mm_set1_pd(r);
                for (; a + 2 <= angles; a += 2) {
                    const __m128d qy = _mm_sub_pd(_mm_mul_pd(vr, _mm_loadu_pd(cos_a + a)), vy2);
                    const __m128d qz = _mm_sub_pd(_mm_mul_pd(vr, _mm_loadu_pd(sin_a + a)), vz2);
                    const __m128d l1 = _mm_div_pd(_mm_add_pd(_mm_mul_pd(vdz12, qy), _mm_mul_pd(vdy21, qz)), vd);
                    __m128d ok = _mm_cmpge_pd(l1, vneps);
                    if (!_mm_movemask_pd(ok)) continue;
                    const __m128d l2 = _mm_div_pd(_mm_add_pd(_mm_mul_pd(vdz20, qy), _mm_mul_pd(vdy02, qz)), vd);
                    ok = _mm_and_pd(ok, _mm_cmpge_pd(l2, vneps));
                    if (!_mm_movemask_pd(ok)) continue;
                    const __m128d l3 = _mm_sub_pd(_mm_sub_pd(vone, l1), l2);
                    ok = _mm_and_pd(ok, _mm_cmpge_pd(l3, vneps));
                    const int om = _mm_movemask_pd(ok);
                    if (!om) continue;
                    alignas(16) double l1v[2], l2v[2], l3v[2];
                    _mm_store_pd(l1v, l1);
                    _mm_store_pd(l2v, l2);
                    _mm_store_pd(l3v, l3);
                    for (int lane = 0; lane < 2; ++lane) {
                        if (!(om & (1 << lane))) continue;
                        const double at = (l1v[lane] * x0 + l2v[lane] * x1) + l3v[lane] * x2;
                        const int64_t cell = row_off + a + lane;
                        if (at < depth.data[cell]) {
                            depth.data[cell] = at;
                            index_out[cell] = t;
                            weights_out[cell * 3 + 0] = l1v[lane];
                            weights_out[cell * 3 + 1] = l2v[lane];
                            weights_out[cell * 3 + 2] = l3v[lane];
                        }
                    }
                }
#endif
                for (; a < angles; ++a) {
                    const double qy = r * cos_a[a] - y2;
                    const double qz = r * sin_a[a] - z2;
                    const double l1 = (dz12 * qy + dy21 * qz) / d;
                    if (!(l1 >= neg_eps)) continue;
                    const double l2 = (dz20 * qy + dy02 * qz) / d;
                    if (!(l2 >= neg_eps)) continue;
                    const double l3 = (1.0 - l1) - l2;
                    if (!(l3 >= neg_eps)) continue;
                    const double at = (l1 * x0 + l2 * x1) + l3 * x2;
                    const int64_t cell = row_off + a;
                    if (at < depth.data[cell]) {
                        depth.data[cell] = at;
                        index_out[cell] = t;
                        weights_out[cell * 3 + 0] = l1;
                        weights_out[cell * 3 + 1] = l2;
                        weights_out[cell * 3 + 2] = l3;
                    }
                }
            } else {
                for (int32_t s = 0; s < a_count; ++s) {
                    int32_t a = (a_start + s) % angles;
                    if (a < 0) a += angles;
                    const double qy = r * cos_a[a] - y2;
                    const double qz = r * sin_a[a] - z2;
                    const double l1 = (dz12 * qy + dy21 * qz) / d;
                    if (!(l1 >= neg_eps)) continue;
                    const double l2 = (dz20 * qy + dy02 * qz) / d;
                    if (!(l2 >= neg_eps)) continue;
                    const double l3 = (1.0 - l1) - l2;
                    if (!(l3 >= neg_eps)) continue;
                    const double at = (l1 * x0 + l2 * x1) + l3 * x2;
                    const int64_t cell = row_off + a;
                    if (at < depth.data[cell]) {
                        depth.data[cell] = at;
                        index_out[cell] = t;
                        weights_out[cell * 3 + 0] = l1;
                        weights_out[cell * 3 + 1] = l2;
                        weights_out[cell * 3 + 2] = l3;
                    }
                }
            }
        }
    }
    depth.destroy();
    return 0;
}
