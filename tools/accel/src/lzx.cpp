#include "accel.h"

#include <cstdint>
#include <cstdlib>
#include <cstring>

// Exact bit-for-bit replacement for formats/lzx.py:xmem_decompress.
// Decompresses Xbox 360 XMemCompress chunked LZX streams (zip method 21).
//
// Return codes:
//   0 : success (*out_written == dst_len)
//  -1 : out of memory
//  -2 : invalid arguments / unsupported window_bits
//  -3 : over-subscribed Huffman table
//  -4 : invalid Huffman code
//  -5 : bad block type
//  -6 : uncompressed block truncated
//  -7 : corrupt or truncated stream
//  -8 : output size mismatch (*out_written != dst_len)

namespace {

constexpr int32_t LZX_OK = 0;
constexpr int32_t LZX_ERR_OOM = -1;
constexpr int32_t LZX_ERR_ARGS = -2;
constexpr int32_t LZX_ERR_OVERSUBSCRIBED = -3;
constexpr int32_t LZX_ERR_INVALID_CODE = -4;
constexpr int32_t LZX_ERR_BAD_BLOCK = -5;
constexpr int32_t LZX_ERR_UNCOMPRESSED_TRUNCATED = -6;
constexpr int32_t LZX_ERR_CORRUPT = -7;
constexpr int32_t LZX_ERR_SIZE_MISMATCH = -8;

constexpr int MIN_MATCH = 2;
constexpr int NUM_CHARS = 256;
constexpr uint32_t VERBATIM = 1;
constexpr uint32_t ALIGNED = 2;
constexpr uint32_t UNCOMPRESSED = 3;
constexpr int PRETREE_SYMBOLS = 20;
constexpr int ALIGNED_SYMBOLS = 8;
constexpr int LENGTH_SYMBOLS = 250;  // 249 + 1
constexpr int MAX_MAIN_ELEMENTS = NUM_CHARS + (50 << 3);  // window_bits == 21 -> 656

constexpr int PRIMARY_BITS = 12;
constexpr int PRIMARY_SIZE = 1 << PRIMARY_BITS;  // 4096
constexpr uint32_t SUB_FLAG = 0x80000000u;

constexpr int POSITION_SLOTS[7] = {30, 32, 34, 36, 38, 42, 50};  // window_bits 15..21

struct LzxTables {
    uint8_t extra_bits[52];
    uint32_t pos_base[51];

    LzxTables() {
        int j = 0;
        for (int i = 0; i < 52; i += 2) {
            extra_bits[i] = static_cast<uint8_t>(j);
            extra_bits[i + 1] = static_cast<uint8_t>(j);
            if (i != 0 && j < 17) {
                ++j;
            }
        }
        uint32_t base = 0;
        for (int i = 0; i < 51; ++i) {
            pos_base[i] = base;
            base += (1u << extra_bits[i]);
        }
    }
};

static const LzxTables g_lzx_tables;

inline uint32_t read_u32_le(const uint8_t* p) {
    return static_cast<uint32_t>(p[0]) | (static_cast<uint32_t>(p[1]) << 8) |
           (static_cast<uint32_t>(p[2]) << 16) | (static_cast<uint32_t>(p[3]) << 24);
}

inline void write_u32_le(uint8_t* p, uint32_t v) {
    p[0] = static_cast<uint8_t>(v & 0xFFu);
    p[1] = static_cast<uint8_t>((v >> 8) & 0xFFu);
    p[2] = static_cast<uint8_t>((v >> 16) & 0xFFu);
    p[3] = static_cast<uint8_t>((v >> 24) & 0xFFu);
}

struct BitReader {
    const uint8_t* data;
    size_t len;
    size_t pos;
    uint64_t buf;
    int left;

    BitReader(const uint8_t* d, size_t n) : data(d), len(n), pos(0), buf(0), left(0) {}

