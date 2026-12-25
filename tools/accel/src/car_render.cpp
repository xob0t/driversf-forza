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
            uint8_t* row = mask_out + y * width;
            int64_t x = xl;
#if DSFF_HAS_SSE2
            if (xh - xl >= 4) {
                const __m128d vbx = _mm_set1_pd(bx);
                const __m128d vcx = _mm_set1_pd(cx);
                const __m128d vax = _mm_set1_pd(ax);
                const __m128d vcy_yc = _mm_set1_pd(cy_yc);
                const __m128d vby_yc = _mm_set1_pd(by_yc);
                const __m128d vay_yc = _mm_set1_pd(ay_yc);
                const __m128d vzero = _mm_setzero_pd();
                const __m128d vlim_hi = _mm_set1_pd(area_lim_hi);
                const __m128d vlim_lo = _mm_set1_pd(area_lim_lo);
                const __m128d vhalf = _mm_set_pd(1.5, 0.5);
                for (; x + 1 < xh; x += 2) {
                    if (row[x] && row[x + 1]) continue;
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
                    const __m128d m_cand = _mm_and_pd(
                        _mm_and_pd(m0, m1),
                        pos_area ? _mm_cmple_pd(vsum, vlim_hi) : _mm_cmpge_pd(vsum, vlim_hi)
                    );
                    const int cand_mask = _mm_movemask_pd(m_cand);
                    if (cand_mask == 0) continue;
                    const __m128d m_strict = pos_area
                        ? _mm_and_pd(_mm_and_pd(_mm_cmpgt_pd(ve0, vzero), _mm_cmpgt_pd(ve1, vzero)), _mm_cmplt_pd(vsum, vlim_lo))
                        : _mm_and_pd(_mm_and_pd(_mm_cmplt_pd(ve0, vzero), _mm_cmplt_pd(ve1, vzero)), _mm_cmpgt_pd(vsum, vlim_lo));
                    const int strict_mask = _mm_movemask_pd(m_strict);
                    if (strict_mask & 1) row[x] = 1;
                    if (strict_mask & 2) row[x + 1] = 1;
                    const int rem_mask = cand_mask & ~strict_mask;
                    if (rem_mask) {
                        alignas(16) double e0a[2], e1a[2];
                        _mm_store_pd(e0a, ve0);
                        _mm_store_pd(e1a, ve1);
                        for (int lane = 0; lane < 2; ++lane) {
                            if (!(rem_mask & (1 << lane)) || row[x + lane]) continue;
                            const double l0 = e0a[lane] / area;
                            if (!(l0 >= 0.0)) continue;
                            const double l1 = e1a[lane] / area;
                            if (!(l1 >= 0.0)) continue;
                            const double l2 = (1.0 - l0) - l1;
                            if (l2 >= 0.0) row[x + lane] = 1;
                        }
                    }
                }
            }
#endif
            for (; x < xh; ++x) {
                if (row[x]) continue;
                const double xc = static_cast<double>(x) + 0.5;
                const double e0 = (bx - xc) * cy_yc - by_yc * (cx - xc);
                if (pos_area ? !(e0 >= 0.0) : !(e0 <= 0.0)) continue;
                const double e1 = (cx - xc) * ay_yc - cy_yc * (ax - xc);
                if (pos_area ? !(e1 >= 0.0) : !(e1 <= 0.0)) continue;
                const double esum = e0 + e1;
                if (pos_area ? (esum > area_lim_hi) : (esum < area_lim_hi)) continue;
                if (pos_area ? (esum < area_lim_lo && e0 > 0.0 && e1 > 0.0)
                             : (esum > area_lim_lo && e0 < 0.0 && e1 < 0.0)) {
                    row[x] = 1;
                    continue;
                }
                const double l0 = e0 / area;
                if (!(l0 >= 0.0)) continue;
                const double l1 = e1 / area;
                if (!(l1 >= 0.0)) continue;
                const double l2 = (1.0 - l0) - l1;
                if (!(l2 >= 0.0)) continue;
                row[x] = 1;
            }
        }
    }
    return 0;
}

