# Pop-up headlamps in the 721-car build

Issue #122. This experiment separates the choice of a chassis, the
Headlights switch and the motion of a named mesh. Everything under
`tools/re/popup_*` is a probe. No shipping plugin or port uses these
descriptors.

## Source inventory (confirmed-static)

Read the selected ZIP for each of the 721 rows in the 9e7c2aa0 roster
described in [Forza animation](forza-animation.md). Check the CRC of each
cached main carbin and the 718 available cockpit carbins against that ZIP.
Match `<base>up` to `<base>down` or `<base>` case insensitively within
the same file, then count decoded triangles by LOD. Also check the 719
separate LOD0 carbins for an `up` or `down` name before the big-endian
section version, including alternatives without a counterpart in that
file. The separate LOD0 check added no further cars. None of the 54
other animation files (70 total) supplied another headlight group with
a multi-control curve.

| Evidence | FH1 | FM4 |
| --- | ---: | ---: |
| In-race headlight clips only | 12 | 0 |
| Both clips and alternate meshes | 4 | 0 |
| Alternate meshes only | 0 | 31 |

That gives **47** candidates. The old 28 pairs plus seven DLC pairs
give 35. All 35 select the parked sections and exclude the raised ones
on the main carbin. None has both states in the cockpit carbin. The
other 12 cars need no section named `up` to have moving headlamps.

All 16 in-race cases have the same CarAnimationEvents part `headlight`,
default `Closed`. Headlight >= 0.1 requests `lightsdown_to_lightsup`
and Headlight <= 0.9 requests `lightsup_to_lightsdown`. Both triggers
specify 1.0 second. CarAttribs selects 0..1.66 and 1.66..3.33 seconds
on the GR2 at 1/60 s per step. Its total duration is 3.333333 s on 15
cars and 3.266667 s on MAZ_RX7_97. The opening endpoint is inside
every clip. The event duration, source sample times and DSF clock are
three different quantities. Do not turn the XML thresholds into a DSF
switch. Each of the 32 named meshes has indexed draws at LODs 1..5 in the
main file and LOD0 in the cockpit file. Exclude the `damage_` paths.

### Moving sections and current full-entry ownership

The counts are LOD1 triangles on the two GR2 meshes in left/right order.
The selector reads every reported LOD in `damage.sections`, requires a
single private transform per mesh, then checks the actual hierarchy.
Eight cars pass in that build, 6,784 triangles in total. The section
stems are `headlightL` and `headlightR` except where noted.

| Car | Triangles | Probe or reason excluded |
| --- | ---: | --- |
| MAZ_RX7_97 | 430/430 | private slots 18/17 |
| BMW_M1_81 | 378/378 | 12/11, both names end in `down`, separate up draws only at LOD5 |
| CHE_CamaroSS_69 | 150/150 | 15/13, covers swing sideways |
| CHE_CorvetteStingray_67 | 806/806 | 11/10, pods roll over |
| DOD_ChargerRT_69 | 1179/186 | fixed glass shares a slot, assignment varies by LOD |
| FER_355Challenge_95 | 250/250 | 13/12 |
| FER_F40_87 | 260/260 | glassLHL and glassRHL share the slots |
| FER_GTO_84 | 600/600 | 13/12 |
| LAM_Countach_88 | 492/492 | 19/15, both end in `down`, separate up draws at 1..5 |
| LAM_DiabloSV_97 | 286/286 | 15/13 |
| LAM_MiuraP400_67 | 457/457 | glassLHL shares a slot |
| LAN_Stratos_74 | 857/853 | nested type-1 lamp children, up at 3..5 left and 1..5 right |
| LOT_ElanSprint_72 | 580/580 | chassis, separate up at 1..4 |
| MAZ_Miata_94 | 479/479 | chassis |
| PON_GTOJudge_69 | 230/230 | only `_Cover` moves, fixed lamps and glass share its slots |
| TOY_Sprinter_85 | 376/376 | chassis |

The [independent-panel writer](hierarchy.md) demonstrates how to add
private transforms, but its spoiler allocator requires a different owner.
Never rotate an entire chassis, fixed glass or the nested pair to get
one cover moving. The exclusive assignment check covers the full-entry
report. Verify the actual vertices of other entries separately.

### Alternative meshes without a race clip

All 31 FM4 cars have both sides open and shut at LOD1. The seven
additional cars are ALF_Montreal_70, BMW_850CSi_96, BMW_M1Design_81,
MAZ_RX7_85, PON_FieroGT_88, POR_914_70 and POR_944Turbo_89.
The remaining 24 are ACU_NSX_97, CHE_CamaroZ28_69,
CHE_CorvetteGrandSport_96, CHE_CorvetteZ06_02, CHE_CorvetteZR1_70,
DET_Pantera_71, DOD_ChargerDaytona_69, FER_355Berlinetta_94, FER_512TR_91,
HON_NSXR_92, JAG_XJ220_93, LOT_Esprit_02, LOT_EspritTurbo_80,
MAZ_RX7_90, MAZ_RX7SpiritR_02, MIT_Starion_88, MRC_CougarEliminator_70,
PON_TransAm_02, PON_TransAmGTA_87, TOY_2000GT_69, TOY_CelicaSupra_84,
TOY_MR2GT_95, TOY_MR2SC_89 and TOY_Supra20GT_92.

* The two Supras have GR2 files without an in-race event. Their 28
  and 32 headlight groups respectively have no multi-control position,
  orientation or scale curves. Mesh names alone cannot establish travel.
