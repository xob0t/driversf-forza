// HUD maker badge and model nameplate with 16-bit glyph codes.
// See research/gui-assets.md ("Unlimited badges and plates") and research/asi.md.
//
// Vanilla path (Driver.exe 1.04, confirmed-static): the vehicle-data manager's
// vtable slot 0x134 (FUN_006C63D0) calls Lua getVehicleStats(id), reads the
// fields and builds a 0x100-byte vehicle info record with FUN_006C40C0, which
// formats Manufacturer and Model as one-character strings ("%c") at +0x90 and
// +0x92 and stores the model id at +0x94. Five screens (driving HUD, Shift
// HUD, two more HUD panels, garage shop) then pass +0x90 / +0x92 to the text
// element's narrow SetText (vtable +0xBC) of an element drawn in
// vehicles_font. So a badge or plate is one byte: about 70 free codes.
//
// The font itself takes 16-bit codes (FNTD records are u16, the glyph lookup
// FUN_00729440 is a binary search on them) and several texture pages (u16
// page index at record +0x12). The element's text stays narrow (its buffer
// is char[capacity]; the plate elements hold only a few characters), so the
// code can't travel as text. This module instead:
//
//   1. hooks the record build (the call at 0x006C6855) to also read the
//      optional vehicleStats fields ManufacturerGlyph / ModelGlyph (16-bit
//      codes from 0x100, written by src/dsfforza/game/gui_assets.py --wide-glyphs) while
//      the entry is still on the Lua stack, into a table by model id;
//   2. replaces the ten SetText(+0x90 / +0x92) calls. For a car with a code,
//      the element gets a slot code (kSlotCodes) of its own (gui_assets adds empty
//      glyph records for them), the slot's glyph record in the loaded
//      vehicles_font is overwritten with the 16-bit glyph's (position, size,
//      offsets, page), and the element's text becomes that one byte. Without
//      a code, the vanilla one-byte string.
//
// Cars without the new fields (every vanilla car, installs without the wide
// font) take the vanilla path unchanged.
#include "game_addrs.h"
#include "patch.h"
#include "shared.h"

#define WIN32_LEAN_AND_MEAN
#include <windows.h>

#include <stdio.h>
#include <string.h>

// ---- game addresses -------------------------------------------------------
static const uint32_t kGetIntField = 0x005E8210;   // bool cdecl (L, key, int* out, idx): t[key] as int
static const uint32_t kInfoCtor = 0x006C40C0;      // vehicle info record ctor (thiscall, 18 stack args)
static const uint32_t kInfoCtorCall = 0x006C6855;  // its only call, in FUN_006C63D0
static const uint8_t kInfoCtorCallBytes[5] = {0xE8, 0x66, 0xD8, 0xFF, 0xFF};

static const uint32_t kFontId = 0x6FFB8415;        // vehicles_font: FNTD +0x0C, font object +0x00
// Slot codes: control characters the narrow text layout draws as glyphs (FUN_00726320 breaks the line at 10..13 and tabs at 9; gui_assets.HUD_SLOT_CODES).
static const uint8_t kSlotCodes[] = {1, 2, 3, 4, 5, 6, 7, 8, 14, 15, 16, 17};
static const int kSlots = (int)sizeof kSlotCodes;

static const int kMaxId = 4096;
static const int kMaxEmblems = 12;    // = gui_assets.MAX_EMBLEMS (slots 1..12 in the 512x256 emblem atlas)
static uint16_t g_badge[kMaxId];
static uint16_t g_plate[kMaxId];
static uint8_t g_emblem[kMaxId];      // vehicleStats GarageEmblem (1..kMaxEmblems = slot in the emblem atlas)
static uint32_t g_ctor = kInfoCtor;   // jumped through by ctor_stub
static int g_wide_hits = 0;           // first few uses are logged

typedef bool(__cdecl* GetIntField)(void* L, const char* key, int* out, int idx);
typedef void(__fastcall* SetTextA)(void* self, void* edx, const char* text);

static uint16_t glyph_field(void* L, const char* key)
{
    int v = 0;
    // idx -2: the vehicleStats entry is on top of the stack, the key goes above it.
    if (!((GetIntField)kGetIntField)(L, key, &v, -2)) return 0;
    return (v > 0 && v <= 0xFFFF) ? (uint16_t)v : 0;
}

// Runs right before FUN_006C40C0, with the entry of model `id` on the Lua stack.
static void __cdecl read_codes(int id)
{
    if (id < 0 || id >= kMaxId) return;
    void* L = *(void**)dsf_addr::kLuaState;
    uint16_t badge = 0, plate = 0, emblem = 0;
    if (L) {
        badge = glyph_field(L, "ManufacturerGlyph");
        plate = glyph_field(L, "ModelGlyph");
        emblem = glyph_field(L, "GarageEmblem");
    }
    if ((badge || plate || emblem) && (g_badge[id] != badge || g_plate[id] != plate || g_emblem[id] != emblem))
        dsf_log("hud: model %d ManufacturerGlyph %u ModelGlyph %u GarageEmblem %u", id, badge, plate, emblem);
    g_badge[id] = badge;
    g_plate[id] = plate;
    g_emblem[id] = (emblem >= 1 && emblem <= kMaxEmblems) ? (uint8_t)emblem : 0;
}

// Replaces `call FUN_006C40C0`: same registers and stack on entry, so after
// read_codes it tail-jumps into the ctor, which returns to the original caller.
static __declspec(naked) void ctor_stub()
{
    __asm {
        pushad
        push dword ptr [esp + 36]   // model id: first stack argument (pushad 32 + return address 4)
        call read_codes
        add esp, 4
        popad
        jmp dword ptr [g_ctor]
    }
}

#pragma pack(push, 1)
struct Glyph {          // FNTD glyph record, 20 bytes
    uint16_t code, x, y, w, h, x_offset, y_offset, advance, unknown, page;
};
#pragma pack(pop)

// Font object (FUN_00729550): +0x00 id, +0x04 glyph count, +0x20 records.
// The font manager (engine +0x724, FUN_00729880/FUN_00729840) holds up to
// ten font pointers at +0x08, their count at +0x30.
static Glyph* find_glyph(uint8_t* font, uint16_t code)
{
    int count = *(int*)(font + 4);
    Glyph* g = *(Glyph**)(font + 0x20);
    int lo = 0, hi = count - 1;
    while (lo <= hi) {
        int mid = (lo + hi) / 2;
        if (g[mid].code == code) return &g[mid];
        if (g[mid].code < code) lo = mid + 1; else hi = mid - 1;
    }
    return nullptr;
}

static uint8_t* vehicles_font()
{
    uint8_t* engine = *(uint8_t**)dsf_addr::kEngine;
    if (!engine) return nullptr;
    uint8_t* mgr = *(uint8_t**)(engine + 0x724);
    if (!mgr) return nullptr;
    int n = *(int*)(mgr + 0x30);
    for (int i = 0; i < n && i < 10; i++) {
        uint8_t* font = ((uint8_t**)(mgr + 8))[i];
        if (font && *(uint32_t*)font == kFontId) return font;
    }
    return nullptr;
}

struct Slot {
    void* elem;
    uint16_t shown;   // 16-bit code the slot's record holds
    uint32_t used;    // last use, for reuse when every slot is taken (elements are re-created)
};
static Slot g_slots[kSlots];
static uint32_t g_clock = 0;

static void set_text(void* elem, const char* text, uint16_t code)
{
    void** vt = *(void***)elem;
    SetTextA set = (SetTextA)vt[0xBC / 4];
    if (code) {
        uint8_t* font = vehicles_font();
        Glyph* src = font ? find_glyph(font, code) : nullptr;
        int k = 0;
        while (k < kSlots && g_slots[k].elem && g_slots[k].elem != elem) k++;
        if (k == kSlots) {   // all taken: reuse the least recently set one
            k = 0;
            for (int i = 1; i < kSlots; i++)
                if (g_slots[i].used < g_slots[k].used) k = i;
        }
        Glyph* dst = font ? find_glyph(font, kSlotCodes[k]) : nullptr;
        if (src && dst) {
            bool changed = g_slots[k].elem != elem || g_slots[k].shown != code;
            g_slots[k].elem = elem;
            g_slots[k].shown = code;
            g_slots[k].used = ++g_clock;
            memcpy(&dst->x, &src->x, sizeof(Glyph) - sizeof(uint16_t));
            char slot[2] = {(char)kSlotCodes[k], 0};
            if (changed) set(elem, nullptr, "");   // text unchanged would skip the element's refresh
            set(elem, nullptr, slot);
            if (g_wide_hits < 16) {
                g_wide_hits++;
                dsf_log("hud: element %p slot %u shows U+%04X (page %u, %ux%u at %u,%u)", elem, kSlotCodes[k], code,
                        src->page, src->w, src->h, src->x, src->y);
            }
            return;
        }
        if (g_wide_hits < 16) {
            g_wide_hits++;
            dsf_log("hud: U+%04X not drawn (font %p, glyph %p, slot record %p): vanilla text", code, font, src, dst);
        }
    }
    set(elem, nullptr, text);
}

