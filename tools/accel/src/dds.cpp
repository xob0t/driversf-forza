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
