// Virtual media\Fonts.fchunk injection for .dsfcar car packages.
// Self-contained PNG (RFC 1951 DEFLATE + 5 PNG scanline filters) + DXT5 block
// encoder + CHNK builder; imports only KERNEL32.dll (static CRT /MT).
#include "font_virtual.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "patch.h"

namespace {

constexpr uint32_t tag4(char a, char b, char c, char d)
{
    return (uint32_t)(uint8_t)a | ((uint32_t)(uint8_t)b << 8) | ((uint32_t)(uint8_t)c << 16) |
           ((uint32_t)(uint8_t)d << 24);
}

const uint32_t kCHNK = tag4('C', 'H', 'N', 'K');
const uint32_t kPCKG = tag4('P', 'C', 'K', 'G');
const uint32_t kMDXN = tag4('M', 'D', 'X', 'N');
const uint32_t kNONR = tag4('N', 'O', 'N', 'R');
const uint32_t kDRSP = tag4('D', 'R', 'S', 'P');
const uint32_t kTEXC = tag4('T', 'E', 'X', 'C');
const uint32_t kUIDC = tag4('U', 'I', 'D', 'C');
const uint32_t kDXTC = tag4('D', 'X', 'T', 'C');
const uint32_t kMDID = tag4('M', 'D', 'I', 'D');
const uint32_t kFNTD = tag4('F', 'N', 'T', 'D');
const uint32_t kDDS = tag4('D', 'D', 'S', ' ');
const uint32_t kDXT5 = tag4('D', 'X', 'T', '5');

const uint32_t kVehiclesFontId = 0x6FFB8415u;
const uint64_t kForzaLogoUid = 0x2D2E5AF07EEF12F0ULL;  // gui_assets.FORZA_LOGO_UID f012ef7ef05a2e2d
const uint16_t kCell = 99;
const uint16_t kWideFirst = 0x100;
const uint16_t kHudSlotCodes[] = {1, 2, 3, 4, 5, 6, 7, 8, 14, 15, 16, 17};
const uint32_t kMaxGlyphs = 4096;
// High-res multi-emblem atlas layout (#928) matching gui_assets.EMBLEM_ATLAS_SIZE / EMBLEM_TILE_SIZE
// and mod_hud.cpp kEmblemDx/Dy: 12 slots of 412x292 px (103x73 DXT5 blocks) packed into one
// 2048x1024 DXT5 atlas with a full 12-level mipmap chain. Scaling CARD_SF_BOX (242,2,345,75) by 4
// aligns every slot exactly on 4x4 DXT5 blocks at (242 + dx, 2 + dy) with 36x28 px transparent
// gutters between slots. Legacy 512x256 emblem.dds inputs are decoded from CARD_SF_BOX and upscaled.
const uint32_t kMaxEmblems = 12;
const uint32_t kLegacyAtlasW = 512, kLegacyAtlasH = 256;
const uint32_t kSfBoxX0 = 242, kSfBoxY0 = 2, kSfBoxW = 103, kSfBoxH = 73;
const uint32_t kTileW = kSfBoxW * 4, kTileH = kSfBoxH * 4;       // 412 x 292
const uint32_t kTileBw = kTileW / 4, kTileBh = kTileH / 4;       // 103 x 73 DXT5 blocks
const uint32_t kHiresAtlasW = 2048, kHiresAtlasH = 1024;
const uint32_t kHiresAtlasMips = 12;                             // 2048x1024 down to 1x1
const uint32_t kHiresAtlasPayload = 2796240u;                    // sum of max(1,w>>2)*max(1,h>>2)*16 over 12 mips
const uint32_t kEmblemSrcBx = 60, kEmblemSrcBy = 0, kEmblemBw = 27, kEmblemBh = 19;
const int kEmblemDx[kMaxEmblems] = {0, 112, -112, -224, 0, 112, -112, -224, 0, 112, -112, -224};
const int kEmblemDy[kMaxEmblems] = {0, 0, 0, 0, 80, 80, 80, 80, 160, 160, 160, 160};

const char kTexcName[] = "Texture";
const uint8_t kTexcNameLen = 7;
const char kUidcName[] = "UID";
const uint8_t kUidcNameLen = 3;
const char kDxtcName[] = "DDS";
const uint8_t kDxtcNameLen = 3;

#pragma pack(push, 1)
struct ChnkEntry {
    uint32_t tag;
    uint32_t offset;
    uint8_t version;
    uint8_t name_len;
    uint8_t align_log2;
    uint8_t reserved;
    uint32_t size;
};

struct FntdGlyph {
    uint16_t code, x, y, w, h, x_off, y_off, advance, cell, page;
};
#pragma pack(pop)
static_assert(sizeof(ChnkEntry) == 16, "ChnkEntry");
static_assert(sizeof(FntdGlyph) == 20, "FntdGlyph");

uint32_t align_up(uint32_t v, uint32_t a) { return (v + a - 1u) & ~(a - 1u); }

uint32_t be32(const uint8_t* p)
{
    return ((uint32_t)p[0] << 24) | ((uint32_t)p[1] << 16) | ((uint32_t)p[2] << 8) | (uint32_t)p[3];
}

bool read_file_all(const char* path, uint8_t** out_buf, uint32_t* out_size, uint32_t max_size)
{
    *out_buf = nullptr;
    *out_size = 0;
    HANDLE h = CreateFileA(path, GENERIC_READ, FILE_SHARE_READ, nullptr, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (h == INVALID_HANDLE_VALUE) return false;
    LARGE_INTEGER fsize = {};
    if (!GetFileSizeEx(h, &fsize) || fsize.QuadPart <= 0 || fsize.QuadPart > max_size) {
        CloseHandle(h);
        return false;
    }
    uint32_t sz = (uint32_t)fsize.QuadPart;
    uint8_t* buf = (uint8_t*)HeapAlloc(GetProcessHeap(), 0, sz);
    if (!buf) {
        CloseHandle(h);
        return false;
    }
    uint32_t left = sz, pos = 0;
    bool ok = true;
    while (left) {
        DWORD got = 0;
        if (!ReadFile(h, buf + pos, left, &got, nullptr) || got == 0) {
            ok = false;
            break;
        }
        pos += got;
        left -= got;
    }
    CloseHandle(h);
    if (!ok) {
        HeapFree(GetProcessHeap(), 0, buf);
        return false;
    }
    *out_buf = buf;
    *out_size = sz;
    return true;
}

bool pread_exact(HANDLE h, uint32_t pos, void* buf, uint32_t n)
{
    uint8_t* out = (uint8_t*)buf;
    uint32_t left = n, at = pos;
    while (left) {
        OVERLAPPED o = {};
        o.Offset = at;
        DWORD got = 0;
        if (!ReadFile(h, out, left, &got, &o) || got == 0) return false;
        out += got;
        at += got;
        left -= got;
    }
    return true;
}

// ---- RFC 1951 DEFLATE inflate (stored, fixed Huffman, dynamic Huffman) ----

struct BitReader {
    const uint8_t* data;
    uint32_t size;
    uint32_t byte_pos;
    uint32_t bit_buf;
    int bit_cnt;

    void fill(int n)
    {
        while (bit_cnt < n && byte_pos < size) {
            bit_buf |= (uint32_t)data[byte_pos++] << bit_cnt;
            bit_cnt += 8;
        }
    }

    bool read_bits(int n, uint32_t* out)
    {
        fill(n);
        if (bit_cnt < n) return false;
        *out = bit_buf & ((1u << n) - 1u);
        bit_buf >>= n;
        bit_cnt -= n;
        return true;
    }

    void align_byte()
    {
        int drop = bit_cnt & 7;
        bit_buf >>= drop;
        bit_cnt -= drop;
    }
};

struct HuffTable {
    static const int kMaxBits = 15;
    uint16_t count[kMaxBits + 1];
    uint16_t sym[320];
    int max_sym;

    bool build(const uint8_t* lengths, int n)
    {
        memset(count, 0, sizeof count);
        max_sym = n;
        for (int i = 0; i < n; i++) {
            if (lengths[i] > kMaxBits) return false;
            count[lengths[i]]++;
        }
        if (count[0] == n) return true;  // empty table
        int left = 1;
        for (int b = 1; b <= kMaxBits; b++) {
            left = (left << 1) - count[b];
            if (left < 0) return false;
        }
        uint16_t offs[kMaxBits + 1];
        offs[1] = 0;
        for (int b = 1; b < kMaxBits; b++) offs[b + 1] = (uint16_t)(offs[b] + count[b]);
        for (int i = 0; i < n; i++)
            if (lengths[i]) sym[offs[lengths[i]]++] = (uint16_t)i;
        return true;
    }

    bool decode(BitReader* br, uint16_t* out) const
    {
        int code = 0, first = 0, index = 0;
        for (int b = 1; b <= kMaxBits; b++) {
            uint32_t bit = 0;
            if (!br->read_bits(1, &bit)) return false;
            code |= (int)bit;
            int c = count[b];
            if (code - c < first) {
                *out = sym[index + (code - first)];
                return true;
            }
            index += c;
            first = (first + c) << 1;
            code <<= 1;
        }
        return false;
    }
};

bool inflate_zlib(const uint8_t* src, uint32_t src_len, uint8_t* dst, uint32_t dst_len)
{
    if (src_len < 6) return false;
    uint8_t cmf = src[0], flg = src[1];
    if ((cmf & 0x0Fu) != 8 || (((uint32_t)cmf * 256u + flg) % 31u) != 0 || (flg & 0x20u)) return false;

    static const uint16_t kLenBase[29] = {3,  4,  5,  6,  7,  8,  9,  10, 11,  13,  15,  17,  19,  23, 27,
                                          31, 35, 43, 51, 59, 67, 83, 99, 115, 131, 163, 195, 227, 258};
    static const uint8_t kLenExtra[29] = {0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 2, 2, 2,
                                          2, 3, 3, 3, 3, 4, 4, 4, 4, 5, 5, 5, 5, 0};
    static const uint16_t kDistBase[30] = {1,    2,    3,    4,    5,    7,    9,    13,    17,    25,
                                           33,   49,   65,   97,   129,  193,  257,  385,   513,   769,
                                           1025, 1537, 2049, 3073, 4097, 6145, 8193, 12289, 16385, 24577};
    static const uint8_t kDistExtra[30] = {0, 0, 0, 0, 1, 1, 2, 2,  3,  3,  4,  4,  5,  5,  6,
                                           6, 7, 7, 8, 8, 9, 9, 10, 10, 11, 11, 12, 12, 13, 13};
    static const uint8_t kClOrder[19] = {16, 17, 18, 0, 8, 7, 9, 6, 10, 5, 11, 4, 12, 3, 13, 2, 14, 1, 15};

    BitReader br = {src + 2, src_len - 2, 0, 0, 0};
    uint32_t out_pos = 0;
    uint32_t bfinal = 0;
    do {
        uint32_t btype = 0;
        if (!br.read_bits(1, &bfinal) || !br.read_bits(2, &btype)) return false;
        if (btype == 0) {
            br.align_byte();
            uint32_t lo = 0, hi = 0;
            if (!br.read_bits(16, &lo) || !br.read_bits(16, &hi)) return false;
            if (((lo ^ hi) & 0xFFFFu) != 0xFFFFu) return false;
            if (out_pos + lo > dst_len) return false;
            for (uint32_t i = 0; i < lo; i++) {
                uint32_t b = 0;
                if (!br.read_bits(8, &b)) return false;
                dst[out_pos++] = (uint8_t)b;
            }
        } else if (btype == 1 || btype == 2) {
            HuffTable lit_tab = {}, dist_tab = {};
            if (btype == 1) {
                uint8_t lens[288], dlens[32];
                for (int i = 0; i <= 143; i++) lens[i] = 8;
                for (int i = 144; i <= 255; i++) lens[i] = 9;
                for (int i = 256; i <= 279; i++) lens[i] = 7;
                for (int i = 280; i <= 287; i++) lens[i] = 8;
                for (int i = 0; i < 32; i++) dlens[i] = 5;
                if (!lit_tab.build(lens, 288) || !dist_tab.build(dlens, 32)) return false;
            } else {
                uint32_t hlit = 0, hdist = 0, hclen = 0;
                if (!br.read_bits(5, &hlit) || !br.read_bits(5, &hdist) || !br.read_bits(4, &hclen)) return false;
                hlit += 257;
                hdist += 1;
                hclen += 4;
                if (hlit > 286 || hdist > 32) return false;
                uint8_t cl_lens[19] = {};
                for (uint32_t i = 0; i < hclen; i++) {
                    uint32_t v = 0;
                    if (!br.read_bits(3, &v)) return false;
                    cl_lens[kClOrder[i]] = (uint8_t)v;
                }
                HuffTable cl_tab = {};
                if (!cl_tab.build(cl_lens, 19)) return false;
                uint8_t all_lens[320] = {};
                uint32_t total = hlit + hdist;
                uint32_t idx = 0;
                while (idx < total) {
                    uint16_t sym = 0;
                    if (!cl_tab.decode(&br, &sym)) return false;
                    if (sym < 16) {
                        all_lens[idx++] = (uint8_t)sym;
                    } else if (sym == 16) {
                        uint32_t rep = 0;
                        if (idx == 0 || !br.read_bits(2, &rep)) return false;
                        rep += 3;
                        uint8_t prev = all_lens[idx - 1];
                        if (idx + rep > total) return false;
                        while (rep--) all_lens[idx++] = prev;
                    } else if (sym == 17) {
                        uint32_t rep = 0;
                        if (!br.read_bits(3, &rep)) return false;
                        rep += 3;
                        if (idx + rep > total) return false;
                        while (rep--) all_lens[idx++] = 0;
                    } else if (sym == 18) {
                        uint32_t rep = 0;
                        if (!br.read_bits(7, &rep)) return false;
                        rep += 11;
                        if (idx + rep > total) return false;
                        while (rep--) all_lens[idx++] = 0;
                    } else {
                        return false;
                    }
                }
                if (!lit_tab.build(all_lens, (int)hlit) || !dist_tab.build(all_lens + hlit, (int)hdist)) return false;
            }
            for (;;) {
                uint16_t sym = 0;
                if (!lit_tab.decode(&br, &sym)) return false;
                if (sym < 256) {
                    if (out_pos >= dst_len) return false;
                    dst[out_pos++] = (uint8_t)sym;
                } else if (sym == 256) {
                    break;
                } else {
                    int li = sym - 257;
                    if (li < 0 || li >= 29) return false;
                    uint32_t extra = 0;
                    if (kLenExtra[li] && !br.read_bits(kLenExtra[li], &extra)) return false;
                    uint32_t length = kLenBase[li] + extra;
                    uint16_t dsym = 0;
                    if (!dist_tab.decode(&br, &dsym) || dsym >= 30) return false;
                    uint32_t dextra = 0;
                    if (kDistExtra[dsym] && !br.read_bits(kDistExtra[dsym], &dextra)) return false;
                    uint32_t dist = kDistBase[dsym] + dextra;
                    if (dist == 0 || dist > out_pos || out_pos + length > dst_len) return false;
                    for (uint32_t k = 0; k < length; k++) dst[out_pos + k] = dst[out_pos - dist + k];
                    out_pos += length;
                }
            }
        } else {
            return false;
        }
    } while (!bfinal);
    return out_pos == dst_len;
}

uint8_t paeth(uint8_t a, uint8_t b, uint8_t c)
{
    int p = (int)a + (int)b - (int)c;
    int pa = abs(p - (int)a);
    int pb = abs(p - (int)b);
    int pc = abs(p - (int)c);
    if (pa <= pb && pa <= pc) return a;
    return pb <= pc ? b : c;
}

// Decodes an 8-bit RGBA non-interlaced PNG into a HeapAlloc'd RGBA8 buffer.
bool decode_png_rgba(const uint8_t* png, uint32_t len, uint32_t* out_w, uint32_t* out_h, uint8_t** out_rgba)
{
    *out_w = *out_h = 0;
    *out_rgba = nullptr;
    static const uint8_t kSig[8] = {0x89, 'P', 'N', 'G', '\r', '\n', 0x1A, '\n'};
    if (len < 33 || memcmp(png, kSig, 8) != 0) return false;

    uint32_t w = 0, h = 0;
    bool got_ihdr = false;
    uint32_t idat_total = 0;
    uint32_t pos = 8;
    while (pos + 12 <= len) {
        uint32_t clen = be32(png + pos);
        if (pos + 12ULL + clen > len) return false;
        const uint8_t* type = png + pos + 4;
        const uint8_t* cdata = png + pos + 8;
        if (memcmp(type, "IHDR", 4) == 0) {
            if (clen != 13) return false;
            w = be32(cdata + 0);
            h = be32(cdata + 4);
            if (w == 0 || h == 0 || w > 256 || h > 256) return false;
            if (cdata[8] != 8 || cdata[9] != 6 || cdata[10] != 0 || cdata[11] != 0 || cdata[12] != 0) return false;
            got_ihdr = true;
        } else if (memcmp(type, "IDAT", 4) == 0) {
            idat_total += clen;
        } else if (memcmp(type, "IEND", 4) == 0) {
            break;
        }
        pos += 12 + clen;
    }
    if (!got_ihdr || idat_total == 0) return false;

    uint8_t* zbuf = (uint8_t*)HeapAlloc(GetProcessHeap(), 0, idat_total);
    if (!zbuf) return false;
    uint32_t zpos = 0;
    pos = 8;
    while (pos + 12 <= len) {
        uint32_t clen = be32(png + pos);
        if (pos + 12ULL + clen > len) break;
        if (memcmp(png + pos + 4, "IDAT", 4) == 0) {
            memcpy(zbuf + zpos, png + pos + 8, clen);
            zpos += clen;
        } else if (memcmp(png + pos + 4, "IEND", 4) == 0) {
            break;
        }
        pos += 12 + clen;
    }

    uint32_t stride = w * 4;
    uint32_t raw_size = h * (1 + stride);
    uint8_t* raw = (uint8_t*)HeapAlloc(GetProcessHeap(), 0, raw_size);
    uint8_t* rgba = (uint8_t*)HeapAlloc(GetProcessHeap(), 0, h * stride);
    bool ok = raw && rgba && inflate_zlib(zbuf, idat_total, raw, raw_size);
    HeapFree(GetProcessHeap(), 0, zbuf);
    if (ok) {
        for (uint32_t y = 0; y < h && ok; y++) {
            const uint8_t* src_row = raw + y * (1 + stride);
            uint8_t f = src_row[0];
            const uint8_t* in = src_row + 1;
            uint8_t* out = rgba + y * stride;
            const uint8_t* prev = y ? rgba + (y - 1) * stride : nullptr;
            for (uint32_t i = 0; i < stride; i++) {
                uint8_t a = i >= 4 ? out[i - 4] : 0;
                uint8_t b = prev ? prev[i] : 0;
                uint8_t c = (prev && i >= 4) ? prev[i - 4] : 0;
                uint8_t pred = 0;
                if (f == 0)
                    pred = 0;
                else if (f == 1)
                    pred = a;
                else if (f == 2)
                    pred = b;
                else if (f == 3)
                    pred = (uint8_t)(((int)a + (int)b) >> 1);
                else if (f == 4)
                    pred = paeth(a, b, c);
                else {
                    ok = false;
                    break;
                }
                out[i] = (uint8_t)(in[i] + pred);
            }
        }
    }
    if (raw) HeapFree(GetProcessHeap(), 0, raw);
    if (!ok) {
        if (rgba) HeapFree(GetProcessHeap(), 0, rgba);
        return false;
    }
    *out_w = w;
    *out_h = h;
    *out_rgba = rgba;
    return true;
}

// ---- DXT5 block encoder (4x4 RGBA8 -> 16-byte DXT5 block) ------------------

uint16_t pack_rgb565(int r, int g, int b)
{
    int r5 = (r * 31 + 127) / 255;
    int g6 = (g * 63 + 127) / 255;
    int b5 = (b * 31 + 127) / 255;
    return (uint16_t)((r5 << 11) | (g6 << 5) | b5);
}

void unpack_rgb565(uint16_t c, int* r, int* g, int* b)
{
    int r5 = (c >> 11) & 31;
    int g6 = (c >> 5) & 63;
    int b5 = c & 31;
    *r = (r5 << 3) | (r5 >> 2);
    *g = (g6 << 2) | (g6 >> 4);
    *b = (b5 << 3) | (b5 >> 2);
}

void encode_dxt5_block(const uint8_t* rgba, uint32_t stride, uint8_t out[16])
{
    uint8_t px[16][4];
    bool any_visible = false;
    uint8_t min_a = 255, max_a = 0;
    int min_r = 255, min_g = 255, min_b = 255;
    int max_r = 0, max_g = 0, max_b = 0;

    for (int y = 0; y < 4; y++) {
        const uint8_t* row = rgba + y * stride;
        for (int x = 0; x < 4; x++) {
            int i = y * 4 + x;
            uint8_t r = row[x * 4 + 0];
            uint8_t g = row[x * 4 + 1];
            uint8_t b = row[x * 4 + 2];
            uint8_t a = row[x * 4 + 3];
            px[i][0] = r;
            px[i][1] = g;
            px[i][2] = b;
            px[i][3] = a;
            if (a < min_a) min_a = a;
            if (a > max_a) max_a = a;
            if (a > 0) {
                any_visible = true;
                if (r < min_r) min_r = r;
                if (g < min_g) min_g = g;
                if (b < min_b) min_b = b;
                if (r > max_r) max_r = r;
                if (g > max_g) max_g = g;
                if (b > max_b) max_b = b;
            }
        }
    }
    if (!any_visible) {
        memset(out, 0, 16);
        return;
    }

    // Alpha block (8-level interpolation: a0 > a1, or uniform if max_a == min_a).
    uint8_t a0 = max_a, a1 = min_a;
    out[0] = a0;
    out[1] = a1;
    int pal_a[8];
    pal_a[0] = a0;
    pal_a[1] = a1;
    if (a0 > a1) {
        for (int k = 1; k <= 6; k++) pal_a[k + 1] = ((7 - k) * a0 + k * a1 + 3) / 7;
    } else {
        for (int k = 2; k < 8; k++) pal_a[k] = a0;
    }
    uint64_t abits = 0;
    for (int i = 0; i < 16; i++) {
        int a = px[i][3];
        int best = 0, best_d = abs(a - pal_a[0]);
        int n_levels = (a0 > a1) ? 8 : 1;
        for (int k = 1; k < n_levels; k++) {
            int d = abs(a - pal_a[k]);
            if (d < best_d) {
                best_d = d;
                best = k;
            }
        }
        abits |= (uint64_t)best << (i * 3);
    }
    for (int b = 0; b < 6; b++) out[2 + b] = (uint8_t)((abits >> (b * 8)) & 0xFFu);

    // Color block (4-color mode: c0 > c1).
    uint16_t c0 = pack_rgb565(max_r, max_g, max_b);
    uint16_t c1 = pack_rgb565(min_r, min_g, min_b);
    if (c0 < c1) {
        uint16_t t = c0;
        c0 = c1;
        c1 = t;
    }
    out[8] = (uint8_t)(c0 & 0xFFu);
    out[9] = (uint8_t)(c0 >> 8);
    out[10] = (uint8_t)(c1 & 0xFFu);
    out[11] = (uint8_t)(c1 >> 8);
    int pal_r[4], pal_g[4], pal_b[4];
    unpack_rgb565(c0, &pal_r[0], &pal_g[0], &pal_b[0]);
    unpack_rgb565(c1, &pal_r[1], &pal_g[1], &pal_b[1]);
    pal_r[2] = (2 * pal_r[0] + pal_r[1] + 1) / 3;
    pal_g[2] = (2 * pal_g[0] + pal_g[1] + 1) / 3;
    pal_b[2] = (2 * pal_b[0] + pal_b[1] + 1) / 3;
    pal_r[3] = (pal_r[0] + 2 * pal_r[1] + 1) / 3;
    pal_g[3] = (pal_g[0] + 2 * pal_g[1] + 1) / 3;
    pal_b[3] = (pal_b[0] + 2 * pal_b[1] + 1) / 3;

    uint32_t cbits = 0;
    int n_colors = (c0 > c1) ? 4 : 1;
    for (int i = 0; i < 16; i++) {
        int best = 0;
        if (n_colors > 1 && px[i][3] > 0) {
            int best_d = 0x7FFFFFFF;
            for (int k = 0; k < 4; k++) {
                int dr = (int)px[i][0] - pal_r[k];
                int dg = (int)px[i][1] - pal_g[k];
                int db = (int)px[i][2] - pal_b[k];
                int d = dr * dr + dg * dg + db * db;
                if (d < best_d) {
                    best_d = d;
                    best = k;
                }
            }
        }
        cbits |= (uint32_t)best << (i * 2);
    }
    memcpy(out + 12, &cbits, 4);
}

void decode_dxt5_block(const uint8_t blk[16], uint8_t* rgba, uint32_t stride)
{
    uint8_t a0 = blk[0], a1 = blk[1];
    uint8_t pal_a[8];
    pal_a[0] = a0;
    pal_a[1] = a1;
    if (a0 > a1) {
        for (int k = 1; k <= 6; k++) pal_a[k + 1] = (uint8_t)(((7 - k) * (int)a0 + k * (int)a1 + 3) / 7);
    } else {
        for (int k = 1; k <= 4; k++) pal_a[k + 1] = (uint8_t)(((5 - k) * (int)a0 + k * (int)a1 + 2) / 5);
        pal_a[6] = 0;
        pal_a[7] = 255;
    }
    uint64_t abits = 0;
    for (int b = 0; b < 6; b++) abits |= (uint64_t)blk[2 + b] << (b * 8);

    uint16_t c0 = (uint16_t)blk[8] | ((uint16_t)blk[9] << 8);
    uint16_t c1 = (uint16_t)blk[10] | ((uint16_t)blk[11] << 8);
    int pr[4], pg[4], pb[4];
    unpack_rgb565(c0, &pr[0], &pg[0], &pb[0]);
    unpack_rgb565(c1, &pr[1], &pg[1], &pb[1]);
    if (c0 > c1) {
        pr[2] = (2 * pr[0] + pr[1] + 1) / 3;
        pg[2] = (2 * pg[0] + pg[1] + 1) / 3;
        pb[2] = (2 * pb[0] + pb[1] + 1) / 3;
        pr[3] = (pr[0] + 2 * pr[1] + 1) / 3;
        pg[3] = (pg[0] + 2 * pg[1] + 1) / 3;
        pb[3] = (pb[0] + 2 * pb[1] + 1) / 3;
    } else {
        pr[2] = (pr[0] + pr[1]) / 2;
        pg[2] = (pg[0] + pg[1]) / 2;
        pb[2] = (pb[0] + pb[1]) / 2;
        pr[3] = pg[3] = pb[3] = 0;
    }
    uint32_t cbits = 0;
    memcpy(&cbits, blk + 12, 4);

    for (int i = 0; i < 16; i++) {
        uint32_t ci = (cbits >> (i * 2)) & 3u;
        uint32_t ai = (uint32_t)((abits >> (i * 3)) & 7u);
        uint8_t* p = rgba + (i >> 2) * stride + (i & 3) * 4;
        p[0] = (uint8_t)pr[ci];
        p[1] = (uint8_t)pg[ci];
        p[2] = (uint8_t)pb[ci];
        p[3] = pal_a[ai];
    }
}

// Premultiplied-alpha 2x2 box downsample (safe in-place when dst == src).
void downsample_premul_2x(const uint8_t* src, uint32_t sw, uint32_t sh, uint8_t* dst)
{
    uint32_t dw = sw > 1 ? sw / 2 : 1;
    uint32_t dh = sh > 1 ? sh / 2 : 1;
    uint32_t fx = sw > 1 ? 2 : 1;
    uint32_t fy = sh > 1 ? 2 : 1;
    uint32_t cnt = fx * fy;
    for (uint32_t y = 0; y < dh; y++) {
        for (uint32_t x = 0; x < dw; x++) {
            uint32_t sa = 0, sr = 0, sg = 0, sb = 0;
            for (uint32_t dy = 0; dy < fy; dy++) {
                const uint8_t* row = src + ((y * fy + dy) * sw + x * fx) * 4;
                for (uint32_t dx = 0; dx < fx; dx++) {
                    uint32_t a = row[dx * 4 + 3];
                    sa += a;
                    sr += (uint32_t)row[dx * 4 + 0] * a;
                    sg += (uint32_t)row[dx * 4 + 1] * a;
                    sb += (uint32_t)row[dx * 4 + 2] * a;
                }
            }
            uint8_t* o = dst + (y * dw + x) * 4;
            uint32_t oa = (sa + cnt / 2) / cnt;
            if (sa > 0 && oa > 0) {
                o[0] = (uint8_t)((sr + sa / 2) / sa);
                o[1] = (uint8_t)((sg + sa / 2) / sa);
                o[2] = (uint8_t)((sb + sa / 2) / sa);
                o[3] = (uint8_t)oa;
            } else {
                o[0] = o[1] = o[2] = o[3] = 0;
            }
        }
    }
}

// Premultiplied-alpha bilinear resize (used to upscale legacy 512x256 emblems into 2048x1024 slots).
void upscale_premul_bilinear(const uint8_t* src, uint32_t sw, uint32_t sh, uint8_t* dst, uint32_t dw, uint32_t dh)
{
    for (uint32_t y = 0; y < dh; y++) {
        float fy = ((float)y + 0.5f) * ((float)sh / (float)dh) - 0.5f;
        if (fy < 0.0f) fy = 0.0f;
        if (fy > (float)(sh - 1)) fy = (float)(sh - 1);
        uint32_t y0 = (uint32_t)fy;
        uint32_t y1 = (y0 + 1 < sh) ? y0 + 1 : y0;
        float ty = fy - (float)y0;
        float wy0 = 1.0f - ty, wy1 = ty;
        for (uint32_t x = 0; x < dw; x++) {
            float fx = ((float)x + 0.5f) * ((float)sw / (float)dw) - 0.5f;
            if (fx < 0.0f) fx = 0.0f;
            if (fx > (float)(sw - 1)) fx = (float)(sw - 1);
            uint32_t x0 = (uint32_t)fx;
            uint32_t x1 = (x0 + 1 < sw) ? x0 + 1 : x0;
            float tx = fx - (float)x0;
            float wx0 = 1.0f - tx, wx1 = tx;
            const uint8_t* p00 = src + (y0 * sw + x0) * 4;
            const uint8_t* p10 = src + (y0 * sw + x1) * 4;
            const uint8_t* p01 = src + (y1 * sw + x0) * 4;
            const uint8_t* p11 = src + (y1 * sw + x1) * 4;
            float w00 = wx0 * wy0, w10 = wx1 * wy0, w01 = wx0 * wy1, w11 = wx1 * wy1;
            float a00 = p00[3] * w00, a10 = p10[3] * w10, a01 = p01[3] * w01, a11 = p11[3] * w11;
            float sa = a00 + a10 + a01 + a11;
            uint8_t* o = dst + (y * dw + x) * 4;
            if (sa > 0.5f) {
                float r = (p00[0] * a00 + p10[0] * a10 + p01[0] * a01 + p11[0] * a11) / sa;
                float g = (p00[1] * a00 + p10[1] * a10 + p01[1] * a01 + p11[1] * a11) / sa;
                float b = (p00[2] * a00 + p10[2] * a10 + p01[2] * a01 + p11[2] * a11) / sa;
                int ri = (int)(r + 0.5f), gi = (int)(g + 0.5f), bi = (int)(b + 0.5f), ai = (int)(sa + 0.5f);
                o[0] = (uint8_t)(ri < 0 ? 0 : ri > 255 ? 255 : ri);
                o[1] = (uint8_t)(gi < 0 ? 0 : gi > 255 ? 255 : gi);
                o[2] = (uint8_t)(bi < 0 ? 0 : bi > 255 ? 255 : bi);
                o[3] = (uint8_t)(ai < 0 ? 0 : ai > 255 ? 255 : ai);
            } else {
                o[0] = o[1] = o[2] = o[3] = 0;
            }
        }
    }
}

void encode_dxt5_surface(const uint8_t* rgba, uint32_t w, uint32_t h, uint8_t* dst)
{
    uint32_t bw = (w >= 4) ? (w >> 2) : 1u;
    uint32_t bh = (h >= 4) ? (h >> 2) : 1u;
    if (w >= 4 && h >= 4 && (w & 3u) == 0 && (h & 3u) == 0) {
        uint32_t stride = w * 4;
        for (uint32_t by = 0; by < bh; by++) {
            for (uint32_t bx = 0; bx < bw; bx++) {
                encode_dxt5_block(rgba + (by * 4) * stride + (bx * 4) * 4, stride, dst);
                dst += 16;
            }
        }
        return;
    }
    uint8_t tile[4 * 4 * 4];
    for (uint32_t y = 0; y < 4; y++) {
        uint32_t sy = (y < h) ? y : (h - 1);
        for (uint32_t x = 0; x < 4; x++) {
            uint32_t sx = (x < w) ? x : (w - 1);
            memcpy(tile + (y * 4 + x) * 4, rgba + (sy * w + sx) * 4, 4);
        }
    }
    encode_dxt5_block(tile, 16, dst);
}

// ---- font state & CHNK helpers --------------------------------------------

struct GlyphSpec {
    uint16_t code;
    bool is_plate;
    char path[MAX_PATH];
};

struct DecodedGlyph {
    uint16_t code;
    bool is_plate;
    uint32_t w, h;
    uint8_t* rgba;
    uint16_t page;  // 1-based page index
    uint16_t x, y;
};

struct PageDds {
    uint64_t uid;
    uint8_t* dds;
    uint32_t size;
};

GlyphSpec* g_specs = nullptr;
uint32_t g_spec_count = 0;
char g_emblem_paths[kMaxEmblems][MAX_PATH] = {};
bool g_emblem_present[kMaxEmblems] = {};
uint32_t g_emblem_spec_count = 0;

// Active plan for the current Fonts.fchunk load.
FontVirtualPlan g_plan = {};
uint32_t g_drsp0_off = 0;
PageDds* g_pages = nullptr;
uint32_t g_page_count = 0;
uint8_t* g_emblem_dds = nullptr;
uint32_t g_emblem_size = 0;
uint8_t* g_ext_fntd = nullptr;
uint32_t g_ext_fntd_size = 0;

struct ChnkTable {
    uint32_t base;
    uint32_t total_size;
    uint32_t count;
    uint32_t version;
    ChnkEntry* entries;
};

void free_table(ChnkTable* t)
{
    if (t->entries) {
        HeapFree(GetProcessHeap(), 0, t->entries);
        t->entries = nullptr;
    }
    t->count = 0;
}

bool read_table(HANDLE h, uint32_t base, uint32_t bound, ChnkTable* out)
{
    memset(out, 0, sizeof *out);
    uint32_t hdr[4];
    if (bound < 16 || !pread_exact(h, base, hdr, 16) || hdr[0] != kCHNK || hdr[2] > 65536) return false;
    uint32_t n = hdr[2];
    if (16 + (uint64_t)n * sizeof(ChnkEntry) > bound) return false;
    ChnkEntry* e = (ChnkEntry*)HeapAlloc(GetProcessHeap(), 0, n ? n * sizeof(ChnkEntry) : 1);
    if (!e) return false;
    if (n && !pread_exact(h, base + 16, e, n * sizeof(ChnkEntry))) {
        HeapFree(GetProcessHeap(), 0, e);
        return false;
    }
    for (uint32_t i = 0; i < n; i++) {
        if ((uint64_t)e[i].offset + e[i].size + e[i].name_len > bound) {
            HeapFree(GetProcessHeap(), 0, e);
            return false;
        }
    }
    out->base = base;
    out->total_size = hdr[1];
    out->count = n;
    out->version = hdr[3];
    out->entries = e;
    return true;
}

uint32_t layout_entries(ChnkEntry* entries, uint32_t count)
{
    uint32_t pos = 16u + count * 16u;
    uint8_t max_al = 0;
    for (uint32_t i = 0; i < count; i++) {
        uint8_t al = entries[i].align_log2;
        if (al > max_al) max_al = al;
        uint32_t a = 1u << al;
        pos = align_up(pos, a);
        entries[i].offset = pos;
        pos = align_up(pos + align_up(entries[i].size, 4) + entries[i].name_len, a);
    }
    return align_up(pos, 1u << max_al);
}

void write_chnk(uint8_t* dst, uint32_t total_size, uint32_t count, uint32_t version, const ChnkEntry* entries)
{
    uint32_t hdr[4] = {kCHNK, total_size, count, version};
    memcpy(dst, hdr, 16);
    if (count) memcpy(dst + 16, entries, count * sizeof(ChnkEntry));
}

// TEXC CHNK size for a DDS of `dds_size` bytes (UIDC 8 B + DXTC dds_size B).
uint32_t texc_size_for(uint32_t dds_size)
{
    return align_up(0x40u + align_up(dds_size, 4) + kDxtcNameLen, 16);
}

void write_texc(uint8_t* dst, uint64_t uid, const uint8_t* dds, uint32_t dds_size)
{
    uint32_t sz = texc_size_for(dds_size);
    memset(dst, '>', sz);
    ChnkEntry e[2] = {
        {kUIDC, 0x30u, 0, kUidcNameLen, 4, 0, 8},
        {kDXTC, 0x40u, 0, kDxtcNameLen, 4, 0, dds_size},
    };
    write_chnk(dst, sz, 2, 3, e);
    memcpy(dst + 0x30u, &uid, 8);
    memcpy(dst + 0x30u + 8, kUidcName, kUidcNameLen);
    memcpy(dst + 0x40u, dds, dds_size);
    memcpy(dst + 0x40u + dds_size, kDxtcName, kDxtcNameLen);
}

uint64_t make_font_uid(uint32_t n)
{
    uint8_t b[8] = {
        (uint8_t)((n << 4) & 0xFFu),
        0x12,
        (uint8_t)((n >> 4) & 0xFFu),
        0x7F,
        0xF0,
        0x5A,
        0x2E,
        0x2D,
    };
    uint64_t u = 0;
    memcpy(&u, b, 8);
    return u;
}

bool uid_present(uint64_t u, const uint64_t* arr, uint32_t n)
{
    for (uint32_t i = 0; i < n; i++)
        if (arr[i] == u) return true;
    return false;
}

uint16_t glyph_y_offset(bool is_plate, uint32_t h)
{
    if (!is_plate) return (h < kCell) ? (uint16_t)(kCell - h) : 0;
    // Matches gui_assets.glyph_y: round(25 - h / 2) with Python round-half-to-even.
    int v = 25 - (int)(h / 2);
    if ((h & 1u) && (v & 1)) v--;
    if (v < 0) v = 0;
    int max_y = (int)kCell - (int)h;
    if (max_y < 0) max_y = 0;
    if (v > max_y) v = max_y;
    return (uint16_t)v;
}

int __cdecl cmp_pack_order(const void* a, const void* b)
{
    const DecodedGlyph* ga = (const DecodedGlyph*)a;
    const DecodedGlyph* gb = (const DecodedGlyph*)b;
    if (ga->h != gb->h) return (ga->h > gb->h) ? -1 : 1;  // tallest first
    return (ga->code < gb->code) ? -1 : (ga->code > gb->code) ? 1 : 0;
}

int __cdecl cmp_fntd_glyph(const void* a, const void* b)
{
    uint16_t ca = ((const FntdGlyph*)a)->code;
    uint16_t cb = ((const FntdGlyph*)b)->code;
    return (ca < cb) ? -1 : (ca > cb) ? 1 : 0;
}

void free_plan_textures()
{
    if (g_pages) {
        for (uint32_t i = 0; i < g_page_count; i++)
            if (g_pages[i].dds) HeapFree(GetProcessHeap(), 0, g_pages[i].dds);
        HeapFree(GetProcessHeap(), 0, g_pages);
        g_pages = nullptr;
    }
    g_page_count = 0;
    if (g_emblem_dds) {
        HeapFree(GetProcessHeap(), 0, g_emblem_dds);
        g_emblem_dds = nullptr;
    }
    g_emblem_size = 0;
}

void free_plan_all()
{
    free_plan_textures();
    if (g_ext_fntd) {
        HeapFree(GetProcessHeap(), 0, g_ext_fntd);
        g_ext_fntd = nullptr;
    }
    g_ext_fntd_size = 0;
    memset(&g_plan, 0, sizeof g_plan);
    g_drsp0_off = 0;
}

enum EmblemKind : uint8_t {
    kEmblemNone = 0,
    kEmblemTile412 = 1,    // compact high-res 412x292 DXT5 tile (120,432 B)
    kEmblemLegacy512 = 2,  // legacy 512x256 DXT5 full-canvas (131,200 B)
};

EmblemKind validate_emblem_dds(const uint8_t* data, uint32_t size)
{
    if (size < 128u) return kEmblemNone;
    uint32_t magic = 0, h = 0, w = 0, mips = 0, fourcc = 0;
    memcpy(&magic, data + 0, 4);
    memcpy(&h, data + 12, 4);
    memcpy(&w, data + 16, 4);
    memcpy(&mips, data + 28, 4);
    memcpy(&fourcc, data + 84, 4);
    if (magic != kDDS || fourcc != kDXT5 || mips > 1) return kEmblemNone;
    if (w == kTileW && h == kTileH && size == 128u + kTileW * kTileH) return kEmblemTile412;
    if (w == kLegacyAtlasW && h == kLegacyAtlasH && size == 128u + kLegacyAtlasW * kLegacyAtlasH)
        return kEmblemLegacy512;
    return kEmblemNone;
}

bool build_hires_emblem_atlas(uint8_t* const loaded[kMaxEmblems],
                              const EmblemKind kinds[kMaxEmblems],
                              int first_loaded,
                              uint8_t** out_dds,
                              uint32_t* out_size)
{
    const uint32_t kTotalSize = 128u + kHiresAtlasPayload;
    uint8_t* atlas = (uint8_t*)HeapAlloc(GetProcessHeap(), HEAP_ZERO_MEMORY, kTotalSize);
    uint8_t* mip1_rgba = (uint8_t*)HeapAlloc(GetProcessHeap(), HEAP_ZERO_MEMORY, (kHiresAtlasW / 2) * (kHiresAtlasH / 2) * 4);
    uint8_t* tile_rgba = (uint8_t*)HeapAlloc(GetProcessHeap(), 0, kTileW * kTileH * 4);
    uint8_t* half_rgba = (uint8_t*)HeapAlloc(GetProcessHeap(), 0, (kTileW / 2) * (kTileH / 2) * 4);
    uint8_t* legacy_blk_rgba = (uint8_t*)HeapAlloc(GetProcessHeap(), 0, (kEmblemBw * 4) * (kEmblemBh * 4) * 4);
    uint8_t* legacy_box_rgba = (uint8_t*)HeapAlloc(GetProcessHeap(), 0, kSfBoxW * kSfBoxH * 4);
    if (!atlas || !mip1_rgba || !tile_rgba || !half_rgba || !legacy_blk_rgba || !legacy_box_rgba) {
        if (atlas) HeapFree(GetProcessHeap(), 0, atlas);
        if (mip1_rgba) HeapFree(GetProcessHeap(), 0, mip1_rgba);
        if (tile_rgba) HeapFree(GetProcessHeap(), 0, tile_rgba);
        if (half_rgba) HeapFree(GetProcessHeap(), 0, half_rgba);
        if (legacy_blk_rgba) HeapFree(GetProcessHeap(), 0, legacy_blk_rgba);
        if (legacy_box_rgba) HeapFree(GetProcessHeap(), 0, legacy_box_rgba);
        return false;
    }

    // 128-byte DDS header for 2048x1024 DXT5 with full 12-level mipmap chain (matches vanilla Fonts.fchunk).
    memcpy(atlas, loaded[first_loaded], 128);
    uint32_t dw_size = 124u, dw_flags = 0x000A1007u, dw_h = kHiresAtlasH, dw_w = kHiresAtlasW;
    uint32_t dw_pitch = kHiresAtlasW * kHiresAtlasH, dw_depth = 0u, dw_mips = kHiresAtlasMips;
    uint32_t pf_size = 32u, pf_flags = 4u, dw_caps = 0x00401008u, dw_caps2 = 0u;
    memcpy(atlas + 0, &kDDS, 4);
    memcpy(atlas + 4, &dw_size, 4);
    memcpy(atlas + 8, &dw_flags, 4);
    memcpy(atlas + 12, &dw_h, 4);
    memcpy(atlas + 16, &dw_w, 4);
    memcpy(atlas + 20, &dw_pitch, 4);
    memcpy(atlas + 24, &dw_depth, 4);
    memcpy(atlas + 28, &dw_mips, 4);
    memcpy(atlas + 76, &pf_size, 4);
    memcpy(atlas + 80, &pf_flags, 4);
    memcpy(atlas + 84, &kDXT5, 4);
    memcpy(atlas + 108, &dw_caps, 4);
    memcpy(atlas + 112, &dw_caps2, 4);

    const uint32_t kAtlasRowStride = (kHiresAtlasW / 4) * 16u;  // 512 * 16 = 8192 B
    const uint32_t kTileRowStride = kTileBw * 16u;              // 103 * 16 = 1648 B
    const uint32_t kMip1W = kHiresAtlasW / 2;                   // 1024
    const uint32_t kHalfW = kTileW / 2, kHalfH = kTileH / 2;    // 206 x 146
    uint8_t* mip0 = atlas + 128u;

    for (uint32_t s = 0; s < kMaxEmblems; s++) {
        if (!loaded[s] || kinds[s] == kEmblemNone) continue;
        uint32_t dst_bx = (uint32_t)((int)kSfBoxX0 + kEmblemDx[s]);
        uint32_t dst_by = (uint32_t)((int)kSfBoxY0 + kEmblemDy[s]);
        if (kinds[s] == kEmblemTile412) {
            // Mip 0: raw DXT5 block copy (zero recompression).
            const uint8_t* src_blk = loaded[s] + 128u;
            for (uint32_t r = 0; r < kTileBh; r++) {
                memcpy(mip0 + (dst_by + r) * kAtlasRowStride + dst_bx * 16u, src_blk + r * kTileRowStride,
                       kTileRowStride);
            }
            // Mip 1: decode tile -> premul 2x downsample into 206x146.
            for (uint32_t by = 0; by < kTileBh; by++) {
                for (uint32_t bx = 0; bx < kTileBw; bx++) {
                    decode_dxt5_block(src_blk + (by * kTileBw + bx) * 16u,
                                      tile_rgba + (by * 4 * kTileW + bx * 4) * 4, kTileW * 4);
                }
            }
            downsample_premul_2x(tile_rgba, kTileW, kTileH, half_rgba);
        } else {
            // Legacy 512x256 emblem: decode CARD_SF_BOX (103x73), premul bilinear-upscale 4x (mip 0) & 2x (mip 1).
            const uint32_t kLegRowStride = (kLegacyAtlasW / 4) * 16u;
            const uint32_t kCovW = kEmblemBw * 4;
            for (uint32_t by = 0; by < kEmblemBh; by++) {
                for (uint32_t bx = 0; bx < kEmblemBw; bx++) {
                    const uint8_t* blk =
                        loaded[s] + 128u + (kEmblemSrcBy + by) * kLegRowStride + (kEmblemSrcBx + bx) * 16u;
                    decode_dxt5_block(blk, legacy_blk_rgba + (by * 4 * kCovW + bx * 4) * 4, kCovW * 4);
                }
            }
            const uint32_t ox = kSfBoxX0 - kEmblemSrcBx * 4;  // 2
            const uint32_t oy = kSfBoxY0 - kEmblemSrcBy * 4;  // 2
            for (uint32_t y = 0; y < kSfBoxH; y++) {
                memcpy(legacy_box_rgba + y * kSfBoxW * 4, legacy_blk_rgba + ((oy + y) * kCovW + ox) * 4, kSfBoxW * 4);
            }
            upscale_premul_bilinear(legacy_box_rgba, kSfBoxW, kSfBoxH, tile_rgba, kTileW, kTileH);
            for (uint32_t by = 0; by < kTileBh; by++) {
                for (uint32_t bx = 0; bx < kTileBw; bx++) {
                    encode_dxt5_block(tile_rgba + (by * 4 * kTileW + bx * 4) * 4, kTileW * 4,
                                      mip0 + (dst_by + by) * kAtlasRowStride + (dst_bx + bx) * 16u);
                }
            }
            upscale_premul_bilinear(legacy_box_rgba, kSfBoxW, kSfBoxH, half_rgba, kHalfW, kHalfH);
        }
        uint32_t sx1 = dst_bx * 2u, sy1 = dst_by * 2u;
        for (uint32_t y = 0; y < kHalfH; y++) {
            memcpy(mip1_rgba + ((sy1 + y) * kMip1W + sx1) * 4, half_rgba + y * kHalfW * 4, kHalfW * 4);
        }
    }

    // Encode mips 1..11 in place from mip1_rgba (1024x512 down to 1x1).
    uint8_t* dst_mip = mip0 + kHiresAtlasW * kHiresAtlasH;
    uint32_t cw = kHiresAtlasW / 2, ch = kHiresAtlasH / 2;
    for (uint32_t m = 1; m < kHiresAtlasMips; m++) {
        uint32_t bw = (cw >= 4) ? (cw >> 2) : 1u;
        uint32_t bh = (ch >= 4) ? (ch >> 2) : 1u;
        encode_dxt5_surface(mip1_rgba, cw, ch, dst_mip);
        dst_mip += bw * bh * 16u;
        if (m + 1 < kHiresAtlasMips) {
            downsample_premul_2x(mip1_rgba, cw, ch, mip1_rgba);
            cw = (cw > 1) ? (cw >> 1) : 1u;
            ch = (ch > 1) ? (ch >> 1) : 1u;
        }
    }

    HeapFree(GetProcessHeap(), 0, legacy_box_rgba);
    HeapFree(GetProcessHeap(), 0, legacy_blk_rgba);
    HeapFree(GetProcessHeap(), 0, half_rgba);
    HeapFree(GetProcessHeap(), 0, tile_rgba);
    HeapFree(GetProcessHeap(), 0, mip1_rgba);

    *out_dds = atlas;
    *out_size = kTotalSize;
    return true;
}

}  // namespace

uint32_t font_virtual_load_list(const char* base, const char* list_path)
{
    font_virtual_drop_all();
    FILE* f = nullptr;
    if (fopen_s(&f, list_path, "r") || !f) return 0;
    g_specs = (GlyphSpec*)HeapAlloc(GetProcessHeap(), HEAP_ZERO_MEMORY, kMaxGlyphs * sizeof(GlyphSpec));
    char line[2 * MAX_PATH + 64];
    int lineno = 0;
    while (g_specs && fgets(line, sizeof line, f)) {
        lineno++;
        char* s = line;
        while (*s == ' ' || *s == '\t') s++;
        if (*s == '#' || *s == '\r' || *s == '\n' || !*s) continue;
        size_t len = strcspn(s, "\r\n");
        s[len] = 0;
        while (len && (s[len - 1] == ' ' || s[len - 1] == '\t')) s[--len] = 0;
        if (strncmp(s, "emblem ", 7) == 0 || strncmp(s, "emblem\t", 7) == 0) {
            char* p = s + 7;
            while (*p == ' ' || *p == '\t') p++;
            if (*p) {
                if (!g_emblem_present[0]) g_emblem_spec_count++;
                _snprintf_s(g_emblem_paths[0], sizeof g_emblem_paths[0], _TRUNCATE, "%s%s", base, p);
                g_emblem_present[0] = true;
            }
            continue;
        }
        if (strncmp(s, "emblem_slot ", 12) == 0 || strncmp(s, "emblem_slot\t", 12) == 0) {
            char* p = s + 12;
            while (*p == ' ' || *p == '\t') p++;
            char* end = nullptr;
            unsigned long slot = strtoul(p, &end, 10);
            if (end == p || slot < 1 || slot > kMaxEmblems) {
                dsf_log("font_virtual: %s line %d: bad emblem_slot %lu; skipped", list_path, lineno, slot);
                continue;
            }
            while (*end == ' ' || *end == '\t') end++;
            if (*end) {
                uint32_t idx = (uint32_t)(slot - 1);
                if (!g_emblem_present[idx]) g_emblem_spec_count++;
                _snprintf_s(g_emblem_paths[idx], sizeof g_emblem_paths[idx], _TRUNCATE, "%s%s", base, end);
                g_emblem_present[idx] = true;
            }
            continue;
        }
        if (strncmp(s, "glyph ", 6) == 0 || strncmp(s, "glyph\t", 6) == 0) {
            char* p = s + 6;
            while (*p == ' ' || *p == '\t') p++;
            char* end = nullptr;
            unsigned long code = strtoul(p, &end, 10);
            if (end == p || code < kWideFirst || code >= 0xD800u) {
                dsf_log("font_virtual: %s line %d: bad glyph code %lu; skipped", list_path, lineno, code);
                continue;
            }
            while (*end == ' ' || *end == '\t') end++;
            char* kind = end;
            while (*end && *end != ' ' && *end != '\t') end++;
            if (!*end) continue;
            *end++ = 0;
            bool is_plate = false;
            if (strcmp(kind, "badge") == 0)
                is_plate = false;
            else if (strcmp(kind, "plate") == 0)
                is_plate = true;
            else
                continue;
            while (*end == ' ' || *end == '\t') end++;
            if (!*end || g_spec_count >= kMaxGlyphs) continue;
            bool dup = false;
            for (uint32_t j = 0; j < g_spec_count && !dup; j++) dup = (g_specs[j].code == (uint16_t)code);
            if (dup) continue;
            GlyphSpec& gs = g_specs[g_spec_count++];
            gs.code = (uint16_t)code;
            gs.is_plate = is_plate;
            _snprintf_s(gs.path, sizeof gs.path, _TRUNCATE, "%s%s", base, end);
        }
    }
    fclose(f);
    if (g_spec_count || g_emblem_spec_count)
        dsf_log("font_virtual: %u glyphs + %u card emblem(s) from %s", g_spec_count, g_emblem_spec_count, list_path);
    return g_spec_count + g_emblem_spec_count;
}

uint32_t font_virtual_load_config()
{
    char base[MAX_PATH];
    DWORD n = GetModuleFileNameA(nullptr, base, MAX_PATH);
    if (!n || n >= MAX_PATH) return 0;
    char* slash = strrchr(base, '\\');
    if (slash) slash[1] = 0;
    char rel[MAX_PATH], list[MAX_PATH];
    cfg_str("archive", "glyphs_list", "dsfcars\\cars\\glyphs.txt", rel, sizeof rel);
    _snprintf_s(list, sizeof list, _TRUNCATE, "%s%s", base, rel);
    return font_virtual_load_list(base, list);
}

bool font_virtual_has_work() { return g_spec_count > 0 || g_emblem_spec_count > 0; }

void font_virtual_drop_all()
{
    free_plan_all();
    if (g_specs) {
        HeapFree(GetProcessHeap(), 0, g_specs);
        g_specs = nullptr;
    }
    g_spec_count = 0;
    memset(g_emblem_paths, 0, sizeof g_emblem_paths);
    memset(g_emblem_present, 0, sizeof g_emblem_present);
    g_emblem_spec_count = 0;
}

bool font_virtual_prepare(const char* fonts_path, FontVirtualPlan* out_plan)
{
    free_plan_all();
    memset(out_plan, 0, sizeof *out_plan);
    if (!font_virtual_has_work() || !fonts_path || !fonts_path[0]) return false;

    HANDLE h = CreateFileA(fonts_path, GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE, nullptr, OPEN_EXISTING,
                           FILE_ATTRIBUTE_NORMAL, nullptr);
    if (h == INVALID_HANDLE_VALUE) {
        dsf_log("font_virtual: cannot open '%s' (error %lu)", fonts_path, GetLastError());
        return false;
    }
    LARGE_INTEGER fsize = {};
    if (!GetFileSizeEx(h, &fsize) || fsize.QuadPart <= 16 || fsize.QuadPart > 0x10000000LL) {
        CloseHandle(h);
        return false;
    }
    uint32_t file_sz = (uint32_t)fsize.QuadPart;

    ChnkTable root = {}, pckg = {}, mdxn = {}, drsp0 = {}, nonr = {};
    uint8_t* fntd_orig = nullptr;
    uint64_t* used_uids = nullptr;
    DecodedGlyph* decoded = nullptr;
    uint32_t decoded_n = 0;
    bool ok = false;

    do {
        if (!read_table(h, 0, file_sz, &root)) break;
        used_uids = (uint64_t*)HeapAlloc(GetProcessHeap(), 0, 1024 * sizeof(uint64_t));
        if (!used_uids) break;
        uint32_t used_n = 0;

        int veh_pckg_idx = -1;
        uint32_t veh_mdxn_idx = 0, veh_nonr_idx = 0;
        uint32_t veh_fntd_off = 0, veh_fntd_sz = 0;
        bool has_logo_already = false;

        for (uint32_t i = 0; i < root.count; i++) {
            if (root.entries[i].tag != kPCKG) continue;
            ChnkTable pk = {}, mk = {}, dr = {}, nr = {};
            if (!read_table(h, root.entries[i].offset, root.entries[i].size, &pk)) continue;
            int mi = -1, ni = -1;
            for (uint32_t c = 0; c < pk.count; c++) {
                if (pk.entries[c].tag == kMDXN && mi < 0) mi = (int)c;
                if (pk.entries[c].tag == kNONR && ni < 0) ni = (int)c;
            }
            bool is_veh = false;
            if (ni >= 0 && read_table(h, pk.base + pk.entries[ni].offset, pk.entries[ni].size, &nr)) {
                for (uint32_t c = 0; c < nr.count; c++) {
                    if (nr.entries[c].tag == kFNTD && nr.entries[c].size >= 0x30) {
                        uint32_t fid = 0;
                        if (pread_exact(h, nr.base + nr.entries[c].offset + 0x0C, &fid, 4) && fid == kVehiclesFontId) {
                            is_veh = true;
                            veh_pckg_idx = (int)i;
                            veh_mdxn_idx = (uint32_t)mi;
                            veh_nonr_idx = (uint32_t)ni;
                            veh_fntd_off = nr.base + nr.entries[c].offset;
                            veh_fntd_sz = nr.entries[c].size;
                        }
                    }
                }
            }
            if (mi >= 0 && read_table(h, pk.base + pk.entries[mi].offset, pk.entries[mi].size, &mk) && mk.count >= 1 &&
                mk.entries[0].tag == kDRSP &&
                read_table(h, mk.base + mk.entries[0].offset, mk.entries[0].size, &dr)) {
                for (uint32_t c = 0; c < dr.count; c++) {
                    if (dr.entries[c].tag != kTEXC) continue;
                    ChnkTable tc = {};
                    if (read_table(h, dr.base + dr.entries[c].offset, dr.entries[c].size, &tc)) {
                        for (uint32_t k = 0; k < tc.count; k++) {
                            if (tc.entries[k].tag == kUIDC && tc.entries[k].size >= 8) {
                                uint64_t u = 0;
                                if (pread_exact(h, tc.base + tc.entries[k].offset, &u, 8)) {
                                    if (used_n < 1024 && !uid_present(u, used_uids, used_n)) used_uids[used_n++] = u;
                                    if (is_veh && u == kForzaLogoUid) has_logo_already = true;
                                }
                                break;
                            }
                        }
                        free_table(&tc);
                    }
                }
            }
            free_table(&nr);
            free_table(&dr);
            free_table(&mk);
            free_table(&pk);
        }

        if (veh_pckg_idx < 0) {
            dsf_log("font_virtual: vehicles_font PCKG not found in '%s'", fonts_path);
            break;
        }
        if (!read_table(h, root.entries[veh_pckg_idx].offset, root.entries[veh_pckg_idx].size, &pckg)) break;
        if (!read_table(h, pckg.base + pckg.entries[veh_mdxn_idx].offset, pckg.entries[veh_mdxn_idx].size, &mdxn))
            break;
        if (mdxn.count < 1 || mdxn.entries[0].tag != kDRSP) break;
        g_drsp0_off = mdxn.base + mdxn.entries[0].offset;
        if (!read_table(h, g_drsp0_off, mdxn.entries[0].size, &drsp0)) break;

        // Read vanilla FNTD and page 0's DDS header (128 bytes).
        fntd_orig = (uint8_t*)HeapAlloc(GetProcessHeap(), 0, veh_fntd_sz);
        if (!fntd_orig || !pread_exact(h, veh_fntd_off, fntd_orig, veh_fntd_sz)) break;
        uint32_t orig_pages = 0, orig_glyphs = 0;
        memcpy(&orig_pages, fntd_orig + 0, 4);
        memcpy(&orig_glyphs, fntd_orig + 4, 4);
        if (orig_pages == 0 || 0x20u + orig_pages * 16u + orig_glyphs * sizeof(FntdGlyph) > veh_fntd_sz) break;
        uint32_t page_w = 0, page_h = 0;
        memcpy(&page_w, fntd_orig + 0x28, 4);
        memcpy(&page_h, fntd_orig + 0x2C, 4);
        if (page_w == 0 || page_h == 0 || (page_w & 3u) || (page_h & 3u) || page_w > 2048 || page_h > 2048) break;

        // Clone the 128-byte DDS header from page 0's DXTC in DRSP[0].
        uint8_t dds_hdr[128] = {};
        bool got_dds_hdr = false;
        for (uint32_t c = 0; c < drsp0.count && !got_dds_hdr; c++) {
            if (drsp0.entries[c].tag != kTEXC) continue;
            ChnkTable tc = {};
            if (read_table(h, g_drsp0_off + drsp0.entries[c].offset, drsp0.entries[c].size, &tc)) {
                for (uint32_t k = 0; k < tc.count; k++) {
                    if (tc.entries[k].tag == kDXTC && tc.entries[k].size >= 128 &&
                        pread_exact(h, tc.base + tc.entries[k].offset, dds_hdr, 128)) {
                        got_dds_hdr = true;
                        break;
                    }
                }
                free_table(&tc);
            }
        }
        if (!got_dds_hdr) break;
        memcpy(dds_hdr + 12, &page_h, 4);
        memcpy(dds_hdr + 16, &page_w, 4);
        uint32_t lin_sz = page_w * page_h;
        memcpy(dds_hdr + 20, &lin_sz, 4);

        const FntdGlyph* orig_recs = (const FntdGlyph*)(fntd_orig + 0x20u + orig_pages * 16u);
        auto code_exists = [&](uint16_t code) -> bool {
            for (uint32_t i = 0; i < orig_glyphs; i++)
                if (orig_recs[i].code == code) return true;
            return false;
        };

        // Decode listed glyphs that aren't already in vanilla FNTD.
        if (g_spec_count) {
            decoded = (DecodedGlyph*)HeapAlloc(GetProcessHeap(), HEAP_ZERO_MEMORY, g_spec_count * sizeof(DecodedGlyph));
            if (!decoded) break;
            for (uint32_t i = 0; i < g_spec_count; i++) {
                if (code_exists(g_specs[i].code)) continue;
                uint8_t* png = nullptr;
                uint32_t png_sz = 0;
                if (!read_file_all(g_specs[i].path, &png, &png_sz, 1u << 20)) {
                    dsf_log("font_virtual: %s: cannot read; glyph %u skipped", g_specs[i].path, g_specs[i].code);
                    continue;
                }
                uint32_t gw = 0, gh = 0;
                uint8_t* rgba = nullptr;
                bool dec = decode_png_rgba(png, png_sz, &gw, &gh, &rgba);
                HeapFree(GetProcessHeap(), 0, png);
                if (!dec || gw > kCell - 1 || gh > kCell - 1) {
                    if (rgba) HeapFree(GetProcessHeap(), 0, rgba);
                    dsf_log("font_virtual: %s: bad PNG (%ux%u); glyph %u skipped", g_specs[i].path, gw, gh,
                            g_specs[i].code);
                    continue;
                }
                DecodedGlyph& dg = decoded[decoded_n++];
                dg.code = g_specs[i].code;
                dg.is_plate = g_specs[i].is_plate;
                dg.w = gw;
                dg.h = gh;
                dg.rgba = rgba;
            }
        }

        // Load and pack emblem DDS slot(s) into one 2048x1024 12-mip FORZA_LOGO_UID atlas.
        bool add_emblem = false;
        uint32_t added_emblems = 0;
        if (g_emblem_spec_count > 0 && !has_logo_already) {
            uint8_t* loaded[kMaxEmblems] = {};
            EmblemKind kinds[kMaxEmblems] = {};
            int first_loaded = -1;
            for (uint32_t s = 0; s < kMaxEmblems; s++) {
                if (!g_emblem_present[s]) continue;
                uint8_t* emb = nullptr;
                uint32_t emb_sz = 0;
                EmblemKind kind = kEmblemNone;
                if (read_file_all(g_emblem_paths[s], &emb, &emb_sz, 1u << 20) &&
                    (kind = validate_emblem_dds(emb, emb_sz)) != kEmblemNone) {
                    loaded[s] = emb;
                    kinds[s] = kind;
                    if (first_loaded < 0) first_loaded = (int)s;
                    added_emblems++;
                } else {
                    if (emb) HeapFree(GetProcessHeap(), 0, emb);
                    dsf_log("font_virtual: %s: invalid emblem DDS (slot %u); skipped", g_emblem_paths[s], s + 1);
                }
            }
            if (added_emblems > 0 && first_loaded >= 0) {
                add_emblem = build_hires_emblem_atlas(loaded, kinds, first_loaded, &g_emblem_dds, &g_emblem_size);
            }
            for (uint32_t s = 0; s < kMaxEmblems; s++)
                if (loaded[s]) HeapFree(GetProcessHeap(), 0, loaded[s]);
        }

        if (decoded_n == 0 && !add_emblem) {
            dsf_log("font_virtual: nothing to inject into '%s'", fonts_path);
            break;
        }

        // Shelf-pack decoded glyphs onto extra pages (orig_pages .. orig_pages + n_pages - 1).
        uint32_t n_pages = 0;
        if (decoded_n) {
            qsort(decoded, decoded_n, sizeof(DecodedGlyph), cmp_pack_order);
            uint32_t pg = 0, x = 1, y = 1, shelf = 0;
            for (uint32_t i = 0; i < decoded_n; i++) {
                DecodedGlyph& dg = decoded[i];
                if (x + dg.w + 1 > page_w) {
                    x = 1;
                    y += shelf + 1;
                    shelf = 0;
                }
                if (y + dg.h + 1 > page_h) {
                    pg++;
                    x = 1;
                    y = 1;
                    shelf = 0;
                }
                dg.page = (uint16_t)(orig_pages + pg);
                dg.x = (uint16_t)x;
                dg.y = (uint16_t)y;
                x += dg.w + 1;
                if (dg.h > shelf) shelf = dg.h;
            }
            n_pages = pg + 1;

            g_pages = (PageDds*)HeapAlloc(GetProcessHeap(), HEAP_ZERO_MEMORY, n_pages * sizeof(PageDds));
            uint8_t* sheet = (uint8_t*)HeapAlloc(GetProcessHeap(), 0, (SIZE_T)page_w * page_h * 4);
            if (!g_pages || !sheet) {
                if (sheet) HeapFree(GetProcessHeap(), 0, sheet);
                break;
            }
            uint32_t uid_seed = 0;
            bool page_ok = true;
            for (uint32_t p = 0; p < n_pages && page_ok; p++) {
                memset(sheet, 0, (SIZE_T)page_w * page_h * 4);
                uint16_t page_idx = (uint16_t)(orig_pages + p);
                for (uint32_t i = 0; i < decoded_n; i++) {
                    const DecodedGlyph& dg = decoded[i];
                    if (dg.page != page_idx) continue;
                    for (uint32_t row = 0; row < dg.h; row++) {
                        memcpy(sheet + ((dg.y + row) * page_w + dg.x) * 4, dg.rgba + row * dg.w * 4, dg.w * 4);
                    }
                }
                uint32_t dds_sz = 128u + page_w * page_h;
                uint8_t* dds = (uint8_t*)HeapAlloc(GetProcessHeap(), 0, dds_sz);
                if (!dds) {
                    page_ok = false;
                    break;
                }
                memcpy(dds, dds_hdr, 128);
                uint8_t* blk = dds + 128;
                uint32_t stride = page_w * 4;
                for (uint32_t by = 0; by < page_h; by += 4) {
                    for (uint32_t bx = 0; bx < page_w; bx += 4) {
                        encode_dxt5_block(sheet + by * stride + bx * 4, stride, blk);
                        blk += 16;
                    }
                }
                uint64_t u = 0;
                do {
                    u = make_font_uid(uid_seed++);
                } while (uid_present(u, used_uids, used_n));
                if (used_n < 1024) used_uids[used_n++] = u;
                g_pages[p].uid = u;
                g_pages[p].dds = dds;
                g_pages[p].size = dds_sz;
                g_page_count++;
            }
            HeapFree(GetProcessHeap(), 0, sheet);
            if (!page_ok) break;
        }

        // Build extended FNTD if we added any wide glyphs.
        if (decoded_n) {
            uint32_t add_slots = 0;
            for (uint16_t sc : kHudSlotCodes)
                if (!code_exists(sc)) add_slots++;
            uint32_t new_pages = orig_pages + n_pages;
            uint32_t new_glyphs = orig_glyphs + decoded_n + add_slots;
            uint32_t orig_tail_off = 0x20u + orig_pages * 16u + orig_glyphs * (uint32_t)sizeof(FntdGlyph);
            uint32_t tail_sz = veh_fntd_sz - orig_tail_off;
            uint32_t new_fntd_sz = 0x20u + new_pages * 16u + new_glyphs * (uint32_t)sizeof(FntdGlyph) + tail_sz;

            g_ext_fntd = (uint8_t*)HeapAlloc(GetProcessHeap(), HEAP_ZERO_MEMORY, new_fntd_sz);
            if (!g_ext_fntd) break;
            memcpy(g_ext_fntd, fntd_orig, 0x20);
            memcpy(g_ext_fntd + 0, &new_pages, 4);
            memcpy(g_ext_fntd + 4, &new_glyphs, 4);
            memcpy(g_ext_fntd + 0x20, fntd_orig + 0x20, orig_pages * 16u);
            for (uint32_t p = 0; p < n_pages; p++) {
                uint8_t* pe = g_ext_fntd + 0x20u + (orig_pages + p) * 16u;
                memcpy(pe + 0, &g_pages[p].uid, 8);
                memcpy(pe + 8, &page_w, 4);
                memcpy(pe + 12, &page_h, 4);
            }
            FntdGlyph* dst_recs = (FntdGlyph*)(g_ext_fntd + 0x20u + new_pages * 16u);
            memcpy(dst_recs, orig_recs, orig_glyphs * sizeof(FntdGlyph));
            uint32_t pos = orig_glyphs;
            for (uint16_t sc : kHudSlotCodes) {
                if (code_exists(sc)) continue;
                FntdGlyph g = {sc, 0, 0, 0, 0, 0, 0, kCell, kCell, 0};
                dst_recs[pos++] = g;
            }
            for (uint32_t i = 0; i < decoded_n; i++) {
                const DecodedGlyph& dg = decoded[i];
                FntdGlyph g = {dg.code,
                               dg.x,
                               dg.y,
                               (uint16_t)dg.w,
                               (uint16_t)dg.h,
                               (uint16_t)((kCell - dg.w) / 2),
                               glyph_y_offset(dg.is_plate, dg.h),
                               kCell,
                               kCell,
                               dg.page};
                dst_recs[pos++] = g;
            }
            qsort(dst_recs, new_glyphs, sizeof(FntdGlyph), cmp_fntd_glyph);
            if (tail_sz) memcpy(g_ext_fntd + 0x20u + new_pages * 16u + new_glyphs * sizeof(FntdGlyph),
                                fntd_orig + orig_tail_off, tail_sz);
            g_ext_fntd_size = new_fntd_sz;
        }

        // Compute new DRSP[0] and MDXN sizes.
        int mdid_idx = -1;
        for (uint32_t c = 0; c < drsp0.count; c++)
            if (drsp0.entries[c].tag == kMDID) {
                mdid_idx = (int)c;
                break;
            }
        if (mdid_idx < 0) break;

        uint32_t add_texcs = n_pages + (add_emblem ? 1u : 0u);
        uint32_t new_drsp_count = drsp0.count + add_texcs;
        ChnkEntry* dr_e = (ChnkEntry*)HeapAlloc(GetProcessHeap(), HEAP_ZERO_MEMORY, new_drsp_count * sizeof(ChnkEntry));
        if (!dr_e) break;
        uint32_t dp = 0;
        for (uint32_t c = 0; c < drsp0.count; c++) {
            if ((int)c == mdid_idx) continue;
            dr_e[dp++] = drsp0.entries[c];
        }
        for (uint32_t p = 0; p < n_pages; p++) {
            dr_e[dp].tag = kTEXC;
            dr_e[dp].name_len = kTexcNameLen;
            dr_e[dp].align_log2 = 4;
            dr_e[dp].size = texc_size_for(g_pages[p].size);
            dp++;
        }
        if (add_emblem) {
            dr_e[dp].tag = kTEXC;
            dr_e[dp].name_len = kTexcNameLen;
            dr_e[dp].align_log2 = 4;
            dr_e[dp].size = texc_size_for(g_emblem_size);
            dp++;
        }
        dr_e[dp] = drsp0.entries[mdid_idx];
        dr_e[dp].size += add_texcs * 8u;
        uint32_t new_drsp0_sz = layout_entries(dr_e, new_drsp_count);
        HeapFree(GetProcessHeap(), 0, dr_e);

        ChnkEntry* md_e = (ChnkEntry*)HeapAlloc(GetProcessHeap(), 0, mdxn.count * sizeof(ChnkEntry));
        if (!md_e) break;
        memcpy(md_e, mdxn.entries, mdxn.count * sizeof(ChnkEntry));
        md_e[0].size = new_drsp0_sz;
        uint32_t new_mdxn_sz = layout_entries(md_e, mdxn.count);
        HeapFree(GetProcessHeap(), 0, md_e);

        uint8_t mn = pckg.entries[veh_mdxn_idx].name_len;
        uint8_t dn = mdxn.entries[0].name_len;
        if (mn > sizeof g_plan.mdxn_name || dn > sizeof g_plan.drsp0_name) break;
        if (mn && !pread_exact(h, pckg.base + pckg.entries[veh_mdxn_idx].offset + pckg.entries[veh_mdxn_idx].size,
                               g_plan.mdxn_name, mn))
            break;
        if (dn && !pread_exact(h, g_drsp0_off + mdxn.entries[0].size, g_plan.drsp0_name, dn)) break;

        g_plan.active = true;
        g_plan.pckg_idx = (uint32_t)veh_pckg_idx;
        g_plan.mdxn_idx = veh_mdxn_idx;
        g_plan.nonr_idx = veh_nonr_idx;
        g_plan.mdxn_orig_size = pckg.entries[veh_mdxn_idx].size;
        g_plan.mdxn_new_size = new_mdxn_sz;
        g_plan.drsp0_orig_size = mdxn.entries[0].size;
        g_plan.drsp0_new_size = new_drsp0_sz;
        g_plan.mdxn_name_len = mn;
        g_plan.drsp0_name_len = dn;
        g_plan.added_pages = n_pages;
        g_plan.added_emblem = add_emblem;
        g_plan.added_emblems = add_emblem ? added_emblems : 0;
        *out_plan = g_plan;
        ok = true;
        dsf_log("font_virtual: vehicles_font PCKG[%u] prepared: +%u glyphs (%u extra %ux%u DXT5 page(s)), "
                "%u card emblem(s), DRSP[0] %u -> %u, MDXN %u -> %u",
                g_plan.pckg_idx, decoded_n, n_pages, page_w, page_h, g_plan.added_emblems,
                g_plan.drsp0_orig_size, g_plan.drsp0_new_size, g_plan.mdxn_orig_size, g_plan.mdxn_new_size);
    } while (false);

    if (decoded) {
        for (uint32_t i = 0; i < decoded_n; i++)
            if (decoded[i].rgba) HeapFree(GetProcessHeap(), 0, decoded[i].rgba);
        HeapFree(GetProcessHeap(), 0, decoded);
    }
    if (used_uids) HeapFree(GetProcessHeap(), 0, used_uids);
    if (fntd_orig) HeapFree(GetProcessHeap(), 0, fntd_orig);
    free_table(&nonr);
    free_table(&drsp0);
    free_table(&mdxn);
    free_table(&pckg);
    free_table(&root);
    CloseHandle(h);
    if (!ok) free_plan_all();
    return ok;
}

static bool write_drsp0_payload(HANDLE h, uint8_t* dst, uint32_t dst_cap)
{
    if (!g_plan.active || g_plan.drsp0_new_size > dst_cap) return false;
    ChnkTable drsp0 = {};
    if (!read_table(h, g_drsp0_off, g_plan.drsp0_orig_size, &drsp0)) return false;
    int mdid_idx = -1;
    for (uint32_t c = 0; c < drsp0.count; c++)
        if (drsp0.entries[c].tag == kMDID) {
            mdid_idx = (int)c;
            break;
        }
    if (mdid_idx < 0) {
        free_table(&drsp0);
        return false;
    }

    uint32_t add_texcs = g_page_count + (g_plan.added_emblem ? 1u : 0u);
    uint32_t new_count = drsp0.count + add_texcs;
    ChnkEntry* entries = (ChnkEntry*)HeapAlloc(GetProcessHeap(), HEAP_ZERO_MEMORY, new_count * sizeof(ChnkEntry));
    if (!entries) {
        free_table(&drsp0);
        return false;
    }
    uint32_t dp = 0;
    for (uint32_t c = 0; c < drsp0.count; c++)
        if ((int)c != mdid_idx) entries[dp++] = drsp0.entries[c];
    for (uint32_t p = 0; p < g_page_count; p++) {
        entries[dp].tag = kTEXC;
        entries[dp].name_len = kTexcNameLen;
        entries[dp].align_log2 = 4;
        entries[dp].size = texc_size_for(g_pages[p].size);
        dp++;
    }
    if (g_plan.added_emblem) {
        entries[dp].tag = kTEXC;
        entries[dp].name_len = kTexcNameLen;
        entries[dp].align_log2 = 4;
        entries[dp].size = texc_size_for(g_emblem_size);
        dp++;
    }
    entries[dp] = drsp0.entries[mdid_idx];
    entries[dp].size += add_texcs * 8u;
    uint32_t calc_sz = layout_entries(entries, new_count);
    bool ok = (calc_sz == g_plan.drsp0_new_size);

    if (ok) {
        memset(dst, '>', calc_sz);
        write_chnk(dst, calc_sz, new_count, drsp0.version, entries);
        uint32_t pos = 0;
        for (uint32_t c = 0; c < drsp0.count && ok; c++) {
            if ((int)c == mdid_idx) continue;
            uint32_t span = drsp0.entries[c].size + drsp0.entries[c].name_len;
            ok = pread_exact(h, g_drsp0_off + drsp0.entries[c].offset, dst + entries[pos].offset, span);
            pos++;
        }
        for (uint32_t p = 0; p < g_page_count && ok; p++) {
            write_texc(dst + entries[pos].offset, g_pages[p].uid, g_pages[p].dds, g_pages[p].size);
            memcpy(dst + entries[pos].offset + entries[pos].size, kTexcName, kTexcNameLen);
            pos++;
        }
        if (g_plan.added_emblem && ok) {
            write_texc(dst + entries[pos].offset, kForzaLogoUid, g_emblem_dds, g_emblem_size);
            memcpy(dst + entries[pos].offset + entries[pos].size, kTexcName, kTexcNameLen);
            pos++;
        }
        if (ok) {
            uint32_t old_sz = drsp0.entries[mdid_idx].size;
            uint8_t* md = dst + entries[pos].offset;
            ok = pread_exact(h, g_drsp0_off + drsp0.entries[mdid_idx].offset, md, old_sz);
            uint32_t off = old_sz;
            for (uint32_t p = 0; p < g_page_count; p++) {
                memcpy(md + off, &g_pages[p].uid, 8);
                off += 8;
            }
            if (g_plan.added_emblem) {
                memcpy(md + off, &kForzaLogoUid, 8);
                off += 8;
            }
            if (ok && drsp0.entries[mdid_idx].name_len) {
                ok = pread_exact(h, g_drsp0_off + drsp0.entries[mdid_idx].offset + old_sz, md + off,
                                 drsp0.entries[mdid_idx].name_len);
            }
        }
    }

    HeapFree(GetProcessHeap(), 0, entries);
    free_table(&drsp0);
    return ok;
}

bool font_virtual_build_drsp0(const char* fonts_path, uint8_t* dst, uint32_t dst_cap)
{
    if (!g_plan.active || (uint64_t)g_plan.drsp0_new_size + g_plan.drsp0_name_len > dst_cap) return false;
    memset(dst, 0, dst_cap);
    HANDLE h = CreateFileA(fonts_path, GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE, nullptr, OPEN_EXISTING,
                           FILE_ATTRIBUTE_NORMAL, nullptr);
    if (h == INVALID_HANDLE_VALUE) return false;
    bool ok = write_drsp0_payload(h, dst, g_plan.drsp0_new_size);
    CloseHandle(h);
    if (ok) {
        if (g_plan.drsp0_name_len) memcpy(dst + g_plan.drsp0_new_size, g_plan.drsp0_name, g_plan.drsp0_name_len);
        dsf_log("font_virtual: streamed DRSP[0] (%u bytes)", g_plan.drsp0_new_size);
    }
    return ok;
}

bool font_virtual_build_mdxn(const char* fonts_path, uint8_t* dst, uint32_t dst_cap)
{
    if (!g_plan.active || (uint64_t)g_plan.mdxn_new_size + g_plan.mdxn_name_len > dst_cap) return false;
    memset(dst, 0, dst_cap);
    HANDLE h = CreateFileA(fonts_path, GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE, nullptr, OPEN_EXISTING,
                           FILE_ATTRIBUTE_NORMAL, nullptr);
    if (h == INVALID_HANDLE_VALUE) return false;

    ChnkTable root = {}, pckg = {}, mdxn = {};
    bool ok = false;
    do {
        LARGE_INTEGER fsize = {};
        if (!GetFileSizeEx(h, &fsize) || !read_table(h, 0, (uint32_t)fsize.QuadPart, &root)) break;
        if (g_plan.pckg_idx >= root.count) break;
        if (!read_table(h, root.entries[g_plan.pckg_idx].offset, root.entries[g_plan.pckg_idx].size, &pckg)) break;
        if (g_plan.mdxn_idx >= pckg.count) break;
        uint32_t mdxn_off = pckg.base + pckg.entries[g_plan.mdxn_idx].offset;
        if (!read_table(h, mdxn_off, pckg.entries[g_plan.mdxn_idx].size, &mdxn)) break;
        if (mdxn.count < 1) break;

        ChnkEntry* entries = (ChnkEntry*)HeapAlloc(GetProcessHeap(), 0, mdxn.count * sizeof(ChnkEntry));
        if (!entries) break;
        memcpy(entries, mdxn.entries, mdxn.count * sizeof(ChnkEntry));
        entries[0].size = g_plan.drsp0_new_size;
        uint32_t calc_sz = layout_entries(entries, mdxn.count);
        ok = (calc_sz == g_plan.mdxn_new_size);
        if (ok) {
            memset(dst, '>', calc_sz);
            write_chnk(dst, calc_sz, mdxn.count, mdxn.version, entries);
            ok = write_drsp0_payload(h, dst + entries[0].offset, g_plan.drsp0_new_size);
            if (ok && g_plan.drsp0_name_len)
                memcpy(dst + entries[0].offset + g_plan.drsp0_new_size, g_plan.drsp0_name, g_plan.drsp0_name_len);
            for (uint32_t c = 1; c < mdxn.count && ok; c++) {
                uint32_t span = mdxn.entries[c].size + mdxn.entries[c].name_len;
                ok = pread_exact(h, mdxn_off + mdxn.entries[c].offset, dst + entries[c].offset, span);
            }
            if (ok && g_plan.mdxn_name_len)
                memcpy(dst + g_plan.mdxn_new_size, g_plan.mdxn_name, g_plan.mdxn_name_len);
        }
        HeapFree(GetProcessHeap(), 0, entries);
    } while (false);

    free_table(&mdxn);
    free_table(&pckg);
    free_table(&root);
    CloseHandle(h);
    if (ok) dsf_log("font_virtual: built whole MDXN (%u bytes)", g_plan.mdxn_new_size);
    return ok;
}

uint8_t* font_virtual_fntd(uint32_t* out_size)
{
    if (out_size) *out_size = g_ext_fntd_size;
    return g_ext_fntd;
}

void font_virtual_release_textures() { free_plan_textures(); }

#ifdef DSF_OFFLINE_TEST
int font_virtual_selftest(const char* dir)
{
    int fail = 0;
#define FV_CHECK(c)                                                        \
    do {                                                                   \
        if (!(c)) {                                                        \
            printf("FAIL %s:%d %s\n", __FILE__, __LINE__, #c);             \
            fail++;                                                        \
        }                                                                  \
    } while (0)

    // 1. Minimal valid 4x4 RGBA PNG (stored zlib block, filter 0) -> decode + DXT5 encode check.
    // Build a 4x4 PNG in memory: solid red (255, 0, 0, 255) on top 2 rows, transparent on bottom 2.
    uint8_t raw[4 * (1 + 16)] = {};
    for (int y = 0; y < 2; y++) {
        raw[y * 17] = 0;  // filter None
        for (int x = 0; x < 4; x++) {
            raw[y * 17 + 1 + x * 4 + 0] = 255;
            raw[y * 17 + 1 + x * 4 + 3] = 255;
        }
    }
    uint8_t zlib_data[2 + 5 + sizeof raw + 4] = {};
    zlib_data[0] = 0x78;
    zlib_data[1] = 0x01;
    zlib_data[2] = 0x01;  // BFINAL=1, BTYPE=0 (stored)
    uint16_t raw_len = sizeof raw;
    uint16_t raw_nlen = (uint16_t)~raw_len;
    memcpy(zlib_data + 3, &raw_len, 2);
    memcpy(zlib_data + 5, &raw_nlen, 2);
    memcpy(zlib_data + 7, raw, raw_len);

    uint8_t png[256] = {};
    uint32_t ppos = 0;
    const uint8_t sig[8] = {0x89, 'P', 'N', 'G', '\r', '\n', 0x1A, '\n'};
    memcpy(png + ppos, sig, 8);
    ppos += 8;
    auto push_chunk = [&](const char* tag, const uint8_t* data, uint32_t n) {
        png[ppos++] = (uint8_t)(n >> 24);
        png[ppos++] = (uint8_t)(n >> 16);
        png[ppos++] = (uint8_t)(n >> 8);
        png[ppos++] = (uint8_t)n;
        memcpy(png + ppos, tag, 4);
        ppos += 4;
        if (n) memcpy(png + ppos, data, n);
        ppos += n;
        memset(png + ppos, 0, 4);  // CRC not checked by decode_png_rgba
        ppos += 4;
    };
    uint8_t ihdr[13] = {0, 0, 0, 4, 0, 0, 0, 4, 8, 6, 0, 0, 0};
    push_chunk("IHDR", ihdr, 13);
    push_chunk("IDAT", zlib_data, sizeof zlib_data);
    push_chunk("IEND", nullptr, 0);

    uint32_t dw = 0, dh = 0;
    uint8_t* rgba = nullptr;
    FV_CHECK(decode_png_rgba(png, ppos, &dw, &dh, &rgba) && dw == 4 && dh == 4 && rgba);
    if (rgba) {
        FV_CHECK(rgba[0] == 255 && rgba[1] == 0 && rgba[3] == 255);
        FV_CHECK(rgba[2 * 16 + 3] == 0);
        uint8_t blk[16] = {};
        encode_dxt5_block(rgba, 16, blk);
        FV_CHECK(blk[0] == 255 && blk[1] == 0);  // alpha endpoints 255..0
        uint16_t c0 = 0;
        memcpy(&c0, blk + 8, 2);
        FV_CHECK(c0 == 0xF800u);  // pure red in RGB565
        HeapFree(GetProcessHeap(), 0, rgba);
    }

    // 1b. RFC 1951 §3.2.7 permits HDIST in 1..32 (distance codes 30/31 never occur in data; #1084).
    {
        static const uint8_t kZlibHdist32[] = {0x78, 0x01, 0x05, 0xFF, 0x01, 0x09, 0x00, 0x00, 0x00, 0x80, 0x20,
                                               0x0C, 0x0C, 0xE8, 0xFF, 0x1B, 0xAF, 0x1C, 0x00, 0xEB, 0x00, 0x9B};
        uint8_t ok_out[2] = {};
        FV_CHECK(inflate_zlib(kZlibHdist32, sizeof kZlibHdist32, ok_out, sizeof ok_out) &&
                 memcmp(ok_out, "OK", 2) == 0);
    }

    // 2. Full Fonts.fchunk virtual prepare + MDXN/DRSP0/FNTD build test.
    char d[MAX_PATH], png_path[MAX_PATH], emb_path[MAX_PATH], fnt_path[MAX_PATH], list_path[MAX_PATH];
    _snprintf_s(d, sizeof d, _TRUNCATE, "%s\\fonttest\\", dir);
    CreateDirectoryA(d, nullptr);
    _snprintf_s(png_path, sizeof png_path, _TRUNCATE, "%sbadge.png", d);
    _snprintf_s(emb_path, sizeof emb_path, _TRUNCATE, "%semblem.dds", d);
    _snprintf_s(fnt_path, sizeof fnt_path, _TRUNCATE, "%sFonts.fchunk", d);
    _snprintf_s(list_path, sizeof list_path, _TRUNCATE, "%sglyphs.txt", d);

    auto write_bin = [](const char* p, const void* data, size_t n) {
        FILE* f = nullptr;
        if (!fopen_s(&f, p, "wb") && f) {
            fwrite(data, 1, n, f);
            fclose(f);
        }
    };
    write_bin(png_path, png, ppos);

    const uint32_t kEmbLen = 128 + 512 * 256;
    uint8_t* emb = (uint8_t*)HeapAlloc(GetProcessHeap(), HEAP_ZERO_MEMORY, kEmbLen);
    if (emb) {
        *(uint32_t*)(emb + 0) = kDDS;
        *(uint32_t*)(emb + 12) = 256;
        *(uint32_t*)(emb + 16) = 512;
        *(uint32_t*)(emb + 84) = kDXT5;
        emb[128] = 0xEE;
        write_bin(emb_path, emb, kEmbLen);
        HeapFree(GetProcessHeap(), 0, emb);
    }

    // Build a tiny synthetic Fonts.fchunk with 1 PCKG (vehicles_font, 64x64 page 0, 1 glyph).
    const uint32_t kPgW = 64, kPgH = 64;
    uint8_t p0_dds[128 + kPgW * kPgH] = {};
    *(uint32_t*)(p0_dds + 0) = kDDS;
    *(uint32_t*)(p0_dds + 12) = kPgH;
    *(uint32_t*)(p0_dds + 16) = kPgW;
    *(uint32_t*)(p0_dds + 20) = kPgW * kPgH;
    *(uint32_t*)(p0_dds + 84) = kDXT5;
    uint64_t p0_uid = 0x2D00112233441200ULL;

    uint32_t tc0_sz = texc_size_for(sizeof p0_dds);
    ChnkEntry dr_e[2] = {
        {kTEXC, 0, 0, kTexcNameLen, 4, 0, tc0_sz},
        {kMDID, 0, 0, 4, 4, 0, 8},
    };
    uint32_t dr0_sz = layout_entries(dr_e, 2);
    ChnkEntry md_e[1] = {{kDRSP, 0, 0, 4, 11, 0, dr0_sz}};
    uint32_t md_sz = layout_entries(md_e, 1);

    uint8_t fntd_buf[0x20 + 16 + sizeof(FntdGlyph)] = {};
    *(uint32_t*)(fntd_buf + 0) = 1;
    *(uint32_t*)(fntd_buf + 4) = 1;
    *(uint32_t*)(fntd_buf + 0x0C) = kVehiclesFontId;
    memcpy(fntd_buf + 0x20, &p0_uid, 8);
    *(uint32_t*)(fntd_buf + 0x28) = kPgW;
    *(uint32_t*)(fntd_buf + 0x2C) = kPgH;
    FntdGlyph g0 = {65, 1, 1, 10, 10, 44, 89, 99, 99, 0};
    memcpy(fntd_buf + 0x30, &g0, sizeof g0);

    ChnkEntry nr_e[1] = {{kFNTD, 0, 0, 13, 4, 0, sizeof fntd_buf}};
    uint32_t nr_sz = layout_entries(nr_e, 1);
    ChnkEntry pk_e[2] = {
        {kMDXN, 0, 3, 9, 12, 0, md_sz},
        {kNONR, 0, 0, 4, 11, 0, nr_sz},
    };
    uint32_t pk_sz = layout_entries(pk_e, 2);
    ChnkEntry rt_e[1] = {{kPCKG, 0, 0, 4, 12, 0, pk_sz}};
    uint32_t rt_sz = layout_entries(rt_e, 1);

    uint8_t* fbuf = (uint8_t*)HeapAlloc(GetProcessHeap(), HEAP_ZERO_MEMORY, rt_sz);
    FV_CHECK(fbuf != nullptr);
    if (fbuf) {
        write_chnk(fbuf, rt_sz, 1, 3, rt_e);
        uint8_t* pk = fbuf + rt_e[0].offset;
        write_chnk(pk, pk_sz, 2, 3, pk_e);
        memcpy(pk + pk_e[0].offset + md_sz, "MDXN Root", 9);
        uint8_t* md = pk + pk_e[0].offset;
        write_chnk(md, md_sz, 1, 3, md_e);
        memcpy(md + md_e[0].offset + dr0_sz, "DRSP", 4);
        uint8_t* dr = md + md_e[0].offset;
        write_chnk(dr, dr0_sz, 2, 3, dr_e);
        write_texc(dr + dr_e[0].offset, p0_uid, p0_dds, sizeof p0_dds);
        memcpy(dr + dr_e[0].offset + tc0_sz, kTexcName, kTexcNameLen);
        memcpy(dr + dr_e[1].offset, &p0_uid, 8);
        memcpy(dr + dr_e[1].offset + 8, "MDID", 4);
        uint8_t* nr = pk + pk_e[1].offset;
        write_chnk(nr, nr_sz, 1, 3, nr_e);
        memcpy(nr + nr_e[0].offset, fntd_buf, sizeof fntd_buf);
        memcpy(nr + nr_e[0].offset + sizeof fntd_buf, "vehicles_font", 13);
        write_bin(fnt_path, fbuf, rt_sz);
        HeapFree(GetProcessHeap(), 0, fbuf);

        const char* list_txt =
            "# test\n"
            "glyph 256 badge badge.png\n"
            "glyph 257 plate badge.png\n"
            "emblem emblem.dds\n";
        write_bin(list_path, list_txt, strlen(list_txt));
        FV_CHECK(font_virtual_load_list(d, list_path) == 3);

        FontVirtualPlan plan = {};
        FV_CHECK(font_virtual_prepare(fnt_path, &plan));
        FV_CHECK(plan.active && plan.pckg_idx == 0 && plan.added_pages == 1 && plan.added_emblem);

        // Verify extended FNTD: 2 pages, 1 + 2 + 12 slot codes = 15 glyphs, sorted.
        uint32_t fsz = 0;
        uint8_t* ef = font_virtual_fntd(&fsz);
        FV_CHECK(ef && *(uint32_t*)(ef + 0) == 2 && *(uint32_t*)(ef + 4) == 15);
        if (ef) {
            FntdGlyph* recs = (FntdGlyph*)(ef + 0x20 + 2 * 16);
            bool sorted = true;
            for (int i = 1; i < 15; i++)
                if (recs[i].code <= recs[i - 1].code) sorted = false;
            FV_CHECK(sorted);
            FV_CHECK(recs[13].code == 256 && recs[13].page == 1 && recs[13].y_off == 95);
            FV_CHECK(recs[14].code == 257 && recs[14].page == 1 && recs[14].y_off == 23);
        }

        // Verify both whole-MDXN and streamed-DRSP0 builders succeed and contain 3 TEXCs + 3 MDID UIDs.
        uint32_t mcap = plan.mdxn_new_size + 2048;
        uint8_t* mbuf = (uint8_t*)HeapAlloc(GetProcessHeap(), 0, mcap);
        FV_CHECK(mbuf && font_virtual_build_mdxn(fnt_path, mbuf, mcap));
        if (mbuf) {
            FV_CHECK(*(uint32_t*)mbuf == kCHNK && *(uint32_t*)(mbuf + 4) == plan.mdxn_new_size);
            FV_CHECK(memcmp(mbuf + plan.mdxn_new_size, "MDXN Root", 9) == 0);
            HeapFree(GetProcessHeap(), 0, mbuf);
        }
        uint32_t dcap = plan.drsp0_new_size + 2048;
        uint8_t* dbuf = (uint8_t*)HeapAlloc(GetProcessHeap(), 0, dcap);
        FV_CHECK(dbuf && font_virtual_build_drsp0(fnt_path, dbuf, dcap));
        if (dbuf) {
            FV_CHECK(*(uint32_t*)dbuf == kCHNK && *(uint32_t*)(dbuf + 4) == plan.drsp0_new_size &&
                     *(uint32_t*)(dbuf + 8) == 4);  // 3 TEXC + 1 MDID
            ChnkEntry* de = (ChnkEntry*)(dbuf + 16);
            FV_CHECK(de[0].tag == kTEXC && de[1].tag == kTEXC && de[2].tag == kTEXC && de[3].tag == kMDID);
            FV_CHECK(de[3].size == 24);
            uint64_t u_emb = 0;
            memcpy(&u_emb, dbuf + de[3].offset + 16, 8);
            FV_CHECK(u_emb == kForzaLogoUid);
            HeapFree(GetProcessHeap(), 0, dbuf);
        }

        // 3. Multi-emblem high-res packing (#928): compact 412x292 tile (slot 1) + legacy 512x256
        // emblem (slot 2) packed into one 2048x1024 12-mip FORZA_LOGO_UID atlas.
        char emb2_path[MAX_PATH];
        _snprintf_s(emb2_path, sizeof emb2_path, _TRUNCATE, "%semblem2.dds", d);
        const uint32_t kTileLen = 128u + kTileW * kTileH;
        uint8_t* e1 = (uint8_t*)HeapAlloc(GetProcessHeap(), HEAP_ZERO_MEMORY, kTileLen);
        uint8_t* e2 = (uint8_t*)HeapAlloc(GetProcessHeap(), HEAP_ZERO_MEMORY, kEmbLen);
        if (e1 && e2) {
            // Slot 1: 412x292 compact DXT5 tile with solid opaque red block at (0,0).
            *(uint32_t*)(e1 + 0) = kDDS;
            *(uint32_t*)(e1 + 4) = 124;
            *(uint32_t*)(e1 + 12) = kTileH;
            *(uint32_t*)(e1 + 16) = kTileW;
            *(uint32_t*)(e1 + 84) = kDXT5;
            uint8_t red_blk[16] = {0xFF, 0xFF, 0, 0, 0, 0, 0, 0, 0x00, 0xF8, 0x00, 0xF8, 0, 0, 0, 0};
            memcpy(e1 + 128u, red_blk, 16);

            // Slot 2: legacy 512x256 DXT5 canvas with solid opaque green block covering CARD_SF_BOX (60,0).
            *(uint32_t*)(e2 + 0) = kDDS;
            *(uint32_t*)(e2 + 4) = 124;
            *(uint32_t*)(e2 + 12) = kLegacyAtlasH;
            *(uint32_t*)(e2 + 16) = kLegacyAtlasW;
            *(uint32_t*)(e2 + 84) = kDXT5;
            const uint32_t kLegRowStride = (kLegacyAtlasW / 4) * 16u;
            uint8_t grn_blk[16] = {0xFF, 0xFF, 0, 0, 0, 0, 0, 0, 0xE0, 0x07, 0xE0, 0x07, 0, 0, 0, 0};
            memcpy(e2 + 128u + kEmblemSrcBy * kLegRowStride + kEmblemSrcBx * 16u, grn_blk, 16);

            write_bin(emb_path, e1, kTileLen);
            write_bin(emb2_path, e2, kEmbLen);
            const char* multi_txt =
                "glyph 256 badge badge.png\n"
                "emblem emblem.dds\n"
                "emblem_slot 2 emblem2.dds\n";
            write_bin(list_path, multi_txt, strlen(multi_txt));
            FV_CHECK(font_virtual_load_list(d, list_path) == 3);
            FontVirtualPlan mplan = {};
            FV_CHECK(font_virtual_prepare(fnt_path, &mplan));
            FV_CHECK(mplan.active && mplan.added_emblem && mplan.added_emblems == 2);
            // Single 2048x1024 12-mip FORZA_LOGO_UID TEXC carrying slot 1 raw-copied at (242, 2)
            // and slot 2 upscaled into (354, 2), plus non-zero mip 1 payload.
            uint32_t mdcap = mplan.drsp0_new_size + 2048;
            uint8_t* mdbuf = (uint8_t*)HeapAlloc(GetProcessHeap(), 0, mdcap);
            FV_CHECK(mdbuf && font_virtual_build_drsp0(fnt_path, mdbuf, mdcap));
            if (mdbuf) {
                FV_CHECK(*(uint32_t*)(mdbuf + 8) == 4);  // still 3 TEXC + 1 MDID
                ChnkEntry* de = (ChnkEntry*)(mdbuf + 16);
                const uint8_t* dds = mdbuf + de[2].offset + 0x40u;  // TEXC -> DXTC payload
                FV_CHECK(*(uint32_t*)(dds + 8) == 0x000A1007u && *(uint32_t*)(dds + 12) == kHiresAtlasH &&
                         *(uint32_t*)(dds + 16) == kHiresAtlasW && *(uint32_t*)(dds + 28) == kHiresAtlasMips &&
                         *(uint32_t*)(dds + 108) == 0x00401008u);
                const uint32_t kAtlasStride = (kHiresAtlasW / 4) * 16u;
                uint32_t s0 = 128u + (kSfBoxY0 + kEmblemDy[0]) * kAtlasStride + (kSfBoxX0 + kEmblemDx[0]) * 16u;
                uint32_t s1 = 128u + (kSfBoxY0 + kEmblemDy[1]) * kAtlasStride + (kSfBoxX0 + kEmblemDx[1]) * 16u;
                FV_CHECK(memcmp(dds + s0, red_blk, 16) == 0);
                // Slot 2 (legacy upscaled) has opaque green block at (354, 2).
                uint8_t dec2[4 * 4 * 4] = {};
                decode_dxt5_block(dds + s1, dec2, 16);
                FV_CHECK(dec2[1] > 200 && dec2[3] == 255);
                // Mip 1 (1024x512) has red at slot 0's mip-1 block (121, 1) and zero in the gutter between slots.
                const uint8_t* mip1 = dds + 128u + kHiresAtlasW * kHiresAtlasH;
                uint32_t m1_s0 = 1u * (256u * 16u) + 121u * 16u;
                uint32_t m1_gutter = 1u * (256u * 16u) + 175u * 16u;  // between slot 0 end (172.5) and slot 1 start (177)
                uint8_t dec_m1[4 * 4 * 4] = {};
                decode_dxt5_block(mip1 + m1_s0, dec_m1, 16);
                FV_CHECK(dec_m1[0] > 200 && dec_m1[3] > 200);
                FV_CHECK(mip1[m1_gutter] == 0 && mip1[m1_gutter + 1] == 0);
                HeapFree(GetProcessHeap(), 0, mdbuf);
            }
        }
        if (e1) HeapFree(GetProcessHeap(), 0, e1);
        if (e2) HeapFree(GetProcessHeap(), 0, e2);
        DeleteFileA(emb2_path);
    }

    font_virtual_drop_all();
    DeleteFileA(png_path);
    DeleteFileA(emb_path);
    DeleteFileA(fnt_path);
    DeleteFileA(list_path);
    RemoveDirectoryA(d);
    printf("font_virtual selftest: %d failures\n", fail);
    return fail;
#undef FV_CHECK
}
#endif