// thiscall-compatible (ecx = element, one stack argument, callee pops it).
// text points at record +0x90 (badge) or +0x92 (plate); the model id is at +0x94.
static void __fastcall hud_badge(void* elem, void*, const char* text)
{
    int id = *(const int*)(text + 4);
    set_text(elem, text, (id >= 0 && id < kMaxId) ? g_badge[id] : 0);
}

static void __fastcall hud_plate(void* elem, void*, const char* text)
{
    int id = *(const int*)(text + 2);
    set_text(elem, text, (id >= 0 && id < kMaxId) ? g_plate[id] : 0);
}

// ---- one-character slot texts ----------------------------------------------
// Two places of the text renderer (confirmed-static) OR all bytes of a narrow
// string together and treat the string as empty when the result is 0x20 or
// less, so a string of spaces and control characters has no length: the text
// setup FUN_007215E0 (check at 0x007216BE) and the text key FUN_00724850
// ({text, wide text, length, hash}, check at 0x0072487A; the draw FUN_00721F80
// returns early for a key shorter than 2). A slot code alone is such a string,
// so the slot texts drew nothing, whatever the slot record held (runs
// vm-20261025-063019, -063317, -065150: no badge or plate, page 0 glyphs
// included). Both checks (`cmp dl,0x20; ja +2; xor ecx,ecx`) jump to a stub
// that keeps the length of a one-byte string whose byte is a slot code and
// does as vanilla otherwise. There ecx holds the byte count with the terminator
// (2 for one character), esi the string, and eax is free.
static const uint8_t kTextLenBytes[7] = {0x80, 0xFA, 0x20, 0x77, 0x02, 0x33, 0xC9};
static const uint32_t kTextLenChecks[2] = {0x007216BE, 0x0072487A};
#ifdef DSF_OFFLINE_TEST
// Adjacent dword has bit 0 set in offline tests so an unguarded BT m32, r32
// with eax == 32 (single-space string " ") reads it and fails (#1079).
static uint32_t g_slot_mask[2] = {0, 1u};
#else
static uint32_t g_slot_mask[1] = {0};  // bit c set for every slot code c (< 32)
#endif

static __declspec(naked) void textlen_stub_setup()
{
    __asm {
        cmp dl, 0x20
        ja keep
        cmp ecx, 2
        jne empty
        movzx eax, byte ptr [esi]
        cmp eax, 0x20              // dl == 0x20 (" ") gives eax == 32; BT m32, r32 would read past g_slot_mask
        jae empty
        bt g_slot_mask, eax
        jc keep
    empty:
        xor ecx, ecx
    keep:
        mov eax, 0x007216C5
        jmp eax
    }
}

static __declspec(naked) void textlen_stub_key()
{
    __asm {
        cmp dl, 0x20
        ja keep
        cmp ecx, 2
        jne empty
        movzx eax, byte ptr [esi]
        cmp eax, 0x20
        jae empty
        bt g_slot_mask, eax
        jc keep
    empty:
        xor ecx, ecx
    keep:
        mov eax, 0x00724881
        jmp eax
    }
}

static bool textlen_init()
{
    for (int k = 0; k < kSlots; k++) g_slot_mask[0] |= 1u << kSlotCodes[k];
    g_slot_mask[0] &= ~1u;  // never the terminator
    Hook hooks[2] = {
        {kTextLenChecks[0], (void*)textlen_stub_setup, sizeof kTextLenBytes, {}, false},
        {kTextLenChecks[1], (void*)textlen_stub_key, sizeof kTextLenBytes, {}, false},
    };
    memcpy(hooks[0].old, kTextLenBytes, sizeof kTextLenBytes);
    memcpy(hooks[1].old, kTextLenBytes, sizeof kTextLenBytes);
    if (!hooks_match("hud: text length", hooks, 2) || !apply_hooks("hud: text length", hooks, 2)) return false;
    dsf_log("hud: text length checks at %08X and %08X keep one-character slot texts (mask %08X)", kTextLenChecks[0],
            kTextLenChecks[1], g_slot_mask[0]);
    return true;
}

// ---- maker list logos ---------------------------------------------------------
// The garage maker list shows each group's badge string ("%c" of Manufacturer,
// group +0x64) through ManufacturerLogoReferenceList, a one-byte code with no
// room for a slot. The renderer also draws "ID:n" as localised string n
// (FUN_007215E0 -> FUN_008352B0), and a localised string is UTF-16, so for a
// car with a ManufacturerGlyph whose one-character string gui_assets.py put in
// global.fchunk (ID kGlyphStringBase + code), mod_garage writes "ID:n" into the
// list instead. Checked against the loaded string table first: without the
// string the text would be drawn as the characters "I", "D", ":"...
static const uint32_t kStringTable = 0x0124A794;    // [..]: localised strings, this of FUN_008352B0
static const uint32_t kStringLookup = 0x008352B0;   // thiscall (table, id) -> const wchar_t* or 0
static const int kGlyphStringBase = 900000;         // = gui_assets.GLYPH_STRING_BASE
typedef const wchar_t*(__fastcall* StringLookupFn)(void* table, void*, int id);

struct LogoText {
    uint16_t code;
    char text[14];
};
static LogoText g_logo_texts[512];
static int g_logo_n = 0;
static bool g_hud_active = false;

static const wchar_t* lookup_string(int id)
{
    void* table = *(void**)kStringTable;
    if (!table) return nullptr;
    __try {
        return ((StringLookupFn)kStringLookup)(table, nullptr, id);
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return nullptr;
    }
}

const char* hud_maker_logo_text(int id)
{
    if (!g_hud_active || id < 0 || id >= kMaxId || !g_badge[id]) return nullptr;
    uint16_t code = g_badge[id];
    for (int i = 0; i < g_logo_n; i++)
        if (g_logo_texts[i].code == code) return g_logo_texts[i].text;
    const wchar_t* s = lookup_string(kGlyphStringBase + code);
    if (!s || s[0] != code || s[1]) {
        static int noted = 0;
        if (noted++ < 4)
            dsf_log("hud: maker logo: no string %d holding U+%04X (model %d); vanilla badge text", kGlyphStringBase + code,
                    code, id);
        return nullptr;
    }
    if (g_logo_n >= (int)(sizeof g_logo_texts / sizeof g_logo_texts[0])) return nullptr;
    LogoText& t = g_logo_texts[g_logo_n++];
    t.code = code;
    _snprintf_s(t.text, sizeof t.text, _TRUNCATE, "ID:%d", kGlyphStringBase + code);
    if (g_logo_n <= 4) dsf_log("hud: maker logo: model %d U+%04X as \"%s\"", id, code, t.text);
    return t.text;
}

// One `element->SetText(record + 0x90 or + 0x92)` call site:
//   mov r, [r + 0xBC] ; lea r, [esp + disp] ; push r ; (mov ecx, reg) ; call r
// becomes
//   lea eax, [esp + disp] ; push eax ; (mov ecx, reg) ; call hud_badge/plate ; nop...
// esp is the same at the lea as in the original, so disp is unchanged.
struct Site {
    const char* what;
    uint32_t va;
    uint8_t len;
    uint8_t orig[18];
    uint32_t disp;     // record + 0x90 / + 0x92, relative to esp
    uint8_t ecx_from;  // 0: ecx already holds the element; else the ModRM byte of `mov ecx, reg`
    bool plate;
    uint32_t resume;   // 0: inline; else the site is too short: jmp to a stub that ends with jmp resume
};

