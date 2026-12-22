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

#if DSFF_DDS_SSE2
static inline int hsum_epi32(__m128i v) {
    v = _mm_add_epi32(v, _mm_srli_si128(v, 8));
    v = _mm_add_epi32(v, _mm_srli_si128(v, 4));
    return _mm_cvtsi128_si32(v);
}

static inline void encode_alpha_vec16(__m128i va, int a0, int a1, uint8_t out[8]) {
    out[0] = static_cast<uint8_t>(a0);
    out[1] = static_cast<uint8_t>(a1);
    if (a0 == a1) {
        out[2] = 0; out[3] = 0; out[4] = 0; out[5] = 0; out[6] = 0; out[7] = 0;
        return;
    }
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
    const uint32_t lo24 =
        static_cast<uint32_t>(ks[0]) |
        (static_cast<uint32_t>(ks[1]) << 3) |
        (static_cast<uint32_t>(ks[2]) << 6) |
        (static_cast<uint32_t>(ks[3]) << 9) |
        (static_cast<uint32_t>(ks[4]) << 12) |
        (static_cast<uint32_t>(ks[5]) << 15) |
        (static_cast<uint32_t>(ks[6]) << 18) |
        (static_cast<uint32_t>(ks[7]) << 21);
    const uint32_t hi24 =
        static_cast<uint32_t>(ks[8]) |
        (static_cast<uint32_t>(ks[9]) << 3) |
        (static_cast<uint32_t>(ks[10]) << 6) |
        (static_cast<uint32_t>(ks[11]) << 9) |
        (static_cast<uint32_t>(ks[12]) << 12) |
        (static_cast<uint32_t>(ks[13]) << 15) |
        (static_cast<uint32_t>(ks[14]) << 18) |
        (static_cast<uint32_t>(ks[15]) << 21);
    out[2] = static_cast<uint8_t>(lo24 & 0xFF);
    out[3] = static_cast<uint8_t>((lo24 >> 8) & 0xFF);
    out[4] = static_cast<uint8_t>((lo24 >> 16) & 0xFF);
    out[5] = static_cast<uint8_t>(hi24 & 0xFF);
    out[6] = static_cast<uint8_t>((hi24 >> 8) & 0xFF);
    out[7] = static_cast<uint8_t>((hi24 >> 16) & 0xFF);
}

