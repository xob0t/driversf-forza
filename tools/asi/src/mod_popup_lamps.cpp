// Pop-up / hidden headlamp controller (issue #122).
//
// Two data-derived modes, both driven by [vehicle + 0x12E0] + 0x220 bit 0
// (Headlights, written by 008E7AD0):
//
// 1. Animated pods/covers (FH1 GR2 clips, UPVH animation kind 0x4C48 "HL"):
//    0087D540 updates panel triggers for every active vehicle when header+0x2E > 0
//    (0087D693) and calls the beacon update (0087B920) at 0087D7F3. Wrapping that
//    call dispatches the native panel animator 00876F20 once per Headlights edge.
//    All state lives in DSF's hinge state pool ([vehicle + 0xC08], stride 0x8C).
//
// 2. Static mesh-pair swap (FM4 <base>down / <base>up, UPVH kind 0x4C53 "LS"):
//    Both DOWN (vmask 0xFFFF) and UP (vmask 0x0000) are bodyless, hinge-less
//    children of front structure (role 37). 0088CD83 skips vmask == 0 so UP's bit
//    starts 0 in [vehicle + 0x1300] (graceful closed fallback without this ASI).
//    0087A8E0 (called at 0087DAAF and 0087DD36) copies the 64-bit panel visibility
//    mask from [vehicle + 0x1300] into the render snapshot [vehicle + 0x850 + 0xA0],
//    which both the normal (008A3D6E) and clean (008A456B) matrix loops test via
//    1ULL << record.model, zeroing hidden matrices via 0049A440. Wrapping both
//    0087A8E0 call sites swaps DOWN/UP bits in the snapshot mask only, leaving
//    [vehicle + 0x1300] intact so is_damaged() (008E63B0), clean exterior rendering,
//    resets (008E6360), and detachment state are completely preserved.
#include "patch.h"

