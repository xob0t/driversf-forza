// Pop-up / hidden headlamp controller (issue #122).
//
// In Driver.exe 1.04, 0087D540 updates panel triggers for every active vehicle
// (player and traffic, called from 00889021) when the UPVH has at least one
// animation descriptor (0087D693). At 0087D7F3 it invokes the rotating-beacon
// update (0087B920). We wrap that call to inspect the live light mask at
// [vehicle + 0x12E0] + 0x220 (written by 008E7AD0; bit 0 = Headlights) and
// dispatch the native panel animator 00876F20 for private 16-bit kind 0x4C48
// ("HL") once per Headlights edge.
//
// All state lives in DSF's native hinge state pool ([vehicle + 0xC08], stride
// 0x8C, reset by 0089A850 on vehicle reset and lazily allocated by 00876F20 on
// first trigger), so vehicle resets, swaps, and pool reuse need no side table.
#include "patch.h"

namespace {

using Byte = uint8_t;
using BeaconUpdateFn = void(__thiscall*)(Byte*);
using PanelDispatchFn = uint16_t(__thiscall*)(Byte*, int, int, int, int, int);

constexpr uint32_t kCallSite = 0x0087D7F3;
constexpr uint32_t kBeaconUpdate = 0x0087B920;
constexpr uint32_t kPanelDispatch = 0x00876F20;
constexpr Byte kOriginalCall[5] = {0xE8, 0x28, 0xE1, 0xFF, 0xFF};

// Private 16-bit descriptor kind ("HL"), matching panel_animation.POPUP_HEADLAMP.
// Outside stock kinds 0..4: ignored by 00876C70 (wing audio), 0087D310 (tow),
// and 0088EF71 (rotating beacon), and safely inert if this module is absent.
constexpr uint16_t kPopupKind = 0x4C48;
constexpr int kMaxHinges = 32;  // 0089A850 initialises 32 states of stride 0x8C

template <class T>
inline T read_field(const Byte* base, int offset)
{
    return *reinterpret_cast<const T*>(base + offset);
}

bool record_has_popup(const Byte* rec, const Byte* descriptors, uint16_t desc_count)
{
    const uint8_t first = rec[0x28];
    const uint8_t count = rec[0x29];
    if (first == 0xFF || count == 0) return false;
    const unsigned end = static_cast<unsigned>(first) + static_cast<unsigned>(count);
    const unsigned limit = end < desc_count ? end : desc_count;
    for (unsigned d = first; d < limit; ++d) {
        if (read_field<uint16_t>(descriptors, static_cast<int>(d * 16)) == kPopupKind) return true;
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
    bool has_popup = false;
    for (uint16_t d = 0; d < desc_count; ++d) {
        if (read_field<uint16_t>(descriptors, static_cast<int>(d * 16)) == kPopupKind) {
            has_popup = true;
            break;
        }
    }
    if (!has_popup) return;

    const bool want_open = (read_field<uint32_t>(lights, 0x220) & 1u) != 0;
    const Byte* states = read_field<const Byte*>(vehicle, 0xC08);
    const Byte* bodies = read_field<const Byte*>(vehicle, 0xC04);
    const int hinge_count = raw_hinges < kMaxHinges ? static_cast<int>(raw_hinges) : kMaxHinges;

    bool need_dispatch = false;
    for (int i = 0; i < hinge_count; ++i) {
        const int32_t rec_idx = hinge_records[i];
        if (rec_idx < 0 || static_cast<uint32_t>(rec_idx) >= record_count) continue;
        const Byte* rec = records + rec_idx * 0x50;
        if (!record_has_popup(rec, descriptors, desc_count)) continue;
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

void __fastcall hook_beacon_and_popups(Byte* vehicle, void*)
{
    reinterpret_cast<BeaconUpdateFn>(kBeaconUpdate)(vehicle);
    update_popup_lamps(vehicle);
}

}  // namespace

void mod_popup_lamps_init()
{
    if (!patch_call(kCallSite, reinterpret_cast<void*>(hook_beacon_and_popups), kOriginalCall)) {
        dsf_log("popup_lamps: incompatible call site at 0x%08X, leaving it unchanged", kCallSite);
        return;
    }
    dsf_log("popup_lamps: active for UPVH animation kind 0x%04X", kPopupKind);
}

#ifdef DSF_OFFLINE_TEST
#include <string.h>

namespace {

int g_beacon_calls = 0;
int g_dispatch_calls = 0;
int g_last_kind = -1;
int g_last_reverse = -1;
int g_last_queue = -1;
int g_last_flag4 = -1;
int g_last_flag5 = -1;
Byte* g_alloc_states = nullptr;

void __fastcall stub_beacon(Byte*, void*) { ++g_beacon_calls; }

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

    // Temporarily redirect 0087B920 and 00876F20 to stubs in the offline Driver.exe image.
    Byte saved_beacon[5], saved_dispatch[5];
    memcpy(saved_beacon, reinterpret_cast<void*>(kBeaconUpdate), 5);
    memcpy(saved_dispatch, reinterpret_cast<void*>(kPanelDispatch), 5);
    auto write_jmp = [](uint32_t va, void* dst) {
        *reinterpret_cast<Byte*>(va) = 0xE9;
        *reinterpret_cast<int32_t*>(va + 1) = static_cast<int32_t>(reinterpret_cast<uintptr_t>(dst) - (va + 5));
    };
    write_jmp(kBeaconUpdate, reinterpret_cast<void*>(stub_beacon));
    write_jmp(kPanelDispatch, reinterpret_cast<void*>(stub_dispatch));

    int errors = 0;
    auto check = [&](bool cond) {
        if (!cond) ++errors;
    };

    static Byte vehicle[0x1300];
    static Byte spec[0x4900];
    static Byte header[0x60];
    static Byte records[4 * 0x50];
    static int32_t hinge_records[4];
    static Byte descriptors[3 * 16];
    static Byte lights[0x240];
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

    memcpy(reinterpret_cast<void*>(kBeaconUpdate), saved_beacon, 5);
    memcpy(reinterpret_cast<void*>(kPanelDispatch), saved_dispatch, 5);
    return errors;
}
#endif
