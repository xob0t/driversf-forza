"""Generate garage card emblems and pack their atlas."""

from __future__ import annotations

import math
import struct
from pathlib import Path

import numpy as np

from dsfforza.formats import chnk
from dsfforza.formats import dds as dds_fmt
from dsfforza.game.game_data import EMBLEM_SOURCES, emblem_cache_path

from .image import Image
from .lettering import maker_badge
from .picture import picture_dds
from .sources import ForzaUI, _file_stat_key
from .tables import find_picture, vanilla_file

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
    EMBLEM_SOURCES["FM4"][1],
    "UI4/Splash/FM_Splash_Logo.xds",
    "UI4/Common/Forza_Logo3.xds",
)
FM4_EMBLEM_PATH = FM4_EMBLEM_PATHS[0]
# FH1: media/ui/textures/Horizon.zip E3/E3LargeLogo.xds (1000x300 DXT5, cropped 878x249 official
# "FM | FORZA / HORIZON" lockup), fallback BigshotWatermark.xds (560x200, cropped 507x144),
# then Textures.zip Forza_Logo_PhotoMode.xds (256x71) and Footer_HorizonLogo.xds (256x64).
# Read strictly from FH1's disc (never FM4's fallback zip).
FH1_HORIZON_EMBLEM_PATHS = (EMBLEM_SOURCES["FH1"][1], "Logos/BigshotWatermark.xds")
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


def forza_emblem_logo(ui: ForzaUI, game: str | None = None, *, require_artwork: bool = False) -> Image:
    """The game's official full-title emblem with alpha: FH1's high-res Forza Horizon lockup from
    FH1's Horizon.zip (`E3/E3LargeLogo.xds`, cropped 878x249, with fallbacks to BigshotWatermark /
    Textures.zip PhotoMode / Footer_HorizonLogo), or FM4's uncompressed RGBA Forza Motorsport 4
    lockup (`UI4/Logos/Forza/FM4_Logo.xds` 410x193, with fallbacks to FM_Splash_Logo / Forza_Logo3).
    Standalone previews can use a text badge. DDS builds require artwork."""
    title = "FH1" if (game or "").upper() == "FH1" else "FM4"
    found = _read_fh1_emblem(ui) if title == "FH1" else _read_fm4_emblem(ui)
    if found is None:
        if require_artwork:
            raise ValueError(
                f"Missing {title} garage emblem ({EMBLEM_SOURCES[title][1]}). "
                f"Run 'uv run dsff game_data prepare' with the {title} disc and copy "
                f"out/db/{emblem_cache_path(title).name} to the cache-only build."
            )
        return maker_badge("HORIZON" if title == "FH1" else "FORZA")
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
    """Unified high-res 412 x 292 emblem tile (4x CARD_SF_BOX) for all titles: aspect-fitted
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
    logo = forza_emblem_logo(ui, game=game, require_artwork=True)
    img = forza_emblem_tile(logo) if hires else forza_emblem_image(logo)
    return picture_dds(img, template), img


_EMBLEM_TEXTURE_CACHE: dict[tuple, bytes] = {}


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
        _file_stat_key(discs.get("FH1") or emblem_cache_path("FH1")),
        _file_stat_key(discs.get("FM4") or emblem_cache_path("FM4")),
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