    inline void ensure(int n) {
        if (left >= n) return;
        if (left <= 32 && pos + 4 <= len) {
            const uint32_t w0 = static_cast<uint32_t>(data[pos]) | (static_cast<uint32_t>(data[pos + 1]) << 8);
            const uint32_t w1 = static_cast<uint32_t>(data[pos + 2]) | (static_cast<uint32_t>(data[pos + 3]) << 8);
            pos += 4;
            buf = (buf << 32) | (static_cast<uint64_t>(w0) << 16) | static_cast<uint64_t>(w1);
            left += 32;
            return;
        }
        while (left < n) {
            uint32_t w;
            if (pos + 2 <= len) {
                w = static_cast<uint32_t>(data[pos]) | (static_cast<uint32_t>(data[pos + 1]) << 8);
            } else {
                const uint32_t lo = (pos < len) ? static_cast<uint32_t>(data[pos]) : 0u;
                const uint32_t hi = (pos + 1 < len) ? static_cast<uint32_t>(data[pos + 1]) : 0u;
                w = lo | (hi << 8);
            }
            pos += 2;
            buf = (buf << 16) | static_cast<uint64_t>(w);
            left += 16;
        }
    }

    inline uint32_t read(int n) {
        if (n == 0) return 0u;
        ensure(n);
        left -= n;
        return static_cast<uint32_t>((buf >> left) & ((1ULL << n) - 1ULL));
    }

    inline void realign_for_uncompressed() {
        while (left >= 16) {
            left -= 16;
            pos -= 2;
        }
        if (left == 0) {
            pos += 2;
        }
        buf = 0;
        left = 0;
    }
};

template <int MAX_SYMS>
struct HuffTable {
    static constexpr int SUB_CAP = MAX_SYMS * 16;

    uint32_t primary[PRIMARY_SIZE];
    uint32_t sub[SUB_CAP];
    int table_bits = 0;
    int max_bits = 0;
    uint32_t table_mask = 0;
    uint32_t sub_mask = 0;

