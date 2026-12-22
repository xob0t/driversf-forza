#include "accel.h"

#include <cmath>

#if defined(__SSE2__) || defined(_M_X64) || (defined(_M_IX86_FP) && _M_IX86_FP >= 2) || defined(__wasm_simd128__)
#include <emmintrin.h>
#define DSFF_HAS_SSE2 1
#else
#define DSFF_HAS_SSE2 0
#endif

static inline int32_t find_grid_interval(double x, const double* grid, double inv_dx, int32_t grid_n) {
    if (x <= grid[0]) return -1;
    if (x >= grid[grid_n - 1]) return grid_n - 1;
    int32_t i = static_cast<int32_t>((x - grid[0]) * inv_dx);
    if (i < 0) i = 0;
    else if (i >= grid_n - 1) i = grid_n - 2;
    while (i + 1 < grid_n - 1 && grid[i + 1] <= x) ++i;
    while (i > 0 && grid[i] > x) --i;
    return i;
}

static inline double eval_grid_precomp(
    double x,
    const double* grid,
    int32_t grid_n,
    int32_t i,
    const double* ys,
    const double* slopes
) {
    if (i < 0) return ys[0];
    if (i >= grid_n - 1) return ys[grid_n - 1];
    return slopes[i] * (x - grid[i]) + ys[i];
}

