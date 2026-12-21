// Draw queue & submodel hash table guards.
// See research/spool-limits.md ("Draw queue: 16384 entries per frame" and
// "Submodel pending hash table: 15,000 nodes").
//
// 1. Draw queue (Driver.exe 1.04, confirmed-static): RenderQueueHolder_Construct
// (0x00BB6580) allocates one manager with two embedded draw queues of 0x4000
// entries (RenderQueueManager_Construct, 0x00BB5960), used in turn, one per
// frame. A queue is {u32 count, u32 capacity = 0x4000, block, entries}, 0x20
// bytes per entry. FUN_00BB5710 appends one entry: it bumps the count with a
// compare-exchange and copies the entry, with no bound.
//
// Its callers into the frame's queue:
//   FUN_00BB5B70 skips the draw when count == capacity;
//   FUN_00BB5A50 (ShiftDrawMetadata_Enqueue 0x006BA880, FUN_00BB42E0) traps:
//     00BB5A92  3B 48 04           CMP ECX,[EAX+4]
//     00BB5A95  0F 84 BF 00 00 00  JZ 0x00BB5B5A   ; INT3
//   ShiftRenderCache_FinalizeEntry (0x00BB6DA0) replays a cached draw list into
//     the active queue ([0x019B6434]+4) at 0x00BB7301 with no check at all.
// Once the replay has pushed the count past 16384, the equality checks never
// fire again and every append writes past the array: entry 16384 lands on the
// other queue's header (it follows the entries), so a later frame finds a queue
// whose count equals its capacity (the trap: breakpoint exception 0x80000003 at
// offset 0x007B5B5A) or whose entries pointer is 0 (access violation at
// 0x00BB5737). The equality checks also race: two threads that both see 16383
// push 16384 and 16385. (The cache's own queues, the call at 0x00BB6FC3, take a
// size class at least as big as the list, 0x00FD2824.)
//
// A vanilla frame stays well under 16384. dsf_enhanced's worldlod world archive
// and full-detail traffic out to the cull distance brought the user's frames past
// it (2026-10-28: both crashes, the first on a car spawn out of a garage).
//
// 2. Submodel pending hash table (issue #542, Driver.exe 1.04, confirmed-static):
// GraphicsManager_Construct (0x00BADCD7) allocates 0x66928 bytes (FUN_00BBB7D0)
// and stores it in [0x019BBA74]. Offset +0x30 embeds a chained hash table of
// submodels awaiting their VXCK/IXCK buffers (size 0x668E8):
//   +0x00  head (LIFO free-list head when free_count > 0, else bump cursor; init = +0x10)
//   +0x04  free_count
//   +0x08  live_count
//   +0x10  nodes[15000] (24 bytes each, 0x3A98 * 0x18 = 0x57E40, ending at +0x57E50)
//   +0x57E50  buckets[0x3AA5] (15013 bucket heads; hash = (uid_hi ^ uid_lo) % 0x3AA5)
//   +0x668E4  global_head (linked via node +0x04)
//
// FUN_00BBBE40 (SubmodelHash_FindOrInsert) allocates new nodes via a single call
// to Pool24_Alloc (FUN_008CCAA0) at 0x00BBBE9B. FUN_008CCAA0 has no capacity
// check: once 15,000 submodels are pending simultaneously (e.g. worldlod's
// san_francisco.dngc GEGR with 21,988 SBMCs loaded before VXCK/IXCK), node 15,000
// lands on +0x57E50 and overwrites bucket head pointers with node fields until
// 0x00BBBE70 dereferences a UID dword as a node pointer (0xC0000005).
//
// Every reader, inserter and remover (0x00BBBE40, 0x00BBBCA0, 0x00BBBD50, and
// the inlined lookups at 0x00BBAF4A, 0x00BBB200, 0x00BBB398) follows node
// pointers only and never indexes the inline array. FUN_00BBBCA0 pushes any
// removed node back onto the same LIFO free list at [this+0].
//
// Replacing only the call at 0x00BBBE9B keeps the inline 15,000-node pool and
// free list unchanged, parks the bump cursor at +0x57E50 once full, and serves
// any further nodes from lazily allocated heap slabs (4096 nodes / 96 KiB each).
// Removed overflow nodes recycle through the game's own free list. If another
// plugin (e.g. DSF Enhanced's SubmodelTableExtraNodes) already patched 0x00BBBE9B,
// the original-bytes check stands down cleanly.
#include "patch.h"

