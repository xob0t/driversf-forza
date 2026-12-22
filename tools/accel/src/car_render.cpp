#include "accel.h"

#include <algorithm>
#include <cmath>
#include <limits>

#if defined(__SSE2__) || defined(_M_X64) || (defined(_M_IX86_FP) && _M_IX86_FP >= 2) || defined(__wasm_simd128__)
#include <emmintrin.h>
#define DSFF_HAS_SSE2 1
#else
#define DSFF_HAS_SSE2 0
#endif

#if defined(_MSC_VER) && (defined(_M_X64) || defined(_M_ARM64))
#include <intrin.h>
#endif

namespace {

inline double py_mod1(double x) {
    double r = std::fmod(x, 1.0);
    if (r < 0.0) r += 1.0;
    else if (r == 0.0) r = 0.0;
    return r;
}

inline int64_t popcnt64(uint64_t x) {
#if defined(__GNUC__) || defined(__clang__)
    return static_cast<int64_t>(__builtin_popcountll(x));
#else
    x = x - ((x >> 1) & 0x5555555555555555ULL);
    x = (x & 0x3333333333333333ULL) + ((x >> 2) & 0x3333333333333333ULL);
    return static_cast<int64_t>((((x + (x >> 4)) & 0x0F0F0F0F0F0F0F0FULL) * 0x0101010101010101ULL) >> 56);
#endif
}

inline int32_t ctz64(uint64_t x) {
#if defined(__GNUC__) || defined(__clang__)
    return static_cast<int32_t>(__builtin_ctzll(x));
#elif defined(_MSC_VER) && (defined(_M_X64) || defined(_M_ARM64))
    unsigned long idx = 0;
    _BitScanForward64(&idx, x);
    return static_cast<int32_t>(idx);
#else
    int32_t n = 0;
    while ((x & 1ULL) == 0ULL) {
        x >>= 1;
        ++n;
    }
    return n;
#endif
}

inline int32_t clz64(uint64_t x) {
#if defined(__GNUC__) || defined(__clang__)
    return static_cast<int32_t>(__builtin_clzll(x));
#elif defined(_MSC_VER) && (defined(_M_X64) || defined(_M_ARM64))
    unsigned long idx = 0;
    _BitScanReverse64(&idx, x);
    return 63 - static_cast<int32_t>(idx);
#else
    int32_t n = 0;
    while ((x & (1ULL << 63)) == 0ULL) {
        x <<= 1;
        ++n;
    }
    return n;
#endif
}

inline void set_span_bits(uint64_t* rb, int64_t lo, int64_t hi) {
    if (lo >= hi) return;
    const int32_t w0 = static_cast<int32_t>(lo >> 6);
    const int32_t w1 = static_cast<int32_t>((hi - 1) >> 6);
    const uint64_t m0 = ~0ULL << (lo & 63);
    const uint64_t m1 = ~0ULL >> (63 - ((hi - 1) & 63));
    if (w0 == w1) {
        rb[w0] |= (m0 & m1);
    } else {
        rb[w0] |= m0;
        for (int32_t wi = w0 + 1; wi < w1; ++wi) rb[wi] = ~0ULL;
        rb[w1] |= m1;
    }
}

inline bool all_bits_set_span(const uint64_t* rb, int64_t lo, int64_t hi) {
    if (lo >= hi) return true;
    const int32_t w0 = static_cast<int32_t>(lo >> 6);
    const int32_t w1 = static_cast<int32_t>((hi - 1) >> 6);
    const uint64_t m0 = ~0ULL << (lo & 63);
    const uint64_t m1 = ~0ULL >> (63 - ((hi - 1) & 63));
    if (w0 == w1) {
        const uint64_t m = m0 & m1;
        return (rb[w0] & m) == m;
    }
    if ((rb[w0] & m0) != m0) return false;
    for (int32_t wi = w0 + 1; wi < w1; ++wi) {
        if (rb[wi] != ~0ULL) return false;
    }
    return (rb[w1] & m1) == m1;
}

inline bool all_bits_set_rect(
    const uint64_t* row_bits,
    int32_t rwords,
    int64_t x0,
    int64_t x1,
    int64_t y0,
    int64_t y1
) {
    if (x0 >= x1 || y0 >= y1) return true;
    const int32_t w0 = static_cast<int32_t>(x0 >> 6);
    const int32_t w1 = static_cast<int32_t>((x1 - 1) >> 6);
    const uint64_t m0 = ~0ULL << (x0 & 63);
    const uint64_t m1 = ~0ULL >> (63 - ((x1 - 1) & 63));
    if (w0 == w1) {
        const uint64_t m = m0 & m1;
        for (int64_t y = y0; y < y1; ++y) {
            if ((row_bits[y * rwords + w0] & m) != m) return false;
        }
        return true;
    }
    if (w1 == w0 + 1) {
        for (int64_t y = y0; y < y1; ++y) {
            const uint64_t* rb = row_bits + y * rwords;
            if (((rb[w0] & m0) != m0) || ((rb[w1] & m1) != m1)) return false;
        }
        return true;
    }
    for (int64_t y = y0; y < y1; ++y) {
        const uint64_t* rb = row_bits + y * rwords;
        if ((rb[w0] & m0) != m0) return false;
        for (int32_t wi = w0 + 1; wi < w1; ++wi) {
            if (rb[wi] != ~0ULL) return false;
        }
        if ((rb[w1] & m1) != m1) return false;
    }
    return true;
}

}  // namespace

// Exact bit-for-bit replacement for game/car_render.py:_fragments (with optional D3D9 top-left rule).
DSFF_API int64_t dsff_car_render_fragments_v2(
    const double* sx,
    const double* sy,
    const double* sw,
    int64_t n_tris,
    int32_t width,
    int32_t height,
    int32_t top_left,
    int64_t** k_out,
    float** w_out,
    int64_t** t_out
) {
    PodBuf<int64_t> ks;
    PodBuf<float> ws;
    PodBuf<int64_t> ts;
    const double wd = static_cast<double>(width);
    const double hd = static_cast<double>(height);
    const bool use_tl = (top_left != 0);

    for (int64_t t = 0; t < n_tris; ++t) {
        const double ax = sx[t * 3 + 0], bx = sx[t * 3 + 1], cx = sx[t * 3 + 2];
        const double ay = sy[t * 3 + 0], by = sy[t * 3 + 1], cy = sy[t * 3 + 2];
        const double min_x = std::min(std::min(ax, bx), cx);
        const double max_x = std::max(std::max(ax, bx), cx);
        const double min_y = std::min(std::min(ay, by), cy);
        const double max_y = std::max(std::max(ay, by), cy);

        const int64_t x0 = static_cast<int64_t>(std::min(std::max(std::ceil(min_x - 0.5), 0.0), wd));
        const int64_t x1 = static_cast<int64_t>(std::min(std::max(std::floor(max_x - 0.5) + 1.0, 0.0), wd));
        const int64_t y0 = static_cast<int64_t>(std::min(std::max(std::ceil(min_y - 0.5), 0.0), hd));
        const int64_t y1 = static_cast<int64_t>(std::min(std::max(std::floor(max_y - 0.5) + 1.0, 0.0), hd));
        if (!(x0 < x1 && y0 < y1)) continue;
        const double area = (bx - ax) * (cy - ay) - (by - ay) * (cx - ax);
        if (!(std::fabs(area) > 1e-12)) continue;

        const double w0v = sw[t * 3 + 0], w1v = sw[t * 3 + 1], w2v = sw[t * 3 + 2];
        if (use_tl) {
            const double sgn = (area < 0.0) ? 1.0 : -1.0;
            const double dx0 = sgn * (cx - bx), dy0 = sgn * (cy - by);
            const double dx1 = sgn * (ax - cx), dy1 = sgn * (ay - cy);
            const double dx2 = sgn * (bx - ax), dy2 = sgn * (by - ay);
            const bool tl0 = (dy0 > 0.0) || (dy0 == 0.0 && dx0 < 0.0);
            const bool tl1 = (dy1 > 0.0) || (dy1 == 0.0 && dx1 < 0.0);
            const bool tl2 = (dy2 > 0.0) || (dy2 == 0.0 && dx2 < 0.0);
            for (int64_t y = y0; y < y1; ++y) {
                const double yc = static_cast<double>(y) + 0.5;
                const double cy_yc = cy - yc;
                const double by_yc = by - yc;
                const double ay_yc = ay - yc;
                const int64_t row_off = y * width;
                for (int64_t x = x0; x < x1; ++x) {
                    const double xc = static_cast<double>(x) + 0.5;
                    const double l0 = ((bx - xc) * cy_yc - by_yc * (cx - xc)) / area;
                    if (!((l0 > 0.0) || (l0 == 0.0 && tl0))) continue;
                    const double l1 = ((cx - xc) * ay_yc - cy_yc * (ax - xc)) / area;
                    if (!((l1 > 0.0) || (l1 == 0.0 && tl1))) continue;
                    const double l2 = ((ax - xc) * by_yc - ay_yc * (bx - xc)) / area;
                    if (!((l2 > 0.0) || (l2 == 0.0 && tl2))) continue;
                    const float wf = static_cast<float>((l0 * w0v + l1 * w1v) + l2 * w2v);
                    if (!ks.push(row_off + x) || !ws.push(wf) || !ts.push(t)) {
                        ks.destroy();
                        ws.destroy();
                        ts.destroy();
                        return -1;
                    }
                }
            }
        } else {
            for (int64_t y = y0; y < y1; ++y) {
                const double yc = static_cast<double>(y) + 0.5;
                const double cy_yc = cy - yc;
                const double by_yc = by - yc;
                const double ay_yc = ay - yc;
                const int64_t row_off = y * width;
                for (int64_t x = x0; x < x1; ++x) {
                    const double xc = static_cast<double>(x) + 0.5;
                    const double l0 = ((bx - xc) * cy_yc - by_yc * (cx - xc)) / area;
                    if (!(l0 >= 0.0)) continue;
                    const double l1 = ((cx - xc) * ay_yc - cy_yc * (ax - xc)) / area;
                    if (!(l1 >= 0.0)) continue;
                    const double l2 = (1.0 - l0) - l1;
                    if (!(l2 >= 0.0)) continue;
                    const float wf = static_cast<float>((l0 * w0v + l1 * w1v) + l2 * w2v);
                    if (!ks.push(row_off + x) || !ws.push(wf) || !ts.push(t)) {
                        ks.destroy();
                        ws.destroy();
                        ts.destroy();
                        return -1;
                    }
                }
            }
        }
    }

    const int64_t total = ks.len;
    *k_out = ks.release();
    *w_out = ws.release();
    *t_out = ts.release();
    return total;
}

// Legacy ABI wrapper for game/car_render.py:_fragments (top_left = 0).
DSFF_API int64_t dsff_car_render_fragments(
    const double* sx,
    const double* sy,
    const double* sw,
    int64_t n_tris,
    int32_t width,
    int32_t height,
    int64_t** k_out,
    float** w_out,
    int64_t** t_out
) {
    return dsff_car_render_fragments_v2(sx, sy, sw, n_tris, width, height, 0, k_out, w_out, t_out);
}

// Exact bit-for-bit replacement for game/car_render.py:_raster_opaque (non-alpha-tested triangles).
// Both passes compare and break ties at depth-buffer precision (_commit_z_f32).
DSFF_API void dsff_car_render_opaque(
    const double* sx,
    const double* sy,
    const double* sw,
    const int64_t* tri_ids,
    int64_t n_tris,
    const uint8_t* back,
    int32_t width,
    int32_t height,
    double back_bias,
    float* depth,
    int64_t* tri_out,
    const float* glass_w,
    const float* lens_w,
    const uint8_t* behind_lamp,
    double int_bias0,
    double int_bias1,
    double lens_bias
) {
    const double wd = static_cast<double>(width);
    const double hd = static_cast<double>(height);
    const float back_mul = static_cast<float>(1.0 - back_bias);
    const bool has_bias = (glass_w != nullptr);

    for (int64_t idx = 0; idx < n_tris; ++idx) {
        const int64_t tid = tri_ids[idx];
        const double ax = sx[tid * 3 + 0], bx = sx[tid * 3 + 1], cx = sx[tid * 3 + 2];
        const double ay = sy[tid * 3 + 0], by = sy[tid * 3 + 1], cy = sy[tid * 3 + 2];
        const double min_x = std::min(std::min(ax, bx), cx);
        const double max_x = std::max(std::max(ax, bx), cx);
        const double min_y = std::min(std::min(ay, by), cy);
        const double max_y = std::max(std::max(ay, by), cy);

        const int64_t x0 = static_cast<int64_t>(std::min(std::max(std::ceil(min_x - 0.5), 0.0), wd));
        const int64_t x1 = static_cast<int64_t>(std::min(std::max(std::floor(max_x - 0.5) + 1.0, 0.0), wd));
        const int64_t y0 = static_cast<int64_t>(std::min(std::max(std::ceil(min_y - 0.5), 0.0), hd));
        const int64_t y1 = static_cast<int64_t>(std::min(std::max(std::floor(max_y - 0.5) + 1.0, 0.0), hd));
        if (!(x0 < x1 && y0 < y1)) continue;
        const double area = (bx - ax) * (cy - ay) - (by - ay) * (cx - ax);
        if (!(std::fabs(area) > 1e-12)) continue;

        const double w0v = sw[tid * 3 + 0], w1v = sw[tid * 3 + 1], w2v = sw[tid * 3 + 2];
        const bool is_back = back[tid] != 0;
        const bool pos_area = area > 0.0;
        const double area_lim = area * (1.0 + 1e-12);
        const double w_max = std::max(std::max(w0v, w1v), w2v);
        const float w_max_pad = static_cast<float>(w_max * 1.000001) * (is_back ? back_mul : 1.0f);
        const bool use_scan = (x1 - x0 >= 8);
        const double sgn = pos_area ? 1.0 : -1.0;
        const double a0 = by - cy;
        const double a1 = cy - ay;
        const double a2 = ay - by;
        const double sa0 = sgn * a0, sa1 = sgn * a1, sa2 = sgn * a2;
        const double inv_a0 = std::fabs(sa0) > 1e-12 ? 1.0 / a0 : 0.0;
        const double inv_a1 = std::fabs(sa1) > 1e-12 ? 1.0 / a1 : 0.0;
        const double inv_a2 = std::fabs(sa2) > 1e-12 ? 1.0 / a2 : 0.0;
        const double edge_eps = 1e-9 * std::fabs(area);

        for (int64_t y = y0; y < y1; ++y) {
            const double yc = static_cast<double>(y) + 0.5;
            const double cy_yc = cy - yc;
            const double by_yc = by - yc;
            const double ay_yc = ay - yc;
            int64_t xl = x0, xh = x1;
            if (use_scan) {
                const double b0 = bx * cy_yc - by_yc * cx;
                const double b1 = cx * ay_yc - cy_yc * ax;
                const double b2 = area - b0 - b1;
                double f_lo = static_cast<double>(xl);
                double f_hi = static_cast<double>(xh);
                if (inv_a0 != 0.0) {
                    const double cut = -b0 * inv_a0;
                    if (sa0 > 0.0) { if (cut - 2.0 > f_lo) f_lo = cut - 2.0; }
                    else { if (cut + 2.0 < f_hi) f_hi = cut + 2.0; }
                } else if (sgn * b0 < -edge_eps) continue;
                if (inv_a1 != 0.0) {
                    const double cut = -b1 * inv_a1;
                    if (sa1 > 0.0) { if (cut - 2.0 > f_lo) f_lo = cut - 2.0; }
                    else { if (cut + 2.0 < f_hi) f_hi = cut + 2.0; }
                } else if (sgn * b1 < -edge_eps) continue;
                if (inv_a2 != 0.0) {
                    const double cut = -b2 * inv_a2;
                    if (sa2 > 0.0) { if (cut - 2.0 > f_lo) f_lo = cut - 2.0; }
                    else { if (cut + 2.0 < f_hi) f_hi = cut + 2.0; }
                } else if (sgn * b2 < -edge_eps) continue;
                if (!(f_lo < f_hi)) continue;
                xl = static_cast<int64_t>(f_lo);
                xh = static_cast<int64_t>(f_hi) + 1;
                if (xl < x0) xl = x0;
                if (xh > x1) xh = x1;
                if (xl >= xh) continue;
            }
            const int64_t row_off = y * width;
            int64_t x = xl;
#if DSFF_HAS_SSE2
            if (!has_bias && xh - xl >= 4) {
                const __m128d vbx = _mm_set1_pd(bx);
                const __m128d vcx = _mm_set1_pd(cx);
                const __m128d vax = _mm_set1_pd(ax);
                const __m128d vcy_yc = _mm_set1_pd(cy_yc);
                const __m128d vby_yc = _mm_set1_pd(by_yc);
                const __m128d vay_yc = _mm_set1_pd(ay_yc);
                const __m128d vzero = _mm_setzero_pd();
                const __m128d vlim = _mm_set1_pd(area_lim);
                const __m128d vhalf = _mm_set_pd(1.5, 0.5);
                const __m128d vinv_area = _mm_set1_pd(area);
                for (; x + 1 < xh; x += 2) {
                    const int64_t k = row_off + x;
                    const float cur0 = depth[k];
                    const float cur1 = depth[k + 1];
                    if (w_max_pad < cur0 && w_max_pad < cur1) continue;
                    const __m128d vxc = _mm_add_pd(_mm_set1_pd(static_cast<double>(x)), vhalf);
                    const __m128d ve0 = _mm_sub_pd(
                        _mm_mul_pd(_mm_sub_pd(vbx, vxc), vcy_yc),
                        _mm_mul_pd(vby_yc, _mm_sub_pd(vcx, vxc))
                    );
                    const __m128d m0 = pos_area ? _mm_cmpge_pd(ve0, vzero) : _mm_cmple_pd(ve0, vzero);
                    if (_mm_movemask_pd(m0) == 0) continue;
                    const __m128d ve1 = _mm_sub_pd(
                        _mm_mul_pd(_mm_sub_pd(vcx, vxc), vay_yc),
                        _mm_mul_pd(vcy_yc, _mm_sub_pd(vax, vxc))
                    );
                    const __m128d m1 = pos_area ? _mm_cmpge_pd(ve1, vzero) : _mm_cmple_pd(ve1, vzero);
                    const __m128d vsum = _mm_add_pd(ve0, ve1);
                    const __m128d m2 = pos_area ? _mm_cmple_pd(vsum, vlim) : _mm_cmpge_pd(vsum, vlim);
                    const int mask = _mm_movemask_pd(_mm_and_pd(_mm_and_pd(m0, m1), m2));
                    if (mask == 0) continue;
                    const __m128d vl0 = _mm_div_pd(ve0, vinv_area);
                    const __m128d vl1 = _mm_div_pd(ve1, vinv_area);
                    alignas(16) double l0a[2], l1a[2];
                    _mm_store_pd(l0a, vl0);
                    _mm_store_pd(l1a, vl1);
                    for (int lane = 0; lane < 2; ++lane) {
                        if (!(mask & (1 << lane))) continue;
                        const int64_t kl = k + lane;
                        const float cur = (lane == 0) ? cur0 : cur1;
                        if (w_max_pad < cur) continue;
                        const double l0 = l0a[lane];
                        if (!(l0 >= 0.0)) continue;
                        const double l1 = l1a[lane];
                        if (!(l1 >= 0.0)) continue;
                        const double l2 = (1.0 - l0) - l1;
                        if (!(l2 >= 0.0)) continue;
                        const float wf0 = static_cast<float>((l0 * w0v + l1 * w1v) + l2 * w2v);
                        const float fw = is_back ? (wf0 * back_mul) : wf0;
                        if (fw > cur) {
                            depth[kl] = fw;
                            tri_out[kl] = tid;
                        } else if (fw == cur && tid < tri_out[kl]) {
                            tri_out[kl] = tid;
                        }
                    }
                }
            }
#endif
            for (; x < xh; ++x) {
                const int64_t k = row_off + x;
                const float cur = depth[k];
                if (!has_bias && w_max_pad < cur) continue;
                const double xc = static_cast<double>(x) + 0.5;
                const double e0 = (bx - xc) * cy_yc - by_yc * (cx - xc);
                if (pos_area ? !(e0 >= 0.0) : !(e0 <= 0.0)) continue;
                const double e1 = (cx - xc) * ay_yc - cy_yc * (ax - xc);
                if (pos_area ? !(e1 >= 0.0) : !(e1 <= 0.0)) continue;
                if (pos_area ? (e0 + e1 > area_lim) : (e0 + e1 < area_lim)) continue;
                const double l0 = e0 / area;
                if (!(l0 >= 0.0)) continue;
                const double l1 = e1 / area;
                if (!(l1 >= 0.0)) continue;
                const double l2 = (1.0 - l0) - l1;
                if (!(l2 >= 0.0)) continue;

                const float wf0 = static_cast<float>((l0 * w0v + l1 * w1v) + l2 * w2v);
                float fw = is_back ? (wf0 * back_mul) : wf0;
                if (has_bias) {
                    const bool behind_g = glass_w[k] > fw;
                    const bool behind_l = lens_w[k] > fw;
                    double bias = behind_g ? int_bias0 : int_bias1;
                    if (behind_l || (behind_g && behind_lamp[k] != 0)) {
                        bias = lens_bias;
                    }
                    fw = static_cast<float>(static_cast<double>(fw) * (1.0 - bias));
                }
                if (fw > cur) {
                    depth[k] = fw;
                    tri_out[k] = tid;
                } else if (fw == cur && tid < tri_out[k]) {
                    tri_out[k] = tid;
                }
            }
        }
    }
}

// 3. Fused triangle projection + ok + sw + back-face test for game/car_render.py:rasterize.
// Matches view.project(scene.pos), ok, sw, and back bit-for-bit.
DSFF_API void dsff_car_render_project(
    const float* pos,
    const float* nrm,
    int64_t n_tris,
    const double* eye,
    const double* fwd,
    const double* right,
    const double* up,
    int32_t width,
    int32_t height,
    double focal,
    double* sx_out,
    double* sy_out,
    double* sw_out,
    uint8_t* ok_out,
    uint8_t* back_out
) {
    const double ex = eye[0], ey = eye[1], ez = eye[2];
    const double fx = fwd[0], fy = fwd[1], fz = fwd[2];
    const double rx = right[0], ry = right[1], rz = right[2];
    const double ux = up[0], uy = up[1], uz = up[2];
    const double hw = static_cast<double>(width) * 0.5;
    const double hh = static_cast<double>(height) * 0.5;

    for (int64_t t = 0; t < n_tris; ++t) {
        const float* tp = pos + t * 9;
        const float* tn = nrm + t * 9;
        double zs[3];
        for (int c = 0; c < 3; ++c) {
            const double dx = static_cast<double>(tp[c * 3 + 0]) - ex;
            const double dy = static_cast<double>(tp[c * 3 + 1]) - ey;
            const double dz = static_cast<double>(tp[c * 3 + 2]) - ez;
            const double z = (dx * fx + dy * fy) + dz * fz;
            const double xr = (dx * rx + dy * ry) + dz * rz;
            const double yu = (dx * ux + dy * uy) + dz * uz;
            sx_out[t * 3 + c] = hw + focal * xr / z;
            sy_out[t * 3 + c] = hh - focal * yu / z;
            zs[c] = z;
        }
        const bool ok = (zs[0] > 1e-3) && (zs[1] > 1e-3) && (zs[2] > 1e-3);
        ok_out[t] = ok ? 1 : 0;
        if (ok) {
            sw_out[t * 3 + 0] = 1.0 / zs[0];
            sw_out[t * 3 + 1] = 1.0 / zs[1];
            sw_out[t * 3 + 2] = 1.0 / zs[2];
        } else {
            sw_out[t * 3 + 0] = 0.0;
            sw_out[t * 3 + 1] = 0.0;
            sw_out[t * 3 + 2] = 0.0;
        }
        // float32 mean(axis=1) then promote to float64 for (centre - eye) dot nmean.
        const float cx = ((tp[0] + tp[3]) + tp[6]) / 3.0f;
        const float cy = ((tp[1] + tp[4]) + tp[7]) / 3.0f;
        const float cz = ((tp[2] + tp[5]) + tp[8]) / 3.0f;
        const float nx = ((tn[0] + tn[3]) + tn[6]) / 3.0f;
        const float ny = ((tn[1] + tn[4]) + tn[7]) / 3.0f;
        const float nz = ((tn[2] + tn[5]) + tn[8]) / 3.0f;
        const double cdx = static_cast<double>(cx) - ex;
        const double cdy = static_cast<double>(cy) - ey;
        const double cdz = static_cast<double>(cz) - ez;
        const double dot = (static_cast<double>(nx) * cdx + static_cast<double>(ny) * cdy) +
                           static_cast<double>(nz) * cdz;
        back_out[t] = (dot > 0.0) ? 1 : 0;
    }
}