// Single-pass audio loop synthesizer matching engine_sound.render_sweep.
// Returns 0 on success, -2 on invalid inputs (empty src, short grid, non-finite/negative step) without mutating out.
DSFF_API int32_t dsff_sound_sweep_loop(
    const double* bank_rpm,
    int64_t n,
    const double* grid,
    int32_t grid_n,
    const double* xf_grid,
    const double* vol_grid,
    const double* step_grid,
    const double* src,
    int64_t n_src,
    double* out
) {
    if (n <= 0) return 0;
    if (n_src <= 0 || grid_n < 2) return -2;
    double max_step = 0.0;
    for (int32_t i = 0; i < grid_n; ++i) {
        if (!std::isfinite(grid[i]) || !std::isfinite(step_grid[i]) || step_grid[i] < 0.0) return -2;
        if (i > 0 && grid[i] < grid[i - 1]) return -2;
        if (step_grid[i] > max_step) max_step = step_grid[i];
    }
    for (int64_t i = 0; i < n; ++i) {
        if (!std::isfinite(bank_rpm[i])) return -2;
    }
    const double n_src_d = static_cast<double>(n_src);
    const double span = grid[grid_n - 1] - grid[0];
    const double inv_dx = span > 0.0 ? (static_cast<double>(grid_n - 1) / span) : 0.0;

    const int32_t n_seg = grid_n - 1;
    double step_sl_stk[1024], vol_sl_stk[1024], xf_sl_stk[1024];
    double* step_sl = (n_seg <= 1024) ? step_sl_stk : static_cast<double*>(std::malloc(static_cast<size_t>(n_seg) * sizeof(double)));
    double* vol_sl = (n_seg <= 1024) ? vol_sl_stk : static_cast<double*>(std::malloc(static_cast<size_t>(n_seg) * sizeof(double)));
    double* xf_sl = xf_grid
        ? ((n_seg <= 1024) ? xf_sl_stk : static_cast<double*>(std::malloc(static_cast<size_t>(n_seg) * sizeof(double))))
        : nullptr;
    auto free_slopes = [&]() {
        if (step_sl != step_sl_stk) std::free(step_sl);
        if (vol_sl != vol_sl_stk) std::free(vol_sl);
        if (xf_sl && xf_sl != xf_sl_stk) std::free(xf_sl);
    };
    if (!step_sl || !vol_sl || (xf_grid && !xf_sl)) {
        free_slopes();
        return -1;
    }
    for (int32_t i = 0; i < n_seg; ++i) {
        const double dx = grid[i + 1] - grid[i];
        step_sl[i] = (step_grid[i + 1] - step_grid[i]) / dx;
        vol_sl[i] = (vol_grid[i + 1] - vol_grid[i]) / dx;
        if (xf_sl) xf_sl[i] = (xf_grid[i + 1] - xf_grid[i]) / dx;
    }

    if (!std::isfinite(static_cast<double>(n) * max_step)) {
        double check_cum = 0.0;
        for (int64_t i = 0; i < n; ++i) {
            const int32_t gi = find_grid_interval(bank_rpm[i], grid, inv_dx, grid_n);
            check_cum += eval_grid_precomp(bank_rpm[i], grid, grid_n, gi, step_grid, step_sl);
        }
        if (!std::isfinite(check_cum)) {
            free_slopes();
            return -2;
        }
    }

    constexpr double EXACT_LIMIT = 4503599627370496.0;  // 2^52: wrap_base = k * n_src is exact integer
    const bool can_fast_mod = (n_src <= 4503599627370496LL);
    const double g0 = grid[0];
    const double glast = grid[grid_n - 1];
    double cum = 0.0;
    double wrap_base = 0.0;
    int32_t gi = 0;

    auto fast_fmod = [&](double c) -> double {
        if (can_fast_mod && c < EXACT_LIMIT) {
            double pos = c - wrap_base;
            if (pos >= n_src_d) {
                const double nb = wrap_base + n_src_d;
                const double np = c - nb;
                if (np < n_src_d) {
                    wrap_base = nb;
                    return np;
                }
                const double q = std::floor(c / n_src_d);
                wrap_base = q * n_src_d;
                pos = c - wrap_base;
                if (pos >= n_src_d) {
                    wrap_base += n_src_d;
                    pos = c - wrap_base;
                } else if (pos < 0.0) {
                    wrap_base -= n_src_d;
                    pos = c - wrap_base;
                }
            }
            return pos;
        }
        return std::fmod(c, n_src_d);
    };

    auto lookup_gi = [&](double rpm) -> int32_t {
        if (gi >= 0 && gi < n_seg && rpm >= grid[gi] && rpm < grid[gi + 1]) {
            return gi;
        }
        if (rpm <= g0) {
            gi = -1;
            return -1;
        }
        if (rpm >= glast) {
            gi = n_seg;
            return n_seg;
        }
        if (gi >= 0 && gi + 1 < n_seg && rpm >= grid[gi + 1] && rpm < grid[gi + 2]) {
            ++gi;
            return gi;
        }
        if (gi > 0 && gi <= n_seg && rpm >= grid[gi - 1] && rpm < grid[gi]) {
            --gi;
            return gi;
        }
        gi = find_grid_interval(rpm, grid, inv_dx, grid_n);
        return gi;
    };

    if (xf_grid) {
        for (int64_t i = 0; i < n; ++i) {
            const double rpm = bank_rpm[i];
            const int32_t idx = lookup_gi(rpm);
            if (idx < 0) {
                cum += step_grid[0];
                const double xf = xf_grid[0];
                if (!(xf > 0.0)) continue;
                const double pos = fast_fmod(cum);
                if (!(pos >= 0.0 && pos < n_src_d)) continue;
                const int64_t i0 = static_cast<int64_t>(pos);
                const double frac = pos - static_cast<double>(i0);
                const int64_t i1 = (i0 + 1 == n_src) ? 0 : (i0 + 1);
                const double sample = src[i0] * (1.0 - frac) + src[i1] * frac;
                out[i] += (xf * vol_grid[0]) * sample;
            } else if (idx >= n_seg) {
                cum += step_grid[n_seg];
                const double xf = xf_grid[n_seg];
                if (!(xf > 0.0)) continue;
                const double pos = fast_fmod(cum);
                if (!(pos >= 0.0 && pos < n_src_d)) continue;
                const int64_t i0 = static_cast<int64_t>(pos);
                const double frac = pos - static_cast<double>(i0);
                const int64_t i1 = (i0 + 1 == n_src) ? 0 : (i0 + 1);
                const double sample = src[i0] * (1.0 - frac) + src[i1] * frac;
                out[i] += (xf * vol_grid[n_seg]) * sample;
            } else {
                const double dx = rpm - grid[idx];
                cum += step_sl[idx] * dx + step_grid[idx];
                if (xf_grid[idx] <= 0.0 && xf_grid[idx + 1] <= 0.0) continue;
                const double xf = xf_sl[idx] * dx + xf_grid[idx];
                if (!(xf > 0.0)) continue;
                const double pos = fast_fmod(cum);
                if (!(pos >= 0.0 && pos < n_src_d)) continue;
                const int64_t i0 = static_cast<int64_t>(pos);
                const double frac = pos - static_cast<double>(i0);
                const int64_t i1 = (i0 + 1 == n_src) ? 0 : (i0 + 1);
                const double vol = vol_sl[idx] * dx + vol_grid[idx];
                const double sample = src[i0] * (1.0 - frac) + src[i1] * frac;
                out[i] += (xf * vol) * sample;
            }
        }
    } else {
        for (int64_t i = 0; i < n; ++i) {
            const double rpm = bank_rpm[i];
            const int32_t idx = lookup_gi(rpm);
            double vol;
            if (idx < 0) {
                cum += step_grid[0];
                vol = vol_grid[0];
            } else if (idx >= n_seg) {
                cum += step_grid[n_seg];
                vol = vol_grid[n_seg];
            } else {
                const double dx = rpm - grid[idx];
                cum += step_sl[idx] * dx + step_grid[idx];
                vol = vol_sl[idx] * dx + vol_grid[idx];
            }
            const double pos = fast_fmod(cum);
            if (!(pos >= 0.0 && pos < n_src_d)) continue;
            const int64_t i0 = static_cast<int64_t>(pos);
            const double frac = pos - static_cast<double>(i0);
            const int64_t i1 = (i0 + 1 == n_src) ? 0 : (i0 + 1);
            const double sample = src[i0] * (1.0 - frac) + src[i1] * frac;
            out[i] += vol * sample;
        }
    }
    free_slopes();
    return 0;
}

