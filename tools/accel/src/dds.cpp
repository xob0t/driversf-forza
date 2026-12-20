#include "accel.h"

#include <algorithm>
#include <cmath>

#if defined(__SSE2__) || defined(_M_X64) || (defined(_M_IX86_FP) && _M_IX86_FP >= 2) || defined(__wasm_simd128__)
#include <emmintrin.h>
#define DSFF_DDS_SSE2 1
#else
#define DSFF_DDS_SSE2 0
#endif

namespace {

// Exact RGB565 quantization LUTs: (v * 31 + 127) / 255 and (v * 63 + 127) / 255 for v in 0..255.
struct QuantLuts {
    uint8_t q5[256];
    uint8_t q6[256];
    constexpr QuantLuts() : q5{}, q6{} {
        for (int v = 0; v < 256; ++v) {
            q5[v] = static_cast<uint8_t>((v * 31 + 127) / 255);
            q6[v] = static_cast<uint8_t>((v * 63 + 127) / 255);
        }
    }
};

static constexpr QuantLuts QUANT_LUTS{};

// Exact IEEE-754 round-half-to-even for (15 * a + b) / 16.0 where a, b in [0, 255].
// Verified across all 65,536 (a, b) pairs against np.clip(np.rint(a - (a - b) / 16.0), 0, 255).
static inline int inset_round_even(int a, int b) {
    const int n = 15 * a + b;
    return (n + 7 + ((n >> 4) & 1)) >> 4;
}

}  // namespace