// 4. Fused perspective-correct barycentrics + normal/uv/ao interpolation + unit view rays + double-sided flip.
// Matches game/car_render.py:_surface bit-for-bit.
DSFF_API void dsff_car_render_surface(
    const double* sx,
    const double* sy,
    const double* sw,
    const float* nrm,
    const float* uv,
    const float* ao,
    const int64_t* k,
    const int64_t* tri,
    int64_t n,
    const double* fwd,
    const double* right,
    const double* up,
    int32_t width,
    int32_t height,
    double focal,
    double* n_out,
    double* uv_out,
    double* ao_out,
    double* ray_out
) {
    const double fx = fwd[0], fy = fwd[1], fz = fwd[2];
    const double rx = right[0], ry = right[1], rz = right[2];
    const double ux = up[0], uy = up[1], uz = up[2];
    const double hw = static_cast<double>(width) * 0.5;
    const double hh = static_cast<double>(height) * 0.5;

    for (int64_t i = 0; i < n; ++i) {
        const int64_t ki = k[i];
        const int64_t ti = tri[i];
        const double px = static_cast<double>(ki % width) + 0.5;
        const double py = static_cast<double>(ki / width) + 0.5;

        const double ax = sx[ti * 3 + 0], bx = sx[ti * 3 + 1], cx = sx[ti * 3 + 2];
        const double ay = sy[ti * 3 + 0], by = sy[ti * 3 + 1], cy = sy[ti * 3 + 2];
        const double area = (bx - ax) * (cy - ay) - (by - ay) * (cx - ax);
        const double l0 = ((bx - px) * (cy - py) - (by - py) * (cx - px)) / area;
        const double l1 = ((cx - px) * (ay - py) - (cy - py) * (ax - px)) / area;
        const double l2 = (1.0 - l0) - l1;

        const double w0 = l0 * sw[ti * 3 + 0];
        const double w1 = l1 * sw[ti * 3 + 1];
        const double w2 = l2 * sw[ti * 3 + 2];
        const double wsum = (w0 + w1) + w2;
        const double wden = wsum > 1e-12 ? wsum : 1e-12;
        const double b0 = w0 / wden;
        const double b1 = w1 / wden;
        const double b2 = w2 / wden;

        const float* tn = nrm + ti * 9;
        double nx = (b0 * static_cast<double>(tn[0]) + b1 * static_cast<double>(tn[3])) + b2 * static_cast<double>(tn[6]);
        double ny = (b0 * static_cast<double>(tn[1]) + b1 * static_cast<double>(tn[4])) + b2 * static_cast<double>(tn[7]);
        double nz = (b0 * static_cast<double>(tn[2]) + b1 * static_cast<double>(tn[5])) + b2 * static_cast<double>(tn[8]);
        const double nlen = std::sqrt((nx * nx + ny * ny) + nz * nz);
        const double nden = nlen > 1e-9 ? nlen : 1e-9;
        nx /= nden;
        ny /= nden;
        nz /= nden;

        const float* tu = uv + ti * 6;
        uv_out[i * 2 + 0] = (b0 * static_cast<double>(tu[0]) + b1 * static_cast<double>(tu[2])) + b2 * static_cast<double>(tu[4]);
        uv_out[i * 2 + 1] = (b0 * static_cast<double>(tu[1]) + b1 * static_cast<double>(tu[3])) + b2 * static_cast<double>(tu[5]);

        const float* ta = ao + ti * 3;
        ao_out[i] = (b0 * static_cast<double>(ta[0]) + b1 * static_cast<double>(ta[1])) + b2 * static_cast<double>(ta[2]);

        const double rpx = (px - hw) / focal;
        const double rpy = -(py - hh) / focal;
        const double dx = (fx + rpx * rx) + rpy * ux;
        const double dy = (fy + rpx * ry) + rpy * uy;
        const double dz = (fz + rpx * rz) + rpy * uz;
        const double rlen = std::sqrt((dx * dx + dy * dy) + dz * dz);
        const double r0 = dx / rlen;
        const double r1 = dy / rlen;
        const double r2 = dz / rlen;
        ray_out[i * 3 + 0] = r0;
        ray_out[i * 3 + 1] = r1;
        ray_out[i * 3 + 2] = r2;

        if (((nx * r0 + ny * r1) + nz * r2) > 0.0) {
            nx = -nx;
            ny = -ny;
            nz = -nz;
        }
        n_out[i * 3 + 0] = nx;
        n_out[i * 3 + 1] = ny;
        n_out[i * 3 + 2] = nz;
    }
}

// 5. Floor contact shadow alpha for game/car_render.py:_shadow.
DSFF_API void dsff_car_render_shadow(
    const int64_t* k,
    int64_t n,
    const double* eye,
    const double* fwd,
    const double* right,
    const double* up,
    int32_t width,
    int32_t height,
    double focal,
    double ground,
    double cx,
    double cz,
    double hx,
    double hz,
    double soft,
    double shadow_alpha,
    double* out
) {
    const double ex = eye[0], ey = eye[1], ez = eye[2];
    const double fx = fwd[0], fy = fwd[1], fz = fwd[2];
    const double rx = right[0], ry = right[1], rz = right[2];
    const double ux = up[0], uy = up[1], uz = up[2];
    const double hw = static_cast<double>(width) * 0.5;
    const double hh = static_cast<double>(height) * 0.5;
    const double gy = ground - ey;

    for (int64_t i = 0; i < n; ++i) {
        const int64_t ki = k[i];
        const double px = (static_cast<double>(ki % width) + 0.5 - hw) / focal;
        const double py = -(static_cast<double>(ki / width) + 0.5 - hh) / focal;
        const double rdx = (fx + px * rx) + py * ux;
        const double rdy = (fy + px * ry) + py * uy;
        const double rdz = (fz + px * rz) + py * uz;
        const double rlen = std::sqrt((rdx * rdx + rdy * rdy) + rdz * rdz);
        const double r0 = rdx / rlen;
        const double r1 = rdy / rlen;
        const double r2 = rdz / rlen;
        const double r1_cl = r1 < -1e-6 ? r1 : -1e-6;
        const double t = gy / r1_cl;
        if (!(t > 0.0)) {
            out[i] = 0.0;
            continue;
        }
        const double hit_x = ex + r0 * t;
        const double hit_z = ez + r2 * t;
        const double dx = std::fabs(hit_x - cx) - hx;
        const double dz = std::fabs(hit_z - cz) - hz;
        const double pdx = dx > 0.0 ? dx : 0.0;
        const double pdz = dz > 0.0 ? dz : 0.0;
        const double m = dx > dz ? dx : dz;
        const double outside = std::hypot(pdx, pdz) + (m < 0.0 ? m : 0.0);
        double a = 0.5 - outside / soft;
        a = a < 0.0 ? 0.0 : (a > 1.0 ? 1.0 : a);
        a = a * a * (3.0 - 2.0 * a);
        out[i] = a * shadow_alpha;
    }
}

// 6. Exact bit-for-bit replacement for game/car_render.py:_raster_opaque with optional alpha cutout (_alpha_cut).
// tex_cut is a packed uint8 mask (1 = drop fragment because alpha < 0.5, 0 = keep); mat_tex_off[m] < 0 means
// material m is not alpha-tested.
DSFF_API void dsff_car_render_opaque_alpha(
    const double* sx,
    const double* sy,
    const double* sw,
    const int64_t* tri_ids,
    int64_t n_tris,
    const uint8_t* back,
    int32_t width,
    int32_t height,
    double back_bias,
    float* depth,
    int64_t* tri_out,
    const float* glass_w,
    const float* lens_w,
    const uint8_t* behind_lamp,
    double int_bias0,
    double int_bias1,
    double lens_bias,
    const float* uv,
    const int32_t* mat,
    const int64_t* mat_tex_off,
    const int32_t* mat_tex_w,
    const int32_t* mat_tex_h,
    int32_t n_mats,
    const uint8_t* tex_cut
) {
    const double wd = static_cast<double>(width);
    const double hd = static_cast<double>(height);
    const float back_mul = static_cast<float>(1.0 - back_bias);
    const bool has_bias = (glass_w != nullptr);
    const bool has_alpha = (uv != nullptr && mat != nullptr && mat_tex_off != nullptr &&
                            mat_tex_w != nullptr && mat_tex_h != nullptr && n_mats > 0 && tex_cut != nullptr);

    for (int64_t idx = 0; idx < n_tris; ++idx) {
        const int64_t tid = tri_ids[idx];
        const double ax = sx[tid * 3 + 0], bx = sx[tid * 3 + 1], cx = sx[tid * 3 + 2];
        const double ay = sy[tid * 3 + 0], by = sy[tid * 3 + 1], cy = sy[tid * 3 + 2];
        const double min_x = std::min(std::min(ax, bx), cx);
        const double max_x = std::max(std::max(ax, bx), cx);
        const double min_y = std::min(std::min(ay, by), cy);
        const double max_y = std::max(std::max(ay, by), cy);

        const int64_t x0 = static_cast<int64_t>(std::min(std::max(std::ceil(min_x - 0.5), 0.0), wd));
        const int64_t x1 = static_cast<int64_t>(std::min(std::max(std::floor(max_x - 0.5) + 1.0, 0.0), wd));
        const int64_t y0 = static_cast<int64_t>(std::min(std::max(std::ceil(min_y - 0.5), 0.0), hd));
        const int64_t y1 = static_cast<int64_t>(std::min(std::max(std::floor(max_y - 0.5) + 1.0, 0.0), hd));
        if (!(x0 < x1 && y0 < y1)) continue;
        const double area = (bx - ax) * (cy - ay) - (by - ay) * (cx - ax);
        if (!(std::fabs(area) > 1e-12)) continue;

        const double w0v = sw[tid * 3 + 0], w1v = sw[tid * 3 + 1], w2v = sw[tid * 3 + 2];
        const bool is_back = back[tid] != 0;
        const bool pos_area = area > 0.0;
        const double area_lim = area * (1.0 + 1e-12);
        const double w_max = std::max(std::max(w0v, w1v), w2v);
        const float w_max_pad = static_cast<float>(w_max * 1.000001) * (is_back ? back_mul : 1.0f);
        const bool use_scan = (x1 - x0 >= 8);
        const double sgn = pos_area ? 1.0 : -1.0;
        const double a0 = by - cy;
        const double a1 = cy - ay;
        const double a2 = ay - by;
        const double sa0 = sgn * a0, sa1 = sgn * a1, sa2 = sgn * a2;
        const double inv_a0 = std::fabs(sa0) > 1e-12 ? 1.0 / a0 : 0.0;
        const double inv_a1 = std::fabs(sa1) > 1e-12 ? 1.0 / a1 : 0.0;
        const double inv_a2 = std::fabs(sa2) > 1e-12 ? 1.0 / a2 : 0.0;
        const double edge_eps = 1e-9 * std::fabs(area);

        const uint8_t* cut_tex = nullptr;
        int32_t tw = 0, th = 0;
        const float* tu = nullptr;
        if (has_alpha) {
            const int32_t mi = mat[tid];
            if (mi >= 0 && mi < n_mats && mat_tex_off[mi] >= 0) {
                tw = mat_tex_w[mi];
                th = mat_tex_h[mi];
                if (tw > 0 && th > 0) {
                    cut_tex = tex_cut + mat_tex_off[mi];
                    tu = uv + tid * 6;
                }
            }
        }

        for (int64_t y = y0; y < y1; ++y) {
            const double yc = static_cast<double>(y) + 0.5;
            const double cy_yc = cy - yc;
            const double by_yc = by - yc;
            const double ay_yc = ay - yc;
            int64_t xl = x0, xh = x1;
            if (use_scan) {
                const double b0 = bx * cy_yc - by_yc * cx;
                const double b1 = cx * ay_yc - cy_yc * ax;
                const double b2 = area - b0 - b1;
                double f_lo = static_cast<double>(xl);
                double f_hi = static_cast<double>(xh);
                if (inv_a0 != 0.0) {
                    const double cut = -b0 * inv_a0;
                    if (sa0 > 0.0) { if (cut - 2.0 > f_lo) f_lo = cut - 2.0; }
                    else { if (cut + 2.0 < f_hi) f_hi = cut + 2.0; }
                } else if (sgn * b0 < -edge_eps) continue;
                if (inv_a1 != 0.0) {
                    const double cut = -b1 * inv_a1;
                    if (sa1 > 0.0) { if (cut - 2.0 > f_lo) f_lo = cut - 2.0; }
                    else { if (cut + 2.0 < f_hi) f_hi = cut + 2.0; }
                } else if (sgn * b1 < -edge_eps) continue;
                if (inv_a2 != 0.0) {
                    const double cut = -b2 * inv_a2;
                    if (sa2 > 0.0) { if (cut - 2.0 > f_lo) f_lo = cut - 2.0; }
                    else { if (cut + 2.0 < f_hi) f_hi = cut + 2.0; }
                } else if (sgn * b2 < -edge_eps) continue;
                if (!(f_lo < f_hi)) continue;
                xl = static_cast<int64_t>(f_lo);
                xh = static_cast<int64_t>(f_hi) + 1;
                if (xl < x0) xl = x0;
                if (xh > x1) xh = x1;
                if (xl >= xh) continue;
            }
            const int64_t row_off = y * width;
            for (int64_t x = xl; x < xh; ++x) {
                const int64_t k = row_off + x;
                const float cur = depth[k];
                if (!has_bias && w_max_pad < cur) continue;
                const double xc = static_cast<double>(x) + 0.5;
                const double e0 = (bx - xc) * cy_yc - by_yc * (cx - xc);
                if (pos_area ? !(e0 >= 0.0) : !(e0 <= 0.0)) continue;
                const double e1 = (cx - xc) * ay_yc - cy_yc * (ax - xc);
                if (pos_area ? !(e1 >= 0.0) : !(e1 <= 0.0)) continue;
                if (pos_area ? (e0 + e1 > area_lim) : (e0 + e1 < area_lim)) continue;
                const double l0 = e0 / area;
                if (!(l0 >= 0.0)) continue;
                const double l1 = e1 / area;
                if (!(l1 >= 0.0)) continue;
                const double l2 = (1.0 - l0) - l1;
                if (!(l2 >= 0.0)) continue;

                const float wf0 = static_cast<float>((l0 * w0v + l1 * w1v) + l2 * w2v);
                float fw = is_back ? (wf0 * back_mul) : wf0;
                if (has_bias) {
                    const bool behind_g = glass_w[k] > fw;
                    const bool behind_l = lens_w[k] > fw;
                    double bias = behind_g ? int_bias0 : int_bias1;
                    if (behind_l || (behind_g && behind_lamp[k] != 0)) {
                        bias = lens_bias;
                    }
                    fw = static_cast<float>(static_cast<double>(fw) * (1.0 - bias));
                }
                if (!(fw > cur || (fw == cur && tid < tri_out[k]))) continue;

                if (cut_tex != nullptr) {
                    const double w0 = l0 * w0v;
                    const double w1 = l1 * w1v;
                    const double w2 = l2 * w2v;
                    const double wsum = (w0 + w1) + w2;
                    const double wden = wsum > 1e-12 ? wsum : 1e-12;
                    const double b0 = w0 / wden;
                    const double b1 = w1 / wden;
                    const double b2 = w2 / wden;
                    const double u = (b0 * static_cast<double>(tu[0]) + b1 * static_cast<double>(tu[2])) +
                                     b2 * static_cast<double>(tu[4]);
                    const double v = (b0 * static_cast<double>(tu[1]) + b1 * static_cast<double>(tu[3])) +
                                     b2 * static_cast<double>(tu[5]);
                    const double um = py_mod1(u);
                    const double vm = py_mod1(v);
                    int64_t ix = std::isfinite(um) ? static_cast<int64_t>(um * static_cast<double>(tw)) : 0;
                    int64_t iy = std::isfinite(vm) ? static_cast<int64_t>(vm * static_cast<double>(th)) : 0;
                    if (ix < 0) ix = 0;
                    else if (ix >= tw) ix = tw - 1;
                    if (iy < 0) iy = 0;
                    else if (iy >= th) iy = th - 1;
                    if (cut_tex[iy * tw + ix] != 0) continue;
                }

                if (fw > cur) {
                    depth[k] = fw;
                    tri_out[k] = tid;
                } else {
                    tri_out[k] = tid;
                }
            }
        }
    }
}

// 7. Fused vertex projection + uint8 occupancy mask raster matching game/car_render.py:coverage().
DSFF_API int32_t dsff_car_render_coverage(
    const float* pos,
    int64_t n_tris,
    const double* eye,
    const double* fwd,
    const double* right,
    const double* up,
    int32_t width,
    int32_t height,
    double focal,
    uint8_t* mask_out
) {
    if (width <= 0 || height <= 0 || n_tris < 0 || !eye || !fwd || !right || !up || !mask_out) return -2;
    if (n_tris > 0 && !pos) return -2;
    const size_t npix = static_cast<size_t>(width) * static_cast<size_t>(height);
    std::memset(mask_out, 0, npix);
    if (n_tris == 0) return 0;

    const double ex = eye[0], ey = eye[1], ez = eye[2];
    const double fx = fwd[0], fy = fwd[1], fz = fwd[2];
    const double rx = right[0], ry = right[1], rz = right[2];
    const double ux = up[0], uy = up[1], uz = up[2];
    const double wd = static_cast<double>(width);
    const double hd = static_cast<double>(height);
    const double hw = wd * 0.5;
    const double hh = hd * 0.5;

    for (int64_t t = 0; t < n_tris; ++t) {
        const float* tp = pos + t * 9;
        const double dx0 = static_cast<double>(tp[0]) - ex;
        const double dy0 = static_cast<double>(tp[1]) - ey;
        const double dz0 = static_cast<double>(tp[2]) - ez;
        const double z0 = (dx0 * fx + dy0 * fy) + dz0 * fz;
        if (!(z0 > 1e-3)) continue;
        const double dx1 = static_cast<double>(tp[3]) - ex;
        const double dy1 = static_cast<double>(tp[4]) - ey;
        const double dz1 = static_cast<double>(tp[5]) - ez;
        const double z1 = (dx1 * fx + dy1 * fy) + dz1 * fz;
        if (!(z1 > 1e-3)) continue;
        const double dx2 = static_cast<double>(tp[6]) - ex;
        const double dy2 = static_cast<double>(tp[7]) - ey;
        const double dz2 = static_cast<double>(tp[8]) - ez;
        const double z2 = (dx2 * fx + dy2 * fy) + dz2 * fz;
        if (!(z2 > 1e-3)) continue;

#if DSFF_HAS_SSE2
        const __m128d vfoc = _mm_set1_pd(focal);
        const __m128d p0 = _mm_div_pd(
            _mm_mul_pd(vfoc, _mm_set_pd((dx0 * ux + dy0 * uy) + dz0 * uz, (dx0 * rx + dy0 * ry) + dz0 * rz)),
            _mm_set1_pd(z0)
        );
        const double ax = hw + _mm_cvtsd_f64(p0);
        const double ay = hh - _mm_cvtsd_f64(_mm_unpackhi_pd(p0, p0));
        const __m128d p1 = _mm_div_pd(
            _mm_mul_pd(vfoc, _mm_set_pd((dx1 * ux + dy1 * uy) + dz1 * uz, (dx1 * rx + dy1 * ry) + dz1 * rz)),
            _mm_set1_pd(z1)
        );
        const double bx = hw + _mm_cvtsd_f64(p1);
        const double by = hh - _mm_cvtsd_f64(_mm_unpackhi_pd(p1, p1));
        const __m128d p2 = _mm_div_pd(
            _mm_mul_pd(vfoc, _mm_set_pd((dx2 * ux + dy2 * uy) + dz2 * uz, (dx2 * rx + dy2 * ry) + dz2 * rz)),
            _mm_set1_pd(z2)
        );
        const double cx = hw + _mm_cvtsd_f64(p2);
        const double cy = hh - _mm_cvtsd_f64(_mm_unpackhi_pd(p2, p2));
#else
        const double ax = hw + focal * ((dx0 * rx + dy0 * ry) + dz0 * rz) / z0;
        const double ay = hh - focal * ((dx0 * ux + dy0 * uy) + dz0 * uz) / z0;
        const double bx = hw + focal * ((dx1 * rx + dy1 * ry) + dz1 * rz) / z1;
        const double by = hh - focal * ((dx1 * ux + dy1 * uy) + dz1 * uz) / z1;
        const double cx = hw + focal * ((dx2 * rx + dy2 * ry) + dz2 * rz) / z2;
        const double cy = hh - focal * ((dx2 * ux + dy2 * uy) + dz2 * uz) / z2;
#endif

        const double min_x = std::min(std::min(ax, bx), cx);
        const double max_x = std::max(std::max(ax, bx), cx);
        if (!(max_x >= 0.5 && min_x <= wd - 0.5)) continue;
        const double min_y = std::min(std::min(ay, by), cy);
        const double max_y = std::max(std::max(ay, by), cy);
        if (!(max_y >= 0.5 && min_y <= hd - 0.5)) continue;

        const double ux0 = min_x - 0.5;
        int64_t x0 = 0;
        if (ux0 > 0.0) {
            const int64_t xi = static_cast<int64_t>(ux0);
            x0 = xi + (static_cast<double>(xi) < ux0 ? 1 : 0);
        }
        const double vx1 = max_x - 0.5;
        const int64_t x1 = (vx1 >= wd - 1.0) ? static_cast<int64_t>(width) : (static_cast<int64_t>(vx1) + 1);
        if (!(x0 < x1)) continue;

        const double uy0 = min_y - 0.5;
        int64_t y0 = 0;
        if (uy0 > 0.0) {
            const int64_t yi = static_cast<int64_t>(uy0);
            y0 = yi + (static_cast<double>(yi) < uy0 ? 1 : 0);
        }
        const double vy1 = max_y - 0.5;
        const int64_t y1 = (vy1 >= hd - 1.0) ? static_cast<int64_t>(height) : (static_cast<int64_t>(vy1) + 1);
        if (!(y0 < y1)) continue;

        if (x1 == x0 + 1 && y1 == y0 + 1 && mask_out[y0 * width + x0]) continue;

        const double area = (bx - ax) * (cy - ay) - (by - ay) * (cx - ax);
        if (!(std::fabs(area) > 1e-12)) continue;
        const bool pos_area = area > 0.0;
        const double area_lim_hi = area * (1.0 + 1e-12);
        const double area_lim_lo = area * (1.0 - 1e-12);

        const bool use_scan = (x1 - x0 >= 6);
        const double sgn = pos_area ? 1.0 : -1.0;
        const double a0 = by - cy;
        const double a1 = cy - ay;
        const double a2 = ay - by;
        const double sa0 = sgn * a0, sa1 = sgn * a1, sa2 = sgn * a2;
        const double inv_a0 = std::fabs(sa0) > 1e-12 ? 1.0 / a0 : 0.0;
        const double inv_a1 = std::fabs(sa1) > 1e-12 ? 1.0 / a1 : 0.0;
        const double inv_a2 = std::fabs(sa2) > 1e-12 ? 1.0 / a2 : 0.0;
        const double edge_eps = 1e-9 * std::fabs(area);

        for (int64_t y = y0; y < y1; ++y) {
            const double yc = static_cast<double>(y) + 0.5;
            const double cy_yc = cy - yc;
            const double by_yc = by - yc;
            const double ay_yc = ay - yc;
            int64_t xl = x0, xh = x1;
            int64_t in_lo = 0, in_hi = 0;
            if (use_scan) {
                const double b0 = bx * cy_yc - by_yc * cx;
                const double b1 = cx * ay_yc - cy_yc * ax;
                const double b2 = area - b0 - b1;
                double f_lo = static_cast<double>(xl);
                double f_hi = static_cast<double>(xh);
                double i_lo = f_lo;
                double i_hi = f_hi;
                if (inv_a0 != 0.0) {
                    const double cut = -b0 * inv_a0;
                    if (sa0 > 0.0) {
                        if (cut - 2.0 > f_lo) f_lo = cut - 2.0;
                        if (cut + 2.0 > i_lo) i_lo = cut + 2.0;
                    } else {
                        if (cut + 2.0 < f_hi) f_hi = cut + 2.0;
                        if (cut - 2.0 < i_hi) i_hi = cut - 2.0;
                    }
                } else {
                    if (sgn * b0 < -edge_eps) continue;
                    if (sgn * b0 <= edge_eps) i_lo = i_hi;
                }
                if (inv_a1 != 0.0) {
                    const double cut = -b1 * inv_a1;
                    if (sa1 > 0.0) {
                        if (cut - 2.0 > f_lo) f_lo = cut - 2.0;
                        if (cut + 2.0 > i_lo) i_lo = cut + 2.0;
                    } else {
                        if (cut + 2.0 < f_hi) f_hi = cut + 2.0;
                        if (cut - 2.0 < i_hi) i_hi = cut - 2.0;
                    }
                } else {
                    if (sgn * b1 < -edge_eps) continue;
                    if (sgn * b1 <= edge_eps) i_lo = i_hi;
                }
                if (inv_a2 != 0.0) {
                    const double cut = -b2 * inv_a2;
                    if (sa2 > 0.0) {
                        if (cut - 2.0 > f_lo) f_lo = cut - 2.0;
                        if (cut + 2.0 > i_lo) i_lo = cut + 2.0;
                    } else {
                        if (cut + 2.0 < f_hi) f_hi = cut + 2.0;
                        if (cut - 2.0 < i_hi) i_hi = cut - 2.0;
                    }
                } else {
                    if (sgn * b2 < -edge_eps) continue;
                    if (sgn * b2 <= edge_eps) i_lo = i_hi;
                }
                if (!(f_lo < f_hi)) continue;
                xl = static_cast<int64_t>(f_lo);
                xh = static_cast<int64_t>(f_hi) + 1;
                if (xl < x0) xl = x0;
                if (xh > x1) xh = x1;
                if (xl >= xh) continue;
                if (i_lo + 2.0 < i_hi) {
                    in_lo = static_cast<int64_t>(i_lo) + 1;
                    in_hi = static_cast<int64_t>(i_hi);
                    if (in_lo < xl) in_lo = xl;
                    if (in_hi > xh) in_hi = xh;
                }
            }
            uint8_t* row = mask_out + y * width;
            auto test_exact_px = [&](int64_t x) {
                if (row[x]) return;
                const double xc = static_cast<double>(x) + 0.5;
                const double e0 = (bx - xc) * cy_yc - by_yc * (cx - xc);
                if (pos_area ? !(e0 >= 0.0) : !(e0 <= 0.0)) return;
                const double e1 = (cx - xc) * ay_yc - cy_yc * (ax - xc);
                if (pos_area ? !(e1 >= 0.0) : !(e1 <= 0.0)) return;
                const double esum = e0 + e1;
                if (pos_area ? (esum > area_lim_hi) : (esum < area_lim_hi)) return;
                if (pos_area ? (esum < area_lim_lo && e0 > 0.0 && e1 > 0.0)
                             : (esum > area_lim_lo && e0 < 0.0 && e1 < 0.0)) {
                    row[x] = 1;
                    return;
                }
                const double l0 = e0 / area;
                if (!(l0 >= 0.0)) return;
                const double l1 = e1 / area;
                if (!(l1 >= 0.0)) return;
                const double l2 = (1.0 - l0) - l1;
                if (!(l2 >= 0.0)) return;
                row[x] = 1;
            };
            if (in_lo + 2 <= in_hi) {
                auto strict_safe = [&](int64_t x) -> bool {
                    const double xc = static_cast<double>(x) + 0.5;
                    const double e0 = (bx - xc) * cy_yc - by_yc * (cx - xc);
                    const double e1 = (cx - xc) * ay_yc - cy_yc * (ax - xc);
                    const double e2 = area - (e0 + e1);
                    return pos_area ? (e0 > edge_eps && e1 > edge_eps && e2 > edge_eps)
                                    : (e0 < -edge_eps && e1 < -edge_eps && e2 < -edge_eps);
                };
                if (strict_safe(in_lo) && strict_safe(in_hi - 1)) {
                    for (int64_t x = xl; x < in_lo; ++x) test_exact_px(x);
                    std::memset(row + in_lo, 1, static_cast<size_t>(in_hi - in_lo));
                    for (int64_t x = in_hi; x < xh; ++x) test_exact_px(x);
                    continue;
                }
            }
            for (int64_t x = xl; x < xh; ++x) test_exact_px(x);
        }
    }
    return 0;
}

