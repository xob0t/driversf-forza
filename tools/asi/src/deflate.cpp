// Minimal RFC 1951 raw DEFLATE inflater and IEEE 802.3 CRC-32 for compressed
// car.sp packages (DSFZ v1/v2). Zero heap allocation, strict bounds checking.
#include "deflate.h"

#include <intrin.h>
#include <string.h>

namespace {

constexpr int kMaxBits = 15;
constexpr int kFastBits = 9;
constexpr int kFastMask = (1 << kFastBits) - 1;
constexpr int kMaxLitLen = 288;
constexpr int kMaxDist = 32;

struct BitReader {
    const uint8_t* cur;
    const uint8_t* end;
    uint64_t buf;
    int cnt;

    void init(const uint8_t* src, size_t len)
    {
        cur = src;
        end = src + len;
        buf = 0;
        cnt = 0;
    }

    inline void refill()
    {
        while (cnt <= 56 && cur < end) {
            buf |= (uint64_t)(*cur++) << cnt;
            cnt += 8;
        }
    }

    inline bool ensure(int n)
    {
        if (cnt < n) refill();
        return cnt >= n;
    }

    inline uint32_t peek(int n) const
    {
        return (uint32_t)(buf & ((1ULL << n) - 1));
    }

    inline void drop(int n)
    {
        buf >>= n;
        cnt -= n;
    }

    inline bool read_bits(int n, uint32_t* out)
    {
        if (n == 0) {
            *out = 0;
            return true;
        }
        if (!ensure(n)) return false;
        *out = peek(n);
        drop(n);
        return true;
    }

