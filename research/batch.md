# Batch porting, model IDs and the installer

Updated: 2026-12-22

How many Forza cars one `dngvehicles.sp` (or car-package install) can take, which model IDs
they get, what the save and the garage can hold, and how `src/dsfforza/build/port_batch.py`,
`src/dsfforza/build/jobpool.py` and `tools/install.ps1` deal with that. Evidence tags as in
`dngvehicles.md`.

## Limits

| Limit | Value | Source |
| --- | --- | --- |
| Root entries in `dngvehicles.sp` | 1100. Vanilla uses 453: 150 cars x 3, plus SSIC, DMWK and BINF. That leaves room for 215 more cars (1100 - 453 = 647 entries, 3 per car). | confirmed-static, `spool-limits.md` |
| `dngvehicles.sp` file size | below 2 GiB: the file layer's seek clamps larger positions to 0. At ~4.5 MB per ported car (573 cars: 3,058,479,104 bytes) that is ~370 added cars, so only the root entry limit applies without the plugin. | confirmed-runtime, `spool-limits.md` |
| Base model IDs | below 1000; N+1000 and N+2000 are the interior and exterior entries (`FUN_005A7FC0` adds 1000 and 2000). 849 IDs are free: 1..61, the 92 gaps in 62..303, and 304..999. | confirmed-static |
| Garage list | model IDs 0 to 303 only (`FUN_006c57d0`, and an `int[0x130]` indexed by ID at garage object +0x3264) | confirmed-static |
| Garage maker groups | at most 40 groups (vanilla: 35 with selectable cars) and at most 20 cars per group (vanilla maximum: Chevrolet, 16). Groups are keyed by the first 15 characters of `ManufacturerName`, upper-cased. The insert code (`FUN_006C7B40`, `FUN_006C7BB0`) has no capacity check. | confirmed-static |
| Save, vehicle flag list | 304 `{id, flags}` slots at profile +0x184 (bit 0 unlocked, bit 1 owned, bit 2 new). Linear search; any ID works as a key. Vanilla cars use ~146 slots. A full list makes `FUN_00507CF0` write through NULL (crash). | confirmed-static |
| Save, `SetVehicleUnlocked` bit array | 320 bits at profile +0x2088, bit = ID. IDs 320..639 land in the Driven array (+0x20B0, the "driven" bit of ID - 320), 640..959 in an unidentified array, 960..999 in the take-a-ride array. No crash: silent save corruption. | confirmed-static |
| Save, `SetVehicleOwned` list | 304-entry ID list at profile +0x2784 (NULL write when full) | confirmed-static |
| Save file | fixed `0x4CF8`-byte block with ten `0x278A106F` guard words and a version field. `autosave.dat` is written raw, without a checksum. | confirmed-static |
| Mission spool slots | about 10 `RequestMissionVehicle` cars per session (the 11th to 16th were "NOT spooled") | confirmed-runtime, `in-game-tests.md` |

**With `dsfcars.asi`** (`research/asi.md`), these rows change:

| Limit | With the plugin |
| --- | --- |
| Root entries in `dngvehicles.sp` | `archive` module: 16384 (`[archive] max_entries`). The [package roster](roster-2k.md) uses 6597 entries with 2048 additions. For merged archives model IDs bind first: 453 + 3 x 849 = 3000 entries. `port_batch` assigns 1..61 and 304..999 (at most 757 cars), or all 849 with `--id-policy asi`; pass `--root-limit` (3003 covers every ID), since the default stays 1100 for installs without the plugin. Tested in game with 2,724 entries (`spool-limits.md`, "Raising the root entry limit"). |
| `dngvehicles.sp` file size | `archive` module (`large_files`): below 4 GiB for a single archive. With car packages (`[archive] packages=1`, `car-packages.md`) each car is its own `.sp`, removing the total archive size ceiling (721 disc + DLC cars lay out to 4.16 GiB as a single archive). |
| Garage list | model IDs 0 to 2200 (`[garage] max_id`) |
| Garage maker groups | 120 groups (`[garage] max_groups`) of any number of cars (`[garage] max_cars`, 2201); the vehicles screen shows a group of 20 cars or more 19 cards at a time and scrolls at the edges (`asi.md`, "Maker groups past 20 cars"); a group that doesn't fit is left out instead of overrunning memory |
| Save flags (list, bit arrays, owned list) | IDs 0..303 stay in `autosave.dat`'s 304-slot lists (overflowing into `dsfcars-garage.dat` if full); IDs 304..2200 are kept outside the vanilla block in `dsfcars-garage.dat` next to `autosave.dat`; IDs of 2201 and up are dropped by the bit setters; a full vanilla list no longer crashes |
| Save file | `autosave.dat` keeps its vanilla `0x4CF8` layout (vanilla-range data only), so an unmodded game still loads it |