namespace {

struct PackedObs {
    uint64_t* valid_bits = nullptr;
    uint64_t* car_valid_bits = nullptr;
    int32_t* car_sat = nullptr;  // (out_h + 1) x (out_w + 1) 2D prefix sum of obs_car_valid
    int32_t out_h = 0;
    int32_t out_w = 0;
    int32_t row_words = 0;   // (out_w + 63) / 64
    int32_t row_stride = 0;  // row_words + 1 (extra 0 padding word per row)
    int64_t b_sum = 0;

    bool init(const uint8_t* obs_valid, const uint8_t* obs_car_valid, int32_t h, int32_t w, int64_t b_sum_) {
        out_h = h;
        out_w = w;
        row_words = (w + 63) >> 6;
        row_stride = row_words + 1;
        b_sum = b_sum_;
        const size_t total_words = static_cast<size_t>(h) * static_cast<size_t>(row_stride);
        const size_t sat_elems = static_cast<size_t>(h + 1) * static_cast<size_t>(w + 1);
        valid_bits = static_cast<uint64_t*>(std::calloc(total_words, sizeof(uint64_t)));
        car_valid_bits = static_cast<uint64_t*>(std::calloc(total_words, sizeof(uint64_t)));
        car_sat = static_cast<int32_t*>(std::calloc(sat_elems, sizeof(int32_t)));
        if (!valid_bits || !car_valid_bits || !car_sat) {
            destroy();
            return false;
        }
        const int32_t sat_w = w + 1;
        for (int32_t y = 0; y < h; ++y) {
            const uint8_t* vr = obs_valid + static_cast<size_t>(y) * static_cast<size_t>(w);
            const uint8_t* cvr = obs_car_valid + static_cast<size_t>(y) * static_cast<size_t>(w);
            uint64_t* vb = valid_bits + static_cast<size_t>(y) * static_cast<size_t>(row_stride);
            uint64_t* cvb = car_valid_bits + static_cast<size_t>(y) * static_cast<size_t>(row_stride);
            int32_t* sat_prev = car_sat + static_cast<size_t>(y) * static_cast<size_t>(sat_w);
            int32_t* sat_cur = car_sat + static_cast<size_t>(y + 1) * static_cast<size_t>(sat_w);
            int32_t row_acc = 0;
            for (int32_t wi = 0; wi < row_words; ++wi) {
                const int32_t x0 = wi << 6;
                const int32_t x1 = (x0 + 64 < w) ? (x0 + 64) : w;
                uint64_t mv = 0, mcv = 0;
                for (int32_t x = x0; x < x1; ++x) {
                    const uint64_t bit = 1ULL << (x - x0);
                    if (vr[x]) mv |= bit;
                    if (cvr[x]) {
                        mcv |= bit;
                        ++row_acc;
                    }
                    sat_cur[x + 1] = sat_prev[x + 1] + row_acc;
                }
                vb[wi] = mv;
                cvb[wi] = mcv;
            }
        }
        return true;
    }

    inline int64_t rect_car_sum(int32_t x0, int32_t y0, int32_t x1, int32_t y1) const {
        if (!car_sat || x0 >= x1 || y0 >= y1) return 0;
        const size_t sw = static_cast<size_t>(out_w + 1);
        const int32_t* r0 = car_sat + static_cast<size_t>(y0) * sw;
        const int32_t* r1 = car_sat + static_cast<size_t>(y1) * sw;
        return static_cast<int64_t>(r1[x1] - r1[x0] - r0[x1] + r0[x0]);
    }

    void destroy() {
        std::free(valid_bits);
        std::free(car_valid_bits);
        std::free(car_sat);
        valid_bits = nullptr;
        car_valid_bits = nullptr;
        car_sat = nullptr;
    }
};

struct ScaledMaskEntry {
    uint64_t* bits = nullptr;
    int32_t w = 0;
    int32_t h = 0;
    int32_t row_words = 0;
    int32_t row_stride = 0;  // row_words + 1 (trailing zero word)
};

struct CovIoUScorer {
    const uint8_t* cov;
    const uint64_t* cov_bits;
    int32_t cov_w;
    int32_t cov_rwords;
    int32_t x0, y0, cw, ch_src;
    const PackedObs* obs;
    ScaledMaskEntry cache[256];
    ScaledMaskEntry fallback{};
    PodBuf<int32_t> xmap_buf;
    PodBuf<int32_t> ymap_buf;
    int32_t xbound_stack[385];
    int32_t ymap_stack[256];
    uint64_t* arena = nullptr;
    size_t arena_cap = 0;
    size_t arena_used = 0;
    bool oom = false;

    CovIoUScorer(
        const uint8_t* cov_,
        int32_t cov_w_,
        int32_t x0_,
        int32_t y0_,
        int32_t cw_,
        int32_t ch_src_,
        const PackedObs* obs_,
        uint64_t* arena_ = nullptr,
        size_t arena_cap_ = 0
    )
        : cov(cov_),
          cov_bits(nullptr),
          cov_w(cov_w_),
          cov_rwords(0),
          x0(x0_),
          y0(y0_),
          cw(cw_),
          ch_src(ch_src_),
          obs(obs_),
          arena(arena_),
          arena_cap(arena_cap_) {}

    CovIoUScorer(
        const uint64_t* cov_bits_,
        int32_t cov_rwords_,
        int32_t x0_,
        int32_t y0_,
        int32_t cw_,
        int32_t ch_src_,
        const PackedObs* obs_,
        uint64_t* arena_ = nullptr,
        size_t arena_cap_ = 0
    )
        : cov(nullptr),
          cov_bits(cov_bits_),
          cov_w(0),
          cov_rwords(cov_rwords_),
          x0(x0_),
          y0(y0_),
          cw(cw_),
          ch_src(ch_src_),
          obs(obs_),
          arena(arena_),
          arena_cap(arena_cap_) {}

    void destroy() {
        for (int i = 0; i < 256; ++i) {
            uint64_t* p = cache[i].bits;
            if (p && !(arena && p >= arena && p < arena + arena_cap)) {
                std::free(p);
            }
            cache[i].bits = nullptr;
        }
        if (fallback.bits && !(arena && fallback.bits >= arena && fallback.bits < arena + arena_cap)) {
            std::free(fallback.bits);
        }
        fallback.bits = nullptr;
        xmap_buf.destroy();
        ymap_buf.destroy();
    }

    const ScaledMaskEntry* get_scaled(int32_t h) {
        if (h <= 0) return nullptr;
        ScaledMaskEntry* slot = (h < 256) ? &cache[h] : &fallback;
        if (slot->bits && slot->h == h) return slot;

        const double w_d = static_cast<double>(static_cast<int64_t>(cw) * h) / static_cast<double>(ch_src);
        int32_t w = static_cast<int32_t>(std::nearbyint(w_d));
        if (w < 1) w = 1;
        const int32_t rwords = (w + 63) >> 6;
        const int32_t rstride = rwords + 1;
        const size_t need_words = static_cast<size_t>(h) * static_cast<size_t>(rstride);
        uint64_t* buf = nullptr;
        if (arena && arena_used + need_words <= arena_cap) {
            buf = arena + arena_used;
            arena_used += need_words;
            std::memset(buf, 0, need_words * sizeof(uint64_t));
        } else {
            buf = static_cast<uint64_t*>(std::calloc(need_words, sizeof(uint64_t)));
            if (!buf) {
                oom = true;
                return nullptr;
            }
        }
        if (slot->bits && !(arena && slot->bits >= arena && slot->bits < arena + arena_cap)) {
            std::free(slot->bits);
        }
        slot->bits = buf;
        slot->w = w;
        slot->h = h;
        slot->row_words = rwords;
        slot->row_stride = rstride;

        const double cw_d = static_cast<double>(cw);
        const double ch_d = static_cast<double>(ch_src);
        const double w_inv_d = static_cast<double>(w);
        const double h_inv_d = static_cast<double>(h);
        if (cov_bits) {
            int32_t* xbound = xbound_stack;
            int32_t* ymap = ymap_stack;
            if (cw >= 384) {
                if (!xmap_buf.reserve(cw + 1)) { oom = true; return nullptr; }
                xbound = xmap_buf.data;
            }
            if (h > 256) {
                if (!ymap_buf.reserve(h)) { oom = true; return nullptr; }
                ymap = ymap_buf.data;
            }
            int32_t cur_k = 0;
            xbound[0] = 0;
            for (int32_t sx = 0; sx < w; ++sx) {
                int32_t src_x = static_cast<int32_t>((static_cast<double>(sx) + 0.5) * cw_d / w_inv_d);
                if (src_x < 0) src_x = 0;
                else if (src_x >= cw) src_x = cw - 1;
                while (cur_k < src_x) xbound[++cur_k] = sx;
            }
            while (cur_k < cw) xbound[++cur_k] = w;
            for (int32_t sy = 0; sy < h; ++sy) {
                int32_t src_y = static_cast<int32_t>((static_cast<double>(sy) + 0.5) * ch_d / h_inv_d);
                if (src_y < 0) src_y = 0;
                else if (src_y >= ch_src) src_y = ch_src - 1;
                ymap[sy] = src_y;
            }
            int32_t prev_src_y = -1;
            for (int32_t sy = 0; sy < h; ++sy) {
                uint64_t* srow = buf + static_cast<size_t>(sy) * static_cast<size_t>(rstride);
                const int32_t src_y = ymap[sy];
                if (src_y == prev_src_y) {
                    std::memcpy(
                        srow,
                        buf + static_cast<size_t>(sy - 1) * static_cast<size_t>(rstride),
                        static_cast<size_t>(rwords) * sizeof(uint64_t)
                    );
                    continue;
                }
                prev_src_y = src_y;
                const uint64_t* brow = cov_bits + static_cast<int64_t>(y0 + src_y) * cov_rwords;
                int32_t k = 0;
                while (k < cw) {
                    int32_t bx = x0 + k;
                    int32_t wi = bx >> 6;
                    int32_t bi = bx & 63;
                    uint64_t word = brow[wi] >> bi;
                    if (!word) {
                        k += 64 - bi;
                        ++wi;
                        while (k < cw && !brow[wi]) {
                            k += 64;
                            ++wi;
                        }
                        if (k >= cw) break;
                        k += ctz64(brow[wi]);
                    } else {
                        k += ctz64(word);
                    }
                    if (k >= cw) break;
                    const int32_t k0 = k++;
                    if (k < cw) {
                        bx = x0 + k;
                        wi = bx >> 6;
                        bi = bx & 63;
                        uint64_t inv = (~brow[wi]) >> bi;
                        if (!inv) {
                            k += 64 - bi;
                            ++wi;
                            while (k < cw && brow[wi] == ~0ULL) {
                                k += 64;
                                ++wi;
                            }
                            if (k < cw) k += ctz64(~brow[wi]);
                        } else {
                            k += ctz64(inv);
                        }
                    }
                    if (k > cw) k = cw;
                    const int32_t d0 = xbound[k0];
                    const int32_t d1 = xbound[k];
                    if (d0 < d1) set_span_bits(srow, d0, d1);
                }
            }
            return slot;
        }
        if (!xmap_buf.reserve(w) || !ymap_buf.reserve(h)) {
            oom = true;
            return nullptr;
        }
        int32_t* xmap = xmap_buf.data;
        int32_t* ymap = ymap_buf.data;
        for (int32_t sx = 0; sx < w; ++sx) {
            int32_t src_x = static_cast<int32_t>((static_cast<double>(sx) + 0.5) * cw_d / w_inv_d);
            if (src_x < 0) src_x = 0;
            else if (src_x >= cw) src_x = cw - 1;
            xmap[sx] = src_x;
        }
        for (int32_t sy = 0; sy < h; ++sy) {
            int32_t src_y = static_cast<int32_t>((static_cast<double>(sy) + 0.5) * ch_d / h_inv_d);
            if (src_y < 0) src_y = 0;
            else if (src_y >= ch_src) src_y = ch_src - 1;
            ymap[sy] = src_y;
        }
        int32_t prev_src_y = -1;
        for (int32_t sy = 0; sy < h; ++sy) {
            uint64_t* srow = buf + static_cast<size_t>(sy) * static_cast<size_t>(rstride);
            const int32_t src_y = ymap[sy];
            if (src_y == prev_src_y) {
                std::memcpy(
                    srow,
                    buf + static_cast<size_t>(sy - 1) * static_cast<size_t>(rstride),
                    static_cast<size_t>(rwords) * sizeof(uint64_t)
                );
                continue;
            }
            prev_src_y = src_y;
            const uint8_t* crow = cov + static_cast<int64_t>(y0 + src_y) * cov_w + x0;
            for (int32_t wi = 0; wi < rwords; ++wi) {
                const int32_t sx_b = wi << 6;
                const int32_t sx_e = (sx_b + 64 < w) ? (sx_b + 64) : w;
                uint64_t word = 0;
                for (int32_t sx = sx_b; sx < sx_e; ++sx) {
                    if (crow[xmap[sx]]) word |= 1ULL << (sx - sx_b);
                }
                srow[wi] = word;
            }
        }
        return slot;
    }

