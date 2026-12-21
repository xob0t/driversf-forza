// Free-roam in-game headlight toggle (Part of #122).
//
// Confirmed-static Driver.exe 1.04 layout (research/lights-re.md):
//   - 0x00538270 (120 Hz simulation tick) calls PlayerController::Update
//     (0x007A88E0) at 0x00538570 with ECX = [Engine + 0x688]. All toggle calls
//     run here on the simulation thread.
//   - 0x00598870 (frame update, runs even while paused/in menus) calls
//     InputMgr::Update (0x00852F10) at 0x005988BD with ECX = [Engine + 0x68].
//     We observe pause/unfocus transitions there so holding the bind across
//     Pause/Main Menu/Garage/Alt-Tab never misfires on the first driving tick.
//   - Player 0's GameVehicle* comes from PlayerVehicleMgr ([Engine + 0x684],
//     helper 0x007A7650): state at +0x688 (0 = in vehicle), GameVehicle* at
//     +0x678, control mode at [gv + 0x554] (1 = player driven), cached light
//     mask at [gv + 0x530], Lights* at [gv + 0x55C] (same object as
//     [physics_vehicle + 0x12E0], live mask at [lights + 0x220]).
//   - GameVehicle::setLights (0x008D0470, called by GameVehicleResource.setLights
//     at 0x006528C2 as setLights(3, mask, on)) updates [gv + 0x530], any linked
//     trailer ([gv + 0x574]), and calls Lights::setLights (0x008E7AD0) on
//     [gv + 0x55C]. Toggling bit 0 (Headlights) lights/dims headlamps on all
//     cars and drives mod_popup_lamps.cpp via [lights + 0x220] & 1.
//   - InputMgr ([Engine + 0x68]) holds XInput slot 0 at +0x4B4 (count at +0x656,
//     active flag at +0xAC, error at +0x28, XINPUT_GAMEPAD at +0x18) and
//     DirectInput slot 0 at +0x348 (count at +0x654, active byte at +0xA8,
//     rgbButtons[32] at +0xEC, POV 0 Up/Down/Left/Right at +0x10C..+0x10F).
#define WIN32_LEAN_AND_MEAN
#include <windows.h>

#include <ctype.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "game_addrs.h"
#include "patch.h"

