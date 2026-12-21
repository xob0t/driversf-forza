# Traffic: what decides which cars the player meets

Updated: 2026-12-21

What spawns on the street in free roam, which of it a mod can change, and
how the ported cars get in. This is the ground for the car manager's
traffic settings (design at the end). Evidence tags as elsewhere:
`confirmed-static` (read in data or code), `confirmed-runtime`,
`hypothesis`. Background: `game-lua.md` ("Traffic"), `draw-distance.md`
(spawn distances, traffic counts).

Current defaults remain the vanilla 35 vehicle slots and unchanged ambient
sets (#587). The 41/50/60-slot runs below are historical experiments. The
provider-map fix and the separate model-audio registry are documented under
"Vehicle provider maps and model audio"; a larger default needs validation.

## Summary

| Question | Answer | Evidence |
| --- | --- | --- |
| How many kinds of traffic? | Two. **Ambient traffic** comes from the chapter's traffic set: 15 to 18 models, all kept loaded, about 85 cars within 250 m. **Interesting vehicles (IVs)** are at most 10 other models at once, up to 3 cars of each, spawned 128 to 256 m ahead of the camera. | static (sections 1, 2); runtime census (`draw-distance.md`) |
| Can Lua change the ambient set? | **No.** The sets are AIEX data in `media/san_franciscoAI.fchunk`. Lua picks one by name; `RequestTrafficVehicles` replaces what is loaded but not what spawns. | static (section 1b) |
| Can a port be ambient traffic? | **Yes**, through a patched copy of the AI file that dsfcars.asi's redirect list serves. Weights per road (208 weight tables over 191 model columns) decide each car's model. A port in a vanilla model's column takes its place; a new column takes the share its weights give it. | static (1b); runtime (3b): 9.8 % and 20.9 % as set |
| What limits ambient ports? | The 35 kind-0 spool slots. The set loads unchecked; past the budget the chapter's mission pot is refused and **the load hangs** (no crash). Added ports per story chapter: 1 to 4 (Exposition 11, Epilogue 14); replacing costs nothing. | static; runtime (3b) |
| Can Lua change the IVs? | **Yes.** The engine takes the 17 region lists from Lua (`SetInterestingVehicleRegions`) on every chapter load. Adding, removing or reordering IDs there decides which models it picks. | static (section 2) |
| Which cars can be IVs? | Any model the spooler can load that isn't already loaded: not in the active traffic set, not the player's car, not already an IV, not excluded, and not of vehicle type 6. Package cars qualify. | static (0x007EB970) |
| Do the two kinds share models? | No, by design. The vanilla IV lists and the story traffic sets are disjoint in every chapter but the Epilogue, where 4 models (173, 179, 258, 274) are in both. A pick of one of those is rejected while the set is loaded. | static (data) |
| Which region applies? | The **first** of the 17 regions, in list order, whose circle (x, z) holds the camera. Regions overlap, so the order matters. | static (0x007EC170) |
| How is a model picked? | One draw per try from that region's list, weighted to the **front**: `idx = round(N * (1 - cos(pi * r / 2)))` with r uniform in [0, 1). The first half of a list gets 2/3 of the draws. | static (0x007EB970, 0x0040B110, 0x00866320) |
| How fast? | A try every 39 frames while fewer than the desired slots are active. After each model it requests, it waits **3600 frames** (60 s at 60 Hz) before the next. | static (0x007ECDF0, 0x007EB8F0) |
| Slot count? | `min(10, active + free spool slots)`, recomputed every 39 frames, so `SetDesiredSlotCount` from Lua is overwritten at once. No Lua calls it. | static (0x007EB860, 0x007EB3E0) |
| Limits | 17 regions; **128 IDs per region list, not checked** (#562); 128 excluded IDs, not checked. | static (0x0067D040, 0x007EB560) |

## 1. Ambient traffic (the traffic set)

`game-lua.md` has the format: 59 named sets in the AIEX chunk, each with
up to five frequency lists of 6 to 27 model IDs. Story free roam uses set
"Chapter N" (Exposition, Epilogue by name), frequency 0, switched in
`spooling.isChapterTrafficSpooled`:

1. `InterestingVehicleManager.Enable(false)`, traffic off;
2. wait for `TrafficSpooler.Busy()` to clear;
3. `civilianTraffic.setTrafficSettingsName(set, frequency)`;
4. wait for `TrafficSpooler.AllTrafficVehiclesLoaded()`;
5. the chapter's mission pot, then `InterestingVehicleManager.Enable(true)`.

Every model of the set is loaded before traffic starts, and traffic spawns
only loaded models. In the VM census about 85 cars are within 250 m
(median 86, p10 77, p90 98; `draw-distance.md`). Lua has no call that adds
a model to the set. `civilianTraffic.SetVehicleModelOverride` exists, but
it has no help text and no caller, and its signature is unknown
(`game-lua.md`, "Open").

The story sets (frequency 0, `traffic-sets.tsv`):

| Chapter | Set | Models |
| --- | --- | ---: |
| Exposition | Exposition | 18 |
| 1 to 7 | Chapter N | 18 each |
| Epilogue | Epilogue | 15 |

**So Lua alone can't make a port ambient traffic.** The weights that pick each car's model are in the AI file too. Section 1b decodes them and the way in (a patched copy served by dsfcars.asi's redirect list); section 3b shows it in game.

## 1b. Ambient traffic in Driver.exe (confirmed-static)

Section 1 has the summary; this is the decode.

**Selecting a set.** `civilianTraffic.setTrafficSettingsName` (0x0064D390,
registered by 0x0064DC40) hashes the name (0x00BA6DE0) and calls 0x0076FDF0
on the traffic manager `[Engine + 0x758]`:

1. It finds the progression record by hash (0x0040A780: a 61-bucket hash
   table that the AI loader builds from section 0x118).
2. It stores the hash and frequency at `+0x5CA840` and `+0x5CA844`.
3. It copies the frequency's u16 IDs from section 0x120 (`[AI + 0x124]`) into
   a **40-entry stack buffer, with no bound**.
4. It passes the list to **0x005A79F0, the spooler's traffic list**.

0x005A79F0 copies the list to spooler `+0x000`. Room is 50 u32 with the
count at `+0xC8`, and there is no bound here either. It then runs 0x005A7490:

- every listed model not yet loaded is requested (0x0059DB40, 0x0059DB60);
- every model of the old list that isn't in the new one is released;
- the resident traffic models are kept in the list at `+0x330`.

`TrafficSpooler.RequestTrafficVehicles(t)` (0x0066E560) calls the same
0x005A79F0, so from Lua it **replaces** the traffic spool list. It changes
what is loaded, not what spawns (below).

**Picking a car's model.** The traffic system spawns a car (0x0077ADA0) with
the model from 0x00916870:

```c
if (manager->model_override != -1) return manager->model_override;   // +0x5CA9F0
rng.seed(vehicle_seed);                    // per carrier: the same car in the same place
x = rng() * range->total;                  // range = {u32 start, u32 count, f32 total}
for (i = range->start; i < range->start + range->count; i++)
    if ((x -= pairs[i].weight) < 0) return pairs[i].model;   // pairs: {u32 model, f32 weight}
return 0;
```

`SetVehicleModelOverride(id)` (0x0064D920) sets that override, so it turns
**every** traffic car into one model, and `ResetVehicleModelOverride` puts it
back. It is no use for a mix.

**Which weights a road uses** (0x0077DA40, 0x00916510): a road segment's
record for the active set is section 0x128 entry `(set.index & 0xFF) +
road.u16[+8]`, 0x14 bytes. Byte `+0x0D + frequency` of it is the range index
(section 0x158). The ranges point into section 0x160's `{model, weight}` pairs
(`[0x016DA940]`, set by the AI loader 0x0040A7C0 from `AI + 0x164`).

**The data** (`media/san_franciscoAI.fchunk`, `AIRT` → `NONR` → `AIEX`,
`AIRF`; AIRF is route-finding data, floats; scratch script `aipatch.py`):

| Section | Count | Record | Meaning |
| --- | ---: | --- | --- |
| 0x118 | 59 | 28 B: hash, start[5], count[5], index | progressions (sets) |
| 0x120 | 1369 | u16 | each set's spool list per frequency |
| 0x128 | 18821 = 59 × 319 | 0x14 B | per (road, set): byte `0x0D + f` = range |
| 0x158 | 208 | {start, count, f32 total} | weight ranges |
| 0x160 | 39728 = 208 × 191 | {u32 model, f32 weight} | 191 model columns, the same in every range |

- **The non-zero models of a set's roads are exactly its spool list.** This
  holds for every set and frequency checked (Exposition, Chapters 1 and 7,
  Epilogue, Challenge traffic f0 to f3; `aipatch.py` checks all of them).
  So the spool list says what is loaded, and the weights say what spawns
  on which road, by district.
- Chapter 7's roads use 16 different ranges, the Epilogue's one. 62 of the
  191 columns have zero weight everywhere: IDs 1, 5, 9, 12, 21, ... 303, a
  model list from development.
- **Ranges are shared.** 82 of the 149 ranges in use belong to more than one
  set. A story set mostly shares with its own mission and chase variants:
  Chapter 7 with 9CB17769, Chapter 3 with Challenge traffic heavy, Chapter 4
  f1, Chase traffic 3 and two unnamed sets, Chapters 6 and Epilogue with none.
  A weight change in a range affects every set that uses it, so a model given
  weight there must join each of those sets' spool lists.
- Range indices are bytes: 208 of 256 are used, so at most 48 ranges can be
  cloned to make a change apply to one set only.

**The budget: kind-0 spool slots.**

- `TrafficSpooler.GetMaxSpooledVehicles()` (0x0066E480 → 0x0059C5C0 →
  0x005A0AD0) is the SSLP header byte `+0x18 + kind`: 35 for kind 0 in the
  vanilla archive.
- A mission or IV request (0x005A6FD0) is refused when `traffic + mission +
  pending + 1 ≥ max`.
- **The traffic list is not checked.** 0x005A7490 requests every model of
  the set. 0x0059D740 takes a free request handler from the pool at
  `+0x6FDA0` and calls through it without a NULL check (`(*piVar13 + 0x44)`
  with `piVar13 = 0`), so a request with no free handler would read address
  0 (hypothesis until a run shows it).
- Every resident model is one kind-0 slot: the traffic set's 15 to 18, the
  IVs (`min(10, active + free)`), the mission pots and the player's car. A
  port that **replaces** a set model keeps the count. A port **added** to a
  set takes one slot, first from the IVs, whose desired count follows the
  free slots.
- Per model, ports fit the slot. A kind-0 entry's NONR has to fit 0x6D000
  (ports: 0x58D10). Ports' kind-0 VEHC are 1.59 MB median and 2.11 MB at the
  most, against 1.31 to 1.57 MB for the Chapter 7 set's models (25.6 MB for
  all 18). All are below the 2.5 MB static spool buffer. Graphics pool slots
  hold about 1800 render objects (`spool-limits.md`), and the ports are
  within vanilla's range.

**Ways in, compared.**

- **Patched copy, served by dsfcars.asi's redirect list (chosen).** The car
  manager writes `dsfcars\traffic\san_franciscoAI.fchunk` (originally prototyped under
  `dsfcars\generated\`) from the game's
  current file, as it writes gui.sp, and lists it in `redirect.txt`. The
  plugin's redirect is generic for any file opened through the file layer
  (FUN_00857370 → CreateFileA at 0x0085AC1E; `mod_archive.cpp`), so no
  plugin code changes. With the plugin off the game reads its own file,
  which matches #511 (no packages, no ports). The patch is plain data, with
  everything checked offline and a self-check that no set weights a model it
  doesn't load. It takes effect at the next game start.
- **Runtime patch of the loaded tables.** The plugin would hook 0x0040A7C0
  or 0x0076FDF0, rebuild the pairs and spool lists in memory, and repoint
  `[0x016DA940]` and `[AI + 0x124]`. Same data work, plus hooks, plus the
  plugin parsing the settings. Its one gain is rotating ports per session
  without rewriting the file, and that can come later.
- **Lua.** `RequestTrafficVehicles` replaces the spool list, but the
  weights stay as they are, so the added models would load and never spawn.
  `SetVehicleModelOverride` makes all traffic one model. Neither does it.

**Writing the copy.** The grown tables (spool IDs, pairs) go past the old end
of AIEX, and only their directory entries change, so no other byte inside
AIEX moves. AIEX grows by a multiple of 0x800. The fields after it shift by
that much:

- the AIEX size;
- the AIRF offset;
- the NONR CHNK total and its entry size in AIRT;
- the AIRT total and its entry size in the file;
- the file total.

The repo's generic CHNK writer is not byte-exact on this file: it aligns the
NONR total to 0x431300 and moves NONR's name. So the copy edits the fields in
place instead.

## 2. Interesting vehicles (confirmed-static)

### Lua bindings

`InterestingVehicleManager`'s function table is at 0x00E12C40 (name, C
function, 0, help). The manager object is `[Engine + 0x6D8]`.

| Lua | C | What it does |
| --- | --- | --- |
| `Enable(b)` | 0x0067CDF0 → 0x007EC220 | `+0x29B0 = b`; off also clears the active slots (0x007EBEE0) |
| `IsEnabled()` | 0x0067CE50 → 0x007EB390 | `+0x29B0` |
| `ChooseDesiredSlotCount()` | 0x0067CE90 → 0x007EB860 | `+0x29A8 = min(10, active + free spool slots)` |
| `SetDesiredSlotCount(n)` | 0x0067CEC0 → 0x007EB3E0 | `+0x29A8 = min(n, 10)`; overwritten by the next update |
| `GetDesiredSlotCount()` | 0x0067CF10 → 0x007EB400 | `+0x29A8` |
| `SetMin/MaxSpawnDistance(m)` | 0x0067CF50, 0x0067CFB0 | `+0x29A0` (128 m), `+0x29A4` (256 m) |
| `ClearVehicles()` | 0x0067D010 → 0x007EBEE0 | releases the active slots |
| `SetInterestingVehicleRegions(t)` | 0x0067D040 | below |
| `ExcludeVehicles(t)` | 0x0067D1E0 → 0x007EB560 | list at `+0x274C`, count `+0x294C` |

**SetInterestingVehicleRegions (0x0067D040).**

- It clears the old regions (0x007EBFF0) and reads up to 17 tables (`cmp edi, 0x11`).
- It reads each table's `position`, `radius` and `vehicleList` into a stack `{u32 ids[128]; u32 count}`.
- It calls 0x007EC880, then 0x007EB860 (slot count).
- **The list loop has no length bound.** Its test is `cmp edi, 0x80` at 0x0067D150, but `edi` is the region counter. The 129th ID lands on `count`. What follows is in #562.

0x007EC880 drops IDs whose vehicle info (0x0086C5B0, `+2`) is type 6. It
stores the region as a 0x21C-byte record at `+0x0C + n * 0x21C`:

```text
+0x000  position (4 floats), radius, debug marker
+0x018  u32 ids[128]
+0x218  u32 count
```

The region count is at `+0x23E8`, so 17 records fit exactly. Every chapter
gives 17.

**ExcludeVehicles (0x0067D1E0).** It copies a list into the same 128-entry
buffer, again without a bound. The manager's list holds 128 too. The game
calls it only for missions that have an `excludedInterestingVehicles` entry
(`instancefunctions.lua`), and clears it with an empty list when the mission
ends. A mod that excluded models this way would lose them at the next
mission. Editing the region lists doesn't have that problem: they come back
with every chapter load.

### The update (0x007ECDF0, called from the engine update at 0x00538714)

While enabled, the manager decrements a counter each call and works every
39th call (`+0x2998 = 0x26`):

1. **Region** (0x007EC170): it walks the records in order and takes the
   first whose radius² is greater than the squared (x, z) distance to the
   position 0x0059F270 returns (the player's or the camera's; the census
   below computes it from the player's car and agrees). When the region changes, 0x007EC060
   releases the active models that the new region's list doesn't have.
2. **Slots** (0x007EB860): desired = `min(10, active + free spool slots)`.
3. **New model**, if the cooldown `+0x299C` is 0 and active `+0x23F8` <
   desired: 0x007EB970 picks one (below). 0x007EB8F0 asks the spooler for
   it (0x005A7860). On success the cooldown is set to **0xE10 = 3600 calls**,
   and a slot record is created (0x007ECEC0, 0x007ECFB0).
4. **Slots** (0x007ECB40), per slot:
   - state 1, requested: once loaded (0x005A6EA0) it moves to state 2;
   - state 2, live: spawn one more car of the model, if the slot has room
     (3 cars; below) and 0x007EC430 finds a place. A slot moves to state 3
     once a car of it is within 40 m of the view position (0x007EB740,
     0x007A79C0; 1600 = 40²): the player has met it;
   - state 3: the model is released (0x005A78D0); the record is freed once
     its cars are gone.

The cooldown counts calls, so frames. At the VMs' 60 Hz
(`car-packages.md`, "frame time") it is 60 s per new IV model, and a try
every 0.65 s.

**Spawning (0x007EC430).** It takes candidate lane positions from the
traffic system (0x0076F520, buckets of 40 m), keeps those 128 to 256 m from
the camera (`+0x29A0`, `+0x29A4`) and ahead of it (dot product with the view
direction ≥ 0.7, 0x00DE22D0), and picks one at random. The car is made by
0x007EBB20 and handed to a traffic lane carrier (0x00770220). From then on it
drives like ambient traffic.

**Cars per model.** A slot record (0x54 bytes) carries a pool of three
16-byte car nodes (0x007ECEC0: storage from `+0x14` to `+0x44`; 0x007EC240,
0x007EBEE0 walk them as {prev, next, vehicle, marker}). So an IV model has
at most 3 cars at once, and the IVs together at most 30. That is a third of
the ambient count at most, and usually far fewer.

### The pick (0x007EB970)

```c
n   = region->count;
r   = rng();                                   // 0x00866320: lagged Fibonacci, u32 * 2^-32, [0, 1)
f   = sin((r + 1) * pi / 2);                   // 0x0040B110 is sin(x) (cos Taylor series of x - pi/2)
idx = min(n - 1, round(n * (1 - f)));          // = round(n * (1 - cos(pi * r / 2)))
id  = region->ids[idx];
```

`u = 1 - cos(pi * r / 2)` has `P(u < x) = (2 / pi) * acos(1 - x)`. Its
density is infinite at 0 and falls to 2/pi at 1. Index 0 takes
`P(u < 0.5 / n)`, and the last index takes everything from `(n - 1.5) / n`
up. For a list of 20:

| index | 0 | 1 | 2 | 3 | 4 | 9 | 18 | 19 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| P | 0.143 | 0.105 | 0.074 | 0.061 | 0.053 | 0.038 | 0.032 | 0.048 |

Then the pick is **rejected** (the call returns -1, nothing is requested,
and there is no cooldown) when the model:

- is already an active IV (`+0x2744` list);
- is the player's car;
- is on the exclude list;
- is already loaded or requested (0x005A6EA0: the traffic set's models
  `+0x330`, or a loaded spool request with a reference);
- has vehicle type 6.

So once the front of the list is active, the accepted picks move down the
list. There is one region per position, so the region's list order alone
decides the mix.

### What this means for added cars

- **Where in the list a car goes changes how often it comes.**
  `register.lua` appends the ported IDs after the vanilla ones, where the
  weights are lowest (about 0.032 against 0.05 per entry on average in a
  list of 20). Share of the draws for k IDs after n vanilla IDs, before
  rejections:

  | n vanilla | k = 1 | 3 | 6 | 12 | 24 |
  | ---: | ---: | ---: | ---: | ---: | ---: |
  | 9 | 0.10 | 0.19 | 0.29 | 0.41 | 0.53 |
  | 22 | 0.04 | 0.09 | 0.15 | 0.24 | 0.36 |
  | 45 | 0.02 | 0.05 | 0.08 | 0.14 | 0.23 |
  | 86 | 0.01 | 0.03 | 0.05 | 0.08 | 0.14 |

  Spread evenly through the list, each added ID gets about the list's
  average weight, `1 / (n + k)`, like a vanilla entry.
- **A list can't pass 128** (#562). Room left per region is `128 - n`, as
  low as 18 in the Epilogue.
- **A model in no region never comes.** With more than 17 × 24 = 408
  traffic cars, `register.lua`'s spread `(index + k) % m == 0` leaves cars
  out. Of 721 cars, 330 are in no region.

### The vanilla lists (confirmed-static, `ScriptsChapterN.fchunk` `traffic\trafficSpoolingData.lua`)

The 17 centres and radii are the same in every chapter (`game-lua.md`).
List lengths per chapter and region:

| Chapter | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 9 | 10 | 11 | 12 | 13 | 14 | 15 | 16 | 17 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Exposition | 9 | 9 | 2 | 9 | 9 | 5 | 5 | 4 | 6 | 4 | 5 | 3 | 1 | 1 | 4 | 1 | 2 |
| Chapter1 | 22 | 21 | 7 | 23 | 23 | 11 | 13 | 11 | 10 | 10 | 12 | 6 | 1 | 6 | 9 | 5 | 7 |
| Chapter2 | 28 | 27 | 8 | 29 | 29 | 13 | 17 | 14 | 11 | 13 | 16 | 9 | 3 | 9 | 12 | 6 | 9 |
| Chapter3 | 44 | 43 | 9 | 44 | 45 | 19 | 26 | 22 | 18 | 24 | 28 | 13 | 5 | 15 | 19 | 12 | 10 |
| Chapter4 | 52 | 52 | 9 | 51 | 53 | 23 | 28 | 27 | 18 | 30 | 30 | 14 | 8 | 23 | 20 | 17 | 11 |
| Chapter5 | 60 | 61 | 8 | 59 | 62 | 26 | 35 | 31 | 24 | 36 | 37 | 19 | 11 | 24 | 26 | 19 | 11 |
| Chapter6 | 74 | 77 | 11 | 72 | 76 | 38 | 43 | 38 | 30 | 39 | 43 | 21 | 12 | 33 | 32 | 31 | 15 |
| Chapter7 | 81 | 86 | 15 | 81 | 80 | 40 | 46 | 40 | 29 | 42 | 46 | 24 | 15 | 38 | 35 | 35 | 19 |
| Epilogue | 110 | 104 | 18 | 100 | 100 | 64 | 49 | 39 | 65 | 68 | 51 | 23 | 14 | 53 | 37 | 47 | 18 |

No list repeats an ID. Distinct IV models: 9 in the Exposition, then 24,
30, 48, 59, 69, 86 and 97 in Chapters 1 to 7, and 110 in the Epilogue. The
designers insert a chapter's new models anywhere in the earlier lists, not
only at the front or the end, so a list's order is not a popularity ranking
that a rule could copy.

## 3. In game

Confirmed-runtime in VM runs (vanilla archive, 3-package overlay: ID 1 `traffic = false`,
ID 2 pinned to region 9, ID 3 pinned to region 13, 3.3 km away; `dsfcars.asi` with
`packages=1`; Chapter 7 probe in region 9, ~100 s census within 250 m):

| | "pinned" (29 vanilla + ID 2 at end) | "replace" (ID 2 alone in region 9) |
| --- | --- | --- |
| IV models seen | 191, 238, 233 (**positions 5, 3, 0** of region 9) | **ID 2 only** (up to 2 at once; gone at 34 s, back at 83 s) |
| ID 1 (off) / ID 3 (region 13) | never | never |
| Other non-set models | 265, 269, 271, 280 (mission pots / cops) | 269, 271, 280 |

Confirmed: (1) `register.lua`'s region lists control IV spawns and can replace vanilla IVs
completely; (2) only the region containing the player spawns; (3) front-of-list bias matches
the `1 - cos(pi*r/2)` formula (3 picks in top 6 of 29, `p ≈ 0.009` if uniform; ID 2 at the
end never spawned); (4) ID 2 cycled out after close encounter and returned after cooldown.

## 3b. Ambient traffic in game (confirmed-runtime)

Confirmed-runtime in VM runs (vanilla archive, 24-package overlay, `dsfcars.asi` with
`packages=1`, patched `media\san_franciscoAI.fchunk` redirected via `redirect.txt` to
`dsfcars\generated\san_franciscoAI.fchunk`, all ports kept out of IV regions, Chapter 7,
40 census samples of ~80 cars within 250 m):

| Run | Patch | Result |
| --- | --- | --- |
| replace136 | model 136 -> port 10 in every spool list and weight column | Port 10 was **9.8%** of all cars (vanilla 136 was 9.9%); 136 never appeared |
| add2 | ports 3 and 18 added as new columns, 20% weight in Chapter 7's 16 ranges (20 models in Ch. 7 & `9CB17769`) | Port 3 **11.6%**, port 18 **9.3%** (**20.9%** vs 20% target); desired IV slots 10 -> 9 |
| exhaust14 | 14 ports added (32 models) | **Chapter load hung** (no crash): `waitingForTrafficSettings`, `g_NetworkTime` 0, IVs never enabled |

Also confirmed: `GetMaxSpooledVehicles()` returns 35; the game's Lua has no `os` table (so
`register.lua` cannot rotate per session by clock). Running out hangs because `0x005A7490`
loads the set unchecked, then `RequestMissionVehicle` (`0x005A6FD0`) refuses at
`traffic + mission + pending + 1 >= 35` and `isMissionVehiclesSpooled` waits forever.

**Budget per story chapter** (`set <= 35 - 1 - pot`; `pot` = "All chapters" 5 + chapter pot):
added models over the vanilla set without raising slots:

| Exposition | Ch. 1 | Ch. 2 | Ch. 3 | Ch. 4 | Ch. 5 | Ch. 6 | Ch. 7 | Epilogue |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 11 | 4 | 1 | 2 | 2 | 4 | 1 | 3 | 14 |

## The spool slot limit

Section 4 (confirmed-static; runtime in section 5): what the 35 is, what is sized by it,
and how `dsfcars.asi` raises it (`[archive] vehicle_slots`, `mod_archive.cpp`).

**The 35 is data.** It is the vehicle archive's SSLP header, bytes
`+0x18 + kind`: 35, 2, 2, 0 for kinds 0 to 3 (`dsff vehicle_limits`).

- At package init, FUN_005A1420 makes one slot handler per slot. Each is a
  SceneModelType2 from FUN_0059F9C0, with its NONR buffer
  (`_aligned_malloc(SSLP +0x08, 0x80)`, 0x6D000 = 436 KiB, CRT heap;
  `spool-limits.md`).
- `TrafficSpooler.GetMaxSpooledVehicles()` (0x0066E480 → 0x0059C5C0 →
  0x005A0AD0) returns the byte. Every resident model takes one kind-0 slot,
  whatever loaded it.
- A mission or IV request is refused at `traffic + mission + pending + 1 ≥
  max` (0x005A6FD0).
- The traffic list is loaded without that check (0x005A7490).
- `spooling.requestToSpoolVehicle` ignores the refusal: it adds the model to
  `vehiclesRequestedForSpool` anyway, and `isMissionVehiclesSpooled`'s
  stepper waits until every listed model is loaded. Its warning ("ran out of
  spool slots") is only for its own cap of 18 (`numberOfVehicleAllowed`).
  That is the exhaust14 hang of 3b: no warning in the log, a load that never
  ends.

**What is sized by the slot count:**

| What | Size | Bound checked? | Effect of more slots |
| --- | --- | --- | --- |
| Slot handler arrays in the spool object: `+0x5630` (all kinds, count `+0x5730`) and `+0x5734 + 0x104 k` (per kind, count at `+0x100`) | 64 pointers each | **no** (FUN_005A1420, FUN_005A2230) | Kind 0 can have at most 64 − (2 + 2) = **60**. That is the ceiling short of code patches |
| ID-list node pools in the spool object, `{next free, free count, used}` at `+0x5B44`, `+0x5F5C` (64 nodes), `+0x6374`, `+0x668C`, `+0x69A4`, `+0x6CBC`, `+0x6FD4` (48 nodes), 16-byte nodes, storage from `+0x0C` (constructor 0x005A1B40) | 64 / 48 | **no**: 0x007D7270 bumps the next-free pointer by 0x10 and never checks the end | They hold requested and resident IDs of every kind. 60 + 4 slots would pass 48, so the plugin points them at buffers of 1024 nodes (16 KiB each) while they are still unused |
| Graphics pool 9 "Vehicle Spooled" (rows 0x00FD2618, 0x00FD272C; GraphicsManager_Construct 0x00BAD960 reads them once) | 35 slots: 8192 KiB SYS, 65536 nodes, 35 KiB GPU, 1024 GPU nodes, split evenly | FUN_00BB5690 clamps a slot index to `count − 1` | More spool slots than graphics slots would share the last one (render-object exhaustion, the #540 crash path). The plugin scales the row so each slot keeps its vanilla size: 239,664 B and 1872 nodes |
| The vehicles' resource providers, the provider table's entries `0x17..0x1D` (FUN_0059F9C0, package type 0): each slot handler's scene model takes one wrapper from each (SceneModelType2_InitializeResourceProviders 0x00858CD0) | 7 providers: | | |
| ↳ provider 1 (acquire 0x0086BEE0, vtable 0x00E395D0) and 3, 4 (acquire 0x0086B710, vtable 0x00E3966C) | 45-node pools of 12 B (`{next, free count, used}`, list head after them), appended by 0x0086B6B0 | **no** | Node 46 overwrites the list head and the class ID. The plugin moves a full pool's bump pointer to a heap chunk |
| ↳ provider 2 (acquire 0x0048F7D0, vtable 0x00DDA058) | the same pool with 46 nodes at `+0x04` (head `+0x238`), appended inline | **no** | One node is taken before the vehicle slots, so the 46th vehicle wrapper overwrites the head: the #566 crash. The plugin replaces the acquire with one through the same chunk append |
| ↳ provider 2's wrappers: class 0x7A (creator 0x0048FB40, 0x30 B, a sound bank wrapper of vtable 0x00E36D38 at `+0x0C`) from the class factory's object pool 0x16 | 46 objects (`push 0x2E` at 0x0048F85D and 0x0048FBB8) | **no**: the object pools (`[0x01448BF8]`, 0x18 B each: base, next, free count, size, capacity, used; 0x00869D50) bump with no end check, and ClassOf (0x00869E30) and the free (0x00869DA0) work from the base | The 47th object is made over the next heap block (provider 3). The plugin makes the pool with `46 + (slots − 35)` |
| ↳ provider 5 (vtable 0x00E18184) | 45 inline wrapper pointers (`+0x04`, count `+0xB8`) | **no** | The plugin keeps the list (any length) and mirrors the first 45 |
| ↳ provider 6 (MODL, vtable 0x00DDA2C8, acquire 0x00493FD0) | 157 records made in place (fill 0x00494150: `push 0x9D`), a stack of pointers to them (`+0x4FC`, count `+0x770`); shared with the other spool objects that use the provider | **no**: the pop has no empty check, the push no full check | At 60 slots the 63rd vehicle handler finds the stack empty and pops the record count as a record. The plugin hands out records made as the fill makes them once the stack is empty |
| ↳ provider 0 (acquire 0x00BACD70 → 0x00BABEB0, vtable 0x00E982B8) | a new 0x98 B wrapper each (game operator new), noted in the first empty entry of 128 at `+0x210` (limit at `+0x410`) | **yes**: a full array just doesn't note it | Menu startup takes 40 entries, 32 of which (`9..39`) release on entering Story (`live = 8`); Story package init then fills all 128 (`acq = 228` at 50 slots, `238` at 60) and skips the rest harmlessly (every wrapper's `vtable[+0x2C]` is a no-op `ret`, section 10) |
| NONR buffer per slot | 436 KiB, at package init | n/a | 25 more slots: 10.9 MB of heap at start |
| Model data (VB, IB, textures; D3D9 managed pool) | per resident model | n/a | Only while a slot is in use: ports 1.59 MB median kind-0 entry, vanilla traffic 1.41 MB |
| Wwise bank | in place in the slot's NONR buffer (`engine-sound.md`); its structures in Wwise's default pool (`AkInitSettings.uDefaultPoolSize` 0x599999 at 0x0084A64D, created by AK init; the pool table at `[0x01D72390]`, 0x4C B each, used bytes at `+0x44`) | AK's allocator fails when full | 41 slots, 27-model set: peak 4971 of 5731 KiB. 60 slots, 40-model set: **full** (5990 to 6048 KiB counted, block headers included, from 30 s on). The plugin gives the pool each slot's vanilla share, `ceil(0x599999 × slots / 35)` |
| The sound manager's bank list (FUN_00849870, `+0x92DC`) | 50 nodes (the 45-node pools' layout) | **no** | Banks join it when they load, not at package init. Under 20 seen at 60 slots; the plugin moves it to heap chunks when full |
| Traffic spooler lists (0x005A6D20): traffic request list (`+0x000`, 50, count `+0xC8`), resident traffic (`+0x330`, 50 nodes of 12 B), mission (`+0x998`, 50 nodes of 20 B) | 50 each | **no** | Not reached: a set has at most 40 models (next row), the mission list at most 18 + 10 IVs |
| The set selector's copy (0x0076FDF0) | 40 IDs on the stack | **no** | **A set may hold at most 40 models**; the car manager enforces it |

**Not sized by it:**

- Vehicle instances: the traffic vehicle store holds 500 cars
  (`draw-distance.md`), and the number of cars on the road depends on the
  road set, not on how many models exist.
- The draw queue (16384 draws a frame, #185, `[render]`): the same number of
  cars draws about the same, since ports are within vanilla's per-car draw
  range.
- Physics and AI per instance.
- The slot index (`model + 0x564`, set at 0x00858864, read at 0x00859162):
  only the scene model reads it, and only for the graphics pool.

**The patch** (`[archive] vehicle_slots`, default 50, 35 = vanilla, at most
`64 − (kind 1 + 2 + 3 slots)` = 60):

1. From DllMain, before the game builds its pools: graphics pool 9 gets N
   slots at `ceil(vanilla × N / 35)` SYS KiB, nodes and GPU nodes, and N KiB
   GPU (GraphicsManager_Construct asserts `GPU KiB % slots == 0`). The bytes
   are checked against vanilla first.
2. Also from DllMain: the scene-model provider structures that section 5
   found sized for about 45 handlers in all get unbounded storage in the
   plugin: provider 0x00E18184's wrapper array, the 45-node pools appended by
   0x0086B6B0, the class-0x7A provider's 46-node pool (0x0048F7D0), the MODL
   provider's 157 records (0x00493FD0, 0x00494090), and the sound manager's
   bank list (0x00849870). Object pool 0x16 is made with `46 + (slots − 35)`
   and Wwise's default pool with each slot's vanilla share (the table above).
3. The SSLP load (0x005A0B50; the packages' hook, or the plugin's own when
   there are no packages): for the vehicle spool object (package type 0 at
   `+0x7300`) whose header still says 35, it moves the seven ID pools
   (each checked unused) and sets the kind-0 byte to N.
4. Every other reader of the byte follows by itself:
   `GetMaxSpooledVehicles`, the mission and IV budget, and
   `ChooseDesiredSlotCount`.
5. The car manager's AI copy is used only while the game will have the slots
   it was planned for (#583). The manager records the count beside the copy
   (`dsfcars\traffic\san_franciscoAI.fchunk.slots`). The game opens the AI
   file before the SSLP is loaded (`vm1-20261108-025033`: 0.6 s before), so the
   plugin predicts the outcome: its own count when every init patch of the
   raise landed and the vehicle archive's SSLP (read from
   `Install\dngvehicles.sp` at the first open) has the vanilla 35, else 35. A
   copy whose record asks for more, or the copy with no record while the slots
   aren't raised, isn't served; the game reads its own file and the plugin
   logs `redirect: ... not used: written for N vehicle slots, the game has M`.
   The ID pool check can't fail before a vehicle has loaded; should the SSLP
   load still refuse after the copy was served, the plugin logs it as an error.
   `[archive] slots_fail=1` makes the raise fail for tests:
   `vm1-20261108-032357` (copy written for 50) loaded the vanilla sets
   (`max 35`, only vanilla models in the census) and drove 200 s;
   `vm1-20261108-032859` (the same, raise working) served the copy at 50.

**Why 50, and the hang.** 60 is the most the slot handler arrays hold, and
every structure section 5 found sized for fewer is handled up to it. 60 loads
and drives; with a 40-model set (what 60 gives every story chapter) the
Nov 8 build crashed in 2 of 4 Chapter 7 runs as the player entered the world
(section 5, split out as #640; fixed by #590, verified in section 9). 50
(Chapter 7: 36 models) passed every Nov 8 run, so it became the temporary
default before #587 returned the default to 35. Past 60 the
arrays (about 90 instructions address them in place) and the set selector's
40-ID buffer would both have to move, and no set gains from it: the budget
below reaches the selector's 40 at 59 slots for the largest pot (18). The
chapter load can still hang if a set leaves the mission pot no room, so the
car manager writes no set past the budget of 3b. That budget is
`set ≤ slots − 1 − pot`, and at most 40 from 0x0076FDF0.

The bound is conservative. In run `vm1-20261105-230205`, Chapter 7 with
+10 at 41 slots (28 models; the formula allows 27) loaded and drove. A pot
model that is already resident (the player's car, 62 in "All chapters")
probably costs no request. The plugin doesn't check the AI file itself.

## 5. Raising the slots in game (confirmed-runtime)

All runs on VM 1:

- the vanilla archive and the 24-package overlay (renamed to `dsfcars\`);
- dsfcars.asi with `packages=1`, `read_log=1`, `crash_log=1`;
- a research copy of `register.lua` with no port in the IV regions and the
  census of 3b;
- Chapter 7, the probe at the dyno start.

**First attempts crashed at package init, and each crash named one more
fixed-size structure.** All are sized for the vanilla 35 + 2 + 2 = 39 slot
handlers, with a little to spare, and none checks its bound. Every handler's
scene model takes one wrapper from each resource provider
(SceneModelType2_InitializeResourceProviders 0x00858CD0, the call at
0x00858E07):

| Run | `vehicle_slots` | What failed | Fixed by |
| --- | --- | --- | --- |
| `vm1-20261105-222408` | 60 | Fault reading at 0x006AE19B, ECX 0x2D, from 0x00858E09 ← 0x0059FA87 ← 0x005A1496. Provider class with vtable 0x00E18184 keeps its wrappers in a **45-pointer inline array** (`+0x04`, count `+0xB8`): acquire 0x006AE160, release 0x006AE1B0, lookup 0x006ADF90, clear 0x006AE140 | the four replaced; the list kept in the plugin, the first 45 mirrored inline |
| `vm1-20261105-223116` | 60 | Fault in the class factory 0x0086A2AD, class ID 0x292E8970, from 0x0086BEF7. Two generic provider classes (acquire 0x0086BEE0, pool at `+0x18`, class ID `+0x248`; acquire 0x0086B710, pool at `+0x04`, class ID `+0x234`) list wrappers in **45-node pools** of 12 bytes appended by 0x0086B6B0 (no end check; node 46 overwrites the list head and the class ID) | 0x0086B6B0 replaced: the bump pointer moves to a heap chunk before it reaches the list head |
| `vm1-20261105-223748`, `-224316`, `-225305` (50), `-225627` (45) | 60, 60, 50, 45 | Fault reading `NONR size + 4` at 0x0084BF49: the provider loop calls `+4` on an object with vtable 0x00E36D38, a vehicle's sound bank wrapper (0x18 bytes, FUN_0084C0A0), so an entry of the vehicles' provider list has been overwritten. At 45 slots the read is 0x1004, during the kind-1/2 slots that come after kind 0; at 60, 0x6D004 | found in the rows below (#566). The sound manager's bank list (FUN_00849870) wasn't it: banks join it when they load, not at package init |
| `vm1-20261107-211718` | 45 | `[archive] slots_trace` (the call at 0x005A1491 to FUN_0059F9C0 traced; the vehicles' range is the provider table's entries `0x17..0x1D`, 7 providers, filled during the first vehicle slot). Provider 2 (acquire 0x0048F7D0, class-0x7A wrappers) keeps its wrappers in a **46-node pool** at `+0x04` (storage `+0x10`, list head `+0x238`) and appends inline, not through 0x0086B6B0. One node is taken before the vehicle slots, so at the 45th kind-0 slot its bump pointer reaches the list head, and the next wrapper (the first kind-1 slot: NONR 0x1000, the 0x1004 read of #566) is written over it | 0x0048F7D0 replaced: the same function with the append through `pool_room` |
| `vm1-20261107-215725` | 60 | The same fault with ESI = provider 3. The class-0x7A objects (creator 0x0048FB40: 0x30 bytes, a sound bank wrapper of vtable 0x00E36D38 at `+0x0C`) come from **object pool 0x16** of the class factory, made with **46** objects (push 0x2E; push 0x16; call 0x0086A070). The object pools (table at `[0x01448BF8]`, 0x18 bytes each: base, next, free count, size, capacity, used; allocator 0x00869D50) bump with no end check, so the 47th object is made over provider 3, the next heap block, and the init loop calls provider 3's vtable +4 as a sound wrapper's | pool 0x16 made with `46 + (slots − 35)`, at both of its creations: the provider's constructor 0x0048F840 and its class creator 0x0048FB90 (the one the table's provider comes from); the plugin also logs any object pool that runs past its end (0x00869D50 replaced by the same code plus the check) |
| `vm2-20261107-231034`, `vm1-20261108-000458` | 60 | The detector: pool 0x16 still had 46 objects (only the constructor's call site was patched; the class creator's is the one that runs) | the second site |
| `vm1-20261108-015739` | 60 | All 64 handlers' slots made up to the 63rd; fault reading 0x9D at 0x00858E0B. Provider 6 (MODL, vtable 0x00DDA2C8, creator 0x00494240, 0x774 bytes) makes **157 records** in place (fill 0x00494150: push 0x9D) and stacks pointers to them (`+0x4FC`, count `+0x770`); acquire 0x00493FD0 pops with no empty check, so the empty stack pops its record count | acquire and release replaced: past the 157, records made as the fill makes them (game operator new; vtable 0x00DDA2B0) and kept in the plugin when the stack is full |
| `vm1-20261108-020144` | 60 | Loads and drives (vanilla traffic, no packages): all 64 handlers, the MODL provider past its 157 records, no object pool past its end | |
| `vm1-20261108-021206` | 60 | Chapter 7, 40-model set: loads, drives, starts the mission. Wwise's default pool (5731 KiB) is **full** from 30 s on (5990 to 6048 KiB counted, block headers included); 41 slots peaked at 4971 | the pool gets each slot's vanilla share, `ceil(0x599999 × slots / 35)` (0x0084A64D) |
| `vm1-20261108-020511`, `-021803` | 60 | Chapter 7, 40-model set (the second with the Wwise pool raised): fault reading 0x17B / 0x13B at 0x00AB607F, at the zap into the world (game time 0.04 s). FUN_00AB5EB0, the "[2D Zone]" page pass, walks 17 MenuMaster GUI resource lists (`[this+0x280]` vtable +0x24) and calls +0x98 on a resource whose vtable is 0xE3 / 0xA3. Not reproduced in `-021206` and `-022007` (same set), nor at 41 or 50 | fixed by #590 (ED/EF 45-node map overflow; section 9, #640) |

**41, 50 and 60 in Chapter 7** (VM 1, 2 to 8 % competing host CPU at
launch; the 24-package overlay with the car manager's default for that slot
count; the probe driving six cars, 130 to 140 s of game time;
`launchMission(56)`, GetawayActivity4, at 100 s, which started each time;
every 10 s `[archive] read_log` window of the probe pooled):

| Run | Slots | Chapter 7 set | fps | mean frame | ≥ 33.3 ms | ≥ 50 ms | peak private | Wwise default pool peak |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `vm1-20261108-020730` | 41 | 27 (9 ports) | 56.8 | 17.6 ms | 10.0 % | 1.0 % | 1155 MB | 4971 of 5731 KiB |
| `vm1-20261108-022429` | 50 | 36 (18 ports) | 58.6 | 17.1 ms | 5.8 % | 0.3 % | 1195 MB | 5827 of 8188 KiB |
| `vm1-20261108-022818` | 50 | 36 (18 ports) | 58.3 | 17.1 ms | 5.9 % | 0.4 % | 1194 MB | 5839 of 8188 KiB |
| `vm1-20261108-022007` | 60 | 40 (22 ports) | 58.2 | 17.2 ms | 5.8 % | 0.5 % | 1212 MB | 6164 of 9827 KiB |

- More slots cost no frame time; private memory grows ~40 MB at 50 slots and ~57 MB at 60.
- Wwise's default pool reaches 5839 KiB at 50 slots (past vanilla 5731 KiB), so scaling the
  pool (`ceil(0x599999 * slots / 35)`) is required at 50 as well as 60; the sound manager's
  bank list stayed under 20 entries.
- **41-slot verification:** Chapter 7 with +9 ports (27 models, 30% road weight) yielded
  30.1% ports within 250 m, ~1148 MB peak private, desired IV slots 8, and clean mission
  start (`launchMission(56)`, GetawayActivity4). Chapter 7 +10 at 41 slots also loaded (one
  model past the conservative formula). Added models at 41 slots across story chapters:
  Exposition 17, Ch. 1 10, Ch. 2 7, Ch. 3 8, Ch. 4 8, Ch. 5 10, Ch. 6 7, Ch. 7 9, Epilogue 20.

### Vehicle provider maps and model audio

**Confirmed-static, 2026-11-09; #586.** The resource-provider wrapper pools
above are distinct from the providers' keyed ID maps. Raising the former
does not grow the latter.

F3nd3rB3nd3r's
[Driver-SF-Traffic-Extension](https://github.com/F3nd3rB3nd3r/Driver-SF-Traffic-Extension)
documents both the ED/EF maps and the separate model-audio registry. This
project used that research to check and extend the paused #586 work. The
reference revision is `b2cf704b1adbce4f0c9fe31e6f42e005cf61441f`:

- [ED/EF layout and native-node reuse](https://github.com/F3nd3rB3nd3r/Driver-SF-Traffic-Extension/blob/b2cf704b1adbce4f0c9fe31e6f42e005cf61441f/reference/V29N_COMBINED_150_EF.md).
- [Model-audio native instruction evidence](https://github.com/F3nd3rB3nd3r/Driver-SF-Traffic-Extension/blob/b2cf704b1adbce4f0c9fe31e6f42e005cf61441f/scripts/verify_vehicle_audio_registry_static.py).

These facts were checked against this PC's `Driver.exe` 1.04, SHA256
`847224a7df8536e653a6d39c65d9a242e7a42f4e9d87f14a3d02dcabcf5dc34b`, the
header-only large-address-aware copy described in `exe-vehicles.md`. No
source was copied from that repository.

**ED/EF.** Constructors 0x0086C340 and 0x0086B4A0 set the provider's class
tag at `+0x234` to ED or EF, its vtable to 0x00E3966C, and its map header
at `+0x23C`. Nodes start at `+0x248`; the sentinel starts at `+0x518`.
Thus the storage has `(0x518 - 0x248) / 16 = 45` nodes. The native insert
0x007D7270 takes recycled nodes first, otherwise advances the bump cursor
by 16 without an end check. The 46th fresh node overlaps the sentinel;
its value at `+0x524` is already outside the 0x524-byte provider.

The EF registrations at 0x0086B5C9 and 0x0086B3DE call that insert directly.
The ED map uses the template's operator[] at 0x00556F60, whose insertion
call is 0x00556F9B. The EF key is the SPID vehicle ID (0x0086B500). Unload
uses native map removal and returns nodes to the map's free list. The
user's #586 dump has map-node-shaped data over the graphics wrapper it
calls. The overflowing map is a supported cause, but a passing isolated
fixture alone does not prove it explains every #584/#586 gameplay failure.

**Model audio.** Engine+0x280's provider has vtable 0x00DE3824 and size
0x2F0, made by 0x00557000 / initialized by 0x00556EE0. Its map header is
`+4`, nodes `+0x10`, sentinel `+0x2E0`. The common/default data pointer at
`+0x2EC` is the sentinel's value field (sentinel + 12): a 46th fresh node
would overwrite it, which is why vanilla needs the gate. It has the same
45-node map layout, but registration
0x00556E30 checks `active >= 45` and silently skips the store. Lookup
0x00556E90 returns the keyed profile or null; 0x00556E50 removes it.
Audio setup 0x00553860 obtains this profile by the vehicle model key at
`+0x5AC`, and a missing profile selects fallback key 1. More Wwise memory
does not change this count gate. The gate and fallback are confirmed
statically; a specific audible failure needs runtime evidence.

**Implementation.** `tools/asi/src/vehicle_maps.cpp` intercepts only the
three insert call sites and model-audio registration. ED/EF are recognized
by the provider vtable and class tag, model audio by its own vtable. Other
users of the generic insert stay native. Native insertion, signed key
ordering, lookup, removal and the sentinel (with its common/default value) remain.
The audio register follows the original operator[]/profile-store sequence,
with the count gate removed only for its verified provider.

When the fresh cursor reaches the end, storage grows by one OS page. This
is allocation granularity, not a fitted model limit. There is no fixed
owner-count registry. Nodes remain valid until process exit, free-list
recycling precedes bump allocation, and a constructor reset at the same
owner address reuses that owner's pages. A failed allocation or invalid
fresh cursor stops before writing; native callers cannot accept a null
node. All patch sites and the relevant layouts are checked before any
write. A failed patch installation restores earlier sites and prevents
the slot raise.

**Verification (offline & runtime).** `tools/asi/build.ps1 -Test` reproduces the native
46th-node overwrite in guarded storage and tests native `operator[]`, insert/remove,
descending order, duplicate keys, inline/external free-list reuse, 600 entries across
pages, same-address reset (including page-chain reuse), 40 owners, audio profile
replacement/removal, allocation-failure refusal, unrelated provider 45-entry gate, and
preflight rollback.

In game (VM, 24-package overlay, Chapter 7 36-model set, 50 slots; runs under
`%LOCALAPPDATA%/Temp/dsfforza-wsb/runs/`): native mission requests reached **49 nodes in
each of ED, EF and model audio** with no crash or map-storage refusal (player drove 4 ports
+ 2 vanilla). Each map past 45 commits one 4 KiB page (reused on reset). A scripted
release/reload follow-up stalled in Shift overview at 43 nodes (below the boundary; tracked
under VM pause `#589`). Audible engine-sound check (VM audio is muted) and raising the
35-slot default (`#587`) remain open; `#586` garage-swap reproduction and live
release/reload at 50 and 60 slots are verified in section 10. Epilogue
switching (`#584`) had a separate cause in `TrafficSpooler`, documented below.

### Vehicle spec manager map

**Confirmed-static, 2026-11-14** (`dsff xref dis`, Driver.exe 1.04 as above).
The vehicle spec manager is the class-0xEC object at `[Engine+0x778]`
(factory 0x0086C070 registered for class 0x1DE by 0x00DB51D0; constructor
0x0086BFA0; vtable 0x00E395D0; 0x6A4 bytes). It is "provider 1" of the
resource-provider table in section 4, which lists only its first pool
(the wrappers at `+0x18`). It has a second pool: the **ID->spec map** at
`+0x254`, `{next, free count, used}` and then **45 nodes of 24 bytes** from
`+0x260` to the sentinel at `+0x698` (`(0x698 - 0x260) / 24 = 45`). A node is
`{prev, next, key = model ID, spec, state, flag}`, the list is sorted by ID,
and the first node is `[+0x69C]`.

- Registration (vtable +0x48, 0x0086BCF0, from the UPVH resource's load
  0x0086C0C0) inserts through operator[] 0x0086BE10, whose only append is
  the call at 0x0086BE67 to 0x008CCAA0: the generic 24-byte pool append,
  which bumps the cursor by 0x18 (0x008CCAFA) with no end check. Removal
  0x0086BE90 unlinks and pushes the node on the free list.
- `get(id)` (vtable +0x14, 0x0086B9E0) returns the node's spec when the ID
  is found and its state is not above 0. **Otherwise it returns the first
  listed spec whose state is not above 0**, and null only when none is.
- Vehicle construction 0x008D1380 calls `get(id)` (0x008D1405), stores the
  spec at `vehicle+0x5B4` (0x008D1418), reads the spec's model ID
  (`[[spec+0x4850]+0x14]`, 0x0088C8F0, at 0x008D144A) and requests **that**
  ID's model reference (0x008D1475). So the spawner's model only reaches the
  vehicle if `get()` finds it; otherwise the car is built as the first listed
  model.

So node 46 lands on the sentinel, and its value (`+0x6A0..+0x6AF`) runs
past the 0x6A4-byte object, as in the ED/EF case. The append then links the
sentinel in as an ordinary node. The native fixture runs the shipped code on
this layout (model 3 registered first, then 100, 102, ..., 186, then a 46th):

| 46th ID | Result |
| --- | --- |
| 50, 101, 151 (between two others) | the sentinel's next becomes the successor; every lower ID is cut off and resolves to it (1, 2 and 27 of 45 models; 3 resolves to 100, 102, 152) |
| 185 (below the last) | 44 of 45 resolve to 186 |
| 1 or 300 (below or above every ID) | the list is empty and `get()` returns null for all 45 |

**The first listed spec is the lowest resident ID (confirmed-runtime).** The
map is sorted, so the fallback is the lowest registered model, and with the
owner's install that is the player's RX-7, ID 3 (IDs 1 and 2 weren't
resident). Every census in the runs below logs `first key 3`. In
`vm1-20261114-151912` the probe spawned three cars ahead (`-AheadIds 4,5,6`)
whose spool requests were refused, so their models never loaded. The probe's
Lua spawner (`006707E4`) built them anyway: `get(4)`, `get(5)` and `get(6)`
returned model 3's spec (from `00670183`, `00670949`, then construction's
`008D1407`), and three RX-7s were born.

**A listed model is not a spawnable one (confirmed-runtime).** Spooler test
0x005A6EA0 says a model is in the resident traffic list or in the nontraffic
list with references above 0. A request adds the node and its reference at
once, before the package has loaded and before its UPVH registers the spec.
In `vm2-20261114-151915`, model 116 was read again at 15:28:27.616 by a
native request (no live-pool request preceded it). The live picker took it as
ready from 15:28:27.919, and the spec manager hadn't registered it yet, so
for 21 s every pick of 116 by ambient traffic (`0077AE6A`, with `get()`
called from `0077AC7B`, `0077ACEA`, `0077AD6A` and `008D1407`) and by the
IV spawner (`007EBBF2`, `get()` from `007EBB72`) came out as model 3: 71
births of model 3, with the spec map at 44 to 45 nodes, so not the overflow.
Since the birth was model 3, `retain()` never marked 116 as served, and the
picker kept choosing it. The IV spawner also asked twice for model 159 at
15:26:49 while 159 had no spec (6 births of model 3).

In vanilla neither path is reached. A traffic set is fully loaded before
traffic starts (`isChapterTrafficSpooled` waits for
`AllTrafficVehiclesLoaded`, section 1), so ambient traffic draws only
models with a spec. At 35 kind-0 slots the map stays under 45 (vanilla's
own peak in the ID maps is 43, above). The plugin's `vehicle_slots` above
35 and the live pools' turnover (`runtime-traffic-pools.md`) reach both.

**Implementation.** `vehicle_maps.cpp` also hooks the call at 0x0086BE67.
For an owner with the spec manager's vtable and class tag it moves a full
cursor to page storage before the native append, as for ED/EF. Nodes are
24 bytes, and a 4 KiB page holds 170 whole ones. Lookup, ordering, removal,
the free list and `get()`'s fallback stay native. The preflight checks the
call, the constructor's layout (0x0086BFC2, 0x0086BFD6, 0x0086BFE2,
0x0086BFE8), the lookup's sentinel (0x0086BDC6) and the append's bump
(0x008CCAA0, 0x008CCAFA).

The live picker (`mod_traffic.cpp`, `spec_ready`) counts a listed model as
spawnable only when the spec manager's `get(id)` returns that model's own
spec, the test construction applies. A model that is listed but not yet
registered stays out of the draw (its group's other resident models fill
in, as during any load) until its spec registers.

**The original specs come from a 45-object pool (confirmed-static and
confirmed-runtime, 2026-11-15).** Before #624 the map couldn't reach 46 nodes
in game. Registration 0x0086BCF0 looks the
ID up (0x0086BDC0). When the ID is missing it calls 0x0086BAB0, which allocates
the spec first and inserts only when it got one:

```
0086bab7  push 0F8h
0086babe  call 00888610          ; mov ecx,[0144BCFC]; call 00887A90 (null when ecx is 0)
0086bac3  mov edi, eax
0086baca  cmp edi, ebp           ; ebp = 0
0086bacc  je 0086bb28            ; no object: return, nothing registered
...
0086bafe  call 0086be10          ; operator[]: the map node
```

0x00887A90 is a class-keyed allocator with three fixed pools: class 0xF6
(`+0x00`), 0xF8 (`+0x38`) and 0xF9 (`+0x1C`), each `{storage, used flags,
object size, storage bytes, count +0x10, countdown +0x14, free head +0x18}`. It returns
null when the class's free head is -1 (`00887aea mov edx,[ecx+50h]; cmp edx,-1;
je 00887b20` -> `xor esi,esi`). The allocator is made once (0x00888A10:
`push 70h; call 00C28780`, constructor 0x0088A4C0, stored at `[0144BCFC]`).
Its pools get their object sizes from `.data` (0x00888A43..0x00888A60:
`[00F3CFF8]` = 5088, `[00F3F254]` = 5088, `[00F3EE34]` = 18880 bytes for the
class-0xF8 pool, read from Driver.exe 1.04). Their counts are constants in
the constructor:

```
0088a4cf  mov edx, 40h
0088a4d4  mov [eax+10h], edx     ; class 0xF6: 64
0088a4d7  mov [eax+2Ch], edx     ; class 0xF9: 64
0088a4f2  mov edx, 2Dh
0088a4f7  mov [eax+48h], edx     ; class 0xF8: 45
```

A spec is 18880 (0x49C0) bytes, enough for its model-info pointer at
`+0x4850`. With that count at most 45 vehicle models have a spec at once. The 46th model
loads (spool slot, ED/EF and model-audio nodes), and its registration does
nothing. Freeing another spec later does not retry that registration. Until
the model reloads, `get()` gives callers the first eligible listed spec.

Run `vm1-20261115-024233` (VM, the owner's install as in the runs above, 60
slots, `slots_trace=1`, probe ID 3, Chapter 7, 11 min, a test-only `pools.bin`
built with no mission-pot reserve, streaming budget 31): ED, EF and model
audio reached 59 nodes. The spec map stayed at 45 for the whole run. From
02:44:48 every registration that found 45 used (`spec register 233 (used 45
before)`, the diagnostic build) left 45 used. Nine IV requests (007EBB20 for
233, 159, 167, 160, 176, 193, 234, 825, 139) found no spec and built 27
vehicles of model 3. The live picker made 2983 of the 3164 births, with no
model-3 births (`spec_ready` kept the spec-less models out of the draw). No
crash.

This corrects the 46th-node account above for the game: the map's overflow
(reproduced by the fixture on fake specs) needs a 46th spec, which the pool
never hands out. `vm1-20261114-132735`'s flood began in the 30 s after the
ED/EF and model-audio maps reached 46 nodes (the before build logged no spec
map). The live data fits the pool: 46 models were resident, the 46th had no
spec, the old readiness test took it as ready, and `get()` built model 3.
`spec_ready` covers this case as well. The spec-map hook in `vehicle_maps.cpp`
stays as a guard; in game it doesn't act while the pool is 45.

This also explains the remaining IV births of model 3 in the runs above
(159, 150, 236 at map peaks of 44 to 45). In vanilla, 35 slots keep the
resident models under 45.

### Vehicle spec capacity with raised slots (#624)

**Confirmed-static, 2026-12-15** (Driver.exe 1.04 above, `dsff xref dis`,
`call` and `any 144bcfc`). Each resident model uses a kind-0 slot. Both UPVH
load paths (`0086C102` and `0086C157`) register only a missing ID
(`0086BCF0` and `0086BD40` both call `0086BDC0` before `0086BAB0`). The
other two direct allocation calls to `00887A90` at `0088931D` and
`0088933A` use `0088CF50` and `0088CF60`, returning F6 and F9. So one F8
object per kind-0 slot covers the resident models. Keep the original 45
when that already covers the request. The slot handler ceiling is 60.

The constructor's `mov edx,2Dh` at `0088A4F2` also supplies `[eax+64h]` at
`0088A506`. That fourth pool has zero storage and flags at +54h and +58h.
`00888A10` sets up only the first three. `vehicle_maps.cpp` hooks only the
third setup call, after the constructor and before any F8 allocations.

```
00888a57  mov eax,[00f3ee34h]       ; 18880
00888a5c  push eax
00888a5d  lea ecx,[esi+38h]         ; F8 pool
00888a60  call 0088a400             ; setup_specs sets [ecx+10h] first
```

`0088A400` allocates one flag per object and the product of count and stride
rounded up to 16 bytes (`0088A42E..0088A465`). It initializes the free chain
through the last object, writes -1 there and sets head 0
(`0088A473..0088A4B3`). At 60 the extra payload is
`15 × (18880 + 1) = 283215` bytes, plus one 4 KiB map page on first crossing
45. The install checks the singleton guard, constructor count, setup call
and layout, and refuses a live allocator. The map append hook must land
first. A later slot-patch failure restores both calls before game startup.

**Lifetime.** Lookup `0086BDC0` walks links until the sentinel or the key
boundary. The fallback at `0086BA31..0086BA90` also follows links. Neither
uses a count of 45. Unload `0086C18B` calls `0086BB40`, which checks that
the registered spec owns this exact payload (`0086BB8F`), destroys it, frees
it through `00888630 → 008879F0 → 00887980` and erases the node at
`0086BC0D`. F8 free derives the index from storage and stride, pushes the
index and clears its flag at `008879B2`. It never replenishes the counter
decremented at `00887B03`. The live picker therefore still reads all
`[allocator+48h]` flags. Manager destruction `0086C049 → 00888D50` frees
both arrays (`0088A53C..0088A55C`) and clears the singleton at `00888D6B`.
The next manager's `0086C008` goes through setup again.

**Replay.** Capture `0074B7A0` saves two separate spooler lists. The first
has room for 50 traffic IDs (`+4..+CB`, `005A6920`). The second holds 50
ID/reference pairs (`+D0..+25F`, `005A69B0`, including queued and active
loads). Restore `0074BA20` uses their counts and reissues requests through
`005A79F0` and `005A7860`. Neither serializes the F8 pool or spec map.
Their independent bounds and the manager's reserves stay unchanged.

**Native fixture.** `tools/asi/build.ps1 -Test` runs the original manager
constructor, allocator setup, registration, lookup, release and destruction
with stand-ins for the game heap and physics payload. At 35, 36, 45, 46, 60
and a second 60 at the same address, the observed capacities were 45, 45,
45, 46, 60 and 60. Every in-capacity ID resolved to itself, the next got
the native fallback, and releasing the last object recycled both its
storage and node. The other three counts remained 64, 64 and 45. A
separate picker test made only flag 59 free and observed room for a lease
at 60 and none at 45.

**Confirmed-runtime, 2026-12-15** (VM 1, Chapter 7). A temporary diagnostic
logged the F8 capacity and clear flag count alongside the spec map's count
and list walk at each registration and release. It logged the model asked
for and returned at IV lookup `007EBB72`, then the model actually requested
by construction for spawner `007EBBF2`. The totals count individual
births, including repeats of the same IV model.

* `vm1-20261215-154618` used 35 slots, no packages and an empty v2 pool
  for native picks. The test Lua exceeded its upvalue limit before the
  scripted drive, so this samples native free roam only. Capacity stayed
  45 over 39 registrations and 12 releases, peak 27. Of 804 births, all
  nine IVs matched (278, 188 and 233 three times each).
* With the manager's normal 60-slot pools, probe 136 reached 44 specs
  both before (`vm1-20261215-160741`, capacity 45, 1,105 births, nine IVs)
  and after (`vm1-20261215-160413`, capacity 60, 1,100 births, eight IVs).
  Every IV matched and all 48 and 57 picker leases respectively transferred.
  These runs exercised no extra mission requests.

To cross 45 with the same budgets, both builds drove probe 3 with a
temporary Lua script calling `TrafficSpooler.RequestMissionVehicle` at
cockpit tick 36 for eight vanilla IDs (127, 188, 190, 207, 226, 227, 238,
241), then `ReleaseMissionVehicle` at tick 210 for the same IDs. IV choices
were native and could differ between runs.

* Before (`vm1-20261215-161550`), ED, EF and model audio peaked at 52.
  The spec map stopped at 45. Eight of 88 registrations found 45 used and
  left 45 used (207, 226, 227, 238, 241, 444, 233, 234). Of 991 births,
  13 were IVs. At 16:18:19 all three requests for 233 spawned model 3.
  At 16:18:49–50 all three for 234 did too. The 12 fallback lookups came
  in pairs at `007EBB72` and `008D1407` for those six births.
* After (`vm1-20261215-161150`), all four maps peaked at 52. All 95
  registrations added a spec, including 26 above 45, covering 19 distinct
  package IDs above 45. All 50 releases removed a spec. The eight mission
  unloads brought the count from 52 to 44. The flag count, map size and
  list walk agreed on all 145 changes. There were 1,092 births and zero
  lookup fallbacks. All 15 IV births matched, eight above 45. At 16:14:28
  package 53 (FM4 ALF_GTA_65) took the count from 51 to 52. At 16:14:59
  vanilla 237 did the same. Each resolved to itself for three IV births
  at 52. The two model-3 births were a picker selection and the probe.

The 40-model ambient-roster bound is retained. Traffic Extension's separate
50-entry notification, parked-cache and replay-snapshot findings concern
larger rosters; expanding them is outside this fix. The 35-slot default
and ambient settings are unchanged.

## 6. The car manager's traffic settings (as built)

Code: `src/dsfforza/game/traffic_ai.py`, `src/dsfforza/build/traffic.py`, `car_manager.py`,
`car_manager_gui.py`, and `register.lua`. Ports are added rather than replacing vanilla
models; changes propagate to mission/chase variants sharing road weight tables.

**Settings** (`dsfcars\cars\manager.json` -> `"traffic"`, keyed by package key;
`ambient.default` applies to all 9 story sets, overridden per set in `ambient.sets`):

| Set setting | Meaning |
| --- | --- |
| `pool` | `all` (default: all enabled traffic-on packages, including later installs) or list of package keys; per-chapter overrides supported; 721-car pool retained in full |
| `ports` | `fill` (default: fill budget), count (shuffled by `seed`), or explicit key list |
| `share` | `mean` (default: each added model equals the mean allowed vanilla car on each road -> `k/(allowed+k)`), or fixed share |
| `weights` / `blend` / `custom` | `vanilla`, `equal` (`blend = 1`, equal among models each road allows — preserving per-road exclusions), or `{id/key: factor}` |
| `vanilla_off` / `extra` | vanilla models removed from set / vanilla models added from other sets |

**Live pools (2026-11-10):** current plugins use the runtime selector in
[runtime-traffic-pools.md](runtime-traffic-pools.md), where the full chapter pool is
serialized separately from native AI lists and primary ambient spawns draw from full
weights (requesting nonresident models and draining loaded ones through native cleanup when
pool size exceeds streaming capacity). The GUI's Choose Forza pool dialog and CLI `--pool`
edit `pool`; chapters sharing native road tables can now hold distinct pools. The
static-copy design and slot budgets below document the underlying AI-copy layer.

**Static-copy default & budgets** (`ports: fill`, `share: mean`, `weights: vanilla`;
`traffic ambient --off` writes `{"off": true}`):

- **Per road (`traffic.road_weights`):** empty ranges stay empty; allowed vanilla models
  (minus `vanilla_off`) blend toward equal; added models take `share`; custom factors apply;
  range total stays constant. Every set sharing a modified range loads its added models too
  and counts toward the budget.
- **Budget (`traffic.budget`):** `<= 40` (`0x0076FDF0`) and `<= slots - 1 - pot` (`slots` =
  `vehicle_slots` with `archive.slots` else 35; `pot` read from `ScriptsLuaScripts.fchunk`
  `missionSpecificVehiclePots` + progression tables, "All chapters" added, capped at 18).
  Effective set capacity counting shared ranges: at 41 slots, 20–27 models (2–12 ports over
  vanilla, 10–44% share); at 50 slots (`#566`), 29–36 models (11–21 ports, 38–58% share);
  at 60 slots, 38–40 models (20–24 ports, 53–62% share).
- **The copy:** built from the game's current `media\san_franciscoAI.fchunk` into
  `dsfcars\traffic\san_franciscoAI.fchunk` (validated by `AiTraffic.check`, redirected via
  `dsfcars\generated\redirect.txt` and `car_gui.set_redirect`, with `.slots` guard `#583`).
- **`traffic.lua` (`Common\UserLuaScripts\dsfcars\traffic.lua`):** read by `register.lua`
  only when packages are active (`#511`); supports per-car `traffic = false`, pinned
  `regions` (inserted at the front for highest pick weight), `ports = false`, `per_region`,
  and caps every region at 128 IDs (`#562`; empty regions are skipped by `0x007EC880`).
- **Mod interactions:** on-disk AI edits stack beneath our copy; `archive.redirect_chain`
  chains cleanly with DSF Enhanced's `[Files] Redirect` (ours wins when listed); keep DSF
  Enhanced's `PreloadAllTrafficVehiclePools` (`0x0064E2D0`) off so it doesn't exceed the
  slot budget. Note: calling `TrafficSpooler.RequestTrafficVehicles` (`0x005A79F0`) drops
  models without updating weights (`0x0077ADA0` behaviour on unloaded picks is unknown).

## 7. The car manager's settings in game (confirmed-runtime)

Verified end to end via `dsff car_manager traffic` CLI on VM 2 (24-package overlay,
`dsfcars.asi` `vehicle_slots=41`, Chapter 7, region 9, no crashes):

- **`--weights equal`:** reduced model share std. dev. from 0.030 (vanilla: 0.003..0.102)
  to 0.010 (0.029..0.072; `AiTraffic.share` predicted 0.041..0.058, lower for models
  omitted on some roads).
- **Ports, off & pinning:** with car 1 off, car 2 pinned to region 9 (vanilla IVs off), and
  4 ports at `--share 0.2`, ports 3–6 accounted for **19.6–19.7%** (vs 20% target), car 2
  spawned 28 times via region 9 alone, and car 1 never appeared.
- **Default vs vanilla frame cost** (paired runs at 11–13% competing host CPU, 150 s each):

| traffic | fps | mean frame | >= 25 ms | >= 33.3 ms | >= 50 ms | cars/250 m | peak private | port share |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| default (9 ports, 34% pred.) | 48.7 | 20.5 ms | 37.8% | 22.0% | 6.9% | 50.1 | 1158 MB | 33.5% |
| vanilla (`ambient --off`) | 48.1 | 20.8 ms | 38.1% | 23.2% | 7.3% | 53.6 | 1131 MB | 0.3% (IV) |

No measurable frame-time cost (+27 MB peak private memory).

## 8. Mid-world traffic set switches with live owners (#584)

**Confirmed-static, 2026-12-21** (`Driver.exe` 1.04 as above). When a vehicle is
built (`008D1380 -> 008D1475`), swapped (`008D8A9C` / `008D8A75`), or requested
by Lua (`0066E67C` / `0066E6BC`), it registers ownership through
`TrafficSpooler::Request(id)` (`005A7860`) and releases through
`TrafficSpooler::Release(id)` (`005A78D0`). Both functions scan the resident
traffic list at `[spooler + 0x330]` first (`005A786D..005A7892`,
`005A78DC..005A7902`): whenever `id` is already in `+0x330`, **both return
immediately without recording or decrementing a reference in the non-traffic
resident list `+0x5A4` (`+0x998`)**.

When `civilianTraffic.setTrafficSettingsName` (`0076FDF0`) switches sets
mid-world, it calls `RequestTrafficVehicles` (`005A79F0`) -> `ApplyTrafficList`
(`005A7490`; only two callers in the binary: `005A7A39` and the queue-drain
tail jump `005A7B63`). In `005A7490`:

1. **Retiring models are unloaded regardless of live vehicles (`005A76AD..005A774A`).**
   Every model in old `+0x330` that is absent from the new list (`+0x000..+0xC8`)
   is passed straight to `0059DB20` (unload kind-0 slot) and `005A8660` (unload
   LODs), unless `id == [spooler + 0xDB4]` (`SetAsPlayerVehicle`, `005A6250` —
   which is not updated automatically when the player spawns or zaps into a
   traffic car). Unloading destroys its class-`0xF8` vehicle spec (`0086BB40`)
   and frees its kind-0 slot; incoming models from the new set overwrite its
   `NONR` / `UPVH` buffer while the live vehicle continues rendering:
   - Render worker crash (`008A37CD` / `008A37D6` / `00408F7C` under
     `008A21C6` / `008A2197 <- ShiftRenderCache_FinalizeEntry 00BB7306`):
     `008A37BA` reads part types from `[spec + 0x4850] + 0x60` (`NONR` UPVH
     parts) and indexes stack/heap with the corrupted word.
   - Lighting crash (`008E6B83 <- 008E7D7C <- 008C5431 <- 0049B8B0`):
     `VehicleLights::Init` (`008E82B0`) caches `[spec + 0x488C]` (UPVH light
     flares in `NONR`) at `[vehicle_lights + 0x2B8]`; `008E7C3C` dereferences
     a corrupted flare entry into `008E6B80`.
2. **Incoming models strip `+0x5A4` refcounts (`005A776E..005A77DF`).** Any
   model entering `+0x330` from `+0x5A4` is erased from `+0x5A4` with its
   reference count discarded, so a second switch away would unload it too.
3. **Re-adopting a tag-1 model traps (`005A756D..005A759B`).** Traffic models
   load with spooler tag `1` (`0059DB40(0, id, 0, 1)`), non-traffic models with
   tag `0` (`prio 2`). `UnloadNonTraffic` (`005A7250`) already checks
   `0059CD20(0, id)` and passes `tag ? 1 : 2` to `0059DB20`, so a retiring
   traffic model retained in `+0x5A4` unloads cleanly once its last owner
   releases. However, if a later switch re-includes that model while it is
   still in `+0x5A4` (outside `+0x330`) with tag `1` and `id != [spooler + 0xDB4]`,
   `005A7490` executes `int3` at `005A759B`.

This accounts for every observation in #584: with the car manager's fixed
port-filled sets (`runtime_pool=0`), Chapter 7 and Epilogue carry disjoint port
subsets at 41 slots (and port 10/6/12 are in Chapter 7 but not Epilogue at 50
slots, whereas Chapter 1 keeps port 10), so driving a Chapter-7-only port (or
leaving any Chapter-7-only vehicle alive when `ClearAreaOfVehicles` is skipped
while traffic is off) across an Epilogue switch unloads its model out from
under it. Vanilla Epilogue and `-ProbeIds 136` (in both Chapter 7 and Epilogue)
keep the player's car in `+0x330`; live pools (`runtime_pool=1`) hold ports in
`+0x5A4` with native refcounts instead of `+0x330`.

**Implementation (`tools/asi/src/mod_traffic.cpp`).** The `TrafficSpooler`
transition guards now install whenever `[traffic] enabled=1`, independent of
`runtime_pool` and `pools.bin` (extending the `#677` guards at `005A7C62` and
`005A7A39` to fixed sets as well):

- `request_hook` (`005A7860`) and `release_hook` (`005A78D0`) track live
  references in `g_traffic_refs[id]` whenever `id` is in `+0x330` (and reset on
  `005A6D20` construct and `005A7360` clear).
- `apply_traffic_set` (reached from both `005A7A39` via `start_traffic_set` and
  `005A7B63` tail-jump from `PopQueue`):
  1. Moves retiring `+0x330` models with `g_traffic_refs[id] > 0` into `+0x5A4`
     (`005A7E30`, unlinking from `+0x330` as at `005A771C`) so `005A7490` leaves
     them loaded; when their remaining owners call `005A78D0`, `+0x5A4` drains
     and unloads them through `005A7250`.
  2. Re-adopts any `+0x5A4` model entering the new list that is already loaded
     with `0059CD20(0, id) != 0` back into `+0x330` before `005A7490` runs, so
     loop 1 (`005A7520`) keeps it without reaching `005A759B: int3`.
  3. Preserves positive `+0x5A4` refcounts of tag-0 models stripped by
     `005A776E` into `g_traffic_refs[id]`.

**Verification (offline & runtime, 2026-12-21).** `tools/asi/build.ps1 -Test`
exercises the real `005A7860`, `005A78D0`, `005A79F0`, `005A7490`, `005A7A50`
(`005A7B63`), and `005A7360` paths on a fixture spooler (guard install without
`pools.bin`, byte-mismatch rollback, retiring live vs 0-ref models, tag-1
round-trip re-adoption without `int3`, tag-0 entry refcount preservation,
deferred queue-drain switch, and final release queueing native unload).

In game (headless VMs, 24-package overlay, fixed port-filled traffic sets with
`runtime_pool=0`, `crash_log=1`, Chapter 7 save switching mid-world to Epilogue
via `civilianTraffic.setTrafficSettingsName("Epilogue", 0)`):

| Run | Slots | Build | Player car & script | Outcome |
| --- | ---: | --- | --- | --- |
| `vm1-20261221-083425` | 41 | before | model 136 (in both Ch7 & Epilogue), clear | passed (`finished`, 0 faults, 12 Epilogue ports) |
| `vm2-20261221-083741` | 50 | before | model 136 (in both Ch7 & Epilogue), clear | passed (`finished`, 0 faults, 21 Epilogue ports) |
| `vm1-20261221-084657` | 50 | before | model 136 (in both Ch7 & Epilogue), no clear | passed (`finished`, 0 faults) |
| `vm1-20261221-084429` | 41 | before | port 10 (Ch7 only, not in Epilogue), clear | **crashed** 1 s after switch: `C0000005` at `008A37D6` (`008A21C6 <- 00BB7306`) on both render threads after ports 5 & 24 overwrote slot |
| `vm1-20261221-090428` | 50 | before | port 10 (Ch7 only, not in Epilogue), clear | **crashed** 118 ms after switch: `C0000005` at `00408F7C` (`008A32E3 <- 008A3C2B <- 008A44C2 <- 008A2197 <- 00BB7306`) on both render threads after port 18 overwrote slot |
| `vm2-20261221-090431` | 41 | **after** | port 10, round-trip `Ch7 -> Epilogue -> Ch7 -> Epilogue` (160 s) | **passed** (`finished`, 0 faults, top 124.1 mph): retained model 10 (2 refs), re-adopted (2 refs, no `int3`), retained again (2 refs); all 12 Epilogue ports spawned |
| `vm1-20261221-090716` | 50 | **after** | port 10, round-trip `Ch7 -> Epilogue -> Ch7 -> Epilogue` (160 s) | **passed** (`finished`, 0 faults, top 103.9 mph): retained model 10 (2 refs), re-adopted (2 refs, no `int3`), retained again (2 refs); all 21 Epilogue ports spawned |
| `vm1-20261221-091208` | 50 | **after** | port 10, no clear / no `Busy()` wait (90 s) | **passed** (`finished`, 0 faults, top 101.3 mph): deferred 36-model switch until 1 queued op drained (`005A7A39`), then `PopQueue` tail-jump (`005A7B63`) retained model 10 (2 refs); all 21 Epilogue ports spawned |

## 9. The 0x00AB607F ("[2D Zone]") crash at 60 slots (#640)

**Confirmed-static, 2026-12-21** (`Driver.exe` 1.04, SHA256
`847224a7df8536e653a6d39c65d9a242e7a42f4e9d87f14a3d02dcabcf5dc34b`,
`dsff xref dis` and `call`). The Nov 8 crash at `0x00AB607F`
(`vm1-20261108-020511`, `-021803`; `fault C0000005` reading `0x17B` and
`0x13B`) was a CRT-heap overwrite from the unpatched 45-node ED/EF vehicle
provider maps fixed one day later in `#590` (`tools/asi/src/vehicle_maps.cpp`),
not a capacity limit or lifecycle bug in `[2D Zone]`.

### What `FUN_00AB5EB0` and `[this + 0x280]`'s 17 lists are

`FUN_00AB5EB0` is `MmDk::CMenu`'s `"[2D Zone]"` pass (string at `0x00E84360`;
vtable `0x00E84494`, constructor `0x00AB4650`), called from `0x006C9FB1` in the
HUD/GUI render chain (`006C9EF0 <- 006CFDB5 <- 006C8F0E <- 00717196 <-
006995D6 <- 0085D4FC`; the `00BBE54A` and `005E0F1B` entries reported above
`006C9FB6` on the raw stack dump were stale return addresses from earlier calls
`00BBE545: call __chkstk` and `005E0F16: call 005E11A0` left inside
`00AB5EB0`'s `0xC4`-byte stack frame).

In `00AB5FF3..00AB60AA`, `FUN_00AB5EB0` loops `i = 0..16` (`cmp [ebp-0x78],
0x11`), fetches `[CMenu + 0x280]` via `0x006C9210` — an `MmDk::CResList*`
(vtable `0x00E867E0`, constructor `0x00AE7CB0`) — and calls `vtable +0x24`
(`0x00AD6D10`), which returns `m_pHead[i]` at `[this + i*4 + 0x50]`. Each of
the 17 lists is a singly-linked chain of `MmDk::IResNode` (vtable `0x00E84908`,
next at `+0x18` via `0x009C4730`, `MmDk::IResBase*` at `+0x1C` via `0x006C91E0`,
u16 refcount at `+0x20` via `0x006C91F0`). For every non-null resource,
`00AB607F` loads `vtable[+0x98]` (`mov edx, [eax + 0x98]`) and calls it; when
non-zero, `00AB60A0` calls `vtable[+0x9C]` (only `CResVideo` `0x00ADF8C0` /
`0x00ADF910` and `CResCamera` `0x00ADF8C0` / `0x00ADFAB0` return 1; the other
15 types inherit `IResBase`'s `0x00488A30` `xor eax, eax; ret 4`).

The 17 lists hold **MenuMaster 2D/3D GUI resources**, not vehicles or world
entities. During menu load (`0x006C8299 -> 0x006CC4F0 -> 0x00AE38F0 ->
0x00AE3D30`), `0x006CC437..0x006CC4D5` hydrates each `IResNode` through the
global resource factory (`0x00AD7130`, vtable `0x00E18ED0`, slots
`+0x08..+0x88`). Every one of the 17 factories allocates its `CRes*` object
individually via **CRT `operator new` (`0x00C28780`)** with no fixed-size pool
and no dependence on vehicle or model counts:

| List | Class | Factory | Size | Vtable |
| ---: | --- | --- | ---: | --- |
| 0 | `MmDk::CResFont` | `0x006C9370` | `0x34` | `0x00E868E4` |
| 1 | `MmDk::CResSprite` | `0x006C93B0` | `0x6C` | `0x00E849AC` |
| 2 | `MmDk::CResText` | `0x006C93D0` | `0x38` | `0x00E84B3C` |
| 3 | `MmDk::CLocalize` | `0x006C93F0` | `0x30` | `0x00E84A6C` |
| 4 | `MmDk::CResMesh3D` | `0x006C9410` | `0x34` | `0x00E84CC4` |
| 5 | `MmDk::CResMesh2D` | `0x006C9430` | `0x50` | `0x00E84D84` |
| 6 | `MmDk::CResSound` | `0x006C9450` | `0x38` | `0x00E84E84` |
| 7 | `MmDk::CResLines` | `0x006C9470` | `0xA0` | `0x00E84F4C` |
| 8 | `MmDk::CResStillImage` | `0x006C9490` | `0x38` | `0x00E85044` |
| 9 | `MmDk::CResSpecialTexture` | `0x006C94B0` | `0x30` | `0x00E850FC` |
| 10 | `MmDk::CResVideo` | `0x006C94D0` | `0x40` | `0x00E851BC` |
| 11 | `MmDk::CResCamera` | `0x006C94F0` | `0x34` | `0x00E85294` |
| 12 | `MmDk::CResRenderTarget` | `0x006C9510` | `0x30` | `0x00E8535C` |
| 13 | `MmDk::CResLight3D` | `0x006C9530` | `0x34` | `0x00E8541C` |
| 14 | `MmDk::CResCamera3D` | `0x006C9550` | `0x34` | `0x00E854CC` |
| 15 | `MmDk::CResMaterial` | `0x006C9570` | `0x34` | `0x00E8557C` |
| 16 | `MmDk::CResData` | `0x006C9590` | `0x2C` | `0x00E8562C` |

### Exact corruption mechanism (fixed by #590)

Both the ED (`0x0086C4A0`, `push 0x524; call 0x00C28780`) and EF (`0x0086B7D0`,
`push 0x524; call 0x00C28780`) vehicle providers live on the same Win32 CRT
heap as `MmDk::CRes*`. On 2026-11-08 (before `#590` landed on 2026-11-09),
each provider's 45-node inline map (`+0x248..+0x517`, sentinel `+0x518..+0x523`)
bumped past `+0x518` by 16 bytes per node `{prev, next, key = model ID, value}`
with no end check:

- On 32-bit Windows heap, a `0x524`-byte allocation rounds up to `0x528`,
  followed by an 8-byte `_HEAP_ENTRY` header (`+0x528..+0x52F`), so the
  immediately adjacent heap object begins at **`provider + 0x530`**.
- **Node 46** (index 45, `+0x518..+0x527`) overwrites the sentinel and the
  4-byte alignment tail at `+0x524`, not yet reaching the next object's payload.
- **Node 47** (index 46, `+0x528..+0x537`) overwrites the next chunk's
  `_HEAP_ENTRY` (`+0x528..+0x52F`) and writes its 32-bit **`key` (vehicle model
  ID) directly at `provider + 0x530` — offset `+0x00` (the vtable pointer)** of
  the adjacent heap object (and any further node `46 + k` writes its `key` at
  `+0x530 + 16*k`, hitting `+0x00` of any subsequent 16-byte-stride `CRes*`
  block such as `0x38`-byte `CResText`/`CResSound`/`CResStillImage` whose chunk
  stride is `0x38 + 8 = 0x40`).
- With Chapter 7's 40-model set (`18` vanilla + `22` ports), chapter load
  registers **46** models (`40` traffic + `6` mission-pot models), reaching node
  46 before zap-in. **Model 47** loads ~1.9 s later right at the zap into the
  world when `InterestingVehicleManager::Update` (`0x007ECDF0`, initial timer
  `+0x2998 = 0`, cooldown `+0x299C = 0`) requests the first Interesting Vehicle.
  Both `0xE3` (`227`) and `0xA3` (`163`) are vanilla vehicle model IDs in
  Chapter 7's IV lists (`ScriptsChapter7.fchunk` `traffic\trafficSpoolingData.lua`:
  region 1 index 0 = `163`, region 2 index 2 = `227`, region 9 contains both).
  When a live `MmDk::CRes*` occupied `provider + 0x530` (or `+0x530 + 16*k`),
  model 47's IV ID replaced its vtable pointer, and `00AB607F`
  (`mov edx, [eax + 0x98]`) faulted reading `0xE3 + 0x98 = 0x17B` or
  `0xA3 + 0x98 = 0x13B`.
- At 50 slots (36-model set), `36 + 6 + 1 = 43 <= 45`, so the zap-in load
  stayed inside the 45 inline nodes; at 41 slots (27-model set), `27 + 6 + 1 =
  34 <= 45`.

Auditing the remaining callers of `0x007D7270` (60 callers), `0x008CCAA0` (18
callers), `0x0086B6B0` (2 callers), and all `0x2DC`/`0x2E0` 45-node inline map
sites in `Driver.exe` found no other unpatched vehicle-model-count overflow.

### Runtime verification at 60 slots (confirmed-runtime, 2026-12-21)

Headless VM runs on `origin/master` (with `#590`, `#592`, `#673`, `#868`,
`#877`; 24-package overlay, `vehicle_slots=60`, `crash_log=1`,
`slots_trace=1`, Chapter 7, driving probe IDs `1,2,3` with `-Traffic`):

| Run | Mode | AI / Pool | `ED` 46 -> 47 vs `story ready` | Map peaks (`ED`/`EF`/`EC`/`A0`) | Peak private | Outcome |
| --- | --- | --- | --- | --- | ---: | --- |
| `vm2-20261221-100400` | static 40-model (`runtime_pool=0`) | redirected 40-model Ch7 (`22` ports) | `+2.50 s` -> `+4.41 s` (`+1.91 s`) | `48 / 48 / 48 / 48` | 1250 MB | **passed** (`finished`, 0 faults, 0 pool overflows) |
| `vm2-20261221-100721` | static 40-model (`runtime_pool=0`) | redirected 40-model Ch7 (`22` ports) | `+3.59 s` -> `+5.62 s` (`+2.03 s`) | `48 / 48 / 48 / 48` | 1249 MB | **passed** (`finished`, 0 faults, 0 pool overflows) |
| `vm2-20261221-101011` | static 40-model (`runtime_pool=0`) | redirected 40-model Ch7 (`22` ports) | `+2.58 s` -> `+4.53 s` (`+1.95 s`) | `48 / 48 / 48 / 48` | 1248 MB | **passed** (`finished`, 0 faults, 0 pool overflows) |
| `vm2-20261221-101303` | static 40-model (`runtime_pool=0`) | redirected 40-model Ch7 (`22` ports) | `+2.84 s` -> `+4.78 s` (`+1.94 s`) | `49 / 49 / 49 / 49` | 1251 MB | **passed** (`finished`, 0 faults, 0 pool overflows) |
| `vm2-20261221-101548` | static 40-model (`runtime_pool=0`) | redirected 40-model Ch7 (`22` ports) | `+2.67 s` -> `+4.58 s` (`+1.90 s`) | `48 / 48 / 48 / 48` | 1243 MB | **passed** (`finished`, 0 faults, 0 pool overflows) |
| `vm2-20261221-101857` | static 40-model (`runtime_pool=0`) | redirected 40-model Ch7 (`22` ports) | `+2.72 s` -> `+4.61 s` (`+1.89 s`) | `49 / 49 / 49 / 49` | 1248 MB | **passed** (`finished`, 0 faults, 0 pool overflows) |
| `vm1-20261221-100548` | live pool (`runtime_pool=1`) | `pools.bin` (24/24 valid, 50 reqs) | stayed `<= 45` | `45 / 45 / 45 / 45` | 1234 MB | **passed** (`finished`, 0 faults, 0 pool overflows) |
| `vm1-20261221-100921` | live pool (`runtime_pool=1`) | `pools.bin` (24/24 valid, 68 reqs) | stayed `<= 45` | `44 / 44 / 44 / 44` | 1230 MB | **passed** (`finished`, 0 faults, 0 pool overflows) |

All 6 consecutive static 40-model runs crossed node 46 during chapter load and
node 47 ~1.9 s later at zap-in (confirming the exact Nov 8 trigger timing) and
drove cleanly past 48–49 nodes across all four provider maps (`0xED`, `0xEF`,
`0xEC`, `0xA0`) with zero faults. Both 60-slot live-pool runs also passed with
zero faults. The default `vehicle_slots=35` remains unchanged.

## 10. The 0x00BABDB0 (`GraphicsManager + 0x210`) garage-swap crash (#586)

**Confirmed-static, 2026-12-21** (`Driver.exe` 1.04, SHA256
`847224a7df8536e653a6d39c65d9a242e7a42f4e9d87f14a3d02dcabcf5dc34b`,
`dsff xref dis`, `call`, `disp`, and `.rdata` vtable audit). The Nov 8 crash in
`FUN_00BABDB0` (`a4656b1`, `vehicle_slots=50`, 40 s after leaving Hunters Point
garage in `forza.fm4.POR_CarreraGT_03`: `ECX = 0x33ECFAE0`, `EDX = 0x33ECFAA0`,
`EIP = 0x3434A16E` in `UPVH`/`Shader Param Vehicle Id` heap data, entry 25 of
`GraphicsManager + 0x210`) was a CRT-heap overwrite from the unpatched 45-node
`0xEF` (`'SPSR'`) vehicle provider map fixed one day later in `#590`
(`tools/asi/src/vehicle_maps.cpp`), not an un-cleared delete, race, or capacity
bug in `GraphicsManager + 0x210`.

### `GraphicsManager + 0x210` and `0x00E981F0` wrapper lifecycle

- **Array ownership (`GraphicsManager`, class 3, creator `0x00866540`, vtable
  `0x00E982B8`, stored at `[Engine + 0x0C]`).** Every access to `+0x210`
  (128 pointers) and `+0x410` (count = `0x80`) in `Driver.exe` is in four
  functions:
  - `GraphicsManager_Construct` (`0x00BAD960`): writes `0x80` to `[esi + 0x410]`
    (`0x00BADB2D`) and zeroes all 128 slots `[esi + 0x210 .. +0x40C]`
    (`0x00BADB50..0x00BADB5C`).
  - `0x00BABEB0` (called only from `0x00BACD7A` inside `0x00BACD70`, vtable
    `0x00E982B8 +0x04`): allocates `0x98` bytes via CRT `operator new`
    (`0x00C28780`), constructs base `0x00BB9700` (vtable `0x00E98440`), sets
    vtable `0x00E981F0` (`0x00BABEDF`), constructs `+0x70` (`0x00BBC260`), calls
    `vtable[+0x20]` (`0x00BAE070 -> 0x00BB91A0`), then scans `+0x210[0..127]`
    and stores the pointer in the first null entry (`0x00BABF35`). When all 128
    entries are occupied, it returns without writing past the array
    (`0x00BABF2A..0x00BABF32`).
  - `FUN_00BABDB0` (called once per frame from `0x006994D6`): walks
    `+0x210[0..127]` and invokes `entry->vtable[+0x2C]()` (`0x00BABE57..0x00BABE5C`,
    return address `0x00BABE5E`) on each non-null slot. For every valid
    `0x00E981F0` wrapper, `vtable[+0x2C]` is `0x0097D7B0` (`ret`, a no-op), so
    wrappers omitted once all 128 slots are full lose no per-frame work.
  - `0x00BAB710` (called only from `0x00BABB25` inside `0x00BABB10`, vtable
    `0x00E982B8 +0x08`): calls `wrapper->vtable[+0x24]()` (`0x00BAE080 ->
    0x00BB91D0`), scans `+0x210[0..127]` and zeroes the matching entry
    (`0x00BAB744`), and only then tail-calls `wrapper->vtable[+0x14](1)`
    (`0x00BAE090`, deleting destructor -> `0x00BBC290`, `0x00BB9370`, CRT
    `operator delete` `0x00C2875A`).
- **No un-cleared delete path exists.** `0x00E981F0` appears only at
  `0x00BABEDF` (constructor) and `0x00BAE096` (deleting destructor); its base
  `0x00E98440` has no other derived class; `0x00BAE090` appears only at
  `.rdata:0x00E98204`; and `0x00BACD70` / `0x00BABB10` appear only in vtable
  `0x00E982B8`. Every acquisition goes through `SceneModelType1::InitProviders`
  (`0x00857E80`) or `SceneModelType2::InitProviders` (`0x00858CD0`, reached from
  `0x0059F9C0`, `0x0059F890`, `0x005A5FF8`, `0x00497075`), which store
  `(provider, wrapper)` pairs in their inline map (`+0x08..+0x294` /
  `+0x24..+0x2B0`) and release every wrapper solely in their destructors
  (`0x00857B40`, `0x00858B60`) via `provider->vtable[+0x08](&wrapper)`
  (`0x00BABB10 -> 0x00BAB710`). Neither class ever invokes
  `wrapper->vtable[+0x14]` directly.

### Exact corruption mechanism (fixed by `#590`)

The `0xEF` vehicle provider (`[Engine + 0x784]`, class `0x1E1`, creator
`0x0086B7D0`, `0x524` bytes on CRT heap) handles FourCC **`'SPSR'`**
(`0x52535053`, `0x0086B270`) — the `Shader Param Vehicle Id` / `SPID` chunk
directly following `UPVH (Vehicle Hierarchy)` inside each vehicle's `NONR`
buffer (`0x0086B640 -> 0x0086B500`, storing `node->value = chunk_ptr` at
`0x0086B5DA`). Every register in the Nov 8 `#586` dump matches an overflowing
16-byte `0xEF` map node `{prev, next, key = model_id, value = spsr_ptr}`
writing over the `0x98`-byte `0x00E981F0` wrapper at entry 25:

- On entering Story from the menu, 32 of the initial 40 `GraphicsManager + 0x210`
  entries (`slots 9..39`) are released cleanly (`live: 40 -> 8`), so entry 25 is
  re-allocated during Story package init — immediately after `provider_EF`
  (`0x524` B) is created in `0x0059FD00` (`0x005A0202`) on the same CRT heap.
- At `vehicle_slots=50` on Nov 8 (before `#590`), Chapter 7 load stayed under 45
  resident models, then leaving Hunters Point garage (`spawnVehicle( HUNTERS
  POINT, 850, nil)`) plus Interesting Vehicles pushed `0xEF` past 45 nodes to
  49–50 nodes. When `provider_EF` lies at `0x...8` mod 16, every 16-byte map
  node (`+0x248 + 16*k`, sentinel `+0x518`) starts at `0x...0` mod 16; node
  `k + 4` landed on `+0x00` of entry 25's wrapper (`ECX = 0x33ECFAE0`),
  overwriting its vtable pointer with `node->prev = 0x33ECFAA0` (`ECX - 0x40`,
  four 16-byte nodes earlier in `0xEF`'s sorted doubly-linked list).
- On the next frame, `FUN_00BABDB0` (`0x00BABE57..0x00BABE5C`) loaded
  `EDX = [ECX] = 0x33ECFAA0` (node `k`), loaded `EIP = [EDX + 0x2C]` =
  `[0x33ECFAA0 + 2*0x10 + 0x0C]` — **node `k + 2`'s `value` field, a pointer to
  a loaded vehicle's `'SPSR'` chunk** (`CHNK` / `SPID` / `Shader Param Vehicle
  Id`, immediately adjacent to `UPVH (Vehicle Hierarchy)` in `NONR`) — and
  executed `call eax`.
- Because `Driver.exe` 1.04 has `DllCharacteristics = 0x8000` (`NX_COMPAT =
  false`), the CPU executed the `'SPSR'` header bytes (`43 48 4E 4B ...`, valid
  x86 single-byte `inc`/`dec`/`push`/`add` opcodes) straight into `Shader Param
  Vehicle Id` until faulting on an invalid write (`0x827CE55B`) at
  `EIP = 0x3434A16E`.

### Runtime verification (confirmed-runtime, 2026-12-21)

Headless VM runs on `origin/master` (with `#590`, `#624`, `#868`, `#877`;
25-package overlay containing `forza.fm4.POR_CarreraGT_03` as ID 1, Chapter 7
50-slot 36-model static traffic set + Interesting Vehicles with `-Traffic`,
`crash_log=1`, `slots_trace=1`, and a temporary read-only diagnostic hooking
`0x00BACD7A`, `0x00BABB25`, and `0x006994D6` to audit every `GraphicsManager +
0x210` acquire, release, thread ID, and per-frame vtable check, reverted before
commit):

| Run | Slots | Scenario | Map peaks (`ED`/`EF`/`EC`/`A0`) | `gm210` live / acq / rel / full | `bad_vt` / `cross_tid` | Peak private | Outcome |
| --- | ---: | --- | --- | --- | --- | ---: | --- |
| `vm2-20261221-104847` | 50 | Hunters Point swap (`POR_CarreraGT_03`) + `enterGarage(6)` + 8 extra models | `50 / 50 / 50 / 50` | `128 / 228 / 32 / 68` (21,000+ frames) | `0 / 0` | 1219 MB | **passed** (`finished`, 0 faults) |
| `vm1-20261221-104923` | 60 | Hunters Point swap (`POR_CarreraGT_03`) + `enterGarage(6)` + 8 extra models | `52 / 52 / 52 / 52` | `128 / 238 / 32 / 78` (21,000+ frames) | `0 / 0` | 1233 MB | **passed** (`finished`, 0 faults) |
| `vm1-20261221-110316` | 50 | Hunters Point swap (`POR_CarreraGT_03`) + 90 s dense traffic (peak 56 cars / 31 ports in 250 m) + live unload 8 & reload 8 models (37 package reads) | `50 / 50 / 50 / 50` | `128 / 228 / 32 / 68` (4,800+ frames) | `0 / 0` | 1226 MB | **passed** (`finished`, 0 faults) |
| `vm2-20261221-110402` | 60 | Hunters Point swap (`POR_CarreraGT_03`) + 90 s dense traffic (peak 50 cars / 29 ports in 250 m) + live unload 8 & reload 8 models (35 package reads) | `52 / 52 / 52 / 52` | `128 / 238 / 32 / 78` (4,800+ frames) | `0 / 0` | 1240 MB | **passed** (`finished`, 0 faults) |

In all four runs, every `0x00BABEB0`, `0x00BAB710`, and `0x00BABDB0` call ran on
the main thread (`cross_tid = 0`), every release cleared its slot (`cleared = 1`),
zero acquires or releases occurred after Story package init (including during
garage entry, Hunters Point swap, dense traffic, and live unload/reload), and
every one of the 128 `GraphicsManager + 0x210` entries retained vtable
`0x00E981F0` across every frame (`bad_vt = 0`). The default `vehicle_slots=35`
remains unchanged (`#587`).
