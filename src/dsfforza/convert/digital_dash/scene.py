"""Anark dash scene helpers, glyph/readout extraction, and PROGRESS_BAR gear strips."""

from __future__ import annotations

import itertools
import math

import numpy as np

from dsfforza.convert.digital_dash.model import (
    BLANK_TEXT,
    CELL_MARGIN,
    CELL_SHOWN,
    GEAR,
    GEAR_CHARS,
    GEAR_PITCH,
    MIN_ARTWORK,
    RT_W,
    SCALE,
    DigitalPlan,
)


def _bbox(alpha, threshold: float = 0.02):
    ys, xs = np.nonzero(alpha > threshold)
    if not len(xs):
        return None
    return int(xs.min()), int(xs.max()) + 1, int(ys.min()), int(ys.max()) + 1


def _palette(colours, k: int):
    """k-means (a few rounds) of RGB rows; returns (centres, labels)."""
    colours = np.asarray(colours, np.float32)
    if len(colours) <= k:
        return colours, np.arange(len(colours))
    order = np.argsort(colours.sum(1))
    centres = colours[order[np.linspace(0, len(order) - 1, k).astype(int)]].copy()
    for _ in range(8):
        labels = ((colours[:, None, :] - centres[None]) ** 2).sum(-1).argmin(1)
        for j in range(k):
            sel = colours[labels == j]
            if len(sel):
                centres[j] = sel.mean(0)
    labels = ((colours[:, None, :] - centres[None]) ** 2).sum(-1).argmin(1)
    return centres, labels


def _shown_spans(slots: list) -> list:
    """Per slot rectangle (x0, x1, y0, y1), the x span it is drawn over: where two
    neighbours overlap, each keeps its side of the middle of the overlap."""
    spans = [[r[0], r[1]] for r in slots]
    order = sorted(range(len(slots)), key=lambda k: slots[k][0])
    for left, right in itertools.pairwise(order):
        if spans[left][1] > spans[right][0]:
            cut = (spans[left][1] + spans[right][0]) / 2
            spans[left][1], spans[right][0] = cut, cut
    return [tuple(s) for s in spans]


def _shown_box(shown, rect, full: float = CELL_SHOWN) -> tuple:
    """The part of `rect` (x0, x1, y0, y1, pixels of the `shown` mask) to keep on the
    display: ((x0, x1), (y0, y1)), first the rows at least `full` shown, then, in those,
    the columns. Used only by legacy `edge_pieces()` (passing `CELL_SHOWN`); digit and
    gear cells clip directly against the display triangles via `_emit_partitioned_quads`."""
    x0, x1 = max(0, math.floor(rect[0])), min(shown.shape[1], math.ceil(rect[1]))
    y0, y1 = max(0, math.floor(rect[2])), min(shown.shape[0], math.ceil(rect[3]))
    sub = shown[y0:y1, x0:x1]
    rows = np.flatnonzero(sub.mean(1) >= full) if sub.size else []
    if not len(rows):
        return (rect[0], rect[0]), (rect[2], rect[2])
    cols = np.flatnonzero(sub[rows[0] : rows[-1] + 1].mean(0) >= full)
    if not len(cols):
        return (rect[0], rect[0]), (rect[2], rect[2])
    xs = (rect[0] if cols[0] == 0 else x0 + cols[0], rect[1] if cols[-1] == sub.shape[1] - 1 else x0 + cols[-1] + 1)
    ys = (rect[2] if rows[0] == 0 else y0 + rows[0], rect[3] if rows[-1] == sub.shape[0] - 1 else y0 + rows[-1] + 1)
    return xs, ys


def _rgba(colour) -> tuple:
    return (*(int(round(float(v) * 255)) for v in colour[:3]), 255)


def _subtree(dash, root: int) -> set:
    out, todo = set(), [root]
    while todo:
        i = todo.pop()
        out.add(i)
        todo += dash.children.get(i, [])
    return out


def _supports_tach_digits(dash, index):
    """A strip per decade only works for right-aligned, tabular integers.

    FH1 0x826a6678 / FM4 0x824f5198 pick zero decimals for LIST_TACH_UNIT
    zero. No fixed slots for fractional, centred or proportional readouts.
    """
    unit = dash.field("LIST_TACH_UNIT")
    if not unit or (unit[0] >> 3) & 7 != 1 or dash.number("LIST_TACH_UNIT") != 0:
        return False
    props, active = dash.props(index)
    obj = dash.objs[dash.E[index].id]
    if not active or int(props.get("horzalign", obj.props["halign"])) != 2:
        return False
    font = dash.assets.font(obj.props["font"])
    if not font or not all(ord(c) in font.glyphs for c in "0123456789"):
        return False
    return len({font.glyphs[ord(c)].advance for c in "0123456789"}) == 1