static inline void encode_colour_block_16(const uint8_t rgb[16][3], uint8_t out[8]) {
    int lo[3] = {255, 255, 255};
    int hi[3] = {0, 0, 0};
    int sums[3] = {0, 0, 0};
    for (int i = 0; i < 16; ++i) {
        const int r = rgb[i][0], g = rgb[i][1], b = rgb[i][2];
        if (r < lo[0]) lo[0] = r;
        if (r > hi[0]) hi[0] = r;
        sums[0] += r;
        if (g < lo[1]) lo[1] = g;
        if (g > hi[1]) hi[1] = g;
        sums[1] += g;
        if (b < lo[2]) lo[2] = b;
        if (b > hi[2]) hi[2] = b;
        sums[2] += b;
    }

    // Fast path for uniform blocks: c0 == c1 and all 16 selector bits are 0.
    if (lo[0] == hi[0] && lo[1] == hi[1] && lo[2] == hi[2]) {
        const int c0 = (static_cast<int>(QUANT_LUTS.q5[lo[0]]) << 11) |
                       (static_cast<int>(QUANT_LUTS.q6[lo[1]]) << 5) |
                       static_cast<int>(QUANT_LUTS.q5[lo[2]]);
        const uint8_t b0 = static_cast<uint8_t>(c0 & 0xFF);
        const uint8_t b1 = static_cast<uint8_t>((c0 >> 8) & 0xFF);
        out[0] = b0;
        out[1] = b1;
        out[2] = b0;
        out[3] = b1;
        out[4] = 0;
        out[5] = 0;
        out[6] = 0;
        out[7] = 0;
        return;
    }

    int axis = 0;
    int span = hi[0] - lo[0];
    if (hi[1] - lo[1] > span) {
        span = hi[1] - lo[1];
        axis = 1;
    }
    if (hi[2] - lo[2] > span) {
        axis = 2;
    }

    int dot[3] = {0, 0, 0};
    for (int i = 0; i < 16; ++i) {
        const int a = rgb[i][axis];
        dot[0] += a * rgb[i][0];
        dot[1] += a * rgb[i][1];
        dot[2] += a * rgb[i][2];
    }

    int e0[3], e1[3];
    for (int c = 0; c < 3; ++c) {
        const int cov16 = 16 * dot[c] - sums[axis] * sums[c];
        const bool flip = (cov16 < 0) && (c != axis);
        const int a = flip ? lo[c] : hi[c];
        const int b = flip ? hi[c] : lo[c];
        e0[c] = inset_round_even(a, b);
        e1[c] = inset_round_even(b, a);
    }

    int c0 = (static_cast<int>(QUANT_LUTS.q5[e0[0]]) << 11) |
             (static_cast<int>(QUANT_LUTS.q6[e0[1]]) << 5) |
             static_cast<int>(QUANT_LUTS.q5[e0[2]]);
    int c1 = (static_cast<int>(QUANT_LUTS.q5[e1[0]]) << 11) |
             (static_cast<int>(QUANT_LUTS.q6[e1[1]]) << 5) |
             static_cast<int>(QUANT_LUTS.q5[e1[2]]);
    if (c0 < c1) {
        int tmp = c0;
        c0 = c1;
        c1 = tmp;
    }

    uint32_t bits = 0;
    if (c0 != c1) {
        const int r0 = (c0 >> 11) & 31, g0 = (c0 >> 5) & 63, b0 = c0 & 31;
        const int r1 = (c1 >> 11) & 31, g1 = (c1 >> 5) & 63, b1 = c1 & 31;
        const int p0[3] = {(r0 << 3) | (r0 >> 2), (g0 << 2) | (g0 >> 4), (b0 << 3) | (b0 >> 2)};
        const int p1[3] = {(r1 << 3) | (r1 >> 2), (g1 << 2) | (g1 >> 4), (b1 << 3) | (b1 >> 2)};
        const int pal[4][3] = {
            {p0[0], p0[1], p0[2]},
            {p1[0], p1[1], p1[2]},
            {(2 * p0[0] + p1[0]) / 3, (2 * p0[1] + p1[1]) / 3, (2 * p0[2] + p1[2]) / 3},
            {(p0[0] + 2 * p1[0]) / 3, (p0[1] + 2 * p1[1]) / 3, (p0[2] + 2 * p1[2]) / 3},
        };
#if DSFF_DDS_SSE2
        const __m128i rg_pal0 = _mm_set1_epi32((pal[0][1] << 16) | pal[0][0]);
        const __m128i b_pal0 = _mm_set1_epi32(pal[0][2]);
        const __m128i rg_pal1 = _mm_set1_epi32((pal[1][1] << 16) | pal[1][0]);
        const __m128i b_pal1 = _mm_set1_epi32(pal[1][2]);
        const __m128i rg_pal2 = _mm_set1_epi32((pal[2][1] << 16) | pal[2][0]);
        const __m128i b_pal2 = _mm_set1_epi32(pal[2][2]);
        const __m128i rg_pal3 = _mm_set1_epi32((pal[3][1] << 16) | pal[3][0]);
        const __m128i b_pal3 = _mm_set1_epi32(pal[3][2]);
        const __m128i vk1 = _mm_set1_epi32(1);
        const __m128i vk2 = _mm_set1_epi32(2);
        const __m128i vk3 = _mm_set1_epi32(3);
        for (int g = 0; g < 16; g += 4) {
            const __m128i rg_pix = _mm_set_epi16(
                static_cast<short>(rgb[g + 3][1]), static_cast<short>(rgb[g + 3][0]),
                static_cast<short>(rgb[g + 2][1]), static_cast<short>(rgb[g + 2][0]),
                static_cast<short>(rgb[g + 1][1]), static_cast<short>(rgb[g + 1][0]),
                static_cast<short>(rgb[g + 0][1]), static_cast<short>(rgb[g + 0][0])
            );
            const __m128i b_pix = _mm_set_epi16(
                0, static_cast<short>(rgb[g + 3][2]),
                0, static_cast<short>(rgb[g + 2][2]),
                0, static_cast<short>(rgb[g + 1][2]),
                0, static_cast<short>(rgb[g + 0][2])
            );
            __m128i drg = _mm_sub_epi16(rg_pix, rg_pal0);
            __m128i db = _mm_sub_epi16(b_pix, b_pal0);
            __m128i best_d = _mm_add_epi32(_mm_madd_epi16(drg, drg), _mm_madd_epi16(db, db));
            __m128i best_k = _mm_setzero_si128();

            drg = _mm_sub_epi16(rg_pix, rg_pal1);
            db = _mm_sub_epi16(b_pix, b_pal1);
            __m128i dk = _mm_add_epi32(_mm_madd_epi16(drg, drg), _mm_madd_epi16(db, db));
            __m128i cmp = _mm_cmpgt_epi32(best_d, dk);
            best_d = _mm_or_si128(_mm_and_si128(cmp, dk), _mm_andnot_si128(cmp, best_d));
            best_k = _mm_or_si128(_mm_and_si128(cmp, vk1), _mm_andnot_si128(cmp, best_k));

            drg = _mm_sub_epi16(rg_pix, rg_pal2);
            db = _mm_sub_epi16(b_pix, b_pal2);
            dk = _mm_add_epi32(_mm_madd_epi16(drg, drg), _mm_madd_epi16(db, db));
            cmp = _mm_cmpgt_epi32(best_d, dk);
            best_d = _mm_or_si128(_mm_and_si128(cmp, dk), _mm_andnot_si128(cmp, best_d));
            best_k = _mm_or_si128(_mm_and_si128(cmp, vk2), _mm_andnot_si128(cmp, best_k));

            drg = _mm_sub_epi16(rg_pix, rg_pal3);
            db = _mm_sub_epi16(b_pix, b_pal3);
            dk = _mm_add_epi32(_mm_madd_epi16(drg, drg), _mm_madd_epi16(db, db));
            cmp = _mm_cmpgt_epi32(best_d, dk);
            best_k = _mm_or_si128(_mm_and_si128(cmp, vk3), _mm_andnot_si128(cmp, best_k));

            alignas(16) int32_t ks[4];
            _mm_store_si128(reinterpret_cast<__m128i*>(ks), best_k);
            const uint32_t packed = static_cast<uint32_t>(ks[0]) |
                                    (static_cast<uint32_t>(ks[1]) << 2) |
                                    (static_cast<uint32_t>(ks[2]) << 4) |
                                    (static_cast<uint32_t>(ks[3]) << 6);
            bits |= packed << (2 * g);
        }
#else
        for (int i = 0; i < 16; ++i) {
            const int pr = rgb[i][0], pg = rgb[i][1], pb = rgb[i][2];
            int best_k = 0;
            int dr = pr - pal[0][0], dg = pg - pal[0][1], db = pb - pal[0][2];
            int best_d = dr * dr + dg * dg + db * db;
            for (int k = 1; k < 4; ++k) {
                dr = pr - pal[k][0];
                dg = pg - pal[k][1];
                db = pb - pal[k][2];
                const int d = dr * dr + dg * dg + db * db;
                if (d < best_d) {
                    best_d = d;
                    best_k = k;
                }
            }
            bits |= static_cast<uint32_t>(best_k) << (2 * i);
        }
#endif
    }

    out[0] = static_cast<uint8_t>(c0 & 0xFF);
    out[1] = static_cast<uint8_t>((c0 >> 8) & 0xFF);
    out[2] = static_cast<uint8_t>(c1 & 0xFF);
    out[3] = static_cast<uint8_t>((c1 >> 8) & 0xFF);
    out[4] = static_cast<uint8_t>(bits & 0xFF);
    out[5] = static_cast<uint8_t>((bits >> 8) & 0xFF);
    out[6] = static_cast<uint8_t>((bits >> 16) & 0xFF);
    out[7] = static_cast<uint8_t>((bits >> 24) & 0xFF);
}

