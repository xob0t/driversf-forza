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
