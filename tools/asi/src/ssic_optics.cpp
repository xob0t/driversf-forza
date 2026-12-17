// Runtime injection of the 5 custom lamp-optics GPCH shaders into dngvehicles.sp's
// SSIC/MDXN DRSP[0] + DRSP[4]/MDID.
//
// How Driver.exe 1.04 loads SSIC (confirmed-static):
//   - FUN_005A11E0 (0x005A12C7..0x005A1355) finds SSIC in dngvehicles.sp's root reader.
//   - SceneModelType1 (0x00857AF1) opens a nested Reader on SSIC and hands its MDXN child
//     to the graphics streamer, which opens a second nested Reader (0x019B645C) on MDXN.
//   - FUN_00BB9290 loops d = 0..4 on that MDXN reader, calling h_read_size (0x008FB720)
//     and h_read_entry (0x008FBE90) for each DRSP chunk individually.
//
// In .dsfcar package mode against unmodified vanilla Install\dngvehicles.sp (#716),
// mod_archive.cpp inspects SSIC headers once (~2 KiB read, zero persistent RAM), raises
// DRSP[0] and DRSP[4]'s reported sizes when the MDXN nested reader opens in h_poll, and
// streams patched DRSP[0] (+5 GPCH) and DRSP[4] (+5 MDID UIDs) directly into the game's
// shared spool buffer during h_read_entry.
#include "ssic_optics.h"

#include <stdio.h>
#include <string.h>

#include "lamp_shaders_data.h"
#include "patch.h"

namespace {

constexpr uint32_t tag4(char a, char b, char c, char d)
{
    return (uint32_t)(uint8_t)a | ((uint32_t)(uint8_t)b << 8) | ((uint32_t)(uint8_t)c << 16) |
           ((uint32_t)(uint8_t)d << 24);
}

const uint32_t kCHNK = tag4('C', 'H', 'N', 'K');
const uint32_t kMDXN = tag4('M', 'D', 'X', 'N');
const uint32_t kDRSP = tag4('D', 'R', 'S', 'P');
const uint32_t kGPCH = tag4('G', 'P', 'C', 'H');
const uint32_t kGPCI = tag4('G', 'P', 'C', 'I');
const uint32_t kMDID = tag4('M', 'D', 'I', 'D');

const char kGpchEntryName[] = "GPU Program Container";
const uint8_t kGpchEntryNameLen = 21;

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

uint32_t align_up(uint32_t v, uint32_t a)
{
    if (a <= 1) return v;
    return (v + a - 1) & ~(a - 1);
}

uint32_t popcount32(uint32_t v)
{
    uint32_t n = 0;
    while (v) {
        n += v & 1u;
        v >>= 1;
    }
    return n;
}

struct Source {
    HANDLE file;
    const uint8_t* mem;
    uint32_t mem_size;