static inline void encode_alpha_block_16(const uint8_t alpha[16], uint8_t out[8]) {
    int a0 = alpha[0], a1 = alpha[0];
    for (int i = 1; i < 16; ++i) {
        if (alpha[i] > a0) a0 = alpha[i];
        if (alpha[i] < a1) a1 = alpha[i];
    }
    uint64_t bits = 0;
    if (a0 != a1) {
        const int pal[8] = {
            a0,
            a1,
            (6 * a0 + 1 * a1) / 7,
            (5 * a0 + 2 * a1) / 7,
            (4 * a0 + 3 * a1) / 7,
            (3 * a0 + 4 * a1) / 7,
            (2 * a0 + 5 * a1) / 7,
            (1 * a0 + 6 * a1) / 7,
        };
#if DSFF_DDS_SSE2
        const __m128i va = _mm_loadu_si128(reinterpret_cast<const __m128i*>(alpha));
        const __m128i vsign = _mm_set1_epi8(static_cast<char>(0x80));
        const __m128i vp0 = _mm_set1_epi8(static_cast<char>(pal[0]));
        __m128i best_d = _mm_xor_si128(_mm_or_si128(_mm_subs_epu8(va, vp0), _mm_subs_epu8(vp0, va)), vsign);
        __m128i best_k = _mm_setzero_si128();
        for (int k = 1; k < 8; ++k) {
            const __m128i vpk = _mm_set1_epi8(static_cast<char>(pal[k]));
            const __m128i dk = _mm_xor_si128(_mm_or_si128(_mm_subs_epu8(va, vpk), _mm_subs_epu8(vpk, va)), vsign);
            const __m128i cmp = _mm_cmpgt_epi8(best_d, dk);
            best_d = _mm_or_si128(_mm_and_si128(cmp, dk), _mm_andnot_si128(cmp, best_d));
            best_k = _mm_or_si128(_mm_and_si128(cmp, _mm_set1_epi8(static_cast<char>(k))), _mm_andnot_si128(cmp, best_k));
        }
        alignas(16) uint8_t ks[16];
        _mm_store_si128(reinterpret_cast<__m128i*>(ks), best_k);
        for (int i = 0; i < 16; ++i) {
            bits |= static_cast<uint64_t>(ks[i]) << (3 * i);
        }
#else
        for (int i = 0; i < 16; ++i) {
            const int v = alpha[i];
            int best_k = 0;
            int best_d = std::abs(v - pal[0]);
            for (int k = 1; k < 8; ++k) {
                const int d = std::abs(v - pal[k]);
                if (d < best_d) {
                    best_d = d;
                    best_k = k;
                }
            }
            bits |= static_cast<uint64_t>(best_k) << (3 * i);
        }
#endif
    }
    out[0] = static_cast<uint8_t>(a0);
    out[1] = static_cast<uint8_t>(a1);
    for (int i = 0; i < 6; ++i) {
        out[2 + i] = static_cast<uint8_t>((bits >> (8 * i)) & 0xFF);
    }
}

