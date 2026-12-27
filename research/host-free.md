# Host-free vehicle builds

`port_car`, `port_batch` and four-wheel FH4 builds use the ASYM Desanne
(266) as a common template. The hierarchy, collision hull, damage fields,
plates, handling and metadata come from the generated car. The template
still supplies material slots and an interior fallback. See
[single-template mode](#single-template---host-free-mode) for the remaining
dependencies and the validation runs.

| Selection | Behaviour |
| --- | --- |
| Default or `--host-free` | Generate against 266 |
| `--legacy-host` | Use [per-car donor ranking](hosts.md) |
| `--host <id>` | Use that donor |
| `--host <id> --host-free` | Generate against the chosen template |
| Middle axle | Fall back to a six-wheel donor |

## Original donor baseline

At `9e7c2aa0`, 721 ports used 98 different hosts. All had Forza sound.
Of the 54 cars with explicit in-race clips, 38 inherited no animation
tracks. Only seven of 31 wing cars assigned LOD 1 geometry to an animated
spoiler. The [source inventory](forza-animation.md) also explains the
seven missing or malformed declarations. See [panel playback](panel-playback.md),
[active aero](active-aero.md) and [pop-up lights](pop-up-headlamps.md)
for the resulting implementations.

For the `9e7c2aa0` baseline, use `cars` in `dngvehicles.json`. Count repeated
non-null IDs in each car's `lights.lamps` and rejected groups in
`lights.unlit`. Join `host` to vanilla UPVH records and check
`damage.sections["1"]` for LOD 1 spoiler assignments.

To replay the new lamp allocation, run
`uv run python tools/re/light_table_spike.py survey <batch>` with the
completed baseline batch and cached sources. Separate instructions cover
the [original animation ZIPs](forza-animation.md#scope-and-reproduction),
[exhaust mounts](exhaust-mounts.md#offline-replay),
[marker occurrences](marker-roles.md) and [collision bounds](pdl.md).

## Repeating the field inventory

Use a small batch that wrote both `batch-report.json` and `dngvehicles.sp`.
A packages-only build lacks the merged archive that `diff` reads.

```powershell
New-Item -ItemType Directory -Force out/hf
uv run python tools/re/host_free.py rules --json out/hf/rules.json
uv run python tools/re/host_free.py diff --build out/batch/b1 --json out/hf/diff.json
uv run python tools/re/host_free.py inventory --rules out/hf/rules.json --diff out/hf/diff.json
```

`diff` matches records by type, role and occurrence, then compares the
corresponding table entries. The vanilla rules below cover 150 vehicles.
The `FIELDS` classifications in the tool describe the October 2026
donor build. Its counts belong to those 573 ports, before #389.

## Rules the vanilla fleet follows (confirmed-static)

`host_free.py rules` over the 150 vanilla UPVHs. These are the rules a
generated hierarchy has to keep, and whether a generator can rely on them.

| Rule | Holds on |
| --- | ---: |
| record 0 is the only root (type 4), subtree = record count | 150 / 150 |
| the root's children are the chassis records (type 5), then one role-38 part holding everything else | 143 / 150 |
| markers, lights and gauges (types 3, 17, 18) are leaves | 148 / 150 (267, 268: a role-0 marker holds the hubs) |
| records with a part UID are exactly types 1, 2, 5; every UID is a full-entry MODL part | 150 / 150 |
| marker, hinge, body, gauge, mirror, light, LOD-link, attachment and wheel indices: 0..n-1, each once, in record order | 150 / 150 each |
| collision offsets fall in record order, the root's model last in the PDL | 150 / 150 |
| PDL model count = records with a collision model | 149 / 150 (273) |
| +0x34 transform slot over part records: 0, 1, 2 ... in record order, some parts without one | 150 / 150 |
| +0x2A panel-data index over part records: from 0 in record order, steps of 0 or 1 | 150 / 150 (strictly +1: 129) |
| +0x0C bit 0, +0x16, +0x18 = `damage._tree_fields` | 10,956 / 10,959 records |
| +0x0C bit 1 = a wheel record below this one (not counting itself) | 10,959 / 10,959 |
| +0x0C bit 4 only on the root | 10,959 / 10,959 |
| +0x0C u32 = full descendant type + hinged-descendant bitmask (`upvh.subtree_masks`) | 10,959 / 10,959 |
| +0x10 bit 0 = type 1 (panel damage enabled; 14 wheels ignored by `00880460`) | 10,945 / 10,959 (3,717 / 3,717 type-1) |
| +0x10 bit 2 = mirror index >= 0 (wing-mirror spring, `00874B00`/`008A3820`) | 10,959 / 10,959 |
| +0x10 bits 22..23 = 0 on disk (overwritten at load time by `0088E401..0088E439`) | 10,959 / 10,959 |
| +0x24, +0x2E optional table indices = -1 | 10,959 / 10,959 |
| +0x2D cargo detach bits 0..1 = 0 (`role == 0x58` in `0089DAA0`, 0 vanilla) | 10,959 / 10,959 |
| +0x36, +0x3C root-hull primitive link = (-1, 0) | 10,942 / 10,959 |
| +0x38 alternate PDL collision offset = -1 | 10,958 / 10,959 (`273` rec 29 = `2960`) |
| a parent lists its light children before all its other children | 2,917 / 2,917 parents |
| gauge children come right after the lights (all under role 185) | 145 / 145 |
| a light's parent is a part record | 2,179 / 2,179 |
| light ids are a permutation of 0..n-1 | 150 / 150 |
| light id = table index | 1 / 150 (ids run backwards within each parent's group) |
| light +0x20, +0x24 = pi, pi; position w 1, direction w 0 | 2,179 / 2,179 |
| light +0x30..0x3F: one value per vehicle (3 values cover 123 entries) | 150 / 150 |
| hinge +0x28..0x2F zero, pivot w 1, axis w 0 | 2,616 / 2,616 |
| hinge (limit, param) = the most common value for its (type, role) | at least 2,565 / 2,616 |
| body 4x4 identity, +0x90 zero | 3,438 / 3,462 |
| wheel quaternion (0, 1, 0, 0) at -x, identity at +x | 594 / 620 (the rest: camber, 0.2 deg) |
| attachments hang on role 85/86 markers; +0x10 is an exterior MODL part | 150 / 150; 864 / 875 |
| stock animation has four keys per descriptor (+0x26 and +0x2E, both u16) | 150 / 150 |
| header +0x30..0x31 zero | 150 / 150 |
| header type 26, +0x1C..0x25 zero, +0x38..0x4F 0xFF | 150 / 150 |
| header +0x34 = 0x0CE8 and +0x54 constant | 148 / 150 (192, 257) |

A lookup by (type, role) predicted only about 96% of the record flags.
The [UPVH reader analysis](upvh.md) explains the exceptions. In particular,
`+0x0C..+0x0F` is one descendant mask, reproduced exactly on 10,959 of
10,959 records by `upvh.subtree_masks`. `upvh.record_flags` supplies the
flags at `+0x10`. A zero mask can hide an entire subtree.

Where lights hang (parent role, 2,179 lights): rear lamps under the chassis
part 38 (802), the rear bumper 36 (131), the boot 5 (115), misc 0 (61), the
hatch 124 (11). Front lamps under the head lamp parts 50 and 51 (298 each),
the front bumper 35 (130), the front structure 37 (101), misc 0 (68), the
bonnet 4 (42), the wings 33/34 (33 each), the mirrors 40/41 (20 each, side
repeaters).

Marker parents (most common): 47 steering, 10/11 seats, 71/72, 76, 92 and the
85/86 attachment markers under the chassis part 38; 77 exhaust under the exhaust
parts 15/136 (237) or 38 (43); 69/70 under the head lamp parts; 65/67 under the
front doors; 73/74 under the mirrors; 63 under glass; 64 under glass or the boot;
46 under the front bumper; 75/81 under the front structure.

Engine limits that bound a generated hierarchy: 32 lamp objects per car and 32
`g_v4LightColours` (entry 0 = no lamp), so at most 31 lamps
(`lights-re.md`); 32 panel transforms (`g_PanelTransforms[96]`, slot at most 31)
and 64 panel-data entries (`g_v4PerPanelData[64]`) (`damage.md`); 4 exhaust
slots with no bounds check (`upvh.md`). The vanilla maxima are 27 lights, 32
markers, 25 hinges, 31 bodies, 91 records, slot 26, panel-data index 31,
10 to 32 collision models with 1 to 10 primitives each.

## Original field inventory

The commands above print the per-field table. The original run classified
generated, adjusted, copied and unexplained donor fields separately.

| | generated | adjusted | copied | copied blind |
| --- | ---: | ---: | ---: | ---: |
| UPVH fields (table rows) | 14 | 16 | 22 | 18 |
| VO3D parameters | 27 | 68 | 19 | 67 |
| other per-vehicle chunks | 4 | 2 | 2 | 1 |

Across 573 cars, 8,454 markers and 3,380 attachments kept donor
positions. See the [marker audit](marker-roles.md) for the consumers.
For the 67 unexplained VO3D parameters see [handling](handling.md),
“Blind VO3D parameters decoded”. These counts predate generation and
cannot be used to infer which fields still need a donor.

### Single-template `--host-free` mode

The command-line defaults changed on 2026-12-26. The low-level
`ConvertOptions.host_free_hierarchy` option still defaults to false.
The mode participates in the car store key.

| Output | Source and checks |
| --- | --- |
| UPVH and MODL | [Hierarchy generator](hierarchy.md) uses the 266 structural schema and Forza geometry. [Lights](lights.md#generated-light-entries) bind to the generated panels. |
| Root collision | [PDL](pdl.md) derives a two- or three-box root hull from the silhouette and wheel arches (#1137). |
| Plates, crush and decal fields | [Mesh generation](host-free-mesh.md) covers standard plates (#1130), `s12` and `UV1` (#1138). |
| Occupant and metadata | [VSCT](vsct.md) and [vehicleStats](vehiclestats-meta.md) cover the rig, category, transmission, garage values and package output. |
| VO3D | [Handling](handling.md) starts from `FUN_0088AC20` defaults, applies geometry and Forza data, then settles the hubs and fits the sound. |
| Engine | [Sound bank selection](engine-sound.md) uses the engine match independently of the vehicle template. |

**What still comes from vanilla.** The template supplies MACO materials,
a chassis texture slot and interior layout. The interior remains when
cockpit conversion is disabled or fails. The base effects use SSIC
shaders. Six-wheel vehicles still use their own donor.

**Sound fallback and palette capacity.** With no Forza audio, the
408,592-byte VSRT on 266 left 37,872 bytes of the 0x6D000 NONR buffer.
In the `a9a3223e` sweep, 13 active-spoiler cars overflowed and 206 of
the remaining 708 reached 440,000 bytes before the sound pass. The
Aventador retained only one colour. The converter now installs bank 236
(Pontiac Trans Am, 284,384 bytes) before conversion unless overridden by
`--sound-host`. This frees 124,208 bytes before the palette is trimmed.

**FH1 and FM4 sweep (2026-12-26).**
- **Full 721-car `ocean` sweep (`--roster --cache-only --packages --no-archive`,
  default host-free, commit `74c7c004`):** **`721/721` built, `0` failed**,
  `721/721` `upvh lint ok`, `721/721` `fallback=None`, `721/721` derived `VSCT`
  and `vehicleStats`, `721/721` `host_free_mesh=True`, `721/721` `dsfcar.validate`
  with `0` problems, `0/721` cars with `NONR >= 440,000` (max `NONR = 362,464` B
  = `0x587E0` on `AUD_TT_07`, `+84,000` B headroom under `0x6D000`), and
  `0/721` paint truncations (`LAM_LP7004_12` keeps all 11/11 factory colours,
  `LAM_DiabloSV_97` 10/10, `MAZ_RX7_97` 5/5, all 13 active-spoiler cars pass
  with `+84,000..+113,952` B headroom). Local ISO + `--no-forza-sound` checks on
  `BUG_VeyronSS_11` (`NONR 0x5F290` with Forza sound / `0x52D10` without) and
  `LAM_LP7004_12` (`0x56E00` / `0x50CB0`, 11/11 colours in both modes) confirmed
  full palette preservation alongside Forza engine audio.

**FH4 host-free pipeline migration & 759-car sweep (2026-12-26):**
Earlier FH4 manifests without `host_free` keep their donor selection.
Six-wheel builds use 152 for the Mercedes G63 AMG 6×6 and Hennessey
VelociRaptor 6×6.
- Full 5-pillar wiring in `build/fh4.py`: passes FH4 `ForzaInfo` (using
  `Data_Car_Buckets` via `host_select.FH4_CAR_BUCKETS`, since FH4 repurposed
  `Data_Car.FamilyBodyID` into Horizon divisions with 418 cars set to `1 = None`)
  into `port_car.build_car` so `derive_host_free_vsct` receives the car's real
  body class, year, and `List_UpgradeDrivetrainTransmission` CVT/EV flag; passes
  derived `VSCT` into both `clone_vehicle.register_clones` and
  `car_package.make_bytes`; wires `vehiclestats_meta` (using
  `FH4_BUCKET_TO_FAMILY`, `26/28 = 92.9%` on vanilla pairs in FH4 vs `4/28 = 14.3%`
  raw) into both `dngvehicles.lua` and `.dsfcar` `manifest["garage"]`; verifies
  `handling_dsf.synthesize_vo3d(..., fh4=True)` (`source="dsf-synth"`) and
  `plates.plan(..., host=None)` alongside FH4 `Plate` locators (`#1135`).
- **Full 759-car offline DB/metadata sweep (`fh4_gamedb.slt` + all 759 player
  archives):** `759/759` passed with `0` errors across `_host()` (`757` default
  `(266, True)`, `2` 6-wheelers `(152, False)` vs `96` legacy donors),
  `host_select.forza_info`, `_transmission_info` (`6` CVT/single-gear EVs),
  `derive_vsct_spec`, `vehiclestats_meta.derive`, and
  `handling_dsf.synthesize_vo3d(..., fh4=True)` (`1` car with `TopSpeed-mph = 0`,
  `LAM_Bellissima_17`, handled via `host_speed_limit=True`).
- **Paired 6-car fleet verification & confirmed-runtime VM probe (`vm2-20261226-094513`):**
  Built paired `--legacy-host` vs default host-free across 5 diverse 4-wheel
  archetypes (`POR_911GT3RS_16` `240->266`, `JAG_IPACE_18` EV `250->266`,
  `FOR_RangerRaptor_19` RHD pickup `203->266`, `MAZ_MX5_16` open-top roadster
  `126->266`, `LR_Defender_97` `239->266`) plus 6-wheel control
  `MER_G63AMG6x6_14` (`152->152`, byte-identical `car.sp` and exact `0.0` pixel
  diff). All `12/12` pass `upvh lint` (`0` problems) and `dsfcar.validate` (`0`
  errors); all `5/5` host-free cars confirm `handling.source="dsf-synth"`,
  `damage.host_free_mesh=True`, exact derived `VSCT` bytes in `car.sp`, derived
  `vehicleStats` in `dngvehicles.lua` and `manifest["garage"]`, FH4 rear
  `forza-locator` + standard host-free plates, and `NONR` `0x51070..0x5C2E0`
  (`+77..+122 KiB` headroom under `0x6D000`). Headless VM probe
  `vm2-20261226-094513` (`-Vm -Asi out\asi\dsfcars.asi -ProbeIds '1,2,3,4,5'
  -ShotSeconds 3 -WaitSeconds 480 -DriveSeconds 4 -Damage -DamagePanels -Views
  'left,front,nose+lit'`) passed `5/5` with `stage=finished crashed=False`: clean
  `vehicleStats` registration, spool/spawn, driving (top `69.5 mph`),
  `fullVisualDamage`/`forceOpenPanels`/`removeAllPanels`, lit lamps, rear/front
  plates, and LHD/RHD cockpit/driver rig.

**FH1/FM4 runtime validation (2026-12-26).** The paired package builds
compared legacy donors 227/147/211/252/248/250/135 with template 266
using `--packages --gui`. The seven cars were
`NIS_370Z_10` (coupe, `rig=0` `DriverSport`), `BMW_M5_12` (sedan, `rig=1`
`DriverSaloon`), `LAM_DiabloSV_97` (low supercar, `rig=4` `DriverSport_t` via
roof-clearance promotion), `FOR_F350SuperDuty_08` (heavy pickup, 4-primitive
3-box hull, `LARGE`, 16-char sanitized VSCT name, `cat=0x0b`), `MER_300SLR_55`
(open-top classic roadster, `rig=0`, `cat=0x16`), `NIS_Leaf_11` (EV, `Electric`,
`is_automatic=1`), and `FER_512TR_91` (mid-engine pop-up headlamps, `rig=0`).
All `7/7` pass `upvh lint` (`0` problems), `7/7` `dsfcar.validate` (`0`
problems), `7/7` `host_free_mesh=True` with `0` non-lit body shatter-tile
leaks, `7/7` standard synthesized front/rear plates (`spec="standard"`), exact
derived `VSCT` bytes in both `dngvehicles.sp` and `.dsfcar`, and full derived
`vehicleStats` fields in `dngvehicles.lua` and `car.json` (with `0` extra fields
in the legacy builds). Paired `ocean` in-game probes (`-Packages -Damage
-DamagePanels -DamageSide -Views 'left,front,nose+lit' -DriveSeconds 4`, runs
`ocean-20261226-053952-r0`/`053952`, `ocean-20261226-060258`/`060237-r0`,
`ocean-20261226-060237`/`060315`) passed `7/7` with `0` crashes: exact `0.0 mm`
`DriverEye` X/Y parity on `NIS_370Z_10`, `LAM_DiabloSV_97`, and `FER_512TR_91`,
matching `DriverSport_t` head clearance under the Diablo roof, synthesized
front/rear plates moving cleanly with detached bumpers, clean synthesized `s12`
crush and `UV1` scratches/scuffs, and raised lit pop-up headlamps on
`FER_512TR_91`.

In the earlier UPVH and VO3D comparison, six cars passed lint and
the paired damage runs (`vm1-20261226-000013` vs `vm1-20261226-000534`).
Camera height differences stayed within 10 mm across Normal, Bonnet and
DriverEye. The 370Z reached 63.9 vs 64.1 mph and the M5 75.3 vs 75.2 mph.
See [hierarchy.md](hierarchy.md) for the isolated generator checks.

## Validation before replacing a donor

Exercise one part of the hierarchy at a time against the same donor build.

| Change | Failure to check | In-game check |
| --- | --- | --- |
| Generated type-17 leaves | Stale indices after edits, light ID overflow or lamps breaking with the wrong panel | `-Lights`, `-Damage -DamagePanels` and `-DamageSide` |
| Markers and collision | Four exhaust slots, changed PDL size or offsets, unresolved primitive flags | Exhaust, cockpit and chase views, kerb runs and side impacts |
| Panel tree | Slot order, missing MODL parts, hinge stack and glass attachment | Force doors open, damage each side and run `-GlassLadder` across body classes |
| Handling base | Loss of driving feel when replacing donor ratios with absolute predictions | Held-out tests on the 48 pairs and the launches and handbrake runs in [handling](handling.md) |

Out-of-order panel indices crashed `forceOpenPanels` in
`vm2-20261029-030631`. A door with flag +0x0C bit 0 and no part child
also crashed it on the Devon in `vm1-20261029-024550`.

## Open

- Six-wheel generation and the remaining material, sound and interior
  dependencies described above.
- Detached-panel contacts and source hull coordinates. See [PDL](pdl.md)
  for the decoded primitive flags and root tests.
- Runtime coverage for attachments 85/86 (#394). The [marker audit](marker-roles.md)
  found no static readers for roles 69–76 or 92.
