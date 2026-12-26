"""Garage pictures for ported cars: Install/gui.sp images and their names.

vehicleStats[id].Picture1 (e.g. "nissan_370z") names the car's picture in the
garage and car-select screens. Picture2/3 ("_icon_large", "_icon_small") are
read only by the online lobby Lua (onlineGetVehicleLargeImage/SmallImage).
Install/gui.sp (research/gui-assets.md, confirmed-static):

    root   921 x SPOI (spoolable item: MDXN/DRSP {TEXC {UIDC u64, DXTC DDS}, MDID}),
           SSIC, BINF
    SSIC/NONR
      UIDL  u32 count, count x {u32 name hash, u64 texture UID}
      SPOL  u32 count, count x u64 texture UID, in SPOI order
      SSLP  0x1C header (+0x02 u16 count), count x {u16 spool id, u16 root index, u16 kind}

The name hash is the scripts' CRC variant (lua_scripts.CRC_TABLE, reflected
0xEDB88320 with the top byte of each entry flipped, init 0xFFFFFFFF, no final
xor) of the lower-cased name. Car pictures are 512 x 256 DXT5 without mips:
the car in a front three-quarter view on the right, a fading photo strip with
the maker's logo and model name on the left, transparent elsewhere.

`add_pictures` writes a NEW gui.sp: the vanilla bytes unchanged, new SPOIs
appended after the last entry, and a rebuilt SSIC (UIDL/SPOL/SSLP with the new
names) appended too; the root entry table (which has room for 100 more entries
before the first payload) points at them. Nothing in the vanilla file moves.

Pictures come from the Forza disc: FH1 media/ui/Textures.zip holds
Thumbnails/Thumbnail_<Data_Car.Id>.xds (768 x 288, 32-bit, one per FH1 car)
and UI4/Logos/Manufacturer_Logos*/L_MAN_<Make>_Logo.xds. The car itself is a
render of the converted model from the vanilla pictures' camera (car_render.py);
FH1's thumbnails (eye level, mirrored) only with --fh1-thumbnails.

    uv run dsff gui_assets build out/ported.json --out out/gui [--name MEDIA=TEXT] [--wide-glyphs] [--jobs 2]
    uv run dsff gui_assets camera [--cars nissan_370z,...] [--thumbnails out/ported.json]
    uv run dsff gui_assets extract <name> out/pic.png [--gui gui.sp]
    uv run dsff gui_assets glyphtest --ids 1,2,3 [--out out/hud/glyphtest]
    uv run dsff gui_assets layout [--cars nissan_370z,...]
    uv run dsff gui_assets strings <regex>
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import io
import itertools
import json
import math
import os
import struct
import sys
import zipfile
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from dsfforza import REPO, _accel
from dsfforza.formats import chnk, xds
from dsfforza.formats import dds as dds_fmt
from dsfforza.formats.vehicle_mesh import child, payload
from dsfforza.game import game_paths, plate_fonts


def vanilla_file(relative: str) -> Path:
    """Use the same original files as the rest of the build after an install."""
    return game_paths.vanilla(game_paths.game_dir() / relative, quiet=True)


PICTURE_SIZE = (512, 256)


# --- names ------------------------------------------------------------------------


def name_hash(name: str) -> int:
    from dsfforza.formats.lua_scripts import crc

    return crc(name.lower())


# --- gui.sp ---------------------------------------------------------------------------


def _texc(entry: chnk.Entry) -> chnk.Entry:
    return child(child(child(entry, "MDXN"), "DRSP"), "TEXC")


def read_tables(stream, root) -> dict:
    ssic = next(e for e in root.entries if e.tag == "SSIC")
    if ssic.children is None:
        ssic = chnk.parse_entry(stream, ssic)
    nonr = child(ssic, "NONR")
    uidl, spol, sslp = (payload(stream, child(nonr, t)) for t in ("UIDL", "SPOL", "SSLP"))
    n = struct.unpack_from("<I", uidl)[0]
    names = {struct.unpack_from("<I", uidl, 4 + 12 * i)[0]: uidl[8 + 12 * i : 16 + 12 * i] for i in range(n)}
    m = struct.unpack_from("<I", spol)[0]
    order = [spol[4 + 8 * i : 12 + 8 * i] for i in range(m)]
    count = struct.unpack_from("<H", sslp, 2)[0]
    records = [struct.unpack_from("<HHH", sslp, 0x1C + 6 * i) for i in range(count)]
    return {"ssic": ssic, "names": names, "order": order, "records": records, "sslp_header": sslp[:0x1C]}


def _find_picture_in_tables(stream, root, t: dict, name: str) -> bytes | None:
    uid = t["names"].get(name_hash(name))
    if uid is None:
        return None
    index = t["order"].index(uid)
    root_index = next(r[1] for r in t["records"] if r[0] == index)
    entry = root.entries[root_index]
    if entry.children is None:
        entry = chnk.parse_entry(stream, entry)
    drsp = child(child(entry, "MDXN"), "DRSP")
    for texc in (c for c in drsp.children if c.tag == "TEXC"):  # several when pictures share a SPOI
        if payload(stream, child(texc, "UIDC"))[:8] == uid:
            return payload(stream, child(texc, "DXTC"))
    return payload(stream, child(_texc(entry), "DXTC"))


def find_picture(stream, root, name: str) -> bytes | None:
    """The DDS of a named gui.sp image, or None."""
    return _find_picture_in_tables(stream, root, read_tables(stream, root), name)


def append_patch(source: Path, data: bytearray, root, replace: dict, add: list) -> bytearray:
    """Edit a CHNK file without moving any vanilla byte: the entries in
    `replace` (root index -> Entry with children) and `add` are serialized and
    appended at the end, each at its alignment, and the root entry table is
    patched to point at them (replaced rows retargeted, added rows after the
    last one). When the root table has no room before the first payload, the
    payloads are moved down to make room (gui.sp has room for 100 rows)."""
    with source.open("rb") as stream:
        blobs = []
        for e in list(replace.values()) + list(add):
            buf = io.BytesIO()
            if e.children is not None:
                chnk.write_chunk(buf, stream, e.children, e.chunk_version)
            else:
                buf.write(e.payload)
            blobs.append((e, buf.getvalue()))
    magic, _total, count, version = chnk.HEADER.unpack_from(data, 0)
    table_end = chnk.HEADER.size + chnk.ENTRY.size * (count + len(add))
    first_payload = min(chnk.ENTRY.unpack_from(data, chnk.HEADER.size + chnk.ENTRY.size * i)[1] for i in range(count))
    if table_end > first_payload:
        # Grow the root table: move every root payload (vanilla bytes unchanged,
        # nested CHNK offsets are relative) down by a multiple of the largest
        # alignment, and shift the existing rows' offsets with them.
        largest = 1 << max(e.align_log2 for e in root.entries)
        delta = -(-(table_end - first_payload) // largest) * largest
        data[first_payload:first_payload] = chnk.FILL * delta
        for i in range(count):
            o = chnk.HEADER.size + chnk.ENTRY.size * i
            struct.pack_into("<I", data, o + 4, chnk.ENTRY.unpack_from(data, o)[1] + delta)
    rows = []
    for e, blob in blobs:
        data += chnk.FILL * (-len(data) % (1 << e.align_log2))
        rows.append((e, len(data), len(blob)))
        data += blob + e.name_raw
    largest = max(e.align_log2 for e in root.entries)
    data += chnk.FILL * (-len(data) % (1 << largest))

    def row(e, offset, size):
        return chnk.ENTRY.pack(
            e.tag.encode("latin-1"), offset, e.version, len(e.name_raw), e.align_log2, e.reserved, size
        )

    slots = list(replace) + [count + k for k in range(len(add))]
    for slot, (e, offset, size) in zip(slots, rows):
        data[chnk.HEADER.size + chnk.ENTRY.size * slot : chnk.HEADER.size + chnk.ENTRY.size * (slot + 1)] = row(
            e, offset, size
        )
    chnk.HEADER.pack_into(data, 0, magic, len(data), count + len(add), version)
    return data


# One picture per SPOI, as every SPOI of the vanilla gui.sp holds one TEXC. The game loads a
# gui.sp item (kind 0, the car pictures) into one slot of graphics pool 19, "GUI Image large":
# 0x80 SYS range nodes over its 10 slots (pool tables 0x00FD25D0 and 0x00FD2678), 12 per slot, 3
# taken when the slot is set up, and each texture takes two render objects (FUN_00BBA890: 0x28
# and 0x40 bytes), one node each: room for 4 textures. Items that held several pictures (shared
# SPOIs, written here until issue #540) ran a slot out of nodes, and the game read address 0 at
# 0x00BB47EC: 5 pictures to an item on the garage page, and 3 to an item when leaving it, where
# one slot held 4 1/2 textures, more than one load of such an item (research/gui-assets.md,
# "Shared SPOIs crash the garage").


def add_pictures(
    source: Path, out: Path, pictures: dict[str, bytes], uid_seed: int = 0x2E5A00, root_limit: int = chnk.ENTRY_LIMIT
) -> dict:
    """Write a copy of gui.sp with `pictures` (name -> DDS) added. Names that
    already exist get their image replaced in the copy instead (a new SPOI,
    the name pointed at it). One SPOI per picture, so the root must have room
    for them under `root_limit` entries (gui.sp: 923, so 177 pictures with the
    vanilla reader; dsfcars.asi [archive] reads more); more raise ValueError.
    Returns a report."""
    with source.open("rb") as stream:
        root = chnk.read_chunk(stream, 0, depth=0)
        t = read_tables(stream, root)
        template_raw = next(e for e in root.entries if e.tag == "SPOI")
        template = chnk.parse_entry(stream, template_raw) if template_raw.children is None else template_raw
        ssic_index = next(i for i, e in enumerate(root.entries) if e.tag == "SSIC")
        data = bytearray(source.read_bytes())
    used_uids = set(t["order"]) | set(t["names"].values())
    names, order, records = dict(t["names"]), list(t["order"]), list(t["records"])
    new_entries, report = [], {"added": [], "replaced": []}
    room = max(0, root_limit - len(root.entries))
    if len(pictures) > room:
        raise ValueError(
            f"{len(pictures)} pictures, room for {room} under {root_limit} root entries (one SPOI each); "
            "raise root_limit (dsfcars.asi [archive] reads more entries)"
        )
    for n, (name, dds) in enumerate(pictures.items()):
        spoi = copy.deepcopy(template)
        drsp = child(child(spoi, "MDXN"), "DRSP")
        texc = _texc(spoi)
        uid = _new_uid(uid_seed + n, used_uids)
        used_uids.add(uid)
        child(texc, "UIDC").payload = uid
        child(texc, "DXTC").payload = dds
        child(drsp, "MDID").payload = uid
        h = name_hash(name)
        (report["replaced"] if h in names else report["added"]).append(name)
        names[h] = uid
        records.append((len(order), len(root.entries) + len(new_entries), 0))
        order.append(uid)
        new_entries.append(spoi)

    # The new SSIC: same chunk layout, tables rebuilt.
    ssic = copy.deepcopy(t["ssic"])
    nonr = child(ssic, "NONR")
    child(nonr, "UIDL").payload = struct.pack("<I", len(names)) + b"".join(
        struct.pack("<I", h) + u for h, u in names.items()
    )
    child(nonr, "SPOL").payload = struct.pack("<I", len(order)) + b"".join(order)
    header = bytearray(t["sslp_header"])
    struct.pack_into("<H", header, 2, len(records))
    child(nonr, "SSLP").payload = bytes(header) + b"".join(struct.pack("<HHH", *r) for r in records)

    data = append_patch(source, data, root, {ssic_index: ssic}, new_entries)
    count = len(root.entries)
    out.write_bytes(data)
    report.update({"entries": count + len(new_entries), "size": len(data), "images": len(order)})
    return report


def _new_uid(n: int, used: set) -> bytes:
    """Vanilla-shaped texture UID (byte 1 = 0x12, byte 7 below 0x80, research/upvh.md)."""
    while True:
        uid = bytes([(n << 4) & 0xFF, 0x12, (n >> 4) & 0xFF, (n >> 12) & 0xFF, 0xF0, 0x5A, 0x2E, 0x2D])
        if uid not in used:
            return uid
        n += 1


# --- Forza images -------------------------------------------------------------------


def untile32(data: bytes) -> tuple[int, int, bytearray]:
    """An Xbox 360 32-bit (k_8_8_8_8, format 6) .xds as RGBA8."""
    from dsfforza.formats import xds

    fmt, width, height = xds.parse_header(data)
    if fmt not in (6, 50):  # k_8_8_8_8 and its _AS_16_16_16_16 alias
        raise ValueError(f"format {fmt}, not 32-bit")
    import numpy as np

    fast = _accel.xds_untile(memoryview(data)[xds.HEADER_SIZE :], width, height, 4)
    if fast is not None:
        # dsff_xds_untile swaps each 16-bit pair: big-endian (A, R, G, B) -> (R, A, B, G).
        rgba = np.frombuffer(fast, dtype=np.uint8).reshape(width * height, 4)[:, [0, 3, 2, 1]]
        return width, height, bytearray(rgba.tobytes())

    src = data[xds.HEADER_SIZE :]
    aligned_w, aligned_h = (width + 31) & ~31, (height + 31) & ~31
    out = np.zeros((width * height, 4), dtype=np.uint8)
    # Every whole texel of the data, up to the aligned surface, as the texel loop read them.
    count = min(aligned_w * aligned_h, len(src) // 4)
    n = np.arange(count, dtype=np.int64)
    x, y = xds.tiled_x(n, width, 4), xds.tiled_y(n, width, 4)
    inside = (x < width) & (y < height)
    argb = np.frombuffer(src, dtype=np.uint8, count=count * 4).reshape(count, 4)[inside]  # big-endian ARGB
    dst = (y * width + x)[inside]
    _, last = np.unique(dst[::-1], return_index=True)  # where two land on one texel, the later wins
    keep = len(dst) - 1 - last
    out[dst[keep]] = argb[keep][:, [1, 2, 3, 0]]
    return width, height, bytearray(out.tobytes())


def read_xds_rgba(data: bytes) -> tuple[int, int, bytearray]:
    from dsfforza.formats import xds

    fmt, _, _ = xds.parse_header(data)
    if fmt in (6, 50):
        return untile32(data)
    blocks, w, h, fourcc = xds.untile(data)
    return w, h, xds.decode_rgba(blocks, w, h, fourcc)


LOGO_FOLDERS = ("Manufacturer_Logos_LG", "Manufacturer_Logos", "Manufacturer_Logos_I")
LOGO_ALIASES = {
    "mercedes-benz": "Mercedes",
    "srt": "VIP",
    "hennessey": "HEN",
    "spada vetture sport": "Spada",
    "citroën": "Citroen",
    "citroen": "Citroen",
}


class ForzaUI:
    """FH1's media/ui/Textures.zip on the disc image; maker logos FH1 lacks
    (Renault) come from FM4's (DVD 1, Media/UI/Textures.zip, same layout),
    opened on first need, then from the FM4 DLC `packs` (the build's: `of`). Without the FH1 image FM4's alone (no thumbnails),
    without either nothing: logo() is None, and makers get text badges. `of`
    finds the images by their content (forza_roster.game_discs)."""

    def __init__(self, iso: Path | None = None, fallback: Path | None = None, packs: list | None = None):
        self.image = self.zip = None
        self.names = {}
        self.horizon = None
        if iso and Path(iso).exists():
            self.image, self.zip, self.names = self._open(iso, "media/ui/Textures.zip")
        self.fallback_path, self.fallback = fallback, None
        # The FM4 DLC packs' UI textures (fm4_dlc.PackUI), indexed on first need; none when not given
        self.pack_list, self.packs = list(packs or []), None
        self._cache_key = _forza_ui_cache_key(iso, fallback, self.pack_list)

    @classmethod
    def of(cls, isos: list[Path] | None) -> ForzaUI:
        """From the build's disc images (port_batch --iso; None: assets/*.iso), found by
        their title whatever they are called."""
        from dsfforza.build import fm4_dlc
        from dsfforza.build.forza_roster import game_discs

        discs = game_discs(isos)
        return cls(discs.get("FH1"), discs.get("FM4"), fm4_dlc.packages())

    @staticmethod
    def _open(iso: Path, name: str):
        from dsfforza.formats.forzazip import ForzaZip
        from dsfforza.formats.xiso import XIso

        image = XIso(iso)
        z = ForzaZip(image.open(image.find(name)))
        return image, z, {i.filename.lower(): i for i in z.entries()}

    def read(self, name: str) -> tuple[int, int, bytearray] | None:
        info = self.names.get(name.lower())
        return read_xds_rgba(self.zip.read(info)) if info else None

    def read_horizon(self, name: str) -> tuple[int, int, bytearray] | None:
        """Read an XDS from FH1's media/ui/textures/Horizon.zip on the already-open FH1 disc."""
        if self.horizon is None:
            if self.image is None:
                self.horizon = False
            else:
                from dsfforza.formats.forzazip import ForzaZip

                try:
                    entry = self.image.find("media/ui/textures/Horizon.zip")
                    hz = ForzaZip(self.image.open(entry))
                    self.horizon = (hz, {i.filename.lower(): i for i in hz.entries()})
                except (KeyError, OSError, ValueError):
                    self.horizon = False
        if not self.horizon:
            return None
        hz, names = self.horizon
        info = names.get(name.lower())
        return read_xds_rgba(hz.read(info)) if info else None

    def _read_fallback(self, name: str):
        if self.fallback is None:
            if not self.fallback_path or not Path(self.fallback_path).exists():
                return None
            self.fallback = self._open(Path(self.fallback_path), "Media/UI/Textures.zip")
        _, z, names = self.fallback
        info = names.get(name.lower())
        return read_xds_rgba(z.read(info)) if info else None

    def thumbnail(self, car_id: int):
        return self.read(f"Thumbnails/Thumbnail_{car_id}.xds")

    def _read_pack(self, name: str):
        if self.packs is None:
            from dsfforza.build import fm4_dlc

            self.packs = fm4_dlc.PackUI.cached(self.pack_list) if self.pack_list else False
        data = self.packs.read(name) if self.packs else None
        return read_xds_rgba(data) if data else None

    def logo(self, make: str):
        key = LOGO_ALIASES.get(make.lower(), make).replace(" ", "").replace("-", "")
        names = [f"UI4/Logos/{f}/L_MAN_{key}_Logo.xds" for f in LOGO_FOLDERS]
        for read in (self.read, self._read_fallback):
            for name in names:
                found = read(name)
                if found:
                    return found
        # A maker only the FM4 DLC packs have: its logo in the packs' UI textures, under its
        # name or under its List_CarMake.IconPathBase there (Austin-Healey's is L_MAN_AUS_Logo).
        self._read_pack("")  # opens the packs' index
        if self.packs:
            icon = self.packs.keys.get(make.lower())
            keys = [key] + ([icon] if icon and icon != key else [])
            for name in (f"UI4/Logos/{f}/L_MAN_{k}_Logo.xds" for k in keys for f in LOGO_FOLDERS):
                found = self._read_pack(name)
                if found:
                    return found
        return None

    def close(self) -> None:
        if self.image is not None:
            self.image.close()
        if self.fallback is not None:
            self.fallback[0].close()


# --- RGBA image helpers (bytearray, row-major) ----------------------------------------


class Image:
    def __init__(self, width: int, height: int, rgba=None, fill=(0, 0, 0, 0)):
        self.w, self.h = width, height
        self.px = bytearray(rgba) if rgba is not None else bytearray(bytes(fill) * (width * height))

    @classmethod
    def from_array(cls, rgba) -> Image:
        """From an (h, w, 4) uint8 array."""
        h, w = rgba.shape[:2]
        return cls(w, h, np.ascontiguousarray(rgba, dtype=np.uint8).tobytes())

    def array(self):
        """(h, w, 4) uint8 view of the pixels (writes go to the image)."""
        return np.frombuffer(self.px, np.uint8).reshape(self.h, self.w, 4)

    def crop(self, x0: int, y0: int, x1: int, y1: int) -> Image:
        return Image.from_array(self.array()[y0:y1, x0:x1])

    def bbox(self, threshold: int = 8, region=None) -> tuple[int, int, int, int] | None:
        x0, y0, x1, y1 = region or (0, 0, self.w, self.h)
        hit = self.array()[y0:y1, x0:x1, 3] > threshold
        ys, xs = np.flatnonzero(hit.any(axis=1)), np.flatnonzero(hit.any(axis=0))
        if not len(ys):
            return None
        return (x0 + int(xs[0]), y0 + int(ys[0]), x0 + int(xs[-1]) + 1, y0 + int(ys[-1]) + 1)

    def flip_h(self) -> Image:
        return Image.from_array(self.array()[:, ::-1])

    def resize(self, width: int, height: int) -> Image:
        """Area-average resample with alpha weighting (for shrinking): each output
        pixel averages the source area it covers, colours weighted by alpha."""
        fast = _accel.image_resize(self.array(), width, height)
        if fast is not None:
            return Image.from_array(fast)
        wy, wx = _area_weights(self.h, height), _area_weights(self.w, width)
        src = self.array().astype(np.float64)
        a = src[..., 3]
        acc_a = wy @ a @ wx.T
        acc = np.stack([wy @ (src[..., c] * a) @ wx.T for c in range(3)], axis=-1)
        total = wy.sum(axis=1)[:, None] * wx.sum(axis=1)[None]
        out = np.zeros((height, width, 4), np.uint8)
        rgb = np.minimum(255, np.floor(acc / np.where(acc_a > 0, acc_a, 1)[..., None] + 0.5))
        out[..., :3] = np.where((acc_a > 0)[..., None], rgb, 0)
        out[..., 3] = np.minimum(255, np.floor(acc_a / np.maximum(total, 1e-9) + 0.5))
        return Image.from_array(out)

    def fit(self, max_w: int, max_h: int) -> Image:
        scale = min(max_w / self.w, max_h / self.h)
        return self.resize(max(1, round(self.w * scale)), max(1, round(self.h * scale)))

    def paste(self, other: Image, left: int, top: int) -> None:
        """Alpha-composite `other` over this image (both straight alpha)."""
        x0, y0 = max(0, left), max(0, top)
        x1, y1 = min(self.w, left + other.w), min(self.h, top + other.h)
        if x0 >= x1 or y0 >= y1:
            return
        src_u8 = other.array()[y0 - top : y1 - top, x0 - left : x1 - left]
        dst = self.array()[y0:y1, x0:x1]
        sa = src_u8[..., 3]
        opaque = sa == 255
        if opaque.any():
            dst[opaque] = src_u8[opaque]
        partial = (sa > 0) & ~opaque
        if not partial.any():
            return
        s = src_u8[partial].astype(np.float64)
        d = dst[partial]
        a = s[:, 3] / 255
        b = d[:, 3] / 255
        out_a = a + b * (1 - a)
        rgb = (s[:, :3] * a[:, None] + d[:, :3] * (b * (1 - a))[:, None]) / out_a[:, None]
        out_px = np.empty((len(s), 4), dtype=np.uint8)
        out_px[:, :3] = np.floor(rgb + 0.5)
        out_px[:, 3] = np.floor(out_a * 255 + 0.5)
        dst[partial] = out_px


def _area_weights(size: int, out: int):
    """(out, size) matrix: how much of source cell j output cell i covers."""
    edges = np.arange(out + 1) * (size / out)
    lo, hi = edges[:-1, None], edges[1:, None]
    j = np.arange(size)[None]
    return np.clip(np.minimum(hi, j + 1) - np.maximum(lo, j), 0, None)


# --- nameplates: a small stroke font ----------------------------------------------------
# Strokes on a 4 x 6 grid (x right, y down); each glyph is a list of polylines.
# TODO(fit, #139): the letterforms and the chrome look of _text_plate are drawn by eye "in the
# style of" vanilla's plates, which are each car's own logotype (no typeset font to measure).
# Model labels use this only without a usable source UI face or glyph. Also used for maker badges.

STROKES = {
    "A": [[(0, 6), (0, 2), (2, 0), (4, 2), (4, 6)], [(0, 3.5), (4, 3.5)]],
    "B": [[(0, 0), (0, 6), (3, 6), (4, 5), (4, 4), (3, 3), (0, 3)], [(0, 0), (3, 0), (4, 1), (4, 2), (3, 3)]],
    "C": [[(4, 1), (3, 0), (1, 0), (0, 1), (0, 5), (1, 6), (3, 6), (4, 5)]],
    "D": [[(0, 0), (0, 6), (3, 6), (4, 5), (4, 1), (3, 0), (0, 0)]],
    "E": [[(4, 0), (0, 0), (0, 6), (4, 6)], [(0, 3), (3, 3)]],
    "F": [[(4, 0), (0, 0), (0, 6)], [(0, 3), (3, 3)]],
    "G": [[(4, 1), (3, 0), (1, 0), (0, 1), (0, 5), (1, 6), (3, 6), (4, 5), (4, 3), (2, 3)]],
    "H": [[(0, 0), (0, 6)], [(4, 0), (4, 6)], [(0, 3), (4, 3)]],
    "I": [[(1, 0), (3, 0)], [(2, 0), (2, 6)], [(1, 6), (3, 6)]],
    "J": [[(4, 0), (4, 5), (3, 6), (1, 6), (0, 5)]],
    "K": [[(0, 0), (0, 6)], [(4, 0), (0, 3.5)], [(1.3, 2.7), (4, 6)]],
    "L": [[(0, 0), (0, 6), (4, 6)]],
    "M": [[(0, 6), (0, 0), (2, 3), (4, 0), (4, 6)]],
    "N": [[(0, 6), (0, 0), (4, 6), (4, 0)]],
    "O": [[(1, 0), (3, 0), (4, 1), (4, 5), (3, 6), (1, 6), (0, 5), (0, 1), (1, 0)]],
    "P": [[(0, 6), (0, 0), (3, 0), (4, 1), (4, 2), (3, 3), (0, 3)]],
    "Q": [[(1, 0), (3, 0), (4, 1), (4, 5), (3, 6), (1, 6), (0, 5), (0, 1), (1, 0)], [(2.5, 4.5), (4, 6)]],
    "R": [[(0, 6), (0, 0), (3, 0), (4, 1), (4, 2), (3, 3), (0, 3)], [(2, 3), (4, 6)]],
    "S": [[(4, 1), (3, 0), (1, 0), (0, 1), (0, 2), (1, 3), (3, 3), (4, 4), (4, 5), (3, 6), (1, 6), (0, 5)]],
    "T": [[(0, 0), (4, 0)], [(2, 0), (2, 6)]],
    "U": [[(0, 0), (0, 5), (1, 6), (3, 6), (4, 5), (4, 0)]],
    "V": [[(0, 0), (2, 6), (4, 0)]],
    "W": [[(0, 0), (1, 6), (2, 3), (3, 6), (4, 0)]],
    "X": [[(0, 0), (4, 6)], [(4, 0), (0, 6)]],
    "Y": [[(0, 0), (2, 3), (4, 0)], [(2, 3), (2, 6)]],
    "Z": [[(0, 0), (4, 0), (0, 6), (4, 6)]],
    "0": [[(1, 0), (3, 0), (4, 1), (4, 5), (3, 6), (1, 6), (0, 5), (0, 1), (1, 0)], [(4, 1), (0, 5)]],
    "1": [[(1, 1), (2, 0), (2, 6)], [(1, 6), (3, 6)]],
    "2": [[(0, 1), (1, 0), (3, 0), (4, 1), (4, 2), (0, 6), (4, 6)]],
    "3": [[(0, 1), (1, 0), (3, 0), (4, 1), (4, 2), (3, 3), (1, 3)], [(3, 3), (4, 4), (4, 5), (3, 6), (1, 6), (0, 5)]],
    "4": [[(3, 6), (3, 0), (0, 4), (4, 4)]],
    "5": [[(4, 0), (0, 0), (0, 3), (3, 3), (4, 4), (4, 5), (3, 6), (0, 6)]],
    "6": [[(4, 1), (3, 0), (1, 0), (0, 1), (0, 5), (1, 6), (3, 6), (4, 5), (4, 4), (3, 3), (0, 3)]],
    "7": [[(0, 0), (4, 0), (1.5, 6)]],
    "8": [
        [
            (1, 3),
            (0, 2),
            (0, 1),
            (1, 0),
            (3, 0),
            (4, 1),
            (4, 2),
            (3, 3),
            (1, 3),
            (0, 4),
            (0, 5),
            (1, 6),
            (3, 6),
            (4, 5),
            (4, 4),
            (3, 3),
        ]
    ],
    "9": [[(4, 3), (1, 3), (0, 2), (0, 1), (1, 0), (3, 0), (4, 1), (4, 5), (3, 6), (1, 6), (0, 5)]],
    "-": [[(0.5, 3.2), (3.5, 3.2)]],
    ".": [[(1.8, 5.8), (2.2, 5.8)]],
    "/": [[(0, 6), (4, 0)]],
    "&": [[(4, 6), (1, 2), (1, 1), (2, 0), (3, 1), (3, 2), (0, 4), (0, 5), (1, 6), (2, 6), (4, 4)]],
    "#": [[(1.4, 0), (0.6, 6)], [(3.4, 0), (2.6, 6)], [(0, 2), (4, 2)], [(0, 4), (4, 4)]],
    "'": [[(1, 0), (1, 1.6)]],
    '"': [[(1, 0), (1, 1.6)], [(2.6, 0), (2.6, 1.6)]],
    "(": [[(3, 0), (2, 1), (1.6, 3), (2, 5), (3, 6)]],
    ")": [[(1, 0), (2, 1), (2.4, 3), (2, 5), (1, 6)]],
    ",": [[(1.3, 5.6), (0.7, 7)]],
    ":": [[(1, 1.8), (1, 1.8)], [(1, 5.8), (1, 5.8)]],
    "!": [[(1, 0), (1, 3.8)], [(1, 5.8), (1, 5.8)]],
    "+": [[(0.5, 3.2), (3.5, 3.2)], [(2, 1.7), (2, 4.7)]],
    # letters NFD does not split into a base and a mark
    "Ø": [[(1, 0), (3, 0), (4, 1), (4, 5), (3, 6), (1, 6), (0, 5), (0, 1), (1, 0)], [(4.4, -0.6), (-0.4, 6.6)]],
    "Æ": [[(0, 6), (0, 2), (2, 0), (4, 0)], [(2, 0), (2, 6), (4, 6)], [(0, 3.5), (3.4, 3.5)]],
    "Œ": [[(4, 0), (1, 0), (0, 1), (0, 5), (1, 6), (4, 6)], [(2, 0), (2, 6)], [(2, 3), (3.6, 3)]],
    "Ł": [[(0.8, 0), (0.8, 6), (4, 6)], [(-0.4, 3.8), (2.2, 2.2)]],
    "Đ": [[(0.6, 0), (0.6, 6), (3.2, 6), (4, 5), (4, 1), (3.2, 0), (0.6, 0)], [(-0.6, 3), (2, 3)]],
    "Þ": [[(0, 0), (0, 6)], [(0, 1.4), (3, 1.4), (4, 2.4), (4, 3.4), (3, 4.4), (0, 4.4)]],
    "Ħ": [[(0, 0), (0, 6)], [(4, 0), (4, 6)], [(0, 3.4), (4, 3.4)], [(-0.6, 1.4), (4.6, 1.4)]],
    "Ŧ": [[(0, 0), (4, 0)], [(2, 0), (2, 6)], [(0.8, 3), (3.2, 3)]],
    "Ŋ": [[(0, 6), (0, 0)], [(0, 1), (1, 0), (3, 0), (4, 1), (4, 7), (3, 8), (2, 8)]],
}
STROKES["Ð"] = STROKES["Đ"]

# Diacritics: a precomposed letter (É, Ó, Ü, Ñ, Ç, Å, Č, ...) is drawn as its
# NFD base letter plus these strokes. The letters are bold (a stroke is
# almost 2 units wide), so marks above sit clear of the letter's top at y 0 and
# go up to about y -3.4, marks below go down to about y 8.6; _text_plate gives
# the plate that much more height only when a text has such a mark.
MARKS_ABOVE = {
    "\N{COMBINING GRAVE ACCENT}": [[(1.0, -3.4), (2.6, -2.4)]],
    "\N{COMBINING ACUTE ACCENT}": [[(1.4, -2.4), (3.0, -3.4)]],
    "\N{COMBINING CIRCUMFLEX ACCENT}": [[(0.6, -2.4), (2, -3.4), (3.4, -2.4)]],
    "\N{COMBINING TILDE}": [[(0.2, -2.5), (1.2, -3.4), (2.8, -2.5), (3.8, -3.4)]],
    "\N{COMBINING MACRON}": [[(0.6, -2.9), (3.4, -2.9)]],
    "\N{COMBINING BREVE}": [[(0.6, -3.4), (1.3, -2.5), (2.7, -2.5), (3.4, -3.4)]],
    "\N{COMBINING DOT ABOVE}": [[(2, -2.9), (2, -2.9)]],
    "\N{COMBINING DIAERESIS}": [[(0.8, -2.9), (0.8, -2.9)], [(3.2, -2.9), (3.2, -2.9)]],
    "\N{COMBINING RING ABOVE}": [[(2, -2.2), (2.8, -3.0), (2, -3.8), (1.2, -3.0), (2, -2.2)]],
    "\N{COMBINING DOUBLE ACUTE ACCENT}": [[(0.6, -2.4), (1.8, -3.4)], [(2.4, -2.4), (3.6, -3.4)]],
    "\N{COMBINING CARON}": [[(0.6, -3.4), (2, -2.4), (3.4, -3.4)]],
}
MARKS_BELOW = {
    "\N{COMBINING DOT BELOW}": [[(2, 8.0), (2, 8.0)]],
    "\N{COMBINING COMMA BELOW}": [[(2.3, 7.6), (1.7, 8.6)]],
    "\N{COMBINING CEDILLA}": [[(2, 6), (2.4, 7.4), (3.0, 7.8), (2.4, 8.6), (1.2, 8.6)]],
    "\N{COMBINING OGONEK}": [[(3.6, 6), (2.8, 7.4), (3.4, 8.6), (4.2, 8.6)]],
}
# Advance of the narrow punctuation drawn at x 1 (a share of a letter's 5.4 units, a
# space's is 0.6): 2.4 units between its stroke and the neighbours' stems either side.
NARROW = {"'": 0.63, ",": 0.63, ":": 0.63, "!": 0.63, '"': 0.93}
MARK_STACK = 2.2  # a second mark above another (Vietnamese) sits this much higher
# Characters drawn as another one (typographic quotes and dashes in Forza's names).
CHAR_FOLD = {
    "\N{RIGHT SINGLE QUOTATION MARK}": "'",
    "\N{LEFT SINGLE QUOTATION MARK}": "'",
    "\N{LEFT DOUBLE QUOTATION MARK}": '"',
    "\N{RIGHT DOUBLE QUOTATION MARK}": '"',
    "\N{EN DASH}": "-",
    "\N{EM DASH}": "-",
    "\N{ACUTE ACCENT}": "'",
    "\N{MODIFIER LETTER APOSTROPHE}": "'",  # "ŉ".upper()
    "\N{LATIN SMALL LETTER KRA}": "K",  # no capital
}
# Ligatures drawn as their letters (text_plate's upper() already makes ß "SS").
TEXT_FOLD = str.maketrans(
    {
        "Ĳ": "IJ",
        "Ŀ": "L",
        "Ǆ": "DŽ",
        "ǅ": "DŽ",
        "Ǉ": "LJ",
        "ǈ": "LJ",
        "Ǌ": "NJ",
        "ǋ": "NJ",
        "Ǳ": "DZ",
        "ǲ": "DZ",
        "ẞ": "SS",
    }
)


def glyph_strokes(ch: str) -> list | None:
    """The polylines of one (upper-case) character on the 4 x 6 grid, marks
    included; None when the stroke font cannot draw it."""
    ch = CHAR_FOLD.get(ch, ch)
    if ch in STROKES:
        return STROKES[ch]
    if ch == " ":
        return []
    import unicodedata

    base, *marks = unicodedata.normalize("NFD", ch)
    if base not in STROKES or not marks:
        return None
    lines = list(STROKES[base])
    above = below = 0
    for mark in marks:
        if mark in MARKS_ABOVE:
            lift = -MARK_STACK * above
            lines += [[(x, y + lift) for x, y in line] for line in MARKS_ABOVE[mark]]
            above += 1
        elif mark in MARKS_BELOW and not below:
            lines += MARKS_BELOW[mark]
            below += 1
        else:
            return None
    return lines


def missing_glyphs(text: str) -> str:
    """The characters of `text` the nameplate stroke font cannot draw (in order, once each)."""
    return "".join(dict.fromkeys(ch for ch in text.upper().translate(TEXT_FOLD) if glyph_strokes(ch) is None))


def _segment_distance(px, py, a, b) -> float:
    ax, ay = a
    bx, by = b
    dx, dy = bx - ax, by - ay
    length = dx * dx + dy * dy
    t = 0.0 if length == 0 else max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / length))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