The Lua bindings are `ProfileSettings.GetVehicleUnlocked` `0x678D40`, `SetVehicleUnlocked`
`0x678D90`, `GetVehicleOwned` `0x678E00` and `SetVehicleOwned` `0x678E50`. None range-checks
the ID. Model ID 62 (Tanner's car) is special in one place: `FUN_006CDE40` pre-marks it as
seen. Nothing else treats IDs below 62 specially.

### Does the 10-car mission limit matter in normal play?

No (confirmed-static from the game's Lua):

- **Traffic** comes from the chapter's traffic set and the interesting-vehicle regions.
  `register.lua` adds the ported IDs to those regions; the engine spools them into the 35
  kind-0 slots like vanilla interesting vehicles, not through mission requests.
- **The garage** spools one car at a time (`Garages.SpoolVehicleModel`, then
  `IsPlayerVehicleLoaded`).
- **Shift** possesses cars that are already loaded.

Only the test probe (`clonetest.lua`, `dyno.lua`) and `register.lua`'s optional `missionPot`
use `RequestMissionVehicle`. The mission pots already hold about 8 resident models (5 in
"All chapters" plus the chapter's own), so `missionPot` is only for one or two cars.

## ID policy

1. **IDs 1 to 61 for cars that should be in the vanilla garage.**
   - Vanilla base IDs run from 62 to 303, so 0 to 61 are free, and the vanilla garage loop
     and save arrays cover them (146 vanilla + 61 = 207 of 304 slots).
   - 0 is left out as a precaution (-1 marks empty slots, so 0 is a valid key, but likely a
     "none" value in C code). 62 is Tanner's car.
2. **IDs 304 and up for the rest.**
   - They load, drive and spawn in traffic (confirmed-runtime across 304..314 and 304..725).
   - Without `dsfcars.asi`, they never appear in the garage and nothing may call
     `SetVehicleUnlocked` or `SetVehicleOwned` for them (at 320+ it corrupts adjacent bit
     arrays). `register.lua` wraps both setters (`guardProfile`, on by default) and drops
     Lua calls for added IDs above 303 (above the advertised garage limit with `dsfcars.asi`), guarding against
     `flagCheatMode` / `unlockAllVehicles` and `updateVehicleUnlocks`.
3. **Garage IDs only while a maker group has room.**
   - A car joins its maker's group: the vanilla `"ID:nnnnnn"` maker string when DSF has the
     make (`src/dsfforza/game/gui_assets.py`), else a plain name (assigned a new string ID
     from 700000+ in `global.fchunk`, since plain `ManufacturerName` strings don't render in
     the garage; `gui-assets.md`).
   - With `dsfcars.asi`, a maker's group takes all its cars (120 groups, up to 2201 cars
     each); `register.lua` reads the plugin's caps. Without the plugin (or with
     `[garage] max_cars=20`), a new make opens a group while fewer than 39 exist (one kept
     back), a group holds 20, and overflow joins shared `"ADDED CARS"` groups (`"ADDED CARS 2"`
     ...; `"FORZA"` before #564).
   - `port_batch.py` (`garage_group`, margin of one per cap) and `register.lua` (`garageGroup`,
     exact caps against runtime `vehicleStats`) apply the same rule. A car with no group gets
     an ID from 304 at build time and stays unselectable without the plugin.
4. **List order decides** which cars get the low IDs.

- `uv run dsff port_batch ... --id-policy high` puts every car at 304 and up.
- `--id-policy asi` (for installs with `dsfcars.asi`) assigns every free ID in list order:
  1..61, then the 92 unused vanilla gaps in 62..303 (skipping Felony Rework's dummies 622 and
  623), then 304..999.
- `uv run dsff port_batch remerge` switches an existing build to another policy without
  re-converting: only the four ID fields of each full entry (`VSVH`, `VO3D`, `SPID`, `UPVH`)
  change.

Confirmed-runtime in game: IDs below 62 spool, spawn, drive and appear in the garage with
their pictures; IDs 304..999 appear in the garage and persist in `dsfcars-garage.dat` with
`dsfcars.asi`.

## register.lua for players

The defaults are player-safe:

| Option | Default | Effect |
| --- | --- | --- |
| `probe` | false; true when `config.lua` has `ids` | logs traffic counts and profile flags for 3 minutes |
| `writeProfile` | false (`tools/install.ps1 -WriteProfile` / `dsff install` enables it unless `--no-write-profile`) | on each start, marks every garage-listed added car unlocked and owned (one "new vehicle" notice per car). IDs 0..303 use `autosave.dat`'s 304-slot list (overflowing to `dsfcars-garage.dat` with `dsfcars.asi`); IDs 304..2200 go into `dsfcars-garage.dat`. Flags remain harmlessly in the save after uninstall. |
| `guardProfile` | true | drops Lua `SetVehicleUnlocked`/`Owned` calls for added IDs above 303 (above the advertised garage limit with `dsfcars.asi`'s save hooks) |
| `garage` | true | `Selectable` for IDs below 304 (up to 2200 with `dsfcars.asi`), subject to group caps |
| `regionCars` | 24 | with more added cars than this, car k goes to every m-th region (m = ceil(cars / 24)) so each region gets ~24 (vanilla region lists hold 9..110 IDs) |
| `interesting` | true | interesting-vehicle wrapper (traffic) |
| `missionPot` | false | experimental: keep cars resident in the "All chapters" mission pot |

At start, `register.lua` queries `dsfcars.asi` via `ProfileSettings.GetVehicleUnlocked(8000000 + k)`
(`research/asi.md`) to read active caps (`save hooks`, `garage IDs 0..2200`, `120 maker groups
of 2201`, car packages). Covered offline by `tests/test_register_asi.py`. Without
`packages.lua` / `ported.lua` (or `config.lua` `register.cars`), the car list is empty.

## src/dsfforza/build/port_batch.py

```sh
uv run dsff port_batch plan --diverse 30                      # or --list / --car / filters
uv run dsff port_batch build --out out/batch/first --list tools/batches/first.txt --jobs 6 --gui
uv run dsff port_batch remerge out/batch/first --out out/batch/first-high --id-policy high
```

How a build runs:

- Each car runs in a worker process (`port_car.build_car`) at Idle priority. While
  `out/gentle` exists (`src/dsfforza/build/gentle.py`), a job object holds every process of
  the build at Idle priority with at most two pool slots, and nothing is pinned to specific
  CPUs (CPU pinning serialized builds across agents: 447 s pinned vs 287 s unpinned; #325).
- Each worker takes a slot of the PC's job pool first ("Job pool" below). `--jobs` is a
  per-build maximum; `port_batch.default_jobs` defaults to one worker per logical CPU, capped
  by `total_ram // WORKER_RAM` (`WORKER_RAM` = 800 MiB; 16 on this 32 GB, 16-thread PC;
  `out/gentle` caps the pool at 2).
- Each worker writes the car's three VEHC entries to `work/<media>.chnk`.
- The merge reads the vanilla archive and every car file as one `MultiStream` address space,
  registers clones (`SSLP`, `VSCT`), checks `--root-limit` (default 1100; 3003 with
  `dsfcars.asi`) and UID clashes, and writes `dngvehicles.sp` (if under 4 GiB and without
  `--no-archive`, else `dngvehicles.plan.json`). `MultiStream` records paths and byte ranges,
  mapping only the vanilla archive and the current car. Each Unix map can hold a file
  descriptor of its own. This keeps descriptor use bounded even for plan-only merges
  and lint on a full roster (#1310).
- Lint runs in `upvh lint-many` processes that each read the archive/plan shallowly (depth=0
  VEHC stubs, coalesced UID scans, per-car `.children` release): up to `--jobs` processes,
  capped by `free_ram // LINT_RAM` (`LINT_RAM` = 400 MiB, `lint_jobs`).
- With `--gui`, `gui_assets.build` renders every car's garage picture in `--jobs` processes
  (directly from each car's `.chnk` + vanilla `SSIC` when no merged archive is written),
  capped by `free_ram // RENDER_RAM` (`RENDER_RAM` = 400 MiB, `render_jobs`).
- Failed cars are retried once without `--damage`, with `--no-cockpit`, or with
  `--no-forza-sound` where applicable; persistent failures are omitted and listed in
  `batch-report.json`. The default is `--port "--vehicle-buffer --damage"`.
  It enables the plugin's 32 MiB shared vehicle buffer for all three entries
  and 2048-square primary body, cockpit and digital display atlases.
  A build with `--port "--mdxn-limit 0x2C0000 --damage"` keeps the previous
  2.5 MiB read ceiling. An explicit MDXN bound still applies when the plugin
  buffer is selected. A bound below 32 MiB keeps the smaller atlases.
  NONR and draw resource limits are independent of both.
- `uv run dsff game_data prepare` builds `vehiclestats.lua` (via a Lua 5.1 constant-chunk
  evaluator from `ScriptsLuaScripts.fchunk`) and each game's `gamedb.slt`. Every tool reads
  the game folder from `DSF_GAME_DIR`.
- A batch archive is byte-identical to a `port_car` archive with the same cars and IDs
  (verified on `FOR_FocusRS500_10` at 304).

### Conversion speed

Key algorithmic speedups (all bit-exact against the original Python loops, verified by
`tests/test_speed.py`, `tests/test_speed_damage.py`, `tests/test_speed_cockpit.py`):

| Stage (single-car wall time, s) | RX7 | Charger Daytona | Express | Veyron | DBR9 |
| --- | --- | --- | --- | --- | --- |
| total (before -> after first pass) | 148 -> 50 | 154 -> 53 | 455 -> 33 | 119 -> 56 | 473 -> 59 |
| textures (`dsf_materials.prepare`) | 6.1 -> 1.3 | 5.9 -> 1.0 | 3.4 -> 0.7 | 6.0 -> 1.3 | 5.8 -> 0.9 |
| damage, full entry LODs | 35.5 -> 15.1 | 45.8 -> 15.7 | 187 -> 17.6 | 40.1 -> 24.3 | 182 -> 19.0 |
| damage, exterior | 32.0 -> 5.1 | 33.8 -> 6.1 | 249 -> 3.9 | 16.0 -> 5.6 | 200 -> 6.5 |
| damage, interior UV1 | 18.3 -> 1.8 | 7.6 -> 1.6 | - | 3.8 -> 0.0 | 7.3 -> 1.5 |
| cockpit interior | 38.3 -> 10.4 | 41.4 -> 13.0 | - (host's) | 34.5 -> 8.6 | 59.2 -> 16.6 |
| engine sound fit | 4.2 -> 2.9 | 5.2 -> 3.3 | 5.2 -> 3.4 | 5.2 -> 3.2 | 5.3 -> 3.3 |

Follow-up vectorization rounds reduced those further:

- **Damage grid, panel votes & UV1:** `damage.Grid.nearest` visits occupied cells only
  (eliminating 7-minute empty-ring stalls on sparse panels like Express and DBR9).
  `DamagePlan._votes` scores candidates in one numpy pass by ring counts
  (`VOTE_RINGS = (1, 2, 3, 5, 7)`), bringing full-entry damage down to 4–7 s.
  `Grid.nearest_many`, `Uv1Field.lookup_many`, and batched `zone_maps`/`zone_votes` brought
  RX7 UV1 lookups 5.0 -> 1.4 s, crush 2.4 -> 0.9 s, exposed split 1.7 -> 0.6 s.
- **Cockpit & textures:** `cockpit._raster` tiles each part's pixel box into 1–8 px tiles
  with `np.maximum.at`/`np.minimum.at`, bringing `visible_triangles` 4.7–11 s -> 1.2–2.0 s
  and total cockpit 7–14 s -> 3–5 s. `xds.untile`, `xds.decode_rgba`, `gui_assets.untile32`,
  DXT1/DXT5 encoding, mip filtering and `Texturing.render` (summed-area tables) are
  vectorized; decoded Forza atlases and `host_select._carbin_doors` are cached per process.
- **Engine sound:** `wwise_bank.encode_ima_many` iterates block step-index guesses in
  parallel (1.4–1.9 s -> 0.2–0.3 s); `seamless` cut search uses `np.correlate`.
- **Batch scaling:** `upvh lint-many` reads the archive/plan once per process instead of
  quadratically per car (573 cars: 39–73 s vs ~35 min). `car_render.py` (numpy, ~1 s/car)
  reads the archive once per process. Running `--jobs` up to logical CPUs (16 on 8c/16t)
  cut 32-car build wall time from 374 s (8 workers) to 345 s (12) and 323 s (16).

### Job pool

Several agents build and survey concurrently in separate worktrees; without coordination,
parallel builds starved test VM game loads (#70). Every heavy process takes a slot of one
PC-wide pool (`src/dsfforza/build/jobpool.py`): conversion workers, `upvh lint-many`,
garage-picture renderers, `render_compare` (run, diff, rescore), `cockpit_survey`,
`plates_survey` and the door-count memo.

- **Slots.** `%LOCALAPPDATA%\dsfforza\pool\slot-NN.lock` (`DSFFORZA_POOL` overrides; `off`
  disables). A process locks a byte at 1 GiB (keeping holder metadata readable); the OS
  drops the lock on exit, and child workers run in a kill-on-close job object
  (`jobpool.die_with_me`). Grants serialize under `pool.lock`.
- **Size.** One slot per logical CPU (16 here), capped at `gentle.CORES` (2) while
  `out/gentle` exists in this worktree or the main checkout (`gentle.anywhere`). `--jobs`
  is a per-build cap.
- **Fair share.** Waiters queue in `queue/<pid>.lock` by arrival time; freed slots go to
  the longest-waiting process so concurrent builds interleave rather than running serially.
- **VM CPU holds.** Before launching the game, `tools\wsb\run-series.ps1` writes
  `holds\series-<pid>-<time>.json` reserving the VM's vCPUs (4; all CPUs for `-OnHost`).
  The pool withholds that many slots and the CPU gate waits until they are free. The hold
  ends when `events.json` logs `"story world ready"`, `result.json` appears, the deadline
  expires, or the series PID exits.
- **VM RAM holds.** A `-Vm` series writes `holds\ram-<pid>-<time>.json` with the `.vmx`
  path for the whole series (`Wait-RamGate`). The pool reserves `jobpool.VM_RAM` (7.7 GiB)
  less the current working set of that VM's `vmware-vmx.exe` and `mksSandbox.exe`
  (`vm_need`, matching PID via `vmware.log` start time). Process memory is read before
  `GlobalMemoryStatusEx` so allocations between reads are counted twice, never missed.
  `dsff jobpool vm-gate` polls every 10 s up to `-RamGateSeconds` (2700 s). Unheld VMs
  reserve nothing.
- **Inspection:** `uv run dsff jobpool status` lists slots, holders, holds and RAM budget;
  `uv run dsff jobpool watch --out <csv>` logs memory, budget and per-process peaks
  (`<csv>.peaks.json`).

#### RAM

Each slot is taken for a job kind and reserves that kind's measured peak private bytes
(`port_batch.WORKER_RAM`, `LINT_RAM`, `RENDER_RAM`, `DIFF_RAM`, ...). Every slot (a
process's first included) is granted under `pool.lock` only while:

```text
available_ram - busy_slots_growth - held_vms_need - SPARE - earlier_waiters_ram >= job_ram
```

where `available_ram` comes from `GlobalMemoryStatusEx`, `busy_slots_growth` is each busy
slot's reservation minus its process tree's current private working set, `held_vms_need` is
each RAM-held VM's unmet `VM_RAM`, `SPARE` is 3 GiB (`DSFFORZA_POOL_SPARE` overrides), and
`earlier_waiters_ram` prevents later small jobs from starving an earlier queued large job.

**Before #613:** executor workers bypassed the RAM check because `_HELD` was per-process
and empty on first acquire; granted slots reserved nothing after grant time; and
`render_compare diff` used `RENDER_RAM` (1.7 GB) while growing to 3.8–4.4 GB across chunks,
driving host available RAM to 2 MB and paging out both VMs.

#### RAM measured

Peaks measured with `jobpool watch --every 1` (`NtQuerySystemInformation(SystemProcessInformation)`:
`PeakPagefileUsage` and `PeakWorkingSetSize` summed over the job's process tree, MiB;
31.9 GB / 16-thread host). Each constant in `src/dsfforza/build/port_batch.py` is the
kind's highest peak private bytes rounded up to 100 MiB:

| kind | inputs | processes | peak private | peak working set | constant |
| --- | --- | --- | --- | --- | --- |
| conversion worker | 9 heaviest cars `--no-store` (KOE_CCXR_09, AST_V12Zagato_12, CHR_JeepGCSRT8_09, HYU_GenesisCoupeRMR_10, VIP_Viper_13, MER_S65AMG_12, LAM_LP7004_12, FOR_CountrySquire_66, MAZ_RX7_97) and a persistent worker over the 8 heaviest back-to-back (2026-12-15, after streaming `trim_art` occluder chunks, banding large `dash_scene` canvases, sparse mesh blending, and clearing `glass` donor loads / `chnk._ROOTS` / `trim_art` caches between cars) | 9 + 1 | 726 single-car max (KOE 726, FOR 678, AST 676, VIP 560); 725 persistent (268–398 MiB between cars; was 860/859) | 705 persistent | `WORKER_RAM` 800 |
| `upvh lint-many` | 64 cars and all 721 cars of the 721-car roster, `--plan` (2026-12-15, after shallow `merged_view_shallow`, coalesced `_defined_by_shallow`, shallow `VSRT` sound scan, and per-car `.children` release) | 1 | 216 (64 cars), 362 (all 721 cars; was 3036) | — | `LINT_RAM` 400 |
| garage-picture render | 10 largest `.chnk` cars (`POR_16_RSSpyder_08` .. `CHR_JeepGCSRT8_09`, 6.3–6.7 MiB each) via `DirectChunks`, plus 30 diverse roster cars via both `DirectChunks` and a 30-car merged `.sp` archive (2026-12-15, after streaming z-buffer rasterizer and lazy `TEXC` decode) | 1 | 304 (10 largest), 219 (30 diverse direct), 222 (30 diverse merged `.sp`; was 1650, 1627) | 195 direct / 200 merged `.sp` | `RENDER_RAM` 400 |
| `render_compare diff`, 1 car/process | 80 changed cars of #608 (two full-roster builds) | 80 | 1460 to 2805 (5 of 60 >= 2382) | 2053 | `DIFF_RAM` 2900 |
| `render_compare diff`, 1 process for 20 cars | same 20 cars, `--jobs 1` | 1 | 3381 (grew 2.0 -> 3.1 GB) | 2774 | (replaced by `max_tasks_per_child=1`) |
| `render_compare run` | 4 large cars of a roster build | 1 | 1123 | 615 | `COMPARE_RAM` 1200 |
| `render_compare rescore` | 12-car run | 2 | 736 | 235 | `RESCORE_RAM` 800 |
| door-count memo | `port_batch plan --roster`, empty memo (716 carbins) | 16 | 1153 | 654 | `MEMO_RAM` 1200 |
| `cockpit_survey` | 6 largest cars + 8 roster cars | 4 | 711 | 212 | `COCKPIT_SURVEY_RAM` 800 |
| `plates_survey` | 12-car build | 1 | 1172 | 673 | `PLATES_SURVEY_RAM` 1200 |

`render_compare diff` runs one car per process (`max_tasks_per_child=1`) and takes its slot
per car (`jobpool.on_slot`), not in the worker initializer: CPython 3.13 spawns a
replacement worker after the final task too, and shutdown would otherwise deadlock waiting
on a held pool (#619; `test_one_task_processes_take_slots_per_task_and_shut_down_under_a_hold`).

#### The floor and the wait

- **Floor:** while a series holds a VM, host available RAM stays above `SPARE` (3 GiB) +
  unmet `VM_RAM` (7.7 GiB while off -> 10.7 GiB; 3 GiB once up and in game, as `vmware-vmx`
  7.0–7.2 GB + `mksSandbox` 0.5 GB are then in used RAM). `SPARE` = 3 GiB is a policy
  choice matching idle host app variance (24–27 GB available; `in-game-tests.md`, "Host cost").
- **RAM gate wait:** bounded by the longest single item running when the hold begins
  (conversion worker up to `WORKER_TIMEOUT`, ~1–12 s for long-lived pool steps; capped by
  `-RamGateSeconds` 2700 s). Checked under concurrent 60-car `render_compare diff --jobs 16`
  + 12-car `--no-store` build against a 10.7 GB VM RAM hold floor: host available RAM never
  fell below 16.8 GB, max 6 slots busy, 0 failures.

#### Yielding between items (#618)

Previously, long-lived pool workers (garage pictures, `render_compare run`/`rescore`,
`cockpit_survey`, `plates_survey`, `lamp_audit`, `decal_audit`, `memo`) held their slot and
OS RAM for the whole step (up to ~33 min for full-roster garage pictures). Measured per-process
spawn + import costs on Windows (2026-12-21, 16-thread host):

| kind | spawn + import / init | notes |
| --- | --- | --- |
| bare `ProcessPoolExecutor` respawn | 0.166 s (first 0.147 s) | CPython 3.13 spawn |
| garage pictures (`gui_assets._start_render_process`) | 0.385 s respawn (in-proc init 2.9 ms; `import gui_assets` 0.251 s; backdrop 512 KiB + template 128 KiB) | ~38% overhead if respawned every ~1 s picture |
| `render_compare` / `cockpit_survey` / `plates_survey` / `memo` / `decal_audit` / `lamp_audit` | 0.169–0.384 s per fresh process | large relative overhead on sub-second items (`memo`, `rescore`, surveys) |

Because unconditional `max_tasks_per_child=1` would add 17–38% overhead on fast items,
`jobpool.executor` returns `jobpool.PoolExecutor`, which keeps workers persistent with **zero
respawn overhead** whenever no hold blocks them:

- **Fast check between items (`jobpool.should_yield`):** after each task, a worker checks
  whether `holds/` contains any hold file (a single `os.scandir`, no lock). When holds exist,
  it returns `True` only if an active VM RAM hold cannot pass `vm_gate` (`budget(..., vm_holds,
  spare())["headroom"] < 0`) or active CPU holds put `capacity()` below busy slots.
- **Process exit & RAM release:** when `should_yield()` is `True`, the worker releases its
  slot and exits cleanly so Windows immediately reclaims its OS working set; remaining items
  pause without spawning replacement workers until `_can_grant()` allows a slot (and never
  spawn a replacement after the last task, preserving #619's clean shutdown).
- **Per-item granularity:** `render_compare` (`run` and `rescore`) and `lamp_audit` submit
  one car per task instead of one monolithic chunk per worker, `plates_survey` uses
  `jobpool.executor` + `as_completed` instead of `mp_pool`, and `cockpit_survey` uses
  `jobpool.executor` for multi-car `--jobs 1` runs as well. Garage pictures (`_Renders`),
  `vanilla_backdrop_with_coverage`, `decal_audit`, and `builder_version.Memo.fill` (`memo`,
  `chunksize=4`) already submit per-item / small-chunk tasks to `jobpool.executor`.

#### Small PCs (#654)

On an 8 GB PC, `SPARE` (3 GiB) + a large job (`LINT_RAM` 3.1 GiB, `DIFF_RAM` 2.9 GiB,
`RENDER_RAM` 1.7 GiB, or the old 3.2 GiB `WORKER_RAM` before the Dec 2026 worker memory
reduction) can exceed available RAM even with nothing running, previously stalling
`dsff install` indefinitely with a misleading "every slot is busy" log.

- **The exception:** `try_acquire` grants a slot past the budget when **no slot is busy**,
  **nobody waits ahead** (`_ahead`), and **no RAM hold is active**. The granted slot still
  reserves its peak, so at most one job runs at a time past the budget (never one per
  process). `run-series.ps1`'s RAM gate counts such a job in its "growing" term until done.
- **Visibility:** `try_acquire(why=...)` and `jobpool.wait_text` report why a job waits or
  proceeds one-at-a-time past budget; `port_batch.run_workers` emits `pool_wait` to the
  install display and logs. `SPARE` stays 3 GiB (`DSFFORZA_POOL_SPARE` overrides).

### Reuse

```sh
uv run dsff port_batch build --out out/all2 --list roster.txt --reuse out/all --jobs 8 --gui
```

`--reuse DIR` hard-links a car's work outputs (`work/<media>.chnk`, report, job, log,
`sound/<media>/`) from an earlier build instead of converting again. `dsff install` passes
the last finished build and any interrupted one.

**The rule** (`src/dsfforza/build/builder_version.py`, #634, #635; replaced path-sensitive
`fingerprint.py` of #588/#636). A built car is reused when `work/<media>.job.json` matches:

- **builder version**: release `VERSION` or git commit. Uncommitted changes to converter
  inputs (`src/`, `research/vehicles.tsv`, `research/forza-roster.tsv`, `tools/accel/`,
  `pyproject.toml`, `uv.lock`, `.python-version`) mark it `+dirty`, disabling all reuse and
  car-store reads/writes. A stale or unverified accelerator disables reuse too.
  A locally rebuilt library may still run after its source edits are restored.
  The check covers the loaded library and the candidates a new worker can load.
- **media** and requested `--port` options;
- **own source**: disc identity (`FH1`, `FM4 disc 1`, from `default.xex`) and path on disc,
  or DLC pack name — never the host file path or filename.

**ID-neutral chunks (#635):** resource UIDs (`uid_prefix("renew"|"geometry", "<game>:<media>")`)
and Wwise engine-sound namespaces (`engine_sound.car_namespace(game, media)`: 23-bit FNV-1
namespace from `dsfforza_<game>_<media>` with 9 local bits, 512 slots per bank) are seeded
from the car's identity, not its build-time spool ID. Only the four `clone_vehicle.ID_FIELDS`
(`VSVH+0`, `VO3D+0`, `SPID+0`, `UPVH+0x14`) in VEHC 0 hold the build ID, and merge
(`port_batch.register_cars` via `new_id`) and `dsfcars.asi` (`pkg_set_ids`) rewrite them to
the target ID. So a car built under any ID is reused from `--reuse`, `--resume` or the car
store under any other ID (e.g. a 5-car build at IDs 1..5 taking full-roster store entries).
Both resource/part UID clashes and Forza Wwise sound ID clashes are checked at merge
(`port_car.uid_clashes`, `port_car.sound_clashes`) and by `car_manager` on `install` and
`verify`.

**ID stability across discs and packs:** `assign_ids` consumes the ID of an unbuildable
listed car (and `--fm4-dlc-cars` inserts placeholders via `dlc_slots` for missing packs of
`tools/batches/fm4-dlc.txt`), so adding discs or DLC packs later keeps existing cars' IDs
unchanged and reusable. Year and `games_available` refresh from the current discs
(`port_batch.refresh_entry`).

**Verification and repeatability (#84, #133):** `--verify-reuse N` (default 2 with `--reuse`,
0 for store-only hits) re-converts N random reused cars into `work/verify/` and stops
(`--verify-mismatch stop`, developer default) or re-converts all cars reused from that build
(`--verify-mismatch rebuild`, `dsff install` default, #133) on mismatch. `port_batch` runs
workers with `OPENBLAS_NUM_THREADS=1` (`WORKER_ENV`), fixing most non-determinism on
`BMW_Z4_11`, though small DXTC/vertex-position byte differences can still occur occasionally
(e.g. `AST_DB9_05`, #84).

Verified across 7 mixed disc/DLC cars: adding discs/packs or moving/renaming ISOs and DLC
files reused 100% of previously built cars (`--verify-reuse` identical); a new commit
rebuilt all 7.

### Pack reuse

The pack step (`port_batch.finish`: merge, lint, manifest/Lua, garage pictures, HUD badges,
fonts, locale) took ~13 min on the full roster even when every car was reused (#100).
`src/dsfforza/build/pack_reuse.py` (`--no-pack-reuse` disables) records `<build>/pack/pack.json`:
pack settings, builder version, per-car chunk keys (SHA-256 cached by file ID/size/mtime),
lint results + cross-vehicle dependencies, garage-picture keys, and drawn nameplate/logo
images (`pack/images/`).

- **Whole pack unchanged:** hard-links the archive, copies `gui/`, rewrites manifest/Lua.
- **Some cars changed:** re-merges all cars (15–20 s via bisected `MultiStream` and
  single-pass `chnk.write_chunk`), re-lints only changed cars plus any car `near` them in
  sound-bank IDs or referencing a UID a changed car defines (`lint-many --facts`), re-renders
  only changed garage pictures, reuses unchanged nameplates/logos (drawing chrome nameplates
  was ~500 s of the 679 s full GUI step), and rebuilds `Fonts.fchunk`, `gui.sp`, locale files
  and `hud.lua`.
- **Check:** `--verify-pack` makes a full pack in `pack-verify/` and compares every file
  (`port_batch.compare_packs`; `tests/test_pack_reuse.py`).

Measured on the 573-car full roster (`--jobs 4 --gui --wide-glyphs --id-policy asi
--root-limit 3003`):

| Run | Before | After |
| --- | --- | --- |
| full pack (no earlier record) | 810 s (merge 80, lint 38, GUI 679) | 819 s (merge 15, lint 77, GUI 707) |
| nothing changed, same folder | 810 s | 10 s |
| nothing changed, another folder (as `dsff install`) | 810 s | 13 s |
| 1 car changed | 810 s | 78 s (merge 18, lint 10, GUI 37) |
| 50 cars changed | 810 s | 117 s (merge 20, lint 15, GUI 67) |

### Car store

`src/dsfforza/build/carstore.py` (`%LOCALAPPDATA%\dsfforza\store`; `DSFFORZA_STORE`
overrides, `off` or `--no-store` disables; on in git checkouts, off in player copies)
shares converted cars, garage pictures and GUI images across all worktrees using the
`builder_version.car_key` rule (no paths).

- Files >= 1 MiB are hard-linked; smaller files copied.
- Checked after `--reuse` builds; disabled on `+dirty` trees or if checkout HEAD changed
  during the build.
- Eviction: capped at `DSFFORZA_STORE_GB` (default 25 GiB), LRU-evicted down to 90% after
  each build (`Store.evict`).
- CLI: `uv run dsff carstore status | seed <build> ... | evict [--cap-gb N]`.

### Checking a converter change

Build about five cars the change should touch and a few it shouldn't, with the same command
before and after (so they get the same IDs), and compare them:

```sh
# in a worktree of master: the before (store hits when someone built these cars at that commit)
uv run dsff port_batch build --out out/before --car A --car B ... --gui --packages --jobs 2
# in your worktree, the change committed
uv run dsff port_batch build --out out/after --car A --car B ... --gui --packages --jobs 2
uv run dsff render_compare diff --before <master worktree>/out/before --after out/after --out out/rc/<topic>
```

### Builds past 4 GiB

A CHNK's `total_size` and every entry offset are `u32` (`chnk.SIZE_LIMIT` = 4 GiB - 1). The
573 disc cars + 148 FM4 DLC cars (#499) lay out to 4.16 GiB (0.45 GiB vanilla + 3.71 GiB
cars). Players install car packages (#485), which never read a merged archive; only in-game
tests (`run-series.ps1 -Archives`) do.

`register_cars` lays the archive out before writing. Past the limit (or with `--no-archive`),
it writes no `dngvehicles.sp` (removing any earlier one) and downstream steps run without it:

- **lint:** `<build>/dngvehicles.plan.json` records the merge; `upvh lint-many --plan`
  rebuilds the merged root in memory (`port_batch.merged_view`) with identical cross-vehicle
  checks.
- **garage pictures:** `port_batch.Shards` writes temporary sub-4 GiB archives
  (`<build>/shards/`) of vanilla + cars to render, removing them after the GUI step.
- **packages:** `dsfcar.pack` reads `work/<media>.chnk`, the manifest and pack images
  directly.

Measured on 721 cars (573 disc + 148 FM4 DLC, `--gui --packages --wide-glyphs --id-policy
asi --root-limit 3003`): merge laid out 4.16 GiB in 18 s, plan lint 81 s (721/721 ok), two
render shards (690 cars 4.00 GiB + 31 cars 0.61 GiB), GUI 300 s, 721 packages. Every member
(`car.sp`, `picture.dds`, `badge.png`, `plate.png`, `car.json`) of the 573 shared packages
was byte-identical across archive, `--no-archive`, and 721-car builds.

## Full-roster capacity and resource arena

Historical full-roster build with the stock read buffer (`uv run dsff port_batch build --list tools/batches/all.txt --gui
--wide-glyphs --id-policy asi --root-limit 3003 --packages --out out/final --jobs 8`): 573
of 573 disc cars built and linted clean (plus 148 FM4 DLC cars -> 721 total with
`--fm4-dlc-cars`).

| Limit | Needed (573 disc / 721 w/ DLC) | Room | Verdict |
| --- | --- | --- | --- |
| Model IDs (`--id-policy asi`) | 573 (1..61, 92 gaps, 304..725) / 721 | 849 free IDs below 1000 | fits |
| Root entries in `dngvehicles.sp` | 2,172 / 2,616 | 16,384 with `[archive]` (`--root-limit 3003`) | fits |
| Archive size | 2.64–3.06 GiB (573) / 4.16 GiB (721) | 4 GiB single file; unlimited with car packages | packages required past 4 GiB |
| Per-car size (3 VEHC) | median 3.96 MiB, max 5.25 MiB (`KOE_CCXR_09`), min 1.81 MiB (`AUD_A4Avant_04`) | no per-car cap besides MDXN | fits |
| MDXN per entry | largest `0x205800` (`MAS_15_MC12_05`) | `--mdxn-limit 0x2C0000` (74%) | fits |
| Resource hash arena (45,000 nodes) | bounded by resident vehicles, not archive size | free list (below) | not a roster limit |
| Garage maker groups | 92–112 groups | 120 groups of up to 1000 cars (`[garage]`) | fits |
| HUD glyphs | 16-bit codes `0x100..0xD7FF` (`--wide-glyphs`) | ~800 plates in 4 pages | fits (with `[hud]` blank-text patch) |
| `gui.sp` pictures | 573 / 721 (1 SPOI each; 923 vanilla) | 16,384 with `[archive]` (`car_gui` passes 16384) | fits |

**Resource hash arena (confirmed-static):**

- `ResourceHashPool_Acquire` (`0x00BAED90`) takes a node from the free list at owner
  `+0x127AC0` first, bumping the arena pointer (`+0x127AC4`) only when empty.
- `ResourceManager_ReleaseHandlePair` (`0x00BAECA0`) drops a holder's reference count and at
  zero calls `ResourceHashPool_Remove` (`0x00BAEEA0`), unlinking the node and pushing it
  back onto the free list.
- The handle-ID pool beside it (`0x32DF` = 13,023 `u16` IDs at `+0x157ACC`) is also a free
  list and behaves the same way.
- So the 45,000 nodes bound only resources resident at once (35 + 2 + 2 vehicle slots plus
  the world), not the number of distinct cars ever spooled.

**Full-roster fixes that brought 573/573 to clean build and lint:**

| PR | Cause | Scope | Result |
| --- | --- | --- | --- |
| `#33` | carbin parser: empty sections (`FLT_MAX` bounds), skinned section tails, bad start offsets | `FIA_595_68` + 102 wheel carbins | 103 newly parse across 1,665 carbins |
| `#35` | no `wheel` section in main carbin | 8 cars | wheel read from `wheela` (Minis) or wheel-archive carbin |
| `#32` | only colour variants of `nodamage.xds` | 2 cars | `CHE_CamaroZ28_79`, `PON_TransAm_73` build |
| `#36` | interior glass lint on stub and open/lamp-only cockpits | 14 lint | 573/573 lint ok |
| `#37` | `*_ET.xml` on the other game's disc or base model | 6 cars | Forza engine sound on 571/573 (EVs Volt & Leaf use `NA.fsb`, keep host) |
| `#38` | clear-lens reflector headlamp detection | 10 cars | 8 get headlamps (2 NASCARs have decal lights) |
| `#34` | `--root-limit` not passed to GUI step | all | `gui.sp` 1 SPOI per picture |
| `#42` / `#43` / `#44` | maker groups > 20, SPOL cap > 1100, Lua GC crash on large user files | full roster | 19-card scroll window, all pictures show, 0 Lua load faults |

Notable full-roster checks (confirmed-runtime in VM):

- IDs past 304 and past 2 GiB in the archive (`463 KEN_T440_12`, `705 VOL_242Turbo_83`,
  `724 VW_TouaregR50_08`, `725 WIE_GTMF5_10`, `382 FIA_595_68`) spool, drive and render
  chase and cockpit views; low-roof cars (`BEN_7_Speed8_03`, `DOD_ChallengerHemi_70`,
  `ACU_NSX_05`, `TOY_2000GT_69`, `BUS_TOUR_12`) show no head through the roof (`driver_survey`
  median headroom 18.1 cm; anchor error 0.0 cm).
- World-load crash in the deferred UID list was traced to `dsf_enhanced.asi`
  `SkipLegalScreen` (fixed in `dsf_enhanced` `e9c3ba0`; `in-game-tests.md`).
- Post-install GUI fixes (`gui-assets.md`): 16-bit glyph blank-text check patch in
  `dsfcars.asi`, maker list logos via `Locale/<lang>/global.fchunk` string IDs, and
  calibrated garage-picture tone.

## Installer safety and current install path

`tools/install.ps1` is a thin PowerShell shim over `src/dsfforza/build/install_ops.py`
(invoked by `uv run dsff install` or `.\tools\install.ps1 -GamePath $env:DSF_GAME_DIR
-Build <folder> [-WriteProfile] [-Force]`). Car packages are the only install mode
(`car-packages.md`, "Packages only"): `dsfcars.asi` is always installed with
`[archive] packages=1`, and no vanilla game archive or GUI file is overwritten.

Resumable install/uninstall invariants:

- **Atomic manifest progress:** `install.json` (`state: installing` -> `installed` ->
  `uninstalled`) is rewritten atomically (`.tmp` + move) before and after every file.
  Uninstall marks each entry `done` as handled and treats files already matching their
  original SHA-256 as restored even if a backup is missing.
- **Locked backups:** deletion retries with backoff and warns on still-locked files rather
  than aborting recovery; reinstall reuses matching leftover backups.
- **Safety checks:** refuses foreign `bootstrap.lua` without `-Force`, verifies the build's
  packages and plugin capabilities before modifying the game folder, and keeps user-edited
  files on uninstall.
- **`-WriteProfile`:** sets `register.writeProfile = true` in `config.lua` (default in
  `dsff install` unless `--no-write-profile`). IDs 0..303 are recorded in `autosave.dat`'s
  304-slot lists (overflowing to `dsfcars-garage.dat` if full); IDs 304..999 are recorded in
  `dsfcars-garage.dat` next to `autosave.dat`. Without `-WriteProfile`, cars show in the
  garage as unowned and can still be possessed via Shift in traffic.

## Builder & installer speedup measurements (2026-12-21, ABI v15)

Measured on the 8-car benchmark set (`VW_Beetle_04`, `VIP_Viper_13`, `BMW_M3GTR_05`,
`POR_Panamera_10`, `FER_F40_87`, `LAM_LP7004_12`, `PAG_ZondaR_10`, `TOY_6_Supra_05`) with
`--no-store --no-pack-reuse --no-archive --gui --packages --wide-glyphs --id-policy asi
--root-limit 3003 --jobs 8`, comparing base `79670ec9` (ABI v14) vs ABI v15:

| Phase / Benchmark | Before (ABI v14) | After (ABI v15) | Speedup | Parity |
| --- | ---: | ---: | ---: | --- |
| `gui_assets.build` (8 cars, 1 thread) | 19.87 s | 4.71 s | **4.22x** | 15/15 files byte-identical |
| `gui` phase (8-car batch) | 9.6 s | 3.0 s | **3.20x** | 15/15 files byte-identical |
| `dsfcar.pack` (8 cars, standalone) | 4.09 s | 1.80 s | **2.27x** | 7/8 exact (1-ULP UPVH on `LAM_LP7004_12`) |
| `packages_s` phase (8-car batch) | 2.8 s | 1.1 s | **2.55x** | `DEFLATE_LEVEL = 6` preserved |
| `install_ops._install_car_packages` (8 cars) | 2.66 s | 0.216 s | **12.3x** | identical staging & rollback |
| Single-car convert: `VW_Beetle_04` | 5.35 s | 3.53 s | **1.51x** | `.chnk` byte-identical |
| Single-car convert: `POR_Panamera_10` | 12.69 s | 8.35 s | **1.52x** | `.chnk` byte-identical (`forza_gr2` 2.61 s -> <0.01 s) |
| Single-car convert: `BMW_M3GTR_05` | 8.20 s | 6.27 s | **1.31x** | `.chnk` byte-identical |
| Single-car convert: `VIP_Viper_13` | 11.60 s | 9.14 s | **1.27x** | `.chnk` byte-identical |
| `render_compare diff` (8 cars) | — | 0 drawn differently | — | 7 unchanged, 1 alike (`LAM_LP7004_12` `0.716 -> 0.716`) |

What drove each speedup:

- **ABI v15 C++17 kernels** (`tools/accel/`, native MSVC x64 + portable WASM SIMD128):
  `dsff_emblem_cluster_3d`, `dsff_emblem_rasterize`, `dsff_car_render_shade_studio`,
  `dsff_car_render_opaque[_alpha]` scanline/early-z optimizations, `dsff_paint_solve`,
  `dsff_gr2_deltas`, 8-wide AVX2 `ONode`/`LeafOct` BVH in `body_sky` (and 4-wide `LeafQuad`
  in `any_hit_ray`), 8-slot `TurnBvh` LRU + 4-wide float32 `TurnQNode`/`TurnLeaf` in `wheels`,
  `trim_art` AVX2 + `DIV_TBL`, `visibility` deferred divides + SSE2, and `dash` EDRAM/2x2
  downsample/border-inward box/SSE2 RPM diff skip.
- **Pack, install, store & batch pool**: parallel `dsfcar.pack` via `ThreadPoolExecutor`
  for small batches, single-pass `inspect_car_sp` UID/sound extraction + `read_for_install`,
  parallel `install_ops` staging and backup cleanup, `Store.items()` parallel scan,
  `<cache>/fm4/pack-info.json` persistent DLC index, `WORKER_RECYCLE_JOBS` 15 -> 64,
  `threading.Event` worker wakeup, and `Slot.relabel()` / `jobpool.can_reuse()`.
- **Projected 721-car desktop `[pack] + [install]`**: drops from ~442 s (`gui` 187 s +
  `packages` 38 s + `install` 191 s + `lint` 26 s) to ~100–115 s (**~4x faster**). Remaining
  single-car `[build]` convert hot spots (~50–55% on heavy cars like `VIP_Viper_13`) live in
  `convert/dsf_materials.py`, `convert/damage/`, `convert/forza2dsf/`, `convert/cockpit/`,
  and `convert/digital_dash.py` (untouched here to avoid conflicts with concurrent PRs).

## Builder & web builder speedup measurements (2026-12-22, ABI v16)

Interleaved A/B benchmarks on the same host (`A = master 3e97354f` pre-#933, ABI v15 vs
`B = ABI v16` rebased onto `6ef30c55`; `#933` touched 2,048-package support, not converter
hot paths), Idle priority, `OPENBLAS_NUM_THREADS=1`, reporting means and bests across
interleaved rounds to cancel background CPU variance:

| Benchmark | ABI v15 mean (best) | ABI v16 mean (best) | Speedup | Parity |
| --- | ---: | ---: | ---: | --- |
| Single-car warm convert (`--jobs 1`, 2 A/B rounds): `VW_Beetle_04` | 3.63 s CPU (3.33 s) | **2.51 s** (2.48 s) | **1.45x CPU / 1.47x wall** | `.chnk` byte-identical |
| Single-car warm convert: `VIP_Viper_13` | 9.20 s CPU (8.86 s) | **5.95 s** (5.75 s) | **1.54x CPU / 1.51x wall** | `.chnk` byte-identical |
| Single-car warm convert: `BMW_M3GTR_05` | 7.08 s CPU (6.14 s) | **4.48 s** (4.33 s) | **1.58x CPU / 1.59x wall** | `.chnk` byte-identical |
| Single-car warm convert: `POR_Panamera_10` | 7.83 s CPU (7.48 s) | **5.98 s** (5.53 s) | **1.31x CPU / 1.33x wall** | `.chnk` byte-identical |
| 4-car single-thread convert sum | 27.73 s CPU (25.81 s) | **18.92 s** (18.41 s) | **1.47x CPU / 1.47x wall** | 4/4 `.chnk` byte-identical |
| `PAG_ZondaR_10` `.chnk` parity check | — | — | — | `.chnk` byte-identical |

What drove the ABI v16 speedup:

- **Ray & AO (`body_sky*`, `calipers.py`, `vertices.py`)**: origin-shared multi-ray packet
  BVH traversal (`uint32_t` active-ray bitmask over 32-ray packets + precomputed per-triangle
  Plücker/MT vectors)
  in 8-wide AVX2 and portable 4-wide SSE2/WASM-SIMD128, 3-axis binned SAH BVH build,
  cached caliper BVH (`dsff_ray_hits_bvh_transformed`), union BVH queries, and O(N) C++
  `dsff_dedup_pos_nrm` — the #1 convert hotspot.
- **Geometry, formats & Wave 1 damage (`geom.cpp`, `carbin_oodle.cpp`, `damage.cpp`,
  `exposed.cpp`, `plates.cpp`, `damage/`, `forza2dsf/geometry.py`, `forza2dsf/wheels.py`,
  `carbin.py`, `oodle1.py`, `forza_gr2.py`, `lights.py`, `exhaust.py`, `plates.py`)**:
  fused `dsff_remap_sub_local`/`multi` + `dsff_encode_sub_vertices` + `dsff_tyre_uvs`
  (**3.2x** faster `geometry.py`), C++ `dsff_carbin_decode_pool`/`indices` and
  `dsff_oodle1_decompress`, bound GR2 rigs, in-process LRU `HostField` + handle cache in
  `damage/host_cache.py`, dense per-subsection `_AssignMap`, `dsff_damage_normal_deltas`,
  `dsff_pin_weights`, `dsff_exposed_zone_votes`, and compact Python wins in `wheels.py`
  (`WheelArches.trees(min_x=...)`, `_rotor_layout` cache, `bisect_right` in `TyreMap.uvs`).
- **Materials, DDS, cockpit, dash & sound (`materials.cpp`, `dds.cpp`, `sound.cpp`,
  `dsf_materials.py`, `decals.py`, `digital_dash.py`, `dash_scene.py`, `cockpit/`,
  `engine_sound.py`, `wwise_bank.py`, `port_car.py`)**: tiled SSE2 `dsff_atlas_render_block`
  eliminating 64–128 MiB 2D int64 summed-area tables, `dsff_wheel_paint_scale_apply`, full
  SSE2/WASM-SIMD128 `dds.cpp` + fused `dsff_dds_encode_mips` (`skip_mip0_alpha` for decals),
  O(1) scene caches + cached `Assets.texture` + `once_keys` QuadCache bypass + ROI-only
  `bar_cells` + vectorized `DigitalPlan.blit`/`fill` in Python, skipping duplicate
  `build_pass` probes in `cockpit/interior.py`, fused `dsff_ima_encode_many`, fast struct
  unpacking in `wwise_bank.py`, and opt-in `--sound-previews`.
- **Glass, CHNK, GUI, lint & batch pack (`glass.cpp`, `car_render.cpp`, `gui.cpp`,
  `glass.py`, `chnk.py`, `upvh.py`, `forza_strings.py`, `gui_assets.py`, `car_render.py`,
  `port_batch.py`, `car_compression.py`, `dsfcar.py`, `car_manager.py`)**: C++ glass donor
  extraction + SSE2 `past`/`lift` batch (**12x** cold `glass_donors`, **31x** per-car
  glass), sparse SSE2 `dsff_image_resize` (**52x**), `ThreadPoolExecutor` for
  `_collect_emblem_plates`, `untile32` via `xds_untile`, Wave 1 `car_render.cpp`
  (**5.1x** `car_render.render` + `dsff_car_render_to_rgba` + bit-exact
  `dsff_fit_vanilla_silhouette`), `MappedStream` / `MultiStream.view_part` + iterative
  `chnk._layout_size`, bulk SQLite `forza_strings`, parallel 3-VEHC `compress_car_sp`
  (bit-identical `DEFLATE_LEVEL = 6`), prewarmed `glass_donors` in `port_batch.warm_caches`,
  and overlapped `lint` + `gui` + `packages`.

### Accelerator ROI and complexity (pruning lessons, 2026-12-22)

An earlier ABI v17 prototype added ~36.4k inserted lines (~22.9k LOC of C++ across 23 files
plus ~2.9k LOC of `_accel.py` glue). Auditing each kernel's real-world wall-time contribution
showed that ~17.1k LOC of those additions (~14.0k LOC of C++ plus `ctypes` glue, Python
plumbing, and parity tests) delivered only ~10–15% of the speedup while dominating
maintenance and SIMD-duplication cost. Pruning those seven areas cut the branch to ~19.3k
inserted lines (ABI v16) while keeping ~85–90% of both desktop and web builder speedups:

| Pruned C++ area | C++ LOC pruned (ins / del) | Typical saving | Why pruned |
| --- | ---: | --- | --- |
| `dash.cpp` (10 new dash kernels) | `+3,229 / -150` | ~0.48 s (digital-dash cars only) | Huge C++ surface for a subset of cars; pure-Python scene/ROI/cache fixes kept most of the win |
| `wheels.cpp` + `wheels_avx2.cpp` (`TurnBvh` copy) | `+2,535 / -187` | ~0.18 s/car | Duplicated AVX2/SSE2 BVH for <200 ms/car; `WheelArches.trees(min_x)` + `_rotor_layout` cache stayed in Python |
| `visibility.cpp` + `visibility_avx2.cpp` | `+2,264 / -206` | ~0.08 s/car | Duplicated AVX2/SSE2 multi-eye rasterizer for <100 ms/car |
| `car_render.cpp` Wave 2 Morton BVH | `+1,873 / -357` | ~0.4 s (one-time cold backdrop) | Wave 1 `car_render.cpp` already gave 5.1x render and bit-exact silhouette fit; Morton BVH only touched a cached cold path |
| `damage.cpp` Wave 2 micro-kernels + `damage_avx2.cpp` | `+1,786 / -112` | ~0.35 s/car | Seven small `ctypes` micro-kernels + Python plumbing on top of Wave 1 `host_cache` / `_AssignMap` / `damage_normal_deltas` / `pin_weights` |
| `trim_art.cpp` + `trim_art_avx2.cpp` (sparse `-inf` Hi-Z) | `+1,581 / -505` | ~0.12 s/car | Complex sparse `-inf` ABI + duplicated AVX2/SSE2 TUs for ~120 ms/car |
| `exposed.cpp` Wave 2 3D SAH BVH | `+738 / -353` | ~0.05 s/car | 740 LOC of 3D SAH BVH + `exposed_zone_map` for ~50 ms/car; Wave 1 `exposed_zone_votes` stayed |

Engineering guidelines for future accelerator work:

- **Profile before porting to C++**; exhaust Python, NumPy, algorithmic, and caching fixes
  first (they have zero ABI/build/WASM surface and are often faster to verify).
- **Require clear ROI** before adding >500 LOC of C++ plus `ctypes` glue: target savings of
  at least ~0.3–0.5 s/car across the whole roster or multi-second batch/prewarm stalls, not
  <150 ms/car micro-kernels or niche one-time cached paths.
- **Avoid duplicating 1,000+ LOC `*_avx2.cpp` vs SSE2/scalar copies** unless a single inner
  loop genuinely dominates wall time (like `body_sky`); prefer one compact portable
  SSE2/WASM-SIMD128 kernel that speeds up both the desktop DLL and the web builder's
  `dsff_accel.so` from a single implementation.