    // Discard partial bits in the current byte and rewind prefetched whole bytes.
    inline void align_byte()
    {
        int rem = cnt & 7;
        buf >>= rem;
        cnt -= rem;
        cur -= (cnt >> 3);
        buf = 0;
        cnt = 0;
    }
};

struct HuffTable {
    // fast[bits]: low 4 bits = code length (0 = slow path / invalid), high bits = symbol.
    uint16_t fast[1 << kFastBits];
    int32_t first_code[kMaxBits + 1];
    int32_t count[kMaxBits + 1];
    int32_t first_sym[kMaxBits + 1];
    uint16_t syms[kMaxLitLen];
    int max_len;
};

static uint16_t reverse_bits(uint32_t v, int len)
{
    uint32_t r = 0;
    for (int i = 0; i < len; i++) {
        r = (r << 1) | (v & 1);
        v >>= 1;
    }
    return (uint16_t)r;
}

static bool build_huff(HuffTable* t, const uint8_t* lengths, int num_syms, bool allow_empty)
{
    memset(t->fast, 0, sizeof t->fast);
    memset(t->count, 0, sizeof t->count);
    t->max_len = 0;

    int total = 0;
    for (int i = 0; i < num_syms; i++) {
        uint8_t l = lengths[i];
        if (l > kMaxBits) return false;
        if (l > 0) {
            t->count[l]++;
            total++;
            if (l > t->max_len) t->max_len = l;
        }
    }
    if (total == 0) return allow_empty;

    // Validate canonical code space.
    int left = 1;
    for (int l = 1; l <= kMaxBits; l++) {
        left <<= 1;
        left -= t->count[l];
        if (left < 0) return false;  // oversubscribed
    }
    // Incomplete trees are forbidden except a single 1-bit code (allowed by RFC 1951
    // for distance / code-length trees with one active symbol).
    if (left > 0 && !(total == 1 && t->count[1] == 1 && allow_empty)) return false;

    int code = 0;
    int sym_off = 0;
    int next_off[kMaxBits + 1];
    for (int l = 1; l <= kMaxBits; l++) {
        code <<= 1;
        t->first_code[l] = code;
        t->first_sym[l] = sym_off;
        next_off[l] = sym_off;
        code += t->count[l];
        sym_off += t->count[l];
    }

    int next_code[kMaxBits + 1];
    for (int l = 1; l <= kMaxBits; l++) next_code[l] = t->first_code[l];

    for (int s = 0; s < num_syms; s++) {
        int l = lengths[s];
        if (l == 0) continue;
        t->syms[next_off[l]++] = (uint16_t)s;
        int c = next_code[l]++;
        if (l <= kFastBits) {
            uint16_t rev = reverse_bits((uint32_t)c, l);
            uint16_t entry = (uint16_t)((s << 4) | l);
            int step = 1 << l;
            for (int idx = rev; idx < (1 << kFastBits); idx += step) {
                t->fast[idx] = entry;
            }
        }
    }
    return true;
}

static inline bool decode_sym(BitReader* br, const HuffTable* t, int* out_sym)
{
    if (br->cnt < kMaxBits) br->refill();
    uint16_t entry = t->fast[br->buf & kFastMask];
    int len = entry & 0xF;
    if (len != 0) {
        if (br->cnt < len) return false;
        br->drop(len);
        *out_sym = entry >> 4;
        return true;
    }
    if (t->max_len <= kFastBits) return false;
    // Canonical slow path for codes of length 10..15 bits.
    int code = 0;
    int avail = br->cnt;
    uint64_t bits = br->buf;
    for (int l = 1; l <= t->max_len; l++) {
        if (l > avail) return false;
        code = (code << 1) | (int)(bits & 1);
        bits >>= 1;
        int idx = code - t->first_code[l];
        if (idx >= 0 && idx < t->count[l]) {
            br->drop(l);
            *out_sym = t->syms[t->first_sym[l] + idx];
            return true;
        }
    }
    return false;
}

static bool inflate_huff_block(BitReader* br, const HuffTable* lit, const HuffTable* dist,
                               uint8_t* dst, size_t dst_cap, size_t* pos)
{
    static const uint16_t kLenBase[29] = {
        3, 4, 5, 6, 7, 8, 9, 10, 11, 13, 15, 17, 19, 23, 27, 31,
        35, 43, 51, 59, 67, 83, 99, 115, 131, 163, 195, 227, 258,
    };
    static const uint8_t kLenExtra[29] = {
        0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 2, 2, 2, 2,
        3, 3, 3, 3, 4, 4, 4, 4, 5, 5, 5, 5, 0,
    };
    static const uint16_t kDistBase[30] = {
        1, 2, 3, 4, 5, 7, 9, 13, 17, 25, 33, 49, 65, 97, 129, 193,
        257, 385, 513, 769, 1025, 1537, 2049, 3073, 4097, 6145, 8193, 12289, 16385, 24577,
    };
    static const uint8_t kDistExtra[30] = {
        0, 0, 0, 0, 1, 1, 2, 2, 3, 3, 4, 4, 5, 5, 6, 6,
        7, 7, 8, 8, 9, 9, 10, 10, 11, 11, 12, 12, 13, 13,
    };

    size_t out = *pos;
    for (;;) {
        int sym = 0;
        if (!decode_sym(br, lit, &sym)) return false;
        if (sym < 256) {
            if (out >= dst_cap) return false;
            dst[out++] = (uint8_t)sym;
            continue;
        }
        if (sym == 256) {
            *pos = out;
            return true;
        }
        if (sym > 285) return false;

        int li = sym - 257;
        uint32_t extra = 0;
        if (!br->read_bits(kLenExtra[li], &extra)) return false;
        size_t match_len = (size_t)kLenBase[li] + extra;

        int dsym = 0;
        if (!decode_sym(br, dist, &dsym) || dsym >= 30) return false;
        uint32_t dextra = 0;
        if (!br->read_bits(kDistExtra[dsym], &dextra)) return false;
        size_t distance = (size_t)kDistBase[dsym] + dextra;

        if (distance > out || match_len > dst_cap - out) return false;

        uint8_t* wp = dst + out;
        const uint8_t* rp = wp - distance;
        if (distance == 1) {
            memset(wp, *rp, match_len);
        } else if (distance >= match_len) {
            memcpy(wp, rp, match_len);
        } else {
            for (size_t i = 0; i < match_len; i++) wp[i] = rp[i];
        }
        out += match_len;
    }
}

static bool build_fixed_tables(HuffTable* lit, HuffTable* dist)
{
    uint8_t ll[kMaxLitLen];
    for (int i = 0; i <= 143; i++) ll[i] = 8;
    for (int i = 144; i <= 255; i++) ll[i] = 9;
    for (int i = 256; i <= 279; i++) ll[i] = 7;
    for (int i = 280; i <= 287; i++) ll[i] = 8;
    uint8_t dl[kMaxDist];
    memset(dl, 5, sizeof dl);
    return build_huff(lit, ll, kMaxLitLen, false) && build_huff(dist, dl, kMaxDist, false);
}

static bool build_dynamic_tables(BitReader* br, HuffTable* lit, HuffTable* dist)
{
    static const uint8_t kOrder[19] = {
        16, 17, 18, 0, 8, 7, 9, 6, 10, 5, 11, 4, 12, 3, 13, 2, 14, 1, 15,
    };

    uint32_t hlit_r = 0, hdist_r = 0, hclen_r = 0;
    if (!br->read_bits(5, &hlit_r) || !br->read_bits(5, &hdist_r) || !br->read_bits(4, &hclen_r))
        return false;
    int hlit = (int)hlit_r + 257;
    int hdist = (int)hdist_r + 1;
    int hclen = (int)hclen_r + 4;
    if (hlit > 286 || hdist > 32) return false;

    uint8_t cl_lens[19] = {};
    for (int i = 0; i < hclen; i++) {
        uint32_t v = 0;
        if (!br->read_bits(3, &v)) return false;
        cl_lens[kOrder[i]] = (uint8_t)v;
    }
    HuffTable cl_tab;
    if (!build_huff(&cl_tab, cl_lens, 19, true)) return false;

    uint8_t lens[286 + 32];
    int total = hlit + hdist;
    int idx = 0;
    while (idx < total) {
        int sym = 0;
        if (!decode_sym(br, &cl_tab, &sym)) return false;
        if (sym < 16) {
            lens[idx++] = (uint8_t)sym;
        } else if (sym == 16) {
            if (idx == 0) return false;
            uint32_t rep = 0;
            if (!br->read_bits(2, &rep)) return false;
            int n = (int)rep + 3;
            if (idx + n > total) return false;
            uint8_t prev = lens[idx - 1];
            memset(lens + idx, prev, (size_t)n);
            idx += n;
        } else if (sym == 17) {
            uint32_t rep = 0;
            if (!br->read_bits(3, &rep)) return false;
            int n = (int)rep + 3;
            if (idx + n > total) return false;
            memset(lens + idx, 0, (size_t)n);
            idx += n;
        } else if (sym == 18) {
            uint32_t rep = 0;
            if (!br->read_bits(7, &rep)) return false;
            int n = (int)rep + 11;
            if (idx + n > total) return false;
            memset(lens + idx, 0, (size_t)n);
            idx += n;
        } else {
            return false;
        }
    }
    // End-of-block symbol (256) must be present in the literal/length alphabet.
    if (lens[256] == 0) return false;
    return build_huff(lit, lens, hlit, false) && build_huff(dist, lens + hlit, hdist, true);
}

// Lazy-initialized 8x256 slicing-by-8 IEEE 802.3 CRC-32 tables (8 KiB in .bss,
// polynomial 0xEDB88320). Keeps disk footprint unchanged while cutting 21 MiB
// VEHC verification on x86-32 from ~44 ms to <10 ms.
uint32_t g_crc_tab[8][256];
volatile long g_crc_state = 0;  // 0: uninit, 1: initializing, 2: ready

static void ensure_crc_tables()
{
    if (g_crc_state == 2) return;
    if (_InterlockedCompareExchange(&g_crc_state, 1, 0) == 0) {
        for (uint32_t i = 0; i < 256; i++) {
            uint32_t c = i;
            for (int k = 0; k < 8; k++) c = (c & 1u) ? (0xEDB88320u ^ (c >> 1)) : (c >> 1);
            g_crc_tab[0][i] = c;
        }
        for (int s = 1; s < 8; s++) {
            for (uint32_t i = 0; i < 256; i++) {
                uint32_t c = g_crc_tab[s - 1][i];
                g_crc_tab[s][i] = (c >> 8) ^ g_crc_tab[0][c & 0xFFu];
            }
        }
        _InterlockedExchange(&g_crc_state, 2);
    } else {
        while (g_crc_state != 2) _mm_pause();
    }
}

}  // namespace

