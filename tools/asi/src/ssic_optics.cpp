// Runtime injection of the active lamp and decal GPCH shaders
// into dngvehicles.sp's SSIC/MDXN
// DRSP[0] + DRSP[4]/MDID.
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
// streams patched DRSP[0] (GPCH) and DRSP[4] (MDID UIDs) directly into the game's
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
const uint32_t kMACO = tag4('M', 'A', 'C', 'O');
const uint32_t kMARC = tag4('M', 'A', 'R', 'C');
const uint32_t kMARH = tag4('M', 'A', 'R', 'H');

const char kGpchEntryName[] = "GPU Program Container";
const uint8_t kGpchEntryNameLen = 21;
const uint8_t kMaxAlignLog2 = 24;
const uint32_t kMaxChnkEntries = 65536;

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

bool align_up64(uint64_t v, uint64_t a, uint64_t* out)
{
    if (a <= 1) {
        if (v > UINT32_MAX) return false;
        *out = v;
        return true;
    }
    if (v > UINT64_MAX - (a - 1)) return false;
    uint64_t r = (v + a - 1) & ~(a - 1);
    if (r > UINT32_MAX) return false;
    *out = r;
    return true;
}

bool add_u32(uint32_t a, uint32_t b, uint32_t* out)
{
    uint64_t s = (uint64_t)a + (uint64_t)b;
    if (s > UINT32_MAX) return false;
    *out = (uint32_t)s;
    return true;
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
            if (at > UINT32_MAX - got) return false;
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
    if (hdr[0] != kCHNK || hdr[2] > kMaxChnkEntries) return false;
    uint32_t n = hdr[2];
    if (16 + (uint64_t)n * sizeof(ChnkEntry) > bound_size) return false;
    uint32_t tbl_off = 0;
    if (!add_u32(base, 16, &tbl_off)) return false;
    ChnkEntry* entries = (ChnkEntry*)HeapAlloc(GetProcessHeap(), 0, n ? n * sizeof(ChnkEntry) : 1);
    if (!entries) return false;
    if (n && !src.read_at(tbl_off, entries, n * sizeof(ChnkEntry))) {
        HeapFree(GetProcessHeap(), 0, entries);
        return false;
    }
    for (uint32_t i = 0; i < n; i++) {
        uint64_t end = (uint64_t)entries[i].offset + (uint64_t)entries[i].size + (uint64_t)entries[i].name_len;
        if (end > bound_size || (uint64_t)base + end > UINT32_MAX) {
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

// Overflow-checked CHNK v3 layout matching dsfforza.formats.chnk.layout().
bool layout_entries(ChnkEntry* entries, uint32_t count, uint32_t* out_size)
{
    if (count > kMaxChnkEntries) return false;
    uint64_t pos = 16ULL + (uint64_t)count * 16ULL;
    uint8_t max_align = 0;
    for (uint32_t i = 0; i < count; i++) {
        if (entries[i].align_log2 > kMaxAlignLog2) return false;
        uint8_t al = entries[i].align_log2;
        uint64_t a = 1ULL << al;
        if (al > max_align) max_align = al;
        if (!align_up64(pos, a, &pos)) return false;
        entries[i].offset = (uint32_t)pos;
        uint64_t sz_aligned = 0;
        if (!align_up64(entries[i].size, 4, &sz_aligned)) return false;
        uint64_t end = pos + sz_aligned + (uint64_t)entries[i].name_len;
        if (end > UINT32_MAX) return false;
        if (!align_up64(end, a, &pos)) return false;
    }
    uint64_t final_sz = 0;
    if (!align_up64(pos, 1ULL << max_align, &final_sz)) return false;
    *out_size = (uint32_t)final_sz;
    return true;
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

SsicOpticsStatus plan_from_source(const Source& src, uint32_t ssic_off, uint32_t ssic_size, SsicOpticsPlan* plan)
{
    memset(plan, 0, sizeof *plan);
    ChnkTable ssic = {}, mdxn = {}, drsp0 = {}, drsp4 = {};
    SsicOpticsStatus status = SsicOpticsStatus::kFailed;
    do {
        if (!read_table(src, ssic_off, ssic_size, &ssic)) break;
        int mdxn_idx = -1;
        for (uint32_t i = 0; i < ssic.count; i++)
            if (ssic.entries[i].tag == kMDXN) {
                mdxn_idx = (int)i;
                break;
            }
        if (mdxn_idx < 0) break;
        uint32_t mdxn_off = 0;
        if (!add_u32(ssic_off, ssic.entries[mdxn_idx].offset, &mdxn_off)) break;
        if (!read_table(src, mdxn_off, ssic.entries[mdxn_idx].size, &mdxn)) break;
        if (mdxn.count < 5 || mdxn.entries[0].tag != kDRSP || mdxn.entries[4].tag != kDRSP) break;

        uint32_t d0_off = 0, d4_off = 0;
        if (!add_u32(mdxn_off, mdxn.entries[0].offset, &d0_off)) break;
        if (!add_u32(mdxn_off, mdxn.entries[4].offset, &d4_off)) break;
        if (!read_table(src, d0_off, mdxn.entries[0].size, &drsp0)) break;
        if (!read_table(src, d4_off, mdxn.entries[4].size, &drsp4)) break;

        uint32_t have_gpch = 0;
        for (uint32_t d = 0; d < mdxn.count; d++) {
            if (mdxn.entries[d].tag != kDRSP) continue;
            ChnkTable dt = {};
            const ChnkTable* cur = (d == 0) ? &drsp0 : (d == 4) ? &drsp4 : nullptr;
            if (!cur) {
                uint32_t dt_off = 0;
                if (!add_u32(mdxn_off, mdxn.entries[d].offset, &dt_off) ||
                    !read_table(src, dt_off, mdxn.entries[d].size, &dt))
                    continue;
                cur = &dt;
            }
            for (uint32_t j = 0; j < cur->count; j++) {
                if (cur->entries[j].tag != kGPCH) continue;
                ChnkTable gp = {};
                uint32_t gp_off = 0;
                if (add_u32(cur->base, cur->entries[j].offset, &gp_off) &&
                    read_table(src, gp_off, cur->entries[j].size, &gp)) {
                    for (uint32_t c = 0; c < gp.count; c++) {
                        if (gp.entries[c].tag == kGPCI && gp.entries[c].size >= 8) {
                            uint64_t uid = 0;
                            uint32_t gpci_off = 0;
                            if (add_u32(gp_off, gp.entries[c].offset, &gpci_off) && src.read_at(gpci_off, &uid, 8)) {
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
            uint32_t mdid_off = 0;
            bool read_ok = add_u32(d4_off, drsp4.entries[mdid_idx].offset, &mdid_off) &&
                           src.read_at(mdid_off, mdid_buf, mdid_sz);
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

        static_assert(kLampGpchCount <= 32, "Widen SSIC plan masks before adding more GPCHs");
        constexpr uint32_t all_mask = (1ULL << kLampGpchCount) - 1;
        uint32_t need_gpch = all_mask & ~have_gpch;
        uint32_t need_mdid = all_mask & ~have_mdid;
        if (need_gpch == 0 && need_mdid == 0) {
            status = SsicOpticsStatus::kAlreadyPresent;
            break;
        }

        uint32_t add_gpch = popcount32(need_gpch);
        uint32_t add_mdid = popcount32(need_mdid);

        uint32_t new_drsp0_size = mdxn.entries[0].size;
        if (add_gpch) {
            uint32_t d0_new_count = 0;
            if (!add_u32(drsp0.count, add_gpch, &d0_new_count) || d0_new_count > kMaxChnkEntries) break;
            ChnkEntry* d0_new = (ChnkEntry*)HeapAlloc(GetProcessHeap(), HEAP_ZERO_MEMORY,
                                                      (SIZE_T)d0_new_count * sizeof(ChnkEntry));
            if (!d0_new) break;
            memcpy(d0_new, drsp0.entries, (SIZE_T)drsp0.count * sizeof(ChnkEntry));
            uint32_t pos = drsp0.count;
            for (uint32_t k = 0; k < kLampGpchCount; k++) {
                if (!(need_gpch & (1u << k))) continue;
                d0_new[pos].tag = kGPCH;
                d0_new[pos].name_len = kGpchEntryNameLen;
                d0_new[pos].align_log2 = 4;
                d0_new[pos].size = kLampGpchs[k].size;
                pos++;
            }
            bool laid = layout_entries(d0_new, d0_new_count, &new_drsp0_size);
            HeapFree(GetProcessHeap(), 0, d0_new);
            if (!laid) break;
        }

        uint32_t new_drsp4_size = mdxn.entries[4].size;
        if (add_mdid) {
            ChnkEntry* d4_new = (ChnkEntry*)HeapAlloc(GetProcessHeap(), 0, (SIZE_T)drsp4.count * sizeof(ChnkEntry));
            if (!d4_new) break;
            memcpy(d4_new, drsp4.entries, (SIZE_T)drsp4.count * sizeof(ChnkEntry));
            uint32_t new_mdid_sz = 0;
            bool ok4 = add_u32(d4_new[mdid_idx].size, add_mdid * 8u, &new_mdid_sz);
            if (ok4) {
                d4_new[mdid_idx].size = new_mdid_sz;
                ok4 = layout_entries(d4_new, drsp4.count, &new_drsp4_size);
            }
            HeapFree(GetProcessHeap(), 0, d4_new);
            if (!ok4) break;
        }

        uint8_t n0 = mdxn.entries[0].name_len;
        uint8_t n4 = mdxn.entries[4].name_len;
        if (n0 > sizeof plan->drsp0_name || n4 > sizeof plan->drsp4_name) break;
        uint32_t n0_off = 0, n4_off = 0;
        if (n0 && (!add_u32(d0_off, mdxn.entries[0].size, &n0_off) || !src.read_at(n0_off, plan->drsp0_name, n0)))
            break;
        if (n4 && (!add_u32(d4_off, mdxn.entries[4].size, &n4_off) || !src.read_at(n4_off, plan->drsp4_name, n4)))
            break;
        if ((uint64_t)new_drsp0_size + n0 > UINT32_MAX || (uint64_t)new_drsp4_size + n4 > UINT32_MAX) break;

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
        status = SsicOpticsStatus::kNeedsInject;
    } while (false);

    free_table(&drsp4);
    free_table(&drsp0);
    free_table(&mdxn);
    free_table(&ssic);
    return status;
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
        uint32_t new_count = 0;
        if (!add_u32(drsp0.count, plan.added_gpch, &new_count) || new_count > kMaxChnkEntries) break;
        d0_new = (ChnkEntry*)HeapAlloc(GetProcessHeap(), HEAP_ZERO_MEMORY, (SIZE_T)new_count * sizeof(ChnkEntry));
        if (!d0_new) break;
        memcpy(d0_new, drsp0.entries, (SIZE_T)drsp0.count * sizeof(ChnkEntry));
        uint32_t pos = drsp0.count;
        for (uint32_t k = 0; k < kLampGpchCount; k++) {
            if (!(plan.need_gpch_mask & (1u << k))) continue;
            d0_new[pos].tag = kGPCH;
            d0_new[pos].name_len = kGpchEntryNameLen;
            d0_new[pos].align_log2 = 4;
            d0_new[pos].size = kLampGpchs[k].size;
            pos++;
        }
        uint32_t calc_sz = 0;
        if (!layout_entries(d0_new, new_count, &calc_sz) || calc_sz != plan.drsp0_new_size) break;
        write_chnk_header(dst, calc_sz, new_count, drsp0.version, d0_new);
        bool copy_ok = true;
        for (uint32_t j = 0; j < drsp0.count && copy_ok; j++) {
            uint32_t span = 0, src_off = 0;
            copy_ok = add_u32(drsp0.entries[j].size, drsp0.entries[j].name_len, &span) &&
                      add_u32(plan.drsp0_off, drsp0.entries[j].offset, &src_off) &&
                      (uint64_t)d0_new[j].offset + span <= calc_sz &&
                      src.read_at(src_off, dst + d0_new[j].offset, span);
        }
        uint32_t idx = drsp0.count;
        for (uint32_t k = 0; k < kLampGpchCount && copy_ok; k++) {
            if (!(plan.need_gpch_mask & (1u << k))) continue;
            if ((uint64_t)d0_new[idx].offset + kLampGpchs[k].size + kGpchEntryNameLen > calc_sz) {
                copy_ok = false;
                break;
            }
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
        d4_new = (ChnkEntry*)HeapAlloc(GetProcessHeap(), 0, (SIZE_T)drsp4.count * sizeof(ChnkEntry));
        if (!d4_new) break;
        memcpy(d4_new, drsp4.entries, (SIZE_T)drsp4.count * sizeof(ChnkEntry));
        uint32_t new_mdid_sz = 0;
        if (!add_u32(d4_new[mdid_idx].size, plan.added_mdid * 8u, &new_mdid_sz)) break;
        d4_new[mdid_idx].size = new_mdid_sz;
        uint32_t calc_sz = 0;
        if (!layout_entries(d4_new, drsp4.count, &calc_sz) || calc_sz != plan.drsp4_new_size) break;
        write_chnk_header(dst, calc_sz, drsp4.count, drsp4.version, d4_new);
        bool copy_ok = true;
        for (uint32_t j = 0; j < drsp4.count && copy_ok; j++) {
            uint8_t* p = dst + d4_new[j].offset;
            if ((int)j != mdid_idx) {
                uint32_t span = 0, src_off = 0;
                copy_ok = add_u32(drsp4.entries[j].size, drsp4.entries[j].name_len, &span) &&
                          add_u32(plan.drsp4_off, drsp4.entries[j].offset, &src_off) &&
                          (uint64_t)d4_new[j].offset + span <= calc_sz && src.read_at(src_off, p, span);
            } else {
                uint32_t old_sz = drsp4.entries[j].size;
                uint32_t src_off = 0;
                copy_ok = add_u32(plan.drsp4_off, drsp4.entries[j].offset, &src_off) &&
                          (uint64_t)d4_new[j].offset + new_mdid_sz + drsp4.entries[j].name_len <= calc_sz &&
                          src.read_at(src_off, p, old_sz);
                uint32_t off = old_sz;
                for (uint32_t k = 0; k < kLampGpchCount && copy_ok; k++) {
                    if (!(plan.need_mdid_mask & (1u << k))) continue;
                    memcpy(p + off, &kLampGpchs[k].uid, 8);
                    off += 8;
                }
                if (copy_ok && drsp4.entries[j].name_len) {
                    uint32_t name_off = 0;
                    copy_ok = add_u32(src_off, old_sz, &name_off) &&
                              src.read_at(name_off, p + off, drsp4.entries[j].name_len);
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

bool vehc_uses_lamp_shaders(const Source& src, uint32_t vehc_off, uint32_t vehc_size)
{
    ChnkTable vehc = {}, mdxn = {}, drsp = {};
    bool result = true;  // fail-closed on malformed CHNK / I/O error
    do {
        if (!read_table(src, vehc_off, vehc_size, &vehc)) break;
        int mdxn_idx = -1;
        for (uint32_t i = 0; i < vehc.count; i++)
            if (vehc.entries[i].tag == kMDXN) {
                mdxn_idx = (int)i;
                break;
            }
        if (mdxn_idx < 0) break;
        uint32_t mdxn_off = 0;
        if (!add_u32(vehc_off, vehc.entries[mdxn_idx].offset, &mdxn_off) ||
            !read_table(src, mdxn_off, vehc.entries[mdxn_idx].size, &mdxn))
            break;
        int drsp_idx = -1;
        for (uint32_t i = 0; i < mdxn.count; i++)
            if (mdxn.entries[i].tag == kDRSP) {
                drsp_idx = (int)i;
                break;
            }
        if (drsp_idx < 0) break;
        uint32_t drsp_off = 0;
        if (!add_u32(mdxn_off, mdxn.entries[drsp_idx].offset, &drsp_off) ||
            !read_table(src, drsp_off, mdxn.entries[drsp_idx].size, &drsp))
            break;

        bool found = false;
        bool io_ok = true;
        for (uint32_t i = 0; i < drsp.count && !found && io_ok; i++) {
            if (drsp.entries[i].tag != kMACO) continue;
            ChnkTable maco = {};
            uint32_t maco_off = 0;
            if (!add_u32(drsp_off, drsp.entries[i].offset, &maco_off) ||
                !read_table(src, maco_off, drsp.entries[i].size, &maco)) {
                io_ok = false;
                break;
            }
            for (uint32_t j = 0; j < maco.count && !found && io_ok; j++) {
                if (maco.entries[j].tag != kMARC) continue;
                ChnkTable marc = {};
                uint32_t marc_off = 0;
                if (!add_u32(maco_off, maco.entries[j].offset, &marc_off) ||
                    !read_table(src, marc_off, maco.entries[j].size, &marc)) {
                    io_ok = false;
                    break;
                }
                for (uint32_t c = 0; c < marc.count && !found && io_ok; c++) {
                    if (marc.entries[c].tag != kMARH || marc.entries[c].size < 24) continue;
                    uint32_t mh[6] = {};
                    uint32_t marh_off = 0;
                    if (!add_u32(marc_off, marc.entries[c].offset, &marh_off) || !src.read_at(marh_off, mh, 24)) {
                        io_ok = false;
                        break;
                    }
                    uint64_t gp_uid = (uint64_t)mh[4] | ((uint64_t)mh[5] << 32);
                    if (lamp_index_of_uid(gp_uid) >= 0) found = true;
                }
                free_table(&marc);
            }
            free_table(&maco);
        }
        result = !io_ok || found;
    } while (false);

    free_table(&drsp);
    free_table(&mdxn);
    free_table(&vehc);
    return result;
}

}  // namespace

SsicOpticsStatus ssic_optics_plan_file(HANDLE file, uint32_t ssic_off, uint32_t ssic_size, SsicOpticsPlan* plan)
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

bool ssic_optics_pkg_uses_lamp_shaders(HANDLE file, const uint32_t vehc_off[3], const uint32_t vehc_size[3])
{
    if (!file || file == INVALID_HANDLE_VALUE) return true;
    Source src = {file, nullptr, 0};
    return vehc_uses_lamp_shaders(src, vehc_off[0], vehc_size[0]) ||
           vehc_uses_lamp_shaders(src, vehc_off[2], vehc_size[2]) ||
           vehc_uses_lamp_shaders(src, vehc_off[1], vehc_size[1]);  // dashboard & cockpit emboss colour passes
}

bool ssic_optics_vehc_mem_uses_lamp_shaders(const uint8_t* vehc, uint32_t vehc_size)
{
    if (!vehc || vehc_size < 16) return true;
    Source src = {INVALID_HANDLE_VALUE, vehc, vehc_size};
    return vehc_uses_lamp_shaders(src, 0, vehc_size);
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
    uint32_t dummy_gpch_sz = 0;
    SO_CHECK(layout_entries(&gpci_e, 1, &dummy_gpch_sz));
    write_chnk_header(dummy_gpch, dummy_gpch_sz, 1, 3, &gpci_e);
    uint64_t vanilla_uid = 0x0000006411223344ULL;
    memcpy(dummy_gpch + gpci_e.offset, &vanilla_uid, 8);

    uint8_t d0_buf[0x200] = {};
    ChnkEntry d0_e = {kGPCH, 0, 0, kGpchEntryNameLen, 4, 0, dummy_gpch_sz};
    uint32_t d0_sz = 0;
    SO_CHECK(layout_entries(&d0_e, 1, &d0_sz));
    write_chnk_header(d0_buf, d0_sz, 1, 3, &d0_e);
    memcpy(d0_buf + d0_e.offset, dummy_gpch, dummy_gpch_sz);
    memcpy(d0_buf + d0_e.offset + dummy_gpch_sz, kGpchEntryName, kGpchEntryNameLen);

    uint8_t empty_drsp[16] = {};
    write_chnk_header(empty_drsp, 16, 0, 3, nullptr);

    uint8_t d4_buf[0x100] = {};
    ChnkEntry d4_e = {kMDID, 0, 0, 4, 4, 0, 8};
    uint32_t d4_sz = 0;
    SO_CHECK(layout_entries(&d4_e, 1, &d4_sz));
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
    uint32_t mdxn_sz = 0;
    SO_CHECK(layout_entries(mdxn_e, 5, &mdxn_sz));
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
    uint32_t ssic_sz = 0;
    SO_CHECK(layout_entries(ssic_e, 1, &ssic_sz));
    SO_CHECK(ssic_sz <= sizeof orig);
    write_chnk_header(orig, ssic_sz, 1, 3, ssic_e);
    memcpy(orig + ssic_e[0].offset, mdxn_buf, mdxn_sz);

    // 1. Happy path: missing custom GPCHs -> kNeedsInject
    SO_CHECK(kLampGpchCount == 32);  // The five multi-base programs fill both plan masks.
    Source src = {nullptr, orig, ssic_sz};
    SsicOpticsPlan plan = {};
    SO_CHECK(plan_from_source(src, 0, ssic_sz, &plan) == SsicOpticsStatus::kNeedsInject);
    SO_CHECK(plan.added_gpch == kLampGpchCount && plan.added_mdid == kLampGpchCount);
    SO_CHECK(plan.drsp0_name_len == 5 && memcmp(plan.drsp0_name, "DRSP0", 5) == 0);
    SO_CHECK(plan.drsp4_name_len == 5 && memcmp(plan.drsp4_name, "DRSP4", 5) == 0);

    uint64_t cap0_64 = 0, cap4_64 = 0;
    SO_CHECK(align_up64((uint64_t)plan.drsp0_new_size + plan.drsp0_name_len, 2048, &cap0_64));
    SO_CHECK(align_up64((uint64_t)plan.drsp4_new_size + plan.drsp4_name_len, 2048, &cap4_64));
    uint32_t cap0 = (uint32_t)cap0_64;
    uint32_t cap4 = (uint32_t)cap4_64;
    uint8_t* out0 = (uint8_t*)HeapAlloc(GetProcessHeap(), 0, cap0);
    uint8_t* out0_repeat = (uint8_t*)HeapAlloc(GetProcessHeap(), 0, cap0);
    uint8_t* out4 = (uint8_t*)HeapAlloc(GetProcessHeap(), 0, cap4);
    uint8_t* out4_repeat = (uint8_t*)HeapAlloc(GetProcessHeap(), 0, cap4);
    SO_CHECK(out0 && out0_repeat && out4 && out4_repeat);
    if (out0 && out0_repeat && out4 && out4_repeat) {
        SO_CHECK(build_drsp0_from_source(src, plan, out0, cap0));
        SO_CHECK(build_drsp4_from_source(src, plan, out4, cap4));
        // 2. Repeated/idempotent reads from the same plan produce byte-identical output.
        SO_CHECK(build_drsp0_from_source(src, plan, out0_repeat, cap0));
        SO_CHECK(build_drsp4_from_source(src, plan, out4_repeat, cap4));
        SO_CHECK(memcmp(out0, out0_repeat, cap0) == 0);
        SO_CHECK(memcmp(out4, out4_repeat, cap4) == 0);
        SO_CHECK(memcmp(out0 + plan.drsp0_new_size, "DRSP0", 5) == 0);
        SO_CHECK(memcmp(out4 + plan.drsp4_new_size, "DRSP4", 5) == 0);

        // 3. Undersized destination buffer fails cleanly.
        SO_CHECK(!build_drsp0_from_source(src, plan, out0_repeat, plan.drsp0_new_size - 1));
        SO_CHECK(!build_drsp4_from_source(src, plan, out4_repeat, plan.drsp4_new_size - 1));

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

        // 4. Re-planning an SSIC with all custom GPCHs + MDID UIDs returns kAlreadyPresent.
        ChnkEntry m2_e[5] = {};
        uint32_t m2_sizes[5] = {plan.drsp0_new_size, 16, 16, 16, plan.drsp4_new_size};
        for (int i = 0; i < 5; i++) {
            m2_e[i].tag = kDRSP;
            m2_e[i].name_len = 5;
            m2_e[i].align_log2 = 11;
            m2_e[i].size = m2_sizes[i];
        }
        uint32_t m2_sz = 0;
        SO_CHECK(layout_entries(m2_e, 5, &m2_sz));
        ChnkEntry s2_e[1] = {};
        s2_e[0].tag = kMDXN;
        s2_e[0].version = 3;
        s2_e[0].align_log2 = 12;
        s2_e[0].size = m2_sz;
        uint32_t s2_sz = 0;
        SO_CHECK(layout_entries(s2_e, 1, &s2_sz));
        uint8_t* patched_ssic = (uint8_t*)HeapAlloc(GetProcessHeap(), HEAP_ZERO_MEMORY, s2_sz);
        SO_CHECK(patched_ssic != nullptr);
        if (patched_ssic) {
            write_chnk_header(patched_ssic, s2_sz, 1, 3, s2_e);
            uint8_t* m2 = patched_ssic + s2_e[0].offset;
            write_chnk_header(m2, m2_sz, 5, 3, m2_e);
            memcpy(m2 + m2_e[0].offset, out0, plan.drsp0_new_size);
            for (int i = 1; i <= 3; i++) memcpy(m2 + m2_e[i].offset, empty_drsp, 16);
            memcpy(m2 + m2_e[4].offset, out4, plan.drsp4_new_size);
            Source patched_src = {nullptr, patched_ssic, s2_sz};
            SsicOpticsPlan plan2 = {};
            SO_CHECK(plan_from_source(patched_src, 0, s2_sz, &plan2) == SsicOpticsStatus::kAlreadyPresent);
            HeapFree(GetProcessHeap(), 0, patched_ssic);
        }
    }
    if (out0) HeapFree(GetProcessHeap(), 0, out0);
    if (out0_repeat) HeapFree(GetProcessHeap(), 0, out0_repeat);
    if (out4) HeapFree(GetProcessHeap(), 0, out4);
    if (out4_repeat) HeapFree(GetProcessHeap(), 0, out4_repeat);

    // 5. Failure paths: corrupt header & overflow layout return kFailed (never kAlreadyPresent).
    uint8_t junk[32] = {1, 2, 3, 4};
    Source junk_src = {nullptr, junk, sizeof junk};
    SsicOpticsPlan bad_plan = {};
    SO_CHECK(plan_from_source(junk_src, 0, sizeof junk, &bad_plan) == SsicOpticsStatus::kFailed);
    SO_CHECK(plan_from_source(src, 0, 8, &bad_plan) == SsicOpticsStatus::kFailed);

    ChnkEntry ovf[2] = {};
    ovf[0].size = 0xFFFFFF00u;
    ovf[0].align_log2 = 4;
    ovf[1].size = 0x1000u;
    ovf[1].align_log2 = 4;
    uint32_t ovf_sz = 0;
    SO_CHECK(!layout_entries(ovf, 2, &ovf_sz));
    ovf[0].size = 16;
    ovf[0].align_log2 = 31;  // > kMaxAlignLog2
    SO_CHECK(!layout_entries(ovf, 1, &ovf_sz));

    // 6. Package VEHC custom GPCH scanner: detects custom UID and ignores vanilla UID.
    auto make_vehc = [](uint64_t gp_uid, uint8_t* out_buf, uint32_t* out_sz) -> bool {
        uint32_t marh_data[10] = {};
        marh_data[0] = 0x1;
        marh_data[4] = (uint32_t)(gp_uid & 0xFFFFFFFFu);
        marh_data[5] = (uint32_t)(gp_uid >> 32);
        uint8_t marc_b[0x80] = {};
        ChnkEntry marh_e = {kMARH, 0, 0, 0, 4, 0, sizeof marh_data};
        uint32_t marc_sz = 0;
        if (!layout_entries(&marh_e, 1, &marc_sz)) return false;
        write_chnk_header(marc_b, marc_sz, 1, 3, &marh_e);
        memcpy(marc_b + marh_e.offset, marh_data, sizeof marh_data);

        uint8_t maco_b[0x100] = {};
        ChnkEntry marc_e = {kMARC, 0, 0, 0, 4, 0, marc_sz};
        uint32_t maco_sz = 0;
        if (!layout_entries(&marc_e, 1, &maco_sz)) return false;
        write_chnk_header(maco_b, maco_sz, 1, 3, &marc_e);
        memcpy(maco_b + marc_e.offset, marc_b, marc_sz);

        uint8_t drsp_b[0x200] = {};
        ChnkEntry maco_e = {kMACO, 0, 0, 0, 4, 0, maco_sz};
        uint32_t drsp_sz = 0;
        if (!layout_entries(&maco_e, 1, &drsp_sz)) return false;
        write_chnk_header(drsp_b, drsp_sz, 1, 3, &maco_e);
        memcpy(drsp_b + maco_e.offset, maco_b, maco_sz);

        uint8_t mdxn_b[0x300] = {};
        ChnkEntry drsp_e = {kDRSP, 0, 0, 0, 4, 0, drsp_sz};
        uint32_t mdxn_s = 0;
        if (!layout_entries(&drsp_e, 1, &mdxn_s)) return false;
        write_chnk_header(mdxn_b, mdxn_s, 1, 3, &drsp_e);
        memcpy(mdxn_b + drsp_e.offset, drsp_b, drsp_sz);

        ChnkEntry mdxn_en = {kMDXN, 0, 0, 0, 4, 0, mdxn_s};
        if (!layout_entries(&mdxn_en, 1, out_sz)) return false;
        write_chnk_header(out_buf, *out_sz, 1, 3, &mdxn_en);
        memcpy(out_buf + mdxn_en.offset, mdxn_b, mdxn_s);
        return true;
    };
    uint8_t v_custom[0x400] = {}, v_retired_v3[0x400] = {}, v_v4[0x400] = {}, v_emboss[0x400] = {},
            v_vanilla[0x400] = {};
    uint32_t vc_sz = 0, v3_sz = 0, v4_sz = 0, ve_sz = 0, vv_sz = 0;
    const uint64_t retired_v3_cover_uid = 0x00000064F024A024ULL;
    const uint64_t v4_cover_uid = 0x00000064F024A034ULL;
    const uint64_t v4_backing_uid = 0x00000064F024A036ULL;
    const uint64_t v4_glass_uid = 0x00000064F024A038ULL;
    const uint64_t emboss_uid = 0x00000064F024A081ULL;
    SO_CHECK(lamp_index_of_uid(retired_v3_cover_uid) < 0);
    SO_CHECK(lamp_index_of_uid(v4_cover_uid) >= 0);
    SO_CHECK(lamp_index_of_uid(v4_backing_uid) >= 0);
    SO_CHECK(lamp_index_of_uid(v4_glass_uid) >= 0);
    SO_CHECK(lamp_index_of_uid(emboss_uid) >= 0);
    SO_CHECK(make_vehc(kLampGpchs[0].uid, v_custom, &vc_sz));
    SO_CHECK(make_vehc(retired_v3_cover_uid, v_retired_v3, &v3_sz));
    SO_CHECK(make_vehc(v4_cover_uid, v_v4, &v4_sz));
    SO_CHECK(make_vehc(emboss_uid, v_emboss, &ve_sz));
    SO_CHECK(make_vehc(vanilla_uid, v_vanilla, &vv_sz));
    Source sc = {nullptr, v_custom, vc_sz};
    Source s3 = {nullptr, v_retired_v3, v3_sz};
    Source s4 = {nullptr, v_v4, v4_sz};
    Source se = {nullptr, v_emboss, ve_sz};
    Source sv = {nullptr, v_vanilla, vv_sz};
    SO_CHECK(vehc_uses_lamp_shaders(sc, 0, vc_sz));
    SO_CHECK(!vehc_uses_lamp_shaders(s3, 0, v3_sz));
    SO_CHECK(vehc_uses_lamp_shaders(s4, 0, v4_sz));
    SO_CHECK(vehc_uses_lamp_shaders(se, 0, ve_sz));
    SO_CHECK(!vehc_uses_lamp_shaders(sv, 0, vv_sz));
    SO_CHECK(vehc_uses_lamp_shaders(junk_src, 0, sizeof junk));  // fail-closed
    SO_CHECK(ssic_optics_vehc_mem_uses_lamp_shaders(v_custom, vc_sz));
    SO_CHECK(ssic_optics_vehc_mem_uses_lamp_shaders(v_emboss, ve_sz));
    for (uint64_t uid = 0x00000064F024A090ULL; uid <= 0x00000064F024A094ULL; ++uid) {
        SO_CHECK(lamp_index_of_uid(uid) >= 0);
        SO_CHECK(make_vehc(uid, v_custom, &vc_sz));
        SO_CHECK(vehc_uses_lamp_shaders(sc, 0, vc_sz));
        SO_CHECK(ssic_optics_vehc_mem_uses_lamp_shaders(v_custom, vc_sz));
    }
    SO_CHECK(!ssic_optics_vehc_mem_uses_lamp_shaders(v_vanilla, vv_sz));
    SO_CHECK(ssic_optics_vehc_mem_uses_lamp_shaders(nullptr, 0));

#undef SO_CHECK
    printf("archive ssic_optics selftest: %d failures\n", failures);
    return failures;
}
#endif