    double score(int32_t tx1, int32_t ty1, int32_t h, double min_score = -1.0) {
        if (h <= 0) return 0.0;
        const double w_d = static_cast<double>(static_cast<int64_t>(cw) * h) / static_cast<double>(ch_src);
        int32_t w = static_cast<int32_t>(std::nearbyint(w_d));
        if (w < 1) w = 1;
        const int32_t out_h = obs->out_h;
        const int32_t out_w = obs->out_w;
        const int32_t top = ty1 - h;
        const int32_t left = tx1 - w;
        const int32_t sy0 = (0 > -top) ? 0 : -top;
        const int32_t sy1 = (h < out_h - top) ? h : (out_h - top);
        const int32_t sx0 = (0 > -left) ? 0 : -left;
        const int32_t sx1 = (w < out_w - left) ? w : (out_w - left);
        if (sy0 >= sy1 || sx0 >= sx1) return 0.0;

        // Exact O(1) upper-bound IoU early rejection via 2D summed-area table of obs_car_valid:
        // ab_sum <= rect_car_sum(ox0, oy0, ox1, oy1) and denom = a_sum + b_sum - ab_sum >= max(1, b_sum).
        if (min_score > 0.0 && obs->car_sat != nullptr) {
            const int64_t max_ab = obs->rect_car_sum(left + sx0, top + sy0, left + sx1, top + sy1);
            const int64_t min_denom = (obs->b_sum > 1) ? obs->b_sum : 1;
            if (static_cast<double>(max_ab) < (min_score - 1e-9) * static_cast<double>(min_denom)) {
                return 0.0;
            }
        }

        const ScaledMaskEntry* entry = get_scaled(h);
        if (!entry) return 0.0;

        int64_t a_sum = 0;
        int64_t ab_sum = 0;
        const uint64_t* scaled = entry->bits;
        const int32_t s_stride = entry->row_stride;
        const int32_t o_stride = obs->row_stride;
        const uint64_t* vbits = obs->valid_bits;
        const uint64_t* cvbits = obs->car_valid_bits;

        if (sx0 == 0 && sx1 == w) {
            const int32_t mwords = entry->row_words;
            const int32_t w_off = left >> 6;
            const int32_t b_sh = left & 63;
            if (b_sh == 0) {
                for (int32_t sy = sy0; sy < sy1; ++sy) {
                    const uint64_t* sr = scaled + static_cast<size_t>(sy) * static_cast<size_t>(s_stride);
                    const size_t ob = static_cast<size_t>(top + sy) * static_cast<size_t>(o_stride) + static_cast<size_t>(w_off);
                    const uint64_t* vr = vbits + ob;
                    const uint64_t* cvr = cvbits + ob;
                    for (int32_t k = 0; k < mwords; ++k) {
                        const uint64_t m = sr[k];
                        if (!m) continue;
                        a_sum += popcnt64(m & vr[k]);
                        ab_sum += popcnt64(m & cvr[k]);
                    }
                }
            } else {
                const int32_t inv_sh = 64 - b_sh;
                for (int32_t sy = sy0; sy < sy1; ++sy) {
                    const uint64_t* sr = scaled + static_cast<size_t>(sy) * static_cast<size_t>(s_stride);
                    const size_t ob = static_cast<size_t>(top + sy) * static_cast<size_t>(o_stride) + static_cast<size_t>(w_off);
                    const uint64_t* vr = vbits + ob;
                    const uint64_t* cvr = cvbits + ob;
                    for (int32_t k = 0; k < mwords; ++k) {
                        const uint64_t m = sr[k];
                        if (!m) continue;
                        const uint64_t v = (vr[k] >> b_sh) | (vr[k + 1] << inv_sh);
                        const uint64_t cv = (cvr[k] >> b_sh) | (cvr[k + 1] << inv_sh);
                        a_sum += popcnt64(m & v);
                        ab_sum += popcnt64(m & cv);
                    }
                }
            }
        } else {
            const int32_t span_x = sx1 - sx0;
            const int32_t n_chunks = (span_x + 63) >> 6;
            const int32_t rem = span_x & 63;
            const uint64_t tail_mask = rem ? ((1ULL << rem) - 1ULL) : ~0ULL;
            const int32_t out_x0 = left + sx0;
            const int32_t sw_base = sx0 >> 6;
            const int32_t s_sh = sx0 & 63;
            const int32_t s_inv = 64 - s_sh;
            const int32_t dw_base = out_x0 >> 6;
            const int32_t d_sh = out_x0 & 63;
            const int32_t d_inv = 64 - d_sh;
            for (int32_t sy = sy0; sy < sy1; ++sy) {
                const uint64_t* sr = scaled + static_cast<size_t>(sy) * static_cast<size_t>(s_stride) + sw_base;
                const size_t ob = static_cast<size_t>(top + sy) * static_cast<size_t>(o_stride) + dw_base;
                const uint64_t* vr = vbits + ob;
                const uint64_t* cvr = cvbits + ob;
                for (int32_t k = 0; k < n_chunks; ++k) {
                    uint64_t m = (s_sh == 0) ? sr[k] : ((sr[k] >> s_sh) | (sr[k + 1] << s_inv));
                    if (k == n_chunks - 1) m &= tail_mask;
                    if (!m) continue;
                    const uint64_t v = (d_sh == 0) ? vr[k] : ((vr[k] >> d_sh) | (vr[k + 1] << d_inv));
                    const uint64_t cv = (d_sh == 0) ? cvr[k] : ((cvr[k] >> d_sh) | (cvr[k + 1] << d_inv));
                    a_sum += popcnt64(m & v);
                    ab_sum += popcnt64(m & cv);
                }
            }
        }
        int64_t denom = a_sum + obs->b_sum - ab_sum;
        if (denom < 1) denom = 1;
        return static_cast<double>(ab_sum) / static_cast<double>(denom);
    }
};

bool find_cov_bbox(
    const uint8_t* cov,
    int32_t cov_h,
    int32_t cov_w,
    int32_t& x0,
    int32_t& y0,
    int32_t& x1,
    int32_t& y1
) {
    x0 = cov_w;
    y0 = cov_h;
    x1 = 0;
    y1 = 0;
    for (int32_t y = 0; y < cov_h; ++y) {
        const uint8_t* row = cov + static_cast<int64_t>(y) * cov_w;
        for (int32_t x = 0; x < cov_w; ++x) {
            if (row[x]) {
                if (x < x0) x0 = x;
                if (x + 1 > x1) x1 = x + 1;
                if (y < y0) y0 = y;
                if (y + 1 > y1) y1 = y + 1;
            }
        }
    }
    return x0 < x1 && y0 < y1;
}

bool find_cov_bbox_bits(
    const uint64_t* row_bits,
    int32_t cov_h,
    int32_t cov_w,
    int32_t rwords,
    int32_t& x0,
    int32_t& y0,
    int32_t& x1,
    int32_t& y1
) {
    x0 = cov_w;
    y0 = cov_h;
    x1 = 0;
    y1 = 0;
    for (int32_t y = 0; y < cov_h; ++y) {
        const uint64_t* rb = row_bits + static_cast<int64_t>(y) * rwords;
        bool row_any = false;
        for (int32_t wi = 0; wi < rwords; ++wi) {
            const uint64_t w = rb[wi];
            if (!w) continue;
            if (!row_any) {
                row_any = true;
                if (y < y0) y0 = y;
                const int32_t lx = (wi << 6) + ctz64(w);
                if (lx < x0) x0 = lx;
            }
            const int32_t rx = (wi << 6) + (64 - clz64(w));
            if (rx > x1) x1 = rx;
        }
        if (row_any) y1 = y + 1;
    }
    if (x1 > cov_w) x1 = cov_w;
    return x0 < x1 && y0 < y1;
}

int32_t refine_box_with_scorer(
    CovIoUScorer& scorer,
    int32_t tx1_in,
    int32_t ty1_in,
    int32_t ch_in,
    int32_t step_xy,
    int32_t step_h,
    int32_t max_iters,
    int32_t& tx1_out,
    int32_t& ty1_out,
    int32_t& ch_out,
    double& best_s_out
) {
    int32_t tx1 = tx1_in;
    int32_t ty1 = ty1_in;
    int32_t ch = ch_in;
    double best_s = scorer.score(tx1, ty1, ch);
    if (scorer.oom) return -1;

    for (int32_t it = 0; it < max_iters; ++it) {
        bool improved = false;
        const int32_t cur_tx1 = tx1;
        const int32_t cur_ty1 = ty1;
        const int32_t cur_ch = ch;
        const int32_t nh_lo = (cur_ch - step_h > 80) ? (cur_ch - step_h) : 80;
        const int32_t nh_hi = (cur_ch + step_h < 255) ? (cur_ch + step_h) : 255;
        const int32_t cands[6][3] = {
            {cur_tx1 - step_xy, cur_ty1, cur_ch},
            {cur_tx1 + step_xy, cur_ty1, cur_ch},
            {cur_tx1, cur_ty1 - step_xy, cur_ch},
            {cur_tx1, cur_ty1 + step_xy, cur_ch},
            {cur_tx1, cur_ty1, nh_lo},
            {cur_tx1, cur_ty1, nh_hi},
        };
        for (int k = 0; k < 6; ++k) {
            const int32_t nx = cands[k][0];
            const int32_t ny = cands[k][1];
            const int32_t nh = cands[k][2];
            if (nx == tx1 && ny == ty1 && nh == ch) continue;
            const double s = scorer.score(nx, ny, nh, best_s + 1e-5);
            if (scorer.oom) return -1;
            if (s > best_s + 1e-5) {
                best_s = s;
                tx1 = nx;
                ty1 = ny;
                ch = nh;
                improved = true;
            }
        }
        if (!improved) break;
    }

    tx1_out = tx1;
    ty1_out = ty1;
    ch_out = ch;
    best_s_out = best_s;
    return 0;
}

int32_t refine_box_packed(
    const uint8_t* cov,
    int32_t cov_h,
    int32_t cov_w,
    const PackedObs* obs,
    int32_t tx1_in,
    int32_t ty1_in,
    int32_t ch_in,
    int32_t step_xy,
    int32_t step_h,
    int32_t max_iters,
    int32_t& tx1_out,
    int32_t& ty1_out,
    int32_t& ch_out,
    double& best_s_out
) {
    int32_t x0, y0, x1, y1;
    if (!find_cov_bbox(cov, cov_h, cov_w, x0, y0, x1, y1)) {
        tx1_out = tx1_in;
        ty1_out = ty1_in;
        ch_out = ch_in;
        best_s_out = 0.0;
        return 0;
    }
    CovIoUScorer scorer(cov, cov_w, x0, y0, x1 - x0, y1 - y0, obs);
    const int32_t rc = refine_box_with_scorer(
        scorer, tx1_in, ty1_in, ch_in, step_xy, step_h, max_iters, tx1_out, ty1_out, ch_out, best_s_out
    );
    scorer.destroy();
    return rc;
}

int32_t refine_box_packed_bits(
    const uint64_t* row_bits,
    int32_t cov_h,
    int32_t cov_w,
    int32_t rwords,
    const PackedObs* obs,
    int32_t tx1_in,
    int32_t ty1_in,
    int32_t ch_in,
    int32_t step_xy,
    int32_t step_h,
    int32_t max_iters,
    int32_t& tx1_out,
    int32_t& ty1_out,
    int32_t& ch_out,
    double& best_s_out,
    uint64_t* arena = nullptr,
    size_t arena_cap = 0
) {
    int32_t x0, y0, x1, y1;
    if (!find_cov_bbox_bits(row_bits, cov_h, cov_w, rwords, x0, y0, x1, y1)) {
        tx1_out = tx1_in;
        ty1_out = ty1_in;
        ch_out = ch_in;
        best_s_out = 0.0;
        return 0;
    }
    CovIoUScorer scorer(row_bits, rwords, x0, y0, x1 - x0, y1 - y0, obs, arena, arena_cap);
    const int32_t rc = refine_box_with_scorer(
        scorer, tx1_in, ty1_in, ch_in, step_xy, step_h, max_iters, tx1_out, ty1_out, ch_out, best_s_out
    );
    scorer.destroy();
    return rc;
}

inline uint32_t split_by_3(uint32_t a) {
    uint32_t x = a & 0x3FFu;
    x = (x | (x << 16)) & 0x030000FFu;
    x = (x | (x << 8)) & 0x0300F00Fu;
    x = (x | (x << 4)) & 0x030C30C3u;
    x = (x | (x << 2)) & 0x09249249u;
    return x;
}

inline void scale_bitset_row_runs(
    const uint64_t* brow,
    int32_t x0,
    int32_t cw,
    const int32_t* xbound,
    uint64_t* dst_row
) {
    int32_t k = 0;
    while (k < cw) {
        int32_t bx = x0 + k;
        int32_t wi = bx >> 6;
        int32_t bi = bx & 63;
        uint64_t word = brow[wi] >> bi;
        if (!word) {
            k += 64 - bi;
            ++wi;
            while (k < cw && !brow[wi]) {
                k += 64;
                ++wi;
            }
            if (k >= cw) break;
            k += ctz64(brow[wi]);
        } else {
            k += ctz64(word);
        }
        if (k >= cw) break;
        const int32_t k0 = k++;
        if (k < cw) {
            bx = x0 + k;
            wi = bx >> 6;
            bi = bx & 63;
            uint64_t inv = (~brow[wi]) >> bi;
            if (!inv) {
                k += 64 - bi;
                ++wi;
                while (k < cw && brow[wi] == ~0ULL) {
                    k += 64;
                    ++wi;
                }
                if (k < cw) k += ctz64(~brow[wi]);
            } else {
                k += ctz64(inv);
            }
        }
        if (k > cw) k = cw;
        const int32_t d0 = xbound[k0];
        const int32_t d1 = xbound[k];
        if (d0 < d1) set_span_bits(dst_row, d0, d1);
    }
}

struct BoundScorer {
    const uint64_t* s_bits;
    const uint64_t* p_bits;
    int32_t rwords;
    int32_t x0, y0, cw, ch_src;
    const PackedObs* obs;
    struct Entry {
        uint64_t* s_scaled = nullptr;
        uint64_t* p_scaled = nullptr;
        int32_t w = 0, h = 0, rw = 0, rstride = 0;
    };
    Entry cache[256];
    int32_t xbound_arr[384];
    int32_t ymap_arr[256];
    uint64_t* arena = nullptr;
    size_t arena_cap = 0;
    size_t arena_used = 0;
    bool oom = false;

    BoundScorer(
        const uint64_t* sb,
        const uint64_t* pb,
        int32_t rw,
        int32_t x0_,
        int32_t y0_,
        int32_t cw_,
        int32_t ch_,
        const PackedObs* o,
        uint64_t* arena_ = nullptr,
        size_t arena_cap_ = 0
    )
        : s_bits(sb), p_bits(pb), rwords(rw), x0(x0_), y0(y0_), cw(cw_), ch_src(ch_), obs(o), arena(arena_), arena_cap(arena_cap_) {}

    void destroy() {
        for (int i = 0; i < 256; ++i) {
            uint64_t* p = cache[i].s_scaled;
            if (p) {
                if (!(arena && p >= arena && p < arena + arena_cap)) std::free(p);
                cache[i].s_scaled = nullptr;
                cache[i].p_scaled = nullptr;
            }
        }
    }

    const Entry* get_scaled(int32_t h) {
        if (h <= 0 || h >= 256) return nullptr;
        Entry* slot = &cache[h];
        if (slot->s_scaled && slot->h == h) return slot;
        int32_t w = static_cast<int32_t>(
            std::nearbyint(static_cast<double>(static_cast<int64_t>(cw) * h) / static_cast<double>(ch_src))
        );
        if (w < 1) w = 1;
        const int32_t rw = (w + 63) >> 6;
        const int32_t rstride = rw + 1;
        const size_t plane_words = static_cast<size_t>(h) * static_cast<size_t>(rstride);
        const size_t need_words = plane_words * 2u;
        uint64_t* both = nullptr;
        if (arena && arena_used + need_words <= arena_cap) {
            both = arena + arena_used;
            arena_used += need_words;
            std::memset(both, 0, need_words * sizeof(uint64_t));
        } else {
            both = static_cast<uint64_t*>(std::calloc(need_words, sizeof(uint64_t)));
            if (!both) {
                oom = true;
                return nullptr;
            }
        }
        uint64_t* sb = both;
        uint64_t* pb = both + plane_words;
        slot->s_scaled = sb;
        slot->p_scaled = pb;
        slot->w = w;
        slot->h = h;
        slot->rw = rw;
        slot->rstride = rstride;

        const double cw_d = static_cast<double>(cw);
        const double ch_d = static_cast<double>(ch_src);
        const double w_d = static_cast<double>(w);
        const double h_d = static_cast<double>(h);
        int32_t cur_k = 0;
        xbound_arr[0] = 0;
        for (int32_t sx = 0; sx < w; ++sx) {
            int32_t src_x = static_cast<int32_t>((static_cast<double>(sx) + 0.5) * cw_d / w_d);
            if (src_x < 0) src_x = 0;
            else if (src_x >= cw) src_x = cw - 1;
            while (cur_k < src_x) xbound_arr[++cur_k] = sx;
        }
        while (cur_k < cw) xbound_arr[++cur_k] = w;
        for (int32_t sy = 0; sy < h; ++sy) {
            int32_t src_y = static_cast<int32_t>((static_cast<double>(sy) + 0.5) * ch_d / h_d);
            if (src_y < 0) src_y = 0;
            else if (src_y >= ch_src) src_y = ch_src - 1;
            ymap_arr[sy] = src_y;
        }
        int32_t prev_y = -1;
        for (int32_t sy = 0; sy < h; ++sy) {
            uint64_t* srow = sb + static_cast<size_t>(sy) * static_cast<size_t>(rstride);
            uint64_t* prow = pb + static_cast<size_t>(sy) * static_cast<size_t>(rstride);
            const int32_t src_y = ymap_arr[sy];
            if (src_y == prev_y) {
                std::memcpy(
                    srow,
                    sb + static_cast<size_t>(sy - 1) * static_cast<size_t>(rstride),
                    static_cast<size_t>(rw) * sizeof(uint64_t)
                );
                std::memcpy(
                    prow,
                    pb + static_cast<size_t>(sy - 1) * static_cast<size_t>(rstride),
                    static_cast<size_t>(rw) * sizeof(uint64_t)
                );
                continue;
            }
            prev_y = src_y;
            const uint64_t* sbr = s_bits + static_cast<int64_t>(y0 + src_y) * rwords;
            const uint64_t* pbr = p_bits + static_cast<int64_t>(y0 + src_y) * rwords;
            scale_bitset_row_runs(sbr, x0, cw, xbound_arr, srow);
            scale_bitset_row_runs(pbr, x0, cw, xbound_arr, prow);
        }
        return slot;
    }

    // Exact [lo_out, hi_out] bounds on IoU(A, B) for any S <= A <= P sharing bbox [x0, y0, x0+cw, y0+ch_src].
    void bounds(int32_t tx1, int32_t ty1, int32_t h, double& lo_out, double& hi_out, double min_score = -1.0) {
        if (h <= 0 || h >= 256) {
            lo_out = 0.0;
            hi_out = 1.0;
            return;
        }
        int32_t w = static_cast<int32_t>(
            std::nearbyint(static_cast<double>(static_cast<int64_t>(cw) * h) / static_cast<double>(ch_src))
        );
        if (w < 1) w = 1;
        const int32_t out_h = obs->out_h;
        const int32_t out_w = obs->out_w;
        const int32_t top = ty1 - h;
        const int32_t left = tx1 - w;
        const int32_t sy0 = (0 > -top) ? 0 : -top;
        const int32_t sy1 = (h < out_h - top) ? h : (out_h - top);
        const int32_t sx0 = (0 > -left) ? 0 : -left;
        const int32_t sx1 = (w < out_w - left) ? w : (out_w - left);
        if (sy0 >= sy1 || sx0 >= sx1) {
            lo_out = 0.0;
            hi_out = 0.0;
            return;
        }
        if (min_score > 0.0 && obs->car_sat != nullptr) {
            const int64_t max_ab = obs->rect_car_sum(left + sx0, top + sy0, left + sx1, top + sy1);
            const int64_t min_denom = (obs->b_sum > 1) ? obs->b_sum : 1;
            if (static_cast<double>(max_ab) < (min_score - 1e-9) * static_cast<double>(min_denom)) {
                lo_out = 0.0;
                hi_out = 0.0;
                return;
            }
        }
        const Entry* entry = get_scaled(h);
        if (!entry) {
            lo_out = 0.0;
            hi_out = 1.0;
            return;
        }

        int64_t s_out_b = 0;
        int64_t s_in_b = 0;
        int64_t p_out_b = 0;
        int64_t p_in_b = 0;
        const int32_t s_stride = entry->rstride;
        const int32_t o_stride = obs->row_stride;
        const uint64_t* vbits = obs->valid_bits;
        const uint64_t* cvbits = obs->car_valid_bits;
        if (sx0 == 0 && sx1 == w) {
            const int32_t mwords = entry->rw;
            const int32_t w_off = left >> 6;
            const int32_t b_sh = left & 63;
            const int32_t inv_sh = 64 - b_sh;
            for (int32_t sy = sy0; sy < sy1; ++sy) {
                const uint64_t* sr = entry->s_scaled + static_cast<size_t>(sy) * static_cast<size_t>(s_stride);
                const uint64_t* pr = entry->p_scaled + static_cast<size_t>(sy) * static_cast<size_t>(s_stride);
                const size_t ob = static_cast<size_t>(top + sy) * static_cast<size_t>(o_stride) + static_cast<size_t>(w_off);
                const uint64_t* vr = vbits + ob;
                const uint64_t* cvr = cvbits + ob;
                for (int32_t k = 0; k < mwords; ++k) {
                    const uint64_t sm = sr[k];
                    const uint64_t pm = pr[k];
                    if (!(sm | pm)) continue;
                    const uint64_t v = (b_sh == 0) ? vr[k] : ((vr[k] >> b_sh) | (vr[k + 1] << inv_sh));
                    const uint64_t cv = (b_sh == 0) ? cvr[k] : ((cvr[k] >> b_sh) | (cvr[k + 1] << inv_sh));
                    const uint64_t v_not_c = v & ~cv;
                    s_out_b += popcnt64(sm & v_not_c);
                    s_in_b += popcnt64(sm & cv);
                    p_out_b += popcnt64(pm & v_not_c);
                    p_in_b += popcnt64(pm & cv);
                }
            }
        } else {
            const int32_t span_x = sx1 - sx0;
            const int32_t n_chunks = (span_x + 63) >> 6;
            const int32_t rem = span_x & 63;
            const uint64_t tail_mask = rem ? ((1ULL << rem) - 1ULL) : ~0ULL;
            const int32_t out_x0 = left + sx0;
            const int32_t sw_base = sx0 >> 6;
            const int32_t s_sh = sx0 & 63;
            const int32_t s_inv = 64 - s_sh;
            const int32_t dw_base = out_x0 >> 6;
            const int32_t d_sh = out_x0 & 63;
            const int32_t d_inv = 64 - d_sh;
            for (int32_t sy = sy0; sy < sy1; ++sy) {
                const uint64_t* sr = entry->s_scaled + static_cast<size_t>(sy) * static_cast<size_t>(s_stride) + sw_base;
                const uint64_t* pr = entry->p_scaled + static_cast<size_t>(sy) * static_cast<size_t>(s_stride) + sw_base;
                const size_t ob = static_cast<size_t>(top + sy) * static_cast<size_t>(o_stride) + dw_base;
                const uint64_t* vr = vbits + ob;
                const uint64_t* cvr = cvbits + ob;
                for (int32_t k = 0; k < n_chunks; ++k) {
                    uint64_t sm = (s_sh == 0) ? sr[k] : ((sr[k] >> s_sh) | (sr[k + 1] << s_inv));
                    uint64_t pm = (s_sh == 0) ? pr[k] : ((pr[k] >> s_sh) | (pr[k + 1] << s_inv));
                    if (k == n_chunks - 1) {
                        sm &= tail_mask;
                        pm &= tail_mask;
                    }
                    if (!(sm | pm)) continue;
                    const uint64_t v = (d_sh == 0) ? vr[k] : ((vr[k] >> d_sh) | (vr[k + 1] << d_inv));
                    const uint64_t cv = (d_sh == 0) ? cvr[k] : ((cvr[k] >> d_sh) | (cvr[k + 1] << d_inv));
                    const uint64_t v_not_c = v & ~cv;
                    s_out_b += popcnt64(sm & v_not_c);
                    s_in_b += popcnt64(sm & cv);
                    p_out_b += popcnt64(pm & v_not_c);
                    p_in_b += popcnt64(pm & cv);
                }
            }
        }
        const int64_t hi_denom = (obs->b_sum + s_out_b > 1) ? (obs->b_sum + s_out_b) : 1;
        const int64_t lo_denom = (obs->b_sum + p_out_b > 1) ? (obs->b_sum + p_out_b) : 1;
        hi_out = static_cast<double>(p_in_b) / static_cast<double>(hi_denom);
        lo_out = static_cast<double>(s_in_b) / static_cast<double>(lo_denom);
    }

    double upper_bound(int32_t tx1, int32_t ty1, int32_t h, double min_score = -1.0) {
        double lo_v, hi_v;
        bounds(tx1, ty1, h, lo_v, hi_v, min_score);
        return hi_v;
    }

    // Mathematically exact reachability check for refine_box_with_scorer: returns true ONLY when
    // every box reachable from (tx1_in, ty1_in, ch_in) in <= max_iters coordinate-descent steps
    // is proven to have IoU(A, B) <= thresh.
    bool can_prune_refine(
        int32_t tx1_in,
        int32_t ty1_in,
        int32_t ch_in,
        int32_t step_xy,
        int32_t step_h,
        int32_t max_iters,
        double thresh
    ) {
        double lo0, hi0;
        bounds(tx1_in, ty1_in, ch_in, lo0, hi0);
        if (oom || hi0 > thresh - 1e-12) return false;
        struct Node {
            int32_t x, y, h, d;
            double min_beat;
        };
        struct Vis {
            int32_t x, y, h;
            double min_beat;
        };
        Node q[20];
        Vis vis[20];
        int32_t qh = 0, qt = 0, nv = 0;
        q[qt++] = {tx1_in, ty1_in, ch_in, 0, lo0};
        vis[nv++] = {tx1_in, ty1_in, ch_in, lo0};

        while (qh < qt) {
            const Node cur = q[qh++];
            if (cur.d >= max_iters) continue;
            const int32_t nh_lo = (cur.h - step_h > 80) ? (cur.h - step_h) : 80;
            const int32_t nh_hi = (cur.h + step_h < 255) ? (cur.h + step_h) : 255;
            const int32_t nbs[6][3] = {
                {cur.x - step_xy, cur.y, cur.h},
                {cur.x + step_xy, cur.y, cur.h},
                {cur.x, cur.y - step_xy, cur.h},
                {cur.x, cur.y + step_xy, cur.h},
                {cur.x, cur.y, nh_lo},
                {cur.x, cur.y, nh_hi},
            };
            for (int k = 0; k < 6; ++k) {
                const int32_t nx = nbs[k][0], ny = nbs[k][1], nh = nbs[k][2];
                if (nx == cur.x && ny == cur.y && nh == cur.h) continue;
                double nlo, nhi;
                bounds(nx, ny, nh, nlo, nhi);
                if (oom || nhi > thresh - 1e-12) return false;
                if (nhi <= cur.min_beat + 1e-5 - 1e-12) continue;
                const double next_min = (nlo > cur.min_beat) ? nlo : cur.min_beat;
                bool dup = false;
                for (int32_t vi = 0; vi < nv; ++vi) {
                    if (vis[vi].x == nx && vis[vi].y == ny && vis[vi].h == nh) {
                        if (next_min >= vis[vi].min_beat - 1e-12) {
                            dup = true;
                        } else {
                            vis[vi].min_beat = next_min;
                        }
                        break;
                    }
                }
                if (dup) continue;
                if (nv >= 16 || qt >= 20) return false;
                vis[nv++] = {nx, ny, nh, next_min};
                q[qt++] = {nx, ny, nh, cur.d + 1, next_min};
            }
        }
        return true;
    }
};

void compute_orbit_view(
    const double* lo,
    const double* hi,
    double yaw_deg,
    double pitch_deg,
    double distance,
    int32_t width,
    double eye_out[3],
    double fwd_out[3],
    double right_out[3],
    double up_out[3],
    double& focal_out
) {
    constexpr double DEG2RAD = 3.14159265358979323846264338327950288 / 180.0;
    const double cx = (lo[0] + hi[0]) * 0.5;
    const double cy = (lo[1] + hi[1]) * 0.5;
    const double cz = (lo[2] + hi[2]) * 0.5;
    const double dx = hi[0] - lo[0];
    const double dy = hi[1] - lo[1];
    const double dz = hi[2] - lo[2];
    double length = dx > dy ? dx : dy;
    if (dz > length) length = dz;
    const double radius = std::sqrt((dx * dx + dy * dy) + dz * dz) * 0.5;

    const double ya = yaw_deg * DEG2RAD;
    const double pa = pitch_deg * DEG2RAD;
    const double cpa = std::cos(pa);
    const double edx = -std::sin(ya) * cpa;
    const double edy = std::sin(pa);
    const double edz = std::cos(ya) * cpa;

    const double dist = distance * length;
    eye_out[0] = cx + edx * dist;
    eye_out[1] = cy + edy * dist;
    eye_out[2] = cz + edz * dist;

    const double fx = -edx, fy = -edy, fz = -edz;
    fwd_out[0] = fx;
    fwd_out[1] = fy;
    fwd_out[2] = fz;

    const double rx0 = -fz, rz0 = fx;
    const double rn = std::sqrt(rx0 * rx0 + rz0 * rz0);
    const double rx = rx0 / rn, ry = 0.0 / rn, rz = rz0 / rn;
    right_out[0] = rx;
    right_out[1] = ry;
    right_out[2] = rz;

    up_out[0] = ry * fz - rz * fy;
    up_out[1] = rz * fx - rx * fz;
    up_out[2] = rx * fy - ry * fx;

    double s_arg = radius / dist;
    if (s_arg > 0.99) s_arg = 0.99;
    focal_out = (static_cast<double>(width) * 0.5) / std::tan(std::asin(s_arg));
}

}  // namespace

