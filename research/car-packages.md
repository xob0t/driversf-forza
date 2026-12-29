# Car packages: cars from per-car files beside the vanilla dngvehicles.sp

Updated: 2026-12-22

How `dsfcars.asi` makes `Driver.exe` 1.04 load cars from a file per car while leaving
`Install\dngvehicles.sp` (and all vanilla GUI/locale files) untouched (#170, #149, #162,
#451–#455, #485, #489, #510, #564). Evidence tags as in `dngvehicles.md`.

## Summary

A car load goes from model ID to SSLP record to root entry index, and then to one
`read entry(i)` on the vehicle archive's root reader (confirmed-static). `dsfcars.asi`'s
`[archive]` module already replaces every function of that reader, so it injects three
virtual root entries per package car into the root table, appends SSLP and VSCT records,
and serves reads asynchronously from each car's own `car.sp` file while writing the car's
assigned model ID into memory on read. Generated GUI/locale files are served via a
`CreateFileA` redirect hook. Vanilla game files are never modified.

## 1. How the game finds a car's data (confirmed-static)

| Step | Code | What it does |
| --- | --- | --- |
| open | `FUN_005A11E0` state 1, call at `0x005A13C4` -> `FUN_008FC530` | unified spool loader opens the archive (name at spool object `+0x7304`) into the embedded root reader at spool object `+0x14`, async |
| root table | `FUN_008FC0A0` (`h_poll`) | reads CHNK header and root entry table (`{tag, u32 offset, ..., u32 size}`, 16 B each) |
| SSIC | `FUN_005A11E0` state 2 | finds `SSIC`, loads `SSIC/NONR` children `VSRT`, `SSLP`, `VSCT` in order |
| SSLP | `FUN_005A0B50` (`this` = spool object `+4`) | sets spool object `+0x72F8` = SSLP header, `+0x72FC` = records (`header + 0x1C`). Note: constructor `0x005A10F0` sets vtables at `+0` (`0x00DE4D60`), `+4` (`0x00DE4D48`), `+0xC` (`0x00DE4D3C`) and constructs the reader in place (`0x005A112F` -> `0x008FB9D0`), so the reader is `(Reader*)(self + 0x10)`, not a pointer |
| ID lookup | `FUN_005A0A80` (contains), `FUN_005A0B80` (kind, `+2`), `FUN_005A0BD0` (root index, `+4`), inline in `FUN_005A2230` | linear scans of `{u16 id, u16 root index, u16 kind}`, count = `u16` at `header + 2`; all users read `+0x72F8`/`+0x72FC` |
| request | Lua -> `FUN_0066E650` -> `FUN_005A7860` -> `FUN_005A6FD0` | checks `FUN_0059C620` -> `FUN_005A0A80`, checks `capacity(kind)`, queues (`FUN_005A7E30`) |
| LODs | `FUN_005A7FC0` | interior and clean exterior requested as `id + 1000` and `id + 2000` (`short`; SSLP kinds 1 and 2) |
| slot load | `SceneModelType2_BeginLoad` `0x008589C0`/`0x008589F0` -> `FUN_00858870` | stores reader at `+0x548` and root index at `+0x54C`; acquires shared spool buffer (`0x016DA7D0`, one load at a time); `read size(i)` (`0x008FB720`), then `read entry(i)` (`0x008FBE90`, call at `0x008588B7`) |
| wait | `SceneModelType2_Poll` `0x00859000` state 2 | `h_poll(reader)` state 0 (`0x008590CC`) -> `FUN_008FB2D0` -> file busy (`0x008574E0`) |
| parse | Poll state 3 -> `FUN_008FC650` -> `FUN_008FC400` | opens buffer as in-memory CHNK; `FUN_00858A70` copies NONR into the slot's fixed buffer (`SSLP +0x08 + 4*kind`: `0x6D000`/`0x1000`/`0x1000`) |
| VSCT | `FUN_0086C630` (load), `FUN_0086C550`/`FUN_0086C5B0` (lookup by `id & 0xFFF`) | stored at `[Engine+0x780]+0x2C`; 2 of 11 callers of `FUN_0086C5B0` dereference without NULL checks (`0x0080942B` `movzx eax, byte [eax+0x1B]`, `0x00890949`), so every car requires its 3 VSCT records (`exe-vehicles.md`'s VEdit-only note applies only to `FUN_0086C540`/`FUN_0086C600`) |

**File handles and limits:** the game's file layer (`[0x0143D1C4]`) has 32 slots (reader
holds slot index at `+0x5600`; open `FUN_00857370`, read `FUN_008573B0`, busy `FUN_008574E0`,
wait `FUN_008FB080`, close `FUN_008575D0`). CHNK offsets are `u32`, so the 4 GiB limit is
per file. All 10 callers of `read entry` pass `(reader, index)`, and VEHC entries are always
read whole (no nested reader over a VEHC).

## 2. Virtual archive design (`[archive] packages=1`)

Among four options — (a) second type-0 spool object (`FUN_0059D740`, `type * 0x734C`, huge
patch surface), (b) one reader/file slot per car (hits 32-slot file table), **(c) virtual
archive behind the existing root reader (chosen)**, and (d) merged single archive (hits
4 GiB, overwrites vanilla) — option (c) touches only the already-replaced reader plus four
hook sites:

- **Installed package (`<game>\dsfcars\cars\<key>\car.sp`):** uncompressed CHNK v3 or v4 of 4
  root entries — 3 VEHC entries (full, interior, exterior) and 1 `VSCT` (3 x 28 B).
  `car.sp` is stored unchanged with its builder ID; the plugin stamps the assigned ID in
  memory on read.
- **List (`<game>\dsfcars\cars\cars.txt`):** one `id path` per enabled car, validated at
  start (`pkg_open`: CHNK v3 or v4 uncompressed, 3 VEHC + 84 B VSCT, entry bounds, NONR within
  slot buffers `0x6D000`/`0x1000`/`0x1000`; clashes with archive SSLP or duplicate IDs are
  skipped and logged). The [extended roster](roster-2k.md) allows installed IDs 1..2200
  (2048 additions with stock files and two reservations). The builder ID stays in 1..999.
  UID uniqueness across installed packages is checked by the manager (`port_car.uid_clashes`).

**Plugin hooks (all byte-checked, all-or-nothing):**

| Site | Original bytes | New | Purpose |
| --- | --- | --- | --- |
| `0x005A13C4` (in `FUN_005A11E0`) | `E8 67 B1 35 00` (`call 0x008FC530`) | `call h_spool_open` | remembers the reader whose path ends in `dngvehicles.sp` |
| `h_poll` state 3 (`0x008FC0A0`) | — | `pkg_inject` | appends 3 entries per package to the root table (side table past 1100) |
| `h_read_entry` (`0x008FBE90`), `h_name` (`0x008FB770`) | — | branch | reads package entry from package handle (async on thread pool for slot loads); stamps listed ID into full VEHC (`pkg_set_ids`) |
| `h_seek` (`0x008FB5E0`) | — | log | logs unsupported nested reader over package entry |
| `0x005A7FC0` (installed IDs above 999) | `80 79 1E 00 75 21` | `jmp h_lod_request` | use the same 4096 stride as the extended SSLP copy |
| `0x005A0B50` (vtable `0x00DE4D48`) | `8B 44 24 08 56` | `jmp h_sslp_load` | copies SSLP with 3 records per package (clash & NONR checked) |
| `0x0086C630` (vtable `0x00E3967C`) | `8B 44 24 08 56` | `jmp h_vsct_load` | copies VSCT with packages' 3 records each into `[Engine+0x780]+0x2C` |
| `0x0085AC1E` (in `0x0085AB80`) | `FF 15 60 92 DC 00` (`call [CreateFileA]`) | `call h_create_file` + NOP | redirects generated `gui.sp`, `Fonts.fchunk`, `global.fchunk`, `san_franciscoAI.fchunk` (chains via `[0x00DC9260]`; `0x00857370` `A1 C4 D1 43 01` trampoline to `0x00857375` logs opens under `open_log=1`) |
| `0x00E3723C` (vtable `0x00E37218` slot 9) | `0x0085DAD0` | `h_pump` | `[archive] read_log=1` only: logs main thread ID and frame times |

**Outside the vehicle archive:** `vehicleStats` comes from loose `packages.lua` /
`packages_hud.lua` (`register.lua` drops IDs the plugin didn't load or all package cars
when packages aren't active, `#511`); garage groups come from `[garage]`; save flags use
`autosave.dat` (<304) and `dsfcars-garage.dat` (304..2200) with tombstoned IDs; and
`gui.sp`, `Fonts.fchunk` and `Locale\<lang>\global.fchunk` are generated under
`dsfcars\generated\` and redirected at open time.

## Package format 1

The zip and manifest stay at format 1. Only the outer CHNK version changes for
larger reads (#578). The writer computes the largest sector-rounded VEHC read
from the final table, including the padded name and entry alignment. See
`vehicle_spool.py` and `research/spool-limits.md` for the 1.04 read path.

| Maximum read | Root | Extra manifest requirement |
| --- | --- | --- |
| Up to and including 0x280000 | 3 | None |
| Above 0x280000 through 0x400000 | 4 | `archive.vehicle_buffer_v1` |
| Above 0x400000 through 0x2000000 | 4 | `archive.vehicle_buffer_v2` |
| Above 0x2000000 | Rejected | No supported reader |

The new plugin advertises both buffer versions. A live dashboard also needs
the shader for its atlas size, `archive.dash_shaders_v1` for 512 or
`archive.dash_shaders_v2` for 2048. The writer infers these requirements
from the actual reads and shader IDs, even for repackaged cars.

### Compressed `car.sp` (`DSFZ` v1, `archive.compressed_packages`)

Format-level lossless compression shrinks 2K `car.sp` files directly inside
`.dsfcar` packages, desktop installs, and browser Web Builder direct installs
and ZIP overlays (works on every OS and filesystem, with no OS-level
compression step). `src/dsfforza/build/car_compression.py` writes `DSFZ` v1 by
default (`--car-compression deflate`; `--car-compression off` writes plain
`CHNK`), and `dsfcars.asi` (`tools/asi/src/deflate.cpp`, `mod_archive.cpp`)
advertises `archive.compressed_packages` while continuing to accept plain
`CHNK` v3/v4 packages:

- **Header (32 B, little-endian, packed):** `magic="DSFZ"`, `format_version=1`,
  `codec=1` (raw DEFLATE, RFC 1951), `root_version` (`3` or `4`),
  `entry_count=3`, `flags=0`, `vsct_offset`, `vsct_size=84`.
- **Entry descriptors (3 × 40 B):** original Reflections 16 B `Entry`,
  `nonr_size`, `stored_offset`, `stored_size`, `unpacked_size`
  (`== vehicle_spool.entry_span`), `name_offset` (0 if `name_len == 0`), and
  IEEE 802.3 `crc32` of the `unpacked_size` bytes.
- **Body:** uncompressed 84 B `VSCT`, uncompressed entry names (if any), and
  three raw-DEFLATE VEHC streams (level 6).
- **Startup and streaming:** `pkg_open` validates the header, VSCT, spans, and
  `nonr_size` without inflating; `h_name` reads uncompressed names directly;
  `pkg_read` inflates on demand into the caller's spool buffer (on the existing
  background thread pool for slot loads), verifies exact decoded length,
  CRC-32, and `CHNK` magic, and zeroes the destination buffer on any error.
- **Measured 25-car sample of the 721-car 2K roster:** 17.80% of plain size
  (~2.21 GiB vs 12.41 GiB plain, 82.2% reduction), ~310 ms/car encode,
  ~11.9 ms/VEHC average decode (19.0 ms max).
- **Direct FH4 CLI (`dsff fh4 build`, `dsff fh4 fleet`):** shares the same
  `--car-compression` default (`deflate`, with `--car-compression off` for
  plain `CHNK`; `#1311`). Across the 759-car stock FH4 fleet, `DSFZ` deflate
  reduces `.dsfcar` packages from 16.10 GiB to 4.13 GiB (25.7%, saving
  11.97 GiB).

Nested chunks keep their own versions. The manifest check prevents installing
a large car with an old plugin. The root version lets older readers reject it
even if a stale list points straight to the file. The package reader supplies
any final partial sector. Merged archives need aligned offsets and complete
sectors on disk. Keep `Install\dngvehicles.sp` vanilla and point the plugin's
`[archive] vehicle_archive` at a separately staged v4 file, relative to the game
directory. Leave that setting empty for normal package installs. The guest
harness stages merged v4 files under `plugins` in the disposable run folder.

Phase 2 (`#452`): `src/dsfforza/build/dsfcar.py` (`uv run dsff car_package pack|validate`).
`<key>.dsfcar` is a zip with root members only (stored uncompressed except `emblem.dds`, which
uses `ZIP_DEFLATED` to shrink the `412 x 292` DXT5 tile from 120 KiB to ~13.7–16.5 KiB):

| Member | What | Rule source |
| --- | --- | --- |
| `car.json` | manifest (below); unknown fields rejected at every level | format schema |
| `car.sp` | Uncompressed CHNK v3 or v4 (or `DSFZ` v1) with 3 VEHC + 84 B VSCT (3 host records). NONR `<= 0x6D000 / 0x1000 / 0x1000`. Full VEHC holds `car.model_id` once in each of VSVH, VO3D, SPID, UPVH | `pkg_open`, `h_sslp_load`, `clone_vehicle.ID_FIELDS` |
| `picture.dds` (optional) | garage picture: 512 x 256 DXT5, no mips | `gui-assets.md` |
| `badge.png` (optional) | maker badge: 8-bit RGBA, at most 98 x 56 (legacy 58 accepted) | `gui_assets.BADGE_BOX` |
| `plate.png` (optional) | model nameplate: 8-bit RGBA, at most 98 x 34 | `gui_assets.nameplate` |
| `emblem.dds` (optional, `#510`, `#928`) | garage card emblem: `412 x 292` 1-mip DXT5 single-slot tile (`120,432` B raw, `ZIP_DEFLATED` ~13.7–16.5 KiB in `.dsfcar`; legacy `512 x 256` full-canvas `131,200` B also accepted) | `gui-assets.md`, "Garage card emblem" |

```json
{
  "format": "dsfforza-car", "format_version": 1,
  "key": "forza.fh1.BMW_M3E30_91",
  "version": 1,
  "car": {"file": "car.sp", "sha256": "…", "model_id": 1, "host": 205, "sound_host": 205},
  "names": {"display": "BMW M3E30 (1991)", "make": "BMW", "model": "M3", "family": "M3",
            "year": 1991, "maker_group": "BMW"},
  "garage": {"speed": 0.48, "strength": 0.3, "drift": 0.65},
  "images": {"picture": "picture.dds", "badge": "badge.png", "plate": "plate.png", "emblem": "emblem.dds"},
  "requires": ["archive.packages", "archive.ids"],
  "source": {"pipeline": "dsfforza", "game": "FH1", "media": "BMW_M3E30_91", "builder": "release v0.3.2"}
}
```

- **Nothing global in a package:** no assigned game model ID, glyph code, string ID
  (`"ID:7000xx"`), `Picture1`, or garage group number; the manager allocates those for the
  installed set. `key` (`<source>.<game>.<name>`) is stable across versions (`version`
  replaces in place keeping the ID).
- **`source.builder` (optional):** converter builder version string from `builder_version.py`
  (`"release <tag>"` or `"git <sha>[+dirty]"`); validated as a non-empty string when present.
  Older packages without `source.builder` remain valid. `car_manager` reads it from each
  installed car's `car.json` (`status`, `status --json`, and the GUI Cars tab) without changing
  `manager.json` (format 2).
- **Card emblem (`#510`, `#918`, `#928`):** each `.dsfcar` package embeds its own game's
  `412 x 292` `emblem.dds` tile (`ZIP_DEFLATED`: 13,699 B FH1 / 16,519 B FM4; 10.89 MiB across
  all 721 `.dsfcar` packages vs 90.21 MiB previously). On install, `car_manager` hardlinks
  byte-identical `emblem.dds` files on NTFS (falling back to regular copies if hardlinking is
  unsupported), reducing 721 installed cars' on-disk emblem footprint to 235 KiB (`2 x 120,432`
  B). With `hud.multi_emblem` + `hud.hires_emblem`, `car_gui.generate` deduplicates up to 12
  distinct `emblem.dds` payloads (most common in slot 1, writing `emblem <path>` and
  `emblem_slot <2..12> <path>` to `glyphs.txt`), and `font_virtual.cpp` packs them into a
  runtime `2048 x 1024` 12-mip DXT5 `FORZA_LOGO_UID` atlas (raw mip-0 block copy for
  `412 x 292` tiles; 4x bilinear upscale for legacy `512 x 256` packages). Against an older
  plugin with `hud.fonts` but without `hud.hires_emblem`, `car_gui.generate` downsamples
  `412 x 292` tiles to legacy `512 x 256` `dsfcars\cars\emblem_compat_<slot>.dds` files and
  cleans them up once upgraded. Packages without `emblem.dds` keep the SF disc.

## Manager

Phase 3, part 1 (`#453`): `src/dsfforza/build/car_manager.py` (`uv run dsff car_manager
install | enable | disable | remove | reassign | uninstall | status | verify`). Refuses to
run while `Driver.exe` is running from the game folder. Writes only under `dsfcars\` and
`Common\UserLuaScripts\dsfcars\`:

| File | What |
| --- | --- |
| `dsfcars\cars\manager.json` | state (format 2): `ids` (permanent `key -> model ID` map), `cars` (installed: ID, version, enabled, installed `.sp` SHA-256), `traffic` settings. Full metadata is read from each car's `car.json` (format-1 states upgrade in place on load). |
| `dsfcars\cars\cars.txt` | plugin list: `id path` per enabled car |
| `dsfcars\cars\<key>\` | unpacked `car.sp` (unchanged), `car.json`, and images |
| `Common\UserLuaScripts\dsfcars\packages.lua` | `ported.lua`-format entries for enabled packages |

**ID allocation and safety:** a key keeps its ID across upgrades, disable/enable, and remove
(removed IDs remain tombstoned in `ids` so new cars never inherit old save flags). New keys
take the first free ID in `asi` order (`1..303`, then `304..2200`) unused by the installed
`dngvehicles.sp` SSLP and not in `RESERVED_IDS` (Felony Rework's 622/623). Case-colliding
keys are refused. Installs/upgrades stage beside the target and swap atomically. `verify`
checks `.sp` SHA-256, SSLP clashes with other mods' archives (`reassign KEY` moves a
clashing car to a new ID), and list consistency.

## Manager, part 2

Phase 3, part 2 (`#453`): `src/dsfforza/build/car_gui.py` generates merged copies of the
game's `Install\gui.sp` (one SPOI per picture, `GUI_ROOT_LIMIT = 16384`),
`media\Fonts.fchunk`, and each installed `Locale\<lang>\global.fchunk` under
`dsfcars\generated\`, plus `redirect.txt` and `Common\UserLuaScripts\dsfcars\packages_hud.lua`
once per batch command (`Manager.batch`). Reuses vanilla maker badges/plates
(`vanilla_codes`), allocates 16-bit codes from 256+ and string IDs from 700000+ (reusing
identical text) plus 1-char maker badge strings at `900000 + code`.

**File redirect (`[archive] redirect_list`):** opens through `FUN_00857370` resolve via
`0x00857270` -> `0x0085ACD0` -> `0x0085AB80` (device path resolved by `0x0085B070`, so
`TEXT:global.fchunk` arrives as `locale\english\global.fchunk`) -> `CreateFileA` at
`0x0085AC1E` (`FF 15 60 92 DC 00`, followed by `GetFileSizeEx` at `0x0085AC31`).
`h_create_file` matches case-insensitively without leading `.\` or game folder, falls back
to the game file if a replacement fails to open, and forwards unmatched paths through
Driver.exe's import slot `[0x00DC9260]` so DSF Enhanced's `[Files] Redirect` chains cleanly
regardless of load order (`archive.redirect_chain`).

## Packages only

After phases 4–5 (`#454`, `#455`, `#485`): car packages are the sole player install mode;
the legacy merged install mode is removed from `tools\install.ps1` and `dsff install`.

- **`port_batch build --packages`** writes `<build>\packages\<key>.dsfcar` atomically via
  `packages.new`. `install.ps1` and `dsff install` always require `dsfcars.asi` (`packages=1`)
  and never overwrite vanilla archives or GUI files, so other mods' files coexist (`#149`).
- **Migration:** installing over a pre-package merged install (`install.json` without
  `packages`) runs `car_manager seed` on `ported.lua`, restores all backed-up vanilla files
  (SHA-256 verified), removes `ported.lua`/`hud.lua`, and installs the packages keeping the
  seeded IDs.
- **Uninstall:** `car_manager uninstall` deletes `car.sp` files, `cars.txt`, `generated\`,
  `packages.lua` and `packages_hud.lua` while keeping `manager.json`'s `key -> ID` map so
  reinstalls match existing save flags (`--forget-ids` drops the map too).
- **Save safety (confirmed-runtime):** saves containing hundreds of owned/unlocked flags for
  absent/disabled/removed IDs (`autosave.dat` + `dsfcars-garage.dat`) load cleanly with no
  crash; removed cars vanish from the garage and header `"x/y OWNED"` counts `140 + enabled`
  (`#478`). `register.lua` keeps reading `ported.lua`/`hud.lua` after `packages*.lua` only
  for in-game harness archive runs.

## Model ID in memory

Confirmed-static & confirmed-runtime (`archive.ids`): `car.sp` stays identical to the
package's file on disk; `dsfcars.asi` rewrites the assigned model ID into the full VEHC
buffer on read.

- **Single read path (confirmed-static):** `h_read_entry` (`0x008FBE90`) is the only path
  reading a VEHC entry (`seek` `0x008FB5E0` is called only from `0x008FB79D`, `0x008FBEDA`,
  `0x008FC1D9`, `0x008FC26B`; chain read `0x008FB260` only from `0x008FB273`, `0x008FB7AD`,
  `0x008FBEF8`, `0x008FC1EC`, `0x008FC27D` — all inside replaced reader functions). The slot
  parses the buffer only in Poll state 3 (`FUN_008FC400`) after `read entry` completes.
- **Patched fields:** `pkg_set_ids` runs on kind 0 only, walking nested uncompressed CHNKs
  in the read buffer (bounds-checked, max depth 16) and stamping the listed `u32` ID at the
  four `clone_vehicle.ID_FIELDS` (`VSVH +0`, `VO3D +0`, `SPID +0`, `UPVH +0x14`, all under
  `NONR/`). Verified across all 573 roster packages (each holds all 4 once; kinds 1–2 hold
  none). Two packages built with the same builder ID work simultaneously under distinct
  listed IDs; legacy installs with IDs already written into `car.sp` remain valid.
- **Capability marker:** `tools/asi/src/patch.h` embeds `DSFCARS-CAPABILITIES: `
  (`archive.packages`, `archive.ids`, `archive.redirect_chain`, ...). `car_manager` reads it
  from `<game>\plugins\dsfcars.asi` before touching the game folder and refuses mismatched or
  pre-rename plugins.
- *(Unimplemented alternative: because `.dsfcar` is stored uncompressed, `pkg_open` could
  read `car.sp` directly from its contiguous byte range inside the zip by adding the local
  header payload offset to `pread`.)*

## Asynchronous reads (`#489`, confirmed-runtime)

With `[archive] read_log=1`, hooking the window message pump `FUN_0085DAD0` (vtable
`0x00E37218` slot 9 at `0x00E3723C`, ~600 calls/10 s at 60 Hz) proved that synchronous
`pkg_read` ran on the main thread, causing up to an **80.3 ms** uncached read hitch (~5
dropped frames) on a single 2 MB VEHC:

| Mode (24 packages, `read_uncached=1`) | Reads | Thread | Read time (median / p95 / max) | Main-thread stall |
| --- | ---: | --- | --- | --- |
| sync (`async_reads=0`) | 14 | all main | 3.60 / 5.32 / **80.3 ms** | 128.7 ms total |
| async (`async_reads=1`, default) | 16 | pool thread | 3.99 / 7.26 / 15.0 ms | **0 ms** |

**Mechanism:** when `h_read_entry` sees the slot loader's return address `0x008588BC` (call
at `0x008588B7` in `FUN_00858870`), it queues `pkg_read` + `pkg_set_ids` via
`TrySubmitThreadpoolCallback`. `h_poll` state 0 (called from `SceneModelType2_Poll`
`0x008590CC`; all three `FUN_008FB2D0` calls live inside the replaced poll, and nothing
outside the reader calls `0x008FB2A0`/`0x008FB080` or touches `+0x5600`) reports busy
until the work item completes (0–4 frames), matching vanilla async streaming. At most one
read is pending (shared spool buffer); any new read or close waits for a pending read first.
Verified across driving, respawn, traffic spawns, and garage vehicle selection.