namespace {

using Byte = uint8_t;
using BeaconUpdateFn = void(__thiscall*)(Byte*);
using PanelDispatchFn = uint16_t(__thiscall*)(Byte*, int, int, int, int, int);
using RenderSnapFn = void(__thiscall*)(
    Byte*, uint32_t, uint32_t, uint32_t, uint32_t, uint32_t, uint32_t, uint32_t, uint32_t);

constexpr uint32_t kCallSite = 0x0087D7F3;
constexpr uint32_t kBeaconUpdate = 0x0087B920;
constexpr uint32_t kPanelDispatch = 0x00876F20;
constexpr Byte kOriginalCall[5] = {0xE8, 0x28, 0xE1, 0xFF, 0xFF};

constexpr uint32_t kSnapCallMain = 0x0087DAAF;
constexpr uint32_t kSnapCallQueue = 0x0087DD36;
constexpr uint32_t kRenderSnap = 0x0087A8E0;
constexpr Byte kOriginalSnapMain[5] = {0xE8, 0x2C, 0xCE, 0xFF, 0xFF};
constexpr Byte kOriginalSnapQueue[5] = {0xE8, 0xA5, 0xCB, 0xFF, 0xFF};

// 008A3410 builds g_v4PerPanelData[64] (called from 0087DB6B main thread and
// 008A21C1 render thread). It zero-fills all 64 slots to (0,0,0,0), then when
// snapshot[+0x18C] == 0 (non-clean: any damage or displaced hinge such as a
// raised 0x4C48 pop-up headlamp) loops over UPVH records and writes
// (0,0,0,500.5f) for undamaged body >= 0 records, but skips body == -1 records
// at 008A353B. In Vehicles_Functions.hlsl UnpackData_VS, data.w == 0 unpacks
// damage.x = +0.5*x and damage.y = 2 - x (instead of 0 and 2 for 500.5f),
// causing fake left-side (+x > 0) scratch/bare-metal bleed on bodyless panels
// (pop-up headlamps, active aero, hubs/calipers; issue #916).
using PanelDataBuildFn = void(__cdecl*)(
    const Byte* snapshot,
    const Byte* veh_visual,
    float* out_panel_data,
    uint32_t panel_count,
    float* out_wheel_data,
    uint32_t wheel_count,
    const Byte* upvh_header,
    const int32_t* traversal_list,
    const void* body_state_ptrs);

constexpr uint32_t kPanelDataCallMain = 0x0087DB6B;
constexpr uint32_t kPanelDataCallRender = 0x008A21C1;
constexpr uint32_t kPanelDataBuild = 0x008A3410;
constexpr Byte kOriginalPanelDataMain[5] = {0xE8, 0xA0, 0x58, 0x02, 0x00};
constexpr Byte kOriginalPanelDataRender[5] = {0xE8, 0x4A, 0x12, 0x00, 0x00};
constexpr float kNeutralPanelDataW = 500.5f;  // Driver.exe [0x00E39B88] / 008A3636..008A3675

// Private 16-bit descriptor kinds ("HL" animated, "LS" static mesh-pair swap),
// matching panel_animation.POPUP_HEADLAMP and panel_animation.POPUP_SWAP.
// Outside stock kinds 0..4: ignored by 00876C70 (wing audio), 0087D310 (tow),
// and 0088EF71 (rotating beacon), and safely inert if this module is absent.
constexpr uint16_t kPopupKind = 0x4C48;
constexpr uint16_t kPopupSwapKind = 0x4C53;
constexpr int kMaxHinges = 32;  // 0089A850 initialises 32 states of stride 0x8C
constexpr int kMaxModels = 64;  // 008A3D6E / 008A456B test 64-bit mask (1ULL << model)
constexpr int kSnapshotMaskOffset = 0x850 + 0xA0;  // 0087ABCC / 0087ABD5

template <class T>
inline T read_field(const Byte* base, int offset)
{
    return *reinterpret_cast<const T*>(base + offset);
}

bool record_has_kind(const Byte* rec, const Byte* descriptors, uint16_t desc_count, uint16_t want_kind)
{
    const uint8_t first = rec[0x28];
    const uint8_t count = rec[0x29];
    if (first == 0xFF || count == 0) return false;
    const unsigned end = static_cast<unsigned>(first) + static_cast<unsigned>(count);
    const unsigned limit = end < desc_count ? end : desc_count;
    for (unsigned d = first; d < limit; ++d) {
        if (read_field<uint16_t>(descriptors, static_cast<int>(d * 16)) == want_kind) return true;
    }
    return false;
}

bool has_descriptor_kind(const Byte* descriptors, uint16_t desc_count, uint16_t want_kind)
{
    for (uint16_t d = 0; d < desc_count; ++d) {
        if (read_field<uint16_t>(descriptors, static_cast<int>(d * 16)) == want_kind) return true;
    }
    return false;
}

bool panel_body_detached(const Byte* rec, const Byte* bodies, uint8_t body_count)
{
    if (!bodies) return false;
    const int16_t body = read_field<int16_t>(rec, 0x1E);
    if (body < 0 || body >= body_count) return false;
    // 00878A38..00878A4A: body state array has stride 0x3C, state word at +0x2C
    // (>= 1 means dangling/detached, overriding hinge matrix via 00899CA0).
    return read_field<int16_t>(bodies, static_cast<int>(body) * 0x3C + 0x2C) >= 1;
}

void update_popup_lamps(Byte* vehicle)
{
    if (!vehicle) return;
    const Byte* lights = read_field<const Byte*>(vehicle, 0x12E0);
    const Byte* spec = read_field<const Byte*>(vehicle, 0xAA4);
    const Byte* header = read_field<const Byte*>(vehicle, 0xAA8);
    const Byte* records = read_field<const Byte*>(vehicle, 0xAAC);
    const int32_t* hinge_records = read_field<const int32_t*>(vehicle, 0xAD0);
    if (!lights || !spec || !header || !records || !hinge_records) return;

    const uint16_t desc_count = read_field<uint16_t>(header, 0x2E);
    const uint8_t raw_hinges = header[0x2A];
    const uint8_t body_count = header[0x2B];
    const uint32_t record_count = read_field<uint32_t>(header, 0x10);
    const Byte* descriptors = read_field<const Byte*>(spec, 0x4884);
    if (desc_count == 0 || raw_hinges == 0 || !descriptors) return;

    // Fast path: vehicles without any kPopupKind descriptor return immediately.
    if (!has_descriptor_kind(descriptors, desc_count, kPopupKind)) return;

    const bool want_open = (read_field<uint32_t>(lights, 0x220) & 1u) != 0;
    const Byte* states = read_field<const Byte*>(vehicle, 0xC08);
    const Byte* bodies = read_field<const Byte*>(vehicle, 0xC04);
    const int hinge_count = raw_hinges < kMaxHinges ? static_cast<int>(raw_hinges) : kMaxHinges;

    bool need_dispatch = false;
    for (int i = 0; i < hinge_count; ++i) {
        const int32_t rec_idx = hinge_records[i];
        if (rec_idx < 0 || static_cast<uint32_t>(rec_idx) >= record_count) continue;
        const Byte* rec = records + rec_idx * 0x50;
        if (!record_has_kind(rec, descriptors, desc_count, kPopupKind)) continue;
        if (panel_body_detached(rec, bodies, body_count)) continue;

        bool deployed = false;
        if (states) {
            const Byte* st = states + i * 0x8C;
            const int8_t dir = read_field<int8_t>(st, 0x87);
            // In-flight direction (+1 opening, -1 closing) dominates during
            // reversals; at rest (dir == 0), +0x84 is 1 at identity/closed
            // (0089A850, 0089A7FA) and 0 when displaced/open (0089A354).
            deployed = dir != 0 ? (dir > 0) : (st[0x84] == 0);
        }
        if (deployed != want_open) {
            need_dispatch = true;
            break;
        }
    }

    if (need_dispatch) {
        // Queue=0, flag4=0, flag5=0 (same as forward speed call at 0087D6C4):
        // reverses cleanly from current elapsed if in flight (00899DF9), and
        // skips kind-2 body capture side effects (0087705F).
        reinterpret_cast<PanelDispatchFn>(kPanelDispatch)(vehicle, kPopupKind, want_open ? 0 : 1, 0, 0, 0);
    }
}

void apply_popup_visibility(Byte* vehicle)
{
    if (!vehicle) return;
    const Byte* lights = read_field<const Byte*>(vehicle, 0x12E0);
    const Byte* damage = read_field<const Byte*>(vehicle, 0x1300);
    const Byte* spec = read_field<const Byte*>(vehicle, 0xAA4);
    const Byte* header = read_field<const Byte*>(vehicle, 0xAA8);
    const Byte* records = read_field<const Byte*>(vehicle, 0xAAC);
    if (!lights || !damage || !spec || !header || !records) return;

    const uint16_t desc_count = read_field<uint16_t>(header, 0x2E);
    const uint32_t record_count = read_field<uint32_t>(header, 0x10);
    const Byte* descriptors = read_field<const Byte*>(spec, 0x4884);
    if (desc_count == 0 || record_count == 0 || !descriptors) return;

    // Fast path: vehicles without any kPopupSwapKind descriptor return immediately.
    if (!has_descriptor_kind(descriptors, desc_count, kPopupSwapKind)) return;

    uint64_t down_bits = 0;
    uint64_t up_bits = 0;
    for (uint32_t r = 0; r < record_count; ++r) {
        const Byte* rec = records + r * 0x50;
        if (read_field<uint16_t>(rec, 0x08) != 1) continue;
        if (!record_has_kind(rec, descriptors, desc_count, kPopupSwapKind)) continue;
        const int16_t model = read_field<int16_t>(rec, 0x2A);
        if (model < 0 || model >= kMaxModels) continue;
        const uint64_t bit = 1ULL << static_cast<unsigned>(model);
        if (read_field<uint16_t>(rec, 0x32) == 0) {
            up_bits |= bit;
        } else {
            down_bits |= bit;
        }
    }
    if (down_bits == 0 || up_bits == 0) return;

    const uint64_t base_mask = read_field<uint64_t>(damage, 0x00);
    const bool want_open = (read_field<uint32_t>(lights, 0x220) & 1u) != 0;
    auto* snap = reinterpret_cast<uint64_t*>(vehicle + kSnapshotMaskOffset);
    if (want_open && (base_mask & down_bits) != 0) {
        *snap = (*snap & ~down_bits) | up_bits;
    } else {
        *snap = (*snap & ~up_bits) | (base_mask & down_bits);
    }
}

void __fastcall hook_beacon_and_popups(Byte* vehicle, void*)
{
    reinterpret_cast<BeaconUpdateFn>(kBeaconUpdate)(vehicle);
    update_popup_lamps(vehicle);
}

void __fastcall hook_render_snapshot(
    Byte* vehicle, void*,
    uint32_t a1, uint32_t a2, uint32_t a3, uint32_t a4,
    uint32_t a5, uint32_t a6, uint32_t a7, uint32_t a8)
{
    reinterpret_cast<RenderSnapFn>(kRenderSnap)(vehicle, a1, a2, a3, a4, a5, a6, a7, a8);
    apply_popup_visibility(vehicle);
}

void init_bodyless_panel_data(
    const Byte* snapshot,
    float* out_panel_data,
    uint32_t panel_count,
    float* out_wheel_data,
    uint32_t wheel_count,
    const Byte* upvh_header,
    const int32_t* traversal_list)
{
    if (!snapshot || !out_panel_data || !upvh_header || !traversal_list || panel_count == 0) return;
    // Matches 008A34DE: clean pass (snapshot[+0x18C] != 0) runs with g_fDamageEnabled == 0.
    if (snapshot[0x18C] != 0) return;

    const uint32_t record_count = read_field<uint32_t>(upvh_header, 0x10);
    if (record_count == 0) return;
    const Byte* records = upvh_header + 0x60;

    // Traversal list holds (rec_idx, depth_delta) pairs terminated by rec_idx == -1 (008A350E).
    const uint32_t max_steps = record_count < 256u ? record_count * 2u + 16u : 512u;
    for (uint32_t step = 0; step < max_steps; ++step) {
        const int32_t rec_idx = traversal_list[step * 2];
        if (rec_idx == -1) break;
        if (rec_idx < 0 || static_cast<uint32_t>(rec_idx) >= record_count) continue;

        const Byte* rec = records + static_cast<uint32_t>(rec_idx) * 0x50;
        if (read_field<uint16_t>(rec, 0x08) != 1) continue;       // type-1 panels only (wheels are 2/7)
        if (read_field<int16_t>(rec, 0x1E) != -1) continue;       // body >= 0 already handled by 008A3410
        const int16_t model = read_field<int16_t>(rec, 0x2A);
        if (model < 0) continue;

        const int16_t att = read_field<int16_t>(rec, 0x42);
        if (att >= 0) {
            if (out_wheel_data && static_cast<uint32_t>(att) < wheel_count) {
                out_wheel_data[static_cast<uint32_t>(att) * 4u + 3u] = kNeutralPanelDataW;
            }
        } else if (static_cast<uint32_t>(model) < panel_count) {
            out_panel_data[static_cast<uint32_t>(model) * 4u + 3u] = kNeutralPanelDataW;
        }
    }
}

void __cdecl hook_panel_data_build(
    const Byte* snapshot,
    const Byte* veh_visual,
    float* out_panel_data,
    uint32_t panel_count,
    float* out_wheel_data,
    uint32_t wheel_count,
    const Byte* upvh_header,
    const int32_t* traversal_list,
    const void* body_state_ptrs)
{
    reinterpret_cast<PanelDataBuildFn>(kPanelDataBuild)(
        snapshot, veh_visual, out_panel_data, panel_count, out_wheel_data, wheel_count,
        upvh_header, traversal_list, body_state_ptrs);
    init_bodyless_panel_data(
        snapshot, out_panel_data, panel_count, out_wheel_data, wheel_count, upvh_header, traversal_list);
}

}  // namespace