static constexpr int32_t IMA_STEPS[89] = {
    7, 8, 9, 10, 11, 12, 13, 14, 16, 17, 19, 21, 23, 25, 28, 31, 34, 37, 41, 45,
    50, 55, 60, 66, 73, 80, 88, 97, 107, 118, 130, 143, 157, 173, 190, 209, 230,
    253, 279, 307, 337, 371, 408, 449, 494, 544, 598, 658, 724, 796, 876, 963,
    1060, 1166, 1282, 1411, 1552, 1707, 1878, 2066, 2272, 2499, 2749, 3024, 3327,
    3660, 4026, 4428, 4871, 5358, 5894, 6484, 7132, 7845, 8630, 9493, 10442,
    11487, 12635, 13899, 15289, 16818, 18500, 20350, 22385, 24623, 27086, 29794,
    32767
};

static constexpr int32_t IMA_INDEX_ADJ[8] = {-1, -1, -1, -1, 2, 4, 6, 8};

// Division-free exact 3-bit IMA quantization: min(7, (ad * 4) / step).
static inline int32_t ima_quant_mag(int32_t ad, int32_t step) {
    int32_t r = ad << 2;
    const int32_t s4 = step << 2;
    const int32_t s2 = step << 1;
    int32_t mag = 0;
    if (r >= s4) {
        mag = 4;
        r -= s4;
    }
    if (r >= s2) {
        mag |= 2;
        r -= s2;
    }
    if (r >= step) {
        mag |= 1;
    }
    return mag;
}

