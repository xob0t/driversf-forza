"""Run via build.ps1 -Test in out/headless. Only synthetic SM3 programs and data."""

import subprocess
from pathlib import Path
from struct import pack

W, H = 19, 13  # Odd dimensions exercise both readback pitches.
EXE = Path("render.exe").resolve()
INPUT, OUTPUT = Path("test.bin"), Path("test.raw")
VS = """
float4 offset : register(c255);
void main(float4 p : POSITION, float2 uv : TEXCOORD0,
          out float4 pos : POSITION, out float2 t : TEXCOORD0) {
    pos = p + offset;
    t = uv;
}
"""
PS = """
sampler2D image : register(s15);
float4 scale : register(c223);
float4 main(float2 t : TEXCOORD0) : COLOR {
    return tex2D(image, t) * scale;
}
"""
CUBE = """
samplerCUBE image : register(s15);
float4 direction : register(c223);
float4 main() : COLOR {
    return texCUBElod(image, direction);
}
"""


def compile_shader(name, profile, source):
    code = Path(name + ".hlsl")
    out = Path(name + ".bin")
    code.write_text(source, encoding="ascii")
    subprocess.run(["fxc.exe", "/nologo", "/T", profile, "/Fo", out, code], check=True)
    return out.read_bytes()


def words(*values):
    return pack(f"<{len(values)}I", *values)


def blob(data):
    return words(len(data)) + data


def rgba(*values):
    return pack("<4e", *values)


def draw(shaders, box, depth, texture, ps_const, *, reverse=False, wide=False, states=(), samplers=()):
    vs, ps = shaders
    left, top, right, bottom = box
    # Clip coords map the rectangle's edges to D3D9's half-pixel boundaries.
    vertices = b"".join(
        pack("<6f", (2 * x - 1) / W - 1, 1 - (2 * y - 1) / H, 0, 1, 1.125, 0.5)
        for x, y in ((left, top), (left, bottom), (right, top), (right, bottom))
    )
    indices = (0, 1, 2, 2, 1, 3)
    ib = pack("<6I" if wide else "<6H", *(indices[::-1] if reverse else indices))
    # FLOAT4 POSITION, FLOAT2 TEXCOORD, D3DDECL_END
    decl = pack("<HH4B", 0, 0, 3, 0, 0, 0) + pack("<HH4B", 0, 16, 1, 0, 5, 0) + pack("<HH4B", 255, 0, 17, 0, 0, 0)
    return (
        words(24, 4 if wide else 2)
        + b"".join(map(blob, (vertices, ib, decl, vs, ps)))
        + bytes(255 * 16)
        + pack("<4f", 0, 0, depth, 0)
        + bytes(223 * 16)
        + pack("<4f", *ps_const)
        + words(*([0xFFFFFFFF] * 15), texture)
        + words(len(states))
        + b"".join(words(*s) for s in states)
        + words(len(samplers))
        + b"".join(words(15, *s) for s in samplers)
    )


def frame(textures, draws):
    return b"DSFFGPU1" + words(W, H, len(textures), len(draws)) + b"".join(textures + draws)


def verify(textures, draws, rectangles):
    INPUT.write_bytes(frame(textures, draws))
    OUTPUT.unlink(missing_ok=True)
    subprocess.run([EXE, INPUT, OUTPUT], check=True)
    image = bytearray(W * H * 8)
    mask = bytearray(W * H)
    for (left, top, right, bottom), pixel in rectangles:
        for y in range(top, bottom):
            for x in range(left, right):
                i = y * W + x
                image[8 * i : 8 * i + 8] = pixel
                mask[i] = 1
    actual = OUTPUT.read_bytes()
    expected = image + mask
    assert len(actual) == len(expected), len(actual)
    for i, (a, b) in enumerate(zip(actual, expected)):
        assert a == b, f"byte {i}: got {a}, expected {b}"


def test_scene(shaders):
    # D3DFMT_A16B16G16R16F. CLAMP reads texel 1, default WRAP reads texel 0.
    tex = words(2, 1, 113, 1) + blob(rgba(0.5, 2, -1, 0.25) + rgba(1, 1, 1, 1))
    near, far = (1, 0, 8, 5), (0, 2, 12, 8)
    equal, invisible, culled = (3, 1, 5, 3), (14, 10, W, H), (12, 1, 17, 5)
    white = (1, 1, 1, 1)
    draws = [
        # Disable culling and clamp U for this draw only.
        draw(shaders, near, 0.5, 0, (4, -2, 0.5, 0), reverse=True, states=[(22, 1)], samplers=[(1, 3)]),
        draw(shaders, far, 1, 0, (2, 0.5, 1, 1), wide=True),
        draw(shaders, equal, 0.5, 0, white),
        draw(shaders, culled, 0.25, 0, white, reverse=True),
        # ZFUNC=NEVER must leave the uncovered region clear.
        draw(shaders, (0, 8, 10, H), 0, 0, white, states=[(23, 1)]),
        # No colour writes. Stencil must still mark coverage, even with captured stencil off.
        draw(shaders, invisible, 0, 0, white, states=[(168, 0), (52, 0)]),
    ]
    verify(
        [tex],
        draws,
        [
            (far, rgba(1, 1, -1, 0.25)),
            (near, rgba(4, -2, 0.5, 0)),
            (equal, rgba(0.5, 2, -1, 0.25)),
            (invisible, bytes(8)),
        ],
    )
    return tex, draws[0]