    bool build(const uint8_t* lengths, int count) {
        int max_len = 0;
        int len_count[17];
        std::memset(len_count, 0, sizeof(len_count));
        for (int i = 0; i < count; ++i) {
            const int l = lengths[i];
            if (l > 16) return false;
            if (l > 0) {
                len_count[l]++;
                if (l > max_len) max_len = l;
            }
        }
        if (max_len == 0) {
            table_bits = 0;
            max_bits = 0;
            table_mask = 0;
            sub_mask = 0;
            return true;
        }

        // Group symbols by code length in ascending symbol order.
        int offsets[17];
        int total = 0;
        for (int l = 1; l <= max_len; ++l) {
            offsets[l] = total;
            total += len_count[l];
        }
        uint16_t sorted[MAX_SYMS];
        int cursor[17];
        std::memcpy(cursor, offsets, sizeof(offsets));
        for (int i = 0; i < count; ++i) {
            const int l = lengths[i];
            if (l > 0) {
                sorted[cursor[l]++] = static_cast<uint16_t>(i);
            }
        }

        max_bits = max_len;
        if (max_len <= PRIMARY_BITS) {
            table_bits = max_len;
            table_mask = (1u << max_len) - 1u;
            sub_mask = 0u;
            const uint32_t psize = 1u << max_len;
            std::memset(primary, 0, static_cast<size_t>(psize) * sizeof(uint32_t));

            uint32_t code = 0;
            for (int l = 1; l <= max_len; ++l) {
                const int cnt = len_count[l];
                if (cnt > 0) {
                    const uint32_t shift = static_cast<uint32_t>(max_len - l);
                    const uint32_t span = 1u << shift;
                    const uint32_t len_hi = static_cast<uint32_t>(l) << 16;
                    const int base_idx = offsets[l];
                    for (int k = 0; k < cnt; ++k) {
                        if (code >= (1u << l)) return false;
                        const uint32_t start = code << shift;
                        const uint32_t entry = static_cast<uint32_t>(sorted[base_idx + k]) | len_hi;
                        for (uint32_t j = 0; j < span; ++j) {
                            primary[start + j] = entry;
                        }
                        ++code;
                    }
                }
                code <<= 1;
            }
            return true;
        }

        table_bits = PRIMARY_BITS;
        table_mask = (1u << PRIMARY_BITS) - 1u;
        const int sub_bits = max_len - PRIMARY_BITS;
        const uint32_t sub_size = 1u << sub_bits;
        sub_mask = sub_size - 1u;
        std::memset(primary, 0, sizeof(primary));
        uint32_t sub_used = 0;

        uint32_t code = 0;
        for (int l = 1; l <= PRIMARY_BITS; ++l) {
            const int cnt = len_count[l];
            if (cnt > 0) {
                const uint32_t shift = static_cast<uint32_t>(PRIMARY_BITS - l);
                const uint32_t span = 1u << shift;
                const uint32_t len_hi = static_cast<uint32_t>(l) << 16;
                const int base_idx = offsets[l];
                for (int k = 0; k < cnt; ++k) {
                    if (code >= (1u << l)) return false;
                    const uint32_t start = code << shift;
                    const uint32_t entry = static_cast<uint32_t>(sorted[base_idx + k]) | len_hi;
                    for (uint32_t j = 0; j < span; ++j) {
                        primary[start + j] = entry;
                    }
                    ++code;
                }
            }
            code <<= 1;
        }
        for (int l = PRIMARY_BITS + 1; l <= max_len; ++l) {
            const int cnt = len_count[l];
            if (cnt > 0) {
                const uint32_t excess = static_cast<uint32_t>(l - PRIMARY_BITS);
                const uint32_t excess_mask = (1u << excess) - 1u;
                const uint32_t sub_shift = static_cast<uint32_t>(max_len - l);
                const uint32_t sub_span = 1u << sub_shift;
                const uint32_t len_hi = static_cast<uint32_t>(l) << 16;
                const int base_idx = offsets[l];
                for (int k = 0; k < cnt; ++k) {
                    if (code >= (1u << l)) return false;
                    const uint32_t prefix = code >> excess;
                    uint32_t p_entry = primary[prefix];
                    uint32_t sub_base;
                    if (p_entry == 0u) {
                        if (sub_used + sub_size > static_cast<uint32_t>(SUB_CAP)) return false;
                        sub_base = sub_used;
                        sub_used += sub_size;
                        std::memset(sub + sub_base, 0, static_cast<size_t>(sub_size) * sizeof(uint32_t));
                        primary[prefix] = SUB_FLAG | sub_base;
                    } else if ((p_entry & SUB_FLAG) != 0u) {
                        sub_base = p_entry & ~SUB_FLAG;
                    } else {
                        return false;
                    }
                    const uint32_t sub_start = (code & excess_mask) << sub_shift;
                    const uint32_t entry = static_cast<uint32_t>(sorted[base_idx + k]) | len_hi;
                    for (uint32_t j = 0; j < sub_span; ++j) {
                        sub[sub_base + sub_start + j] = entry;
                    }
                    ++code;
                }
            }
            code <<= 1;
        }
        return true;
    }

    inline int decode(BitReader& bits) const {
        if (max_bits == 0) return -1;
        bits.ensure(max_bits);
        const uint32_t p = static_cast<uint32_t>((bits.buf >> (bits.left - table_bits)) & table_mask);
        uint32_t entry = primary[p];
        if (entry & SUB_FLAG) {
            const uint32_t base = entry & ~SUB_FLAG;
            const uint32_t s = static_cast<uint32_t>((bits.buf >> (bits.left - max_bits)) & sub_mask);
            entry = sub[base + s];
        }
        if (entry == 0u) return -1;
        bits.left -= static_cast<int>(entry >> 16);
        return static_cast<int>(entry & 0xFFFFu);
    }
};

struct AlignedTable {
    uint32_t table[128];  // max length is 7 (3-bit lengths)
    int max_bits = 0;
    uint32_t mask = 0;