static inline void encode_colour_rows_sse2(
    const __m128i r0,
    const __m128i r1,
    const __m128i r2,
    const __m128i r3,
    uint32_t lo4,
    uint32_t hi4,
    uint8_t out[8]
) {
    const int lo0 = static_cast<int>(lo4 & 0xFFu);
    const int lo1 = static_cast<int>((lo4 >> 8) & 0xFFu);
    const int lo2 = static_cast<int>((lo4 >> 16) & 0xFFu);
    const int hi0 = static_cast<int>(hi4 & 0xFFu);
    const int hi1 = static_cast<int>((hi4 >> 8) & 0xFFu);
    const int hi2 = static_cast<int>((hi4 >> 16) & 0xFFu);

    if ((lo4 & 0x00FFFFFFu) == (hi4 & 0x00FFFFFFu)) {
        const int c0 = (static_cast<int>(QUANT_LUTS.q5[lo0]) << 11) |
                       (static_cast<int>(QUANT_LUTS.q6[lo1]) << 5) |
                       static_cast<int>(QUANT_LUTS.q5[lo2]);
        const uint8_t b0 = static_cast<uint8_t>(c0 & 0xFF);
        const uint8_t b1 = static_cast<uint8_t>((c0 >> 8) & 0xFF);
        out[0] = b0; out[1] = b1; out[2] = b0; out[3] = b1;
        out[4] = 0; out[5] = 0; out[6] = 0; out[7] = 0;
        return;
    }

    const __m128i mask_rb = _mm_set1_epi32(0x00FF00FF);
    const __m128i mask_lo = _mm_set1_epi32(0x000000FF);
    const __m128i rb[4] = {
        _mm_and_si128(r0, mask_rb),
        _mm_and_si128(r1, mask_rb),
        _mm_and_si128(r2, mask_rb),
        _mm_and_si128(r3, mask_rb),
    };
    const __m128i gg[4] = {
        _mm_and_si128(_mm_srli_epi32(r0, 8), mask_lo),
        _mm_and_si128(_mm_srli_epi32(r1, 8), mask_lo),
        _mm_and_si128(_mm_srli_epi32(r2, 8), mask_lo),
        _mm_and_si128(_mm_srli_epi32(r3, 8), mask_lo),
    };

    // Exact channel sums across all 16 pixels.
    __m128i rb_sum = _mm_add_epi16(_mm_add_epi16(rb[0], rb[1]), _mm_add_epi16(rb[2], rb[3]));
    rb_sum = _mm_add_epi16(rb_sum, _mm_srli_si128(rb_sum, 8));
    rb_sum = _mm_add_epi16(rb_sum, _mm_srli_si128(rb_sum, 4));
    const uint32_t sum_rb = static_cast<uint32_t>(_mm_cvtsi128_si32(rb_sum));
    __m128i g_sum = _mm_add_epi32(_mm_add_epi32(gg[0], gg[1]), _mm_add_epi32(gg[2], gg[3]));
    const int sums[3] = {
        static_cast<int>(sum_rb & 0xFFFFu),
        hsum_epi32(g_sum),
        static_cast<int>(sum_rb >> 16),
    };

    int axis = 0;
    int span = hi0 - lo0;
    if (hi1 - lo1 > span) {
        span = hi1 - lo1;
        axis = 1;
    }
    if (hi2 - lo2 > span) {
        axis = 2;
    }

    const __m128i rr[4] = {
        _mm_and_si128(rb[0], mask_lo),
        _mm_and_si128(rb[1], mask_lo),
        _mm_and_si128(rb[2], mask_lo),
        _mm_and_si128(rb[3], mask_lo),
    };
    const __m128i bb[4] = {
        _mm_srli_epi32(rb[0], 16),
        _mm_srli_epi32(rb[1], 16),
        _mm_srli_epi32(rb[2], 16),
        _mm_srli_epi32(rb[3], 16),
    };
    const __m128i* ax = (axis == 0) ? rr : ((axis == 1) ? gg : bb);
    __m128i d0 = _mm_add_epi32(
        _mm_add_epi32(_mm_madd_epi16(ax[0], rr[0]), _mm_madd_epi16(ax[1], rr[1])),
        _mm_add_epi32(_mm_madd_epi16(ax[2], rr[2]), _mm_madd_epi16(ax[3], rr[3]))
    );
    __m128i d1 = _mm_add_epi32(
        _mm_add_epi32(_mm_madd_epi16(ax[0], gg[0]), _mm_madd_epi16(ax[1], gg[1])),
        _mm_add_epi32(_mm_madd_epi16(ax[2], gg[2]), _mm_madd_epi16(ax[3], gg[3]))
    );
    __m128i d2 = _mm_add_epi32(
        _mm_add_epi32(_mm_madd_epi16(ax[0], bb[0]), _mm_madd_epi16(ax[1], bb[1])),
        _mm_add_epi32(_mm_madd_epi16(ax[2], bb[2]), _mm_madd_epi16(ax[3], bb[3]))
    );
    const int dot[3] = {hsum_epi32(d0), hsum_epi32(d1), hsum_epi32(d2)};
    const int lo[3] = {lo0, lo1, lo2};
    const int hi[3] = {hi0, hi1, hi2};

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
        const int cr0 = (c0 >> 11) & 31, cg0 = (c0 >> 5) & 63, cb0 = c0 & 31;
        const int cr1 = (c1 >> 11) & 31, cg1 = (c1 >> 5) & 63, cb1 = c1 & 31;
        const int p0[3] = {(cr0 << 3) | (cr0 >> 2), (cg0 << 2) | (cg0 >> 4), (cb0 << 3) | (cb0 >> 2)};
        const int p1[3] = {(cr1 << 3) | (cr1 >> 2), (cg1 << 2) | (cg1 >> 4), (cb1 << 3) | (cb1 >> 2)};
        const int pal[4][3] = {
            {p0[0], p0[1], p0[2]},
            {p1[0], p1[1], p1[2]},
            {(2 * p0[0] + p1[0]) / 3, (2 * p0[1] + p1[1]) / 3, (2 * p0[2] + p1[2]) / 3},
            {(p0[0] + 2 * p1[0]) / 3, (p0[1] + 2 * p1[1]) / 3, (p0[2] + 2 * p1[2]) / 3},
        };
        const __m128i rb_pal0 = _mm_set1_epi32((pal[0][2] << 16) | pal[0][0]);
        const __m128i g_pal0 = _mm_set1_epi32(pal[0][1]);
        const __m128i rb_pal1 = _mm_set1_epi32((pal[1][2] << 16) | pal[1][0]);
        const __m128i g_pal1 = _mm_set1_epi32(pal[1][1]);
        const __m128i rb_pal2 = _mm_set1_epi32((pal[2][2] << 16) | pal[2][0]);
        const __m128i g_pal2 = _mm_set1_epi32(pal[2][1]);
        const __m128i rb_pal3 = _mm_set1_epi32((pal[3][2] << 16) | pal[3][0]);
        const __m128i g_pal3 = _mm_set1_epi32(pal[3][1]);
        const __m128i vk1 = _mm_set1_epi32(1);
        const __m128i vk2 = _mm_set1_epi32(2);
        const __m128i vk3 = _mm_set1_epi32(3);

        for (int row = 0; row < 4; ++row) {
            const __m128i rbp = rb[row];
            const __m128i gp = gg[row];
            __m128i drb = _mm_sub_epi16(rbp, rb_pal0);
            __m128i dg = _mm_sub_epi16(gp, g_pal0);
            __m128i best_d = _mm_add_epi32(_mm_madd_epi16(drb, drb), _mm_madd_epi16(dg, dg));
            __m128i best_k = _mm_setzero_si128();

            drb = _mm_sub_epi16(rbp, rb_pal1);
            dg = _mm_sub_epi16(gp, g_pal1);
            __m128i dk = _mm_add_epi32(_mm_madd_epi16(drb, drb), _mm_madd_epi16(dg, dg));
            __m128i cmp = _mm_cmpgt_epi32(best_d, dk);
            best_d = _mm_or_si128(_mm_and_si128(cmp, dk), _mm_andnot_si128(cmp, best_d));
            best_k = _mm_or_si128(_mm_and_si128(cmp, vk1), _mm_andnot_si128(cmp, best_k));

            drb = _mm_sub_epi16(rbp, rb_pal2);
            dg = _mm_sub_epi16(gp, g_pal2);
            dk = _mm_add_epi32(_mm_madd_epi16(drb, drb), _mm_madd_epi16(dg, dg));
            cmp = _mm_cmpgt_epi32(best_d, dk);
            best_d = _mm_or_si128(_mm_and_si128(cmp, dk), _mm_andnot_si128(cmp, best_d));
            best_k = _mm_or_si128(_mm_and_si128(cmp, vk2), _mm_andnot_si128(cmp, best_k));

            drb = _mm_sub_epi16(rbp, rb_pal3);
            dg = _mm_sub_epi16(gp, g_pal3);
            dk = _mm_add_epi32(_mm_madd_epi16(drb, drb), _mm_madd_epi16(dg, dg));
            cmp = _mm_cmpgt_epi32(best_d, dk);
            best_k = _mm_or_si128(_mm_and_si128(cmp, vk3), _mm_andnot_si128(cmp, best_k));

            alignas(16) int32_t ks[4];
            _mm_store_si128(reinterpret_cast<__m128i*>(ks), best_k);
            const uint32_t packed = static_cast<uint32_t>(ks[0]) |
                                    (static_cast<uint32_t>(ks[1]) << 2) |
                                    (static_cast<uint32_t>(ks[2]) << 4) |
                                    (static_cast<uint32_t>(ks[3]) << 6);
            bits |= packed << (row * 8);
        }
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
#endif

static inline void encode_colour_block_16(const uint8_t rgb[16][3], uint8_t out[8]) {
#if DSFF_DDS_SSE2
    // Pack into 4 RGBA rows (alpha = 0) and reuse the fully vectorized SSE2 encoder.
    alignas(16) uint8_t rgba[64];
    for (int i = 0; i < 16; ++i) {
        rgba[i * 4 + 0] = rgb[i][0];
        rgba[i * 4 + 1] = rgb[i][1];
        rgba[i * 4 + 2] = rgb[i][2];
        rgba[i * 4 + 3] = 0;
    }
    const __m128i r0 = _mm_load_si128(reinterpret_cast<const __m128i*>(rgba + 0));
    const __m128i r1 = _mm_load_si128(reinterpret_cast<const __m128i*>(rgba + 16));
    const __m128i r2 = _mm_load_si128(reinterpret_cast<const __m128i*>(rgba + 32));
    const __m128i r3 = _mm_load_si128(reinterpret_cast<const __m128i*>(rgba + 48));
    __m128i mn = _mm_min_epu8(_mm_min_epu8(r0, r1), _mm_min_epu8(r2, r3));
    __m128i mx = _mm_max_epu8(_mm_max_epu8(r0, r1), _mm_max_epu8(r2, r3));
    mn = _mm_min_epu8(mn, _mm_srli_si128(mn, 8));
    mn = _mm_min_epu8(mn, _mm_srli_si128(mn, 4));
    mx = _mm_max_epu8(mx, _mm_srli_si128(mx, 8));
    mx = _mm_max_epu8(mx, _mm_srli_si128(mx, 4));
    encode_colour_rows_sse2(
        r0, r1, r2, r3,
        static_cast<uint32_t>(_mm_cvtsi128_si32(mn)),
        static_cast<uint32_t>(_mm_cvtsi128_si32(mx)),
        out
    );
#else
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

    if (lo[0] == hi[0] && lo[1] == hi[1] && lo[2] == hi[2]) {
        const int c0 = (static_cast<int>(QUANT_LUTS.q5[lo[0]]) << 11) |
                       (static_cast<int>(QUANT_LUTS.q6[lo[1]]) << 5) |
                       static_cast<int>(QUANT_LUTS.q5[lo[2]]);
        const uint8_t b0 = static_cast<uint8_t>(c0 & 0xFF);
        const uint8_t b1 = static_cast<uint8_t>((c0 >> 8) & 0xFF);
        out[0] = b0; out[1] = b1; out[2] = b0; out[3] = b1;
        out[4] = 0; out[5] = 0; out[6] = 0; out[7] = 0;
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
    }

    out[0] = static_cast<uint8_t>(c0 & 0xFF);
    out[1] = static_cast<uint8_t>((c0 >> 8) & 0xFF);
    out[2] = static_cast<uint8_t>(c1 & 0xFF);
    out[3] = static_cast<uint8_t>((c1 >> 8) & 0xFF);
    out[4] = static_cast<uint8_t>(bits & 0xFF);
    out[5] = static_cast<uint8_t>((bits >> 8) & 0xFF);
    out[6] = static_cast<uint8_t>((bits >> 16) & 0xFF);
    out[7] = static_cast<uint8_t>((bits >> 24) & 0xFF);
#endif
}

static inline void encode_alpha_block_16(const uint8_t alpha[16], uint8_t out[8]) {
#if DSFF_DDS_SSE2
    const __m128i va = _mm_loadu_si128(reinterpret_cast<const __m128i*>(alpha));
    __m128i mn = _mm_min_epu8(va, _mm_srli_si128(va, 8));
    mn = _mm_min_epu8(mn, _mm_srli_si128(mn, 4));
    mn = _mm_min_epu8(mn, _mm_srli_si128(mn, 2));
    mn = _mm_min_epu8(mn, _mm_srli_si128(mn, 1));
    __m128i mx = _mm_max_epu8(va, _mm_srli_si128(va, 8));
    mx = _mm_max_epu8(mx, _mm_srli_si128(mx, 4));
    mx = _mm_max_epu8(mx, _mm_srli_si128(mx, 2));
    mx = _mm_max_epu8(mx, _mm_srli_si128(mx, 1));
    const int a1 = _mm_cvtsi128_si32(mn) & 0xFF;
    const int a0 = _mm_cvtsi128_si32(mx) & 0xFF;
    encode_alpha_vec16(va, a0, a1, out);
#else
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
    }
    out[0] = static_cast<uint8_t>(a0);
    out[1] = static_cast<uint8_t>(a1);
    for (int i = 0; i < 6; ++i) {
        out[2 + i] = static_cast<uint8_t>((bits >> (8 * i)) & 0xFF);
    }
#endif
}

