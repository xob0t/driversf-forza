// Digital dashboards: km/h and tach digits and the per-player shift-light clock.
// See research/cockpit.md ("Digital displays") and research/asi.md ("Digital dashboards").
//
// Vanilla (Driver.exe 1.04, confirmed-static): the vehicle manager's frame update
// (FUN_00888F30) calls FUN_008919A0 at 0x00888FE6 with ECX = the gauge input array,
// one 0x98-byte object per player ([[[0xFE7228]+0x78C]+4] + 0x2251C). Per object:
// +0x00 the seven needle inputs (id 1 clamp(rpm, p40, p42) / 5000, id 2 clamp(mph, p606, p605) x
// 0.0125), +0x1C g_fDigiData (7 x vec4: the v offsets of the digital dials'
// vertices), +0x8C the vehicle. The game writes g_fDigiData ids 1 (rpm bar), 2 (mph
// digits), 6 and 7 (gear); ids 3..5 are never written.
//
// Forza's dash scenes show the speed in mph or in km/h, by the scene. The converter
// (src/dsfforza/convert/digital_dash.py) puts km/h digits on id 3 (units to
// thousands in comps 0..3, like the game's mph digits on id 2). This module calls
// the game's update, then writes id 3 from the clamped speed the game just wrote for
// the speedometer needle (id 2's input). The same update supplies the RPM strip
// on ids 4 and 5.y, the FLASH clock on 5.z and needle RPM on 5.w.
#include "patch.h"

#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <stdint.h>

static const uint32_t kUpdateCall = 0x00888FE6;  // call FUN_008919A0 (gauge inputs) in FUN_00888F30
static const uint8_t kUpdateCallBytes[5] = {0xE8, 0xB5, 0x89, 0x00, 0x00};
static const uint32_t kUpdate = 0x008919A0;
static const int kPlayers = 2;
static const int kObjectSize = 0x98;
static const int kDigiData = 0x1C;   // g_fDigiData in the object: vec4 per gauge id
static const int kVehicle = 0x8C;
static const int kKmhId = 3;          // the converter's km/h digits
static const float kMphInput = 0.0125f;  // id 2's input: mph x 0.0125 (DAT_00DDB93C)
static const float kKmhPerMph = 1.609344f;
static const float kDigitPitch = 23.0f / 256.0f;  // the game's digit cells: (digit + 1) x 23/256

// Two RPM strips per atlas column. Each 256-texel half holds 11 cells.
static const float kTachPitch = 23.0f / 512.0f;

typedef void(__fastcall* UpdateFn)(void* inputs, void* edx);

struct FlashClock {
    const void* vehicle;
    LONGLONG start;
};

static FlashClock clocks[kPlayers] = {};
static bool kmh_enabled;

static void write_digits(float* cells, int value, float pitch)
{
    for (int comp = 0; comp < 4; ++comp) {
        cells[comp] = (comp == 0 || value > 0) ? (float)(value % 10 + 1) * pitch : 0.0f;
        value /= 10;
    }
}

static void write_dash(uint8_t* object, FlashClock& clock, LONGLONG now, LONGLONG freq)
{
    const void* vehicle = *(void**)(object + kVehicle);
    if (!vehicle) {
        clock = {};
        return;
    }
    float* data = (float*)(object + kDigiData);
    float mph = *(float*)(object + 4) / kMphInput;
    if (kmh_enabled && mph >= 0.0f && mph <= 2000.0f)
        write_digits(data + 4 * (kKmhId - 1), (int)(mph * kKmhPerMph + 0.5f), kDigitPitch);

    // FUN_00891670: needle id 1 is clamped rpm / 5000. Leave id 5.x (static) untouched.
    float rpm = *(float*)object * 5000.0f;
    if (!(rpm >= 0.0f && rpm < 100000.0f)) rpm = 0;
    int value = (int)(rpm + 0.5f);
    write_digits(data + 12, value, kTachPitch);
    data[17] = value >= 10000 ? (value / 10000 + 1) * kTachPitch : 0.0f;
    data[19] = rpm;

    // FM4 0x82369a38 / FH1 0x826ae994: strictly above 90% of redline.
    // DSF id 1.x = 0.5 * rpm / p42. Re-enter at t=0 after a shift or vehicle change.
    if (!(data[0] > 0.45f))
        clock = {};
    else if (vehicle != clock.vehicle)
        clock = {vehicle, now};
    data[18] = clock.vehicle ? (float)((now - clock.start) * 1000.0 / freq) : 0.0f;
}

static void __fastcall update_hook(void* inputs, void* edx)
{
    ((UpdateFn)kUpdate)(inputs, edx);
    uint8_t* base = (uint8_t*)inputs;
    if (!base)
        return;
    LARGE_INTEGER now, freq;
    QueryPerformanceCounter(&now);
    QueryPerformanceFrequency(&freq);
    for (int p = 0; p < kPlayers; ++p)
        write_dash(base + p * kObjectSize, clocks[p], now.QuadPart, freq.QuadPart);
}

void mod_dash_init()
{
    kmh_enabled = cfg_bool("dash", "kmh", true);
    if (patch_call(kUpdateCall, (void*)&update_hook, kUpdateCallBytes))
        dsf_log("dash: km/h digits %s, tach and shift clock on (call at %08X)", kmh_enabled ? "on" : "off", kUpdateCall);
}


#ifdef DSF_OFFLINE_TEST
int mod_dash_selftest()
{
    alignas(4) uint8_t objects[kPlayers][kObjectSize] = {};
    FlashClock timers[kPlayers] = {};
    float* data = (float*)(objects[0] + kDigiData);
    float* other = (float*)(objects[1] + kDigiData);
    *(void**)(objects[0] + kVehicle) = objects[0];
    *(void**)(objects[1] + kVehicle) = objects[1];
    *(float*)objects[0] = 2.5f;  // 12500 rpm
    *(float*)(objects[0] + 4) = kMphInput * 100;
    const bool saved = kmh_enabled;
    kmh_enabled = true;
    data[0] = 0.45f;
    data[16] = 7.0f;
    write_dash(objects[0], timers[0], 400, 2000);
    kmh_enabled = saved;
    if (timers[0].vehicle || data[18] || data[19] != 12500 || data[16] != 7.0f) return __LINE__;
    if (data[8] != 2*kDigitPitch || data[9] != 7*kDigitPitch || data[10] != 2*kDigitPitch || data[11])
        return __LINE__;  // 161 km/h
    if (data[12] != kTachPitch || data[13] != kTachPitch || data[14] != 6*kTachPitch ||
        data[15] != 3*kTachPitch || data[17] != 2*kTachPitch) return __LINE__;
    data[0] = other[0] = 0.5f;
    write_dash(objects[0], timers[0], 600, 2000);
    write_dash(objects[1], timers[1], 800, 2000);
    write_dash(objects[0], timers[0], 1000, 2000);
    write_dash(objects[1], timers[1], 1000, 2000);
    if (data[18] != 200 || other[18] != 100) return __LINE__;
    *(void**)(objects[0] + kVehicle) = objects[1];
    *(float*)objects[0] = 0.0f;
    write_dash(objects[0], timers[0], 1200, 2000);
    if (data[18] || data[12] != kTachPitch || data[13] || data[14] || data[15] || data[17]) return __LINE__;
    data[0] = 0.45f;
    write_dash(objects[0], timers[0], 1400, 2000);
    *(void**)(objects[1] + kVehicle) = nullptr;
    write_dash(objects[1], timers[1], 1400, 2000);
    if (timers[0].vehicle || timers[1].vehicle) return __LINE__;
    return 0;
}
#endif
