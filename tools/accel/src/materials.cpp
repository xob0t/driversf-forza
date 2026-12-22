#include "accel.h"

#include <algorithm>
#include <array>
#include <cmath>
#include <vector>

#if defined(__SSE2__) || defined(_M_X64) || (defined(_M_IX86_FP) && _M_IX86_FP >= 2) || defined(__wasm_simd128__)
#include <emmintrin.h>
#define DSFF_MAT_SSE2 1
#else
#define DSFF_MAT_SSE2 0
#endif

namespace {

static inline int clamp_u8_int(int v) {
    return v < 0 ? 0 : (v > 255 ? 255 : v);
}

// Precomputed exact table for chassis alpha:
//   lum = (r + g + b) / 3.0; alpha = clamp(int((lum - 45) * 0.55), 0, 255)
// Matches dsf_materials.py:_convert_texel and _convert_texels_batch across all 766 integer sums.
static const uint8_t* chassis_alpha_lut() {
    static const std::array<uint8_t, 766> lut = []() {
        std::array<uint8_t, 766> t{};
        for (int s = 0; s < 766; ++s) {
            const double lum = static_cast<double>(s) / 3.0;
            const int v = static_cast<int>((lum - 45.0) * 0.55);
            t[static_cast<size_t>(s)] = static_cast<uint8_t>(clamp_u8_int(v));
        }
        return t;
    }();
    return lut.data();
}

static inline void convert_write_texel(
    int r,
    int g,
    int b,
    int a,
    int32_t mode,
    int32_t is_nodamage,
    double lift_floor,
    double lift_scale,
    int32_t has_tone,
    double tone_k,
    double tone_sat,
    const uint8_t plain_rgba[4],
    const uint8_t* pwl_lut,
    const uint8_t* alpha_lut,
    int32_t apply_cutout,
    const uint8_t cutout_rgba[4],
    uint8_t* dst,
    uint8_t* cut_mask
) {
    const bool cut = (a < 128);
    if (cut_mask) {
        *cut_mask = cut ? 1 : 0;
    }
    if (apply_cutout && cut) {
        dst[0] = cutout_rgba[0];
        dst[1] = cutout_rgba[1];
        dst[2] = cutout_rgba[2];
        dst[3] = cutout_rgba[3];
        return;
    }
    if (mode == 0) {
        dst[0] = static_cast<uint8_t>(r);
        dst[1] = static_cast<uint8_t>(g);
        dst[2] = static_cast<uint8_t>(b);
        dst[3] = static_cast<uint8_t>(a);
        return;
    }
    if (mode == 1) {
        dst[0] = pwl_lut[r];
        dst[1] = pwl_lut[g];
        dst[2] = pwl_lut[b];
        dst[3] = static_cast<uint8_t>(a);
        return;
    }
    if (lift_floor != 0.0) {
        r = static_cast<int>(lift_floor + static_cast<double>(r) * lift_scale);
        g = static_cast<int>(lift_floor + static_cast<double>(g) * lift_scale);
        b = static_cast<int>(lift_floor + static_cast<double>(b) * lift_scale);
    }
    if (has_tone) {
        const bool pt0 = is_nodamage && (a < 16) && (std::min(std::min(r, g), b) > 200);
        if (!pt0) {
            const double grey = static_cast<double>(r + g + b) / 3.0;
            r = clamp_u8_int(static_cast<int>((grey + (static_cast<double>(r) - grey) * tone_sat) * tone_k));
            g = clamp_u8_int(static_cast<int>((grey + (static_cast<double>(g) - grey) * tone_sat) * tone_k));
            b = clamp_u8_int(static_cast<int>((grey + (static_cast<double>(b) - grey) * tone_sat) * tone_k));
        }
    }
    if (is_nodamage && (a < 16) && (std::min(std::min(r, g), b) > 200)) {
        dst[0] = plain_rgba[0];
        dst[1] = plain_rgba[1];
        dst[2] = plain_rgba[2];
        dst[3] = plain_rgba[3];
        return;
    }
    const int s = r + g + b;
    uint8_t out_a;
    if (s >= 0 && s < 766) {
        out_a = alpha_lut[s];
    } else {
        out_a = static_cast<uint8_t>(clamp_u8_int(static_cast<int>((static_cast<double>(s) / 3.0 - 45.0) * 0.55)));
    }
    dst[0] = static_cast<uint8_t>(r);
    dst[1] = static_cast<uint8_t>(g);
    dst[2] = static_cast<uint8_t>(b);
    dst[3] = out_a;
}

static inline void accumulate_rows_u16(
    const uint8_t* src_rgba,
    int32_t sw,
    int32_t top,
    int32_t bot,
    int32_t left,
    int32_t rw,
    uint16_t* col_sum
) {
    const int64_t row_bytes = static_cast<int64_t>(rw) * 4;
    const uint8_t* row0 = src_rgba + (static_cast<int64_t>(top) * sw + left) * 4;
    int64_t k = 0;
#if DSFF_MAT_SSE2
    const __m128i vzero = _mm_setzero_si128();
    for (; k + 16 <= row_bytes; k += 16) {
        const __m128i v = _mm_loadu_si128(reinterpret_cast<const __m128i*>(row0 + k));
        _mm_storeu_si128(reinterpret_cast<__m128i*>(col_sum + k), _mm_unpacklo_epi8(v, vzero));
        _mm_storeu_si128(reinterpret_cast<__m128i*>(col_sum + k + 8), _mm_unpackhi_epi8(v, vzero));
    }
#endif
    for (; k < row_bytes; ++k) {
        col_sum[k] = row0[k];
    }
    for (int32_t yy = top + 1; yy < bot; ++yy) {
        const uint8_t* row = src_rgba + (static_cast<int64_t>(yy) * sw + left) * 4;
        k = 0;
#if DSFF_MAT_SSE2
        for (; k + 16 <= row_bytes; k += 16) {
            const __m128i v = _mm_loadu_si128(reinterpret_cast<const __m128i*>(row + k));
            const __m128i c0 = _mm_loadu_si128(reinterpret_cast<const __m128i*>(col_sum + k));
            const __m128i c1 = _mm_loadu_si128(reinterpret_cast<const __m128i*>(col_sum + k + 8));
            _mm_storeu_si128(reinterpret_cast<__m128i*>(col_sum + k), _mm_add_epi16(c0, _mm_unpacklo_epi8(v, vzero)));
            _mm_storeu_si128(reinterpret_cast<__m128i*>(col_sum + k + 8), _mm_add_epi16(c1, _mm_unpackhi_epi8(v, vzero)));
        }
#endif
        for (; k < row_bytes; ++k) {
            col_sum[k] = static_cast<uint16_t>(col_sum[k] + row[k]);
        }
    }
}

static inline void accumulate_rows_u32(
    const uint8_t* src_rgba,
    int32_t sw,
    int32_t top,
    int32_t bot,
    int32_t left,
    int32_t rw,
    uint32_t* col_sum
) {
    const int64_t row_bytes = static_cast<int64_t>(rw) * 4;
    const uint8_t* row0 = src_rgba + (static_cast<int64_t>(top) * sw + left) * 4;
    for (int64_t k = 0; k < row_bytes; ++k) {
        col_sum[k] = row0[k];
    }
    for (int32_t yy = top + 1; yy < bot; ++yy) {
        const uint8_t* row = src_rgba + (static_cast<int64_t>(yy) * sw + left) * 4;
        for (int64_t k = 0; k < row_bytes; ++k) {
            col_sum[k] += row[k];
        }
    }
}

}  // namespace