static void encode_dxt1_impl(const uint8_t* rgba, int32_t width, int32_t height, uint8_t* out) {
    const int32_t bx_n = width / 4;
    const int32_t by_n = height / 4;
    const int64_t stride = static_cast<int64_t>(width) * 4;
    int64_t blk = 0;
    for (int32_t by = 0; by < by_n; ++by) {
        const uint8_t* base = rgba + static_cast<int64_t>(by) * 4 * stride;
        for (int32_t bx = 0; bx < bx_n; ++bx) {
            const uint8_t* p0 = base + static_cast<int64_t>(bx) * 16;
#if DSFF_DDS_SSE2
            const __m128i r0 = _mm_loadu_si128(reinterpret_cast<const __m128i*>(p0));
            const __m128i r1 = _mm_loadu_si128(reinterpret_cast<const __m128i*>(p0 + stride));
            const __m128i r2 = _mm_loadu_si128(reinterpret_cast<const __m128i*>(p0 + 2 * stride));
            const __m128i r3 = _mm_loadu_si128(reinterpret_cast<const __m128i*>(p0 + 3 * stride));
            __m128i mn = _mm_min_epu8(_mm_min_epu8(r0, r1), _mm_min_epu8(r2, r3));
            __m128i mx = _mm_max_epu8(_mm_max_epu8(r0, r1), _mm_max_epu8(r2, r3));
            mn = _mm_min_epu8(mn, _mm_srli_si128(mn, 8));
            mn = _mm_min_epu8(mn, _mm_srli_si128(mn, 4));
            mx = _mm_max_epu8(mx, _mm_srli_si128(mx, 8));
            mx = _mm_max_epu8(mx, _mm_srli_si128(mx, 4));
            encode_colour_rows_sse2(
                r0, r1, r2, r3,
                static_cast<uint32_t>(_mm_cvtsi128_si32(mn)),
                static_cast<uint32_t>(_mm_cvtsi128_si32(mx)),
                out + blk * 8
            );
#else
            uint8_t rgb[16][3];
            int idx = 0;
            for (int r = 0; r < 4; ++r) {
                const uint8_t* row = p0 + r * stride;
                for (int c = 0; c < 4; ++c) {
                    rgb[idx][0] = row[c * 4 + 0];
                    rgb[idx][1] = row[c * 4 + 1];
                    rgb[idx][2] = row[c * 4 + 2];
                    ++idx;
                }
            }
            encode_colour_block_16(rgb, out + blk * 8);
#endif
            ++blk;
        }
    }
}