def test_compressed(shaders):
    textures, draws, rectangles = [], [], []
    for i, (suffix, rgb565, alpha) in enumerate(
        [(b"1", 0xF800, b""), (b"3", 0x07E0, b"\xff" * 8), (b"5", 31, b"\xff" * 8)]
    ):
        block = alpha + pack("<HHI", rgb565, 0, 0)
        # The two smallest mips still take a whole DXT block.
        textures.append(words(4, 4) + b"DXT" + suffix + words(3) + blob(block) * 3)
        box = (2 * i, 2, 2 * i + 2, 5)
        draws.append(draw(shaders, box, 0, i, (1, 1, 1, 1)))
        rectangles.append((box, rgba(i == 0, i == 1, i == 2, 1)))
    verify(textures, draws, rectangles)


def test_cube(shaders):
    cube = words(2, 2, 113, 0x80000002)
    draws, rectangles = [], []
    for i in range(6):
        pixel = rgba(i + 1, 0.5, -1, 1)
        cube += blob(bytes(32)) + blob(pixel)
        direction = [0, 0, 0, 1]  # Sample mip 1 along +X, -X, +Y, -Y, +Z, -Z.
        direction[i // 2] = (-1) ** i
        box = (3 * i, 1, 3 * i + 3, H)
        draws.append(draw(shaders, box, 0, 0, direction, samplers=[(7, 1)]))
        rectangles.append((box, pixel))
    verify([cube], draws, rectangles)


def test_alpha(shaders):
    white = words(1, 1, 113, 1) + blob(rgba(1, 1, 1, 1))
    box = (0, 0, 8, H)
    # D3DBLEND_SRCALPHA / INVSRCALPHA. Green at half opacity over opaque red.
    src = draw(shaders, box, 0, 0, (1, 0, 0, 1))
    glass = draw(shaders, box, 1, 0, (0, 1, 0, 0.5), states=[(7, 0), (27, 1), (19, 5), (20, 6)])
    # Alpha test GREATER than zero must leave the remaining stencil clear.
    clear = draw(shaders, (8, 0, W, H), 0, 0, (1, 1, 1, 0), states=[(15, 1), (25, 5), (185, 1)])
    verify([white], [src, glass, clear], [(box, rgba(0.5, 0.5, 0, 0.75))])


def test_invalid(tex, first, vertex):
    data = frame([tex], [first])
    index = 24 + len(tex) + 8 + 4 + 4 * 24 + 4
    decl_end = data.index(blob(vertex)) - 8
    for bad, reason in [
        (data[:-1], "truncated input"),
        (data + b"?", "trailing input"),
        (data[:index] + b"\xff\xff" + data[index + 2 :], "index out of range"),
        (data[:40] + words(1) + data[44:], "invalid mip size"),
        (data[:decl_end] + bytes(8) + data[decl_end + 8 :], "invalid vertex declaration"),
        (data.replace(vertex, vertex[:-4] + words(0)), "missing shader END"),
        (data[:-12] + words(16, 1, 3), "bad sampler state"),
        (frame([], [first]), "texture id out of range"),
    ]:
        bad_file = Path("invalid.bin")
        bad_file.write_bytes(bad)
        result = subprocess.run([EXE, bad_file, "invalid.raw"], capture_output=True, text=True, check=False)
        assert result.returncode == 1 and reason in result.stderr, (reason, result)


if __name__ == "__main__":
    vertex = compile_shader("vertex", "vs_3_0", VS)
    shaders = vertex, compile_shader("pixel", "ps_3_0", PS)
    verify([], [], [])
    test_invalid(*test_scene(shaders), vertex)
    test_alpha(shaders)
    test_compressed(shaders)
    test_cube((vertex, compile_shader("cube", "ps_3_0", CUBE)))
    print("PASS: SM3, constants, depth, culling, state reset, FP16, stencil, DXT1/3/5, cube mips, invalid streams")