// Exact tiled C++17+SSE2 replacement for dsf_materials.py:Texturing._render_block +
// _convert_texels_batch (+ optional cutout overwrite), eliminating the 64-128 MiB 2D SAT.
//
// mode: 0 = WHEEL_BLUR (raw copy), 1 = LIGHTS/LIGHTS_RAW (pwl_lut on RGB), 2 = CHASSIS.
// Returns 0 on success, -1 on OOM, -2 on invalid arguments.
DSFF_API int32_t dsff_atlas_render_block(
    const uint8_t* src_rgba,
    int32_t sw,
    int32_t sh,
    int32_t src_x0,
    int32_t src_y0,
    int32_t dst_w,
    int32_t dst_h,
    int32_t pad,
    double scale,
    int32_t mode,
    int32_t is_nodamage,
    double lift_floor,
    int32_t has_tone,
    double tone_k,
    double tone_sat,
    const uint8_t* plain_rgba,
    const uint8_t* pwl_lut,
    int32_t apply_cutout,
    const uint8_t* cutout_rgba,
    uint8_t* dst_rgba,
    int32_t dst_stride_px,
    uint8_t* cut_mask_out
) {
    if (dst_w <= 0 || dst_h <= 0) return 0;
    if (!src_rgba || !dst_rgba || !plain_rgba || sw <= 0 || sh <= 0 || !(scale > 0.0) || !std::isfinite(scale)) {
        return -2;
    }
    if (dst_stride_px < dst_w) return -2;
    if (mode == 1 && !pwl_lut) return -2;
    if (apply_cutout && !cutout_rgba) return -2;

    const double inv_s = 1.0 / scale;
    const double lift_scale = (255.0 - lift_floor) / 255.0;
    const uint8_t* alpha_lut = chassis_alpha_lut();

    int32_t x0_stk[2048], x1_stk[2048];
    size_t dst_w_bytes = 0;
    if (dst_w > 2048 && !dsff_mul_size(static_cast<uint64_t>(dst_w), sizeof(int32_t), dst_w_bytes)) {
        return -1;
    }
    int32_t* x0 = (dst_w <= 2048) ? x0_stk : static_cast<int32_t*>(std::malloc(dst_w_bytes));
    int32_t* x1 = (dst_w <= 2048) ? x1_stk : static_cast<int32_t*>(std::malloc(dst_w_bytes));
    if (!x0 || !x1) {
        if (x0 != x0_stk) std::free(x0);
        if (x1 != x1_stk) std::free(x1);
        return -1;
    }

    int32_t x_left = sw;
    int32_t x_right = 0;
    int32_t max_nx = 0;
    for (int32_t dx = 0; dx < dst_w; ++dx) {
        const double fx0 = static_cast<double>(src_x0) + static_cast<double>(dx - pad) / scale;
        int32_t lo = static_cast<int32_t>(std::floor(fx0));
        if (lo < 0) lo = 0;
        else if (lo >= sw) lo = sw - 1;
        int32_t hi = static_cast<int32_t>(std::floor(fx0 + inv_s));
        if (hi > sw) hi = sw;
        if (hi < lo + 1) hi = lo + 1;
        x0[dx] = lo;
        x1[dx] = hi;
        if (lo < x_left) x_left = lo;
        if (hi > x_right) x_right = hi;
        const int32_t nx = hi - lo;
        if (nx > max_nx) max_nx = nx;
    }

    const int32_t rw = x_right - x_left;
    const bool fast_chassis = (mode == 2) && (lift_floor == 0.0) && !has_tone;
    const uint8_t p0 = plain_rgba[0], p1 = plain_rgba[1], p2 = plain_rgba[2], p3 = plain_rgba[3];
    const uint8_t c0 = apply_cutout ? cutout_rgba[0] : 0;
    const uint8_t c1 = apply_cutout ? cutout_rgba[1] : 0;
    const uint8_t c2 = apply_cutout ? cutout_rgba[2] : 0;
    const uint8_t c3 = apply_cutout ? cutout_rgba[3] : 0;

    // Reusable 1D row buffers (only allocated if any row has ny > 1 or max_nx > 8).
    uint16_t* col_u16 = nullptr;
    uint32_t* col_u32 = nullptr;
    uint64_t* pref_u64 = nullptr;
    uint32_t* pref_u32 = nullptr;
    auto cleanup = [&]() {
        if (x0 != x0_stk) std::free(x0);
        if (x1 != x1_stk) std::free(x1);
        std::free(col_u16);
        std::free(col_u32);
        std::free(pref_u64);
        std::free(pref_u32);
    };

    const bool use_prefix = (max_nx > 8);
    if (use_prefix) {
        const uint64_t pref_elems = (static_cast<uint64_t>(rw) + 1u) * 4u;
        size_t pref_bytes = 0;
        if (static_cast<int64_t>(rw) * sh * 255LL > 0xFFFFFFFFLL) {
            if (!dsff_mul_size(pref_elems, sizeof(uint64_t), pref_bytes)) { cleanup(); return -1; }
            pref_u64 = static_cast<uint64_t*>(std::malloc(pref_bytes));
            if (!pref_u64) { cleanup(); return -1; }
        } else {
            if (!dsff_mul_size(pref_elems, sizeof(uint32_t), pref_bytes)) { cleanup(); return -1; }
            pref_u32 = static_cast<uint32_t*>(std::malloc(pref_bytes));
            if (!pref_u32) { cleanup(); return -1; }
        }
    }

    for (int32_t dy = 0; dy < dst_h; ++dy) {
        const double fy0 = static_cast<double>(src_y0) + static_cast<double>(dy - pad) / scale;
        int32_t y0 = static_cast<int32_t>(std::floor(fy0));
        if (y0 < 0) y0 = 0;
        else if (y0 >= sh) y0 = sh - 1;
        int32_t y1 = static_cast<int32_t>(std::floor(fy0 + inv_s));
        if (y1 > sh) y1 = sh;
        if (y1 < y0 + 1) y1 = y0 + 1;
        const int32_t ny = y1 - y0;

        uint8_t* drow = dst_rgba + static_cast<int64_t>(dy) * dst_stride_px * 4;
        uint8_t* cmrow = cut_mask_out ? (cut_mask_out + static_cast<int64_t>(dy) * dst_w) : nullptr;

        if (ny == 1 && max_nx == 1) {
            // Fast 1:1 texel copy + convert path (common for 2048x2048 atlases at scale == 1.0).
            const uint8_t* srow = src_rgba + static_cast<int64_t>(y0) * sw * 4;
            if (fast_chassis && !apply_cutout && !cmrow) {
                if (is_nodamage) {
                    for (int32_t dx = 0; dx < dst_w; ++dx) {
                        const uint8_t* sp = srow + static_cast<int64_t>(x0[dx]) * 4;
                        const int r = sp[0], g = sp[1], b = sp[2], a = sp[3];
                        uint8_t* dp = drow + static_cast<int64_t>(dx) * 4;
                        if (a < 16 && r > 200 && g > 200 && b > 200) {
                            dp[0] = p0; dp[1] = p1; dp[2] = p2; dp[3] = p3;
                        } else {
                            dp[0] = static_cast<uint8_t>(r);
                            dp[1] = static_cast<uint8_t>(g);
                            dp[2] = static_cast<uint8_t>(b);
                            dp[3] = alpha_lut[r + g + b];
                        }
                    }
                } else {
                    for (int32_t dx = 0; dx < dst_w; ++dx) {
                        const uint8_t* sp = srow + static_cast<int64_t>(x0[dx]) * 4;
                        const int r = sp[0], g = sp[1], b = sp[2];
                        uint8_t* dp = drow + static_cast<int64_t>(dx) * 4;
                        dp[0] = static_cast<uint8_t>(r);
                        dp[1] = static_cast<uint8_t>(g);
                        dp[2] = static_cast<uint8_t>(b);
                        dp[3] = alpha_lut[r + g + b];
                    }
                }
            } else if (mode == 1 && !apply_cutout && !cmrow) {
                for (int32_t dx = 0; dx < dst_w; ++dx) {
                    const uint8_t* sp = srow + static_cast<int64_t>(x0[dx]) * 4;
                    uint8_t* dp = drow + static_cast<int64_t>(dx) * 4;
                    dp[0] = pwl_lut[sp[0]];
                    dp[1] = pwl_lut[sp[1]];
                    dp[2] = pwl_lut[sp[2]];
                    dp[3] = sp[3];
                }
            } else if (mode == 0 && !apply_cutout && !cmrow) {
                for (int32_t dx = 0; dx < dst_w; ++dx) {
                    const uint8_t* sp = srow + static_cast<int64_t>(x0[dx]) * 4;
                    uint8_t* dp = drow + static_cast<int64_t>(dx) * 4;
                    std::memcpy(dp, sp, 4);
                }
            } else {
                for (int32_t dx = 0; dx < dst_w; ++dx) {
                    const uint8_t* sp = srow + static_cast<int64_t>(x0[dx]) * 4;
                    convert_write_texel(
                        sp[0], sp[1], sp[2], sp[3],
                        mode, is_nodamage, lift_floor, lift_scale, has_tone, tone_k, tone_sat,
                        plain_rgba, pwl_lut, alpha_lut, apply_cutout, cutout_rgba,
                        drow + static_cast<int64_t>(dx) * 4, cmrow ? (cmrow + dx) : nullptr
                    );
                }
            }
            continue;
        }

        // General box-average path: reduce rows [y0, y1) vertically, then reduce [x0[dx], x1[dx]) horizontally.
        const bool fit_u16 = (ny <= 255);
        if (ny > 1) {
            const uint64_t col_elems = static_cast<uint64_t>(rw) * 4u;
            size_t col_bytes = 0;
            if (fit_u16) {
                if (!col_u16) {
                    if (!dsff_mul_size(col_elems, sizeof(uint16_t), col_bytes)) { cleanup(); return -1; }
                    col_u16 = static_cast<uint16_t*>(std::malloc(col_bytes));
                    if (!col_u16) { cleanup(); return -1; }
                }
                accumulate_rows_u16(src_rgba, sw, y0, y1, x_left, rw, col_u16);
            } else {
                if (!col_u32) {
                    if (!dsff_mul_size(col_elems, sizeof(uint32_t), col_bytes)) { cleanup(); return -1; }
                    col_u32 = static_cast<uint32_t*>(std::malloc(col_bytes));
                    if (!col_u32) { cleanup(); return -1; }
                }
                accumulate_rows_u32(src_rgba, sw, y0, y1, x_left, rw, col_u32);
            }
        }

        if (use_prefix) {
            const uint8_t* srow = src_rgba + (static_cast<int64_t>(y0) * sw + x_left) * 4;
            if (pref_u64) {
                pref_u64[0] = pref_u64[1] = pref_u64[2] = pref_u64[3] = 0;
                for (int32_t i = 0; i < rw; ++i) {
                    const int64_t o = static_cast<int64_t>(i) * 4;
                    const int64_t n = o + 4;
                    if (ny == 1) {
                        pref_u64[n + 0] = pref_u64[o + 0] + srow[o + 0];
                        pref_u64[n + 1] = pref_u64[o + 1] + srow[o + 1];
                        pref_u64[n + 2] = pref_u64[o + 2] + srow[o + 2];
                        pref_u64[n + 3] = pref_u64[o + 3] + srow[o + 3];
                    } else if (fit_u16) {
                        pref_u64[n + 0] = pref_u64[o + 0] + col_u16[o + 0];
                        pref_u64[n + 1] = pref_u64[o + 1] + col_u16[o + 1];
                        pref_u64[n + 2] = pref_u64[o + 2] + col_u16[o + 2];
                        pref_u64[n + 3] = pref_u64[o + 3] + col_u16[o + 3];
                    } else {
                        pref_u64[n + 0] = pref_u64[o + 0] + col_u32[o + 0];
                        pref_u64[n + 1] = pref_u64[o + 1] + col_u32[o + 1];
                        pref_u64[n + 2] = pref_u64[o + 2] + col_u32[o + 2];
                        pref_u64[n + 3] = pref_u64[o + 3] + col_u32[o + 3];
                    }
                }
                for (int32_t dx = 0; dx < dst_w; ++dx) {
                    const int32_t lx = x0[dx] - x_left;
                    const int32_t rx = x1[dx] - x_left;
                    const uint64_t cnt = static_cast<uint64_t>(ny) * static_cast<uint64_t>(rx - lx);
                    const uint64_t* pa = pref_u64 + static_cast<int64_t>(lx) * 4;
                    const uint64_t* pb = pref_u64 + static_cast<int64_t>(rx) * 4;
                    const int r = static_cast<int>((pb[0] - pa[0]) / cnt);
                    const int g = static_cast<int>((pb[1] - pa[1]) / cnt);
                    const int b = static_cast<int>((pb[2] - pa[2]) / cnt);
                    const int a = static_cast<int>((pb[3] - pa[3]) / cnt);
                    convert_write_texel(
                        r, g, b, a,
                        mode, is_nodamage, lift_floor, lift_scale, has_tone, tone_k, tone_sat,
                        plain_rgba, pwl_lut, alpha_lut, apply_cutout, cutout_rgba,
                        drow + static_cast<int64_t>(dx) * 4, cmrow ? (cmrow + dx) : nullptr
                    );
                }
            } else {
                pref_u32[0] = pref_u32[1] = pref_u32[2] = pref_u32[3] = 0;
                for (int32_t i = 0; i < rw; ++i) {
                    const int64_t o = static_cast<int64_t>(i) * 4;
                    const int64_t n = o + 4;
                    if (ny == 1) {
                        pref_u32[n + 0] = pref_u32[o + 0] + srow[o + 0];
                        pref_u32[n + 1] = pref_u32[o + 1] + srow[o + 1];
                        pref_u32[n + 2] = pref_u32[o + 2] + srow[o + 2];
                        pref_u32[n + 3] = pref_u32[o + 3] + srow[o + 3];
                    } else if (fit_u16) {
                        pref_u32[n + 0] = pref_u32[o + 0] + col_u16[o + 0];
                        pref_u32[n + 1] = pref_u32[o + 1] + col_u16[o + 1];
                        pref_u32[n + 2] = pref_u32[o + 2] + col_u16[o + 2];
                        pref_u32[n + 3] = pref_u32[o + 3] + col_u16[o + 3];
                    } else {
                        pref_u32[n + 0] = pref_u32[o + 0] + col_u32[o + 0];
                        pref_u32[n + 1] = pref_u32[o + 1] + col_u32[o + 1];
                        pref_u32[n + 2] = pref_u32[o + 2] + col_u32[o + 2];
                        pref_u32[n + 3] = pref_u32[o + 3] + col_u32[o + 3];
                    }
                }
                for (int32_t dx = 0; dx < dst_w; ++dx) {
                    const int32_t lx = x0[dx] - x_left;
                    const int32_t rx = x1[dx] - x_left;
                    const uint32_t cnt = static_cast<uint32_t>(ny) * static_cast<uint32_t>(rx - lx);
                    const uint32_t* pa = pref_u32 + static_cast<int64_t>(lx) * 4;
                    const uint32_t* pb = pref_u32 + static_cast<int64_t>(rx) * 4;
                    const int r = static_cast<int>((pb[0] - pa[0]) / cnt);
                    const int g = static_cast<int>((pb[1] - pa[1]) / cnt);
                    const int b = static_cast<int>((pb[2] - pa[2]) / cnt);
                    const int a = static_cast<int>((pb[3] - pa[3]) / cnt);
                    convert_write_texel(
                        r, g, b, a,
                        mode, is_nodamage, lift_floor, lift_scale, has_tone, tone_k, tone_sat,
                        plain_rgba, pwl_lut, alpha_lut, apply_cutout, cutout_rgba,
                        drow + static_cast<int64_t>(dx) * 4, cmrow ? (cmrow + dx) : nullptr
                    );
                }
            }
            continue;
        }

        // Small horizontal window (max_nx <= 8): sum directly from srow / col_u16 / col_u32.
        const uint8_t* srow = src_rgba + (static_cast<int64_t>(y0) * sw + x_left) * 4;
        for (int32_t dx = 0; dx < dst_w; ++dx) {
            const int32_t lx = x0[dx] - x_left;
            const int32_t rx = x1[dx] - x_left;
            const int32_t nx = rx - lx;
            uint32_t sr = 0, sg = 0, sb = 0, sa = 0;
            if (ny == 1) {
                const uint8_t* sp = srow + static_cast<int64_t>(lx) * 4;
                for (int32_t i = 0; i < nx; ++i) {
                    sr += sp[i * 4 + 0];
                    sg += sp[i * 4 + 1];
                    sb += sp[i * 4 + 2];
                    sa += sp[i * 4 + 3];
                }
            } else if (fit_u16) {
                const uint16_t* sp = col_u16 + static_cast<int64_t>(lx) * 4;
                for (int32_t i = 0; i < nx; ++i) {
                    sr += sp[i * 4 + 0];
                    sg += sp[i * 4 + 1];
                    sb += sp[i * 4 + 2];
                    sa += sp[i * 4 + 3];
                }
            } else {
                const uint32_t* sp = col_u32 + static_cast<int64_t>(lx) * 4;
                for (int32_t i = 0; i < nx; ++i) {
                    sr += sp[i * 4 + 0];
                    sg += sp[i * 4 + 1];
                    sb += sp[i * 4 + 2];
                    sa += sp[i * 4 + 3];
                }
            }
            const uint32_t cnt = static_cast<uint32_t>(ny) * static_cast<uint32_t>(nx);
            const int r = static_cast<int>(sr / cnt);
            const int g = static_cast<int>(sg / cnt);
            const int b = static_cast<int>(sb / cnt);
            const int a = static_cast<int>(sa / cnt);
            if (fast_chassis) {
                const bool cut = (a < 128);
                if (cmrow) cmrow[dx] = cut ? 1 : 0;
                uint8_t* dp = drow + static_cast<int64_t>(dx) * 4;
                if (apply_cutout && cut) {
                    dp[0] = c0; dp[1] = c1; dp[2] = c2; dp[3] = c3;
                } else if (is_nodamage && a < 16 && r > 200 && g > 200 && b > 200) {
                    dp[0] = p0; dp[1] = p1; dp[2] = p2; dp[3] = p3;
                } else {
                    dp[0] = static_cast<uint8_t>(r);
                    dp[1] = static_cast<uint8_t>(g);
                    dp[2] = static_cast<uint8_t>(b);
                    dp[3] = alpha_lut[r + g + b];
                }
            } else {
                convert_write_texel(
                    r, g, b, a,
                    mode, is_nodamage, lift_floor, lift_scale, has_tone, tone_k, tone_sat,
                    plain_rgba, pwl_lut, alpha_lut, apply_cutout, cutout_rgba,
                    drow + static_cast<int64_t>(dx) * 4, cmrow ? (cmrow + dx) : nullptr
                );
            }
        }
    }

    cleanup();
    return 0;
}

