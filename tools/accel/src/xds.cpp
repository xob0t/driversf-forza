#include "accel.h"

#include <algorithm>

namespace {

inline int32_t log2_pow2(int32_t n) {
    int32_t lg = 0;
    while ((n >> lg) > 1) ++lg;
    return lg;
}

template <int32_t BLOCK_SIZE>
static void untile_fixed(
    const uint8_t* payload,
    int64_t count,
    int32_t blocks_w,
    int32_t blocks_h,
    uint8_t* out
) {
    const int32_t aligned_w = (blocks_w + 31) & ~31;
    const uint32_t log_bpp = static_cast<uint32_t>(log2_pow2(BLOCK_SIZE));
    const uint64_t macro_stride = static_cast<uint64_t>(aligned_w >> 5);
    const uint64_t micro_x_mask = (static_cast<uint64_t>(BLOCK_SIZE) << 3) - 1ULL;
    const uint64_t micro_y_mask = ((static_cast<uint64_t>(BLOCK_SIZE) << 6) - 1ULL) & ~31ULL;
    const uint64_t bw_u = static_cast<uint64_t>(blocks_w);
    const uint64_t bh_u = static_cast<uint64_t>(blocks_h);
    const uint32_t shift_m = 7u + log_bpp;
    const uint32_t shift_tx = 5u + log_bpp;
    const uint32_t shift_ty = 6u + log_bpp;
    const uint32_t shift_my = 3u + log_bpp;

    for (uint64_t n = 0; n < static_cast<uint64_t>(count); ++n) {
        const uint64_t offset_b = n << log_bpp;
        const uint64_t offset_t = ((offset_b & ~4095ULL) >> 3) + ((offset_b & 1792ULL) >> 2) + (offset_b & 63ULL);
        const uint64_t offset_m = offset_t >> shift_m;
        const uint64_t macro_x = (offset_m % macro_stride) << 2;
        const uint64_t tile_x = (((offset_t >> shift_tx) & 2ULL) + (offset_b >> 6)) & 3ULL;
        const uint64_t x = ((macro_x + tile_x) << 3) +
                           (((((offset_t >> 1) & ~15ULL) + (offset_t & 15ULL)) & micro_x_mask) >> log_bpp);
        if (x >= bw_u) continue;
        const uint64_t macro_y = (offset_m / macro_stride) << 2;
        const uint64_t tile_y = ((offset_t >> shift_ty) & 1ULL) + ((offset_b & 2048ULL) >> 10);
        const uint64_t y = ((macro_y + tile_y) << 3) +
                           ((((offset_t & micro_y_mask) + ((offset_t & 15ULL) << 1)) >> shift_my) & ~1ULL) +
                           ((offset_t & 16ULL) >> 4);
        if (y >= bh_u) continue;
        const uint8_t* s = payload + n * static_cast<uint64_t>(BLOCK_SIZE);
        uint8_t* d = out + (y * bw_u + x) * static_cast<uint64_t>(BLOCK_SIZE);
        for (int32_t k = 0; k < BLOCK_SIZE; k += 2) {
            d[k] = s[k + 1];
            d[k + 1] = s[k];
        }
    }
}

static void untile_generic(
    const uint8_t* payload,
    int64_t count,
    int32_t blocks_w,
    int32_t blocks_h,
    int32_t block_size,
    uint8_t* out
) {
    const int32_t aligned_w = (blocks_w + 31) & ~31;
    const uint32_t log_bpp = static_cast<uint32_t>(log2_pow2(block_size));
    const uint64_t macro_stride = static_cast<uint64_t>(aligned_w >> 5);
    const uint64_t micro_x_mask = (static_cast<uint64_t>(block_size) << 3) - 1ULL;
    const uint64_t micro_y_mask = ((static_cast<uint64_t>(block_size) << 6) - 1ULL) & ~31ULL;
    const uint64_t bw_u = static_cast<uint64_t>(blocks_w);
    const uint64_t bh_u = static_cast<uint64_t>(blocks_h);
    const uint64_t bs_u = static_cast<uint64_t>(block_size);
    const uint32_t shift_m = 7u + log_bpp;
    const uint32_t shift_tx = 5u + log_bpp;
    const uint32_t shift_ty = 6u + log_bpp;
    const uint32_t shift_my = 3u + log_bpp;

    for (uint64_t n = 0; n < static_cast<uint64_t>(count); ++n) {
        const uint64_t offset_b = n << log_bpp;
        const uint64_t offset_t = ((offset_b & ~4095ULL) >> 3) + ((offset_b & 1792ULL) >> 2) + (offset_b & 63ULL);
        const uint64_t offset_m = offset_t >> shift_m;
        const uint64_t macro_x = (offset_m % macro_stride) << 2;
        const uint64_t tile_x = (((offset_t >> shift_tx) & 2ULL) + (offset_b >> 6)) & 3ULL;
        const uint64_t x = ((macro_x + tile_x) << 3) +
                           (((((offset_t >> 1) & ~15ULL) + (offset_t & 15ULL)) & micro_x_mask) >> log_bpp);
        if (x >= bw_u) continue;
        const uint64_t macro_y = (offset_m / macro_stride) << 2;
        const uint64_t tile_y = ((offset_t >> shift_ty) & 1ULL) + ((offset_b & 2048ULL) >> 10);
        const uint64_t y = ((macro_y + tile_y) << 3) +
                           ((((offset_t & micro_y_mask) + ((offset_t & 15ULL) << 1)) >> shift_my) & ~1ULL) +
                           ((offset_t & 16ULL) >> 4);
        if (y >= bh_u) continue;
        const uint8_t* s = payload + n * bs_u;
        uint8_t* d = out + (y * bw_u + x) * bs_u;
        for (int32_t k = 0; k < block_size; k += 2) {
            d[k] = s[k + 1];
            d[k + 1] = s[k];
        }
    }
}

}  // namespace