// 8. Exact candidate (tx1, ty1, height) IoU scoring helper for gui_assets.py:_cov_iou_scorer / _fit_vanilla_silhouette.
DSFF_API int32_t dsff_cov_iou_grid(
    const uint8_t* cov,
    int32_t cov_h,
    int32_t cov_w,
    const uint8_t* obs_valid,
    const uint8_t* obs_car_valid,
    int32_t out_h,
    int32_t out_w,
    int64_t b_sum,
    const int32_t* tx1s,
    const int32_t* ty1s,
    const int32_t* heights,
    int64_t n_cands,
    double* scores_out
) {
    if (cov_h <= 0 || cov_w <= 0 || out_h <= 0 || out_w <= 0 || n_cands < 0) return -2;
    if (n_cands == 0) return 0;
    if (!cov || !obs_valid || !obs_car_valid || !tx1s || !ty1s || !heights || !scores_out) return -2;

    int32_t x0, y0, x1, y1;
    if (!find_cov_bbox(cov, cov_h, cov_w, x0, y0, x1, y1)) {
        for (int64_t c = 0; c < n_cands; ++c) scores_out[c] = 0.0;
        return 0;
    }

    PackedObs obs;
    if (!obs.init(obs_valid, obs_car_valid, out_h, out_w, b_sum)) return -1;
    CovIoUScorer scorer(cov, cov_w, x0, y0, x1 - x0, y1 - y0, &obs);
    for (int64_t c = 0; c < n_cands; ++c) {
        scores_out[c] = scorer.score(tx1s[c], ty1s[c], heights[c]);
        if (scorer.oom) {
            scorer.destroy();
            obs.destroy();
            return -1;
        }
    }
    scorer.destroy();
    obs.destroy();
    return 0;
}

// 8b. Exact bit-for-bit sequential coordinate descent matching gui_assets.py:_refine_box.
DSFF_API int32_t dsff_refine_box(
    const uint8_t* cov,
    int32_t cov_h,
    int32_t cov_w,
    const uint8_t* obs_valid,
    const uint8_t* obs_car_valid,
    int32_t out_h,
    int32_t out_w,
    int64_t b_sum,
    int32_t tx1_in,
    int32_t ty1_in,
    int32_t ch_in,
    int32_t step_xy,
    int32_t step_h,
    int32_t max_iters,
    int32_t* tx1_out,
    int32_t* ty1_out,
    int32_t* ch_out,
    double* best_s_out
) {
    if (cov_h <= 0 || cov_w <= 0 || out_h <= 0 || out_w <= 0 || max_iters < 0) return -2;
    if (!cov || !obs_valid || !obs_car_valid || !tx1_out || !ty1_out || !ch_out || !best_s_out) return -2;

    PackedObs obs;
    if (!obs.init(obs_valid, obs_car_valid, out_h, out_w, b_sum)) return -1;
    int32_t rx, ry, rh;
    double rs;
    const int32_t rc = refine_box_packed(
        cov, cov_h, cov_w, &obs, tx1_in, ty1_in, ch_in, step_xy, step_h, max_iters, rx, ry, rh, rs
    );
    obs.destroy();
    if (rc != 0) return rc;
    *tx1_out = rx;
    *ty1_out = ry;
    *ch_out = rh;
    *best_s_out = rs;
    return 0;
}

