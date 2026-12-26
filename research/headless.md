# Offscreen DSF vehicle draws

The headless renderer tests the clean player exterior at a recorded ClearDay
camera. Its inputs are the merged archive under test and a local
[paintprobe scenario](headless-capture.md). Keep game data, captures and
renders out of git. Rendering requires Windows, a D3D9 device with Shader
Model 3 and the [native helper](../tools/headless/README.md). It opens no
visible window and runs without Driver.exe or a VM.

## Reproduce

Build the helper once per worktree. Use the capture note to record the car
and camera. Pick the frame number from the name of its final BMP and use the
base spool ID from the build report. For example, with the paths and frame
in PowerShell variables, run

~~~powershell
.\tools\headless\build.ps1 -Test
uv run dsff headless --archive $archive --sid 126 --capture $capture --frame $frame --out out/check --compare
~~~

Normal rendering needs the log, draw binaries and world textures for the
frame. Only `--compare` opens the scene PFM and final BMP. The render uses
the archive's vertex and pixel programs even when DSF Enhanced replaced a
vertex shader at runtime. Check the shader IDs, submitted submodels and
unmatched IDs in the JSON report. The images are a model on black,
its stencil coverage, and (with comparison) the VM crop, model and absolute
sRGB difference left to right. The full sheet preserves the uncropped
VM and model views. Comparison refuses unmatched archive ranges unless
you explicitly request a diagnostic score with `--allow-partial`. The
report also lists captured scene draws outside the match, including traffic. The NumPy array holds scene-linear RGB.

For the same vehicle with changed textures, vertex data or index data,
rerun the same command with another archive. Draw ranges and declarations
must remain compatible. Shader constants, including the current palette,
are frozen by default. Supply `--palette 0` to read the first paint from
the new archive. `--paint-only --palette 0` uses the captured body pose
and world inputs on another car's GPCH 26 geometry. That mode draws only
paint surfaces and has no corresponding VM score.

## How archive data reach the GPU

* **Confirmed-static.** The [submission mask](gui-assets.md#material-and-depth-checks-550)
  is 2. Look up the clean vehicle via SSLP, resolve dependencies from
  the shared chunk and the car's three entries, and submit only exterior
  MODL submodels. For each SBBH slice the 16-bit IXDT at first_index and
  offset VXDT by base_vertex times stride. The original declaration and
  shader decode packed data directly.
* **Confirmed-static.** Follow the first colour pass MARH +16 to GPCI and
  read the two SM3 token streams in GPUS ([program layout](lights-re.md#1-the-shaders)).
  Each pixel program's D3DX constant table gives sampler registers.
  Type 9 MARPs bind the material texture UIDs. A sampler named g_samDiffuseMap
  reads g_texDiffuseMap, for example. Upload the original DDS mip chains,
  including the six faces of the tyre cube. The spherical reflection, light
  map and shadow map come from the recorded GPCH 26 inputs. These are
  bound by name because GPCH 41 takes light and shadow at s1 and s2 where
  GPCH 26 takes them at s2 and s3.
* Collapse duplicate chassis aliases with identical buffers, ranges and
  material as in chassis_variants.fill. Match PS hash and DrawIndexedPrimitive arguments within the
  player paint target (see VM validation below). Preserve the observed submission order and every instance of a
  matching range. Each draw uses its own transform registers, declaration,
  render states and sampler settings. The optional paint change writes
  GPCH 26 c14–18, c21 and c42–44 from the palette, including c17 = Tint3
  minus Tint2 and c43 = 1 minus bias ([registers](paint-re.md#1-the-paint-shaders)).
  Resolve these fields by name through CTAB for both the body and live
  decals. FORZA_Decal_LOD1 uses c31 and c32 for those tints.
* The HDR surface uses A16B16G16R16F. A D24S8 stencil records fragments
  that pass depth. ClearDay uses the frame's adapted luminance, the
  [Reinhard curve and colour grade](paint-re.md#3-colour-space-and-the-screen-confirmed-runtime)
  and sRGB. The report records whether the game's grade or the existing
  fallback LUT was available.

## Comparison limits

The [paint model validation](paint-re.md#4-validation-paint_modelpy-frames-confirmed-runtime)
established the centred backbuffer crop. No image registration, gain or
pixel rejection by brightness is applied. Report mean absolute RGB error
and the median and 95th percentile of absolute channel errors across every
stencil-covered pixel. This includes silhouettes, highlights, windows and
occlusion by objects in the VM. The metric cannot detect geometry missing
from the coverage mask. Inspect the draw list and crop together.

The scene contains no streets, particles, driver or other cars. Glass over
empty space sees black. Reflection and shadow inputs stay fixed when the
car changes. No spatial bloom, temporal antialiasing or HUD is applied.
This tests draw data and shading in one captured pose. LOD selection,
streaming, changes to the set of submitted draws, damage, animated state
and live material parameter updates still need engine tests.

## VM validation

**Confirmed-runtime.** In VM1 series `vm1-20261226-222859`,
capture `headless-20261226-223000`, compare the probe's `state` lines
with SBBH and VXHD in the merged archive. All 20 matched draws in frame
2356 and all 52 in 3035 use TRIANGLELIST, BaseVertexIndex and
MinVertexIndex zero, NumVertices equal to the whole VXHD count,
StartIndex equal to SBBH first_index and PrimitiveCount equal to
SBBH index_count / 3. For example, F40 frame 3035 draw 2 has
`dip=4,0,0,21640,7968,12176` even though SBBH base_vertex is 1171.
Apply that offset to VXDT when submitting the archive slice. Reject
ambiguous matches across materials or buffers.

The vanilla Alfa (126) has one more mask-2 range than the VM submitted.
It is part 3, UPVH record 18 role 185 (gauge cluster, see
[vehicle-model.md](vehicle-model.md)), submodel `4012159054da582d`,
first index 36534, two triangles. Use `--allow-partial` for this
diagnostic comparison. Draws 3 and 4 use VS 8ADD2815 in the VM and
7C522009 in the archive. The converted FH1 FER_F40_87 (remapped to 1)
has all 42 distinct ranges and matching VS bytecode hashes.
