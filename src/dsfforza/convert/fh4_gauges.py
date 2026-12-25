"""FH4 printed instrument markings and live DG2 gear displays on DSF's Volt digital dial path.

Static markings use the first flat-backed image under a separate reading layer,
cross-checked against the shipped capture. Live DG2_LCD gear islands composite
literal XAML layers and the decoded .vfont glyphs onto a 7-cell R,1-6 column
with disjoint 4x4 BC3 block rows for DSF's gear channel (6, 0). Neither path
copies capture pixels. See research/fh4-digital-gauges.md.
"""

from __future__ import annotations

import copy
import functools
import math
import re
import struct
import zipfile
from dataclasses import dataclass, replace
from pathlib import Path
from xml.etree import ElementTree as ET

import numpy as np

from dsfforza.convert import dash_shader, digital_dash
from dsfforza.convert.damage.parts import part_components_arrays
from dsfforza.convert.fh4_gauge_layers import _over, native_crop
from dsfforza.formats import carbin

_PAGE = (1280, 720)  # FH4 root Canvas
_SIZE = dash_shader.SIZE  # existing 512-square digital atlas, no resizing
_UI = "{http://schemas.microsoft.com/winfx/2006/xaml/presentation}"
_X = "{http://schemas.microsoft.com/winfx/2006/xaml}"
_NAME = f"{_X}Name"
_LOCAL = "{clr-namespace:ForzaUI}"
_GEAR_CHARS = digital_dash.GEAR_CHARS  # R123456: DSF FUN_00891896 gear / 7
_GEAR_STEP = np.float32(1.0 / 7.0)  # float32(1/7) at Driver.exe 0x00891896
_DG2_FAMILY = "DG2_LCD"
_DG2_VFONT = "DG2_LCD-BOLD.vfont"
# Max vertical glyph extent below Canvas.Top across all 5 FH4 DG .vfont files
# (DG4_PF_Ronda_Seven.vfont: ascent 1.375 - min_y -0.253 = 1.628 em; min top is +0.011 em).
_DG_MAX_BOT_EM = 1.63
_DG_MAX_OVERHANG_EM = 0.5  # max |x| - 0.5 - advance across DG1..DG5 glyphs
_STYLE_REF = re.compile(r"StaticResource\s+([^}]+)")
_TARGET_REF = re.compile(r"StaticResource\s+([^}]+)")


@dataclass(frozen=True)
class _Glyph:
    advance: float
    triangles: np.ndarray


@dataclass(frozen=True)
class _Font:
    family: str
    ascent: float
    glyphs: dict[str, _Glyph]
    pairs: set[str]


def _read_vfont_glyph(page: bytes, offset: int, code: int, vertices: int, indices: int) -> tuple[np.ndarray, int]:
    start = offset + 12
    end = start + 8 * vertices + 2 * indices
    if end > len(page) or indices % 3 or struct.unpack_from("<III", page, offset) != (code, vertices, indices):
        raise ValueError("Invalid glyph page record")
    points = np.frombuffer(page, "<f2", vertices * 4, start).reshape(-1, 4)
    faces = np.frombuffer(page, "<u2", indices, start + 8 * vertices).reshape(-1, 3)
    if not np.isfinite(points).all() or (faces >= vertices).any():
        raise ValueError("Invalid glyph geometry")
    return points[faces].astype(float), end


def read_vfont(header: bytes, page: bytes) -> _Font:
    """Read FH4's single-page .vfont/.vfont0 layout (research/fh4-digital-gauges.md)."""
    if len(header) < 196:
        raise ValueError("Short font header")
    count, pairs, pages, chunks = struct.unpack_from("<4H", header, 128)
    (ascent,) = struct.unpack_from("<f", header, 144)
    end = 196 + count * 28
    if (pages, chunks) != (1, 1) or not count or len(header) != end + 12 * (pairs + 1):
        raise ValueError("Unsupported font directory")
    if struct.unpack_from("<III", header, len(header) - 12) != (count, len(page), count):
        raise ValueError("Invalid page trailer")
    family = header[:128].partition(b"\0")[0].decode("ascii")
    if not family or not math.isfinite(ascent) or ascent <= 0:
        raise ValueError("Invalid family or ascent")
    glyphs: dict[str, _Glyph] = {}
    cursor = 0
    for pos in range(196, end, 28):
        code, advance, nv, ni, offset = struct.unpack_from("<IfHHI", header, pos)
        if offset != cursor or chr(code) in glyphs or not math.isfinite(advance) or advance < 0:
            raise ValueError("Invalid glyph directory entry")
        triangles, cursor = _read_vfont_glyph(page, offset, code, nv, ni)
        glyphs[chr(code)] = _Glyph(advance, triangles)
    if cursor != len(page):
        raise ValueError("Unexpected glyph page tail")
    kern = {chr(a) + chr(b) for a, b, _ in struct.iter_unpack("<IIf", header[end:-12])}
    return _Font(family, ascent, glyphs, kern)


@functools.lru_cache(maxsize=4)
def _load_dg2_font(fonts_zip: Path) -> _Font | None:
    if not fonts_zip.is_file():
        return None
    try:
        with zipfile.ZipFile(fonts_zip) as fz:
            font = read_vfont(fz.read(_DG2_VFONT), fz.read(_DG2_VFONT + "0"))
    except (OSError, KeyError, ValueError, struct.error, zipfile.BadZipFile):
        return None
    return font if font.family == _DG2_FAMILY else None


