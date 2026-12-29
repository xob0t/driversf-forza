# Garage maker groups (#1320)

## Capacity (confirmed-static, Driver 1.04 and offline patch tests)

The 120 groups were the INI and plugin defaults. The [garage patches](asi.md#garage-and-save)
already take a variable group count. The new default of 256 accommodates the
mixed roster below and leaves 102 additional named slots plus the overflow slot.
Lua queries the installed limit through `GetVehicleUnlocked(8000000 + 0x1000 + n)`.
It keeps one slot for `ADDED CARS` and still observes the smaller limit of an
old plugin, a custom INI or a failed relocation. The batch planner keeps its
additional one-group margin for other mods.

| Storage or consumer | At 256 groups |
| --- | --- |
| Garage allocation at 0x6C7D90 | Table at +0x3728, 256 × 0x6C bytes, 32-bit count at +0xA328, object rounded to 0xA330 bytes. Growth from 120 costs 14,688 bytes. |
| Insert at 0x6C7BB0 | Reads the count relative to the table at +0x6C00 and rejects an insert at capacity. |
| Maker index at 0x7110A8, 0x7112DB, 0x711411 | 258 allocated 32-bit cells, menu indices 1 through 256. |
| Four lists at 0x6C6940 | Signed 16-bit length, four bytes per cell. Two string lists each add 216 objects with an 8-byte header and a 64-byte text buffer. The setters at 0x6C6AC8 and 0x6C6AE2 skip missing elements. |
| Plugin tables | `g_over` and `g_listed` hold 1,000 groups each. `g_grown` tracks list objects, four per menu. `mod_hud` caches 512 distinct wide badge strings, one per new maker (118 here). The 19-card window is per maker. |

`tools/asi/build.ps1 -Test` maps Driver.exe offline. It checks the relocated
allocation and operands, inserts group 256 and rejects the next insert, queries
256 and 257, grows and reuses the four synthetic lists, checks the last menu
index and card count, and calls both string guards with a missing element.

## Maker names (confirmed-static, package and Lua replay)

Driver's 0x6C57D0 groups by the first 15 uppercase bytes of `ManufacturerName`.
These are usually literal `ID:n` references. The decision belongs before the
manager allocates localized string IDs and badge glyphs. Both package builders
already use `gui_assets.dsf_make`. The manager now runs the declared group through
the same mapping when generating the HUD, so existing packages work without
editing or rebuilding their manifests. Regenerate the GUI through a car manager
save or reinstall to replace previously written HUD IDs. An explicitly retained
`max_groups=120` still requests that limit.

Compared all 150 installed group labels with the English FM4 and FH1
`List_CarMake` strings, FM4 DLC pack names, FH4 manifests, and vanilla
`vehicleStats` resolved through English `global.fchunk`. The FM4 DLC records for
`POR_Panamera_10`, `CIT_DS4_11`, `LIN_Continental_62` and `TES_RoadsterS_11`
give Porsche, Citroën, Lincoln and Tesla. Older manifests used the media code
or an unaccented fallback. The first canonical badge in ID order wins over a
legacy text badge if available. The installed FM4 Porsche badge reads “POR”.

| Old group | Cars | Result |
| --- | ---: | --- |
| POR | 19 | PORSCHE, shared with 42 FH4 cars |
| CITROEN | 1 | CITROËN, shared with four FM4/FH4 cars |
| LIN | 1 | LINCOLN, vanilla 144's manufacturer 254 and ID:242765 |
| TES | 1 | TESLA |

Alfa Romeo (ID:242744), Aston Martin (ID:242746) and Volkswagen (ID:242777)
already share vanilla IDs. The short and compact spellings use these same keys.
FH4 distinguishes Mercedes-AMG from Mercedes-Benz. DSF has a Range Rover badge
(ID:242773), so the existing model rule sends Range Rovers there and leaves
Defender and Series III under Land Rover. A media prefix alone cannot identify
a maker, e.g. FH4 also uses POR for a Hoonigan.

Replay with the Lua 5.1 harness in `tests/test_register_asi.py`, all installed
IDs reported loaded, max ID 2200 and 2201 cars per group. Use the installed
`packages.lua` with the original `packages_hud.lua` and then the HUD from
`car_gui._plan_entries` on those same manifests, decoding the resulting IDs
with the vanilla and generated string tables. Count selectable entries after
registration. There were 759 FH4, 376 FM4, 66 FH1 and 140 vanilla cars.

| Limit and HUD | Total groups | Cars in ADDED CARS |
| --- | ---: | ---: |
| 120, original | 120 | 62 across 37 FH4 makes |
| 256, original | 156 | 0 |
| 256, regenerated | 153 | 0 |

All 1,341 entries remained selectable. The 148 package groups share 30 of
vanilla's 35 groups. Each canonical maker resolves to one name ID and badge,
with no further spelling duplicates after case, punctuation and accent folding.
84 cars changed group labels, the 62 above and 22 FM4 cars.
