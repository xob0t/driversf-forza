// Shared Driver.exe 1.04 (PC, 2011-11-14 build, no ASLR) virtual addresses.
// Only addresses referenced across multiple ASI modules belong here; module-private
// patch sites stay in their own translation unit.
#pragma once

#include <stdint.h>

namespace dsf_addr {

// PE image layout (checked by patch.cpp dsf_exe_ok).
constexpr uint32_t kImageBase = 0x00400000;
constexpr uint32_t kTextBegin = 0x00401000;
constexpr uint32_t kTextEnd = 0x00DC9000;  // .text VA 0x1000 + VirtualSize 0x9C7171, page-aligned

// Core engine globals and helpers.
constexpr uint32_t kEngine = 0x00FE7228;     // Engine* singleton
constexpr uint32_t kEngineGet = 0x0040A690;  // Engine* __cdecl () (initialises *kEngine when unset)
constexpr uint32_t kLuaState = 0x0122B498;   // lua_State* of the game scripts

// Vehicle spec manager ([Engine+0x778]) lookup and map indexing (vehicle_maps & mod_traffic).
constexpr uint32_t kSpecGet = 0x0086B9E0;    // void** __thiscall (manager, void** out, uint32_t id)
constexpr uint32_t kSpecIndex = 0x0086BE10;  // int*   __thiscall (spec_map, const int* id)
constexpr uint32_t kSpecAllocator = 0x0144BCFC;  // 00888A10 singleton, class 0xF8 pool at +0x38

inline bool in_text(uint32_t va) { return va >= kTextBegin && va < kTextEnd; }

}  // namespace dsf_addr
