// Full chapter traffic pools, streamed through the native model-reference API.
// Evidence and source layouts: research/runtime-traffic-pools.md.
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <float.h>
#include <initializer_list>
#include "game_addrs.h"
#include "patch.h"
#include "shared.h"
uint32_t slots_expected();  // mod_archive.cpp: the kind-0 vehicle slots the game has (or will have)

namespace {
// Package base IDs index these tables; 59 AI sets, five frequencies, byte range indices.
constexpr uint32_t kModels = kModelCount, kMaxRows = 59 * 5 * 256;
const char kFeatureMarker[] = "DSFCARS-TRAFFIC-POOLS: 2";
// 005A6D20: +5B0..+998 stores 50 twenty-byte nontraffic nodes.
constexpr uint32_t kNodes = (0x998 - 0x5B0) / 20;
// slots: the vehicle slots the manager planned the caps for. reserve: the slots the cap rule
// leaves to the set's native list, the mission pot, the player and the interesting vehicles
// (runtime_traffic.py live_reserve), so live_cap() can apply the rule to the slots the game got.
struct Header { char magic[8]; uint32_t rows, pairs, packages, slots; };
struct Row { uint32_t hash, frequency, start, count, signature, first, size, live_cap, reserve; float total; };
struct Pair { uint32_t id; float weight; uint32_t package; };
struct Range { uint32_t start, count; float total; };
static_assert(sizeof(Header) == 24 && sizeof(Row) == 40 && sizeof(Pair) == 12, "pool file layout");
void* g_file;
Header* g_header;
Row* g_rows;
Pair* g_pairs;
uint8_t g_packages[kModels], g_valid[kModels], g_seen[kModels];
uint32_t g_unique;
uint8_t g_pending[kModels], g_retiring[kModels];
volatile uint8_t g_spec_failed[kModels];  // our lease's model loaded with no spec (spec_register)
uint32_t g_traffic_refs[kModels];  // live Request/Release refs on models currently in traffic list +330
uint8_t* g_guard_owner;
int g_selected = -1;
bool g_rotate_selected;
uint8_t* g_owner;
DWORD g_thread;
#ifdef DSF_OFFLINE_TEST
bool g_force_skip; // native offline fixture only
uint32_t g_fixture_slots;   // native offline fixture only: the slots live_cap() sees
#endif
bool g_weight_warning;
bool g_validation_logged;
uint32_t g_logged_slots;    // the slot count live_cap() last logged
using Pick = int(__thiscall*)(const Range*, uint32_t);
using Request = bool(__thiscall*)(void*, uint32_t);
using Release = void(__thiscall*)(void*, uint32_t);
using RefCount = uint32_t(__thiscall*)(void*, uint32_t);
using Set = void(__thiscall*)(void*, uint32_t, uint32_t);
using Ctor = void*(__thiscall*)(void*);
using Clear = void(__thiscall*)(void*);
using Capture = void(__thiscall*)(void*, uint32_t*);
using EraseNode = void*(__thiscall*)(void*, void*, void*);
using InsertNode = void(__thiscall*)(void*, const uint32_t*);
using SpoolLoaded = bool(__thiscall*)(void*, uint32_t, uint32_t);
using SpoolTag = uint32_t(__thiscall*)(void*, uint32_t, uint32_t);
using RequestTraffic = void(__thiscall*)(void*, const uint32_t*, int);
Ctor g_ctor;
Clear g_clear, g_restore;
Set g_set;
Request g_request_orig;
Release g_release_orig;

uint8_t* engine() { return *(uint8_t**)dsf_addr::kEngine; }
uint8_t* spooler() { uint8_t* e = engine(); return e ? *(uint8_t**)(e + 0x214) : nullptr; }
// The spooler's state and its one active queue operation (research/runtime-traffic-pools.md,
// "Spooler state and active operation", confirmed-static): +DAC 2 = loading +D9C (005A7B33),
// 3 = unloading +D9C (005A7AFD), 5 = reset, no requests or releases (005A6DED, 005A7480;
// 005A7860 and 005A78D0 return at once). +D9C is the active operation's model ID and +DA4 its
// reference count, both copied from the queue head by 005A7A50 (005A7A69, 005A7A7E).
constexpr uint32_t kSpoolState = 0xDAC, kActiveId = 0xD9C, kReplayListener = 0xE68;
constexpr uint32_t kStateLoading = 2, kStateUnloading = 3, kStateReset = 5;

uint32_t fnv(const void* data, size_t size, uint32_t hash = 2166136261u)
{
    const uint8_t* p = (const uint8_t*)data;
    while (size--) hash = (hash ^ *p++) * 16777619u;
    return hash;
}

// 005A78A7 / 005A7913 notify [spooler + 0xE68] (ReplayTrafficSpoolerClient,
// 00754D10 / 00754D80), recording Request/Release into the replay stream during
// Mode_Recording. Because capture_refs (0074B8B6) excludes our transient
// prefetch lease from seek points, recording our lease Request/Release in the
// event stream desynchronizes playback across seek points (a lease transfer
// Release right after 008D1475's Request cancels the load before
// VehicleClient::CreateVehicle 00755194 runs). Null +0xE68 around our own
// transient lease calls so replay sees only real vehicle/mission owners.
bool quiet_request(uint8_t* s, uint32_t id)
{
    void* listener = *(void**)(s + kReplayListener);
    *(void**)(s + kReplayListener) = nullptr;
    bool ok = ((Request)0x005A7860)(s, id);
    *(void**)(s + kReplayListener) = listener;
    return ok;
}

void quiet_release(uint8_t* s, uint32_t id)
{
    void* listener = *(void**)(s + kReplayListener);
    *(void**)(s + kReplayListener) = nullptr;
    ((Release)0x005A78D0)(s, id);
    *(void**)(s + kReplayListener) = listener;
}

void forget(const char* reason, bool release)
{
    uint8_t* owner = g_owner;
    g_owner = nullptr; g_selected = -1; g_rotate_selected = false;
    // Retiring flags stay: they track served models' native owners (vehicles
    // that release through 008D4F8A -> 005A78D0), which none of these
    // transitions cancels. decide() clears a flag only when the model has left
    // the resident lists (005A6EA0's tests), as after a native reset.
    for (uint32_t id = 0; id < kModels; ++id) if (g_pending[id]) {
        g_pending[id] = 0;
        g_spec_failed[id] = 0;
        if (release && owner && owner == spooler() && *(uint32_t*)(owner + kSpoolState) != kStateReset) {
            // 005A6B00 prefers a resident node, even a zero-ref unloading one,
            // over its queued reload. Release exactly our known ownership.
            // 005A7100 skips the currently unloading ID (005A7123..005A7133); its
            // queued-load release helper 005A66E0 cancels that reload explicitly.
            if (*(uint32_t*)(owner + kSpoolState) == kStateUnloading && *(uint32_t*)(owner + kActiveId) == id)
                ((Request)0x005A66E0)(owner, id);
            quiet_release(owner, id);
            dsf_log("live-pool: cancel %u (%s)", id, reason);
        } else dsf_log("live-pool: drop %u (%s)", id, reason);
    }
}

// 0091689A..009168BB keeps the native RNG result extended until multiplication,
// then rounds once before subtracting float weights. State size is 0x48 bytes.
float draw(uint32_t seed, float total, bool second = false)
{
    uint32_t rng[18]; float x;
    __asm {
        push seed
        lea ecx, rng
        mov eax, 00866510h
        call eax
        lea ecx, rng
        mov eax, 00866320h
        call eax
        cmp second, 0
        je use_draw
        fstp st(0)
        lea ecx, rng
        mov eax, 00866320h
        call eax
    use_draw:
        fmul total
        fstp x
    }
    return x;
}

const Pair* sample(const Pair* choices, uint32_t size, float total, uint32_t seed,
                   const uint8_t* valid = nullptr, const uint8_t* ready = nullptr,
                   int added_group = -1, bool second = false)
{
    if (valid || ready || added_group != -1) {
        float filtered_total = 0;
        bool filtered = false;
        for (uint32_t i = 0; i < size; ++i)
            if ((!valid || valid[choices[i].id]) && (!ready || ready[choices[i].id]) &&
                (added_group == -1 || (choices[i].package != 0) == (added_group != 0))) filtered_total += choices[i].weight;
            else if (choices[i].weight > 0) filtered = true;
        if (filtered) total = filtered_total;
    }
    if (total <= 0) return nullptr;
    float x = draw(seed, total, second);
    for (uint32_t i = 0; i < size; ++i) {
        if ((valid && !valid[choices[i].id]) || (ready && !ready[choices[i].id])) continue;
        if (added_group != -1 && (choices[i].package != 0) != (added_group != 0)) continue;
        x -= choices[i].weight;
        if (x < 0) return choices + i;
    }
    return nullptr;
}

bool ready_models(uint8_t* s, uint8_t* ready, uint32_t& retained)
{
    memset(ready, 0, kModels);
    retained = 0;
    // Same positive tests/fields as 005A6EA0; traverse each list once rather
    // than scanning it for each of the 721 candidates.
    uint8_t* head = s + 0x330;
    uint8_t* p = *(uint8_t**)(head + 4);
    uint32_t count = 0;
    for (; p != head && count < kNodes; p = *(uint8_t**)(p + 4), ++count) {
        uint32_t id = *(uint16_t*)(p + 8);
        if (id < kModels) ready[id] = 1;
    }
    if (p != head) return false;
    head = s + 0x998; p = *(uint8_t**)(head + 4); count = 0;
    for (; p != head && count < kNodes; p = *(uint8_t**)(p + 4), ++count) {
        uint32_t id = *(uint32_t*)(p + 8);
        if (*(int*)(p + 16) > 0) {
            ++retained;  // 005A69E8 counts every positive node, including IDs outside our pool
            if (id < kModels) ready[id] = 1;
        }
    }
    return p == head;
}

// Both capture (0074B876) and restore (0074BA8C) call 005A69B0 with a
// 50-node scratch list. It appends positive nontraffic residents, queued
// loads and the active load *before* capture_refs removes our lease.
// Admission at 005A7096 instead subtracts queued unloads and checks slots.
bool lease_room(uint8_t* s, uint32_t retained)
{
    constexpr uint32_t replayNodes = (0x264 - 0xC) / 12;  // 005A69B5..005A69CC
    uint32_t operations = *(uint32_t*)(s + 0x9A8);
    if (operations >= kNodes) return false;
    retained += *(uint32_t*)(s + kSpoolState) == kStateLoading;
    if (retained + operations < replayNodes) return true;
    // Only op 0 enters the snapshot (005A6A50). Unloads still use queue space.
    uint8_t* head = s + 0xD94;
    uint8_t* p = *(uint8_t**)(head + 4);
    for (uint32_t i = 0; i < operations; ++i) {
        // 005A6D20 embeds 50 twenty-byte operations before the sentinel.
        uintptr_t offset = (uintptr_t)p - (uintptr_t)(s + 0x9AC);
        if (offset >= kNodes * 20 || offset % 20) return false;
        if (*(uint32_t*)(p + 0xC) == 0) ++retained;
        p = *(uint8_t**)(p + 4);
    }
    return p == head && retained < replayNodes;
}

// 005A6EA0's tests (above) say a model is listed: requested and owned. Vehicle
// construction 008D1380 needs more. It builds the vehicle from the spec that the
// spec manager [Engine+0x778] get(id) (vtable +0x14, 0086B9E0) returns, and it
// requests that spec's model ([[spec+0x4850]+0x14], 0088C8F0; 008D144A, 008D1475).
// A model's spec registers only once its UPVH has loaded (0086C0C0 -> vtable
// +0x48), and until then get() returns the first listed spec, the lowest resident
// ID (research/traffic.md, "Vehicle spec manager map"). A model loaded with the spec
// pool full gets none at all: registration 0086BAB0 skips when it is empty. Vanilla
// traffic waits for the entire set to load, and 35 slots stay under 45.
bool spec_ready(uint32_t id)
{
    using SpecGet = void**(__thiscall*)(void*, void**, uint32_t);
    uint8_t* e = engine();
    void* manager = e ? *(void**)(e + 0x778) : nullptr;
    if (!manager) return true;  // no manager: nothing to check against; native readiness stands
    void* spec = nullptr;
    ((SpecGet)dsf_addr::kSpecGet)(manager, &spec, id);
    if (!spec) return false;
    uint8_t* info = *(uint8_t**)((uint8_t*)spec + 0x4850);
    return info && *(uint32_t*)(info + 0x14) == id;
}

// Free vehicle specs. Registration 0086BAB0 takes each spec from the class-0xF8 pool of the
// allocator at [0144BCFC] (00888610 -> 00887A90; +0x38 storage, +0x3C one used flag per object,
// +0x48 count, 45 from 0088A4F2 or the raised slots in vehicle_maps.cpp). Its +0x4C only counts
// down (free 008879F0 never adds back), so count the clear flags (set at 00887AFD, cleared at
// 008879B2 via 00887A6C). -1: no allocator (the offline fixture), nothing known.
using dsf_addr::kSpecAllocator;
int spec_free()
{
    uint8_t* a = *(uint8_t**)kSpecAllocator;
    if (!a) return -1;
    const uint8_t* used = *(uint8_t**)(a + 0x3C);
    uint32_t count = *(uint32_t*)(a + 0x48);
    if (!used || count > kModels) return -1;
    int free = 0;
    for (uint32_t i = 0; i < count; ++i) free += !used[i];
    return free;
}

// Spec registration, vtable 00E395D0 slot +0x48 (00E39618 -> 0086BCF0): the UPVH payload's model
// ID is at +0x14 (0086BCFA). A model registers once, when it loads (0086C0C0), so a lease whose
// model comes out of registration without its spec never gets spawnable; decide() releases it.
using SpecRegister = void(__thiscall*)(void*, uint8_t*);
constexpr uint32_t kSpecRegisterSlot = 0x00E39618, kSpecRegister = 0x0086BCF0;
void __fastcall spec_register(void* manager, void*, uint8_t* payload)
{
    ((SpecRegister)kSpecRegister)(manager, payload);
    uint32_t id = payload ? *(uint32_t*)(payload + 0x14) : kModels;
    if (id < kModels && g_pending[id] && !spec_ready(id)) g_spec_failed[id] = 1;
}

// Release our leases whose models loaded without a spec, on the picker's thread.
void release_specless(uint8_t* s)
{
    for (uint32_t id = 0; id < kModels; ++id) if (g_spec_failed[id]) {
        g_spec_failed[id] = 0;
        if (!g_pending[id] || g_owner != s || *(uint32_t*)(s + kSpoolState) == kStateReset) continue;
        g_pending[id] = 0;
        if (*(uint32_t*)(s + kSpoolState) == kStateUnloading && *(uint32_t*)(s + kActiveId) == id)
            ((Request)0x005A66E0)(s, id);
        quiet_release(s, id);
        dsf_log("live-pool: release %u: it loaded with no spec (%d of the spec pool free)", id, spec_free());
    }
}

bool valid_model(uint32_t id, bool package)
{
    if (id >= kModels) return false;
    if (!g_valid[id]) {
        using Info = void*(__thiscall*)(void*, uint32_t);
        void* provider = *(void**)(engine() + 0x780);
        bool valid = provider && (!package || archive_package_loaded(id)) && ((Info)0x0086C5B0)(provider, id);
        g_valid[id] = valid ? 1 : 2;
    }
    return g_valid[id] == 1;
}

Row* find_row(const Range* range)
{
    if (!g_header) return nullptr;
    uint8_t* e = engine();
    if (!e) return nullptr;
    uint8_t* tm = *(uint8_t**)(e + 0x758);
    if (!tm || *(int*)(tm + 0x5CA9F0) != -1) return nullptr; // preserve model override
    uint32_t hash = *(uint32_t*)(tm + 0x5CA840), frequency = *(uint32_t*)(tm + 0x5CA844);
    for (uint32_t i = 0; i < g_header->rows; ++i) {
        Row& r = g_rows[i];
        if (r.hash == hash && r.frequency == frequency && r.start == range->start && r.count == range->count) {
            const uint8_t* native = *(uint8_t**)0x016DA940 + range->start * 8;
            uint32_t signature = fnv(native, range->count * 8, fnv(range, sizeof(Range)));
            if (signature != r.signature) {
                if (!g_weight_warning) dsf_log("live-pool: native row %u/%u hash %08X != %08X; traffic unchanged",
                        r.start,r.count,signature,r.signature);
                g_weight_warning=true; forget("traffic weights changed", true); return nullptr;
            }
            return &r;
        }
    }
    return nullptr;
}

// The row's streaming cap for the slots the game has. pools.bin's caps follow
// runtime_traffic.py live_cap() at the planned slots (header): max(0, min(slots - reserve,
// 50 - pot - 11, ports)). With fewer slots (the slot raise failed its preflight and stayed at
// 35, or the ini changed after the manager ran) min(live_cap, slots - reserve) is the same rule
// at those slots. Past them the spool refuses requests and the provider maps outgrow their
// inline nodes with no page storage (vehicle_maps.cpp is installed only with the raise).
// More slots than planned keep the planned cap.
uint32_t live_cap(const Row* row)
{
#ifdef DSF_OFFLINE_TEST
    uint32_t slots = g_fixture_slots ? g_fixture_slots : slots_expected();
#else
    uint32_t slots = slots_expected();
#endif
    if (slots != g_logged_slots) {
        g_logged_slots = slots;
        if (slots < g_header->slots)
            dsf_log("live-pool: pools.bin was planned for %u vehicle slots, the game has %u; streaming caps "
                    "follow %u slots", g_header->slots, slots, slots);
        else
            dsf_log("live-pool: %u vehicle slots (pools.bin planned for %u)", slots, g_header->slots);
    }
    if (slots >= g_header->slots) return row->live_cap;
    uint32_t room = slots > row->reserve ? slots - row->reserve : 0;
    return room < row->live_cap ? room : row->live_cap;
}

// A request is useful only if its model can get a spec: the free specs must exceed our leases
// still waiting for theirs (a model without one never spawns; spec_free()).
bool spec_room()
{
    int free = spec_free();
    if (free < 0) return true;
    int waiting = 0;
    for (uint32_t id = 0; id < kModels; ++id) waiting += g_pending[id] && !spec_ready(id);
    return free > waiting;
}

int __fastcall decide(const Range* range, void*, uint32_t seed)
{
    if (g_thread && GetCurrentThreadId() != g_thread) return ((Pick)0x00916870)(range, seed);
    g_selected = -1; g_rotate_selected = false;
#ifdef DSF_OFFLINE_TEST
    if (g_force_skip) return -1;
#endif
    Row* row = find_row(range);
    uint8_t* s = spooler();
    if (!row || !s || *(uint32_t*)(s + kSpoolState) == kStateReset) return ((Pick)0x00916870)(range, seed);
    if (!g_thread) g_thread = GetCurrentThreadId();
    uint8_t ready[kModels], valid[kModels] = {};
    uint32_t retained;
    if (!ready_models(s, ready, retained)) return ((Pick)0x00916870)(range, seed);
    const Pair* choices = g_pairs + row->first;
    for (uint32_t i = 0; i < row->size; ++i) {
        valid[choices[i].id] = valid_model(choices[i].id, (choices[i].package & 1) != 0);
    }
    if (!g_validation_logged) {
        uint32_t wanted=0, accepted=0;
        for (uint32_t i=0; i<row->size; ++i) if ((choices[i].package & 1) && choices[i].weight>0) {
            ++wanted; accepted += valid[choices[i].id] != 0;
        }
        dsf_log("live-pool: active set %08X/%u validates %u of %u positive package choices",
                row->hash,row->frequency,accepted,wanted);
        g_validation_logged=true;
    }
    if (g_owner && g_owner != s) forget("owner replaced", false);
    release_specless(s);
    uint8_t dynamic[kModels]; memcpy(dynamic, g_packages, sizeof dynamic);
    uint32_t added = 0;
    for (uint32_t i = 0; i < row->size; ++i) if (choices[i].package) {
        dynamic[choices[i].id] = 1;
        added += valid[choices[i].id] && choices[i].weight > 0;
    }
    uint32_t occupied = 0;
    for (uint32_t id = 0; id < kModels; ++id) {
        occupied += (ready[id] && (dynamic[id] || g_retiring[id])) || g_pending[id];
        if (g_retiring[id] && !ready[id]) {
            dsf_log("live-pool: retired %u through native cleanup", id);
            g_retiring[id] = 0;
        }
    }
    // A pool that fits keeps ordinary weighted reuse. A larger pool gives
    // each loaded added model one primary birth, then lets native owners
    // drain it. This explicit variety policy avoids an immortal small cache.
    uint32_t cap = live_cap(row);
    bool rotate = added > cap;
    const Pair* chosen = sample(choices, row->size, row->total, seed, valid);
    if (chosen && chosen->package && !ready[chosen->id] && !g_pending[chosen->id] && occupied < cap &&
        spec_room()) {
        // +9A0 owns fifty pending nodes, independent of the single active
        // loader at +D9C. 005A6FD0 admits multiple queued model requests.
        if (lease_room(s, retained) && quiet_request(s, chosen->id)) {
            g_pending[chosen->id] = 1; g_owner = s;
            dsf_log("live-pool: request %u, %u choices, package cache %u/%u, thread %lu", chosen->id,
                    row->size, occupied, cap, g_thread);
        }
    }
    // Retain the chosen native/added group, redistributing only within its
    // resident models. Use the next native RNG draw so a conditional full
    // draw isn't reused as a biased fallback draw. Cold groups fall back to
    // the other group until a model is ready. Retired models cannot fill a
    // loading gap; otherwise the first ready model populates whole roads.
    // A listed model is spawnable only once the spec manager resolves it: until
    // its spec registers, construction would build the first listed spec instead.
    int group = chosen ? (chosen->package != 0) : -1;
    for (uint32_t i = 0; i < row->size; ++i)
        if ((choices[i].package && g_retiring[choices[i].id]) || (ready[choices[i].id] && !spec_ready(choices[i].id)))
            ready[choices[i].id] = 0;
    const Pair* fallback = chosen && ready[chosen->id] ? chosen :
            sample(choices,row->size,row->total,seed,valid,ready,group,true);
    if (!fallback && group != -1) fallback = sample(choices,row->size,row->total,seed,valid,ready,!group,true);
    if (fallback && fallback->package) {
        g_selected = fallback->id; g_rotate_selected = rotate;
    }
    return fallback ? (int)fallback->id : -1;
}

// Call site 0077ADCB is before any vehicle/appearance allocation. The native
// failed-spawn epilogue (0077B2C6) returns the out pointer with *out == null.
__declspec(naked) void primary_pick()
{
    __asm {
        push dword ptr [esp + 4]
        call decide
        test eax, eax
        js no_model
        ret 4
    no_model:
        add esp, 8
        mov eax, dword ptr [esp + 0D8h]
        mov dword ptr [eax], 0
        pop edi
        pop esi
        pop ebp
        pop ebx
        add esp, 0C4h
        ret 10h
    }
}

bool __fastcall retain(void* s, void*, uint32_t id)
{
    bool result = ((Request)0x005A7860)(s, id);
    if (GetCurrentThreadId() == g_thread && result && id < kModels && g_pending[id] && g_owner == s) {
        unsigned before = ((RefCount)0x005A6B00)(s, id);
        g_pending[id] = 0;
        g_spec_failed[id] = 0;
        quiet_release((uint8_t*)s, id);
        dsf_log("live-pool: transfer %u to vehicle, refs %u -> %u", id, before, ((RefCount)0x005A6B00)(s, id));
    }
    if (GetCurrentThreadId() == g_thread && result && id < kModels && g_selected == (int)id) {
        if (g_rotate_selected) {
            g_retiring[id] = 1;
            dsf_log("live-pool: served %u, waiting for native owners before reuse", id);
        }
        g_selected = -1; g_rotate_selected = false;
    }
    if (GetCurrentThreadId() == g_thread && result && id < kModels && g_packages[id] && !g_seen[id]) {
        g_seen[id]=1;
        dsf_log("live-pool: vehicle %u, unique %u", id, ++g_unique);
    }
    return result;
}

uint32_t __fastcall capture_refs(void* s, void*, uint32_t id)
{
    uint32_t refs = ((RefCount)0x005A6B00)(s, id);
    // 0074B7A0 serializes owners' counts, not this transient prefetch lease.
    return refs && s == g_owner && id < kModels && g_pending[id] ? refs - 1 : refs;
}

void reset_traffic_refs(uint8_t* owner)
{
    memset(g_traffic_refs, 0, sizeof g_traffic_refs);
    g_guard_owner = owner;
}

void bind_guard_owner(uint8_t* s)
{
    if (g_guard_owner != s) reset_traffic_refs(s);
}

bool in_traffic_list(uint8_t* s, uint32_t id)
{
    uint8_t* head = s + 0x330;
    uint8_t* p = *(uint8_t**)(head + 4);
    for (uint32_t count = 0; p != head && count < kNodes; p = *(uint8_t**)(p + 4), ++count)
        if (*(uint16_t*)(p + 8) == id) return true;
    return false;
}

uint8_t* find_nontraffic(uint8_t* s, uint32_t id)
{
    uint8_t* head = s + 0x998;
    uint8_t* p = *(uint8_t**)(head + 4);
    for (uint32_t count = 0; p != head && count < kNodes; p = *(uint8_t**)(p + 4), ++count)
        if (*(uint32_t*)(p + 8) == id) return p;
    return nullptr;
}

// Unlinks a 12-byte node from the traffic list (+330) and returns it to the +CC
// free list, matching 005A771C..005A7740.
void unlink_traffic_node(uint8_t* s, uint8_t* node)
{
    uint8_t* prev = *(uint8_t**)(node + 0);
    uint8_t* next = *(uint8_t**)(node + 4);
    *(uint8_t**)(prev + 4) = next;
    *(uint8_t**)(next + 0) = prev;
    *(uint8_t**)(node + 0) = *(uint8_t**)(s + 0xCC);
    ++*(uint32_t*)(s + 0xD0);
    --*(uint32_t*)(s + 0xD4);
    *(uint8_t**)(s + 0xCC) = node;
}

// Allocates a 12-byte node from +CC (+D8..+330 inline pool) and appends it to +330,
// matching 005A75BB..005A7613.
bool push_traffic_node(uint8_t* s, uint16_t id)
{
    if (*(uint32_t*)(s + 0xD4) >= kNodes) return false;
    uint32_t free_count = *(uint32_t*)(s + 0xD0);
    uint8_t* free_ptr = *(uint8_t**)(s + 0xCC);
    uint8_t* node = free_ptr;
    if (free_count) {
        *(uint8_t**)(s + 0xCC) = *(uint8_t**)node;
        *(uint32_t*)(s + 0xD0) = free_count - 1;
    } else {
        uintptr_t pool_off = (uintptr_t)free_ptr - (uintptr_t)(s + 0xD8);
        if (pool_off >= kNodes * 12 || pool_off % 12) return false;
        *(uint8_t**)(s + 0xCC) = free_ptr + 12;
    }
    *(uint16_t*)(node + 8) = id;
    uint8_t* head = s + 0x330;
    uint8_t* tail = *(uint8_t**)(head + 0);
    *(uint8_t**)(node + 0) = tail;
    *(uint8_t**)(node + 4) = head;
    *(uint8_t**)(tail + 4) = node;
    *(uint8_t**)(head + 0) = node;
    ++*(uint32_t*)(s + 0xD4);
    return true;
}

// 005A7860 and 005A78D0 return early when `id` is in the traffic list (+330)
// without recording or decrementing a reference in +5A4 (005A786D..005A7892,
// 005A78DC..005A7902). Track those owners in g_traffic_refs so a mid-world
// traffic switch (005A7490) does not unload a model still owned by a live
// vehicle (issue #584).
bool __fastcall request_hook(uint8_t* s, void*, uint32_t id)
{
    if (*(uint32_t*)(s + kSpoolState) != kStateReset && id < kModels && in_traffic_list(s, id)) {
        bind_guard_owner(s);
        ++g_traffic_refs[id];
    }
    return g_request_orig(s, id);
}

void __fastcall release_hook(uint8_t* s, void*, uint32_t id)
{
    if (*(uint32_t*)(s + kSpoolState) != kStateReset && id < kModels && in_traffic_list(s, id)) {
        bind_guard_owner(s);
        if (g_traffic_refs[id]) --g_traffic_refs[id];
    }
    g_release_orig(s, id);
}

// 0074BA20 (DoRestore) releases every currently positive nontraffic model
// (pushing unloads into +9A0) and then requests every saved nontraffic model
// (pushing disjoint loads into +9A0) in one call. +9A0 holds 50 inline 20-byte
// nodes at +9AC..+D94 with no bounds check in 0083B170; node 51 overwrites the
// sentinel +D94 and active/low-spool fields +D9C..+DAC. At raised slots with
// live-pool rotation, current + disjoint saved models exceed 50. Pre-drain
// disjoint current models (and any ops queued by forget()) while setting
// [self+8] = 1 so 0074BB40 (UpdateRestore) waits for 0074B9D0 (spooler idle)
// and re-enters 0074BA20 safely.
void __fastcall restore(void* self, void*)
{
    forget("replay restore", true);
    uint8_t* s = spooler();
    if (s && *(uint32_t*)(s + kSpoolState) == 0) {
        uint8_t keep[kModels] = {};
        uint8_t in_saved_traffic[kModels] = {};
        uint32_t saved_traffic_count = *(uint32_t*)((uint8_t*)self + 0x0C);
        if (saved_traffic_count > kNodes) saved_traffic_count = kNodes;
        const uint32_t* saved_traffic = (const uint32_t*)((uint8_t*)self + 0x10);
        for (uint32_t i = 0; i < saved_traffic_count; ++i)
            if (saved_traffic[i] < kModels) in_saved_traffic[saved_traffic[i]] = 1;

        uint32_t saved_count = *(uint32_t*)((uint8_t*)self + 0xD8);
        if (saved_count > kNodes) saved_count = kNodes;
        const uint32_t* saved_pairs = (const uint32_t*)((uint8_t*)self + 0xDC);
        for (uint32_t i = 0; i < saved_count; ++i) {
            uint32_t id = saved_pairs[i * 2];
            uint32_t refs = saved_pairs[i * 2 + 1];
            if (refs > 0 && id < kModels) keep[id] = 1;
        }

        uint8_t cur_pos[kModels] = {};
        uint32_t cur_positive = 0;
        uint32_t cur_in_saved_traffic = 0;
        uint8_t* head = s + 0x998;
        uint8_t* p = *(uint8_t**)(head + 4);
        for (uint32_t count = 0; p != head && count < kNodes; p = *(uint8_t**)(p + 4), ++count) {
            uint32_t id = *(uint32_t*)(p + 8);
            if (*(int*)(p + 16) > 0) {
                ++cur_positive;
                if (id < kModels) {
                    cur_pos[id] = 1;
                    if (in_saved_traffic[id]) ++cur_in_saved_traffic;
                }
            }
        }
        uint32_t disjoint_saved = 0;
        for (uint32_t id = 0; id < kModels; ++id)
            if (keep[id] && !cur_pos[id] && !in_saved_traffic[id] && !in_traffic_list(s, id)) ++disjoint_saved;

        uint32_t ops_now = *(uint32_t*)(s + 0x9A8);
        // When ops_now == 0, 005A7490 runs synchronously at 0074BA58 and strips
        // in_saved_traffic models from +5A4 before 0074BA8C enumerates +998.
        uint32_t cur_for_loop1 = ops_now ? cur_positive : (cur_positive - cur_in_saved_traffic);
        if (ops_now + cur_for_loop1 + disjoint_saved > kNodes) {
            uint32_t to_drain[kNodes];
            uint32_t n_drain = 0;
            p = *(uint8_t**)(head + 4);
            for (uint32_t count = 0; p != head && count < kNodes; p = *(uint8_t**)(p + 4), ++count) {
                uint32_t id = *(uint32_t*)(p + 8);
                if (*(int*)(p + 16) > 0 && id < kModels && !keep[id] && !in_saved_traffic[id])
                    to_drain[n_drain++] = id;
            }
            uint32_t drained = 0;
            for (uint32_t i = 0; i < n_drain && *(uint32_t*)(s + 0x9A8) < kNodes; ++i) {
                uint32_t id = to_drain[i];
                uint32_t refs = ((RefCount)0x005A6B00)(s, id);
                while (refs--) quiet_release(s, id);
                ++drained;
            }
            if (drained || ops_now) {
                ((Clear)0x005A6BE0)(s);
                *(uint32_t*)((uint8_t*)self + 8) = 1;
                dsf_log("traffic-guard: pre-drain %u disjoint models (%u queued ops) before replay restore "
                        "(%u current, %u saved-disjoint)",
                        drained, *(uint32_t*)(s + 0x9A8), cur_positive, disjoint_saved);
                return;
            }
        }
    }
    g_restore(self);
}
void* __fastcall construct(void* self, void*)
{
    reset_traffic_refs((uint8_t*)self);
    forget("spooler constructed", false); memset(g_valid, 0, sizeof g_valid); g_validation_logged=false; return g_ctor(self);
}
void __fastcall clear(void* self, void*)
{
    if (self == g_guard_owner || self == spooler()) reset_traffic_refs((uint8_t*)self);
    if (self == g_owner || self == spooler()) forget("native reset", false);
    memset(g_valid, 0, sizeof g_valid); g_validation_logged=false; g_clear(self);
}
void __fastcall set(void* self, void*, uint32_t hash, uint32_t frequency)
{
    forget("traffic set change", true); memset(g_valid, 0, sizeof g_valid); g_validation_logged=false; g_set(self, hash, frequency);
}

// 005A7C4E finds the finished unload's resident node in +5A4 (sentinel at +998,
// +3F4 from the list head) and passes the result straight to 006D2710 erase.
// Passing the sentinel unlinks it, leaving +998 a sentinel-less cycle that
// walks off the stack in replay capture 005A69B0 (005A6A16).
void* __fastcall erase_resident(void* list, void*, void* out, void* node)
{
    uint8_t* sentinel = (uint8_t*)list + 0x3F4;
    if (node == sentinel) {
        uint32_t id = *(uint32_t*)((uint8_t*)list - 0x5A4 + kActiveId);
        dsf_log("traffic-guard: skip unload erase of absent resident %u", id);
        *(void**)out = sentinel;
        return out;
    }
    return ((EraseNode)0x006D2710)(list, out, node);
}

// Re-adopt any model in +5A4 that is entering the new traffic set and is already
// loaded with the traffic spooler tag (0059CD20(0, id) != 0): 005A7490 executes
// int3 at 005A759B when a tag-1 model is outside +330 and not [s+DB4]. Moving it
// back to +330 lets loop 1 (005A7520) keep it cleanly. When record_entering is
// set, also records positive +5A4 refcounts for tag-0 models that 005A7490 will
// strip from +5A4 at 005A776E so their live owners survive a later switch away.
void scan_entering_nontraffic(uint8_t* s, const uint8_t* in_new, uint32_t* entering_refs, bool record_entering)
{
    uint8_t* head = s + 0x998;
    uint8_t* p = *(uint8_t**)(head + 4);
    void* low = *(void**)(s + 0xDA8);
    for (uint32_t count = 0; p != head && count < kNodes; ++count) {
        uint8_t* next = *(uint8_t**)(p + 4);
        uint32_t id = *(uint32_t*)(p + 8);
        if (id < kModels && in_new[id]) {
            uint32_t refs = *(int*)(p + 16) > 0 ? *(uint32_t*)(p + 16) : 0;
            if (!in_traffic_list(s, id) && low && ((SpoolLoaded)0x0059CFC0)(low, 0, id) &&
                ((SpoolTag)0x0059CD20)(low, 0, id) != 0) {
                if (push_traffic_node(s, (uint16_t)id)) {
                    void* out = nullptr;
                    ((EraseNode)0x006D2710)(s + 0x5A4, &out, p);
                    g_traffic_refs[id] += refs;
                    dsf_log("traffic-guard: re-adopt model %u (%u live refs) into traffic list", id, refs);
                    p = next;
                    continue;
                }
            } else if (record_entering && refs) {
                entering_refs[id] += refs;
            }
        }
        p = next;
    }
}

// Preserve live owners across ApplyTrafficList (005A7490, called only from
// 005A7A39 and 005A7B63). Any model leaving +330 with live refs moves to +5A4
// instead of being unloaded under live vehicles (005A76AD..005A771A); when its
// last owner releases through 005A78D0, 005A7250 checks 0059CD20 and unloads it
// with its original traffic tag.
void __fastcall apply_traffic_set(uint8_t* s, void*)
{
    bind_guard_owner(s);
    uint8_t in_new[kModels] = {};
    uint32_t count = *(uint32_t*)(s + 0xC8);
    if (count > kNodes) count = kNodes;
    for (uint32_t i = 0; i < count; ++i) {
        uint32_t id = ((uint32_t*)s)[i];
        if (id < kModels) in_new[id] = 1;
    }
    uint32_t entering_refs[kModels] = {};
    // Pass 1: re-adopt tag-1 models from +5A4 -> +330 (frees +5A4 slots first).
    scan_entering_nontraffic(s, in_new, entering_refs, false);
    // Pass 2: move retiring models with live owners from +330 -> +5A4 (frees +330 slots).
    uint8_t* head = s + 0x330;
    uint8_t* p = *(uint8_t**)(head + 4);
    for (uint32_t seen = 0; p != head && seen < kNodes; ++seen) {
        uint8_t* next = *(uint8_t**)(p + 4);
        uint32_t id = *(uint16_t*)(p + 8);
        if (id < kModels && !in_new[id] && g_traffic_refs[id] > 0) {
            uint32_t refs = g_traffic_refs[id];
            if (uint8_t* existing = find_nontraffic(s, id)) {
                *(int*)(existing + 16) += (int)refs;
                unlink_traffic_node(s, p);
                g_traffic_refs[id] = 0;
                dsf_log("traffic-guard: retain retiring model %u (+%u live refs) in resident list", id, refs);
            } else if (*(uint32_t*)(s + 0x5AC) < kNodes) {
                unlink_traffic_node(s, p);
                uint32_t entry[3] = { id, 0, refs };
                ((InsertNode)0x005A7E30)(s + 0x5A4, entry);
                g_traffic_refs[id] = 0;
                dsf_log("traffic-guard: retain retiring model %u (%u live refs) across traffic switch", id, refs);
            } else {
                g_traffic_refs[id] = 0;  // 005A7490 will unload p from +330; don't leave phantom refs (#1084)
                dsf_log("traffic-guard: resident list full (%u); cannot retain retiring model %u (%u refs)",
                        *(uint32_t*)(s + 0x5AC), id, refs);
            }
        }
        p = next;
    }
    // Pass 3: re-adopt any remaining tag-1 models (if +330 was full in pass 1)
    // and record tag-0 +5A4 refcounts before 005A7490 strips them at 005A776E.
    scan_entering_nontraffic(s, in_new, entering_refs, true);
    ((Clear)0x005A7490)(s);
    for (uint32_t id = 0; id < kModels; ++id)
        if (entering_refs[id] && in_traffic_list(s, id) && !find_nontraffic(s, id))
            g_traffic_refs[id] += entering_refs[id];
}

// 005A79F0 enters 005A7490 whenever state +DAC == 0, without checking pending
// queue ops at +9A8. setTrafficSettingsName (0076FDF0 -> 0076FB60) destroys
// live traffic right before calling 005A79F0, queueing unloads in +9A0 while
// state is still 0. Running 005A7490 then strips overlapping models from +5A4
// while their queued unloads remain in +9A0, unloading the new traffic set and
// reaching 005A7C62 with no +5A4 node. Defer to 005A7B80 -> 005A7A50, which
// drains +9A0 first and enters 005A7490 at 005A7B59 (005A63B0 stays false while
// +C8 is non-zero).
void __fastcall start_traffic_set(uint8_t* s, void*)
{
    uint32_t ops = *(uint32_t*)(s + 0x9A8);
    uint32_t count = *(uint32_t*)(s + 0xC8);
    if (ops && count) {
        dsf_log("traffic-guard: defer traffic switch (%u models) until %u queued spool ops drain", count, ops);
        ((Clear)0x005A6BE0)(s);
        return;
    }
    apply_traffic_set(s, nullptr);
}

bool bind_file(void* bytes, size_t size)
{
    if (size < sizeof(Header)) return false;
    Header* h = (Header*)bytes;
    if (memcmp(h->magic, "DSFPOOL2", 8) || h->rows > kMaxRows || h->packages > kModels || h->slots > kModels ||
        (uint64_t)h->pairs > (uint64_t)h->rows * kModels) return false;
    uint64_t expected = sizeof(Header) + (uint64_t)h->packages * 4 + (uint64_t)h->rows * sizeof(Row) +
                        (uint64_t)h->pairs * sizeof(Pair);
    if (expected != size) return false;
    uint32_t* ids = (uint32_t*)(h + 1);
    Row* rows = (Row*)(ids + h->packages);
    Pair* pairs = (Pair*)(rows + h->rows);
    for (uint32_t i = 0; i < h->packages; ++i) if (ids[i] >= kModels) return false;
    for (uint32_t i = 0; i < h->rows; ++i) {
        const Row& r = rows[i];
        if (r.frequency >= 5 || r.count > kModels || r.size > kModels || r.first > h->pairs ||
            r.size > h->pairs - r.first || r.live_cap > kNodes || r.reserve > kModels || !_finite(r.total) ||
            r.total < 0) return false;
    }
    for (uint32_t i = 0; i < h->pairs; ++i)
        if (pairs[i].id >= kModels || pairs[i].package > 2 || !_finite(pairs[i].weight) || pairs[i].weight < 0) return false;
    memset(g_packages, 0, sizeof g_packages);
    for (uint32_t i = 0; i < h->packages; ++i) g_packages[ids[i]] = 1;
    g_header = h; g_rows = rows; g_pairs = pairs;
    return true;
}

bool read_file()
{
    char relative[MAX_PATH], path[MAX_PATH];
    cfg_str("traffic", "pool_file", "dsfcars\\traffic\\pools.bin", relative, sizeof relative);
    GetModuleFileNameA(nullptr, path, sizeof path);
    char* slash = strrchr(path, '\\');
    if (!slash) return false;
    slash[1] = 0;
    if (strcat_s(path, relative)) return false;
    FILE* f = nullptr;
    if (fopen_s(&f, path, "rb") || !f) return false;
    if (fseek(f, 0, SEEK_END)) { fclose(f); return false; }
    long size = ftell(f);
    if (size < (long)sizeof(Header)) { fclose(f); return false; }
    rewind(f);
    void* data = malloc(size);
    bool valid = data && fread(data, 1, size, f) == (size_t)size && bind_file(data, size);
    fclose(f);
    if (!valid) { free(data); dsf_log("live-pool: invalid file %s; traffic unchanged", path); return false; }
    g_file = data;
    dsf_log("live-pool: %u rows, %u weighted choices, %u package IDs, planned for %u vehicle slots in %s",
            g_header->rows, g_header->pairs, g_header->packages, g_header->slots, path);
    return true;
}

struct Site { uint32_t address; uint8_t bytes[10]; unsigned size; void* hook; bool call; void** original; };
// TrafficSpooler transition guards: installed whenever [traffic] enabled=1,
// independent of runtime_pool and pools.bin (fixes #584 and #677).
Site g_guard_sites[] = {
    {0x005A6D20,{0x51,0x53,0x56,0x8B,0xF1},5,(void*)construct,false,(void**)&g_ctor},
    {0x005A7360,{0x56,0x8B,0xF1,0x83,0xBE,0xAC,0x0D,0x00,0x00,0x05},10,(void*)clear,false,(void**)&g_clear},
    {0x005A7860,{0x56,0x8B,0xF1,0x83,0xBE,0xAC,0x0D,0x00,0x00,0x05},10,(void*)request_hook,false,(void**)&g_request_orig},
    {0x005A78D0,{0x56,0x8B,0xF1,0x83,0xBE,0xAC,0x0D,0x00,0x00,0x05},10,(void*)release_hook,false,(void**)&g_release_orig},
    {0x005A7C62,{0xE8,0xA9,0xAA,0x12,0x00},5,(void*)erase_resident,true,nullptr},
    {0x005A7A39,{0xE8,0x52,0xFA,0xFF,0xFF},5,(void*)start_traffic_set,true,nullptr},
    {0x005A7B63,{0xE9,0x28,0xF9,0xFF,0xFF},5,(void*)apply_traffic_set,false,nullptr},
    {0x0074BA20,{0x81,0xEC,0x74,0x02,0x00,0x00},6,(void*)restore,false,(void**)&g_restore},
};
// Live-pool selection hooks: installed only when runtime_pool=1 and pools.bin loads.
Site g_pool_sites[] = {
    {0x0077ADCB,{0xE8,0xA0,0xBA,0x19,0x00},5,(void*)primary_pick,true,nullptr},
    {0x008D1475,{0xE8,0xE6,0x63,0xCD,0xFF},5,(void*)retain,true,nullptr},
    {0x0076FDF0,{0x81,0xEC,0xA0,0x00,0x00,0x00},6,(void*)set,false,(void**)&g_set},
    {0x0074B8B6,{0xE8,0x45,0xB2,0xE5,0xFF},5,(void*)capture_refs,true,nullptr},
};

void* trampoline(const Site& site)
{
    uint8_t* p = (uint8_t*)alloc_exec(site.size + 5);
    if (!p) return nullptr;
    memcpy(p, site.bytes, site.size); p[site.size] = 0xE9;
    *(uint32_t*)(p + site.size + 1) = site.address + site.size - (uint32_t)(p + site.size + 5);
    return p;
}

template <size_t N>
bool install_sites(Site (&sites)[N])
{
    for (const Site& s : sites) if (!check_bytes(s.address, s.bytes, s.size)) return false;
    for (const Site& s : sites) {
        if (!s.original) continue;
        *s.original = trampoline(s);
        if (!*s.original) return false;
    }
    for (size_t i = 0; i < N; ++i) {
        const Site& s = sites[i];
        bool ok = s.call ? patch_call(s.address, s.hook, s.bytes) : patch_jmp(s.address, s.hook, s.size, s.bytes);
        if (!ok) {
            for (size_t j = 0; j < i; ++j) patch_bytes(sites[j].address, sites[j].bytes, sites[j].size);
            return false;
        }
    }
    return true;
}

// 005A6F20 (TrafficSpooler::IsRequestedOrLoaded, called only from VehicleClient
// CreateVehicle at 007551B4 via 0074B910) walks the +9A0 pending-ops list with
// sentinel edx (+D94), but at 005A6F9C compares eax against esi (+998, the +5A4
// resident sentinel) instead of edx. When a model is absent, eax == +D94 != +998,
// so 005A6FA2 reads [s+DA0] (current_op) and returns true whenever the last op was
// a load (0), deadlocking replay playback at 007551CC (and making 005A6FAF dead code).
const uint32_t kIsReqCmpAddr = 0x005A6F9C;
const uint8_t kIsReqCmpOrig[2] = {0x3B, 0xC6};   // cmp eax, esi
const uint8_t kIsReqCmpFixed[2] = {0x3B, 0xC2};  // cmp eax, edx

bool install_guards()
{
    if (!check_bytes(kIsReqCmpAddr, kIsReqCmpOrig, sizeof kIsReqCmpOrig)) return false;
    if (!install_sites(g_guard_sites)) return false;
    if (!patch_bytes(kIsReqCmpAddr, kIsReqCmpFixed, sizeof kIsReqCmpFixed, kIsReqCmpOrig)) {
        for (const Site& saved : g_guard_sites) patch_bytes(saved.address, saved.bytes, saved.size);
        return false;
    }
    return true;
}

bool install_live_pool()
{
    const uint8_t capture[] = {0x81,0xEC,0xD8,0x04,0x00,0x00};
    if (!check_bytes(0x0074B7A0, capture, sizeof capture)) return false;
    if (*(uint32_t*)kSpecRegisterSlot != kSpecRegister) return false;
    if (!install_sites(g_pool_sites)) return false;
    uint32_t hook = (uint32_t)(uintptr_t)spec_register, original = kSpecRegister;
    if (!patch_bytes(kSpecRegisterSlot, &hook, 4, &original)) {
        for (const Site& saved : g_pool_sites) patch_bytes(saved.address, saved.bytes, saved.size);
        return false;
    }
    return true;
}

#ifdef DSF_OFFLINE_TEST
void uninstall_live_pool()
{
    for (const Site& saved : g_pool_sites) patch_bytes(saved.address, saved.bytes, saved.size);
    uint32_t original = kSpecRegister;
    patch_bytes(kSpecRegisterSlot, &original, 4);
}
void uninstall_guards()
{
    patch_bytes(kIsReqCmpAddr, kIsReqCmpOrig, sizeof kIsReqCmpOrig);
    for (const Site& saved : g_guard_sites) patch_bytes(saved.address, saved.bytes, saved.size);
}
#endif
} // namespace