def speed_units(dash) -> str:
    """FH1 0x826a5f10..54 maps the contract enum to units 0x15 and 0x16
    (mph and km/h, table at 0x834870e8). FM4 0x824f494c..90 maps 0 and 1
    to 0x14 and 0x15. Only fall back to labels without that enum."""
    field = dash.field("LIST_SPEED_UNIT")
    if field and (field[0] >> 3) & 7 == 1 and (unit := dash.number("LIST_SPEED_UNIT")) in (0, 1):
        return "kmh" if unit else "mph"

    import re

    words = []
    for o in dash.fbf["objects"]:
        words.append(o.name)
        words.append(str(o.props.get("path", "")))
        words.append(str(o.props.get("text", "")))
    text = " ".join(words).lower()
    kmh = re.search(r"km\s*/\s*h|kmh|km_h|kph", text) is not None
    mph = "mph" in text
    return "kmh" if kmh and not mph else "mph"


def _rest_state(dash, tach_max: float) -> None:
    dash.text_override.clear()
    dash.apply_state(0.0, 0.0, "", tach_max_default=tach_max)
    for key in ("TEXT_SPEED", "TEXT_GEAR", "TEXT_TACH", *BLANK_TEXT):
        dash.text(key, "")


def _layer(dash, element: int, view, only=None):
    """One element alone, RGBA at the render scale, over the view."""
    from dsfforza.convert import dash_scene as ds

    return np.asarray(ds.render(dash, RT_W * SCALE, keep=lambda i: i == element, only=only, alpha=True, view=view))


def _layer_cropped(dash, element: int, view, only=None):
    """Render one element layer tightly cropped to its non-empty alpha bounding box so
    we never allocate or scan full-screen 2560x1440x4 transparent buffers for small glyphs.
    Returns raw EDRAM E = sqrt(linear) so build_plan composites glyphs over the background
    in Forza's EDRAM space before encoding linear_to_srgb(E^2)."""
    from dsfforza.convert import dash_scene as ds

    return ds.render_cropped(dash, RT_W * SCALE, keep=lambda i: i == element, only=only, view=view, edram=True)


def _pack_cell_crops(items: list[tuple], cell: tuple[int, int, int, int]) -> list:
    """Blit each (box, crop) into a tight (cell_h, cell_w, 4) array matching img[y0:y1, x0:x1]."""
    cx0, cx1, cy0, cy1 = cell
    ch, cw = cy1 - cy0, cx1 - cx0
    out = []
    for item in items:
        if item is None:
            out.append(None)
            continue
        box, crop = item
        tile = np.zeros((ch, cw, 4), dtype=np.uint8)
        if box is not None and crop is not None:
            bx0, bx1, by0, by1 = box
            tile[by0 - cy0 : by1 - cy0, bx0 - cx0 : bx1 - cx0] = crop
        out.append(tile)
    return out


