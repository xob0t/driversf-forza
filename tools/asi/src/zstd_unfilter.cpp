// Reversible in-place F1 CHNK unfilter for DSFZ v2 (codec = 3).
// Leaves all CHNK/VXHD/IXHD/DDS headers intact and reverses leaf transforms on:
//   - DXTC (split2): BC1 [ep(4N)|ix(4N)], BC3 [a_ep(2N)|a_ix(6N)|c_ep(4N)|c_ix(4N)]
//   - VXDT (bshuf_d8): per-lane prefix sum mod 256 + untranspose using VXHD.stride
//   - IXDT (delta16_zz_bs): byte-join + un-ZigZag + u16 prefix sum using IXHD.index_size == 2
// See research/dsfz.md for the exact wire specification.
#include "zstd_unfilter.h"

#include <stdlib.h>
#include <string.h>

namespace {

constexpr uint32_t tag4(char a, char b, char c, char d)
{
    return (uint32_t)(uint8_t)a | ((uint32_t)(uint8_t)b << 8) | ((uint32_t)(uint8_t)c << 16) |
           ((uint32_t)(uint8_t)d << 24);
}

constexpr uint32_t kCHNK = tag4('C', 'H', 'N', 'K');
constexpr uint32_t kDXTC = tag4('D', 'X', 'T', 'C');
constexpr uint32_t kVXHD = tag4('V', 'X', 'H', 'D');
constexpr uint32_t kVXDT = tag4('V', 'X', 'D', 'T');
constexpr uint32_t kIXHD = tag4('I', 'X', 'H', 'D');
constexpr uint32_t kIXDT = tag4('I', 'X', 'D', 'T');
constexpr uint32_t kDDS  = tag4('D', 'D', 'S', ' ');
constexpr uint32_t kDXT1 = tag4('D', 'X', 'T', '1');
constexpr uint32_t kDXT5 = tag4('D', 'X', 'T', '5');

constexpr int kMaxDepth = 16;  // real VEHC trees have depth <= 5; matches mod_archive::set_ids_in
constexpr uint32_t kDdsHeaderSize = 128;
constexpr uint32_t kDdsFourccOffset = 84;
constexpr uint32_t kVxhdMinSize = 16;  // {u64 uid, u32 vertex_count, u32 stride}
constexpr uint32_t kIxhdMinSize = 16;  // {u64 uid, u32 index_count, u32 index_size, ...}
constexpr uint32_t kMaxVxdtStride = 256;

#pragma pack(push, 1)
struct ChnkEntry {
    uint32_t tag;
    uint32_t offset;
    uint8_t version;
    uint8_t name_len;
    uint8_t align_log2;
    uint8_t flag;
    uint32_t size;
};
#pragma pack(pop)
static_assert(sizeof(ChnkEntry) == 16, "ChnkEntry size");

inline uint32_t read_u32(const uint8_t* p)
{
    uint32_t v;
    memcpy(&v, p, 4);
    return v;
}

struct LocalScratch {
    uint8_t* ptr = nullptr;
    size_t cap = 0;

    ~LocalScratch() { free(ptr); }