* BMW_850CSi_96 has both a plain section and a `down` section beside
  each `up`. Both are selected at rest. MIT_Starion_88 has separate
  up/down glass too. A suffix replacement could hide fixed lamps.
* ALF_Montreal_70 lacks LOD5 up, MRC_CougarEliminator_70 lacks both
  states there. CHE_CamaroZ28_69 has only down in its separate LOD0 file.
  Different topology also precludes a general rigid fit. At LOD1 the
  NSX-R has 98 triangles per closed side and 512/514 open.

## DSF chassis selection (confirmed-static, PC 1.04)

The type-5 role is a bit field.
008905A9 calls 0088CC50. For each type-5 record, 0088CC9F..0088CCD5
uses the low byte as index i and counts bit 8 into spec+30E.
0088CDB2..0088CDE1 sets the bit-9 choice at spec+30D. Bit 10 is stored
in the variant at +28. 0089E4A0 counts all entries at spec+30C.
0089E430 stores the full UID and the two UIDs reached via record +3E,
their resolved part pointers and a model mask in spec+8+0x30*i.

0088CD60..0088CD93 includes model bit `1 << record[+2A]` when a type
1, 6, 2 or 7 record other than role BF has bit i set in u16 +32. This is a
model mask. Two records can have the same model and different transform
slots. 00871EC0 also checks variant count, gets the live choice from
008E5E50, and uses +32 at 00871F53 before acting on excluded records.

* 008D1515..008D160E stores the spawn argument at object+5DA. FF or an
  index outside +30C takes the random path, truncating the result of
  00BA6BA0 times +30E. 008D1614..008D1665 caches the three part pointers
  at object+4B0, +4B4, +4B8. At reset 008D8C1E..008D8C44 takes zero
  directly when +30E is positive.
* 008D7330 can change to the bit-9 variant, refreshing all three pointers.
  None of the stock pop-up cars declares that bit. If object+558 exists,
  008D7367 calls 008E63E0. This stores the index at +99 and loads the
  variant model mask, but also zeroes the next five words and resets
  further state. Replaying this on a switch could undo damage.
* 210, 211 and 213 store roles 101 then 100 (hex), in that file order.
  Opposite masks FFFE/0001 share a model per side. On 217 roles descend
  103..100, and the paired masks are FFF9/0006. The extra role-0 part
  uses 0005. A hard-coded bit meaning “headlights” would be wrong.

### Variant test (confirmed-runtime)

Swap adjacent low-byte indices in the chassis records and exchange the
corresponding bits in +32, leaving geometry, animation, all UIDs, light
flags and LOD links intact. The original full mask 4 triangle counts on
210 are 6,202/5,918, on 213 7,932/7,750 and on 217
6,900/6,620/7,108/6,412 in variant order. The two-choice cars should
show opposite geometry if the same index is selected.

