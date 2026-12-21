// Optional [archive] read_log counters. Sample on the main pump, never walk
// free lists or keep pointers across world changes. See research/spool-limits.md.
#include <stdint.h>
#include <stdio.h>
#include "game_addrs.h"
#include "patch.h"
#include "shared.h"

namespace {
// 00494300 resets the count, 00494390 hashes modulo 85000 and increments it.
constexpr uint32_t kUidFree = 0x00FEE178 + 0x19F0A0;
constexpr uint32_t kUidCount = kUidFree + 4;
constexpr uint32_t kUids = 85000;
// 00BAED90 takes a recycled node first. The fresh cursor points one past
// the last *issued* stock node, even after removals (00BAEEA0). When [render]
// resource_arena=1 is active, bump_cursor parks at stock_cap and further nodes
// come from lazy 4,096-node overflow slabs.
constexpr uint32_t kManager = 0x01732BF0;
constexpr uint32_t kHashBegin = kManager + 0x20000;
constexpr uint32_t kHashEnd = kManager + 0x127AC0;
constexpr uint32_t kHashStride = 24;
constexpr uint32_t kHashNodes = (kHashEnd - kHashBegin) / kHashStride;
// 00BAE790 deferred fixups, pointer array followed by the matching UID array.
constexpr uint32_t kDeferredCount = kManager + 0x157AC8;
constexpr uint32_t kDeferred = (0x0186A6B8 - 0x0185A6B8) / sizeof(void*);
// 00BADCD7 SubmodelMgr ([0x019BBA74]), SubmodelHash embedded at +0x30:
// +0x30 head/cursor, +0x34 free_count, +0x38 live_count, +0x40 nodes[15000].
constexpr uint32_t kSubmodelMgrPtr = 0x019BBA74;
constexpr uint32_t kSubmodelStockNodes = 15000;

struct Usage {
    uint32_t ids, hashStockIssued, hashIssued, hashCapacity, deferred, submodelLive, submodelFree;
    uint32_t traffic, retiring, retained, operations, vehicleKeys, maxKeys;
    uint32_t uidFull, hashFull, hashOverStock, invalidCursor, submodelOverStock, spoolSamples, keySamples;

    void sample(uint32_t count, uint32_t uidFree, uint32_t cursor, uint32_t hashFree,
                uint32_t pending, const ResourceArenaStats& arena, const uint8_t* submodelMgr,
                const uint8_t* spool)
    {
        if (count > ids) ids = count;
        // 00494334 terminates the UID free chain with -1. 00BAEDB2
        // only needs a fresh hash node when there is no recycled one.
        if (uidFree == UINT32_MAX) ++uidFull;
        if (arena.active) {
            if (arena.overflow_failed > 0) ++hashFull;
        } else if (cursor == kHashEnd && !hashFree) {
            ++hashFull;
        }
        if (pending > deferred) deferred = pending;
        uint32_t stockCap = (arena.active && arena.stock_cap > 0 && arena.stock_cap <= kHashNodes)
                                ? arena.stock_cap
                                : kHashNodes;
        uint32_t stockEnd = kHashBegin + stockCap * kHashStride;
        uint32_t stockIssued = 0;
        if (cursor) {  // zero before manager initialization
            if (cursor < kHashBegin || cursor > stockEnd || (cursor - kHashBegin) % kHashStride)
                ++invalidCursor;
            else {
                stockIssued = (cursor - kHashBegin) / kHashStride;
                if (stockIssued > hashStockIssued) hashStockIssued = stockIssued;
            }
        }
        uint32_t overflowIssued = arena.active ? arena.overflow_issued : 0;
        uint32_t totalIssued = stockIssued + overflowIssued;
        if (totalIssued > hashIssued) hashIssued = totalIssued;
        uint32_t capacity = stockCap + (arena.active ? arena.overflow_slabs * arena.slab_nodes : 0);
        if (capacity > hashCapacity) hashCapacity = capacity;
        if (overflowIssued > 0) ++hashOverStock;
        if (patch_readable(submodelMgr, 0x40)) {
            uint32_t sFree = *(const uint32_t*)(submodelMgr + 0x34);
            uint32_t sLive = *(const uint32_t*)(submodelMgr + 0x38);
            if (sLive > submodelLive) submodelLive = sLive;
            if (sFree > submodelFree) submodelFree = sFree;
            if (sLive > kSubmodelStockNodes) ++submodelOverStock;
        }
        // 005A6D20 initializes four lists. Only read the in-object counts.
        if (!patch_readable(spool, 0xDAC)) return;
        ++spoolSamples;
        auto peak = [&](uint32_t offset, uint32_t& high) {
            uint32_t value = *(const uint32_t*)(spool + offset);
            if (value > high) high = value;
        };
        peak(0xD4, traffic);
        peak(0x340, retiring);
        peak(0x5AC, retained);
        peak(0x9A8, operations);

        // 005A6FDB: manager at +DA8. 0059D1F7 initializes 14 lists at
        // manager+0C, stride C18. 0059E152 increments each header's +8.
        const uint8_t* manager = *(const uint8_t* const*)(spool + 0xDA8);
        if (!patch_readable(manager, 0xC + 14 * 0xC18)) return;
        ++keySamples;
        for (unsigned i = 0; i < 14; ++i) {
            uint32_t keys = *(const uint32_t*)(manager + 0x14 + i * 0xC18);
            if (!i && keys > vehicleKeys) vehicleKeys = keys;
            if (keys > maxKeys) maxKeys = keys;
        }
    }
};
}  // namespace