namespace {

struct PackedObs {
    uint64_t* valid_bits = nullptr;
    uint64_t* car_valid_bits = nullptr;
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
        valid_bits = static_cast<uint64_t*>(std::calloc(total_words, sizeof(uint64_t)));
        car_valid_bits = static_cast<uint64_t*>(std::calloc(total_words, sizeof(uint64_t)));
        if (!valid_bits || !car_valid_bits) {
            destroy();
            return false;
        }
        for (int32_t y = 0; y < h; ++y) {
            const uint8_t* vr = obs_valid + static_cast<size_t>(y) * static_cast<size_t>(w);
            const uint8_t* cvr = obs_car_valid + static_cast<size_t>(y) * static_cast<size_t>(w);
            uint64_t* vb = valid_bits + static_cast<size_t>(y) * static_cast<size_t>(row_stride);
            uint64_t* cvb = car_valid_bits + static_cast<size_t>(y) * static_cast<size_t>(row_stride);
            for (int32_t wi = 0; wi < row_words; ++wi) {
                const int32_t x0 = wi << 6;
                const int32_t x1 = (x0 + 64 < w) ? (x0 + 64) : w;
                uint64_t mv = 0, mcv = 0;
                for (int32_t x = x0; x < x1; ++x) {
                    const uint64_t bit = 1ULL << (x - x0);
                    if (vr[x]) mv |= bit;
                    if (cvr[x]) mcv |= bit;
                }
                vb[wi] = mv;
                cvb[wi] = mcv;
            }
        }
        return true;
    }