// 8c. Full exact replacement for gui_assets.py:_fit_vanilla_silhouette.
// Runs coarse 4x4x3 camera grid (140x94) + 3x3 box grid + 2-stage coordinate descent (260x174)
// + final 360x240 placement & IoU in one native call with bit-packed observations.
DSFF_API int32_t dsff_fit_vanilla_silhouette(
    const float* pos,
    int64_t n_tris,
    const double* lo,
    const double* hi,
    const uint8_t* obs_car,
    const uint8_t* obs_valid,
    int32_t out_h,
    int32_t out_w,
    int32_t seed_y0,
    int32_t seed_x1,
    int32_t seed_y1,
    double* iou_out,
    uint8_t* placed_out
) {
    if (n_tris < 0 || out_h <= 0 || out_w <= 0 || !lo || !hi || !obs_car || !obs_valid || !iou_out || !placed_out) {
        return -2;
    }
    if (n_tris > 0 && !pos) return -2;

    const size_t npix = static_cast<size_t>(out_h) * static_cast<size_t>(out_w);
    uint8_t* obs_car_valid = static_cast<uint8_t*>(std::malloc(npix));
    uint8_t* cov_buf = static_cast<uint8_t*>(std::malloc(360u * 240u));
    if (!obs_car_valid || !cov_buf) {
        std::free(obs_car_valid);
        std::free(cov_buf);
        return -1;
    }

    int64_t b_sum = 0;
    int32_t first_y = -1, last_y = -1;
    int32_t last_x = -1;
    int32_t* col_sum = static_cast<int32_t*>(std::calloc(static_cast<size_t>(out_w), sizeof(int32_t)));
    if (!col_sum) {
        std::free(obs_car_valid);
        std::free(cov_buf);
        return -1;
    }
    for (int32_t y = 0; y < out_h; ++y) {
        const size_t ro = static_cast<size_t>(y) * static_cast<size_t>(out_w);
        int32_t rsum = 0;
        for (int32_t x = 0; x < out_w; ++x) {
            const uint8_t c = obs_car[ro + x] ? 1u : 0u;
            const uint8_t v = obs_valid[ro + x] ? 1u : 0u;
            rsum += c;
            col_sum[x] += c;
            const uint8_t cv = c & v;
            obs_car_valid[ro + x] = cv;
            b_sum += cv;
        }
        if (rsum >= 5) {
            if (first_y < 0) first_y = y;
            last_y = y;
        }
    }
    for (int32_t x = 0; x < out_w; ++x) {
        if (col_sum[x] >= 5) last_x = x;
    }
    std::free(col_sum);

    const int32_t ty0_i = (first_y >= 0) ? first_y : seed_y0;
    const int32_t ty1_i = (first_y >= 0) ? (last_y + 1) : seed_y1;
    const int32_t tx1_i = (last_x >= 0) ? (last_x + 1) : seed_x1;
    const int32_t h_i = (ty1_i - ty0_i > 100) ? (ty1_i - ty0_i) : 100;

    int32_t grid_cands[9][3];
    int32_t n_grid = 0;
    const int32_t tx_tries[3] = {tx1_i - 4, tx1_i, tx1_i + 4};
    const int32_t h_tries[3] = {h_i - 16, h_i, h_i + 16};
    for (int itx = 0; itx < 3; ++itx) {
        for (int ih = 0; ih < 3; ++ih) {
            if (h_tries[ih] >= 80 && h_tries[ih] <= 255) {
                grid_cands[n_grid][0] = tx_tries[itx];
                grid_cands[n_grid][1] = ty1_i;
                grid_cands[n_grid][2] = h_tries[ih];
                ++n_grid;
            }
        }
    }

    PackedObs obs;
    if (!obs.init(obs_valid, obs_car_valid, out_h, out_w, b_sum)) {
        std::free(obs_car_valid);
        std::free(cov_buf);
        return -1;
    }

    // Build deduplicated vertex + largest-3D-area-first seed triangles + 2-level Morton BVH once for all views.
    struct VtxSlot {
        uint32_t ux, uy, uz;
        int32_t id;
    };
    struct SortTri {
        float area2;
        int32_t i0, i1, i2;
        uint32_t morton;
    };
    struct BvhBox {
        float min_x, min_y, min_z;
        float max_x, max_y, max_z;
        int32_t start;
        int32_t count;
    };
    struct VtxProj {
        double x, y;
        uint32_t stamp;
        uint8_t ok;
    };
    struct PendingLeaf {
        int32_t idx;
        int32_t x0, y0, x1, y1;
    };
    int32_t n_uniq = 0;
    int32_t n_valid_tris = 0;
    int32_t seed_n = 0;
    int32_t n_leaves = 0;
    int32_t n_supers = 0;
    float* uniq_pos = nullptr;
    SortTri* sort_tris = nullptr;
    BvhBox* leaves = nullptr;
    BvhBox* supers = nullptr;
    VtxProj* vproj = nullptr;
    PendingLeaf* pending = nullptr;
    uint32_t cur_stamp = 0;
    bool use_indexed = (n_tris > 0 && n_tris <= 500000);
    if (use_indexed) {
        size_t hcap = 64;
        const size_t need_cap = static_cast<size_t>(n_tris) * 4u + 16u;
        while (hcap < need_cap) hcap <<= 1;
        const size_t hmask = hcap - 1u;
        VtxSlot* htab = static_cast<VtxSlot*>(std::malloc(hcap * sizeof(VtxSlot)));
        uniq_pos = static_cast<float*>(std::malloc(static_cast<size_t>(n_tris) * 9u * sizeof(float)));
        sort_tris = static_cast<SortTri*>(std::malloc(static_cast<size_t>(n_tris) * sizeof(SortTri)));
        if (!htab || !uniq_pos || !sort_tris) {
            std::free(htab);
            std::free(uniq_pos); uniq_pos = nullptr;
            std::free(sort_tris); sort_tris = nullptr;
            use_indexed = false;
        } else {
            std::memset(htab, 0xFF, hcap * sizeof(VtxSlot));
            auto intern_vtx = [&](const float* p) -> int32_t {
                uint32_t ux, uy, uz;
                std::memcpy(&ux, p + 0, 4);
                std::memcpy(&uy, p + 1, 4);
                std::memcpy(&uz, p + 2, 4);
                uint64_t h = static_cast<uint64_t>(ux) * 0x9E3779B185EBCA87ULL;
                h ^= static_cast<uint64_t>(uy) * 0xC2B2AE3D27D4EB4FULL;
                h ^= static_cast<uint64_t>(uz) * 0x165667B19E3779F9ULL;
                h ^= h >> 33;
                size_t slot = static_cast<size_t>(h) & hmask;
                while (htab[slot].id != -1) {
                    if (htab[slot].ux == ux && htab[slot].uy == uy && htab[slot].uz == uz) {
                        return htab[slot].id;
                    }
                    slot = (slot + 1u) & hmask;
                }
                const int32_t id = n_uniq++;
                htab[slot] = {ux, uy, uz, id};
                uniq_pos[id * 3 + 0] = p[0];
                uniq_pos[id * 3 + 1] = p[1];
                uniq_pos[id * 3 + 2] = p[2];
                return id;
            };
            for (int64_t t = 0; t < n_tris; ++t) {
                const float* tp = pos + t * 9;
                const int32_t i0 = intern_vtx(tp + 0);
                const int32_t i1 = intern_vtx(tp + 3);
                const int32_t i2 = intern_vtx(tp + 6);
                if (i0 == i1 || i1 == i2 || i0 == i2) continue;
                const float e1x = tp[3] - tp[0], e1y = tp[4] - tp[1], e1z = tp[5] - tp[2];
                const float e2x = tp[6] - tp[0], e2y = tp[7] - tp[1], e2z = tp[8] - tp[2];
                const float cx = e1y * e2z - e1z * e2y;
                const float cy = e1z * e2x - e1x * e2z;
                const float cz = e1x * e2y - e1y * e2x;
                sort_tris[n_valid_tris++] = {cx * cx + cy * cy + cz * cz, i0, i1, i2, 0u};
            }
            std::free(htab);
            // Place extreme triangles along 26 cube directions first so the seed mask immediately
            // spans the true 2D silhouette bbox from every camera angle (minimizing rim leaves).
            int32_t ext_n = 0;
            if (n_valid_tris > 0) {
                static constexpr float DIRS[26][3] = {
                    { 1, 0, 0}, {-1, 0, 0}, { 0, 1, 0}, { 0,-1, 0}, { 0, 0, 1}, { 0, 0,-1},
                    { 1, 1, 0}, { 1,-1, 0}, {-1, 1, 0}, {-1,-1, 0},
                    { 1, 0, 1}, { 1, 0,-1}, {-1, 0, 1}, {-1, 0,-1},
                    { 0, 1, 1}, { 0, 1,-1}, { 0,-1, 1}, { 0,-1,-1},
                    { 1, 1, 1}, { 1, 1,-1}, { 1,-1, 1}, { 1,-1,-1},
                    {-1, 1, 1}, {-1, 1,-1}, {-1,-1, 1}, {-1,-1,-1},
                };
                float best_dot[26];
                int32_t best_tri[26];
                for (int d = 0; d < 26; ++d) {
                    best_dot[d] = -std::numeric_limits<float>::infinity();
                    best_tri[d] = -1;
                }
                for (int32_t t = 0; t < n_valid_tris; ++t) {
                    const int32_t ids[3] = {sort_tris[t].i0, sort_tris[t].i1, sort_tris[t].i2};
                    for (int c = 0; c < 3; ++c) {
                        const float* vp = uniq_pos + static_cast<size_t>(ids[c]) * 3u;
                        const float vx = vp[0], vy = vp[1], vz = vp[2];
                        for (int d = 0; d < 26; ++d) {
                            const float dot = vx * DIRS[d][0] + vy * DIRS[d][1] + vz * DIRS[d][2];
                            if (dot > best_dot[d]) {
                                best_dot[d] = dot;
                                best_tri[d] = t;
                            }
                        }
                    }
                }
                std::sort(best_tri, best_tri + 26);
                int32_t prev = -1;
                for (int d = 0; d < 26; ++d) {
                    const int32_t ti = best_tri[d];
                    if (ti >= 0 && ti != prev) {
                        prev = ti;
                        if (ti != ext_n) std::swap(sort_tris[ext_n], sort_tris[ti]);
                        ++ext_n;
                    }
                }
            }
            seed_n = (n_valid_tris < 640) ? n_valid_tris : 640;
            if (seed_n < ext_n) seed_n = ext_n;
            if (seed_n < n_valid_tris) {
                std::nth_element(
                    sort_tris + ext_n,
                    sort_tris + seed_n,
                    sort_tris + n_valid_tris,
                    [](const SortTri& a, const SortTri& b) { return a.area2 > b.area2; }
                );
            }
            std::sort(sort_tris + ext_n, sort_tris + seed_n, [](const SortTri& a, const SortTri& b) {
                return a.area2 > b.area2;
            });

            // Morton-sort remaining triangles into compact 16-tri leaves and 16-leaf super-clusters.
            const int32_t rem_n = n_valid_tris - seed_n;
            if (rem_n > 0) {
                constexpr int32_t LEAF_SZ = 16;
                constexpr int32_t SUPER_SZ = 16;
                const float lx = static_cast<float>(lo[0]), ly = static_cast<float>(lo[1]), lz = static_cast<float>(lo[2]);
                const float sx_inv = (hi[0] > lo[0]) ? (1023.0f / static_cast<float>(hi[0] - lo[0])) : 0.0f;
                const float sy_inv = (hi[1] > lo[1]) ? (1023.0f / static_cast<float>(hi[1] - lo[1])) : 0.0f;
                const float sz_inv = (hi[2] > lo[2]) ? (1023.0f / static_cast<float>(hi[2] - lo[2])) : 0.0f;
                for (int32_t t = seed_n; t < n_valid_tris; ++t) {
                    const float* p0 = uniq_pos + static_cast<size_t>(sort_tris[t].i0) * 3u;
                    const float* p1 = uniq_pos + static_cast<size_t>(sort_tris[t].i1) * 3u;
                    const float* p2 = uniq_pos + static_cast<size_t>(sort_tris[t].i2) * 3u;
                    int32_t gx = static_cast<int32_t>(((p0[0] + p1[0] + p2[0]) * (1.0f / 3.0f) - lx) * sx_inv);
                    int32_t gy = static_cast<int32_t>(((p0[1] + p1[1] + p2[1]) * (1.0f / 3.0f) - ly) * sy_inv);
                    int32_t gz = static_cast<int32_t>(((p0[2] + p1[2] + p2[2]) * (1.0f / 3.0f) - lz) * sz_inv);
                    if (gx < 0) gx = 0; else if (gx > 1023) gx = 1023;
                    if (gy < 0) gy = 0; else if (gy > 1023) gy = 1023;
                    if (gz < 0) gz = 0; else if (gz > 1023) gz = 1023;
                    sort_tris[t].morton =
                        split_by_3(static_cast<uint32_t>(gx)) |
                        (split_by_3(static_cast<uint32_t>(gy)) << 1) |
                        (split_by_3(static_cast<uint32_t>(gz)) << 2);
                }
                std::sort(sort_tris + seed_n, sort_tris + n_valid_tris, [](const SortTri& a, const SortTri& b) {
                    return a.morton < b.morton;
                });

                const int32_t max_leaves = (rem_n + LEAF_SZ - 1) / LEAF_SZ;
                const int32_t max_supers = (max_leaves + SUPER_SZ - 1) / SUPER_SZ;
                leaves = static_cast<BvhBox*>(std::malloc(static_cast<size_t>(max_leaves) * sizeof(BvhBox)));
                supers = static_cast<BvhBox*>(std::malloc(static_cast<size_t>(max_supers) * sizeof(BvhBox)));
                pending = static_cast<PendingLeaf*>(std::malloc(static_cast<size_t>(max_leaves) * sizeof(PendingLeaf)));
                if (leaves && supers && pending) {
                    for (int32_t t = seed_n; t < n_valid_tris; t += LEAF_SZ) {
                        const int32_t cnt = (t + LEAF_SZ <= n_valid_tris) ? LEAF_SZ : (n_valid_tris - t);
                        BvhBox lf = {
                            std::numeric_limits<float>::infinity(),
                            std::numeric_limits<float>::infinity(),
                            std::numeric_limits<float>::infinity(),
                            -std::numeric_limits<float>::infinity(),
                            -std::numeric_limits<float>::infinity(),
                            -std::numeric_limits<float>::infinity(),
                            t,
                            cnt,
                        };
                        for (int32_t k = 0; k < cnt; ++k) {
                            const int32_t ids[3] = {sort_tris[t + k].i0, sort_tris[t + k].i1, sort_tris[t + k].i2};
                            for (int c = 0; c < 3; ++c) {
                                const float* vp = uniq_pos + static_cast<size_t>(ids[c]) * 3u;
                                if (vp[0] < lf.min_x) lf.min_x = vp[0];
                                if (vp[0] > lf.max_x) lf.max_x = vp[0];
                                if (vp[1] < lf.min_y) lf.min_y = vp[1];
                                if (vp[1] > lf.max_y) lf.max_y = vp[1];
                                if (vp[2] < lf.min_z) lf.min_z = vp[2];
                                if (vp[2] > lf.max_z) lf.max_z = vp[2];
                            }
                        }
                        leaves[n_leaves++] = lf;
                    }
                    for (int32_t i = 0; i < n_leaves; i += SUPER_SZ) {
                        const int32_t cnt = (i + SUPER_SZ <= n_leaves) ? SUPER_SZ : (n_leaves - i);
                        BvhBox sp = {
                            std::numeric_limits<float>::infinity(),
                            std::numeric_limits<float>::infinity(),
                            std::numeric_limits<float>::infinity(),
                            -std::numeric_limits<float>::infinity(),
                            -std::numeric_limits<float>::infinity(),
                            -std::numeric_limits<float>::infinity(),
                            i,
                            cnt,
                        };
                        for (int32_t k = 0; k < cnt; ++k) {
                            const BvhBox& lf = leaves[i + k];
                            if (lf.min_x < sp.min_x) sp.min_x = lf.min_x;
                            if (lf.max_x > sp.max_x) sp.max_x = lf.max_x;
                            if (lf.min_y < sp.min_y) sp.min_y = lf.min_y;
                            if (lf.max_y > sp.max_y) sp.max_y = lf.max_y;
                            if (lf.min_z < sp.min_z) sp.min_z = lf.min_z;
                            if (lf.max_z > sp.max_z) sp.max_z = lf.max_z;
                        }
                        supers[n_supers++] = sp;
                    }
                } else {
                    std::free(leaves); leaves = nullptr;
                    std::free(supers); supers = nullptr;
                    std::free(pending); pending = nullptr;
                    seed_n = n_valid_tris;
                }
            }

            vproj = static_cast<VtxProj*>(std::calloc(static_cast<size_t>(n_uniq), sizeof(VtxProj)));
            if (!vproj) {
                std::free(uniq_pos); uniq_pos = nullptr;
                std::free(sort_tris); sort_tris = nullptr;
                std::free(leaves); leaves = nullptr;
                std::free(supers); supers = nullptr;
                std::free(pending); pending = nullptr;
                use_indexed = false;
            }
        }
    }

    float* vpx = nullptr;
    float* vpy = nullptr;
    uint8_t* vpok = nullptr;
    if (use_indexed) {
        vpx = static_cast<float*>(std::malloc(static_cast<size_t>(n_uniq + 4) * sizeof(float)));
        vpy = static_cast<float*>(std::malloc(static_cast<size_t>(n_uniq + 4) * sizeof(float)));
        vpok = static_cast<uint8_t*>(std::malloc(static_cast<size_t>(n_uniq + 4)));
        if (!vpx || !vpy || !vpok) {
            std::free(vpx); vpx = nullptr;
            std::free(vpy); vpy = nullptr;
            std::free(vpok); vpok = nullptr;
            use_indexed = false;
        }
    }

    uint64_t row_bits[240 * 6];
    uint64_t p_bits[240 * 6];
    constexpr size_t SCORER_ARENA_WORDS = 32768;  // 256 KB reusable slab
    uint64_t* scorer_arena = static_cast<uint64_t*>(std::malloc(SCORER_ARENA_WORDS * sizeof(uint64_t)));

    // Small LRU cache of rendered 260x174 silhouettes so Stage 0/1 never re-render revisited poses.
    struct PoseCache260 {
        double yaw = 0.0, pitch = 0.0, dist = 0.0;
        bool valid = false;
        uint64_t bits[174 * 5];
    };
    constexpr int32_t POSE_CACHE_N = 24;
    PoseCache260* pose_cache = static_cast<PoseCache260*>(std::calloc(POSE_CACHE_N, sizeof(PoseCache260)));
    int32_t pose_cache_next = 0;

    auto cleanup_indexed = [&]() {
        std::free(uniq_pos);
        std::free(sort_tris);
        std::free(leaves);
        std::free(supers);
        std::free(vproj);
        std::free(vpx);
        std::free(vpy);
        std::free(vpok);
        std::free(pending);
        std::free(pose_cache);
        std::free(scorer_arena);
    };

    struct PruneSpec {
        int32_t mode = 0;  // 0 = none, 1 = coarse grid, 2 = refine_box BFS
        double thresh = -1.0;
        const int32_t (*cands)[3] = nullptr;
        int32_t n_cands = 0;
        int32_t tx1 = 0, ty1 = 0, ch = 0;
        int32_t step_xy = 0, step_h = 0, max_iters = 0;
    };

    // Renders a view into row_bits. When prune.mode != 0, runs seed + rim first, then tests exact
    // S <= A <= P upper bound (first at super-cluster granularity, then at 16-tri leaf granularity);
    // returns 1 if mathematically proven suboptimal, 0 on full render, -1 on OOM.
    auto render_cov = [&](
        double yaw,
        double pitch,
        double dist,
        int32_t w,
        int32_t h,
        const PruneSpec& prune = PruneSpec{}
    ) -> int32_t {
        double eye[3], fwd[3], right[3], up[3], focal;
        compute_orbit_view(lo, hi, yaw, pitch, dist, w, eye, fwd, right, up, focal);
        const int32_t rwords = (w + 63) >> 6;
        std::memset(row_bits, 0, static_cast<size_t>(h) * static_cast<size_t>(rwords) * sizeof(uint64_t));
        if (!use_indexed) {
            dsff_car_render_coverage(pos, n_tris, eye, fwd, right, up, w, h, focal, cov_buf);
            for (int32_t y = 0; y < h; ++y) {
                const uint8_t* crow = cov_buf + static_cast<size_t>(y) * static_cast<size_t>(w);
                uint64_t* rb = row_bits + static_cast<size_t>(y) * static_cast<size_t>(rwords);
                for (int32_t x = 0; x < w; ++x) {
                    if (crow[x]) rb[x >> 6] |= 1ULL << (x & 63);
                }
            }
            return 0;
        }

        ++cur_stamp;
        if (cur_stamp == 0) {
            for (int32_t v = 0; v < n_uniq; ++v) vproj[v].stamp = 0;
            cur_stamp = 1;
        }

        const double ex = eye[0], ey = eye[1], ez = eye[2];
        const double fx = fwd[0], fy = fwd[1], fz = fwd[2];
        const double rx = right[0], ry = right[1], rz = right[2];
        const double ux = up[0], uy = up[1], uz = up[2];
        const double wd = static_cast<double>(w);
        const double hd = static_cast<double>(h);
        const double hw = wd * 0.5;
        const double hh = hd * 0.5;
        const float fex = static_cast<float>(ex), fey = static_cast<float>(ey), fez = static_cast<float>(ez);
        const float ffx = static_cast<float>(fx), ffy = static_cast<float>(fy), ffz = static_cast<float>(fz);
        const float frx = static_cast<float>(rx), fry = static_cast<float>(ry), frz = static_cast<float>(rz);
        const float fux = static_cast<float>(ux), fuy = static_cast<float>(uy), fuz = static_cast<float>(uz);
        const float fhw = static_cast<float>(hw), fhh = static_cast<float>(hh), ffoc = static_cast<float>(focal);
        const float fwd_w = static_cast<float>(w);
        const float fwd_h = static_cast<float>(h);
#if DSFF_HAS_SSE2
        const __m128d vfoc = _mm_set1_pd(focal);
        const __m128 vffx = _mm_set1_ps(ffx), vffy = _mm_set1_ps(ffy), vffz = _mm_set1_ps(ffz);
        const __m128 vfrx = _mm_set1_ps(frx), vfry = _mm_set1_ps(fry), vfrz = _mm_set1_ps(frz);
        const __m128 vfux = _mm_set1_ps(fux), vfuy = _mm_set1_ps(fuy), vfuz = _mm_set1_ps(fuz);
        const __m128 vfhw = _mm_set1_ps(fhw), vfhh = _mm_set1_ps(fhh), vffoc = _mm_set1_ps(ffoc);
        const __m128 vzmin = _mm_set1_ps(2e-3f);
        const __m128 vzsafe = _mm_set1_ps(1.0f);
        const __m128 vfex = _mm_set1_ps(fex), vfey = _mm_set1_ps(fey), vfez = _mm_set1_ps(fez);
#endif
        // Batch-project all unique vertices in float32 (SSE2 4-wide) for conservative O(1) triangle
        // sub-pixel & already-covered culling before touching double-precision math.
        int32_t vi = 0;
#if DSFF_HAS_SSE2
        for (; vi + 3 < n_uniq; vi += 4) {
            const float* p0 = uniq_pos + static_cast<size_t>(vi + 0) * 3u;
            const float* p1 = uniq_pos + static_cast<size_t>(vi + 1) * 3u;
            const float* p2 = uniq_pos + static_cast<size_t>(vi + 2) * 3u;
            const float* p3 = uniq_pos + static_cast<size_t>(vi + 3) * 3u;
            const __m128 vx = _mm_sub_ps(_mm_set_ps(p3[0], p2[0], p1[0], p0[0]), vfex);
            const __m128 vy = _mm_sub_ps(_mm_set_ps(p3[1], p2[1], p1[1], p0[1]), vfey);
            const __m128 vz = _mm_sub_ps(_mm_set_ps(p3[2], p2[2], p1[2], p0[2]), vfez);
            const __m128 z = _mm_add_ps(_mm_add_ps(_mm_mul_ps(vx, vffx), _mm_mul_ps(vy, vffy)), _mm_mul_ps(vz, vffz));
            const int okm = _mm_movemask_ps(_mm_cmpgt_ps(z, vzsafe));
            const __m128 iz = _mm_div_ps(vffoc, z);
            const __m128 sx = _mm_add_ps(vfhw, _mm_mul_ps(_mm_add_ps(_mm_add_ps(_mm_mul_ps(vx, vfrx), _mm_mul_ps(vy, vfry)), _mm_mul_ps(vz, vfrz)), iz));
            const __m128 sy = _mm_sub_ps(vfhh, _mm_mul_ps(_mm_add_ps(_mm_add_ps(_mm_mul_ps(vx, vfux), _mm_mul_ps(vy, vfuy)), _mm_mul_ps(vz, vfuz)), iz));
            _mm_storeu_ps(vpx + vi, sx);
            _mm_storeu_ps(vpy + vi, sy);
            vpok[vi + 0] = static_cast<uint8_t>((okm >> 0) & 1);
            vpok[vi + 1] = static_cast<uint8_t>((okm >> 1) & 1);
            vpok[vi + 2] = static_cast<uint8_t>((okm >> 2) & 1);
            vpok[vi + 3] = static_cast<uint8_t>((okm >> 3) & 1);
        }
#endif
        for (; vi < n_uniq; ++vi) {
            const float* vp = uniq_pos + static_cast<size_t>(vi) * 3u;
            const float dx = vp[0] - fex, dy = vp[1] - fey, dz = vp[2] - fez;
            const float z = (dx * ffx + dy * ffy) + dz * ffz;
            if (z > 1.0f) {
                const float iz = ffoc / z;
                vpx[vi] = fhw + ((dx * frx + dy * fry) + dz * frz) * iz;
                vpy[vi] = fhh - ((dx * fux + dy * fuy) + dz * fuz) * iz;
                vpok[vi] = 1u;
            } else {
                vpx[vi] = 0.0f;
                vpy[vi] = 0.0f;
                vpok[vi] = 0u;
            }
        }

        auto proj_box = [&](const BvhBox& b, int32_t& ox0, int32_t& oy0, int32_t& ox1, int32_t& oy1) -> int {
            float min_sx, max_sx, min_sy, max_sy;
#if DSFF_HAS_SSE2
            const float x0f = b.min_x - fex, x1f = b.max_x - fex;
            const float y0f = b.min_y - fey, y1f = b.max_y - fey;
            const float z0f = b.min_z - fez, z1f = b.max_z - fez;
            const __m128 vx = _mm_set_ps(x1f, x0f, x1f, x0f);
            const __m128 vy = _mm_set_ps(y1f, y1f, y0f, y0f);
            const __m128 xyf = _mm_add_ps(_mm_mul_ps(vx, vffx), _mm_mul_ps(vy, vffy));
            const __m128 xyr = _mm_add_ps(_mm_mul_ps(vx, vfrx), _mm_mul_ps(vy, vfry));
            const __m128 xyu = _mm_add_ps(_mm_mul_ps(vx, vfux), _mm_mul_ps(vy, vfuy));
            const __m128 vz0 = _mm_set1_ps(z0f);
            const __m128 vz1 = _mm_set1_ps(z1f);
            const __m128 zA = _mm_add_ps(xyf, _mm_mul_ps(vz0, vffz));
            const __m128 zB = _mm_add_ps(xyf, _mm_mul_ps(vz1, vffz));
            if (_mm_movemask_ps(_mm_cmple_ps(_mm_min_ps(zA, zB), vzmin)) != 0) return -1;
            const __m128 izA = _mm_div_ps(vffoc, zA);
            const __m128 izB = _mm_div_ps(vffoc, zB);
            const __m128 sxA = _mm_add_ps(vfhw, _mm_mul_ps(_mm_add_ps(xyr, _mm_mul_ps(vz0, vfrz)), izA));
            const __m128 sxB = _mm_add_ps(vfhw, _mm_mul_ps(_mm_add_ps(xyr, _mm_mul_ps(vz1, vfrz)), izB));
            const __m128 syA = _mm_sub_ps(vfhh, _mm_mul_ps(_mm_add_ps(xyu, _mm_mul_ps(vz0, vfuz)), izA));
            const __m128 syB = _mm_sub_ps(vfhh, _mm_mul_ps(_mm_add_ps(xyu, _mm_mul_ps(vz1, vfuz)), izB));
            __m128 mnX = _mm_min_ps(sxA, sxB);
            __m128 mxX = _mm_max_ps(sxA, sxB);
            __m128 mnY = _mm_min_ps(syA, syB);
            __m128 mxY = _mm_max_ps(syA, syB);
            mnX = _mm_min_ps(mnX, _mm_shuffle_ps(mnX, mnX, _MM_SHUFFLE(1, 0, 3, 2)));
            mnX = _mm_min_ss(mnX, _mm_shuffle_ps(mnX, mnX, _MM_SHUFFLE(0, 0, 0, 1)));
            mxX = _mm_max_ps(mxX, _mm_shuffle_ps(mxX, mxX, _MM_SHUFFLE(1, 0, 3, 2)));
            mxX = _mm_max_ss(mxX, _mm_shuffle_ps(mxX, mxX, _MM_SHUFFLE(0, 0, 0, 1)));
            mnY = _mm_min_ps(mnY, _mm_shuffle_ps(mnY, mnY, _MM_SHUFFLE(1, 0, 3, 2)));
            mnY = _mm_min_ss(mnY, _mm_shuffle_ps(mnY, mnY, _MM_SHUFFLE(0, 0, 0, 1)));
            mxY = _mm_max_ps(mxY, _mm_shuffle_ps(mxY, mxY, _MM_SHUFFLE(1, 0, 3, 2)));
            mxY = _mm_max_ss(mxY, _mm_shuffle_ps(mxY, mxY, _MM_SHUFFLE(0, 0, 0, 1)));
            min_sx = _mm_cvtss_f32(mnX);
            max_sx = _mm_cvtss_f32(mxX);
            min_sy = _mm_cvtss_f32(mnY);
            max_sy = _mm_cvtss_f32(mxY);
#else
            const float xs[2] = {b.min_x - fex, b.max_x - fex};
            const float ys[2] = {b.min_y - fey, b.max_y - fey};
            const float zs[2] = {b.min_z - fez, b.max_z - fez};
            min_sx = 1e30f; max_sx = -1e30f; min_sy = 1e30f; max_sy = -1e30f;
            for (int ix = 0; ix < 2; ++ix) {
                const float dxf = xs[ix] * ffx, dxr = xs[ix] * frx, dxu = xs[ix] * fux;
                for (int iy = 0; iy < 2; ++iy) {
                    const float xyf = dxf + ys[iy] * ffy, xyr = dxr + ys[iy] * fry, xyu = dxu + ys[iy] * fuy;
                    for (int iz = 0; iz < 2; ++iz) {
                        const float z = xyf + zs[iz] * ffz;
                        if (!(z > 2e-3f)) return -1;
                        const float izf = ffoc / z;
                        const float sx = fhw + (xyr + zs[iz] * frz) * izf;
                        const float sy = fhh - (xyu + zs[iz] * fuz) * izf;
                        if (sx < min_sx) min_sx = sx;
                        if (sx > max_sx) max_sx = sx;
                        if (sy < min_sy) min_sy = sy;
                        if (sy > max_sy) max_sy = sy;
                    }
                }
            }
#endif
            if (!(max_sx >= 0.49f && min_sx <= static_cast<float>(w) - 0.49f &&
                  max_sy >= 0.49f && min_sy <= static_cast<float>(h) - 0.49f)) {
                return 0;
            }
            const float fx0 = min_sx - 0.51f;
            int32_t cx0 = 0;
            if (fx0 > 0.0f) {
                const int32_t xi = static_cast<int32_t>(fx0);
                cx0 = xi + (static_cast<float>(xi) < fx0 ? 1 : 0);
            }
            const float fx1 = max_sx - 0.49f;
            const int32_t cx1 = (fx1 >= static_cast<float>(w - 1)) ? w : (static_cast<int32_t>(fx1) + 1);
            const float fy0 = min_sy - 0.51f;
            int32_t cy0 = 0;
            if (fy0 > 0.0f) {
                const int32_t yi = static_cast<int32_t>(fy0);
                cy0 = yi + (static_cast<float>(yi) < fy0 ? 1 : 0);
            }
            const float fy1 = max_sy - 0.49f;
            const int32_t cy1 = (fy1 >= static_cast<float>(h - 1)) ? h : (static_cast<int32_t>(fy1) + 1);
            if (cx0 >= cx1 || cy0 >= cy1) return 0;
            ox0 = cx0; oy0 = cy0; ox1 = cx1; oy1 = cy1;
            return 1;
        };

        auto ensure_proj = [&](int32_t v) -> const VtxProj& {
            VtxProj& vp_out = vproj[v];
            if (vp_out.stamp == cur_stamp) return vp_out;
            vp_out.stamp = cur_stamp;
            const float* vp = uniq_pos + static_cast<size_t>(v) * 3u;
            const double dx = static_cast<double>(vp[0]) - ex;
            const double dy = static_cast<double>(vp[1]) - ey;
            const double dz = static_cast<double>(vp[2]) - ez;
            const double z = (dx * fx + dy * fy) + dz * fz;
            if (!(z > 1e-3)) {
                vp_out.ok = 0;
                return vp_out;
            }
            vp_out.ok = 1;
#if DSFF_HAS_SSE2
            const __m128d p = _mm_div_pd(
                _mm_mul_pd(vfoc, _mm_set_pd((dx * ux + dy * uy) + dz * uz, (dx * rx + dy * ry) + dz * rz)),
                _mm_set1_pd(z)
            );
            vp_out.x = hw + _mm_cvtsd_f64(p);
            vp_out.y = hh - _mm_cvtsd_f64(_mm_unpackhi_pd(p, p));
#else
            vp_out.x = hw + focal * ((dx * rx + dy * ry) + dz * rz) / z;
            vp_out.y = hh - focal * ((dx * ux + dy * uy) + dz * uz) / z;
#endif
            return vp_out;
        };

        auto raster_tri_f64 = [&](int32_t i0, int32_t i1, int32_t i2) {
            const VtxProj& p0 = ensure_proj(i0);
            if (!p0.ok) return;
            const VtxProj& p1 = ensure_proj(i1);
            if (!p1.ok) return;
            const VtxProj& p2 = ensure_proj(i2);
            if (!p2.ok) return;
            const double ax = p0.x, ay = p0.y;
            const double bx = p1.x, by = p1.y;
            const double cx = p2.x, cy = p2.y;

            const double min_x = std::min(std::min(ax, bx), cx);
            const double max_x = std::max(std::max(ax, bx), cx);
            if (!(max_x >= 0.5 && min_x <= wd - 0.5)) return;
            const double min_y = std::min(std::min(ay, by), cy);
            const double max_y = std::max(std::max(ay, by), cy);
            if (!(max_y >= 0.5 && min_y <= hd - 0.5)) return;

            const double ux0 = min_x - 0.5;
            int64_t x0 = 0;
            if (ux0 > 0.0) {
                const int64_t xi = static_cast<int64_t>(ux0);
                x0 = xi + (static_cast<double>(xi) < ux0 ? 1 : 0);
            }
            const double vx1 = max_x - 0.5;
            const int64_t x1 = (vx1 >= wd - 1.0) ? static_cast<int64_t>(w) : (static_cast<int64_t>(vx1) + 1);
            if (!(x0 < x1)) return;

            const double uy0 = min_y - 0.5;
            int64_t y0 = 0;
            if (uy0 > 0.0) {
                const int64_t yi = static_cast<int64_t>(uy0);
                y0 = yi + (static_cast<double>(yi) < uy0 ? 1 : 0);
            }
            const double vy1 = max_y - 0.5;
            const int64_t y1 = (vy1 >= hd - 1.0) ? static_cast<int64_t>(h) : (static_cast<int64_t>(vy1) + 1);
            if (!(y0 < y1)) return;

            if (x1 == x0 + 1 && y1 == y0 + 1) {
                if ((row_bits[y0 * rwords + (x0 >> 6)] >> (x0 & 63)) & 1ULL) return;
            } else if (all_bits_set_rect(row_bits, rwords, x0, x1, y0, y1)) {
                return;
            }

            const double area = (bx - ax) * (cy - ay) - (by - ay) * (cx - ax);
            if (!(std::fabs(area) > 1e-12)) return;
            const bool pos_area = area > 0.0;
            const double area_lim_hi = area * (1.0 + 1e-12);
            const double area_lim_lo = area * (1.0 - 1e-12);
            for (int64_t y = y0; y < y1; ++y) {
                uint64_t* rb = row_bits + y * rwords;
                if (all_bits_set_span(rb, x0, x1)) continue;
                const double yc = static_cast<double>(y) + 0.5;
                const double cy_yc = cy - yc;
                const double by_yc = by - yc;
                const double ay_yc = ay - yc;
                for (int64_t x = x0; x < x1; ++x) {
                    const uint64_t bit = 1ULL << (x & 63);
                    uint64_t& word = rb[x >> 6];
                    if (word & bit) continue;
                    const double xc = static_cast<double>(x) + 0.5;
                    const double e0 = (bx - xc) * cy_yc - by_yc * (cx - xc);
                    if (pos_area ? !(e0 >= 0.0) : !(e0 <= 0.0)) continue;
                    const double e1 = (cx - xc) * ay_yc - cy_yc * (ax - xc);
                    if (pos_area ? !(e1 >= 0.0) : !(e1 <= 0.0)) continue;
                    const double esum = e0 + e1;
                    if (pos_area ? (esum > area_lim_hi) : (esum < area_lim_hi)) continue;
                    if (pos_area ? (esum < area_lim_lo && e0 > 0.0 && e1 > 0.0)
                                 : (esum > area_lim_lo && e0 < 0.0 && e1 < 0.0)) {
                        word |= bit;
                        continue;
                    }
                    const double l0 = e0 / area;
                    if (!(l0 >= 0.0)) continue;
                    const double l1 = e1 / area;
                    if (!(l1 >= 0.0)) continue;
                    if (((1.0 - l0) - l1) >= 0.0) word |= bit;
                }
            }
        };

        auto raster_tri = [&](int32_t i0, int32_t i1, int32_t i2) {
            if ((vpok[i0] & vpok[i1] & vpok[i2]) == 0u) {
                raster_tri_f64(i0, i1, i2);
                return;
            }
            const float fax = vpx[i0], fbx = vpx[i1], fcx = vpx[i2];
            const float fmnx = (fax < fbx) ? ((fax < fcx) ? fax : fcx) : ((fbx < fcx) ? fbx : fcx);
            const float fmxx = (fax > fbx) ? ((fax > fcx) ? fax : fcx) : ((fbx > fcx) ? fbx : fcx);
            if (!(fmxx >= 0.46f && fmnx <= fwd_w - 0.46f)) return;
            const float fay = vpy[i0], fby = vpy[i1], fcy = vpy[i2];
            const float fmny = (fay < fby) ? ((fay < fcy) ? fay : fcy) : ((fby < fcy) ? fby : fcy);
            const float fmxy = (fay > fby) ? ((fay > fcy) ? fay : fcy) : ((fby > fcy) ? fby : fcy);
            if (!(fmxy >= 0.46f && fmny <= fwd_h - 0.46f)) return;

            const float fu0 = fmnx - 0.54f;
            int32_t fx0 = 0;
            if (fu0 > 0.0f) {
                const int32_t xi = static_cast<int32_t>(fu0);
                fx0 = xi + (static_cast<float>(xi) < fu0 ? 1 : 0);
            }
            const float fv1 = fmxx - 0.46f;
            const int32_t fx1 = (fv1 >= fwd_w - 1.0f) ? w : (static_cast<int32_t>(fv1) + 1);
            if (!(fx0 < fx1)) return;
            const float fy_u0 = fmny - 0.54f;
            int32_t fy0 = 0;
            if (fy_u0 > 0.0f) {
                const int32_t yi = static_cast<int32_t>(fy_u0);
                fy0 = yi + (static_cast<float>(yi) < fy_u0 ? 1 : 0);
            }
            const float fy_v1 = fmxy - 0.46f;
            const int32_t fy1 = (fy_v1 >= fwd_h - 1.0f) ? h : (static_cast<int32_t>(fy_v1) + 1);
            if (!(fy0 < fy1)) return;

            if (fx1 == fx0 + 1 && fy1 == fy0 + 1) {
                if ((row_bits[fy0 * rwords + (fx0 >> 6)] >> (fx0 & 63)) & 1ULL) return;
            } else if (all_bits_set_rect(row_bits, rwords, fx0, fx1, fy0, fy1)) {
                return;
            }

            // Conservative float32 edge test with certified error band: when z > 1.0, float32
            // screen coords match float64 within < 0.001 px, so eps_px = 0.004 px (4x margin)
            // bounds |fe - e_f64| <= 0.008 * bb_sum + 0.002. Decides >99.5% of pixels in float32
            // without touching double-precision vproj; falls back to exact float64 only on the
            // sub-0.01px ambiguous ribbon or near-degenerate triangles.
            const float farea = (fbx - fax) * (fcy - fay) - (fby - fay) * (fcx - fax);
            const float bb_sum = (fmxx - fmnx) + (fmxy - fmny);
            const float edge_tol = 0.008f * bb_sum + 0.002f;
            if (!(std::fabs(farea) > 1e-4f)) {
                raster_tri_f64(i0, i1, i2);
                return;
            }
            const float fsgn = (farea > 0.0f) ? 1.0f : -1.0f;
            const float sfa0 = fsgn * (fby - fcy);
            const float sfa1 = fsgn * (fcy - fay);
            const float sfa2 = fsgn * (fay - fby);
            const float sfb0 = fsgn * (fcx - fbx);
            const float sfb1 = fsgn * (fax - fcx);
            const float sfb2 = fsgn * (fbx - fax);
            const float sfc0 = fsgn * (fbx * fcy - fby * fcx);
            const float sfc1 = fsgn * (fcx * fay - fcy * fax);
            const float sfc2 = fsgn * (fax * fby - fay * fbx);

            // Fast 1x1 pixel case (most small triangles on the car).
            if (fx1 == fx0 + 1 && fy1 == fy0 + 1) {
                const float xc = static_cast<float>(fx0) + 0.5f;
                const float yc = static_cast<float>(fy0) + 0.5f;
                const float e0 = sfa0 * xc + sfb0 * yc + sfc0;
                if (e0 < -edge_tol) return;
                const float e1 = sfa1 * xc + sfb1 * yc + sfc1;
                if (e1 < -edge_tol) return;
                const float e2 = sfa2 * xc + sfb2 * yc + sfc2;
                if (e2 < -edge_tol) return;
                if (e0 > edge_tol && e1 > edge_tol && e2 > edge_tol) {
                    row_bits[fy0 * rwords + (fx0 >> 6)] |= 1ULL << (fx0 & 63);
                    return;
                }
                raster_tri_f64(i0, i1, i2);
                return;
            }

            // General float32 scanline + certified interior span fill + lazy exact float64 only on
            // the razor-thin ambiguous edge pixels (|e| <= edge_tol).
            bool f64_ready = false;
            double ax = 0.0, ay = 0.0, bx = 0.0, by = 0.0, cx = 0.0, cy = 0.0;
            double area = 0.0, area_lim_hi = 0.0, area_lim_lo = 0.0;
            bool pos_area = true, f64_ok = true;
            auto test_f64_px = [&](uint64_t* rb, int32_t x, int32_t y) {
                if (!f64_ready) {
                    f64_ready = true;
                    const VtxProj& p0 = ensure_proj(i0);
                    const VtxProj& p1 = ensure_proj(i1);
                    const VtxProj& p2 = ensure_proj(i2);
                    if (!p0.ok || !p1.ok || !p2.ok) { f64_ok = false; return; }
                    ax = p0.x; ay = p0.y; bx = p1.x; by = p1.y; cx = p2.x; cy = p2.y;
                    area = (bx - ax) * (cy - ay) - (by - ay) * (cx - ax);
                    if (!(std::fabs(area) > 1e-12)) { f64_ok = false; return; }
                    pos_area = area > 0.0;
                    area_lim_hi = area * (1.0 + 1e-12);
                    area_lim_lo = area * (1.0 - 1e-12);
                }
                if (!f64_ok) return;
                const uint64_t bit = 1ULL << (x & 63);
                uint64_t& word = rb[x >> 6];
                if (word & bit) return;
                const double xc = static_cast<double>(x) + 0.5;
                const double yc = static_cast<double>(y) + 0.5;
                const double cy_yc = cy - yc, by_yc = by - yc, ay_yc = ay - yc;
                const double e0 = (bx - xc) * cy_yc - by_yc * (cx - xc);
                if (pos_area ? !(e0 >= 0.0) : !(e0 <= 0.0)) return;
                const double e1 = (cx - xc) * ay_yc - cy_yc * (ax - xc);
                if (pos_area ? !(e1 >= 0.0) : !(e1 <= 0.0)) return;
                const double esum = e0 + e1;
                if (pos_area ? (esum > area_lim_hi) : (esum < area_lim_hi)) return;
                if (pos_area ? (esum < area_lim_lo && e0 > 0.0 && e1 > 0.0)
                             : (esum > area_lim_lo && e0 < 0.0 && e1 < 0.0)) {
                    word |= bit;
                    return;
                }
                const double l0 = e0 / area;
                if (!(l0 >= 0.0)) return;
                const double l1 = e1 / area;
                if (!(l1 >= 0.0)) return;
                if (((1.0 - l0) - l1) >= 0.0) word |= bit;
            };

            if (fx1 - fx0 < 4) {
                const float x0_c = static_cast<float>(fx0) + 0.5f;
                const float y0_c = static_cast<float>(fy0) + 0.5f;
                float row_e0 = sfa0 * x0_c + sfb0 * y0_c + sfc0;
                float row_e1 = sfa1 * x0_c + sfb1 * y0_c + sfc1;
                float row_e2 = sfa2 * x0_c + sfb2 * y0_c + sfc2;
                for (int32_t y = fy0; y < fy1; ++y, row_e0 += sfb0, row_e1 += sfb1, row_e2 += sfb2) {
                    uint64_t* rb = row_bits + y * rwords;
                    if (all_bits_set_span(rb, fx0, fx1)) continue;
                    float e0 = row_e0, e1 = row_e1, e2 = row_e2;
                    for (int32_t x = fx0; x < fx1; ++x, e0 += sfa0, e1 += sfa1, e2 += sfa2) {
                        if ((rb[x >> 6] >> (x & 63)) & 1ULL) continue;
                        if (e0 < -edge_tol || e1 < -edge_tol || e2 < -edge_tol) continue;
                        if (e0 > edge_tol && e1 > edge_tol && e2 > edge_tol) {
                            rb[x >> 6] |= 1ULL << (x & 63);
                        } else {
                            test_f64_px(rb, x, y);
                        }
                    }
                }
                return;
            }

            const float inv_s0 = (std::fabs(sfa0) > 1e-6f) ? (1.0f / sfa0) : 0.0f;
            const float inv_s1 = (std::fabs(sfa1) > 1e-6f) ? (1.0f / sfa1) : 0.0f;
            const float inv_s2 = (std::fabs(sfa2) > 1e-6f) ? (1.0f / sfa2) : 0.0f;
            for (int32_t y = fy0; y < fy1; ++y) {
                uint64_t* rb = row_bits + y * rwords;
                if (all_bits_set_span(rb, fx0, fx1)) continue;
                int32_t xl = fx0, xh = fx1;
                int32_t in_lo = 0, in_hi = 0;
                const float yc = static_cast<float>(y) + 0.5f;
                const float c0 = sfb0 * yc + sfc0;
                const float c1 = sfb1 * yc + sfc1;
                const float c2 = sfb2 * yc + sfc2;
                float f_lo = static_cast<float>(fx0);
                float f_hi = static_cast<float>(fx1);
                float i_lo = f_lo;
                float i_hi = f_hi;
                auto clip_edge = [&](float sa, float inv_sa, float c) -> bool {
                    if (inv_sa != 0.0f) {
                        const float cut_out = (-edge_tol - c) * inv_sa - 0.5f;
                        const float cut_in = (edge_tol - c) * inv_sa - 0.5f;
                        if (sa > 0.0f) {
                            if (cut_out > f_lo) f_lo = cut_out;
                            if (cut_in > i_lo) i_lo = cut_in;
                        } else {
                            if (cut_out < f_hi) f_hi = cut_out;
                            if (cut_in < i_hi) i_hi = cut_in;
                        }
                    } else {
                        if (c < -edge_tol) return false;
                        if (c <= edge_tol) i_lo = i_hi;
                    }
                    return true;
                };
                if (!clip_edge(sfa0, inv_s0, c0) || !clip_edge(sfa1, inv_s1, c1) || !clip_edge(sfa2, inv_s2, c2)) {
                    continue;
                }
                if (!(f_lo <= f_hi)) continue;
                xl = (f_lo > 0.0f) ? static_cast<int32_t>(f_lo) : 0;
                {
                    const int32_t fi = static_cast<int32_t>(f_hi);
                    xh = fi + (static_cast<float>(fi) < f_hi ? 2 : 1);
                }
                if (xl < fx0) xl = fx0;
                if (xh > fx1) xh = fx1;
                if (xl >= xh) continue;
                if (all_bits_set_span(rb, xl, xh)) continue;
                if (i_lo + 1.0f < i_hi) {
                    const int32_t li = (i_lo > 0.0f) ? static_cast<int32_t>(i_lo) : 0;
                    in_lo = li + (static_cast<float>(li) < i_lo ? 1 : 0);
                    in_hi = (i_hi > 0.0f) ? (static_cast<int32_t>(i_hi) + 1) : 0;
                    if (in_lo < xl) in_lo = xl;
                    if (in_hi > xh) in_hi = xh;
                    if (in_lo < in_hi) {
                        const float xa = static_cast<float>(in_lo) + 0.5f;
                        const float xb = static_cast<float>(in_hi - 1) + 0.5f;
                        if (sfa0 * xa + c0 > edge_tol && sfa1 * xa + c1 > edge_tol && sfa2 * xa + c2 > edge_tol &&
                            sfa0 * xb + c0 > edge_tol && sfa1 * xb + c1 > edge_tol && sfa2 * xb + c2 > edge_tol) {
                            set_span_bits(rb, in_lo, in_hi);
                        } else {
                            in_lo = in_hi = xl;
                        }
                    } else {
                        in_lo = in_hi = xl;
                    }
                } else {
                    in_lo = in_hi = xl;
                }
                for (int32_t x = xl; x < in_lo; ++x) {
                    if ((rb[x >> 6] >> (x & 63)) & 1ULL) continue;
                    const float xc = static_cast<float>(x) + 0.5f;
                    const float e0 = sfa0 * xc + c0;
                    if (e0 < -edge_tol) continue;
                    const float e1 = sfa1 * xc + c1;
                    if (e1 < -edge_tol) continue;
                    const float e2 = sfa2 * xc + c2;
                    if (e2 < -edge_tol) continue;
                    if (e0 > edge_tol && e1 > edge_tol && e2 > edge_tol) {
                        rb[x >> 6] |= 1ULL << (x & 63);
                    } else {
                        test_f64_px(rb, x, y);
                    }
                }
                for (int32_t x = in_hi; x < xh; ++x) {
                    if ((rb[x >> 6] >> (x & 63)) & 1ULL) continue;
                    const float xc = static_cast<float>(x) + 0.5f;
                    const float e0 = sfa0 * xc + c0;
                    if (e0 < -edge_tol) continue;
                    const float e1 = sfa1 * xc + c1;
                    if (e1 < -edge_tol) continue;
                    const float e2 = sfa2 * xc + c2;
                    if (e2 < -edge_tol) continue;
                    if (e0 > edge_tol && e1 > edge_tol && e2 > edge_tol) {
                        rb[x >> 6] |= 1ULL << (x & 63);
                    } else {
                        test_f64_px(rb, x, y);
                    }
                }
            }
        };

        // Pass 1: extreme-vertex + largest seed triangles establish exact bbox & core mask.
        for (int32_t t = 0; t < seed_n; ++t) {
            raster_tri(sort_tris[t].i0, sort_tris[t].i1, sort_tris[t].i2);
        }

        if (n_supers == 0) return 0;

        const bool try_bound = (prune.mode == 1 && prune.thresh > 0.0 && prune.n_cands > 0);
        int32_t bx0 = 0, by0 = 0, bx1 = 0, by1 = 0;
        bool has_s = try_bound ? find_cov_bbox_bits(row_bits, h, w, rwords, bx0, by0, bx1, by1) : false;
        bool can_bound = try_bound && has_s;
        int32_t n_pending = 0;

        // Pass 2: 2-level Morton BVH traversal.
        PendingLeaf super_pend[256];
        int32_t n_super_pend = 0;
        const bool defer_supers = can_bound && n_supers <= 256;

        for (int32_t si = 0; si < n_supers; ++si) {
            const BvhBox& sp = supers[si];
            int32_t sx0, sy0, sx1, sy1;
            const int st = proj_box(sp, sx0, sy0, sx1, sy1);
            if (st == 0) continue;
            if (st == 1 && all_bits_set_rect(row_bits, rwords, sx0, sx1, sy0, sy1)) continue;
            if (defer_supers && can_bound && st == 1 && sx0 >= bx0 && sx1 <= bx1 && sy0 >= by0 && sy1 <= by1) {
                super_pend[n_super_pend++] = {si, sx0, sy0, sx1, sy1};
                continue;
            }
            const int32_t lend = sp.start + sp.count;
            for (int32_t li = sp.start; li < lend; ++li) {
                const BvhBox& lf = leaves[li];
                int32_t lx0, ly0, lx1, ly1;
                const int lt = proj_box(lf, lx0, ly0, lx1, ly1);
                if (lt == 0) continue;
                if (lt == 1 && all_bits_set_rect(row_bits, rwords, lx0, lx1, ly0, ly1)) continue;
                if (!can_bound || lt != 1) {
                    const int32_t tend = lf.start + lf.count;
                    for (int32_t t = lf.start; t < tend; ++t) {
                        raster_tri(sort_tris[t].i0, sort_tris[t].i1, sort_tris[t].i2);
                    }
                    if (can_bound && lt != 1) can_bound = false;
                } else if (lx0 < bx0 || lx1 > bx1 || ly0 < by0 || ly1 > by1) {
                    const int32_t tend = lf.start + lf.count;
                    bool expanded = false;
                    int32_t in_x0 = w, in_y0 = h, in_x1 = 0, in_y1 = 0;
                    for (int32_t t = lf.start; t < tend; ++t) {
                        const int32_t i0 = sort_tris[t].i0, i1 = sort_tris[t].i1, i2 = sort_tris[t].i2;
                        if ((vpok[i0] & vpok[i1] & vpok[i2]) == 0u) {
                            raster_tri(i0, i1, i2);
                            expanded = true;
                            continue;
                        }
                        const float fax = vpx[i0], fbx = vpx[i1], fcx = vpx[i2];
                        const float fmnx = (fax < fbx) ? ((fax < fcx) ? fax : fcx) : ((fbx < fcx) ? fbx : fcx);
                        const float fmxx = (fax > fbx) ? ((fax > fcx) ? fax : fcx) : ((fbx > fcx) ? fbx : fcx);
                        if (!(fmxx >= 0.48f && fmnx <= fwd_w - 0.48f)) continue;
                        const float fay = vpy[i0], fby = vpy[i1], fcy = vpy[i2];
                        const float fmny = (fay < fby) ? ((fay < fcy) ? fay : fcy) : ((fby < fcy) ? fby : fcy);
                        const float fmxy = (fay > fby) ? ((fay > fcy) ? fay : fcy) : ((fby > fcy) ? fby : fcy);
                        if (!(fmxy >= 0.48f && fmny <= fwd_h - 0.48f)) continue;
                        const float fu0 = fmnx - 0.52f;
                        int32_t fx0 = 0;
                        if (fu0 > 0.0f) {
                            const int32_t xi = static_cast<int32_t>(fu0);
                            fx0 = xi + (static_cast<float>(xi) < fu0 ? 1 : 0);
                        }
                        const float fv1 = fmxx - 0.48f;
                        const int32_t fx1 = (fv1 >= fwd_w - 1.0f) ? w : (static_cast<int32_t>(fv1) + 1);
                        if (!(fx0 < fx1)) continue;
                        const float fy_u0 = fmny - 0.52f;
                        int32_t fy0 = 0;
                        if (fy_u0 > 0.0f) {
                            const int32_t yi = static_cast<int32_t>(fy_u0);
                            fy0 = yi + (static_cast<float>(yi) < fy_u0 ? 1 : 0);
                        }
                        const float fy_v1 = fmxy - 0.48f;
                        const int32_t fy1 = (fy_v1 >= fwd_h - 1.0f) ? h : (static_cast<int32_t>(fy_v1) + 1);
                        if (!(fy0 < fy1)) continue;
                        if (all_bits_set_rect(row_bits, rwords, fx0, fx1, fy0, fy1)) continue;
                        if (fx0 < bx0 || fx1 > bx1 || fy0 < by0 || fy1 > by1) {
                            raster_tri(i0, i1, i2);
                            expanded = true;
                        } else {
                            if (fx0 < in_x0) in_x0 = fx0;
                            if (fx1 > in_x1) in_x1 = fx1;
                            if (fy0 < in_y0) in_y0 = fy0;
                            if (fy1 > in_y1) in_y1 = fy1;
                        }
                    }
                    if (expanded) {
                        has_s = find_cov_bbox_bits(row_bits, h, w, rwords, bx0, by0, bx1, by1);
                        if (!has_s) can_bound = false;
                    }
                    if (in_x0 < in_x1 && in_y0 < in_y1) {
                        pending[n_pending++] = {li, in_x0, in_y0, in_x1, in_y1};
                    }
                } else {
                    pending[n_pending++] = {li, lx0, ly0, lx1, ly1};
                }
            }
        }

        // Single super-cluster + rim-leaf S <= A <= P exact upper-bound check.
        if (can_bound && has_s && (n_super_pend > 0 || n_pending > 0)) {
            std::memcpy(p_bits, row_bits, static_cast<size_t>(h) * static_cast<size_t>(rwords) * sizeof(uint64_t));
            for (int32_t pi = 0; pi < n_pending; ++pi) {
                const PendingLeaf& pl = pending[pi];
                for (int32_t y = pl.y0; y < pl.y1; ++y) set_span_bits(p_bits + y * rwords, pl.x0, pl.x1);
            }
            for (int32_t pi = 0; pi < n_super_pend; ++pi) {
                const PendingLeaf& pl = super_pend[pi];
                for (int32_t y = pl.y0; y < pl.y1; ++y) set_span_bits(p_bits + y * rwords, pl.x0, pl.x1);
            }
            BoundScorer bs(
                row_bits, p_bits, rwords, bx0, by0, bx1 - bx0, by1 - by0, &obs,
                scorer_arena, scorer_arena ? SCORER_ARENA_WORDS : 0u
            );
            double max_ub = -1.0;
            for (int32_t g = 0; g < prune.n_cands; ++g) {
                const double ub = bs.upper_bound(
                    prune.cands[g][0], prune.cands[g][1], prune.cands[g][2], prune.thresh
                );
                if (bs.oom) { bs.destroy(); return -1; }
                if (ub > max_ub) max_ub = ub;
                if (max_ub >= prune.thresh - 1e-12) break;
            }
            bs.destroy();
            if (max_ub < prune.thresh - 1e-12) return 1;
        }

        // Finish unpruned super-clusters and pending leaves.
        for (int32_t pi = 0; pi < n_super_pend; ++pi) {
            const PendingLeaf& spl = super_pend[pi];
            if (all_bits_set_rect(row_bits, rwords, spl.x0, spl.x1, spl.y0, spl.y1)) continue;
            const BvhBox& sp = supers[spl.idx];
            const int32_t lend = sp.start + sp.count;
            for (int32_t li = sp.start; li < lend; ++li) {
                const BvhBox& lf = leaves[li];
                int32_t lx0, ly0, lx1, ly1;
                const int lt = proj_box(lf, lx0, ly0, lx1, ly1);
                if (lt == 0) continue;
                if (lt == 1 && all_bits_set_rect(row_bits, rwords, lx0, lx1, ly0, ly1)) continue;
                const int32_t tend = lf.start + lf.count;
                for (int32_t t = lf.start; t < tend; ++t) {
                    raster_tri(sort_tris[t].i0, sort_tris[t].i1, sort_tris[t].i2);
                }
            }
        }
        for (int32_t pi = 0; pi < n_pending; ++pi) {
            const PendingLeaf& pl = pending[pi];
            if (all_bits_set_rect(row_bits, rwords, pl.x0, pl.x1, pl.y0, pl.y1)) continue;
            const BvhBox& lf = leaves[pl.idx];
            const int32_t tend = lf.start + lf.count;
            for (int32_t t = lf.start; t < tend; ++t) {
                raster_tri(sort_tris[t].i0, sort_tris[t].i1, sort_tris[t].i2);
            }
        }
        return 0;
    };

    auto render_cov_260 = [&](double yaw, double pitch, double dist, const PruneSpec& prune = PruneSpec{}) -> int32_t {
        if (pose_cache) {
            for (int32_t i = 0; i < POSE_CACHE_N; ++i) {
                if (pose_cache[i].valid &&
                    pose_cache[i].yaw == yaw &&
                    pose_cache[i].pitch == pitch &&
                    pose_cache[i].dist == dist) {
                    std::memcpy(row_bits, pose_cache[i].bits, 174u * 5u * sizeof(uint64_t));
                    return 0;
                }
            }
        }
        const int32_t rc = render_cov(yaw, pitch, dist, 260, 174, prune);
        if (rc != 0) return rc;
        if (pose_cache) {
            PoseCache260& slot = pose_cache[pose_cache_next];
            pose_cache_next = (pose_cache_next + 1) % POSE_CACHE_N;
            slot.yaw = yaw;
            slot.pitch = pitch;
            slot.dist = dist;
            slot.valid = true;
            std::memcpy(slot.bits, row_bits, 174u * 5u * sizeof(uint64_t));
        }
        return 0;
    };

    double best_s = -1.0;
    int32_t best_idx = 999;
    double best_yaw = 36.5, best_pitch = 13.0, best_dist = 1.3;
    int32_t best_tx1 = tx1_i, best_ty1 = ty1_i, best_ch = h_i;

    constexpr double YAWS[4] = {28.0, 33.0, 37.0, 41.0};
    constexpr double PITCHES[4] = {6.0, 11.0, 15.0, 20.0};
    constexpr double DISTS[3] = {1.0, 1.3, 1.7};

    // Visit coarse poses closest to median vanilla camera (37°, 11-15°, 1.3) first so
    // exact S <= A <= P pruning rejects most suboptimal poses immediately; break exact ties
    // by original ascending index (iy * 12 + ip * 3 + id) for bit-exact parity.
    int32_t coarse_order[48];
    for (int32_t i = 0; i < 48; ++i) coarse_order[i] = i;
    std::sort(coarse_order, coarse_order + 48, [](int32_t a, int32_t b) {
        auto dist_key = [](int32_t idx) {
            const int iy = idx / 12, ip = (idx / 3) % 4, id = idx % 3;
            const int dy = (iy - 2) * (iy - 2);
            const int dp = (2 * ip - 3) * (2 * ip - 3);
            const int dd = (id - 1) * (id - 1);
            return dy * 4 + dp + dd * 4;
        };
        const int ka = dist_key(a), kb = dist_key(b);
        return (ka != kb) ? (ka < kb) : (a < b);
    });

    const int32_t rw140 = (140 + 63) >> 6;
    for (int32_t oi = 0; oi < 48; ++oi) {
        const int32_t idx = coarse_order[oi];
        const int iy = idx / 12;
        const int ip = (idx / 3) % 4;
        const int id = idx % 3;
        PruneSpec cprune;
        if (best_s > 0.0 && n_grid > 0) {
            cprune.mode = 1;
            cprune.thresh = best_s;
            cprune.cands = grid_cands;
            cprune.n_cands = n_grid;
        }
        const int32_t rc = render_cov(YAWS[iy], PITCHES[ip], DISTS[id], 140, 94, cprune);
        if (rc < 0) {
            obs.destroy();
            cleanup_indexed();
            std::free(obs_car_valid);
            std::free(cov_buf);
            return -1;
        }
        if (rc > 0 || n_grid == 0) continue;
        int32_t bx0, by0, bx1, by1;
        double hit_s = -1.0;
        int32_t hit_tx = grid_cands[0][0], hit_ty = grid_cands[0][1], hit_h = grid_cands[0][2];
        if (!find_cov_bbox_bits(row_bits, 94, 140, rw140, bx0, by0, bx1, by1)) {
            hit_s = 0.0;
        } else {
            CovIoUScorer scorer(
                row_bits, rw140, bx0, by0, bx1 - bx0, by1 - by0, &obs,
                scorer_arena, scorer_arena ? SCORER_ARENA_WORDS : 0u
            );
            for (int g = 0; g < n_grid; ++g) {
                const double min_need = (hit_s > best_s) ? hit_s : best_s;
                const double s = scorer.score(grid_cands[g][0], grid_cands[g][1], grid_cands[g][2], min_need);
                if (scorer.oom) {
                    scorer.destroy();
                    obs.destroy();
                    cleanup_indexed();
                    std::free(obs_car_valid);
                    std::free(cov_buf);
                    return -1;
                }
                if (s > hit_s) {
                    hit_s = s;
                    hit_tx = grid_cands[g][0];
                    hit_ty = grid_cands[g][1];
                    hit_h = grid_cands[g][2];
                }
            }
            scorer.destroy();
        }
        if (hit_s > best_s || (hit_s == best_s && idx < best_idx)) {
            best_s = hit_s;
            best_idx = idx;
            best_yaw = YAWS[iy];
            best_pitch = PITCHES[ip];
            best_dist = DISTS[id];
            best_tx1 = hit_tx;
            best_ty1 = hit_ty;
            best_ch = hit_h;
        }
    }

    double cy = best_yaw, cp = best_pitch, cd = best_dist;
    int32_t tx1 = best_tx1, ty1 = best_ty1, ch = best_ch;
    const int32_t rw260 = (260 + 63) >> 6;
    render_cov_260(cy, cp, cd);
    if (refine_box_packed_bits(
            row_bits, 174, 260, rw260, &obs, tx1, ty1, ch, 4, 4, 8, tx1, ty1, ch, best_s,
            scorer_arena, scorer_arena ? SCORER_ARENA_WORDS : 0u
        ) != 0) {
        obs.destroy();
        cleanup_indexed();
        std::free(obs_car_valid);
        std::free(cov_buf);
        return -1;
    }

    struct Stage { double dyaw, dpitch, ddist; int32_t sxy, sh; };
    constexpr Stage STAGES[2] = {
        {2.0, 2.0, 0.14, 2, 2},
        {1.0, 1.0, 0.07, 1, 1},
    };
    for (int st = 0; st < 2; ++st) {
        const Stage& cfg = STAGES[st];
        for (int iter = 0; iter < 4; ++iter) {
            bool improved = false;
            double cands[6][3];
            int n_cands = 0;
            const double dy_list[2] = {-cfg.dyaw, cfg.dyaw};
            for (int k = 0; k < 2; ++k) {
                const double ny = cy + dy_list[k];
                if (ny >= 18.0 && ny <= 52.0) {
                    cands[n_cands][0] = ny; cands[n_cands][1] = cp; cands[n_cands][2] = cd; ++n_cands;
                }
            }
            const double dp_list[2] = {-cfg.dpitch, cfg.dpitch};
            for (int k = 0; k < 2; ++k) {
                const double np = cp + dp_list[k];
                if (np >= 2.0 && np <= 28.0) {
                    cands[n_cands][0] = cy; cands[n_cands][1] = np; cands[n_cands][2] = cd; ++n_cands;
                }
            }
            const double dm_list[2] = {1.0 - cfg.ddist, 1.0 + cfg.ddist};
            for (int k = 0; k < 2; ++k) {
                const double nd = cd * dm_list[k];
                if (nd >= 0.75 && nd <= 3.0) {
                    cands[n_cands][0] = cy; cands[n_cands][1] = cp; cands[n_cands][2] = nd; ++n_cands;
                }
            }
            for (int ci = 0; ci < n_cands; ++ci) {
                render_cov_260(cands[ci][0], cands[ci][1], cands[ci][2]);
                int32_t nx, ny, nh;
                double s;
                if (refine_box_packed_bits(
                        row_bits, 174, 260, rw260, &obs, tx1, ty1, ch, cfg.sxy, cfg.sh, 6, nx, ny, nh, s,
                        scorer_arena, scorer_arena ? SCORER_ARENA_WORDS : 0u
                    ) != 0) {
                    obs.destroy();
                    cleanup_indexed();
                    std::free(obs_car_valid);
                    std::free(cov_buf);
                    return -1;
                }
                if (s > best_s + 1e-5) {
                    best_s = s;
                    cy = cands[ci][0];
                    cp = cands[ci][1];
                    cd = cands[ci][2];
                    tx1 = nx;
                    ty1 = ny;
                    ch = nh;
                    improved = true;
                }
            }
            if (!improved) break;
        }
    }

    obs.destroy();

    // Final placement at 360x240 matching _place_coverage + _iou_on exactly.
    const int32_t rw360 = (360 + 63) >> 6;
    render_cov(cy, cp, cd, 360, 240);
    std::memset(placed_out, 0, npix);
    int32_t x0, y0, x1, y1;
    if (find_cov_bbox_bits(row_bits, 240, 360, rw360, x0, y0, x1, y1)) {
        const int32_t cw = x1 - x0;
        const int32_t ch_src = y1 - y0;
        int32_t w = static_cast<int32_t>(std::nearbyint(static_cast<double>(static_cast<int64_t>(cw) * ch) / static_cast<double>(ch_src)));
        if (w < 1) w = 1;
        const int32_t top = ty1 - ch;
        const int32_t left = tx1 - w;
        const int32_t sy0 = (0 > -top) ? 0 : -top;
        const int32_t sy1 = (ch < out_h - top) ? ch : (out_h - top);
        const int32_t sx0 = (0 > -left) ? 0 : -left;
        const int32_t sx1 = (w < out_w - left) ? w : (out_w - left);
        if (sy0 < sy1 && sx0 < sx1) {
            const double cw_d = static_cast<double>(cw);
            const double ch_d = static_cast<double>(ch_src);
            const double w_d = static_cast<double>(w);
            const double h_d = static_cast<double>(ch);
            for (int32_t sy = sy0; sy < sy1; ++sy) {
                int32_t src_y = static_cast<int32_t>((static_cast<double>(sy) + 0.5) * ch_d / h_d);
                if (src_y < 0) src_y = 0;
                else if (src_y >= ch_src) src_y = ch_src - 1;
                const uint64_t* brow = row_bits + static_cast<int64_t>(y0 + src_y) * rw360;
                uint8_t* prow = placed_out + static_cast<size_t>(top + sy) * static_cast<size_t>(out_w) + left;
                for (int32_t sx = sx0; sx < sx1; ++sx) {
                    int32_t src_x = static_cast<int32_t>((static_cast<double>(sx) + 0.5) * cw_d / w_d);
                    if (src_x < 0) src_x = 0;
                    else if (src_x >= cw) src_x = cw - 1;
                    const int32_t bx = x0 + src_x;
                    prow[sx] = static_cast<uint8_t>((brow[bx >> 6] >> (bx & 63)) & 1ULL);
                }
            }
        }
    }

    int64_t inter = 0, uni = 0;
    for (size_t i = 0; i < npix; ++i) {
        if (!obs_valid[i]) continue;
        const uint8_t a = placed_out[i];
        const uint8_t b = obs_car_valid[i];
        inter += (a & b);
        uni += (a | b);
    }
    *iou_out = static_cast<double>(inter) / static_cast<double>(uni > 1 ? uni : 1);

    cleanup_indexed();
    std::free(obs_car_valid);
    std::free(cov_buf);
    return 0;
}

