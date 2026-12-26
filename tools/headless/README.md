# Offscreen D3D9 renderer

Run from the repo root on Windows x64 with MSVC 2022 and the Windows SDK.
The optional test uses the SDK's `fxc.exe` to compile synthetic Shader Model 3
programs and checks the output byte for byte. All build and test files go in
`out/headless/`.

```powershell
.\tools\headless\build.ps1 -Test
.\out\headless\render.exe input.bin output.bin
```

One invocation renders one frame. It creates a hidden, non-activating window
and uses the default adapter's D3D9 HAL with hardware vertex processing.
It never calls `Present`. The adapter must support SM3, the requested texture
formats and FP16 blending and D24S8 with both targets. Use trusted shader bytecode.
The reader checks stream boundaries and shader token lengths, then relies on
D3D9 for program semantics. Check the exit code before reading the output.
Zero means success, 1 indicates an input, device or I/O failure, and 2 means
wrong arguments. Diagnostics go to stderr with zero-based texture or draw IDs.

## DSFFGPU1 input

All integers are little-endian uint32 unless stated otherwise. A blob is a
byte count followed immediately by that many bytes. There is no padding.
Format, declaration and state numbers are the Windows SDK values in
`d3d9types.h`. The caller supplies draw order, bindings and transforms.

1. Eight ASCII bytes `DSFFGPU1`, then width, height, texture count and draw count.
2. All texture records in ID order starting at 0.
3. All draw records in submission order, then EOF.

### Texture

Write width, height, D3DFORMAT and mip count. The low 31 bits give the
number of levels including level 0. Set bit 31 for a square cube texture.
For 2D write one blob per level, largest first. For cubes write six such
chains in D3DCUBEMAP_FACES order (+X, -X, +Y, -Y, +Z, -Z).

Each mip contains tight rows in native D3D9 layout without a DDS header.
Halve each dimension with integer division down to a minimum of one.
DXT1 uses 8 bytes per 4×4 block and DXT3/5 use 16. Round both dimensions
up to whole blocks, even at 1×1. Float textures support one, two and four
channels at 16 or 32 bits per channel. See `layout` in [renderer.cpp](renderer.cpp)
for the packed colour, luminance and other accepted formats.

### Draw

| Field | Encoding |
| --- | --- |
| Vertex stride and index size | Two byte sizes, index size 2 or 4 |
| Vertex data | Blob of interleaved stream 0 vertices |
| Index data | Blob of unsigned triangle-list indices rebased into this vertex blob |
| Declaration | Blob of 8-byte D3DVERTEXELEMENT9 entries including D3DDECL_END() |
| Vertex and pixel programs | Two blobs, vs_3_0 then ps_3_0, each through its END token |
| Vertex constants | Raw float32 c0–c255, 4096 bytes |
| Pixel constants | Raw float32 c0–c223, 3584 bytes |
| Texture IDs | 16 integers for s0–s15, 0xffffffff for unbound |
| Render overrides | Count followed by (D3DRENDERSTATETYPE, value) pairs |
| Sampler overrides | Count followed by (slot, D3DSAMPLERSTATETYPE, value) triples |

Each draw starts from the same device state. The viewport covers the target,
depth writes are on with LESSEQUAL, clockwise triangles are culled, blending
is off and there is no MSAA. Unspecified sampler states use D3D9 defaults.
State values are DWORD bit patterns. Stencil overrides are ignored because
coverage uses the stencil plane. Colour, depth and stencil persist across draws.

## Output

Two tightly packed planes, top row first, with no header. The first contains
RGBA binary16 pixels (D3DFMT_A16B16G16R16F in memory), cleared to zero.
The second contains one uint8 per pixel, 0 or 1. Total size is
`width * height * 9` bytes.

Depth starts at 1 and stencil at 0. A fragment passing the tests replaces
stencil with 1 even if colour writes are off or the shader outputs zero alpha.
A final stencil-equal draw into a second render target makes the mask readable
without changing the HDR image. There is no exposure or tone mapping step.
