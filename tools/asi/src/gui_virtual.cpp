// Virtual Install\gui.sp garage pictures for .dsfcar car packages.
// See research/gui-assets.md ("Garage pictures: Install/gui.sp") and research/car-packages.md.
#include "gui_virtual.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "patch.h"
#include "game_addrs.h"

namespace {

constexpr uint32_t tag4(char a, char b, char c, char d)
{
    return (uint32_t)(uint8_t)a | ((uint32_t)(uint8_t)b << 8) | ((uint32_t)(uint8_t)c << 16) |
           ((uint32_t)(uint8_t)d << 24);
}

const uint32_t kCHNK = tag4('C', 'H', 'N', 'K');
const uint32_t kMDXN = tag4('M', 'D', 'X', 'N');
const uint32_t kDRSP = tag4('D', 'R', 'S', 'P');
const uint32_t kTEXC = tag4('T', 'E', 'X', 'C');
const uint32_t kUIDC = tag4('U', 'I', 'D', 'C');
const uint32_t kDXTC = tag4('D', 'X', 'T', 'C');
const uint32_t kMDID = tag4('M', 'D', 'I', 'D');
const uint32_t kDDS = tag4('D', 'D', 'S', ' ');
const uint32_t kDXT5 = tag4('D', 'X', 'T', '5');

const char kSpoiName[] = "Spoolable Item";
const uint8_t kSpoiNameLen = 14;
const char kMdxnName[] = "MDXN Root";
const uint8_t kMdxnNameLen = 9;
const char kDrspName[] = "Resource Chunks";
const uint8_t kDrspNameLen = 15;
const char kTexcName[] = "Texture";
const uint8_t kTexcNameLen = 7;
const char kUidcName[] = "UID";
const uint8_t kUidcNameLen = 3;
const char kDxtcName[] = "DDS";
const uint8_t kDxtcNameLen = 3;
const char kMdidName[] = "Renderer data UIDs";
const uint8_t kMdidNameLen = 18;

// FUN_00494A00 creates six UIDL maps at manager+150, stride 106C8.
// Each has 2400 24-byte nodes between +10 and the buckets at +E110.
// FUN_008CCAA0 has no end check. At the boundary, point its bump pointer
// into a separate tail for this map. Unload resets the pointer (004947BC).
constexpr uint32_t kMaxPics = 2048;
constexpr uint32_t kInlineUidl = (0xE110 - 0x10) / 24;
constexpr uint32_t kUidlMaps = 6, kMapStride = 0x106C8;
uint32_t g_uidl_limit = kInlineUidl;
alignas(8) uint8_t g_tail[kUidlMaps][kMaxPics * 24];

uint64_t* __fastcall uidl_insert(uint8_t* map, void*, const uint32_t* key)
{
    // The call in FUN_004946C0 inserts an entire table into a fresh map.
    // Preserve the vanilla allocator and bucket lookup, including duplicate keys.
    uint8_t*& next = *(uint8_t**)map;
    if (!*(uint32_t*)(map + 4) && next == map + 0xE110) {
        uint8_t* engine = *(uint8_t**)dsf_addr::kEngine;
        uintptr_t first = *(uintptr_t*)(engine + 0x198) + 0x150;
        uintptr_t delta = (uintptr_t)map - first;
        if (delta % kMapStride || delta / kMapStride >= kUidlMaps) {
            static uint64_t discard;
            dsf_log("gui_virtual: unknown full UIDL map %p; picture omitted", map);
            return &discard;
        }
        next = g_tail[delta / kMapStride];
        dsf_log("gui_virtual: UIDL map %u using extra picture nodes", (unsigned)(delta / kMapStride));
    }
    typedef uint64_t* (__thiscall *Insert)(uint8_t*, const uint32_t*);
    return ((Insert)0x00494950)(map, key);
}

void enable_extra_pictures()
{
    // 00494714 is the sole caller of FUN_00494950.
    const uint8_t expect[] = {0xE8, 0x37, 0x02, 0, 0};
    if (patch_call(0x00494714, (void*)uidl_insert, expect))
        g_uidl_limit = kInlineUidl + kMaxPics;
}

const uint32_t kUidSeed = 0x2E5A00u;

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
#pragma pack(pop)
static_assert(sizeof(ChnkEntry) == 16, "ChnkEntry");

struct GuiPic {
    uint32_t hash;
    uint64_t uid;
    uint32_t dds_size;
    uint32_t spoi_size;
    char path[MAX_PATH];
};

SRWLOCK g_pics_lock = SRWLOCK_INIT;
GuiPic* g_pics = nullptr;
uint32_t g_pic_count = 0;

uint32_t align_up(uint32_t v, uint32_t a) { return (v + a - 1u) & ~(a - 1u); }

uint32_t crc_table_entry(uint32_t index)
{
    uint32_t value = index ^ 0xFFu;
    for (int bit = 0; bit < 8; bit++) value = (value >> 1) ^ ((value & 1u) ? 0xEDB88320u : 0u);
    return value ^ 0xFF000000u;
}

// Exact layout of a single-picture SPOI matching vanilla Install\gui.sp and gui_assets.add_pictures.
struct SpoiLayout {
    uint32_t texc_size;
    uint32_t drsp_size;
    uint32_t mdxn_size;
    uint32_t spoi_size;
    uint32_t mdid_off;   // inside DRSP
    uint32_t dxtc_off;   // inside TEXC
};

SpoiLayout compute_spoi_layout(uint32_t dds_size)
{
    SpoiLayout l = {};
    // TEXC: UIDC (off 0x30, sz 8, name 3 -> 0x40), DXTC (off 0x40, sz dds_size, name 3)
    l.dxtc_off = 0x40;
    l.texc_size = align_up(l.dxtc_off + align_up(dds_size, 4) + kDxtcNameLen, 16);
    // DRSP: TEXC (off 0x30, name 7), MDID (sz 8, name 18)
    l.mdid_off = align_up(0x30u + align_up(l.texc_size, 4) + kTexcNameLen, 16);
    l.drsp_size = align_up(l.mdid_off + 8u + kMdidNameLen, 16);
    // MDXN: DRSP (align 11 -> off 0x800, name 15)
    l.mdxn_size = align_up(0x800u + align_up(l.drsp_size, 4) + kDrspNameLen, 2048);
    // SPOI: MDXN (align 12 -> off 0x1000, name 9)
    l.spoi_size = align_up(0x1000u + align_up(l.mdxn_size, 4) + kMdxnNameLen, 4096);
    return l;
}

void write_chnk(uint8_t* dst, uint32_t total_size, uint32_t count, const ChnkEntry* entries)
{
    uint32_t hdr[4] = {kCHNK, total_size, count, 3};
    memcpy(dst, hdr, 16);
    if (count) memcpy(dst + 16, entries, count * sizeof(ChnkEntry));
}

bool read_exact(HANDLE h, void* buf, uint32_t n)
{
    uint8_t* out = (uint8_t*)buf;
    uint32_t left = n;
    while (left) {
        DWORD got = 0;
        if (!ReadFile(h, out, left, &got, nullptr) || got == 0) return false;
        out += got;
        left -= got;
    }
    return true;
}

bool validate_dds(const char* path, uint32_t* out_size)
{
    HANDLE h = CreateFileA(path, GENERIC_READ, FILE_SHARE_READ, nullptr, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (h == INVALID_HANDLE_VALUE) {
        dsf_log("gui_virtual: %s: cannot open (error %lu); skipped", path, GetLastError());
        return false;
    }
    LARGE_INTEGER fsize = {};
    uint8_t hdr[128] = {};
    bool ok = GetFileSizeEx(h, &fsize) && fsize.QuadPart >= 128 && fsize.QuadPart <= 0x1000000 &&
              read_exact(h, hdr, sizeof hdr);
    CloseHandle(h);
    if (!ok) {
        dsf_log("gui_virtual: %s: unreadable or bad size; skipped", path);
        return false;
    }
    uint32_t magic = 0, height = 0, width = 0, fourcc = 0;
    memcpy(&magic, hdr + 0, 4);
    memcpy(&height, hdr + 12, 4);
    memcpy(&width, hdr + 16, 4);
    memcpy(&fourcc, hdr + 84, 4);
    if (magic != kDDS || width != 512 || height != 256 || fourcc != kDXT5) {
        dsf_log("gui_virtual: %s: not 512x256 DXT5 DDS (%ux%u); skipped", path, width, height);
        return false;
    }
    *out_size = (uint32_t)fsize.QuadPart;
    return true;
}

// Vanilla-shaped texture UID (gui_assets._new_uid: byte 1 = 0x12, byte 7 = 0x2D).
uint64_t make_uid(uint32_t n)
{
    uint8_t b[8] = {
        (uint8_t)((n << 4) & 0xFFu),
        0x12,
        (uint8_t)((n >> 4) & 0xFFu),
        (uint8_t)((n >> 12) & 0xFFu),
        0xF0,
        0x5A,
        0x2E,
        0x2D,
    };
    uint64_t u = 0;
    memcpy(&u, b, 8);
    return u;
}

bool uid_in_array(uint64_t u, const uint64_t* arr, uint32_t n)
{
    for (uint32_t i = 0; i < n; i++)
        if (arr[i] == u) return true;
    return false;
}

}  // namespace

uint32_t gui_name_hash(const char* name)
{
    static uint32_t table[256];
    static bool init = false;
    if (!init) {
        for (uint32_t i = 0; i < 256; i++) table[i] = crc_table_entry(i);
        init = true;
    }
    uint32_t v = 0xFFFFFFFFu;
    for (const uint8_t* p = (const uint8_t*)name; *p; p++) {
        uint8_t c = *p;
        if (c >= 'A' && c <= 'Z') c = (uint8_t)(c - 'A' + 'a');
        v = (v >> 8) ^ table[(c ^ v) & 0xFFu];
    }
    return v;
}

uint32_t gui_virtual_load_list(const char* base, const char* list_path)
{
    gui_virtual_drop_all();
    FILE* f = nullptr;
    if (fopen_s(&f, list_path, "r") || !f) return 0;
    GuiPic* pics = (GuiPic*)HeapAlloc(GetProcessHeap(), HEAP_ZERO_MEMORY, kMaxPics * sizeof(GuiPic));
    uint32_t pic_count = 0;
    char line[2 * MAX_PATH + 64];
    int lineno = 0;
    while (pics && fgets(line, sizeof line, f)) {
        lineno++;
        char* s = line;
        while (*s == ' ' || *s == '\t') s++;
        if (*s == '#' || *s == '\r' || *s == '\n' || !*s) continue;
        char* sp = s;
        while (*sp && *sp != ' ' && *sp != '\t' && *sp != '\r' && *sp != '\n') sp++;
        if (!*sp) {
            dsf_log("gui_virtual: %s line %d: expected \"<name> <path>\"; skipped", list_path, lineno);
            continue;
        }
        *sp++ = 0;
        while (*sp == ' ' || *sp == '\t') sp++;
        size_t len = strcspn(sp, "\r\n");
        sp[len] = 0;
        while (len && (sp[len - 1] == ' ' || sp[len - 1] == '\t')) sp[--len] = 0;
        if (!*s || !*sp) continue;
        uint32_t hash = gui_name_hash(s);
        bool dup = false;
        for (uint32_t j = 0; j < pic_count && !dup; j++) dup = (pics[j].hash == hash);
        if (dup) {
            dsf_log("gui_virtual: %s line %d: duplicate picture '%s' (hash %08X); skipped", list_path, lineno, s, hash);
            continue;
        }
        if (pic_count >= kMaxPics) {
            dsf_log("gui_virtual: more than %u pictures; '%s' skipped", kMaxPics, s);
            continue;
        }
        GuiPic* p = &pics[pic_count];
        memset(p, 0, sizeof *p);
        p->hash = hash;
        _snprintf_s(p->path, sizeof p->path, _TRUNCATE, "%s%s", base, sp);
        if (!validate_dds(p->path, &p->dds_size)) {
            memset(p, 0, sizeof *p);
            continue;
        }
        p->spoi_size = compute_spoi_layout(p->dds_size).spoi_size;
        pic_count++;
    }
    fclose(f);
    AcquireSRWLockExclusive(&g_pics_lock);
    if (g_pics) HeapFree(GetProcessHeap(), 0, g_pics);
    g_pics = pics;
    g_pic_count = pic_count;
    ReleaseSRWLockExclusive(&g_pics_lock);
    if (pic_count) dsf_log("gui_virtual: %u garage pictures from %s", pic_count, list_path);
    return pic_count;
}

uint32_t gui_virtual_load_config()
{
    char base[MAX_PATH];
    DWORD n = GetModuleFileNameA(nullptr, base, MAX_PATH);
    if (!n || n >= MAX_PATH) return 0;
    char* slash = strrchr(base, '\\');
    if (slash) slash[1] = 0;
    char rel[MAX_PATH], list[MAX_PATH];
    cfg_str("archive", "pictures_list", "dsfcars\\cars\\pictures.txt", rel, sizeof rel);
    _snprintf_s(list, sizeof list, _TRUNCATE, "%s%s", base, rel);
    uint32_t count = gui_virtual_load_list(base, list);
    if (count) enable_extra_pictures();
    return count;
}

void gui_virtual_drop_all()
{
    AcquireSRWLockExclusive(&g_pics_lock);
    if (g_pics) {
        HeapFree(GetProcessHeap(), 0, g_pics);
        g_pics = nullptr;
    }
    g_pic_count = 0;
    ReleaseSRWLockExclusive(&g_pics_lock);
}

void gui_virtual_free_nonr(GuiNonrExt* ext)
{
    if (!ext) return;
    if (ext->uidl) HeapFree(GetProcessHeap(), 0, ext->uidl);
    if (ext->spol) HeapFree(GetProcessHeap(), 0, ext->spol);
    if (ext->sslp) HeapFree(GetProcessHeap(), 0, ext->sslp);
    if (ext->pic_uids) HeapFree(GetProcessHeap(), 0, ext->pic_uids);
    memset(ext, 0, sizeof *ext);
}

uint32_t gui_virtual_count()
{
    AcquireSRWLockShared(&g_pics_lock);
    uint32_t n = g_pic_count;
    ReleaseSRWLockShared(&g_pics_lock);
    return n;
}

uint32_t gui_virtual_spoi_size(uint32_t idx)
{
    AcquireSRWLockShared(&g_pics_lock);
    uint32_t sz = (g_pics && idx < g_pic_count) ? g_pics[idx].spoi_size : 0;
    ReleaseSRWLockShared(&g_pics_lock);
    return sz;
}

const char* gui_virtual_spoi_name(uint8_t* out_len)
{
    if (out_len) *out_len = kSpoiNameLen;
    return kSpoiName;
}

bool gui_virtual_build_nonr(const uint8_t* vanilla_uidl, uint32_t vanilla_uidl_size, const uint8_t* vanilla_spol,
                            uint32_t vanilla_spol_size, const uint8_t* vanilla_sslp, uint32_t vanilla_sslp_size,
                            uint32_t gui_root_base, GuiNonrExt* out)
{
    memset(out, 0, sizeof *out);
    if (!vanilla_uidl || vanilla_uidl_size < 4 || !vanilla_spol || vanilla_spol_size < 4 || !vanilla_sslp ||
        vanilla_sslp_size < 0x1C)
        return false;

    uint32_t uidl_n = 0, spol_n = 0;
    uint16_t sslp_n = 0;
    memcpy(&uidl_n, vanilla_uidl, 4);
    memcpy(&spol_n, vanilla_spol, 4);
    memcpy(&sslp_n, vanilla_sslp + 2, 2);
    if (4ULL + (uint64_t)uidl_n * 12ULL > vanilla_uidl_size || 4ULL + (uint64_t)spol_n * 8ULL > vanilla_spol_size ||
        0x1CULL + (uint64_t)sslp_n * 6ULL > vanilla_sslp_size)
        return false;

    // Snapshot the picture hashes under shared lock so concurrent gui.sp readers never race
    // on global active/uid state, and keep selection flags local to this build (#1083).
    uint32_t pic_count = 0;
    uint32_t* hashes = nullptr;
    AcquireSRWLockShared(&g_pics_lock);
    pic_count = g_pic_count;
    if (pic_count && g_pics) {
        hashes = (uint32_t*)HeapAlloc(GetProcessHeap(), 0, (SIZE_T)pic_count * sizeof(uint32_t));
        if (hashes) {
            for (uint32_t j = 0; j < pic_count; j++) hashes[j] = g_pics[j].hash;
        }
    }
    ReleaseSRWLockShared(&g_pics_lock);
    if (!pic_count || !hashes) {
        if (hashes) HeapFree(GetProcessHeap(), 0, hashes);
        return false;
    }

    // Collect existing UIDs from vanilla SPOL and UIDL so new UIDs never collide.
    uint32_t used_cap = spol_n + uidl_n + pic_count;
    uint64_t* used = (uint64_t*)HeapAlloc(GetProcessHeap(), 0, (SIZE_T)(used_cap ? used_cap : 1) * sizeof(uint64_t));
    uint8_t* active = (uint8_t*)HeapAlloc(GetProcessHeap(), HEAP_ZERO_MEMORY, pic_count);
    uint64_t* pic_uids = (uint64_t*)HeapAlloc(GetProcessHeap(), HEAP_ZERO_MEMORY, (SIZE_T)pic_count * sizeof(uint64_t));
    if (!used || !active || !pic_uids) {
        if (used) HeapFree(GetProcessHeap(), 0, used);
        if (active) HeapFree(GetProcessHeap(), 0, active);
        if (pic_uids) HeapFree(GetProcessHeap(), 0, pic_uids);
        HeapFree(GetProcessHeap(), 0, hashes);
        return false;
    }
    uint32_t used_n = 0;
    for (uint32_t i = 0; i < spol_n; i++) {
        uint64_t u = 0;
        memcpy(&u, vanilla_spol + 4 + i * 8, 8);
        used[used_n++] = u;
    }
    for (uint32_t i = 0; i < uidl_n; i++) {
        uint64_t u = 0;
        memcpy(&u, vanilla_uidl + 4 + i * 12 + 4, 8);
        if (!uid_in_array(u, used, used_n)) used[used_n++] = u;
    }

    // Determine how many new UIDL rows are needed (replacing an existing hash needs no new node).
    uint32_t uidl_new_n = uidl_n;
    uint32_t kept = 0;
    uint32_t seed = kUidSeed;
    for (uint32_t j = 0; j < pic_count; j++) {
        if (spol_n + kept >= 0xFFFEu || (uint32_t)sslp_n + kept >= 0xFFFFu || gui_root_base + j >= 0xFFFFu) break;
        bool exists = false;
        for (uint32_t i = 0; i < uidl_n; i++) {
            uint32_t h = 0;
            memcpy(&h, vanilla_uidl + 4 + i * 12, 4);
            if (h == hashes[j]) {
                exists = true;
                break;
            }
        }
        if (!exists && uidl_new_n >= g_uidl_limit) {
            dsf_log("gui_virtual: UIDL reached %u entries; remaining pictures skipped", g_uidl_limit);
            break;
        }
        uint64_t u = 0;
        do {
            u = make_uid(seed++);
        } while (uid_in_array(u, used, used_n));
        used[used_n++] = u;
        pic_uids[j] = u;
        active[j] = 1;
        if (!exists) uidl_new_n++;
        kept++;
    }
    HeapFree(GetProcessHeap(), 0, used);
    if (!kept) {
        HeapFree(GetProcessHeap(), 0, active);
        HeapFree(GetProcessHeap(), 0, pic_uids);
        HeapFree(GetProcessHeap(), 0, hashes);
        return false;
    }

    uint32_t new_uidl_sz = 4 + uidl_new_n * 12;
    uint32_t new_spol_sz = 4 + (spol_n + kept) * 8;
    uint32_t new_sslp_sz = 0x1C + ((uint32_t)sslp_n + kept) * 6;
    uint8_t* uidl = (uint8_t*)HeapAlloc(GetProcessHeap(), 0, new_uidl_sz);
    uint8_t* spol = (uint8_t*)HeapAlloc(GetProcessHeap(), 0, new_spol_sz);
    uint8_t* sslp = (uint8_t*)HeapAlloc(GetProcessHeap(), 0, new_sslp_sz);
    if (!uidl || !spol || !sslp) {
        if (uidl) HeapFree(GetProcessHeap(), 0, uidl);
        if (spol) HeapFree(GetProcessHeap(), 0, spol);
        if (sslp) HeapFree(GetProcessHeap(), 0, sslp);
        HeapFree(GetProcessHeap(), 0, active);
        HeapFree(GetProcessHeap(), 0, pic_uids);
        HeapFree(GetProcessHeap(), 0, hashes);
        return false;
    }

    // UIDL: copy vanilla entries, replace matching hashes or append new entries.
    memcpy(uidl, vanilla_uidl, 4 + uidl_n * 12);
    uint32_t uidl_pos = uidl_n;
    // SPOL: copy vanilla UIDs, append new UIDs.
    memcpy(spol, vanilla_spol, 4 + spol_n * 8);
    uint32_t spol_pos = spol_n;
    // SSLP: copy vanilla header + records, append {spool_id, root_index, kind=0}.
    memcpy(sslp, vanilla_sslp, 0x1C + (uint32_t)sslp_n * 6);
    uint16_t* sslp_out = (uint16_t*)(sslp + 0x1C) + (uint32_t)sslp_n * 3;

    for (uint32_t j = 0; j < pic_count; j++) {
        if (!active[j]) continue;
        bool replaced = false;
        for (uint32_t i = 0; i < uidl_n; i++) {
            uint32_t h = 0;
            memcpy(&h, uidl + 4 + i * 12, 4);
            if (h == hashes[j]) {
                memcpy(uidl + 4 + i * 12 + 4, &pic_uids[j], 8);
                replaced = true;
                break;
            }
        }
        if (!replaced) {
            memcpy(uidl + 4 + uidl_pos * 12, &hashes[j], 4);
            memcpy(uidl + 4 + uidl_pos * 12 + 4, &pic_uids[j], 8);
            uidl_pos++;
        }
        uint16_t spool_id = (uint16_t)spol_pos;
        memcpy(spol + 4 + spol_pos * 8, &pic_uids[j], 8);
        spol_pos++;
        sslp_out[0] = spool_id;
        sslp_out[1] = (uint16_t)(gui_root_base + j);
        sslp_out[2] = 0;
        sslp_out += 3;
    }
    memcpy(uidl, &uidl_pos, 4);
    memcpy(spol, &spol_pos, 4);
    uint16_t total_sslp = (uint16_t)(sslp_n + kept);
    memcpy(sslp + 2, &total_sslp, 2);

    AcquireSRWLockExclusive(&g_pics_lock);
    if (g_pics && g_pic_count == pic_count) {
        for (uint32_t j = 0; j < pic_count; j++) {
            if (active[j]) g_pics[j].uid = pic_uids[j];
        }
    }
    ReleaseSRWLockExclusive(&g_pics_lock);

    HeapFree(GetProcessHeap(), 0, active);
    HeapFree(GetProcessHeap(), 0, hashes);

    out->uidl = uidl;
    out->uidl_size = new_uidl_sz;
    out->spol = spol;
    out->spol_size = new_spol_sz;
    out->sslp = sslp;
    out->sslp_size = new_sslp_sz;
    out->pic_uids = pic_uids;
    out->pic_uid_count = pic_count;
    out->added = kept;
    dsf_log("gui_virtual: SSIC/NONR extended: +%u pictures (UIDL %u -> %u, SPOL %u -> %u, SSLP %u -> %u)", kept, uidl_n,
            uidl_pos, spol_n, spol_pos, sslp_n, total_sslp);
    return true;
}

bool gui_virtual_read_spoi_for(const GuiNonrExt* ext, uint32_t idx, uint8_t* buf, uint32_t buf_size)
{
    if (!buf) return false;
    uint32_t dds_size = 0;
    uint64_t uid = 0;
    char path[MAX_PATH] = {};
    AcquireSRWLockShared(&g_pics_lock);
    bool valid = g_pics && idx < g_pic_count;
    if (valid) {
        dds_size = g_pics[idx].dds_size;
        uid = (ext && ext->pic_uids && idx < ext->pic_uid_count && ext->pic_uids[idx]) ? ext->pic_uids[idx]
                                                                                       : g_pics[idx].uid;
        strcpy_s(path, g_pics[idx].path);
    }
    ReleaseSRWLockShared(&g_pics_lock);
    if (!valid) return false;

    SpoiLayout l = compute_spoi_layout(dds_size);
    if ((uint64_t)l.spoi_size + kSpoiNameLen > buf_size) return false;

    // Fill CHNK gaps with '>' as vanilla CHNK does, zeroing any sector tail past the name.
    memset(buf, '>', l.spoi_size);
    if (buf_size > l.spoi_size) memset(buf + l.spoi_size, 0, buf_size - l.spoi_size);

    // 1. SPOI root CHNK -> MDXN at +0x1000
    ChnkEntry spoi_e = {kMDXN, 0x1000u, 3, kMdxnNameLen, 12, 0, l.mdxn_size};
    write_chnk(buf, l.spoi_size, 1, &spoi_e);
    memcpy(buf + 0x1000u + l.mdxn_size, kMdxnName, kMdxnNameLen);

    // 2. MDXN CHNK -> DRSP at +0x800
    uint8_t* mdxn = buf + 0x1000u;
    ChnkEntry mdxn_e = {kDRSP, 0x800u, 0, kDrspNameLen, 11, 0, l.drsp_size};
    write_chnk(mdxn, l.mdxn_size, 1, &mdxn_e);
    memcpy(mdxn + 0x800u + l.drsp_size, kDrspName, kDrspNameLen);

    // 3. DRSP CHNK -> TEXC at +0x30, MDID at +l.mdid_off
    uint8_t* drsp = mdxn + 0x800u;
    ChnkEntry drsp_e[2] = {
        {kTEXC, 0x30u, 0, kTexcNameLen, 4, 0, l.texc_size},
        {kMDID, l.mdid_off, 0, kMdidNameLen, 4, 0, 8},
    };
    write_chnk(drsp, l.drsp_size, 2, drsp_e);
    memcpy(drsp + 0x30u + l.texc_size, kTexcName, kTexcNameLen);
    memcpy(drsp + l.mdid_off, &uid, 8);
    memcpy(drsp + l.mdid_off + 8, kMdidName, kMdidNameLen);

    // 4. TEXC CHNK -> UIDC at +0x30, DXTC at +0x40
    uint8_t* texc = drsp + 0x30u;
    ChnkEntry texc_e[2] = {
        {kUIDC, 0x30u, 0, kUidcNameLen, 4, 0, 8},
        {kDXTC, l.dxtc_off, 0, kDxtcNameLen, 4, 0, dds_size},
    };
    write_chnk(texc, l.texc_size, 2, texc_e);
    memcpy(texc + 0x30u, &uid, 8);
    memcpy(texc + 0x30u + 8, kUidcName, kUidcNameLen);
    memcpy(texc + l.dxtc_off + dds_size, kDxtcName, kDxtcNameLen);

    // Read the picture DDS directly into DXTC payload.
    HANDLE h = CreateFileA(path, GENERIC_READ, FILE_SHARE_READ, nullptr, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr);
    bool ok = (h != INVALID_HANDLE_VALUE) && read_exact(h, texc + l.dxtc_off, dds_size);
    if (h != INVALID_HANDLE_VALUE) CloseHandle(h);
    if (!ok) {
        dsf_log("gui_virtual: %s: failed to read %u DDS bytes (error %lu)", path, dds_size, GetLastError());
        return false;
    }

    // Trailing entry name for the root SPOI.
    memcpy(buf + l.spoi_size, kSpoiName, kSpoiNameLen);
    return true;
}

bool gui_virtual_read_spoi(uint32_t idx, uint8_t* buf, uint32_t buf_size)
{
    return gui_virtual_read_spoi_for(nullptr, idx, buf, buf_size);
}

#ifdef DSF_OFFLINE_TEST
int gui_virtual_selftest(const char* dir)
{
    int fail = 0;
#define GV_CHECK(c)                                                        \
    do {                                                                   \
        if (!(c)) {                                                        \
            printf("FAIL %s:%d %s\n", __FILE__, __LINE__, #c);             \
            fail++;                                                        \
        }                                                                  \
    } while (0)

    // Exercise the real 1.04 map insertion and duplicate lookup on the
    // first and last maps. The first 2400 nodes and bucket heads stay live
    // while the last 569 entries of a 921 + 2048 picture list spill.
    {
        static uint8_t engine[0x200], maps[0x150 + kUidlMaps * kMapStride];
        uint8_t* saved = *(uint8_t**)dsf_addr::kEngine;
        *(uint8_t**)dsf_addr::kEngine = engine;
        *(uint8_t**)(engine + 0x198) = maps;
        enable_extra_pictures();
        GV_CHECK(g_uidl_limit == kInlineUidl + kMaxPics);
        for (int pass = 0; pass < 2; pass++) {
            uint8_t* map = maps + 0x150 + pass * (kUidlMaps - 1) * kMapStride;
            memset(map, 0, kMapStride);
            *(uint8_t**)map = map + 0x10;
            for (uint32_t i = 0; i < 921 + kMaxPics; i++)
                *uidl_insert(map, nullptr, &i) = i + pass;
            GV_CHECK(*(uint32_t*)(map + 8) == 921 + kMaxPics);
        }
        for (int pass = 0; pass < 2; pass++) {
            uint8_t* map = maps + 0x150 + pass * (kUidlMaps - 1) * kMapStride;
            for (uint32_t i = 0; i < 921 + kMaxPics; i++)
                GV_CHECK(*uidl_insert(map, nullptr, &i) == i + pass);
            GV_CHECK(*(uint32_t*)(map + 8) == 921 + kMaxPics);
        }
        *(uint8_t**)dsf_addr::kEngine = saved;
    }
    // Exact match against known vanilla Picture1 hash (research/gui-assets.md).
    GV_CHECK(gui_name_hash("nissan_370z") == 0x320E7FF2u);
    GV_CHECK(gui_name_hash("NISSAN_370Z") == 0x320E7FF2u);

    char d[MAX_PATH], dds1[MAX_PATH], dds2[MAX_PATH], bad[MAX_PATH], list[MAX_PATH];
    _snprintf_s(d, sizeof d, _TRUNCATE, "%s\\guitest\\", dir);
    CreateDirectoryA(d, nullptr);
    _snprintf_s(dds1, sizeof dds1, _TRUNCATE, "%spic1.dds", d);
    _snprintf_s(dds2, sizeof dds2, _TRUNCATE, "%spic2.dds", d);
    _snprintf_s(bad, sizeof bad, _TRUNCATE, "%sbad.dds", d);
    _snprintf_s(list, sizeof list, _TRUNCATE, "%spictures.txt", d);

    const uint32_t kDdsLen = 128 + 512 * 256;
    uint8_t* dds = (uint8_t*)HeapAlloc(GetProcessHeap(), HEAP_ZERO_MEMORY, kDdsLen);
    GV_CHECK(dds != nullptr);
    if (dds) {
        *(uint32_t*)(dds + 0) = kDDS;
        *(uint32_t*)(dds + 12) = 256;
        *(uint32_t*)(dds + 16) = 512;
        *(uint32_t*)(dds + 84) = kDXT5;
        dds[128] = 0x5A;
        dds[kDdsLen - 1] = 0xA5;
        auto write_bin = [](const char* p, const void* data, size_t n) {
            FILE* f = nullptr;
            if (!fopen_s(&f, p, "wb") && f) {
                fwrite(data, 1, n, f);
                fclose(f);
            }
        };
        write_bin(dds1, dds, kDdsLen);
        dds[128] = 0x77;
        write_bin(dds2, dds, kDdsLen);
        write_bin(bad, "NOTDDS", 6);
        const char* txt =
            "# comment\n"
            "dsfforza_car_a pic1.dds\n"
            "dsfforza_car_a pic2.dds\n"
            "dsfforza_bad bad.dds\n"
            "dsfforza_missing none.dds\n"
            "nissan_370z pic2.dds\n";
        write_bin(list, txt, strlen(txt));

        GV_CHECK(gui_virtual_load_list(d, list) == 2);
        GV_CHECK(gui_virtual_count() == 2);
        GV_CHECK(gui_virtual_spoi_size(0) == 143360u);

        // Synthetic vanilla SSIC/NONR: 2 UIDL (one is nissan_370z to test replacement), 2 SPOL, 2 SSLP.
        uint8_t v_uidl[4 + 2 * 12] = {};
        uint8_t v_spol[4 + 2 * 8] = {};
        uint8_t v_sslp[0x1C + 2 * 6] = {};
        *(uint32_t*)v_uidl = 2;
        uint32_t h0 = 0x11111111u, h1 = 0x320E7FF2u;
        uint64_t u0 = 0x2D2E5AF000001200ULL, u1 = 0x2D2E5AF000001210ULL;
        memcpy(v_uidl + 4, &h0, 4);
        memcpy(v_uidl + 8, &u0, 8);
        memcpy(v_uidl + 16, &h1, 4);
        memcpy(v_uidl + 20, &u1, 8);
        *(uint32_t*)v_spol = 2;
        memcpy(v_spol + 4, &u0, 8);
        memcpy(v_spol + 12, &u1, 8);
        *(uint16_t*)(v_sslp + 2) = 2;
        *(uint16_t*)(v_sslp + 0x1C) = 0;
        *(uint16_t*)(v_sslp + 0x1E) = 0;
        *(uint16_t*)(v_sslp + 0x22) = 1;
        *(uint16_t*)(v_sslp + 0x24) = 1;

        GuiNonrExt ext = {};
        GV_CHECK(gui_virtual_build_nonr(v_uidl, sizeof v_uidl, v_spol, sizeof v_spol, v_sslp, sizeof v_sslp, 923, &ext));
        GV_CHECK(ext.added == 2);
        // nissan_370z replaced in place, dsfforza_car_a appended -> 3 UIDL total, 4 SPOL, 4 SSLP.
        GV_CHECK(*(uint32_t*)ext.uidl == 3);
        GV_CHECK(*(uint32_t*)ext.spol == 4);
        GV_CHECK(*(uint16_t*)(ext.sslp + 2) == 4);
        uint16_t* rec = (uint16_t*)(ext.sslp + 0x1C);
        GV_CHECK(rec[6] == 2 && rec[7] == 923 && rec[8] == 0);
        GV_CHECK(rec[9] == 3 && rec[10] == 924 && rec[11] == 0);
        // Build SPOI 0 and verify exact CHNK tree + UID + DDS bytes.
        uint32_t buf_sz = 143360u + 2048u;
        uint8_t* spoi = (uint8_t*)HeapAlloc(GetProcessHeap(), 0, buf_sz);
        GV_CHECK(spoi != nullptr);
        if (spoi) {
            GV_CHECK(gui_virtual_read_spoi_for(&ext, 0, spoi, buf_sz));
            GV_CHECK(*(uint32_t*)spoi == kCHNK && *(uint32_t*)(spoi + 4) == 143360u && *(uint32_t*)(spoi + 8) == 1);
            GV_CHECK(memcmp(spoi + 143360u, "Spoolable Item", 14) == 0);
            uint8_t* texc = spoi + 0x1000 + 0x800 + 0x30;
            GV_CHECK(*(uint32_t*)texc == kCHNK && *(uint32_t*)(texc + 4) == 131280u);
            uint64_t spol_uid2 = 0, texc_uid = 0, mdid_uid = 0;
            memcpy(&spol_uid2, ext.spol + 4 + 2 * 8, 8);
            memcpy(&texc_uid, texc + 0x30, 8);
            memcpy(&mdid_uid, spoi + 0x1000 + 0x800 + 0x20110, 8);
            GV_CHECK(texc_uid == spol_uid2 && mdid_uid == spol_uid2);
            GV_CHECK(texc[0x40 + 128] == 0x5A && texc[0x40 + kDdsLen - 1] == 0xA5);

            // Shorter subsequent build breaking early at gui_root_base=0xFFFE (j=1 hits 0xFFFF):
            // must keep only 1 picture without overflowing uidl/spol/sslp, and distinct per-reader
            // UIDs in `ext` vs `ext2` must not clobber each other (#1083).
            uint8_t v_spol2[4 + 3 * 8] = {};
            *(uint32_t*)v_spol2 = 3;
            memcpy(v_spol2 + 4, &u0, 8);
            memcpy(v_spol2 + 12, &u1, 8);
            memcpy(v_spol2 + 20, &spol_uid2, 8);  // forces ext2 pic 0 to pick a different UID than ext pic 0
            GuiNonrExt ext2 = {};
            GV_CHECK(gui_virtual_build_nonr(v_uidl, sizeof v_uidl, v_spol2, sizeof v_spol2, v_sslp, sizeof v_sslp,
                                            0xFFFEu, &ext2));
            GV_CHECK(ext2.added == 1);
            GV_CHECK(*(uint32_t*)ext2.uidl == 3 && *(uint32_t*)ext2.spol == 4 && *(uint16_t*)(ext2.sslp + 2) == 3);
            uint64_t ext2_uid0 = 0;
            memcpy(&ext2_uid0, ext2.spol + 4 + 3 * 8, 8);
            GV_CHECK(ext2_uid0 != spol_uid2);
            GV_CHECK(gui_virtual_read_spoi_for(&ext, 0, spoi, buf_sz));
            memcpy(&texc_uid, texc + 0x30, 8);
            GV_CHECK(texc_uid == spol_uid2);
            GV_CHECK(gui_virtual_read_spoi_for(&ext2, 0, spoi, buf_sz));
            memcpy(&texc_uid, texc + 0x30, 8);
            GV_CHECK(texc_uid == ext2_uid0);
            gui_virtual_free_nonr(&ext2);

            HeapFree(GetProcessHeap(), 0, spoi);
        }
        gui_virtual_free_nonr(&ext);
        gui_virtual_drop_all();
        HeapFree(GetProcessHeap(), 0, dds);
    }
    DeleteFileA(dds1);
    DeleteFileA(dds2);
    DeleteFileA(bad);
    DeleteFileA(list);
    RemoveDirectoryA(d);
    printf("gui_virtual selftest: %d failures\n", fail);
    return fail;
#undef GV_CHECK
}
#endif
