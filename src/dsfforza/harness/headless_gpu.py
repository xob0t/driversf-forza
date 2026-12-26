"""Write tools/headless's DSFFGPU1 stream. Keep compressed textures and packed vertices intact."""

from __future__ import annotations

import struct
import subprocess
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

# d3d9types.h D3DFORMAT and block layouts (DDS_HEADER.ddspf.dwFourCC).
DXT = {int.from_bytes(code, "little"): size for code, size in ((b"DXT1", 8), (b"DXT3", 16), (b"DXT5", 16))}
PIXEL_BYTES = {
    21: 4,
    22: 4,
    23: 2,
    28: 1,
    32: 4,
    33: 4,
    34: 4,
    35: 4,
    36: 8,
    50: 1,
    51: 2,
    81: 2,
    111: 2,
    112: 4,
    113: 8,
    114: 4,
    115: 8,
    116: 16,
}


def layout(width: int, height: int, fmt: int) -> tuple[int, int]:
    if min(width, height) <= 0:
        raise ValueError("empty texture")
    if fmt in DXT:
        return ((width + 3) // 4) * DXT[fmt], (height + 3) // 4
    if fmt not in PIXEL_BYTES:
        raise ValueError(f"unsupported D3D format {fmt}")
    return width * PIXEL_BYTES[fmt], height


def words(*values: int) -> bytes:
    return struct.pack(f"<{len(values)}I", *values)


def blob(data: bytes) -> bytes:
    return words(len(data)) + data


def diffuse(data: bytes) -> bytes:
    """A TEXC DXTC leaf holds the complete DDS, including sub-block mip levels."""
    if len(data) < 128 or data[:4] != b"DDS ":
        raise ValueError("missing DDS header")
    height, width, _, _, mips = struct.unpack_from("<5I", data, 12)
    fmt = struct.unpack_from("<I", data, 84)[0]
    mips = max(1, mips)
    if fmt not in DXT or mips > max(width, height).bit_length():
        raise ValueError(f"unsupported DDS {fmt=} {mips=}")
    # DDSCAPS2_CUBEMAP and all six DDSCAPS2_CUBEMAP_* face flags.
    caps = struct.unpack_from("<I", data, 112)[0]
    if caps not in (0, 0xFE00):
        raise ValueError("expected a 2D DDS or complete cube")
    faces = 6 if caps else 1
    chunks = [words(width, height, fmt, mips | (0x80000000 if caps else 0))]
    pos = 128
    for level in range(faces * mips):
        i = level % mips
        pitch, rows = layout(max(width >> i, 1), max(height >> i, 1), fmt)
        end = pos + pitch * rows
        if end > len(data):
            raise ValueError(f"truncated DDS mip {i}")
        chunks.append(blob(data[pos:end]))
        pos = end
    return b"".join(chunks)


def captured_texture(path: Path) -> bytes:
    """Strip D3DLOCKED_RECT.Pitch padding independently on each captured face."""
    head, data = path.read_bytes().split(b"\n", 1)
    fields = dict(pair.split("=") for pair in head.decode("ascii").split()[1:])
    w, h, fmt, pitch, rows, faces = (int(fields[k]) for k in ("w", "h", "fmt", "pitch", "rows", "faces"))
    stride, n = layout(w, h, fmt)
    if (
        faces not in (1, 6)
        or (faces == 6 and w != h)
        or pitch < stride
        or rows != n
        or len(data) != faces * rows * pitch
    ):
        raise ValueError(f"bad texture dimensions in {path}")
    image = np.frombuffer(data, np.uint8).reshape(faces, rows, pitch)
    return words(w, h, fmt, 0x80000001 if faces == 6 else 1) + b"".join(
        blob(face[:, :stride].tobytes()) for face in image
    )


@dataclass
class Draw:
    stride: int
    vertices: bytes
    indices: bytes
    declaration: bytes
    vs: bytes
    ps: bytes
    constants: bytes
    textures: dict[int, int]
    render: dict[int, int]
    samplers: dict[int, list[int]]

    def encode(self) -> bytes:
        if len(self.constants) != (256 + 224) * 16:
            raise ValueError("expected 256 VS and 224 PS registers")
        streams = (self.vertices, self.indices, self.declaration, self.vs, self.ps)
        states = [(slot, key, value) for slot in self.textures for key, value in enumerate(self.samplers[slot], 1)]
        return b"".join(
            [
                words(self.stride, 2),
                *(blob(data) for data in streams),
                self.constants,
                words(*(self.textures.get(k, 0xFFFFFFFF) for k in range(16))),
                words(len(self.render)),
                *(words(*pair) for pair in self.render.items()),
                words(len(states)),
                *(words(*triple) for triple in states),
            ]
        )


def render(exe: Path, folder: Path, size: tuple[int, int], textures: list[bytes], draws: list[Draw]):
    w, h = size
    if not draws:
        raise ValueError("no matching exterior draws")
    with TemporaryDirectory(dir=folder) as tmp:
        src, dst = Path(tmp) / "input.bin", Path(tmp) / "output.bin"
        with src.open("wb") as stream:
            stream.write(b"DSFFGPU1" + words(w, h, len(textures), len(draws)))
            stream.writelines(textures)
            stream.writelines(d.encode() for d in draws)
        subprocess.run([exe, src, dst], check=True)
        data = dst.read_bytes()
    if len(data) != w * h * 9:
        raise ValueError("incomplete D3D9 readback")
    rgba = np.frombuffer(data, "<f2", w * h * 4).reshape(h, w, 4)
    mask = np.frombuffer(data, np.uint8, offset=w * h * 8).reshape(h, w) > 0
    if not mask.any() or not np.isfinite(rgba[mask]).all():
        raise ValueError("empty or nonfinite D3D9 result")
    return rgba[:, :, :3].astype(np.float32), mask