#define WIN32_LEAN_AND_MEAN
#include <windows.h>

#include <string.h>

struct PushCall {
    uint32_t va;
    uint8_t bytes[5];  // call 0x00BB5710
};
static const PushCall kPushCalls[] = {
    {0x00BB5B4C, {0xE8, 0xBF, 0xFB, 0xFF, 0xFF}},  // FUN_00BB5A50
    {0x00BB5BB5, {0xE8, 0x56, 0xFB, 0xFF, 0xFF}},  // FUN_00BB5B70
    {0x00BB7301, {0xE8, 0x0A, 0xE4, 0xFF, 0xFF}},  // ShiftRenderCache_FinalizeEntry's replay
};
static const int kPushCallCount = sizeof kPushCalls / sizeof kPushCalls[0];
static const uint32_t kTrapJump = 0x00BB5A95;  // jz 0x00BB5B5A (int3)
static const uint8_t kTrapJumpBytes[6] = {0x0F, 0x84, 0xBF, 0x00, 0x00, 0x00};
static const uint8_t kNops[6] = {0x90, 0x90, 0x90, 0x90, 0x90, 0x90};

static const long kMarkFrom = 8192;  // high-water marks logged from here on
static const long kMarkStep = 1024;

static volatile long g_dropped = 0;   // draws dropped since the start
static volatile long g_mark = 0;      // highest mark logged
static volatile long g_last_log = 0;  // GetTickCount of the last drop line

struct DrawQueue {
    volatile long count;
    long capacity;
    void* block;
    uint32_t* entries;  // 8 dwords each
};

static void log_drop(long capacity)
{
    long n = InterlockedIncrement(&g_dropped);
    long last = g_last_log;
    long now = (long)GetTickCount();
    // the first drop, then at most one line every 10 s
    if (n != 1 && (DWORD)(now - last) < 10000) return;
    if (InterlockedCompareExchange(&g_last_log, now, last) != last) return;
    dsf_log("render: draw queue full (%ld entries): %ld draws dropped so far", capacity, n);
}

// FUN_00BB5710's job, bounded: thiscall (ECX = queue, one stack argument).
static void __fastcall bounded_push(DrawQueue* q, void*, const uint32_t* entry)
{
    long index;
    for (;;) {
        index = q->count;
        if (index >= q->capacity) {
            log_drop(q->capacity);
            return;
        }
        if (InterlockedCompareExchange(&q->count, index + 1, index) == index) break;
    }
    memcpy(q->entries + index * 8, entry, 0x20);
    if (index + 1 >= kMarkFrom) {
        long mark = (index + 1) / kMarkStep * kMarkStep;
        long seen = g_mark;
        if (mark > seen && InterlockedCompareExchange(&g_mark, mark, seen) == seen)
            dsf_log("render: a frame's draw queue reached %ld of %ld entries", mark, q->capacity);
    }
}

// ---- Submodel pending hash table overflow allocator (issue #542) ------------
static constexpr uint32_t kSubmodelAllocCall = 0x00BBBE9B;  // call 0x008CCAA0 inside 0x00BBBE40
static constexpr uint8_t kSubmodelAllocBytes[5] = {0xE8, 0x00, 0x0C, 0xD1, 0xFF};
static constexpr uint32_t kSubmodelStockNodes = 15000;      // (0x57E50 - 0x10) / 0x18
static constexpr uint32_t kSubmodelSlabNodes = 4096;        // 96 KiB per overflow slab

