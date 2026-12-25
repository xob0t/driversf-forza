// Runtime injection of the 5 custom lamp-optics GPCH shaders into dngvehicles.sp's
// SSIC/MDXN DRSP[0] + DRSP[4]/MDID, so .dsfcar car packages work on unmodified
// vanilla Install\dngvehicles.sp with zero disk writes (#716).
#pragma once

#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <stdint.h>

enum class SsicOpticsStatus {
    kAlreadyPresent = 0,
    kNeedsInject = 1,
    kFailed = 2,
};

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
// Returns kNeedsInject and fills `plan` if one or more custom GPCH entries/UIDs are missing;
// returns kAlreadyPresent if all 5 GPCHs and MDID UIDs are already present;
// returns kFailed on I/O error, unexpected SSIC/MDXN/DRSP layout, allocation failure, or overflow.
SsicOpticsStatus ssic_optics_plan_file(HANDLE file, uint32_t ssic_off, uint32_t ssic_size, SsicOpticsPlan* plan);

// Streams DRSP[0] from `file` into `dst` (capacity `dst_cap`), appending the missing
// GPCH chunks from lamp_shaders_data.h and trailing entry name.
bool ssic_optics_build_drsp0_file(HANDLE file, const SsicOpticsPlan& plan, uint8_t* dst, uint32_t dst_cap);

// Streams DRSP[4] from `file` into `dst` (capacity `dst_cap`), extending MDID with
// the missing 8-byte GPCH UIDs and writing trailing entry name.
bool ssic_optics_build_drsp4_file(HANDLE file, const SsicOpticsPlan& plan, uint8_t* dst, uint32_t dst_cap);

// Inspects a car package's VEHC entries (kinds 0, 1 and 2) in `file` to determine whether
// any MACO colour pass references one of our custom FORZA_* GPCH UIDs.
// Fails closed (returns true) on I/O or malformed CHNK error so an unreadable package
// is not loaded when SSIC optics injection failed.
bool ssic_optics_pkg_uses_lamp_shaders(HANDLE file, const uint32_t vehc_off[3], const uint32_t vehc_size[3]);

// Same check on an in-memory VEHC CHNK (e.g. an inflated DSFZ v1 entry).
bool ssic_optics_vehc_mem_uses_lamp_shaders(const uint8_t* vehc, uint32_t vehc_size);

#ifdef DSF_OFFLINE_TEST
int ssic_optics_selftest();
#endif