DSFF_API void dsff_dds_colour_blocks(const uint8_t* px_rgb, int64_t n_blocks, uint8_t* out) {
    for (int64_t b = 0; b < n_blocks; ++b) {
        const uint8_t* src = px_rgb + b * 48;
        uint8_t rgb[16][3];
        std::memcpy(rgb, src, 48);
        encode_colour_block_16(rgb, out + b * 8);
    }
}

DSFF_API void dsff_dds_alpha_blocks(const uint8_t* alpha, int64_t n_blocks, uint8_t* out) {
    for (int64_t b = 0; b < n_blocks; ++b) {
        encode_alpha_block_16(alpha + b * 16, out + b * 8);
    }
}

DSFF_API void dsff_dds_encode_dxt1(const uint8_t* rgba, int32_t width, int32_t height, uint8_t* out) {
    const int32_t bx_n = width / 4;
    const int32_t by_n = height / 4;
    const int64_t stride = static_cast<int64_t>(width) * 4;
    int64_t blk = 0;
    for (int32_t by = 0; by < by_n; ++by) {
        for (int32_t bx = 0; bx < bx_n; ++bx) {
            uint8_t rgb[16][3];
            int idx = 0;
            for (int r = 0; r < 4; ++r) {
                const uint8_t* row = rgba + (static_cast<int64_t>(by) * 4 + r) * stride + static_cast<int64_t>(bx) * 16;
                for (int c = 0; c < 4; ++c) {
                    rgb[idx][0] = row[c * 4 + 0];
                    rgb[idx][1] = row[c * 4 + 1];
                    rgb[idx][2] = row[c * 4 + 2];
                    ++idx;
                }
            }
            encode_colour_block_16(rgb, out + blk * 8);
            ++blk;
        }
    }
}