struct SubmodelNode {
    SubmodelNode* next;         // +0x00: bucket chain (or free-list chain when freed)
    SubmodelNode* global_next;  // +0x04: global singly-linked list
    uint32_t uid_lo;            // +0x08
    uint32_t uid_hi;            // +0x0C
    void* value;                // +0x10: SubmodelHandle*
    uint32_t pad;               // +0x14: unused (vanilla copied uninit stack dword here)
};
static_assert(sizeof(SubmodelNode) == 0x18, "SubmodelHash node must be 24 bytes");

struct SubmodelHash {
    SubmodelNode* head;                         // +0x00: free-list head or bump cursor
    uint32_t free_count;                        // +0x04
    uint32_t live_count;                        // +0x08
    uint32_t pad;                               // +0x0C
    SubmodelNode nodes[kSubmodelStockNodes];    // +0x10 .. +0x57E4F
    SubmodelNode* buckets[0x3AA5];              // +0x57E50 .. +0x668E3
    SubmodelNode* global_head;                  // +0x668E4
};
static_assert(offsetof(SubmodelHash, nodes) == 0x10, "nodes offset");
static_assert(offsetof(SubmodelHash, buckets) == 0x57E50, "buckets offset");
static_assert(offsetof(SubmodelHash, global_head) == 0x668E4, "global_head offset");

static SRWLOCK g_submodel_lock = SRWLOCK_INIT;
static SubmodelNode* g_submodel_slab = nullptr;
static uint32_t g_submodel_slab_used = kSubmodelSlabNodes;
static uint32_t g_submodel_slabs = 0;
static uint32_t g_submodel_overflow_allocs = 0;

static SubmodelNode* alloc_submodel_overflow(uint32_t next_live)
{
    AcquireSRWLockExclusive(&g_submodel_lock);
    if (g_submodel_slab_used >= kSubmodelSlabNodes) {
        void* mem = VirtualAlloc(nullptr, sizeof(SubmodelNode) * kSubmodelSlabNodes,
                                 MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE);
        if (!mem) {
            ReleaseSRWLockExclusive(&g_submodel_lock);
            dsf_log("render: submodel table overflow slab alloc failed (live %u, slabs %u)",
                    next_live, g_submodel_slabs);
            return nullptr;
        }
        g_submodel_slab = (SubmodelNode*)mem;
        g_submodel_slab_used = 0;
        g_submodel_slabs++;
        dsf_log("render: submodel table exceeded %u stock nodes (live %u); allocated overflow slab #%u (%u extra nodes)",
                kSubmodelStockNodes, next_live, g_submodel_slabs, g_submodel_slabs * kSubmodelSlabNodes);
    }
    SubmodelNode* node = g_submodel_slab + g_submodel_slab_used++;
    g_submodel_overflow_allocs++;
    ReleaseSRWLockExclusive(&g_submodel_lock);
    return node;
}

// Replaces CALL 0x008CCAA0 at 0x00BBBE9B (__thiscall: ECX = SubmodelHash*, arg0 = payload16).
static SubmodelNode* __fastcall submodel_node_alloc(SubmodelHash* self, void*, const uint32_t* payload)
{
    SubmodelNode* node = nullptr;
    SubmodelNode* begin = self->nodes;
    SubmodelNode* end = self->nodes + kSubmodelStockNodes;
    if (self->free_count != 0) {
        node = self->head;
        self->head = node->next;
        self->free_count--;
    } else if (self->head >= begin && self->head < end) {
        node = self->head;
        self->head = node + 1;
    } else {
        // Inline pool exhausted (cursor parked at +0x57E50): allocate from overflow slab
        // without advancing self->head into self->buckets.
        node = alloc_submodel_overflow(self->live_count + 1);
        if (!node) return nullptr;
    }
    node->uid_lo = payload[0];
    node->uid_hi = payload[1];
    node->value = (void*)(uintptr_t)payload[2];
    node->pad = 0;
    self->live_count++;
    return node;
}