static const Site kSites[] = {
    {"driving HUD badge (vehicle_brand)", 0x006D4EA0, 16,
     {0x8B, 0x92, 0xBC, 0x00, 0x00, 0x00, 0x8D, 0x84, 0x24, 0x98, 0x00, 0x00, 0x00, 0x50, 0xFF, 0xD2},
     0x98, 0, false, 0},
    {"driving HUD plate (vehicle_model)", 0x006D4EB8, 16,
     {0x8B, 0x80, 0xBC, 0x00, 0x00, 0x00, 0x8D, 0x94, 0x24, 0x9A, 0x00, 0x00, 0x00, 0x52, 0xFF, 0xD0},
     0x9A, 0, true, 0},
    {"Shift HUD badge", 0x006CFBDD, 16,
     {0x8B, 0x80, 0xBC, 0x00, 0x00, 0x00, 0x8D, 0x94, 0x24, 0x9C, 0x00, 0x00, 0x00, 0x52, 0xFF, 0xD0},
     0x9C, 0, false, 0},
    {"Shift HUD plate", 0x006CFBF6, 16,
     {0x8B, 0x92, 0xBC, 0x00, 0x00, 0x00, 0x8D, 0x84, 0x24, 0x9E, 0x00, 0x00, 0x00, 0x50, 0xFF, 0xD2},
     0x9E, 0, true, 0},
    {"HUD panel 0x6DBA badge", 0x006DBADD, 16,
     {0x8B, 0x80, 0xBC, 0x00, 0x00, 0x00, 0x8D, 0x94, 0x24, 0x9C, 0x00, 0x00, 0x00, 0x52, 0xFF, 0xD0},
     0x9C, 0, false, 0},
    {"HUD panel 0x6DBA plate", 0x006DBAF6, 16,
     {0x8B, 0x92, 0xBC, 0x00, 0x00, 0x00, 0x8D, 0x84, 0x24, 0x9E, 0x00, 0x00, 0x00, 0x50, 0xFF, 0xD2},
     0x9E, 0, true, 0},
    {"garage shop badge (GarageShop_VehicleName)", 0x0070E361, 18,
     {0x8B, 0x90, 0xBC, 0x00, 0x00, 0x00, 0x8D, 0x8C, 0x24, 0xB0, 0x00, 0x00, 0x00, 0x51, 0x8B, 0xCF, 0xFF, 0xD2},
     0xB0, 0xCF /* mov ecx, edi */, false, 0},
    // 0x70E373: lea ecx, [esp+0xB2]; push ecx; jmp 0x70E3B9 (shared tail: mov ecx, ebx; call [vt+0xBC]),
    // which continues at 0x70E3C5.
    {"garage shop plate (GarageShop_ModelName)", 0x0070E373, 10,
     {0x8D, 0x8C, 0x24, 0xB2, 0x00, 0x00, 0x00, 0x51, 0xEB, 0x3C},
     0xB2, 0xCB /* mov ecx, ebx */, true, 0x0070E3C5},
    {"vehicle panel badge (vehicle_brand)", 0x00711687, 18,
     {0x8B, 0x92, 0xBC, 0x00, 0x00, 0x00, 0x8D, 0x84, 0x24, 0xDC, 0x00, 0x00, 0x00, 0x50, 0x8B, 0xCD, 0xFF, 0xD2},
     0xDC, 0xCD /* mov ecx, ebp */, false, 0},
    {"vehicle panel plate (vehicle_model)", 0x0071169F, 16,
     {0x8B, 0x80, 0xBC, 0x00, 0x00, 0x00, 0x8D, 0x94, 0x24, 0xDE, 0x00, 0x00, 0x00, 0x52, 0xFF, 0xD0},
     0xDE, 0, true, 0},
};

// Writes `lea eax,[esp+disp]; push eax; (mov ecx,reg); call target` at `at` (code
// that will run at address `va`); returns the number of bytes written.
static size_t emit_call(uint8_t* at, uint32_t va, const Site& s)
{
    size_t n = 0;
    at[n++] = 0x8D; at[n++] = 0x84; at[n++] = 0x24;   // lea eax, [esp + disp32]
    memcpy(at + n, &s.disp, 4); n += 4;
    at[n++] = 0x50;                                   // push eax
    if (s.ecx_from) { at[n++] = 0x8B; at[n++] = s.ecx_from; }
    void* target = s.plate ? (void*)hud_plate : (void*)hud_badge;
    at[n++] = 0xE8;
    int32_t rel = (int32_t)((uint32_t)target - (va + (uint32_t)n + 4));
    memcpy(at + n, &rel, 4); n += 4;
    return n;
}

static bool patch_site(const Site& s)
{
    uint8_t buf[32];
    memset(buf, 0x90, sizeof buf);
    if (!s.resume) {
        size_t n = emit_call(buf, s.va, s);
        if (n > s.len) {
            dsf_log("hud: %s: %u bytes do not fit in %u", s.what, (unsigned)n, s.len);
            return false;
        }
        return patch_bytes(s.va, buf, s.len, s.orig);
    }
    uint8_t* stub = (uint8_t*)alloc_exec(32);
    if (!stub) return false;
    size_t n = emit_call(stub, (uint32_t)stub, s);
    stub[n] = 0xE9;
    int32_t rel = (int32_t)(s.resume - ((uint32_t)stub + (uint32_t)n + 5));
    memcpy(stub + n + 1, &rel, 4);
    return patch_jmp(s.va, stub, s.len, s.orig);
}

// ---- garage card emblem -----------------------------------------------------
// research/gui-assets.md, "Garage card emblem". The "SF" disc at a garage car
// card's top right is the 3D sprite object Spr3D.unlocked<N> of card N
// (GUI_FrontEnd.fchunk; MmDk CObjectSprite3D, one resource slot at +0x104).
// All twenty share one sprite resource (Driver's CResSprite subclass: image
// plus four UV pairs at +0x30, here the SF rect of the card icon atlas
// 20125a7f761d9d2c, 512 x 256). The car list (FUN_007113A0) never touches it;
// the menu script shows it per itemState_N.
//
// For a car with vehicleStats GarageEmblem = 1 the card's sprite is pointed at
// a spare sprite resource made to look like the SF one: Header_Sprite_20, card
// 20's picture slot (free while the maker group has fewer than 20 cars, or
// while the garage module shows it 19 cards at a time), gets
// the SF resource's UVs and the texture kLogo (512 x 256, the package emblem in
// the SF rect; gui_assets.py puts it in Fonts.fchunk so it is always loaded).
// The sprite sizes itself from the bound texture (FUN_00B42100), so texture
// size and UVs both have to match the SF resource's. Other cars get their
// original resource back. The spare's own UVs come back before anything else
// uses it: a group of 20 cars shown as vanilla, or the challenge browser, which shares
// Header_Sprite_01..20 and even the card objects: its texture-slot lookups are
// wrapped and put every disc back to the SF resource. (Leaving the vehicles
// screen sets the SF resource back on the discs too; entering it refills the
// list, so this hook runs again.)
//
// Hook: in the car list loop, `mov edx,[ecx+0xF8]; mov [edx],edi` (the
// itemState_N write) at 0x007118A5 becomes a call to card_stub. There ebp is
// the card index, esi the vehicles screen, [esp+0x18] the model id and
// [esp+0x28] the number of cars in the group.
static const uint32_t kCardSite = 0x007118A5;
static const uint8_t kCardSiteBytes[8] = {0x8B, 0x91, 0xF8, 0x00, 0x00, 0x00, 0x89, 0x3A};
// CObjectSprite3D::Draw (0x00B41A20) calls res->vtable[0xB8] (CResSprite::vfunc_B8 0x00ADAD90),
// which copies res+0x30 UVs into a stack quad and submits it immediately. Wrapping that 8-byte
// virtual call selects per-card UVs (g_slot_uv[emblem - 1]) when drawing g_spare_res, so up to
// 12 distinct emblems display simultaneously in one maker carousel from one 512x256 texture.
static const uint32_t kSprite3DDrawSite = 0x00B41BC4;
static const uint8_t kSprite3DDrawBytes[8] = {0x8B, 0x90, 0xB8, 0x00, 0x00, 0x00, 0xFF, 0xD2};
// Issue #920: the "DRIVE THIS VEHICLE?" confirmation screen (afterBuyPopUp) shows the vanilla SF
// crest as a 2D vector mesh (CObjectMesh2D "garage_logo", garage_logo.gck.rimodel). Wrapping
// CObjectMesh2D::Draw's vfunc+0xF4 call (0x00B35840) and the three AfterBuyPopUp GetMenu() calls
// (buy 0x0070F31E, owned select 0x0070F68E, garage 0x00710636) draws the selected car's emblem
// slot via MmDk::CResSprite::vfunc_B4 (0x00ADAFE0) in garage_logo's exact 2D transform and bounds.
static const uint32_t kMesh2DDrawSite = 0x00B35840;
static const uint8_t kMesh2DDrawBytes[8] = {0x8B, 0x90, 0xF4, 0x00, 0x00, 0x00, 0xFF, 0xD2};
static const uint32_t kPopupBuyMenuSite = 0x0070F31E;
static const uint32_t kPopupOwnedMenuSite = 0x0070F68E;
static const uint32_t kPopupGarageMenuSite = 0x00710636;
static const uint32_t kGetMenu = 0x006CC930;          // thiscall screen->GetMenu()
static const uint32_t kFindScreen = 0x006C9E30;       // thiscall controller->FindScreen(name)
static const uint32_t kFindPage = 0x00AB83C0;         // thiscall menu->FindPage(name)
static const uint32_t kPopupCategory = 0x00F18204;    // 2 = Vehicles, 3 = Abilities, 4 = Challenges
static const uint32_t kVtMesh2D = 0x00E8C35C;         // MmDk::CObjectMesh2D
static const uint32_t kResSpriteDraw2D = 0x00ADAFE0;  // MmDk::CResSprite::vfunc_B4 (stateless 2D quad draw)
// Local vertex bounds of garage_logo.gck (Install/menusmaster.sp MODL[21] / DRSP[25]):
// x in [-220.29, +220.79] (w=441.08), y in [-151.52, +157.27] Y-up -> [-157.27, +151.52] Y-down (h=308.79).
static const float kPopupLogoLeft = -220.29f;
static const float kPopupLogoTop = -157.27f;
static const float kPopupLogoW = 441.08f;
static const float kPopupLogoH = 308.79f;
// Pixel shifts from slot 0 (CARD_SF_BOX, block 60,0) in the 512x256 emblem atlas.
// Matches gui_assets.EMBLEM_SLOTS and font_virtual.cpp kEmblemSlotBx/By.
static const int kEmblemDx[kMaxEmblems] = {0, 112, -112, -224, 0, 112, -112, -224, 0, 112, -112, -224};
static const int kEmblemDy[kMaxEmblems] = {0, 0, 0, 0, 80, 80, 80, 80, 160, 160, 160, 160};
static const uint32_t kFindObject = 0x00ABED70;     // thiscall page->Find("Prefix.Name", -1)
static const uint32_t kSetResource = 0x00AB3800;    // thiscall object->SetResource(slot, entry, flag)
static const uint32_t kSpriteTexture = 0x00ADA7F0;  // fastcall: sprite resource -> texture slot (+0x30 u64 UID)
static const uint32_t kFindTexture = 0x00BAC620;    // thiscall (engine+0xC)->Find(lo, hi, info[6])
static const uint32_t kSetTexture = 0x006CC6F0;     // thiscall texture slot->Set(lo, hi): release, set, bind
static const uint32_t kVtSprite3D = 0x00E8CC54;     // MmDk::CObjectSprite3D
static const uint32_t kVtResSprite = 0x00E849AC;    // MmDk::CResSprite
static const uint32_t kVtGameSprite = 0x00E28570;   // Driver's CResSprite subclass (factory 0x006CACE0)
static const uint32_t kLogoLo = 0x7EEF12F0, kLogoHi = 0x2D2E5AF0;   // gui_assets.FORZA_LOGO_UID f012ef7ef05a2e2d
static const char* const kSpareName = "Header_Sprite_20";
static const int kCards = 20;
static const int kUvBytes = 0x20;                   // four {u, v} float pairs at resource +0x30

