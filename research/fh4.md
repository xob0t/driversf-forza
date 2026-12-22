# FH4 RX-7 geometry experiment

The research tool `tools/re/fh4_rx7.py` replaces meshes in the FH1 1997 Mazda
RX-7 in memory before conversion. It writes a normal DSF archive and an
experimental package under the **same package ID as the FH1 car**. Use a
separate output folder. The experiment does not add a second car to the
roster, modify a disc cache or install anything. It disables store and pack
reuse and marks the build non-reusable.

## Reproducing the experiment

In a prepared worktree with FH1 available, use the local checkout of
[ForzaTech-extraction-tools at d126767b](https://github.com/Doliman100/ForzaTech-extraction-tools/tree/d126767b4a63f4fdaa2143c4983f08a8c9974802)
in `_ref/ForzaTech-extraction-tools`. The probe verifies the LF-normalized
SHA-256 of `scripts/carbin_importer.py` before loading its class definitions.
It skips the Blender UI, scene construction and database code. The ZIP is
read as data. No extracted game files are needed in the repository.

```powershell
$rx7 = Join-Path $env:FH4_GAME_DIR 'media\cars\MAZ_RX7_97.zip'
uv run python tools/re/fh4_rx7.py $rx7 --out out/rx7-fh4
```

The path variable above is just an example. Supply the ZIP directly if desired.
The game's normal CHNK v4 requirements apply. Use `-Asi out\asi\dsfcars.asi`
with `tools/wsb/run-series.ps1 -Vm`.

## Scene and mesh selection (confirmed-static)

The Steam car folder checked on 2026-12-22 held 784 ZIPs. One was
`Shared.zip`. In the other 783 the reference CarScene reader consumed the
entire version-5 carbin and found 783 distinct ordinals. All stock model paths
and skeleton paths resolved by name inside their ZIPs. This checks the scene
tables only. Only the RX-7 was converted.

* The RX-7's ordinal 424 and media name both match FH1 Data_Car. Its 284 ZIP
  members pass CRC checks. The scene names 147 distinct model files, including
  the skeleton. For upgradable parts select shared models whose upgrade IDs
  intersect the part's upgrades with both IsStock and ParentIsStock set.
  For example, front bumper 424005 is stock for a different body and has
  ParentIsStock clear. The reference reader's exterior draw group is bit 0
  and its visible mesh pass requires 0x10. The LF wheel uses the spindleLF
  model with the 0x04 transparent blur pass left to DSF.
* Modelbin.process_mesh returns Blender coordinates (-x, -z, y) and reverses
  the index winding. The FH1 carbin frame has left at negative X, up on Y
  and forward at negative Z. Convert the Blender result (X, Y, Z) to
  (-X, Z, Y), a rotation with determinant +1. Apply it to normals too.
  All selected body models attach at the root. No scale or registration
  offset was fitted. As a check, FH4's left spindle transforms give
  1.285349 minus (-1.107244) = 2.392593 m, compared with FH1
  Data_CarBody.ModelWheelbase 2.392394 m.
* PANELS maps explicit FH4 mesh names to the existing FH1 sections for this
  experiment only. Body, doors, fenders, painted mirror bases and vents
  share the FH1 body section. The bonnet, boot, bumpers, headlight covers,
  mirrors and panes keep their respective damage bindings. The FH4 LOD mask
  starts with SLOD at bit 0, LOD0 at bit 1 and LOD1 at bit 2. Use the
  detailed LOD0 at the clean exterior's nearest slot, then the same numbered
  LODs 2 to 5 where present. FH4 and FH1 LOD1 already have identical triangle
  counts on both mirrors (293 each), hood (474), boot (438) and rear bumper
  (1,300). The choice of LOD0 tests the cost of the extra detail.
* Keep the pop-up covers at FH4 LOD1 in the closest slot. Each has 174
  triangles and 102 positions corresponding to the FH1 cap. The maximum
  nearest-point differences on the two sides are 0.253 mm and 0.015 mm.
  The initial LOD0 caps had different geometry around the donor internals.
  This match checks the cap against the donor, leaving its fit against the
  LOD0 bonnet and bumper to check separately.
* Keep the FH1 windscreen and rear glass with their black surrounds.
  FH4's rear pane at LOD1 has 240 triangles spanning both regions that
  FH1 splits into 126 transparent and 114 black triangles. Replacing just
  the transparent section put glass over the retained border in the first
  drive. Only the two door windows now take FH4 glass.
* The rim follows the reference importer's WheelStyle weights
  ((diameter in inches - 10) / 14, (1 - width in metres) / 0.9) with
  16 inches and 225 mm from the matched FH1 Data_Car. The morphed left
  rim spans 0 to 0.225 m in X. Subtract half the width to centre it on
  the FH1 tyre. That tyre first appears at slot 2, so slot 2 takes the
  FH4 LOD0 rim and slot 3 the FH4 LOD3 rim. The remaining distant slots
  retain FH1's blur geometry.
* The carpaint sections use the existing body prefix for shared DSF paint
  with a distinct technique name outside decals.BODY. An initial trial with
  the FH1 body technique projected the FH1 nodamage texture at a single
  unrelated UV onto all 39,468 painted triangles. The garage render showed
  speckling. The corrected panels use shared paint without this projection.
  The windows use DSF glass slots.
  The rims use DSF wheel swatches because the FH1 wheel atlas and emblem
  have unrelated UVs. The cabin, lamp internals, trim, tyre, brakes, blur,
  factory finishes, audio, handling inputs and animation data still come
  through the FH1 pipeline.

## Validation

The comparison uses `port_batch build --gui --packages --jobs 2` with
`--car` for MAZ_RX7_97, MAZ_Miata_94, MAZ_RX7_90, NIS_370Z_10 and
MAZ_RX7SpiritR_02 in that order. Pass the last four with repeated
`--control` to the probe. The four controls run through the regular workers.

```powershell
uv run dsff render_compare diff --before out/before --after out/final --out out/rc/final --jobs 2
```

Five cars passed archive lint on each build. Only MAZ_RX7_97 (spool ID 1)
changed. With the clean exterior and its wheels, excluding the separate
interior entry, car_render.load_scene counted 70,901 before and 116,451
after. FH4 supplied 37,994 painted triangles, 252 side-window triangles and
5,076 per rim. The compressed package grew from 3,660,271 to 4,030,470
bytes. The single-car build in `out/rx7-fh4` and the five-car build in
`out/final` had identical RX-7 vehicle chunks and byte-identical contents
for every package member. Both ZIPs passed CRC checks. The converter
reported 19 lamps on 18 light entries with none unlit.

The offline comparison uses FH1 as the reference. Its score went from
0.850 to 1.626. Changed regions include body, wheels, front and rear lamps,
badges, plates, cabin, trims, chrome and added pixels. The largest change
was in the added region (side day 82%, rear day and lit 71%). The matcher
flags 38% unmatched body coverage, 38% extra badges and different wheel
detail (structure 0.17). It cannot establish fidelity to FH4.

## Driving check (confirmed-runtime)

In a headless DSF VM, spool 1 loaded and drove with the exterior, cockpit
and chase cameras. The FH1 baseline in `vm1-20261222-032031` reached
61.6 mph. The first hybrid in `vm1-20261222-032236` reached 60.8 mph.
The corrected build in `vm1-20261222-032728` reached 61.8 mph across
12 cockpit speed samples. These are brief driving checks. They do not
measure top speed or validate crash damage and night lighting.

Compare `observe-01.png` through `observe-04.png` in the first and last
runs. The rear plate is visible and the rear window no longer has the
extra pane over its border. The front shot still shows wider seams at
the pop-up covers and the rear shot has small marks below the outer
lamps (#921). The rims are brighter and the centre emblem lacks its
own artwork (#919). The checked stock model references resolve to 99
material definitions, 183 swatches including defaults and 48 shader
definitions. Translating those bindings is still open. The FH4 database
was not readable directly as SQLite, so this experiment requires the
matched FH1 car and its database.