    bool read_at(uint32_t pos, void* buf, uint32_t n) const
    {
        if (n == 0) return true;
        if (mem) {
            if ((uint64_t)pos + n > mem_size) return false;
            memcpy(buf, mem + pos, n);
            return true;
        }
        uint8_t* out = (uint8_t*)buf;
        uint32_t left = n;
        uint32_t at = pos;
        while (left) {
            OVERLAPPED o = {};
            o.Offset = at;
            DWORD got = 0;
            if (!ReadFile(file, out, left, &got, &o) || got == 0) return false;
            out += got;
            at += got;
            left -= got;
        }
        return true;
    }
};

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

bool read_table(const Source& src, uint32_t base, uint32_t bound_size, ChnkTable* out)
{
    memset(out, 0, sizeof *out);
    uint32_t hdr[4];
    if (bound_size < 16 || !src.read_at(base, hdr, 16)) return false;
    if (hdr[0] != kCHNK || hdr[2] > 65536) return false;
    uint32_t n = hdr[2];
    if (16 + (uint64_t)n * sizeof(ChnkEntry) > bound_size) return false;
    ChnkEntry* entries = (ChnkEntry*)HeapAlloc(GetProcessHeap(), 0, n ? n * sizeof(ChnkEntry) : 1);
    if (!entries) return false;
    if (n && !src.read_at(base + 16, entries, n * sizeof(ChnkEntry))) {
        HeapFree(GetProcessHeap(), 0, entries);
        return false;
    }
    for (uint32_t i = 0; i < n; i++) {
        if ((uint64_t)entries[i].offset + entries[i].size + entries[i].name_len > bound_size) {
            HeapFree(GetProcessHeap(), 0, entries);
            return false;
        }
    }
    out->base = base;
    out->total_size = hdr[1];
    out->count = n;
    out->version = hdr[3];
    out->entries = entries;
    return true;
}

// Exact CHNK v3 layout matching dsfforza.formats.chnk.layout().
uint32_t layout_entries(ChnkEntry* entries, uint32_t count)
{
    uint32_t pos = 16 + count * 16;
    uint8_t max_align = 0;
    for (uint32_t i = 0; i < count; i++) {
        uint8_t al = entries[i].align_log2 & 31u;
        uint32_t a = 1u << al;
        if (al > max_align) max_align = al;
        pos = align_up(pos, a);
        entries[i].offset = pos;
        pos = align_up(pos + align_up(entries[i].size, 4) + entries[i].name_len, a);
    }
    return align_up(pos, 1u << max_align);
}

void write_chnk_header(uint8_t* dst, uint32_t total_size, uint32_t count, uint32_t version, const ChnkEntry* entries)
{
    uint32_t hdr[4] = {kCHNK, total_size, count, version};
    memcpy(dst, hdr, 16);
    if (count) memcpy(dst + 16, entries, count * sizeof(ChnkEntry));
}

int lamp_index_of_uid(uint64_t uid)
{
    for (uint32_t k = 0; k < kLampGpchCount; k++)
        if (kLampGpchs[k].uid == uid) return (int)k;
    return -1;
}

bool plan_from_source(const Source& src, uint32_t ssic_off, uint32_t ssic_size, SsicOpticsPlan* plan)
{
    memset(plan, 0, sizeof *plan);
    ChnkTable ssic = {}, mdxn = {}, drsp0 = {}, drsp4 = {};
    bool ok = false;
    do {
        if (!read_table(src, ssic_off, ssic_size, &ssic)) break;
        int mdxn_idx = -1;
        for (uint32_t i = 0; i < ssic.count; i++)
            if (ssic.entries[i].tag == kMDXN) {
                mdxn_idx = (int)i;
                break;
            }
        if (mdxn_idx < 0) break;
        uint32_t mdxn_off = ssic_off + ssic.entries[mdxn_idx].offset;
        if (!read_table(src, mdxn_off, ssic.entries[mdxn_idx].size, &mdxn)) break;
        if (mdxn.count < 5 || mdxn.entries[0].tag != kDRSP || mdxn.entries[4].tag != kDRSP) break;

        uint32_t d0_off = mdxn_off + mdxn.entries[0].offset;
        uint32_t d4_off = mdxn_off + mdxn.entries[4].offset;
        if (!read_table(src, d0_off, mdxn.entries[0].size, &drsp0)) break;
        if (!read_table(src, d4_off, mdxn.entries[4].size, &drsp4)) break;

        uint32_t have_gpch = 0;
        for (uint32_t d = 0; d < mdxn.count; d++) {
            if (mdxn.entries[d].tag != kDRSP) continue;
            ChnkTable dt = {};
            const ChnkTable* cur = (d == 0) ? &drsp0 : (d == 4) ? &drsp4 : nullptr;
            if (!cur) {
                if (!read_table(src, mdxn_off + mdxn.entries[d].offset, mdxn.entries[d].size, &dt)) continue;
                cur = &dt;
            }
            for (uint32_t j = 0; j < cur->count; j++) {
                if (cur->entries[j].tag != kGPCH) continue;
                ChnkTable gp = {};
                uint32_t gp_off = cur->base + cur->entries[j].offset;
                if (read_table(src, gp_off, cur->entries[j].size, &gp)) {
                    for (uint32_t c = 0; c < gp.count; c++) {
                        if (gp.entries[c].tag == kGPCI && gp.entries[c].size >= 8) {
                            uint64_t uid = 0;
                            if (src.read_at(gp_off + gp.entries[c].offset, &uid, 8)) {
                                int k = lamp_index_of_uid(uid);
                                if (k >= 0) have_gpch |= (1u << k);
                            }
                            break;
                        }
                    }
                    free_table(&gp);
                }
            }
            free_table(&dt);
        }

        int mdid_idx = -1;
        for (uint32_t j = 0; j < drsp4.count; j++)
            if (drsp4.entries[j].tag == kMDID) {
                mdid_idx = (int)j;
                break;
            }
        if (mdid_idx < 0) break;
        uint32_t mdid_sz = drsp4.entries[mdid_idx].size;
        uint32_t have_mdid = 0;
        if (mdid_sz >= 8) {
            uint8_t* mdid_buf = (uint8_t*)HeapAlloc(GetProcessHeap(), 0, mdid_sz);
            if (!mdid_buf) break;
            bool read_ok = src.read_at(d4_off + drsp4.entries[mdid_idx].offset, mdid_buf, mdid_sz);
            if (read_ok) {
                for (uint32_t o = 0; o + 8 <= mdid_sz; o += 8) {
                    uint64_t uid = 0;
                    memcpy(&uid, mdid_buf + o, 8);
                    int k = lamp_index_of_uid(uid);
                    if (k >= 0) have_mdid |= (1u << k);
                }
            }
            HeapFree(GetProcessHeap(), 0, mdid_buf);
            if (!read_ok) break;
        }

        uint32_t all_mask = (1u << kLampGpchCount) - 1u;
        uint32_t need_gpch = all_mask & ~have_gpch;
        uint32_t need_mdid = all_mask & ~have_mdid;
        if (need_gpch == 0 && need_mdid == 0) break;

        uint32_t add_gpch = popcount32(need_gpch);
        uint32_t add_mdid = popcount32(need_mdid);

        uint32_t new_drsp0_size = mdxn.entries[0].size;
        if (add_gpch) {
            uint32_t d0_new_count = drsp0.count + add_gpch;
            ChnkEntry* d0_new = (ChnkEntry*)HeapAlloc(GetProcessHeap(), HEAP_ZERO_MEMORY, d0_new_count * sizeof(ChnkEntry));
            if (!d0_new) break;
            memcpy(d0_new, drsp0.entries, drsp0.count * sizeof(ChnkEntry));
            uint32_t pos = drsp0.count;
            for (uint32_t k = 0; k < kLampGpchCount; k++) {
                if (!(need_gpch & (1u << k))) continue;
                d0_new[pos].tag = kGPCH;
                d0_new[pos].name_len = kGpchEntryNameLen;
                d0_new[pos].align_log2 = 4;
                d0_new[pos].size = kLampGpchs[k].size;
                pos++;
            }
            new_drsp0_size = layout_entries(d0_new, d0_new_count);
            HeapFree(GetProcessHeap(), 0, d0_new);
        }

        uint32_t new_drsp4_size = mdxn.entries[4].size;
        if (add_mdid) {
            ChnkEntry* d4_new = (ChnkEntry*)HeapAlloc(GetProcessHeap(), 0, drsp4.count * sizeof(ChnkEntry));
            if (!d4_new) break;
            memcpy(d4_new, drsp4.entries, drsp4.count * sizeof(ChnkEntry));
            d4_new[mdid_idx].size += add_mdid * 8u;
            new_drsp4_size = layout_entries(d4_new, drsp4.count);
            HeapFree(GetProcessHeap(), 0, d4_new);
        }

        uint8_t n0 = mdxn.entries[0].name_len;
        uint8_t n4 = mdxn.entries[4].name_len;
        if (n0 > sizeof plan->drsp0_name || n4 > sizeof plan->drsp4_name) break;
        if (n0 && !src.read_at(d0_off + mdxn.entries[0].size, plan->drsp0_name, n0)) break;
        if (n4 && !src.read_at(d4_off + mdxn.entries[4].size, plan->drsp4_name, n4)) break;

        plan->drsp0_off = d0_off;
        plan->drsp0_orig_size = mdxn.entries[0].size;
        plan->drsp0_new_size = new_drsp0_size;
        plan->drsp0_name_len = n0;
        plan->drsp4_off = d4_off;
        plan->drsp4_orig_size = mdxn.entries[4].size;
        plan->drsp4_new_size = new_drsp4_size;
        plan->drsp4_name_len = n4;
        plan->need_gpch_mask = need_gpch;
        plan->need_mdid_mask = need_mdid;
        plan->added_gpch = add_gpch;
        plan->added_mdid = add_mdid;
        ok = true;
    } while (false);

    free_table(&drsp4);
    free_table(&drsp0);
    free_table(&mdxn);
    free_table(&ssic);
    return ok;
}

bool build_drsp0_from_source(const Source& src, const SsicOpticsPlan& plan, uint8_t* dst, uint32_t dst_cap)
{
    if ((uint64_t)plan.drsp0_new_size + plan.drsp0_name_len > dst_cap) return false;
    memset(dst, 0, dst_cap);
    ChnkTable drsp0 = {};
    ChnkEntry* d0_new = nullptr;
    bool ok = false;
    do {
        if (!read_table(src, plan.drsp0_off, plan.drsp0_orig_size, &drsp0)) break;
        uint32_t new_count = drsp0.count + plan.added_gpch;
        d0_new = (ChnkEntry*)HeapAlloc(GetProcessHeap(), HEAP_ZERO_MEMORY, new_count * sizeof(ChnkEntry));
        if (!d0_new) break;
        memcpy(d0_new, drsp0.entries, drsp0.count * sizeof(ChnkEntry));
        uint32_t pos = drsp0.count;
        for (uint32_t k = 0; k < kLampGpchCount; k++) {
            if (!(plan.need_gpch_mask & (1u << k))) continue;
            d0_new[pos].tag = kGPCH;
            d0_new[pos].name_len = kGpchEntryNameLen;
            d0_new[pos].align_log2 = 4;
            d0_new[pos].size = kLampGpchs[k].size;
            pos++;
        }
        uint32_t calc_sz = layout_entries(d0_new, new_count);
        if (calc_sz != plan.drsp0_new_size) break;
        write_chnk_header(dst, calc_sz, new_count, drsp0.version, d0_new);
        bool copy_ok = true;
        for (uint32_t j = 0; j < drsp0.count && copy_ok; j++) {
            uint32_t span = drsp0.entries[j].size + drsp0.entries[j].name_len;
            copy_ok = src.read_at(plan.drsp0_off + drsp0.entries[j].offset, dst + d0_new[j].offset, span);
        }
        uint32_t idx = drsp0.count;
        for (uint32_t k = 0; k < kLampGpchCount && copy_ok; k++) {
            if (!(plan.need_gpch_mask & (1u << k))) continue;
            uint8_t* p = dst + d0_new[idx].offset;
            memcpy(p, kLampGpchs[k].data, kLampGpchs[k].size);
            memcpy(p + kLampGpchs[k].size, kGpchEntryName, kGpchEntryNameLen);
            idx++;
        }
        if (!copy_ok) break;
        if (plan.drsp0_name_len) memcpy(dst + calc_sz, plan.drsp0_name, plan.drsp0_name_len);
        ok = true;
    } while (false);
    if (d0_new) HeapFree(GetProcessHeap(), 0, d0_new);
    free_table(&drsp0);
    return ok;
}

bool build_drsp4_from_source(const Source& src, const SsicOpticsPlan& plan, uint8_t* dst, uint32_t dst_cap)
{
    if ((uint64_t)plan.drsp4_new_size + plan.drsp4_name_len > dst_cap) return false;
    memset(dst, 0, dst_cap);
    ChnkTable drsp4 = {};
    ChnkEntry* d4_new = nullptr;
    bool ok = false;
    do {
        if (!read_table(src, plan.drsp4_off, plan.drsp4_orig_size, &drsp4)) break;
        int mdid_idx = -1;
        for (uint32_t j = 0; j < drsp4.count; j++)
            if (drsp4.entries[j].tag == kMDID) {
                mdid_idx = (int)j;
                break;
            }
        if (mdid_idx < 0) break;
        d4_new = (ChnkEntry*)HeapAlloc(GetProcessHeap(), 0, drsp4.count * sizeof(ChnkEntry));
        if (!d4_new) break;
        memcpy(d4_new, drsp4.entries, drsp4.count * sizeof(ChnkEntry));
        d4_new[mdid_idx].size += plan.added_mdid * 8u;
        uint32_t calc_sz = layout_entries(d4_new, drsp4.count);
        if (calc_sz != plan.drsp4_new_size) break;
        write_chnk_header(dst, calc_sz, drsp4.count, drsp4.version, d4_new);
        bool copy_ok = true;
        for (uint32_t j = 0; j < drsp4.count && copy_ok; j++) {
            uint8_t* p = dst + d4_new[j].offset;
            if ((int)j != mdid_idx) {
                uint32_t span = drsp4.entries[j].size + drsp4.entries[j].name_len;
                copy_ok = src.read_at(plan.drsp4_off + drsp4.entries[j].offset, p, span);
            } else {
                uint32_t old_sz = drsp4.entries[j].size;
                copy_ok = src.read_at(plan.drsp4_off + drsp4.entries[j].offset, p, old_sz);
                uint32_t off = old_sz;
                for (uint32_t k = 0; k < kLampGpchCount && copy_ok; k++) {
                    if (!(plan.need_mdid_mask & (1u << k))) continue;
                    memcpy(p + off, &kLampGpchs[k].uid, 8);
                    off += 8;
                }
                if (copy_ok && drsp4.entries[j].name_len) {
                    copy_ok = src.read_at(plan.drsp4_off + drsp4.entries[j].offset + old_sz, p + off,
                                          drsp4.entries[j].name_len);
                }
            }
        }
        if (!copy_ok) break;
        if (plan.drsp4_name_len) memcpy(dst + calc_sz, plan.drsp4_name, plan.drsp4_name_len);
        ok = true;
    } while (false);
    if (d4_new) HeapFree(GetProcessHeap(), 0, d4_new);
    free_table(&drsp4);
    return ok;
}

}  // namespace