    static uint8_t* ensure(void* ctx, size_t need)
    {
        auto* self = (LocalScratch*)ctx;
        if (self->cap < need) {
            uint8_t* p = (uint8_t*)realloc(self->ptr, need);
            if (!p) return nullptr;
            self->ptr = p;
            self->cap = need;
        }
        return self->ptr;
    }
};

// Reverses DXTC split2 on DDS BC1 (DXT1, 8 B/block) and BC3 (DXT5, 16 B/block).
// Other FourCCs, missing/short DDS headers, or non-multiple lengths pass through untouched.
bool unfilter_dxtc(uint8_t* payload, size_t size, F1Scratch* scratch)
{
    if (size < kDdsHeaderSize || read_u32(payload) != kDDS) return true;
    uint32_t fourcc = read_u32(payload + kDdsFourccOffset);
    uint8_t* body = payload + kDdsHeaderSize;
    size_t body_len = size - kDdsHeaderSize;
    if (body_len == 0) return true;

    if (fourcc == kDXT1) {
        if ((body_len & 7u) != 0) return true;
        uint8_t* tmp = scratch->ensure(scratch->ctx, body_len);
        if (!tmp) return false;
        size_t n = body_len >> 3;
        const uint8_t* ep = body;
        const uint8_t* ix = body + n * 4;
        uint8_t* dst = tmp;
        for (size_t i = 0; i < n; i++) {
            memcpy(dst, ep + i * 4, 4);
            memcpy(dst + 4, ix + i * 4, 4);
            dst += 8;
        }
        memcpy(body, tmp, body_len);
    } else if (fourcc == kDXT5) {
        if ((body_len & 15u) != 0) return true;
        uint8_t* tmp = scratch->ensure(scratch->ctx, body_len);
        if (!tmp) return false;
        size_t n = body_len >> 4;
        const uint8_t* a_ep = body;
        const uint8_t* a_ix = body + n * 2;
        const uint8_t* c_ep = body + n * 8;
        const uint8_t* c_ix = body + n * 12;
        uint8_t* dst = tmp;
        for (size_t i = 0; i < n; i++) {
            memcpy(dst, a_ep + i * 2, 2);
            memcpy(dst + 2, a_ix + i * 6, 6);
            memcpy(dst + 8, c_ep + i * 4, 4);
            memcpy(dst + 12, c_ix + i * 4, 4);
            dst += 16;
        }
        memcpy(body, tmp, body_len);
    }
    return true;
}

// Reverses VXDT bshuf_d8: per-lane wrapping byte prefix sum + untranspose (stride, n) -> (n, stride).
bool unfilter_vxdt(uint8_t* payload, size_t size, uint32_t stride, F1Scratch* scratch)
{
    if (stride < 2 || stride > kMaxVxdtStride || size == 0 || (size % stride) != 0) return true;
    uint8_t* tmp = scratch->ensure(scratch->ctx, size);
    if (!tmp) return false;

    size_t n = size / stride;
    // Step 1: in-place prefix sum mod 256 over each contiguous n-byte lane.
    for (uint32_t k = 0; k < stride; k++) {
        uint8_t* lane = payload + (size_t)k * n;
        uint8_t acc = lane[0];
        for (size_t i = 1; i < n; i++) {
            acc = (uint8_t)(acc + lane[i]);
            lane[i] = acc;
        }
    }
    // Step 2: L1-tiled untranspose into scratch, then copy back.
    constexpr size_t kTile = 256;
    for (size_t i0 = 0; i0 < n; i0 += kTile) {
        size_t blk = (n - i0 < kTile) ? (n - i0) : kTile;
        for (uint32_t k = 0; k < stride; k++) {
            const uint8_t* src = payload + (size_t)k * n + i0;
            uint8_t* dst = tmp + i0 * stride + k;
            for (size_t j = 0; j < blk; j++) {
                *dst = src[j];
                dst += stride;
            }
        }
    }
    memcpy(payload, tmp, size);
    return true;
}

// Reverses IXDT delta16_zz_bs: byte-join [lo(N)|hi(N)] + un-ZigZag + wrapping u16 prefix sum.
bool unfilter_ixdt(uint8_t* payload, size_t size, uint32_t index_size, F1Scratch* scratch)
{
    if (index_size != 2 || size == 0 || (size & 1u) != 0) return true;
    uint8_t* tmp = scratch->ensure(scratch->ctx, size);
    if (!tmp) return false;

    size_t n = size >> 1;
    const uint8_t* lo = payload;
    const uint8_t* hi = payload + n;
    uint8_t* dst = tmp;
    uint16_t prev = 0;
    for (size_t i = 0; i < n; i++) {
        uint16_t z = (uint16_t)((uint16_t)lo[i] | ((uint16_t)hi[i] << 8));
        uint16_t d = (uint16_t)((z >> 1) ^ (uint16_t)(0u - (z & 1u)));
        prev = (uint16_t)(prev + d);
        dst[0] = (uint8_t)(prev & 0xFFu);
        dst[1] = (uint8_t)(prev >> 8);
        dst += 2;
    }
    memcpy(payload, tmp, size);
    return true;
}

// Fallback sibling lookup for VXHD/IXHD if a container ever places VXDT/IXDT before its header.
uint32_t find_sibling_meta(const uint8_t* buf, size_t base, uint32_t total, const ChnkEntry* kids, uint32_t count,
                           uint32_t want_tag, uint32_t min_size, uint32_t table_end)
{
    for (uint32_t j = 0; j < count; j++) {
        const ChnkEntry& e = kids[j];
        if (e.tag != want_tag || e.size < min_size) continue;
        if (e.offset < table_end || (uint64_t)e.offset + (uint64_t)e.size > total) continue;
        return read_u32(buf + base + e.offset + 12);
    }
    return 0;
}

bool walk_chnk(uint8_t* buf, size_t buf_size, size_t base, size_t span, int depth, F1Scratch* scratch)
{
    if (depth > kMaxDepth || span < 16 || base > buf_size || span > buf_size - base) return false;
    if (read_u32(buf + base) != kCHNK) return false;

    uint32_t total = read_u32(buf + base + 4);
    uint32_t count = read_u32(buf + base + 8);
    uint32_t version = read_u32(buf + base + 12);
    if (version & 0x80000000u) return false;  // LZW-compressed CHNK not valid in uncompressed VEHC
    if (total < 16 || total > span) return false;
    uint64_t table_end64 = 16ull + (uint64_t)count * sizeof(ChnkEntry);
    if (table_end64 > total) return false;
    uint32_t table_end = (uint32_t)table_end64;

    const ChnkEntry* kids = (const ChnkEntry*)(buf + base + 16);
    uint32_t cur_stride = 0;
    uint32_t cur_index_size = 0;

    for (uint32_t j = 0; j < count; j++) {
        const ChnkEntry& e = kids[j];
        if (e.size > 0 && e.offset < table_end) return false;
        if ((uint64_t)e.offset + (uint64_t)e.size > total) return false;

        size_t at = base + e.offset;
        if (e.tag == kVXHD) {
            if (e.size >= kVxhdMinSize) cur_stride = read_u32(buf + at + 12);
            continue;
        }
        if (e.tag == kIXHD) {
            if (e.size >= kIxhdMinSize) cur_index_size = read_u32(buf + at + 12);
            continue;
        }
        if (e.tag == kDXTC) {
            if (!unfilter_dxtc(buf + at, e.size, scratch)) return false;
            continue;
        }
        if (e.tag == kVXDT) {
            uint32_t stride = cur_stride ? cur_stride
                                         : find_sibling_meta(buf, base, total, kids, count, kVXHD, kVxhdMinSize,
                                                             table_end);
            if (!unfilter_vxdt(buf + at, e.size, stride, scratch)) return false;
            continue;
        }
        if (e.tag == kIXDT) {
            uint32_t isz = cur_index_size ? cur_index_size
                                          : find_sibling_meta(buf, base, total, kids, count, kIXHD, kIxhdMinSize,
                                                              table_end);
            if (!unfilter_ixdt(buf + at, e.size, isz, scratch)) return false;
            continue;
        }
        if (e.size >= 16 && read_u32(buf + at) == kCHNK) {
            if (!walk_chnk(buf, buf_size, at, e.size, depth + 1, scratch)) return false;
        }
    }
    return true;
}

}  // namespace

bool zstd_unfilter_f1(uint8_t* buf, size_t size, F1Scratch* scratch)
{
    if (!buf || size < 16) return false;
    LocalScratch local;
    F1Scratch local_cb = {LocalScratch::ensure, &local};
    return walk_chnk(buf, size, 0, size, 0, scratch ? scratch : &local_cb);
}