void mod_traffic_init()
{
    dsf_log("%s", kFeatureMarker);
    dsf_log("traffic-guard: spooler transition guards installed %d", install_guards());
    if (!cfg_bool("traffic", "runtime_pool", true)) {
        dsf_log("live-pool: [traffic] runtime_pool=0; traffic unchanged");
        return;
    }
    if (!read_file()) return;
    uint32_t slots = slots_expected();
    if (slots < g_header->slots)
        dsf_log("live-pool: the game will have %u vehicle slots, pools.bin was planned for %u; streaming caps "
                "follow %u slots", slots, g_header->slots, slots);
    g_logged_slots = slots;
    dsf_log("live-pool: native runtime selection installed %d", install_live_pool());
}

#ifdef DSF_OFFLINE_TEST
static bool __fastcall fixture_exists(void*, void*, uint32_t, uint32_t) { return true; }
static uint32_t __fastcall fixture_capacity(void*, void*, uint32_t, uint32_t) { return 60; }
struct FixtureLowSpool {
    uint8_t loaded[kModels];
    uint8_t tag[kModels];
    uint32_t load_calls[kModels];
    uint32_t unload_calls[kModels];
    uint32_t retag_calls[kModels];
    uint32_t lod_unloads[kModels];
} g_low_spool;
static bool __fastcall fixture_loaded(void*, void*, uint32_t, uint32_t id)
{
    return id < kModels && g_low_spool.loaded[id] != 0;
}
static uint32_t __fastcall fixture_tag(void*, void*, uint32_t, uint32_t id)
{
    return id < kModels ? g_low_spool.tag[id] : 0;
}
static void __fastcall fixture_load(void*, void*, uint32_t, uint32_t id, uint32_t, uint32_t prio)
{
    if (id < kModels) { g_low_spool.loaded[id] = 1; g_low_spool.tag[id] = prio == 1 ? 1 : 0; ++g_low_spool.load_calls[id]; }
}
static void __fastcall fixture_unload(void*, void*, uint32_t, uint32_t id, uint32_t, uint32_t)
{
    if (id < kModels) { g_low_spool.loaded[id] = 0; g_low_spool.tag[id] = 0; ++g_low_spool.unload_calls[id]; }
}
static void __fastcall fixture_retag(void*, void*, uint32_t, uint32_t id, uint32_t tag)
{
    if (id < kModels) { g_low_spool.tag[id] = tag ? 1 : 0; ++g_low_spool.retag_calls[id]; }
}
static void __fastcall fixture_lod_unload(void*, void*, uint32_t id)
{
    if (id < kModels) ++g_low_spool.lod_unloads[id];
}