void mod_popup_lamps_init()
{
    const bool anim_ok = patch_call(kCallSite, reinterpret_cast<void*>(hook_beacon_and_popups), kOriginalCall);
    if (!anim_ok) {
        dsf_log("popup_lamps: incompatible call site at 0x%08X, leaving it unchanged", kCallSite);
    }
    const bool snap_main_ok =
        patch_call(kSnapCallMain, reinterpret_cast<void*>(hook_render_snapshot), kOriginalSnapMain);
    const bool snap_queue_ok =
        patch_call(kSnapCallQueue, reinterpret_cast<void*>(hook_render_snapshot), kOriginalSnapQueue);
    if (!snap_main_ok || !snap_queue_ok) {
        dsf_log("popup_lamps: incompatible snapshot call sites (main=%d queue=%d)", snap_main_ok, snap_queue_ok);
    }
    const bool pdata_main_ok =
        patch_call(kPanelDataCallMain, reinterpret_cast<void*>(hook_panel_data_build), kOriginalPanelDataMain);
    const bool pdata_render_ok =
        patch_call(kPanelDataCallRender, reinterpret_cast<void*>(hook_panel_data_build), kOriginalPanelDataRender);
    if (!pdata_main_ok || !pdata_render_ok) {
        dsf_log("popup_lamps: incompatible panel-data call sites (main=%d render=%d)", pdata_main_ok, pdata_render_ok);
    }
    if (anim_ok || (snap_main_ok && snap_queue_ok) || (pdata_main_ok && pdata_render_ok)) {
        dsf_log("popup_lamps: active for UPVH animation kinds 0x%04X (anim) and 0x%04X (swap), neutral bodyless panel data=%d",
                kPopupKind, kPopupSwapKind, (pdata_main_ok && pdata_render_ok) ? 1 : 0);
    }
}

