# Stock FH1 and FM4 animated panels

## Scope and reproduction

Confirmed-static, December 2026. The 721-car build at `9e7c2aa0` supplies
only the roster and source ZIP identities. Use the build directory containing
`dngvehicles.json` and the same discs and DLC under `assets`. The tool opens the
original ZIP or pack for every car. It can reuse an extracted member if both
size and ZIP CRC match. A full survey takes one idle job slot.

```powershell
uv run python tools/re/forza_animation.py --build out/build --out out/animation/paths.json
uv run python tools/re/forza_animation.py --build out/build --out out/animation/paths-five.json --car LEX_LFA_10 --car POR_997Turbo_07 --car FER_F40_87 --car PAG_Huayra_12 --car RUF_Rt12R_11
uv run python -m tests forza_animation
```

Of 714 readable CarAttribs files, 649 have no clips and 11 have only other
animations. 54 (33 FH1, 21 FM4) have explicit in-race clips. All 54 have the
events XML and both stock lod05 GR2s. 16 other cars have both GR2s but no
events file. `RUF_Rt12R_11` has a fixed `winga`, no clips and none of those
three supporting files. The seven unknowns from [host-free](host-free.md)
have no such files either. Five ZIPs lack CarAttribs (FOR_5_FGFalcon_11,
FOR_9_FGFalcon_11, MER_1_CClass_11, TOY_6_SC430_08 and MAS_GranTurismoMC_10).
BMW_E46M3_05 and POR_550ASpyder_56 have malformed XML at line 63.

## From the archive to a pose

