// Runtime injection of the 5 custom lamp-optics GPCH shaders into dngvehicles.sp's
// SSIC/MDXN DRSP[0] + DRSP[4]/MDID, so .dsfcar car packages work on unmodified
// vanilla Install\dngvehicles.sp with zero disk writes (#716).
#pragma once

#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <stdint.h>

struct SsicOpticsPlan {
    uint32_t drsp0_off;       // file offset of SSIC/MDXN/DRSP[0]
    uint32_t drsp0_orig_size;
    uint32_t drsp0_new_size;
    uint8_t drsp0_name[64];
    uint8_t drsp0_name_len;

    uint32_t drsp4_off;       // file offset of SSIC/MDXN/DRSP[4]
    uint32_t drsp4_orig_size;
    uint32_t drsp4_new_size;
    uint8_t drsp4_name[64];
    uint8_t drsp4_name_len;

    uint32_t need_gpch_mask;
    uint32_t need_mdid_mask;
    uint32_t added_gpch;
    uint32_t added_mdid;
};

// Inspects the SSIC CHNK at [ssic_off, ssic_off + ssic_size) in `file`.
// Returns true and fills `plan` if one or more custom GPCH entries/UIDs are missing;
// returns false if all 5 are already present or if SSIC has an unexpected layout.
bool ssic_optics_plan_file(HANDLE file, uint32_t ssic_off, uint32_t ssic_size, SsicOpticsPlan* plan);

// Streams DRSP[0] from `file` into `dst` (capacity `dst_cap`), appending the missing
// GPCH chunks from lamp_shaders_data.h and trailing entry name.
bool ssic_optics_build_drsp0_file(HANDLE file, const SsicOpticsPlan& plan, uint8_t* dst, uint32_t dst_cap);

// Streams DRSP[4] from `file` into `dst` (capacity `dst_cap`), extending MDID with
// the missing 8-byte GPCH UIDs and writing trailing entry name.
bool ssic_optics_build_drsp4_file(HANDLE file, const SsicOpticsPlan& plan, uint8_t* dst, uint32_t dst_cap);

#ifdef DSF_OFFLINE_TEST
int ssic_optics_selftest();
#endif
