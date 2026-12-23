"""FH4 printed instrument markings on DSF's unlit Volt digital dial path.

Only the first, flat-backed image under a separate reading layer. The
shipped capture checks registration and colour endpoints, never supplies
pixels. See research/fh4-digital-gauges.md.
"""

import copy
import math
import struct
from dataclasses import dataclass, replace
from xml.etree import ElementTree as ET

import numpy as np

from dsfforza.convert import dash_shader, digital_dash
from dsfforza.convert.damage.parts import part_components_arrays
from dsfforza.convert.fh4_gauge_layers import native_crop
from dsfforza.formats import carbin

_PAGE = (1280, 720)  # FH4 root Canvas
_SIZE = dash_shader.SIZE  # existing 512-square digital atlas, no resizing
_UI = "{http://schemas.microsoft.com/winfx/2006/xaml/presentation}"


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
    if node.tag == "{clr-namespace:ForzaUI}FastTextBlock":
        return node.get("Text", "").startswith("{Binding ")
    # A separate rotating pointer. Never freeze a keyframe onto the dial.
    if node.tag != _UI + "Image" or len(node) != 1 or "RenderTransformOrigin" not in node.attrib:
        return False
    rotation = node.find(f"{_UI}Image.RenderTransform/{_UI}TransformGroup/{_UI}RotateTransform")
    angle = float(rotation.get("Angle", 0)) if rotation is not None else 0
    return math.isfinite(angle) and angle != 0


def panel(page, resolve, capture, xy, triangles):
    """One native-size, BC3-aligned island with a border for bilinear sampling."""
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


@dataclass
class Panel:
    section: str
    subsection: carbin.SubSection
    selected: np.ndarray
    uv: np.ndarray
    pixels: np.ndarray
    image: str | None

    def bind(self, fit, sections):
        """Move only surviving faces to the digital draw. Leave the original section intact."""
        for si, section in enumerate(sections):
            if section.name != self.section:
                continue
            for ui, sub in enumerate(section.subsections):
                if getattr(sub, "_source_sub", sub) is self.subsection:
                    return self._bind_visible(fit, sections, si, ui)
        return fit

    def _bind_visible(self, fit, sections, si, ui):
        section = sections[si]
        sub = section.subsections[ui]
        indices = np.asarray(self.subsection.indices).reshape(-1, 3)
        # Components share no indices. Culling keeps original vertex ids.
        vertices = np.unique(indices[self.selected])
        visible = np.asarray(sub.indices).reshape(-1, 3)
        keep = np.isin(visible[:, 0], vertices)
        if not keep.any():
            return fit
        chosen, rest = visible[keep], visible[~keep]
        used, local = np.unique(chosen, return_inverse=True)
        corners = [section.lod0_vertices[i].position for i in used]
        quad = digital_dash.Quad(
            corners,
            self.uv[np.searchsorted(vertices, used)],
            digital_dash.STATIC,
            local.reshape(-1, 3).tolist(),
            single_sided=True,
        )
        rgba = np.full((_SIZE, _SIZE, 4), 255, np.uint8)
        h, w = self.pixels.shape[:2]
        rgba[:h, :w, :3] = self.pixels
        plan = digital_dash.DigitalPlan(_SIZE, _SIZE, bytearray(rgba.tobytes()), [quad])
        updated = copy.copy(section)
        updated.subsections = list(section.subsections)
        updated.subsections[ui : ui + 1] = [replace(sub, indices=rest.ravel().tolist())] if rest.size else []
        sections[si] = updated
        report = {
            "source": "FH4 static markings",
            "image": self.image,
            "triangles": len(chosen),
            "provides": [],
        }
        return replace(fit, digital_plan=plan, digital_displays=report, digital=fit.digital + len(chosen))


def find(ns, z, media, meshes):
    if not meshes:
        return None
    files = {f.lower(): f for f in z.namelist()}
    pages = [f for f in files if f.startswith("ui/") and f.endswith(".xaml")]
    if len(pages) != 1:
        return None

    def resolve(source):
        path = source.lower().removeprefix(f"game:/media/cars/{media.lower()}/ui/")
        return _swatch(ns, z.read(files["ui/" + path.removesuffix(".png") + ".swatchbin"]), 13)

    try:
        page = ET.fromstring(z.read(files[pages[0]]))
        (root,) = page.findall(_UI + "Canvas")
        if (float(root.attrib["Width"]), float(root.attrib["Height"])) != _PAGE:
            return None
        capture = _swatch(ns, z.read(files["textures/gauges/digitalgaugecapture.swatchbin"]), 19)[:, :, 0]
        if capture.shape not in ((720, 1280), (360, 640)):
            return None
        result = None
        for section, sub, uv, indices in meshes:
            width, height = _PAGE
            xy = uv * (width, -height) + (0, height)
            triangles = indices.reshape(-1, 3)
            groups = np.asarray(part_components_arrays(triangles, len(xy)))
            for group in np.unique(groups):
                selected = groups == group
                data = panel(page, resolve, capture, xy, triangles[selected])
                if data is None:
                    continue
                if result is not None:
                    return None  # one tile until multiple verified islands need packing
                pixels, lo, name = data
                used = np.unique(triangles[selected])
                result = Panel(section, sub, selected, (xy[used] - lo) / _SIZE, pixels, name)
    except (ValueError, KeyError, IndexError, ET.ParseError, struct.error):
        return None
    return result
