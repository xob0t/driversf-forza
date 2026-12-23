"""First literal layers of an FH4 gauge Canvas, never a complete dial.

See research/fh4-digital-gauges.md. Walk the XML in document order, without
running XAML. The caller supplies a crop in the original page and resolves
each Source to the local UI swatch's top level (premultiplied RGBA8).
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from math import isfinite
from xml.etree.ElementTree import Element

import numpy as np

_UI = "{http://schemas.microsoft.com/winfx/2006/xaml/presentation}"
_NAME = "{http://schemas.microsoft.com/winfx/2006/xaml}Name"
_BOX = {_NAME, "Canvas.Left", "Canvas.Top", "Width", "Height"}


@dataclass
class Prefix:
    rgb: np.ndarray | None  # None until an opaque base covers the crop
    layers: list[str]
    # Actual Image draws, independent of display labels. Unnamed images count too.
    images: list[str | None] = field(default_factory=list)
    backing: tuple[int, ...] | None = None
    stop: Element | None = None
    stopped_at: str | None = None
    reason: str | None = None


def _colour(value: str) -> tuple[int, int, int]:
    if value == "Black":
        return (0, 0, 0)
    if len(value) != 9 or not value.startswith("#FF"):
        raise ValueError(value)
    red, green, blue = bytes.fromhex(value[3:])
    return red, green, blue


def _over(dst: np.ndarray, source: np.ndarray, opacity: float) -> None:
    # The UI PS scales both RGB and alpha by opacity. The source RGB
    # already includes coverage. Compare the encoded bytes before DSF.
    if np.any(source[..., :3] > source[..., 3:]):
        raise ValueError("invalid premultiplication")
    weight = 1 - source[..., 3:] * (opacity / 255)
    dst[:] = np.rint(source[..., :3] * opacity + dst * weight)


def _draw(
    node: Element,
    crop: tuple[int, int, int, int],
    result: Prefix,
    resolve: Callable[[str], np.ndarray],
) -> bool:
    left, top, right, bottom = crop
    rect = node.tag == _UI + "Rectangle"
    if not rect and (node.tag != _UI + "Image" or node.get("Stretch") != "Fill"):
        raise ValueError("unsupported layer")
    x, y = float(node.get("Canvas.Left", 0)), float(node.get("Canvas.Top", 0))
    w, h = float(node.attrib["Width"]), float(node.attrib["Height"])
    opacity = float(node.get("Opacity", 1))
    if not 0 <= opacity <= 1:
        raise ValueError("invalid opacity")
    allowed = {"Fill"} if rect else {"Source", "Stretch"}
    if len(node) or node.attrib.keys() - _BOX - {"Opacity"} - allowed or not (w > 0 and h > 0):
        raise ValueError("unsupported geometry")
    if not all(map(isfinite, (x, y, w, h))):
        raise ValueError("nonfinite geometry")
    # A fractional rectangle edge outside the crop needs no rasterisation.
    edges = max(left, x), max(top, y), min(right, x + w), min(bottom, y + h)
    if edges[0] >= edges[2] or edges[1] >= edges[3]:
        return False
    if any(v != int(v) for v in edges):
        raise ValueError("fractional edge")
    x0, y0, x1, y1 = map(int, edges)
    if rect:
        colour = _colour(node.attrib["Fill"])
        if opacity == 1 and edges == crop:
            result.rgb = np.full((bottom - top, right - left, 3), colour, np.uint8)
            return True
        source = np.array((*colour, 255), np.uint8)
    else:
        image = resolve(node.attrib["Source"])
        if image.dtype != np.uint8 or image.shape != (h, w, 4) or not x.is_integer() or not y.is_integer():
            raise ValueError("expected integer placement and native RGBA8")
        source = image[y0 - int(y) : y1 - int(y), x0 - int(x) : x1 - int(x)]
    if result.rgb is None:
        raise ValueError("missing opaque base")
    if not rect and np.all(result.rgb == result.rgb[0, 0]):
        result.backing = tuple(map(int, result.rgb[0, 0]))
    _over(result.rgb[y0 - top : y1 - top, x0 - left : x1 - left], source, opacity)
    return True


def native_crop(page: Element, crop: tuple[int, int, int, int], resolve: Callable[[str], np.ndarray]) -> Prefix:
    """Return the ordered prefix up to the first unsupported node, even in a child Canvas.

    Crop bounds are half-open. Resolve must raise KeyError for missing artwork.
    A successful blend says nothing about readings painted into source images.
    """
    (root,) = page.findall(_UI + "Canvas")
    left, top, right, bottom = crop
    if not (0 <= left < right <= float(root.attrib["Width"]) and 0 <= top < bottom <= float(root.attrib["Height"])):
        raise ValueError("crop outside canvas")
    targets = {v for e in page.iter() for k, v in e.items() if k.endswith("TargetName")}
    if any(k.endswith("ZIndex") for e in root.iter() for k in e.attrib):
        raise ValueError("explicit draw order")
    result = Prefix(None, [])

    def visit(node, box):
        name = node.get(_NAME, node.tag.split("}")[-1])
        try:
            draw(node, box, name)
        except (KeyError, ValueError, OverflowError) as exc:
            result.stop = node
            result.stopped_at = name
            result.reason = str(exc)

    def draw(node, box, name):
        if name in targets:
            raise ValueError("storyboard target")
        if node.tag != _UI + "Canvas":
            if _draw(node, box, result, resolve):
                result.layers.append(name)
                if node.tag == _UI + "Image":
                    result.images.append(node.get(_NAME))
            return
        x, y, children = _canvas(node, root)
        if node is root:
            if x or y:
                raise ValueError("offset root")
            if node.get("Background", "Transparent") != "Transparent":
                colour = _colour(node.attrib["Background"])
                result.rgb = np.full((bottom - top, right - left, 3), colour, np.uint8)
                result.layers.append(name)
        a, b, c, d = box
        for child in children:
            visit(child, (a - x, b - y, c - x, d - y))
            if result.stopped_at is not None:
                break

    visit(root, crop)
    return result


def _canvas(node, root):
    if node.attrib.keys() - _BOX - ({"Background"} if node is root else set()):
        raise ValueError("unsupported canvas")
    x, y = float(node.get("Canvas.Left", 0)), float(node.get("Canvas.Top", 0))
    if not x.is_integer() or not y.is_integer():
        raise ValueError("expected finite integer canvas offset")
    x, y = int(x), int(y)
    # No implicit parent clip. Reject explicit property elements
    # even when they follow the content they affect.
    groups = node.findall(_UI + "VisualStateManager.VisualStateGroups")
    if any(
        e.tag not in {_UI + "VisualState", _UI + "VisualStateGroup"} or e.attrib.keys() - {_NAME}
        for group in groups
        for e in group.iter()
        if e is not group
    ):
        raise ValueError("active visual states")
    children = [c for c in node if c not in groups]
    if any("." in c.tag.split("}")[-1] for c in children):
        raise ValueError("canvas property")
    return x, y, children