static void encode_dxt5_impl(const uint8_t* rgba, int32_t width, int32_t height, uint8_t* out, bool skip_alpha) {
    const int32_t bx_n = width / 4;
    const int32_t by_n = height / 4;
    const int64_t stride = static_cast<int64_t>(width) * 4;
    int64_t blk = 0;
    for (int32_t by = 0; by < by_n; ++by) {
        const uint8_t* base = rgba + static_cast<int64_t>(by) * 4 * stride;
        for (int32_t bx = 0; bx < bx_n; ++bx) {
            const uint8_t* p0 = base + static_cast<int64_t>(bx) * 16;
            uint8_t* dst = out + blk * 16;
#if DSFF_DDS_SSE2
            const __m128i r0 = _mm_loadu_si128(reinterpret_cast<const __m128i*>(p0));
            const __m128i r1 = _mm_loadu_si128(reinterpret_cast<const __m128i*>(p0 + stride));
            const __m128i r2 = _mm_loadu_si128(reinterpret_cast<const __m128i*>(p0 + 2 * stride));
            const __m128i r3 = _mm_loadu_si128(reinterpret_cast<const __m128i*>(p0 + 3 * stride));
            __m128i mn = _mm_min_epu8(_mm_min_epu8(r0, r1), _mm_min_epu8(r2, r3));
            __m128i mx = _mm_max_epu8(_mm_max_epu8(r0, r1), _mm_max_epu8(r2, r3));
            mn = _mm_min_epu8(mn, _mm_srli_si128(mn, 8));
            mn = _mm_min_epu8(mn, _mm_srli_si128(mn, 4));
            mx = _mm_max_epu8(mx, _mm_srli_si128(mx, 8));
            mx = _mm_max_epu8(mx, _mm_srli_si128(mx, 4));
            const uint32_t lo4 = static_cast<uint32_t>(_mm_cvtsi128_si32(mn));
            const uint32_t hi4 = static_cast<uint32_t>(_mm_cvtsi128_si32(mx));
            if (skip_alpha) {
                std::memset(dst, 0, 8);
            } else {
                const int a1 = static_cast<int>((lo4 >> 24) & 0xFFu);
                const int a0 = static_cast<int>((hi4 >> 24) & 0xFFu);
                if (a0 == a1) {
                    dst[0] = static_cast<uint8_t>(a0);
                    dst[1] = static_cast<uint8_t>(a1);
                    dst[2] = 0; dst[3] = 0; dst[4] = 0; dst[5] = 0; dst[6] = 0; dst[7] = 0;
                } else {
                    const __m128i va01 = _mm_packs_epi32(_mm_srli_epi32(r0, 24), _mm_srli_epi32(r1, 24));
                    const __m128i va23 = _mm_packs_epi32(_mm_srli_epi32(r2, 24), _mm_srli_epi32(r3, 24));
                    const __m128i va = _mm_packus_epi16(va01, va23);
                    encode_alpha_vec16(va, a0, a1, dst);
                }
            }
            encode_colour_rows_sse2(r0, r1, r2, r3, lo4, hi4, dst + 8);
#else
            uint8_t rgb[16][3];
            uint8_t alpha[16];
            int idx = 0;
            for (int r = 0; r < 4; ++r) {
                const uint8_t* row = p0 + r * stride;
                for (int c = 0; c < 4; ++c) {
                    rgb[idx][0] = row[c * 4 + 0];
                    rgb[idx][1] = row[c * 4 + 1];
                    rgb[idx][2] = row[c * 4 + 2];
                    alpha[idx] = row[c * 4 + 3];
                    ++idx;
                }
            }
            if (skip_alpha) {
                std::memset(dst, 0, 8);
            } else {
                encode_alpha_block_16(alpha, dst);
            }
            encode_colour_block_16(rgb, dst + 8);
#endif
            ++blk;
        }
    }
}