bool ssic_optics_plan_file(HANDLE file, uint32_t ssic_off, uint32_t ssic_size, SsicOpticsPlan* plan)
{
    Source src = {file, nullptr, 0};
    return plan_from_source(src, ssic_off, ssic_size, plan);
}

bool ssic_optics_build_drsp0_file(HANDLE file, const SsicOpticsPlan& plan, uint8_t* dst, uint32_t dst_cap)
{
    Source src = {file, nullptr, 0};
    return build_drsp0_from_source(src, plan, dst, dst_cap);
}

bool ssic_optics_build_drsp4_file(HANDLE file, const SsicOpticsPlan& plan, uint8_t* dst, uint32_t dst_cap)
{
    Source src = {file, nullptr, 0};
    return build_drsp4_from_source(src, plan, dst, dst_cap);
}

#ifdef DSF_OFFLINE_TEST
int ssic_optics_selftest()
{
    int failures = 0;
#define SO_CHECK(c)                                                        \
    do {                                                                   \
        if (!(c)) {                                                        \
            printf("FAIL %s:%d %s\n", __FILE__, __LINE__, #c);             \
            failures++;                                                    \
        }                                                                  \
    } while (0)

    static uint8_t orig[0x8000];
    memset(orig, 0, sizeof orig);

    uint8_t dummy_gpch[0x80] = {};
    ChnkEntry gpci_e = {kGPCI, 0, 0, 0, 4, 0, 8};
    uint32_t dummy_gpch_sz = layout_entries(&gpci_e, 1);
    write_chnk_header(dummy_gpch, dummy_gpch_sz, 1, 3, &gpci_e);
    uint64_t vanilla_uid = 0x0000006411223344ULL;
    memcpy(dummy_gpch + gpci_e.offset, &vanilla_uid, 8);

    uint8_t d0_buf[0x200] = {};
    ChnkEntry d0_e = {kGPCH, 0, 0, kGpchEntryNameLen, 4, 0, dummy_gpch_sz};
    uint32_t d0_sz = layout_entries(&d0_e, 1);
    write_chnk_header(d0_buf, d0_sz, 1, 3, &d0_e);
    memcpy(d0_buf + d0_e.offset, dummy_gpch, dummy_gpch_sz);
    memcpy(d0_buf + d0_e.offset + dummy_gpch_sz, kGpchEntryName, kGpchEntryNameLen);

    uint8_t empty_drsp[16] = {};
    write_chnk_header(empty_drsp, 16, 0, 3, nullptr);

    uint8_t d4_buf[0x100] = {};
    ChnkEntry d4_e = {kMDID, 0, 0, 4, 4, 0, 8};
    uint32_t d4_sz = layout_entries(&d4_e, 1);
    write_chnk_header(d4_buf, d4_sz, 1, 3, &d4_e);
    memcpy(d4_buf + d4_e.offset, &vanilla_uid, 8);
    memcpy(d4_buf + d4_e.offset + 8, "MDID", 4);

    uint8_t mdxn_buf[0x3000] = {};
    ChnkEntry mdxn_e[5] = {};
    uint32_t drsp_sizes[5] = {d0_sz, 16, 16, 16, d4_sz};
    for (int i = 0; i < 5; i++) {
        mdxn_e[i].tag = kDRSP;
        mdxn_e[i].name_len = 5;
        mdxn_e[i].align_log2 = 11;
        mdxn_e[i].size = drsp_sizes[i];
    }
    uint32_t mdxn_sz = layout_entries(mdxn_e, 5);
    write_chnk_header(mdxn_buf, mdxn_sz, 5, 3, mdxn_e);
    memcpy(mdxn_buf + mdxn_e[0].offset, d0_buf, d0_sz);
    memcpy(mdxn_buf + mdxn_e[0].offset + d0_sz, "DRSP0", 5);
    for (int i = 1; i <= 3; i++) memcpy(mdxn_buf + mdxn_e[i].offset, empty_drsp, 16);
    memcpy(mdxn_buf + mdxn_e[4].offset, d4_buf, d4_sz);
    memcpy(mdxn_buf + mdxn_e[4].offset + d4_sz, "DRSP4", 5);

    ChnkEntry ssic_e[1] = {};
    ssic_e[0].tag = kMDXN;
    ssic_e[0].version = 3;
    ssic_e[0].align_log2 = 12;
    ssic_e[0].size = mdxn_sz;
    uint32_t ssic_sz = layout_entries(ssic_e, 1);
    SO_CHECK(ssic_sz <= sizeof orig);
    write_chnk_header(orig, ssic_sz, 1, 3, ssic_e);
    memcpy(orig + ssic_e[0].offset, mdxn_buf, mdxn_sz);

    Source src = {nullptr, orig, ssic_sz};
    SsicOpticsPlan plan = {};
    SO_CHECK(plan_from_source(src, 0, ssic_sz, &plan));
    SO_CHECK(plan.added_gpch == kLampGpchCount && plan.added_mdid == kLampGpchCount);
    SO_CHECK(plan.drsp0_name_len == 5 && memcmp(plan.drsp0_name, "DRSP0", 5) == 0);
    SO_CHECK(plan.drsp4_name_len == 5 && memcmp(plan.drsp4_name, "DRSP4", 5) == 0);

    uint32_t cap0 = align_up(plan.drsp0_new_size + plan.drsp0_name_len, 2048);
    uint32_t cap4 = align_up(plan.drsp4_new_size + plan.drsp4_name_len, 2048);
    uint8_t* out0 = (uint8_t*)HeapAlloc(GetProcessHeap(), 0, cap0);
    uint8_t* out4 = (uint8_t*)HeapAlloc(GetProcessHeap(), 0, cap4);
    SO_CHECK(out0 && out4);
    if (out0 && out4) {
        SO_CHECK(build_drsp0_from_source(src, plan, out0, cap0));
        SO_CHECK(build_drsp4_from_source(src, plan, out4, cap4));
        SO_CHECK(memcmp(out0 + plan.drsp0_new_size, "DRSP0", 5) == 0);
        SO_CHECK(memcmp(out4 + plan.drsp4_new_size, "DRSP4", 5) == 0);

        ChnkTable p_d0 = {}, p_d4 = {};
        Source s0 = {nullptr, out0, plan.drsp0_new_size};
        Source s4 = {nullptr, out4, plan.drsp4_new_size};
        SO_CHECK(read_table(s0, 0, plan.drsp0_new_size, &p_d0) && p_d0.count == 1 + kLampGpchCount);
        SO_CHECK(read_table(s4, 0, plan.drsp4_new_size, &p_d4) && p_d4.count == 1);
        SO_CHECK(p_d4.entries[0].size == (1 + kLampGpchCount) * 8u);
        for (uint32_t k = 0; k < kLampGpchCount; k++) {
            uint64_t got_uid = 0;
            memcpy(&got_uid, out4 + p_d4.entries[0].offset + (1 + k) * 8u, 8);
            SO_CHECK(got_uid == kLampGpchs[k].uid);
            SO_CHECK(p_d0.entries[1 + k].size == kLampGpchs[k].size);
            SO_CHECK(memcmp(out0 + p_d0.entries[1 + k].offset, kLampGpchs[k].data, kLampGpchs[k].size) == 0);
        }
        free_table(&p_d4);
        free_table(&p_d0);
    }
    if (out0) HeapFree(GetProcessHeap(), 0, out0);
    if (out4) HeapFree(GetProcessHeap(), 0, out4);
#undef SO_CHECK
    printf("archive ssic_optics selftest: %d failures\n", failures);
    return failures;
}
#endif