// `call FUN_00ADA7F0` sites that hand Header_Sprite_NN resources to their texture
// setters: the challenge browser's fill and picture update, the car list's.
static const uint32_t kSlotSites[] = {0x0070D72A, 0x0070D3BF, 0x00711537, 0x00711354};

typedef void*(__fastcall* FindObjectFn)(void* page, void*, const char* name, int index);
typedef void*(__fastcall* FindResFn)(void* reg, void*, const char* name, int kind, int index);
typedef int(__fastcall* SetResourceFn)(void* obj, void*, int slot, void* entry, int flag);
typedef uint8_t*(__fastcall* SpriteTextureFn)(void* res, void*);
typedef void(__fastcall* SetTextureFn)(void* slot, void*, uint32_t lo, uint32_t hi);
typedef bool(__fastcall* FindTextureFn)(void* mgr, void*, uint32_t lo, uint32_t hi, uint32_t* info);
typedef void(__fastcall* Sprite3DDrawFn)(void* res, void*, void* mat, float w, float h, void* color);
typedef void(__fastcall* Sprite2DDrawFn)(void* res, void*, const void* mat, float w, float h, void* ctx, void* color);
typedef void(__fastcall* Mesh2DDrawFn)(void* res, void*, const void* mat, void* ctx, void* color, uint32_t flag);
typedef void*(__fastcall* GetMenuFn)(void* screen, void*);
typedef void*(__fastcall* FindScreenFn)(void* controller, void*, const char* name);
typedef void*(__fastcall* FindPageFn)(void* menu, void*, const char* name);

// MmDk::CMatrix2D (confirmed-static from FUN_0071D160 and FUN_00ADBE70).
struct Matrix2D {
    uint32_t vt;
    float xx, xy, sx;
    float yx, yy, sy;
    float px, py;
};

static bool g_card_emblem = false;
static int g_emblem_logs = 0;
static bool g_emblem_debug = false;    // [hud] emblem_debug=1: log every card's decision
static int g_step = 0;                // last step reached in card_emblem_body (logged if it faults)

// Card N's disc exists once per menu page that holds the cards: the maker list
// page and the card browser page (Enter) each have their own Spr3D.unlocked<N>.
static const int kPagesMax = 4;
struct Disc {
    uint8_t* obj;     // a Spr3D.unlocked<N> object
    void* orig;       // its own resource entry (the shared SF one)
};
struct Card {
    Disc disc[kPagesMax];
    int discs;
    uint8_t emblem;  // 1..kMaxEmblems while swapped onto g_spare, 0 otherwise
};
static Card g_cards[kCards];
static uint8_t* g_card_menu = nullptr; // owner of every saved disc and the dressed spare
static void* g_spare = nullptr;        // spare's registry entry while it is dressed as the package emblem
static uint8_t* g_spare_res = nullptr; // its resource object
static uint8_t g_spare_uv[kUvBytes];   // its own UVs, put back by spare_release
static uint8_t g_emblem_uv[kUvBytes];  // the SF UVs (slot 1) we wrote into this spare
static uint8_t g_slot_uv[kMaxEmblems][kUvBytes];  // precomputed UVs for atlas slots 1..kMaxEmblems
static int g_fill = 0, g_spare_fill = -1;
static uint8_t* g_popup_logo[2] = {};  // garage_logo CObjectMesh2D on afterBuyPopUp[_noSelection]
static int g_popup_logos = 0;
static uint8_t g_popup_emblem = 0;     // selected car's emblem slot while AfterBuyPopUp is showing a ported car
static Sprite2DDrawFn g_draw2d = (Sprite2DDrawFn)kResSpriteDraw2D;

static void build_slot_uvs()
{
    const float* base = (const float*)g_emblem_uv;
    for (int s = 0; s < kMaxEmblems; s++) {
        float du = (float)kEmblemDx[s] / 512.0f;
        float dv = (float)kEmblemDy[s] / 256.0f;
        float* dst = (float*)g_slot_uv[s];
        for (int v = 0; v < 4; v++) {
            dst[v * 2 + 0] = base[v * 2 + 0] + du;
            dst[v * 2 + 1] = base[v * 2 + 1] + dv;
        }
    }
}

static uint32_t vtable_of(const void* p) { return p ? *(const uint32_t*)p : 0; }

static uint8_t* resource_of(void* entry) { return entry ? *(uint8_t**)((uint8_t*)entry + 0x1C) : nullptr; }

static bool is_sprite_resource(const void* res)
{
    return res && (vtable_of(res) == kVtResSprite || vtable_of(res) == kVtGameSprite);
}

// A remembered entry needs its resource pointer (+0x1C) and a sprite
// through the end of the four UV pairs. Readability alone can't prove ownership.
static bool readable_sprite(void* entry)
{
    if (!patch_readable(entry, 0x20)) return false;
    uint8_t* res = resource_of(entry);
    return patch_readable(res, 0x30 + kUvBytes) && is_sprite_resource(res);
}

// Texture slot of a sprite resource entry, or null.
static uint8_t* texture_slot(void* entry)
{
    uint8_t* res = resource_of(entry);
    return is_sprite_resource(res) ? ((SpriteTextureFn)kSpriteTexture)(res, nullptr) : nullptr;
}

static void log_resource(const char* what, void* entry)
{
    uint8_t* res = resource_of(entry);
    uint8_t* slot = texture_slot(entry);
    const float* uv = res ? (const float*)(res + 0x30) : nullptr;
    dsf_log("hud: emblem: %s entry %p kind %d res %p (vt %08X) tex %p uid %08X%08X size %ux%u "
            "uv %.4f,%.4f %.4f,%.4f %.4f,%.4f %.4f,%.4f",
            what, entry, entry ? *(int*)((uint8_t*)entry + 0x14) : -1, res, vtable_of(res), slot,
            slot ? *(uint32_t*)(slot + 0x34) : 0, slot ? *(uint32_t*)(slot + 0x30) : 0,
            slot ? *(uint32_t*)(slot + 0x0C) : 0, slot ? *(uint32_t*)(slot + 0x10) : 0,
            uv ? uv[0] : 0, uv ? uv[1] : 0, uv ? uv[2] : 0, uv ? uv[3] : 0,
            uv ? uv[4] : 0, uv ? uv[5] : 0, uv ? uv[6] : 0, uv ? uv[7] : 0);
}

static void forget_cards()
{
    memset(g_cards, 0, sizeof g_cards);
    g_card_menu = nullptr;
    g_spare = nullptr;
    g_spare_res = nullptr;
    g_spare_fill = -1;
    g_popup_logo[0] = g_popup_logo[1] = nullptr;
    g_popup_logos = 0;
    g_popup_emblem = 0;
}

static void* find_spare(void* reg)
{
    void** vt = *(void***)reg;
    return ((FindResFn)vt[0x14 / 4])(reg, nullptr, kSpareName, 1, -1);
}

