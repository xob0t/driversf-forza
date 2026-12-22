// Virtual media\Fonts.fchunk injection for .dsfcar car packages.
//
// Reads dsfcars\cars\glyphs.txt ("glyph <code> <badge|plate> <rel_png_path>",
// optional "emblem <rel_dds_path>" for slot 1, and optional
// "emblem_slot <1..12> <rel_dds_path>" for additional emblem slots), decodes
// the RGBA PNGs, shelf-packs them onto extra 1024x500 DXT5 pages, packs all
// distinct card emblems (compact 412x292 tiles or legacy 512x256 canvases) into
// one 2048x1024 12-mip FORZA_LOGO_UID DXT5 atlas, and injects the extra TEXC
// pages, emblem TEXC, updated MDID, and extended FNTD into vehicles_font
// (PCKG[2]) at runtime without writing a copied Fonts.fchunk to disk.
#pragma once

#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <stdint.h>

struct FontVirtualPlan {
    bool active;
    uint32_t pckg_idx;         // root index of vehicles_font PCKG
    uint32_t mdxn_idx;         // child index of MDXN inside PCKG
    uint32_t nonr_idx;         // child index of NONR inside PCKG
    uint32_t mdxn_orig_size;
    uint32_t mdxn_new_size;
    uint32_t drsp0_orig_size;
    uint32_t drsp0_new_size;
    uint8_t mdxn_name[64];
    uint8_t mdxn_name_len;
    uint8_t drsp0_name[64];
    uint8_t drsp0_name_len;
    uint32_t added_pages;
    bool added_emblem;
    uint32_t added_emblems;
};

// Loads glyph/emblem list from `list_path` (paths relative to `base`, game folder with trailing '\').
// Returns total number of items kept (glyphs + emblem).
uint32_t font_virtual_load_list(const char* base, const char* list_path);

// Loads using [archive] glyphs_list (default dsfcars\cars\glyphs.txt).
uint32_t font_virtual_load_config();

bool font_virtual_has_work();

void font_virtual_drop_all();

// Inspects Fonts.fchunk at `fonts_path`, decodes listed PNGs, encodes DXT5 pages,
// and builds the extended FNTD + DRSP/MDXN sizes.
bool font_virtual_prepare(const char* fonts_path, FontVirtualPlan* out_plan);

// Streams patched DRSP[0] (vanilla page 0 + extra DXT5 glyph pages + optional emblem + MDID)
// plus trailing entry name into `dst` (capacity `dst_cap`).
bool font_virtual_build_drsp0(const char* fonts_path, uint8_t* dst, uint32_t dst_cap);

// Streams patched MDXN (wrapping patched DRSP[0]) plus trailing entry name into `dst`.
bool font_virtual_build_mdxn(const char* fonts_path, uint8_t* dst, uint32_t dst_cap);

// Extended FNTD payload owned by font_virtual (valid for the lifetime of vehicles_font).
uint8_t* font_virtual_fntd(uint32_t* out_size);

// Releases temporary DXT5 page/emblem staging buffers once Fonts.fchunk closes (keeps FNTD).
void font_virtual_release_textures();

#ifdef DSF_OFFLINE_TEST
int font_virtual_selftest(const char* dir);
#endif