    bool build(const uint8_t* lengths, int count) {
        int max_len = 0;
        int len_count[8];
        std::memset(len_count, 0, sizeof(len_count));
        for (int i = 0; i < count; ++i) {
            const int l = lengths[i];
            if (l > 7) return false;
            if (l > 0) {
                len_count[l]++;
                if (l > max_len) max_len = l;
            }
        }
        if (max_len == 0) {
            max_bits = 0;
            mask = 0;
            return true;
        }
        max_bits = max_len;
        mask = (1u << max_len) - 1u;
        std::memset(table, 0, (static_cast<size_t>(1) << max_len) * sizeof(uint32_t));

        uint32_t code = 0;
        for (int l = 1; l <= max_len; ++l) {
            if (len_count[l] > 0) {
                const uint32_t shift = static_cast<uint32_t>(max_len - l);
                const uint32_t span = 1u << shift;
                const uint32_t len_hi = static_cast<uint32_t>(l) << 16;
                for (int sym = 0; sym < count; ++sym) {
                    if (lengths[sym] == l) {
                        if (code >= (1u << l)) return false;
                        const uint32_t start = code << shift;
                        const uint32_t entry = static_cast<uint32_t>(sym) | len_hi;
                        for (uint32_t j = 0; j < span; ++j) {
                            table[start + j] = entry;
                        }
                        ++code;
                    }
                }
            }
            code <<= 1;
        }
        return true;
    }

    inline int decode(BitReader& bits) const {
        if (max_bits == 0) return -1;
        bits.ensure(max_bits);
        const uint32_t entry = table[(bits.buf >> (bits.left - max_bits)) & mask];
        if (entry == 0u) return -1;
        bits.left -= static_cast<int>(entry >> 16);
        return static_cast<int>(entry & 0xFFFFu);
    }
};

struct Decoder {
    uint8_t* window = nullptr;
    uint32_t win_size = 0;
    uint32_t win_mask = 0;
    uint32_t window_pos = 0;
    uint32_t frame_pos = 0;
    uint32_t r0 = 1;
    uint32_t r1 = 1;
    uint32_t r2 = 1;
    int main_elements = 0;
    bool header_read = false;
    uint32_t block_type = 0;
    uint32_t block_length = 0;
    int64_t block_remaining = 0;
    int64_t intel_filesize = 0;
    int64_t intel_curpos = 0;
    bool intel_started = false;

    uint8_t main_lengths[MAX_MAIN_ELEMENTS];
    uint8_t length_lengths[LENGTH_SYMBOLS];
    HuffTable<MAX_MAIN_ELEMENTS> main_table;
    HuffTable<LENGTH_SYMBOLS> length_table;
    HuffTable<PRETREE_SYMBOLS> pre_table;
    AlignedTable aligned_table;

    bool init(int32_t window_bits) {
        if (window_bits < 15 || window_bits > 21) return false;
        win_size = 1u << window_bits;
        win_mask = win_size - 1u;
        window_pos = 0;
        frame_pos = 0;
        r0 = r1 = r2 = 1u;
        main_elements = NUM_CHARS + (POSITION_SLOTS[window_bits - 15] << 3);
        header_read = false;
        block_type = 0;
        block_length = 0;
        block_remaining = 0;
        intel_filesize = 0;
        intel_curpos = 0;
        intel_started = false;
        main_table.max_bits = 0;
        length_table.max_bits = 0;
        pre_table.max_bits = 0;
        aligned_table.max_bits = 0;
        window = static_cast<uint8_t*>(std::calloc(win_size, 1));
        if (!window) return false;
        std::memset(main_lengths, 0, sizeof(main_lengths));
        std::memset(length_lengths, 0, sizeof(length_lengths));
        return true;
    }