// Exact bit-for-bit replacement for wwise_bank._encode_blocks.
// x: (n_lanes, 64) int32; start: (n_lanes,) int32
// nibs_out: (n_lanes, 64) int32; end_idx_out: (n_lanes,) int64; err_out: (n_lanes,) float64
DSFF_API void dsff_ima_encode_blocks(
    const int32_t* x,
    const int32_t* start,
    int64_t n_lanes,
    int32_t* nibs_out,
    int64_t* end_idx_out,
    double* err_out
) {
    int64_t l = 0;
#if DSFF_HAS_SSE2
    const __m128i vzero = _mm_setzero_si128();
    const __m128i v1 = _mm_set1_epi32(1);
    const __m128i v2 = _mm_set1_epi32(2);
    const __m128i v3 = _mm_set1_epi32(3);
    const __m128i v4 = _mm_set1_epi32(4);
    const __m128i v8 = _mm_set1_epi32(8);
    const __m128i v88 = _mm_set1_epi32(88);
    const __m128i vneg1 = _mm_set1_epi32(-1);
    for (; l + 4 <= n_lanes; l += 4) {
        const int32_t* r0 = x + (l + 0) * 64;
        const int32_t* r1 = x + (l + 1) * 64;
        const int32_t* r2 = x + (l + 2) * 64;
        const int32_t* r3 = x + (l + 3) * 64;
        int32_t* n0 = nibs_out + (l + 0) * 64;
        int32_t* n1 = nibs_out + (l + 1) * 64;
        int32_t* n2 = nibs_out + (l + 2) * 64;
        int32_t* n3 = nibs_out + (l + 3) * 64;
        __m128i pred = _mm_set_epi32(r3[0], r2[0], r1[0], r0[0]);
        __m128i idx = _mm_set_epi32(start[l + 3], start[l + 2], start[l + 1], start[l + 0]);
        __m128d err01 = _mm_setzero_pd();
        __m128d err23 = _mm_setzero_pd();
        for (int i = 1; i < 64; ++i) {
            alignas(16) int32_t idxa[4];
            _mm_store_si128(reinterpret_cast<__m128i*>(idxa), idx);
            const __m128i step = _mm_set_epi32(
                IMA_STEPS[idxa[3]], IMA_STEPS[idxa[2]], IMA_STEPS[idxa[1]], IMA_STEPS[idxa[0]]
            );
            const __m128i xi = _mm_set_epi32(r3[i], r2[i], r1[i], r0[i]);
            const __m128i d = _mm_sub_epi32(xi, pred);
            const __m128i neg = _mm_srai_epi32(d, 31);
            const __m128i ad = _mm_sub_epi32(_mm_xor_si128(d, neg), neg);
            __m128i rem = _mm_slli_epi32(ad, 2);
            const __m128i s2 = _mm_slli_epi32(step, 1);
            const __m128i s4 = _mm_slli_epi32(step, 2);
            const __m128i s8 = _mm_slli_epi32(step, 3);
            const __m128i b4 = _mm_andnot_si128(_mm_cmpgt_epi32(s4, rem), vneg1);
            rem = _mm_sub_epi32(rem, _mm_and_si128(b4, s4));
            const __m128i b2 = _mm_andnot_si128(_mm_cmpgt_epi32(s2, rem), vneg1);
            rem = _mm_sub_epi32(rem, _mm_and_si128(b2, s2));
            const __m128i b1 = _mm_andnot_si128(_mm_cmpgt_epi32(step, rem), vneg1);
            const __m128i mag = _mm_or_si128(
                _mm_or_si128(_mm_and_si128(b4, v4), _mm_and_si128(b2, v2)),
                _mm_and_si128(b1, v1)
            );
            const __m128i nib = _mm_or_si128(mag, _mm_and_si128(neg, v8));
            alignas(16) int32_t na[4];
            _mm_store_si128(reinterpret_cast<__m128i*>(na), nib);
            n0[i - 1] = na[0];
            n1[i - 1] = na[1];
            n2[i - 1] = na[2];
            n3[i - 1] = na[3];
            __m128i prod = _mm_add_epi32(step, _mm_and_si128(b1, s2));
            prod = _mm_add_epi32(prod, _mm_and_si128(b2, s4));
            prod = _mm_add_epi32(prod, _mm_and_si128(b4, s8));
            const __m128i diff = _mm_srai_epi32(prod, 3);
            const __m128i sdiff = _mm_sub_epi32(_mm_xor_si128(diff, neg), neg);
            pred = _mm_add_epi32(pred, sdiff);
            const __m128i p16 = _mm_packs_epi32(pred, pred);
            pred = _mm_srai_epi32(_mm_unpacklo_epi16(p16, p16), 16);
            const __m128i adj_hi = _mm_slli_epi32(_mm_sub_epi32(mag, v3), 1);
            const __m128i adj = _mm_or_si128(_mm_and_si128(b4, adj_hi), _mm_andnot_si128(b4, vneg1));
            idx = _mm_add_epi32(idx, adj);
            idx = _mm_andnot_si128(_mm_cmpgt_epi32(vzero, idx), idx);
            const __m128i gt88 = _mm_cmpgt_epi32(idx, v88);
            idx = _mm_or_si128(_mm_and_si128(gt88, v88), _mm_andnot_si128(gt88, idx));
            const __m128i ei = _mm_sub_epi32(xi, pred);
            const __m128d e01 = _mm_cvtepi32_pd(ei);
            const __m128d e23 = _mm_cvtepi32_pd(_mm_unpackhi_epi64(ei, ei));
            err01 = _mm_add_pd(err01, _mm_mul_pd(e01, e01));
            err23 = _mm_add_pd(err23, _mm_mul_pd(e23, e23));
        }
        n0[63] = 0;
        n1[63] = 0;
        n2[63] = 0;
        n3[63] = 0;
        alignas(16) int32_t end_i[4];
        _mm_store_si128(reinterpret_cast<__m128i*>(end_i), idx);
        end_idx_out[l + 0] = end_i[0];
        end_idx_out[l + 1] = end_i[1];
        end_idx_out[l + 2] = end_i[2];
        end_idx_out[l + 3] = end_i[3];
        _mm_storeu_pd(err_out + l + 0, err01);
        _mm_storeu_pd(err_out + l + 2, err23);
    }
#endif
    for (; l < n_lanes; ++l) {
        const int32_t* row = x + l * 64;
        int32_t* nibs = nibs_out + l * 64;
        int32_t pred = row[0];
        int32_t idx = start[l];
        double err = 0.0;
        for (int i = 1; i < 64; ++i) {
            const int32_t step = IMA_STEPS[idx];
            const int32_t xi = row[i];
            const int32_t d = xi - pred;
            const int32_t ad = d < 0 ? -d : d;
            const int32_t mag = ima_quant_mag(ad, step);
            const int32_t diff = ((mag * 2 + 1) * step) >> 3;
            if (d < 0) {
                pred -= diff;
                nibs[i - 1] = 8 | mag;
            } else {
                pred += diff;
                nibs[i - 1] = mag;
            }
            if (pred < -32768) pred = -32768;
            else if (pred > 32767) pred = 32767;
            idx += IMA_INDEX_ADJ[mag];
            if (idx < 0) idx = 0;
            else if (idx > 88) idx = 88;
            const double e = static_cast<double>(xi - pred);
            err += e * e;
        }
        nibs[63] = 0;
        end_idx_out[l] = idx;
        err_out[l] = err;
    }
}

// Exact bit-for-bit replacement for wwise_bank.decode_ima_arrays.
// raw: (n_blocks, 36) uint8; out: (n_blocks, 64) int64
DSFF_API void dsff_ima_decode_blocks(
    const uint8_t* raw,
    int64_t n_blocks,
    int64_t* out
) {
    for (int64_t b = 0; b < n_blocks; ++b) {
        const uint8_t* blk = raw + b * 36;
        int64_t* dst = out + b * 64;
        int32_t pred = static_cast<int16_t>(static_cast<uint16_t>(blk[0]) | (static_cast<uint16_t>(blk[1]) << 8));
        int32_t idx = blk[2] > 88 ? 88 : blk[2];
        dst[0] = pred;
        const uint8_t* body = blk + 4;
        for (int i = 0; i < 63; ++i) {
            const uint8_t byte = body[i >> 1];
            const int32_t nib = (i & 1) ? (byte >> 4) : (byte & 0xF);
            const int32_t m = nib & 7;
            const int32_t d = ((m * 2 + 1) * IMA_STEPS[idx]) >> 3;
            pred = (nib & 8) ? (pred - d) : (pred + d);
            if (pred < -32768) pred = -32768;
            else if (pred > 32767) pred = 32767;
            idx += IMA_INDEX_ADJ[m];
            if (idx < 0) idx = 0;
            else if (idx > 88) idx = 88;
            dst[i + 1] = pred;
        }
    }
}