static constexpr uint8_t LUT5[32] = {
    0, 8, 16, 24, 32, 41, 49, 57, 65, 74, 82, 90, 98, 106, 115, 123,
    131, 139, 148, 156, 164, 172, 180, 189, 197, 205, 213, 222, 230, 238, 246, 255
};

static constexpr uint8_t LUT6[64] = {
    0, 4, 8, 12, 16, 20, 24, 28, 32, 36, 40, 44, 48, 52, 56, 60,
    64, 68, 72, 76, 80, 85, 89, 93, 97, 101, 105, 109, 113, 117, 121, 125,
    129, 133, 137, 141, 145, 149, 153, 157, 161, 165, 170, 174, 178, 182, 186, 190,
    194, 198, 202, 206, 210, 214, 218, 222, 226, 230, 234, 238, 242, 246, 250, 255
};

static inline uint32_t pack_rgba32(uint32_t r, uint32_t g, uint32_t b, uint32_t a) {
    return r | (g << 8) | (b << 16) | (a << 24);
}

static void decode_dxt1_rgba(const uint8_t* blocks, int32_t width, int32_t height, uint8_t* out_rgba) {
    const int32_t blocks_w = (width + 3) / 4 > 0 ? (width + 3) / 4 : 1;
    const int32_t blocks_h = (height + 3) / 4 > 0 ? (height + 3) / 4 : 1;
    const int64_t row_stride = static_cast<int64_t>(width) * 4;

    for (int32_t by = 0; by < blocks_h; ++by) {
        const int32_t py_base = by * 4;
        const int32_t r_max = (py_base + 4 <= height) ? 4 : (height - py_base);
        const uint8_t* brow = blocks + static_cast<int64_t>(by) * blocks_w * 8;
        uint8_t* out_y = out_rgba + static_cast<int64_t>(py_base) * row_stride;
        for (int32_t bx = 0; bx < blocks_w; ++bx) {
            const uint8_t* cb = brow + static_cast<int64_t>(bx) * 8;
            const uint16_t c0 = static_cast<uint16_t>(cb[0]) | (static_cast<uint16_t>(cb[1]) << 8);
            const uint16_t c1 = static_cast<uint16_t>(cb[2]) | (static_cast<uint16_t>(cb[3]) << 8);
            const uint32_t idx =
                static_cast<uint32_t>(cb[4]) |
                (static_cast<uint32_t>(cb[5]) << 8) |
                (static_cast<uint32_t>(cb[6]) << 16) |
                (static_cast<uint32_t>(cb[7]) << 24);
            const uint32_t r0 = LUT5[(c0 >> 11) & 31];
            const uint32_t g0 = LUT6[(c0 >> 5) & 63];
            const uint32_t b0 = LUT5[c0 & 31];
            const uint32_t r1 = LUT5[(c1 >> 11) & 31];
            const uint32_t g1 = LUT6[(c1 >> 5) & 63];
            const uint32_t b1 = LUT5[c1 & 31];
            uint32_t pal[4];
            pal[0] = pack_rgba32(r0, g0, b0, 255u);
            pal[1] = pack_rgba32(r1, g1, b1, 255u);
            if (c0 > c1) {
                pal[2] = pack_rgba32((2 * r0 + r1) / 3, (2 * g0 + g1) / 3, (2 * b0 + b1) / 3, 255u);
                pal[3] = pack_rgba32((r0 + 2 * r1) / 3, (g0 + 2 * g1) / 3, (b0 + 2 * b1) / 3, 255u);
            } else {
                pal[2] = pack_rgba32((r0 + r1) / 2, (g0 + g1) / 2, (b0 + b1) / 2, 255u);
                pal[3] = 0xFF000000u;
            }
            const int32_t px_base = bx * 4;
            uint8_t* dst0 = out_y + static_cast<int64_t>(px_base) * 4;
            if (r_max == 4 && px_base + 4 <= width) {
                uint32_t row_px[4];
                row_px[0] = pal[(idx >> 0) & 3u];
                row_px[1] = pal[(idx >> 2) & 3u];
                row_px[2] = pal[(idx >> 4) & 3u];
                row_px[3] = pal[(idx >> 6) & 3u];
                std::memcpy(dst0, row_px, 16);
                row_px[0] = pal[(idx >> 8) & 3u];
                row_px[1] = pal[(idx >> 10) & 3u];
                row_px[2] = pal[(idx >> 12) & 3u];
                row_px[3] = pal[(idx >> 14) & 3u];
                std::memcpy(dst0 + row_stride, row_px, 16);
                row_px[0] = pal[(idx >> 16) & 3u];
                row_px[1] = pal[(idx >> 18) & 3u];
                row_px[2] = pal[(idx >> 20) & 3u];
                row_px[3] = pal[(idx >> 22) & 3u];
                std::memcpy(dst0 + 2 * row_stride, row_px, 16);
                row_px[0] = pal[(idx >> 24) & 3u];
                row_px[1] = pal[(idx >> 26) & 3u];
                row_px[2] = pal[(idx >> 28) & 3u];
                row_px[3] = pal[(idx >> 30) & 3u];
                std::memcpy(dst0 + 3 * row_stride, row_px, 16);
            } else {
                const int32_t c_max = (px_base + 4 <= width) ? 4 : (width - px_base);
                for (int32_t r = 0; r < r_max; ++r) {
                    uint8_t* dst = dst0 + static_cast<int64_t>(r) * row_stride;
                    for (int32_t c = 0; c < c_max; ++c) {
                        const uint32_t p = pal[(idx >> ((r * 4 + c) * 2)) & 3u];
                        std::memcpy(dst + c * 4, &p, 4);
                    }
                }
            }
        }
    }
}