// Apply per-label 256-entry RGB PaintScale LUTs in place on an RGBA8 wheel atlas.
// Matches dsf_materials.Texturing._wheel_paint_scale bit-for-bit.
DSFF_API int32_t dsff_wheel_paint_scale_apply(
    uint8_t* rgba,
    int32_t h,
    int32_t w,
    const int16_t* label,
    const uint8_t* luts,
    int32_t n_scales
) {
    if (h < 0 || w < 0 || n_scales <= 0) return -2;
    if (h == 0 || w == 0) return 0;
    if (!rgba || !label || !luts) return -2;
    const int64_t n = static_cast<int64_t>(h) * static_cast<int64_t>(w);
    size_t cnt_bytes = 0;
    if (!dsff_mul_size(static_cast<uint64_t>(n_scales), sizeof(int64_t), cnt_bytes)) return -1;
    std::vector<int64_t> counts(static_cast<size_t>(n_scales), 0);
    for (int64_t i = 0; i < n; ++i) {
        const int16_t lbl = label[i];
        if (lbl >= 0 && lbl < n_scales) {
            ++counts[static_cast<size_t>(lbl)];
        }
    }
    int32_t base = 0;
    int64_t best = -1;
    for (int32_t s = 0; s < n_scales; ++s) {
        if (counts[static_cast<size_t>(s)] > best) {
            best = counts[static_cast<size_t>(s)];
            base = s;
        }
    }
    for (int64_t i = 0; i < n; ++i) {
        const int16_t raw = label[i];
        const int32_t lbl = (raw >= 0 && raw < n_scales) ? static_cast<int32_t>(raw) : base;
        const uint8_t* lut = luts + static_cast<int64_t>(lbl) * 256;
        uint8_t* px = rgba + i * 4;
        px[0] = lut[px[0]];
        px[1] = lut[px[1]];
        px[2] = lut[px[2]];
    }
    return 0;
}
