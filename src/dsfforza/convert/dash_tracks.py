"""Anark PROGRESS / FLASH opacity tracks consumed by FORZA_Dashboard."""

from __future__ import annotations

import struct
from dataclasses import dataclass, field

import numpy as np

from dsfforza.convert import dash_scene as ds

# 512x512 BC3. Each 4x4 alpha block holds two endpoint bytes; two half-rows per model.
BLOCK = 4
ROW = 128
HALF = ROW // 2
# duration (u16), key count (u8), then (time, value, outgoing, incoming) u16.
# The last word of the first half-row is TACH_MAX, zero for shift lights.
KEYS = (HALF - 3 - 8 - 2) // 8


@dataclass(frozen=True)
class Slide:
    duration: int
    keys: tuple

    def pack(self) -> bytes:
        data = bytearray(struct.pack("<HB", self.duration, len(self.keys)))
        for t, v, _, a, _, b in self.keys:
            # The last key's unused handles are -1 in the BGF.
            data.extend(struct.pack("<4H", t, *(round(max(0, x) * 65535 / 100) for x in (v, a, b))))
        return bytes(data).ljust(HALF, b"\0")


@dataclass(frozen=True)
class Track:
    progress: Slide
    flash: Slide | None
    tach_max: int

    def pack(self) -> bytes:
        return (
            self.progress.pack()[:-2]
            + struct.pack("<H", self.tach_max)
            + (self.flash.pack() if self.flash else bytes(HALF))
        )

    def opacity(self, rpm: float, redline: float, elapsed: float) -> float:
        frac = rpm / (self.tach_max or (ds.SHIFT_LIGHTS_REDLINE_FRAC * redline))
        if self.flash and frac > 1:
            return ds.track_value(self.flash.keys, elapsed % self.flash.duration) / 100
        return ds.track_value(self.progress.keys, min(1.0, frac) * self.progress.duration) / 100


def _tracks(dash, key, tach_max):
    """Only opacity-only components with the same visible model on both slides."""
    comp = dash.bound(key)
    shift = key == "METER_SHIFT_LIGHTS"
    if comp is None or (shift and dash.behaviours.get(comp) != "SHIFT_LIGHTS"):
        return {}
    if not shift and not (0 < tach_max < 65536 and int(tach_max) == tach_max):
        return {}
    names = ("PROGRESS", "FLASH") if shift else ("PROGRESS",)
    slides = {s["name"].upper(): s for s in dash.slides.get(comp, [])}
    curves = {}
    for name in names:
        slide = slides.get(name)
        if not slide or not 0 < slide["dur"] < 65536:
            return {}
        for entry in slide["entries"]:
            for on, index in entry["tracks"]:
                if not on:
                    continue
                tr = dash.bgf["tracks"][index]
                i = tr["elem"]
                obj = dash.objs.get(dash.E[i].id)
                if (tr["prop"] & 0xFFFFFF) != ds.P["opacity"] or obj is None or obj.type != 4:
                    return {}
                keys = tr["keys"]
                if not 1 <= len(keys) <= KEYS or any(k[0] >= 65536 or not 0 <= k[1] <= 100 for k in keys):
                    return {}
                if any(not (0 <= k[3] <= 100 and 0 <= k[5] <= 100) for k in keys[:-1]):
                    return {}
                curves.setdefault(i, {})[name] = Slide(slide["dur"], tuple(keys))
    saved = dash.comp_state[comp]
    try:
        for name in names:
            dash.set_slide(comp, name)
            for i, pair in curves.items():
                props, active = dash.props(i)
                if not active:
                    return {}
                if name not in pair:
                    value = props.get("opacity", 100.0)
                    pair[name] = Slide(slides[name]["dur"], ((0, value, 0, 0, 0, 0),))
    finally:
        dash.comp_state[comp] = saved
    return {i: Track(pair["PROGRESS"], pair.get("FLASH"), 0 if shift else int(tach_max)) for i, pair in curves.items()}


def _layer(dash, item, view):
    """The non-transparent support of this model alone, in scene coordinates."""
    x, end, y, bottom = view
    box = ds._item_bbox_canvas(1, x, y, end - x, bottom - y, dash, item)
    if not box:
        return None
    x0, x1, y0, y1 = box
    cv = ds.Canvas(ds.PRES_W, ss=1, view=view, buf_rect=box)
    ds._draw_list(cv, dash, [item])
    yy, xx = np.nonzero(cv.alpha)
    if not len(xx):
        return None
    box = (x + x0 + int(xx.min()), x + x0 + int(xx.max()) + 1, y + y0 + int(yy.min()), y + y0 + int(yy.max()) + 1)
    rgba = np.zeros((y1 - y0, x1 - x0, 4), np.uint8)
    cv._write_image(rgba, alpha=True, out_offset=(x0, y0))
    return box, rgba[int(yy.min()) : int(yy.max()) + 1, int(xx.min()) : int(xx.max()) + 1].copy()