    void destroy() {
        std::free(window);
        window = nullptr;
    }

    int32_t read_lengths(BitReader& bits, uint8_t* lengths, int first, int last) {
        uint8_t pre[PRETREE_SYMBOLS];
        for (int i = 0; i < PRETREE_SYMBOLS; ++i) {
            pre[i] = static_cast<uint8_t>(bits.read(4));
        }
        if (!pre_table.build(pre, PRETREE_SYMBOLS)) {
            return LZX_ERR_OVERSUBSCRIBED;
        }
        int x = first;
        while (x < last) {
            const int z = pre_table.decode(bits);
            if (z < 0) return LZX_ERR_INVALID_CODE;
            if (z == 17) {
                const int run = static_cast<int>(bits.read(4)) + 4;
                if (x + run > last) return LZX_ERR_CORRUPT;
                std::memset(lengths + x, 0, static_cast<size_t>(run));
                x += run;
            } else if (z == 18) {
                const int run = static_cast<int>(bits.read(5)) + 20;
                if (x + run > last) return LZX_ERR_CORRUPT;
                std::memset(lengths + x, 0, static_cast<size_t>(run));
                x += run;
            } else if (z == 19) {
                const int run = static_cast<int>(bits.read(1)) + 4;
                if (x + run > last) return LZX_ERR_CORRUPT;
                const int z2 = pre_table.decode(bits);
                if (z2 < 0) return LZX_ERR_INVALID_CODE;
                int val = (static_cast<int>(lengths[x]) - z2) % 17;
                if (val < 0) val += 17;
                std::memset(lengths + x, val, static_cast<size_t>(run));
                x += run;
            } else {
                int val = static_cast<int>(lengths[x]) - z;
                if (val < 0) val += 17;
                lengths[x] = static_cast<uint8_t>(val);
                ++x;
            }
        }
        return LZX_OK;
    }

    int32_t read_block_header(BitReader& bits) {
        block_type = bits.read(3);
        block_length = (bits.read(16) << 8) | bits.read(8);
        block_remaining = static_cast<int64_t>(block_length);
        if (block_type == ALIGNED) {
            uint8_t aligned_len[ALIGNED_SYMBOLS];
            for (int i = 0; i < ALIGNED_SYMBOLS; ++i) {
                aligned_len[i] = static_cast<uint8_t>(bits.read(3));
            }
            if (!aligned_table.build(aligned_len, ALIGNED_SYMBOLS)) {
                return LZX_ERR_OVERSUBSCRIBED;
            }
        }
        if (block_type == VERBATIM || block_type == ALIGNED) {
            int32_t rc = read_lengths(bits, main_lengths, 0, 256);
            if (rc != LZX_OK) return rc;
            rc = read_lengths(bits, main_lengths, 256, main_elements);
            if (rc != LZX_OK) return rc;
            if (!main_table.build(main_lengths, main_elements)) {
                return LZX_ERR_OVERSUBSCRIBED;
            }
            if (main_lengths[0xE8] != 0) {
                intel_started = true;
            }
            rc = read_lengths(bits, length_lengths, 0, 249);
            if (rc != LZX_OK) return rc;
            if (!length_table.build(length_lengths, LENGTH_SYMBOLS)) {
                return LZX_ERR_OVERSUBSCRIBED;
            }
            return LZX_OK;
        }
        if (block_type == UNCOMPRESSED) {
            intel_started = true;
            bits.realign_for_uncompressed();
            if (bits.pos + 12 > bits.len) {
                return LZX_ERR_UNCOMPRESSED_TRUNCATED;
            }
            r0 = read_u32_le(bits.data + bits.pos);
            r1 = read_u32_le(bits.data + bits.pos + 4);
            r2 = read_u32_le(bits.data + bits.pos + 8);
            bits.pos += 12;
            return LZX_OK;
        }
        return LZX_ERR_BAD_BLOCK;
    }

