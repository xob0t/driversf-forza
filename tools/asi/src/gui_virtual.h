// Virtual Install\gui.sp garage pictures for .dsfcar car packages.
//
// Reads dsfcars\cars\pictures.txt ("<picture_name> <rel_dds_path>" per line),
// injects one virtual SPOI root entry per picture into gui.sp's root reader,
// extends gui.sp's SSIC/NONR UIDL, SPOL and SSLP tables in memory, and
// synthesizes each SPOI CHNK on demand directly from the car's picture.dds
// without writing a copied Install\gui.sp to disk.
#pragma once

#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <stdint.h>

struct GuiNonrExt {
    uint8_t* uidl;
    uint32_t uidl_size;
    uint8_t* spol;
    uint32_t spol_size;
    uint8_t* sslp;
    uint32_t sslp_size;
    uint64_t* pic_uids;      // per-reader assigned UID per virtual picture (0 if omitted)
    uint32_t pic_uid_count;
    uint32_t added;
};

// Driver.exe's name hash (FUN_00baa250 / lua_scripts.crc on lower-cased name).
uint32_t gui_name_hash(const char* name);

// Loads picture entries from `list_path` (paths relative to `base`, the game folder
// with trailing backslash). Returns the number of valid pictures kept.
uint32_t gui_virtual_load_list(const char* base, const char* list_path);

// Loads using [archive] pictures_list (default dsfcars\cars\pictures.txt).
uint32_t gui_virtual_load_config();

// Releases loaded picture metadata and extended SSIC/NONR buffers.
void gui_virtual_drop_all();

uint32_t gui_virtual_count();

// Exact CHNK size of virtual picture `idx`'s SPOI payload.
uint32_t gui_virtual_spoi_size(uint32_t idx);

// Entry name written after the SPOI payload ("Spoolable Item", len 14).
const char* gui_virtual_spoi_name(uint8_t* out_len);

// Builds extended UIDL, SPOL, SSLP buffers from gui.sp's vanilla SSIC/NONR tables.
// `gui_root_base` is the root entry index where virtual SPOIs start.
// Caller owns the HeapAlloc'd buffers in `out` and releases them with gui_virtual_free_nonr
// when the gui.sp reader closes (so multiple concurrent gui.sp readers never alias).
bool gui_virtual_build_nonr(const uint8_t* vanilla_uidl, uint32_t vanilla_uidl_size, const uint8_t* vanilla_spol,
                            uint32_t vanilla_spol_size, const uint8_t* vanilla_sslp, uint32_t vanilla_sslp_size,
                            uint32_t gui_root_base, GuiNonrExt* out);

void gui_virtual_free_nonr(GuiNonrExt* ext);

// Reads picture `idx`'s DDS from disk and writes the complete SPOI CHNK + trailing
// "Spoolable Item" name into `buf` (sector-aligned capacity `buf_size`, tail zeroed).
// `ext`, when non-null, supplies that gui.sp reader's own assigned picture UIDs.
bool gui_virtual_read_spoi_for(const GuiNonrExt* ext, uint32_t idx, uint8_t* buf, uint32_t buf_size);
bool gui_virtual_read_spoi(uint32_t idx, uint8_t* buf, uint32_t buf_size);

#ifdef DSF_OFFLINE_TEST
int gui_virtual_selftest(const char* dir);
#endif
