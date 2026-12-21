// Draw queue, submodel hash table & resource hash arena guards.
// See research/spool-limits.md ("Draw queue: 16384 entries per frame",
// "Pending-submodel hash table: 15,000 inline nodes", and "Resource hash arena").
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
//
// 3. Global resource hash arena (issue #678, Driver.exe 1.04, confirmed-static):
// ResourceManager singleton at 0x01732BF0 embeds a chained hash table at +0x00000:
//   +0x000000 .. +0x01FFFF  buckets[0x8000] (32,768 bucket heads; hash = ((u ^ (u >> 16)) & 0x7FFF))
//   +0x020000 .. +0x127ABF  nodes[45000] (24 bytes each, 0xAFC8 * 0x18 = 0x107AC0)
//   +0x127AC0               free_head (LIFO free list linked via node->next at +0x08; init = nullptr)
//   +0x127AC4               bump_cursor (init = +0x20000; bumped by +0x18 with NO end check)
//   +0x127AC8 .. +0x137AC7  deferred_ptrs[16384] (immediately follows bump_cursor!)
//
// All 134 references to 0x01732BF0 in Driver.exe invoke one of 14 ResourceManager
// methods; ResourceHash_Construct (0x00BAEE50) runs once at CRT init (0x00DC3F55 ->
// 0x00BAE930), ResourceHashPool_Acquire (0x00BAED90) is called only from 0x00BAEA4B,
// ResourceHashPool_Remove (0x00BAEEA0) only from 0x00BAED7B, and every lookup
// (0x00BAEE00 plus the inlined bucket walk at 0x00BAE7EF) follows node->next pointers
// only with zero pointer-range or array-index assumptions. Atexit (0x00DC7F30) is ret.
//
// When free_head is null and bump_cursor reaches +0x127AC0 (node #45,001), vanilla
// writes uid_lo over free_head (+0x127AC0), uid_hi over bump_cursor (+0x127AC4), and
// bucket/value fields over deferred_ptrs[0..3] (+0x127AC8..+0x127AD7); the next
// Acquire dereferences uid_lo as a free-list node pointer and faults.
//
// Patching the 30-byte free-list/bump block at 0x00BAEDB2..0x00BAEDCF (which spans
// 0x00BAEDB6, DSF Enhanced's ResourceArenaExtraNodes site) and the 15-byte free-list
// push at 0x00BAEEF5..0x00BAEF03 parks bump_cursor at +0x127AC0 (or stock_cap),
// serves further nodes from lazy 4,096-node (96 KiB) VirtualAlloc slabs that recycle
// through free_head, tracks live/free/recycled counts for [archive] read_log=1, and
// stands down cleanly in both load orders when DSF Enhanced is present.
#include "patch.h"
#include "shared.h"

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

// ---- Global resource hash arena overflow allocator (issue #678) -------------
static constexpr uint32_t kResAcquireCall = 0x00BAEA4B;   // call 0x00BAED90 inside 0x00BAEA10
static constexpr uint8_t kResAcquireCallBytes[5] = {0xE8, 0x40, 0x03, 0x00, 0x00};
static constexpr uint32_t kResAcquireEntry = 0x00BAED90;  // ResourceHashPool_Acquire prologue
static constexpr uint8_t kResAcquireEntryBytes[6] = {0x53, 0x56, 0x8B, 0x74, 0x24, 0x10};
// 0x00BAEDB2..0x00BAEDCF (30 bytes): test eax,eax; jne +11; bump cursor; jmp +9; pop free_head.
// Spans 0x00BAEDB6 (DSF Enhanced's ResourceArenaExtraNodes site) so either plugin detects the other.
static constexpr uint32_t kResAcquireAlloc = 0x00BAEDB2;
static constexpr uint8_t kResAcquireAllocBytes[30] = {
    0x85, 0xC0,                               // 00BAEDB2 test eax, eax
    0x75, 0x11,                               // 00BAEDB4 jne 0x00BAEDC7
    0x8B, 0x81, 0xC4, 0x7A, 0x12, 0x00,       // 00BAEDB6 mov eax, [ecx+0x127AC4]
    0x8D, 0x58, 0x18,                         // 00BAEDBC lea ebx, [eax+0x18]
    0x89, 0x99, 0xC4, 0x7A, 0x12, 0x00,       // 00BAEDBF mov [ecx+0x127AC4], ebx
    0xEB, 0x09,                               // 00BAEDC5 jmp 0x00BAEDD0
    0x8B, 0x58, 0x08,                         // 00BAEDC7 mov ebx, [eax+8]
    0x89, 0x99, 0xC0, 0x7A, 0x12, 0x00,       // 00BAEDCA mov [ecx+0x127AC0], ebx
};
// 0x00BAEEF5..0x00BAEF03 (15 bytes): push removed node onto free_head inside 0x00BAEEA0.
static constexpr uint32_t kResRemoveFree = 0x00BAEEF5;
static constexpr uint8_t kResRemoveFreeBytes[15] = {
    0x8B, 0x91, 0xC0, 0x7A, 0x12, 0x00,       // 00BAEEF5 mov edx, [ecx+0x127AC0]
    0x89, 0x50, 0x08,                         // 00BAEEFB mov [eax+8], edx
    0x89, 0x81, 0xC0, 0x7A, 0x12, 0x00,       // 00BAEEFE mov [ecx+0x127AC0], eax
};
static constexpr uint32_t kResourceStockNodes = 45000;  // (0x127AC0 - 0x20000) / 0x18
static constexpr uint32_t kResourceSlabNodes = 4096;    // 96 KiB per overflow slab