namespace {

using Byte = uint8_t;
using PlayerCtrlUpdateFn = void(__thiscall*)(Byte*);
using InputMgrUpdateFn = Byte(__thiscall*)(Byte*, uint32_t);
using SetLightsFn = void(__thiscall*)(Byte*, uint32_t, uint32_t, uint32_t);

// Hook sites (all-or-nothing via apply_hooks).
constexpr uint32_t kPlayerCtrlCall = 0x00538570;   // call 0x007A88E0 inside 0x00538270
constexpr uint32_t kPlayerCtrlUpdate = 0x007A88E0;
constexpr uint32_t kInputMgrCall = 0x005988BD;     // call 0x00852F10 inside 0x00598870
constexpr uint32_t kInputMgrUpdate = 0x00852F10;

// GameVehicle::setLights(target=3, mask=1, on) -> Lights::setLights (0x008E7AD0).
constexpr uint32_t kGameVehicleSetLights = 0x008D0470;
constexpr uint32_t kSimSpeedGlobal = 0x00F2D3F0;   // float: 0.0 when simulation.pause() active
constexpr uint32_t kLightsTargetAll = 3;           // vehicle + linked trailer (0x006528BE)
constexpr uint32_t kLightMaskHeadlights = 1;       // bit 0 = Headlights

// Engine / subsystem offsets (Driver.exe 1.04, confirmed-static).
constexpr int kEngInputMgr = 0x68;
constexpr int kEngTimeMgr = 0xCC;
constexpr int kEngReplayMgr = 0x22C;
constexpr int kEngLocalPlayerMgr = 0x568;
constexpr int kEngGameStatus = 0x578;
constexpr int kEngZapController = 0x678;
constexpr int kEngPlayerVehicleMgr = 0x684;
constexpr int kEngLocalPlayerCount = 0x744;

constexpr int kTimeMgrPaused = 0x188;              // byte, 1 when simulation paused (0x0053A7E0)
constexpr int kGameStatusSimPaused = 0x44;         // byte, 1 when paused (0x0062A4EF)
constexpr int kReplayState = 0x4E588;              // u32, 2 = ReplaySystem.IsPlayingBack (0x0064637F)
constexpr int kZapLevelCur = 0x3B0;                // i32, 0 = driving, 1..5 = Shift (0x0065F068 + 0x14)
constexpr int kZapLevelTarget = 0x3B4;             // i32, 0 = driving (0x0065F068 + 0x18)
constexpr int kLpmBuckets = 0x1D0;                 // 11-bucket hash table (0x00629D96)
constexpr int kLpmNodeNext = 0x00;
constexpr int kLpmNodeId = 0x08;
constexpr int kLpmNodeInZap = 0x21;                // byte (0x00629F53)
constexpr int kLpmNodeEndScreen = 0x29;            // byte (0x0062A3C3)

constexpr int kPvmVehicle0 = 0x678;                // GameVehicle* for player 0 (0x007A765E)
constexpr int kPvmState0 = 0x688;                  // u32, 0 = in vehicle (0x007A7654)
constexpr int kPcActionMap0 = 0x520;               // ptr, non-null while driving (0x007A89A8)
constexpr int kPcActionMapActive0 = 0x530;         // ptr/u32, non-null while driving (0x007A899E)
constexpr int kPcControlsLocked0 = 0x54A;          // byte, 1 = locked/cutscene (0x007A8962)

constexpr int kGvLightMask = 0x530;                // u32 cached light mask (0x008D04A5)
constexpr int kGvControlMode = 0x554;              // u32, 1 = player driven (0x007A8A6A)
constexpr int kGvLights = 0x55C;                   // Lights* (0x008D04BC)
constexpr int kLightsMask = 0x220;                 // u32 live light mask (0x008E7AD9)

// InputMgr offsets (0x00850DF0, 0x00852F10, 0x00854680, 0x008564E0).
constexpr int kImInitialized = 0x04;               // byte
constexpr int kImDiSlot0 = 0x348;                  // 1 DirectInput gamepad slot, size 0x16C
constexpr int kImXiSlot0 = 0x4B4;                  // 1 XInput gamepad slot, size 0x174
constexpr int kImDiCount = 0x654;                  // u16 (<= 1)
constexpr int kImXiCount = 0x656;                  // u16 (<= 1)

constexpr int kDiActive = 0xA8;                    // byte
constexpr int kDiButtons = 0xEC;                   // byte[32], & 0x80
constexpr int kDiPovUp = 0x10C;                    // byte
constexpr int kDiPovDown = 0x10D;                  // byte
constexpr int kDiPovLeft = 0x10E;                  // byte
constexpr int kDiPovRight = 0x10F;                 // byte

constexpr int kXiButtons = 0x18;                   // u16 XINPUT_GAMEPAD.wButtons
constexpr int kXiLeftTrigger = 0x1A;               // u8
constexpr int kXiRightTrigger = 0x1B;              // u8
constexpr int kXiError = 0x28;                     // u32 (0 = ERROR_SUCCESS)
constexpr int kXiActive = 0xAC;                    // u32 (!= 0)

constexpr uint8_t kTriggerThreshold = 30;          // XINPUT_GAMEPAD_TRIGGER_THRESHOLD
constexpr int kMaxChord = 4;

// XInput bitmask constants (matches WinSDK XInput.h without requiring xinput.h).
constexpr uint16_t kXiMaskDPadUp = 0x0001;
constexpr uint16_t kXiMaskDPadDown = 0x0002;
constexpr uint16_t kXiMaskDPadLeft = 0x0004;
constexpr uint16_t kXiMaskDPadRight = 0x0008;
constexpr uint16_t kXiMaskStart = 0x0010;
constexpr uint16_t kXiMaskBack = 0x0020;
constexpr uint16_t kXiMaskLeftThumb = 0x0040;
constexpr uint16_t kXiMaskRightThumb = 0x0080;
constexpr uint16_t kXiMaskLeftShoulder = 0x0100;
constexpr uint16_t kXiMaskRightShoulder = 0x0200;
constexpr uint16_t kXiMaskA = 0x1000;
constexpr uint16_t kXiMaskB = 0x2000;
constexpr uint16_t kXiMaskX = 0x4000;
constexpr uint16_t kXiMaskY = 0x8000;

struct KeyChord {
    uint8_t vk[kMaxChord];
    int count;
};

enum class PadTokenKind : uint8_t {
    None = 0,
    XiBit,      // XInput wButtons mask + optional DirectInput standard button/POV mapping
    XiLT,       // XInput bLeftTrigger >= 30 / DirectInput button 6
    XiRT,       // XInput bRightTrigger >= 30 / DirectInput button 7
    DiButton,   // DirectInput rgbButtons[index] (0..31)
};

struct PadToken {
    PadTokenKind kind;
    uint16_t xi_mask;   // for XiBit
    int8_t di_idx;      // 0..31 = rgbButtons[i], 32..35 = POV Up/Down/Left/Right, -1 = none
};

struct PadChord {
    PadToken tokens[kMaxChord];
    int count;
};

struct XInputGamepad {
    uint16_t wButtons;
    uint8_t bLeftTrigger;
    uint8_t bRightTrigger;
    int16_t sThumbLX;
    int16_t sThumbLY;
    int16_t sThumbRX;
    int16_t sThumbRY;
};

struct XInputState {
    uint32_t dwPacketNumber;
    XInputGamepad Gamepad;
};

using XInputGetStateFn = DWORD(WINAPI*)(DWORD, XInputState*);

// Runtime configuration and edge state.
KeyChord g_key_bind = {};
PadChord g_pad_bind = {};
bool g_kb_prev = false;
bool g_pad_prev = false;
bool g_was_driving = false;
volatile LONG g_non_driving_seen = 0;

// Lazy-loaded XInput fallback (never loaded inside DllMain) for controllers on
// XInput ports 1..3 or plugged in if InputMgr's single slot is inactive.
bool g_xinput_tried = false;
XInputGetStateFn g_xinput_get_state = nullptr;
int g_xinput_cached_port = -1;
DWORD g_xinput_next_scan_ms = 0;

// Default bindings (justified in research/lights-re.md from defaultInputControlSet*.txt):
//   Keyboard: L — unbound in Simulation and Visuals (only menu scroll in Frontend).
//   Controller: DPadUp — unbound while driving in default Preset 1 (Shift-only),
//               and maps uniformly to POV 0 Up on DirectInput gamepads.
constexpr const char* kDefaultKey = "L";
constexpr const char* kDefaultPad = "DPadUp";

template <class T>
inline T read_field(const Byte* base, int offset)
{
    return *reinterpret_cast<const T*>(base + offset);
}

// ---- string & binding parsing -------------------------------------------

void trim_copy(const char* src, char* dst, size_t dst_size)
{
    if (!dst || dst_size == 0) return;
    dst[0] = '\0';
    if (!src) return;
    while (*src && isspace(static_cast<unsigned char>(*src))) ++src;
    size_t len = 0;
    while (src[len] && src[len] != ';' && src[len] != '#') ++len;
    while (len > 0 && isspace(static_cast<unsigned char>(src[len - 1]))) --len;
    if (len >= dst_size) len = dst_size - 1;
    memcpy(dst, src, len);
    dst[len] = '\0';
}

bool is_disabled_literal(const char* s)
{
    return !s || s[0] == '\0' || _stricmp(s, "none") == 0 || _stricmp(s, "off") == 0 ||
           _stricmp(s, "disabled") == 0 || strcmp(s, "0") == 0 || _stricmp(s, "0x0") == 0;
}

bool parse_uint(const char* s, uint32_t& out)
{
    if (!s || !s[0]) return false;
    char* end = nullptr;
    unsigned long v = 0;
    if (s[0] == '0' && (s[1] == 'x' || s[1] == 'X')) {
        if (!s[2]) return false;
        v = strtoul(s + 2, &end, 16);
    } else {
        if (!isdigit(static_cast<unsigned char>(s[0]))) return false;
        v = strtoul(s, &end, 10);
    }
    if (!end || *end != '\0') return false;
    out = static_cast<uint32_t>(v);
    return true;
}

bool parse_vk_token(const char* tok, uint8_t& out_vk)
{
    if (!tok || !tok[0]) return false;
    // Single ASCII letter or digit.
    if (tok[1] == '\0') {
        const unsigned char c = static_cast<unsigned char>(tok[0]);
        if (isalpha(c)) {
            out_vk = static_cast<uint8_t>(toupper(c));
            return true;
        }
        if (isdigit(c)) {
            out_vk = static_cast<uint8_t>(c);
            return true;
        }
        switch (c) {
            case ';': out_vk = VK_OEM_1; return true;
            case '/': out_vk = VK_OEM_2; return true;
            case '`':
            case '~': out_vk = VK_OEM_3; return true;
            case '[': out_vk = VK_OEM_4; return true;
            case '\\': out_vk = VK_OEM_5; return true;
            case ']': out_vk = VK_OEM_6; return true;
            case '\'': out_vk = VK_OEM_7; return true;
            case '-': out_vk = VK_OEM_MINUS; return true;
            case '=': out_vk = VK_OEM_PLUS; return true;
            case ',': out_vk = VK_OEM_COMMA; return true;
            case '.': out_vk = VK_OEM_PERIOD; return true;
            default: break;
        }
    }

    // Function keys F1..F24.
    if ((tok[0] == 'F' || tok[0] == 'f') && isdigit(static_cast<unsigned char>(tok[1]))) {
        uint32_t n = 0;
        if (parse_uint(tok + 1, n) && n >= 1 && n <= 24) {
            out_vk = static_cast<uint8_t>(VK_F1 + (n - 1));
            return true;
        }
    }

    // Numpad digits Num0..Num9 / Numpad0..Numpad9.
    if (_strnicmp(tok, "numpad", 6) == 0 && tok[6] >= '0' && tok[6] <= '9' && tok[7] == '\0') {
        out_vk = static_cast<uint8_t>(VK_NUMPAD0 + (tok[6] - '0'));
        return true;
    }
    if (_strnicmp(tok, "num", 3) == 0 && tok[3] >= '0' && tok[3] <= '9' && tok[4] == '\0') {
        out_vk = static_cast<uint8_t>(VK_NUMPAD0 + (tok[3] - '0'));
        return true;
    }

    struct NamedVk {
        const char* name;
        uint8_t vk;
    };
    static constexpr NamedVk kNames[] = {
        {"space", VK_SPACE},       {"tab", VK_TAB},           {"enter", VK_RETURN},
        {"return", VK_RETURN},     {"backspace", VK_BACK},    {"back", VK_BACK},
        {"esc", VK_ESCAPE},        {"escape", VK_ESCAPE},     {"insert", VK_INSERT},
        {"ins", VK_INSERT},        {"delete", VK_DELETE},     {"del", VK_DELETE},
        {"home", VK_HOME},         {"end", VK_END},           {"pageup", VK_PRIOR},
        {"pgup", VK_PRIOR},        {"pagedown", VK_NEXT},     {"pgdn", VK_NEXT},
        {"up", VK_UP},             {"down", VK_DOWN},         {"left", VK_LEFT},
        {"right", VK_RIGHT},       {"ctrl", VK_CONTROL},      {"control", VK_CONTROL},
        {"lctrl", VK_LCONTROL},    {"lcontrol", VK_LCONTROL}, {"rctrl", VK_RCONTROL},
        {"rcontrol", VK_RCONTROL}, {"shift", VK_SHIFT},       {"lshift", VK_LSHIFT},
        {"rshift", VK_RSHIFT},     {"alt", VK_MENU},          {"lalt", VK_LMENU},
        {"ralt", VK_RMENU},        {"capslock", VK_CAPITAL},  {"caps", VK_CAPITAL},
        {"grave", VK_OEM_3},       {"tilde", VK_OEM_3},       {"minus", VK_OEM_MINUS},
        {"plus", VK_OEM_PLUS},     {"equals", VK_OEM_PLUS},   {"comma", VK_OEM_COMMA},
        {"period", VK_OEM_PERIOD}, {"slash", VK_OEM_2},       {"backslash", VK_OEM_5},
        {"semicolon", VK_OEM_1},   {"quote", VK_OEM_7},       {"lbracket", VK_OEM_4},
        {"rbracket", VK_OEM_6},    {"oem1", VK_OEM_1},        {"oem2", VK_OEM_2},
        {"oem3", VK_OEM_3},        {"oem4", VK_OEM_4},        {"oem5", VK_OEM_5},
        {"oem6", VK_OEM_6},        {"oem7", VK_OEM_7},        {"oem8", VK_OEM_8},
        {"nummul", VK_MULTIPLY},   {"numadd", VK_ADD},        {"numsub", VK_SUBTRACT},
        {"numdec", VK_DECIMAL},    {"numdiv", VK_DIVIDE},     {"pause", VK_PAUSE},
        {"scrolllock", VK_SCROLL},
    };
    for (const NamedVk& e : kNames) {
        if (_stricmp(tok, e.name) == 0) {
            out_vk = e.vk;
            return true;
        }
    }

    // Raw hex (0x4C) or decimal (1..254) VK code.
    uint32_t num = 0;
    if (parse_uint(tok, num) && num >= 1 && num <= 254) {
        out_vk = static_cast<uint8_t>(num);
        return true;
    }
    return false;
}

bool parse_key_chord(const char* raw, KeyChord& out)
{
    out = {};
    char buf[128];
    trim_copy(raw, buf, sizeof buf);
    if (is_disabled_literal(buf)) return true;

    const char* p = buf;
    while (*p) {
        if (out.count >= kMaxChord) {
            out = {};
            return false;
        }
        const char* plus = strchr(p, '+');
        char tok[64];
        size_t len = plus ? static_cast<size_t>(plus - p) : strlen(p);
        if (len >= sizeof tok) len = sizeof tok - 1;
        memcpy(tok, p, len);
        tok[len] = '\0';
        char trimmed[64];
        trim_copy(tok, trimmed, sizeof trimmed);
        uint8_t vk = 0;
        if (!parse_vk_token(trimmed, vk)) {
            out = {};
            return false;
        }
        out.vk[out.count++] = vk;
        if (!plus) break;
        p = plus + 1;
        if (*p == '\0') {
            out = {};
            return false;
        }
    }
    return out.count > 0;
}

bool parse_pad_token(const char* tok, PadToken& out)
{
    out = {};
    if (!tok || !tok[0]) return false;

    // DirectInput explicit button: DI1..DI32, DI_01..DI_32, Btn1..Btn32.
    const char* di_num = nullptr;
    if (_strnicmp(tok, "di_", 3) == 0) di_num = tok + 3;
    else if (_strnicmp(tok, "di", 2) == 0 && isdigit(static_cast<unsigned char>(tok[2]))) di_num = tok + 2;
    else if (_strnicmp(tok, "btn", 3) == 0 && isdigit(static_cast<unsigned char>(tok[3]))) di_num = tok + 3;
    if (di_num) {
        uint32_t n = 0;
        if (parse_uint(di_num, n) && n >= 1 && n <= 32) {
            out.kind = PadTokenKind::DiButton;
            out.di_idx = static_cast<int8_t>(n - 1);
            return true;
        }
        return false;
    }

    if (_stricmp(tok, "lt") == 0 || _stricmp(tok, "l2") == 0 || _stricmp(tok, "lefttrigger") == 0) {
        out.kind = PadTokenKind::XiLT;
        out.di_idx = 6;
        return true;
    }
    if (_stricmp(tok, "rt") == 0 || _stricmp(tok, "r2") == 0 || _stricmp(tok, "righttrigger") == 0) {
        out.kind = PadTokenKind::XiRT;
        out.di_idx = 7;
        return true;
    }

    // Standard DirectInput HID gamepad button indices (DualShock 4/5 & Logitech D-mode)
    // alongside XInput wButtons bitmasks, plus universal POV 0 D-Pad (indices 32..35).
    struct NamedPad {
        const char* name;
        uint16_t xi_mask;
        int8_t di_idx;
    };
    static constexpr NamedPad kNames[] = {
        {"dpadup", kXiMaskDPadUp, 32},
        {"dpad_up", kXiMaskDPadUp, 32},
        {"dpaddown", kXiMaskDPadDown, 33},
        {"dpad_down", kXiMaskDPadDown, 33},
        {"dpadleft", kXiMaskDPadLeft, 34},
        {"dpad_left", kXiMaskDPadLeft, 34},
        {"dpadright", kXiMaskDPadRight, 35},
        {"dpad_right", kXiMaskDPadRight, 35},
        {"ls", kXiMaskLeftThumb, 10},
        {"l3", kXiMaskLeftThumb, 10},
        {"leftthumb", kXiMaskLeftThumb, 10},
        {"lthumb", kXiMaskLeftThumb, 10},
        {"rs", kXiMaskRightThumb, 11},
        {"r3", kXiMaskRightThumb, 11},
        {"rightthumb", kXiMaskRightThumb, 11},
        {"rthumb", kXiMaskRightThumb, 11},
        {"lb", kXiMaskLeftShoulder, 4},
        {"l1", kXiMaskLeftShoulder, 4},
        {"leftshoulder", kXiMaskLeftShoulder, 4},
        {"rb", kXiMaskRightShoulder, 5},
        {"r1", kXiMaskRightShoulder, 5},
        {"rightshoulder", kXiMaskRightShoulder, 5},
        {"back", kXiMaskBack, 8},
        {"select", kXiMaskBack, 8},
        {"view", kXiMaskBack, 8},
        {"share", kXiMaskBack, 8},
        {"start", kXiMaskStart, 9},
        {"menu", kXiMaskStart, 9},
        {"options", kXiMaskStart, 9},
        {"a", kXiMaskA, 1},
        {"cross", kXiMaskA, 1},
        {"b", kXiMaskB, 2},
        {"circle", kXiMaskB, 2},
        {"x", kXiMaskX, 0},
        {"square", kXiMaskX, 0},
        {"y", kXiMaskY, 3},
        {"triangle", kXiMaskY, 3},
    };
    for (const NamedPad& e : kNames) {
        if (_stricmp(tok, e.name) == 0) {
            out.kind = PadTokenKind::XiBit;
            out.xi_mask = e.xi_mask;
            out.di_idx = e.di_idx;
            return true;
        }
    }

    // Hex XInput wButtons mask (e.g. 0x0001).
    uint32_t mask = 0;
    if (tok[0] == '0' && (tok[1] == 'x' || tok[1] == 'X') && parse_uint(tok, mask) && mask > 0 && mask <= 0xFFFFu) {
        out.kind = PadTokenKind::XiBit;
        out.xi_mask = static_cast<uint16_t>(mask);
        out.di_idx = -1;
        return true;
    }
    return false;
}

bool parse_pad_chord(const char* raw, PadChord& out)
{
    out = {};
    char buf[128];
    trim_copy(raw, buf, sizeof buf);
    if (is_disabled_literal(buf)) return true;

    const char* p = buf;
    while (*p) {
        if (out.count >= kMaxChord) {
            out = {};
            return false;
        }
        const char* plus = strchr(p, '+');
        char tok[64];
        size_t len = plus ? static_cast<size_t>(plus - p) : strlen(p);
        if (len >= sizeof tok) len = sizeof tok - 1;
        memcpy(tok, p, len);
        tok[len] = '\0';
        char trimmed[64];
        trim_copy(tok, trimmed, sizeof trimmed);
        PadToken pt = {};
        if (!parse_pad_token(trimmed, pt)) {
            out = {};
            return false;
        }
        out.tokens[out.count++] = pt;
        if (!plus) break;
        p = plus + 1;
        if (*p == '\0') {
            out = {};
            return false;
        }
    }
    return out.count > 0;
}

// ---- input polling ------------------------------------------------------

bool is_game_window_focused()
{
    HWND fg = GetForegroundWindow();
    if (!fg) return false;
    DWORD pid = 0;
    GetWindowThreadProcessId(fg, &pid);
    return pid == GetCurrentProcessId();
}

bool is_key_chord_down(const KeyChord& chord)
{
    if (chord.count <= 0) return false;
    for (int i = 0; i < chord.count; ++i) {
        if ((GetAsyncKeyState(chord.vk[i]) & 0x8000) == 0) return false;
    }
    return true;
}

bool pad_token_down_xinput(const PadToken& tok, uint16_t buttons, uint8_t lt, uint8_t rt)
{
    switch (tok.kind) {
        case PadTokenKind::XiBit: return (buttons & tok.xi_mask) != 0;
        case PadTokenKind::XiLT: return lt >= kTriggerThreshold;
        case PadTokenKind::XiRT: return rt >= kTriggerThreshold;
        case PadTokenKind::DiButton:
        case PadTokenKind::None: return false;
    }
    return false;
}

bool pad_chord_down_xinput(const PadChord& chord, uint16_t buttons, uint8_t lt, uint8_t rt)
{
    if (chord.count <= 0) return false;
    for (int i = 0; i < chord.count; ++i) {
        if (!pad_token_down_xinput(chord.tokens[i], buttons, lt, rt)) return false;
    }
    return true;
}

bool pad_token_down_dinput(const PadToken& tok, const Byte* di_dev)
{
    if (!di_dev || tok.di_idx < 0) return false;
    if (tok.di_idx < 32) return (di_dev[kDiButtons + tok.di_idx] & 0x80) != 0;
    switch (tok.di_idx) {
        case 32: return di_dev[kDiPovUp] != 0;
        case 33: return di_dev[kDiPovDown] != 0;
        case 34: return di_dev[kDiPovLeft] != 0;
        case 35: return di_dev[kDiPovRight] != 0;
        default: return false;
    }
}

bool pad_chord_down_dinput(const PadChord& chord, const Byte* di_dev)
{
    if (chord.count <= 0 || !di_dev) return false;
    for (int i = 0; i < chord.count; ++i) {
        if (!pad_token_down_dinput(chord.tokens[i], di_dev)) return false;
    }
    return true;
}

void ensure_xinput_loaded()
{
    if (g_xinput_tried) return;
    g_xinput_tried = true;
    // Driver.exe statically imports xinput1_3.dll; prefer an already-loaded module
    // before falling back to LoadLibraryA (called only on the simulation thread, never DllMain).
    static constexpr const char* kDlls[] = {"xinput1_4.dll", "xinput1_3.dll", "xinput9_1_0.dll"};
    for (const char* dll : kDlls) {
        HMODULE mod = GetModuleHandleA(dll);
        if (mod) {
            auto fn = reinterpret_cast<XInputGetStateFn>(GetProcAddress(mod, "XInputGetState"));
            if (fn) {
                g_xinput_get_state = fn;
                return;
            }
        }
    }
    for (const char* dll : kDlls) {
        HMODULE mod = LoadLibraryA(dll);
        if (mod) {
            auto fn = reinterpret_cast<XInputGetStateFn>(GetProcAddress(mod, "XInputGetState"));
            if (fn) {
                g_xinput_get_state = fn;
                return;
            }
        }
    }
}

bool is_pad_chord_down_inputmgr(const PadChord& chord, const Byte* input_mgr, bool* xi_slot0_connected)
{
    if (xi_slot0_connected) *xi_slot0_connected = false;
    if (chord.count <= 0 || !input_mgr || input_mgr[kImInitialized] == 0) return false;

    // 1. DSF's native XInput slot 0 (already polled by 0x008564E0 every frame).
    if (read_field<uint16_t>(input_mgr, kImXiCount) >= 1) {
        const Byte* xi = input_mgr + kImXiSlot0;
        if (read_field<uint32_t>(xi, kXiActive) != 0 && read_field<uint32_t>(xi, kXiError) == 0) {
            if (xi_slot0_connected) *xi_slot0_connected = true;
            const uint16_t btns = read_field<uint16_t>(xi, kXiButtons);
            const uint8_t lt = xi[kXiLeftTrigger];
            const uint8_t rt = xi[kXiRightTrigger];
            if (pad_chord_down_xinput(chord, btns, lt, rt)) return true;
        }
    }

    // 2. DSF's native DirectInput gamepad slot 0 (already polled by 0x00854680 every frame).
    if (read_field<uint16_t>(input_mgr, kImDiCount) >= 1) {
        const Byte* di = input_mgr + kImDiSlot0;
        if (di[kDiActive] != 0 && pad_chord_down_dinput(chord, di)) return true;
    }

    return false;
}

bool is_pad_chord_down(const PadChord& chord, const Byte* input_mgr, bool allow_xinput_fallback)
{
    if (chord.count <= 0) return false;
    bool xi_slot0 = false;
    if (is_pad_chord_down_inputmgr(chord, input_mgr, &xi_slot0)) return true;

    // Fallback: if DSF's own XInput slot 0 is not connected (e.g. controller on port 1..3),
    // poll XInputGetState with 1 s discovery throttling so disconnected ports never stall frames.
    if (!allow_xinput_fallback || xi_slot0) return false;
    ensure_xinput_loaded();
    if (!g_xinput_get_state) return false;

    if (g_xinput_cached_port >= 0) {
        XInputState st = {};
        if (g_xinput_get_state(static_cast<DWORD>(g_xinput_cached_port), &st) == ERROR_SUCCESS) {
            return pad_chord_down_xinput(chord, st.Gamepad.wButtons, st.Gamepad.bLeftTrigger,
                                         st.Gamepad.bRightTrigger);
        }
        g_xinput_cached_port = -1;
    }

    const DWORD now = GetTickCount();
    if (static_cast<int32_t>(now - g_xinput_next_scan_ms) < 0) return false;
    g_xinput_next_scan_ms = now + 1000;
    for (DWORD p = 0; p < 4; ++p) {
        XInputState st = {};
        if (g_xinput_get_state(p, &st) == ERROR_SUCCESS) {
            g_xinput_cached_port = static_cast<int>(p);
            return pad_chord_down_xinput(chord, st.Gamepad.wButtons, st.Gamepad.bLeftTrigger,
                                         st.Gamepad.bRightTrigger);
        }
    }
    return false;
}

// ---- driving-state guards -----------------------------------------------

bool is_simulation_paused(const Byte* engine)
{
    if (!engine) return true;
    const Byte* time_mgr = read_field<const Byte*>(engine, kEngTimeMgr);
    if (!time_mgr || time_mgr[kTimeMgrPaused] != 0) return true;
    if (*reinterpret_cast<const float*>(kSimSpeedGlobal) <= 0.0f) return true;
    const Byte* game_status = read_field<const Byte*>(engine, kEngGameStatus);
    if (game_status && game_status[kGameStatusSimPaused] != 0) return true;
    return false;
}

bool is_local_player_driving(const Byte* engine, const Byte* player_ctrl, Byte** out_gv)
{
    if (out_gv) *out_gv = nullptr;
    if (!engine || !player_ctrl) return false;
    if (is_simulation_paused(engine)) return false;

    // Film Director / Replay playback (ReplaySystem.IsPlayingBack: [ReplayMgr+0x4E588] == 2).
    const Byte* replay = read_field<const Byte*>(engine, kEngReplayMgr);
    if (replay && read_field<uint32_t>(replay, kReplayState) == 2u) return false;

    // Must have at least 1 local player (0x007A8916..0x007A8934).
    const int32_t* count_ptr = read_field<const int32_t*>(engine, kEngLocalPlayerCount);
    if (!count_ptr || *count_ptr <= 0) return false;

    // Shift / Zap level check on ZapController ([Engine + 0x678], player 0).
    const Byte* zap = read_field<const Byte*>(engine, kEngZapController);
    if (zap) {
        if (read_field<int32_t>(zap, kZapLevelCur) != 0) return false;
        if (read_field<int32_t>(zap, kZapLevelTarget) != 0) return false;
    }

    // localPlayerManager ([Engine + 0x568]) bucket 0 lookup for player 0 (0x00629D96..0x00629F56).
    const Byte* lpm = read_field<const Byte*>(engine, kEngLocalPlayerMgr);
    if (lpm) {
        const Byte* node = read_field<const Byte*>(lpm, kLpmBuckets);
        for (int hops = 0; node && hops < 16; ++hops) {
            if (read_field<uint32_t>(node, kLpmNodeId) == 0u) {
                if (node[kLpmNodeInZap] != 0) return false;
                if (node[kLpmNodeEndScreen] != 0) return false;
                break;
            }
            node = read_field<const Byte*>(node, kLpmNodeNext);
        }
    }

    // PlayerController ([Engine + 0x688]) checks from 0x007A8962..0x007A89AB:
    // controls not locked (cutscenes/scripted lockouts) and driving ActionMap active.
    if (player_ctrl[kPcControlsLocked0] != 0) return false;
    if (read_field<const void*>(player_ctrl, kPcActionMap0) == nullptr) return false;
    if (read_field<const void*>(player_ctrl, kPcActionMapActive0) == nullptr) return false;

    // PlayerVehicleMgr ([Engine + 0x684], 0x007A7650) -> player 0's GameVehicle*.
    const Byte* pvm = read_field<const Byte*>(engine, kEngPlayerVehicleMgr);
    if (!pvm || read_field<uint32_t>(pvm, kPvmState0) != 0u) return false;
    Byte* gv = read_field<Byte*>(pvm, kPvmVehicle0);
    if (!gv) return false;

    // Vehicle must be in player-driven control mode (1) and have a Lights component.
    if (read_field<uint32_t>(gv, kGvControlMode) != 1u) return false;
    if (read_field<const Byte*>(gv, kGvLights) == nullptr) return false;

    if (out_gv) *out_gv = gv;
    return true;
}

bool toggle_vehicle_headlights(Byte* gv)
{
    if (!gv) return false;
    const Byte* lights = read_field<const Byte*>(gv, kGvLights);
    if (!lights) return false;
    const bool cur_on = (read_field<uint32_t>(lights, kLightsMask) & kLightMaskHeadlights) != 0;
    const bool next_on = !cur_on;
    reinterpret_cast<SetLightsFn>(kGameVehicleSetLights)(gv, kLightsTargetAll, kLightMaskHeadlights,
                                                         next_on ? 1u : 0u);
    dsf_log("headlights: %s (gv=%p)", next_on ? "ON" : "OFF", gv);
    return next_on;
}

void process_tick(const Byte* engine, const Byte* player_ctrl, bool focused, bool kb_down, bool pad_down)
{
    const bool interrupted = InterlockedExchange(&g_non_driving_seen, 0) != 0;
    Byte* gv = nullptr;
    const bool driving = focused && is_local_player_driving(engine, player_ctrl, &gv);
    if (!driving) {
        g_was_driving = false;
        g_kb_prev = kb_down;
        g_pad_prev = pad_down;
        return;
    }
    if (!g_was_driving || interrupted) {
        // First tick after entering driving, unpausing, leaving Shift, or regaining focus:
        // latch current button states without firing so held keys never misfire.
        g_was_driving = true;
        g_kb_prev = kb_down;
        g_pad_prev = pad_down;
        return;
    }
    const bool kb_edge = kb_down && !g_kb_prev;
    const bool pad_edge = pad_down && !g_pad_prev;
    g_kb_prev = kb_down;
    g_pad_prev = pad_down;
    if (kb_edge || pad_edge) {
        toggle_vehicle_headlights(gv);
    }
}

Byte __fastcall hook_input_mgr_update(Byte* input_mgr, void*, uint32_t flag)
{
    const Byte ret = reinterpret_cast<InputMgrUpdateFn>(kInputMgrUpdate)(input_mgr, flag);
    const Byte* engine = *reinterpret_cast<const Byte* const*>(dsf_addr::kEngine);
    if (!is_game_window_focused() || is_simulation_paused(engine)) {
        InterlockedExchange(&g_non_driving_seen, 1);
    }
    return ret;
}

void __fastcall hook_player_ctrl_update(Byte* player_ctrl, void*)
{
    reinterpret_cast<PlayerCtrlUpdateFn>(kPlayerCtrlUpdate)(player_ctrl);
    const Byte* engine = *reinterpret_cast<const Byte* const*>(dsf_addr::kEngine);
    const bool focused = is_game_window_focused();
    const Byte* input_mgr = engine ? read_field<const Byte*>(engine, kEngInputMgr) : nullptr;
    const bool kb_down = focused && is_key_chord_down(g_key_bind);
    const bool pad_down = focused && is_pad_chord_down(g_pad_bind, input_mgr, true);
    process_tick(engine, player_ctrl, focused, kb_down, pad_down);
}

const Hook kHooks[2] = {
    {kPlayerCtrlCall, reinterpret_cast<void*>(hook_player_ctrl_update), 5, {0xE8, 0x6B, 0x03, 0x27, 0x00}, true},
    {kInputMgrCall, reinterpret_cast<void*>(hook_input_mgr_update), 5, {0xE8, 0x4E, 0xA6, 0x2B, 0x00}, true},
};

}  // namespace

