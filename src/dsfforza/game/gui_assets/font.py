"""Read and extend the vehicles_font glyph records and texture pages."""

from __future__ import annotations

import copy
import struct
from pathlib import Path

from dsfforza.formats import chnk, xds
from dsfforza.formats import dds as dds_fmt
from dsfforza.formats.vehicle_mesh import child, payload

from .image import Image
from .layout import CELL, glyph_y
from .tables import append_patch, vanilla_file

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