## The rename to dsfcars (`#564`)

The game-side runtime took a generic name (`dsfcars`); the repo, Python package (`dsfforza`),
`.dsfcar` format, and package keys (`forza.<game>.<media>`) kept theirs:

| Before | Now |
| --- | --- |
| `plugins\dsfforza.asi`, `.ini`, `.log`; `[dsfforza]` | `plugins\dsfcars.asi`, `.ini`, `.log`; `[dsfcars]` |
| `<game>\dsfforza\cars\`, `dsfforza\generated\` | `<game>\dsfcars\cars\`, `dsfcars\generated\` |
| `Common\UserLuaScripts\dsfforza\` | `Common\UserLuaScripts\dsfcars\` |
| `<game>\dsfforza-backup\install.json` | `<game>\dsfcars-backup\install.json` |
| `<savegames>\dsfforza-garage.dat` | `dsfcars-garage.dat` (reads legacy file until first save) |
| `DSFFORZA-CAPABILITIES:` | `DSFCARS-CAPABILITIES:` |
| overflow group `FORZA`, `FORZA 2`... | `ADDED CARS`, `ADDED CARS 2`... (group name is not saved; confirmed-static `FUN_006C57D0`) |

`tools\install.ps1 -Migrate` / `dsff install --migrate` (also run automatically on install or
uninstall over an old-named install) renames folders/manifests/paths idempotently with
`"migration": "started"` crash recovery; `car_manager` refuses unmigrated installs.

## Runtime GUI, locale and font injection (confirmed-static & confirmed-runtime)

When `dsfcars.asi` advertises `archive.gui_pictures`, `locale.strings`, and `hud.fonts`,
`car_gui.generate()` writes three tiny text lists under `dsfcars\cars\` instead of copying
`Install\gui.sp` (80–160 MB), `media\Fonts.fchunk`, and `Locale\<lang>\global.fchunk` under
`dsfcars\generated\`. When all three capabilities are present (and no traffic AI redirect is
active), `dsfcars\generated\` is removed completely and enabling/disabling a car touches only
hundreds of bytes. Missing capabilities fall back cleanly to legacy generated copies and
`redirect.txt`.

| Capability | List file (`dsfcars\cars\`) | ASI module | Hook sites (`Driver.exe` 1.04) |
| --- | --- | --- | --- |
| `archive.gui_pictures` | `pictures.txt` (`<name> <rel_dds>`) | `gui_virtual.cpp` + `mod_archive.cpp` | `0x005A13C4` (`h_spool_open`) + existing CHNK reader hooks (`h_poll`, `h_name`, `h_read_entry`, `h_load_mem`, `h_close`) |
| `locale.strings` | `strings.txt` (`<id> <utf8_or_\uXXXX>`) | `mod_locale.cpp` | `0x008352B0` (`LookupById`), `0x00835320` (`LookupByWideStr`), `0x008353A0` (`LookupByStr`) |
| `hud.fonts` | `glyphs.txt` (`glyph <code> <badge\|plate> <rel_png>`, `emblem <rel_dds>`, `emblem_slot <2..12> <rel_dds>`) | `font_virtual.cpp` + `mod_archive.cpp` | `0x00496DC6` (async `.fchunk` open), `0x00497256` (sync `.fchunk` open) + existing CHNK reader hooks |
| `hud.multi_emblem` | `glyphs.txt` (`emblem_slot <2..12>`) + `hud.lua` (`GarageEmblem = 1..12`) | `font_virtual.cpp` + `mod_hud.cpp` | `0x00B41BC4` (`CObjectSprite3D::Draw`), `0x00B35840` (`CObjectMesh2D::Draw`), `0x0070F31E`/`0x0070F68E`/`0x00710636` (`AfterBuyPopUp`) |
| `hud.hires_emblem` | `412 x 292` (or legacy `512 x 256`) `emblem.dds` -> `2048 x 1024` 12-mip `FORZA_LOGO_UID` | `font_virtual.cpp` + `mod_hud.cpp` | `0x006CC6F0` (`SetTexture` + restore logical slot size `512 x 256` at `slot + 0x0C/+0x10`) |

- **Virtual `Install\gui.sp` (`archive.gui_pictures`):** `gui.sp` opens through the unified
  spool loader (`0x0059DE1E` -> `0x005A1160` -> `0x005A11E0` -> `call 0x008FC530` at
  `0x005A13C4`) in two distinct readers (main menu `install\gui.sp` and Story `Install\GUI.sp`),
  tracked concurrently in `g_gui_readers[4]`. On `h_poll` state 3, `gui_inject` appends one
  virtual `SPOI` root entry per picture (extending the side table past `kInline = 1100` if
  needed). When `SceneModelType1` reads `SSIC/NONR` (`0x00857B27`) and parses it via
  `h_load_mem` (`0x008FC400`), `gui_virtual_build_nonr` swaps `UIDL` (2400 inline nodes at `0x00494950` plus
  [2048 additional nodes per map](roster-2k.md)), `SPOL` (supported past 1100 by `h_spol_load`), and
  `SSLP` with per-reader extended buffers (`flag = 1`, freed on `h_close`). Each picture's
  `SPOI` (`143360` B CHNK wrapping `picture.dds` with the `FUN_00baa250` name hash UID) is
  synthesized on demand in `h_read_entry`.
- **Runtime `"ID:n"` string lookup (`locale.strings`):** All 6 calls to `FUN_00835890` (the
  SLRR binary search on singleton `[0x0124A794]` subtables `+0x14` and `+0x20`) live inside
  `0x008352B0`, `0x00835320` (`swscanf` `L"ID:%d"`), and `0x008353A0` (`FUN_00835250`).
  `mod_locale.cpp` hooks all three so vanilla strings always win and misses binary-search
  `strings.txt` (language-independent, covering both `700000+` display names and `900000+`
  maker-list glyph strings read by `mod_hud.cpp`).
- **Virtual `media\Fonts.fchunk` (`hud.fonts`):** Opened via `0x00729A05` through the `.fchunk`
  loader (`0x00496DC6` async / `0x00497256` sync `call 0x008FC530`). On root `h_poll` state 3,
  `font_virtual_prepare` locates `vehicles_font` (`FNTD` font ID `0x6FFB8415`, `PCKG[2]`),
  decodes listed RGBA PNGs using a self-contained RFC-1951 DEFLATE + 5-filter PNG decoder
  (static CRT only: `KERNEL32.dll` + `USER32.dll`), shelf-packs them onto extra `1024x500`
  DXT5 pages (matching page 0's dimensions read by `0x007296BD`), appends optional
  `FORZA_LOGO_UID` (`emblem.dds`), and builds the extended `FNTD` (with `HUD_SLOT_CODES`).
  Handles both `SceneModelType1` paths around `0x008FC860` (`0x280000` = 2.5 MiB at
  `0x00857AA6..0x00857AC3`): whole-`MDXN` read (`<= 0x280000`) and streamed `DRSP[0]` read
  (`> 0x280000`). `h_load_mem` swaps `FNTD` (`flag = 1`), and temporary DXT5 page staging
  buffers are freed when `Fonts.fchunk` closes.
- **Confirmed-runtime (headless VM):** Verified with 3 packages (`ASC_KZ1R_12`, `BMW_M3E30_91`,
  `BMW_1M_11`) and after disabling `ASC_KZ1R_12` with zero `dsfcars\generated\` files on disk:
  runs `vm1-20261217-184403` (3 cars: `143/143 OWNED`, `ASCARI` and `BMW` maker list badges &
  names, all 3 virtual `gui.sp` SPOIs served on demand, `KZ1R` / `1 SERIES M COUPE` / `M3`
  garage pictures, HUD/panel badges & plates, Forza card emblems, 0 crashes) and
  `vm1-20261217-184915` (`ASC_KZ1R_12` disabled: `142/142 OWNED`, `ASCARI` removed cleanly,
  `BMW` intact, 0 crashes). Earlier runs `vm1-20261217-181018`, `vm1-20261217-182859`, and
  `vm1-20261217-183335` confirmed driving HUD badge/plate rendering and concurrent `gui.sp`
  readers (`install\gui.sp` + `Install\GUI.sp`).

## Open

- Multi-car pack manifest (currently a folder of `.dsfcar` files) and per-package engine
  sound templates.