void mod_headlights_init()
{
    char key_raw[128] = {};
    char pad_raw[128] = {};
    cfg_str("headlights", "key", kDefaultKey, key_raw, sizeof key_raw);
    cfg_str("headlights", "pad", kDefaultPad, pad_raw, sizeof pad_raw);

    if (!parse_key_chord(key_raw, g_key_bind)) {
        dsf_log("headlights: invalid [headlights] key='%s', falling back to '%s'", key_raw, kDefaultKey);
        parse_key_chord(kDefaultKey, g_key_bind);
    }
    if (!parse_pad_chord(pad_raw, g_pad_bind)) {
        dsf_log("headlights: invalid [headlights] pad='%s', falling back to '%s'", pad_raw, kDefaultPad);
        parse_pad_chord(kDefaultPad, g_pad_bind);
    }

    if (g_key_bind.count == 0 && g_pad_bind.count == 0) {
        dsf_log("headlights: both key and pad bindings disabled, not patching");
        return;
    }

    if (!hooks_match("headlights", kHooks, 2)) return;
    if (!apply_hooks("headlights", kHooks, 2)) return;

    dsf_log("headlights: active (key='%s' [%d], pad='%s' [%d])", key_raw, g_key_bind.count, pad_raw, g_pad_bind.count);
}