// Exact bit-for-bit replacement for formats/xds.py:untile (Xbox 360 XGAddress2DTiledX/Y + 16-bit byte swap).
// payload: tiled GPU texture payload (after 52-byte XDS header); out: (blocks_w * blocks_h * block_size) bytes.
DSFF_API int32_t dsff_xds_untile(
    const uint8_t* payload,
    int64_t payload_len,
    int32_t blocks_w,
    int32_t blocks_h,
    int32_t block_size,
    uint8_t* out
) {
    if (blocks_w <= 0 || blocks_h <= 0 || block_size < 2 || block_size > 64 ||
        (block_size & (block_size - 1)) != 0 || payload_len < 0 || !out) {
        return -2;
    }
    if (payload_len > 0 && !payload) return -2;

    const uint64_t total_blocks = static_cast<uint64_t>(blocks_w) * static_cast<uint64_t>(blocks_h);
    if (total_blocks > static_cast<uint64_t>(SIZE_MAX) / static_cast<uint64_t>(block_size)) {
        return -2;
    }
    std::memset(out, 0, static_cast<size_t>(total_blocks * static_cast<uint64_t>(block_size)));

    const int64_t aligned_w = static_cast<int64_t>((blocks_w + 31) & ~31);
    const int64_t aligned_h = static_cast<int64_t>((blocks_h + 31) & ~31);
    const int64_t count = std::min<int64_t>(aligned_w * aligned_h, payload_len / block_size);
    if (count <= 0) return 0;

    if (block_size == 8) {
        untile_fixed<8>(payload, count, blocks_w, blocks_h, out);
    } else if (block_size == 16) {
        untile_fixed<16>(payload, count, blocks_w, blocks_h, out);
    } else {
        untile_generic(payload, count, blocks_w, blocks_h, block_size, out);
    }
    return 0;
}
