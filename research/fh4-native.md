# FH4 stock RX-7 to DSF

This is a one-car experiment for the 1997 Mazda RX-7, ordinal 424. It builds a
separate `forza.fh4.MAZ_RX7_97` package and a local DSF archive. No Xbox car,
disc, or database is opened by the tool. The tyre dimensions below are manual
inputs taken from the same model in FH1. Keep generated files local.

## Reproduction

Use a prepared worktree with the original DSF archive and the local
[ForzaTech reader at d126767b](https://github.com/Doliman100/ForzaTech-extraction-tools/tree/d126767b4a63f4fdaa2143c4983f08a8c9974802)
in `_ref/ForzaTech-extraction-tools`. The script verifies the LF-normalized
hash before loading the class definitions. It skips the Blender scene, UI
and database code. Point the command at the full Steam media tree so both
shared libraries are available. Choose a fresh output directory.

```powershell
$cars = Join-Path $env:FH4_GAME_DIR 'media\cars'
uv run python tools/re/fh4_native.py $cars --out out/e
uv run dsff car_package validate out/e/packages/forza.fh4.MAZ_RX7_97.dsfcar
.\tools\wsb\run-series.ps1 -Vm -Archives out\e\dngvehicles.sp -Asi out\asi\dsfcars.asi -ProbeIds '1' -Palette 0 -ShotSeconds 3 -WaitSeconds 360 -Views 'front,left,right' -DriveSeconds 10
```

For the lamp series replace the views and drive options with `-Lights`.
Use the CHNK v4 plugin. The test runs the merged archive. It does not install
the package on the host.

## Geometry (confirmed-static)

* Require the expected media name, ordinal and end of the CarScene stream.
  For each upgradable part keep models whose upgrade IDs intersect upgrades
  with both IsStock and ParentIsStock. Use draw group bit 0, mesh pass
  0x10, excluding blur pass 0x04 for wheels. DSF provides plates and blur.
  Skip ControlArm and InteriorWindows. Take the root models and the LF
  spindle wheel and rotor. Other attachment transforms are unsupported.
* Modelbin.process_mesh already reverses winding. From its Blender coordinates
  (X,Y,Z) use (-X,Z,Y) for points and normals, a proper rotation. For
  skeleton translations in the original file use (x,y,-z). The LOD mask
  begins with SLOD then LOD0. The experiment puts LOD0 in exterior slot 1
  and in the driver view, then uses LODs 2 through 5 for those exterior slots.
  The bonnet, boot, glass, mirrors, bumpers, lamps and steering wheel keep
  separate DSF sections. GlassLHL and GlassRHL follow their lamp panels.
  The complete FH4 assembly removes the mixed-source boundaries of #921.
* The four spindle translations give 2.392593 m wheelbase and outer widths
  of 1.706 and 1.688 m. Use the stock LF wheel as the converter's repeated
  wheel. The reference WheelStyle weights are (rim inches − 10)/14 and
  (1 − width metres)/0.9. For tireL_c the first two weights are
  (width mm × aspect/100 − 225 + rim inches × 12.7)/275 and
  (rim inches − 10)/14, with X scaled by width in metres. Centre both by
  subtracting half the width. The matched FH1 Data_Car specification
  225/50R16 predicts a nominal radius of 0.3157 m. Measured mesh radius
  0.316089 m, width 0.224927 m. The choice of tire_c is experimental (#924).

## Appearance and animation (confirmed-static)

The local material resolver indexes the car ZIP and the Materials, Textures
and Shaders archives under both _library folders. MaterialSystemObject reads
inherited parameters. The sheet combines linear diffuse constants converted
to sRGB with the source diffuse textures (2165207588) and opacity masks
(1770825295). The driver gauges use the int_gauges face. The label cutouts
use the DSF badge path. The garage badge uses the wheel_emblem mask.
DiffuseColorGroupColorParam = 0.001517635 in each RGB channel on the
steering wheel plastic and dash speaker predicts sRGB 5. The earlier pass
missed that field and gave both a white fallback. The 20 material names
without a resolved swatch are listed in out/e/report.json. This counts
names even on surfaces subsequently shaded by DSF paint or glass. The
experiment does not reproduce the full FH4 shader graphs (#919).

ManufacturerColors.bin contains burG and LCNM v1.1. At the offset in word
0x1c read a byte count followed by flag 1, group 29 (u32), three floats,
a byte length and an ASCII material path. Require EOF. Scaling the RGB
components by 255 gives (204,5,35), (248,190,2), (8,8,8), (197,198,204)
and (245,245,245). Only the fourth material path identifies metallic paint.

The four GR2 clips use Granny 7 LE64, tag 0x80000039, eight sections and
raw section 0. Verify length, CRC and relocations before using the typed
curves described in [Forza animation](forza-animation.md). FileInfo+120
holds animations. Animation+20 references the groups, each with tracks
at +20 of stride 60. The three curves start at +20, +36 and +52.

* For boneHeadlightL/R the translation is constant over each 0.4 s opening
  clip. Evaluate the pose relative to its first frame in the file basis and
  use DSF's panel tick rate and rotation vector encoding. The result reaches
  57.32 degrees on each side. The two model skeleton pivots become separate
  hinges 20 and 21 in the DSF damage plan (parts 32 and 33).
* The speed and tach tracks have endpoint quaternion sweeps of 253.11 and
  267.82 degrees. Taking the absolute dot product would lose the long arc.
  Use the original rest meshes and pivots, with calibration to the printed
  180 km/h and 9000 rpm endpoints. This does not establish intermediate
  tick accuracy or digital odometer behaviour.

## Checks (confirmed-runtime)

In vm1-20261222-040925 build D spooled as ID 1, drove to 68.4 mph over
14 cockpit samples, and returned to chase view. Shots 05 and 06 show both
needles changing angle. In vm1-20261222-041142 the facing car has closed
lamps in phases 01 and 10 and raised, illuminated lamps in 02 and 11.
Build E adds the diffuse constants above. In vm1-20261222-041525 the
steering wheel centre and speaker are dark, the needles are red and move
between shots 05 and 06. The car reached 76.5 mph and returned to chase. Its archive passes lint with
18 lamps on 17 entries and no unlit entries. The close exterior scene has
165,238 triangles including wheels. The package is 15,940,370 bytes
including picture, badge, plate and emblem.

DSF host 278 supplies handling and sound as in the comparison setup with
those conversions disabled. The VM runs do not establish damage behaviour,
gauge accuracy, full material parity or general car compatibility. The
source bindings are scoped to the standalone build process. This tool is
outside the batch planner, store and regular converter.
