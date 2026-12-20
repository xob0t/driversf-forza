// Headless research build only. See research/pop-up-headlamps.md.
// Keep the stock beacon update and ask DSF to run the two fixture hinges
// on a Headlights edge. No new state survives a vehicle reset or reuse.
#include "patch.h"

namespace {
using Byte = uint8_t;
using Update = void(__thiscall*)(Byte*);
using Dispatch = uint16_t(__thiscall*)(Byte*, int, int, int, int, int);
constexpr uint16_t kFixture = 0x4C48;  // "HL" in popup_playback.py, outside all stock kinds

template<class T>
T field(Byte* base, int offset) {
    return *reinterpret_cast<T*>(base + offset);
}

void __fastcall probe(Byte* vehicle, void*) {
    reinterpret_cast<Update>(0x0087B920)(vehicle);
    Byte* header = field<Byte*>(vehicle, 0xAA8);
    Byte* lights = field<Byte*>(vehicle, 0x12E0);
    if (!lights || field<uint16_t>(header, 0x2E) != 2) return;
    Byte* spec = field<Byte*>(vehicle, 0xAA4);
    Byte* descriptors = field<Byte*>(spec, 0x4884);
    if (field<uint16_t>(descriptors, 0) != kFixture ||
        field<uint16_t>(descriptors, 16) != kFixture) return;

    // 00876F93..00876FE4 maps a hinge to the record binding.
    Byte* records = field<Byte*>(vehicle, 0xAAC);
    int* indices = field<int*>(vehicle, 0xAD0);
    Byte* states = field<Byte*>(vehicle, 0xC08);
    const unsigned mask = field<unsigned>(lights, 0x220);
    const bool open = (mask & 1) != 0;
    for (int i = 0; i < header[0x2A]; ++i) {
        Byte* record = records + indices[i] * 0x50;
        if (record[0x28] != 0 || record[0x29] != 1) continue;
        // Direction dominates during a reversal. At rest +84 is one
        // initially and after reverse, zero after forward (0089A850,
        // 00899E50). Never restart the same request every tick.
        Byte* state = states ? states + i * 0x8C : nullptr;
        const int direction = state ? field<int8_t>(state, 0x87) : 0;
        const bool deployed = direction ? direction > 0 : state && !state[0x84];
        if (deployed != open) {
            dsf_log("popup: mask=%x hinge=%d dir=%d open=%d", mask, i, direction, int(open));
            // Same queue and body flags as the forward speed request at
            // 0087D6C4. Both hinges use the same kind, one call for both.
            reinterpret_cast<Dispatch>(0x00876F20)(vehicle, kFixture, !open, 0, 0, 0);
        }
        return;
    }
}
}  // namespace

void mod_popup_probe_init() {
    // 0087D7F1 sets ECX to the live vehicle on the panel update path.
    constexpr Byte original[] = {0xE8, 0x28, 0xE1, 0xFF, 0xFF};
    if (patch_call(0x0087D7F3, reinterpret_cast<void*>(probe), original))
        dsf_log("popup: diagnostic Headlights controller installed");
}
