"""Manufacturer artwork from FH4's stripped UI archives."""

import re
import struct
import zipfile
from pathlib import Path

from PIL import Image

from dsfforza.game import gui_assets as gui


def decode_logo(data: bytes) -> gui.Image | None:
    """Read the single-level BC7 swatchbins used by List_CarMake."""
    # Grub 1.1, one TXCB blob with one TXCH metadata record. Offsets follow
    # the pinned reader's Bundle, Blob, Metadata and Texture.deserialize.
    if len(data) < 44 or data[:6] != b"burG\x01\x01" or data[16:24] != b"\x01\0\0\0BCXT":
        return None
    meta, start, size = struct.unpack_from("<III", data, 28)
    if meta + 8 > start or start + size != len(data) or data[meta : meta + 4] != b"HCXT":
        return None
    header = meta + struct.unpack_from("<H", data, meta + 6)[0]
    if header + 80 > start or data[header + 38] != 1:
        return None
    w, h = struct.unpack_from("<II", data, header + 24)
    transcode, profile, encoding, level_size = struct.unpack_from("<I4xI12xI8xI", data, header + 40)
    # TXCH encoding 9, colour profile 0 = DXGI 98 (BC7_UNORM), 16 bytes per 4x4.
    if (transcode, profile, encoding) != (0, 0, 9) or not w or not h:
        return None
    if level_size != size or size != ((w + 3) // 4) * ((h + 3) // 4) * 16:
        return None
    image = Image.frombytes("RGBA", (w, h), data[start:], "bcn", 7)
    # UI RGB is premultiplied in byte space. Image.resize and paste both
    # expect straight alpha (research/gui-assets.md, "FH4 maker badges").
    straight = Image.frombytes("RGBa", image.size, image.tobytes()).convert("RGBA")
    return gui.trim_logo(gui.Image(w, h, straight.tobytes()))


def maker_logo(cars: Path, icons: tuple[str, ...]) -> gui.Image | None:
    """Resolve only game:/Media/Stripped/RCn members relative to media/cars."""
    for icon in icons:
        match = re.fullmatch(r"game:/media/stripped/rc([0-9]+)/([^/]+\.swatchbin)", icon.replace("\\", "/"), re.I)
        if not match:
            continue
        number, member = match.groups()
        for suffix in ("HiRes", ""):
            path = cars.parent / "stripped" / f"RC{number}{suffix}.zip"
            try:
                with zipfile.ZipFile(path) as archive:
                    (name,) = [n for n in archive.namelist() if n.casefold() == member.casefold()]
                    if logo := decode_logo(archive.read(name)):
                        return logo
            except (OSError, ValueError, zipfile.BadZipFile):
                continue
    return None