static void decode_dxt5_rgba(const uint8_t* blocks, int32_t width, int32_t height, uint8_t* out_rgba) {
    const int32_t blocks_w = (width + 3) / 4 > 0 ? (width + 3) / 4 : 1;
    const int32_t blocks_h = (height + 3) / 4 > 0 ? (height + 3) / 4 : 1;
    const int64_t row_stride = static_cast<int64_t>(width) * 4;

    for (int32_t by = 0; by < blocks_h; ++by) {
        const int32_t py_base = by * 4;
        const int32_t r_max = (py_base + 4 <= height) ? 4 : (height - py_base);
        const uint8_t* brow = blocks + static_cast<int64_t>(by) * blocks_w * 16;
        uint8_t* out_y = out_rgba + static_cast<int64_t>(py_base) * row_stride;
        for (int32_t bx = 0; bx < blocks_w; ++bx) {
            const uint8_t* blk = brow + static_cast<int64_t>(bx) * 16;
            const uint8_t* cb = blk + 8;
            const uint16_t c0 = static_cast<uint16_t>(cb[0]) | (static_cast<uint16_t>(cb[1]) << 8);
            const uint16_t c1 = static_cast<uint16_t>(cb[2]) | (static_cast<uint16_t>(cb[3]) << 8);
            const uint32_t idx =
                static_cast<uint32_t>(cb[4]) |
                (static_cast<uint32_t>(cb[5]) << 8) |
                (static_cast<uint32_t>(cb[6]) << 16) |
                (static_cast<uint32_t>(cb[7]) << 24);
            const uint32_t r0 = LUT5[(c0 >> 11) & 31];
            const uint32_t g0 = LUT6[(c0 >> 5) & 63];
            const uint32_t b0 = LUT5[c0 & 31];
            const uint32_t r1 = LUT5[(c1 >> 11) & 31];
            const uint32_t g1 = LUT6[(c1 >> 5) & 63];
            const uint32_t b1 = LUT5[c1 & 31];
            const uint32_t pal[4] = {
                pack_rgba32(r0, g0, b0, 0u),
                pack_rgba32(r1, g1, b1, 0u),
                pack_rgba32((2 * r0 + r1) / 3, (2 * g0 + g1) / 3, (2 * b0 + b1) / 3, 0u),
                pack_rgba32((r0 + 2 * r1) / 3, (g0 + 2 * g1) / 3, (b0 + 2 * b1) / 3, 0u),
            };
            const uint32_t a0 = blk[0];
            const uint32_t a1 = blk[1];
            uint32_t apal[8];
            apal[0] = a0 << 24;
            apal[1] = a1 << 24;
            if (a0 > a1) {
                apal[2] = ((6 * a0 + 1 * a1) / 7) << 24;
                apal[3] = ((5 * a0 + 2 * a1) / 7) << 24;
                apal[4] = ((4 * a0 + 3 * a1) / 7) << 24;
                apal[5] = ((3 * a0 + 4 * a1) / 7) << 24;
                apal[6] = ((2 * a0 + 5 * a1) / 7) << 24;
                apal[7] = ((1 * a0 + 6 * a1) / 7) << 24;
            } else {
                apal[2] = ((4 * a0 + 1 * a1) / 5) << 24;
                apal[3] = ((3 * a0 + 2 * a1) / 5) << 24;
                apal[4] = ((2 * a0 + 3 * a1) / 5) << 24;
                apal[5] = ((1 * a0 + 4 * a1) / 5) << 24;
                apal[6] = 0u;
                apal[7] = 0xFF000000u;
            }
            const uint32_t lo24 = static_cast<uint32_t>(blk[2]) | (static_cast<uint32_t>(blk[3]) << 8) | (static_cast<uint32_t>(blk[4]) << 16);
            const uint32_t hi24 = static_cast<uint32_t>(blk[5]) | (static_cast<uint32_t>(blk[6]) << 8) | (static_cast<uint32_t>(blk[7]) << 16);
            const int32_t px_base = bx * 4;
            uint8_t* dst0 = out_y + static_cast<int64_t>(px_base) * 4;
            if (r_max == 4 && px_base + 4 <= width) {
                uint32_t row_px[4];
                row_px[0] = pal[(idx >> 0) & 3u] | apal[(lo24 >> 0) & 7u];
                row_px[1] = pal[(idx >> 2) & 3u] | apal[(lo24 >> 3) & 7u];
                row_px[2] = pal[(idx >> 4) & 3u] | apal[(lo24 >> 6) & 7u];
                row_px[3] = pal[(idx >> 6) & 3u] | apal[(lo24 >> 9) & 7u];
                std::memcpy(dst0, row_px, 16);
                row_px[0] = pal[(idx >> 8) & 3u] | apal[(lo24 >> 12) & 7u];
                row_px[1] = pal[(idx >> 10) & 3u] | apal[(lo24 >> 15) & 7u];
                row_px[2] = pal[(idx >> 12) & 3u] | apal[(lo24 >> 18) & 7u];
                row_px[3] = pal[(idx >> 14) & 3u] | apal[(lo24 >> 21) & 7u];
                std::memcpy(dst0 + row_stride, row_px, 16);
                row_px[0] = pal[(idx >> 16) & 3u] | apal[(hi24 >> 0) & 7u];
                row_px[1] = pal[(idx >> 18) & 3u] | apal[(hi24 >> 3) & 7u];
                row_px[2] = pal[(idx >> 20) & 3u] | apal[(hi24 >> 6) & 7u];
                row_px[3] = pal[(idx >> 22) & 3u] | apal[(hi24 >> 9) & 7u];
                std::memcpy(dst0 + 2 * row_stride, row_px, 16);
                row_px[0] = pal[(idx >> 24) & 3u] | apal[(hi24 >> 12) & 7u];
                row_px[1] = pal[(idx >> 26) & 3u] | apal[(hi24 >> 15) & 7u];
                row_px[2] = pal[(idx >> 28) & 3u] | apal[(hi24 >> 18) & 7u];
                row_px[3] = pal[(idx >> 30) & 3u] | apal[(hi24 >> 21) & 7u];
                std::memcpy(dst0 + 3 * row_stride, row_px, 16);
            } else {
                const int32_t c_max = (px_base + 4 <= width) ? 4 : (width - px_base);
                for (int32_t r = 0; r < r_max; ++r) {
                    uint8_t* dst = dst0 + static_cast<int64_t>(r) * row_stride;
                    for (int32_t c = 0; c < c_max; ++c) {
                        const int32_t ti = r * 4 + c;
                        const uint32_t ai = (ti < 8) ? ((lo24 >> (ti * 3)) & 7u) : ((hi24 >> ((ti - 8) * 3)) & 7u);
                        const uint32_t p = pal[(idx >> (ti * 2)) & 3u] | apal[ai];
                        std::memcpy(dst + c * 4, &p, 4);
                    }
                }
            }
        }
    }
}

}  // namespace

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
    encode_dxt1_impl(rgba, width, height, out);
}

