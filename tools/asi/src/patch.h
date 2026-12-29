// dsfcars.asi core: exe check, logging, config, memory patching.
//
// Every module includes this header and nothing else from the core.
// Addresses are Driver.exe 1.04 VAs (image base 0x00400000, no ASLR).
// All functions are safe to call from a module's init (which runs inside
// DllMain, so: no LoadLibrary, no waiting on threads).
#pragma once

#include <stddef.h>
#include <stdint.h>

// ---- exe identity -------------------------------------------------------
// True when the running exe is Driver.exe 1.04 (checked once, before any
// module init). main.cpp skips every module when it is false, so modules
// don't need to call it; it's here for code that runs later (hooks).
bool dsf_exe_ok();

// ---- logging -------------------------------------------------------------
// Appends one line to <game>\plugins\dsfcars.log (truncated on start).
// printf-style; a trailing newline is added. Thread-safe.
void dsf_log(const char* fmt, ...);

// ---- config: <game>\plugins\dsfcars.ini ---------------------------------
// (The ini and the log are named after the plugin file: a copy loaded as
// plugins\dsfhostrun.asi reads dsfhostrun.ini and writes dsfhostrun.log.)
// [<module>] enabled=0 switches a whole module off (main.cpp checks it).
// Modules read their own per-patch switches with these.
int cfg_int(const char* section, const char* key, int def);
bool cfg_bool(const char* section, const char* key, bool def);
// Copies a string value (or def) into out; returns out.
const char* cfg_str(const char* section, const char* key, const char* def, char* out, size_t out_size);
// Full path of the ini / of the folder holding the asi (no trailing slash).
const char* dsf_ini_path();
const char* dsf_plugin_dir();

// ---- patching ------------------------------------------------------------
// Writes n bytes at va. When expect is given, the current n bytes must equal
// it, else nothing is written and false is returned (logged). Handles page
// protection and flushes the instruction cache.
bool patch_bytes(uint32_t va, const void* bytes, size_t n, const void* expect = nullptr);

// E9 rel32 jump at va to target, padded with NOPs up to len (len >= 5).
// expect (len bytes) as in patch_bytes.
bool patch_jmp(uint32_t va, void* target, size_t len = 5, const void* expect = nullptr);

// E8 rel32 call at va to target (5 bytes). expect (5 bytes) as in patch_bytes.
bool patch_call(uint32_t va, void* target, const void* expect = nullptr);

// True when the n bytes at va equal bytes.
bool bytes_equal(uint32_t va, const void* bytes, size_t n);
// bytes_equal that logs the current and the expected bytes when they differ.
bool check_bytes(uint32_t va, const void* bytes, size_t n);

// True when all n bytes at p lie in committed, readable pages (safe against
// decommitted memory and address wrap-around; no SEH fault).
bool patch_readable(const void* p, size_t n);

// Formats Driver.exe .text return addresses found on the stack above `from`
// (space-separated hex VAs, up to 8) into `out`.
void patch_stack_callers(const void* from, char* out, size_t out_size);

// Logs stack words from `esp` pointing into Driver.exe's .text or the plugin
// image (`self_base`), with stack offsets (used by crash_log).
void patch_log_stack(uint32_t esp, uint32_t self_base);

// ---- batch patch helpers (preflight check + atomic apply/rollback) --------
struct Edit {
    uint32_t va;
    uint8_t n;
    uint8_t old[16];
    uint8_t neu[16];
};

// Builds an Edit replacing a u32 immediate/displacement after `plen` prefix bytes.
Edit edit_u32(uint32_t va, const uint8_t* prefix, uint8_t plen, uint32_t old_value, uint32_t new_value);

// Checks all `n` edits against current memory before writing any (logs on mismatch).
bool edits_match(const char* what, const Edit* edits, int n);
// Restores the original bytes of the first `n` edits.
void undo_edits(const Edit* edits, int n);
// Applies all `n` edits; rolls back already-written edits on any failure.
bool apply_edits(const char* what, const Edit* edits, int n);

struct Hook {
    uint32_t va;
    void* target;
    uint8_t len;
    uint8_t old[40];
    bool call;
};

// Checks all `n` hooks' original bytes before writing any (logs on mismatch).
bool hooks_match(const char* what, const Hook* hooks, int n);
// Restores the original bytes of the first `n` hooks.
void undo_hooks(const Hook* hooks, int n);
// Applies all `n` hooks (E8 call or E9 jmp, NOP-padded to len); rolls back on failure.
bool apply_hooks(const char* what, const Hook* hooks, int n);

// Writes the 5-byte `call rel32` encoding from `va` to `target` into `out`.
void call_bytes(uint8_t* out, uint32_t va, uint32_t target);

// Executable, zeroed memory that lives for the whole process (never freed).
void* alloc_exec(size_t n);

// Shown in the log header; bump when patches change.
#define DSF_VERSION "0.2"

