#include "accel.h"

#include <algorithm>
#include <cmath>

static inline void encode_colour_block_16(const uint8_t rgb[16][3], uint8_t out[8]) {
    int lo[3] = {255, 255, 255};
    int hi[3] = {0, 0, 0};
    int sums[3] = {0, 0, 0};
    for (int i = 0; i < 16; ++i) {
        for (int c = 0; c < 3; ++c) {
            const int v = rgb[i][c];
            if (v < lo[c]) lo[c] = v;
            if (v > hi[c]) hi[c] = v;
            sums[c] += v;
        }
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
        const double inset = static_cast<double>(a - b) / 16.0;
        int r0 = static_cast<int>(std::nearbyint(static_cast<double>(a) - inset));
        int r1 = static_cast<int>(std::nearbyint(static_cast<double>(b) + inset));
        e0[c] = r0 < 0 ? 0 : (r0 > 255 ? 255 : r0);
        e1[c] = r1 < 0 ? 0 : (r1 > 255 ? 255 : r1);
    }

    int c0 = ((e0[0] * 31 + 127) / 255) << 11 | ((e0[1] * 63 + 127) / 255) << 5 | ((e0[2] * 31 + 127) / 255);
    int c1 = ((e1[0] * 31 + 127) / 255) << 11 | ((e1[1] * 63 + 127) / 255) << 5 | ((e1[2] * 31 + 127) / 255);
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