PLATE_TILE = (8, 24)  # rows x columns of samples' pixels measured together in _plate_coverage


def _plate_coverage(segs, width: int, height: int, ss: int, stroke: float, outline: float, reach: float):
    """(core, edge), (height, width) int arrays: how many of a pixel's ss x ss samples lie
    within `stroke` of the nearest stroke segment, and how many within the outline beyond
    it. The distances come from numpy, a tile of PLATE_TILE pixels at a time, over the
    segments whose box is within `reach` of the tile. A segment farther than `reach` from
    a pixel never decides it either way (it is more than stroke + outline away), so the
    tile's segments give each sample the decision the segments near its row would. A
    sample within 1e-9 of either limit is measured again with _segment_distance over the
    segments near its pixel (math.hypot), as the per-sample loop did, so every count is
    the loop's."""
    import numpy as np

    from dsfforza import _accel

    if not segs:
        return np.zeros((height, width), np.int64), np.zeros((height, width), np.int64)
    seg = np.array([(a[0], a[1], b[0], b[1]) for a, b in segs], dtype=np.float64)
    fast = _accel.plate_coverage(seg, width, height, ss, stroke, outline, reach)
    if fast is not None:
        core_count, edge_count, unsure_coords = fast
        if len(unsure_coords):
            local_by_pixel: dict[tuple[int, int], list] = {}
            for px, py, sx, sy in unsure_coords.tolist():
                pkey = (px, py)
                local = local_by_pixel.get(pkey)
                if local is None:
                    local = [
                        (a, b)
                        for a, b in segs
                        if min(a[1], b[1]) - reach <= py + 1
                        and max(a[1], b[1]) + reach >= py
                        and min(a[0], b[0]) - reach <= px + 1
                        and max(a[0], b[0]) + reach >= px
                    ]
                    local_by_pixel[pkey] = local
                if not local:
                    continue
                exact = min(_segment_distance(px + (sx + 0.5) / ss, py + (sy + 0.5) / ss, a, b) for a, b in local)
                if exact <= stroke:
                    core_count[py, px] += 1
                elif exact <= stroke + outline:
                    edge_count[py, px] += 1
        return core_count, edge_count
    core_count = np.zeros((height, width), np.int64)
    edge_count = np.zeros((height, width), np.int64)
    ylo, yhi = np.minimum(seg[:, 1], seg[:, 3]) - reach, np.maximum(seg[:, 1], seg[:, 3]) + reach
    xlo, xhi = np.minimum(seg[:, 0], seg[:, 2]) - reach, np.maximum(seg[:, 0], seg[:, 2]) + reach
    offsets = np.array([(sx + 0.5) / ss for sx in range(ss)])
    tile_rows, tile_cols = PLATE_TILE
    for r0 in range(0, height, tile_rows):
        r1 = min(height, r0 + tile_rows)
        rows = np.flatnonzero((ylo <= r1) & (yhi >= r0))  # near any row r0..r1 - 1 (row py: ylo <= py + 1, yhi >= py)
        if not len(rows):
            continue
        fy_rows = np.arange(r0, r1, dtype=np.float64)[:, None, None, None] + offsets[None, None, :, None]
        for c0 in range(0, width, tile_cols):
            c1 = min(width, c0 + tile_cols)
            pick = rows[(xlo[rows] <= c1) & (xhi[rows] >= c0)]
            if not len(pick):
                continue
            ax, ay, bx, by = (seg[pick, k] for k in range(4))
            dx, dy = bx - ax, by - ay
            length = dx * dx + dy * dy
            # samples (row, column, sy, sx) along the first axis, segments along the second
            nr, nc = r1 - r0, c1 - c0
            shape = (nr, nc, ss, ss)
            fx = np.broadcast_to(
                np.arange(c0, c1, dtype=np.float64)[None, :, None, None] + offsets[None, None, None, :], shape
            ).reshape(-1, 1)
            fy = np.broadcast_to(fy_rows, shape).reshape(-1, 1)
            with np.errstate(divide="ignore", invalid="ignore"):
                t = np.where(length == 0, 0.0, np.clip(((fx - ax) * dx + (fy - ay) * dy) / length, 0.0, 1.0))
            d = np.hypot(fx - (ax + t * dx), fy - (ay + t * dy)).min(axis=1)
            core = d <= stroke
            edge = ~core & (d <= stroke + outline)
            unsure = np.flatnonzero((np.abs(d - stroke) < 1e-9) | (np.abs(d - (stroke + outline)) < 1e-9))
            for i in unsure.tolist():
                row, col, sy, sx = np.unravel_index(i, shape)
                px, py = c0 + int(col), r0 + int(row)
                local = [
                    (a, b)
                    for a, b in segs
                    if min(a[1], b[1]) - reach <= py + 1
                    and max(a[1], b[1]) + reach >= py
                    and min(a[0], b[0]) - reach <= px + 1
                    and max(a[0], b[0]) + reach >= px
                ]
                fxi, fyi = px + (sx + 0.5) / ss, py + (sy + 0.5) / ss
                exact = min(_segment_distance(fxi, fyi, a, b) for a, b in local)
                core[i], edge[i] = exact <= stroke, stroke < exact <= stroke + outline
            core_count[r0:r1, c0:c1] = core.reshape(nr, nc, -1).sum(axis=2)
            edge_count[r0:r1, c0:c1] = edge.reshape(nr, nc, -1).sum(axis=2)
    return core_count, edge_count


_TEXT_PLATES: dict = {}


def text_plate(text: str, height: int = 40, italic: float = 0.22) -> Image:
    """A chrome nameplate in the style of DSF's vehicles_font model badges:
    bold strokes, light-to-dark vertical gradient, dark outline, transparent
    background. Characters without strokes are skipped. Cached (a few seconds
    of pure Python per name; the garage picture and the HUD plate of a car
    share one render): treat the result as read-only."""
    key = (text.upper().translate(TEXT_FOLD), height, italic)
    if key not in _TEXT_PLATES:
        _TEXT_PLATES[key] = _text_plate(*key)
    return _TEXT_PLATES[key]


def _text_plate(text: str, height: int, italic: float) -> Image:
    """`height` is the plate's height for letters without marks (the grid's 6
    units plus the outline); a text with marks above or below the letters
    (glyph_strokes) gets that much more room above or below."""
    # TODO(fit, #139): stroke, outline, advance, italic and the chrome gradient below are by eye.
    cell = height / 9.0  # grid unit in pixels
    stroke = cell * 0.95  # half-width of a stroke
    outline = cell * 0.55
    advance = 5.4 * cell
    widths = [advance * (0.6 if ch == " " else NARROW.get(CHAR_FOLD.get(ch, ch), 1)) for ch in text]
    glyphs = [glyph_strokes(ch) or [] for ch in text]
    ys = [y for lines in glyphs for line in lines for _, y in line]
    above = max(0.0, -min(ys, default=0.0))  # grid units over the letters' top (y 0)
    below = max(0.0, max(ys, default=6.0) - 6.0)
    extra_top = math.ceil(above * cell)
    height += extra_top + math.ceil(below * cell)
    width = int(sum(widths) + 2 * (stroke + outline) + italic * 6 * cell + 2)
    origin_y = 1.5 * cell + extra_top
    segs = []
    x = stroke + outline + 1
    for lines, w in zip(glyphs, widths):
        for line in lines:
            pts = [(x + gx * cell + italic * (6 - gy) * cell, origin_y + gy * cell) for gx, gy in line]
            segs += list(itertools.pairwise(pts))
        x += w
    if above or below:  # a mark on the last letter (sheared right) may need more width
        width = max(width, math.ceil(max(p[0] for seg in segs for p in seg) + stroke + outline + 1))
    img = Image(width, height)
    ss = 3
    reach = stroke + outline + 1
    core, edge = _plate_coverage(segs, width, height, ss, stroke, outline, reach)
    shades = []
    for py in range(height):
        t = (py - origin_y) / (6 * cell)  # 0 top .. 1 bottom of the letters
        # chrome: bright top, a dark band just under the middle, bright again below
        shades.append(235 - 150 * math.exp(-(((t - 0.55) / 0.18) ** 2)) - 40 * max(0.0, t))
    # Per covered pixel, as numpy over the image (the same float operations per pixel):
    # alpha = min(1, c + e), lum = max(0, (shade * c + 20 * e) / max(alpha, 1e-6)), int().
    drawn = (core != 0) | (edge != 0)
    c, e = core / (ss * ss), edge / (ss * ss)
    alpha = np.minimum(1.0, c + e)
    lum = np.maximum(0.0, (np.array(shades)[:, None] * c + 20 * e) / np.maximum(alpha, 1e-6))
    pixels = np.stack([lum, lum, np.minimum(255, lum * 1.03), alpha * 255], axis=-1).astype(np.int64)
    img.array()[drawn] = pixels[drawn].astype(np.uint8)
    return img


# One render height for every nameplate, which nameplate() then fits down (the text_plate cache
# keys on it): twice the plates' 38 px of the earlier picture layout. Tooling: a supersampling size.
PLATE_RENDER_H = 76