static inline void decode_ima_block_i32(const uint8_t blk[36], int32_t out[64]) {
    int32_t pred = static_cast<int16_t>(static_cast<uint16_t>(blk[0]) | (static_cast<uint16_t>(blk[1]) << 8));
    int32_t idx = blk[2] > 88 ? 88 : blk[2];
    out[0] = pred;
    const uint8_t* body = blk + 4;
    for (int i = 0; i < 63; ++i) {
        const uint8_t byte = body[i >> 1];
        const int32_t nib = (i & 1) ? (byte >> 4) : (byte & 0xF);
        const int32_t m = nib & 7;
        const int32_t d = ((m * 2 + 1) * IMA_STEPS[idx]) >> 3;
        pred = (nib & 8) ? (pred - d) : (pred + d);
        if (pred < -32768) pred = -32768;
        else if (pred > 32767) pred = 32767;
        idx += IMA_INDEX_ADJ[m];
        if (idx < 0) idx = 0;
        else if (idx > 88) idx = 88;
        out[i + 1] = pred;
    }
}

// Exact bit-for-bit replacement for formats/wwise_bank.py:_lookahead_blocks.
// x: (n_blocks, 64) int32; blocks: (n_blocks, 36) uint8 (updated in place);
// lengths: (n_sounds,) int64 (non-negative, sum == n_blocks).
DSFF_API int32_t dsff_ima_lookahead_blocks(
    const int32_t* x,
    uint8_t* blocks,
    int64_t n_blocks,
    const int64_t* lengths,
    int64_t n_sounds
) {
    if (n_blocks < 0 || n_sounds < 0) return -2;
    if (n_blocks == 0) {
        for (int64_t s = 0; s < n_sounds; ++s) {
            if (!lengths || lengths[s] != 0) return -2;
        }
        return 0;
    }
    if (!x || !blocks || (n_sounds > 0 && !lengths)) return -2;

    int64_t sum_len = 0;
    for (int64_t s = 0; s < n_sounds; ++s) {
        if (lengths[s] < 0) return -2;
        sum_len += lengths[s];
    }
    if (sum_len != n_blocks) return -2;

    // Validate starting block indices before mutating blocks.
    for (int64_t b = 0; b < n_blocks; ++b) {
        if (blocks[b * 36 + 2] > 88) return -2;
    }

    int32_t max_diff[89];
    for (int i = 0; i < 89; ++i) {
        max_diff[i] = (15 * IMA_STEPS[i]) >> 3;
    }

    int64_t sound_start = 0;
    for (int64_t s = 0; s < n_sounds; ++s) {
        const int64_t len = lengths[s];
        if (len == 0) continue;
        const int64_t sound_end = sound_start + len;
        const int32_t first_sample = x[sound_start * 64];

        for (int64_t b = sound_start; b < sound_end; ++b) {
            const int32_t* row = x + b * 64;
            uint8_t* blk = blocks + b * 36;

            int32_t need[63];
            for (int i = 0; i < 63; ++i) {
                const int32_t diff_x = row[i + 1] - row[i];
                const int32_t slope = diff_x < 0 ? -diff_x : diff_x;
                int32_t lo = 0, hi = 89;
                while (lo < hi) {
                    const int32_t mid = (lo + hi) >> 1;
                    if (max_diff[mid] < slope) lo = mid + 1;
                    else hi = mid;
                }
                need[i] = lo > 88 ? 88 : lo;
            }
            for (int i = 61; i >= 0; --i) {
                const int32_t req = need[i + 1] - 8;
                if (req > need[i]) need[i] = req;
            }

            uint8_t trial[36];
            std::memcpy(trial, blk, 36);
            int32_t idx = static_cast<int32_t>(blk[2]);
            if (need[0] > idx) idx = need[0];
            trial[2] = static_cast<uint8_t>(idx);
            int32_t pred = row[0];
            for (int i = 1; i < 64; ++i) {
                const int32_t delta = row[i] - pred;
                const int32_t ad = delta < 0 ? -delta : delta;
                int32_t mag = ima_quant_mag(ad, IMA_STEPS[idx]);
                if (i < 63 && need[i] != 0) {
                    const int32_t diff_idx = need[i] - idx;
                    int32_t req_mag;
                    if (diff_idx <= -1) req_mag = 0;
                    else if (diff_idx <= 2) req_mag = 4;
                    else if (diff_idx <= 4) req_mag = 5;
                    else if (diff_idx <= 6) req_mag = 6;
                    else req_mag = 7;
                    if (req_mag > mag) mag = req_mag;
                }
                const int32_t change = ((mag * 2 + 1) * IMA_STEPS[idx]) >> 3;
                pred = (delta < 0) ? (pred - change) : (pred + change);
                if (pred < -32768) pred = -32768;
                else if (pred > 32767) pred = 32767;
                idx += IMA_INDEX_ADJ[mag];
                if (idx < 0) idx = 0;
                else if (idx > 88) idx = 88;
                const uint8_t nib = static_cast<uint8_t>(mag | (delta < 0 ? 8 : 0));
                const int byte = 4 + ((i - 1) >> 1);
                if (i & 1) trial[byte] = nib;
                else trial[byte] |= static_cast<uint8_t>(nib << 4);
            }

            int32_t old_dec[64], new_dec[64];
            decode_ima_block_i32(blk, old_dec);
            decode_ima_block_i32(trial, new_dec);

            int64_t old_sse = 0, new_sse = 0;
            int32_t old_max = 0, new_max = 0;
            for (int i = 0; i < 64; ++i) {
                const int32_t ea = old_dec[i] - row[i];
                const int32_t eb = new_dec[i] - row[i];
                const int32_t aea = ea < 0 ? -ea : ea;
                const int32_t aeb = eb < 0 ? -eb : eb;
                old_sse += static_cast<int64_t>(ea) * ea;
                new_sse += static_cast<int64_t>(eb) * eb;
                if (aea > old_max) old_max = aea;
                if (aeb > new_max) new_max = aeb;
            }
            bool better = (new_sse < old_sse) && (new_max <= old_max);
            if (better && b == sound_end - 1) {
                const int32_t new_step = new_dec[63] - first_sample;
                const int32_t old_step = old_dec[63] - first_sample;
                const int32_t anew = new_step < 0 ? -new_step : new_step;
                const int32_t aold = old_step < 0 ? -old_step : old_step;
                if (anew > aold) better = false;
            }
            if (better) {
                std::memcpy(blk, trial, 36);
            }
        }
        sound_start = sound_end;
    }
    return 0;
}