    inline void copy_match(uint32_t& wp, uint32_t offset, uint32_t match_length) {
        const uint32_t mask = win_mask;
        uint32_t src_pos = (wp - offset) & mask;
        if (wp + match_length <= win_size && src_pos + match_length <= win_size) {
            if (wp >= src_pos + match_length || src_pos >= wp + match_length) {
                std::memcpy(window + wp, window + src_pos, match_length);
            } else if (wp < src_pos) {
                std::memmove(window + wp, window + src_pos, match_length);
            } else if (offset == 1u) {
                std::memset(window + wp, window[src_pos], match_length);
            } else if (src_pos != wp) {
                for (uint32_t i = 0; i < match_length; ++i) {
                    window[wp + i] = window[src_pos + i];
                }
            }
            wp = (wp + match_length) & mask;
        } else {
            for (uint32_t i = 0; i < match_length; ++i) {
                window[wp] = window[src_pos];
                wp = (wp + 1u) & mask;
                src_pos = (src_pos + 1u) & mask;
            }
        }
    }

    void undo_e8(uint8_t* out, uint32_t out_len) const {
        const int64_t curpos = intel_curpos;
        const int64_t size = intel_filesize;
        uint32_t i = 0;
        const uint32_t end = out_len - 10u;
        while (i < end) {
            const void* found = std::memchr(out + i, 0xE8, static_cast<size_t>(end - i));
            if (!found) break;
            i = static_cast<uint32_t>(static_cast<const uint8_t*>(found) - out);
            const int32_t abs_s32 = static_cast<int32_t>(read_u32_le(out + i + 1));
            const int64_t absolute = static_cast<int64_t>(abs_s32);
            if (-curpos - static_cast<int64_t>(i) <= absolute && absolute < size) {
                const int64_t relative = (absolute >= 0) ? (absolute - (curpos + static_cast<int64_t>(i)))
                                                         : (absolute + size);
                write_u32_le(out + i + 1, static_cast<uint32_t>(relative));
            }
            i += 5u;
        }
    }