// 9. Exact bit-for-bit replacement for convert/dsf_materials.py:_zbuffer_fragments.
DSFF_API int64_t dsff_zbuffer_fragments(
    const double* pos,
    const double* uvs,
    int64_t n_tris,
    double x0,
    double y0,
    int32_t width,
    int32_t height,
    int32_t cull_sign,
    double step_x,
    double step_y,
    int64_t** s_out,
    double** z_out,
    double** u_out,
    double** v_out
) {
    if (n_tris < 0 || width < 0 || height < 0 || !std::isfinite(x0) || !std::isfinite(y0) ||
        !std::isfinite(step_x) || step_x == 0.0 || !std::isfinite(step_y) || step_y == 0.0 ||
        !s_out || !z_out || !u_out || !v_out) {
        return -2;
    }
    if (n_tris == 0) {
        *s_out = nullptr;
        *z_out = nullptr;
        *u_out = nullptr;
        *v_out = nullptr;
        return 0;
    }
    if (!pos || !uvs) return -2;

    // Validate finiteness of projected X and Y first so NaN raises identically in Python.
    for (int64_t t = 0; t < n_tris; ++t) {
        const double* p = pos + t * 9;
        for (int c = 0; c < 3; ++c) {
            const double xc = (p[c * 3 + 0] - x0) / step_x;
            const double yc = (p[c * 3 + 1] - y0) / step_y;
            if (!std::isfinite(xc) || !std::isfinite(yc) || std::fabs(xc) > 1e15 || std::fabs(yc) > 1e15) {
                return -2;
            }
        }
    }

    PodBuf<int64_t> ss;
    PodBuf<double> zs;
    PodBuf<double> us;
    PodBuf<double> vs;
    const double neg_inf = -std::numeric_limits<double>::infinity();
    const int64_t W = static_cast<int64_t>(width);
    const int64_t H = static_cast<int64_t>(height);

    for (int64_t t = 0; t < n_tris; ++t) {
        const double* p = pos + t * 9;
        const double X0 = (p[0] - x0) / step_x, Y0 = (p[1] - y0) / step_y, Z0 = p[2];
        const double X1 = (p[3] - x0) / step_x, Y1 = (p[4] - y0) / step_y, Z1 = p[5];
        const double X2 = (p[6] - x0) / step_x, Y2 = (p[7] - y0) / step_y, Z2 = p[8];

        const double area = (X1 - X0) * (Y2 - Y0) - (Y1 - Y0) * (X2 - X0);
        bool facing = false;
        if (cull_sign > 0) facing = (area > 1e-9);
        else if (cull_sign < 0) facing = (area < -1e-9);
        else facing = !(std::fabs(area) < 1e-9);
        if (!facing) continue;

        const double min_x = std::min(std::min(X0, X1), X2);
        const double max_x = std::max(std::max(X0, X1), X2);
        const double min_y = std::min(std::min(Y0, Y1), Y2);
        const double max_y = std::max(std::max(Y0, Y1), Y2);

        const int64_t gx0 = static_cast<int64_t>(std::trunc(min_x));
        const int64_t gy0 = static_cast<int64_t>(std::trunc(min_y));
        const int64_t gx1 = static_cast<int64_t>(std::ceil(max_x)) + 1;
        const int64_t gy1 = static_cast<int64_t>(std::ceil(max_y)) + 1;
        if (!(gx1 > gx0 && gy1 > gy0)) continue;

        // static_cast<int64_t>(g + 0.5) lies in [0, W-1] iff g in [-1, W-1].
        const int64_t x_lo = gx0 > -1 ? gx0 : -1;
        const int64_t x_hi = gx1 < W ? gx1 : W;
        const int64_t y_lo = gy0 > -1 ? gy0 : -1;
        const int64_t y_hi = gy1 < H ? gy1 : H;
        if (!(x_lo < x_hi && y_lo < y_hi)) continue;

        const double sgn = (area < 0.0) ? 1.0 : -1.0;
        const double dx0 = sgn * (X2 - X1), dy0 = sgn * (Y2 - Y1);
        const double dx1 = sgn * (X0 - X2), dy1 = sgn * (Y0 - Y2);
        const double dx2 = sgn * (X1 - X0), dy2 = sgn * (Y1 - Y0);
        const bool tl0 = (dy0 > 0.0) || (dy0 == 0.0 && dx0 < 0.0);
        const bool tl1 = (dy1 > 0.0) || (dy1 == 0.0 && dx1 < 0.0);
        const bool tl2 = (dy2 > 0.0) || (dy2 == 0.0 && dx2 < 0.0);

        const double* u_tri = uvs + t * 6;
        const double U00 = u_tri[0], U01 = u_tri[1];
        const double U10 = u_tri[2], U11 = u_tri[3];
        const double U20 = u_tri[4], U21 = u_tri[5];

        for (int64_t gy_i = y_lo; gy_i < y_hi; ++gy_i) {
            const double gy = static_cast<double>(gy_i) + 0.5;
            const int64_t iy = static_cast<int64_t>(gy);
            const double Y2_gy = Y2 - gy;
            const double Y1_gy = Y1 - gy;
            const double Y0_gy = Y0 - gy;
            const int64_t row_off = iy * W;
            for (int64_t gx_i = x_lo; gx_i < x_hi; ++gx_i) {
                const double gx = static_cast<double>(gx_i) + 0.5;
                const double w0 = ((X1 - gx) * Y2_gy - Y1_gy * (X2 - gx)) / area;
                if (!((w0 > 0.0) || (w0 == 0.0 && tl0))) continue;
                const double w1 = ((X2 - gx) * Y0_gy - Y2_gy * (X0 - gx)) / area;
                if (!((w1 > 0.0) || (w1 == 0.0 && tl1))) continue;
                const double w2 = ((X0 - gx) * Y1_gy - Y0_gy * (X1 - gx)) / area;
                if (!((w2 > 0.0) || (w2 == 0.0 && tl2))) continue;
                const double z = (w0 * Z0 + w1 * Z1) + w2 * Z2;
                if (!(z > neg_inf)) continue;
                const int64_t ix = static_cast<int64_t>(gx);
                const double uu = (w0 * U00 + w1 * U10) + w2 * U20;
                const double vv = (w0 * U01 + w1 * U11) + w2 * U21;
                if (!ss.push(row_off + ix) || !zs.push(z) || !us.push(uu) || !vs.push(vv)) {
                    ss.destroy();
                    zs.destroy();
                    us.destroy();
                    vs.destroy();
                    return -1;
                }
            }
        }
    }

    const int64_t total = ss.len;
    *s_out = ss.release();
    *z_out = zs.release();
    *u_out = us.release();
    *v_out = vs.release();
    return total;
}