void sample_resource_usage(bool summary)
{
    static Usage usage = {};
    const uint8_t* engine = *(const uint8_t**)dsf_addr::kEngine;
    // 0074BA44 obtains the current world's traffic spooler here.
    const uint8_t* spool = patch_readable(engine, 0x218) ? *(const uint8_t* const*)(engine + 0x214) : nullptr;
    const uint8_t* submodelMgr = *(const uint8_t* const*)kSubmodelMgrPtr;
    ResourceArenaStats arena = render_resource_arena_stats();
    bool uidWasFull = usage.uidFull != 0, hashWasFull = usage.hashFull != 0, hadInvalid = usage.invalidCursor != 0;
    bool hadHashOver = usage.hashOverStock != 0, hadSubmodelOver = usage.submodelOverStock != 0;
    usage.sample(*(uint32_t*)kUidCount, *(uint32_t*)kUidFree, *(uint32_t*)(kHashEnd + 4),
                 *(uint32_t*)kHashEnd, *(uint32_t*)kDeferredCount, arena, submodelMgr, spool);
    bool firstLimit = (!uidWasFull && usage.uidFull) || (!hashWasFull && usage.hashFull) ||
                      (!hadInvalid && usage.invalidCursor) || (!hadHashOver && usage.hashOverStock) ||
                      (!hadSubmodelOver && usage.submodelOverStock);
    if (!summary && !firstLimit) return;
    uint32_t hashCap = usage.hashCapacity ? usage.hashCapacity : kHashNodes;
    dsf_log("resources: sampled peaks uid %u/%u hash-issued %u/%u deferred %u/%u submodel-live %u/%u "
            "(free-peak %u, over-stock %u) invalid-cursor samples %u",
            usage.ids, kUids, usage.hashIssued, hashCap, usage.deferred, kDeferred,
            usage.submodelLive, kSubmodelStockNodes, usage.submodelFree, usage.submodelOverStock,
            usage.invalidCursor);
    if (arena.active) {
        dsf_log("resources: hash-arena stock %u/%u overflow %u (%u slabs, %u failed, over-stock %u) "
                "live %u (peak %u) free %u (peak %u) recycled %u frees %u",
                usage.hashStockIssued, arena.stock_cap, arena.overflow_issued, arena.overflow_slabs,
                arena.overflow_failed, usage.hashOverStock, arena.live, arena.live_peak,
                arena.free_count, arena.free_peak, arena.recycled_pops, arena.frees);
    } else {
        dsf_log("resources: hash-arena expansion inactive (stock %u/%u)", usage.hashStockIssued, kHashNodes);
    }
    dsf_log("resources: samples without free nodes uid %u hash %u", usage.uidFull, usage.hashFull);
    dsf_log("resources: sampled peaks traffic %u retiring %u retained %u operations %u (50 each, %u samples) "
            "keys vehicle %u max %u (256 each, %u samples)", usage.traffic, usage.retiring, usage.retained,
            usage.operations, usage.spoolSamples, usage.vehicleKeys, usage.maxKeys, usage.keySamples);
}