    int32_t decompress_chunk(const uint8_t* data, size_t data_len, uint8_t* out, uint32_t out_len) {
        if (out_len > win_size) return LZX_ERR_CORRUPT;
        BitReader bits(data, data_len);
        if (!header_read) {
            if (bits.read(1)) {
                const uint32_t hi = bits.read(16);
                const uint32_t lo = bits.read(16);
                intel_filesize = static_cast<int64_t>((static_cast<uint64_t>(hi) << 16) | static_cast<uint64_t>(lo));
            }
            header_read = true;
        }

        const uint32_t mask = win_mask;
        const uint8_t* extra_bits = g_lzx_tables.extra_bits;
        const uint32_t* pos_base = g_lzx_tables.pos_base;
        const uint32_t start_pos = frame_pos;
        int64_t togo = static_cast<int64_t>(out_len) - static_cast<int64_t>((window_pos - start_pos) & mask);

        while (togo > 0) {
            if (block_remaining < 0) return LZX_ERR_CORRUPT;
            if (block_remaining == 0) {
                const int32_t rc = read_block_header(bits);
                if (rc != LZX_OK) return rc;
                if (block_remaining == 0) continue;
            }
            int64_t this_run = (block_remaining < togo) ? block_remaining : togo;
            togo -= this_run;
            block_remaining -= this_run;
            uint32_t wp = window_pos;

            if (block_type == UNCOMPRESSED) {
                if (bits.pos > bits.len || static_cast<uint64_t>(this_run) > static_cast<uint64_t>(bits.len - bits.pos)) {
                    return LZX_ERR_UNCOMPRESSED_TRUNCATED;
                }
                const uint32_t run32 = static_cast<uint32_t>(this_run);
                const uint32_t first = (run32 < win_size - wp) ? run32 : (win_size - wp);
                std::memcpy(window + wp, bits.data + bits.pos, first);
                if (first < run32) {
                    const uint32_t rem = run32 - first;
                    std::memcpy(window, bits.data + bits.pos + first, rem);
                    wp = rem & mask;
                } else {
                    wp = (wp + first) & mask;
                }
                bits.pos += run32;
                if (block_remaining == 0 && (block_length & 1u)) {
                    bits.pos += 1;
                }
                window_pos = wp;
                continue;
            }

            uint32_t lr0 = r0, lr1 = r1, lr2 = r2;
            if (block_type == VERBATIM) {
                while (this_run > 0) {
                    int element = main_table.decode(bits);
                    if (element < 0) return LZX_ERR_INVALID_CODE;
                    if (element < NUM_CHARS) {
                        window[wp] = static_cast<uint8_t>(element);
                        wp = (wp + 1u) & mask;
                        --this_run;
                        continue;
                    }
                    element -= NUM_CHARS;
                    uint32_t match_length = static_cast<uint32_t>(element & 7);
                    if (match_length == 7u) {
                        const int lsym = length_table.decode(bits);
                        if (lsym < 0) return LZX_ERR_INVALID_CODE;
                        match_length += static_cast<uint32_t>(lsym);
                    }
                    match_length += MIN_MATCH;
                    const int slot = element >> 3;
                    uint32_t offset;
                    if (slot > 2) {
                        if (slot != 3) {
                            const int extra = extra_bits[slot];
                            offset = pos_base[slot] - 2u + (extra ? bits.read(extra) : 0u);
                        } else {
                            offset = 1u;
                        }
                        lr2 = lr1;
                        lr1 = lr0;
                        lr0 = offset;
                    } else if (slot == 0) {
                        offset = lr0;
                    } else if (slot == 1) {
                        offset = lr1;
                        lr1 = lr0;
                        lr0 = offset;
                    } else {
                        offset = lr2;
                        lr2 = lr0;
                        lr0 = offset;
                    }
                    copy_match(wp, offset, match_length);
                    this_run -= static_cast<int64_t>(match_length);
                }
            } else {
                // ALIGNED block
                while (this_run > 0) {
                    int element = main_table.decode(bits);
                    if (element < 0) return LZX_ERR_INVALID_CODE;
                    if (element < NUM_CHARS) {
                        window[wp] = static_cast<uint8_t>(element);
                        wp = (wp + 1u) & mask;
                        --this_run;
                        continue;
                    }
                    element -= NUM_CHARS;
                    uint32_t match_length = static_cast<uint32_t>(element & 7);
                    if (match_length == 7u) {
                        const int lsym = length_table.decode(bits);
                        if (lsym < 0) return LZX_ERR_INVALID_CODE;
                        match_length += static_cast<uint32_t>(lsym);
                    }
                    match_length += MIN_MATCH;
                    const int slot = element >> 3;
                    uint32_t offset;
                    if (slot > 2) {
                        const int extra = extra_bits[slot];
                        if (extra > 3) {
                            const uint32_t verbatim = bits.read(extra - 3);
                            const int asym = aligned_table.decode(bits);
                            if (asym < 0) return LZX_ERR_INVALID_CODE;
                            offset = pos_base[slot] - 2u + (verbatim << 3) + static_cast<uint32_t>(asym);
                        } else if (extra == 3) {
                            const int asym = aligned_table.decode(bits);
                            if (asym < 0) return LZX_ERR_INVALID_CODE;
                            offset = pos_base[slot] - 2u + static_cast<uint32_t>(asym);
                        } else if (extra > 0) {
                            offset = pos_base[slot] - 2u + bits.read(extra);
                        } else {
                            offset = 1u;
                        }
                        lr2 = lr1;
                        lr1 = lr0;
                        lr0 = offset;
                    } else if (slot == 0) {
                        offset = lr0;
                    } else if (slot == 1) {
                        offset = lr1;
                        lr1 = lr0;
                        lr0 = offset;
                    } else {
                        offset = lr2;
                        lr2 = lr0;
                        lr0 = offset;
                    }
                    copy_match(wp, offset, match_length);
                    this_run -= static_cast<int64_t>(match_length);
                }
            }
            r0 = lr0;
            r1 = lr1;
            r2 = lr2;
            window_pos = wp;
            if (this_run < 0) {
                block_remaining += this_run;
                togo += this_run;
                if (block_remaining < 0) return LZX_ERR_CORRUPT;
            }
        }

        frame_pos = (start_pos + out_len) & mask;
        if (start_pos + out_len <= win_size) {
            std::memcpy(out, window + start_pos, out_len);
        } else {
            const uint32_t first = win_size - start_pos;
            std::memcpy(out, window + start_pos, first);
            std::memcpy(out + first, window, out_len - first);
        }
        if (intel_filesize != 0 && intel_started && out_len > 10u) {
            undo_e8(out, out_len);
        }
        intel_curpos += static_cast<int64_t>(out_len);
        return LZX_OK;
    }
};

}  // namespace