#ifdef DSF_OFFLINE_TEST
#include <string.h>

namespace {

int g_beacon_calls = 0;
int g_dispatch_calls = 0;
int g_snap_calls = 0;
int g_pdata_calls = 0;
int g_last_kind = -1;
int g_last_reverse = -1;
int g_last_queue = -1;
int g_last_flag4 = -1;
int g_last_flag5 = -1;
Byte* g_alloc_states = nullptr;

void __cdecl stub_panel_data_build(
    const Byte* snapshot,
    const Byte*,
    float* out_panel_data,
    uint32_t panel_count,
    float* out_wheel_data,
    uint32_t wheel_count,
    const Byte* upvh_header,
    const int32_t* traversal_list,
    const void*)
{
    ++g_pdata_calls;
    if (out_panel_data) memset(out_panel_data, 0, panel_count * 4u * sizeof(float));
    if (out_wheel_data) memset(out_wheel_data, 0, wheel_count * 4u * sizeof(float));
    if (!snapshot || snapshot[0x18C] != 0 || !upvh_header || !traversal_list) return;
    const uint32_t record_count = read_field<uint32_t>(upvh_header, 0x10);
    const Byte* records = upvh_header + 0x60;
    for (uint32_t step = 0; step < 32u; ++step) {
        const int32_t rec_idx = traversal_list[step * 2];
        if (rec_idx == -1) break;
        if (rec_idx < 0 || static_cast<uint32_t>(rec_idx) >= record_count) continue;
        const Byte* rec = records + static_cast<uint32_t>(rec_idx) * 0x50;
        const uint16_t type = read_field<uint16_t>(rec, 0x08);
        const int16_t model = read_field<int16_t>(rec, 0x2A);
        if (type == 2 && out_wheel_data && model >= 0 && static_cast<uint32_t>(model) < wheel_count) {
            // Wheel blur/damage slot written by 008A3410.
            out_wheel_data[static_cast<uint32_t>(model) * 4u + 3u] = 77.0f;
            continue;
        }
        // Mirror 008A353B: skip body == -1 records; populate body >= 0 with a non-zero sentinel.
        if (read_field<int16_t>(rec, 0x1E) == -1) continue;
        if (out_panel_data && model >= 0 && static_cast<uint32_t>(model) < panel_count) {
            out_panel_data[static_cast<uint32_t>(model) * 4u + 0u] = 0.25f;
            out_panel_data[static_cast<uint32_t>(model) * 4u + 3u] = 123.0f;
        }
    }
}

void call_patched_pdata(
    uint32_t site,
    const Byte* snapshot,
    float* out_panel_data,
    uint32_t panel_count,
    float* out_wheel_data,
    uint32_t wheel_count,
    const Byte* upvh_header,
    const int32_t* traversal_list)
{
    const int32_t rel = *reinterpret_cast<const int32_t*>(site + 1);
    auto fn = reinterpret_cast<PanelDataBuildFn>(site + 5 + rel);
    fn(snapshot, nullptr, out_panel_data, panel_count, out_wheel_data, wheel_count,
       upvh_header, traversal_list, nullptr);
}

void __fastcall stub_beacon(Byte*, void*) { ++g_beacon_calls; }

void __fastcall stub_render_snap(
    Byte* vehicle, void*,
    uint32_t, uint32_t, uint32_t, uint32_t,
    uint32_t, uint32_t, uint32_t, uint32_t update_pose)
{
    ++g_snap_calls;
    if (update_pose) {
        const Byte* damage = read_field<const Byte*>(vehicle, 0x1300);
        *reinterpret_cast<uint64_t*>(vehicle + kSnapshotMaskOffset) =
            damage ? read_field<uint64_t>(damage, 0x00) : 0ULL;
    }
}

void call_patched_snap(uint32_t site, Byte* vehicle, uint32_t update_pose)
{
    const int32_t rel = *reinterpret_cast<const int32_t*>(site + 1);
    auto fn = reinterpret_cast<RenderSnapFn>(site + 5 + rel);
    fn(vehicle, 0, 0, 0, 0, 0, 0, 0, update_pose);
}

uint16_t __fastcall stub_dispatch(Byte* vehicle, void*, int kind, int reverse, int queue, int flag4, int flag5)
{
    ++g_dispatch_calls;
    g_last_kind = kind;
    g_last_reverse = reverse;
    g_last_queue = queue;
    g_last_flag4 = flag4;
    g_last_flag5 = flag5;
    if (g_alloc_states && *reinterpret_cast<Byte**>(vehicle + 0xC08) == nullptr) {
        *reinterpret_cast<Byte**>(vehicle + 0xC08) = g_alloc_states;
    }
    Byte* states = *reinterpret_cast<Byte**>(vehicle + 0xC08);
    if (states) {
        // Simulate 00876F20 updating bound kPopupKind hinges (1 and 2 in test fixture).
        for (int i = 1; i <= 2; ++i) {
            states[i * 0x8C + 0x87] = static_cast<Byte>(reverse ? -1 : 1);
            states[i * 0x8C + 0x88] = static_cast<Byte>(i);
        }
    }
    return 2;
}

void call_patched_site(Byte* vehicle)
{
    // Call the real patched instruction at 0x0087D7F3 (which jumps via rel32 to hook_beacon_and_popups).
    const int32_t rel = *reinterpret_cast<const int32_t*>(kCallSite + 1);
    auto fn = reinterpret_cast<BeaconUpdateFn>(kCallSite + 5 + rel);
    fn(vehicle);
}

}  // namespace