namespace {

struct ImaNearTable {
    int32_t cands[89][7];
    int32_t len[89];
    constexpr ImaNearTable() : cands{}, len{} {
        constexpr int32_t deltas[7] = {-8, -4, -2, 0, 2, 4, 8};
        for (int i = 0; i < 89; ++i) {
            int n = 0;
            int prev = -1;
            for (int k = 0; k < 7; ++k) {
                int v = i + deltas[k];
                if (v < 0) v = 0;
                else if (v > 88) v = 88;
                if (v != prev) {
                    cands[i][n++] = v;
                    prev = v;
                }
            }
            len[i] = n;
        }
    }
};

static constexpr ImaNearTable IMA_NEAR{};

// Score 4 starting indices on the SAME 64-sample block (SSE2), without writing nibbles.
#if DSFF_HAS_SSE2
static inline void ima_score_4cands_sse2(
    const int32_t row[64],
    const int32_t c0,
    const int32_t c1,
    const int32_t c2,
    const int32_t c3,
    int32_t end_out[4],
    double err_out[4]
) {
    const __m128i vzero = _mm_setzero_si128();
    const __m128i v1 = _mm_set1_epi32(1);
    const __m128i v2 = _mm_set1_epi32(2);
    const __m128i v3 = _mm_set1_epi32(3);
    const __m128i v4 = _mm_set1_epi32(4);
    const __m128i v88 = _mm_set1_epi32(88);
    const __m128i vneg1 = _mm_set1_epi32(-1);
    __m128i pred = _mm_set1_epi32(row[0]);
    __m128i idx = _mm_set_epi32(c3, c2, c1, c0);
    __m128d err01 = _mm_setzero_pd();
    __m128d err23 = _mm_setzero_pd();
    for (int i = 1; i < 64; ++i) {
        alignas(16) int32_t idxa[4];
        _mm_store_si128(reinterpret_cast<__m128i*>(idxa), idx);
        const __m128i step = _mm_set_epi32(
            IMA_STEPS[idxa[3]], IMA_STEPS[idxa[2]], IMA_STEPS[idxa[1]], IMA_STEPS[idxa[0]]
        );
        const __m128i xi = _mm_set1_epi32(row[i]);
        const __m128i d = _mm_sub_epi32(xi, pred);
        const __m128i neg = _mm_srai_epi32(d, 31);
        const __m128i ad = _mm_sub_epi32(_mm_xor_si128(d, neg), neg);
        __m128i rem = _mm_slli_epi32(ad, 2);
        const __m128i s2 = _mm_slli_epi32(step, 1);
        const __m128i s4 = _mm_slli_epi32(step, 2);
        const __m128i s8 = _mm_slli_epi32(step, 3);
        const __m128i b4 = _mm_andnot_si128(_mm_cmpgt_epi32(s4, rem), vneg1);
        rem = _mm_sub_epi32(rem, _mm_and_si128(b4, s4));
        const __m128i b2 = _mm_andnot_si128(_mm_cmpgt_epi32(s2, rem), vneg1);
        rem = _mm_sub_epi32(rem, _mm_and_si128(b2, s2));
        const __m128i b1 = _mm_andnot_si128(_mm_cmpgt_epi32(step, rem), vneg1);
        const __m128i mag = _mm_or_si128(
            _mm_or_si128(_mm_and_si128(b4, v4), _mm_and_si128(b2, v2)),
            _mm_and_si128(b1, v1)
        );
        __m128i prod = _mm_add_epi32(step, _mm_and_si128(b1, s2));
        prod = _mm_add_epi32(prod, _mm_and_si128(b2, s4));
        prod = _mm_add_epi32(prod, _mm_and_si128(b4, s8));
        const __m128i diff = _mm_srai_epi32(prod, 3);
        const __m128i sdiff = _mm_sub_epi32(_mm_xor_si128(diff, neg), neg);
        pred = _mm_add_epi32(pred, sdiff);
        const __m128i p16 = _mm_packs_epi32(pred, pred);
        pred = _mm_srai_epi32(_mm_unpacklo_epi16(p16, p16), 16);
        const __m128i adj_hi = _mm_slli_epi32(_mm_sub_epi32(mag, v3), 1);
        const __m128i adj = _mm_or_si128(_mm_and_si128(b4, adj_hi), _mm_andnot_si128(b4, vneg1));
        idx = _mm_add_epi32(idx, adj);
        idx = _mm_andnot_si128(_mm_cmpgt_epi32(vzero, idx), idx);
        const __m128i gt88 = _mm_cmpgt_epi32(idx, v88);
        idx = _mm_or_si128(_mm_and_si128(gt88, v88), _mm_andnot_si128(gt88, idx));
        const __m128i ei = _mm_sub_epi32(xi, pred);
        const __m128d e01 = _mm_cvtepi32_pd(ei);
        const __m128d e23 = _mm_cvtepi32_pd(_mm_unpackhi_epi64(ei, ei));
        err01 = _mm_add_pd(err01, _mm_mul_pd(e01, e01));
        err23 = _mm_add_pd(err23, _mm_mul_pd(e23, e23));
    }
    alignas(16) int32_t end_i[4];
    _mm_store_si128(reinterpret_cast<__m128i*>(end_i), idx);
    end_out[0] = end_i[0];
    end_out[1] = end_i[1];
    end_out[2] = end_i[2];
    end_out[3] = end_i[3];
    _mm_storeu_pd(err_out + 0, err01);
    _mm_storeu_pd(err_out + 2, err23);
}
#endif

static inline void ima_score_1cand(const int32_t row[64], int32_t start, int32_t& end_out, double& err_out) {
    int32_t pred = row[0];
    int32_t idx = start;
    double err = 0.0;
    for (int i = 1; i < 64; ++i) {
        const int32_t step = IMA_STEPS[idx];
        const int32_t xi = row[i];
        const int32_t d = xi - pred;
        const int32_t ad = d < 0 ? -d : d;
        const int32_t mag = ima_quant_mag(ad, step);
        const int32_t diff = ((mag * 2 + 1) * step) >> 3;
        pred = (d < 0) ? (pred - diff) : (pred + diff);
        if (pred < -32768) pred = -32768;
        else if (pred > 32767) pred = 32767;
        idx += IMA_INDEX_ADJ[mag];
        if (idx < 0) idx = 0;
        else if (idx > 88) idx = 88;
        const double e = static_cast<double>(xi - pred);
        err += e * e;
    }
    end_out = idx;
    err_out = err;
}

static inline void ima_pack_1block(const int32_t row[64], int32_t start, uint8_t blk[36]) {
    const uint16_t p0 = static_cast<uint16_t>(static_cast<int16_t>(row[0]));
    blk[0] = static_cast<uint8_t>(p0 & 0xFFu);
    blk[1] = static_cast<uint8_t>((p0 >> 8) & 0xFFu);
    blk[2] = static_cast<uint8_t>(start);
    blk[3] = 0;
    int32_t pred = row[0];
    int32_t idx = start;
    for (int i = 1; i < 64; ++i) {
        const int32_t step = IMA_STEPS[idx];
        const int32_t xi = row[i];
        const int32_t d = xi - pred;
        const int32_t ad = d < 0 ? -d : d;
        const int32_t mag = ima_quant_mag(ad, step);
        const int32_t diff = ((mag * 2 + 1) * step) >> 3;
        uint8_t nib;
        if (d < 0) {
            pred -= diff;
            nib = static_cast<uint8_t>(8 | mag);
        } else {
            pred += diff;
            nib = static_cast<uint8_t>(mag);
        }
        if (pred < -32768) pred = -32768;
        else if (pred > 32767) pred = 32767;
        idx += IMA_INDEX_ADJ[mag];
        if (idx < 0) idx = 0;
        else if (idx > 88) idx = 88;
        const int byte = 4 + ((i - 1) >> 1);
        if (i & 1) blk[byte] = nib;
        else blk[byte] |= static_cast<uint8_t>(nib << 4);
    }
}

}  // namespace