#ifdef DSF_OFFLINE_TEST
// The offline test calls the push and submodel table through the patched sites.
long mod_render_dropped() { return g_dropped; }
uint32_t mod_render_submodel_overflow_allocs() { return g_submodel_overflow_allocs; }
uint32_t mod_render_submodel_slabs() { return g_submodel_slabs; }
#endif

static void init_draw_queue()
{
    if (!cfg_bool("render", "drop_full", true)) {
        dsf_log("render: draw queue full stays fatal ([render] drop_full=0)");
        return;
    }
    // DSF Enhanced bounds FUN_00BB5710 itself and enlarges the queues (its [Limits]
    // DrawQueueEntries, dsf-enhanced PR #12). Its DllMain creates this event once that
    // guard is in; when it loaded first, it alone handles the queue. When this plugin
    // loads first, DSF Enhanced finds these call sites patched and still enlarges the
    // queues: bounded_push reads the capacity from the queue header, so it follows.
    char marker[64];
    wsprintfA(marker, "Local\\DSFEnhanced.DrawQueue.%lu", GetCurrentProcessId());
    if (HANDLE h = OpenEventA(SYNCHRONIZE, FALSE, marker)) {
        CloseHandle(h);
        dsf_log("render: DSF Enhanced's draw queue guard is active (%s); drop_full stands down", marker);
        return;
    }
    // All or nothing: check every site before changing any.
    Hook push_hooks[kPushCallCount] = {};
    for (int i = 0; i < kPushCallCount; i++) {
        push_hooks[i].va = kPushCalls[i].va;
        push_hooks[i].target = (void*)&bounded_push;
        push_hooks[i].len = 5;
        memcpy(push_hooks[i].old, kPushCalls[i].bytes, 5);
        push_hooks[i].call = true;
    }
    Edit trap_edit = {kTrapJump, 6, {}, {}};
    memcpy(trap_edit.old, kTrapJumpBytes, 6);
    memcpy(trap_edit.neu, kNops, 6);
    if (!edits_match("render: draw queue", &trap_edit, 1) ||
        !hooks_match("render: draw queue", push_hooks, kPushCallCount)) {
        dsf_log("render: draw queue sites differ from Driver.exe 1.04, nothing patched");
        return;
    }
    // The trap goes last: with it still in place a full queue stays fatal, as in vanilla.
    if (!apply_hooks("render: draw queue", push_hooks, kPushCallCount)) {
        dsf_log("render: a write failed, draw queue left vanilla");
        return;
    }
    if (!apply_edits("render: draw queue", &trap_edit, 1)) {
        undo_hooks(push_hooks, kPushCallCount);
        dsf_log("render: a write failed, draw queue left vanilla");
        return;
    }
    dsf_log("render: a full draw queue drops draws (calls at %08X, %08X, %08X; trap at %08X off)",
            kPushCalls[0].va, kPushCalls[1].va, kPushCalls[2].va, kTrapJump);
}

static void init_submodel_table()
{
    if (!cfg_bool("render", "submodel_table", true)) {
        dsf_log("render: submodel table stays at %u stock nodes ([render] submodel_table=0)",
                kSubmodelStockNodes);
        return;
    }
    if (!bytes_equal(kSubmodelAllocCall, kSubmodelAllocBytes, sizeof kSubmodelAllocBytes)) {
        dsf_log("render: submodel table alloc site %08X already patched (e.g. DSF Enhanced); standing down",
                kSubmodelAllocCall);
        return;
    }
    if (!patch_call(kSubmodelAllocCall, (void*)&submodel_node_alloc, kSubmodelAllocBytes)) {
        dsf_log("render: failed to patch submodel table alloc site %08X", kSubmodelAllocCall);
        return;
    }
    dsf_log("render: submodel table (%u stock nodes) overflow slabs active at %08X",
            kSubmodelStockNodes, kSubmodelAllocCall);
}

void mod_render_init()
{
    init_draw_queue();
    init_submodel_table();
}