bool inflate_raw(const uint8_t* src, size_t src_len, uint8_t* dst, size_t dst_cap, size_t* out_len)
{
    if ((!src && src_len) || (!dst && dst_cap)) return false;
    BitReader br;
    br.init(src, src_len);

    HuffTable lit, dist;
    size_t pos = 0;
    for (;;) {
        uint32_t bfinal = 0, btype = 0;
        if (!br.read_bits(1, &bfinal) || !br.read_bits(2, &btype)) return false;

        if (btype == 0) {
            br.align_byte();
            if ((size_t)(br.end - br.cur) < 4) return false;
            uint16_t len = (uint16_t)(br.cur[0] | ((uint16_t)br.cur[1] << 8));
            uint16_t nlen = (uint16_t)(br.cur[2] | ((uint16_t)br.cur[3] << 8));
            br.cur += 4;
            if (len != (uint16_t)~nlen) return false;
            if ((size_t)(br.end - br.cur) < len || len > dst_cap - pos) return false;
            if (len) {
                memcpy(dst + pos, br.cur, len);
                br.cur += len;
                pos += len;
            }
        } else if (btype == 1) {
            if (!build_fixed_tables(&lit, &dist)) return false;
            if (!inflate_huff_block(&br, &lit, &dist, dst, dst_cap, &pos)) return false;
        } else if (btype == 2) {
            if (!build_dynamic_tables(&br, &lit, &dist)) return false;
            if (!inflate_huff_block(&br, &lit, &dist, dst, dst_cap, &pos)) return false;
        } else {
            return false;
        }

        if (bfinal) break;
    }

    br.align_byte();
    if (br.cur != br.end) return false;
    if (out_len) *out_len = pos;
    return true;
}