int mod_popup_lamps_selftest()
{
    if (*reinterpret_cast<const Byte*>(kCallSite) != 0xE8) return 1;
    const int32_t rel = *reinterpret_cast<const int32_t*>(kCallSite + 1);
    if (kCallSite + 5 + rel == kBeaconUpdate) return 2;
    if (*reinterpret_cast<const Byte*>(kSnapCallMain) != 0xE8) return 3;
    if (kSnapCallMain + 5 + *reinterpret_cast<const int32_t*>(kSnapCallMain + 1) == kRenderSnap) return 4;
    if (*reinterpret_cast<const Byte*>(kSnapCallQueue) != 0xE8) return 5;
    if (kSnapCallQueue + 5 + *reinterpret_cast<const int32_t*>(kSnapCallQueue + 1) == kRenderSnap) return 6;
    if (*reinterpret_cast<const Byte*>(kPanelDataCallMain) != 0xE8) return 7;
    if (kPanelDataCallMain + 5 + *reinterpret_cast<const int32_t*>(kPanelDataCallMain + 1) == kPanelDataBuild) return 8;
    if (*reinterpret_cast<const Byte*>(kPanelDataCallRender) != 0xE8) return 9;
    if (kPanelDataCallRender + 5 + *reinterpret_cast<const int32_t*>(kPanelDataCallRender + 1) == kPanelDataBuild) return 10;

    // Temporarily redirect 0087B920, 00876F20, 0087A8E0, and 008A3410 to stubs in the offline Driver.exe image.
    Byte saved_beacon[5], saved_dispatch[5], saved_snap[5], saved_pdata[5];
    memcpy(saved_beacon, reinterpret_cast<void*>(kBeaconUpdate), 5);
    memcpy(saved_dispatch, reinterpret_cast<void*>(kPanelDispatch), 5);
    memcpy(saved_snap, reinterpret_cast<void*>(kRenderSnap), 5);
    memcpy(saved_pdata, reinterpret_cast<void*>(kPanelDataBuild), 5);
    auto write_jmp = [](uint32_t va, void* dst) {
        *reinterpret_cast<Byte*>(va) = 0xE9;
        *reinterpret_cast<int32_t*>(va + 1) = static_cast<int32_t>(reinterpret_cast<uintptr_t>(dst) - (va + 5));
    };
    write_jmp(kBeaconUpdate, reinterpret_cast<void*>(stub_beacon));
    write_jmp(kPanelDispatch, reinterpret_cast<void*>(stub_dispatch));
    write_jmp(kRenderSnap, reinterpret_cast<void*>(stub_render_snap));
    write_jmp(kPanelDataBuild, reinterpret_cast<void*>(stub_panel_data_build));

    int errors = 0;
    auto check = [&](bool cond) {
        if (!cond) ++errors;
    };

    static Byte vehicle[0x1310];
    static Byte spec[0x4900];
    static Byte header[0x60];
    static Byte records[4 * 0x50];
    static int32_t hinge_records[4];
    static Byte descriptors[3 * 16];
    static Byte lights[0x240];
    static Byte damage[0x40];
    static Byte states[32 * 0x8C + 0x20];
    static Byte bodies[4 * 0x3C];

    auto reset_fixture = [&]() {
        memset(vehicle, 0, sizeof vehicle);
        memset(spec, 0, sizeof spec);
        memset(header, 0, sizeof header);
        memset(records, 0, sizeof records);
        memset(descriptors, 0, sizeof descriptors);
        memset(lights, 0, sizeof lights);
        memset(states, 0, sizeof states);
        memset(bodies, 0, sizeof bodies);
        for (int i = 0; i < 32; ++i) {
            states[i * 0x8C + 0x84] = 1;  // identity / closed
            states[i * 0x8C + 0x88] = 0xFF;
            states[i * 0x8C + 0x89] = 0xFF;
        }
        *reinterpret_cast<Byte**>(vehicle + 0xAA4) = spec;
        *reinterpret_cast<Byte**>(vehicle + 0xAA8) = header;
        *reinterpret_cast<Byte**>(vehicle + 0xAAC) = records;
        *reinterpret_cast<int32_t**>(vehicle + 0xAD0) = hinge_records;
        *reinterpret_cast<Byte**>(vehicle + 0x12E0) = lights;
        *reinterpret_cast<Byte**>(spec + 0x4884) = descriptors;
        *reinterpret_cast<uint32_t*>(header + 0x10) = 4;
        header[0x2A] = 3;  // 3 hinges: 0=spoiler(kind 1), 1=left popup, 2=right popup
        header[0x2B] = 2;  // 2 bodies
        *reinterpret_cast<uint16_t*>(header + 0x2E) = 3;
        for (int r = 0; r < 4; ++r) {
            *reinterpret_cast<int16_t*>(records + r * 0x50 + 0x1E) = -1;
            records[r * 0x50 + 0x28] = 0xFF;
            records[r * 0x50 + 0x29] = 0;
        }
        // Hinge 0 -> record 1 (speed wing kind 1), hinges 1,2 -> records 2,3 (popup kind 0x4C48).
        hinge_records[0] = 1;
        hinge_records[1] = 2;
        hinge_records[2] = 3;
        records[1 * 0x50 + 0x28] = 0;
        records[1 * 0x50 + 0x29] = 1;
        records[2 * 0x50 + 0x28] = 1;
        records[2 * 0x50 + 0x29] = 1;
        records[3 * 0x50 + 0x28] = 2;
        records[3 * 0x50 + 0x29] = 1;
        *reinterpret_cast<uint16_t*>(descriptors + 0) = 1;  // speed wing
        *reinterpret_cast<uint16_t*>(descriptors + 16) = kPopupKind;
        *reinterpret_cast<uint16_t*>(descriptors + 32) = kPopupKind;
        g_beacon_calls = 0;
        g_dispatch_calls = 0;
        g_last_kind = g_last_reverse = g_last_queue = g_last_flag4 = g_last_flag5 = -1;
        g_alloc_states = states;
    };

    // 1. Null pointers guard (lights null, descriptors null) -> calls beacon, zero dispatch.
    reset_fixture();
    *reinterpret_cast<Byte**>(vehicle + 0x12E0) = nullptr;
    call_patched_site(vehicle);
    check(g_beacon_calls == 1 && g_dispatch_calls == 0);
    reset_fixture();
    *reinterpret_cast<Byte**>(spec + 0x4884) = nullptr;
    call_patched_site(vehicle);
    check(g_beacon_calls == 1 && g_dispatch_calls == 0);

    // 2. Active-aero-only vehicle (no kPopupKind) -> zero dispatch even with Headlights ON.
    reset_fixture();
    *reinterpret_cast<uint16_t*>(descriptors + 16) = 0;
    *reinterpret_cast<uint16_t*>(descriptors + 32) = 3;
    *reinterpret_cast<uint32_t*>(lights + 0x220) = 5;
    call_patched_site(vehicle);
    check(g_dispatch_calls == 0);

    // 3. Lazy state pool: states==nullptr with Headlights OFF (DRL=4) -> zero dispatch, no alloc.
    reset_fixture();
    *reinterpret_cast<uint32_t*>(lights + 0x220) = 4;
    call_patched_site(vehicle);
    check(g_dispatch_calls == 0 && *reinterpret_cast<Byte**>(vehicle + 0xC08) == nullptr);

    // 4. Headlights ON with states==nullptr -> dispatches open once, allocates states.
    *reinterpret_cast<uint32_t*>(lights + 0x220) = 5;
    call_patched_site(vehicle);
    check(g_dispatch_calls == 1 && g_last_kind == kPopupKind && g_last_reverse == 0 &&
          g_last_queue == 0 && g_last_flag4 == 0 && g_last_flag5 == 0);
    // Repeated tick while opening (dir=+1) -> zero extra dispatch.
    call_patched_site(vehicle);
    check(g_dispatch_calls == 1);

    // 5. Mid-travel reversal: Headlights turns OFF while dir==+1 -> dispatches close once.
    *reinterpret_cast<uint32_t*>(lights + 0x220) = 4;
    call_patched_site(vehicle);
    check(g_dispatch_calls == 2 && g_last_kind == kPopupKind && g_last_reverse == 1);
    call_patched_site(vehicle);
    check(g_dispatch_calls == 2);

    // 6. Open at rest (dir=0, is_identity=0): stays open with Headlights ON, closes on OFF.
    for (int i = 1; i <= 2; ++i) {
        states[i * 0x8C + 0x87] = 0;
        states[i * 0x8C + 0x84] = 0;
    }
    *reinterpret_cast<uint32_t*>(lights + 0x220) = 1;
    call_patched_site(vehicle);
    check(g_dispatch_calls == 2);
    *reinterpret_cast<uint32_t*>(lights + 0x220) = 0;
    call_patched_site(vehicle);
    check(g_dispatch_calls == 3 && g_last_reverse == 1);

    // 7. Closed at rest (dir=0, is_identity=1) after reset: Headlights OFF -> no dispatch;
    //    Headlights ON -> re-opens cleanly.
    for (int i = 1; i <= 2; ++i) {
        states[i * 0x8C + 0x87] = 0;
        states[i * 0x8C + 0x84] = 1;
    }
    call_patched_site(vehicle);
    check(g_dispatch_calls == 3);
    *reinterpret_cast<uint32_t*>(lights + 0x220) = 5;
    call_patched_site(vehicle);
    check(g_dispatch_calls == 4 && g_last_reverse == 0);

    // 8. Detached body guard: body state >= 1 with corrupted is_identity=0 and Headlights OFF
    //    must be skipped (no spurious close loop).
    reset_fixture();
    *reinterpret_cast<Byte**>(vehicle + 0xC08) = states;
    *reinterpret_cast<Byte**>(vehicle + 0xC04) = bodies;
    *reinterpret_cast<int16_t*>(records + 2 * 0x50 + 0x1E) = 0;
    *reinterpret_cast<int16_t*>(records + 3 * 0x50 + 0x1E) = 1;
    *reinterpret_cast<int16_t*>(bodies + 0 * 0x3C + 0x2C) = 2;  // detached
    *reinterpret_cast<int16_t*>(bodies + 1 * 0x3C + 0x2C) = 1;  // dangling
    states[1 * 0x8C + 0x84] = 0;
    states[2 * 0x8C + 0x84] = 0;
    *reinterpret_cast<uint32_t*>(lights + 0x220) = 4;  // Headlights OFF
    call_patched_site(vehicle);
    check(g_dispatch_calls == 0);

    // 9. Coexistence with active aero: hinge 0 displaced (spoiler up, is_identity=0) must not
    //    trigger a pop-up close when pop-up hinges 1..2 are closed and Headlights OFF.
    reset_fixture();
    *reinterpret_cast<Byte**>(vehicle + 0xC08) = states;
    states[0 * 0x8C + 0x84] = 0;  // spoiler deployed
    *reinterpret_cast<uint32_t*>(lights + 0x220) = 4;
    call_patched_site(vehicle);
    check(g_dispatch_calls == 0);

    // 10. FM4 mesh-pair swap (kPopupSwapKind 0x4C53): test both 0x0087DAAF and 0x0087DD36,
    //     high 64-bit model index (model 32 in upper dword), idempotency, damage preservation,
    //     and non-mutation of [vehicle + 0x1300].
    auto setup_swap_fixture = [&](int16_t down_model, int16_t up_model) {
        reset_fixture();
        memset(damage, 0, sizeof damage);
        *reinterpret_cast<Byte**>(vehicle + 0x1300) = damage;
        const uint64_t initial = 0x1ULL | (1ULL << static_cast<unsigned>(down_model));
        *reinterpret_cast<uint64_t*>(damage) = initial;
        // Record 2 = DOWN (type 1, vmask 0xFFFF), Record 3 = UP (type 1, vmask 0x0000), both hinge=-1.
        for (int r = 0; r < 4; ++r) {
            *reinterpret_cast<uint16_t*>(records + r * 0x50 + 0x08) = 1;
            *reinterpret_cast<int16_t*>(records + r * 0x50 + 0x1C) = -1;
            *reinterpret_cast<int16_t*>(records + r * 0x50 + 0x2A) = static_cast<int16_t>(r);
            *reinterpret_cast<uint16_t*>(records + r * 0x50 + 0x32) = 0xFFFF;
        }
        *reinterpret_cast<int16_t*>(records + 2 * 0x50 + 0x2A) = down_model;
        *reinterpret_cast<uint16_t*>(records + 2 * 0x50 + 0x32) = 0xFFFF;
        *reinterpret_cast<int16_t*>(records + 3 * 0x50 + 0x2A) = up_model;
        *reinterpret_cast<uint16_t*>(records + 3 * 0x50 + 0x32) = 0x0000;
        *reinterpret_cast<uint16_t*>(descriptors + 16) = kPopupSwapKind;
        *reinterpret_cast<uint16_t*>(descriptors + 32) = kPopupSwapKind;
        g_snap_calls = 0;
        return initial;
    };

    // 10a. Headlights OFF -> DOWN visible, UP (model 32) hidden; [vehicle+0x1300] untouched.
    const uint64_t init_mask = setup_swap_fixture(31, 32);
    *reinterpret_cast<uint32_t*>(lights + 0x220) = 4;  // DRL only
    call_patched_snap(kSnapCallMain, vehicle, 1);
    check(g_snap_calls == 1);
    check(*reinterpret_cast<uint64_t*>(vehicle + kSnapshotMaskOffset) == init_mask);
    check(*reinterpret_cast<uint64_t*>(damage) == init_mask);

    // 10b. Headlights ON via main site -> DOWN (bit 31) cleared, UP (bit 32) set; damage untouched.
    *reinterpret_cast<uint32_t*>(lights + 0x220) = 5;
    call_patched_snap(kSnapCallMain, vehicle, 1);
    check(*reinterpret_cast<uint64_t*>(vehicle + kSnapshotMaskOffset) == (0x1ULL | (1ULL << 32)));
    check(*reinterpret_cast<uint64_t*>(damage) == init_mask);

    // 10c. Second pass same frame (update_pose=0) via queue site -> idempotent.
    call_patched_snap(kSnapCallQueue, vehicle, 0);
    check(*reinterpret_cast<uint64_t*>(vehicle + kSnapshotMaskOffset) == (0x1ULL | (1ULL << 32)));

    // 10d. Headlights OFF again (even with update_pose=0) -> restores DOWN, hides UP.
    *reinterpret_cast<uint32_t*>(lights + 0x220) = 4;
    call_patched_snap(kSnapCallQueue, vehicle, 0);
    check(*reinterpret_cast<uint64_t*>(vehicle + kSnapshotMaskOffset) == init_mask);

    // 10e. Damage guard: if DOWN bit is cleared in [vehicle+0x1300], Headlights ON must keep both hidden.
    *reinterpret_cast<uint64_t*>(damage) = 0x1ULL;
    *reinterpret_cast<uint32_t*>(lights + 0x220) = 5;
    call_patched_snap(kSnapCallMain, vehicle, 1);
    check(*reinterpret_cast<uint64_t*>(vehicle + kSnapshotMaskOffset) == 0x1ULL);

    // 10f. Null damage pointer guard -> no crash, zeroed snapshot mask untouched.
    *reinterpret_cast<Byte**>(vehicle + 0x1300) = nullptr;
    call_patched_snap(kSnapCallMain, vehicle, 1);
    check(*reinterpret_cast<uint64_t*>(vehicle + kSnapshotMaskOffset) == 0ULL);

    // 10g. Non-swap vehicle (FH1 kPopupKind only) -> snapshot mask untouched even with Headlights ON.
    const uint64_t fh1_mask = setup_swap_fixture(20, 21);
    *reinterpret_cast<uint16_t*>(descriptors + 16) = kPopupKind;
    *reinterpret_cast<uint16_t*>(descriptors + 32) = kPopupKind;
    *reinterpret_cast<uint32_t*>(lights + 0x220) = 5;
    call_patched_snap(kSnapCallMain, vehicle, 1);
    check(*reinterpret_cast<uint64_t*>(vehicle + kSnapshotMaskOffset) == fh1_mask);

    // 11. Bodyless panel data neutral .w (issue #916): test both 0087DB6B (main) and 008A21C1 (render).
    static Byte upvh_buf[0x60 + 5 * 0x50];
    static Byte snapshot[0x198];
    static float panel_data[64 * 4];
    static float wheel_data[8 * 4];
    static const int32_t trav[12] = {0, 0, 1, 1, 2, 1, 3, 1, 4, 1, -1, 0};

    memset(upvh_buf, 0, sizeof upvh_buf);
    *reinterpret_cast<uint32_t*>(upvh_buf + 0x10) = 5;
    auto set_pdata_rec = [&](int idx, uint16_t type, int16_t body, int16_t model, int16_t att) {
        Byte* rec = upvh_buf + 0x60 + idx * 0x50;
        *reinterpret_cast<uint16_t*>(rec + 0x08) = type;
        *reinterpret_cast<int16_t*>(rec + 0x1E) = body;
        *reinterpret_cast<int16_t*>(rec + 0x2A) = model;
        *reinterpret_cast<int16_t*>(rec + 0x42) = att;
    };
    set_pdata_rec(0, 1, 0, 0, -1);     // body >= 0 panel -> stub writes (0.25, 0, 0, 123.0), hook must keep it
    set_pdata_rec(1, 1, -1, 22, -1);   // bodyless pop-up panel -> hook sets .w = 500.5f
    set_pdata_rec(2, 1, -1, 32, -1);   // bodyless high-index FM4 UP panel -> hook sets .w = 500.5f
    set_pdata_rec(3, 1, -1, 5, 2);     // bodyless wheel-attached hub/caliper -> hook sets wheel_data[2].w = 500.5f
    set_pdata_rec(4, 2, -1, 1, -1);    // wheel record (type 2) -> stub writes wheel_data[1].w = 77.0, hook must keep it

    // 11a. Non-clean pass (snapshot[+0x18C] == 0) via main site (0087DB6B).
    memset(snapshot, 0, sizeof snapshot);
    g_pdata_calls = 0;
    call_patched_pdata(kPanelDataCallMain, snapshot, panel_data, 64, wheel_data, 8, upvh_buf, trav);
    check(g_pdata_calls == 1);
    check(panel_data[0 * 4 + 0] == 0.25f && panel_data[0 * 4 + 3] == 123.0f);
    check(panel_data[22 * 4 + 0] == 0.0f && panel_data[22 * 4 + 3] == kNeutralPanelDataW);
    check(panel_data[32 * 4 + 0] == 0.0f && panel_data[32 * 4 + 3] == kNeutralPanelDataW);
    check(panel_data[5 * 4 + 3] == 0.0f);  // att >= 0 wrote to wheel_data, not panel_data
    check(wheel_data[2 * 4 + 3] == kNeutralPanelDataW);
    check(wheel_data[1 * 4 + 3] == 77.0f);

    // 11b. Non-clean pass via render site (008A21C1).
    call_patched_pdata(kPanelDataCallRender, snapshot, panel_data, 64, wheel_data, 8, upvh_buf, trav);
    check(g_pdata_calls == 2);
    check(panel_data[22 * 4 + 3] == kNeutralPanelDataW);
    check(panel_data[32 * 4 + 3] == kNeutralPanelDataW);
    check(wheel_data[2 * 4 + 3] == kNeutralPanelDataW);

    // 11c. Clean pass (snapshot[+0x18C] == 1): zero-filled by stub, hook leaves untouched.
    snapshot[0x18C] = 1;
    call_patched_pdata(kPanelDataCallMain, snapshot, panel_data, 64, wheel_data, 8, upvh_buf, trav);
    check(g_pdata_calls == 3);
    check(panel_data[0 * 4 + 3] == 0.0f && panel_data[22 * 4 + 3] == 0.0f && wheel_data[2 * 4 + 3] == 0.0f);

    // 11d. Null pointer / small count guards do not crash.
    snapshot[0x18C] = 0;
    call_patched_pdata(kPanelDataCallRender, snapshot, panel_data, 10, nullptr, 0, upvh_buf, trav);
    check(g_pdata_calls == 4 && panel_data[0 * 4 + 3] == 123.0f);
    call_patched_pdata(kPanelDataCallMain, nullptr, panel_data, 64, wheel_data, 8, nullptr, nullptr);
    check(g_pdata_calls == 5);

    memcpy(reinterpret_cast<void*>(kBeaconUpdate), saved_beacon, 5);
    memcpy(reinterpret_cast<void*>(kPanelDispatch), saved_dispatch, 5);
    memcpy(reinterpret_cast<void*>(kRenderSnap), saved_snap, 5);
    memcpy(reinterpret_cast<void*>(kPanelDataBuild), saved_pdata, 5);
    return errors;
}
#endif