// Only the live screen supplies pointers here. A new world can reuse even the
// same menu, registry entry and resource addresses, but its picture has its
// own UVs. The texture UID changes even within one visit (research/asi.md, #605).
static bool owns_spare(uint8_t* menu)
{
    if (!menu || menu != g_card_menu) return false;
    void* reg = *(void**)(menu + 0x280);
    if (!reg) return false;
    void* entry = find_spare(reg);
    if (entry != g_spare || !readable_sprite(entry) || resource_of(entry) != g_spare_res) return false;
    return memcmp(g_spare_res + 0x30, g_emblem_uv, kUvBytes) == 0;
}

// Both the car and challenge browser can be the first visitor after a quit.
// Never give the previous world's spare its UVs back, even if still mapped.
static uint8_t* card_menu(uint8_t* screen, const char* user)
{
    uint8_t* controller = *(uint8_t**)(screen + 4);
    uint8_t* menu = controller ? *(uint8_t**)(controller + 8) : nullptr;
    if (g_spare && !owns_spare(menu)) {
        if (g_emblem_debug)
            dsf_log("hud: emblem: %s menu %p drops cards of %p without restoring", user, menu, g_card_menu);
        forget_cards();
    }
    return menu;
}

static void restore_all_cards(const char* why);

// Give the spare back only after checking its owner. No saved disc may
// outlive the binding we use to recognise that owner.
static void spare_release(const char* why)
{
    if (!g_spare_res) return;
    restore_all_cards(why);
    memcpy(g_spare_res + 0x30, g_spare_uv, kUvBytes);
    if (g_emblem_debug || g_emblem_logs < 24) {
        g_emblem_logs++;
        dsf_log("hud: emblem: %s takes %s back (UVs restored)", why, kSpareName);
    }
    forget_cards();
}

// Dresses the spare as the package emblem (once per fill), or returns null (logged).
static void* spare_entry(uint8_t* menu, void* sf_entry)
{
    if (g_spare && g_spare_fill == g_fill) return g_spare;
    g_step = 40;
    void* entry = find_spare(*(void**)(menu + 0x280));
    g_step = 41;
    uint8_t* res = resource_of(entry);
    uint8_t* sf = resource_of(sf_entry);
    uint8_t* slot = texture_slot(entry);
    uint8_t* sf_slot = texture_slot(sf_entry);
    static int logs = 0;
    bool log = logs++ < 4;
    if (!slot || !is_sprite_resource(sf)) {
        if (log) dsf_log("hud: emblem: no sprite resource %s (%p) or SF resource (%p); card emblems stay vanilla",
                         kSpareName, entry, sf_entry);
        return nullptr;
    }
    uint8_t* engine = *(uint8_t**)dsf_addr::kEngine;
    uint32_t info[8] = {};
    g_step = 42;
    if (!engine || !((FindTextureFn)kFindTexture)(*(void**)(engine + 0xC), nullptr, kLogoLo, kLogoHi, info)) {
        if (log) dsf_log("hud: emblem: texture %08X%08X not loaded (Fonts.fchunk from gui_assets.py not installed?); "
                         "card emblems stay vanilla", kLogoHi, kLogoLo);
        return nullptr;
    }
    if (log) log_resource("spare before", entry);
    if (!g_spare) memcpy(g_spare_uv, res + 0x30, kUvBytes);
    memcpy(g_emblem_uv, sf + 0x30, kUvBytes);
    build_slot_uvs();
    memcpy(res + 0x30, g_emblem_uv, kUvBytes);
    g_step = 43;
    // Preserve the SF resource's logical 512x256 slot size: SetTexture (0x006CC6F0 -> 0x006CC640 ->
    // 0x00AC6370) writes the bound D3D9 texture's pixel size (2048x1024 for high-res emblems, #928)
    // into slot+0x0C/+0x10, which CObjectSprite3D::SetResource (0x00B42100) uses as the 3D quad size.
    // Restoring sf_w x sf_h keeps card quads identically sized while sampling the 2048x1024 mip chain.
    uint32_t sf_w = (sf_slot && *(uint32_t*)(sf_slot + 0x0C)) ? *(uint32_t*)(sf_slot + 0x0C) : 512u;
    uint32_t sf_h = (sf_slot && *(uint32_t*)(sf_slot + 0x10)) ? *(uint32_t*)(sf_slot + 0x10) : 256u;
    // As the car list's picture update does (0x00711370): release the old reference, set, bind.
    ((SetTextureFn)kSetTexture)(slot, nullptr, kLogoLo, kLogoHi);
    *(uint32_t*)(slot + 0x0C) = sf_w;
    *(uint32_t*)(slot + 0x10) = sf_h;
    g_step = 44;
    if (log) {
        dsf_log("hud: emblem: bound texture %08X%08X (%ux%u, logical slot %ux%u)", kLogoHi, kLogoLo, info[0], info[1],
                sf_w, sf_h);
        log_resource("spare after", entry);
    }
    g_card_menu = menu;
    g_spare = entry;
    g_spare_res = res;
    g_spare_fill = g_fill;
    return entry;
}

// Runs for every car the list files into card `index` (the last one wins).
static void card_emblem_body(uint8_t* screen, int id, int index, int cars)
{
    g_step = 1;
    if (index < 0 || index >= kCards || !screen) return;
    uint8_t* menu = card_menu(screen, "car list");
    if (!menu || !*(void**)(menu + 0x280)) return;
    if (index == 0) g_fill++;
    // The spare is card 20's picture: a group of 20 cars shown on 20 cards needs
    // it for that. the garage module shows a group of 20 or more 19 cards
    // at a time, which leaves card 20 free (`cars` then counts the cars from the
    // window's first on); only with [garage] max_cars=20 (no window) does a
    // group of 20 still get card 20.
    bool card20 = cars >= kCards && garage_card_limit() >= kCards;
    if (card20 && g_spare) spare_release("a group of 20 cars");
    uint8_t want = (id >= 0 && id < kMaxId && !card20) ? g_emblem[id] : 0;
    if (g_emblem_debug)
        dsf_log("hud: emblem: fill %d card %d model %d -> slot %u", g_fill, index + 1, id, (unsigned)want);
    Card& card = g_cards[index];
    if (!want && !card.discs && g_emblem_logs >= 8) return;   // nothing swapped on this card yet
    char name[32];
    _snprintf_s(name, sizeof name, _TRUNCATE, "Spr3D.unlocked%d", index + 1);
    // The menu's pages (FUN_00AB83C0 walks them): count at +0x1B0, array at +0x1B4.
    int pages = *(int*)(menu + 0x1B0);
    void** page_list = *(void***)(menu + 0x1B4);
    if (!page_list || pages <= 0 || pages > 256) return;
    uint8_t* found[kPagesMax];
    int n = 0;
    for (int i = 0; i < pages && n < kPagesMax; i++) {
        if (!page_list[i]) continue;
        g_step = 2;
        uint8_t* obj = (uint8_t*)((FindObjectFn)kFindObject)(page_list[i], nullptr, name, -1);
        g_step = 3;
        if (!obj || vtable_of(obj) != kVtSprite3D) continue;
        bool dup = false;
        for (int k = 0; k < n; k++) dup |= found[k] == obj;
        if (!dup) found[n++] = obj;
    }
    if (!n) {
        if (g_emblem_logs < 8) {
            g_emblem_logs++;
            dsf_log("hud: emblem: %s not found as a 3D sprite in %d pages", name, pages);
        }
        return;
    }
    // Only a disc still wearing our spare needs a remembered original.
    Disc next[kPagesMax];
    for (int k = 0; k < n; k++) {
        next[k].obj = found[k];
        void* current = *(void**)(found[k] + 0x104);
        next[k].orig = current;
        if (g_spare && current == g_spare) {
            next[k].orig = nullptr;
            for (int j = 0; j < card.discs; j++)
                if (card.disc[j].obj == found[k] && readable_sprite(card.disc[j].orig))
                    next[k].orig = card.disc[j].orig;
        }
    }
    g_step = 4;
    void* spare = want ? spare_entry(menu, next[0].orig) : nullptr;
    card.discs = 0;
    card.emblem = spare ? want : 0;
    g_step = 5;
    for (int k = 0; k < n; k++) {
        uint8_t* obj = next[k].obj;
        void* current = *(void**)(obj + 0x104);
        if (g_emblem_logs < 8) {
            g_emblem_logs++;
            dsf_log("hud: emblem: card %d model %d GarageEmblem %u: %s %p (%d of %d pages)", index + 1, id,
                    (unsigned)want, name, obj, k + 1, n);
            log_resource("card resource", current);
        }
        if (!next[k].orig) continue;
        if (spare) card.disc[card.discs++] = next[k];
        void* target = spare ? spare : next[k].orig;
        if (target == current) continue;
        // Keep the object's own flag byte (+0x34, written by SetResource from its last argument).
        g_step = 6;
        ((SetResourceFn)kSetResource)(obj, nullptr, 0, target, *(uint8_t*)(obj + 0x34));
        g_step = 7;
        if (g_emblem_logs < 40) {
            g_emblem_logs++;
            dsf_log("hud: emblem: card %d (%p) model %d -> %s (slot %u)", index + 1, obj, id,
                    spare ? "emblem" : "vanilla", (unsigned)(spare ? want : 0));
        }
    }
}