// 10. Exact studio material shader replacing car_render._shade_studio + _environment + _studio_base.
// mat_mode: 0 = standard, 1 = paint/metallic, 2 = packed (non-paint, non-chrome),
//           3 = chrome (unpacked), 4 = chrome (packed with tex.g chrome_mask).
DSFF_API int32_t dsff_car_render_shade_studio(
    const double* nn,
    const double* uv,
    const float* occ_1d,
    const double* rr,
    const double* ao_1d,
    int64_t n,
    const double* light,
    double sh_diffuse,
    double sh_f0,
    double sh_reflect,
    double sh_gloss,
    double sh_highlight,
    double sh_power,
    double lt_env,
    double lt_ambient,
    double lt_key,
    double lt_spec,
    double lt_ground,
    int32_t ao_direct,
    int32_t mat_mode,
    const float* base_col,
    int32_t has_paint,
    const float* paint_c2,
    const float* paint_c3,
    double paint_power,
    double paint_bias,
    const uint8_t* tex_u8,
    int32_t th,
    int32_t tw,
    const float* u8_srgb_lin,
    const float* u8_f32,
    float* out_rgb,
    float* out_f
) {
    if (n < 0 || !light || !base_col) return -2;
    if (n == 0) return 0;
    if (!nn || !rr || !occ_1d || !out_rgb || !out_f) return -2;
    if (tex_u8 && (!uv || !u8_srgb_lin || !u8_f32 || th <= 0 || tw <= 0)) return -2;

    const double lx = light[0], ly = light[1], lz = light[2];
    const double gnd = 0.007 * lt_ground * lt_ambient;
    const double sky_amb = 0.62 * lt_ambient;
    const double sky_minus_gnd = sky_amb - gnd;
    const double key_mul = 0.96 * lt_key;
    const double one_m_f0 = 1.0 - sh_f0;
    const double one_m_gloss = 1.0 - sh_gloss;
    const bool gloss_one = (sh_gloss == 1.0);
    const bool env_one = (lt_env == 1.0);
    const bool diff_one = (sh_diffuse == 1.0);
    const bool use_ao_direct = (ao_direct != 0 && ao_1d != nullptr);

    // Studio environment constants from car_render.py.
    constexpr double ENV_GND_0 = 0.015, ENV_GND_1 = 0.015, ENV_GND_2 = 0.016;
    constexpr double ENV_FL_D0 = 0.06 - 0.015, ENV_FL_D1 = 0.06 - 0.015, ENV_FL_D2 = 0.065 - 0.016;
    constexpr double ENV_HOR_0 = 0.04, ENV_HOR_1 = 0.0425, ENV_HOR_2 = 0.0475;
    constexpr double ENV_SKY_D0 = 0.25 - 0.04, ENV_SKY_D1 = 0.25 - 0.0425, ENV_SKY_D2 = 0.25 - 0.0475;
    // SOFTBOX_DIR = [0.45, 0.75, -0.5] / norm([0.45, 0.75, -0.5])
    const double sb_norm = std::sqrt(0.45 * 0.45 + 0.75 * 0.75 + 0.5 * 0.5);
    const double sb_x = 0.45 / sb_norm, sb_y = 0.75 / sb_norm, sb_z = -0.5 / sb_norm;
    constexpr double SB_LO = 0.86;
    constexpr double SB_SPAN = 0.95 - 0.86;
    constexpr double SOFTBOX = 0.45;
    constexpr double DIR_OCC = 0.66;

    const double bc0 = static_cast<double>(base_col[0]);
    const double bc1 = static_cast<double>(base_col[1]);
    const double bc2 = static_cast<double>(base_col[2]);
    const double c2_0 = has_paint ? static_cast<double>(paint_c2[0]) : bc0;
    const double c2_1 = has_paint ? static_cast<double>(paint_c2[1]) : bc1;
    const double c2_2 = has_paint ? static_cast<double>(paint_c2[2]) : bc2;
    const double dc_0 = has_paint ? static_cast<double>(paint_c3[0] - paint_c2[0]) : 0.0;
    const double dc_1 = has_paint ? static_cast<double>(paint_c3[1] - paint_c2[1]) : 0.0;
    const double dc_2 = has_paint ? static_cast<double>(paint_c3[2] - paint_c2[2]) : 0.0;
    const double tw_d = static_cast<double>(tw);
    const double th_d = static_cast<double>(th);

    for (int64_t i = 0; i < n; ++i) {
        const double nx = nn[i * 3 + 0], ny = nn[i * 3 + 1], nz = nn[i * 3 + 2];
        const double rx = rr[i * 3 + 0], ry = rr[i * 3 + 1], rz = rr[i * 3 + 2];
        const double dot_rn = (rx * nx + ry * ny) + rz * nz;
        double cos_v = -dot_rn;
        if (cos_v < 0.0) cos_v = 0.0;
        else if (cos_v > 1.0) cos_v = 1.0;

        double b0 = bc0, b1 = bc1, b2 = bc2;
        double chrome_mask = -1.0;
        if (mat_mode == 1) {
            double p0 = bc0, p1 = bc1, p2 = bc2;
            if (has_paint) {
                const double pf = paint_bias + (1.0 - paint_bias) * std::pow(1.0 - cos_v, paint_power);
                p0 = c2_0 + pf * dc_0;
                p1 = c2_1 + pf * dc_1;
                p2 = c2_2 + pf * dc_2;
            }
            if (tex_u8) {
                int64_t ix = static_cast<int64_t>(py_mod1(uv[i * 2 + 0]) * tw_d);
                int64_t iy = static_cast<int64_t>(py_mod1(uv[i * 2 + 1]) * th_d);
                if (ix < 0) ix = 0;
                else if (ix >= tw) ix = tw - 1;
                if (iy < 0) iy = 0;
                else if (iy >= th) iy = th - 1;
                const uint8_t* tx = tex_u8 + (iy * tw + ix) * 4;
                const double s0 = static_cast<double>(u8_srgb_lin[tx[0]]);
                const double m2 = static_cast<double>(u8_f32[tx[2]]);
                b0 = s0 * (1.0 + (p0 - 1.0) * m2);
                b1 = s0 * (1.0 + (p1 - 1.0) * m2);
                b2 = s0 * (1.0 + (p2 - 1.0) * m2);
            } else {
                b0 = p0;
                b1 = p1;
                b2 = p2;
            }
        } else if (tex_u8) {
            int64_t ix = static_cast<int64_t>(py_mod1(uv[i * 2 + 0]) * tw_d);
            int64_t iy = static_cast<int64_t>(py_mod1(uv[i * 2 + 1]) * th_d);
            if (ix < 0) ix = 0;
            else if (ix >= tw) ix = tw - 1;
            if (iy < 0) iy = 0;
            else if (iy >= th) iy = th - 1;
            const uint8_t* tx = tex_u8 + (iy * tw + ix) * 4;
            if (mat_mode == 4) {
                chrome_mask = static_cast<double>(u8_f32[tx[1]]);
                const double s0 = static_cast<double>(u8_srgb_lin[tx[0]]);
                b0 = b1 = b2 = s0;
            } else if (mat_mode == 2) {
                const double s0 = static_cast<double>(u8_srgb_lin[tx[0]]);
                b0 = b1 = b2 = s0;
            } else if (mat_mode == 0) {
                b0 = static_cast<double>(u8_srgb_lin[tx[0]]);
                b1 = static_cast<double>(u8_srgb_lin[tx[1]]);
                b2 = static_cast<double>(u8_srgb_lin[tx[2]]);
            }
        }

        const double omc = 1.0 - cos_v;
        const double omc2 = omc * omc;
        const double f = sh_f0 + one_m_f0 * (omc2 * omc2 * omc);
        const double two_drn = 2.0 * dot_rn;
        double bx = rx - two_drn * nx;
        double by = ry - two_drn * ny;
        double bz = rz - two_drn * nz;
        if (!gloss_one) {
            bx = bx * sh_gloss + nx * one_m_gloss;
            by = by * sh_gloss + ny * one_m_gloss;
            bz = bz * sh_gloss + nz * one_m_gloss;
        }
        double blen = std::sqrt((bx * bx + by * by) + bz * bz);
        if (blen < 1e-9) blen = 1e-9;
        bx /= blen;
        by /= blen;
        bz /= blen;

        // _environment(blur)
        double yc = by;
        const double s = std::sqrt(yc < 0.0 ? 0.0 : (yc > 1.0 ? 1.0 : yc));
        double fl = 1.0 + yc * 4.0;
        if (fl < 0.0) fl = 0.0;
        else if (fl > 1.0) fl = 1.0;
        double t = (yc + 0.02) / 0.08;
        if (t < 0.0) t = 0.0;
        else if (t > 1.0) t = 1.0;
        t = t * t * (3.0 - 2.0 * t);
        const double omt = 1.0 - t;
        double box = (((bx * sb_x + by * sb_y) + bz * sb_z) - SB_LO) / SB_SPAN;
        if (box < 0.0) box = 0.0;
        else if (box > 1.0) box = 1.0;
        const double sb_add = SOFTBOX * box * box * (3.0 - 2.0 * box);
        double e0 = (ENV_GND_0 + ENV_FL_D0 * fl) * omt + (ENV_HOR_0 + ENV_SKY_D0 * s) * t + sb_add;
        double e1 = (ENV_GND_1 + ENV_FL_D1 * fl) * omt + (ENV_HOR_1 + ENV_SKY_D1 * s) * t + sb_add;
        double e2 = (ENV_GND_2 + ENV_FL_D2 * fl) * omt + (ENV_HOR_2 + ENV_SKY_D2 * s) * t + sb_add;
        if (!env_one) {
            e0 *= lt_env;
            e1 *= lt_env;
            e2 *= lt_env;
        }

        double occ, occ_dir, spec_occ_term;
        if (use_ao_direct) {
            occ = ao_1d[i];
            if (occ < 0.0) occ = 0.0;
            else if (occ > 1.0) occ = 1.0;
            occ_dir = 1.0 + DIR_OCC * (occ - 1.0);
            if (occ_dir < 0.0) occ_dir = 0.0;
            else if (occ_dir > 1.0) occ_dir = 1.0;
            spec_occ_term = occ_dir;
        } else {
            occ = static_cast<double>(occ_1d[i]);
            occ_dir = occ * 1.6;
            if (occ_dir < 0.0) occ_dir = 0.0;
            else if (occ_dir > 1.0) occ_dir = 1.0;
            spec_occ_term = occ;
        }

        const double ambient = (gnd + sky_minus_gnd * (1.0 + ny) * 0.5) * occ;
        double nl = (nx * lx + ny * ly) + nz * lz;
        if (nl < 0.0) nl = 0.0;
        const double lambert = nl * key_mul;

        double hx = lx - rx, hy = ly - ry, hz = lz - rz;
        const double hlen = std::sqrt((hx * hx + hy * hy) + hz * hz);
        hx /= hlen;
        hy /= hlen;
        hz /= hlen;
        double ndh = (nx * hx + ny * hy) + nz * hz;
        const double spec = (ndh > 0.0 || sh_power == 0.0) ? (sh_highlight * std::pow(ndh > 0.0 ? ndh : 0.0, sh_power) * lt_spec) : 0.0;

        const double light_sum = ambient + lambert * occ_dir;
        double d0 = b0 * light_sum;
        double d1 = b1 * light_sum;
        double d2 = b2 * light_sum;

        double o0, o1, o2;
        if (chrome_mask >= 0.0) {
            const double cm_occ = chrome_mask * occ_dir;
            const double sp_cm = (spec * chrome_mask) * spec_occ_term;
            o0 = d0 + e0 * cm_occ + sp_cm;
            o1 = d1 + e1 * cm_occ + sp_cm;
            o2 = d2 + e2 * cm_occ + sp_cm;
        } else {
            if (!diff_one) {
                d0 *= sh_diffuse;
                d1 *= sh_diffuse;
                d2 *= sh_diffuse;
            }
            const double r = f * sh_reflect;
            const double spec_occ = spec * spec_occ_term;
            if (mat_mode == 3) {
                const double ro = r * occ;
                o0 = d0 + e0 * b0 * ro + spec_occ;
                o1 = d1 + e1 * b1 * ro + spec_occ;
                o2 = d2 + e2 * b2 * ro + spec_occ;
            } else {
                const double omr = 1.0 - r;
                const double ro = r * occ_dir;
                o0 = d0 * omr + e0 * ro + spec_occ;
                o1 = d1 * omr + e1 * ro + spec_occ;
                o2 = d2 * omr + e2 * ro + spec_occ;
            }
        }
        out_rgb[i * 3 + 0] = static_cast<float>(o0);
        out_rgb[i * 3 + 1] = static_cast<float>(o1);
        out_rgb[i * 3 + 2] = static_cast<float>(o2);
        out_f[i] = static_cast<float>(f);
    }
    return 0;
}

// 11. Fused display + _linear_to_srgb + uint8 quantization for game/car_render.py:to_rgba (exposure is None).
DSFF_API int32_t dsff_car_render_to_rgba(
    const float* colour,
    const float* alpha,
    const int64_t* active,
    int64_t n_active,
    int64_t size,
    float tint0,
    float tint1,
    float tint2,
    float gamma,
    float exposure_mul,
    int32_t use_tint_gamma,
    uint8_t* out_rgba
) {
    if (size < 0 || !colour || !alpha || !out_rgba) return -2;
    if (active && n_active < 0) return -2;
    std::memset(out_rgba, 0, static_cast<size_t>(size) * 4u);
    const int64_t count = active ? n_active : size;
    if (count == 0) return 0;

    const bool has_gamma = (use_tint_gamma != 0) && (gamma != 1.0f);
    const bool use_tg = (use_tint_gamma != 0);
    constexpr float INV_24 = static_cast<float>(1.0 / 2.4);

    auto quant_chan = [&](float c, float tint_c) -> uint8_t {
        float v;
        if (use_tg) {
            v = c * tint_c;
            if (v < 0.0f) v = 0.0f;
            if (has_gamma) v = std::pow(v, gamma);
            if (v > 1.0f) v = 1.0f;
        } else {
            v = c * exposure_mul;
            if (v < 0.0f) v = 0.0f;
            else if (v > 1.0f) v = 1.0f;
        }
        float s = (v <= 0.0031308f) ? (v * 12.92f) : (1.055f * std::pow(v, INV_24) - 0.055f);
        float q = s * 255.0f + 0.5f;
        if (q < 0.0f) q = 0.0f;
        else if (q > 255.0f) q = 255.0f;
        return static_cast<uint8_t>(q);
    };

    for (int64_t idx = 0; idx < count; ++idx) {
        const int64_t p = active ? active[idx] : idx;
        const float c0 = colour[p * 3 + 0];
        const float c1 = colour[p * 3 + 1];
        const float c2 = colour[p * 3 + 2];
        uint8_t* dst = out_rgba + static_cast<size_t>(p) * 4u;
        if (c0 != 0.0f || c1 != 0.0f || c2 != 0.0f) {
            dst[0] = quant_chan(c0, tint0);
            dst[1] = quant_chan(c1, tint1);
            dst[2] = quant_chan(c2, tint2);
        }
        const float a = alpha[p];
        if (a > 0.0f) {
            float qa = a * 255.0f + 0.5f;
            if (qa > 255.0f) qa = 255.0f;
            dst[3] = static_cast<uint8_t>(qa);
        }
    }
    return 0;
}