Headless runs `vm1-20261220-214154` (vanilla) and
`vm1-20261220-214456` (permuted) both finished. See [paired
crops](https://github.com/xob0t/driversf-forza/issues/122#issuecomment-7892478475).
210 and 213 were raised in the stock nose shots and down in the permuted
shots. 217 was raised with centre pod both times. The runs do not fix
the random spawn choice or identify a live variant index. No car
changed pose in place with the lamp command. Stock 213 lacks a plain
nose capture and permuted 210 lacks a labelled lit capture. In the
current clonetest.lua, `+lit` sets Headlights and `+night` clears it
while selecting a dark mood. Both keep DaytimeRunning.

## Isolated switch experiment

The [stock panel controls](panel-playback.md) have no lamp open/close
kind. Beacon kind 4 integrates yaw. The switch itself is available.
008D04A5..008D04D0 forwards light changes to 008E7AD0. At 008E7AEB
the light object stores the mask at +220. 0087B928..0087B943 retrieves
it via the live vehicle's +12E0. Headlights is bit 0. DaytimeRunning
is bit 2 and remains on even in free roam under a dark mood.

The probe keeps the original beacon update call at 0087D7F3 and then
checks for exactly two descriptors tagged `HL` (our experiment's u16
4C48). 00876FDD..00876FE4 compares a full u16, with no role filter.
00876C70 handles only 0 and 1 and 0087D310 checks for 2. The probe
requests our kind once per edge, with queue and body handling clear.
The hinge state's +87 gives direction. At rest +84 records identity
(0089A850 initialisation, 0089A344 and 0089A7DC compare with identity
via 0058E680). Damage can overwrite it. This is a test of intact cars.

Keep the parked geometry as identity. Open uses the GR2 pose at 1.66 s.
With carbin pivot p at the mesh parent's bind origin, pose (R,t) and
P = diag(-1,1,-1), set the DSF pivot to Placement.point(p), translation
to P(Rp+t-p) and rotation vector to P log(R). P is a proper rotation.
Both keys are sampled on DSF's 120 Hz clock, at zero and one evaluation
step. This tests a binary switch without assigning a travel time.
Reverse reaches zero on the first step and finishes below zero. The
fixture preserves the six opaque bytes from a stock 240 descriptor for
the experiment only. Each changed hierarchy gains 256 bytes (two hinges,
two descriptors and eight keys). Stock codecs continue to reject this
private kind. Keep the fixture out of packages and installs.

### Offline checks

The 16-car shard of the 721-car build supplied the baseline hierarchies.
Re-reading the two descriptor keys per channel as float32, applying
Rodrigues' formula around the stored float32 pivot and comparing against
the original GR2 matrix on all indexed LOD1 triangle corners gave a
maximum error of 2.69e-7 m (Stingray right). See the eight paired
renders in the issue comment. The pictures show the source materials
with only the two named sections transformed. They check placement
and pose, independent of DSF light emission.

The VM input is a fresh five-car build at d486b5d2. Reusing old chunks
with current shaders failed SSIC lamp-optics lint on eight of the 16
and was discarded. All five fresh cars passed archive lint.
`out/rc/popup/diff.json` reported changed UPVH on 304..307, no
differently drawn region at rest and no change to 308. The static
renderer has no running panel controller. Check s9 byte 0 in the
actual exterior part 0 mask 2 index buffers. There are 500/500 RX-7,
378/378 M1, 150/150 Camaro and 612/612 Countach triangles on the
selected slots, counting separate material passes. All four have
those slots in full masks 4, 8 and 16 too. No triangle straddles a
selected slot and another transform. The Camaro's moving covers have
no light IDs in s9 byte 2. Its bulbs stay behind the covers.

The damage parent of a light and the transform of its emitting vertices
are distinct. All five baseline reports show `light_generation.generated`
false due to groups spanning several damage panels. For 304, 305 and 307
the first such group is the left headlamp. For 306 and 308 it is a
position light and tail light respectively. Read the ID from the light
entry at +28, then find the slot of the type-17 parent. Record +30 is
the table index. The following pairs are left/right.

| ID | Moving slots | Light IDs drawn on those slots at mask 2 | Parent slots of those IDs |
| --- | --- | --- | --- |
| 304 | 18/17 | 8/12 | 15/15 |
| 305 | 12/11 | 6/8 | 10/10 |
| 306 | 15/13 | none | headlamp IDs 12/13 instead belong to 15/13 |
| 307 | 19/15 | 8/12 | 16/12 |

All three moving pairs with a light ID use type 1D. On 307 full
draws also reference indicator IDs 11/15, parent slots 18/14.
On 306 the fixed lights under the moving covers are type 01.
[Lamp breakage](lights.md) follows the parent. Moving a shader slot
does not in itself establish flare placement or breakage. The probe
preserves all type-17 records and all light table entries.

### Headlights test (confirmed-runtime)

Both VM1 runs used the same isolated plugin and the same nose camera
sequence. In `vm1-20261220-220559` the plugin logged installation and
zero requests. The four cars stayed shut. In `vm1-20261220-220957`
the log recorded exactly eight dispatches, each from rest. In each
triple below the car starts closed, exposes lit lamps and closes again.
See the [paired game captures](https://github.com/xob0t/driversf-forza/issues/122#issuecomment-7892865026).

| ID | Probe observe frames | First bound hinge | Mask on / return |
| --- | --- | ---: | --- |
| 304 | 03, 04, 05 | 16 | 7 / 6 |
| 305 | 10, 11, 12 | 10 | 5 / 4 |
| 306 | 18, 19, 20 | 10 | 7 / 6 |
| 307 | 25, 26, 27 | 12 | 5 / 4 |

The two mask pairs differ by Brakes. Only bit 0 toggles in each pair.
The baseline Camaro's frame 19 shows bulbs behind the grille even
though all three captures were labelled plain nose. The unchanged
F40 made no requests. Its lit probe capture caught a camera transition,
so there is no paired lit view for that control.

This establishes a switch on intact player cars. There is no evidence
here for intermediate travel time, a dark mood automatically setting
Headlights, traffic and garage updates, or a safe interaction with
damage, reset and LOD transitions. Test those paths and the descriptor
tail before shipping. For the other eight animated pairs first split
the transform assignment from the damage owner. For the 31 FM4 cars
investigate switching the relevant draw surfaces without reinitialising
the car's variant state.

## FM4 mesh-pair pop-up swap (confirmed-static, confirmed-runtime)

The 31 FM4 pop-up cars have no in-race `.anim`/`.gr2` headlight clips;
they ship separate static `<base>down` and `<base>up` meshes whose
topology often differs across states (e.g. `HON_NSXR_92` has 196 LOD1
triangles down vs 1,026 up; `CHE_CamaroZ28_69` has 300 down vs 4 up).
Driving them without reinitialising the car's variant state uses DSF's
existing 64-bit per-panel visibility mask in the render snapshot.

### Visibility mask pipeline (`Driver.exe` PC 1.04, confirmed-static)

* **Variant initial mask (`0088CC50`, `0088CD83..0088CD93`)**: builds a
  32-bit `variant_initial_mask` per chassis variant by testing
  `record.vmask & (1 << variant)` (`record + 0x32`). `0088CD83` skips
  any record with `vmask == 0x0000`, and `0088CD89` shifts a 32-bit
  register (`shl ebx, cl`), so every record with `vmask != 0` must keep
  `model < 32`. Only `0088CD83` and `00871F53` (collision shape setup
  for `collision >= 0`) read `record + 0x32`.
* **Damage state (`008E63E0`, `008E6360`, `008E63B0`)**: `[vehicle + 0x1300]`
  holds a 64-bit panel visibility mask initialised from the 32-bit
  `variant_initial_mask` (`+0x00`) with the upper dword zeroed (`+0x04 = 0`).
  `008E63B0` (`is_damaged`) compares `[damage_obj + 0x00..0x07]` against
  `variant_initial_mask`, so mutating `[vehicle + 0x1300]` directly would
  falsely flag an intact car as damaged.
* **Render snapshot copy (`0087A8E0`, `0087ABBD..0087ABE9`)**: `__thiscall`
  (`ret 0x20`) called from exactly two sites — `0087DAAF` (`E8 2C CE FF FF`,
  passing `vehicle + 0x850` straight into `008A3F40`) and `0087DD36`
  (`E8 A5 CB FF FF`, copying `0x198` bytes of `vehicle + 0x850` into the
  render-thread queue read by `008A2192` -> `008A3F40`). Copies the full
  64-bit `[vehicle + 0x1300]` into `[vehicle + 0x850 + 0xA0..0xA7]`.
* **64-bit panel visibility cull (`008A3F40` at `008A456B` clean exterior
  kind 2, and `008A3820` at `008A3D6E` damaged full kind 0)**: both loops
  test the full 64-bit `[snapshot + 0xA0..0xA7]` against
  `1ULL << record.model` (`call 00C28F60` `__allshl`). When the bit is 0,
  `0049A440` zeroes the panel's 4×4 transform matrix, collapsing hidden
  geometry to degenerate zero-area triangles across all LODs.
* **Traversal, physics, and lights**: `0088E310` does not filter on
  `vmask`, so `vmask == 0` records remain in `vehicle + 0xAC0`.
  `008A3410` skips `body == -1` records. `008E82B0` / `008E84A0` walk
  type-17 light records independently on left/right by light X coordinate
  (`[ebp]`), so grouping both sides into a single `(DOWN, UP)` pair
  preserves independent L/R headlamp breakage.

### Converter and ASI design

* **Pairing rule (`active_aero.popup_swap_pairs`)**: pairs every
  `<base>up` section with an explicit `<base>down` section present in
  the stowed body (case-insensitive, excluding `damage_*`). Only FM4
  mesh-pair cars without `headlight_articulated` enter this path; all 16
  FH1 animated cars stay on `0x4C48` (`POPUP_HEADLAMP`).
* **Why `ALF_Montreal_70` is excluded (data-derived)**: inspecting
  `ALF_Montreal_70.carbin` shows no `<base>down` sections — its closed
  upper eyelids are permanently fused into `body`, `headlightL`/`headlightR`
  are the four fixed quad headlamps, and `headlightLup`/`headlightRup`
  are only the lowered eyelid trays. Swapping out `headlightL`/`R` would
  remove its headlamps; adding `headlightLup`/`Rup` would draw double
  eyelids. Requiring an explicit `<base>down` counterpart handles this
  with zero per-car exceptions.
* **UPVH allocation (`POPUP_SWAP = 0x4C53` `"LS"`)**: allocates two
  bodyless (`body = -1`), hinge-less (`hinge = -1`) type-1 children
  under role 37 (`chassis`): `DOWN` with `vmask = 0xFFFF` and `UP` with
  `vmask = 0x0000`, adding `+1` visible model, `+2` transform slots, and
  `0` hinges. `_renumber_with_new` (and `tree._renumber_part_nodes`)
  assigns all `vmask != 0` models strictly monotonically `< 32` first,
  then defers `vmask == 0` models to `N..` (`< 64`), so max-model hosts
  146 (`CHE_CamaroZ28_69`) and 175 (`DOD_ChargerDaytona_69`,
  `MRC_CougarEliminator_70`) keep `maxVisM == 31` and place `UP` at
  `model = 32` without wrapping `0088CD89`. Without `dsfcars.asi`,
  `vmask == 0` stays masked out in `variant_initial_mask` and cars fall
  back cleanly to stowed pods.
* **Lamps, AO, collision, cockpit, and static renders**: `LampPlan` suppresses
  stowed `<base>down` `HEAD` emitters so closed pods never glow or
  create duplicate lights, clusters `UP` emitters separately as `0x01`
  (`Headlights`-only), and keeps covered front `HEAD` bulbs `0x01` on
  cover-only swaps (`CHE_CamaroZ28_69`). `DamagePlan` collision/damage
  boxes, shadow mask, bonnet camera, and `ChaseCabin` see only stowed
  geometry; `body_skies` AO bakes stowed and raised states separately.
  `cockpit.convert_interior` pulls promoted LOD-1 `UP` sections into
  kind 1 (skinned to `UP`'s `(slot, model)`, sampling main-carbin
  `nodamage.xds`/`Lights.xds`, visibility-culled and AO-baked with
  `DOWN` excluded) and skins outer-shell `DOWN` sections to `DOWN`'s
  `(slot, model)` (see `research/cockpit.md`, "FM4 `0x4C53` mesh-pair
  pop-up headlamps in cockpit view (#909)"). `car_render.py` filters out
  triangles whose `s9.byte1` belongs to a model whose type-1 records all
  have `vmask == 0` across kinds 0, 1, and 2, keeping static garage
  pictures and `render_compare` at rest clean.
* **Runtime hook (`tools/asi/src/mod_popup_lamps.cpp`)**: hooks both
  `0087DAAF` and `0087DD36` (`call 0087A8E0`). After the original copy,
  when `[lights + 0x220] & 1` (`Headlights` bit 0) is set and the
  snapshot still has any `DOWN` bit set (`(mask & down_bits) != 0`), it
  clears `down_bits` and sets `up_bits` in `[vehicle + 0x850 + 0xA0..0xA7]`
  without touching `[vehicle + 0x1300]` or triggering `008E63B0` damage
  state. Works identically on clean exterior (`kind 2`) and damaged full
  (`kind 0`) across all LODs.

### 31-car FM4 audit (built and archive-linted)

All 31 FM4 candidates built and passed archive lint (`out/popup-after` +
`out/popup-fm4-rest`). 30 of 31 bind with `0x4C53` (`0` added hinges,
`maxSlot <= 29`, `maxVisM <= 31`); `ALF_Montreal_70` stays fixed.

| Car | Host | Pairs | LOD1 tris (down/up) | Mode | Max slot | Max vis model | Swap models (down/up) | `0x01` lamps | `0x1D` lamps |
| --- | ---: | ---: | ---: | --- | ---: | ---: | --- | ---: | ---: |
| ACU_NSX_97 | 227 | 2 | 204/560 | `0x4C53` | 25 | 26 | 20/27 | 2 | 2 |
| ALF_Montreal_70 | 161 | 0 | 0/0 | fixed | 22 | 24 | - | 0 | 2 |
| BMW_850CSi_96 | 135 | 2 | 772/772 | `0x4C53` | 24 | 27 | 20/28 | 2 | 2 |
| BMW_M1Design_81 | 205 | 2 | 756/756 | `0x4C53` | 22 | 24 | 18/25 | 2 | 2 |
| CHE_CamaroZ28_69 | 146 | 2 | 300/4 | `0x4C53` | 29 | 31 | 25/32 | 4 | 0 |
| CHE_CorvetteGrandSport_96 | 161 | 2 | 248/852 | `0x4C53` | 24 | 25 | 19/26 | 2 | 2 |
| CHE_CorvetteZ06_02 | 161 | 2 | 232/688 | `0x4C53` | 24 | 25 | 19/26 | 2 | 2 |
| CHE_CorvetteZR1_70 | 161 | 2 | 980/980 | `0x4C53` | 24 | 25 | 19/26 | 2 | 2 |
| DET_Pantera_71 | 161 | 2 | 1292/1292 | `0x4C53` | 24 | 25 | 19/26 | 2 | 0 |
| DOD_ChargerDaytona_69 | 175 | 2 | 1464/1464 | `0x4C53` | 25 | 31 | 27/32 | 2 | 0 |
| FER_355Berlinetta_94 | 125 | 2 | 500/500 | `0x4C53` | 24 | 25 | 20/26 | 2 | 2 |
| FER_512TR_91 | 135 | 2 | 1372/1372 | `0x4C53` | 24 | 27 | 20/28 | 2 | 2 |
| HON_NSXR_92 | 227 | 2 | 196/1026 | `0x4C53` | 25 | 26 | 20/27 | 2 | 2 |
| JAG_XJ220_93 | 240 | 2 | 404/1226 | `0x4C53` | 25 | 26 | 20/27 | 2 | 0 |
| LOT_EspritTurbo_80 | 195 | 2 | 1232/1554 | `0x4C53` | 20 | 22 | 18/23 | 2 | 0 |
| LOT_Esprit_02 | 151 | 2 | 1972/1972 | `0x4C53` | 23 | 27 | 22/28 | 2 | 2 |
| MAZ_RX7SpiritR_02 | 278 | 2 | 616/700 | `0x4C53` | 25 | 27 | 22/28 | 2 | 2 |
| MAZ_RX7_85 | 130 | 2 | 858/858 | `0x4C53` | 25 | 29 | 21/30 | 2 | 0 |
| MAZ_RX7_90 | 278 | 2 | 756/756 | `0x4C53` | 25 | 27 | 22/28 | 2 | 0 |
| MIT_Starion_88 | 278 | 4 | 904/904 | `0x4C53` | 25 | 27 | 22/28 | 2 | 0 |
| MRC_CougarEliminator_70 | 175 | 2 | 1086/1086 | `0x4C53` | 25 | 31 | 27/32 | 2 | 0 |
| PON_FieroGT_88 | 171 | 2 | 1020/1020 | `0x4C53` | 25 | 28 | 20/29 | 2 | 0 |
| PON_TransAmGTA_87 | 238 | 2 | 1170/1170 | `0x4C53` | 25 | 29 | 23/30 | 2 | 0 |
| PON_TransAm_02 | 238 | 2 | 884/884 | `0x4C53` | 25 | 29 | 23/30 | 2 | 0 |
| POR_914_70 | 171 | 2 | 188/540 | `0x4C53` | 25 | 28 | 20/29 | 2 | 2 |
| POR_944Turbo_89 | 278 | 2 | 170/760 | `0x4C53` | 25 | 27 | 22/28 | 2 | 2 |
| TOY_2000GT_69 | 205 | 2 | 288/936 | `0x4C53` | 22 | 24 | 18/25 | 2 | 2 |
| TOY_CelicaSupra_84 | 171 | 2 | 770/770 | `0x4C53` | 25 | 28 | 20/29 | 2 | 0 |
| TOY_MR2GT_95 | 278 | 2 | 584/584 | `0x4C53` | 25 | 27 | 22/28 | 2 | 2 |
| TOY_MR2SC_89 | 195 | 2 | 128/848 | `0x4C53` | 20 | 22 | 18/23 | 2 | 0 |
| TOY_Supra20GT_92 | 229 | 2 | 128/372 | `0x4C53` | 25 | 29 | 20/30 | 2 | 2 |

### Verification (`render_compare` + headless VM, confirmed-runtime)

* **`render_compare diff` (`out/rc/popup-fm4-v2`, `out/popup-before` at
  `79670ec9` vs `out/popup-after`)**: 8 cars tested — 6 FM4 swap cars
  (`DET_Pantera_71`, `LOT_Esprit_02`, `FER_355Berlinetta_94`,
  `BMW_850CSi_96`, `MIT_Starion_88`, `CHE_CamaroZ28_69`) plus 2
  unchanged controls (`MAZ_RX7_97` FH1 `0x4C48`, `POR_997Turbo_07`
  active aero). Both controls were byte-identical (`unchanged: 2`). Four
  FM4 cars rendered identically at rest (`renders_alike: 4`); the two
  differing regions were solely `front_lamps` in `day_lit` on
  `CHE_CamaroZ28_69` (eliminating daytime glow bleed behind closed RS
  doors) and `FER_355Berlinetta_94` (suppressing stowed `down` emitters
  so fixed bumper DRLs light cleanly in `day_lit`). Zero body, cabin,
  cockpit, or AO diffs.
* **Headless VM Series 1 (`vm1-20261221-205635`)**: `after` on IDs
  `1,2,4,5,6,7` (including FH1 `MAZ_RX7_97` as regression check),
  `stage=finished crashed=False`. Confirmed `popup_lamps: active for
  UPVH animation kinds 0x4C48 (anim) and 0x4C53 (swap)` alongside
  `dsf_enhanced.asi` and `[headlights]`, with `MAZ_RX7_97` still
  animating smoothly OFF -> ON -> OFF.
* **Headless VM Series 2 (`vm1-20261221-210554` before vs
  `vm1-20261221-210931` after)**: paired before/after on IDs `1,2,4,5,6`
  (`DET_Pantera_71`, `LOT_Esprit_02`, `BMW_850CSi_96`, `MIT_Starion_88`,
  `CHE_CamaroZ28_69`) with `-Views 'nose,nose+lit,nose'`. All 5 cars sit
  flush shut OFF, raise pods / retract doors and emit bright white
  headlamps ON (including `model = 32` high bit on `CHE_CamaroZ28_69`,
  fixed lower lamps intact on `BMW_850CSi_96`, separate glass on
  `MIT_Starion_88`), stow flush shut again on OFF return, and show clean
  stowed hoods in cockpit view.
* **Headless VM Series 3 (`vm1-20261221-211340`, damage & panel
  removal)**: `after` on IDs `1,2,5,6` (`DET_Pantera_71`,
  `LOT_Esprit_02`, `MIT_Starion_88`, `CHE_CamaroZ28_69`) with
  `-Damage -DamagePanels -Views 'nose+lit,nose+lit+hitrear,nose+lit+hitfront'`,
  `stage=finished crashed=False`. Verified `fullVisualDamage`,
  `forceOpenPanels`, `removeAllPanels`, `hitrear`, and `hitfront`:
  pop-up pods and RS hideaway doors continue swapping cleanly on the
  damaged full entry (`kind 0` via `008A3D6E`) with no floating or
  duplicated covers.

## FM4 exact pure-hinge derivation (confirmed-static, confirmed-runtime, #940)

Where an FM4 car's `<base>down` and `<base>up` sections represent the exact
same rigid surface rotated about a fixed hinge axis (zero axial slide and
identical topology across all LODs 1–5), the converter upgrades the car from
static `0x4C53` visibility swaps to smooth animated `0x4C48` (`POPUP_HEADLAMP`)
hinge tracks without attaching `<base>up` to `car.body`.

### Derivation and zero-fit acceptance bounds (`active_aero.popup_mesh_pair_groups`)

Every rule comes directly from Forza's carbin encoding and rigid kinematics:

1. **Pairing**: reuses `popup_swap_pairs` (explicit `<base>down` in `body`
   paired with `<base>up` in `sections`, skipping `headlight_articulated` FH1
   cars). All-or-nothing per car so a vehicle never mixes animated and swapped
   pods.
2. **Exact LOD-1 correspondence**: requires identical subsection materials and
   triangle counts, a strict 1-to-1 vertex bijection across all LOD-1 triangles,
   and transformed UV0 agreement within carbin's `uint16 / 65535` quantization
   bound `(|s_down| + |s_up|) / 65535`.
3. **Closed-form Kabsch SVD → Mozzi-Chasles pure hinge**:
   - Centred Kabsch SVD gives `(R, t)` with `det(R) = +1`.
   - `_rotvec(R)` gives the exact singularity-free rotation vector `rv_dsf`
     and Forza angle `theta > 0.001 rad` (`DAT_00DD6EA8`, Driver.exe `0089A1CB`).
   - Decompose `t = pitch * axis + t_perp`; pure hinge pivot on the screw axis
     closest to the pod centroid `cp`:
     `p0 = 0.5 * (t_perp + cot(theta / 2) * (axis x t_perp))`,
     `pivot = p0 + axis * (axis . (cp - p0))`.
4. **16-bit carbin quantization bound across all LODs 1–5**:
   - `Q_bound = ||step_down|| + ||step_up||` directly from
     `carbin._VertexPool.position_step` (triangle inequality on Forza's 16-bit
     vertex encoding, zero hand-tuned mm threshold).
   - Rejects any pair whose LOD-1 exact pure-rotation residual
     `max_i ||(R p_i + t_perp) - q_i||` exceeds `Q_bound` (which also rejects
     axial screw slide `|pitch| > Q_bound`) or whose positive LODs 1–5 fail
     exact per-material triangle counts or bidirectional vertex agreement
     `<= Q_bound` under the LOD-1 `(R, t_perp)`.
5. **UPVH track encoding and kind-1 cockpit pods**:
   - Emits `PanelGroup((down_name,), place.point(pivot), (track,), owner_role=37,
     reuse_owner=False)` with a canonical 2-key `0x4C48` track (`t = 0.0` exact
     identity so `0089A7EC` sets `state[+0x84] = 1`; `t = 1.0` matching all 16/16
     FH1 `CarAnimationEvents.xml` `headlight` triggers, since FM4 ships no
     headlamp event timing and stock DSF uses static chassis variants). Because
     `00899E50` linearly interpolates the constant-axis rotation vector and zero
     translation, 2 keys produce exact constant-angular-velocity pure rotation
     at every 120 Hz tick.
   - Contiguous role-37 `0x4C48` children share 1 visible model index via
     `independent._child_shares_prev`, fitting both host-free template `266` and
     legacy host `175` (`max_vis_model = 30 -> 31 < 32`).
   - In kind 1 (`cockpit/interior.py`), FM4 `<base>down` pods reside in the
     main-carbin outer `shell` (absent from `_cockpit.carbin`). Wiring
     `PopupPanel.section` from `dmg.independent` lets `convert_interior` skin
     shell-resident `0x4C48` pods to `(slot, model)`, sweep-cull them across
     `POPUP_CULL_FRACS` without occluding stationary shell behind them, and
     merge open-pose sky AO into `shell_sky`.

### 30-car FM4 pure-hinge audit

Across all 30 FM4 `0x4C53` cars (and all 16 FH1 `0x4C48` controls, 0 affected):

- **2 upgraded to `0x4C48` pure hinge**:
  - `DOD_ChargerDaytona_69`: `53.888°` about `+X`, L/R LOD 1–5 max error
    `0.0150 / 0.0149 mm <= Q_bound 0.0234 mm`, UV0 diff `0.0`.
  - `TOY_MR2GT_95`: `35.116°` about `+X`, L/R LOD 1–5 max error
    `0.0133 / 0.0150 mm <= Q_bound 0.0215 mm`, UV0 diff `<= 9.2e-7`.
- **4 rigid screw-motion cars (remain on `0x4C53`)**:
  `MAZ_RX7_85` (pitch `4.265 mm`), `MAZ_RX7_90` (pitch `1.118 mm`),
  `MIT_Starion_88` (pitch `0.660 mm`), `PON_TransAm_02` (pitch `0.872 mm`) —
  all 4 have axial translation far above `Q_bound` plus LOD 2–5 or UV0 drift.
- **24 non-rigid / LOD 2–5 mismatch / remodelled cars (remain on `0x4C53`)**:
  - 3 LOD-1 pure-hinge but LOD 2–5 mismatch (`BMW_M1Design_81` `94.8 mm`,
    `PON_FieroGT_88` `15.6 mm`, `PON_TransAmGTA_87` `43.3 mm` + R `0.114 mm`).
  - 3 non-rigid LOD-1 deformations (`LOT_Esprit_02` `0.092/0.128 mm`,
    `TOY_CelicaSupra_84` `0.175 mm`, `DET_Pantera_71` `3.55 mm`).
  - 18 cars failing exact LOD-1 topology/bijection (e.g. `HON_NSXR_92` 98 vs
    512/514 tris, `CHE_CamaroZ28_69` 150 vs 2 tris, `BMW_850CSi_96`,
    `FER_355Berlinetta_94`, `FER_512TR_91`, `MRC_CougarEliminator_70`, etc.).

### Verification (`render_compare` + headless VM, confirmed-runtime)

- **Paired 5-car build (`out/before` at `df59746e` vs `out/after`, host-free
  template `266`) + `render_compare diff` (`out/rc/fm4-popup-hinges`)**:
  `DOD_ChargerDaytona_69` and `TOY_MR2GT_95` built and archive-linted cleanly
  with `0x4C48` tracks (`renders_alike: 2`, `0` drawn differently at rest);
  all 3 unchanged controls (`HON_NSXR_92` FM4 `0x4C53`, `MAZ_RX7_97` FH1
  `0x4C48`, `POR_997Turbo_07` active aero) were byte-identical (`unchanged: 3`).
  Legacy-host `--legacy-host` build of `DOD_ChargerDaytona_69` on host `175`
  also built and linted cleanly (`0x4C48`, `hinges=20`, `max_slot=25`,
  `max_vis_model=31`).
- **Paired headless VM runs (`vm1-20261226-153337` before vs
  `vm1-20261226-153626` after)** on IDs `1,2` (`DOD_ChargerDaytona_69`,
  `TOY_MR2GT_95`) with `-Views 'nose,nose+lit,nose,DriverEye,DriverEye+lit,DriverEye'
  -ShotSeconds 2`: `stage=finished crashed=False`. Both cars capture smooth
  mid-travel closing hinge poses (`observe-06` Daytona, `observe-21` MR2 GT)
  where `before` (`0x4C53`) snapped shut instantaneously, full lit raised poses
  (`observe-05`, `observe-20`), clean flush closed poses (`observe-04`/`07`,
  `observe-19`/`22`), and clean raised shell-resident pods in `DriverEye+lit`
  cockpit view (`observe-09`, `observe-24`) with zero z-fighting, detached
  panels, or left-side shading bleed.

## Bodyless panel `g_v4PerPanelData.w` initialisation (`Driver.exe` PC 1.04, confirmed-static, confirmed-runtime, #916)

When any hinge is displaced from identity (such as raising an FH1
`0x4C48` pop-up headlamp) or any damage is present on the car, the
render snapshot sets `snapshot[+0x18C] = 0` (the non-clean path, where
`g_fDamageEnabled = 1`). `008A3410` builds `g_v4PerPanelData[64]`
(called from `0087DB6B` on the main thread and `008A21C1` on the render
thread):

* `008A3414..008A3461` zero-fills all 64 `float4` slots of
  `out_panel_data` (`(0, 0, 0, 0)`).
* When `snapshot[+0x18C] == 0` (`008A34DE`), `008A3517..008A367D` walks
  the UPVH traversal list (`(rec_idx, depth_delta)` pairs terminated by
  `rec_idx == -1` at `008A350E`). For undamaged `body >= 0` panels,
  `008A3636..008A3675` packs `(0, 0, 0, 500.5f)` using the constant at
  `[0x00E39B88] = 500.5f`.
* `008A3533..008A353B` skips every record with `record.body == -1`
  (`+0x1E`), leaving its `g_v4PerPanelData[model]` at `(0, 0, 0, 0)`.
* In `Vehicles_Functions.hlsl` `UnpackData_VS` (`GPCH 15/17/27/29`),
  `data.w = 500.5f` unpacks `iScratch = 50`, `fDamageOffset = 0`,
  `damage = (0, 2.0)` (`mask = 1.0`), whereas `data.w = 0.0f` unpacks
  `iScratch = 0`, `fDamageOffset = -0.5`, giving
  `damage.x = +0.5 * p.x` and `damage.y = 2.0 - p.x`.
* For left-side (`p.x > 0`) vertices on any bodyless panel — all 16 FH1
  `0x4C48` pop-up headlamps when raised, all 30 FM4 `0x4C53` swap pods
  when the car has any damage, active aero wings, and hubs/calipers —
  `damage.y = 2.0 - p.x < 2.0` drops `fDecalTintMask = saturate(mark.b +
  damage.y - 1)` below `1.0` wherever `00122b6db3fa1227`'s blue channel
  is `< 1.0 - (damage.y - 1)` (bleeding bare silver-grey metal `mark.g`
  and shifting dent normals). Right-side (`p.x < 0`) vertices get
  `damage.y > 2.0` and clamp to `mask = 1.0`, explaining the strict
  left-side-only asymmetry.

`tools/asi/src/mod_popup_lamps.cpp` hooks both `008A3410` call sites
(`0087DB6B` and `008A21C1`) and, after the original builder returns with
`snapshot[+0x18C] == 0`, writes `500.5f` (`kNeutralPanelDataW`) into
`out_panel_data[model * 4 + 3]` (or `out_wheel_data[att * 4 + 3]` when
`record.attachment >= 0`) for every `type == 1, body == -1` UPVH record.

Verified in paired headless VM runs `vm1-20261222-010800` (before) vs
`vm1-20261222-011215` (after) on `MAZ_RX7_97` (ID 1),
`FER_355Challenge_95` (ID 2), `FER_512TR_91` (ID 3), and
`MAZ_RX7SpiritR_02` (ID 4): the left-side bare-metal/dent-normal
patches on intact raised FH1 pods (`MAZ_RX7_97`, `FER_355Challenge_95`)
and rear-damaged raised FM4 pods (`MAZ_RX7SpiritR_02`) are completely
eliminated.

## Reproduction

Use a build folder with the 721-car manifest for `$roster`. The survey
needs its selected discs, packs and cached main and cockpit files.
Run the fixture in a worktree. The second script below copies the ASI
build inputs below `out` so the experimental module is never compiled
into the release plugin.

```powershell
uv run python tools/re/forza_animation.py --build $roster --out out/popup/paths.json
uv run python -m tools.re.popup_sources --build $roster --paths out/popup/paths.json --out out/popup/inventory.json
uv run python tools/re/popup_variants.py
.\tools\wsb\run-series.ps1 -Vm -Archives out\vanilla\Install\dngvehicles.sp,out\popup\swapped.sp -ArchiveOnly -ProbeIds '210,213,217' -Views 'nose,nose+lit,nose+night' -Labels stock,swapped -Palette 0 -ShotSeconds 3 -WaitSeconds 360
uv run dsff port_batch build --out out/popup/base --car MAZ_RX7_97 --car BMW_M1_81 --car CHE_CamaroSS_69 --car LAM_Countach_88 --car FER_F40_87 --id-policy high --jobs 2
uv run python -m tools.re.popup_playback --build out/popup/base --survey out/popup/inventory.json
uv run python -m tools.re.popup_poses --build out/popup/base --paths out/popup/paths.json
```

```powershell
$copy = 'out\popup\probe\tools\asi'
New-Item -ItemType Directory -Force -Path $copy | Out-Null
Copy-Item tools/asi/src,tools/asi/test,tools/asi/build.ps1,tools/asi/dsfcars.ini -Destination $copy -Recurse -Force
Copy-Item tools/re/popup_probe.cpp -Destination "$copy\src"
Add-Content "$copy\src\modules.h" 'DSF_MODULE(popup_probe)' -Encoding ascii
& "$copy\build.ps1" -Test
$dest = 'out\popup\after'
New-Item -ItemType Directory -Path "$dest\work" -Force | Out-Null
Copy-Item out\popup\base\work\*.json "$dest\work"
Copy-Item out\popup\base\*.json,out\popup\base\dngvehicles.lua $dest
Copy-Item out\popup\playback.sp "$dest\dngvehicles.sp"
uv run dsff render_compare diff --before out/popup/base --after out/popup/after --out out/rc/popup --jobs 1
.\tools\wsb\run-series.ps1 -Vm -Archives out\popup\base\dngvehicles.sp,out\popup\after\dngvehicles.sp -Asi out\popup\probe\out\asi\dsfcars.asi -ProbeIds '304,305,306,307,308' -Views 'nose,nose+lit,nose' -Labels base,endpoint -Palette 0 -ShotSeconds 3 -WaitSeconds 540
```