static uint8_t card_emblem_for_obj(const uint8_t* obj)
{
    if (!obj) return 0;
    for (int i = 0; i < kCards; i++) {
        if (!g_cards[i].emblem) continue;
        for (int k = 0; k < g_cards[i].discs; k++)
            if (g_cards[i].disc[k].obj == obj) return g_cards[i].emblem;
    }
    return 0;
}

// Wraps `mov edx,[eax+0xB8]; call edx` in CObjectSprite3D::Draw (0x00B41BC4).
// CObjectSprite3D::Draw sets res+4 = obj via 0x00ABC910 right before calling vfunc +0xB8.
// For cards wearing emblem slot >= 2, temporarily swap the slot's UV rect into res+0x30
// for the duration of the draw call and restore slot 1 (g_emblem_uv) immediately on return
// so owns_spare() and single-emblem cards stay invariant.
static void __fastcall sprite3d_draw(uint8_t* res, void*, void* mat, float w, float h, void* color)
{
    Sprite3DDrawFn orig = (Sprite3DDrawFn)(*(void***)res)[0xB8 / 4];
    if (g_card_emblem && g_spare_res && res == g_spare_res) {
        uint8_t emb = card_emblem_for_obj(*(const uint8_t* const*)(res + 4));
        if (emb >= 2 && emb <= kMaxEmblems) {
            memcpy(res + 0x30, g_slot_uv[emb - 1], kUvBytes);
            orig(res, nullptr, mat, w, h, color);
            memcpy(res + 0x30, g_emblem_uv, kUvBytes);
            return;
        }
    }
    orig(res, nullptr, mat, w, h, color);
}

static bool is_popup_logo_obj(const uint8_t* obj)
{
    if (!obj) return false;
    for (int i = 0; i < g_popup_logos; i++)
        if (g_popup_logo[i] == obj) return true;
    return false;
}

// Wraps `mov edx,[eax+0xF4]; call edx` in CObjectMesh2D::Draw (0x00B35840).
// When drawing afterBuyPopUp's "garage_logo" mesh for a ported car (issue #920),
// draw the car's emblem slot from g_spare_res via MmDk::CResSprite::vfunc_B4 in
// garage_logo's exact 2D transform and bounds instead of the vanilla SF 3D mesh.
static void __fastcall mesh2d_draw(uint8_t* mesh_res, void*, const void* mat, void* ctx, void* color, uint32_t flag)
{
    if (g_card_emblem && g_spare_res && g_popup_emblem >= 1 && g_popup_emblem <= kMaxEmblems && g_popup_logos && mat &&
        is_popup_logo_obj(*(const uint8_t* const*)(mesh_res + 4))) {
        Matrix2D m = *(const Matrix2D*)mat;
        m.px += kPopupLogoLeft * m.sx * m.xx + kPopupLogoTop * m.sy * m.yx;
        m.py += kPopupLogoLeft * m.sx * m.xy + kPopupLogoTop * m.sy * m.yy;
        memcpy(g_spare_res + 0x30, g_slot_uv[g_popup_emblem - 1], kUvBytes);
        g_draw2d(g_spare_res, nullptr, &m, kPopupLogoW, kPopupLogoH, ctx, color);
        memcpy(g_spare_res + 0x30, g_emblem_uv, kUvBytes);
        return;
    }
    Mesh2DDrawFn orig = (Mesh2DDrawFn)(*(void***)mesh_res)[0xF4 / 4];
    orig(mesh_res, nullptr, mat, ctx, color, flag);
}

static void popup_emblem_update(uint8_t* screen, uint8_t* menu, bool is_vehicle)
{
    g_popup_logo[0] = g_popup_logo[1] = nullptr;
    g_popup_logos = 0;
    g_popup_emblem = 0;
    if (!g_card_emblem || !is_vehicle || !screen || !menu) return;
    if (!g_spare_res || !owns_spare(menu)) return;
    void* controller = *(void**)(screen + 4);
    if (!controller) return;
    uint8_t* veh = (uint8_t*)((FindScreenFn)kFindScreen)(controller, nullptr, "CategorySelect_Vehicles");
    if (!veh || !patch_readable(veh + 0x26C, 4)) return;
    int* idx_ptr = *(int**)(veh + 0x26C);
    if (!idx_ptr || !patch_readable(idx_ptr, 4)) return;
    int card = *idx_ptr;
    uint8_t emb = (card >= 0 && card < kCards) ? g_cards[card].emblem : 0;
    if (!emb) {
        if (g_emblem_debug) dsf_log("hud: emblem: popup card %d -> vanilla SF", card + 1);
        return;
    }
    static const char* const kPopupPages[2] = {"afterBuyPopUp", "afterBuyPopUp_noSelection"};
    for (int i = 0; i < 2; i++) {
        void* page = ((FindPageFn)kFindPage)(menu, nullptr, kPopupPages[i]);
        if (!page) continue;
        uint8_t* obj = (uint8_t*)((FindObjectFn)kFindObject)(page, nullptr, "garage_logo", -1);
        if (!obj) obj = (uint8_t*)((FindObjectFn)kFindObject)(page, nullptr, "Msh.garage_logo", -1);
        if (obj && vtable_of(obj) == kVtMesh2D && !is_popup_logo_obj(obj)) g_popup_logo[g_popup_logos++] = obj;
    }
    if (!g_popup_logos) {
        if (g_emblem_debug || g_emblem_logs < 40) {
            g_emblem_logs++;
            dsf_log("hud: emblem: popup garage_logo not found on afterBuyPopUp; staying vanilla");
        }
        return;
    }
    g_popup_emblem = emb;
    if (g_emblem_debug || g_emblem_logs < 40) {
        g_emblem_logs++;
        dsf_log("hud: emblem: popup card %d -> slot %u (%d logo obj, first %p)", card + 1, (unsigned)emb, g_popup_logos,
                g_popup_logo[0]);
    }
}

static void* popup_menu_hook(uint8_t* screen, bool is_vehicle)
{
    uint8_t* menu = (uint8_t*)((GetMenuFn)kGetMenu)(screen, nullptr);
    __try {
        popup_emblem_update(screen, menu, is_vehicle);
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        g_popup_logos = 0;
        g_popup_emblem = 0;
        dsf_log("hud: emblem: fault updating popup emblem; popup stays vanilla");
    }
    return menu;
}

static void* __fastcall popup_menu_buy(uint8_t* screen, void*)
{
    int cat = screen && patch_readable(screen + 0x28, 4) ? *(int*)(screen + 0x28) : 0;
    return popup_menu_hook(screen, cat == 2 || cat == 3);
}

static void* __fastcall popup_menu_owned(uint8_t* screen, void*)
{
    return popup_menu_hook(screen, *(int*)kPopupCategory == 2);
}

static void* __fastcall popup_menu_garage(uint8_t* screen, void*)
{
    return popup_menu_hook(screen, false);
}

// A fault in the game calls above must not take the garage down: log it once and stop.
static void __cdecl card_emblem(uint8_t* screen, int id, int index, int cars)
{
    if (!g_card_emblem) return;
    __try {
        card_emblem_body(screen, id, index, cars);
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        g_card_emblem = false;
        dsf_log("hud: emblem: fault at step %d (card %d, model %d); card emblems off for this session",
                g_step, index + 1, id);
    }
}

// Replaces `mov edx,[ecx+0xF8]; mov [edx],edi` (+ 3 NOPs); flags are live (je follows).
static __declspec(naked) void card_stub()
{
    __asm {
        pushfd
        pushad
        push dword ptr [esp + 0x50] // cars in the group: [esp+0x28] at the site (+ ret 4 + pushfd 4 + pushad 32)
        push ebp                    // card index
        push dword ptr [esp + 0x48] // model id: [esp+0x18] at the site (+ 40 + two pushes)
        push esi                    // vehicles screen
        call card_emblem
        add esp, 16
        popad
        popfd
        mov edx, [ecx + 0xF8]
        mov [edx], edi
        ret
    }
}

// The challenge browser shows its cards with the same card objects (run
// host-20261023-094324: challenge cards wore the Forza logo left by the last
// car list): every disc goes back to its own resource and the spare is freed.
static void restore_all_cards(const char* why)
{
    int restored = 0;
    for (Card& c : g_cards) {
        for (int k = 0; k < c.discs; k++) {
            uint8_t* obj = c.disc[k].obj;
            void* orig = c.disc[k].orig;
            if (!patch_readable(obj, 0x108) || vtable_of(obj) != kVtSprite3D || *(void**)(obj + 0x104) != g_spare)
                continue;
            if (!readable_sprite(orig)) continue;
            ((SetResourceFn)kSetResource)(obj, nullptr, 0, orig, *(uint8_t*)(obj + 0x34));
            restored++;
        }
    }
    static int logs = 0;
    if (restored && logs++ < 8) {
        dsf_log("hud: emblem: %s: %d card discs back to the SF resource", why, restored);
    }
}