def _meter_gear_boxes(mask: np.ndarray, cell: int = 8) -> list[tuple[int, int, int, int]]:
    """Disjoint tight bounding boxes of changed pixels in a gear-picture mask,
    merging pixels within `cell` RT pixels into one indicator region."""
    h, w = mask.shape
    gh, gw = (h + cell - 1) // cell, (w + cell - 1) // cell
    grid = np.zeros((gh, gw), bool)
    ys, xs = np.nonzero(mask)
    if not len(xs):
        return []
    grid[ys // cell, xs // cell] = True
    seen = np.zeros_like(grid)
    boxes = []
    for r in range(gh):
        for c in range(gw):
            if not grid[r, c] or seen[r, c]:
                continue
            stack = [(r, c)]
            seen[r, c] = True
            r0 = r1 = r
            c0 = c1 = c
            while stack:
                cr, cc = stack.pop()
                r0, r1 = min(r0, cr), max(r1, cr)
                c0, c1 = min(c0, cc), max(c1, cc)
                for dr in (-1, 0, 1):
                    for dc in (-1, 0, 1):
                        nr, nc = cr + dr, cc + dc
                        if 0 <= nr < gh and 0 <= nc < gw and grid[nr, nc] and not seen[nr, nc]:
                            seen[nr, nc] = True
                            stack.append((nr, nc))
            sub = mask[r0 * cell : (r1 + 1) * cell, c0 * cell : (c1 + 1) * cell]
            sy, sx = np.nonzero(sub)
            boxes.append(
                (
                    c0 * cell + int(sx.min()),
                    c0 * cell + int(sx.max()) + 1,
                    r0 * cell + int(sy.min()),
                    r0 * cell + int(sy.max()) + 1,
                )
            )
    return boxes


def _meter_gear_strips(dash, view, shown: np.ndarray, keep_static, tach_max: float) -> list:
    """Render live 7-cell gear strips (GEAR_CHARS = R, 1..6) for PROGRESS_BAR
    CONTROL_PROGRESS_BAR_GEAR gauges (FH1 0x826ade64..0x826adf28, FM4
    0x82368d78..0x82368e30). Returns [(rect_scale, [7 RGB uint8 cell images])]."""
    from dsfforza.convert import dash_scene as ds

    mg = dash.bound("METER_GEAR")
    if mg is None or dash.behaviours.get(mg) != "PROGRESS_BAR":
        return []
    if not dash.flag("BOOLEAN_PROGRESS_BAR_GEAR_EXISTS", default=True):
        return []
    sub = {i for i in _subtree(dash, mg) if keep_static(i)}
    if not sub:
        return []
    lo, hi = dash.gear_range()
    clamped = [max(lo, min(hi, ds.parse_gear(ch))) for ch in GEAR_CHARS]
    uniq_gears = list(dict.fromkeys(clamped))
    if len(uniq_gears) < 2:
        return []
    sub_renders: dict[int, np.ndarray] = {}
    for gi in uniq_gears:
        _rest_state(dash, tach_max)
        dash._apply_gear(gi, 0.0, tach_max)
        sub_renders[gi] = np.asarray(
            ds.render(dash, RT_W, keep=lambda i, s=sub: i in s, alpha=True, view=view),
            np.uint8,
        )
    stack = np.stack([sub_renders[gi] for gi in uniq_gears], axis=0)
    diff = (stack != stack[0:1]).any(axis=(0, 3)) & shown
    if not diff.any():
        _rest_state(dash, tach_max)
        return []
    ux0, ux1, uy0, uy1 = view
    vw, vh = ux1 - ux0, uy1 - uy0
    strips = []
    for rx0, rx1, ry0, ry1 in _meter_gear_boxes(diff):
        bx0, bx1 = max(0, rx0 - 1), min(vw, rx1 + 1)
        by0, by1 = max(0, ry0 - 1), min(vh, ry1 + 1)
        sub_view = (ux0 + bx0, ux0 + bx1, uy0 + by0, uy0 + by1)
        full_renders: dict[int, np.ndarray] = {}
        for gi in uniq_gears:
            _rest_state(dash, tach_max)
            dash._apply_gear(gi, 0.0, tach_max)
            full_renders[gi] = np.asarray(ds.render(dash, RT_W * SCALE, keep=keep_static, view=sub_view), np.uint8)
        cells = [full_renders[gi] for gi in clamped]
        strips.append(((bx0 * SCALE, bx1 * SCALE, by0 * SCALE, by1 * SCALE), cells))
    _rest_state(dash, tach_max)
    return strips


def _pack_meter_gear(mg_strips: list, x: int, height: int) -> tuple[list, int]:
    """Pack METER_GEAR region columns into the atlas right-to-left starting at `x`,
    preserving each region's aspect ratio within one GEAR_PITCH band without starving
    artwork width."""
    if not mg_strips:
        return [], x
    pitch = int(GEAR_PITCH * height)
    ch = pitch - 2 * CELL_MARGIN
    budget = max(0, (x - MIN_ARTWORK) // 2)
    sizes = []
    for r, _ in mg_strips:
        rw, rh = max(1, r[1] - r[0]), max(1, r[3] - r[2])
        s = min(1.0, ch / rh)
        tw = max(4, int(math.ceil(rw * s / 4.0)) * 4)
        th = max(1, min(ch, int(round(rh * s))))
        sizes.append((rw, rh, tw, th))
    total_w = sum(tw + 2 * CELL_MARGIN for _, _, tw, _ in sizes)
    if total_w > budget >= len(sizes) * (4 + 2 * CELL_MARGIN):
        shrink = (budget - len(sizes) * 2 * CELL_MARGIN) / max(1, sum(tw for _, _, tw, _ in sizes))
        sizes = [
            (
                rw,
                rh,
                max(4, int(math.floor(tw * shrink / 4.0)) * 4),
                max(1, min(ch, int(round(th * shrink)))),
            )
            for rw, rh, tw, th in sizes
        ]
    elif total_w > budget:
        return [], x
    out = []
    for (r, cells), (_, _, tw, th) in zip(mg_strips, sizes, strict=True):
        cw = tw + 2 * CELL_MARGIN
        if x - cw < MIN_ARTWORK:
            break
        x -= cw
        out.append((x, cw, th, r, cells))
    return out, x


def _blit_meter_gear(plan: DigitalPlan, mg_cols: list, view: tuple, width: int, height: int, digs: list) -> None:
    """Blit 7-cell METER_GEAR strips onto the atlas and append their RT rectangles to `digs`."""
    from PIL import Image

    ux0, _, uy0, _ = view
    pitch = GEAR_PITCH * height
    for cx, cw, th, r, cells in mg_cols:
        tw = cw - 2 * CELL_MARGIN
        for n, img in enumerate(cells):
            tile = Image.fromarray(img).convert("RGBA").resize((tw, th), Image.LANCZOS)
            y = int(round(n * pitch)) + CELL_MARGIN
            plan.blit(cx + CELL_MARGIN, y, tile)
            t = np.asarray(tile)
            for m in range(CELL_MARGIN):
                plan.blit(cx + CELL_MARGIN, y - 1 - m, Image.fromarray(t[:1]))
                plan.blit(cx + CELL_MARGIN, y + th + m, Image.fromarray(t[-1:]))
        u0, u1 = (cx + CELL_MARGIN) / width, (cx + cw - CELL_MARGIN) / width
        v0, v1 = CELL_MARGIN / height, (CELL_MARGIN + th) / height
        rr = (ux0 + r[0] / SCALE, ux0 + r[1] / SCALE, uy0 + r[2] / SCALE, uy0 + r[3] / SCALE)
        digs.append((*rr, (u0, v0, u1, v1), GEAR))