struct ResourceHashNode {
    uint32_t uid_lo;          // +0x00
    uint32_t uid_hi;          // +0x04
    ResourceHashNode* next;   // +0x08: bucket chain next (or free-list next when freed)
    void* handle_slot;        // +0x0C
    uint32_t resource_type;   // +0x10
    void* ref_list_head;      // +0x14
};
static_assert(sizeof(ResourceHashNode) == 0x18, "ResourceHash node must be 24 bytes");

struct ResourceHash {
    ResourceHashNode* buckets[0x8000];           // +0x00000 .. +0x1FFFF
    ResourceHashNode nodes[kResourceStockNodes]; // +0x20000 .. +0x127ABF
    ResourceHashNode* free_head;                 // +0x127AC0
    ResourceHashNode* bump_cursor;               // +0x127AC4
};
static_assert(offsetof(ResourceHash, nodes) == 0x20000, "nodes offset");
static_assert(offsetof(ResourceHash, free_head) == 0x127AC0, "free_head offset");
static_assert(offsetof(ResourceHash, bump_cursor) == 0x127AC4, "bump_cursor offset");

static bool g_res_arena_active = false;
static uint32_t g_res_stock_cap = kResourceStockNodes;
static SRWLOCK g_res_lock = SRWLOCK_INIT;
static ResourceHashNode* g_res_slab = nullptr;
static uint32_t g_res_slab_used = kResourceSlabNodes;
static uint32_t g_res_slabs = 0;
static uint32_t g_res_overflow_issued = 0;
static uint32_t g_res_overflow_failed = 0;
static uint32_t g_res_live_count = 0;
static uint32_t g_res_live_peak = 0;
static uint32_t g_res_free_count = 0;
static uint32_t g_res_free_peak = 0;
static uint32_t g_res_recycled_pops = 0;
static uint32_t g_res_frees = 0;

static ResourceHashNode* alloc_resource_overflow(uint32_t next_live)
{
    AcquireSRWLockExclusive(&g_res_lock);
    if (g_res_slab_used >= kResourceSlabNodes) {
        void* mem = VirtualAlloc(nullptr, sizeof(ResourceHashNode) * kResourceSlabNodes,
                                 MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE);
        if (!mem) {
            g_res_overflow_failed++;
            ReleaseSRWLockExclusive(&g_res_lock);
            dsf_log("render: resource hash arena overflow slab alloc failed (live %u, slabs %u)",
                    next_live, g_res_slabs);
            return nullptr;
        }
        g_res_slab = (ResourceHashNode*)mem;
        g_res_slab_used = 0;
        g_res_slabs++;
        dsf_log("render: resource hash arena exceeded %u stock nodes (live %u); allocated overflow slab #%u (%u extra nodes)",
                g_res_stock_cap, next_live, g_res_slabs, g_res_slabs * kResourceSlabNodes);
    }
    ResourceHashNode* node = g_res_slab + g_res_slab_used++;
    g_res_overflow_issued++;
    ReleaseSRWLockExclusive(&g_res_lock);
    return node;
}

// Called from patched 0x00BAEDB2 (__fastcall: ECX = ResourceHash*, returns EAX = node).
static ResourceHashNode* __fastcall resource_node_alloc(ResourceHash* self)
{
    ResourceHashNode* node = self->free_head;
    if (node) {
        self->free_head = node->next;
        g_res_recycled_pops++;
        if (g_res_free_count > 0) g_res_free_count--;
    } else {
        ResourceHashNode* begin = self->nodes;
        ResourceHashNode* end = self->nodes + g_res_stock_cap;
        ResourceHashNode* cur = self->bump_cursor;
        if (cur >= begin && cur < end) {
            node = cur;
            self->bump_cursor = cur + 1;
        } else {
            // Stock arena exhausted (cursor parked at nodes + g_res_stock_cap):
            // serve from overflow slabs without advancing bump_cursor into free_head/deferred_ptrs.
            node = alloc_resource_overflow(g_res_live_count + 1);
            if (!node) return nullptr;
        }
    }
    g_res_live_count++;
    if (g_res_live_count > g_res_live_peak) g_res_live_peak = g_res_live_count;
    return node;
}

// Called from patched 0x00BAEEF5 (__fastcall: ECX = ResourceHash*, EDX = node, returns EAX = node).
static ResourceHashNode* __fastcall resource_node_free(ResourceHash* self, ResourceHashNode* node)
{
    node->next = self->free_head;
    self->free_head = node;
    g_res_frees++;
    g_res_free_count++;
    if (g_res_free_count > g_res_free_peak) g_res_free_peak = g_res_free_count;
    if (g_res_live_count > 0) g_res_live_count--;
    return node;
}