// Called (ecx = resource) instead of FUN_00ADA7F0 where a screen is about to set a
// Header_Sprite_NN picture: the spare gets its own UVs back first; in the
// challenge browser the card discs go back to vanilla too.
static void slot_check(uint8_t* res, uint8_t* screen, bool challenges)
{
    if (!g_card_emblem || !g_spare || (!challenges && res != g_spare_res)) return;
    __try {
        const char* user = challenges ? "challenge browser" : "a picture slot user";
        card_menu(screen, user);
        spare_release(user);
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        g_card_emblem = false;
        dsf_log("hud: emblem: fault while restoring for a picture slot user; card emblems off for this session");
    }
}

static uint8_t* __fastcall slot_cars(uint8_t* res, uint8_t* screen)
{
    slot_check(res, screen, false);
    return ((SpriteTextureFn)kSpriteTexture)(res, nullptr);
}

static uint8_t* __fastcall slot_challenges(uint8_t* res, uint8_t* screen)
{
    slot_check(res, screen, true);
    return ((SpriteTextureFn)kSpriteTexture)(res, nullptr);
}

// ecx already holds the resource. Pass the live screen in edx: both fills
// keep it in esi, the two picture updates use ebx and ebp respectively.
static __declspec(naked) void challenge_fill()
{
    __asm {
        mov edx, esi
        jmp slot_challenges
    }
}

static __declspec(naked) void challenge_update()
{
    __asm {
        mov edx, ebx
        jmp slot_challenges
    }
}

static __declspec(naked) void car_fill()
{
    __asm {
        mov edx, esi
        jmp slot_cars
    }
}

static __declspec(naked) void car_update()
{
    __asm {
        mov edx, ebp
        jmp slot_cars
    }
}

static void card_emblem_init()
{
    if (!cfg_bool("hud", "card_emblem", true)) {
        dsf_log("hud: card_emblem=0; garage card emblem stays vanilla");
        return;
    }
    g_emblem_debug = cfg_bool("hud", "emblem_debug", false);
    // Every picture-slot site first: without them the spare's UVs could leak into another screen.
    const int nslots = (int)(sizeof kSlotSites / sizeof kSlotSites[0]);
    void* targets[nslots] = {(void*)challenge_fill, (void*)challenge_update, (void*)car_fill, (void*)car_update};
    const uint32_t popup_sites[3] = {kPopupBuyMenuSite, kPopupOwnedMenuSite, kPopupGarageMenuSite};
    void* popup_targets[3] = {(void*)popup_menu_buy, (void*)popup_menu_owned, (void*)popup_menu_garage};
    Hook hooks[nslots + 6] = {};
    for (int i = 0; i < nslots; i++) {  // the first two are the challenge browser's
        uint32_t va = kSlotSites[i];
        hooks[i].va = va;
        hooks[i].target = targets[i];
        hooks[i].len = 5;
        hooks[i].call = true;
        call_bytes(hooks[i].old, va, kSpriteTexture);
    }
    hooks[nslots].va = kSprite3DDrawSite;
    hooks[nslots].target = (void*)sprite3d_draw;
    hooks[nslots].len = sizeof kSprite3DDrawBytes;
    hooks[nslots].call = true;
    memcpy(hooks[nslots].old, kSprite3DDrawBytes, sizeof kSprite3DDrawBytes);
    hooks[nslots + 1].va = kCardSite;
    hooks[nslots + 1].target = (void*)card_stub;
    hooks[nslots + 1].len = sizeof kCardSiteBytes;
    hooks[nslots + 1].call = true;
    memcpy(hooks[nslots + 1].old, kCardSiteBytes, sizeof kCardSiteBytes);
    hooks[nslots + 2].va = kMesh2DDrawSite;
    hooks[nslots + 2].target = (void*)mesh2d_draw;
    hooks[nslots + 2].len = sizeof kMesh2DDrawBytes;
    hooks[nslots + 2].call = true;
    memcpy(hooks[nslots + 2].old, kMesh2DDrawBytes, sizeof kMesh2DDrawBytes);
    for (int i = 0; i < 3; i++) {
        hooks[nslots + 3 + i].va = popup_sites[i];
        hooks[nslots + 3 + i].target = popup_targets[i];
        hooks[nslots + 3 + i].len = 5;
        hooks[nslots + 3 + i].call = true;
        call_bytes(hooks[nslots + 3 + i].old, popup_sites[i], kGetMenu);
    }
    if (!hooks_match("hud: card emblem", hooks, nslots + 6) || !apply_hooks("hud: card emblem", hooks, nslots + 6)) {
        dsf_log("hud: garage card emblem stays vanilla");
        return;
    }
    g_card_emblem = true;
    dsf_log("hud: card emblem hook at %08X, sprite3d draw at %08X, mesh2d draw at %08X, popup sites at %08X %08X %08X, "
            "picture-slot checks at %08X %08X %08X %08X (GarageEmblem = 1..%d -> %s with atlas texture %08X%08X)",
            kCardSite, kSprite3DDrawSite, kMesh2DDrawSite, popup_sites[0], popup_sites[1], popup_sites[2], kSlotSites[0],
            kSlotSites[1], kSlotSites[2], kSlotSites[3], kMaxEmblems, kSpareName, kLogoHi, kLogoLo);
}

void mod_hud_init()
{
    if (!bytes_equal(kInfoCtorCall, kInfoCtorCallBytes, sizeof kInfoCtorCallBytes)) {
        dsf_log("hud: call to the vehicle info ctor at %08X differs; no HUD patches", kInfoCtorCall);
        return;
    }
    // Without the length check a slot text draws nothing: then keep every site vanilla.
    if (!textlen_init()) {
        dsf_log("hud: a text length check differs; no HUD patches (badges stay one-byte)");
        return;
    }
    int sites = 0;
    for (const Site& s : kSites) {
        if (patch_site(s)) {
            sites++;
            dsf_log("hud: patched %s at %08X", s.what, s.va);
        } else {
            dsf_log("hud: skipped %s at %08X (vanilla narrow text stays)", s.what, s.va);
        }
    }
    if (!sites) {
        dsf_log("hud: no SetText site patched; leaving the ctor alone");
        return;
    }
    if (!patch_call(kInfoCtorCall, (void*)ctor_stub, kInfoCtorCallBytes)) {
        dsf_log("hud: ctor hook failed after %d sites; badges stay one-byte", sites);
        return;
    }
    g_hud_active = true;
    dsf_log("hud: ctor hook at %08X; %d of %d text sites; ManufacturerGlyph/ModelGlyph active",
            kInfoCtorCall, sites, (int)(sizeof kSites / sizeof kSites[0]));
    card_emblem_init();
}

#ifdef DSF_OFFLINE_TEST
// A one-entry registry. Its +0x14 method returns Header_Sprite_20.
static void* __fastcall test_find_spare(void* reg, void*, const char*, int, int)
{
    return ((void**)reg)[1];
}

// Captures the UVs observed inside res+0x30 during a synthetic sprite3d_draw call.
static float g_test_drawn_uv[8];
static void __fastcall test_capture_draw(void* res, void*, void*, float, float, void*)
{
    memcpy(g_test_drawn_uv, (uint8_t*)res + 0x30, kUvBytes);
}

static int g_test_mesh_calls = 0;
static void __fastcall test_mesh_orig(void*, void*, const void*, void*, void*, uint32_t) { g_test_mesh_calls++; }

static int g_test_draw2d_calls = 0;
static Matrix2D g_test_draw2d_mat = {};
static float g_test_draw2d_w = 0, g_test_draw2d_h = 0;
static void __fastcall test_capture_draw2d(void* res, void*, const void* mat, float w, float h, void*, void*)
{
    g_test_draw2d_calls++;
    memcpy(g_test_drawn_uv, (uint8_t*)res + 0x30, kUvBytes);
    g_test_draw2d_mat = *(const Matrix2D*)mat;
    g_test_draw2d_w = w;
    g_test_draw2d_h = h;
}

// Exercise the actual patched calls with only the screen register valid.
// FUN_00ADA7F0 returns null for this synthetic sprite (no image at +0x2C).
static __declspec(naked) void __cdecl test_picture_call(void* target, void* res, void* fill, void* challenge, void* car)
{
    __asm {
        mov eax, esp
        pushad
        mov ecx, [eax + 8]
        mov esi, [eax + 12]
        mov ebx, [eax + 16]
        mov ebp, [eax + 20]
        call dword ptr [eax + 4]
        popad
        ret
    }
}