DSFF_API void dsff_dds_encode_dxt5(const uint8_t* rgba, int32_t width, int32_t height, uint8_t* out) {
    const int32_t bx_n = width / 4;
    const int32_t by_n = height / 4;
    const int64_t stride = static_cast<int64_t>(width) * 4;
    int64_t blk = 0;
    for (int32_t by = 0; by < by_n; ++by) {
        for (int32_t bx = 0; bx < bx_n; ++bx) {
            uint8_t rgb[16][3];
            uint8_t alpha[16];
            int idx = 0;
            for (int r = 0; r < 4; ++r) {
                const uint8_t* row = rgba + (static_cast<int64_t>(by) * 4 + r) * stride + static_cast<int64_t>(bx) * 16;
                for (int c = 0; c < 4; ++c) {
                    rgb[idx][0] = row[c * 4 + 0];
                    rgb[idx][1] = row[c * 4 + 1];
                    rgb[idx][2] = row[c * 4 + 2];
                    alpha[idx] = row[c * 4 + 3];
                    ++idx;
                }
            }
            uint8_t* dst = out + blk * 16;
            encode_alpha_block_16(alpha, dst);
            encode_colour_block_16(rgb, dst + 8);
            ++blk;
        }
    }
}

// Exact bit-for-bit match with xds.decode_rgba (DXT1 and DXT5; DXT3/ATI2 read as DXT5).
DSFF_API void dsff_dds_decode_rgba(
    const uint8_t* blocks,
    int32_t width,
    int32_t height,
    int32_t is_dxt5,
    uint8_t* out_rgba
) {
    if (width <= 0 || height <= 0) return;
    static const uint8_t lut5[32] = {
        0, 8, 16, 24, 32, 41, 49, 57, 65, 74, 82, 90, 98, 106, 115, 123,
        131, 139, 148, 156, 164, 172, 180, 189, 197, 205, 213, 222, 230, 238, 246, 255
    };
    static const uint8_t lut6[64] = {
        0, 4, 8, 12, 16, 20, 24, 28, 32, 36, 40, 44, 48, 52, 56, 60,
        64, 68, 72, 76, 80, 85, 89, 93, 97, 101, 105, 109, 113, 117, 121, 125,
        129, 133, 137, 141, 145, 149, 153, 157, 161, 165, 170, 174, 178, 182, 186, 190,
        194, 198, 202, 206, 210, 214, 218, 222, 226, 230, 234, 238, 242, 246, 250, 255
    };
    const int32_t blocks_w = (width + 3) / 4 > 0 ? (width + 3) / 4 : 1;
    const int32_t blocks_h = (height + 3) / 4 > 0 ? (height + 3) / 4 : 1;
    const int32_t block_size = is_dxt5 ? 16 : 8;
    const int64_t row_stride = static_cast<int64_t>(width) * 4;

    for (int32_t by = 0; by < blocks_h; ++by) {
        const int32_t py_base = by * 4;
        const int32_t r_max = (py_base + 4 <= height) ? 4 : (height - py_base);
        for (int32_t bx = 0; bx < blocks_w; ++bx) {
            const uint8_t* blk = blocks + (static_cast<int64_t>(by) * blocks_w + bx) * block_size;
            const uint8_t* cb = is_dxt5 ? (blk + 8) : blk;
            const uint16_t c0 = static_cast<uint16_t>(cb[0]) | (static_cast<uint16_t>(cb[1]) << 8);
            const uint16_t c1 = static_cast<uint16_t>(cb[2]) | (static_cast<uint16_t>(cb[3]) << 8);
            const uint32_t idx =
                static_cast<uint32_t>(cb[4]) |
                (static_cast<uint32_t>(cb[5]) << 8) |
                (static_cast<uint32_t>(cb[6]) << 16) |
                (static_cast<uint32_t>(cb[7]) << 24);
            const uint32_t r0 = lut5[(c0 >> 11) & 31];
            const uint32_t g0 = lut6[(c0 >> 5) & 63];
            const uint32_t b0 = lut5[c0 & 31];
            const uint32_t r1 = lut5[(c1 >> 11) & 31];
            const uint32_t g1 = lut6[(c1 >> 5) & 63];
            const uint32_t b1 = lut5[c1 & 31];
            uint8_t pal[4][3];
            pal[0][0] = static_cast<uint8_t>(r0);
            pal[0][1] = static_cast<uint8_t>(g0);
            pal[0][2] = static_cast<uint8_t>(b0);
            pal[1][0] = static_cast<uint8_t>(r1);
            pal[1][1] = static_cast<uint8_t>(g1);
            pal[1][2] = static_cast<uint8_t>(b1);
            if (c0 > c1 || is_dxt5) {
                pal[2][0] = static_cast<uint8_t>((2 * r0 + r1) / 3);
                pal[2][1] = static_cast<uint8_t>((2 * g0 + g1) / 3);
                pal[2][2] = static_cast<uint8_t>((2 * b0 + b1) / 3);
                pal[3][0] = static_cast<uint8_t>((r0 + 2 * r1) / 3);
                pal[3][1] = static_cast<uint8_t>((g0 + 2 * g1) / 3);
                pal[3][2] = static_cast<uint8_t>((b0 + 2 * b1) / 3);
            } else {
                pal[2][0] = static_cast<uint8_t>((r0 + r1) / 2);
                pal[2][1] = static_cast<uint8_t>((g0 + g1) / 2);
                pal[2][2] = static_cast<uint8_t>((b0 + b1) / 2);
                pal[3][0] = 0;
                pal[3][1] = 0;
                pal[3][2] = 0;
            }
            uint8_t apal[8];
            uint32_t lo24 = 0, hi24 = 0;
            if (is_dxt5) {
                const uint32_t a0 = blk[0];
                const uint32_t a1 = blk[1];
                apal[0] = static_cast<uint8_t>(a0);
                apal[1] = static_cast<uint8_t>(a1);
                if (a0 > a1) {
                    apal[2] = static_cast<uint8_t>((6 * a0 + 1 * a1) / 7);
                    apal[3] = static_cast<uint8_t>((5 * a0 + 2 * a1) / 7);
                    apal[4] = static_cast<uint8_t>((4 * a0 + 3 * a1) / 7);
                    apal[5] = static_cast<uint8_t>((3 * a0 + 4 * a1) / 7);
                    apal[6] = static_cast<uint8_t>((2 * a0 + 5 * a1) / 7);
                    apal[7] = static_cast<uint8_t>((1 * a0 + 6 * a1) / 7);
                } else {
                    apal[2] = static_cast<uint8_t>((4 * a0 + 1 * a1) / 5);
                    apal[3] = static_cast<uint8_t>((3 * a0 + 2 * a1) / 5);
                    apal[4] = static_cast<uint8_t>((2 * a0 + 3 * a1) / 5);
                    apal[5] = static_cast<uint8_t>((1 * a0 + 4 * a1) / 5);
                    apal[6] = 0;
                    apal[7] = 255;
                }
                lo24 = static_cast<uint32_t>(blk[2]) | (static_cast<uint32_t>(blk[3]) << 8) | (static_cast<uint32_t>(blk[4]) << 16);
                hi24 = static_cast<uint32_t>(blk[5]) | (static_cast<uint32_t>(blk[6]) << 8) | (static_cast<uint32_t>(blk[7]) << 16);
            }
            const int32_t px_base = bx * 4;
            const int32_t c_max = (px_base + 4 <= width) ? 4 : (width - px_base);
            for (int32_t r = 0; r < r_max; ++r) {
                uint8_t* dst = out_rgba + static_cast<int64_t>(py_base + r) * row_stride + static_cast<int64_t>(px_base) * 4;
                for (int32_t c = 0; c < c_max; ++c) {
                    const int32_t ti = r * 4 + c;
                    const uint32_t ci = (idx >> (ti * 2)) & 3u;
                    dst[c * 4 + 0] = pal[ci][0];
                    dst[c * 4 + 1] = pal[ci][1];
                    dst[c * 4 + 2] = pal[ci][2];
                    if (is_dxt5) {
                        const uint32_t ai = (ti < 8) ? ((lo24 >> (ti * 3)) & 7u) : ((hi24 >> ((ti - 8) * 3)) & 7u);
                        dst[c * 4 + 3] = apal[ai];
                    } else {
                        dst[c * 4 + 3] = 255;
                    }
                }
            }
        }
    }
}