uint32_t crc32_ieee(const uint8_t* data, size_t len)
{
    if (!data || len == 0) return 0u;
    ensure_crc_tables();
    uint32_t c = 0xFFFFFFFFu;
    const uint8_t* p = data;
    size_t n = len;
    while (n && ((uintptr_t)p & 3u)) {
        c = g_crc_tab[0][(c ^ *p++) & 0xFFu] ^ (c >> 8);
        n--;
    }
    while (n >= 8) {
        uint32_t lo, hi;
        memcpy(&lo, p, 4);
        memcpy(&hi, p + 4, 4);
        c ^= lo;
        c = g_crc_tab[7][c & 0xFFu] ^ g_crc_tab[6][(c >> 8) & 0xFFu] ^ g_crc_tab[5][(c >> 16) & 0xFFu] ^
            g_crc_tab[4][c >> 24] ^ g_crc_tab[3][hi & 0xFFu] ^ g_crc_tab[2][(hi >> 8) & 0xFFu] ^
            g_crc_tab[1][(hi >> 16) & 0xFFu] ^ g_crc_tab[0][hi >> 24];
        p += 8;
        n -= 8;
    }
    while (n--) {
        c = g_crc_tab[0][(c ^ *p++) & 0xFFu] ^ (c >> 8);
    }
    return c ^ 0xFFFFFFFFu;
}