    void destroy() {
        std::free(valid_bits);
        std::free(car_valid_bits);
        valid_bits = nullptr;
        car_valid_bits = nullptr;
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
    int32_t cov_w;
    int32_t x0, y0, cw, ch_src;
    const PackedObs* obs;
    ScaledMaskEntry cache[256];
    ScaledMaskEntry fallback{};
    PodBuf<int32_t> xmap_buf;
    PodBuf<int32_t> ymap_buf;
    bool oom = false;

    CovIoUScorer(
        const uint8_t* cov_,
        int32_t cov_w_,
        int32_t x0_,
        int32_t y0_,
        int32_t cw_,
        int32_t ch_src_,
        const PackedObs* obs_
    )
        : cov(cov_),
          cov_w(cov_w_),
          x0(x0_),
          y0(y0_),
          cw(cw_),
          ch_src(ch_src_),
          obs(obs_) {}

    void destroy() {
        for (int i = 0; i < 256; ++i) {
            std::free(cache[i].bits);
            cache[i].bits = nullptr;
        }
        std::free(fallback.bits);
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
        if (!xmap_buf.reserve(w) || !ymap_buf.reserve(h)) {
            oom = true;
            return nullptr;
        }
        uint64_t* buf = static_cast<uint64_t*>(
            std::calloc(static_cast<size_t>(h) * static_cast<size_t>(rstride), sizeof(uint64_t))
        );
        if (!buf) {
            oom = true;
            return nullptr;
        }
        std::free(slot->bits);
        slot->bits = buf;
        slot->w = w;
        slot->h = h;
        slot->row_words = rwords;
        slot->row_stride = rstride;

        const double cw_d = static_cast<double>(cw);
        const double ch_d = static_cast<double>(ch_src);
        const double w_inv_d = static_cast<double>(w);
        const double h_inv_d = static_cast<double>(h);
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

    double score(int32_t tx1, int32_t ty1, int32_t h) {
        const ScaledMaskEntry* entry = get_scaled(h);
        if (!entry) return 0.0;
        const int32_t w = entry->w;
        const int32_t out_h = obs->out_h;
        const int32_t out_w = obs->out_w;
        const int32_t top = ty1 - h;
        const int32_t left = tx1 - w;
        const int32_t sy0 = (0 > -top) ? 0 : -top;
        const int32_t sy1 = (h < out_h - top) ? h : (out_h - top);
        const int32_t sx0 = (0 > -left) ? 0 : -left;
        const int32_t sx1 = (w < out_w - left) ? w : (out_w - left);
        if (sy0 >= sy1 || sx0 >= sx1) return 0.0;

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
    int32_t tx1 = tx1_in;
    int32_t ty1 = ty1_in;
    int32_t ch = ch_in;
    double best_s = scorer.score(tx1, ty1, ch);
    if (scorer.oom) {
        scorer.destroy();
        return -1;
    }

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
            const double s = scorer.score(nx, ny, nh);
            if (scorer.oom) {
                scorer.destroy();
                return -1;
            }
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

    scorer.destroy();
    tx1_out = tx1;
    ty1_out = ty1;
    ch_out = ch;
    best_s_out = best_s;
    return 0;
}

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

    // Build deduplicated vertex + largest-3D-area-first triangle mesh once for all ~90 views.
    struct VtxSlot {
        uint32_t ux, uy, uz;
        int32_t id;
    };
    struct SortTri {
        float area2;
        int32_t i0, i1, i2;
    };
    int32_t n_uniq = 0;
    int32_t n_valid_tris = 0;
    float* uniq_pos = nullptr;
    SortTri* sort_tris = nullptr;
    double* proj_x = nullptr;
    double* proj_y = nullptr;
    uint8_t* proj_ok = nullptr;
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
                sort_tris[n_valid_tris++] = {cx * cx + cy * cy + cz * cz, i0, i1, i2};
            }
            std::free(htab);
            std::sort(sort_tris, sort_tris + n_valid_tris, [](const SortTri& a, const SortTri& b) {
                return a.area2 > b.area2;
            });
            proj_x = static_cast<double*>(std::malloc(static_cast<size_t>(n_uniq) * sizeof(double)));
            proj_y = static_cast<double*>(std::malloc(static_cast<size_t>(n_uniq) * sizeof(double)));
            proj_ok = static_cast<uint8_t*>(std::malloc(static_cast<size_t>(n_uniq)));
            if (!proj_x || !proj_y || !proj_ok) {
                std::free(uniq_pos); uniq_pos = nullptr;
                std::free(sort_tris); sort_tris = nullptr;
                std::free(proj_x); proj_x = nullptr;
                std::free(proj_y); proj_y = nullptr;
                std::free(proj_ok); proj_ok = nullptr;
                use_indexed = false;
            }
        }
    }

    uint64_t row_bits[240 * 6];
    auto render_cov = [&](double yaw, double pitch, double dist, int32_t w, int32_t h) {
        double eye[3], fwd[3], right[3], up[3], focal;
        compute_orbit_view(lo, hi, yaw, pitch, dist, w, eye, fwd, right, up, focal);
        if (!use_indexed) {
            dsff_car_render_coverage(pos, n_tris, eye, fwd, right, up, w, h, focal, cov_buf);
            return;
        }
        std::memset(cov_buf, 0, static_cast<size_t>(w) * static_cast<size_t>(h));
        const int32_t rwords = (w + 63) >> 6;
        std::memset(row_bits, 0, static_cast<size_t>(h) * static_cast<size_t>(rwords) * sizeof(uint64_t));

        const double ex = eye[0], ey = eye[1], ez = eye[2];
        const double fx = fwd[0], fy = fwd[1], fz = fwd[2];
        const double rx = right[0], ry = right[1], rz = right[2];
        const double ux = up[0], uy = up[1], uz = up[2];
        const double wd = static_cast<double>(w);
        const double hd = static_cast<double>(h);
        const double hw = wd * 0.5;
        const double hh = hd * 0.5;

#if DSFF_HAS_SSE2
        const __m128d vfoc = _mm_set1_pd(focal);
#endif
        for (int32_t v = 0; v < n_uniq; ++v) {
            const float* vp = uniq_pos + static_cast<size_t>(v) * 3u;
            const double dx = static_cast<double>(vp[0]) - ex;
            const double dy = static_cast<double>(vp[1]) - ey;
            const double dz = static_cast<double>(vp[2]) - ez;
            const double z = (dx * fx + dy * fy) + dz * fz;
            if (!(z > 1e-3)) {
                proj_ok[v] = 0;
                continue;
            }
            proj_ok[v] = 1;
#if DSFF_HAS_SSE2
            const __m128d p = _mm_div_pd(
                _mm_mul_pd(vfoc, _mm_set_pd((dx * ux + dy * uy) + dz * uz, (dx * rx + dy * ry) + dz * rz)),
                _mm_set1_pd(z)
            );
            proj_x[v] = hw + _mm_cvtsd_f64(p);
            proj_y[v] = hh - _mm_cvtsd_f64(_mm_unpackhi_pd(p, p));
#else
            proj_x[v] = hw + focal * ((dx * rx + dy * ry) + dz * rz) / z;
            proj_y[v] = hh - focal * ((dx * ux + dy * uy) + dz * uz) / z;
#endif
        }

        for (int32_t t = 0; t < n_valid_tris; ++t) {
            const int32_t i0 = sort_tris[t].i0;
            const int32_t i1 = sort_tris[t].i1;
            const int32_t i2 = sort_tris[t].i2;
            if (!(proj_ok[i0] & proj_ok[i1] & proj_ok[i2])) continue;
            const double ax = proj_x[i0], ay = proj_y[i0];
            const double bx = proj_x[i1], by = proj_y[i1];
            const double cx = proj_x[i2], cy = proj_y[i2];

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
            const int64_t x1 = (vx1 >= wd - 1.0) ? static_cast<int64_t>(w) : (static_cast<int64_t>(vx1) + 1);
            if (!(x0 < x1)) continue;

            const double uy0 = min_y - 0.5;
            int64_t y0 = 0;
            if (uy0 > 0.0) {
                const int64_t yi = static_cast<int64_t>(uy0);
                y0 = yi + (static_cast<double>(yi) < uy0 ? 1 : 0);
            }
            const double vy1 = max_y - 0.5;
            const int64_t y1 = (vy1 >= hd - 1.0) ? static_cast<int64_t>(h) : (static_cast<int64_t>(vy1) + 1);
            if (!(y0 < y1)) continue;

            // Fast early-out: skip triangles whose entire pixel bbox is already covered!
            if (x1 == x0 + 1 && y1 == y0 + 1) {
                if (cov_buf[y0 * w + x0]) continue;
            } else {
                const int32_t w0 = static_cast<int32_t>(x0 >> 6);
                const int32_t w1 = static_cast<int32_t>((x1 - 1) >> 6);
                if (w0 == w1) {
                    const uint64_t span_m = (~0ULL << (x0 & 63)) & (~0ULL >> (63 - ((x1 - 1) & 63)));
                    bool all_cov = true;
                    for (int64_t y = y0; y < y1; ++y) {
                        if ((row_bits[y * rwords + w0] & span_m) != span_m) {
                            all_cov = false;
                            break;
                        }
                    }
                    if (all_cov) continue;
                } else if (w1 == w0 + 1) {
                    const uint64_t m0 = ~0ULL << (x0 & 63);
                    const uint64_t m1 = ~0ULL >> (63 - ((x1 - 1) & 63));
                    bool all_cov = true;
                    for (int64_t y = y0; y < y1; ++y) {
                        const uint64_t* rb = row_bits + y * rwords;
                        if (((rb[w0] & m0) != m0) || ((rb[w1] & m1) != m1)) {
                            all_cov = false;
                            break;
                        }
                    }
                    if (all_cov) continue;
                }
            }

            const double area = (bx - ax) * (cy - ay) - (by - ay) * (cx - ax);
            if (!(std::fabs(area) > 1e-12)) continue;
            const bool pos_area = area > 0.0;
            const double area_lim_hi = area * (1.0 + 1e-12);
            const double area_lim_lo = area * (1.0 - 1e-12);

            const bool use_scan = (x1 - x0 >= 8);
            const double sgn = pos_area ? 1.0 : -1.0;
            const double a0 = by - cy, a1 = cy - ay, a2 = ay - by;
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
                uint8_t* row = cov_buf + y * w;
                uint64_t* rb = row_bits + y * rwords;
                for (int64_t x = xl; x < xh; ++x) {
                    if (row[x]) continue;
                    const double xc = static_cast<double>(x) + 0.5;
                    const double e0 = (bx - xc) * cy_yc - by_yc * (cx - xc);
                    if (pos_area ? !(e0 >= 0.0) : !(e0 <= 0.0)) continue;
                    const double e1 = (cx - xc) * ay_yc - cy_yc * (ax - xc);
                    if (pos_area ? !(e1 >= 0.0) : !(e1 <= 0.0)) continue;
                    const double esum = e0 + e1;
                    if (pos_area ? (esum > area_lim_hi) : (esum < area_lim_hi)) continue;
                    if (pos_area ? (esum < area_lim_lo && e0 > 0.0 && e1 > 0.0)
                                 : (esum > area_lim_lo && e0 < 0.0 && e1 < 0.0)) {
                        row[x] = 1;
                        rb[x >> 6] |= 1ULL << (x & 63);
                        continue;
                    }
                    const double l0 = e0 / area;
                    if (!(l0 >= 0.0)) continue;
                    const double l1 = e1 / area;
                    if (!(l1 >= 0.0)) continue;
                    const double l2 = (1.0 - l0) - l1;
                    if (!(l2 >= 0.0)) continue;
                    row[x] = 1;
                    rb[x >> 6] |= 1ULL << (x & 63);
                }
            }
        }
    };
    auto cleanup_indexed = [&]() {
        std::free(uniq_pos);
        std::free(sort_tris);
        std::free(proj_x);
        std::free(proj_y);
        std::free(proj_ok);
    };

    double best_s = -1.0;
    double best_yaw = 36.5, best_pitch = 13.0, best_dist = 1.3;
    int32_t best_tx1 = tx1_i, best_ty1 = ty1_i, best_ch = h_i;

    constexpr double YAWS[4] = {28.0, 33.0, 37.0, 41.0};
    constexpr double PITCHES[4] = {6.0, 11.0, 15.0, 20.0};
    constexpr double DISTS[3] = {1.0, 1.3, 1.7};

    for (int iy = 0; iy < 4; ++iy) {
        for (int ip = 0; ip < 4; ++ip) {
            for (int id = 0; id < 3; ++id) {
                render_cov(YAWS[iy], PITCHES[ip], DISTS[id], 140, 94);
                if (n_grid == 0) continue;
                int32_t bx0, by0, bx1, by1;
                double hit_s = -1.0;
                int32_t hit_tx = grid_cands[0][0], hit_ty = grid_cands[0][1], hit_h = grid_cands[0][2];
                if (!find_cov_bbox(cov_buf, 94, 140, bx0, by0, bx1, by1)) {
                    hit_s = 0.0;
                } else {
                    CovIoUScorer scorer(cov_buf, 140, bx0, by0, bx1 - bx0, by1 - by0, &obs);
                    for (int g = 0; g < n_grid; ++g) {
                        const double s = scorer.score(grid_cands[g][0], grid_cands[g][1], grid_cands[g][2]);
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
                if (hit_s > best_s) {
                    best_s = hit_s;
                    best_yaw = YAWS[iy];
                    best_pitch = PITCHES[ip];
                    best_dist = DISTS[id];
                    best_tx1 = hit_tx;
                    best_ty1 = hit_ty;
                    best_ch = hit_h;
                }
            }
        }
    }

    double cy = best_yaw, cp = best_pitch, cd = best_dist;
    int32_t tx1 = best_tx1, ty1 = best_ty1, ch = best_ch;
    render_cov(cy, cp, cd, 260, 174);
    if (refine_box_packed(cov_buf, 174, 260, &obs, tx1, ty1, ch, 4, 4, 8, tx1, ty1, ch, best_s) != 0) {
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
                render_cov(cands[ci][0], cands[ci][1], cands[ci][2], 260, 174);
                int32_t nx, ny, nh;
                double s;
                if (refine_box_packed(cov_buf, 174, 260, &obs, tx1, ty1, ch, cfg.sxy, cfg.sh, 6, nx, ny, nh, s) != 0) {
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
    render_cov(cy, cp, cd, 360, 240);
    std::memset(placed_out, 0, npix);
    int32_t x0, y0, x1, y1;
    if (find_cov_bbox(cov_buf, 240, 360, x0, y0, x1, y1)) {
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
                const uint8_t* crow = cov_buf + static_cast<int64_t>(y0 + src_y) * 360 + x0;
                uint8_t* prow = placed_out + static_cast<size_t>(top + sy) * static_cast<size_t>(out_w) + left;
                for (int32_t sx = sx0; sx < sx1; ++sx) {
                    int32_t src_x = static_cast<int32_t>((static_cast<double>(sx) + 0.5) * cw_d / w_d);
                    if (src_x < 0) src_x = 0;
                    else if (src_x >= cw) src_x = cw - 1;
                    prow[sx] = crow[src_x] ? 1u : 0u;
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
    if (width == 0 || height == 0) {
        *s_out = nullptr;
        *z_out = nullptr;
        *u_out = nullptr;
        *v_out = nullptr;
        return 0;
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