#ifdef DSF_OFFLINE_TEST
int resource_usage_selftest()
{
    Usage u = {};
    ResourceArenaStats vanilla = {};
    uint8_t spool[0xDAC] = {};
    uint8_t submodelMgr[0x40] = {};
    static uint8_t manager[0xC + 14 * 0xC18];
    u.sample(0, 0, 0, 0, 0, vanilla, nullptr, nullptr);
    *(uint32_t*)(submodelMgr + 0x34) = 123;
    *(uint32_t*)(submodelMgr + 0x38) = 7564;
    u.sample(85000, UINT32_MAX, kHashBegin + 24, 0, 16384, vanilla, submodelMgr, spool);
    int fails = u.hashIssued != 1 || u.hashStockIssued != 1 || u.invalidCursor || u.spoolSamples != 1 || u.keySamples;
    fails += u.submodelLive != 7564 || u.submodelFree != 123 || u.submodelOverStock != 0;
    *(uint8_t**)(spool + 0xDA8) = manager;
    *(uint32_t*)(spool + 0xD4) = 18;
    *(uint32_t*)(spool + 0x340) = 7;
    *(uint32_t*)(spool + 0x5AC) = 41;
    *(uint32_t*)(spool + 0x9A8) = 50;
    *(uint32_t*)(manager + 0x14) = 59;
    *(uint32_t*)(manager + 0x14 + 13 * 0xC18) = 256;
    *(uint32_t*)(submodelMgr + 0x38) = 15145;
    u.sample(1, 0, kHashEnd, kHashBegin, 2, vanilla, submodelMgr, spool);
    fails += u.hashFull != 0 || u.submodelLive != 15145 || u.submodelOverStock != 1;
    u.sample(0, 0, kHashEnd, 0, 0, vanilla, nullptr, nullptr);
    u.sample(0, 0, kHashBegin + 1, 0, 0, vanilla, nullptr, nullptr);
    u.sample(0, 0, kHashEnd + 24, 0, 0, vanilla, nullptr, nullptr);
    fails += u.hashFull != 1 || u.uidFull != 1;
    fails += u.ids != 85000 || u.hashIssued != 45000 || u.deferred != 16384 || u.invalidCursor != 2;
    fails += u.traffic != 18 || u.retiring != 7 || u.retained != 41 || u.operations != 50;
    fails += u.vehicleKeys != 59 || u.maxKeys != 256 || u.spoolSamples != 2 || u.keySamples != 1;

    // Active overflow-slab arena: cursor parked at stock_cap with no free list is NOT full;
    // overflow nodes add to hashIssued and capacity, and only allocation failures bump hashFull.
    Usage ov = {};
    ResourceArenaStats expanded = {};
    expanded.active = true;
    expanded.stock_cap = 45000;
    expanded.slab_nodes = 4096;
    ov.sample(0, 0, kHashEnd, 0, 0, expanded, nullptr, nullptr);
    fails += ov.hashFull != 0 || ov.hashOverStock != 0 || ov.invalidCursor != 0 || ov.hashIssued != 45000;
    expanded.overflow_issued = 5000;
    expanded.overflow_slabs = 2;
    ov.sample(0, 0, kHashEnd, 0, 0, expanded, nullptr, nullptr);
    fails += ov.hashFull != 0 || ov.hashOverStock != 1 || ov.hashIssued != 50000 || ov.hashCapacity != 45000 + 8192;
    expanded.overflow_failed = 1;
    ov.sample(0, 0, kHashEnd, 0, 0, expanded, nullptr, nullptr);
    fails += ov.hashFull != 1;
    printf("resource usage selftest: %d failures\n", fails);
    return fails;
}
#endif