// Exact fused C++17+SSE2 replacement for formats/wwise_bank.py:encode_ima_many (including optional lookahead).
// x: (n_blocks, 64) int32 (clamped to [-32768, 32767]); lengths: (n_sounds,) int64 (sum == n_blocks);
// out_blocks: (n_blocks, 36) uint8.
DSFF_API int32_t dsff_ima_encode_many(
    const int32_t* x,
    int64_t n_blocks,
    const int64_t* lengths,
    int64_t n_sounds,
    int32_t lookahead,
    uint8_t* out_blocks
) {
    if (n_blocks < 0 || n_sounds < 0) return -2;
    if (n_blocks == 0) {
        for (int64_t s = 0; s < n_sounds; ++s) {
            if (!lengths || lengths[s] != 0) return -2;
        }
        return 0;
    }
    if (!x || !out_blocks || (n_sounds > 0 && !lengths)) return -2;

    int64_t sum_len = 0;
    for (int64_t s = 0; s < n_sounds; ++s) {
        if (lengths[s] < 0) return -2;
        sum_len += lengths[s];
    }
    if (sum_len != n_blocks) return -2;

    int64_t sound_start = 0;
    for (int64_t s = 0; s < n_sounds; ++s) {
        const int64_t len = lengths[s];
        if (len == 0) continue;
        const int64_t sound_end = sound_start + len;
        int32_t prev_end = -1;

        for (int64_t b = sound_start; b < sound_end; ++b) {
            const int32_t* row = x + b * 64;
            int32_t best_c = 0;
            int32_t best_end = 0;
            double best_err = 1e300;
            bool have_best = false;

            if (prev_end < 0) {
                int32_t c = 0;
#if DSFF_HAS_SSE2
                for (; c + 4 <= 89; c += 4) {
                    int32_t ends[4];
                    double errs[4];
                    ima_score_4cands_sse2(row, c, c + 1, c + 2, c + 3, ends, errs);
                    for (int k = 0; k < 4; ++k) {
                        if (!have_best || errs[k] < best_err) {
                            have_best = true;
                            best_err = errs[k];
                            best_end = ends[k];
                            best_c = c + k;
                        }
                    }
                }
#endif
                for (; c < 89; ++c) {
                    int32_t end_i;
                    double err_i;
                    ima_score_1cand(row, c, end_i, err_i);
                    if (!have_best || err_i < best_err) {
                        have_best = true;
                        best_err = err_i;
                        best_end = end_i;
                        best_c = c;
                    }
                }
            } else {
                const int32_t* cands = IMA_NEAR.cands[prev_end];
                const int32_t nc = IMA_NEAR.len[prev_end];
                int32_t k = 0;
#if DSFF_HAS_SSE2
                if (nc >= 4) {
                    int32_t ends[4];
                    double errs[4];
                    ima_score_4cands_sse2(row, cands[0], cands[1], cands[2], cands[3], ends, errs);
                    for (int j = 0; j < 4; ++j) {
                        if (!have_best || errs[j] < best_err) {
                            have_best = true;
                            best_err = errs[j];
                            best_end = ends[j];
                            best_c = cands[j];
                        }
                    }
                    k = 4;
                }
                if (nc > 4) {
                    // Evaluate remaining 1..3 candidates in one SSE2 batch (padding lane slots with last cand).
                    const int32_t c0 = cands[4];
                    const int32_t c1 = (nc > 5) ? cands[5] : c0;
                    const int32_t c2 = (nc > 6) ? cands[6] : c1;
                    int32_t ends[4];
                    double errs[4];
                    ima_score_4cands_sse2(row, c0, c1, c2, c2, ends, errs);
                    const int32_t rem = nc - 4;
                    for (int j = 0; j < rem; ++j) {
                        if (!have_best || errs[j] < best_err) {
                            have_best = true;
                            best_err = errs[j];
                            best_end = ends[j];
                            best_c = cands[4 + j];
                        }
                    }
                    k = nc;
                }
#endif
                for (; k < nc; ++k) {
                    int32_t end_i;
                    double err_i;
                    ima_score_1cand(row, cands[k], end_i, err_i);
                    if (!have_best || err_i < best_err) {
                        have_best = true;
                        best_err = err_i;
                        best_end = end_i;
                        best_c = cands[k];
                    }
                }
            }
            prev_end = best_end;
            ima_pack_1block(row, best_c, out_blocks + b * 36);
        }
        sound_start = sound_end;
    }

    if (lookahead) {
        return dsff_ima_lookahead_blocks(x, out_blocks, n_blocks, lengths, n_sounds);
    }
    return 0;
}