#ifdef DSF_OFFLINE_TEST

namespace {

int g_test_popup_calls = 0;
int g_test_popup_rev = -1;
Byte* g_test_popup_states = nullptr;

void __fastcall test_noop_beacon(Byte*, void*) {}

uint16_t __fastcall test_rec_dispatch(Byte*, void*, int kind, int rev, int, int, int)
{
    if (kind == 0x4C48) {
        ++g_test_popup_calls;
        g_test_popup_rev = rev;
        if (g_test_popup_states) g_test_popup_states[0x87] = static_cast<Byte>(rev ? -1 : 1);
    }
    return 1;
}

}  // namespace

int mod_headlights_selftest()
{
    int errors = 0;
    auto check = [&](bool cond) {
        if (!cond) ++errors;
    };

    // Verify both hook sites landed cleanly.
    check(*reinterpret_cast<const Byte*>(kPlayerCtrlCall) == 0xE8);
    check(kPlayerCtrlCall + 5 + *reinterpret_cast<const int32_t*>(kPlayerCtrlCall + 1) != kPlayerCtrlUpdate);
    check(*reinterpret_cast<const Byte*>(kInputMgrCall) == 0xE8);
    check(kInputMgrCall + 5 + *reinterpret_cast<const int32_t*>(kInputMgrCall + 1) != kInputMgrUpdate);

    // 1. INI keyboard parsing: single keys, function keys, hex/dec VK, chords, disabled, invalid.
    {
        KeyChord c = {};
        check(parse_key_chord("L", c) && c.count == 1 && c.vk[0] == 'L');
        check(parse_key_chord("  h ; inline comment", c) && c.count == 1 && c.vk[0] == 'H');
        check(parse_key_chord("F9", c) && c.count == 1 && c.vk[0] == VK_F9);
        check(parse_key_chord("f12", c) && c.count == 1 && c.vk[0] == VK_F12);
        check(parse_key_chord("0x4C", c) && c.count == 1 && c.vk[0] == 0x4C);
        check(parse_key_chord("76", c) && c.count == 1 && c.vk[0] == 76);
        check(parse_key_chord("Ctrl + L", c) && c.count == 2 && c.vk[0] == VK_CONTROL && c.vk[1] == 'L');
        check(parse_key_chord("LShift+Alt+F9", c) && c.count == 3 && c.vk[0] == VK_LSHIFT && c.vk[1] == VK_MENU &&
              c.vk[2] == VK_F9);
        check(parse_key_chord("Space", c) && c.count == 1 && c.vk[0] == VK_SPACE);
        check(parse_key_chord("Num5", c) && c.count == 1 && c.vk[0] == VK_NUMPAD5);
        check(parse_key_chord("none", c) && c.count == 0);
        check(parse_key_chord("0", c) && c.count == 0);
        check(parse_key_chord("", c) && c.count == 0);
        check(!parse_key_chord("NotAKey", c) && c.count == 0);
        check(!parse_key_chord("L+", c) && c.count == 0);
        check(!parse_key_chord("A+B+C+D+E", c) && c.count == 0);
    }

    // 2. INI controller parsing: single buttons, aliases, chords, DI buttons, hex mask, disabled, invalid.
    {
        PadChord p = {};
        check(parse_pad_chord("DPadUp", p) && p.count == 1 && p.tokens[0].kind == PadTokenKind::XiBit &&
              p.tokens[0].xi_mask == kXiMaskDPadUp && p.tokens[0].di_idx == 32);
        check(parse_pad_chord("LB + DPadUp", p) && p.count == 2 && p.tokens[0].xi_mask == kXiMaskLeftShoulder &&
              p.tokens[1].xi_mask == kXiMaskDPadUp);
        check(parse_pad_chord("RB+DPadDown", p) && p.count == 2 && p.tokens[0].xi_mask == kXiMaskRightShoulder &&
              p.tokens[1].xi_mask == kXiMaskDPadDown);
        check(parse_pad_chord("LS", p) && p.count == 1 && p.tokens[0].xi_mask == kXiMaskLeftThumb &&
              p.tokens[0].di_idx == 10);
        check(parse_pad_chord("R3", p) && p.count == 1 && p.tokens[0].xi_mask == kXiMaskRightThumb &&
              p.tokens[0].di_idx == 11);
        check(parse_pad_chord("LT+A", p) && p.count == 2 && p.tokens[0].kind == PadTokenKind::XiLT &&
              p.tokens[1].xi_mask == kXiMaskA);
        check(parse_pad_chord("DI_08", p) && p.count == 1 && p.tokens[0].kind == PadTokenKind::DiButton &&
              p.tokens[0].di_idx == 7);
        check(parse_pad_chord("DI1", p) && p.count == 1 && p.tokens[0].kind == PadTokenKind::DiButton &&
              p.tokens[0].di_idx == 0);
        check(parse_pad_chord("0x0100", p) && p.count == 1 && p.tokens[0].xi_mask == kXiMaskLeftShoulder);
        check(parse_pad_chord("none", p) && p.count == 0);
        check(parse_pad_chord("0", p) && p.count == 0);
        check(!parse_pad_chord("BogusBtn", p) && p.count == 0);
        check(!parse_pad_chord("DI33", p) && p.count == 0);
        check(!parse_pad_chord("LB+", p) && p.count == 0);
    }

    // 3. Controller state reading (XInput + DirectInput + per-controller chord isolation).
    {
        static Byte im[0x660];
        memset(im, 0, sizeof im);
        im[kImInitialized] = 1;
        *reinterpret_cast<uint16_t*>(im + kImXiCount) = 1;
        *reinterpret_cast<uint16_t*>(im + kImDiCount) = 1;
        *reinterpret_cast<uint32_t*>(im + kImXiSlot0 + kXiActive) = 1;
        *reinterpret_cast<uint32_t*>(im + kImXiSlot0 + kXiError) = 0;
        im[kImDiSlot0 + kDiActive] = 1;

        PadChord chord_up = {};
        PadChord chord_combo = {};
        PadChord chord_di = {};
        parse_pad_chord("DPadUp", chord_up);
        parse_pad_chord("LB+DPadUp", chord_combo);
        parse_pad_chord("DI5", chord_di);

        bool xi_conn = false;
        check(!is_pad_chord_down_inputmgr(chord_up, im, &xi_conn) && xi_conn);

        // XInput DPadUp alone fires DPadUp, not LB+DPadUp.
        *reinterpret_cast<uint16_t*>(im + kImXiSlot0 + kXiButtons) = kXiMaskDPadUp;
        check(is_pad_chord_down_inputmgr(chord_up, im, &xi_conn));
        check(!is_pad_chord_down_inputmgr(chord_combo, im, &xi_conn));

        // Cross-controller split (XInput DPadUp + DirectInput LB) must NOT satisfy LB+DPadUp.
        im[kImDiSlot0 + kDiButtons + 4] = 0x80;
        check(!is_pad_chord_down_inputmgr(chord_combo, im, &xi_conn));

        // Same-controller XInput LB+DPadUp satisfies chord.
        *reinterpret_cast<uint16_t*>(im + kImXiSlot0 + kXiButtons) = kXiMaskLeftShoulder | kXiMaskDPadUp;
        check(is_pad_chord_down_inputmgr(chord_combo, im, &xi_conn));

        // DirectInput POV Up + LB satisfies both DPadUp and LB+DPadUp when XInput is idle.
        *reinterpret_cast<uint16_t*>(im + kImXiSlot0 + kXiButtons) = 0;
        im[kImDiSlot0 + kDiPovUp] = 1;
        check(is_pad_chord_down_inputmgr(chord_up, im, &xi_conn));
        check(is_pad_chord_down_inputmgr(chord_combo, im, &xi_conn));
        check(is_pad_chord_down_inputmgr(chord_di, im, &xi_conn));  // DI5 == index 4

        // Disconnected XInput reports xi_conn == false.
        *reinterpret_cast<uint32_t*>(im + kImXiSlot0 + kXiError) = ERROR_DEVICE_NOT_CONNECTED;
        im[kImDiSlot0 + kDiPovUp] = 0;
        check(!is_pad_chord_down_inputmgr(chord_up, im, &xi_conn) && !xi_conn);
    }

    // 4. Driving-state guards, rising-edge debounce, real 0x008D0470 -> 0x008E7AD0 call,
    //    and coexistence with mod_popup_lamps.
    {
        static Byte engine[0x800];
        static Byte time_mgr[0x200];
        static Byte replay[0x4E590];
        static Byte lpm[0x220];
        static Byte lpm_node[0x40];
        static Byte game_status[0x60];
        static Byte zap[0x400];
        static Byte pvm[0x700];
        static Byte pc[0x600];
        static Byte gv[0x600];
        static Byte lights[0x240];
        static int32_t player_count = 1;
        static Byte dummy_action_map[16];

        const float saved_sim_speed = *reinterpret_cast<const float*>(kSimSpeedGlobal);
        auto reset_world = [&]() {
            memset(engine, 0, sizeof engine);
            memset(time_mgr, 0, sizeof time_mgr);
            memset(replay, 0, sizeof replay);
            memset(lpm, 0, sizeof lpm);
            memset(lpm_node, 0, sizeof lpm_node);
            memset(game_status, 0, sizeof game_status);
            memset(zap, 0, sizeof zap);
            memset(pvm, 0, sizeof pvm);
            memset(pc, 0, sizeof pc);
            memset(gv, 0, sizeof gv);
            memset(lights, 0, sizeof lights);
            player_count = 1;
            *reinterpret_cast<float*>(kSimSpeedGlobal) = 1.0f;

            *reinterpret_cast<Byte**>(engine + kEngTimeMgr) = time_mgr;
            *reinterpret_cast<Byte**>(engine + kEngReplayMgr) = replay;
            *reinterpret_cast<Byte**>(engine + kEngLocalPlayerMgr) = lpm;
            *reinterpret_cast<Byte**>(engine + kEngGameStatus) = game_status;
            *reinterpret_cast<Byte**>(engine + kEngZapController) = zap;
            *reinterpret_cast<Byte**>(engine + kEngPlayerVehicleMgr) = pvm;
            *reinterpret_cast<int32_t**>(engine + kEngLocalPlayerCount) = &player_count;
            *reinterpret_cast<Byte**>(lpm + kLpmBuckets) = lpm_node;
            *reinterpret_cast<uint32_t*>(lpm_node + kLpmNodeId) = 0;

            *reinterpret_cast<uint32_t*>(pvm + kPvmState0) = 0;
            *reinterpret_cast<Byte**>(pvm + kPvmVehicle0) = gv;
            *reinterpret_cast<Byte**>(pc + kPcActionMap0) = dummy_action_map;
            *reinterpret_cast<Byte**>(pc + kPcActionMapActive0) = dummy_action_map;

            *reinterpret_cast<uint32_t*>(gv + kGvControlMode) = 1;
            *reinterpret_cast<uint32_t*>(gv + kGvLightMask) = 4;  // DaytimeRunning
            *reinterpret_cast<Byte**>(gv + kGvLights) = lights;
            *reinterpret_cast<uint32_t*>(lights + kLightsMask) = 4;  // DaytimeRunning
            // Zero lamp objects in Lights (+0x230 = 0) so real 0x008E7AD0 only updates +0x220.
            *reinterpret_cast<uint32_t*>(lights + 0x230) = 0;

            g_kb_prev = false;
            g_pad_prev = false;
            g_was_driving = false;
            InterlockedExchange(&g_non_driving_seen, 0);
        };

        // Warm-up tick latches driving state without firing.
        reset_world();
        process_tick(engine, pc, true, false, false);
        check(g_was_driving);
        check((*reinterpret_cast<uint32_t*>(lights + kLightsMask) & 1u) == 0);

        // Rising edge on keyboard toggles Headlights ON in BOTH gv+0x530 and lights+0x220,
        // preserving DaytimeRunning (bit 2 -> mask 5).
        process_tick(engine, pc, true, true, false);
        check(*reinterpret_cast<uint32_t*>(gv + kGvLightMask) == 5u);
        check(*reinterpret_cast<uint32_t*>(lights + kLightsMask) == 5u);

        // Holding key across ticks must NOT strobe.
        process_tick(engine, pc, true, true, false);
        process_tick(engine, pc, true, true, false);
        check(*reinterpret_cast<uint32_t*>(lights + kLightsMask) == 5u);

        // Release then press again toggles Headlights OFF (mask returns to 4).
        process_tick(engine, pc, true, false, false);
        check(*reinterpret_cast<uint32_t*>(lights + kLightsMask) == 5u);
        process_tick(engine, pc, true, true, false);
        check(*reinterpret_cast<uint32_t*>(gv + kGvLightMask) == 4u);
        check(*reinterpret_cast<uint32_t*>(lights + kLightsMask) == 4u);

        // Controller rising edge toggles ON, holding does not strobe, second press toggles OFF.
        process_tick(engine, pc, true, false, false);
        process_tick(engine, pc, true, false, true);
        check(*reinterpret_cast<uint32_t*>(lights + kLightsMask) == 5u);
        process_tick(engine, pc, true, false, true);
        check(*reinterpret_cast<uint32_t*>(lights + kLightsMask) == 5u);
        process_tick(engine, pc, true, false, false);
        process_tick(engine, pc, true, false, true);
        check(*reinterpret_cast<uint32_t*>(lights + kLightsMask) == 4u);

        // Unfocused guard: pressing while unfocused does nothing, and keeping held on refocus
        // does not misfire.
        process_tick(engine, pc, true, false, false);
        process_tick(engine, pc, false, true, false);
        check(*reinterpret_cast<uint32_t*>(lights + kLightsMask) == 4u);
        process_tick(engine, pc, true, true, false);
        check(*reinterpret_cast<uint32_t*>(lights + kLightsMask) == 4u);

        // Pause interruption via InputMgr hook flag: holding across unpause must NOT misfire.
        process_tick(engine, pc, true, false, false);
        InterlockedExchange(&g_non_driving_seen, 1);
        process_tick(engine, pc, true, true, false);
        check(*reinterpret_cast<uint32_t*>(lights + kLightsMask) == 4u);

        // Individual driving-state guards: each alone must block toggling.
        auto expect_blocked = [&](auto mutate, auto restore) {
            process_tick(engine, pc, true, false, false);
            mutate();
            process_tick(engine, pc, true, true, false);
            check(*reinterpret_cast<uint32_t*>(lights + kLightsMask) == 4u);
            restore();
            // Even while still held right after guard clears, no misfire.
            process_tick(engine, pc, true, true, false);
            check(*reinterpret_cast<uint32_t*>(lights + kLightsMask) == 4u);
            process_tick(engine, pc, true, false, false);
        };

        expect_blocked([&] { time_mgr[kTimeMgrPaused] = 1; }, [&] { time_mgr[kTimeMgrPaused] = 0; });
        expect_blocked([&] { *reinterpret_cast<float*>(kSimSpeedGlobal) = 0.0f; },
                       [&] { *reinterpret_cast<float*>(kSimSpeedGlobal) = 1.0f; });
        expect_blocked([&] { game_status[kGameStatusSimPaused] = 1; },
                       [&] { game_status[kGameStatusSimPaused] = 0; });
        expect_blocked([&] { *reinterpret_cast<uint32_t*>(replay + kReplayState) = 2; },
                       [&] { *reinterpret_cast<uint32_t*>(replay + kReplayState) = 0; });
        expect_blocked([&] { *reinterpret_cast<int32_t*>(zap + kZapLevelCur) = 1; },
                       [&] { *reinterpret_cast<int32_t*>(zap + kZapLevelCur) = 0; });
        expect_blocked([&] { *reinterpret_cast<int32_t*>(zap + kZapLevelTarget) = 2; },
                       [&] { *reinterpret_cast<int32_t*>(zap + kZapLevelTarget) = 0; });
        expect_blocked([&] { lpm_node[kLpmNodeInZap] = 1; }, [&] { lpm_node[kLpmNodeInZap] = 0; });
        expect_blocked([&] { lpm_node[kLpmNodeEndScreen] = 1; }, [&] { lpm_node[kLpmNodeEndScreen] = 0; });
        expect_blocked([&] { pc[kPcControlsLocked0] = 1; }, [&] { pc[kPcControlsLocked0] = 0; });
        expect_blocked([&] { *reinterpret_cast<Byte**>(pc + kPcActionMap0) = nullptr; },
                       [&] { *reinterpret_cast<Byte**>(pc + kPcActionMap0) = dummy_action_map; });
        expect_blocked([&] { *reinterpret_cast<uint32_t*>(pvm + kPvmState0) = 2; },
                       [&] { *reinterpret_cast<uint32_t*>(pvm + kPvmState0) = 0; });
        expect_blocked([&] { *reinterpret_cast<Byte**>(pvm + kPvmVehicle0) = nullptr; },
                       [&] { *reinterpret_cast<Byte**>(pvm + kPvmVehicle0) = gv; });
        expect_blocked([&] { *reinterpret_cast<uint32_t*>(gv + kGvControlMode) = 0; },
                       [&] { *reinterpret_cast<uint32_t*>(gv + kGvControlMode) = 1; });
        expect_blocked([&] { *reinterpret_cast<Byte**>(gv + kGvLights) = nullptr; },
                       [&] { *reinterpret_cast<Byte**>(gv + kGvLights) = lights; });
        expect_blocked([&] { player_count = 0; }, [&] { player_count = 1; });

        // Coexistence with mod_popup_lamps: wire physics_vehicle+0x12E0 to the same Lights*,
        // toggle via mod_headlights, and verify 0x0087D7F3 dispatches open/close for 0x4C48.
        static Byte phys_veh[0x1300];
        static Byte spec[0x4900];
        static Byte header[0x60];
        static Byte records[2 * 0x50];
        static int32_t hinge_records[1] = {1};
        static Byte descriptors[16];
        static Byte states[32 * 0x8C];
        memset(phys_veh, 0, sizeof phys_veh);
        memset(spec, 0, sizeof spec);
        memset(header, 0, sizeof header);
        memset(records, 0, sizeof records);
        memset(descriptors, 0, sizeof descriptors);
        memset(states, 0, sizeof states);
        for (int i = 0; i < 32; ++i) states[i * 0x8C + 0x84] = 1;
        *reinterpret_cast<Byte**>(phys_veh + 0xAA4) = spec;
        *reinterpret_cast<Byte**>(phys_veh + 0xAA8) = header;
        *reinterpret_cast<Byte**>(phys_veh + 0xAAC) = records;
        *reinterpret_cast<int32_t**>(phys_veh + 0xAD0) = hinge_records;
        *reinterpret_cast<Byte**>(phys_veh + 0xC08) = states;
        *reinterpret_cast<Byte**>(phys_veh + 0x12E0) = lights;
        *reinterpret_cast<Byte**>(spec + 0x4884) = descriptors;
        *reinterpret_cast<uint32_t*>(header + 0x10) = 2;
        header[0x2A] = 1;
        *reinterpret_cast<uint16_t*>(header + 0x2E) = 1;
        *reinterpret_cast<int16_t*>(records + 0x50 + 0x1E) = -1;
        records[0x50 + 0x28] = 0;
        records[0x50 + 0x29] = 1;
        *reinterpret_cast<uint16_t*>(descriptors) = 0x4C48;

        g_test_popup_calls = 0;
        g_test_popup_rev = -1;
        g_test_popup_states = states;
        Byte saved_beacon[5], saved_dispatch[5];
        memcpy(saved_beacon, reinterpret_cast<void*>(0x0087B920), 5);
        memcpy(saved_dispatch, reinterpret_cast<void*>(0x00876F20), 5);
        auto write_jmp = [](uint32_t va, void* dst) {
            *reinterpret_cast<Byte*>(va) = 0xE9;
            *reinterpret_cast<int32_t*>(va + 1) = static_cast<int32_t>(reinterpret_cast<uintptr_t>(dst) - (va + 5));
        };
        write_jmp(0x0087B920, reinterpret_cast<void*>(test_noop_beacon));
        write_jmp(0x00876F20, reinterpret_cast<void*>(test_rec_dispatch));
        auto call_popup_site = [](Byte* veh) {
            using Fn = void(__thiscall*)(Byte*);
            const int32_t rel = *reinterpret_cast<const int32_t*>(0x0087D7F3 + 1);
            reinterpret_cast<Fn>(0x0087D7F3 + 5 + rel)(veh);
        };

        // Toggle ON -> mod_popup_lamps opens (reverse == 0).
        process_tick(engine, pc, true, true, false);
        call_popup_site(phys_veh);
        check(g_test_popup_calls == 1 && g_test_popup_rev == 0);
        // Toggle OFF -> mod_popup_lamps stows (reverse == 1).
        process_tick(engine, pc, true, false, false);
        process_tick(engine, pc, true, true, false);
        call_popup_site(phys_veh);
        check(g_test_popup_calls == 2 && g_test_popup_rev == 1);

        g_test_popup_states = nullptr;

        memcpy(reinterpret_cast<void*>(0x0087B920), saved_beacon, 5);
        memcpy(reinterpret_cast<void*>(0x00876F20), saved_dispatch, 5);
        *reinterpret_cast<float*>(kSimSpeedGlobal) = saved_sim_speed;
    }

    return errors;
}
#endif