// Exact bit-for-bit match with formats/dds.py:downsample (2x2 box filter for width >= 2, height >= 2).
DSFF_API int32_t dsff_dds_downsample_rgba(
    const uint8_t* rgba,
    int32_t width,
    int32_t height,
    uint8_t* out
) {
    if (width < 2 || height < 2 || !rgba || !out) return -2;
    const int32_t w2 = width / 2;
    const int32_t h2 = height / 2;
    const int64_t src_stride = static_cast<int64_t>(width) * 4;
    const int64_t dst_stride = static_cast<int64_t>(w2) * 4;

#if DSFF_DDS_SSE2
    const __m128i vzero = _mm_setzero_si128();
    const __m128i vtwo = _mm_set1_epi16(2);
#endif
    for (int32_t y = 0; y < h2; ++y) {
        const uint8_t* row0 = rgba + static_cast<int64_t>(2 * y) * src_stride;
        const uint8_t* row1 = row0 + src_stride;
        uint8_t* dst = out + static_cast<int64_t>(y) * dst_stride;
        int32_t x = 0;
#if DSFF_DDS_SSE2
        for (; x + 1 < w2; x += 2) {
            const __m128i r0 = _mm_loadu_si128(reinterpret_cast<const __m128i*>(row0 + static_cast<int64_t>(x) * 8));
            const __m128i r1 = _mm_loadu_si128(reinterpret_cast<const __m128i*>(row1 + static_cast<int64_t>(x) * 8));
            const __m128i s_lo = _mm_add_epi16(_mm_unpacklo_epi8(r0, vzero), _mm_unpacklo_epi8(r1, vzero));
            const __m128i s_hi = _mm_add_epi16(_mm_unpackhi_epi8(r0, vzero), _mm_unpackhi_epi8(r1, vzero));
            const __m128i left_pair = _mm_unpacklo_epi64(s_lo, s_hi);
            const __m128i right_pair = _mm_unpackhi_epi64(s_lo, s_hi);
            const __m128i sum4 = _mm_add_epi16(_mm_add_epi16(left_pair, right_pair), vtwo);
            const __m128i avg = _mm_srli_epi16(sum4, 2);
            const __m128i packed = _mm_packus_epi16(avg, avg);
            _mm_storel_epi64(reinterpret_cast<__m128i*>(dst + static_cast<int64_t>(x) * 4), packed);
        }
#endif
        for (; x < w2; ++x) {
            const uint8_t* a = row0 + static_cast<int64_t>(x) * 8;
            const uint8_t* b = row1 + static_cast<int64_t>(x) * 8;
            uint8_t* o = dst + static_cast<int64_t>(x) * 4;
            for (int c = 0; c < 4; ++c) {
                o[c] = static_cast<uint8_t>((a[c] + a[4 + c] + b[c] + b[4 + c] + 2) >> 2);
            }
        }
    }
    return 0;
}