int mod_hud_cards_selftest()
{
    void* vt[6] = {};
    vt[0x14 / 4] = (void*)test_find_spare;
    uint8_t res[0x30 + kUvBytes] = {}, entry[0x20] = {}, menu[0x284] = {}, other[0x284] = {};
    *(uint32_t*)res = kVtGameSprite;
    *(void**)(entry + 0x1C) = res;
    void* reg[] = {vt, entry};
    *(void**)(menu + 0x280) = reg;
    *(void**)(other + 0x280) = reg;
    void* controller[] = {nullptr, nullptr, menu};
    void* screen[] = {nullptr, controller};
    uint8_t* gone = (uint8_t*)VirtualAlloc(nullptr, 0x108, MEM_RESERVE, PAGE_NOACCESS);
    if (!gone) return 1;
    int fails = 0;
    int fill = g_fill, logs = g_emblem_logs;
    auto dress = [&]() {
        controller[2] = menu;
        g_card_menu = menu;
        g_spare = entry;
        g_spare_res = res;
        g_spare_fill = g_fill;
        memset(g_spare_uv, 1, kUvBytes);
        memset(g_emblem_uv, 2, kUvBytes);
        memcpy(res + 0x30, g_emblem_uv, kUvBytes);
        // A short list won't refill card 19. Its page has gone.
        g_cards[18] = {{{gone, gone}}, 1, 1};
    };
    auto cleared = [&]() {
        return g_card_emblem && !g_card_menu && !g_spare && !g_spare_res && g_spare_fill == -1 &&
               !g_cards[18].discs && !g_cards[18].emblem;
    };
    for (int first = 0; first < 3; first++) {
        for (int reuse = 0; reuse < 2; reuse++) {
            dress();
            if (reuse) {
                // Every address reused. Only the last UV byte distinguishes the new picture.
                res[sizeof res - 1] = 3;
            } else {
                controller[2] = other;
            }
            uint8_t before[kUvBytes];
            memcpy(before, res + 0x30, kUvBytes);
            if (first == 0) slot_check(res, (uint8_t*)screen, true);   // challenge first
            if (first == 1) slot_check(res, (uint8_t*)screen, false);  // picture before itemState
            if (first == 2) card_emblem((uint8_t*)screen, 0, 0, 1);   // short vanilla list
            fails += !cleared() || memcmp(before, res + 0x30, kUvBytes) != 0;
        }
    }
    // Old spare decommitted as well as the disc. A fault would disable the hook.
    dress();
    g_spare_res = gone;
    controller[2] = other;
    slot_check(res, (uint8_t*)screen, true);
    fails += !cleared();
    // Same world. Car pictures 1..19 leave the binding alone. Challenges
    // take it back on any picture, the car list only on the spare itself.
    for (uint32_t va : kSlotSites) {
        dress();
        slot_check(other, (uint8_t*)screen, false);
        fails += g_spare != entry;
        void* target = (void*)(va + 5 + *(int32_t*)(va + 1));
        test_picture_call(target, va == 0x0070D72A || va == 0x0070D3BF ? other : res,
                          va == 0x0070D72A || va == 0x00711537 ? screen : nullptr,
                          va == 0x0070D3BF ? screen : nullptr, va == 0x00711354 ? screen : nullptr);
        fails += !cleared() || memcmp(res + 0x30, g_spare_uv, kUvBytes) != 0;
    }
    // Multi-emblem side-by-side draw: GarageEmblem = 0 (SF), 1 (FM4 slot 0), 2 (FH1 slot 1)
    // in the same maker row simultaneously; res+0x30 restores to g_emblem_uv after each draw.
    {
        void* sprite_vt[0xC0 / 4] = {};
        sprite_vt[0xB8 / 4] = (void*)test_capture_draw;
        uint8_t sres[0x30 + kUvBytes] = {}, sf_res[0x30 + kUvBytes] = {};
        uint8_t obj0[0x10] = {}, obj1[0x10] = {}, obj2[0x10] = {};
        *(void**)sres = sprite_vt;
        *(void**)sf_res = sprite_vt;
        const float sf_uv[8] = {0.47265625f, 0.0078125f, 0.673828125f, 0.0078125f,
                                0.47265625f, 0.29296875f, 0.673828125f, 0.29296875f};
        memcpy(g_emblem_uv, sf_uv, kUvBytes);
        build_slot_uvs();
        memcpy(sres + 0x30, g_emblem_uv, kUvBytes);
        memcpy(sf_res + 0x30, sf_uv, kUvBytes);
        forget_cards();
        g_spare_res = sres;
        g_cards[0] = {{{}}, 0, 0};              // card 1: vanilla SF (not swapped)
        g_cards[1] = {{{obj1, entry}}, 1, 1};   // card 2: slot 1 (FM4)
        g_cards[2] = {{{obj2, entry}}, 1, 2};   // card 3: slot 2 (FH1)

        // Card 1 (vanilla SF resource): untouched SF UVs.
        *(void**)(sf_res + 4) = obj0;
        memset(g_test_drawn_uv, 0, sizeof g_test_drawn_uv);
        sprite3d_draw(sf_res, nullptr, nullptr, 1.0f, 1.0f, nullptr);
        fails += memcmp(g_test_drawn_uv, sf_uv, kUvBytes) != 0;

        // Card 2 (emblem slot 1): draws exact SF UVs from g_spare_res.
        *(void**)(sres + 4) = obj1;
        memset(g_test_drawn_uv, 0, sizeof g_test_drawn_uv);
        sprite3d_draw(sres, nullptr, nullptr, 1.0f, 1.0f, nullptr);
        fails += memcmp(g_test_drawn_uv, sf_uv, kUvBytes) != 0;
        fails += memcmp(sres + 0x30, g_emblem_uv, kUvBytes) != 0;

        // Card 3 (emblem slot 2): draws shifted UVs (+112/512, 0), then restores g_emblem_uv.
        *(void**)(sres + 4) = obj2;
        memset(g_test_drawn_uv, 0, sizeof g_test_drawn_uv);
        sprite3d_draw(sres, nullptr, nullptr, 1.0f, 1.0f, nullptr);
        const float du1 = 112.0f / 512.0f;
        for (int v = 0; v < 4; v++) {
            fails += g_test_drawn_uv[v * 2 + 0] != sf_uv[v * 2 + 0] + du1;
            fails += g_test_drawn_uv[v * 2 + 1] != sf_uv[v * 2 + 1];
        }
        fails += memcmp(sres + 0x30, g_emblem_uv, kUvBytes) != 0;

        // Confirmation screen popup logo (#920): mesh2d_draw replaces garage_logo with
        // the selected car's emblem slot (1 or 2), leaves other meshes and vanilla cars alone.
        void* mesh_vt[0x100 / 4] = {};
        mesh_vt[0xF4 / 4] = (void*)test_mesh_orig;
        uint8_t mres[0x20] = {}, logo_obj[0x10] = {}, other_mesh[0x10] = {};
        *(void**)mres = mesh_vt;
        Matrix2D mat = {0, 1.0f, 0.0f, 0.5f, 0.0f, 1.0f, 0.5f, 800.0f, 350.0f};
        Sprite2DDrawFn saved_draw2d = g_draw2d;
        g_draw2d = test_capture_draw2d;
        g_popup_logo[0] = logo_obj;
        g_popup_logos = 1;

        // Slot 2 (FM4/FH1 second emblem): draws 2D quad with shifted UVs and shifted origin, skips vanilla mesh.
        g_popup_emblem = 2;
        g_test_mesh_calls = g_test_draw2d_calls = 0;
        memset(g_test_drawn_uv, 0, sizeof g_test_drawn_uv);
        *(void**)(mres + 4) = logo_obj;
        mesh2d_draw(mres, nullptr, &mat, nullptr, nullptr, 0);
        fails += g_test_mesh_calls != 0 || g_test_draw2d_calls != 1;
        fails += g_test_draw2d_w != kPopupLogoW || g_test_draw2d_h != kPopupLogoH;
        fails += g_test_draw2d_mat.px != 800.0f + kPopupLogoLeft * 0.5f;
        fails += g_test_draw2d_mat.py != 350.0f + kPopupLogoTop * 0.5f;
        for (int v = 0; v < 4; v++) {
            fails += g_test_drawn_uv[v * 2 + 0] != sf_uv[v * 2 + 0] + du1;
            fails += g_test_drawn_uv[v * 2 + 1] != sf_uv[v * 2 + 1];
        }
        fails += memcmp(sres + 0x30, g_emblem_uv, kUvBytes) != 0;

        // Unrelated mesh object: calls original vanilla mesh draw even while popup emblem is active.
        *(void**)(mres + 4) = other_mesh;
        mesh2d_draw(mres, nullptr, &mat, nullptr, nullptr, 0);
        fails += g_test_mesh_calls != 1 || g_test_draw2d_calls != 1;

        // Vanilla car / ability / challenge (g_popup_emblem == 0): garage_logo calls vanilla mesh draw.
        g_popup_emblem = 0;
        *(void**)(mres + 4) = logo_obj;
        mesh2d_draw(mres, nullptr, &mat, nullptr, nullptr, 0);
        fails += g_test_mesh_calls != 2 || g_test_draw2d_calls != 1;

        g_draw2d = saved_draw2d;
    }
    forget_cards();
    g_fill = fill;
    g_emblem_logs = logs;
    VirtualFree(gone, 0, MEM_RELEASE);
    printf("hud cards selftest: %d failures\n", fails);
    return fails;
}
#endif