// What this plugin can do for car packages, as the car manager reads it from the DLL file
// without running the game (src/dsfforza/build/car_manager.py, plugin_capabilities): the
// marker, then space-separated names, NUL-terminated (main.cpp keeps it in .rdata). A .dsfcar
// manifest's "requires" names them (dsfcar.CAPABILITIES).
//   archive.roster_2k  installed package IDs through 2200 (4096 LOD stride in memory),
//                     expanded garage, flags and GUI picture maps; research/roster-2k.md
//   archive.packages  [archive] packages: cars from their own files beside dngvehicles.sp
//   archive.ids       the listed model ID is written into a package's data as it is read
//                     (mod_archive.cpp, pkg_set_ids), so car.sp is installed as it is
//   archive.redirect_chain  the redirect at 0x0085AC1E passes the names it doesn't list on
//                     through Driver.exe's CreateFileA import, where DSF Enhanced's [Files]
//                     Redirect hooks (worldlod reads it to know its map reaches the game)
//   lua.packages      ProfileSettings.GetVehicleUnlocked(8000000 + 2) and (8000000 + 0x4000 + id)
//                     tell register.lua whether the car packages, and each car's, are loaded
//                     (mod_garage.cpp magic_query); register.lua registers no package car
//                     without that answer (#511)
//   archive.slots     [archive] vehicle_slots: more kind-0 spool slots (vehicle models held at once)
//                     than the vanilla 35, so traffic sets can take more models (mod_archive.cpp)
//   lua.bootstrap     [lua] bootstrap: built-in Lua bootstrapper hooking OpenScriptLoader
//                     (0x005E7E04) to run Common\UserLuaScripts\bootstrap.lua and log print()
//                     to Driver.log without DriverNGHook.asi or VC++ x86 redistributable
//   archive.gui_pictures  [archive] pictures_list: virtual Install\gui.sp SPOI injection from
//                     per-car picture.dds files (gui_virtual.cpp), removing dsfcars\generated\gui.sp
//   locale.strings    [locale] strings_list: runtime ID:n lookup hook at 0x008352B0/00835320/008353A0
//                     (mod_locale.cpp), removing copied Locale\<lang>\global.fchunk files
//   hud.fonts         [archive] glyphs_list: virtual media\Fonts.fchunk extra glyph pages and card
//                     emblem injection (font_virtual.cpp), removing dsfcars\generated\Fonts.fchunk
//   hud.multi_emblem  [hud] card_emblem + font_virtual multi-slot emblem atlas: up to 12 distinct
//                     garage card emblems (GarageEmblem = 1..12) displayed simultaneously in one row
//   hud.hires_emblem  high-res 2048x1024 12-mip FORZA_LOGO_UID atlas assembled at runtime from
//                     compact 412x292 (or legacy 512x256) emblem.dds tiles, with logical 512x256
//                     sprite slot sizing preserved in mod_hud.cpp (#928)
//   archive.lamp_shaders_v5  FH4 emissive lenses and metallic/dielectric backing GPCHs
//   archive.lamp_shaders_v4  runtime injection of v4 lamp-optics GPCHs into dngvehicles.sp's SSIC
//                     (ssic_optics.cpp): LensMultiply/LensReflect (0xF024A011..0xF024A013),
//                     unsplit uniform-slot LampCover (0xF024A034..0xF024A035), opaque LampBacking
//                     (0xF024A036..0xF024A037), and translucent LampGlass (0xF024A038..0xF024A039)
// archive.rear_hubs_v1: [rear_hubs] tagged UPVH 157/158 on the clean transform path
// archive.vehicle_buffer_v1: [archive] v4 vehicle roots, VEHC reads through 0x400000
//                     in shared module storage (car.sp or a staged vehicle_archive)
// archive.vehicle_buffer_v2: same v4 layout, rounded reads through 0x2000000
// archive.compressed_packages: DSFZ v1 car.sp with raw-DEFLATE VEHC payloads
// archive.compressed_packages_v2: DSFZ v2 car.sp with raw Zstd (codec 2) and Zstd + F1 unfilter (codec 3)
// archive.dash_shaders_v3: FORZA_DashboardWipe / FORZA_DashboardWipe2K (0xF024A062..63) reveal-threshold wipes
// archive.dash_shaders_v2: FORZA_Dashboard2K with 2048-square control and artwork addressing
// archive.dash_shaders_v1: FORZA_Dashboard GPCH and live digital gauge inputs
// archive.wheel_shaders_v1: FORZA_WheelRim / FORZA_WheelBlur GPCHs (0xF024A070..0xF024A073)
// archive.cockpit_emboss_v1: FORZA_CockpitEmboss_LOD1 (0xF024A081) kind-1 tangent-space normal-mapped emboss
// archive.multi_base_v1: palette-selected Decal, DecalDepth and Trim GPCHs (0xF024A090..0xF024A094)
#define DSF_CAPABILITIES_MARKER "DSFCARS-CAPABILITIES: "
#define DSF_CAPABILITIES "archive.packages archive.ids archive.redirect_chain lua.packages archive.slots lua.bootstrap archive.gui_pictures locale.strings hud.fonts hud.multi_emblem hud.hires_emblem archive.lamp_shaders_v4 archive.lamp_shaders_v5 archive.decal_shaders_v1 archive.rear_hubs_v1 archive.trim_shaders_v1 archive.wheel_shaders_v1 archive.cockpit_emboss_v1 archive.multi_base_v1 archive.vehicle_buffer_v1 archive.dash_shaders_v1 archive.vehicle_buffer_v2 archive.dash_shaders_v2 archive.dash_shaders_v3 archive.compressed_packages archive.compressed_packages_v2 archive.roster_2k"
extern const char dsf_capabilities[];