DSFF_API void dsff_dds_encode_dxt5(const uint8_t* rgba, int32_t width, int32_t height, uint8_t* out) {
    encode_dxt5_impl(rgba, width, height, out, false);
}

// Exact bit-for-bit match with xds.decode_rgba (DXT1 and DXT5; DXT3/ATI2 read as DXT5).
DSFF_API void dsff_dds_decode_rgba(
    const uint8_t* blocks,
    int32_t width,
    int32_t height,
    int32_t is_dxt5,
    uint8_t* out_rgba
) {
    if (width <= 0 || height <= 0 || !blocks || !out_rgba) return;
    if (is_dxt5) {
        decode_dxt5_rgba(blocks, width, height, out_rgba);
    } else {
        decode_dxt1_rgba(blocks, width, height, out_rgba);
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
        for (; x + 3 < w2; x += 4) {
            const __m128i r0a = _mm_loadu_si128(reinterpret_cast<const __m128i*>(row0 + static_cast<int64_t>(x) * 8));
            const __m128i r1a = _mm_loadu_si128(reinterpret_cast<const __m128i*>(row1 + static_cast<int64_t>(x) * 8));
            const __m128i r0b = _mm_loadu_si128(reinterpret_cast<const __m128i*>(row0 + static_cast<int64_t>(x) * 8 + 16));
            const __m128i r1b = _mm_loadu_si128(reinterpret_cast<const __m128i*>(row1 + static_cast<int64_t>(x) * 8 + 16));
            const __m128i sa_lo = _mm_add_epi16(_mm_unpacklo_epi8(r0a, vzero), _mm_unpacklo_epi8(r1a, vzero));
            const __m128i sa_hi = _mm_add_epi16(_mm_unpackhi_epi8(r0a, vzero), _mm_unpackhi_epi8(r1a, vzero));
            const __m128i avga = _mm_srli_epi16(
                _mm_add_epi16(_mm_add_epi16(_mm_unpacklo_epi64(sa_lo, sa_hi), _mm_unpackhi_epi64(sa_lo, sa_hi)), vtwo),
                2
            );
            const __m128i sb_lo = _mm_add_epi16(_mm_unpacklo_epi8(r0b, vzero), _mm_unpacklo_epi8(r1b, vzero));
            const __m128i sb_hi = _mm_add_epi16(_mm_unpackhi_epi8(r0b, vzero), _mm_unpackhi_epi8(r1b, vzero));
            const __m128i avgb = _mm_srli_epi16(
                _mm_add_epi16(_mm_add_epi16(_mm_unpacklo_epi64(sb_lo, sb_hi), _mm_unpackhi_epi64(sb_lo, sb_hi)), vtwo),
                2
            );
            _mm_storeu_si128(reinterpret_cast<__m128i*>(dst + static_cast<int64_t>(x) * 4), _mm_packus_epi16(avga, avgb));
        }
        for (; x + 1 < w2; x += 2) {
            const __m128i r0 = _mm_loadu_si128(reinterpret_cast<const __m128i*>(row0 + static_cast<int64_t>(x) * 8));
            const __m128i r1 = _mm_loadu_si128(reinterpret_cast<const __m128i*>(row1 + static_cast<int64_t>(x) * 8));
            const __m128i s_lo = _mm_add_epi16(_mm_unpacklo_epi8(r0, vzero), _mm_unpacklo_epi8(r1, vzero));
            const __m128i s_hi = _mm_add_epi16(_mm_unpackhi_epi8(r0, vzero), _mm_unpackhi_epi8(r1, vzero));
            const __m128i sum4 = _mm_add_epi16(
                _mm_add_epi16(_mm_unpacklo_epi64(s_lo, s_hi), _mm_unpackhi_epi64(s_lo, s_hi)),
                vtwo
            );
            const __m128i packed = _mm_packus_epi16(_mm_srli_epi16(sum4, 2), _mm_srli_epi16(sum4, 2));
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

// Fused mip-chain encoder matching formats/dds.py:dds_file (mip0..N encode + 2x2 downsample).
// When is_dxt5 != 0 and skip_mip0_alpha != 0, mip 0 leaves each 16-byte block's first 8 alpha
// bytes zeroed (for decals._pack_slices which overwrites mip-0 alpha with original BC3 bits).
// Returns number of mip levels encoded (>= 1), -1 on OOM, -2 on invalid arguments.
DSFF_API int32_t dsff_dds_encode_mips(
    const uint8_t* rgba,
    int32_t width,
    int32_t height,
    int32_t mips,
    int32_t is_dxt5,
    int32_t skip_mip0_alpha,
    uint8_t* out_blocks
) {
    if (!rgba || !out_blocks || width < 4 || height < 4 || (width & 3) != 0 || (height & 3) != 0 || mips < 1) {
        return -2;
    }
    const int64_t bpb = is_dxt5 ? 16 : 8;
    const uint8_t* cur = rgba;
    int32_t w = width;
    int32_t h = height;
    uint8_t* out_ptr = out_blocks;

    uint8_t* scratch_a = nullptr;
    uint8_t* scratch_b = nullptr;
    if (mips > 1 && w >= 8 && h >= 8) {
        const size_t sz_a = static_cast<size_t>(w / 2) * static_cast<size_t>(h / 2) * 4;
        scratch_a = static_cast<uint8_t*>(std::malloc(sz_a));
        if (!scratch_a) return -1;
        if (mips > 2 && w >= 16 && h >= 16) {
            const size_t sz_b = static_cast<size_t>(w / 4) * static_cast<size_t>(h / 4) * 4;
            scratch_b = static_cast<uint8_t*>(std::malloc(sz_b));
            if (!scratch_b) {
                std::free(scratch_a);
                return -1;
            }
        }
    }

    int32_t written = 0;
    for (int32_t n = 0; n < mips; ++n) {
        if (is_dxt5) {
            encode_dxt5_impl(cur, w, h, out_ptr, (n == 0) && (skip_mip0_alpha != 0));
        } else {
            encode_dxt1_impl(cur, w, h, out_ptr);
        }
        out_ptr += static_cast<int64_t>(w / 4) * static_cast<int64_t>(h / 4) * bpb;
        written = n + 1;
        if (n + 1 >= mips) break;
        const int32_t w2 = w / 2;
        const int32_t h2 = h / 2;
        if (w2 < 4 || h2 < 4 || (w2 & 3) != 0 || (h2 & 3) != 0) {
            break;
        }
        uint8_t* next_buf = (cur == scratch_a) ? scratch_b : scratch_a;
        const int32_t rc = dsff_dds_downsample_rgba(cur, w, h, next_buf);
        if (rc != 0) {
            std::free(scratch_a);
            std::free(scratch_b);
            return rc;
        }
        cur = next_buf;
        w = w2;
        h = h2;
    }

    std::free(scratch_a);
    std::free(scratch_b);
    return written;
}