def nameplate(
    text: str, max_w: int = 98, max_h: int = 34, min_h: int = 18, *, face: plate_fonts.Face | None = None
) -> Image:
    """Fit a single source UI label into the package's plate bounds.

    TODO(fit, #139): without a usable face or glyph, the stroke fallback still splits
    a long name at the middle space below min_h. Vanilla logotypes have no typeset rule.
    """
    if face is not None and (rgba := face.render(text, (max_w, max_h))) is not None:
        return Image.from_array(rgba)
    render_h = max(2 * max_h, PLATE_RENDER_H)  # one render size for picture and HUD plates (cache)
    plate = text_plate(text, render_h)
    one = plate.fit(max_w, max_h)
    words = text.split()
    if one.h * render_h / plate.h >= min_h or len(words) < 2:  # the letters' height, without room for accents
        return one
    best = min(range(1, len(words)), key=lambda k: abs(len(" ".join(words[:k])) - len(" ".join(words[k:]))))
    lines = [text_plate(" ".join(words[:best]), render_h), text_plate(" ".join(words[best:]), render_h)]
    width = max(l.w for l in lines)
    stacked = Image(width, sum(l.h for l in lines))
    stacked.paste(lines[0], (width - lines[0].w) // 2, 0)
    stacked.paste(lines[1], (width - lines[1].w) // 2, lines[0].h)
    return stacked.fit(max_w, max_h)


# --- Forza model-script emblem nameplates (issue #139, research/gui-assets.md) ----------
#
# Vanilla DSF vehicles_font nameplates are each car's own logotype (141 plates: width
# median 97 px, p90 99, max 100; height 8..47, median 21, p90 37; luminance p50 median 186,
# p90 median 238, top/mid/bottom median 198/192/171). Most Forza cars carry their own
# exterior model-script badge in `<media>.carbin` (`emblem`, `badge`, `badge_chrome`, plus
# adjacent trunk/bumper `chrome` lettering like BMW M6) textured from `nodamage.xds`
# (Forza's main-carbin atlas; `nodamage_LOD0.xds` is for `_lod0`/`_cockpit` carbins and can
# have different UV packing). Criteria below were measured across all 721 cached Forza cars
# (zero per-car exceptions): 286/672 non-vanilla cars extract an authentic Forza script; the
# remaining 386 (and offline/Web Builder builds without cached carbin/nodamage) fall back
# cleanly to `nameplate()` while vanilla-matched cars keep their stock DSF plate.

EMBLEM_MATERIALS = frozenset({"emblem", "badge", "badge_chrome"})
EMBLEM_CHROME_SECTIONS = frozenset({"trunk", "bumperra"})
EMBLEM_EXCLUDE_SECTIONS = (
    "headlight",
    "taillight",
    "interior",
    "wheel",
    "caliper",
    "rotor",
    "seat",
    "steering",
    "dash",
    "engine",
    "exhaust",
    "undercarriage",
    "mirror",
    "cage",
    "glass",
    "lexan",
)
EMBLEM_ALPHA_CUT = 128  # Forza alpha-test threshold (forza_materials.py)
EMBLEM_CLUSTER_GAP_M = 0.022  # 2.2 cm 3D bbox proximity: merges multi-letter scripts, separates keyholes/bezels
EMBLEM_PLATE_BOX = (98, 34)  # CELL - 1 x dsfcar.image_limits()["plate.png"][1] (vanilla median 97 x 21, p90 99 x 37)
_EMBLEM_WORD_CACHE: dict[tuple[str, float], np.ndarray | None] = {}


def _emblem_blur3(img: np.ndarray) -> np.ndarray:
    p = np.pad(img, 1, mode="edge")
    return (
        p[:-2, :-2]
        + 2 * p[:-2, 1:-1]
        + p[:-2, 2:]
        + 2 * p[1:-1, :-2]
        + 4 * p[1:-1, 1:-1]
        + 2 * p[1:-1, 2:]
        + p[2:, :-2]
        + 2 * p[2:, 1:-1]
        + p[2:, 2:]
    ) / 16.0


def _emblem_sobel(img: np.ndarray) -> np.ndarray:
    p = np.pad(img, 1, mode="edge")
    gx = (p[:-2, 2:] + 2 * p[1:-1, 2:] + p[2:, 2:]) - (p[:-2, :-2] + 2 * p[1:-1, :-2] + p[2:, :-2])
    gy = (p[2:, :-2] + 2 * p[2:, 1:-1] + p[2:, 2:]) - (p[:-2, :-2] + 2 * p[:-2, 1:-1] + p[:-2, 2:])
    return np.hypot(gx, gy)


def _emblem_ncc(a: np.ndarray, b: np.ndarray) -> float:
    fa, fb = a - a.mean(), b - b.mean()
    denom = float(np.linalg.norm(fa) * np.linalg.norm(fb))
    return float((fa * fb).sum() / denom) if denom > 1e-6 else 0.0


def _emblem_gray_alpha(rgba: np.ndarray, w: int, h: int) -> tuple[np.ndarray, np.ndarray]:
    im = Image.from_array(rgba).resize(w, h).array().astype(np.float32)
    alpha = im[..., 3] / 255.0
    gray = (0.299 * im[..., 0] + 0.587 * im[..., 1] + 0.114 * im[..., 2]) / 255.0
    return gray, alpha


def _emblem_foreground_ink(rgba: np.ndarray, w: int, h: int) -> tuple[np.ndarray, bool]:
    """Letter ink map: alpha for alpha-cutout badges, luminance deviation from border for solid plates."""
    gray, alpha = _emblem_gray_alpha(rgba, w, h)
    if (alpha >= 0.45).mean() < 0.78:
        return alpha, False
    border = np.concatenate([gray[0, :], gray[-1, :], gray[:, 0], gray[:, -1]])
    diff = np.abs(gray - float(np.median(border)))
    mx = float(diff.max())
    return (np.clip(diff / mx, 0.0, 1.0), True) if mx > 0.08 else (alpha, True)


def _emblem_crop_runs(mask: np.ndarray, arr: np.ndarray, *, axis: int, min_span: int, gap_merge: int = 0) -> list:
    on = mask.any(axis=1 - axis)
    padded = np.concatenate([[False], on, [False]])
    starts = np.flatnonzero(~padded[:-1] & padded[1:])
    ends = np.flatnonzero(padded[:-1] & ~padded[1:])
    if len(starts) < 2:
        return []
    runs = [[int(starts[0]), int(ends[0])]]
    for s, e in zip(starts[1:], ends[1:]):
        if gap_merge and int(s) - runs[-1][1] <= gap_merge:
            runs[-1][1] = int(e)
        else:
            runs.append([int(s), int(e)])
    if len(runs) < 2:
        return []
    parts = []
    for s, e in runs:
        if e - s < min_span:
            continue
        sub_m = mask[s:e, :] if axis == 0 else mask[:, s:e]
        sub_a = arr[s:e, :] if axis == 0 else arr[:, s:e]
        ys, xs = np.nonzero(sub_m)
        if not len(ys):
            continue
        crop = sub_a[ys.min() : ys.max() + 1, xs.min() : xs.max() + 1]
        if crop.shape[1] >= 12 and crop.shape[0] >= 10:
            parts.append(crop)
    return parts


def _split_logo_parts(img: Image) -> list[np.ndarray]:
    """Whole maker logo plus cleanly separated horizontal/vertical bands (symbol and wordmark)."""
    arr = img.array()
    mask = arr[..., 3] > 32
    parts = [arr]
    parts.extend(_emblem_crop_runs(mask, arr, axis=0, min_span=10))
    parts.extend(_emblem_crop_runs(mask, arr, axis=1, min_span=15, gap_merge=max(8, int(arr.shape[1] * 0.04))))
    return parts


def _logo_similarity(cand: np.ndarray, logo_part: np.ndarray) -> float:
    """Visual similarity between an extracted emblem and a Forza maker logo (or logo band)."""
    ah, aw = cand.shape[:2]
    bh, bw = logo_part.shape[:2]
    asp_a, asp_b = aw / max(1, ah), bw / max(1, bh)
    if max(asp_a, asp_b) / max(min(asp_a, asp_b), 1e-6) > 1.95:
        return 0.0
    tw = 48
    th = max(14, min(48, int(round(48.0 / max(0.5, 0.5 * (asp_a + asp_b))))))
    ga, aa = _emblem_gray_alpha(cand, tw, th)
    gb, ab = _emblem_gray_alpha(logo_part, tw, th)
    ea = _emblem_blur3(_emblem_sobel(ga * aa) + 0.5 * _emblem_sobel(aa))
    eb = _emblem_blur3(_emblem_sobel(gb * ab) + 0.5 * _emblem_sobel(ab))
    edge_ncc = _emblem_ncc(ea, eb)
    alpha_ncc = _emblem_ncc(_emblem_blur3(aa), _emblem_blur3(ab))
    gray_ncc = abs(_emblem_ncc(ga * aa, gb * ab))
    ba, bb = aa >= 0.45, ab >= 0.45
    iou = float((ba & bb).sum()) / max(1, int((ba | bb).sum()))
    if ba.mean() > 0.72 and bb.mean() > 0.72:
        return float(0.45 * edge_ncc + 0.35 * gray_ncc + 0.20 * iou) if max(edge_ncc, gray_ncc) > 0.30 else 0.0
    ink_ncc = 0.0
    if ba.mean() > 0.78 and bb.mean() <= 0.72:
        fc, _ = _emblem_foreground_ink(cand, tw, th)
        ink_ncc = max(
            _emblem_ncc(_emblem_blur3(fc), _emblem_blur3(ab)), _emblem_ncc(_emblem_blur3(1.0 - fc), _emblem_blur3(ab))
        )
    return float(max(alpha_ncc, ink_ncc, 0.5 * alpha_ncc + 0.5 * edge_ncc, 0.65 * edge_ncc + 0.35 * iou))


def _clean_word_mask(text: str, italic: float = 0.0) -> np.ndarray | None:
    """Core-only stroke mask (no dark outline) used for shift-tolerant wordmark comparison."""
    key = (text, italic)
    if key in _EMBLEM_WORD_CACHE:
        return _EMBLEM_WORD_CACHE[key]
    folded = text.upper().translate(TEXT_FOLD)
    height = 36
    cell = height / 9.0
    stroke, advance = cell * 0.85, 5.4 * cell
    widths = [advance * (0.6 if ch == " " else NARROW.get(CHAR_FOLD.get(ch, ch), 1)) for ch in folded]
    glyphs = [glyph_strokes(ch) or [] for ch in folded]
    segs = []
    x = stroke + 2.0
    for lines, w in zip(glyphs, widths):
        for line in lines:
            pts = [(x + gx * cell + italic * (6 - gy) * cell, 1.5 * cell + gy * cell) for gx, gy in line]
            segs.extend(itertools.pairwise(pts))
        x += w
    result: np.ndarray | None = None
    if segs:
        width = int(sum(widths) + 2 * stroke + italic * 6 * cell + 4)
        core, _ = _plate_coverage(segs, width, height, 2, stroke, 0.0, stroke + 1.0)
        ys, xs = np.nonzero(core > 0)
        if len(ys):
            result = (core[ys.min() : ys.max() + 1, xs.min() : xs.max() + 1] > 0).astype(np.float32)
    _EMBLEM_WORD_CACHE[key] = result
    return result


def _resize_mask_f32(arr: np.ndarray, w: int, h: int) -> np.ndarray:
    u8 = np.zeros((*arr.shape, 4), np.uint8)
    u8[..., 3] = np.clip(np.round(arr * 255), 0, 255).astype(np.uint8)
    return Image.from_array(u8).resize(w, h).array()[..., 3].astype(np.float32) / 255.0


def _word_ncc(cand_rgba: np.ndarray, text: str) -> float:
    clean = "".join(ch for ch in text.upper() if ch.isalnum() or ch in " -&/").strip()
    if len(clean) < 2:
        return 0.0
    ah, aw = cand_rgba.shape[:2]
    asp_c = aw / max(1, ah)
    best = 0.0
    for italic in (0.0, 0.20):
        tpl = _clean_word_mask(clean, italic)
        if tpl is None:
            continue
        asp_t = tpl.shape[1] / max(1, tpl.shape[0])
        if max(asp_c, asp_t) / max(min(asp_c, asp_t), 1e-6) > 2.8:
            continue
        th = 20
        tw = max(24, min(96, int(round(th * asp_c))))
        raw_fc, is_solid = _emblem_foreground_ink(cand_rgba, tw, th)
        fc, ft = _emblem_blur3(raw_fc), _emblem_blur3(_resize_mask_f32(tpl, tw, th))
        s = max(
            _emblem_ncc(fc[:, max(0, dx) : tw + min(0, dx)], ft[:, max(0, -dx) : tw + min(0, -dx)])
            for dx in (-2, -1, 0, 1, 2)
        )
        if is_solid:
            s_inv = max(
                _emblem_ncc(1.0 - fc[:, max(0, dx) : tw + min(0, dx)], ft[:, max(0, -dx) : tw + min(0, -dx)])
                for dx in (-2, -1, 0, 1, 2)
            )
            s = max(s, s_inv)
        best = max(best, s)
    return best


def _word_match_score(cand_rgba: np.ndarray, text: str, *, allow_subcrop: bool = False) -> float:
    s = _word_ncc(cand_rgba, text)
    if allow_subcrop and len(text) >= 5:
        ah, aw = cand_rgba.shape[:2]
        if aw / max(1, ah) >= 3.5:
            sub = cand_rgba[:, int(round(aw * 0.18)) :]
            if sub.shape[1] >= 16:
                s = max(s, _word_ncc(sub, text))
    return s


def _make_word_candidates(make: str) -> list[str]:
    up = make.upper().strip()
    out = [up]
    if "-" in up:
        out.append(up.split("-")[0])
    if " " in up:
        out.extend(w for w in up.split() if len(w) >= 3)
    return [w for w in dict.fromkeys(out) if len(w) >= 3]


def _model_word_candidates(model: str, make_words: list[str], family: str | None = None) -> list[str]:
    up = model.upper().strip()
    mk_set = set(make_words)
    raw_words = [w for w in up.split() if w and not w.startswith("#")]
    filtered = [w for w in raw_words if w not in mk_set and not (len(w) == 4 and w.isdigit())]
    cands = [" ".join(filtered)] if filtered else []
    split_words = [w for w in up.replace("-", " ").split() if w]
    cands.extend(w for w in raw_words + split_words if len(w) >= 2 and not w.startswith("#") and w not in mk_set)
    for a, b in itertools.pairwise(filtered):
        cands.extend((f"{a} {b}", f"{a}{b}"))
    if family:
        fup = family.upper().strip()
        if len(fup) >= 2 and fup not in mk_set:
            cands.append(fup)
    return list(dict.fromkeys(cands))


def _pca_surface_normal(tri_p: np.ndarray, vn_unit: np.ndarray, areas: np.ndarray) -> np.ndarray | None:
    """Outward plane normal of a shallow/3D-extruded badge via smallest-variance PCA axis."""
    mean_vn = (vn_unit * areas[:, None]).sum(axis=0)
    vn_len = float(np.linalg.norm(mean_vn))
    if vn_len < 1e-6:
        return None
    mean_vn = mean_vn / vn_len
    pts = tri_p.reshape(-1, 3)
    w = np.repeat(areas, 3)
    w_sum = float(w.sum())
    if w_sum <= 1e-12:
        return mean_vn
    center = (pts * w[:, None]).sum(axis=0) / w_sum
    rel = pts - center[None, :]
    eigvals, eigvecs = np.linalg.eigh((rel * w[:, None]).T @ rel / w_sum)
    if eigvals[1] > 1e-8 and eigvals[0] / eigvals[1] < 0.25:
        n = eigvecs[:, 0]
        if float(np.dot(n, mean_vn)) < 0:
            n = -n
        if float(np.dot(n, mean_vn)) > 0.3:
            return n / float(np.linalg.norm(n))
    return mean_vn


def _style_emblem_plate(
    cropped: np.ndarray, normal_dot: np.ndarray | None = None, *, is_flat_chrome: bool = False
) -> np.ndarray:
    """Lift dark/unlit Forza `emblem` cubemap-dependent pixels into vanilla vehicles_font
    luminance range (measured on 141 stock plates: LumP50=186, LumP90=238, top->bot 198->171)
    while keeping authentic colours and bright shading intact."""
    out = cropped.copy()
    mask = out[..., 3] >= EMBLEM_ALPHA_CUT
    if not mask.any():
        return out
    rgb = out[..., :3].astype(np.float32)
    lum = 0.299 * rgb[..., 0] + 0.587 * rgb[..., 1] + 0.114 * rgb[..., 2]
    val_ch = rgb.max(axis=-1)
    chroma = val_ch - rgb.min(axis=-1)
    lum_p50, lum_p90 = float(np.percentile(lum[mask], 50)), float(np.percentile(lum[mask], 90))
    val_p90 = float(np.percentile(val_ch[mask], 90))
    lum_std, chroma_p90 = float(np.std(lum[mask])), float(np.percentile(chroma[mask], 90))
    chrome_ramp = 230.0 - 56.0 * np.linspace(0.0, 1.0, out.shape[0], dtype=np.float32)[:, None]

    if is_flat_chrome or (chroma_p90 < 28.0 and (lum_p90 < 145.0 or lum_p50 < 90.0)):
        if lum_std > 12.0 and lum_p90 > 35.0:
            p10 = float(np.percentile(lum[mask], 10))
            norm = np.clip((lum - p10) / max(lum_p90 - p10, 15.0), 0.0, 1.0)
            target = 0.65 * chrome_ramp + 0.35 * (120.0 + 125.0 * norm)
        else:
            bevel = (0.72 + 0.28 * np.clip(normal_dot, 0.0, 1.0)) if normal_dot is not None else 1.0
            target = chrome_ramp * bevel
        val = np.clip(np.round(target), 0, 255).astype(np.uint8)
        for c in range(3):
            out[..., c] = np.where(mask, val, 0)
    elif val_p90 < 190.0:
        # Scale by max-channel value (not Rec.601 luma) so saturated reds/blues lift cleanly without clipping to pink.
        gain = min(2.4, 220.0 / max(val_p90, 45.0))
        lifted = np.clip(np.round(rgb * gain), 0, 255).astype(np.uint8)
        out[..., :3] = np.where(mask[..., None], lifted, 0)

    out[..., 3] = np.where(mask, 255, 0).astype(np.uint8)
    out[~mask, :3] = 0
    return out


def _emblem_visible_mask(tri_uv: np.ndarray, tri_meta: list[tuple[str, str]], alpha_ch: np.ndarray) -> np.ndarray:
    """Keep triangles that have at least one texel passing Forza's alpha >= 128 test (or badge_chrome)."""
    th, tw = alpha_ch.shape
    u_s = np.concatenate([tri_uv[:, :, 0], tri_uv[:, :, 0].mean(axis=1, keepdims=True)], axis=1)
    v_s = np.concatenate([tri_uv[:, :, 1], tri_uv[:, :, 1].mean(axis=1, keepdims=True)], axis=1)
    iu = np.clip(np.floor((u_s % 1.0) * tw).astype(np.int32), 0, tw - 1)
    iv = np.clip(np.floor((v_s % 1.0) * th).astype(np.int32), 0, th - 1)
    keep = np.zeros(len(tri_uv), dtype=bool)
    for ti in range(len(tri_uv)):
        if tri_meta[ti][1] == "badge_chrome" or (alpha_ch[iv[ti], iu[ti]] >= EMBLEM_ALPHA_CUT).any():
            keep[ti] = True
            continue
        us, vs = (tri_uv[ti, :, 0] % 1.0) * tw, (tri_uv[ti, :, 1] % 1.0) * th
        x0, x1 = max(0, int(math.floor(us.min()))), min(tw, int(math.ceil(us.max())) + 1)
        y0, y1 = max(0, int(math.floor(vs.min()))), min(th, int(math.ceil(vs.max())) + 1)
        if 0 < x1 - x0 < 512 and 0 < y1 - y0 < 512 and (alpha_ch[y0:y1, x0:x1] >= EMBLEM_ALPHA_CUT).any():
            keep[ti] = True
    return keep


def _collect_adjacent_chrome(
    tri_p: np.ndarray,
    tri_meta: list[tuple[str, str]],
    chrome_by_sec: dict[str, tuple[np.ndarray, np.ndarray]],
) -> tuple[list[np.ndarray], list[np.ndarray], list[np.ndarray], list[tuple[str, str]]]:
    """Pull in small badge-sized rear trunk/bumper chrome lettering adjacent (< 2.2 cm) to an
    emblem subsection (e.g. BMW M6's chrome 'M6' touching the colored '///' emblem)."""
    extra_p, extra_n, extra_uv, extra_meta = [], [], [], []
    for sec_name, (ch_p, ch_n) in chrome_by_sec.items():
        sec_idx = [i for i, (sn, _) in enumerate(tri_meta) if sn == sec_name]
        if not sec_idx:
            continue
        small = ((ch_p.max(axis=1) - ch_p.min(axis=1)) < 0.06).all(axis=1)
        if not small.any():
            continue
        ch_p_s, ch_n_s = ch_p[small], ch_n[small]
        emb_min, emb_max = tri_p[sec_idx].min(axis=1), tri_p[sec_idx].max(axis=1)
        for grp in _cluster_triangles_3d(ch_p_s):
            idx = np.array(grp, dtype=np.int32)
            gp = ch_p_s[idx]
            gmin, gmax = gp.min(axis=(0, 1)), gp.max(axis=(0, 1))
            bspan = sorted((gmax - gmin).tolist())
            if bspan[2] > 0.16 or bspan[1] > 0.06:
                continue
            touch = ((emb_min <= gmax + EMBLEM_CLUSTER_GAP_M) & (emb_max >= gmin - EMBLEM_CLUSTER_GAP_M)).all(axis=1)
            if not touch.any():
                continue
            # Require the chrome letters to share the touching emblem's vertical baseline (drops trunk molding strips).
            e_y0, e_y1 = float(emb_min[touch, 1].min()), float(emb_max[touch, 1].max())
            if gmin[1] >= e_y0 - 0.015 and gmax[1] <= e_y1 + 0.015:
                extra_p.append(gp)
                extra_n.append(ch_n_s[idx])
                extra_uv.append(np.zeros((len(idx), 3, 2), dtype=np.float64))
                extra_meta.extend([(sec_name, "badge_chrome")] * len(idx))
    return extra_p, extra_n, extra_uv, extra_meta


def _emblem_grid_hash(bmin: np.ndarray, bmax: np.ndarray, gap: float) -> dict[tuple[int, int, int], list[int]]:
    grid: dict[tuple[int, int, int], list[int]] = {}
    for i in range(len(bmin)):
        c0, c1 = np.floor(bmin[i] / gap).astype(int), np.floor(bmax[i] / gap).astype(int)
        if np.any(c1 - c0 > 24):
            continue
        for gx in range(int(c0[0]), int(c1[0]) + 1):
            for gy in range(int(c0[1]), int(c1[1]) + 1):
                for gz in range(int(c0[2]), int(c1[2]) + 1):
                    grid.setdefault((gx, gy, gz), []).append(i)
    return grid


def _cells_touch_3d(lst: list[int], nb: list[int], bmin_l: list, bmax_l: list, gap: float) -> bool:
    for a in lst:
        alo0, alo1, alo2 = bmin_l[a]
        ahi0, ahi1, ahi2 = bmax_l[a]
        ahi0 += gap
        ahi1 += gap
        ahi2 += gap
        for b in nb:
            blo0, blo1, blo2 = bmin_l[b]
            bhi0, bhi1, bhi2 = bmax_l[b]
            if (
                alo0 <= bhi0 + gap
                and alo1 <= bhi1 + gap
                and alo2 <= bhi2 + gap
                and blo0 <= ahi0
                and blo1 <= ahi1
                and blo2 <= ahi2
            ):
                return True
    return False


def _cluster_triangles_3d(tri_p: np.ndarray, gap: float = EMBLEM_CLUSTER_GAP_M) -> list[list[int]]:
    """Group triangles whose 3D bounding boxes are within `gap` metres via spatial grid union-find."""
    from dsfforza import _accel

    n_t = len(tri_p)
    if n_t == 0:
        return []
    fast = _accel.emblem_cluster_3d(tri_p, gap)
    if fast is not None:
        groups: dict[int, list[int]] = {}
        for i, r in enumerate(fast.tolist()):
            groups.setdefault(r, []).append(i)
        return list(groups.values())

    bmin, bmax = tri_p.min(axis=1), tri_p.max(axis=1)
    bmin_l, bmax_l = bmin.tolist(), bmax.tolist()
    parent = list(range(n_t))

    def find(a: int) -> int:
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    grid = _emblem_grid_hash(bmin, bmax, gap)
    offsets = [(dx, dy, dz) for dx in (0, 1) for dy in (-1, 0, 1) for dz in (-1, 0, 1) if (dx, dy, dz) > (0, 0, 0)]
    for lst in grid.values():
        first = lst[0]
        for other in lst[1:]:
            union(first, other)
    for (cx, cy, cz), lst in grid.items():
        a0 = lst[0]
        for dx, dy, dz in offsets:
            nb = grid.get((cx + dx, cy + dy, cz + dz))
            if nb is not None and find(a0) != find(nb[0]) and _cells_touch_3d(lst, nb, bmin_l, bmax_l, gap):
                union(a0, nb[0])
    groups = {}
    for i in range(n_t):
        groups.setdefault(find(i), []).append(i)
    return list(groups.values())


def _rasterize_emblem_cluster(
    px_x: np.ndarray,
    px_y: np.ndarray,
    z2: np.ndarray,
    f_uv: np.ndarray,
    f_cn: np.ndarray,
    f_meta: list[tuple[str, str]],
    normal: np.ndarray,
    tex_rgba: np.ndarray,
    img_w: int,
    img_h: int,
) -> tuple[np.ndarray, np.ndarray]:
    """Orthographically rasterize front-facing badge triangles with z-buffer and alpha-weighted RGB."""
    from dsfforza import _accel

    is_chrome = np.fromiter((m[1] == "badge_chrome" for m in f_meta), dtype=np.uint8, count=len(f_meta))
    fast = _accel.emblem_rasterize(
        px_x, px_y, z2, f_uv, f_cn, is_chrome, normal, tex_rgba, img_w, img_h, EMBLEM_ALPHA_CUT
    )
    if fast is not None:
        return fast

    th, tw = tex_rgba.shape[:2]
    out = np.zeros((img_h, img_w, 4), np.uint8)
    ndot = np.ones((img_h, img_w), np.float32)
    zbuf = np.full((img_h, img_w), -1e9, np.float32)
    for ti in range(len(px_x)):
        xs, ys, zs = px_x[ti], px_y[ti], z2[ti]
        bx0, bx1 = max(0, int(math.floor(xs.min()))), min(img_w, int(math.ceil(xs.max())) + 1)
        by0, by1 = max(0, int(math.floor(ys.min()))), min(img_h, int(math.ceil(ys.max())) + 1)
        area2d = (xs[1] - xs[0]) * (ys[2] - ys[0]) - (ys[1] - ys[0]) * (xs[2] - xs[0])
        if bx0 >= bx1 or by0 >= by1 or abs(area2d) < 1e-9:
            continue
        gy, gx = np.mgrid[by0:by1, bx0:bx1] + 0.5
        w0 = ((xs[1] - gx) * (ys[2] - gy) - (ys[1] - gy) * (xs[2] - gx)) / area2d
        w1 = ((xs[2] - gx) * (ys[0] - gy) - (ys[2] - gy) * (xs[0] - gx)) / area2d
        w2 = 1.0 - w0 - w1
        inside = (w0 >= -1e-4) & (w1 >= -1e-4) & (w2 >= -1e-4)
        if not inside.any():
            continue
        z = w0[inside] * zs[0] + w1[inside] * zs[1] + w2[inside] * zs[2]
        tri_ndot = float(np.clip(np.dot(f_cn[ti], normal), 0.0, 1.0))
        if f_meta[ti][1] == "badge_chrome":
            shade = int(round(170 + 55 * tri_ndot))
            sample = np.full((len(z), 4), (shade, shade, shade, 255), np.uint8)
        else:
            u = w0[inside] * f_uv[ti, 0, 0] + w1[inside] * f_uv[ti, 1, 0] + w2[inside] * f_uv[ti, 2, 0]
            v = w0[inside] * f_uv[ti, 0, 1] + w1[inside] * f_uv[ti, 1, 1] + w2[inside] * f_uv[ti, 2, 1]
            fx, fy = (u % 1.0) * tw - 0.5, (v % 1.0) * th - 0.5
            ix0, iy0 = np.floor(fx).astype(np.int32), np.floor(fy).astype(np.int32)
            dx, dy = fx - ix0, fy - iy0
            ix0c, ix1c = np.clip(ix0, 0, tw - 1), np.clip(ix0 + 1, 0, tw - 1)
            iy0c, iy1c = np.clip(iy0, 0, th - 1), np.clip(iy0 + 1, 0, th - 1)
            c00, c10 = tex_rgba[iy0c, ix0c].astype(np.float32), tex_rgba[iy0c, ix1c].astype(np.float32)
            c01, c11 = tex_rgba[iy1c, ix0c].astype(np.float32), tex_rgba[iy1c, ix1c].astype(np.float32)
            b00, b10, b01, b11 = (1 - dx) * (1 - dy), dx * (1 - dy), (1 - dx) * dy, dx * dy
            a_out = b00 * c00[:, 3] + b10 * c10[:, 3] + b01 * c01[:, 3] + b11 * c11[:, 3]
            w00, w10, w01, w11 = b00 * c00[:, 3], b10 * c10[:, 3], b01 * c01[:, 3], b11 * c11[:, 3]
            wsum = np.maximum(w00 + w10 + w01 + w11, 1e-6)
            rgb_out = (
                w00[:, None] * c00[:, :3]
                + w10[:, None] * c10[:, :3]
                + w01[:, None] * c01[:, :3]
                + w11[:, None] * c11[:, :3]
            ) / wsum[:, None]
            sample = np.empty((len(z), 4), np.uint8)
            sample[:, :3] = np.clip(np.round(rgb_out), 0, 255).astype(np.uint8)
            sample[:, 3] = np.clip(np.round(a_out), 0, 255).astype(np.uint8)
        ys_i, xs_i = np.nonzero(inside)
        py_i, px_i = by0 + ys_i, bx0 + xs_i
        better = (sample[:, 3] >= EMBLEM_ALPHA_CUT) & (z >= zbuf[py_i, px_i] - 1e-4)
        if better.any():
            zbuf[py_i[better], px_i[better]] = z[better]
            out[py_i[better], px_i[better]] = sample[better]
            ndot[py_i[better], px_i[better]] = tri_ndot
    return out, ndot


def _build_cluster_candidate(
    cp: np.ndarray,
    cn: np.ndarray,
    cfn: np.ndarray,
    cuv: np.ndarray,
    ca: np.ndarray,
    cmeta: list[tuple[str, str]],
    tex_rgba: np.ndarray,
) -> dict | None:
    if float(ca.sum()) < 1e-6:
        return None
    normal = _pca_surface_normal(cp, cn, ca)
    if normal is None:
        return None
    front = ((cfn * normal[None, :]).sum(axis=1) > 0.05) | ((cn * normal[None, :]).sum(axis=1) > 0.15)
    if not front.any():
        return None
    world_up = np.array([0.0, 0.0, -1.0]) if abs(float(normal[1])) > 0.92 else np.array([0.0, 1.0, 0.0])
    right = np.cross(world_up, normal)
    right /= np.linalg.norm(right)
    up = np.cross(normal, right)
    up /= np.linalg.norm(up)

    centroid = (cp[front].mean(axis=1) * ca[front, None]).sum(axis=0) / float(ca[front].sum())
    x, y, z = float(centroid[0]), float(centroid[1]), float(centroid[2])
    nx, ny, nz = float(normal[0]), float(normal[1]), float(normal[2])
    if nz > 0.35 and z > 0.5:
        zone = "rear_center" if abs(x) < 0.10 else ("rear_left" if x < 0 else "rear_right")
    elif abs(nx) > 0.65:
        zone = "side_fender" if z < 0.0 else "side_rear"
    else:
        return None

    rel = cp[front] - centroid[None, None, :]
    x2, y2, z2 = (
        (rel * right[None, None, :]).sum(axis=2),
        -(rel * up[None, None, :]).sum(axis=2),
        (rel * normal[None, None, :]).sum(axis=2),
    )
    x0, x1, y0, y1 = float(x2.min()), float(x2.max()), float(y2.min()), float(y2.max())
    w_m, h_m = x1 - x0, y1 - y0
    if not (0.015 <= w_m <= 0.65 and 0.005 <= h_m <= 0.25):
        return None

    f_uv, f_cn = cuv[front], cn[front]
    f_meta = [m for m, k in zip(cmeta, front) if k]
    scale = min(294.0 / w_m, 108.0 / h_m)
    img_w, img_h = max(8, int(math.ceil(w_m * scale)) + 2), max(8, int(math.ceil(h_m * scale)) + 2)
    out, ndot = _rasterize_emblem_cluster(
        (x2 - x0) * scale + 1.0, (y2 - y0) * scale + 1.0, z2, f_uv, f_cn, f_meta, normal, tex_rgba, img_w, img_h
    )
    on = out[..., 3] >= EMBLEM_ALPHA_CUT
    if not on.any():
        return None
    ys_on, xs_on = np.nonzero(on)
    cy0, cy1, cx0, cx1 = int(ys_on.min()), int(ys_on.max()) + 1, int(xs_on.min()), int(xs_on.max()) + 1
    cropped, c_ndot = out[cy0:cy1, cx0:cx1], ndot[cy0:cy1, cx0:cx1]
    ow_m, oh_m = (cx1 - cx0) / scale, (cy1 - cy0) / scale
    aspect = ow_m / max(oh_m, 1e-6)
    if not (0.052 <= ow_m <= 0.55 and 0.008 <= oh_m <= 0.14 and 1.4 <= aspect <= 10.5):
        return None

    mask = cropped[..., 3] >= EMBLEM_ALPHA_CUT
    fill, col_cov = float(mask.mean()), float(mask.any(axis=0).mean())
    if fill < 0.12 or col_cov < 0.55:
        return None
    rgb_on = cropped[mask, :3].astype(np.float32)
    lum_std = float(np.std(0.299 * rgb_on[:, 0] + 0.587 * rgb_on[:, 1] + 0.114 * rgb_on[:, 2]))
    if fill > 0.94 and lum_std < 12.0:
        return None

    th, tw = tex_rgba.shape[:2]
    non_ch = [i for i, (_, m) in enumerate(f_meta) if m != "badge_chrome"]
    uv_max = 0.0
    if non_ch:
        uv_flat = f_uv[non_ch].reshape(-1, 2)
        uv_w = float((uv_flat[:, 0].max() - uv_flat[:, 0].min()) * tw) * (ow_m / max(w_m, 1e-6))
        uv_h = float((uv_flat[:, 1].max() - uv_flat[:, 1].min()) * th) * (oh_m / max(h_m, 1e-6))
        uv_max = max(uv_w, uv_h)
    is_3d_modeled = len(f_meta) >= 20 and (uv_max < 16.0 or not non_ch)
    if not is_3d_modeled and uv_max < 24.0 and len(f_meta) < 20:
        return None

    styled = _style_emblem_plate(cropped, c_ndot, is_flat_chrome=is_3d_modeled and lum_std < 10.0)
    return {
        "img": styled,
        "raw": cropped,
        "zone": zone,
        "w_cm": ow_m * 100.0,
        "h_cm": oh_m * 100.0,
        "aspect": aspect,
        "pos": (x, y, z),
        "nrm": (nx, ny, nz),
    }


def _collect_carbin_badge_tris(sections: list) -> tuple[list, list, list, list, dict]:
    from dsfforza.formats import carbin

    tri_p_list, tri_n_list, tri_uv_list, tri_meta = [], [], [], []
    chrome_by_sec: dict[str, tuple[np.ndarray, np.ndarray]] = {}
    for sec in sections:
        sn = sec.name.lower()
        if sn.startswith(EMBLEM_EXCLUDE_SECTIONS):
            continue
        cand_subs = [s for s in sec.subsections if s.material.lower() in EMBLEM_MATERIALS]
        if not cand_subs:
            continue
        best_lod = min(s.lod for s in cand_subs)
        for sub in cand_subs:
            if sub.lod != best_lod:
                continue
            tris = carbin.sub_tri_array(sub)
            if len(tris) == 0:
                continue
            pos, nrm, uv0, _, _ = carbin.pool_arrays(sec.vertices_for(sub))
            xo, xs, yo, ys = sub.uv_transform[:4]
            uv = uv0 * (xs, ys) + (xo, yo)
            tri_p_list.append(pos[tris])
            tri_n_list.append(nrm[tris])
            tri_uv_list.append(uv[tris])
            tri_meta.extend([(sec.name, sub.material.lower())] * len(tris))
        if sn in EMBLEM_CHROME_SECTIONS:
            cp_l, cn_l = [], []
            for sub in sec.subsections:
                if sub.lod == best_lod and sub.material.lower() == "chrome":
                    tris = carbin.sub_tri_array(sub)
                    if len(tris):
                        pos, nrm, _, _, _ = carbin.pool_arrays(sec.vertices_for(sub))
                        cp_l.append(pos[tris])
                        cn_l.append(nrm[tris])
            if cp_l:
                chrome_by_sec[sec.name] = (np.concatenate(cp_l, axis=0), np.concatenate(cn_l, axis=0))
    return tri_p_list, tri_n_list, tri_uv_list, tri_meta, chrome_by_sec


def _extract_emblem_clusters(car_dir: Path, media: str, gamedbs: list[Path] | None = None) -> list[dict]:
    from dsfforza.convert import forza_materials as fm
    from dsfforza.convert.forza2dsf import materials as f2d_mat
    from dsfforza.formats import carbin

    if not car_dir.is_dir():
        return []
    cb = next((p for p in car_dir.iterdir() if p.is_file() and p.name.lower() == f"{media.lower()}.carbin"), None)
    if cb is None:
        return []
    try:
        tex_path = fm.texture_path(car_dir, fm.NODAMAGE)
        w, h, px = read_xds_rgba(tex_path.read_bytes())
        all_sections = carbin.parse(cb.read_bytes())
    except (OSError, ValueError, carbin.CarbinError):
        return []
    tex_rgba = np.frombuffer(bytes(px), np.uint8).reshape(h, w, 4)
    sections = f2d_mat.vanilla_sections(all_sections, name=media, gamedb=gamedbs or None)
    tri_p_list, tri_n_list, tri_uv_list, tri_meta, chrome_by_sec = _collect_carbin_badge_tris(sections)
    if not tri_p_list:
        return []
    tri_p, tri_n, tri_uv = np.concatenate(tri_p_list), np.concatenate(tri_n_list), np.concatenate(tri_uv_list)
    keep_vis = _emblem_visible_mask(tri_uv, tri_meta, tex_rgba[..., 3])
    tri_p, tri_n, tri_uv = tri_p[keep_vis], tri_n[keep_vis], tri_uv[keep_vis]
    tri_meta = [m for m, k in zip(tri_meta, keep_vis) if k]
    if not len(tri_p):
        return []
    extra_p, extra_n, extra_uv, extra_meta = _collect_adjacent_chrome(tri_p, tri_meta, chrome_by_sec)
    if extra_p:
        tri_p = np.concatenate([tri_p, *extra_p])
        tri_n = np.concatenate([tri_n, *extra_n])
        tri_uv = np.concatenate([tri_uv, *extra_uv])
        tri_meta.extend(extra_meta)

    fn = np.cross(tri_p[:, 1] - tri_p[:, 0], tri_p[:, 2] - tri_p[:, 0])
    areas = 0.5 * np.linalg.norm(fn, axis=1)
    keep = areas > 1e-9
    tri_p, tri_n, tri_uv, areas, fn = tri_p[keep], tri_n[keep], tri_uv[keep], areas[keep], fn[keep]
    tri_meta = [m for m, k in zip(tri_meta, keep) if k]
    if not len(tri_p):
        return []
    fn_unit = fn / np.maximum(np.linalg.norm(fn, axis=1, keepdims=True), 1e-9)
    vn_mean = tri_n.mean(axis=1)
    vn_len = np.linalg.norm(vn_mean, axis=1, keepdims=True)
    vn_unit = np.where(vn_len > 1e-6, vn_mean / np.maximum(vn_len, 1e-6), fn_unit)

    out = []
    for idxs in _cluster_triangles_3d(tri_p):
        idx = np.array(idxs, dtype=np.int32)
        cand = _build_cluster_candidate(
            tri_p[idx], vn_unit[idx], fn_unit[idx], tri_uv[idx], areas[idx], [tri_meta[i] for i in idxs], tex_rgba
        )
        if cand is not None:
            out.append(cand)
    return out


def _are_mirror_symmetric(a: dict, b: dict) -> bool:
    ax, ay, az = a["pos"]
    bx, by, bz = b["pos"]
    if ax * bx >= 0 or abs(ax + bx) > 0.08 or abs(ay - by) > 0.06 or abs(az - bz) > 0.08:
        return False
    if abs(a["w_cm"] - b["w_cm"]) / max(a["w_cm"], b["w_cm"]) > 0.18:
        return False
    if abs(a["h_cm"] - b["h_cm"]) / max(a["h_cm"], b["h_cm"]) > 0.18:
        return False
    ga, aa = _emblem_gray_alpha(a["raw"], 32, 16)
    gb, ab = _emblem_gray_alpha(b["raw"], 32, 16)
    sim = max(
        _emblem_ncc(aa, ab),
        _emblem_ncc(aa, ab[:, ::-1]),
        _emblem_ncc(ga * aa, gb * ab),
        _emblem_ncc(ga * aa, (gb * ab)[:, ::-1]),
    )
    return sim >= 0.72


def _combine_emblems_side_by_side(left_img: np.ndarray, right_img: np.ndarray) -> np.ndarray:
    h = min(max(left_img.shape[0], right_img.shape[0], 34), 68)
    im_l, im_r = Image.from_array(left_img).fit(240, h), Image.from_array(right_img).fit(240, h)
    gap = max(4, round(min(im_l.h, im_r.h) * 0.28))
    out_h = max(im_l.h, im_r.h)
    out = Image(im_l.w + gap + im_r.w, out_h)
    out.paste(im_l, 0, (out_h - im_l.h) // 2)
    out.paste(im_r, im_l.w + gap, (out_h - im_r.h) // 2)
    return out.array()


def _pick_emblem_from_kept(kept: list[dict]) -> np.ndarray | None:
    def _rank_rear(c: dict) -> float:
        return -(c["mod_sim"] * 2.0 + min(c["w_cm"], 25.0) / 25.0)

    rl = sorted((c for c in kept if c["zone"] == "rear_left"), key=_rank_rear)
    rr = sorted((c for c in kept if c["zone"] == "rear_right"), key=_rank_rear)
    rc = sorted((c for c in kept if c["zone"] == "rear_center"), key=lambda c: -c["mod_sim"])
    sd = sorted((c for c in kept if c["zone"].startswith("side_")), key=lambda c: -c["mod_sim"])
    best_rc = rc[0] if rc and rc[0]["mod_sim"] >= 0.44 else None

    if rl or rr:
        best_off_mod = max((c["mod_sim"] for c in rl[:1] + rr[:1]), default=0.0)
        if best_rc is not None and best_rc["mod_sim"] >= max(0.48, best_off_mod + 0.15):
            return best_rc["img"]
        if rl and rr:
            a, b = rl[0], rr[0]
            comb = _combine_emblems_side_by_side(a["img"], b["img"])
            if abs(a["pos"][1] - b["pos"][1]) <= 0.20 and comb.shape[1] / max(1, comb.shape[0]) <= 9.0:
                return comb
            return (a if (a["mod_sim"], a["w_cm"]) >= (b["mod_sim"], b["w_cm"]) else b)["img"]
        return (rl[0] if rl else rr[0])["img"]
    if best_rc is not None:
        return best_rc["img"]
    if sd and sd[0]["mod_sim"] >= 0.46:
        return sd[0]["img"]
    return None


def _select_emblem_plate(
    clusters: list[dict],
    make: str,
    model: str,
    *,
    family: str | None = None,
    logo_parts: list[np.ndarray] = (),
    max_w: int = EMBLEM_PLATE_BOX[0],
    max_h: int = EMBLEM_PLATE_BOX[1],
) -> Image | None:
    if not clusters:
        return None
    sym_ids = {
        cid
        for a in clusters
        if a["zone"] == "rear_left"
        for b in clusters
        if b["zone"] == "rear_right" and _are_mirror_symmetric(a, b)
        for cid in (id(a), id(b))
    }
    mk_words = _make_word_candidates(make)
    mod_words = _model_word_candidates(model, mk_words, family)
    kept = []
    for c in clusters:
        if id(c) in sym_ids:
            continue
        l_sim = max((_logo_similarity(c["raw"], lp) for lp in logo_parts), default=0.0)
        if l_sim >= 0.46:
            continue
        mk_sim = max((_word_match_score(c["raw"], w, allow_subcrop=True) for w in mk_words), default=0.0)
        mod_sim = max((_word_match_score(c["raw"], w) for w in mod_words), default=0.0)
        if (mk_sim >= 0.29 and mk_sim >= mod_sim + 0.12) or (l_sim >= 0.34 and mk_sim >= 0.20 and mk_sim > mod_sim):
            continue
        if c["w_cm"] < 6.0 and c["aspect"] < 2.2 and mod_sim < 0.45:
            continue
        kept.append({**c, "mod_sim": mod_sim})
    chosen = _pick_emblem_from_kept(kept) if kept else None
    if chosen is None:
        return None
    plate = Image.from_array(chosen).fit(max_w, max_h)
    plate.kind = "plate"
    return plate


def _forza_car_cache_dir(media: str, game: str | None = None, cache_root: Path | None = None) -> Path | None:
    import os

    root = cache_root
    if root is None:
        env = os.environ.get("DSFFORZA_CACHE_DIR")
        root = Path(env) if env else REPO / "out" / "cache"
    order = ([game.lower()] if game else []) + [g for g in ("fh1", "fm4") if not game or g != game.lower()]
    for gname in order:
        cand = root / gname / media
        if cand.is_dir():
            return cand
    return None


def _default_gamedbs() -> list[Path]:
    return [p for p in (REPO / "out" / "db" / "fh1_gamedb.slt", REPO / "out" / "db" / "fm4_gamedb.slt") if p.is_file()]


def emblem_nameplate(
    car_dir: Path | None,
    media: str,
    make: str,
    model: str,
    *,
    family: str | None = None,
    logo: Image | None = None,
    gamedbs: list[Path] | None = None,
    max_w: int = EMBLEM_PLATE_BOX[0],
    max_h: int = EMBLEM_PLATE_BOX[1],
) -> Image | None:
    """Extract and style a Forza car's exterior model-script emblem as a `vehicles_font`
    nameplate, or return None to fall back to `nameplate()`. Safe when `car_dir`, `.carbin`,
    `nodamage.xds`, `gamedb.slt` or `logo` is missing (returns None without raising)."""
    if car_dir is None or not Path(car_dir).is_dir():
        return None
    clusters = _extract_emblem_clusters(Path(car_dir), media, gamedbs=gamedbs)
    if not clusters:
        return None
    logo_parts = _split_logo_parts(logo) if logo is not None else []
    return _select_emblem_plate(clusters, make, model, family=family, logo_parts=logo_parts, max_w=max_w, max_h=max_h)


def _emblem_plate_task(args: tuple) -> tuple[str, Image | None]:
    car_dir, media, make, model, family, logo_rgba, gamedbs = args
    logo = Image(*logo_rgba) if logo_rgba is not None else None
    return media, emblem_nameplate(car_dir, media, make, model, family=family, logo=logo, gamedbs=gamedbs)


def _collect_emblem_plates(
    cars: list[dict],
    texts: dict[str, dict],
    models: dict,
    norm_models: dict,
    overrides: dict[str, str],
    logos,
    *,
    jobs: int = 1,
    cache_root: Path | None = None,
) -> dict[str, Image]:
    """Extract Forza emblem nameplates for cars without a vanilla stock plate or `--name` override."""
    gamedbs = _default_gamedbs()
    tasks = []
    for car in cars:
        media = car["media"]
        if media in overrides:
            continue
        t = texts[media]
        key = t.get("dsf_make") or dsf_make(t["make"], t["model"])
        if stock_model(models, key, t["model"], norm_models) is not None:
            continue
        car_dir = _forza_car_cache_dir(media, car.get("game"), cache_root=cache_root)
        if car_dir is None:
            continue
        logo = logos(key) or logos(t["make"])
        logo_rgba = (logo.w, logo.h, bytes(logo.px)) if logo is not None else None
        tasks.append((car_dir, media, t["make"], t["model"], t.get("family"), logo_rgba, gamedbs))
    if not tasks:
        return {}
    if jobs > 1 and len(tasks) > 1:
        from dsfforza.build import jobpool

        wanted = min(jobs, len(tasks))
        if len(tasks) <= _THREAD_RENDER_MAX:
            from concurrent.futures import ThreadPoolExecutor

            slots = jobpool.lease("emblem plates", wanted, 250_000_000)
            try:
                with ThreadPoolExecutor(max_workers=max(1, len(slots))) as ex:
                    results = list(ex.map(_emblem_plate_task, tasks))
            finally:
                for slot in slots:
                    slot.release()
        else:
            with jobpool.executor(wanted, "emblem plates", 250_000_000, initializer=_start_render_process) as ex:
                results = list(ex.map(_emblem_plate_task, tasks, chunksize=max(1, min(8, len(tasks) // max(1, jobs)))))
    else:
        results = [_emblem_plate_task(task) for task in tasks]
    return {media: img for media, img in results if img is not None}


# A text badge's height in the glyph cell (logo badges fill BADGE_BOX). TODO(fit, #139): chosen by
# eye; vanilla's lettered badges (DODGE, SHELBY, MCLAREN, GMC, ...) are 10 to 35 high at the cell's width.
TEXT_BADGE_H = 30


def maker_badge(name: str) -> Image:
    """A chrome text badge of the maker's name, for a maker neither FH1 nor FM4
    has a logo for (the tour bus, Kenworth). Without it the car kept the host's
    badge: another maker's logo on the HUD and in the garage maker list."""
    plate = nameplate(name, CELL - 1, TEXT_BADGE_H, 14)
    badge = Image(plate.w, plate.h, plate.px)
    badge.text_badge = True
    return badge


def badge_glyph(logo: Image) -> Image:
    """The HUD / maker-list glyph of a badge (and the garage picture's): a logo fitted to
    BADGE_BOX, a text badge to the cell's width and TEXT_BADGE_H."""
    if getattr(logo, "text_badge", False):
        glyph = logo.fit(CELL - 1, TEXT_BADGE_H)
    else:
        glyph = logo.fit(*BADGE_BOX)
    glyph.kind = "badge"
    return glyph


# --- the garage picture -----------------------------------------------------------------

# Opaque backdrop rectangle of the 142 vanilla garage pictures (x0, y0, x1, y1):
# all four edges (x = 1, x = 469, y = 1, y = 199) have alpha >= 250 across 100% of pictures
# (unlicensed_big_rig has 417 interior pixels < 250; y = 200 and x = 470 are opaque only on
# car overhangs: 43.81% and 40.19% respectively).
PANEL = (1, 1, 470, 200)
# Height, right and bottom in pixels, each intercept + slope * solid aspect.
# Theil-Sen, research/gui-assets.md "Framing". Five grouped folds, 142 cards:
# median absolute height error 12 -> 9 px, mean silhouette IoU 0.7070 -> 0.7349.
CAR_FRAME = ((287.26807429, -32.23130391), (476.30879332, 11.25485681), (263.03310660, -11.92279800))
# Original backdrop search seed when no car pixels are observed.
_BACKDROP_SEED = (100, 14, 498, 244)
# The badge and the plate (research/gui-assets.md, "Picture layout"): every vanilla picture
# shows its car's own vehicles_font badge and plate glyphs at 1:1, each placed in its 99 x 99
# cell as the font places it (the record's x and y offsets). Matched pixel for pixel in the
# 142 vanilla pictures (121 badges and 118 plates at RMS under 30/255; the rest are other art,
# all the Cadillac and Dodge badges among them), the cells' top-left corners are, as medians,
# (20, 51) for the badge (10th to 90th percentile x 18 to 22, y 43 to 53) and (20, 147) for
# the plate (x 18 to 23, y 139 to 151).
BADGE_CELL = (20, 51)
PLATE_CELL = (20, 147)
# Backdrop recovery constants (issue #552; research/gui-assets.md, "Backdrop recovery"):
# - DXT5 compresses pixels in aligned 4 x 4 blocks (`DXT5_BLOCK`), so foreground masks snap
#   to 4 x 4 block boundaries to exclude sub-block colour bleed without heuristic padding.
# - RGB565 stores 5-bit R/B and 6-bit G, so pure greyscale backdrop pixels satisfy R == B and
#   |R - G| <= RGB565_GREY_TOL (exact worst-case quantization gap between 5-bit and 6-bit;
#   confirmed across 100% of 54,419 multi-maker DXT5 anchor pixels).
# - Per-car shadow support is derived from validated `car_render.GARAGE_SHADOW` scaled to the
#   car's fitted height (3*sigma tail < 0.13/255 < 0.5 uint8 rounding, plus 1 px raster AA).
# - BACKDROP_FIT_RECALL: tooling QC gate rejecting the few vanilla cars whose gui.sp picture
#   carries body/roof hardware absent from dngvehicles.sp kind 2 (rollcage, lightbars, etc.).
# - BACKDROP_MIN_OBS = 1 preserves every genuine unmasked backdrop observation; strictly unseen
#   interior pixels (cov == 0) remain transparent (alpha = 0) in recovery.
DXT5_BLOCK = 4
RGB565_GREY_TOL = 8
BACKDROP_FIT_RECALL = 0.99
BACKDROP_MIN_OBS = 1
CACHE = REPO / "out" / "cache" / "gui"
BACKDROP_CACHE = "backdrop-v3.rgba"
BACKDROP_COV_CACHE = "backdrop-v3.cov"
BACKDROP_META_CACHE = "backdrop-v3.meta.json"
BACKDROP_FILLED_CACHE = "backdrop-v3-filled.rgba"
BACKDROP_FILLED_META_CACHE = "backdrop-v3-filled.meta.json"
VEHICLE_STATS_LUA = REPO / "out" / "lua-src" / "LuaScripts.copy" / "vehiclestats" / "vehiclestats.lua"


def vanilla_picture_names() -> list[str]:
    import re

    if not VEHICLE_STATS_LUA.exists():
        return []
    return sorted(set(re.findall(r'Picture1 = "([^"]+)"', VEHICLE_STATS_LUA.read_text(encoding="utf-8"))))


def _vanilla_picture_records(gui: Path) -> list[tuple[str, bytes, np.ndarray]]:
    """[(name, dds_bytes, (H, W, 4) uint8 RGBA)] for every 512 x 256 vanilla Picture1 in `gui`."""
    out = []
    with gui.open("rb") as stream:
        root = chnk.read_chunk(stream, 0, depth=0)
        tables = read_tables(stream, root)
        for name in vanilla_picture_names():
            dds = _find_picture_in_tables(stream, root, tables, name)
            if dds is None:
                continue
            w, h, px = dds_fmt.decode_dds(dds)
            if (w, h) == PICTURE_SIZE:
                out.append((name, dds, np.frombuffer(bytes(px), np.uint8).reshape(h, w, 4)))
    return out


def vanilla_pictures(gui: Path | None = None) -> list[Image]:
    gui = gui or vanilla_file("Install/gui.sp")
    return [Image.from_array(rgba) for _, _, rgba in _vanilla_picture_records(gui)]


def _snap_dxt5_blocks(mask: np.ndarray) -> np.ndarray:
    """Expand a boolean mask to full aligned 4 x 4 DXT5 blocks (any block touched by a True pixel)."""
    h, w = mask.shape
    bh, bw = h // DXT5_BLOCK, w // DXT5_BLOCK
    if bh * DXT5_BLOCK != h or bw * DXT5_BLOCK != w:
        raise ValueError(f"mask shape {(h, w)} is not a multiple of DXT5_BLOCK={DXT5_BLOCK}")
    blk = mask.reshape(bh, DXT5_BLOCK, bw, DXT5_BLOCK).any(axis=(1, 3))
    return np.repeat(np.repeat(blk, DXT5_BLOCK, axis=0), DXT5_BLOCK, axis=1)


def _is_greyscale_rgb565(rgb: np.ndarray) -> np.ndarray:
    """True where RGB obeys the exact DXT5 RGB565 greyscale invariant: R == B and |R - G| <= 8.
    Both the monochrome Bay Bridge backdrop and a black drop shadow composited over it satisfy
    this invariant; any pixel violating it inside PANEL outside glyphs is guaranteed car/glass."""
    r = rgb[..., 0].astype(np.int16)
    gr = rgb[..., 1].astype(np.int16)
    b = rgb[..., 2].astype(np.int16)
    return (r == b) & (np.abs(r - gr) <= RGB565_GREY_TOL)


def _backdrop_shadow_pad(height: int) -> tuple[int, int, int, int]:
    """Directional (left, top, right, bottom) shadow + 1 px AA pad for a car of pixel `height`,
    derived from validated `car_render.GARAGE_SHADOW` (3*sigma tail < 0.13/255 < 0.5 uint8)."""
    from dsfforza.game import car_render as cr

    dx, dy, sigma, _peak, ref_h = cr.GARAGE_SHADOW
    scale = height / ref_h
    r3 = 3.0 * sigma * scale
    left = max(1, math.ceil((-dx * scale) + r3)) + 1
    right = max(1, math.ceil((dx * scale) + r3)) + 1
    top = max(1, math.ceil((-dy * scale) + r3)) + 1
    bottom = max(1, math.ceil((dy * scale) + r3)) + 1
    return (left, top, right, bottom)


def _dilate_rect(mask: np.ndarray, pad: tuple[int, int, int, int]) -> np.ndarray:
    """Asymmetric box dilation: a True pixel at (y, x) marks [y-top..y+bottom, x-left..x+right]."""
    left, top, right, bottom = pad
    h, w = mask.shape
    ys_nz = np.flatnonzero(mask.any(axis=1))
    if not len(ys_nz):
        return np.zeros((h, w), dtype=bool)
    xs_nz = np.flatnonzero(mask.any(axis=0))
    y0 = max(0, int(ys_nz[0]) - top)
    y1 = min(h, int(ys_nz[-1]) + 1 + bottom)
    x0 = max(0, int(xs_nz[0]) - left)
    x1 = min(w, int(xs_nz[-1]) + 1 + right)
    sub = mask[y0:y1, x0:x1]
    sh, sw = sub.shape
    cs_x = np.cumsum(np.pad(sub.astype(np.int32), ((0, 0), (1, 0))), axis=1)
    xs = np.arange(sw)
    horiz = (cs_x[:, np.minimum(sw, xs + left + 1)] - cs_x[:, np.maximum(0, xs - right)]) > 0
    cs_y = np.cumsum(np.pad(horiz.astype(np.int32), ((1, 0), (0, 0))), axis=0)
    ys = np.arange(sh)
    dil = (cs_y[np.minimum(sh, ys + top + 1), :] - cs_y[np.maximum(0, ys - bottom), :]) > 0
    if y0 == 0 and y1 == h and x0 == 0 and x1 == w:
        return dil
    out = np.zeros((h, w), dtype=bool)
    out[y0:y1, x0:x1] = dil
    return out


def _harmonic_init(rgb: np.ndarray, known: np.ndarray) -> np.ndarray:
    h, w = known.shape
    u = rgb.astype(np.float64).copy()
    xs = np.arange(w)
    fallback = u[known].mean(axis=0) if known.any() else np.zeros(3, np.float64)
    for y in range(h):
        k = known[y]
        if k.any() and (~k).any():
            kx = xs[k]
            for c in range(3):
                u[y, ~k, c] = np.interp(xs[~k], kx, u[y, k, c])
        elif not k.any():
            u[y] = fallback
    return u


def _harmonic_fill(rgb: np.ndarray, known: np.ndarray, max_iters: int = 5000, tol: float = 1e-3) -> np.ndarray:
    """Discrete Laplace continuation (nabla^2 u = 0) strictly on ~known pixels with Dirichlet
    boundary on `known` and zero-flux Neumann boundary on panel edges; iterates red-black SOR
    until the maximum per-pixel update falls below `tol` (or `max_iters` is reached).
    Parameter-free compositor fallback strictly for unrecoverable cov == 0 interior pixels."""
    hole = ~known
    if not hole.any():
        return rgb.copy()
    h, w = known.shape
    u = _harmonic_init(rgb, known)
    omega = 1.9
    p = np.ascontiguousarray(np.pad(u, ((1, 1), (1, 1), (0, 0)), mode="edge"), dtype=np.float64)
    if _accel.harmonic_fill(p, known, max_iters, omega, tol):
        return np.clip(np.round(p[1:-1, 1:-1]), 0, 255).astype(np.uint8)
    yy, xx = np.indices((h, w))
    parities = (hole & (((yy + xx) & 1) == 0), hole & (((yy + xx) & 1) == 1))
    stride = w + 2
    pf = p.reshape(-1, 3)
    parity_info = []
    for mask in parities:
        ry, rx = np.nonzero(mask)
        idx = (ry.astype(np.intp) + 1) * stride + (rx.astype(np.intp) + 1)
        parity_info.append(
            (
                idx,
                bool(mask[0].any()),
                bool(mask[-1].any()),
                bool(mask[:, 0].any()),
                bool(mask[:, -1].any()),
            )
        )
    for it in range(1, max_iters + 1):
        max_delta = 0.0
        check = it % 25 == 0
        for idx, top, bot, left, right in parity_info:
            if not idx.size:
                continue
            avg = 0.25 * (pf[idx - stride] + pf[idx + stride] + pf[idx - 1] + pf[idx + 1])
            cur = pf[idx]
            delta = omega * (avg - cur)
            pf[idx] = cur + delta
            if top:
                p[0, 1:-1] = p[1, 1:-1]
            if bot:
                p[-1, 1:-1] = p[-2, 1:-1]
            if left:
                p[1:-1, 0] = p[1:-1, 1]
            if right:
                p[1:-1, -1] = p[1:-1, -2]
            if check:
                max_delta = max(max_delta, float(np.abs(delta).max()))
        if check and max_delta < tol:
            break
    return np.clip(np.round(p[1:-1, 1:-1]), 0, 255).astype(np.uint8)


def _best_maker_block(
    row_b: np.ndarray,
    row_v: np.ndarray,
    row_ord: np.ndarray,
    maker_arr: np.ndarray,
    maker_bits: np.ndarray | None,
    min_makers: int,
    min_pics: int,
) -> int | None:
    diff_pos = np.flatnonzero(row_b[1:] != row_b[:-1]) + 1
    starts = np.concatenate(([0], diff_pos))
    ends = np.concatenate((diff_pos, [len(row_b)]))
    best_b = None
    best_key = (-1, -1, 0)
    for s, e in zip(starts.tolist(), ends.tolist()):
        if e - s < min_makers:
            continue
        sub_v = row_v[s:e]
        cnt = int(sub_v.sum())
        if cnt < min_makers:
            continue
        orig_idx = row_ord[s:e][sub_v]
        if maker_bits is not None:
            n_mk = int(np.bitwise_or.reduce(maker_bits[orig_idx])).bit_count()
        else:
            n_mk = len(set(maker_arr[orig_idx].tolist()))
        if n_mk < min_makers:
            continue
        cand_key = (n_mk, cnt, -int(orig_idx[0]))
        if cand_key > best_key:
            best_key = cand_key
            best_b = int(row_b[s])
    return best_b if (best_b is not None and best_key[1] >= min_pics) else None


def _multi_maker_dxt5_ref(
    dds_list: list[bytes], makers: list[int], *, min_makers: int = 5, min_pics: int = 10
) -> tuple[np.ndarray, np.ndarray]:
    """Tooling bootstrap: backdrop-independent anchor pixels from exact 8-byte DXT5 colour
    blocks (bytes 8..16) shared across at least `min_makers` distinct makers and `min_pics`
    pictures (excluding uniform 0x0000/0xFFFF blocks). Used only to locate observable car
    pixels during 3D silhouette fitting; never written directly to the recovered backdrop.
    Returns (ref_rgb int16 (H, W, 3), ref_known bool (H, W))."""
    w, h = PICTURE_SIZE
    bw, bh = w // 4, h // 4
    n_pics = len(dds_list)
    blocks = np.stack([np.frombuffer(d[dds_fmt.DDS_HEADER_SIZE :], np.uint8).reshape(bh, bw, 16) for d in dds_list])
    col = np.ascontiguousarray(blocks[:, :, :, 8:16])
    blk64 = col.view(np.uint64).reshape(n_pics, bh, bw)
    c01 = col[:, :, :, :4].view("<u2").reshape(n_pics, bh, bw, 2)
    valid = ~((c01[..., 0] == c01[..., 1]) & ((c01[..., 0] == 0x0000) | (c01[..., 0] == 0xFFFF)))
    ref_blocks = np.zeros((bh, bw, 16), np.uint8)
    ref_known = np.zeros((h, w), bool)
    px0, py0, px1, py1 = PANEL
    by0, by1 = py0 // 4, (py1 + 3) // 4
    bx0, bx1 = px0 // 4, (px1 + 3) // 4

    p_valid = valid[:, by0:by1, bx0:bx1]
    p_blk = blk64[:, by0:by1, bx0:bx1]
    cand_y, cand_x = np.nonzero(p_valid.sum(axis=0) >= min_pics)
    if len(cand_y) and n_pics >= min_pics:
        v_mat = np.ascontiguousarray(p_valid[:, cand_y, cand_x].T)
        b_mat = np.ascontiguousarray(p_blk[:, cand_y, cand_x].T)
        order = np.argsort(b_mat, axis=1, kind="stable")
        rows_idx = np.arange(len(cand_y))[:, None]
        sb = b_mat[rows_idx, order]
        sv = v_mat[rows_idx, order]
        step = min_pics - 1
        has_dup = ((sb[:, : n_pics - step] == sb[:, step:]) & (sv[:, : n_pics - step] | sv[:, step:])).any(axis=1)
        uniq_makers = {mk: idx for idx, mk in enumerate(dict.fromkeys(makers))}
        maker_arr = np.array([uniq_makers[mk] for mk in makers], dtype=np.int32)
        maker_bits = (np.uint64(1) << maker_arr.astype(np.uint64)) if len(uniq_makers) <= 64 else None
        for idx in np.flatnonzero(has_dup).tolist():
            best_b = _best_maker_block(sb[idx], sv[idx], order[idx], maker_arr, maker_bits, min_makers, min_pics)
            if best_b is not None:
                by = by0 + int(cand_y[idx])
                bx = bx0 + int(cand_x[idx])
                ref_blocks[by, bx, 0:8] = (255, 255, 0, 0, 0, 0, 0, 0)
                ref_blocks[by, bx, 8:16] = np.frombuffer(best_b.to_bytes(8, sys.byteorder), np.uint8)
                ref_known[max(py0, by * 4) : min(py1, (by + 1) * 4), max(px0, bx * 4) : min(px1, (bx + 1) * 4)] = True
    tpl = bytearray(dds_list[0])
    tpl[dds_fmt.DDS_HEADER_SIZE :] = ref_blocks.tobytes()
    _, _, px = dds_fmt.decode_dds(bytes(tpl))
    ref_rgb = np.frombuffer(bytes(px), np.uint8).reshape(h, w, 4)[..., :3].astype(np.int16)
    return ref_rgb, ref_known


def _match_one_glyph(
    picture: np.ndarray, records: dict, sheet_px: np.ndarray, code: int, cell: tuple[int, int]
) -> tuple[bool, np.ndarray | None]:
    """Match one badge or plate glyph in `picture`; returns (matched, (H, W) alpha>0 mask)."""
    r = records.get(code)
    if r is None:
        return False, None
    gl = sheet_px[r[2] : r[2] + r[4], r[1] : r[1] + r[3]]
    ex, ey = cell[0] + r[5], cell[1] + r[6]
    rx0, ry0 = max(0, ex - 16), max(0, ey - 20)
    rx1, ry1 = min(155, ex + r[3] + 16), min(215, ey + r[4] + 20)
    if rx1 - rx0 < r[3] or ry1 - ry0 < r[4]:
        return False, None
    err, mx, my = match_glyph(picture, gl, (rx0, ry0, rx1, ry1))
    if err >= LAYOUT_MATCH:
        return False, None
    mask = np.zeros(picture.shape[:2], bool)
    mask[my : my + r[4], mx : mx + r[3]] = gl[..., 3] > 0
    return True, mask


def _glyph_cell_fallback(origins: list[tuple[int, int]], cell: tuple[int, int], shape: tuple[int, int]) -> np.ndarray:
    """DXT5-block-aligned union of matched `CELL x CELL` glyph cells clipped to `PANEL`,
    used when a vanilla picture draws alternate badge/plate art not in `vehicles_font`."""
    x0, y0, x1, y1 = PANEL
    oxs = [o[0] for o in origins] or [cell[0]]
    oys = [o[1] for o in origins] or [cell[1]]
    fx0, fy0 = max(x0, min(oxs)), max(y0, min(oys))
    fx1, fy1 = min(x1, max(oxs) + CELL), min(y1, max(oys) + CELL)
    mask = np.zeros(shape, bool)
    mask[fy0:fy1, fx0:fx1] = True
    return _snap_dxt5_blocks(mask)


def _vanilla_glyph_masks(
    pics: list[tuple[str, bytes, np.ndarray]],
    by_pic_glyph: dict[str, tuple[int, int]],
    fonts: Path | None = None,
) -> tuple[np.ndarray, int, int]:
    """Per-picture boolean mask covering badge and plate glyphs (matched 1:1 to vehicles_font,
    dilated by 1 px for integer-match/AA tolerance and snapped to aligned 4 x 4 DXT5 blocks;
    unmatched alternate-art glyphs mask the matched `CELL x CELL` origin union)."""
    sheet, records = glyph_images(fonts)
    spx = sheet.array()
    h, w = PICTURE_SIZE[1], PICTURE_SIZE[0]
    matched: list[list[np.ndarray | None]] = [[None, None] for _ in pics]
    origins: list[list[tuple[int, int]]] = [[], []]
    badges = plates = 0
    for i, (name, _, im) in enumerate(pics):
        codes = by_pic_glyph.get(name)
        if codes is None:
            continue
        for idx, cell in enumerate((BADGE_CELL, PLATE_CELL)):
            ok, raw = _match_one_glyph(im, records, spx, codes[idx], cell)
            if not ok or raw is None:
                continue
            matched[i][idx] = raw
            badges += int(idx == 0)
            plates += int(idx == 1)
            r = records[codes[idx]]
            mb = _mask_box(raw)
            gb = _mask_box(spx[r[2] : r[2] + r[4], r[1] : r[1] + r[3], 3] > 0)
            if mb is not None and gb is not None:
                origins[idx].append((mb[0] - gb[0] - r[5], mb[1] - gb[1] - r[6]))
    fallbacks = (
        _glyph_cell_fallback(origins[0], BADGE_CELL, (h, w)),
        _glyph_cell_fallback(origins[1], PLATE_CELL, (h, w)),
    )
    masks = np.zeros((len(pics), h, w), bool)
    for i, pair in enumerate(matched):
        for idx, raw in enumerate(pair):
            if raw is not None:
                masks[i] |= _snap_dxt5_blocks(_dilate_rect(raw, (1, 1, 1, 1)))
            else:
                masks[i] |= fallbacks[idx]
    return masks, badges, plates


def _place_coverage(cov: np.ndarray, tx1: int, ty1: int, height: int, shape: tuple[int, int]) -> np.ndarray:
    """Place a car_render.coverage mask scaled to `height` with right/bottom edges at (tx1, ty1)."""
    box = _mask_box(cov)
    placed = np.zeros(shape, bool)
    if box is None:
        return placed
    x0, y0, x1, y1 = box
    w = max(1, round((x1 - x0) * height / (y1 - y0)))
    scaled = _rescale(cov[y0:y1, x0:x1], w, height)
    top, left = ty1 - height, tx1 - w
    sy0, sy1 = max(0, -top), min(height, shape[0] - top)
    sx0, sx1 = max(0, -left), min(w, shape[1] - left)
    if sy0 < sy1 and sx0 < sx1:
        placed[top + sy0 : top + sy1, left + sx0 : left + sx1] = scaled[sy0:sy1, sx0:sx1]
    return placed


def _iou_on(placed: np.ndarray, obs_car: np.ndarray, obs_valid: np.ndarray) -> float:
    a, b = placed & obs_valid, obs_car & obs_valid
    return int((a & b).sum()) / max(1, int((a | b).sum()))


def _cov_iou_scorer(cov: np.ndarray, obs_valid: np.ndarray, obs_car_valid: np.ndarray, b_sum: int):
    """Exact IoU scorer for placing `cov` at `(tx1, ty1, height)` without allocating full-frame buffers."""
    box = _mask_box(cov)
    if box is None:
        return lambda _tx1, _ty1, _height: 0.0
    x0, y0, x1, y1 = box
    crop = cov[y0:y1, x0:x1]
    cw, ch_src = x1 - x0, y1 - y0
    h_out, w_out = obs_valid.shape
    scaled_cache: dict[int, tuple[int, np.ndarray]] = {}

    def score(tx1: int, ty1: int, height: int) -> float:
        cached = scaled_cache.get(height)
        if cached is None:
            w = max(1, round(cw * height / ch_src))
            cached = (w, _rescale(crop, w, height))
            scaled_cache[height] = cached
        w, scaled = cached
        top, left = ty1 - height, tx1 - w
        sy0, sy1 = max(0, -top), min(height, h_out - top)
        sx0, sx1 = max(0, -left), min(w, w_out - left)
        if sy0 >= sy1 or sx0 >= sx1:
            return 0.0
        sub = scaled[sy0:sy1, sx0:sx1]
        py0, py1, px0, px1 = top + sy0, top + sy1, left + sx0, left + sx1
        a_sum = int((sub & obs_valid[py0:py1, px0:px1]).sum())
        ab_sum = int((sub & obs_car_valid[py0:py1, px0:px1]).sum())
        return ab_sum / max(1, a_sum + b_sum - ab_sum)

    return score


def _bool_u8(arr: np.ndarray) -> np.ndarray:
    """Zero-copy C-contiguous uint8 view of a bool array when possible."""
    if arr.dtype == np.uint8 and arr.flags.c_contiguous:
        return arr
    if arr.dtype == np.bool_ and arr.flags.c_contiguous:
        return arr.view(np.uint8)
    return np.ascontiguousarray(arr, dtype=np.uint8)


def _refine_box_cands(tx1: int, ty1: int, ch: int, step_xy: int, step_h: int) -> tuple[tuple[int, int, int], ...]:
    return (
        (tx1 - step_xy, ty1, ch),
        (tx1 + step_xy, ty1, ch),
        (tx1, ty1 - step_xy, ch),
        (tx1, ty1 + step_xy, ch),
        (tx1, ty1, max(80, ch - step_h)),
        (tx1, ty1, min(255, ch + step_h)),
    )


def _refine_box_accel(
    cov_u8: np.ndarray,
    v_u8: np.ndarray,
    cv_u8: np.ndarray,
    b_sum: int,
    box: tuple[int, int, int],
    step_xy: int,
    step_h: int,
    max_iters: int,
) -> tuple[int, int, int, float] | None:
    return _accel.refine_box(cov_u8, box, v_u8, cv_u8, b_sum, step_xy, step_h, max_iters)


def _refine_box(
    cov: np.ndarray,
    box: tuple[int, int, int],
    obs_car: np.ndarray,
    obs_valid: np.ndarray,
    step_xy: int,
    step_h: int,
    max_iters: int,
    *,
    obs_car_valid: np.ndarray | None = None,
    b_sum: int | None = None,
    obs_valid_u8: np.ndarray | None = None,
    obs_car_valid_u8: np.ndarray | None = None,
) -> tuple[int, int, int, float]:
    tx1, ty1, ch = box
    if obs_car_valid is None:
        obs_car_valid = obs_car & obs_valid
    if b_sum is None:
        b_sum = int(obs_car_valid.sum())
    if _accel.load() is not None:
        res = _refine_box_accel(
            _bool_u8(cov),
            _bool_u8(obs_valid) if obs_valid_u8 is None else obs_valid_u8,
            _bool_u8(obs_car_valid) if obs_car_valid_u8 is None else obs_car_valid_u8,
            b_sum,
            box,
            step_xy,
            step_h,
            max_iters,
        )
        if res is not None:
            return res
    score = _cov_iou_scorer(cov, obs_valid, obs_car_valid, b_sum)
    best_s = score(tx1, ty1, ch)
    for _ in range(max_iters):
        improved = False
        for nx, ny, nh in _refine_box_cands(tx1, ty1, ch, step_xy, step_h):
            s = score(nx, ny, nh)
            if s > best_s + 1e-5:
                best_s, tx1, ty1, ch, improved = s, nx, ny, nh, True
        if not improved:
            break
    return tx1, ty1, ch, best_s


def _eval_silhouette_grid(
    cov: np.ndarray,
    grid_cands: list[tuple[int, int, int]],
    inv_perm: list[int],
    grid_tx: np.ndarray,
    grid_ty: np.ndarray,
    grid_h: np.ndarray,
    obs_valid: np.ndarray,
    obs_car_valid: np.ndarray,
    obs_valid_u8: np.ndarray,
    obs_car_valid_u8: np.ndarray,
    b_sum: int,
    *,
    use_accel: bool,
) -> tuple[float, tuple[int, int, int]] | None:
    if not grid_cands:
        return None
    if use_accel:
        scores = _accel.cov_iou_grid(_bool_u8(cov), obs_valid_u8, obs_car_valid_u8, b_sum, grid_tx, grid_ty, grid_h)
        if scores is not None:
            s_list = scores.tolist()
            best_s, best_box = -1.0, grid_cands[0]
            for orig_i, box_try in enumerate(grid_cands):
                s = s_list[inv_perm[orig_i]]
                if s > best_s:
                    best_s, best_box = s, box_try
            return best_s, best_box
    score = _cov_iou_scorer(cov, obs_valid, obs_car_valid, b_sum)
    best_s, best_box = -1.0, grid_cands[0]
    for box_try in grid_cands:
        s = score(*box_try)
        if s > best_s:
            best_s, best_box = s, box_try
    return best_s, best_box


def _fit_vanilla_silhouette(scene, obs_car: np.ndarray, obs_valid: np.ndarray) -> tuple[float, np.ndarray]:
    """Fit a vanilla car's 3D silhouette (yaw, pitch, distance, tx1, ty1, height) against
    observable car pixels (`obs_car` on `obs_valid`) without depending on an estimated backdrop."""
    lo, hi = scene.bounds()
    fast = _accel.fit_vanilla_silhouette(scene._pos_f32(), lo, hi, obs_car, obs_valid, _BACKDROP_SEED)
    if fast is not None:
        return fast
    from dsfforza.game import car_render as cr

    shape = obs_car.shape
    obs_car_valid = obs_car & obs_valid
    b_sum = int(obs_car_valid.sum())
    obs_valid_u8 = _bool_u8(obs_valid)
    obs_car_valid_u8 = _bool_u8(obs_car_valid)
    ys = np.flatnonzero(obs_car.sum(axis=1) >= 5)
    xs = np.flatnonzero(obs_car.sum(axis=0) >= 5)
    ty0_i, ty1_i = (int(ys[0]), int(ys[-1]) + 1) if len(ys) else (_BACKDROP_SEED[1], _BACKDROP_SEED[3])
    tx1_i = int(xs[-1]) + 1 if len(xs) else _BACKDROP_SEED[2]
    h_i = max(100, ty1_i - ty0_i)

    grid_cands = [
        (tx_try, ty1_i, h_try)
        for tx_try in (tx1_i - 4, tx1_i, tx1_i + 4)
        for h_try in (h_i - 16, h_i, h_i + 16)
        if 80 <= h_try <= 255
    ]
    by_h = sorted(range(len(grid_cands)), key=lambda i: grid_cands[i][2])
    inv_perm = [0] * len(grid_cands)
    for pos_i, orig_i in enumerate(by_h):
        inv_perm[orig_i] = pos_i
    grid_tx = np.array([grid_cands[i][0] for i in by_h], dtype=np.int32)
    grid_ty = np.array([grid_cands[i][1] for i in by_h], dtype=np.int32)
    grid_h = np.array([grid_cands[i][2] for i in by_h], dtype=np.int32)
    use_accel_iou = _accel.load() is not None and bool(grid_cands)

    best_s, best_cam, best_box = -1.0, cr.VANILLA_CAMERA, (tx1_i, ty1_i, h_i)
    for yaw in (28.0, 33.0, 37.0, 41.0):
        for pitch in (6.0, 11.0, 15.0, 20.0):
            for dist in (1.0, 1.3, 1.7):
                cam = cr.Camera(yaw, pitch, dist)
                cov = cr.coverage(scene, cam, 140, 94)
                hit = _eval_silhouette_grid(
                    cov,
                    grid_cands,
                    inv_perm,
                    grid_tx,
                    grid_ty,
                    grid_h,
                    obs_valid,
                    obs_car_valid,
                    obs_valid_u8,
                    obs_car_valid_u8,
                    b_sum,
                    use_accel=use_accel_iou,
                )
                if hit is not None and hit[0] > best_s:
                    best_s, best_cam, best_box = hit[0], cam, hit[1]

    cy, cp, cd = best_cam.yaw, best_cam.pitch, best_cam.distance
    cur_cov = cr.coverage(scene, best_cam, 260, 174)
    tx1, ty1, ch, best_s = _refine_box(
        cur_cov,
        best_box,
        obs_car,
        obs_valid,
        4,
        4,
        8,
        obs_car_valid=obs_car_valid,
        b_sum=b_sum,
        obs_valid_u8=obs_valid_u8,
        obs_car_valid_u8=obs_car_valid_u8,
    )
    for dyaw, dpitch, ddist, sxy, sh in ((2.0, 2.0, 0.14, 2, 2), (1.0, 1.0, 0.07, 1, 1)):
        for _ in range(4):
            improved = False
            candidates = (
                [(cy + d, cp, cd) for d in (-dyaw, dyaw) if 18.0 <= cy + d <= 52.0]
                + [(cy, cp + d, cd) for d in (-dpitch, dpitch) if 2.0 <= cp + d <= 28.0]
                + [(cy, cp, cd * m) for m in (1.0 - ddist, 1.0 + ddist) if 0.75 <= cd * m <= 3.0]
            )
            for nyaw, npitch, ndist in candidates:
                cov = cr.coverage(scene, cr.Camera(nyaw, npitch, ndist), 260, 174)
                nx, ny, nh, s = _refine_box(
                    cov,
                    (tx1, ty1, ch),
                    obs_car,
                    obs_valid,
                    sxy,
                    sh,
                    6,
                    obs_car_valid=obs_car_valid,
                    b_sum=b_sum,
                    obs_valid_u8=obs_valid_u8,
                    obs_car_valid_u8=obs_car_valid_u8,
                )
                if s > best_s + 1e-5:
                    best_s, cy, cp, cd, tx1, ty1, ch, improved = s, nyaw, npitch, ndist, nx, ny, nh, True
            if not improved:
                break
    placed = _place_coverage(cr.coverage(scene, cr.Camera(cy, cp, cd), 360, 240), tx1, ty1, ch, shape)
    return _iou_on(placed, obs_car, obs_valid), placed


_BACKDROP_WORKER: dict = {}
_PANEL_OUTSIDE_CACHE: dict[tuple[int, int, tuple[int, int, int, int]], tuple[np.ndarray, np.ndarray]] = {}


def _panel_outside(h: int, w: int) -> tuple[np.ndarray, np.ndarray]:
    """Cached `(outside, inside)` boolean masks for `(h, w)` against `PANEL`."""
    key = (h, w, PANEL)
    hit = _PANEL_OUTSIDE_CACHE.get(key)
    if hit is not None:
        return hit
    yy, xx = np.mgrid[0:h, 0:w]
    outside = (xx < PANEL[0]) | (yy < PANEL[1]) | (xx >= PANEL[2]) | (yy >= PANEL[3])
    inside = ~outside
    hit = (outside, inside)
    _PANEL_OUTSIDE_CACHE[key] = hit
    return hit


def _init_backdrop_worker(vanilla_sp: Path, ref_rgb: np.ndarray, ref_known: np.ndarray) -> None:
    from dsfforza.build import gentle

    gentle.set_idle()
    one_blas_thread()
    _BACKDROP_WORKER.update(sp=vanilla_sp, ref_rgb=ref_rgb, ref_known=ref_known)


def _compute_backdrop_obs(
    im: np.ndarray, glyph_m: np.ndarray, ref_rgb: np.ndarray, ref_known: np.ndarray
) -> tuple[np.ndarray, np.ndarray]:
    """Compute `(obs_car, obs_valid)` boolean masks for one vanilla picture."""
    from dsfforza.game import car_render as cr

    h, w = im.shape[:2]
    outside, inside = _panel_outside(h, w)
    # Observable solid car pixels inside PANEL outside glyphs:
    # 1) violates the exact RGB565 greyscale invariant (cannot be backdrop or black drop shadow),
    # 2) on ref_known: falls outside the range a black GARAGE_SHADOW (peak 92/255) over ref_rgb
    #    can produce within one 5-bit RGB565 quantization step (RGB565_GREY_TOL = 8).
    non_grey = inside & ~glyph_m & ~_is_greyscale_rgb565(im[..., :3])
    rgb_i = im[..., :3].astype(np.int16)
    peak = cr.GARAGE_SHADOW[3] / 255.0
    lo = np.floor(ref_rgb * (1.0 - peak)) - RGB565_GREY_TOL
    hi = ref_rgb + RGB565_GREY_TOL
    car_on_ref = inside & ref_known & ~glyph_m & ((rgb_i < lo) | (rgb_i > hi)).any(axis=2)
    obs_valid = outside | ((ref_known | non_grey) & ~glyph_m)
    obs_car = (outside & (im[..., 3] >= 250)) | non_grey | car_on_ref
    return obs_car, obs_valid


def _fit_backdrop_car_obs(
    vanilla_sp: Path, sids: list[int], obs_car: np.ndarray, obs_valid: np.ndarray
) -> tuple[np.ndarray, float]:
    """Fit one vanilla car's 3D silhouette from precomputed `(obs_car, obs_valid)` masks."""
    from dsfforza.game import car_render as cr

    h, w = obs_car.shape
    best_iou, best_placed = -1.0, np.zeros((h, w), bool)
    for sid in sids[:3]:
        try:
            scene = cr.load_silhouette(vanilla_sp, sid)
        except KeyError:
            continue
        iou, placed = _fit_vanilla_silhouette(scene, obs_car, obs_valid)
        if iou > best_iou:
            best_iou, best_placed = iou, placed
    box = _mask_box(best_placed)
    ch = (box[3] - box[1]) if box is not None else int(cr.GARAGE_SHADOW[4])
    dilated = _snap_dxt5_blocks(_dilate_rect(best_placed, _backdrop_shadow_pad(ch)))
    recall = float((obs_car & dilated).sum() / max(1, int(obs_car.sum())))
    return dilated, recall


def _fit_backdrop_car(task: tuple[list[int], np.ndarray, np.ndarray]) -> tuple[np.ndarray, float]:
    """Worker: fit one vanilla car's 3D silhouette and return (dxt5_shadow_mask, recall)."""
    sids, im, glyph_m = task
    vanilla_sp: Path = _BACKDROP_WORKER["sp"]
    ref_rgb: np.ndarray = _BACKDROP_WORKER["ref_rgb"]
    ref_known: np.ndarray = _BACKDROP_WORKER["ref_known"]
    obs_car, obs_valid = _compute_backdrop_obs(im, glyph_m, ref_rgb, ref_known)
    return _fit_backdrop_car_obs(vanilla_sp, sids, obs_car, obs_valid)


def _file_stamp(path: Path) -> dict | None:
    if not path.exists():
        return None
    st = path.stat()
    return {"path": str(path.resolve()), "size": st.st_size, "mtime_ns": st.st_mtime_ns}


def _backdrop_cache_meta(gui: Path, vanilla_sp: Path, fonts: Path) -> dict:
    from dsfforza.game import car_render as cr

    return {
        "gui": _file_stamp(gui),
        "vanilla_sp": _file_stamp(vanilla_sp),
        "vehicle_stats_lua": _file_stamp(VEHICLE_STATS_LUA),
        "fonts": _file_stamp(fonts),
        "panel": list(PANEL),
        "garage_shadow": list(cr.GARAGE_SHADOW),
        "dxt5_block": DXT5_BLOCK,
        "rgb565_grey_tol": RGB565_GREY_TOL,
        "fit_recall": BACKDROP_FIT_RECALL,
        "min_obs": BACKDROP_MIN_OBS,
    }


def _apply_compositor_fill(img: Image, coverage: np.ndarray, panel: tuple[int, int, int, int] = PANEL) -> Image:
    """Fill strictly unseen (`coverage == 0`) panel pixels for garage-card compositing via
    parameter-free harmonic continuation (`_harmonic_fill`) so narrow/low cars and glass do
    not punch transparent holes where no vanilla picture exposes the backdrop."""
    x0, y0, x1, y1 = panel
    arr = img.array().copy()
    known = (coverage[y0:y1, x0:x1] >= BACKDROP_MIN_OBS) & (arr[y0:y1, x0:x1, 3] > 0)
    if (~known).any():
        arr[y0:y1, x0:x1, :3] = _harmonic_fill(arr[y0:y1, x0:x1, :3], known)
        arr[y0:y1, x0:x1, 3] = 255
    return Image.from_array(arr)


def recover_backdrop_from_masks(
    pictures: np.ndarray,
    masks: np.ndarray,
    panel: tuple[int, int, int, int] = PANEL,
    *,
    min_obs: int = BACKDROP_MIN_OBS,
    fill_unknown: bool = False,
) -> tuple[Image, np.ndarray]:
    """Recover the shared backdrop photo from `(N, H, W, 4)` uint8 pictures and `(N, H, W)`
    boolean exclusion masks (True = covered by car/shadow/glyph).

    Inside `panel`, every pixel with at least `min_obs` unmasked opaque observations gets the
    exact pixelwise median of its unmasked RGB observations and `alpha = 255`. Pixels with
    fewer than `min_obs` unmasked observations keep their true count in the returned `(H, W)`
    uint8 coverage array and stay explicitly unknown (`RGB = (0, 0, 0), alpha = 0`) unless
    `fill_unknown=True`, in which case `_harmonic_fill` continues those unknown pixels."""
    _, h, w, _ = pictures.shape
    x0, y0, x1, y1 = panel
    med_cov = _accel.backdrop_median(pictures, masks, panel, min_obs)
    if med_cov is not None:
        med, cov_panel = med_cov
        ok = cov_panel >= min_obs
    else:
        unmasked = (~masks[:, y0:y1, x0:x1]) & (pictures[:, y0:y1, x0:x1, 3] >= 250)
        cov_panel = np.minimum(255, unmasked.sum(axis=0)).astype(np.uint8)
        ok = cov_panel >= min_obs
        med = np.zeros((y1 - y0, x1 - x0, 3), np.uint8)
        if ok.any():
            rgb = pictures[:, y0:y1, x0:x1, :3].astype(np.float32)
            rgb[~unmasked] = np.nan
            med[ok] = np.round(np.nanmedian(rgb[:, ok], axis=0)).astype(np.uint8)
    out = np.zeros((h, w, 4), np.uint8)
    if fill_unknown:
        out[y0:y1, x0:x1, :3] = _harmonic_fill(med, ok)
        out[y0:y1, x0:x1, 3] = 255
    else:
        out[y0:y1, x0:x1, :3] = med
        out[y0:y1, x0:x1, 3] = np.where(ok, 255, 0).astype(np.uint8)
    coverage = np.zeros((h, w), np.uint8)
    coverage[y0:y1, x0:x1] = cov_panel
    return Image.from_array(out), coverage


def _load_backdrop_cache(cdir: Path, expected_meta: dict) -> tuple[Image, np.ndarray] | None:
    import hashlib
    import json

    cached_rgba = cdir / BACKDROP_CACHE
    cached_cov = cdir / BACKDROP_COV_CACHE
    cached_meta = cdir / BACKDROP_META_CACHE
    if not (cached_rgba.exists() and cached_cov.exists() and cached_meta.exists()):
        return None
    try:
        meta = json.loads(cached_meta.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(meta, dict):
        return None
    payload_keys = ("rgba_sha256", "cov_sha256")
    if {k: v for k, v in meta.items() if k not in payload_keys} != expected_meta:
        return None
    w, h = PICTURE_SIZE
    rgba_data, cov_data = cached_rgba.read_bytes(), cached_cov.read_bytes()
    if len(rgba_data) != w * h * 4 or len(cov_data) != w * h:
        return None
    if hashlib.sha256(rgba_data).hexdigest() != meta.get("rgba_sha256") or hashlib.sha256(
        cov_data
    ).hexdigest() != meta.get("cov_sha256"):
        return None
    return Image(w, h, rgba_data), np.frombuffer(cov_data, np.uint8).reshape(h, w).copy()


def _save_backdrop_cache(cdir: Path, img: Image, coverage: np.ndarray, meta: dict) -> None:
    import hashlib
    import json

    from dsfforza.build._fs import write_atomic

    rgba_bytes, cov_bytes = bytes(img.px), coverage.tobytes()
    full_meta = {
        **meta,
        "rgba_sha256": hashlib.sha256(rgba_bytes).hexdigest(),
        "cov_sha256": hashlib.sha256(cov_bytes).hexdigest(),
    }
    cdir.mkdir(parents=True, exist_ok=True)
    write_atomic(cdir / BACKDROP_CACHE, rgba_bytes, keep_if_locked=True)
    write_atomic(cdir / BACKDROP_COV_CACHE, cov_bytes, keep_if_locked=True)
    write_atomic(cdir / BACKDROP_META_CACHE, json.dumps(full_meta, indent=1).encode("utf-8"), keep_if_locked=True)


def _load_filled_backdrop_cache(cdir: Path, img: Image, coverage: np.ndarray) -> Image | None:
    import hashlib
    import json

    cached_filled = cdir / BACKDROP_FILLED_CACHE
    cached_meta = cdir / BACKDROP_FILLED_META_CACHE
    if not (cached_filled.exists() and cached_meta.exists()):
        return None
    try:
        meta = json.loads(cached_meta.read_text(encoding="utf-8"))
        filled_data = cached_filled.read_bytes()
    except (OSError, ValueError):
        return None
    w, h = PICTURE_SIZE
    if not isinstance(meta, dict) or len(filled_data) != w * h * 4:
        return None
    if (
        meta.get("rgba_sha256") != hashlib.sha256(bytes(img.px)).hexdigest()
        or meta.get("cov_sha256") != hashlib.sha256(coverage.tobytes()).hexdigest()
        or meta.get("filled_sha256") != hashlib.sha256(filled_data).hexdigest()
    ):
        return None
    return Image(w, h, filled_data)


def _save_filled_backdrop_cache(cdir: Path, img: Image, coverage: np.ndarray, filled: Image) -> None:
    import hashlib
    import json

    from dsfforza.build._fs import write_atomic

    filled_bytes = bytes(filled.px)
    meta = {
        "rgba_sha256": hashlib.sha256(bytes(img.px)).hexdigest(),
        "cov_sha256": hashlib.sha256(coverage.tobytes()).hexdigest(),
        "filled_sha256": hashlib.sha256(filled_bytes).hexdigest(),
    }
    try:
        cdir.mkdir(parents=True, exist_ok=True)
        write_atomic(cdir / BACKDROP_FILLED_CACHE, filled_bytes, keep_if_locked=True)
        write_atomic(cdir / BACKDROP_FILLED_META_CACHE, json.dumps(meta, indent=1).encode("utf-8"), keep_if_locked=True)
    except OSError:
        pass


def _filled_backdrop(cdir: Path, img: Image, coverage: np.ndarray, *, rebuild: bool = False) -> Image:
    if not rebuild:
        cached = _load_filled_backdrop_cache(cdir, img, coverage)
        if cached is not None:
            return cached
    filled = _apply_compositor_fill(img, coverage, PANEL)
    _save_filled_backdrop_cache(cdir, img, coverage, filled)
    return filled


def _prepare_vanilla_backdrop_inputs(
    gui: Path | None = None,
    *,
    vanilla_sp: Path | None = None,
    fonts: Path | None = None,
):
    """Resolve vanilla files and compute the shared DXT5 anchor reference and glyph masks."""
    gui_path = gui or vanilla_file("Install/gui.sp")
    if not gui_path.exists():
        raise FileNotFoundError(gui_path)
    if not VEHICLE_STATS_LUA.exists():
        raise FileNotFoundError(
            f"{VEHICLE_STATS_LUA} missing; run `uv run dsff game_data prepare` before backdrop recovery"
        )
    sp_path = vanilla_sp or game_paths.vanilla(None)
    fonts_path = fonts or vanilla_file("media/Fonts.fchunk")
    pics = _vanilla_picture_records(gui_path)
    if not pics:
        w, h = PICTURE_SIZE
        raise RuntimeError(f"no {w}x{h} vanilla pictures found in {gui_path}")
    if not sp_path.exists():
        raise FileNotFoundError(sp_path)

    by_pic_sids: dict[str, list[int]] = {}
    by_pic_glyph: dict[str, tuple[int, int]] = {}
    for sid, fields in sorted(vanilla_stats().items()):
        name = str(fields.get("Picture1", "")).strip('"')
        if not name:
            continue
        by_pic_sids.setdefault(name, []).append(sid)
        if fields.get("Manufacturer", "").isdigit() and fields.get("Model", "").isdigit():
            by_pic_glyph.setdefault(name, (int(fields["Manufacturer"]), int(fields["Model"])))

    makers = [by_pic_glyph.get(name, (-1, -1))[0] for name, _, _ in pics]
    ref_rgb, ref_known = _multi_maker_dxt5_ref([dds for _, dds, _ in pics], makers)
    glyph_masks, _, _ = _vanilla_glyph_masks(pics, by_pic_glyph, fonts=fonts_path)
    return gui_path, sp_path, fonts_path, pics, by_pic_sids, ref_rgb, ref_known, glyph_masks


def vanilla_backdrop_car_keys(gui: Path | None = None) -> list[str]:
    """Ordered list of vanilla picture keys in `gui.sp` for partitioning backdrop mask fitting."""
    gui_path = gui or vanilla_file("Install/gui.sp")
    if not gui_path.exists():
        raise FileNotFoundError(gui_path)
    return [name for name, _, _ in _vanilla_picture_records(gui_path)]


def vanilla_backdrop_masks_subset(
    gui: Path | None = None,
    *,
    car_keys: list[str] | tuple[str, ...] | set[str] | None = None,
    vanilla_sp: Path | None = None,
    fonts: Path | None = None,
) -> dict[str, tuple[np.ndarray, float]]:
    """Compute combined `(exclusion_mask_bool_256x512, recall)` for a subset of vanilla garage
    pictures (`car_keys`; default all). Designed for worker fan-out (e.g. Web Workers) paired
    with `vanilla_backdrop_finalize` for bit-exact parity with `vanilla_backdrop_with_coverage`."""
    _gui_path, sp_path, _fonts_path, pics, by_pic_sids, ref_rgb, ref_known, glyph_masks = (
        _prepare_vanilla_backdrop_inputs(gui, vanilla_sp=vanilla_sp, fonts=fonts)
    )
    wanted = set(car_keys) if car_keys is not None else None
    _init_backdrop_worker(sp_path, ref_rgb, ref_known)
    out: dict[str, tuple[np.ndarray, float]] = {}
    for i, (name, _, im) in enumerate(pics):
        if wanted is not None and name not in wanted:
            continue
        car_m, recall = _fit_backdrop_car((by_pic_sids.get(name, []), im, glyph_masks[i]))
        out[name] = (car_m | glyph_masks[i], recall)
    return out


def vanilla_backdrop_finalize(
    masks: dict[str, tuple[np.ndarray, float]],
    gui: Path | None = None,
    *,
    vanilla_sp: Path | None = None,
    fonts: Path | None = None,
    cache_dir: Path | None = None,
    fill_unknown: bool = False,
    save_cache: bool = True,
) -> tuple[Image, np.ndarray]:
    """Recover the shared vanilla backdrop and coverage from combined per-car `(mask, recall)`
    results produced by `vanilla_backdrop_masks_subset`, optionally persisting the backdrop cache."""
    gui_path = gui or vanilla_file("Install/gui.sp")
    if not gui_path.exists():
        raise FileNotFoundError(gui_path)
    sp_path = vanilla_sp or game_paths.vanilla(None)
    fonts_path = fonts or vanilla_file("media/Fonts.fchunk")
    pics = _vanilla_picture_records(gui_path)
    if not pics:
        w, h = PICTURE_SIZE
        raise RuntimeError(f"no {w}x{h} vanilla pictures found in {gui_path}")
    missing = [name for name, _, _ in pics if name not in masks]
    if missing:
        raise ValueError(f"vanilla_backdrop_finalize: missing {len(missing)} car mask(s), e.g. {missing[:3]}")
    arr = np.stack([im for _, _, im in pics])
    keep = np.array([masks[name][1] >= BACKDROP_FIT_RECALL for name, _, _ in pics], bool)
    if not keep.any():
        raise RuntimeError(f"no vanilla picture reached backdrop fit recall >= {BACKDROP_FIT_RECALL}")
    mask_arr = np.stack([np.asarray(masks[name][0], dtype=bool) for name, _, _ in pics])
    img, coverage = recover_backdrop_from_masks(arr[keep], mask_arr[keep], PANEL, fill_unknown=False)
    cdir = cache_dir if cache_dir is not None else CACHE
    if save_cache:
        expected_meta = _backdrop_cache_meta(gui_path, sp_path, fonts_path)
        _save_backdrop_cache(cdir, img, coverage, expected_meta)
    return (_filled_backdrop(cdir, img, coverage, rebuild=True) if fill_unknown else img), coverage


def vanilla_backdrop_with_coverage(
    gui: Path | None = None,
    *,
    rebuild: bool = False,
    jobs: int | None = None,
    cache_dir: Path | None = None,
    fill_unknown: bool = False,
) -> tuple[Image, np.ndarray]:
    """The shared photo strip of the 142 vanilla garage pictures and its per-pixel unmasked
    observation count (`(256, 512)` uint8, `0` where every car covers the panel).

    Masks each picture's car (3D silhouette from `dngvehicles.sp` fitted to backdrop-independent
    overhang + RGB565 non-greyscale + shadow-aware multi-maker DXT5 anchor pixels, dilated by
    `car_render.GARAGE_SHADOW` and snapped to 4 x 4 DXT5 blocks) and its `vehicles_font`
    badge/plate glyphs (snapped to 4 x 4 DXT5 blocks, with matched `CELL x CELL` cell-origin
    union fallback for alternate art), and takes the pixelwise median of every pixel with at
    least `BACKDROP_MIN_OBS` unmasked observations across cleanly fitted pictures
    (`recall >= BACKDROP_FIT_RECALL`). Unseen pixels (`coverage == 0`) remain transparent
    (`alpha = 0`) in the cached recovery (`out/cache/gui/backdrop-v3.rgba`, `backdrop-v3.cov`,
    `backdrop-v3.meta.json`); pass `fill_unknown=True` for the compositor's parameter-free
    `_harmonic_fill` continuation on those unrecoverable interior pixels."""
    import os

    from dsfforza.build import jobpool

    gui = gui or vanilla_file("Install/gui.sp")
    if not gui.exists():
        raise FileNotFoundError(gui)
    if not VEHICLE_STATS_LUA.exists():
        raise FileNotFoundError(
            f"{VEHICLE_STATS_LUA} missing; run `uv run dsff game_data prepare` before backdrop recovery"
        )
    vanilla_sp = game_paths.vanilla(None)
    fonts = vanilla_file("media/Fonts.fchunk")
    cdir = cache_dir if cache_dir is not None else CACHE
    expected_meta = _backdrop_cache_meta(gui, vanilla_sp, fonts)
    if not rebuild:
        cached = _load_backdrop_cache(cdir, expected_meta)
        if cached is not None:
            img, cov = cached
            return (_filled_backdrop(cdir, img, cov) if fill_unknown else img), cov

    gui, vanilla_sp, fonts, pics, by_pic_sids, ref_rgb, ref_known, glyph_masks = _prepare_vanilla_backdrop_inputs(
        gui, vanilla_sp=vanilla_sp, fonts=fonts
    )

    tasks = [(by_pic_sids.get(name, []), im, glyph_masks[i]) for i, (name, _, im) in enumerate(pics)]
    n_jobs = min(8, os.cpu_count() or 1) if jobs is None else max(1, jobs)
    if n_jobs > 1 and len(tasks) > 1:
        with jobpool.executor(
            n_jobs,
            "gui_assets",
            300_000_000,
            initializer=_init_backdrop_worker,
            initargs=(vanilla_sp, ref_rgb, ref_known),
        ) as ex:
            fitted = list(ex.map(_fit_backdrop_car, tasks))
    else:
        with jobpool.acquire("gui_assets", 300_000_000):
            _init_backdrop_worker(vanilla_sp, ref_rgb, ref_known)
            fitted = [_fit_backdrop_car(t) for t in tasks]

    arr = np.stack([im for _, _, im in pics])
    keep = np.array([rec >= BACKDROP_FIT_RECALL for _, rec in fitted], bool)
    if not keep.any():
        raise RuntimeError(f"no vanilla picture reached backdrop fit recall >= {BACKDROP_FIT_RECALL}")
    masks = np.stack([car_m | glyph_masks[i] for i, (car_m, _) in enumerate(fitted)])
    img, coverage = recover_backdrop_from_masks(arr[keep], masks[keep], PANEL, fill_unknown=False)
    _save_backdrop_cache(cdir, img, coverage, expected_meta)
    return (_filled_backdrop(cdir, img, coverage, rebuild=True) if fill_unknown else img), coverage


def vanilla_backdrop(gui: Path | None = None, *, rebuild: bool = False, jobs: int | None = None) -> Image:
    """The shared photo strip of the 142 vanilla garage pictures for card compositing (fills
    strictly unseen `coverage == 0` interior pixels; see `vanilla_backdrop_with_coverage`)."""
    return vanilla_backdrop_with_coverage(gui, rebuild=rebuild, jobs=jobs, fill_unknown=True)[0]


def forza_car_image(ui: ForzaUI, car_id: int) -> Image | None:
    """The car from FH1's thumbnail (left two thirds; the right third is a
    top view), cropped and mirrored to face right like DSF's pictures."""
    found = ui.thumbnail(car_id)
    if found is None:
        return None
    img = Image(*found)
    box = img.bbox(12, (0, 0, img.w * 2 // 3, img.h))
    return img.crop(*box).flip_h() if box else None


_LOGO_IMAGE_CACHE: dict[tuple, Image | None] = {}
_LOGO_IMAGE_CACHE_MAX = 256


def _forza_ui_cache_key(iso: Path | None, fallback: Path | None, packs: list) -> tuple | None:
    from dsfforza.build import fm4_dlc

    k_iso = _file_stat_key(iso) if iso is not None else None
    k_fb = _file_stat_key(fallback) if fallback is not None else None
    if (iso is not None and k_iso is None) or (fallback is not None and k_fb is None):
        return None
    k_packs = fm4_dlc._pack_ui_key(packs) if packs else ()
    if k_packs is None:
        return None
    return (k_iso, k_fb, k_packs)


def cached_logo_image(isos: list[Path] | None, make: str) -> tuple[bool, Image | None]:
    """Lookup a previously decoded maker logo without opening ForzaUI; returns `(hit, image_or_none)`."""
    from dsfforza.build import fm4_dlc
    from dsfforza.build.forza_roster import game_discs

    discs = game_discs(isos)
    ukey = _forza_ui_cache_key(discs.get("FH1"), discs.get("FM4"), fm4_dlc.packages())
    if ukey is None:
        return False, None
    key = (ukey, make.lower())
    if key in _LOGO_IMAGE_CACHE:
        return True, _LOGO_IMAGE_CACHE[key]
    return False, None


def trim_logo(img: Image) -> Image | None:
    """Discard transparent padding and compression noise, as for Xbox maker logos."""
    box = img.bbox(12)
    return img.crop(*box) if box else None


def logo_image(ui: ForzaUI, make: str) -> Image | None:
    ukey = getattr(ui, "_cache_key", None) if isinstance(ui, ForzaUI) else None
    ckey = (ukey, make.lower()) if ukey is not None else None
    if ckey is not None and ckey in _LOGO_IMAGE_CACHE:
        return _LOGO_IMAGE_CACHE[ckey]
    found = ui.logo(make)
    res = trim_logo(Image(*found)) if found is not None else None
    if ckey is not None:
        if len(_LOGO_IMAGE_CACHE) >= _LOGO_IMAGE_CACHE_MAX:
            _LOGO_IMAGE_CACHE.clear()
        _LOGO_IMAGE_CACHE[ckey] = res
    return res


def glyph_offset(img: Image) -> tuple[int, int]:
    """Where a glyph sits in its 99 x 99 cell: a vanilla glyph's record offsets (`cell`, from
    vanilla_glyph), else as add_glyphs places a new one (centred across, glyph_y down)."""
    cell = getattr(img, "cell", None)
    return cell if cell is not None else ((CELL - img.w) // 2, glyph_y(img, img.h))


def _picture_fit(
    solid: np.ndarray, box: tuple[int, int, int, int], glyphs: np.ndarray, frame=CAR_FRAME
) -> tuple[int, int, int, int]:
    """Resize and paste coordinates for the largest fit clear of the glyphs.

    Each solid source row covers a half-open range of destination rows under
    Image.resize's area filter. At its leftmost pixel check the entire span
    for glyph ink at or to the right. Column prefix sums handle enlargement
    as well as empty rows between letters.
    """
    x0, y0, x1, y1 = box
    sw, sh = x1 - x0, y1 - y0
    if sw <= 0 or sh <= 0:
        raise ValueError("car solid box must have positive width and height")
    aspect = sw / sh
    height, right, bottom = (round(a + b * aspect) for a, b in frame)
    # Leave a clear pixel at each edge, as on the left and top of PANEL.
    right = min(max(2, right), PICTURE_SIZE[0] - 1)
    bottom = min(max(2, bottom), PICTURE_SIZE[1] - 1)
    height = max(1, height)
    limit = min(right - 1, round(min(height, bottom - 1) * aspect))
    rows = np.flatnonzero(solid.any(axis=1))
    edge = solid.argmax(axis=1)[rows]
    blocked = np.logical_or.accumulate(glyphs[:, ::-1], axis=1)[:, ::-1]
    prefix = np.pad(blocked.cumsum(axis=0, dtype=np.int32), ((1, 0), (0, 0)))
    src_h, src_w = solid.shape
    for width in range(max(1, limit), 0, -1):
        w, h = max(1, round(width * src_w / sw)), max(1, round(width * src_h / sw))
        if width == 1 and y1 > 0:
            h = min(h, max(1, (bottom - 1) * src_h // y1))
        left = right - math.ceil(x1 * w / src_w)
        top = bottom - math.ceil(y1 * h / src_h)
        if left + x0 * w // src_w < 1 or top + y0 * h // src_h < 1:
            continue
        x = left + edge * w // src_w
        start = top + rows * h // src_h
        stop = top + ((rows + 1) * h + src_h - 1) // src_h
        if np.array_equal(prefix[stop, x], prefix[start, x]):
            return w, h, left, top
    raise ValueError("no room for the car on the garage picture")


def _glyph_layer(badge: Image | None, plate: Image | None) -> Image:
    """Badge and plate glyphs placed in their 99 x 99 cells at BADGE_CELL / PLATE_CELL,
    fitting oversized glyphs to CELL - 1 just as add_glyphs does."""
    glyphs = Image(*PICTURE_SIZE)
    for img, (cx, cy) in ((badge, BADGE_CELL), (plate, PLATE_CELL)):
        if img is not None:
            if img.w > CELL - 1 or img.h > CELL - 1:  # as add_glyphs fits it
                img = img.fit(CELL - 1, CELL - 1)
            xo, yo = glyph_offset(img)
            glyphs.paste(img, cx + xo, cy + yo)
    return glyphs


def _fit_shadow(image: Image, left: int, top: int, right: int, bottom: int) -> Image:
    """Fit overflowing shadow-only margins in the space left on the card.

    _picture_fit guarantees the solid pixels fit. Keep their scale and
    area-average only the strips beyond them, including the far penumbra.
    """
    w, h = PICTURE_SIZE
    x, y = left + image.w, top + image.h
    if x > w:
        tail = image.crop(right, 0, image.w, image.h).resize(w - left - right, image.h)
        image = Image.from_array(np.concatenate((image.array()[:, :right], tail.array()), axis=1))
    if y > h:
        tail = image.crop(0, bottom, image.w, image.h).resize(image.w, h - top - bottom)
        image = Image.from_array(np.concatenate((image.array()[:bottom], tail.array()), axis=0))
    return image


def compose_picture(car: Image, badge: Image | None, plate: Image | None, backdrop: Image) -> Image:
    """The garage picture: the car over the backdrop, its badge and plate glyphs (as the HUD
    shows them: badge_glyph or a vanilla badge, nameplate or a vanilla plate) at 1:1 in their
    cells at BADGE_CELL and PLATE_CELL."""
    w, h = PICTURE_SIZE
    out = Image(w, h, backdrop.px)
    glyphs = _glyph_layer(badge, plate)
    raw_box = getattr(car, "solid", None)
    box = raw_box if raw_box and raw_box[2] > raw_box[0] and raw_box[3] > raw_box[1] else None
    # Same alpha cuts as render_car and forza_car_image respectively.
    solid = car.array()[..., 3] > (250 if box else 12)
    fw, fh, left, top = _picture_fit(solid, box or (0, 0, car.w, car.h), glyphs.array()[..., 3] > 0)
    fitted = car.resize(fw, fh)
    if box:
        right, bottom = math.ceil(box[2] * fw / car.w), math.ceil(box[3] * fh / car.h)
        fitted = _fit_shadow(fitted, left, top, right, bottom)
    out.paste(fitted, left, top)
    out.paste(glyphs, 0, 0)
    return out


def vanilla_glyph(sheet: Image, records: dict, code: int, kind: str) -> Image | None:
    """A vanilla vehicles_font glyph (glyph_images' sheet and records) as an Image that keeps
    its cell offsets (`cell`), or None when the font has no such glyph on page 0 (where every
    vanilla glyph is)."""
    r = records.get(code)
    if r is None or r[3] <= 0 or r[4] <= 0 or r[9] != 0:
        return None
    img = sheet.crop(r[1], r[2], r[1] + r[3], r[2] + r[4])
    img.cell, img.kind = (r[5], r[6]), kind
    return img


_PREVIEW_GREY_CACHE: dict[tuple[int, int], np.ndarray] = {}


def preview_rgba(picture: Image) -> bytearray:
    """The picture over a grey checkerboard (16-pixel squares of 140 and 90), opaque: the
    PNG preview. Per channel int(value * a + grey * (1 - a)), a = alpha / 255, in numpy."""
    rgba = picture.array()
    key = (picture.h, picture.w)
    grey = _PREVIEW_GREY_CACHE.get(key)
    if grey is None:
        ys, xs = np.indices(key)
        grey = np.where((xs // 16 + ys // 16) % 2, 90, 140)
        _PREVIEW_GREY_CACHE[key] = grey
    a = rgba[..., 3] / 255
    out = np.full_like(rgba, 255)
    out[..., :3] = (rgba[..., :3] * a[..., None] + (grey * (1 - a))[..., None]).astype(np.int64)
    return bytearray(out.tobytes())


def picture_dds(img: Image, template: bytes | None = None) -> bytes:
    """512 x 256 DXT5 without mips, header like the vanilla pictures'."""
    dds = bytearray(dds_fmt.dds_file(img.px, img.w, img.h, 1, template))
    struct.pack_into("<I", dds, 28, 0)  # vanilla pictures: mip count 0
    return bytes(dds)


# --- software render of a converted car (car_render.py) ---------------------------------

# _View fits the bounding sphere to the width. A square preserves that
# sphere vertically too (560 cropped 24/142 vanilla silhouettes, "Framing").
RENDER_SIZE = (1000, 1000)


def render_car(archive: Path, spool_id: int, size: tuple[int, int] = RENDER_SIZE, camera=None) -> Image:
    """The converted car as the vanilla garage pictures show theirs (car_render.py:
    clean exterior with its cabin and wheels, garage shadow), cropped; `.solid` is the
    car's own box in the image (without the shadow), which compose_picture fits."""
    from dsfforza.game import car_render

    # Kind 2 (clean exterior) already holds every car's own cabin (converted chase cabin or
    # Forza LOD-1 cabin, like vanilla vehicles). Compositing kind 1 on top draws the host's
    # vanilla interior through any port that fell back to its host's kind-1 interior.
    scene = car_render.load_scene(archive, spool_id, interior=False)
    rgba = car_render.render(scene, camera or car_render.VANILLA_CAMERA, *size)
    img = Image.from_array(rgba)
    solid = img.bbox(250)
    box = img.bbox(4)
    if box is None or solid is None:
        return img
    out = img.crop(*box)
    out.solid = (solid[0] - box[0], solid[1] - box[1], solid[2] - box[0], solid[3] - box[1])
    return out


# --- the camera of the vanilla pictures and of FH1's thumbnails (`gui_assets camera`) ---------

FIT_LEFT = 135  # vanilla pictures: the logo and name left of this, not the car


def _mask_box(mask) -> tuple[int, int, int, int] | None:
    ys, xs = np.flatnonzero(mask.any(axis=1)), np.flatnonzero(mask.any(axis=0))
    return (int(xs[0]), int(ys[0]), int(xs[-1]) + 1, int(ys[-1]) + 1) if len(ys) else None


def _rescale(mask, width: int, height: int):
    """Nearest-neighbour resize of a bool mask."""
    ys = (np.arange(height) + 0.5) * mask.shape[0] / height
    xs = (np.arange(width) + 0.5) * mask.shape[1] / width
    return mask[ys.astype(int)][:, xs.astype(int)]


def vanilla_car_mask(picture: Image, backdrop: Image):
    """(256, 512) bool: where a vanilla picture shows its car (opaque, and outside the
    backdrop panel or unlike the backdrop)."""
    a = picture.array().astype(int)
    yy, xx = np.mgrid[0 : picture.h, 0 : picture.w]
    outside = (xx < PANEL[0]) | (yy < PANEL[1]) | (xx >= PANEL[2]) | (yy >= PANEL[3])
    diff = np.abs(a[..., :3] - backdrop.array()[..., :3].astype(int)).sum(axis=2)
    mask = (a[..., 3] >= 200) & (outside | (diff > 40))
    mask[:, :FIT_LEFT] = False
    return mask


TONE_KEYS = ("V10", "V50", "V90", "V99", "S25", "S50", "S75", "white")


def picture_tone(picture: Image, backdrop: Image) -> dict[str, float]:
    """Tone of a garage picture's car (vanilla_car_mask): percentiles of the HSV
    value (V) and saturation (S), and the share of white highlight pixels (value
    over 0.8, saturation under 0.25). What car_render's tone is calibrated on
    (research/gui-assets.md, "Tone")."""
    mask = vanilla_car_mask(picture, backdrop)
    px = picture.array()[..., :3][mask].astype(np.float64) / 255
    if not len(px):
        return dict.fromkeys(TONE_KEYS, 0.0)
    mx, mn = px.max(axis=1), px.min(axis=1)
    sat = np.where(mx > 0, (mx - mn) / np.maximum(mx, 1e-6), 0)
    out = {f"V{p}": float(np.percentile(mx, p)) for p in (10, 50, 90, 99)}
    out.update({f"S{p}": float(np.percentile(sat, p)) for p in (25, 50, 75)})
    out["white"] = float(((mx > 0.8) & (sat < 0.25)).mean())
    return out


def read_picture(gui: Path, name: str) -> Image | None:
    with gui.open("rb") as stream:
        dds = find_picture(stream, chnk.read_chunk(stream, 0), name)
    if dds is None:
        return None
    return Image(*dds_fmt.decode_dds(dds))


def _vanilla_score(target):
    """IoU right of FIT_LEFT of a coverage mask placed like the target: scaled to its
    height, aligned on its right and bottom edges."""
    _, ty0, tx1, ty1 = _mask_box(target)

    def score(cov) -> float:
        box = _mask_box(cov)
        if box is None:
            return -1.0
        x0, y0, x1, y1 = box
        h = ty1 - ty0
        w = max(1, round((x1 - x0) * h / (y1 - y0)))
        placed = np.zeros_like(target)
        scaled = _rescale(cov[y0:y1, x0:x1], w, h)
        left = tx1 - w
        placed[ty0:ty1, max(0, left) : tx1] = scaled[:, max(0, -left) :]
        a, b = placed[:, FIT_LEFT:], target[:, FIT_LEFT:]
        return float((a & b).sum() / max(1, (a | b).sum()))

    return score


def _shape_score(target):
    """IoU of the two masks' boxes scaled to one size, less the log of their aspect
    ratios' mismatch (a thumbnail shows the whole car)."""
    x0, y0, x1, y1 = _mask_box(target)
    t = _rescale(target[y0:y1, x0:x1], 400, 200)
    aspect = (x1 - x0) / (y1 - y0)

    def score(cov) -> float:
        box = _mask_box(cov)
        if box is None:
            return -1.0
        c = _rescale(cov[box[1] : box[3], box[0] : box[2]], 400, 200)
        mismatch = abs(math.log((box[2] - box[0]) / (box[3] - box[1]) / aspect))
        return float((c & t).sum() / max(1, (c | t).sum())) - mismatch

    return score


def fit_cameras(manifest: Path | None = None, names: list[str] | None = None, log=print) -> list[dict]:
    """The camera of each vanilla picture (`names`, default all cars), fitted with
    renders of the vanilla car's silhouette; with `manifest`, the camera of each
    ported car's FH1 thumbnail instead, fitted with renders of the converted car."""
    import json

    from dsfforza.game import car_render

    out = []
    if manifest is None:
        archive = game_paths.vanilla(None)
        backdrop = vanilla_backdrop()
        spool = {}
        for sid, fields in vanilla_stats().items():
            spool.setdefault(str(fields.get("Picture1", "")).strip('"'), sid)
        with vanilla_file("Install/gui.sp").open("rb") as stream:
            root = chnk.read_chunk(stream, 0)
            jobs = []
            for name in names or vanilla_picture_names():
                dds = find_picture(stream, root, name)
                if dds is not None and name in spool:
                    jobs.append((name, spool[name], Image(*dds_fmt.decode_dds(dds))))
        for name, sid, picture in jobs:
            scene = car_render.load_scene(archive, sid, interior=False)
            score, cam = car_render.fit_camera(scene, _vanilla_score(vanilla_car_mask(picture, backdrop)))
            out.append({"car": name, "spool_id": sid, "score": score, **cam.__dict__})
            log(
                f"{name} (spool {sid}): IoU {score:.3f}, yaw {cam.yaw:.0f}, pitch {cam.pitch:.0f}, distance {cam.distance:.2f}"
            )
    else:
        archive = Path(manifest).with_suffix(".sp")
        ui = ForzaUI.of(None)
        for car in json.loads(Path(manifest).read_text())["cars"]:
            if names and car["media"] not in names:
                continue
            car_id = forza_car_id(car["media"])
            thumb = forza_car_image(ui, car_id) if car_id else None
            if thumb is None:
                continue
            scene = car_render.load_scene(archive, car["spool_id"], interior=False)
            score, cam = car_render.fit_camera(scene, _shape_score(thumb.array()[..., 3] > 128))
            out.append({"car": car["media"], "spool_id": car["spool_id"], "score": score, **cam.__dict__})
            log(
                f"{car['media']}: score {score:.3f}, yaw {cam.yaw:.0f}, pitch {cam.pitch:.0f}, distance {cam.distance:.2f}"
            )
        ui.close()
    if out:
        med = {k: float(np.median([o[k] for o in out])) for k in ("yaw", "pitch", "distance")}
        log(f"median of {len(out)}: yaw {med['yaw']:.1f}, pitch {med['pitch']:.1f}, distance {med['distance']:.2f}")
    return out


# --- the vanilla pictures' badge and plate cells, the badge box (`gui_assets layout`) ------------

LAYOUT_MATCH = 30.0  # RMS (0..255) under which a glyph counts as found in a picture (DXT5 on both sides)


def match_glyph(picture, glyph, region: tuple[int, int, int, int]) -> tuple[float, int, int]:
    """(RMS of the RGB difference, x, y): where `glyph` ((h, w, 4) array) fits best at 1:1 in
    `region` of `picture` ((H, W, 4) array), over its pixels of alpha above 200."""
    hit = _accel.match_glyph(picture, glyph, region)
    if hit is not None:
        return hit
    from numpy.lib.stride_tricks import sliding_window_view

    x0, y0, x1, y1 = region
    area = picture[y0:y1, x0:x1, :3].astype(np.float32)
    h, w = glyph.shape[:2]
    on = glyph[..., 3] > 200
    windows = np.moveaxis(sliding_window_view(area, (h, w), axis=(0, 1)), 2, -1)[..., on, :]
    err = np.sqrt(((windows - glyph[..., :3][on].astype(np.float32)) ** 2).mean(axis=(2, 3)))
    i = np.unravel_index(np.argmin(err), err.shape)
    return float(err[i]), x0 + int(i[1]), y0 + int(i[0])


def measure_layout(names: list[str] | None = None, log=print) -> dict:
    """Where the vanilla pictures put their car's badge and plate glyphs (research/gui-assets.md,
    "Picture layout"): per picture the best 1:1 match of each glyph in the left strip and the
    cell corner it implies (the match less the record's offsets); the medians of the matches
    under LAYOUT_MATCH. And how well a badge box predicts the vanilla badges' sizes."""
    sheet, records = glyph_images()
    px = sheet.array()
    by_picture: dict[str, tuple[int, int]] = {}
    for _, f in sorted(vanilla_stats().items()):
        name = str(f.get("Picture1", "")).strip('"')
        if name and f.get("Manufacturer", "").isdigit() and f.get("Model", "").isdigit():
            by_picture.setdefault(name, (int(f["Manufacturer"]), int(f["Model"])))
    found: dict[str, list] = {"badge": [], "plate": []}
    with vanilla_file("Install/gui.sp").open("rb") as stream:
        root = chnk.read_chunk(stream, 0)
        for name in names or sorted(by_picture):
            dds = find_picture(stream, root, name) if name in by_picture else None
            if dds is None:
                continue
            w, h, data = dds_fmt.decode_dds(dds)
            picture = np.frombuffer(bytes(data), np.uint8).reshape(h, w, 4)
            for kind, code, region in zip(
                ("badge", "plate"), by_picture[name], ((0, 20, 150, 200), (0, 100, 150, 220))
            ):
                r = records.get(code)
                if r is None:
                    continue
                err, x, y = match_glyph(picture, px[r[2] : r[2] + r[4], r[1] : r[1] + r[3]], region)
                found[kind].append({"picture": name, "rms": err, "cell": (x - r[5], y - r[6])})
            log(
                f"{name}: "
                + ", ".join(f"{k} rms {v[-1]['rms']:.1f} cell {v[-1]['cell']}" for k, v in found.items() if v)
            )
    out: dict = {}
    for kind, rows in found.items():
        good = np.array([r["cell"] for r in rows if r["rms"] < LAYOUT_MATCH]).reshape(-1, 2)
        out[kind] = {"pictures": len(rows), "matched": len(good)}
        if len(good):
            out[kind]["cell"] = [float(v) for v in np.median(good, axis=0)]
            out[kind]["p10"] = [float(v) for v in np.percentile(good, 10, axis=0)]
            out[kind]["p90"] = [float(v) for v in np.percentile(good, 90, axis=0)]
    makers = sorted({c for c, _ in by_picture.values()} & set(records))
    wh = np.array([records[c][3:5] for c in makers], float)

    def predicts(bw: int, bh: int) -> int:
        s = np.minimum(bw / wh[:, 0], bh / wh[:, 1])
        return int((np.abs(wh * s[:, None] - wh).max(axis=1) <= 3).sum())

    narrow = wh[wh[:, 0] < 90]
    out["badges"] = {
        "count": len(wh),
        "wide (95 or more)": int((wh[:, 0] >= 95).sum()),
        "height of those under 90 wide, median": float(np.median(narrow[:, 1])) if len(narrow) else None,
        "BADGE_BOX within 3 px": predicts(*BADGE_BOX),
        "58 square within 3 px": predicts(58, 58),
    }
    return out


# --- HUD badge and model name: media/Fonts.fchunk "vehicles_font" -----------------------
#
# The HUD and garage print vehicleStats Manufacturer and Model as one character
# each ("%c") in the font "vehicles_font" (Fonts.fchunk PCKG 2): a 1024 x 500
# DXT5 atlas of maker badges and model nameplates. FNTD:
#   +0x00 u32 pages (1), u32 glyph count, u32 kerning pairs (0), u32 ?,
#   u16[8] (1, 2, 99, 10, 56, 1024, 512, 0), +0x20 pages x {u64 texture UID,
#   u32 width, u32 height}, then per glyph (sorted by code) {u16 code, x, y, w,
#   h, x offset, y offset, advance 99, 99, page}: glyphs sit in a 99 x 99 cell,
#   bottom-aligned (y offset + h = 99) and centred.
# Codes 33..255 are used except 60, 127..159, 212, 213 and 245; glyphs 74..78,
# 88, 160, 244 and 252 exist but no vehicleStats entry uses them.

VEHICLES_FONT = "vehicles_font"
FREE_CODES = (212, 213, 245)  # no glyph, Latin-1 = cp1252
SPARE_CODES = (
    252,
    244,
    88,
    78,
    77,
    76,
    75,
    74,
)  # glyphs no vehicle uses; not 160 (0xA0, no-break space: drawn blank)
UNTESTED_CODES = tuple(range(128, 160))  # cp1252 differs from Latin-1 here
# No badge or plate, in any font: the renderer drops a text whose bytes are all 0x20 or
# less ("Why the 16-bit glyphs drew nothing", research/gui-assets.md), so " " draws
# nothing. register.lua's BLANK_GLYPH is the same; a car never shows another's plate.
BLANK_CODE = 32
CELL = 99


def font_package(root) -> tuple[int, chnk.Entry]:
    for i, e in enumerate(root.entries):
        if e.tag == "PCKG":
            fntd = child(child(e, "NONR"), "FNTD")
            if fntd.name == VEHICLES_FONT:
                return i, e
    raise ValueError("no vehicles_font in Fonts.fchunk")


def read_glyphs(fntd: bytes) -> dict[int, list[int]]:
    """{code: [code, x, y, w, h, x offset, y offset, advance, 99, page]}. FNTD:
    u32 pages, u32 glyphs, u32 kerning pairs, ..., at 0x20 pages x {u64 texture
    UID, u32 width, u32 height}, then the glyph records (20 bytes, by code)."""
    pages, count = struct.unpack_from("<II", fntd, 0)
    base = 0x20 + 16 * pages
    return {
        struct.unpack_from("<H", fntd, base + 20 * i)[0]: list(struct.unpack_from("<10H", fntd, base + 20 * i))
        for i in range(count)
    }


_GLYPH_IMAGES_CACHE: dict[tuple[str, int, int], tuple[Image, dict[int, list[int]]]] = {}


def glyph_images(fonts: Path | None = None) -> tuple[Image, dict]:
    """The vehicles_font texture pages stacked top to bottom (page order), and
    the glyph records (y within its page)."""
    import os

    fonts = fonts or vanilla_file("media/Fonts.fchunk")
    st = fonts.stat()
    key = (os.path.normcase(str(fonts.resolve())), st.st_size, st.st_mtime_ns)
    hit = _GLYPH_IMAGES_CACHE.get(key)
    if hit is not None:
        return hit[0], {k: list(v) for k, v in hit[1].items()}
    with fonts.open("rb") as stream:
        root = chnk.read_chunk(stream, 0)
        _, pk = font_package(root)
        fntd = payload(stream, child(child(pk, "NONR"), "FNTD"))
        textures = {
            payload(stream, child(t, "UIDC"))[:8]: payload(stream, child(t, "DXTC"))
            for t in child(child(pk, "MDXN"), "DRSP").children
            if t.tag == "TEXC"
        }
    pages = struct.unpack_from("<I", fntd, 0)[0]
    images = [Image(*dds_fmt.decode_dds(textures[fntd[0x20 + 16 * p : 0x28 + 16 * p]])) for p in range(pages)]
    sheet = Image(max(i.w for i in images), sum(i.h for i in images))
    y = 0
    for img in images:
        sheet.px[y * sheet.w * 4 : (y + img.h) * sheet.w * 4] = img.px
        y += img.h
    records = read_glyphs(fntd)
    if len(_GLYPH_IMAGES_CACHE) >= 4:
        _GLYPH_IMAGES_CACHE.clear()
    _GLYPH_IMAGES_CACHE[key] = (sheet, records)
    return sheet, {k: list(v) for k, v in records.items()}


# Vanilla glyph metrics (vehicles_font, 186 glyphs; research/gui-assets.md, "Badge glyphs"):
# maker badges sit on the cell's bottom (y offset + h = 99 for 20 of the 36, 90 to 100 for the
# rest), model nameplates are centred on y = 25 (median of the 141 plates' centres, 17.5 to
# 33.5; median 97 x 21, up to 47 high); both are centred across the 99-wide cell (glyph
# centre x 48.5 to 53.5; bottom-aligned, a nameplate sits about 60 units low, over the HUD's
# boost bar).
#
# The box a logo badge fills: the cell's width (19 of the 36 vanilla badges are 95 to 100 wide:
# Bentley, Aston Martin, Ruf, Dodge, ...) and 56 high, the median height of the 15 vanilla
# badges narrower than 90 (the ones the width doesn't bound: Alfa Romeo 58, Nissan 52, VW 56,
# Abarth 56, ...). It puts 26 of the 36 vanilla badges' sizes within 3 px (median 1 px); a
# 58 square put 8 (median 37 px: every wide badge drawn 58 wide).
BADGE_BOX = (CELL - 1, 56)
PLATE_CENTRE_Y = 25


def glyph_y(img: Image, h: int) -> int:
    if getattr(img, "kind", "badge") == "plate":
        return max(0, min(CELL - h, round(PLATE_CENTRE_Y - h / 2)))
    return CELL - h


# 16-bit glyph codes (confirmed-static, research/gui-assets.md "Unlimited badges
# and plates"): the font takes any u16 code and several texture pages (record
# +0x12 = page index), but the vanilla HUD passes Manufacturer/Model as one byte.
# dsfcars.asi [hud] gives each HUD text element a slot code (HUD_SLOT_CODES),
# copies the 16-bit glyph's record (position, size, offsets, page) over the
# slot's record in the loaded font and sets the element's text to that one
# byte, for cars with vehicleStats ManufacturerGlyph/ModelGlyph. Wide codes start here and live on extra
# pages, the same size as page 0 (the game sizes every page from page 0's
# FNTD entry, FUN_00729550).
WIDE_FIRST = 0x100
HUD_SLOT_CODES = (1, 2, 3, 4, 5, 6, 7, 8, 14, 15, 16, 17)  # empty records the plugin rewrites (mod_hud.cpp)


def _font_uid(n: int, used: set) -> bytes:
    """Texture UID for an extra vehicles_font page: vanilla-shaped (byte 1 = 0x12,
    byte 7 below 0x80) and apart from gui.sp's picture UIDs (byte 3 = 0x7F)."""
    while True:
        uid = bytes([(n << 4) & 0xFF, 0x12, (n >> 4) & 0xFF, 0x7F, 0xF0, 0x5A, 0x2E, 0x2D])
        if uid not in used:
            return uid
        n += 1


def _dxt5_sparse(img: Image) -> bytes:
    """DXT5 of a font atlas page (bit-exact with blockwise encoding, using vectorized/native DXT5)."""
    return dds_fmt.encode_dxt5(img.px, img.w, img.h)


def _shelf_pack(fitted: dict[int, Image], width: int, height: int | None, top: int = 1):
    """Shelf-pack glyphs 1 texel apart, tallest first. With `height`, start a new
    page when one is full: returns {code: (page, x, y)} and the y extent of the
    last row (without `height`, everything is page 0 from `top` down)."""
    placed, page, x, y, shelf = {}, 0, 1, top, 0
    for code in sorted(fitted, key=lambda c: (-fitted[c].h, c)):
        g = fitted[code]
        if x + g.w + 1 > width:
            x, y, shelf = 1, y + shelf + 1, 0
        if height is not None and y + g.h + 1 > height:
            page, x, y, shelf = page + 1, 1, 1, 0
        placed[code] = (page, x, y)
        x += g.w + 1
        shelf = max(shelf, g.h)
    return placed, y + shelf + 1


_VANILLA_FONT_PAGE0: dict[tuple[str, int, int], Image] = {}


def _decode_vanilla_font_page0(fonts: Path, dds: bytes) -> Image:
    import os

    st = fonts.stat()
    key = (os.path.normcase(str(fonts.resolve())), st.st_size, st.st_mtime_ns)
    hit = _VANILLA_FONT_PAGE0.get(key)
    if hit is not None:
        return hit
    img = Image(*dds_fmt.decode_dds(dds))
    if len(_VANILLA_FONT_PAGE0) >= 4:
        _VANILLA_FONT_PAGE0.clear()
    _VANILLA_FONT_PAGE0[key] = img
    return img


def add_glyphs(
    fonts: Path,
    out: Path,
    glyphs: dict[int, Image],
    textures: dict[bytes, bytes] | None = None,
    *,
    sheet_out: list[Image] | None = None,
) -> dict:
    """Write a copy of Fonts.fchunk whose vehicles_font has `glyphs` (code ->
    image, at most 98 x 98). Codes below 256 go in new rows under the vanilla
    atlas (page 0; the vanilla DXT blocks are kept, only the new rows are
    encoded); existing codes are redirected to the new image. Codes from 256
    (WIDE_FIRST) go on extra texture pages the size of page 0, each a new TEXC
    in the font's DRSP with its UID in MDID and in FNTD's page table.
    `textures` ({u64 UID: DDS}, e.g. the garage card emblem) ride along as
    more TEXCs in the DRSP (in MDID, not in FNTD)."""
    with fonts.open("rb") as stream:
        root = chnk.read_chunk(stream, 0)
        index, pk = font_package(root)
        pk = copy.deepcopy(pk)
        fntd_e = child(child(pk, "NONR"), "FNTD")
        drsp = child(child(pk, "MDXN"), "DRSP")
        texc = child(drsp, "TEXC")
        dxtc = child(texc, "DXTC")
        fntd = bytearray(payload(stream, fntd_e))
        dds = payload(stream, dxtc)
        uid0 = payload(stream, child(texc, "UIDC"))[:8]
        mdid_uids = payload(stream, child(drsp, "MDID"))
        used_uids = {
            payload(stream, child(t, "UIDC"))[:8]
            for e in root.entries
            if e.tag == "PCKG"
            for t in child(child(e, "MDXN"), "DRSP").children
            if t.tag == "TEXC"
        }
        data = bytearray(fonts.read_bytes())
    height, width = struct.unpack_from("<II", dds, 12)
    pages, count = struct.unpack_from("<II", fntd, 0)
    if pages != 1:
        raise ValueError(f"vehicles_font has {pages} pages; expected the vanilla single page")
    records = read_glyphs(fntd)
    tail = bytes(fntd[0x30 + 20 * count :])  # kerning pairs (none in vanilla)
    fitted = {
        code: (img if img.w <= CELL - 1 and img.h <= CELL - 1 else img.fit(CELL - 1, CELL - 1))
        for code, img in glyphs.items()
    }
    narrow = {c: g for c, g in fitted.items() if c < WIDE_FIRST}
    wide = {c: g for c, g in fitted.items() if c >= WIDE_FIRST}

    # Page 0: the vanilla atlas plus rows below it for one-byte codes.
    new_height = height
    extra_dxt5 = b""
    if narrow:
        placed0, bottom = _shelf_pack(narrow, width, None, height + 1)
        new_height = (bottom + 3) // 4 * 4
        extra = Image(width, new_height - height)
        for code, (_, gx, gy) in placed0.items():
            extra.paste(narrow[code], gx, gy - height)
            records[code] = [
                code,
                gx,
                gy,
                narrow[code].w,
                narrow[code].h,
                (CELL - narrow[code].w) // 2,
                glyph_y(glyphs[code], narrow[code].h),
                CELL,
                CELL,
                0,
            ]
        extra_dxt5 = dds_fmt.encode_dxt5(extra.px, width, extra.h)
        new_dds = bytearray(dds[: dds_fmt.DDS_HEADER_SIZE])
        struct.pack_into("<I", new_dds, 12, new_height)
        struct.pack_into("<I", new_dds, 20, width * new_height)  # linear size (DXT5: 1 byte per texel)
        new_dds += dds[dds_fmt.DDS_HEADER_SIZE : dds_fmt.DDS_HEADER_SIZE + width * height]
        new_dds += extra_dxt5
        dxtc.payload = bytes(new_dds)
    else:
        placed0 = {}

    # Pages 1..n for 16-bit codes, the size of page 0, and the plugin's slot records.
    page_uids = [uid0]
    placed_wide = {}
    wide_dxt5_blocks: list[bytes] = []
    if wide:
        placed_wide, _ = _shelf_pack(wide, width, new_height)
        n_pages = max(p for p, _, _ in placed_wide.values()) + 1
        sheets = [Image(width, new_height) for _ in range(n_pages)]
        for code, (p, gx, gy) in placed_wide.items():
            sheets[p].paste(wide[code], gx, gy)
            records[code] = [
                code,
                gx,
                gy,
                wide[code].w,
                wide[code].h,
                (CELL - wide[code].w) // 2,
                glyph_y(glyphs[code], wide[code].h),
                CELL,
                CELL,
                p + 1,
            ]
        new_texcs = []
        for n, sheet in enumerate(sheets):
            uid = _font_uid(n, used_uids)
            used_uids.add(uid)
            page_dds = bytearray(dds[: dds_fmt.DDS_HEADER_SIZE])
            struct.pack_into("<I", page_dds, 12, new_height)
            struct.pack_into("<I", page_dds, 20, width * new_height)
            encoded = _dxt5_sparse(sheet)
            wide_dxt5_blocks.append(encoded)
            page_dds += encoded
            t = copy.deepcopy(texc)
            child(t, "UIDC").payload = uid
            child(t, "DXTC").payload = bytes(page_dds)
            new_texcs.append(t)
            page_uids.append(uid)
        for code in HUD_SLOT_CODES:
            if code in records:
                raise ValueError(
                    f"glyph code {code} is a dsfcars.asi HUD slot; don't use --control-codes with 16-bit glyphs"
                )
            records[code] = [code, 0, 0, 0, 0, 0, 0, CELL, CELL, 0]
        mdid = child(drsp, "MDID")
        drsp.children = [c for c in drsp.children if c.tag != "MDID"] + new_texcs + [mdid]
        mdid.payload = mdid_uids = b"".join(page_uids)
    if textures:
        mdid = child(drsp, "MDID")
        extra = []
        for uid, tex in textures.items():
            t = copy.deepcopy(texc)
            child(t, "UIDC").payload = uid
            child(t, "DXTC").payload = tex
            extra.append(t)
        drsp.children = [c for c in drsp.children if c.tag != "MDID"] + extra + [mdid]
        mdid.payload = bytes(mdid_uids) + b"".join(textures)

    header = bytearray(fntd[:0x20])
    struct.pack_into("<II", header, 0, len(page_uids), len(records))
    table = b"".join(uid + struct.pack("<II", width, new_height) for uid in page_uids)
    body = b"".join(struct.pack("<10H", *records[c]) for c in sorted(records))
    fntd_e.payload = bytes(header) + table + body + tail
    data = append_patch(fonts, data, root, {index: pk}, [])
    out.write_bytes(data)
    if sheet_out is not None:
        base_img = _decode_vanilla_font_page0(fonts, dds)
        total_pages = 1 + len(wide_dxt5_blocks)
        stacked = Image(width, new_height * total_pages)
        stacked.px[: width * height * 4] = base_img.px
        if extra_dxt5:
            extra_px = xds.decode_rgba(extra_dxt5, width, new_height - height, b"DXT5")
            stacked.px[width * height * 4 : width * new_height * 4] = extra_px
        y = new_height
        for blocks in wide_dxt5_blocks:
            page_px = xds.decode_rgba(blocks, width, new_height, b"DXT5")
            stacked.px[y * width * 4 : (y + new_height) * width * 4] = page_px
            y += new_height
        sheet_out.append(stacked)
    glyph_report = {str(c): list(placed0[c][1:]) for c in placed0}
    glyph_report.update(
        {str(c): [placed_wide[c][1], placed_wide[c][2], f"page {placed_wide[c][0] + 1}"] for c in placed_wide}
    )
    return {"glyphs": glyph_report, "height": new_height, "pages": len(page_uids), "count": len(records)}


# --- garage card emblem (research/gui-assets.md, "Garage card emblem") ---------------------
#
# The "SF" disc at a garage car card's top right is the sprite object
# Spr3D.unlocked<N> of card N (GUI_FrontEnd.fchunk). All 20 share one sprite
# resource: UVs CARD_SF_BOX into the card icon atlas (texture
# 20125a7f761d9d2c, 512 x 256 BGRA). For a car with vehicleStats
# GarageEmblem = 1, dsfcars.asi [hud] (card_emblem) points that object at the
# card picture resource Header_Sprite_20 (free while the maker group has fewer
# than 20 cars; dsfcars.asi [garage] shows a larger one 19 cards at a time), copies the SF resource's UVs into it and binds texture
# FORZA_LOGO_UID, which rides in the vehicles_font package of Fonts.fchunk so
# it is always loaded. The sprite sizes itself from the bound texture, so the
# emblem texture is laid out like the atlas: 512 x 256, the Forza logo in the
# SF rect, transparent elsewhere (a 100 x 72 texture drew at a fifth of the
# size, a 512 x 256 one with full UVs five times too big).

CARD_SF_BOX = (242, 2, 345, 75)  # SF disc UV rect in the atlas, texels (in-game UVs x 512 / 256)
CARD_ATLAS_SIZE = (512, 256)
FORZA_LOGO_UID = bytes.fromhex("f012ef7ef05a2e2d")  # = mod_hud.cpp kLogoLo/kLogoHi
EMBLEM_FIELD = "GarageEmblem"  # vehicleStats field: 1..MAX_EMBLEMS = slot in emblem atlas
# Legacy 512x256 DXT5 4x4 block cover of CARD_SF_BOX (pixels 240..348 x 0..76): 27 x 19 blocks,
# packed on a 28 x 20 block grid (1-block transparent gutter) across the 128 x 64 block atlas.
# Slot 0 stays at (60, 0) = CARD_SF_BOX for single-emblem / older-plugin compatibility.
# Matches font_virtual.cpp kEmblemSlotBx/By and mod_hud.cpp kEmblemDx/Dy.
EMBLEM_BLOCK_SRC = (60, 0, 27, 19)  # (bx0, by0, bw, bh)
EMBLEM_SLOTS: tuple[tuple[int, int], ...] = (
    (60, 0),
    (88, 0),
    (32, 0),
    (4, 0),
    (60, 20),
    (88, 20),
    (32, 20),
    (4, 20),
    (60, 40),
    (88, 40),
    (32, 40),
    (4, 40),
)
# Pixel shifts from slot 0 (CARD_SF_BOX) in the base 512x256 coordinate space; matches mod_hud.cpp.
EMBLEM_SLOT_DX: tuple[int, ...] = (0, 112, -112, -224, 0, 112, -112, -224, 0, 112, -112, -224)
EMBLEM_SLOT_DY: tuple[int, ...] = (0, 0, 0, 0, 80, 80, 80, 80, 160, 160, 160, 160)
MAX_EMBLEMS = len(EMBLEM_SLOTS)

# High-resolution virtual emblem atlas (issue #928): 4x CARD_ATLAS_SIZE = 2048 x 1024 DXT5 with
# full 12-level mipmap chain (matches garage_logo.gck's 441.08 x 308.79 confirmation popup 1:1
# and bypasses Driver.exe 0x00BC3FB3's width < 0x800 texture-quality mip cap). Scaling CARD_SF_BOX
# by 4 gives exact 4x4-block-aligned 412 x 292 px (103 x 73 DXT5 blocks) per slot at block origin
# (242 + dx, 2 + dy), with 36 x 28 px transparent gutters between slots.
EMBLEM_HIRES_SCALE = 4
EMBLEM_ATLAS_SIZE = (CARD_ATLAS_SIZE[0] * EMBLEM_HIRES_SCALE, CARD_ATLAS_SIZE[1] * EMBLEM_HIRES_SCALE)
EMBLEM_ATLAS_MIPS = 12  # 2048x1024 down to 1x1 (matches vanilla Fonts.fchunk mipmapped DXT5 header)
EMBLEM_TILE_SIZE = (
    (CARD_SF_BOX[2] - CARD_SF_BOX[0]) * EMBLEM_HIRES_SCALE,
    (CARD_SF_BOX[3] - CARD_SF_BOX[1]) * EMBLEM_HIRES_SCALE,
)  # 412 x 292 (103 x 73 DXT5 blocks = 120,432 B DDS)
EMBLEM_TILE_DXT5_SIZE = 128 + EMBLEM_TILE_SIZE[0] * EMBLEM_TILE_SIZE[1]
# Unified emblem framing & drop-shadow derived from vanilla DSF CARD_SF_BOX (GUI_FrontEnd.fchunk
# 20125a7f761d9d2c, 103x73 A8R8G8B8): ink margins 6..8 px L/R & 3..7 px T/B, shadow offset (+1,+1),
# blur sigma ~1.5 px, peak alpha p90 = 214/255, outer 4 px L/R & 1..3 px T/B clearance (4x below).
EMBLEM_PAD_X = 24
EMBLEM_PAD_Y = 20
EMBLEM_SHADOW_OFFSET = (4, 4)
EMBLEM_SHADOW_SIGMA = 6.0
EMBLEM_SHADOW_OPACITY = 214.0 / 255.0

# Official full-title game lockups from each disc (research/gui-assets.md, "Garage card emblem"):
# FM4: Media/UI/Textures.zip UI4/Logos/Forza/FM4_Logo.xds (410x193 uncompressed RGBA, FM swoosh +
# "FORZA MOTORSPORT | 4"), fallback FM_Splash_Logo.xds (503x292 RGBA, identical 410x193 crop),
# then Forza_Logo3.xds (320x153 DXT5, present on both discs when only FH1 ISO is mounted).
FM4_EMBLEM_PATHS = (
    "UI4/Logos/Forza/FM4_Logo.xds",
    "UI4/Splash/FM_Splash_Logo.xds",
    "UI4/Common/Forza_Logo3.xds",
)
FM4_EMBLEM_PATH = FM4_EMBLEM_PATHS[0]
# FH1: media/ui/textures/Horizon.zip E3/E3LargeLogo.xds (1000x300 DXT5, cropped 878x249 official
# "FM | FORZA / HORIZON" lockup), fallback BigshotWatermark.xds (560x200, cropped 507x144),
# then Textures.zip Forza_Logo_PhotoMode.xds (256x71) and Footer_HorizonLogo.xds (256x64).
# Read strictly from FH1's disc (never FM4's fallback zip).
FH1_HORIZON_EMBLEM_PATHS = ("E3/E3LargeLogo.xds", "Logos/BigshotWatermark.xds")
FH1_EMBLEM_PATHS = ("UI4/Common/Forza_Logo_PhotoMode.xds", "UI4/DynamicLoading/Footer_HorizonLogo.xds")


def _read_fm4_emblem(ui: ForzaUI) -> tuple[int, int, bytearray] | None:
    for path in FM4_EMBLEM_PATHS:
        found = ui.read(path) or ui._read_fallback(path)
        if found is not None:
            return found
    return None


def _read_fh1_emblem(ui: ForzaUI) -> tuple[int, int, bytearray] | None:
    read_h = getattr(ui, "read_horizon", None)
    if callable(read_h):
        for path in FH1_HORIZON_EMBLEM_PATHS:
            found = read_h(path)
            if found is not None:
                return found
    for path in FH1_EMBLEM_PATHS:
        found = ui.read(path)
        if found is not None:
            return found
    return None


def forza_emblem_logo(ui: ForzaUI, game: str | None = None) -> Image:
    """The game's official full-title emblem with alpha: FH1's high-res Forza Horizon lockup from
    FH1's Horizon.zip (`E3/E3LargeLogo.xds`, cropped 878x249, with fallbacks to BigshotWatermark /
    Textures.zip PhotoMode / Footer_HorizonLogo), or FM4's uncompressed RGBA Forza Motorsport 4
    lockup (`UI4/Logos/Forza/FM4_Logo.xds` 410x193, with fallbacks to FM_Splash_Logo / Forza_Logo3).
    Without the required disc, falls back to a text badge."""
    if (game or "").upper() == "FH1":
        found = _read_fh1_emblem(ui)
        if found is None:
            return maker_badge("HORIZON")
    else:
        found = _read_fm4_emblem(ui)
        if found is None:
            return maker_badge("FORZA")
    img = Image(*found)
    box = img.bbox(12)
    return img.crop(*box) if box else img


def _resample_1d_premul(arr: np.ndarray, new_len: int, axis: int) -> np.ndarray:
    """Premultiplied-alpha 1D resample: exact area average on downscale, bilinear on upscale."""
    old_len = arr.shape[axis]
    if old_len == new_len:
        return arr
    a0 = np.moveaxis(arr, axis, 0)
    if new_len < old_len:
        edges = np.linspace(0.0, float(old_len), new_len + 1)
        out = np.zeros((new_len, *a0.shape[1:]), dtype=np.float32)
        for i in range(new_len):
            lo, hi = float(edges[i]), float(edges[i + 1])
            j0, j1 = int(math.floor(lo)), min(old_len, int(math.ceil(hi)))
            js = np.arange(j0, j1, dtype=np.float32)
            w = np.maximum(0.0, np.minimum(js + 1.0, hi) - np.maximum(js, lo))
            wsum = float(w.sum())
            if wsum > 0.0:
                out[i] = np.tensordot(w, a0[j0:j1], axes=(0, 0)) / wsum
        return np.moveaxis(out, 0, axis)
    coords = np.clip((np.arange(new_len, dtype=np.float32) + 0.5) * (old_len / new_len) - 0.5, 0.0, old_len - 1.0)
    i0 = np.floor(coords).astype(np.int32)
    i1 = np.minimum(i0 + 1, old_len - 1)
    t = (coords - i0).reshape((-1,) + (1,) * (a0.ndim - 1))
    return np.moveaxis(a0[i0] * (1.0 - t) + a0[i1] * t, 0, axis)


def _resample_premul_rgba(rgba: np.ndarray, nw: int, nh: int) -> np.ndarray:
    """Premultiplied-alpha RGBA8 resize (no dark fringes along transparent borders)."""
    src = rgba.astype(np.float32)
    alpha = src[:, :, 3:4] / 255.0
    pm = np.concatenate([src[:, :, :3] * alpha, src[:, :, 3:4]], axis=2)
    res = _resample_1d_premul(_resample_1d_premul(pm, nw, 1), nh, 0)
    out_a = np.clip(res[:, :, 3:4], 0.0, 255.0)
    out_rgb = np.where(out_a > 0.5, np.clip(res[:, :, :3] / np.maximum(out_a / 255.0, 1e-6), 0.0, 255.0), 0.0)
    return np.concatenate([np.round(out_rgb), np.round(out_a)], axis=2).astype(np.uint8)


def _gaussian_blur_2d(channel: np.ndarray, sigma: float) -> np.ndarray:
    """Separable 2D Gaussian blur with zero padding (pure numpy)."""
    radius = max(1, int(math.ceil(sigma * 3.0)))
    xs = np.arange(-radius, radius + 1, dtype=np.float32)
    k = np.exp(-0.5 * (xs / sigma) ** 2)
    k /= k.sum()
    p_h = np.pad(channel, ((0, 0), (radius, radius)), mode="constant")
    tmp = np.zeros_like(channel, dtype=np.float32)
    for i, w in enumerate(k):
        tmp += float(w) * p_h[:, i : i + channel.shape[1]]
    p_v = np.pad(tmp, ((radius, radius), (0, 0)), mode="constant")
    out = np.zeros_like(channel, dtype=np.float32)
    for i, w in enumerate(k):
        out += float(w) * p_v[i : i + channel.shape[0], :]
    return out


def forza_emblem_tile(logo: Image) -> Image:
    """Unified high-res 412 x 292 emblem tile (4x CARD_SF_BOX) for both FM4 and FH1: aspect-fitted
    into vanilla's measured margins with vanilla CARD_SF_BOX's soft dark drop shadow behind it."""
    tw, th = EMBLEM_TILE_SIZE
    avail_w, avail_h = tw - 2 * EMBLEM_PAD_X, th - 2 * EMBLEM_PAD_Y
    scale = min(avail_w / max(1, logo.w), avail_h / max(1, logo.h))
    nw, nh = max(1, round(logo.w * scale)), max(1, round(logo.h * scale))
    scaled = _resample_premul_rgba(logo.array(), nw, nh)
    ox, oy = (tw - nw) // 2, (th - nh) // 2

    fg = np.zeros((th, tw, 4), dtype=np.float32)
    fg[oy : oy + nh, ox : ox + nw] = scaled.astype(np.float32)

    dx, dy = EMBLEM_SHADOW_OFFSET
    sh_src = np.zeros((th, tw), dtype=np.float32)
    sx0, sy0 = max(0, ox + dx), max(0, oy + dy)
    sx1, sy1 = min(tw, ox + dx + nw), min(th, oy + dy + nh)
    if sx1 > sx0 and sy1 > sy0:
        sh_src[sy0:sy1, sx0:sx1] = scaled[sy0 - (oy + dy) : sy1 - (oy + dy), sx0 - (ox + dx) : sx1 - (ox + dx), 3]
    sh_a = np.clip(_gaussian_blur_2d(sh_src, EMBLEM_SHADOW_SIGMA) * EMBLEM_SHADOW_OPACITY, 0.0, 255.0)

    af = fg[:, :, 3:4] / 255.0
    as_ = sh_a[:, :, None] / 255.0
    oa = af + as_ * (1.0 - af)
    orgb = np.where(oa > 1e-6, (fg[:, :, :3] * af) / np.maximum(oa, 1e-6), 0.0)
    out = np.concatenate([np.clip(np.round(orgb), 0, 255), np.clip(np.round(oa * 255.0), 0, 255)], axis=2)
    return Image.from_array(out.astype(np.uint8))


def forza_emblem_image(logo: Image, margin: int = 2) -> Image:  # margin: TODO(fit, #139), legacy 1x path
    """Legacy 512 x 256 card-atlas emblem layout: downsamples the unified styled 412 x 292 tile
    into CARD_SF_BOX (when default margin=2) so legacy 512x256 output matches the high-res style."""
    x0, y0, x1, y1 = CARD_SF_BOX
    out = Image(*CARD_ATLAS_SIZE)
    if margin == 2:
        tile = forza_emblem_tile(logo)
        small = _resample_premul_rgba(tile.array(), x1 - x0, y1 - y0)
        out.array()[y0:y1, x0:x1] = small
        return out
    fitted = logo.fit(x1 - x0 - 2 * margin, y1 - y0 - 2 * margin)
    out.paste(fitted, x0 + (x1 - x0 - fitted.w) // 2, y0 + (y1 - y0 - fitted.h) // 2)
    return out


def _emblem_dds_dims(data: bytes) -> tuple[int, int]:
    if len(data) < 128 or data[:4] != b"DDS ":
        raise ValueError("not a DDS")
    h, w = struct.unpack_from("<II", data, 12)
    return w, h


def _downsample_premul_2x(rgba: np.ndarray) -> np.ndarray:
    """Premultiplied-alpha 2x2 box downsample (handles 1-pixel tail dimensions down to 1x1)."""
    h, w = rgba.shape[:2]
    nh, nw = max(1, h // 2), max(1, w // 2)
    src = rgba[: nh * 2 if h >= 2 else 1, : nw * 2 if w >= 2 else 1].astype(np.float32)
    fh = 2 if h >= 2 else 1
    fw = 2 if w >= 2 else 1
    a = src[:, :, 3:4] / 255.0
    pm = np.concatenate([src[:, :, :3] * a, src[:, :, 3:4]], axis=2)
    blk = pm.reshape(nh, fh, nw, fw, 4).mean(axis=(1, 3))
    out_a = np.clip(blk[:, :, 3:4], 0.0, 255.0)
    out_rgb = np.where(out_a > 0.5, np.clip(blk[:, :, :3] / np.maximum(out_a / 255.0, 1e-6), 0.0, 255.0), 0.0)
    return np.concatenate([np.round(out_rgb), np.round(out_a)], axis=2).astype(np.uint8)


def _encode_dxt5_level(rgba: np.ndarray) -> bytes:
    """Encode an (h, w, 4) RGBA8 mip level (including <4x4 tails) into DXT5 blocks."""
    h, w = rgba.shape[:2]
    if w >= 4 and h >= 4 and (w % 4 == 0) and (h % 4 == 0):
        return dds_fmt.encode_dxt5(rgba.tobytes(), w, h)
    pw, ph = max(4, (w + 3) & ~3), max(4, (h + 3) & ~3)
    padded = np.zeros((ph, pw, 4), dtype=np.uint8)
    padded[:h, :w] = rgba
    if w < pw:
        padded[:h, w:pw] = rgba[:, w - 1 : w]
    if h < ph:
        padded[h:ph, :] = padded[h - 1 : h, :]
    return dds_fmt.encode_dxt5(padded.tobytes(), pw, ph)


def _hires_atlas_header(template: bytes | None = None) -> bytearray:
    """128-byte DDS header for 2048 x 1024 DXT5 with 12 mip levels (matches vanilla Fonts.fchunk)."""
    aw, ah = EMBLEM_ATLAS_SIZE
    hdr = bytearray(dds_fmt.dds_header(aw, ah, EMBLEM_ATLAS_MIPS, template, b"DXT5"))
    struct.pack_into("<I", hdr, 8, 0x000A1007)  # CAPS | HEIGHT | WIDTH | PIXELFORMAT | MIPMAPCOUNT | LINEARSIZE
    struct.pack_into("<I", hdr, 20, aw * ah)  # top mip byte size (DXT5 = 1 B/px)
    struct.pack_into("<I", hdr, 28, EMBLEM_ATLAS_MIPS)
    struct.pack_into("<I", hdr, 108, 0x00401008)  # COMPLEX | TEXTURE | MIPMAP
    return hdr


def _decode_emblem_tile_rgba(data: bytes) -> tuple[np.ndarray, bool]:
    """Return `(rgba_412x292, is_native_tile)` from either a 412x292 tile or legacy 512x256 DDS."""
    w, h = _emblem_dds_dims(data)
    if (w, h) == EMBLEM_TILE_SIZE:
        _, _, px = dds_fmt.decode_dds(data)
        return np.frombuffer(px, np.uint8).reshape(h, w, 4).copy(), True
    if (w, h) == CARD_ATLAS_SIZE:
        _, _, px = dds_fmt.decode_dds(data)
        arr = np.frombuffer(px, np.uint8).reshape(h, w, 4)
        x0, y0, x1, y1 = CARD_SF_BOX
        return _resample_premul_rgba(arr[y0:y1, x0:x1], *EMBLEM_TILE_SIZE), False
    raise ValueError(f"unsupported emblem DDS dimensions {w}x{h}")


def emblem_to_legacy_dds(data: bytes, template: bytes | None = None) -> bytes:
    """Convert a 412x292 emblem tile to legacy 512x256 CARD_SF_BOX DXT5 (legacy 512x256 passes through)."""
    w, h = _emblem_dds_dims(data)
    if (w, h) == CARD_ATLAS_SIZE:
        return data
    tile_rgba, _ = _decode_emblem_tile_rgba(data)
    x0, y0, x1, y1 = CARD_SF_BOX
    out = Image(*CARD_ATLAS_SIZE)
    out.array()[y0:y1, x0:x1] = _resample_premul_rgba(tile_rgba, x1 - x0, y1 - y0)
    return picture_dds(out, template or data[:128])


def _pack_legacy_emblem_atlas(emblems: list[bytes]) -> bytes:
    """Legacy 512x256 1-mip DXT5 atlas for older plugins lacking hud.hires_emblem."""
    legacy = [emblem_to_legacy_dds(d) for d in emblems]
    if len(legacy) == 1:
        return legacy[0]
    atlas_size = 128 + CARD_ATLAS_SIZE[0] * CARD_ATLAS_SIZE[1]
    row_stride = (CARD_ATLAS_SIZE[0] // 4) * 16  # 128 blocks * 16 bytes = 2048
    src_bx, src_by, bw, bh = EMBLEM_BLOCK_SRC
    copy_len = bw * 16
    out = bytearray(atlas_size)
    out[:128] = legacy[0][:128]
    for slot, data in enumerate(legacy):
        if len(data) < atlas_size:
            raise ValueError(f"emblem slot {slot + 1} is {len(data)} bytes, expected at least {atlas_size}")
        dst_bx, dst_by = EMBLEM_SLOTS[slot]
        for r in range(bh):
            src_off = 128 + (src_by + r) * row_stride + src_bx * 16
            dst_off = 128 + (dst_by + r) * row_stride + dst_bx * 16
            out[dst_off : dst_off + copy_len] = data[src_off : src_off + copy_len]
    return bytes(out)


def pack_emblem_atlas(emblems: list[bytes], *, hires: bool | None = None) -> bytes:
    """Pack 1..MAX_EMBLEMS emblem DDS payloads (412x292 tiles or legacy 512x256 canvases) into
    one FORZA_LOGO_UID DXT5 atlas.

    When `hires=True` (or `hires is None` and any input is a 412x292 high-res tile), builds a
    2048 x 1024 DXT5 atlas with a full 12-level premultiplied-alpha mipmap chain (raw DXT5 block
    copy at mip 0 for 412x292 tiles, zero recompression). Otherwise builds a legacy 512x256
    1-mip atlas by raw 4x4 block copy into EMBLEM_SLOTS."""
    if not emblems or len(emblems) > MAX_EMBLEMS:
        raise ValueError(f"expected 1..{MAX_EMBLEMS} emblems, got {len(emblems)}")
    if hires is None:
        hires = any(_emblem_dds_dims(d) == EMBLEM_TILE_SIZE for d in emblems)
    if not hires:
        return _pack_legacy_emblem_atlas(emblems)

    aw, ah = EMBLEM_ATLAS_SIZE
    tw, th = EMBLEM_TILE_SIZE
    tbw, tbh = tw // 4, th // 4  # 103 x 73 DXT5 blocks
    atlas_stride = (aw // 4) * 16  # 512 * 16 = 8192 B/row
    tile_stride = tbw * 16  # 103 * 16 = 1648 B/row
    mip0 = bytearray(aw * ah)
    mip1_rgba = np.zeros((ah // 2, aw // 2, 4), dtype=np.uint8)

    for slot, data in enumerate(emblems):
        tile_rgba, is_native = _decode_emblem_tile_rgba(data)
        dst_bx = CARD_SF_BOX[0] + EMBLEM_SLOT_DX[slot]
        dst_by = CARD_SF_BOX[1] + EMBLEM_SLOT_DY[slot]
        src_blocks = data[128 : 128 + tw * th] if is_native else dds_fmt.encode_dxt5(tile_rgba.tobytes(), tw, th)
        for r in range(tbh):
            src_off = r * tile_stride
            dst_off = (dst_by + r) * atlas_stride + dst_bx * 16
            mip0[dst_off : dst_off + tile_stride] = src_blocks[src_off : src_off + tile_stride]
        sx1, sy1 = dst_bx * 2, dst_by * 2  # mip 1 pixel origin = (slot_x / 2, slot_y / 2)
        mip1_rgba[sy1 : sy1 + th // 2, sx1 : sx1 + tw // 2] = _downsample_premul_2x(tile_rgba)

    levels = [bytes(mip0)]
    cur = mip1_rgba
    for m in range(1, EMBLEM_ATLAS_MIPS):
        levels.append(_encode_dxt5_level(cur))
        if m + 1 < EMBLEM_ATLAS_MIPS:
            cur = _downsample_premul_2x(cur)
    return bytes(_hires_atlas_header(emblems[0][:128])) + b"".join(levels)


def emblem_dds(
    ui: ForzaUI, template: bytes | None = None, game: str | None = None, *, hires: bool = True
) -> tuple[bytes, Image]:
    logo = forza_emblem_logo(ui, game=game)
    img = forza_emblem_tile(logo) if hires else forza_emblem_image(logo)
    return picture_dds(img, template), img


_EMBLEM_TEXTURE_CACHE: dict[tuple, bytes] = {}


def _file_stat_key(path: Path | None) -> tuple[str, int, int, int, int] | None:
    import os

    if path is None:
        return None
    try:
        resolved = Path(path).resolve()
        st = resolved.stat()
        return (os.path.normcase(str(resolved)), st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)
    except OSError:
        return None


def emblem_texture(
    isos: list[Path] | None = None, gui: Path | None = None, game: str | None = None, *, hires: bool = True
) -> bytes:
    """The per-package emblem DDS (compact 412 x 292 DXT5 tile when hires=True, legacy 512 x 256
    when hires=False), derived from FH1's Horizon lockup or FM4's Motorsport 4 lockup."""
    from dsfforza.build.forza_roster import game_discs

    gui = gui or vanilla_file("Install/gui.sp")
    discs = game_discs(isos)
    game_key = (game or "").upper()
    cache_key = (
        _file_stat_key(gui),
        _file_stat_key(discs.get("FH1")),
        _file_stat_key(discs.get("FM4")),
        game_key,
        hires,
    )
    if cache_key[0] is not None and (cache_key[1] is not None or cache_key[2] is not None):
        hit = _EMBLEM_TEXTURE_CACHE.get(cache_key)
        if hit is not None:
            return hit
    with gui.open("rb") as stream:
        template = find_picture(stream, chnk.read_chunk(stream, 0, depth=0), "nissan_370z")
    ui = ForzaUI.of(isos)
    try:
        data = emblem_dds(ui, template, game=game_key or None, hires=hires)[0]
    finally:
        ui.close()
    if cache_key[0] is not None and (cache_key[1] is not None or cache_key[2] is not None):
        if len(_EMBLEM_TEXTURE_CACHE) >= 8:
            _EMBLEM_TEXTURE_CACHE.clear()
        _EMBLEM_TEXTURE_CACHE[cache_key] = data
    return data


def font_texture(fonts: Path, uid: bytes) -> bytes | None:
    """The DDS of texture `uid` in the vehicles_font package of a Fonts.fchunk, or None (the
    vanilla one has no emblem texture; build's and a merged install's have FORZA_LOGO_UID)."""
    with fonts.open("rb") as stream:
        root = chnk.read_chunk(stream, 0)
        _, pk = font_package(root)
        for texc in child(child(pk, "MDXN"), "DRSP").children:
            if texc.tag == "TEXC" and payload(stream, child(texc, "UIDC"))[:8] == uid:
                return payload(stream, child(texc, "DXTC"))
    return None


# --- names: Locale/<language>/global.fchunk and vehicleStats ------------------------------
#
# global.fchunk SPOO/NONR/SLRR: SLRH {u32 count, ...}, SLRC count x {u32 byte
# offset into SLRS, u32 string id} (ids ascending), SLRS UTF-16 strings, each
# 0-terminated. "ID:242768" in Lua is string 242768 ("NISSAN").


_STRINGS_CACHE: dict[tuple[str, int, int], dict[int, str]] = {}


def read_strings(path: Path | None = None) -> dict[int, str]:
    import os

    path = path or vanilla_file("Locale/English/global.fchunk")
    st = path.stat()
    key = (os.path.normcase(str(path.resolve())), st.st_size, st.st_mtime_ns)
    hit = _STRINGS_CACHE.get(key)
    if hit is not None:
        return dict(hit)
    with path.open("rb") as stream:
        root = chnk.read_chunk(stream, 0)
        slrr = child(child(root.entries[0], "NONR"), "SLRR")
        lookup, text = payload(stream, child(slrr, "SLRC")), payload(stream, child(slrr, "SLRS"))
    out: dict[int, str] = {}
    tlen = len(text)
    decoded = text[: tlen & ~1].decode("utf-16-le")
    for offset, sid in struct.iter_unpack("<II", lookup[: len(lookup) & ~7]):
        if (offset & 1) == 0:
            c0 = offset >> 1
            c1 = decoded.find("\0", c0)
            out[sid] = decoded[c0:] if c1 < 0 else decoded[c0:c1]
        else:
            end = offset
            while end + 1 < tlen and text[end : end + 2] != b"\0\0":  # bounded: the last string may lack its 0
                end += 2
            out[sid] = text[offset:end].decode("utf-16-le")
    if len(_STRINGS_CACHE) >= 8:
        _STRINGS_CACHE.clear()
    _STRINGS_CACHE[key] = out
    return dict(out)


# New strings for ported makers and models: IDs from here up (vanilla IDs run
# 36190 to 249144 in global.fchunk and loc.sp), "ID:<n>" in vehicleStats.
FIRST_STRING_ID = 700000
# One-character strings of the 16-bit badge glyphs, GLYPH_STRING_BASE + code
# (= mod_hud.cpp kGlyphStringBase): dsfcars.asi writes "ID:<n>" into the garage
# maker list for a maker with a ManufacturerGlyph, and the renderer draws the
# localised (UTF-16) string, which can hold a code past 0xFF (gui-assets.md,
# "Maker list logos").
GLYPH_STRING_BASE = 900000


def glyph_strings(codes) -> dict[int, str]:
    """{string id: the one-character text} for 16-bit glyph codes."""
    return {GLYPH_STRING_BASE + code: chr(code) for code in codes}


def add_strings(source: Path, out: Path, texts: dict[int, str]) -> dict:
    """Write a copy of a Locale global.fchunk with `texts` (id -> text) added:
    SLRC gains {byte offset, id} rows (kept sorted by id), SLRS the UTF-16
    texts, SLRH its count; the package is appended and the root row retargeted
    (append_patch), so no vanilla byte moves."""
    with source.open("rb") as raw_stream, chnk.mapped_view(raw_stream) as stream:
        root = chnk.read_chunk(stream, 0)
        index = next(i for i, e in enumerate(root.entries) if e.tag == "SPOO")
        spoo = copy.deepcopy(root.entries[index])
        slrr = child(child(spoo, "NONR"), "SLRR")
        head, lookup, text = (bytearray(payload(stream, child(slrr, t))) for t in ("SLRH", "SLRC", "SLRS"))
        data = bytearray(source.read_bytes())
    rows = [struct.unpack_from("<II", lookup, 8 * i) for i in range(len(lookup) // 8)]
    existing = {sid for _, sid in rows}
    for sid, value in sorted(texts.items()):
        if sid in existing:
            raise ValueError(f"string id {sid} already in {source}")
        rows.append((len(text), sid))
        text += value.encode("utf-16-le") + b"\0\0"
    rows.sort(key=lambda r: r[1])
    struct.pack_into("<I", head, 0, len(rows))
    child(slrr, "SLRH").payload = bytes(head)
    child(slrr, "SLRC").payload = b"".join(struct.pack("<II", *r) for r in rows)
    child(slrr, "SLRS").payload = bytes(text)
    data = append_patch(source, data, root, {index: spoo}, [])
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(data)
    return {"strings": len(texts), "total": len(rows)}


def vanilla_stats() -> dict[int, dict]:
    """vehicleStats.lua (decompiled vanilla copy) as {id: {field: value}} (game_data.read_vehiclestats);
    {} when the copy is missing (require_vanilla_stats says so instead)."""
    if not VEHICLE_STATS_LUA.exists():
        return {}
    from dsfforza.game import game_data

    return game_data.read_vehiclestats(VEHICLE_STATS_LUA)


def require_vanilla_stats() -> None:
    """Stop when the decompiled vanilla vehicleStats is missing: without it vanilla_codes finds no
    vanilla maker or model, so every car would get a new badge glyph and name string in place of
    the vanilla badge and plate of a maker DSF has (issue #544). game_data prepare writes it."""
    if not VEHICLE_STATS_LUA.exists():
        raise SystemExit(
            f"{VEHICLE_STATS_LUA} is missing, so the vanilla makers and models can't be told apart from"
            " new ones. Make it with `uv run dsff game_data prepare` (or run install.cmd once), then"
            " run this again."
        )


def vanilla_codes(strings: dict[int, str]) -> tuple[dict, dict]:
    """({MAKE: (Manufacturer code, ManufacturerName)}, {(MAKE, MODEL): (Model code, ModelName)})
    from the vanilla vehicleStats, names upper-cased as the strings are."""
    makes, models = {}, {}
    for fields in vanilla_stats().values():
        try:
            mf_id, mo_id = fields["ManufacturerName"], fields["ModelName"]
            make = strings.get(int(mf_id.split(":")[1]), "").upper()
            model = strings.get(int(mo_id.split(":")[1]), "").upper()
            makes.setdefault(make, (int(fields["Manufacturer"]), mf_id))
            models.setdefault((make, model), (int(fields["Model"]), mo_id))
        except (KeyError, ValueError, IndexError):
            continue
    return makes, models


def _normalize_model_name(text: str) -> str:
    """Fold a model name for stock-plate matching: uppercase, NFD-strip combining
    diacritics, and keep only alphanumeric characters (spacing, punctuation and
    accent differences like 'MURCIÉLAGO LP 670-4 SV' vs 'MURCIÉLAGO LP670-4 SV',
    'CTR YELLOWBIRD' vs 'CTR YELLOW BIRD', 'CORVETTE ZR-1' vs 'CORVETTE ZR1',
    and 'TT RS COUPE' vs 'TT RS COUPÉ' collapse to one key; issue #106)."""
    import unicodedata

    return "".join(
        ch for ch in unicodedata.normalize("NFD", text.upper()) if unicodedata.category(ch) != "Mn" and ch.isalnum()
    )


def normalized_models(models: dict) -> dict[tuple[str, str], tuple[int, str]]:
    """{(MAKE, _normalize_model_name(MODEL)): (Model code, ModelName)} for unambiguous
    entries of `models`. Entries that collide on a normalized key with different
    stock values are omitted so fallback lookup never picks arbitrarily."""
    index: dict[tuple[str, str], tuple[int, str] | None] = {}
    for (make, model), value in models.items():
        norm = _normalize_model_name(model)
        if not norm:
            continue
        key = (make, norm)
        if key not in index:
            index[key] = value
        elif index[key] != value:
            index[key] = None
    return {k: v for k, v in index.items() if v is not None}


def stock_model(
    models: dict,
    make: str,
    text: str | None,
    normalized: dict[tuple[str, str], tuple[int, str]] | None = None,
) -> tuple[int, str] | None:
    """Look up a vanilla `(Model code, ModelName)` under `make`: exact `(make, text)`
    first, then an unambiguous same-maker match via `_normalize_model_name`."""
    if not text:
        return None
    hit = models.get((make, text))
    if hit is not None:
        return hit
    norm = _normalize_model_name(text)
    if not norm:
        return None
    if normalized is None:
        normalized = normalized_models(models)
    return normalized.get((make, norm))


def pretty_model(model: str) -> str:
    """ "SkylineGTR" -> "SKYLINE GTR" (media names run words together)."""
    import re

    return re.sub(r"(?<=[a-z])(?=[A-Z0-9])|(?<=[A-Z])(?=[A-Z][a-z])", " ", model).upper().strip()


_FORZA_CAR_IDS: dict[tuple[str, int, int], dict[str, int]] = {}


def _forza_car_id_map() -> dict[str, int]:
    """Batch-load `{lower(MediaName): Id}` from FH1's gamedb once per file version."""
    import os
    import sqlite3

    db_path = REPO / "out" / "cache" / "fh1" / "gamedb.slt"
    if not db_path.exists():
        return {}
    st = db_path.stat()
    key = (os.path.normcase(str(db_path.resolve())), st.st_size, st.st_mtime_ns)
    hit = _FORZA_CAR_IDS.get(key)
    if hit is not None:
        return hit
    db = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
    try:
        rows = db.execute("SELECT lower(MediaName), Id FROM Data_Car WHERE MediaName IS NOT NULL").fetchall()
    finally:
        db.close()
    mapping: dict[str, int] = {}
    for name, cid in rows:
        mapping.setdefault(name, cid)
    if len(_FORZA_CAR_IDS) >= 4:
        _FORZA_CAR_IDS.clear()
    _FORZA_CAR_IDS[key] = mapping
    return mapping


def forza_car_id(media: str) -> int | None:
    return _forza_car_id_map().get(media.lower())


# --- names and glyph codes for a batch -----------------------------------------------------
#
# vehicleStats Manufacturer and Model are single characters ("%c") of
# vehicles_font, so the code space is one byte: 186 vanilla glyphs, 44 more codes
# used so far (FREE, SPARE, 128..159), at most about 28 more among the control
# codes 1..31 (CONTROL_CODES, untested: the text path may act on them). That
# is about 70 new glyphs per install however the font grows, so badges are
# shared per maker, nameplates per name (all the Mustangs' "MUSTANG" family
# plate when needed), vanilla badges and plates are reused when DSF has the same
# maker or model, and whatever still does not fit gets one shared blank plate
# (the HUD shows the badge alone, not the host's name).

CONTROL_CODES = tuple(c for c in range(1, 32) if c not in (9, 10, 13))
# Forza maker names (List_CarMake, upper-case) that are the same badge in DSF.
MAKE_ALIASES = {
    "SRT": "DODGE",
    "VIPER": "DODGE",
    "VW": "VOLKSWAGEN",
    "MERCEDES": "MERCEDES-BENZ",
    "LANDROVER": "LAND ROVER",
    "GMC TRUCK": "GMC",
    "GMCTRUCK": "GMC",
}


def dsf_make(make: str, model: str = "") -> str:
    """Forza maker -> DSF maker key (upper-case, as DSF's strings). DSF has no
    Mercedes-Benz or Chrysler badge (its SLR is under McLaren, "mercades" in
    Picture1), so those stay their own makers except where DSF files the model
    under another badge: SLR McLaren -> MCLAREN, Range Rover -> RANGE ROVER,
    SRT (Viper) -> DODGE."""
    key = make.upper().strip()
    key = MAKE_ALIASES.get(key.replace(" ", ""), MAKE_ALIASES.get(key, key))
    m = model.upper()
    if key == "MERCEDES-BENZ" and "MCLAREN" in m:
        return "MCLAREN"
    if key == "LAND ROVER" and "RANGE ROVER" in m:
        return "RANGE ROVER"
    return key


def car_texts(cars: list[dict], isos: list[Path] | None = None) -> dict[str, dict]:
    """{media: {make, model, family, year}}: Forza's own names (Data_Car
    DisplayName, List_CarMake, List_FamilyModel via src/dsfforza/formats/forza_strings.py,
    from `isos`, else assets/*.iso, found by title whatever the files are called; an FM4 DLC
    car's from its pack, fm4_dlc.car_names), upper-cased; media-name guesses where a game has
    no entry (its disc or pack is missing)."""
    from dsfforza.build.port_car import make_model

    out = {}
    by_game: dict[str, list[str]] = {}
    for car in cars:
        by_game.setdefault(str(car.get("game", "FH1")).lower(), []).append(car["media"])
    found: dict[str, dict] = {}
    try:
        from dsfforza.formats import forza_strings

        for game, media in by_game.items():
            for other in [game] + [g for g in ("fh1", "fm4") if g != game]:
                missing = [m for m in media if m not in found]
                if not missing:
                    break
                try:
                    names = forza_strings.car_names(other, missing, isos=isos)
                    found.update({k: v for k, v in names.items() if v.get("display")})
                except LookupError:  # that game's disc (or its gamedb) isn't there
                    continue
                except Exception as error:  # noqa: BLE001 - printed; names then come from the media names
                    print(f"warning: {other.upper()} car names: {type(error).__name__}: {error}")
                    continue
        missing = [car["media"] for car in cars if car["media"] not in found]
        if missing:  # FM4 DLC cars: their packs' own names (no disc has their rows)
            from dsfforza.build import fm4_dlc

            try:
                found.update({k: v for k, v in fm4_dlc.car_names(missing, isos).items() if v.get("display")})
            except Exception as error:  # noqa: BLE001 - printed; names then come from the media names
                print(f"warning: FM4 DLC car names: {type(error).__name__}: {error}")
    except ImportError:
        pass
    for car in cars:
        media = car["media"]
        make, model = make_model(media)
        info = found.get(media, {})
        name = (info.get("display") or pretty_model(model)).upper().strip()
        family = (info.get("family") or "").upper().strip()
        out[media] = {
            "make": (info.get("make") or make).upper(),
            "model": name,
            "family": family if family and family != "NONE" else None,
            "year": info.get("year"),
        }
    return out


@dataclass(frozen=True)
class Nameplate:
    """The selected HUD artwork, before the font atlas's lossy DXT5 encoding."""

    source: str
    image: Image

    def cache_key(self) -> tuple:
        img = self.image
        return self.source, img.w, img.h, hashlib.sha256(img.px).hexdigest()


def _plate_artwork(texts, models, font, emblems) -> dict[str, Nameplate]:
    """Stock art keeps its FNTD offsets. Only the full model can match here."""
    norm = normalized_models(models)
    resolved = {}
    for media, t in texts.items():
        maker = t.get("dsf_make") or dsf_make(t["make"], t["model"])
        stock = stock_model(models, maker, t["model"], norm)
        vanilla = vanilla_glyph(*font, stock[0], "plate") if stock and font else None
        if vanilla is not None:
            resolved[media] = Nameplate("vanilla", vanilla)
        elif media in emblems:
            resolved[media] = Nameplate("emblem", emblems[media])
    return resolved


def _source_plates(cars, texts, resolved, isos):
    """Resolve UI lettering before PictureCache lookup. Leave only stroke work for prefetch."""
    faces = {}
    rendered = {}
    for car in cars:
        media = car["media"]
        if media in resolved:
            continue
        game = (car.get("game") or "").upper()
        if game not in faces:
            faces[game] = plate_fonts.xbox_face(game, isos)
        face = faces[game]
        if face is None:
            continue
        model = texts[media]["model"]
        key = game, model
        if key not in rendered:
            rgba = face.render(model, EMBLEM_PLATE_BOX)
            if rgba is None:
                continue
            image = Image.from_array(rgba)
            image.kind = "plate"
            rendered[key] = Nameplate("text", image)
        resolved[media] = rendered[key]
    return faces


def _fill_text_plates(texts, resolved, *, pool=None):
    """Render once per missing name, after the GUI workers have prefetched text."""
    fallback = {}
    for media, t in texts.items():
        if media not in resolved:
            fallback.setdefault(t["model"], []).append(media)
    images = pool.map(nameplate, fallback) if pool else map(nameplate, fallback)
    for medias, image in zip(fallback.values(), images, strict=True):
        image.kind = "plate"
        for media in medias:
            resolved[media] = Nameplate("text", image)


def resolve_nameplates(texts, models, font, emblems, *, cars=(), isos=None, pool=None) -> dict[str, Nameplate]:
    resolved = _plate_artwork(texts, models, font, emblems)
    _source_plates(cars, texts, resolved, isos)
    _fill_text_plates(texts, resolved, pool=pool)
    return resolved


def standalone_nameplates(cars, texts, overrides, logos, *, isos=None, pool=None) -> dict[str, Nameplate]:
    """Package an old or GUI-less build. Source files are optional offline."""
    models, font = {}, None
    if os.environ.get("DSF_GAME_DIR") and VEHICLE_STATS_LUA.is_file():
        try:
            _, models = vanilla_codes(read_strings())
            font = glyph_images()
        except FileNotFoundError:
            pass
    subset = {car["media"]: texts[car["media"]] for car in cars}
    emblems = _collect_emblem_plates(cars, subset, models, normalized_models(models), overrides, logos)
    return resolve_nameplates(subset, models, font, emblems, cars=cars, isos=isos, pool=pool)


def plate_car_key(car: dict) -> str:
    """Bind each snapshot entry to the car from dngvehicles.json, independently of build order."""
    # port_batch writes the lint result after an overlapping GUI build, but
    # before a serial one. It has no bearing on the car's names or artwork.
    inputs = {k: v for k, v in car.items() if k != "lint"}
    return hashlib.sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest()


def write_nameplates(out_dir, cars, texts, resolved, overrides):
    """One deterministic snapshot of the final PNGs for dsfcar.pack, including
    --no-pack-reuse builds. Write before the pipelined packer starts. Neither
    the lossy font atlas nor earlier builds' text caches can supply these."""
    from dsfforza.build import _fs

    index = {}
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        for car in cars:
            m = car["media"]
            plate = resolved[m]
            img = plate.image
            png = xds.png_bytes(img.w, img.h, img.px)
            index[m] = {
                "car": plate_car_key(car),
                "names": texts[m],
                "override": m in overrides,
                "source": plate.source,
                "sha256": hashlib.sha256(png).hexdigest(),
            }
            # ZipInfo's fixed timestamp keeps --verify-pack reproducible.
            archive.writestr(zipfile.ZipInfo(f"{m}.png"), png)
        archive.writestr(zipfile.ZipInfo("index.json"), json.dumps(index))
    _fs.write_atomic(out_dir / "nameplates.zip", buf.getvalue())


def _plate_keys(plates, resolved):
    """A model string can have different artwork, including different games' text faces."""
    emblems = {m: p.image for m, p in resolved.items() if p.source == "emblem"} if resolved else (plates or {})
    images = {m: p.image for m, p in resolved.items()} if resolved else emblems
    return emblems, {m: (img.w, img.h, bytes(img.px)) for m, img in images.items()}


def plan_glyphs(
    cars: list[dict],
    texts: dict[str, dict],
    makes: dict,
    models: dict,
    free: list[int],
    logos,
    *,
    plates: dict[str, Image] | None = None,
    resolved: dict[str, Nameplate] | None = None,
    faces: dict | None = None,
) -> tuple[dict, dict, dict]:
    """Assign Manufacturer/Model codes. Returns ({media: entry fields},
    {code: Image}, notes). `logos(make)` gives the Forza logo Image or None.
    `plates`, when given, maps `media -> Image` for Forza emblem nameplates
    (cars without an entry fall back to `nameplate()`).

    Vanilla badges and plates are reused where DSF has the maker or the model
    under that maker. New badges are one per maker, new plates one per
    name and image. When the codes don't cover every new badge and
    plate: plates fall back to family names (Forza List_FamilyModel) where
    that merges cars, then badges and plates are chosen by the number of cars
    they cover, and two codes become a blank badge and a blank plate for the
    rest (the HUD then shows nothing there, rather than the host's)."""
    entries: dict[str, dict] = {car["media"]: {} for car in cars}
    glyphs: dict[int, Image] = {}
    notes = {
        "badges": {},
        "plates": {},
        "emblem_plates": [],
        "family_plates": [],
        "blank_plate": [],
        "blank_badge": [],
        "no_logo": [],
    }
    emblem_map, signatures = _plate_keys(plates, resolved)
    free = list(free)
    new_makes: dict[str, list[str]] = {}
    for car in cars:
        media, t = car["media"], texts[car["media"]]
        t["dsf_make"] = key = dsf_make(t["make"], t["model"])
        if key in makes:
            entries[media]["Manufacturer"], entries[media]["ManufacturerName"] = makes[key]
        else:
            entries[media]["ManufacturerName"] = key
            new_makes.setdefault(key, []).append(media)
    badge_logos = {}
    for key, media in new_makes.items():
        logo = logos(key) or logos(texts[media[0]]["make"])
        if logo is None:
            notes["no_logo"].append(key)  # a text badge of the name
            logo = maker_badge(key)
        badge_logos[key] = logo
    norm_models = normalized_models(models)
    want: dict[str, str] = {}
    for car in cars:
        media, t = car["media"], texts[car["media"]]
        entries[media]["ModelName"] = t["model"]
        hit = stock_model(models, t["dsf_make"], t["model"], norm_models)
        if hit is not None:
            entries[media]["Model"], entries[media]["ModelName"] = hit
        else:
            want[media] = t["model"]

    def plate_key(media, text):
        # The same model can have several scripts, even under the same maker.
        return text, signatures.get(media, ()) if text == texts[media]["model"] else ()

    def need():
        return len(badge_logos) + len({plate_key(m, text) for m, text in want.items()})

    if need() > len(free):
        # Only the one-byte fallback has a code budget. Keep the full ModelName
        # for the wide HUD even if its one-byte Model must use a family code.
        for media in list(want):
            t = texts[media]
            hit = stock_model(models, t["dsf_make"], t["family"], norm_models)
            if hit is not None:
                entries[media]["Model"] = hit[0]
                del want[media]
                notes["family_plates"].append(media)
        # Family names where several cars share one (most shared first).
        fam_count: dict[str, int] = {}
        for media in want:
            fam = texts[media]["family"]
            if fam:
                fam_count[fam] = fam_count.get(fam, 0) + 1
        for media in sorted(want, key=lambda m: -fam_count.get(texts[m]["family"] or "", 0)):
            if need() <= len(free):
                break
            fam = texts[media]["family"]
            if fam and fam_count.get(fam, 0) > 1 and want[media] != fam:
                want[media] = fam
                notes["family_plates"].append(media)
    plate_cars: dict[tuple, list[str]] = {}
    for media, text in want.items():
        plate_cars.setdefault(plate_key(media, text), []).append(media)
    items = [(len(new_makes[k]), "badge", k) for k in badge_logos] + [
        (len(m), "plate", t) for t, m in plate_cars.items()
    ]
    items.sort(key=lambda i: (-i[0], i[1], i[2]))
    room = len(free)
    if len(items) > room:  # keep a code for each kind of blank that is needed
        room = max(0, len(free) - 1)
        if len({kind for _, kind, _ in items[room:]}) > 1:
            room = max(0, len(free) - 2)
    chosen, rest = items[:room], items[room:]
    games = {c["media"]: (c.get("game") or "").upper() for c in cars}
    for _, kind, key in chosen:
        code = free.pop(0)
        if kind == "badge":
            glyphs[code] = badge_glyph(badge_logos[key])
            notes["badges"][key] = code
            for media in new_makes[key]:
                entries[media]["Manufacturer"] = code
        else:
            text, signature = key
            media = plate_cars[key][0]
            if resolved and text == texts[media]["model"]:
                glyphs[code] = resolved[media].image
            else:
                glyphs[code] = emblem_map[media] if signature else nameplate(text, face=(faces or {}).get(games[media]))
            glyphs[code].kind = "plate"
            notes["plates"][text if text not in notes["plates"] else f"{text} ({media})"] = code
            if signature and media in emblem_map:
                notes["emblem_plates"].extend(plate_cars[key])
            for media in plate_cars[key]:
                entries[media]["Model"] = code
    blanks = {}
    for _, kind, key in rest:
        if kind not in blanks:
            if free:
                blanks[kind] = free.pop(0)
                glyphs[blanks[kind]] = Image(1, 1)
                glyphs[blanks[kind]].kind = kind
            else:  # without a field register.lua would fill in a vanilla one: say blank
                blanks[kind] = BLANK_CODE
            notes[f"blank_{kind}_code"] = blanks[kind]
        for media in new_makes[key] if kind == "badge" else plate_cars[key]:
            entries[media]["Manufacturer" if kind == "badge" else "Model"] = blanks[kind]
            notes[f"blank_{kind}"].append(media)
    notes["codes_left"] = len(free)
    return entries, glyphs, notes


def plan_wide_glyphs(
    cars: list[dict],
    texts: dict[str, dict],
    makes: dict,
    models: dict,
    logos,
    first: int = WIDE_FIRST,
    *,
    plates: dict[str, Image] | None = None,
    resolved: dict[str, Nameplate] | None = None,
) -> tuple[dict, dict, dict]:
    """16-bit codes for dsfcars.asi [hud]: {media: {ManufacturerGlyph,
    ModelGlyph}}, {code: Image}, notes. Run after plan_glyphs (which sets
    texts[media]["dsf_make"]). A car whose maker DSF has keeps the vanilla badge
    (no ManufacturerGlyph), else one new badge per maker from the Forza logo;
    a car whose exact model DSF has keeps the vanilla plate, else its Forza
    emblem script from `plates` (when present) or a typeset plate per name
    (its full name, no family fallback). No budget: codes from `first`
    up, badges then plates, each sorted by name. Manufacturer/Model from
    plan_glyphs stay as the fallback for a game without the plugin."""
    entries: dict[str, dict] = {car["media"]: {} for car in cars}
    glyphs: dict[int, Image] = {}
    notes = {"badges": {}, "plates": {}, "emblem_plates": [], "no_logo": [], "first": first}
    emblem_map, signatures = _plate_keys(plates, resolved)
    badge_cars: dict[str, list[str]] = {}
    plate_groups: dict[tuple, tuple[Image | None, list[str]]] = {}
    norm_models = normalized_models(models)
    for car in cars:
        media, t = car["media"], texts[car["media"]]
        key = t.get("dsf_make") or dsf_make(t["make"], t["model"])
        if key not in makes:
            badge_cars.setdefault(key, []).append(media)
        if stock_model(models, key, t["model"], norm_models) is None:
            emblem = emblem_map.get(media)
            pkey = (t["model"], signatures.get(media, ()))
            if pkey not in plate_groups:
                plate_groups[pkey] = (emblem, [])
            plate_groups[pkey][1].append(media)
    code = first
    for key in sorted(badge_cars):
        logo = logos(key) or logos(texts[badge_cars[key][0]]["make"])
        if logo is None:
            notes["no_logo"].append(key)  # a text badge of the name
            logo = maker_badge(key)
        glyphs[code] = badge_glyph(logo)
        notes["badges"][key] = code
        for media in badge_cars[key]:
            entries[media]["ManufacturerGlyph"] = code
        code += 1
    for (text, _sig), (emblem, medias) in sorted(plate_groups.items(), key=lambda kv: (kv[0][0], kv[1][1][0])):
        glyphs[code] = resolved[medias[0]].image if resolved else (emblem or nameplate(text))
        glyphs[code].kind = "plate"
        note_key = text if text not in notes["plates"] else f"{text} ({medias[0]})"
        notes["plates"][note_key] = code
        if emblem is not None:
            notes["emblem_plates"].extend(medias)
        for media in medias:
            entries[media]["ModelGlyph"] = code
        code += 1
    if code > 0xD800:
        raise ValueError(f"{code - first} wide glyphs run into the UTF-16 surrogate range")
    notes["count"] = code - first
    return entries, glyphs, notes


_PICTURE: dict = {}  # a render process's backdrop and DDS template (_start_render_process)


def _start_render_process(backdrop=None, template: bytes | None = None) -> None:
    """A render process: Idle priority, one BLAS thread (one_blas_thread), the backdrop and template its
    pictures are made on."""
    from dsfforza.build import gentle

    gentle.set_idle()
    one_blas_thread()
    _PICTURE.update(backdrop=backdrop, template=template)


def one_blas_thread():
    """Limit numpy's BLAS to one thread in this process (threadpoolctl; returns the limiter,
    whose restore_original_limits() undoes it). Its default, a thread per logical CPU,
    made Image.resize's matrix products ten times slower at Idle priority or beside the
    render processes (the threads wait for each other's CPU time), for the same result."""
    import numpy  # noqa: F401  (threadpoolctl limits the libraries loaded so far)
    from threadpoolctl import threadpool_limits

    return threadpool_limits(limits=1, user_api="blas")


def finish_picture(image: Image, logo, plate, backdrop: Image, template: bytes | None, png: Path) -> bytes:
    """A car's garage picture from its render (or thumbnail), logo and nameplate: the DXT5
    picture for gui.sp, and its preview written to `png`."""
    picture = compose_picture(image, logo, plate, backdrop)
    dds = picture_dds(picture, template)
    png.parent.mkdir(parents=True, exist_ok=True)
    png.unlink(missing_ok=True)  # maybe a hard link to an earlier build's
    xds.write_png(png, picture.w, picture.h, preview_rgba(picture))
    return dds


def _plate_task(key: tuple):
    """In a render process: a nameplate (text_plate's key)."""
    return _text_plate(*key)


def _logo_task(isos: list[Path] | None, make: str):
    """In a render process: build()'s logos(make), from this process's own ForzaUI."""
    if "ui" not in _PICTURE:
        _PICTURE["ui"] = ForzaUI.of(isos)
    ui = _PICTURE["ui"]
    return logo_image(ui, make.title()) or logo_image(ui, make)


def picture_plate_keys(text: str) -> list[tuple]:
    """The text_plate keys nameplate(text) may draw: the text on one line and,
    for more than one word, the two lines it would split it into."""
    render_h = max(2 * 34, PLATE_RENDER_H)  # nameplate()'s default max_h
    lines = [text]
    words = text.split()
    if len(words) > 1:
        best = min(range(1, len(words)), key=lambda k: abs(len(" ".join(words[:k])) - len(" ".join(words[k:]))))
        lines += [" ".join(words[:best]), " ".join(words[best:])]
    return [(line.upper().translate(TEXT_FOLD), render_h, 0.22) for line in lines]


def _picture_task(archive: Path, spool_id: int, logo, plate, png: Path):
    """In a render process: render_car and finish_picture."""
    image = render_car(archive, spool_id)
    return finish_picture(image, logo, plate, _PICTURE["backdrop"], _PICTURE["template"], png)


_THREAD_RENDER_MAX = 16  # small batches use ThreadPoolExecutor (avoids ~0.8s ProcessPool startup on Windows)


def _picture_task_threaded(archive, spool_id: int, logo, plate, png: Path, backdrop: Image, template: bytes | None):
    """In a render thread: render_car and finish_picture using explicit backdrop/template."""
    image = render_car(archive, spool_id)
    return finish_picture(image, logo, plate, backdrop, template, png)


class _Renders:
    """The garage pictures of the cars build() renders (all, or with `thumbnails` those
    without an FH1 thumbnail; not the `cached` spool IDs) made in `jobs` workers: each
    renders the car and finishes the picture (finish_picture: the DDS returned, the
    preview written). submit() hands them every car at once, its logo and nameplate drawn
    here, so they render while build() draws the HUD's plates. Small batches (<= 16 cars)
    use a ThreadPoolExecutor backed by jobpool slots (ctypes/NumPy/BLAS/PIL release the GIL
    without ProcessPool spawn overhead); larger batches use ProcessPoolExecutor. With jobs 1
    (or a car not foreseen, e.g. an empty thumbnail) build() makes the picture itself."""

    def __init__(
        self,
        archive_of,
        cars: list[dict],
        ui: ForzaUI,
        jobs: int,
        thumbnails: bool = False,
        cached: set | frozenset = frozenset(),
        backdrop: Image | None = None,
        template: bytes | None = None,
    ):
        self.archive_of, self.futures, self.pool = archive_of, {}, None
        self.backdrop, self.template = backdrop, template
        self._threaded = False
        self._slots: list = []
        self.order = []  # the cars (manifest entries) that will need a render
        if jobs > 1:
            car_ids = _forza_car_id_map() if thumbnails else {}
            for car in cars:
                if car["spool_id"] in cached:
                    continue
                car_id = car_ids.get(car["media"].lower()) if thumbnails else None
                if not thumbnails or not car_id or f"thumbnails/thumbnail_{car_id}.xds" not in ui.names:
                    self.order.append(car)
        if len(self.order) > 1:
            from dsfforza.build import jobpool
            from dsfforza.build.port_batch import RENDER_RAM

            wanted = min(jobs, len(self.order))
            if len(self.order) <= _THREAD_RENDER_MAX:
                from concurrent.futures import ThreadPoolExecutor

                slots = jobpool.lease("garage pictures", wanted, RENDER_RAM)
                try:
                    self.pool = ThreadPoolExecutor(max_workers=max(1, len(slots)))
                except BaseException:
                    for slot in slots:
                        slot.release()
                    raise
                self._slots = slots
                self._threaded = True
            else:
                # Each process on a slot of the machine's job pool (src/dsfforza/build/jobpool.py).
                self.pool = jobpool.executor(
                    wanted,
                    "garage pictures",
                    RENDER_RAM,
                    initializer=_start_render_process,
                    initargs=(backdrop, template),
                )

    def prefetch(self, plate_keys, makes, isos) -> tuple[dict, dict]:
        """({text_plate key: plate}, {make: logo or None}) drawn in the render workers
        (text_plate and logos are the same wherever they run); empty without them."""
        if self.pool is None:
            return {}, {}
        plate_keys, makes = list(dict.fromkeys(plate_keys)), list(dict.fromkeys(makes))
        if self._threaded:
            plates = list(self.pool.map(_plate_task, plate_keys)) if plate_keys else []
            return dict(zip(plate_keys, plates, strict=True)), {}
        plates = list(self.pool.map(_plate_task, plate_keys, chunksize=8))
        logos = list(self.pool.map(_logo_task, [isos] * len(makes), makes))
        return dict(zip(plate_keys, plates, strict=True)), dict(zip(makes, logos, strict=True))

    def submit(self, parts, png) -> None:
        """Start every picture: `parts(car)` gives its (logo, nameplate), `png(car)` the
        preview's path."""
        if self.pool is None:
            return
        for car in self.order:
            logo, plate = parts(car)
            if self._threaded:
                self.futures[car["spool_id"]] = self.pool.submit(
                    _picture_task_threaded,
                    self.archive_of(car["spool_id"]),
                    car["spool_id"],
                    logo,
                    plate,
                    png(car),
                    self.backdrop,
                    self.template,
                )
            else:
                self.futures[car["spool_id"]] = self.pool.submit(
                    _picture_task, self.archive_of(car["spool_id"]), car["spool_id"], logo, plate, png(car)
                )

    def picture(self, sid: int) -> bytes | None:
        """The DDS of a submitted car's picture (its preview is written), or None."""
        future = self.futures.pop(sid, None)
        if future is None:
            return None
        return future.result()

    def __enter__(self) -> _Renders:
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def close(self) -> None:
        pool = self.pool
        self.pool = None
        try:
            if pool is not None:
                pool.shutdown(cancel_futures=True)
        finally:
            slots = list(self._slots)
            self._slots.clear()
            for slot in slots:
                slot.release()


def build(*args, **kwargs) -> dict:
    """_build at Idle priority with numpy's BLAS on one thread in this process and the render processes
    (one_blas_thread)."""
    from dsfforza.build import gentle

    gentle.set_idle()
    gentle.apply()
    limits = one_blas_thread()
    try:
        return _build(*args, **kwargs)
    finally:
        limits.restore_original_limits()


def _build(
    manifest: Path,
    out_dir: Path,
    names: dict[str, str] | None = None,
    archive=None,
    gui: Path | None = None,
    fonts: Path | None = None,
    log=print,
    control_codes: bool = False,
    wide_glyphs: bool = False,
    root_limit: int = chnk.ENTRY_LIMIT,
    jobs: int = 1,
    thumbnails: bool = False,
    isos: list[Path] | None = None,
    cache=None,
    on_pictures_ready=None,
) -> dict:
    """Garage pictures, HUD glyphs and dsfcars\\hud.lua for the cars of a
    src/dsfforza/build/port_car.py manifest. Writes out_dir/gui.sp, out_dir/Fonts.fchunk,
    out_dir/hud.lua and a PNG preview per picture. `wide_glyphs` also gives
    every car without a vanilla badge/plate its own 16-bit glyph
    (ManufacturerGlyph/ModelGlyph, drawn by dsfcars.asi [hud]; the one-byte
    Manufacturer/Model plan stays as the fallback). Every car also gets
    GarageEmblem = 1 and Fonts.fchunk the Forza emblem texture: with
    dsfcars.asi the garage card shows the Forza logo instead of the SF disc.
    Every picture is a render of the converted car from the vanilla pictures'
    camera (render_car); `thumbnails` takes FH1's own thumbnail where there is one
    instead (sharper, but at eye level and mirrored: gui-assets.md, "Camera").
    `jobs` > 1 renders in that many processes (render_car is the slow step; each
    render is the same either way). `isos`: the build's Forza disc images (logos,
    names; found by title), default assets/'s; FH1's missing is not an error.
    `archive`: the ported archive the renders read (default: the manifest's name with .sp),
    or a function of the cars it will render that returns {spool ID: archive}
    (port_batch.Shards, when the cars don't fit in one archive).
    `cache` (src/dsfforza/build/pack_reuse.py's PictureCache): a car's picture and
    preview from an earlier build when its inputs are the same (get), else made and
    handed to it (put)."""
    import json

    data = json.loads(Path(manifest).read_text())
    if not callable(archive):
        archive = Path(archive or Path(manifest).with_suffix(".sp"))
    names = names or {}
    strings = read_strings()
    makes, models = vanilla_codes(strings)
    used_codes = set()
    for fields in vanilla_stats().values():
        for key in ("Manufacturer", "Model"):
            if fields.get(key, "").isdigit():
                used_codes.add(int(fields[key]))
    pool = FREE_CODES + SPARE_CODES + UNTESTED_CODES + (CONTROL_CODES if control_codes else ())
    if wide_glyphs:  # the plugin's slot codes must stay free
        pool = tuple(c for c in pool if c not in HUD_SLOT_CODES)
    free = [c for c in pool if c not in used_codes]
    ui = ForzaUI.of(isos)
    gui = gui or vanilla_file("Install/gui.sp")
    fonts = fonts or vanilla_file("media/Fonts.fchunk")
    backdrop = vanilla_backdrop(gui, jobs=jobs)
    with gui.open("rb") as stream:
        template = find_picture(stream, chnk.read_chunk(stream, 0, depth=0), "nissan_370z")
    texts = car_texts(data["cars"], isos)
    for media, text in names.items():
        if media in texts:
            texts[media]["model"] = text.upper()
    logo_cache: dict = {}
    if cache is not None:  # nameplates and logos an earlier build made (pack_reuse.PictureCache.images)
        for key, image in cache.images().items():
            kind, *rest = json.loads(key)
            if kind == "plate":
                _TEXT_PLATES[tuple(rest)] = image
            elif kind == "logo":
                logo_cache[rest[0]] = image

    def logos(make: str):
        if make not in logo_cache:
            logo_cache[make] = logo_image(ui, make.title()) or logo_image(ui, make)
        return logo_cache[make]

    for t in texts.values():  # plan_glyphs sets the same; the pictures' logos need it first
        t["dsf_make"] = dsf_make(t["make"], t["model"])
    font_sheet, font_records = glyph_images(fonts)
    norm_models = normalized_models(models)
    emblem_plates = _collect_emblem_plates(data["cars"], texts, models, norm_models, names, logos, jobs=jobs)
    resolved = _plate_artwork(texts, models, (font_sheet, font_records), emblem_plates)
    faces = _source_plates(data["cars"], texts, resolved, isos)
    plate_digests = {m: plate.cache_key() for m, plate in resolved.items()}

    def _cache_inputs(media: str) -> dict:
        return {"text": texts[media], "thumbnails": thumbnails, "plate": plate_digests.get(media, "text")}

    cached = {}
    if cache is not None:
        for car in data["cars"]:
            hit = cache.get(car, _cache_inputs(car["media"]))
            if hit is not None:
                cached[car["spool_id"]] = hit

    def parts(car: dict):
        """The picture's badge and plate: the glyphs the HUD shows with dsfcars.asi
        (compose_picture), the vanilla badge of a maker DSF has, else badge_glyph of the Forza
        logo (plan_wide_glyphs); the vanilla plate of a model DSF has, else the Forza emblem
        script when available, else nameplate()."""
        media = car["media"]
        t = texts[media]
        key = t["dsf_make"]
        badge = vanilla_glyph(font_sheet, font_records, makes[key][0], "badge") if key in makes else None
        if badge is None:
            badge = badge_glyph(logos(key) or logos(t["make"]) or maker_badge(key))
        return badge, resolved[media].image

    def preview_path(car: dict) -> Path:
        return out_dir / f"dsfforza_{car['media'].lower()}.png"

    if callable(archive):  # {spool ID: archive} of the cars it will render (port_batch.Shards)
        where = archive([c for c in data["cars"] if c["spool_id"] not in cached])
        archive_of = where.__getitem__
    else:
        archive_of = lambda _sid: archive  # noqa: E731 - the one archive of every car
    with _Renders(archive_of, data["cars"], ui, jobs, thumbnails, set(cached), backdrop, template) as renders:
        # The pictures' nameplates and the logos, drawn in the render processes first.
        wanted = [
            k
            for media, t in texts.items()
            if media not in resolved
            for k in picture_plate_keys(t["model"])
            if k not in _TEXT_PLATES
        ]
        logo_makes = [m for t in texts.values() for m in (t["dsf_make"], t["make"]) if m not in logo_cache]
        plates, found = renders.prefetch(wanted, logo_makes, isos)
        _TEXT_PLATES.update(plates)
        logo_cache.update(found)
        _fill_text_plates(texts, resolved)
        out_dir.mkdir(parents=True, exist_ok=True)
        renders.submit(parts, preview_path)  # they render while the plates below are drawn
        planned, glyphs, notes = plan_glyphs(
            data["cars"], texts, makes, models, free, logos, resolved=resolved, faces=faces
        )
        pictures, hud, report = {}, {}, {"_codes": notes}
        # Names whose nameplate would lose characters (glyph_strokes has no strokes for them).
        undrawn = {
            text: missing
            for t in texts.values()
            for text in (t["model"], t.get("family") or "", t.get("dsf_make") or "")
            if (missing := missing_glyphs(text))
        }
        if undrawn:
            report["_undrawn_characters"] = undrawn
            log(f"warning: the nameplate font has no strokes for {''.join(sorted(set(''.join(undrawn.values()))))!r}")
        if wide_glyphs:
            wide, wide_glyph_images, report["_wide_codes"] = plan_wide_glyphs(
                data["cars"], texts, makes, models, logos, resolved=resolved
            )
            for media, fields in wide.items():
                planned[media].update(fields)
            glyphs.update(wide_glyph_images)
        game_counts: dict[str, int] = {}
        for car in data["cars"]:
            gname = (car.get("game") or "FM4").upper()
            game_counts[gname] = game_counts.get(gname, 0) + 1
        emblem_games = sorted(game_counts, key=lambda gname: (-game_counts[gname], gname))[:MAX_EMBLEMS]
        emblem_slots = {gname: idx + 1 for idx, gname in enumerate(emblem_games)}
        for car in data["cars"]:
            media, sid = car["media"], car["spool_id"]
            car_emblem_slot = emblem_slots.get((car.get("game") or "FM4").upper(), 1)
            t = texts[media]
            model_text = t["model"]
            entry = dict(planned[media])
            name = f"dsfforza_{media.lower()}"
            plate_source = resolved[media].source
            if sid in cached:  # the same picture as an earlier build's (pack_reuse.PictureCache)
                dds, preview, source = cached[sid]
                pictures[name] = dds
                entry["Picture1"] = name
                entry[EMBLEM_FIELD] = car_emblem_slot
                hud[sid] = entry
                out_dir.mkdir(parents=True, exist_ok=True)
                target = out_dir / f"{name}.png"
                target.unlink(missing_ok=True)  # maybe a hard link to an earlier build's
                target.write_bytes(preview)
                report[media] = {
                    "spool_id": sid,
                    "picture": name,
                    "picture_source": source,
                    "plate_source": plate_source,
                    **entry,
                }
                wide_text = "".join(f", {k} {entry[k]:#x}" for k in ("ManufacturerGlyph", "ModelGlyph") if k in entry)
                log(
                    f"{sid} {media}: picture {name} ({source}, unchanged), Manufacturer {entry.get('Manufacturer')}, "
                    f"Model {entry.get('Model')} ({model_text}){wide_text}"
                )
                continue
            # Picture: a render of the converted car (or, with thumbnails, Forza's own).
            dds, source = renders.picture(sid), "render"
            if dds is None:
                car_id = forza_car_id(media) if thumbnails else None
                image = forza_car_image(ui, car_id) if car_id else None
                source = "FH1 thumbnail"
                if image is None:
                    image, source = render_car(archive_of(sid), sid), "render"
                dds = finish_picture(image, *parts(car), backdrop, template, preview_path(car))
            pictures[name] = dds
            entry["Picture1"] = name
            entry[EMBLEM_FIELD] = car_emblem_slot  # Forza/Horizon logo on the garage card (dsfcars.asi)
            hud[sid] = entry
            if cache is not None:
                cache.put(car, _cache_inputs(media), pictures[name], source)
            report[media] = {
                "spool_id": sid,
                "picture": name,
                "picture_source": source,
                "plate_source": plate_source,
                **entry,
            }
            wide_text = "".join(f", {k} {entry[k]:#x}" for k in ("ManufacturerGlyph", "ModelGlyph") if k in entry)
            log(
                f"{sid} {media}: picture {name} ({source}), Manufacturer {entry.get('Manufacturer')}, "
                f"Model {entry.get('Model')} ({model_text}){wide_text}"
            )
    write_nameplates(out_dir, data["cars"], texts, resolved, names)
    images: dict[str, object] | None = None
    if cache is not None or on_pictures_ready is not None:
        images = {json.dumps(["plate", *key]): image for key, image in _TEXT_PLATES.items()}
        images.update({json.dumps(["logo", make]): image for make, image in logo_cache.items()})
        if cache is not None:
            cache.keep_images(images)
    if on_pictures_ready is not None:
        import inspect

        params = inspect.signature(on_pictures_ready).parameters
        accepts_arg = any(
            p.kind
            in (
                inspect.Parameter.POSITIONAL_ONLY,
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
                inspect.Parameter.VAR_POSITIONAL,
            )
            for p in params.values()
        )
        if accepts_arg:
            on_pictures_ready(dict(images or {}))
        else:
            on_pictures_ready()
    emblem_parts = [emblem_dds(ui, template, game=gname, hires=True) for gname in (emblem_games or ["FM4"])]
    emblem = pack_emblem_atlas([part[0] for part in emblem_parts], hires=True)
    w_emb, h_emb, px_emb = dds_fmt.decode_dds(emblem)
    ui.close()
    out_dir.mkdir(parents=True, exist_ok=True)
    xds.write_png(out_dir / "garage_emblem.png", w_emb, h_emb, px_emb)
    report["_gui"] = add_pictures(gui, out_dir / "gui.sp", pictures, root_limit=root_limit)
    # Fonts.fchunk: new glyphs, plus the garage card emblem texture (always).
    font_sheets: list[Image] = []
    report["_fonts"] = add_glyphs(
        fonts, out_dir / "Fonts.fchunk", glyphs, {FORZA_LOGO_UID: emblem}, sheet_out=font_sheets
    )
    sheet = font_sheets[0] if font_sheets else glyph_images(out_dir / "Fonts.fchunk")[0]
    xds.write_png(out_dir / "vehicles_font.png", sheet.w, sheet.h, sheet.px)
    # Plain-text maker and model names don't show in the garage: give them new
    # string IDs in copies of every installed language's global.fchunk (the
    # English text for all of them).
    plain = sorted(
        {
            v
            for e in hud.values()
            for k, v in e.items()
            if k in ("ManufacturerName", "ModelName") and isinstance(v, str) and not v.startswith("ID:")
        }
    )
    string_ids = {text: FIRST_STRING_ID + n for n, text in enumerate(plain)}
    for e in hud.values():
        for k in ("ManufacturerName", "ModelName"):
            if e.get(k) in string_ids:
                e[k] = f"ID:{string_ids[e[k]]}"
    new_strings = {sid: text for text, sid in string_ids.items()}
    if wide_glyphs:  # the maker list's badges (dsfcars.asi): one string per 16-bit badge
        new_strings.update(glyph_strings(report["_wide_codes"]["badges"].values()))
    report["_strings"] = write_locales(out_dir, new_strings)
    write_hud_lua(out_dir / "hud.lua", hud)
    (out_dir / "gui-assets.json").write_text(json.dumps(report, indent=1, default=str))
    return report


def write_locales(out_dir: Path, texts: dict[int, str]) -> dict:
    """Copies of every installed language's global.fchunk with `texts` added
    (the same text in all of them)."""
    report = {}
    if not texts:
        return report
    locale = game_paths.game_dir() / "Locale"
    languages = sorted(p.name for p in locale.iterdir() if (p / "global.fchunk").exists()) if locale.exists() else []
    for lang in languages:
        report[lang] = add_strings(
            vanilla_file(f"Locale/{lang}/global.fchunk"), out_dir / "Locale" / lang / "global.fchunk", texts
        )
    return report


def write_hud_lua(path: Path, hud: dict[int, dict]) -> None:
    from dsfforza.build import car_gui

    text = car_gui.format_hud_lua(
        [
            "-- Generated by tools/gui_assets.py; vehicleStats overrides per ported car.",
            "-- Picture1 needs the gui.sp copy, new Manufacturer/Model codes the Fonts.fchunk copy;",
            "-- ManufacturerGlyph/ModelGlyph (16-bit codes) also need dsfcars.asi [hud];",
            "-- GarageEmblem = 1 (Forza logo on the garage card) needs it and the Fonts.fchunk copy.",
        ],
        hud,
    )
    path.write_text(text, encoding="utf-8", newline="\n")


def glyph_test(out_dir: Path, ids: list[int], plates: int = 400, badges: int = 40, fonts: Path | None = None) -> dict:
    fonts = fonts or vanilla_file("media/Fonts.fchunk")
    """A stress test for 16-bit codes: a Fonts.fchunk copy with `badges`
    numbered badges ("B1".."Bn") and `plates` numbered nameplates ("P1"
    ..) on extra pages, and a hud.lua giving the cars `ids` codes spread over
    them, last ones first (so the farthest pages are used)."""

    def label(text: str, height: int) -> Image:
        # Per-character renders pasted side by side: hundreds of labels in seconds.
        chars = [text_plate(ch, height) if ch != " " else Image(height // 3, height) for ch in text]
        out = Image(sum(c.w for c in chars) - 8 * (len(chars) - 1), height)
        x = 0
        for c in chars:
            out.paste(c, x, 0)
            x += c.w - 8
        return out

    glyphs: dict[int, Image] = {}
    for n in range(badges):
        g = label(f"B{n + 1}", 40).fit(*BADGE_BOX)
        g.kind = "badge"
        glyphs[WIDE_FIRST + n] = g
    for n in range(plates):
        g = label(f"P{n + 1}", 40).fit(98, 34)
        g.kind = "plate"
        glyphs[WIDE_FIRST + badges + n] = g
    out_dir.mkdir(parents=True, exist_ok=True)
    report = add_glyphs(fonts, out_dir / "Fonts.fchunk", glyphs)
    sheet, records = glyph_images(out_dir / "Fonts.fchunk")
    xds.write_png(out_dir / "vehicles_font.png", sheet.w, sheet.h, sheet.px)
    hud = {}
    for i, sid in enumerate(ids):
        b, p = badges - 1 - (i % badges), plates - 1 - i * max(1, plates // max(1, len(ids)))
        hud[sid] = {"ManufacturerGlyph": WIDE_FIRST + b, "ModelGlyph": WIDE_FIRST + badges + p % plates}
        report.setdefault("cars", {})[str(sid)] = {
            "badge": f"B{b + 1}",
            "plate": f"P{p % plates + 1}",
            "plate_page": records[WIDE_FIRST + badges + p % plates][9],
        }
    write_hud_lua(out_dir / "hud.lua", hud)
    report.pop("glyphs", None)
    (out_dir / "glyph-test.json").write_text(__import__("json").dumps(report, indent=1))
    return report


def _coverage_heatmap(coverage: np.ndarray, panel: tuple[int, int, int, int] = PANEL) -> bytes:
    """RGBA heatmap of per-pixel unmasked observation counts inside `panel`:
    black=0 (unseen), red=1, orange=2, yellow=3..4, green=5..9, cyan=10..49, blue=50+."""
    h, w = coverage.shape
    x0, y0, x1, y1 = panel
    out = np.zeros((h, w, 4), np.uint8)
    sub = coverage[y0:y1, x0:x1]
    rgb = np.full((*sub.shape, 3), (40, 80, 220), np.uint8)
    for limit, colour in (
        (50, (40, 180, 220)),
        (10, (60, 200, 60)),
        (5, (240, 220, 40)),
        (3, (255, 140, 0)),
        (2, (220, 30, 30)),
        (1, (20, 20, 20)),
    ):
        rgb[sub < limit] = colour
    out[y0:y1, x0:x1, :3] = rgb
    out[y0:y1, x0:x1, 3] = 255
    return out.tobytes()


def _cmd_backdrop(args) -> None:
    import json

    from dsfforza.build import gentle

    gentle.set_idle()
    gentle.apply()
    img, cov = vanilla_backdrop_with_coverage(args.gui, rebuild=args.rebuild, jobs=args.jobs, cache_dir=args.cache_dir)
    x0, y0, x1, y1 = PANEL
    regions = {
        "panel": (x0, y0, x1, y1),
        "left_x_lt_140": (x0, y0, 140, y1),
        "text_area_0_68_138_190": (max(x0, 0), 68, 138, 190),
        "right_x_ge_140": (140, y0, x1, y1),
    }
    report: dict = {}
    for label, (rx0, ry0, rx1, ry1) in regions.items():
        sub = cov[ry0:ry1, rx0:rx1]
        tot = int(sub.size)
        report[label] = {
            "pixels": tot,
            "zero": int((sub == 0).sum()),
            "ge_1": int((sub >= 1).sum()),
            "ge_1_pct": round(100.0 * float((sub >= 1).mean()), 2),
            "ge_3": int((sub >= 3).sum()),
            "ge_3_pct": round(100.0 * float((sub >= 3).mean()), 2),
            "median_obs": float(np.median(sub)),
        }
    print(json.dumps(report, indent=1))
    if args.out is not None:
        args.out.mkdir(parents=True, exist_ok=True)
        xds.write_png(args.out / "backdrop.png", img.w, img.h, img.px)
        unseen = img.array().copy()
        known = cov[y0:y1, x0:x1] >= BACKDROP_MIN_OBS
        unseen[y0:y1, x0:x1, :3] = np.where(known[..., None], unseen[y0:y1, x0:x1, :3], (255, 0, 255))
        unseen[y0:y1, x0:x1, 3] = 255
        xds.write_png(args.out / "backdrop-unseen.png", img.w, img.h, unseen.tobytes())
        xds.write_png(args.out / "coverage-heatmap.png", img.w, img.h, _coverage_heatmap(cov))


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build", help="pictures, HUD glyphs and hud.lua for a port_car manifest")
    b.add_argument("manifest", type=Path, help="<out>.json from src/dsfforza/build/port_car.py")
    b.add_argument("--out", type=Path, default=Path("out/gui"))
    b.add_argument("--archive", type=Path, help="the ported archive (default: manifest with .sp)")
    b.add_argument(
        "--install-lua",
        action="store_true",
        help="also write hud.lua to tools/game/lua/dsfcars/hud.lua (register.lua applies it; "
        "only with the matching gui.sp and Fonts.fchunk copies installed)",
    )
    b.add_argument(
        "--control-codes",
        action="store_true",
        help="also use glyph codes 1..31 (except tab/newline/return; untested in game)",
    )
    b.add_argument(
        "--name",
        action="append",
        default=[],
        metavar="MEDIA=TEXT",
        help='model name for the nameplate, e.g. NIS_SkylineGTR_93="SKYLINE GT-R"',
    )
    b.add_argument(
        "--wide-glyphs",
        action="store_true",
        help="every car its own badge/plate as 16-bit glyphs on extra font pages "
        "(ManufacturerGlyph/ModelGlyph; needs dsfcars.asi [hud], else the one-byte codes show)",
    )
    b.add_argument(
        "--root-limit",
        type=int,
        default=chnk.ENTRY_LIMIT,
        help=f"gui.sp root entries before pictures share a SPOI (default {chnk.ENTRY_LIMIT}, the vanilla "
        "CHNK reader; dsfcars.asi [archive] lifts it, e.g. 16384: one SPOI per picture)",
    )
    b.add_argument("--jobs", type=int, default=1, help="processes for the car renders (default 1)")
    b.add_argument(
        "--iso", type=Path, action="append", help="Forza disc images, any file names (default: assets/*.iso)"
    )
    b.add_argument(
        "--fh1-thumbnails",
        action="store_true",
        help="FH1's own thumbnail where there is one instead of the render (eye level, mirrored)",
    )
    c = sub.add_parser("camera", help="measure the vanilla pictures' camera (or FH1 thumbnails') against renders")
    c.add_argument("--cars", default="", help="comma-separated vanilla picture names / media names (default: all)")
    c.add_argument("--thumbnails", type=Path, metavar="MANIFEST", help="fit the FH1 thumbnails of these ported cars")
    t = sub.add_parser("glyphtest", help="16-bit glyph stress test: numbered badges and plates, hud.lua for IDs")
    t.add_argument("--out", type=Path, default=Path("out/hud/glyphtest"))
    t.add_argument("--ids", required=True, help="comma-separated vehicle IDs (registered ports)")
    t.add_argument("--plates", type=int, default=400)
    t.add_argument("--badges", type=int, default=40)
    e = sub.add_parser("extract", help="a gui.sp picture as PNG")
    e.add_argument("name")
    e.add_argument("png", type=Path)
    e.add_argument("--gui", type=Path, default=None)
    tn = sub.add_parser("tone", help="tone of garage pictures' cars: vanilla picture next to a built one")
    tn.add_argument(
        "pairs",
        nargs="+",
        metavar="VANILLA=PORTED",
        help="vanilla picture name = picture name in --gui, e.g. chevrolet_volt=dsfforza_che_volt_11",
    )
    tn.add_argument("--gui", type=Path, required=True, help="a built gui.sp")
    ly = sub.add_parser("layout", help="measure the vanilla pictures' badge and plate cells and the badge box")
    ly.add_argument("--cars", default="", help="comma-separated vanilla picture names (default: all, about 10 min)")
    bd = sub.add_parser("backdrop", help="recover the vanilla garage backdrop and print per-region coverage")
    bd.add_argument("--out", type=Path, default=None, help="write backdrop, unseen-mask and heatmap PNGs here")
    bd.add_argument("--gui", type=Path, default=None)
    bd.add_argument("--rebuild", action="store_true", help="ignore cache and recompute from the 142 vanilla pictures")
    bd.add_argument("--jobs", type=int, default=None, help="worker processes for silhouette fitting")
    bd.add_argument("--cache-dir", type=Path, default=None, help="override cache directory")
    s = sub.add_parser("strings", help="search Locale global.fchunk strings")
    s.add_argument("pattern")
    args = parser.parse_args(argv)
    if args.cmd == "build":
        names = dict(n.split("=", 1) for n in args.name)
        build(
            args.manifest,
            args.out,
            names,
            args.archive,
            control_codes=args.control_codes,
            wide_glyphs=args.wide_glyphs,
            root_limit=args.root_limit,
            jobs=args.jobs,
            thumbnails=args.fh1_thumbnails,
            isos=args.iso,
        )
        if args.install_lua:
            target = REPO / "tools" / "game" / "lua" / "dsfcars" / "hud.lua"
            target.write_text((args.out / "hud.lua").read_text(encoding="utf-8"), encoding="utf-8", newline="\n")
            print(f"installed {target}")
    elif args.cmd == "camera":
        fit_cameras(args.thumbnails, [c for c in args.cars.split(",") if c])
    elif args.cmd == "glyphtest":
        report = glyph_test(args.out, [int(i) for i in args.ids.split(",") if i], args.plates, args.badges)
        print(__import__("json").dumps(report, indent=1))
    elif args.cmd == "extract":
        args.gui = args.gui or vanilla_file("Install/gui.sp")
        with args.gui.open("rb") as stream:
            dds = find_picture(stream, chnk.read_chunk(stream, 0), args.name)
        if dds is None:
            raise SystemExit(f"{args.name}: not in {args.gui}")
        w, h, px = dds_fmt.decode_dds(dds)
        xds.write_png(args.png, w, h, px)
    elif args.cmd == "layout":
        import json

        from dsfforza.build import gentle, jobpool

        gentle.set_idle()
        gentle.apply()
        with jobpool.acquire("gui_assets layout"):
            result = measure_layout([n for n in args.cars.split(",") if n] or None)
        print(json.dumps(result, indent=1))
    elif args.cmd == "backdrop":
        _cmd_backdrop(args)
    elif args.cmd == "tone":
        vanilla_gui = vanilla_file("Install/gui.sp")
        backdrop = vanilla_backdrop(vanilla_gui)
        print(f"{'':40s} " + " ".join(f"{k:>6s}" for k in TONE_KEYS))
        for pair in args.pairs:
            vanilla_name, ported_name = pair.split("=", 1)
            for gui, name in ((vanilla_gui, vanilla_name), (args.gui, ported_name)):
                img = read_picture(gui, name)
                if img is None:
                    print(f"{name:40s} not in {gui}")
                    continue
                t = picture_tone(img, backdrop)
                print(f"{name:40s} " + " ".join(f"{t[k]:6.3f}" for k in TONE_KEYS))
    else:
        import re

        for sid, text in read_strings().items():
            if re.search(args.pattern, text, re.I):
                print(sid, text)


if __name__ == "__main__":
    sys.exit(main())