* `formats/oodle1.py` adapts the Boost-licensed
  [nwn2mdk decoder](https://github.com/Arbos/nwn2mdk/blob/b6e67050be87b72403916aab891b4d571c2d7032/nwn2mdk-lib/gr2_decompress.cpp).
  A local build of that function and the Python implementation gave identical
  bytes for both nonempty sections (0 and 6) of all 108 files, 5,103,864
  bytes combined. The skeleton reader needs both for mesh paths. All offsets
  below are decimal, in bytes.
  To reproduce the comparison with the linked C++ implementation, read
  eleven little-endian u32 words `h` at `104 + 44*j` for j = 0 and 6.
  Copy h[2] bytes from h[1] to c with eight bytes of zero padding.
  Allocate d with h[3] + 512 bytes, call
  `gr2_decompress(h[2], c, h[5], h[6], h[3], d)` and compare the first
  h[3] bytes of d with the Python output before fixing up pointers.
* These Granny files use LE64 magic `e59b495e6f631f141e13eba990beedc4`,
  version 7 at 32, CRC at 40 over bytes from 104, type tag 0x80000033
  and eight 44-byte section headers from 104. Section fields 0..3 are
  compression (2), offset, compressed size and plain size. Fields 5..8
  give the two Oodle stops and relocation offset and count. A relocation
  is three u32s (source offset, target section, target offset). On disk
  a pointer field can be all zero even when it has a target.
* Read the root type reference at 52 in section 6. Each type member takes
  44 bytes, with type at 0, name pointer at 4, nested type pointer at 12
  and array width at 20. Type 3 references an array of records. Type 4
  references an array of pointers. Both use u32 count then an eight-byte pointer with
  no intervening padding. Following the names yields the offsets in
  `formats/forza_gr2.py`. FileInfo starts at section 0 offset 0. Models
  at +96 point to Skeleton at +8 and MeshBindings at +84. The skeleton's
  Bones at +8 have stride 164, name +0, signed parent +8, local transform
  +12 and inverse world +80. Each local stores flags, XYZ, XYZW quaternion
  and 3x3 scale/shear. Matrices are transposed into column-vector convention.
* Animations at FileInfo +120 contain one animation with Duration +8,
  TimeStep +12 and TrackGroups +20. A group has TransformTracks +20 with
  stride 60. The orientation, position and scale/shear variants have
  data pointers at +20, +36 and +52 within a track. All 100 group names
  match model names. All 515 track names match bones within their own
  skeletons, even where the tracks and bones occur in different orders.
  Model and track group initial placements have zero flags.
* CurveDataHeader identifies format and degree. Of 1,545 channels, 505
  are identity (2), 70 constant arrays (3), 394 constant triples (4),
  218 constant quaternions (5), four float knot/control arrays (1), 185
  D4nK16uC15u (8), 101 D4nK8uC7u (9), 13 D3K8uC8u (11), six D3I1K16uC16u
  (17) and 49 D3I1K8uC8u (18). The names and field widths are in the
  variant's referenced type. For the D4n selector table and omitted
  component see [gr2.cpp](https://github.com/Arbos/nwn2mdk/blob/b6e67050be87b72403916aab891b4d571c2d7032/nwn2mdk-lib/gr2.cpp).
  The D3 formats put the upper half of the float reciprocal knot scale at
  +2, then three scales and three offsets. A D3I1 control has one scalar
  shared by the three components. The first half of KnotsControls holds
  knots there, the first quarter for the three-scalar formats.
* The sampler evaluates the stored constant or degree-two B-spline
  (de Boor, interval ending at knot i uses controls i-2 through i),
  extends the endpoint controls and normalizes the resulting quaternion.
  This is an offline reconstruction. The knot-to-control pairing,
  boundary handling and quaternion interpolation still need runtime checks. Six declarations
  end at 3.33 s on a 3.266667 s animation (MAZ_RX7_97 and five Lamborghini
  vent cars). Keep XML times and curve bounds separate.

## Binding evidence and checks

ArtToolInfo (+0 on FileInfo) supplies UnitsPerMeter at +20, origin +24
and right, up and back at +36, +48 and +60. Every pair gives the same
basis B from art units to carbin metres, (x,z,-y)/20. Compose each world
matrix W as parent world times local, starting at the root. With each
stored inverse bind I, the sampled car-space delta is
`B @ W(t) @ I @ inv(B)`. Bind and first clip frame are distinct. On
the 459 bones under the 58 declared in-race roots, the largest absolute
entry of `W(bind) @ I - identity` is 0.0000261 in art space. Even with
flag 2 clear the LFA suspension bone stores quaternion x = -0.000083.
Discarding that rotation gives a 0.00626 residual on this bone.

The skeleton GR2 explicitly lists the model's MeshBindings. The ExtendedData
variant on Mesh (+60 type, +68 data) includes a string named `FullPath`.
The string pointer's offset within the variant takes 20 different values
across these cars. Walk the embedded property types and array widths to
find it. All **250 of 250** mesh paths including non-race models exactly
match the chain obtained independently from the bones' parent indices.
For example, the Porsche stores
`root_winga_LOD0|bone_winga_LOD0|hinge_winga_LOD0|winga_LOD0`, and the LFA
piston stores `wing|bone_winga_LOD0|bone_winga_piston_LOD0|winga_piston_LOD0`.
The JSON maps each mesh to this path. Mesh.BoneBindings (+48) is empty.
There are no skin weights here. Among the 211 mesh references
under race roots, 143 match carbin sections by exact case-insensitive
name after removing a terminal `_LOD0`. The 68 unmatched names all begin
with `damage_`. The named match is evidence for a rigid part. It does
not establish a runtime per-vertex binding or how damage variants work.

For each match, union the vertex indices of the section's decoded triangles
at each LOD. Check the indices against the corresponding pool. Count vertices
once per draw even when materials share them. The main, lod0 and cockpit
carbins give 672 section/LOD draws, 285,572 referenced vertices counted this
way and 294,159 triangles. By LOD 0 through 5 there are 143, 142, 131, 108,
87 and 61 draws. 35 of the LOD 0 draws are in cockpit carbins. One example
of a mesh absent from LOD 1 is MER_SLSAMG_11 winga_arm2. Don't infer a
draw from the GR2 suffix.

The carbin section offset is a vertex quantization origin. Comparing
it to the bone pivot checks location and handedness only. The F40's
`hinge_headlightL` has x = -0.68115 m and the left mesh centre is near
-0.685 m. The Huayra's left arms also lie on the negative x side.
The F40 lamp hinges land at (±0.68115, 0.52078, -1.47945) m and the two
carbin section origins at (±0.68169, 0.4138, -1.6040). The Huayra front
hinges are at z = -2.097 and the rear pair at +1.902. The matching four
section origins are at -1.973 and +2.029. The LFA main wing bone is at
(0, 0.81247, 1.94557), near the section origin (0, 0.80650, 1.96182).

The table gives LOD 1 vertex counts and mean vertical displacement in mm
from bind at XML start, middle and end. Use the opening clip, or the
slider's named clip on the Huayra. No offset correction is applied.

| Car | Section | Source LODs | Vertices | Start | Middle | End |
| --- | --- | --- | ---: | ---: | ---: | ---: |
| LEX_LFA_10 | winga | 0–5 | 566 | -0.11 | 91.86 | 185.38 |
| | winga_lower | 0–1 | 298 | 0.02 | 2.13 | 31.03 |
| | winga_piston | 0–5 | 134 | -2.91 | 94.28 | 195.50 |
| | winga_suspension | 0–5 | 244 | 0.07 | 83.19 | 168.28 |
| POR_997Turbo_07 | winga | 0–4 | 537 | 0 | 28.54 | 57.28 |
| FER_F40_87 | headlightL | 0–5 | 231 | 0.92 | 52.73 | 110.55 |
| | headlightR | 0–5 | 231 | 2.27 | 53.96 | 111.51 |
| PAG_Huayra_12 | winga_arm1 rear L | 0–4 | 172 | 0.35 | 56.76 | 77.09 |
| | winga_arm2 rear R | 0–4 | 170 | 2.67 | 57.48 | 76.59 |
| | winga_arm3 front L | 0–4 | 154 | -0.28 | 16.42 | 30.08 |
| | winga_arm4 front R | 0–4 | 154 | 0.03 | 16.42 | 29.60 |

For #823 the five LOD 1 winga counts reproduce the reported 170, 530,
566, 242 and 790 triangles in order (Bentley, Bugatti, SL65, SLS, Porsche).
On the Porsche only hinge_winga_LOD0 position varies. Its parent and
child transforms turn that travel into a translation of (0, 57.28, 11.95)
mm with no rotation. The SSC_UltimateAero_10 wing root instead contains
body_ventL and body_ventR, each 54 triangles at LOD 1, present at 0–5.
The air brake raises both by 188.95 mm on average.

## Input for hierarchy and playback

1. Call `formats.forza_animation.read` with CarAttribs, CarAnimationEvents,
   skeleton and animation bytes. Use the clip's index within its car's
   in-race declarations and its root. There are 178 declarations in total. Four Huayra rear
   trigger names each describe two different time ranges. Events reference
   137 state triggers and four sliders, including nested input conditions.
   A name is not a unique clip ID. Keep event durations separate from source
   time ranges. DSF owns activation and timing.
2. For each source carbin, call `draws(source.models[clip.root], sections)`.
   Use file, section index, LOD and vertex indices for geometry membership.
   Keep root and mesh name as the transform key. Retain different transforms
   for supports and moving surfaces until their motion is checked.
3. `source.sample(clip, phase)[mesh]` gives a 4×4 bind-to-pose matrix
   for a column point in carbin metres. Convert by conjugation with the
   converter's carbin-to-vehicle map before assigning a DSF transform.
   The JSON stores matrices at phases 0, 0.5 and 1 once per clip, and
   displacement statistics for all 2,163 draw and clip pairs.
   Sample the curves themselves for other phases.

The four format-1 orientation curves have consecutive controls with
negative dot products. See `opposite_controls` on bone_winga_arm3_LOD0
(AUD_R8_08, aud_r8v10_10 and MER_SLSAMG_11) and bone_winga_arm10_LOD0
(MIN_CoupeJCW_12). Some support vertices move over 0.6 m under the rigid
interpretation. Verify the raw quaternion path and whether those meshes
combine multiple supports before using these samples for playback.
No donor assignment, runtime triggers, slot allocation or damage policy
is implemented here.