DSFF_API int32_t dsff_lzx_decompress(
    const uint8_t* src,
    int64_t src_len,
    uint8_t* dst,
    int64_t dst_len,
    int32_t window_bits,
    int64_t* out_written
) {
    if (out_written) *out_written = 0;
    if (src_len < 0 || dst_len < 0 || window_bits < 15 || window_bits > 21) {
        return LZX_ERR_ARGS;
    }
    if ((src_len > 0 && src == nullptr) || (dst_len > 0 && dst == nullptr)) {
        return LZX_ERR_ARGS;
    }
    if (dst_len == 0) {
        return LZX_OK;
    }

    Decoder* dec = static_cast<Decoder*>(std::malloc(sizeof(Decoder)));
    if (!dec) return LZX_ERR_OOM;
    dec->window = nullptr;
    if (!dec->init(window_bits)) {
        dec->destroy();
        std::free(dec);
        return LZX_ERR_OOM;
    }

    int64_t written = 0;
    int64_t pos = 0;
    int32_t rc = LZX_OK;

    while (written < dst_len && pos < src_len) {
        uint32_t frame = 0;
        uint32_t chunk = 0;
        if (src[pos] == 0xFFu) {
            if (pos + 5 > src_len) {
                rc = LZX_ERR_CORRUPT;
                break;
            }
            frame = (static_cast<uint32_t>(src[pos + 1]) << 8) | static_cast<uint32_t>(src[pos + 2]);
            chunk = (static_cast<uint32_t>(src[pos + 3]) << 8) | static_cast<uint32_t>(src[pos + 4]);
            pos += 5;
        } else {
            if (pos + 2 > src_len) {
                rc = LZX_ERR_CORRUPT;
                break;
            }
            frame = 32768u;
            chunk = (static_cast<uint32_t>(src[pos]) << 8) | static_cast<uint32_t>(src[pos + 1]);
            pos += 2;
        }
        if (chunk == 0u || frame == 0u) {
            break;
        }
        const int64_t rem = dst_len - written;
        if (static_cast<int64_t>(frame) > rem) {
            frame = static_cast<uint32_t>(rem);
        }
        const int64_t avail = src_len - pos;
        const size_t chunk_len = (static_cast<int64_t>(chunk) < avail) ? static_cast<size_t>(chunk)
                                                                       : static_cast<size_t>(avail);
        rc = dec->decompress_chunk(src + pos, chunk_len, dst + written, frame);
        if (rc != LZX_OK) {
            break;
        }
        written += static_cast<int64_t>(frame);
        pos += static_cast<int64_t>(chunk);
    }

    dec->destroy();
    std::free(dec);

    if (out_written) *out_written = written;
    if (rc != LZX_OK) return rc;
    if (written != dst_len) return LZX_ERR_SIZE_MISMATCH;
    return LZX_OK;
}