int mod_traffic_selftest()
{
    int failures = 0;
#define LIVE_CHECK(x) do { if (!(x)) { printf("FAIL live-pool:%d %s\n", __LINE__, #x); ++failures; } } while (0)
    uint8_t e[0x784] = {};
    uint8_t* tm = (uint8_t*)calloc(1, 0x5CA9F4);
    uint8_t s[0xE6C] = {};
    if (!tm) return 1;
    void* savedEngine = *(void**)dsf_addr::kEngine;
    void* savedPairs = *(void**)0x016DA940;
    *(void**)dsf_addr::kEngine = e; *(void**)(e + 0x758) = tm; *(void**)(e + 0x214) = s;
    *(int*)(tm + 0x5CA9F0) = -1;
    g_fixture_slots = 60;
    // The spec allocator [0144BCFC] as 0088A4C0 lays out its class-0xF8 pool: storage +0x38,
    // used flags +0x3C, count +0x48, free head +0x50 (-1: none free). Full until a case frees one.
    void* savedAllocator = *(void**)kSpecAllocator;
    static uint8_t allocator[0x70], specUsed[60], specStorage[16];
    memset(allocator, 0, sizeof allocator); memset(specUsed, 1, sizeof specUsed);
    *(uint8_t**)(allocator + 0x38) = specStorage; *(uint8_t**)(allocator + 0x3C) = specUsed;
    *(uint32_t*)(allocator + 0x48) = 45; *(int*)(allocator + 0x50) = -1;
    struct NativePair { uint32_t id; float weight; } native[] = {{1,3}, {2,1}, {700,2}, {701,3.5f}};
    Pair choices[] = {{1,3,0}, {2,1,0}, {700,2,1}, {701,3.5f,1}};
    *(void**)0x016DA940 = native;
    Range range = {0,4,9.5f};
    for (uint32_t seed = 0; seed < 10000; ++seed) {
        const Pair* actual = sample(choices,4,range.total,seed);
        int expected = ((Pick)0x00916870)(&range,seed);
        if (!actual || actual->id != expected) { LIVE_CHECK(actual && actual->id == expected); break; }
    }
    uint8_t ready[kModels] = {}; ready[1] = ready[700] = 1;
    native[1].weight = native[3].weight = 0; range.total = 5;
    for (uint32_t seed = 0; seed < 10000; ++seed) {
        const Pair* actual = sample(choices,4,9.5f,seed,nullptr,ready);
        int expected = ((Pick)0x00916870)(&range,seed);
        if (!actual || actual->id != expected) { LIVE_CHECK(actual && actual->id == expected); break; }
    }
    LIVE_CHECK(fnv("hello",5) == 0x4F9F2CABu);
    struct { Header h; uint32_t id; Row row; Pair choices[4]; } file = {};
    memcpy(file.h.magic,"DSFPOOL2",8); file.h.rows=1; file.h.pairs=4; file.h.packages=1; file.h.slots=60; file.id=700;
    file.row.count=4; file.row.size=4; file.row.live_cap=26; file.row.total=9.5f;
    memcpy(file.choices,choices,sizeof choices);
    LIVE_CHECK(bind_file(&file,sizeof file));
    LIVE_CHECK(!bind_file(&file,sizeof file-1));
    file.row.first=0xFFFFFFFF; LIVE_CHECK(!bind_file(&file,sizeof file)); file.row.first=0;
    file.h.pairs=0xFFFFFFFF; LIVE_CHECK(!bind_file(&file,sizeof file)); file.h.pairs=4;
    *(uint32_t*)&file.choices[0].weight=0x7FC00000; LIVE_CHECK(!bind_file(&file,sizeof file)); file.choices[0].weight=3;
    LIVE_CHECK(bind_file(&file,sizeof file));
    uint8_t existsBytes[5]; memcpy(existsBytes,(void*)0x0059C620,5);
    LIVE_CHECK(patch_jmp(0x0059C620,(void*)fixture_exists,5,existsBytes));
    uint8_t capacityBytes[5]; memcpy(capacityBytes,(void*)0x0059C5C0,5);
    LIVE_CHECK(patch_jmp(0x0059C5C0,(void*)fixture_capacity,5,capacityBytes));
    uint32_t node[5] = {};
    uint32_t* head = (uint32_t*)(s+0x330); head[0]=head[1]=(uint32_t)head;
    head=(uint32_t*)(s+0x998); head[0]=head[1]=(uint32_t)node;
    node[0]=node[1]=(uint32_t)head; node[2]=700; node[4]=1;
    *(uint32_t*)(s+0x5AC)=1;
    head=(uint32_t*)(s+0xD94); head[0]=head[1]=(uint32_t)head;
    *(uint32_t*)(s+0x9A0)=(uint32_t)(s+0x9AC);
    *(int*)(s+0xDBC)=*(int*)(s+0xDC0)=*(int*)(s+0xDB0)=-1; *(int*)(s+0xDC4)=1;
    g_thread=GetCurrentThreadId(); g_owner=s; g_pending[700]=1;
    // A resident fallback must keep the native/added group chosen by the
    // full weighted draw. One of two added models is resident here.
    uint32_t stock1[3]={},stock2[3]={};
    uint32_t* trafficHead=(uint32_t*)(s+0x330);
    trafficHead[0]=(uint32_t)stock2; trafficHead[1]=(uint32_t)stock1;
    stock1[0]=(uint32_t)trafficHead; stock1[1]=(uint32_t)stock2; stock1[2]=1;
    stock2[0]=(uint32_t)stock1; stock2[1]=(uint32_t)trafficHead; stock2[2]=2;
    native[1].weight=1; native[3].weight=3.5f; range.total=9.5f;
    file.row.signature=fnv(native,sizeof native,fnv(&range,sizeof range));
    for(uint32_t id:{1u,2u,700u,701u}) g_valid[id]=1;
    for(uint32_t seed=0;seed<10000;++seed) {
        int expected=((Pick)0x00916870)(&range,seed);
        int actual=decide(&range,nullptr,seed);
        if((actual>=700)!=(expected>=700) || actual==701) {
            LIVE_CHECK((actual>=700)==(expected>=700) && actual!=701); break;
        }
    }
    // A listed model whose spec hasn't registered yet is not spawnable: the spec
    // manager (its map laid out as 0086BFA0 does, models registered through
    // operator[] 0086BE10) would hand construction the first listed spec instead.
    {
        static uint8_t manager[0x6A4 + 0x20];
        static uint8_t specs[0x4850 + 4 * 16];
        static uint32_t infos[4][6];
        memset(manager, 0, sizeof manager);
        *(uint8_t**)(manager + 0x254) = manager + 0x260;
        *(uint8_t**)(manager + 0x698) = manager + 0x698;
        *(uint8_t**)(manager + 0x69C) = manager + 0x698;
        uint32_t ids[4] = {1, 2, 700, 701};
        auto add = [&](int k) {
            infos[k][5] = ids[k];
            *(uint32_t**)(specs + 0x4850 + 16 * k) = infos[k];
            int* value = ((int*(__thiscall*)(void*, const uint32_t*))dsf_addr::kSpecIndex)(manager + 0x254, &ids[k]);
            value[0] = (int)(uintptr_t)(specs + 16 * k); value[1] = 0;
        };
        add(0); add(1);
        *(void**)(e + 0x778) = manager;
        bool listed_only = false;
        for(uint32_t seed=0;seed<10000 && !listed_only;++seed) listed_only = decide(&range,nullptr,seed)==700;
        LIVE_CHECK(!listed_only && !spec_ready(700) && spec_ready(1));
        add(2);
        bool spawned = false;
        for(uint32_t seed=0;seed<10000 && !spawned;++seed) spawned = decide(&range,nullptr,seed)==700;
        LIVE_CHECK(spawned && spec_ready(700));
        // Registration with the spec pool full (native 0086BCF0 through the hook; 00887A90 finds
        // the free head at -1): 701 stays without its spec, so our queued lease on it is released.
        *(void**)kSpecAllocator = allocator;
        const bool held701 = g_pending[701] != 0;  // decide()'s earlier draws may hold a lease on it
        if (!held701) LIVE_CHECK(((Request)0x005A7860)(s, 701));
        uint32_t refs_before = ((RefCount)0x005A6B00)(s, 701);
        LIVE_CHECK(refs_before >= 1);
        g_pending[701] = 1; g_owner = s;
        LIVE_CHECK(spec_free() == 0 && !spec_room());  // 701 waits, no spec free
        uint8_t payload[0x18] = {}; *(uint32_t*)(payload + 0x14) = 701;
        uint32_t used = *(uint32_t*)(manager + 0x25C);
        spec_register(manager, nullptr, payload);
        LIVE_CHECK(*(uint32_t*)(manager + 0x25C) == used && !spec_ready(701) && g_spec_failed[701]);
        // A registration of a model we hold no lease on, or one that has its spec, marks nothing.
        *(uint32_t*)(payload + 0x14) = 1; g_pending[1] = 1;
        spec_register(manager, nullptr, payload);
        LIVE_CHECK(!g_spec_failed[1]); g_pending[1] = 0;
        release_specless(s);
        LIVE_CHECK(!g_pending[701] && !g_spec_failed[701] && ((RefCount)0x005A6B00)(s, 701) == refs_before - 1);
        if (held701) { LIVE_CHECK(((Request)0x005A7860)(s, 701)); g_pending[701] = 1; }  // as the later cases expect
        *(void**)kSpecAllocator = nullptr;
        *(void**)(e + 0x778) = nullptr; g_selected = -1; g_rotate_selected = false;
    }
    // A ready first model must not fill whole roads while its peers load.
    // After its first actual birth it drains, retaining the vehicle's owner.
    file.row.live_cap=1;
    for(uint32_t seed=0;seed<10000;++seed) {
        if(((Pick)0x00916870)(&range,seed)!=700) continue;
        LIVE_CHECK(decide(&range,nullptr,seed)==700);
        LIVE_CHECK(retain(s,nullptr,700));
        LIVE_CHECK(g_retiring[700] && !g_pending[700] && node[4]==1);
        break;
    }
    for(uint32_t seed=0;seed<10000;++seed) {
        int actual=decide(&range,nullptr,seed);
        if(actual>=700 || node[4]!=1) { LIVE_CHECK(actual<700 && node[4]==1); break; }
    }
    // The native vehicle cleanup API releases its own reference and queues
    // unloading only after the last reference is gone.
    ((Release)0x005A78D0)(s,700);
    LIVE_CHECK(node[4]==0 && *(uint32_t*)(s+0x9A8)==2);
    uint32_t* queued=(uint32_t*)head[1]; LIVE_CHECK(queued[2]==700 && queued[3]==1 && queued[4]==1);
    // Native request admits multiple cold models. In-flight leases consume
    // our budget too; repeated demand never acquires a second owned lease.
    head[0]=head[1]=(uint32_t)head; *(uint32_t*)(s+0x9A0)=(uint32_t)(s+0x9AC);
    *(uint32_t*)(s+0x9A8)=0;
    uint32_t* residentHead=(uint32_t*)(s+0x998);
    residentHead[0]=residentHead[1]=(uint32_t)residentHead; *(uint32_t*)(s+0x5AC)=0;
    forget("cold fixture",false); file.row.live_cap=2;
    file.choices[1]={702,1,1}; g_valid[702]=1;
    uint32_t seeds[3]={};
    for(uint32_t seed=0;seed<10000;++seed) {
        const Pair* pick=sample(file.choices,4,9.5f,seed);
        if(pick && pick->id>=700 && pick->id<=702) seeds[pick->id-700]=seed;
    }
    // pools.bin planned for 60 slots, the game at 35 (the slot raise failed its preflight):
    // the cap is the same rule at 35, min(live_cap, slots - reserve); more slots keep the plan.
    g_fixture_slots=35; file.row.reserve=35;
    LIVE_CHECK(live_cap(&file.row)==0);
    LIVE_CHECK(decide(&range,nullptr,seeds[0])<700 && !g_pending[700] && *(uint32_t*)(s+0x9A8)==0);
    file.row.reserve=34; LIVE_CHECK(live_cap(&file.row)==1);
    LIVE_CHECK(decide(&range,nullptr,seeds[0])<700 && g_pending[700] && *(uint32_t*)(s+0x9A8)==1);
    LIVE_CHECK(decide(&range,nullptr,seeds[1])<700 && !g_pending[701] && *(uint32_t*)(s+0x9A8)==1);
    g_fixture_slots=70; LIVE_CHECK(live_cap(&file.row)==2);
    forget("slot clamp fixture",true);
    LIVE_CHECK(!g_pending[700] && *(uint32_t*)(s+0x9A8)==0);
    head[0]=head[1]=(uint32_t)head; *(uint32_t*)(s+0x9A0)=(uint32_t)(s+0x9AC);
    *(uint32_t*)(s+0x9A4)=*(uint32_t*)(s+0x9A8)=0;
    g_fixture_slots=60; file.row.reserve=0;
    // No free spec: a request would load a model that never gets one (0086BAB0), so none is made.
    *(void**)kSpecAllocator=allocator;
    LIVE_CHECK(spec_free()==0 && !spec_room());
    LIVE_CHECK(decide(&range,nullptr,seeds[0])<700 && !g_pending[700] && *(uint32_t*)(s+0x9A8)==0);
    // At 60 slots, even a free object beyond the vanilla 45 permits one lease.
    specUsed[59]=0; LIVE_CHECK(spec_free()==0);
    *(uint32_t*)(allocator + 0x48)=60;
    LIVE_CHECK(spec_free()==1 && spec_room());
    LIVE_CHECK(decide(&range,nullptr,seeds[0])<700 && g_pending[700] && *(uint32_t*)(s+0x9A8)==1);
    forget("spec room fixture",true);
    LIVE_CHECK(!g_pending[700] && *(uint32_t*)(s+0x9A8)==0);
    head[0]=head[1]=(uint32_t)head; *(uint32_t*)(s+0x9A0)=(uint32_t)(s+0x9AC);
    *(uint32_t*)(s+0x9A4)=*(uint32_t*)(s+0x9A8)=0;
    specUsed[59]=1; *(void**)kSpecAllocator=nullptr;
    // Replay owns a single 50-pair array even though each source list has
    // 50 nodes. The picker must not add a 51st entry during a transition.
    {
        uint8_t saved[sizeof s];
        memcpy(saved, s, sizeof s);
        uint32_t* tail = residentHead;
        for (uint32_t i = 0; i < 48; ++i) {
            uint32_t* entry = (uint32_t*)(s + 0x5B0 + 20*i);
            entry[0] = (uint32_t)tail;
            entry[1] = (uint32_t)residentHead;
            entry[2] = 100+i;
            entry[4] = 1;
            tail[1] = (uint32_t)entry;
            residentHead[0] = (uint32_t)entry;
            tail = entry;
        }
        *(uint32_t*)(s+0x5A4) = (uint32_t)(tail+5);
        *(uint32_t*)(s+0x5AC) = 48;
        *(uint32_t*)(s+0xD4) = 2;
        *(uint32_t*)(s+0xDAC) = 2;
        *(uint32_t*)(s+0xD9C) = 200;
        *(uint32_t*)(s+0xDA4) = 1;
        LIVE_CHECK(((Request)0x005A7860)(s,201));
        LIVE_CHECK(!lease_room(s,48));
        *(uint32_t*)(s+0xDAC) = kStateUnloading;
        LIVE_CHECK(lease_room(s,48));  // an active unload is absent from replay
        *(uint32_t*)(s+0xDAC) = kStateLoading;
        uint32_t first = head[1];
        head[1] = first + 1;
        LIVE_CHECK(!lease_room(s,48));
        head[1] = first;
        *(uint32_t*)(s+0x9A8) = kNodes;
        LIVE_CHECK(!lease_room(s,0));
        *(uint32_t*)(s+0x9A8) = 1;
        uint32_t replay[156] = {}, data[154] = {};
        data[153] = 0xABCDEF01;
        ((Capture)0x0074B7A0)(replay,data);
        LIVE_CHECK(data[0x33]==50 && data[0x96]==200 && data[0x97]==1 && data[153]==0xABCDEF01);
        LIVE_CHECK(decide(&range,nullptr,seeds[0])<700 && !g_pending[700] && *(uint32_t*)(s+0x9A8)==1);
        forget("full replay fixture",true);
        // The last resident releases its reference. Its queued unload takes
        // an operation slot but neither it nor the zero-ref node is captured.
        ((Release)0x005A78D0)(s,147);
        LIVE_CHECK(tail[4]==0 && *(uint32_t*)(s+0x9A8)==2);
        LIVE_CHECK(decide(&range,nullptr,seeds[0])<700 && g_pending[700] && *(uint32_t*)(s+0x9A8)==3);
        ((Capture)0x0074B7A0)(replay,data);
        LIVE_CHECK(data[0x33]==50 && data[153]==0xABCDEF01);
        forget("replay room fixture",true);
        LIVE_CHECK(*(uint32_t*)(s+0x9A8)==2 && ((RefCount)0x005A6B00)(s,201)==1);
        memcpy(s, saved, sizeof s);
    }
    LIVE_CHECK(decide(&range,nullptr,seeds[0])<700 && g_pending[700]);
    LIVE_CHECK(decide(&range,nullptr,seeds[0])<700 && *(uint32_t*)(s+0x9A8)==1);
    queued=(uint32_t*)head[1]; LIVE_CHECK(queued[2]==700 && queued[3]==0 && queued[4]==1);
    LIVE_CHECK(decide(&range,nullptr,seeds[1])<700 && g_pending[701] && *(uint32_t*)(s+0x9A8)==2);
    LIVE_CHECK(decide(&range,nullptr,seeds[2])<700 && !g_pending[702] && *(uint32_t*)(s+0x9A8)==2);
    LIVE_CHECK(((RefCount)0x005A6B00)(s,700)==1 && ((RefCount)0x005A6B00)(s,701)==1);
    forget("cancel queued fixture",true);
    LIVE_CHECK(!g_pending[700] && !g_pending[701] && *(uint32_t*)(s+0x9A8)==0);
    // Cancelling the sole active-load lease schedules its native unload (state 2: loading +D9C,
    // +DA4 its references; 005A7100 at 005A7147..005A717C). Other owners' references remain.
    *(uint32_t*)(s+0xDAC)=2; *(uint32_t*)(s+0xD9C)=702; *(uint32_t*)(s+0xDA4)=1;
    g_pending[702]=1; g_owner=s; forget("cancel active fixture",true);
    queued=(uint32_t*)head[1]; LIVE_CHECK(queued[2]==702 && queued[3]==1 && queued[4]==1);
    head[0]=head[1]=(uint32_t)head; *(uint32_t*)(s+0x9A0)=(uint32_t)(s+0x9AC);
    *(uint32_t*)(s+0x9A4)=*(uint32_t*)(s+0x9A8)=0; *(uint32_t*)(s+0xDA4)=3;
    g_pending[702]=1; g_owner=s; forget("cancel shared active fixture",true);
    LIVE_CHECK(*(uint32_t*)(s+0xDA4)==2 && *(uint32_t*)(s+0x9A8)==0);
    // Native RefCount's zero-ref resident node masks a queued reload. Native
    // Release ignores the active unloading ID, so cancel its queued owner.
    residentHead[0]=residentHead[1]=(uint32_t)node; node[0]=node[1]=(uint32_t)residentHead; node[4]=0;
    *(uint32_t*)(s+0xDAC)=3; *(uint32_t*)(s+0xD9C)=700;
    LIVE_CHECK(((Request)0x005A7860)(s,700)); g_pending[700]=1; g_owner=s;
    LIVE_CHECK(((RefCount)0x005A6B00)(s,700)==0 && *(uint32_t*)(s+0x9A8)==1);
    forget("cancel unloading reload fixture",true);
    LIVE_CHECK(!g_pending[700] && *(uint32_t*)(s+0x9A8)==0 && node[4]==0);
    residentHead[0]=residentHead[1]=(uint32_t)residentHead;
    *(uint32_t*)(s+0xDAC)=0; memcpy(file.choices,choices,sizeof choices);
    // Two models can drain concurrently; neither keeps the other waiting.
    uint32_t node2[5]={}; residentHead[0]=(uint32_t)node2; residentHead[1]=(uint32_t)node;
    node[0]=(uint32_t)residentHead; node[1]=(uint32_t)node2; node[4]=1;
    node2[0]=(uint32_t)node; node2[1]=(uint32_t)residentHead; node2[2]=701; node2[4]=1;
    *(uint32_t*)(s+0x5AC)=2; g_pending[700]=g_pending[701]=1; g_owner=s; file.row.live_cap=1;
    for(uint32_t id:{700u,701u}) {
        for(uint32_t seed=0;seed<10000;++seed) {
            if(((Pick)0x00916870)(&range,seed)!=(int)id) continue;
            LIVE_CHECK(decide(&range,nullptr,seed)==(int)id && retain(s,nullptr,id)); break;
        }
    }
    LIVE_CHECK(g_retiring[700] && g_retiring[701] && node[4]==1 && node2[4]==1);
    LIVE_CHECK(!g_pending[700] && !g_pending[701]);
    // A lifecycle transition (replay restore, set change, owner change) drops
    // only our leases. Served models keep their vehicles' references, so they
    // must stay out of fallback draws: with their flags cleared, every added-
    // group draw fell back to the resident served models (#592 host report).
    uint32_t queuedBefore=*(uint32_t*)(s+0x9A8);
    forget("lifecycle fixture",false);
    LIVE_CHECK(g_retiring[700] && g_retiring[701]);
    {
        uint32_t added=0, reused=0;
        for(uint32_t seed=0;seed<10000;++seed) {
            added += ((Pick)0x00916870)(&range,seed)>=700;
            reused += decide(&range,nullptr,seed)>=700;
        }
        LIVE_CHECK(added>0 && reused==0 && *(uint32_t*)(s+0x9A8)==queuedBefore);
    }
    // A flag clears once its model has left the resident lists.
    g_retiring[702]=1; decide(&range,nullptr,0);
    LIVE_CHECK(!g_retiring[702] && g_retiring[700] && g_retiring[701]);
    // Compare actual replay capture before/after the hook for both leases.
    // No transient model reference may survive restoration.
    trafficHead[0]=trafficHead[1]=(uint32_t)trafficHead;
    forget("replay fixture",false); g_pending[700]=g_pending[701]=1; g_owner=s;
    uint32_t snapshot[156] = {}, captured[157] = {};
    captured[153]=0xAABBCCDD;
    ((Capture)0x0074B7A0)(snapshot,captured);
    LIVE_CHECK(captured[0x33]==2 && captured[0x34]==700 && captured[0x35]==1 && captured[0x37]==1);
    // mod_traffic_init() installs spooler transition guards even without pools.bin.
    const bool guards_preinstalled = !bytes_equal(g_guard_sites[0].address, g_guard_sites[0].bytes, g_guard_sites[0].size);
    LIVE_CHECK(guards_preinstalled);
    if (guards_preinstalled) uninstall_guards();
    *(uint8_t*)0x005A7B63 ^= 1;
    LIVE_CHECK(!install_guards());
    *(uint8_t*)0x005A7B63 ^= 1;
    for (const Site& site : g_guard_sites) LIVE_CHECK(bytes_equal(site.address, site.bytes, site.size));
    LIVE_CHECK(install_guards());
    *(uint8_t*)0x0074B7A0 ^= 1;
    LIVE_CHECK(!install_live_pool());
    for (const Site& site : g_pool_sites) LIVE_CHECK(bytes_equal(site.address, site.bytes, site.size));
    LIVE_CHECK(*(uint32_t*)kSpecRegisterSlot == kSpecRegister);
    *(uint8_t*)0x0074B7A0 ^= 1;
    LIVE_CHECK(install_live_pool());
    ((Capture)0x0074B7A0)(snapshot,captured);
    LIVE_CHECK(captured[0x33]==2 && captured[0x34]==700 && captured[0x35]==0 && node[4]==1);
    LIVE_CHECK(captured[0x36]==701 && captured[0x37]==0 && node2[4]==1);
    LIVE_CHECK(captured[153]==0xAABBCCDD);
    node[4]=2; LIVE_CHECK(capture_refs(s,nullptr,700)==1); node[4]=1;
    memcpy(snapshot+3,captured,153*4);
    ((Clear)0x0074BA20)(snapshot);
    LIVE_CHECK(!g_pending[700] && !g_pending[701] && node[4]==0 && node2[4]==0 && snapshot[2]==2);
    // At the 60-slot admission boundary (005A6FD0), capture Chapter 7's 18
    // traffic IDs and 41 other models. Replay stores them in separate lists
    // (0074B7A0). Give the last model a native owner plus a transient lease.
    {
        uint8_t saved_spool[sizeof s];
        memcpy(saved_spool, s, sizeof s);  // keep the existing two-model reset fixture below
        uint32_t traffic[18][3] = {}, other[41][5] = {};
        auto link = [](uint32_t* sentinel, auto& nodes, uint32_t base) {
            uint32_t* prev = sentinel;
            for (auto& entry : nodes) {
                prev[1] = (uint32_t)entry;
                entry[0] = (uint32_t)prev;
                entry[2] = base++;
                prev = entry;
            }
            prev[1] = (uint32_t)sentinel;
            sentinel[0] = (uint32_t)prev;
        };
        link(trafficHead, traffic, 100);
        link(residentHead, other, 700);
        *(uint32_t*)(s+0xD4)=18; *(uint32_t*)(s+0x5AC)=41;
        for (auto& entry : other) entry[4]=1;
        other[40][4]=2; g_pending[740]=1; g_owner=s;
        head[0]=head[1]=(uint32_t)head; *(uint32_t*)(s+0x9A0)=(uint32_t)(s+0x9AC);
        *(uint32_t*)(s+0x9A4)=*(uint32_t*)(s+0x9A8)=0;
        // An unrelated unload defers traffic I/O (005A79F0 still copies the requested IDs).
        *(uint32_t*)(s+0xDAC)=3; *(uint32_t*)(s+0xD9C)=999;
        snapshot[2]=0;
        ((Capture)0x0074B7A0)(snapshot,captured);
        LIVE_CHECK(captured[0]==18 && captured[0x33]==41 && captured[153]==0xAABBCCDD);
        memcpy(snapshot+3,captured,153*4);
        ((Clear)0x0074BA20)(snapshot);
        LIVE_CHECK(!g_pending[740] && snapshot[2]==2 && *(uint32_t*)(s+0xC8)==18);
        for (uint32_t i=0; i<18; i++) LIVE_CHECK(((uint32_t*)s)[i]==100+i);
        for (uint32_t i=0; i<41; i++) LIVE_CHECK(((RefCount)0x005A6B00)(s,700+i)==1);
        memcpy(s, saved_spool, sizeof s);
    }
    // Replay listener (+E68) suppression: live-pool prefetch Request and lease
    // Release (retain handoff, forget cancel, release_specless) must not record
    // stream events, while real vehicle Request (008D1475) and Release
    // (005A78D0) still notify the replay listener.
    {
        uint8_t saved_spool[sizeof s];
        memcpy(saved_spool, s, sizeof s);
        static uint32_t listener_req, listener_rel;
        listener_req = listener_rel = 0;
        struct FakeListener {
            void** vtbl;
            static void __fastcall on_traffic(void*, void*, void*, uint32_t) {}
            static void __fastcall on_req(void*, void*, uint32_t) { ++listener_req; }
            static void __fastcall on_rel(void*, void*, uint32_t) { ++listener_rel; }
            static void __fastcall on_forced(void*, void*, uint32_t) {}
        };
        static void* vtbl[5] = {nullptr, (void*)FakeListener::on_traffic, (void*)FakeListener::on_req,
                                (void*)FakeListener::on_rel, (void*)FakeListener::on_forced};
        FakeListener listener = {vtbl};
        *(void**)(s + kReplayListener) = &listener;
        residentHead[0] = residentHead[1] = (uint32_t)residentHead;
        *(uint32_t*)(s + 0x5AC) = 0;
        head[0] = head[1] = (uint32_t)head;
        *(uint32_t*)(s + 0x9A0) = (uint32_t)(s + 0x9AC);
        *(uint32_t*)(s + 0x9A4) = *(uint32_t*)(s + 0x9A8) = 0;
        *(uint32_t*)(s + 0xDAC) = 0;
        file.row.live_cap = 2;
        memset(g_retiring, 0, sizeof g_retiring);
        // 1. decide() prefetch Request(700): 0 listener Request events.
        LIVE_CHECK(decide(&range, nullptr, seeds[0]) < 700 && g_pending[700]);
        LIVE_CHECK(listener_req == 0 && listener_rel == 0 && *(void**)(s + kReplayListener) == &listener);
        // 2. forget() cancels prefetch lease: 0 listener Release events.
        forget("listener cancel fixture", true);
        LIVE_CHECK(!g_pending[700] && listener_req == 0 && listener_rel == 0);
        // 3. retain() on resident prefetched model: 1 real Request, 0 Release (handoff quiet).
        uint32_t* rnode = (uint32_t*)(s + 0x5B0);
        residentHead[0] = residentHead[1] = (uint32_t)rnode;
        rnode[0] = rnode[1] = (uint32_t)residentHead; rnode[2] = 700; rnode[4] = 1;
        *(uint32_t*)(s + 0x5AC) = 1;
        g_pending[700] = 1; g_owner = s;
        LIVE_CHECK(retain(s, nullptr, 700));
        LIVE_CHECK(!g_pending[700] && rnode[4] == 1 && listener_req == 1 && listener_rel == 0);
        // 4. Native vehicle destroy Release(700): 1 real Release event.
        ((Release)0x005A78D0)(s, 700);
        LIVE_CHECK(rnode[4] == 0 && listener_req == 1 && listener_rel == 1);
        // 5. release_specless() cancels lease quietly: 0 additional Release events.
        rnode[4] = 1; g_pending[700] = 1; g_spec_failed[700] = 1; g_owner = s;
        head[0] = head[1] = (uint32_t)head;
        *(uint32_t*)(s + 0x9A0) = (uint32_t)(s + 0x9AC);
        *(uint32_t*)(s + 0x9A4) = *(uint32_t*)(s + 0x9A8) = 0;
        release_specless(s);
        LIVE_CHECK(!g_pending[700] && !g_spec_failed[700] && rnode[4] == 0 && listener_rel == 1);
        LIVE_CHECK(*(void**)(s + kReplayListener) == &listener);
        memcpy(s, saved_spool, sizeof s);
    }
    // Replay restore +9A0 50-node overflow pre-drain: 35 current resident
    // models (100..134) + 35 disjoint saved models (200..234) = 70 ops > 50.
    // 0074BA20 must pre-drain the 35 disjoint models first and leave [self+8]=1
    // without overflowing +9A0 into sentinel +D94 / low_spool +DA8, then
    // 0074BB40 (UpdateRestore) re-enters 0074BA20 once idle and queues all 35.
    {
        uint8_t saved_spool[sizeof s];
        memcpy(saved_spool, s, sizeof s);
        trafficHead[0] = trafficHead[1] = (uint32_t)trafficHead;
        *(uint32_t*)(s + 0xD4) = 0;
        *(uint32_t*)(s + 0xC8) = 0;
        uint32_t* prev = residentHead;
        for (uint32_t i = 0; i < 35; ++i) {
            uint32_t* entry = (uint32_t*)(s + 0x5B0 + 20 * i);
            entry[0] = (uint32_t)prev;
            entry[1] = (uint32_t)residentHead;
            entry[2] = 100 + i;
            entry[4] = 1;
            prev[1] = (uint32_t)entry;
            residentHead[0] = (uint32_t)entry;
            prev = entry;
        }
        *(uint32_t*)(s + 0x5A4) = (uint32_t)(s + 0x5B0 + 20 * 35);
        *(uint32_t*)(s + 0x5A8) = 0;
        *(uint32_t*)(s + 0x5AC) = 35;
        head[0] = head[1] = (uint32_t)head;
        *(uint32_t*)(s + 0x9A0) = (uint32_t)(s + 0x9AC);
        *(uint32_t*)(s + 0x9A4) = *(uint32_t*)(s + 0x9A8) = 0;
        *(uint32_t*)(s + 0xDA8) = 0x55AA1234u;  // canary in low_spool
        *(uint32_t*)(s + 0xDAC) = 0;
        *(uint32_t*)(s + 0xDC4) = 1;
        uint32_t snap_ovf[156] = {};
        snap_ovf[0x36] = 35;  // +0xD8 saved_nontraffic_count
        for (uint32_t i = 0; i < 35; ++i) {
            snap_ovf[0x37 + i * 2] = 200 + i;
            snap_ovf[0x37 + i * 2 + 1] = 1;
        }
        snap_ovf[0x9B] = 0xFFFFFFFFu;  // +0x26C forced_id = -1
        // Phase 1: 0074BA20 pre-drains the 35 disjoint current models only.
        ((Clear)0x0074BA20)(snap_ovf);
        LIVE_CHECK(snap_ovf[2] == 1 && *(uint32_t*)(s + 0x9A8) == 35);
        LIVE_CHECK(*(uint32_t*)(s + 0xDA8) == 0x55AA1234u);
        for (uint32_t i = 0; i < 35; ++i) LIVE_CHECK(((RefCount)0x005A6B00)(s, 100 + i) == 0);
        // Simulate TrafficSpooler draining those 35 unloads to idle.
        residentHead[0] = residentHead[1] = (uint32_t)residentHead;
        *(uint32_t*)(s + 0x5A4) = (uint32_t)(s + 0x5B0);
        *(uint32_t*)(s + 0x5A8) = *(uint32_t*)(s + 0x5AC) = 0;
        head[0] = head[1] = (uint32_t)head;
        *(uint32_t*)(s + 0x9A0) = (uint32_t)(s + 0x9AC);
        *(uint32_t*)(s + 0x9A4) = *(uint32_t*)(s + 0x9A8) = 0;
        *(uint32_t*)(s + 0xDAC) = 0;
        // Phase 2: real 0074BB40 (UpdateRestore) sees spooler idle and re-enters 0074BA20.
        ((Clear)0x0074BB40)(snap_ovf);
        LIVE_CHECK(snap_ovf[2] == 2 && *(uint32_t*)(s + 0x9A8) == 35);
        LIVE_CHECK(*(uint32_t*)(s + 0xDA8) == 0x55AA1234u);
        for (uint32_t i = 0; i < 35; ++i) LIVE_CHECK(((RefCount)0x005A6B00)(s, 200 + i) == 1);
        memcpy(s, saved_spool, sizeof s);
    }
    // Finish an unload after its resident node has already gone (005A7C62),
    // and defer RequestTrafficVehicles (005A7A39) while +9A8 > 0. DB4
    // matches the active ID to take 005A7C0B without a disk operation.
    {
        uint8_t saved_spool[sizeof s];
        memcpy(saved_spool, s, sizeof s);
        head[0]=head[1]=(uint32_t)head; *(uint32_t*)(s+0x9A0)=(uint32_t)(s+0x9AC);
        *(uint32_t*)(s+0x9A4)=*(uint32_t*)(s+0x9A8)=0;
        *(uint32_t*)(s+0xC8)=0;
        uint32_t* only = (uint32_t*)(s+0x5B0);
        residentHead[0]=residentHead[1]=(uint32_t)only;
        only[0]=only[1]=(uint32_t)residentHead; only[2]=639; only[4]=1;
        *(uint32_t*)(s+0x5A4)=(uint32_t)(only+5);
        *(uint32_t*)(s+0x5AC)=1;
        *(uint32_t*)(s+0xDC4)=0;
        for (uint32_t id : {200u, 639u}) {
            *(uint32_t*)(s+0xDAC)=kStateUnloading;
            *(uint32_t*)(s+0xD9C)=*(uint32_t*)(s+0xDB0)=*(uint32_t*)(s+0xDB4)=id;
            if (id==639) only[4]=0;
            ((Clear)0x005A7B80)(s);
            LIVE_CHECK(*(uint32_t*)(s+0xDAC)==0);
            if (id==200) {
                LIVE_CHECK(*(uint32_t*)(s+0x5AC)==1 && only[1]==(uint32_t)residentHead &&
                           *(uint32_t*)(s+0x5A4)==(uint32_t)(only+5));
                uint32_t snap2[156] = {}, cap2[157] = {};
                cap2[153]=0xAABBCCDD;
                ((Capture)0x0074B7A0)(snap2,cap2);
                LIVE_CHECK(cap2[0x33]==1 && cap2[0x34]==639 && cap2[0x35]==1 &&
                           cap2[153]==0xAABBCCDD);
                if (only[1]!=(uint32_t)residentHead) break;
            } else {
                LIVE_CHECK(*(uint32_t*)(s+0x5AC)==0 && residentHead[1]==(uint32_t)residentHead &&
                           *(uint32_t*)(s+0x5A4)==(uint32_t)only);
            }
        }
        // RequestTrafficVehicles while state == 0 and +9A8 > 0 must defer
        // 005A7490 so queued unloads drain before +5A4 overlap removal.
        residentHead[0]=residentHead[1]=(uint32_t)only;
        only[0]=only[1]=(uint32_t)residentHead; only[2]=639; only[4]=1;
        *(uint32_t*)(s+0x5A4)=(uint32_t)(only+5);
        *(uint32_t*)(s+0x5AC)=1;
        *(uint32_t*)(s+0xDAC)=0;
        *(uint32_t*)(s+0xDC4)=1;
        ((Release)0x005A78D0)(s,639);
        LIVE_CHECK(*(uint32_t*)(s+0xDAC)==0 && *(uint32_t*)(s+0x9A8)==1);
        uint32_t newSet[1] = {639};
        ((RequestTraffic)0x005A79F0)(s, newSet, 1);
        LIVE_CHECK(*(uint32_t*)(s+0xDAC)==0 && *(uint32_t*)(s+0xC8)==1 && *(uint32_t*)s==639 &&
                   *(uint32_t*)(s+0x5AC)==1 && *(uint32_t*)(s+0x9A8)==1);
        memcpy(s, saved_spool, sizeof s);
    }
    // Issue #584: live vehicles owning a model in +330 must not have their model
    // unloaded by ApplyTrafficList (005A7490) on a traffic set switch, and a
    // round-trip back to a set containing that retained tag-1 model must
    // re-adopt it into +330 without hitting the int3 at 005A759B.
    {
        uint8_t saved_spool[sizeof s];
        memcpy(saved_spool, s, sizeof s);
        memset(&g_low_spool, 0, sizeof g_low_spool);
        struct Stub { uint32_t va; void* fn; uint8_t saved[5]; } stubs[] = {
            {0x0059CFC0, (void*)fixture_loaded, {}},
            {0x0059CD20, (void*)fixture_tag, {}},
            {0x0059DB40, (void*)fixture_load, {}},
            {0x0059DB20, (void*)fixture_unload, {}},
            {0x0059DB60, (void*)fixture_retag, {}},
            {0x005A8660, (void*)fixture_lod_unload, {}},
        };
        for (Stub& st : stubs) {
            memcpy(st.saved, (void*)st.va, 5);
            LIVE_CHECK(patch_jmp(st.va, st.fn, 5, st.saved));
        }
        uint8_t dummy_low[8] = {}, dummy_lod[8] = {};
        void* savedLod = *(void**)(e + 0x218);
        *(void**)(e + 0x218) = dummy_lod;
        // Initialise a clean spooler matching 005A6D20's list headers without
        // invoking Lua/factory registration at 005A6E59, and test reset via clear.
        memset(s, 0, sizeof s);
        *(uint32_t*)(s + 0xCC) = (uint32_t)(s + 0xD8);
        ((uint32_t*)(s + 0x330))[0] = ((uint32_t*)(s + 0x330))[1] = (uint32_t)(s + 0x330);
        *(uint32_t*)(s + 0x338) = (uint32_t)(s + 0x344);
        ((uint32_t*)(s + 0x59C))[0] = ((uint32_t*)(s + 0x59C))[1] = (uint32_t)(s + 0x59C);
        *(uint32_t*)(s + 0x5A4) = (uint32_t)(s + 0x5B0);
        ((uint32_t*)(s + 0x998))[0] = ((uint32_t*)(s + 0x998))[1] = (uint32_t)(s + 0x998);
        *(uint32_t*)(s + 0x9A0) = (uint32_t)(s + 0x9AC);
        ((uint32_t*)(s + 0xD94))[0] = ((uint32_t*)(s + 0xD94))[1] = (uint32_t)(s + 0xD94);
        *(int*)(s + 0xDB0) = *(int*)(s + 0xDB4) = *(int*)(s + 0xDB8) = *(int*)(s + 0xDBC) = *(int*)(s + 0xDC0) = -1;
        *(void**)(s + 0xDA8) = dummy_low;
        *(uint32_t*)(s + 0xDAC) = 0;
        *(uint32_t*)(s + 0xDC4) = 1;
        reset_traffic_refs(s);
        // Initial traffic set {10, 20, 30}: all three load with traffic tag 1.
        uint32_t setA[3] = {10, 20, 30};
        ((RequestTraffic)0x005A79F0)(s, setA, 3);
        LIVE_CHECK(*(uint32_t*)(s + 0xD4) == 3 && in_traffic_list(s, 10) && in_traffic_list(s, 20) &&
                   in_traffic_list(s, 30));
        LIVE_CHECK(g_low_spool.loaded[10] && g_low_spool.tag[10] == 1 && g_low_spool.loaded[20] &&
                   g_low_spool.loaded[30]);
        *(uint32_t*)(s + 0xDAC) = 0;
        // Spawn vehicles: two on model 10 (retiring), one on model 20 (kept),
        // one spawned & destroyed on model 30 (net 0 refs, retiring).
        LIVE_CHECK(((Request)0x005A7860)(s, 10));
        LIVE_CHECK(((Request)0x005A7860)(s, 10));
        LIVE_CHECK(((Request)0x005A7860)(s, 20));
        LIVE_CHECK(((Request)0x005A7860)(s, 30));
        ((Release)0x005A78D0)(s, 30);
        LIVE_CHECK(g_traffic_refs[10] == 2 && g_traffic_refs[20] == 1 && g_traffic_refs[30] == 0);
        // Also place a native non-traffic model 40 (tag 0, refcount 2) in +5A4.
        g_low_spool.loaded[40] = 1; g_low_spool.tag[40] = 0;
        uint32_t entry40[3] = {40, 0, 2};
        ((InsertNode)0x005A7E30)(s + 0x5A4, entry40);
        // Switch to Epilogue-like set {20, 40, 50}:
        //   - 10 leaves +330 with 2 live refs -> moved to +5A4 (refcount 2), NOT unloaded!
        //   - 30 leaves +330 with 0 live refs -> unloaded normally!
        //   - 20 stays in +330 -> g_traffic_refs[20] stays 1!
        //   - 40 enters +330 from +5A4 (tag 0) -> retagged 0->1, stripped from +5A4, g_traffic_refs[40] == 2!
        //   - 50 loads fresh with tag 1.
        uint32_t setB[3] = {20, 40, 50};
        ((RequestTraffic)0x005A79F0)(s, setB, 3);
        *(uint32_t*)(s + 0xDAC) = 0;
        LIVE_CHECK(!in_traffic_list(s, 10) && !in_traffic_list(s, 30));
        LIVE_CHECK(in_traffic_list(s, 20) && in_traffic_list(s, 40) && in_traffic_list(s, 50));
        LIVE_CHECK(g_low_spool.loaded[10] && g_low_spool.unload_calls[10] == 0 && g_low_spool.lod_unloads[10] == 0);
        LIVE_CHECK(!g_low_spool.loaded[30] && g_low_spool.unload_calls[30] == 1 && g_low_spool.lod_unloads[30] == 1);
        LIVE_CHECK(((RefCount)0x005A6B00)(s, 10) == 2 && g_traffic_refs[10] == 0);
        LIVE_CHECK(g_traffic_refs[20] == 1 && g_traffic_refs[40] == 2 && !find_nontraffic(s, 40));
        LIVE_CHECK(g_low_spool.tag[40] == 1 && g_low_spool.retag_calls[40] == 1 && g_low_spool.loaded[50]);
        // Round-trip BACK to {10, 20} while model 10 is still in +5A4 with tag 1 and 2 live refs,
        // and model 40 (originally tag 0, now tag 1 in +330 with 2 live refs) retires!
        // Must NOT hit int3 at 005A759B for 10, must preserve 40 in +5A4 with refcount 2,
        // and must unload 50 (0 refs).
        uint32_t setC[2] = {10, 20};
        ((RequestTraffic)0x005A79F0)(s, setC, 2);
        *(uint32_t*)(s + 0xDAC) = 0;
        LIVE_CHECK(in_traffic_list(s, 10) && !find_nontraffic(s, 10) && g_traffic_refs[10] == 2);
        LIVE_CHECK(g_low_spool.loaded[10] && g_low_spool.unload_calls[10] == 0);
        LIVE_CHECK(!in_traffic_list(s, 40) && ((RefCount)0x005A6B00)(s, 40) == 2 && g_low_spool.loaded[40]);
        LIVE_CHECK(!g_low_spool.loaded[50] && g_low_spool.unload_calls[50] == 1);
        // Deferred path (005A7A50 -> 005A7B63 jmp apply_traffic_set): switch to {20}
        // while a non-traffic release of 40 (x2) is queued, then drain via 005A7A50.
        ((Release)0x005A78D0)(s, 40);
        LIVE_CHECK(((RefCount)0x005A6B00)(s, 40) == 1 && *(uint32_t*)(s + 0x9A8) == 0);
        ((Release)0x005A78D0)(s, 40);
        LIVE_CHECK(((RefCount)0x005A6B00)(s, 40) == 0 && *(uint32_t*)(s + 0x9A8) == 1);
        uint32_t setD[1] = {20};
        ((RequestTraffic)0x005A79F0)(s, setD, 1);
        // Deferred because +9A8 == 1; 10 still in +330 until queue drains.
        LIVE_CHECK(*(uint32_t*)(s + 0xC8) == 1 && in_traffic_list(s, 10));
        // Clear the queued op and invoke 005A7A50 -> 005A7B63 to verify the PopQueue tail-jump path!
        *(uint32_t*)(s + 0x9A8) = 0;
        ((uint32_t*)(s + 0xD94))[0] = ((uint32_t*)(s + 0xD94))[1] = (uint32_t)(s + 0xD94);
        ((Clear)0x005A7A50)(s);
        *(uint32_t*)(s + 0xDAC) = 0;
        LIVE_CHECK(!in_traffic_list(s, 10) && ((RefCount)0x005A6B00)(s, 10) == 2 && g_low_spool.loaded[10]);
        // Releasing both remaining vehicles on model 10 queues native unload in +9A0.
        ((Release)0x005A78D0)(s, 10);
        LIVE_CHECK(((RefCount)0x005A6B00)(s, 10) == 1 && *(uint32_t*)(s + 0x9A8) == 0);
        ((Release)0x005A78D0)(s, 10);
        LIVE_CHECK(((RefCount)0x005A6B00)(s, 10) == 0 && *(uint32_t*)(s + 0x9A8) == 1);
        uint32_t* unloadOp = *(uint32_t**)(s + 0xD98);
        LIVE_CHECK(unloadOp[2] == 10 && unloadOp[3] == 1 && unloadOp[4] == 1);
        // Clear resets g_traffic_refs.
        LIVE_CHECK(g_traffic_refs[20] == 1);
        // Drain the queued unload op from model 10 so the next traffic switch runs immediately.
        *(uint32_t*)(s + 0x9A8) = 0;
        ((uint32_t*)(s + 0xD94))[0] = ((uint32_t*)(s + 0xD94))[1] = (uint32_t)(s + 0xD94);
        // When +5A4 is full (count == kNodes), a retiring traffic model with live refs
        // cannot be moved to +5A4 and is unloaded by 005A7490; its g_traffic_refs must
        // be reset to 0 so re-entering a later traffic set never leaks a slot (#1084).
        uint32_t saved_5ac = *(uint32_t*)(s + 0x5AC);
        *(uint32_t*)(s + 0x5AC) = kNodes;
        uint32_t setEmpty[1] = {60};
        ((RequestTraffic)0x005A79F0)(s, setEmpty, 1);
        *(uint32_t*)(s + 0xDAC) = 0;
        LIVE_CHECK(!in_traffic_list(s, 20) && g_traffic_refs[20] == 0);
        *(uint32_t*)(s + 0x5AC) = saved_5ac;
        LIVE_CHECK(((Request)0x005A7860)(s, 60));
        LIVE_CHECK(g_traffic_refs[60] == 1);
        ((Clear)0x005A7360)(s);
        LIVE_CHECK(g_traffic_refs[60] == 0);
        // 005A6F20 (IsRequestedOrLoaded) sentinel bug fix (005A6F9C cmp eax, edx):
        // when absent from +330/+5A4/+9A0 with current_op (+DA0) == 0, must return
        // false (vanilla 3B C6 returned true and deadlocked 007551CC); when active
        // load (state==2, +D9C==id), must return true even if +DA0 != 0.
        {
            using IsReq = bool(__thiscall*)(void*, uint32_t);
            uint8_t rs[0x1000] = {};
            for (uint32_t off : {0x330u, 0x998u, 0xD94u}) {
                uint32_t* h = (uint32_t*)(rs + off);
                h[0] = h[1] = (uint32_t)h;
            }
            *(uint32_t*)(rs + 0x9A0) = (uint32_t)(rs + 0x9AC);
            *(void**)(rs + 0xDA8) = &g_low_spool;
            *(uint32_t*)(rs + 0xDAC) = 0;
            *(uint32_t*)(rs + 0xDA0) = 0;  // last op was LOAD
            LIVE_CHECK(!((IsReq)0x005A6F20)(rs, 856));
            // Active load (state == 2, +D9C == 856) reaches 005A6FAF and returns true.
            *(uint32_t*)(rs + 0xDAC) = 2;
            *(uint32_t*)(rs + 0xD9C) = 856;
            *(uint32_t*)(rs + 0xDA0) = 1;
            LIVE_CHECK(((IsReq)0x005A6F20)(rs, 856));
            LIVE_CHECK(!((IsReq)0x005A6F20)(rs, 857));
            // Queued load (op == 0) -> true; queued unload (op == 1) -> false.
            *(uint32_t*)(rs + 0xDAC) = 0;
            uint32_t qLoad[3] = {857, 0, 1};
            uint32_t qUnload[3] = {858, 1, 1};
            ((InsertNode)0x005A7E30)(rs + 0x9A0, qLoad);
            ((InsertNode)0x005A7E30)(rs + 0x9A0, qUnload);
            LIVE_CHECK(((IsReq)0x005A6F20)(rs, 857));
            LIVE_CHECK(!((IsReq)0x005A6F20)(rs, 858));
            LIVE_CHECK(!((IsReq)0x005A6F20)(rs, 859));
        }
        *(void**)(e + 0x218) = savedLod;
        for (const Stub& st : stubs) LIVE_CHECK(patch_bytes(st.va, st.saved, 5));
        memcpy(s, saved_spool, sizeof s);
        reset_traffic_refs(nullptr);
    }
    // Execute the real spawn prologue and failure epilogue, proving the
    // no-ready-model path balances its four stack arguments and out pointer.
    using Spawn = uint32_t*(__thiscall*)(void*,uint32_t*,uint32_t,const Range*,int);
    g_force_skip=true; uint32_t out=0xDEADBEEF;
    LIVE_CHECK(((Spawn)0x0077ADA0)(tm,&out,42,&range,0)==&out && out==0);
    g_force_skip=false;
    g_pending[700]=g_pending[701]=1; g_owner=s; ((Clear)0x005A7360)(s);
    LIVE_CHECK(!g_pending[700] && !g_pending[701] && *(uint32_t*)(s+0xDAC)==5);
    // Native reset unloads the models; the flags clear once decide() sees them gone.
    g_retiring[700]=g_retiring[701]=1; ((Clear)0x005A7360)(s);
    LIVE_CHECK(g_retiring[700] && g_retiring[701]);
    memset(g_retiring,0,sizeof g_retiring);
    LIVE_CHECK(*(uint32_t*)kSpecRegisterSlot==(uint32_t)(uintptr_t)spec_register);
    uninstall_live_pool();
    uninstall_guards();
    for (const Site& site : g_pool_sites) LIVE_CHECK(bytes_equal(site.address, site.bytes, site.size));
    for (const Site& site : g_guard_sites) LIVE_CHECK(bytes_equal(site.address, site.bytes, site.size));
    LIVE_CHECK(*(uint32_t*)kSpecRegisterSlot==kSpecRegister);
    if (guards_preinstalled) LIVE_CHECK(install_guards());
    *(void**)kSpecAllocator=savedAllocator;
    LIVE_CHECK(patch_bytes(0x0059C620,existsBytes,5));
    LIVE_CHECK(patch_bytes(0x0059C5C0,capacityBytes,5));
    *(void**)dsf_addr::kEngine=savedEngine; *(void**)0x016DA940=savedPairs; free(tm);
    g_header=nullptr; g_rows=nullptr; g_pairs=nullptr; g_thread=0; g_unique=0; g_fixture_slots=0; g_logged_slots=0;
    memset(g_packages,0,sizeof g_packages); memset(g_valid,0,sizeof g_valid); memset(g_seen,0,sizeof g_seen);
    printf("live-pool native fixture: %d failures\n",failures);
    return failures;
#undef LIVE_CHECK
}
#endif  // DSF_OFFLINE_TEST
