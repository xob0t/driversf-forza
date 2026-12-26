# Capturing vehicle draws for headless rendering

The research-only paintprobe can record the inputs to vehicle colour draws in
the test VM. Set `scenario=1` in its `[probe]` section. The normal paint and
bloom modes still work without scenario capture. The game archives and all
dumps stay local.

Use clean player exteriors with GPCH 26 (PS `761B0520`). This draw selects
the HDR target. Traffic paint, decals, glass and tyres cannot select it.
Frames without that draw are marked `incomplete` and have no scene or
exposure. In particular a decal-only car is outside the scope of this mode.

## Reproduce

From a prepared worktree, with a small merged archive in `out/scenario`
(vanilla plus the FH1 F40 registered as 1 here), run

```powershell
.\tools\re\paintprobe\build.ps1
.\tools\asi\build.ps1
uv run python -m tools.re.paintprobe.scenario out\scenario\dngvehicles.sp
.\tools\wsb\run-series.ps1 -Vm -Archives out\scenario\dngvehicles.sp `
  -Asi out\asi\dsfcars.asi -ProbeIds '126,1' -Palette 0 `
  -Views 'front3q,rear3q' -ShotSeconds 3 -WaitSeconds 420 `
  -LuaFiles 'dsfcars\clonetest.lua=out\re\clonetest.lua' `
  -Override 'paintprobe.asi=out\re\paintprobe.asi;paintprobe.ini=out\re\paintprobe.ini'
```

The helper writes the INI and a run-local copy of the harness with two
fixed cameras. Both look at (0, 0.65, 0) in car coordinates from
(3.5, 2, ±4.75), positive z in front. For another archive rerun the helper.
It follows every material's first MARC through the four-byte UID at MARH+16
to GPCI in the shared SSIC. It hashes the corresponding GPUS pixel programs
with `gpch.py` and adds them to the watch list via `[scenario_ps]` lines of
the form `name=HEXHASH`. Merging new programs can change GPCH indices.
Use the hash to match shaders. Built-in names take precedence, and multiple
programs can share PS bytecode.

Look under `%LOCALAPPDATA%\Temp\dsfforza-wsb\headless-YYYYMMDD-HHMMSS`
for `paintprobe.log` and the associated files. The time is the guest's DLL
load time. The harness keeps separate, less frequent screenshots and the
camera log under `runs\vmN-YYYYMMDD-HHMMSS`. Choose the view by inspecting
the final BMP. A harness screenshot can be from a different frame.

## Reader contract

Each record starts with a word after leading whitespace. Split fields on
spaces, then on the first equals sign. The existing draw line also contains
a bare program name and repeated srgb fields after sampler pointers.

- `draw f=F NAME ps=HEX vs=HEX ... d=N` retains the original fields and
  extends texture descriptions through s15, including the trim shader's s6.
  F is the probe's decimal frame number. N starts at zero in each frame
  and counts watched indexed draws in submission order, including other
  vehicles. The RT pointer distinguishes targets. Match player draws by
  shader, geometry and transforms. The capture does not identify a spool ID.
- `state f=F d=N dip=type,base,minv,nverts,start,prims vp=x,y,w,h,minZ,maxZ scissor=l,t,r,b rs=id:value,... s0=... ... s15=...`.
  DIP argument order follows DrawIndexedPrimitive (signed base vertex).
  The last two viewport fields are floats. Render state IDs are
  D3DRENDERSTATETYPE, with successful queries only. Each pixel sampler
  has 13 comma-separated values in D3DSAMPLERSTATETYPE order from
  ADDRESSU (1) through DMAPOFFSET (13). State values are unsigned decimal
  DWORDs. Reinterpret the bits of float states such as depth bias.
- `f%06d-d%04d.bin` is little endian without a header. At byte 0 are
  256 float4 vertex constants, at byte 4096 are 224 float4 pixel constants
  and at byte 7680 is the raw D3DVERTEXELEMENT9 array (Python `<HHBBBB`
  for stream, offset, type, method, usage, usage index). It ends with
  `ff 00 00 00 11 00 00 00`. Vertex and index data come from the archive.
- `vs-HASH.bin` and `ps-HASH.bin` are the bound shader bytecodes from
  GetFunction, keyed by eight uppercase hex digits of FNV-1a including END.
  Enhanced can replace the vertex shader (see [paint-re.md](paint-re.md)).
- `f%06d-sN-POINTER.tex` uses the hex pointer before the first colon in
  draw field sN. The ASCII header `TEX type=T faces=F fmt=D w=W h=H pitch=P rows=R`
  ends in LF. Read F faces of R rows of P bytes, including row padding,
  level zero only, D3D9 face order. Paint GPCH 26 uses s1 spherical
  environment, s2 light map, s3 PSSM shadow and s4 dirt. Tyre GPCH 104
  uses s1 cube. Repeated texture pointers are saved once per frame.
  N is the first slot that triggered a readback of that pointer. Look up
  a texture by frame and pointer, even if a later draw uses another slot.
  The probe describes all bindings but only dumps the listed world maps.
- `exposure f=F La=FLOAT` reads the bright pass (PS 0CFF7616) s1
  1×1 R32F adapted luminance. See [paint-re.md](paint-re.md), sections
  3 and 9 for the exposure formula and the measured pass sequence.
- `f%06d-scene.pfm` holds linear HDR RGB in little-endian float32,
  bottom row first, from the first GPCH 26 target at its first
  switch away. `f%06d-final.bmp` is the 24-bit backbuffer immediately
  before Present. `end dump f=F draws=K cap=C` closes the frame, with
  the configured maximum number of watched draws C.

Capture waits for the tone-map bloom tint to become active to skip the
Shift overview. Synchronous readbacks stall the VM. The dump interval
starts again after writing the frame. The vtable hooks can miss calls
([paint-re.md](paint-re.md), “The probe”). Reject incomplete frames,
including missing state or exposure, failed files, unexpected file lengths
or draws reaching the configured cap. The generated INI requests at most
80 frames with a 1.5 s interval and 512 draws per frame.