@dataclass
class Layers:
    meters: set = field(default_factory=set)
    elements: set = field(default_factory=set)
    tracks: list = field(default_factory=list)
    boxes: list = field(default_factory=list)

    images: list = field(default_factory=list)

    def layout(self, width, height, view):
        """Fit the artwork and the source layers at a common scale, aligned to BC3 blocks."""
        w, h = view[1] - view[0], view[3] - view[2]
        top = BLOCK * ((len(self.boxes) + 1) // 2)
        for bw in range(min(width, int(w * height / h)), 0, -1):
            scale = bw / w
            y = max(top, BLOCK * int(np.ceil(h * scale / BLOCK)))
            x = row = 0
            tiles = {}
            for i in sorted(range(len(self.images)), key=lambda j: -self.images[j].shape[0]):
                ih, iw = self.images[i].shape[:2]
                tw, th = max(1, round(iw * scale)), max(1, round(ih * scale))
                # One repeated edge texel on all sides for bilinear filtering.
                cw, ch = ((tw + 5) // 4) * 4, ((th + 5) // 4) * 4
                if x + cw > width:
                    x, y, row = 0, y + row, 0
                if cw > width or y + ch > height:
                    break
                tiles[i] = (x + 1, x + 1 + tw, y + 1, y + 1 + th)
                x += cw
                row = max(row, ch)
            else:
                return scale, tiles
        raise ValueError("dashboard layers exceed the digital atlas")

    def encode(self, plan, tiles, digs):
        from PIL import Image

        if not self.boxes:
            return
        alpha = np.frombuffer(plan.rgba, np.uint8).reshape(plan.height, plan.width, 4)[:, :, 3]
        for i, (box, index) in enumerate(self.boxes):
            x0, x1, y0, y1 = box
            a, b, c, d = tiles[i]
            tile = Image.fromarray(self.images[i]).resize((b - a, d - c), Image.LANCZOS)
            plan.blit(a - 1, c - 1, Image.fromarray(np.pad(np.asarray(tile), ((1, 1), (1, 1), (0, 0)), mode="edge")))
            data = bytearray(self.tracks[index].pack())
            struct.pack_into("<4H", data, 52, *box)
            struct.pack_into("<4H", data, HALF + 52, *tiles[i])
            # Each 2x4 half of a BC3 block is a single byte. The encoder
            # retains min/max verbatim. Sample between its two centre texels.
            xx, yy = (i % 2) * 256, (i // 2) * BLOCK
            alpha[yy : yy + BLOCK, xx : xx + 256] = np.repeat(np.frombuffer(data, np.uint8), 2)
            # Anark layers can overlap (halos). Draw all intersecting models
            # in painter's order on the same disjoint polygon, never stacked.
            overlaps = [
                j for j, ((u0, u1, v0, v1), _) in enumerate(self.boxes) if u0 < x1 and u1 > x0 and v0 < y1 and v1 > y0
            ]
            code = 1 + min(overlaps) + ROW * max(overlaps)
            digs.append((*box, (x0, y0, x1, y1), (-code, 0)))
        plan.tracks = self.tracks
        plan.layers = [(box, tiles[i], index) for i, (box, index) in enumerate(self.boxes)]


def collect(dash, view, tach_max, shown):
    layers = Layers()
    for key in ("METER_SHIFT_LIGHTS", "METER_TACH"):
        curves = _tracks(dash, key, tach_max)
        if not curves or len(layers.boxes) + len(curves) > ROW:
            continue
        for item in dash.drawables(opaque=curves):
            i = item[-2]
            if i not in curves:
                continue
            result = _layer(dash, item, view)
            if not result:
                continue
            box, image = result
            x0, x1, y0, y1 = box
            if not shown[y0 - view[2] : y1 - view[2], x0 - view[0] : x1 - view[0]].any():
                continue
            layers.meters.add(key)
            layers.elements.update(curves)
            track = curves[i]
            if track not in layers.tracks:
                layers.tracks.append(track)
            layers.images.append(image)
            layers.boxes.append((box, layers.tracks.index(track)))
    return layers