def _dg2_glyph_xy(
    font: _Font,
    char: str,
    *,
    left: float,
    top: float,
    width: float,
    size: float,
    align: str,
    scale_x: float,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Return (canvas_x, canvas_y, v) per triangle for one linear-positive DG2 glyph."""
    if (
        font.family != _DG2_FAMILY
        or len(char) != 1
        or char not in font.glyphs
        or not all(math.isfinite(val) for val in (left, top, width, size, scale_x))
        or width <= 0
        or size <= 0
        or scale_x <= 0
    ):
        raise ValueError("Expected one DG2 glyph and finite positive metrics")
    glyph = font.glyphs[char]
    remaining = width - size * glyph.advance
    # Local Canvas pen rounding verified to 1 byte on Center (FER_575_02, FER_599GTO_11,
    # FER_355Berlinetta_94) and Right (FER_F430Scuderia_07, MAS_MC12_04, MAS_MC12_HE_04).
    pen = {"Center": round(remaining / 2.0), "Right": round(remaining)}[align]
    centre = width / 2.0
    baseline = top + size * font.ascent
    x, y, u, v = np.moveaxis(glyph.triangles, -1, 0)
    if np.any(u != 0) or np.any(x <= 0):
        raise ValueError("Only linear positive DG2 triangles supported")
    # Origin (-0.5, 0) from 0x5c8f520; local pen rounded before ScaleX about block centre.
    canvas_x = left + centre + scale_x * (pen - centre + size * (x - 0.5))
    canvas_y = baseline - size * y
    return canvas_x, canvas_y, v


def _dg2_coverage(
    font: _Font,
    char: str,
    crop: tuple[int, int, int, int],
    *,
    left: float,
    top: float,
    width: float,
    size: float,
    align: str,
    scale_x: float,
    opacity: float,
    scale: float,
) -> np.ndarray:
    """Evaluate FH4's linear DG2 .vfont VS (0x5b0fbc0) and PS (0x56c9970) with AAtweak=(1,0.5,1,1)."""
    if not (math.isfinite(opacity) and 0 <= opacity <= 1 and math.isfinite(scale) and scale > 0):
        raise ValueError("Expected finite valid opacity and positive scale")
    canvas_x, canvas_y, v = _dg2_glyph_xy(
        font, char, left=left, top=top, width=width, size=size, align=align, scale_x=scale_x
    )
    x0, y0, x1, y1 = crop
    result = np.zeros((y1 - y0, x1 - x0))
    for ti in range(len(v)):
        xy = np.stack((canvas_x[ti], canvas_y[ti]), axis=-1) * scale - (x0, y0)
        lo_x, lo_y = np.maximum(0, np.floor(xy.min(0))).astype(int)
        hi_x, hi_y = np.minimum(result.shape[::-1], np.ceil(xy.max(0))).astype(int)
        if lo_x >= hi_x or lo_y >= hi_y:
            continue
        basis = xy[:2] - xy[2]
        if np.linalg.det(basis) == 0:
            continue
        yy, xx = np.mgrid[lo_y:hi_y, lo_x:hi_x]
        inv = np.linalg.inv(basis)
        weights = (np.stack((xx, yy), axis=-1) + 0.5 - xy[2]) @ inv
        inside = (weights >= 0).all(axis=-1) & (weights.sum(axis=-1) <= 1)
        delta = v[ti, :2] - v[ti, 2]
        length = np.linalg.norm(inv @ delta)
        dist = weights @ delta + v[ti, 2]
        alpha = np.clip(0.5 + dist / length, 0.0, 1.0) if length else (dist > 0)
        dst = result[lo_y:hi_y, lo_x:hi_x]
        dst += inside * opacity * alpha * (1.0 - dst)
    return result


def _swatch(ns, data, encoding):
    bundle = ns["Bundle"]()
    bundle.deserialize(ns["BinaryStream"](data))
    blob = bundle.blobs[ns["Tag"].TXCB][0]
    header = blob.metadata[ns["Tag"].TXCH].stream.read()
    w, h = struct.unpack_from("<II", header, 24)
    if struct.unpack_from("<I", header, 64)[0] != encoding or struct.unpack_from("<I", header, 40)[0]:
        raise ValueError("unsupported gauge swatch")
    channels = 4 if encoding == 13 else 1  # literal UI RGBA8 or capture red plane
    if not w or not h or struct.unpack_from("<I", header, 76)[0] != w * h * channels:
        raise ValueError("invalid gauge swatch level")
    return np.frombuffer(blob.stream.read(), np.uint8, w * h * channels).reshape(h, w, channels)


def _mask(triangles, w, h):
    """Union at texel centres, preserving gaps and either winding."""
    mask = np.zeros((h, w), bool)
    for tri in triangles:
        a, b, c = tri
        if (b[0] - a[0]) * (c[1] - a[1]) == (b[1] - a[1]) * (c[0] - a[0]):
            continue
        x, y = np.floor(tri.min(0)).astype(int)
        right, bottom = np.ceil(tri.max(0)).astype(int)
        x, y = max(0, x), max(0, y)
        right, bottom = min(w, right), min(h, bottom)
        if x >= right or y >= bottom:
            continue
        u, v = np.arange(x, right) + 0.5, np.arange(y, bottom)[:, None] + 0.5
        edges = [(q[0] - p[0]) * (v - p[1]) - (q[1] - p[1]) * (u - p[0]) for p, q in ((a, b), (b, c), (c, a))]
        mask[y:bottom, x:right] |= np.logical_and.reduce([e >= 0 for e in edges]) | np.logical_and.reduce(
            [e <= 0 for e in edges]
        )
    return mask


def _single_ink(rgb, backing):
    """Every byte triple must be possible from one foreground over the declared base.

    Intersect coverage intervals implied by nearest-byte rounding in each
    channel. Neither colour is fitted. Keep the actual pixels unchanged.
    """
    colours = rgb.reshape(-1, 3).astype(float)
    base = np.asarray(backing)
    ink = colours[colours[:, 0].argmax()]
    delta = ink - base
    if delta[0] <= 0 or colours[:, 0].min() != base[0]:
        return False
    if np.any(colours[:, delta == 0] != base[delta == 0]):
        return False
    varying = delta != 0
    scale = delta[varying]
    coverage = (colours[:, varying] - base[varying]) / scale
    half = 0.5 / abs(scale)
    low = np.maximum(0, (coverage - half).max(1))
    high = np.minimum(1, (coverage + half).min(1))
    return np.all(low <= high)


def _matches(rgb, triangles, capture, origin):
    """Compare only whole blocks on the mesh with no downsampling ambiguity."""
    step = _PAGE[0] // capture.shape[1]
    h, w = rgb.shape[:2]
    x, y = origin
    observed = capture[y // step : (y + h) // step, x // step : (x + w) // step]
    red = rgb[:, :, 0]

    def blocks(selection):
        return selection.reshape(h // step, step, w // step, step).all((1, 3))

    inside = blocks(_mask(triangles, w, h))
    ink = inside & blocks(red == red.max())
    base = inside & blocks(red == red.min())
    return ink.any() and (observed[ink] == red.max()).all() and (observed[base] == red.min()).any()


def _reading(node):
    if node is None:
        return False
    if node.tag == f"{_LOCAL}FastTextBlock":
        return node.get("Text", "").startswith("{Binding ")
    # A separate rotating pointer. Never freeze a keyframe onto the dial.
    if node.tag != _UI + "Image" or len(node) != 1 or "RenderTransformOrigin" not in node.attrib:
        return False
    rotation = node.find(f"{_UI}Image.RenderTransform/{_UI}TransformGroup/{_UI}RotateTransform")
    angle = float(rotation.get("Angle", 0)) if rotation is not None else 0
    return math.isfinite(angle) and angle != 0


def panel(page, resolve, capture, xy, triangles):
    """One native-size, BC3-aligned static island with a border for bilinear sampling."""
    pts = xy[triangles]
    lo = np.floor((pts.min((0, 1)) - 1) / 4).astype(int) * 4
    hi = np.ceil((pts.max((0, 1)) + 1) / 4).astype(int) * 4
    if (lo < 0).any() or (hi > _PAGE).any() or (hi - lo > _SIZE).any():
        return None
    prefix = native_crop(page, (*lo, *hi), resolve)
    if len(prefix.images) != 1 or prefix.backing is None or not _reading(prefix.stop):
        return None
    if not _single_ink(prefix.rgb, prefix.backing) or not _matches(prefix.rgb, pts - lo, capture, lo):
        return None
    return prefix.rgb, lo, prefix.images[0]


def _xaml_colour(value: str | None) -> tuple[int, int, int] | None:
    if value == "Black":
        return (0, 0, 0)
    if value == "White":
        return (255, 255, 255)
    if value and len(value) == 9 and value.startswith("#FF"):
        try:
            r, g, b = bytes.fromhex(value[3:])
        except ValueError:
            return None
        else:
            return r, g, b
    return None


def _opacity_ends_zero(track: ET.Element) -> bool:
    """True when an uncontrolled Opacity animation ends at steady-state 0."""
    prop = track.get("Storyboard.TargetProperty", "")
    if prop != "(UIElement.Opacity)":
        return True
    keyframes = [k for k in track if "KeyFrame" in k.tag]
    if not keyframes:
        to_val = track.get("To")
        return to_val is not None and float(to_val) == 0.0
    last_val = keyframes[-1].get("Value")
    return last_val is not None and float(last_val) == 0.0


def _page_context(page: ET.Element):
    styles: dict[str, dict[str, str]] = {}
    for style in page.findall(f".//{_UI}Style"):
        key = style.get(f"{_X}Key")
        if key:
            styles[key] = {s.get("Property", ""): s.get("Value", "") for s in style.findall(f"{_UI}Setter")}
    controlled_sbs = set()
    for ctrl in page.findall(f".//{_LOCAL}StoryboardController"):
        if match := _TARGET_REF.search(ctrl.get("Target", "")):
            controlled_sbs.add(match.group(1).strip())
    all_targets = {v for e in page.iter() for k, v in e.items() if k.endswith("TargetName")}
    active_zero_targets: set[str] = set()
    geom_props: dict[str, set[str]] = {}
    for sb in page.findall(f".//{_UI}Storyboard"):
        is_controlled = sb.get(f"{_X}Key", "") in controlled_sbs
        for e in sb.iter():
            target = next((v for k, v in e.items() if k.endswith("TargetName")), None)
            if target is None:
                continue
            prop = e.get("Storyboard.TargetProperty", "")
            if prop not in ("(UIElement.Opacity)", "(UIElement.Visibility)"):
                geom_props.setdefault(target, set()).add(prop)
            if is_controlled or not _opacity_ends_zero(e):
                active_zero_targets.add(target)
    return styles, all_targets, active_zero_targets, set(geom_props), geom_props


def _gear_cells_layout(ymin_s: float, ymax_s: float, oy: int) -> list[tuple[int, int, int]] | None:
    """Return 7 (row_i, block_row_start, block_row_end) tuples if all 4x4 BC3 block rows are disjoint."""
    used: set[int] = set()
    cells: list[tuple[int, int, int]] = []
    for i in range(len(_GEAR_CHARS)):
        dv = float(np.float32(i) * _GEAR_STEP) * _SIZE
        row_i = round(dv)
        # +/-1 texel covers bilinear (0.5), f16 UV quantization (<=0.25) and sub-texel shift.
        lo = (ymin_s - oy) + dv - 1.0
        hi = (ymax_s - oy) + dv + 1.0
        b0 = math.floor(lo) // 4
        b1 = (math.ceil(hi) + 3) // 4
        if b0 < 0 or b1 > _SIZE // 4:
            return None
        blocks = set(range(b0, b1))
        if used & blocks:
            return None
        used |= blocks
        cells.append((row_i, b0 * 4, b1 * 4))
    return cells


def _rotated_image_outside(node: ET.Element, rx: float, ry: float, rw: float, rh: float, box) -> bool:
    """True if a rotated/translated Image stays strictly outside native crop `box` for any angle."""
    rto = node.get("RenderTransformOrigin")
    rt = node.find(f"{_UI}Image.RenderTransform")
    if not rto or rt is None or len(node) != 1 or not all(math.isfinite(v) for v in (rx, ry, rw, rh)):
        return False
    parts = rto.split(",")
    if len(parts) != 2:
        return False
    ox_f, oy_f = float(parts[0]), float(parts[1])
    if not (math.isfinite(ox_f) and math.isfinite(oy_f)):
        return False
    tx, ty = 0.0, 0.0
    saw_translate = False
    for el in rt.iter():
        etag = el.tag.split("}")[-1]
        if etag == "TranslateTransform":
            dx, dy = float(el.get("X", 0)), float(el.get("Y", 0))
            if not (math.isfinite(dx) and math.isfinite(dy)):
                return False
            tx += dx
            ty += dy
            if dx != 0.0 or dy != 0.0:
                saw_translate = True
        elif etag == "RotateTransform":
            if saw_translate or float(el.get("CenterX", 0)) != 0.0 or float(el.get("CenterY", 0)) != 0.0:
                return False
        elif etag == "ScaleTransform":
            if (
                float(el.get("ScaleX", 1)) != 1.0
                or float(el.get("ScaleY", 1)) != 1.0
                or float(el.get("CenterX", 0)) != 0.0
                or float(el.get("CenterY", 0)) != 0.0
            ):
                return False
        elif etag == "SkewTransform":
            if any(float(v) != 0.0 for v in el.attrib.values()):
                return False
        elif etag not in ("Image.RenderTransform", "TransformGroup"):
            return False
    px, py = rx + ox_f * rw, ry + oy_f * rh
    rad = max(math.hypot(cx - px, cy - py) for cx, cy in ((rx, ry), (rx + rw, ry), (rx, ry + rh), (rx + rw, ry + rh)))
    nx0, ny0, nx1, ny1 = box
    return px + tx + rad <= nx0 or px + tx - rad >= nx1 or py + ty + rad <= ny0 or py + ty - rad >= ny1


def _is_centre_origin(value: str | None) -> bool:
    if not value:
        return False
    parts = value.split(",")
    if len(parts) != 2:
        return False
    return float(parts[0]) == 0.5 and float(parts[1]) == 0.5


def _text_outside_crop(
    left: float,
    top: float,
    w: float,
    sz: float,
    align: str,
    sx: float,
    skew_x: float,
    box_n: tuple[int, int, int, int],
    *,
    rto_centre: bool,
) -> bool:
    """True when an un-rotated FastTextBlock cannot reach `box_n` regardless of string length."""
    if abs(skew_x) >= 89.0:
        return False
    nx0, ny0, nx1, ny1 = box_n
    if top >= ny1 or top + sz * _DG_MAX_BOT_EM <= ny0:
        return True
    if (sx != 1.0 or skew_x != 0.0) and not rto_centre:
        return False
    mid_x = left + w / 2.0
    bx0, bx1 = mid_x - w * sx / 2.0, mid_x + w * sx / 2.0
    # Horizontal shear from SkewTransform(AngleX) over vertical extent <= sz * _DG_MAX_BOT_EM.
    pad_x = _DG_MAX_OVERHANG_EM * sz * sx + abs(math.tan(math.radians(skew_x))) * sz * _DG_MAX_BOT_EM
    if align == "Right" and bx1 + pad_x <= nx0:
        return True
    return align == "Left" and bx0 - pad_x >= nx1


def _text_node_outside_crop(node: ET.Element, px: float, py: float, st: _GearEvalState) -> bool:
    st_props = _resolve_text_style(node, st)
    if st_props is None:
        return False
    align = node.get("TextAlignment") or st_props.get("TextAlignment") or "Left"
    rto = node.get("RenderTransformOrigin") or st_props.get("RenderTransformOrigin")
    left = px + float(node.get("Canvas.Left", 0))
    top = py + float(node.get("Canvas.Top", 0))
    w = float(node.get("Width", 0))
    sz = float(node.get("FontSize", st_props.get("FontSize", 0)))
    sx, skew_x, other = _text_transform(node)
    if other or not all(math.isfinite(v) for v in (left, top, w, sz, sx, skew_x)) or w <= 0 or sz <= 0 or sx <= 0:
        return False
    return _text_outside_crop(left, top, w, sz, align, sx, skew_x, st.box_n, rto_centre=_is_centre_origin(rto))


def _subtree_outside_crop(node: ET.Element, px: float, py: float, st: _GearEvalState) -> bool:
    """True if every drawable element in `node`'s subtree is strictly outside `st.box_n`."""
    tag = node.tag.split("}")[-1]
    name = node.get(_NAME, tag)
    if tag in {"StoryboardController", "VisualStateManager.VisualStateGroups"}:
        return True
    if name in st.geom_targets:
        return False
    nx0, ny0, nx1, ny1 = st.box_n
    if tag == "Canvas":
        if node.get("ClipToBounds", "False") == "True":
            return False
        if any("." in c.tag.split("}")[-1] and not c.tag.endswith("VisualStateGroups") for c in node):
            return False
        cx, cy = float(node.get("Canvas.Left", 0)), float(node.get("Canvas.Top", 0))
        if not (math.isfinite(cx) and math.isfinite(cy)):
            return False
        if node.get("Background", "Transparent") != "Transparent":
            cw, ch = float(node.get("Width", 0)), float(node.get("Height", 0))
            if not (math.isfinite(cw) and math.isfinite(ch)):
                return False
            if px + cx < nx1 and px + cx + cw > nx0 and py + cy < ny1 and py + cy + ch > ny0:
                return False
        return all(_subtree_outside_crop(child, px + cx, py + cy, st) for child in node)
    if tag in ("Rectangle", "Image"):
        rx, ry = px + float(node.get("Canvas.Left", 0)), py + float(node.get("Canvas.Top", 0))
        rw, rh = float(node.get("Width", 0)), float(node.get("Height", 0))
        if not all(math.isfinite(v) for v in (rx, ry, rw, rh)):
            return False
        if len(node):
            return tag == "Image" and _rotated_image_outside(node, rx, ry, rw, rh, st.box_n)
        return rx + rw <= nx0 or rx >= nx1 or ry + rh <= ny0 or ry >= ny1
    return tag == "FastTextBlock" and _text_node_outside_crop(node, px, py, st)


def _resolve_text_style(node: ET.Element, st: _GearEvalState) -> dict[str, str] | None:
    if "Style" not in node.attrib:
        return {}
    match = _STYLE_REF.search(node.attrib["Style"])
    if match is None:
        return None
    key = match.group(1).strip()
    return st.styles.get(key)


def _text_transform(node: ET.Element) -> tuple[float, float, bool]:
    """Return (scale_x, skew_x, has_other_transform) for a FastTextBlock."""
    sx, skew_x, other = 1.0, 0.0, False
    rt = node.find(f"{_LOCAL}FastTextBlock.RenderTransform")
    if rt is None:
        return sx, skew_x, other
    for el in rt.iter():
        tag = el.tag.split("}")[-1]
        if tag == "ScaleTransform":
            sx = float(el.get("ScaleX", 1.0))
            if (
                float(el.get("ScaleY", 1.0)) != 1.0
                or float(el.get("CenterX", 0.0)) != 0.0
                or float(el.get("CenterY", 0.0)) != 0.0
            ):
                other = True
        elif tag == "SkewTransform":
            skew_x = float(el.get("AngleX", 0.0))
            if (
                float(el.get("AngleY", 0.0)) != 0.0
                or float(el.get("CenterX", 0.0)) != 0.0
                or float(el.get("CenterY", 0.0)) != 0.0
            ):
                other = True
        elif tag in ("RotateTransform", "TranslateTransform"):
            if any(float(v) != 0.0 for v in el.attrib.values()):
                other = True
        elif tag not in ("FastTextBlock.RenderTransform", "TransformGroup"):
            other = True
    return sx, skew_x, other


@dataclass
class _GearEvalState:
    crop_s: tuple[int, int, int, int]
    box_n: tuple[int, int, int, int]
    scale: float
    font: _Font
    styles: dict[str, dict[str, str]]
    all_targets: set[str]
    controlled_targets: set[str]
    geom_targets: set[str]
    geom_props: dict[str, set[str]]
    resolve: object
    gear_char: str
    rgb: np.ndarray | None = None
    gear_blocks: list[tuple[float, float, float, float, str, float]] | None = None

    def __post_init__(self):
        self.gear_blocks = []


_RECT_PAINT_CHILDREN = frozenset({f"{_UI}Rectangle.Fill", f"{_UI}Rectangle.OpacityMask"})
_RECT_X_PROPS = ("(ScaleTransform.ScaleX)", "(TranslateTransform.X)")
_RECT_Y_PROPS = ("(ScaleTransform.ScaleY)", "(TranslateTransform.Y)")


def _rect_render_transform(rt: ET.Element) -> tuple[float, float, float, float] | None:
    """Return (sx, sy, tx, ty) for an axis-aligned scale/translate RenderTransform, else None."""
    sx, sy, tx, ty = 1.0, 1.0, 0.0, 0.0
    for el in rt.iter():
        etag = el.tag.split("}")[-1]
        if etag == "ScaleTransform":
            if float(el.get("CenterX", 0)) != 0.0 or float(el.get("CenterY", 0)) != 0.0:
                return None
            sx *= float(el.get("ScaleX", 1))
            sy *= float(el.get("ScaleY", 1))
        elif etag == "TranslateTransform":
            tx += float(el.get("X", 0))
            ty += float(el.get("Y", 0))
        elif etag in ("RotateTransform", "SkewTransform"):
            if any(float(v) != 0.0 for v in el.attrib.values()):
                return None
        elif etag not in ("Rectangle.RenderTransform", "TransformGroup"):
            return None
    if not all(math.isfinite(v) for v in (sx, sy, tx, ty)):
        return None
    return sx, sy, tx, ty


def _rect_outside_crop(
    node: ET.Element, rx: float, ry: float, rw: float, rh: float, name: str, st: _GearEvalState
) -> bool:
    """True when a Rectangle cannot reach `st.box_n`, accounting for RenderTransform and Storyboards."""
    nx0, ny0, nx1, ny1 = st.box_n
    props = st.geom_props.get(name, ())
    rt = None
    for child in node:
        if child.tag == f"{_UI}Rectangle.RenderTransform":
            if rt is not None:
                return False
            rt = child
        elif child.tag not in _RECT_PAINT_CHILDREN:
            return False
    if "Stroke" in node.attrib:
        return False
    if rt is None and not props:
        return rx + rw <= nx0 or rx >= nx1 or ry + rh <= ny0 or ry >= ny1
    vals = _rect_render_transform(rt) if rt is not None else (1.0, 1.0, 0.0, 0.0)
    if vals is None:
        return False
    sx, sy, tx, ty = vals
    if not props:
        if sx == 1.0 and sy == 1.0:
            return rx + tx + rw <= nx0 or rx + tx >= nx1 or ry + ty + rh <= ny0 or ry + ty >= ny1
        if sy == 1.0 and ty == 0.0 and (ry + rh <= ny0 or ry >= ny1):
            return True
        return sx == 1.0 and tx == 0.0 and (rx + rw <= nx0 or rx >= nx1)
    if sy == 1.0 and ty == 0.0 and all(p.endswith(_RECT_X_PROPS) for p in props):
        return ry + rh <= ny0 or ry >= ny1
    if sx == 1.0 and tx == 0.0 and all(p.endswith(_RECT_Y_PROPS) for p in props):
        return rx + rw <= nx0 or rx >= nx1
    return False


def _eval_rect(node: ET.Element, px: float, py: float, name: str, op: float, st: _GearEvalState) -> bool:
    nx0, ny0, nx1, ny1 = st.box_n
    ox, oy, x_end, y_end = st.crop_s
    rx, ry = px + float(node.get("Canvas.Left", 0)), py + float(node.get("Canvas.Top", 0))
    rw, rh = float(node.get("Width", 0)), float(node.get("Height", 0))
    if not all(math.isfinite(v) for v in (rx, ry, rw, rh)):
        return False
    if _rect_outside_crop(node, rx, ry, rw, rh, name, st):
        return True
    if name in st.all_targets or len(node):
        return False
    ex0, ey0, ex1, ey1 = max(nx0, rx), max(ny0, ry), min(nx1, rx + rw), min(ny1, ry + rh)
    if ex0 >= ex1 or ey0 >= ey1:
        return True
    col = _xaml_colour(node.get("Fill"))
    if col is None:
        return False
    if op == 1.0 and (ex0, ey0, ex1, ey1) == st.box_n:
        st.rgb = np.full((y_end - oy, x_end - ox, 3), col, np.uint8)
        return True
    if st.rgb is None:
        return False
    se = [v * st.scale for v in (ex0, ey0, ex1, ey1)]
    if any(abs(v - round(v)) > 1e-6 for v in se):
        return False
    ix0, iy0, ix1, iy1 = (int(round(v)) for v in se)
    _over(st.rgb[iy0 - oy : iy1 - oy, ix0 - ox : ix1 - ox], np.array((*col, 255), np.uint8), op)
    return True


def _eval_image(node: ET.Element, px: float, py: float, name: str, op: float, st: _GearEvalState) -> bool:
    nx0, ny0, nx1, ny1 = st.box_n
    ox, oy, x_end, y_end = st.crop_s
    rx, ry = px + float(node.get("Canvas.Left", 0)), py + float(node.get("Canvas.Top", 0))
    rw, rh = float(node.get("Width", 0)), float(node.get("Height", 0))
    if not all(math.isfinite(v) for v in (rx, ry, rw, rh)):
        return False
    if len(node):
        props = st.geom_props.get(name, ())
        if any(not p.endswith("(RotateTransform.Angle)") for p in props):
            return False
        return _rotated_image_outside(node, rx, ry, rw, rh, st.box_n)
    if name in st.geom_targets:
        return False
    ex0, ey0, ex1, ey1 = max(nx0, rx), max(ny0, ry), min(nx1, rx + rw), min(ny1, ry + rh)
    if ex0 >= ex1 or ey0 >= ey1:
        return True
    if name in st.all_targets or node.get("Stretch") != "Fill" or st.rgb is None:
        return False
    img = st.resolve(node.attrib["Source"])
    if img.dtype != np.uint8 or img.shape != (rh, rw, 4) or not rx.is_integer() or not ry.is_integer():
        return False
    ix0, iy0, ix1, iy1 = int(ex0), int(ey0), int(ex1), int(ey1)
    src = img[iy0 - int(ry) : iy1 - int(ry), ix0 - int(rx) : ix1 - int(rx)]
    if st.scale == 1.0:
        _over(st.rgb[iy0 - ny0 : iy1 - ny0, ix0 - nx0 : ix1 - nx0], src, op)
    else:
        nat = np.repeat(np.repeat(st.rgb, 2, axis=0), 2, axis=1)
        _over(nat[iy0 - ny0 : iy1 - ny0, ix0 - nx0 : ix1 - nx0], src, op)
        st.rgb[:] = np.rint(nat.reshape(y_end - oy, 2, x_end - ox, 2, 3).mean((1, 3))).astype(np.uint8)
    return True


def _eval_text(node: ET.Element, px: float, py: float, name: str, op: float, st: _GearEvalState) -> bool:
    st_props = _resolve_text_style(node, st)
    if st_props is None or st_props.get("Visibility", "Visible") != "Visible":
        return False
    ff = node.get("FontFamily") or st_props.get("FontFamily")
    align = node.get("TextAlignment") or st_props.get("TextAlignment") or "Left"
    fg = _xaml_colour(node.get("Foreground") or st_props.get("Foreground"))
    rto = node.get("RenderTransformOrigin") or st_props.get("RenderTransformOrigin")
    left = px + float(node.get("Canvas.Left", 0))
    top = py + float(node.get("Canvas.Top", 0))
    w = float(node.get("Width", 0))
    sz = float(node.get("FontSize", st_props.get("FontSize", 0)))
    sx, skew_x, other = _text_transform(node)
    if not all(math.isfinite(v) for v in (left, top, w, sz, sx, skew_x)) or w <= 0 or sz <= 0 or sx <= 0:
        return False
    rto_centre = _is_centre_origin(rto)
    if (
        name not in st.geom_targets
        and not other
        and _text_outside_crop(left, top, w, sz, align, sx, skew_x, st.box_n, rto_centre=rto_centre)
    ):
        return True
    if name in st.all_targets or other or skew_x != 0.0 or (sx != 1.0 and not rto_centre):
        return False
    if ff != _DG2_FAMILY or fg is None or st.rgb is None or align not in ("Center", "Right"):
        return False
    text = node.get("Text", "")
    if text == "{Binding Gear}":
        st.gear_blocks.append((left, top, w, sz, align, sx))
        ch = st.gear_char
    elif len(text) == 1 and text in st.font.glyphs:
        ch = text
    else:
        return False
    cov = _dg2_coverage(
        st.font,
        ch,
        st.crop_s,
        left=left,
        top=top,
        width=w,
        size=sz,
        align=align,
        scale_x=sx,
        opacity=op,
        scale=st.scale,
    )
    st.rgb[:] = np.rint(st.rgb * (1.0 - cov[..., None]) + np.array(fg, float) * cov[..., None]).astype(np.uint8)
    return True


def _eval_node(node: ET.Element, root: ET.Element, px: float, py: float, st: _GearEvalState) -> bool:
    tag = node.tag.split("}")[-1]
    name = node.get(_NAME, tag)
    if tag == "StoryboardController":
        return True
    if tag == "VisualStateManager.VisualStateGroups":
        return not any(
            e.tag not in {_UI + "VisualState", _UI + "VisualStateGroup"} or e.attrib.keys() - {_NAME}
            for e in node.iter()
            if e is not node
        )
    if tag == "Canvas":
        return _eval_canvas(node, root, px, py, name, st)
    if "Visibility" in node.attrib and node.attrib["Visibility"] != "Visible":
        return _subtree_outside_crop(node, px, py, st)
    op = float(node.get("Opacity", 1))
    if not (math.isfinite(op) and 0 <= op <= 1):
        return False
    if op == 0.0 and name not in st.controlled_targets:
        return True
    if tag == "Rectangle":
        return _eval_rect(node, px, py, name, op, st)
    if tag == "Image":
        return _eval_image(node, px, py, name, op, st)
    if tag == "FastTextBlock":
        return _eval_text(node, px, py, name, op, st)
    return False


def _eval_canvas(node: ET.Element, root: ET.Element, px: float, py: float, name: str, st: _GearEvalState) -> bool:
    op = float(node.get("Opacity", 1))
    if not (math.isfinite(op) and 0 <= op <= 1):
        return False
    if op == 0.0 and name not in st.controlled_targets:
        return True
    vis = node.get("Visibility", "Visible")
    if name in st.all_targets or vis != "Visible" or op != 1.0:
        return name not in st.geom_targets and _subtree_outside_crop(node, px, py, st)
    if node.get("ClipToBounds", "False") == "True":
        return False
    if any("." in c.tag.split("}")[-1] and not c.tag.endswith("VisualStateGroups") for c in node):
        return False
    cx, cy = float(node.get("Canvas.Left", 0)), float(node.get("Canvas.Top", 0))
    if not (math.isfinite(cx) and math.isfinite(cy)):
        return False
    bg = node.get("Background", "Transparent")
    if bg != "Transparent":
        col = _xaml_colour(bg)
        if col is None:
            return False
        ox, oy, x_end, y_end = st.crop_s
        if node is root:
            st.rgb = np.full((y_end - oy, x_end - ox, 3), col, np.uint8)
        else:
            cw, ch = float(node.get("Width", 0)), float(node.get("Height", 0))
            if not (math.isfinite(cw) and math.isfinite(ch)):
                return False
            nx0, ny0, nx1, ny1 = st.box_n
            if px + cx < nx1 and px + cx + cw > nx0 and py + cy < ny1 and py + cy + ch > ny0:
                if px + cx <= nx0 and px + cx + cw >= nx1 and py + cy <= ny0 and py + cy + ch >= ny1:
                    st.rgb = np.full((y_end - oy, x_end - ox, 3), col, np.uint8)
                else:
                    return False
    return all(_eval_node(child, root, px + cx, py + cy, st) for child in node)


def _gear_island(page: ET.Element, resolve, font: _Font, xy: np.ndarray, triangles: np.ndarray):
    """One isolated DG2_LCD live gear island rendered for R,1-6, fitting 7 BC3-isolated cells."""
    try:
        return _gear_island_inner(page, resolve, font, xy, triangles)
    except (KeyError, ValueError, OverflowError, IndexError, struct.error):
        return None


def _gear_island_inner(page: ET.Element, resolve, font: _Font, xy: np.ndarray, triangles: np.ndarray):
    if any(k.endswith("ZIndex") for e in page.iter() for k in e.attrib):
        return None
    pts = xy[triangles]
    lo_n, hi_n = pts.min((0, 1)), pts.max((0, 1))
    if (lo_n < 0).any() or (hi_n > _PAGE).any():
        return None
    (root,) = page.findall(_UI + "Canvas")
    styles, all_targets, controlled_targets, geom_targets, geom_props = _page_context(page)
    for scale in (1.0, 0.5):
        xmin_s, ymin_s = float(lo_n[0] * scale), float(lo_n[1] * scale)
        xmax_s, ymax_s = float(hi_n[0] * scale), float(hi_n[1] * scale)
        ox, oy = math.floor(xmin_s - 1.0), math.floor(ymin_s - 1.0)
        x_end, y_end = math.ceil(xmax_s + 1.0), math.ceil(ymax_s + 1.0)
        tw, th = x_end - ox, y_end - oy
        col_w = ((tw + 3) // 4) * 4
        if ox < 0 or oy < 0 or x_end > int(_PAGE[0] * scale) or y_end > int(_PAGE[1] * scale) or col_w > _SIZE:
            continue
        cells = _gear_cells_layout(ymin_s, ymax_s, oy)
        if cells is None:
            continue
        box_n = (int(ox / scale), int(oy / scale), int(x_end / scale), int(y_end / scale))
        crop_s = (ox, oy, x_end, y_end)
        probe = _GearEvalState(
            crop_s, box_n, scale, font, styles, all_targets, controlled_targets, geom_targets, geom_props, resolve, "1"
        )
        if not _eval_node(root, root, 0.0, 0.0, probe) or probe.rgb is None or len(probe.gear_blocks) != 1:
            continue
        left, top, w, sz, align, sx = probe.gear_blocks[0]
        tri_mask = _mask(pts * scale - (ox, oy), tw, th)
        if not _all_gear_glyphs_fit(font, tri_mask, crop_s, left, top, w, sz, align, sx, scale):
            continue
        tiles = []
        for ch in _GEAR_CHARS:
            st = _GearEvalState(
                crop_s,
                box_n,
                scale,
                font,
                styles,
                all_targets,
                controlled_targets,
                geom_targets,
                geom_props,
                resolve,
                ch,
            )
            if not _eval_node(root, root, 0.0, 0.0, st) or st.rgb is None:
                tiles = []
                break
            tiles.append(st.rgb)
        if len(tiles) == len(_GEAR_CHARS):
            return scale, (ox, oy, col_w), cells, tiles
    return None


def _all_gear_glyphs_fit(font, tri_mask, crop_s, left, top, w, sz, align, sx, scale) -> bool:
    x0, y0, x1, y1 = crop_s
    for ch in _GEAR_CHARS:
        cx, cy, _ = _dg2_glyph_xy(font, ch, left=left, top=top, width=w, size=sz, align=align, scale_x=sx)
        sx_pts, sy_pts = cx * scale, cy * scale
        if sx_pts.min() < x0 or sx_pts.max() > x1 or sy_pts.min() < y0 or sy_pts.max() > y1:
            return False
        cov = _dg2_coverage(
            font, ch, crop_s, left=left, top=top, width=w, size=sz, align=align, scale_x=sx, opacity=1.0, scale=scale
        )
        lit = cov > 0.5
        if not lit.any() or not tri_mask[lit].all():
            return False
    return True


def _valid_dsf_gearbox(vo3d_data: bytes | None) -> bool:
    """Confirm DSF's gearbox count stays inside 1..6 forward gears with reverse < 0.

    Gear 7 would add float32(7) * float32(1/7) == 1.0 to V, wrapping onto R.
    Note: at Panel.bind time (cockpit/interior.py), `vo3d_data` is the host's VO3D
    before handling.apply runs later in port_car.
    """
    if vo3d_data is None:
        return True
    from dsfforza.build import handling

    try:
        vo3d = handling.VO3D.parse(vo3d_data)
    except (ValueError, struct.error):
        return False
    count = vo3d.get(282)
    rev = vo3d.get(275)
    if count is None or rev is None or not math.isfinite(count) or not count.is_integer():
        return False
    n = int(count)
    if not (1 <= n <= handling.MAX_GEARS) or not (math.isfinite(rev) and rev < 0):
        return False
    return all((r := vo3d.get(276 + i)) is not None and math.isfinite(r) and r > 0 for i in range(n))


@dataclass
class _StaticIsland:
    section: str
    subsection: carbin.SubSection
    selected: np.ndarray
    uv: np.ndarray
    pixels: np.ndarray
    image: str | None


@dataclass
class _GearIsland:
    section: str
    subsection: carbin.SubSection
    selected: np.ndarray
    uv: np.ndarray  # normalized into its 512x512 column
    col_x: int
    col_w: int
    scale: float
    cells: list[tuple[int, int, int]]
    tiles: list[np.ndarray]


def _blit_gear_column(rgba: np.ndarray, gear: _GearIsland) -> None:
    """Blit 7 gear tiles into [col_x, col_x + col_w), clamped strictly inside each cell's [b0, b1) BC3 rows."""
    cx, cw = gear.col_x, gear.col_w
    for (row_i, b0, b1), tile in zip(gear.cells, gear.tiles, strict=True):
        th, tw = tile.shape[:2]
        padded = np.empty((th, cw, 3), np.uint8)
        padded[:, :tw] = tile
        if tw < cw:
            padded[:, tw:] = tile[:, -1:]
        dst0, dst1 = max(row_i, b0), min(row_i + th, b1)
        if dst0 < dst1:
            rgba[dst0:dst1, cx : cx + cw, :3] = padded[dst0 - row_i : dst1 - row_i]
        if b0 < dst0:
            rgba[b0:dst0, cx : cx + cw, :3] = padded[0:1]
        if dst1 < b1:
            rgba[dst1:b1, cx : cx + cw, :3] = padded[-1:]


@dataclass
class Panel:
    static: _StaticIsland | None = None
    gear: _GearIsland | None = None

    @property
    def image(self) -> str | None:
        return self.static.image if self.static is not None else None

    def bind(self, fit, sections, *, vo3d_data: bytes | None = None):
        """Move only surviving faces of verified islands to the digital draw."""
        active_gear = self.gear if (self.gear is not None and _valid_dsf_gearbox(vo3d_data)) else None
        islands = [isl for isl in (self.static, active_gear) if isl is not None]
        if not islands:
            return fit
        rgba = np.full((_SIZE, _SIZE, 4), 255, np.uint8)
        quads = []
        removed: dict[tuple[int, int], np.ndarray] = {}
        static_tris = 0
        gear_tris = 0
        for isl in islands:
            found = _locate_island(sections, isl)
            if found is None:
                continue
            si, ui = found
            section = sections[si]
            sub = section.subsections[ui]
            indices = np.asarray(isl.subsection.indices).reshape(-1, 3)
            vertices = np.unique(indices[isl.selected])
            visible = np.asarray(sub.indices).reshape(-1, 3)
            keep = np.isin(visible[:, 0], vertices)
            if not keep.any():
                continue
            prev = removed.get((si, ui))
            removed[si, ui] = keep if prev is None else (prev | keep)
            chosen = visible[keep]
            used, local = np.unique(chosen, return_inverse=True)
            corners = [section.lod0_vertices[i].position for i in used]
            slot = digital_dash.STATIC if isinstance(isl, _StaticIsland) else digital_dash.GEAR
            quads.append(
                digital_dash.Quad(
                    corners,
                    isl.uv[np.searchsorted(vertices, used)],
                    slot,
                    local.reshape(-1, 3).tolist(),
                    single_sided=True,
                )
            )
            if isinstance(isl, _StaticIsland):
                h, w = isl.pixels.shape[:2]
                rgba[:h, :w, :3] = isl.pixels
                static_tris += len(chosen)
            else:
                _blit_gear_column(rgba, isl)
                gear_tris += len(chosen)
        if not quads:
            return fit
        _strip_moved_faces(sections, removed)
        plan = digital_dash.DigitalPlan(_SIZE, _SIZE, bytearray(rgba.tobytes()), quads)
        report = _build_report(self.static, active_gear, static_tris, gear_tris)
        return replace(fit, digital_plan=plan, digital_displays=report, digital=fit.digital + static_tris + gear_tris)


def _locate_island(sections, isl) -> tuple[int, int] | None:
    for si, section in enumerate(sections):
        if section.name != isl.section:
            continue
        for ui, sub in enumerate(section.subsections):
            if getattr(sub, "_source_sub", sub) is isl.subsection:
                return si, ui
    return None


def _strip_moved_faces(sections, removed: dict[tuple[int, int], np.ndarray]) -> None:
    by_section: dict[int, list[tuple[int, np.ndarray]]] = {}
    for (si, ui), mask in removed.items():
        by_section.setdefault(si, []).append((ui, mask))
    for si, items in by_section.items():
        updated = copy.copy(sections[si])
        subs = list(updated.subsections)
        for ui, mask in sorted(items, reverse=True):
            sub = subs[ui]
            visible = np.asarray(sub.indices).reshape(-1, 3)
            rest = visible[~mask]
            subs[ui : ui + 1] = [replace(sub, indices=rest.ravel().tolist())] if rest.size else []
        updated.subsections = subs
        sections[si] = updated


def _build_report(static: _StaticIsland | None, gear: _GearIsland | None, static_tris: int, gear_tris: int) -> dict:
    parts = []
    report: dict = {"triangles": static_tris + gear_tris, "provides": []}
    if static_tris and static is not None:
        parts.append("FH4 static markings")
        report["image"] = static.image
    if gear_tris and gear is not None:
        parts.append("FH4 DG2 live gear")
        report["gear"] = 1
        report["gear_island"] = {"font": _DG2_FAMILY, "scale": gear.scale, "triangles": gear_tris}
    report["source"] = " + ".join(parts)
    return report


def _find_islands(page, resolve, capture, font, meshes):
    static_hit: _StaticIsland | None = None
    gear_hit: _GearIsland | None = None
    ambiguous_static = False
    ambiguous_gear = False
    width, height = _PAGE
    for section, sub, uv, indices in meshes:
        xy = uv * (width, -height) + (0, height)
        triangles = indices.reshape(-1, 3)
        groups = np.asarray(part_components_arrays(triangles, len(xy)))
        for group in np.unique(groups):
            selected = groups == group
            sel_tris = triangles[selected]
            used = np.unique(sel_tris)
            if capture is not None and not ambiguous_static:
                data = panel(page, resolve, capture, xy, sel_tris)
                if data is not None:
                    if static_hit is not None:
                        ambiguous_static = True
                        static_hit = None
                    else:
                        pixels, lo, name = data
                        static_hit = _StaticIsland(section, sub, selected, (xy[used] - lo) / _SIZE, pixels, name)
                        continue
            if font is not None and not ambiguous_gear:
                gdata = _gear_island(page, resolve, font, xy, sel_tris)
                if gdata is not None:
                    if gear_hit is not None:
                        ambiguous_gear = True
                        gear_hit = None
                    else:
                        scale, (ox, oy, col_w), cells, tiles = gdata
                        col_x = _SIZE - col_w
                        g_uv = np.column_stack(
                            ((xy[used, 0] * scale - ox + col_x) / _SIZE, (xy[used, 1] * scale - oy) / _SIZE)
                        )
                        gear_hit = _GearIsland(section, sub, selected, g_uv, col_x, col_w, scale, cells, tiles)
    return static_hit, gear_hit


def find(ns, z, media, meshes, *, font: _Font | None = None):
    if not meshes:
        return None
    files = {f.lower(): f for f in z.namelist()}
    pages = [f for f in files if f.startswith("ui/") and f.endswith(".xaml")]
    if len(pages) != 1:
        return None
    if font is None and getattr(z, "filename", None):
        font = _load_dg2_font(Path(z.filename).parent.parent / "ui" / "Fonts.zip")

    def resolve(source):
        path = source.lower().removeprefix(f"game:/media/cars/{media.lower()}/ui/")
        return _swatch(ns, z.read(files["ui/" + path.removesuffix(".png") + ".swatchbin"]), 13)

    try:
        page = ET.fromstring(z.read(files[pages[0]]))
        (root,) = page.findall(_UI + "Canvas")
        if (float(root.attrib["Width"]), float(root.attrib["Height"])) != _PAGE:
            return None
        capture = None
        cap_key = files.get("textures/gauges/digitalgaugecapture.swatchbin")
        if cap_key is not None:
            raw_cap = _swatch(ns, z.read(cap_key), 19)[:, :, 0]
            if raw_cap.shape in ((720, 1280), (360, 640)):
                capture = raw_cap
        static_hit, gear_hit = _find_islands(page, resolve, capture, font, meshes)
    except (ValueError, KeyError, OverflowError, IndexError, ET.ParseError, struct.error):
        return None
    if static_hit is not None and gear_hit is not None and static_hit.pixels.shape[1] > gear_hit.col_x:
        gear_hit = None  # Never overlap static markings' BC3 blocks.
    if static_hit is None and gear_hit is None:
        return None
    return Panel(static=static_hit, gear=gear_hit)