ResourceArenaStats render_resource_arena_stats()
{
    ResourceArenaStats s = {};
    s.active = g_res_arena_active;
    s.stock_cap = g_res_stock_cap;
    s.overflow_issued = g_res_overflow_issued;
    s.overflow_slabs = g_res_slabs;
    s.slab_nodes = kResourceSlabNodes;
    s.overflow_failed = g_res_overflow_failed;
    s.live = g_res_live_count;
    s.live_peak = g_res_live_peak;
    s.free_count = g_res_free_count;
    s.free_peak = g_res_free_peak;
    s.recycled_pops = g_res_recycled_pops;
    s.frees = g_res_frees;
    return s;
}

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

static void init_resource_arena()
{
    if (!cfg_bool("render", "resource_arena", true)) {
        dsf_log("render: resource hash arena stays at %u stock nodes ([render] resource_arena=0)",
                kResourceStockNodes);
        return;
    }
    int stock_cfg = cfg_int("render", "resource_arena_stock_nodes", (int)kResourceStockNodes);
    if (stock_cfg < 1) stock_cfg = 1;
    if (stock_cfg > (int)kResourceStockNodes) stock_cfg = (int)kResourceStockNodes;
    g_res_stock_cap = (uint32_t)stock_cfg;

    // Preflight all sites before writing any. 0x00BAEDB2..0x00BAEDCF includes 0x00BAEDB6,
    // which DSF Enhanced's ResourceArenaExtraNodes patches; stand down cleanly if modified.
    if (!bytes_equal(kResAcquireCall, kResAcquireCallBytes, sizeof kResAcquireCallBytes) ||
        !bytes_equal(kResAcquireEntry, kResAcquireEntryBytes, sizeof kResAcquireEntryBytes) ||
        !bytes_equal(kResAcquireAlloc, kResAcquireAllocBytes, sizeof kResAcquireAllocBytes) ||
        !bytes_equal(kResRemoveFree, kResRemoveFreeBytes, sizeof kResRemoveFreeBytes)) {
        dsf_log("render: resource hash arena sites already patched (e.g. DSF Enhanced); standing down");
        return;
    }

    // 0x00BAEDB2 (30B): push ecx; push edx; call resource_node_alloc; pop edx; pop ecx; jmp +0x13 (-> 0x00BAEDD0); nop*19
    uint8_t alloc_patch[sizeof kResAcquireAllocBytes];
    memset(alloc_patch, 0x90, sizeof alloc_patch);
    alloc_patch[0] = 0x51;  // push ecx
    alloc_patch[1] = 0x52;  // push edx
    call_bytes(alloc_patch + 2, kResAcquireAlloc + 2, (uint32_t)(uintptr_t)&resource_node_alloc);
    alloc_patch[7] = 0x5A;  // pop edx
    alloc_patch[8] = 0x59;  // pop ecx
    alloc_patch[9] = 0xEB;  // jmp rel8 -> 0x00BAEDD0 (0x00BAEDBD + 0x13 = 0x00BAEDD0)
    alloc_patch[10] = 0x13;

    // 0x00BAEEF5 (15B): mov edx, eax; call resource_node_free; nop*8 (-> 0x00BAEF04)
    uint8_t free_patch[sizeof kResRemoveFreeBytes];
    memset(free_patch, 0x90, sizeof free_patch);
    free_patch[0] = 0x89;  // mov edx, eax
    free_patch[1] = 0xC2;
    call_bytes(free_patch + 2, kResRemoveFree + 2, (uint32_t)(uintptr_t)&resource_node_free);

    if (!patch_bytes(kResAcquireAlloc, alloc_patch, sizeof alloc_patch, kResAcquireAllocBytes)) {
        dsf_log("render: failed to patch resource hash arena alloc site %08X", kResAcquireAlloc);
        return;
    }
    if (!patch_bytes(kResRemoveFree, free_patch, sizeof free_patch, kResRemoveFreeBytes)) {
        patch_bytes(kResAcquireAlloc, kResAcquireAllocBytes, sizeof kResAcquireAllocBytes);
        dsf_log("render: failed to patch resource hash arena free site %08X; rolled back", kResRemoveFree);
        return;
    }
    g_res_arena_active = true;
    if (g_res_stock_cap != kResourceStockNodes) {
        dsf_log("render: resource hash arena (%u/%u stock nodes, test cap) overflow slabs active at %08X, %08X",
                g_res_stock_cap, kResourceStockNodes, kResAcquireAlloc, kResRemoveFree);
    } else {
        dsf_log("render: resource hash arena (%u stock nodes) overflow slabs active at %08X, %08X",
                kResourceStockNodes, kResAcquireAlloc, kResRemoveFree);
    }
}

void mod_render_init()
{
    init_draw_queue();
    init_submodel_table();
    init_resource_arena();
}
