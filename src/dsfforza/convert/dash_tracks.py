"""Anark PROGRESS / FLASH opacity tracks consumed by FORZA_Dashboard."""

from __future__ import annotations

import struct
from dataclasses import dataclass, field

import numpy as np

from dsfforza.convert import dash_scene as ds

# BC3 control region at the top left of either atlas. Each 4x4 alpha block
# holds two endpoint bytes. Two 128-byte records occupy 512 texels.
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
    square_alpha: bool = False

    def pack(self) -> bytes:
        # Byte 60: guard coverage flag (set by Layers.encode).
        # Byte 61: 255 for FM4 opacity tracks (FixedFunction PS 0x820db328 squares oC0.w = (tex.a * op)^2);
        #          0 for FH1 tracks (0x82185bb8 linear alpha) and colour-ramp tracks.
        return (
            self.progress.pack()[:-3]
            + bytes((255 if self.square_alpha else 0,))
            + struct.pack("<H", self.tach_max)
            + (self.flash.pack() if self.flash else bytes(HALF))
        )

    def opacity(self, rpm: float, redline: float, elapsed: float, *, rpm_floor: float = 0.0) -> float:
        rpm = min(max(rpm, rpm_floor), redline)  # DSF gauge input, FUN_00891670
        frac = rpm / (self.tach_max or (ds.SHIFT_LIGHTS_REDLINE_FRAC * redline))
        if self.flash and frac > 1:
            return ds.track_value(self.flash.keys, elapsed % self.flash.duration) / 100
        return ds.track_value(self.progress.keys, min(1.0, frac) * self.progress.duration) / 100


def _full(slide):
    return len(slide.keys) == 1 and slide.keys[0][1] == 100


def _flatten_groups(dash, curves):
    """Anark multiplies parent and child opacity. Keep one cubic per slide
    only when one of the factors is identically one on that slide."""
    groups = [i for i in curves if dash.objs[dash.E[i].id].type == 0]
    for group in groups:
        parent = curves.pop(group)
        if not _full(parent["PROGRESS"]):
            return {}
        for i in dash.children.get(group, []):
            if i not in curves or i in groups:
                return {}
            for name, factor in parent.items():
                if _full(factor):
                    continue
                if not _full(curves[i][name]):
                    return {}
                curves[i][name] = factor
    return curves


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
                if (
                    (tr["prop"] & 0xFFFFFF) != ds.P["opacity"]
                    or obj is None
                    or obj.type not in (0, 4)
                    or dash.E[i].type != 1
                ):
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
    curves = _flatten_groups(dash, curves)
    sq = bool(getattr(dash, "is_fm4", False))
    return {
        i: Track(pair["PROGRESS"], pair.get("FLASH"), 0 if shift else int(tach_max), square_alpha=sq)
        for i, pair in curves.items()
    }


def _layer(dash, item, view):
    """The non-transparent support of this model alone, in scene coordinates (EDRAM E = sqrt(linear))."""
    x, end, y, bottom = view
    box = ds._item_bbox_canvas(1, x, y, end - x, bottom - y, dash, item)
    if not box:
        return None
    x0, x1, y0, y1 = box
    cv = ds.Canvas(ds.PRES_W, ss=1, view=view, buf_rect=box, square_mesh_alpha=bool(getattr(dash, "is_fm4", False)))
    ds._draw_list(cv, dash, [item])
    yy, xx = np.nonzero(cv.alpha)
    if not len(xx):
        return None
    box = (x + x0 + int(xx.min()), x + x0 + int(xx.max()) + 1, y + y0 + int(yy.min()), y + y0 + int(yy.max()) + 1)
    rgba = np.zeros((y1 - y0, x1 - x0, 4), np.uint8)
    cv._write_image(rgba, alpha=True, out_offset=(x0, y0))
    return box, rgba[int(yy.min()) : int(yy.max()) + 1, int(xx.min()) : int(xx.max()) + 1].copy()


def _under_foreground(image, foreground, rect):
    """Fold static source-over draws into the model colour, preserving its alpha.

    F(B) = foreground.rgb + (1-foreground.a)*B is affine. For model M
    at opacity t over B the result is (1-t)*F(B) + t*F(M). This also
    preserves overlapping animated models when processed in painter's order.
    """
    alpha = foreground.alpha[rect]
    if alpha.any():
        colour = foreground.rgb[rect] * 255 + image[:, :, :3] * (1 - alpha[:, :, None])
        image[:, :, :3] = np.clip(colour + 0.5, 0, 255).astype(np.uint8)


def _filtered_tile(image, size):
    """Premultiply before resampling, compression and GPU texture filtering."""
    from PIL import Image

    from dsfforza.convert import forza_materials as fm

    # Confirmed-static (#813): Anark FixedFunction PS (FM4 0x820db328, FH1 0x82185bb8)
    # blends E = sqrt(linear) directly in 8-bit unsigned COLOR_FORMAT_8_8_8_8 EDRAM
    # (0x18280186), resolved verbatim into DigitalGaugeTexture and squared in
    # cockpit_digital_gauge PS. The DSF atlas is sRGB, so pre-encode premultiplied
    # E * coverage with linear_to_srgb so D3DSAMP_SRGBTEXTURE decode yields E * coverage.
    tile = Image.fromarray(image).convert("RGBa").resize(size, Image.LANCZOS)
    rgba = np.array(tile)
    rgb = np.minimum(rgba[:, :, :3], rgba[:, :, 3:4])
    rgba[:, :, :3] = np.rint(255 * fm.linear_to_srgb(rgb.astype(np.float32) / 255))
    return rgba


def _guard_boxes(boxes, tracks, digits):
    """Give separated tach layers a raster footprint outside the source box.

    Half the nearest L-infinity gap on every side keeps these partitions
    disjoint, including diagonally separated neighbours. A digit is already
    an opaque partition. Leave touching and overlapping layers to the exact
    painter-order path. Never enlarge a model's stored artwork or UV bounds.
    """
    obstacles = [box for box, _ in boxes] + [d[:4] for d in digits]
    for i, (box, index) in enumerate(boxes):
        x0, x1, y0, y1 = box
        if not tracks[index].tach_max:
            yield box
            continue
        gap = min(
            (max(l - x1, x0 - r, t - y1, y0 - b) for j, (l, r, t, b) in enumerate(obstacles) if j != i),
            default=0,
        )
        pad = max(0, gap) / 2
        yield x0 - pad, x1 + pad, y0 - pad, y1 + pad


@dataclass
class Layers:
    meters: set = field(default_factory=set)
    elements: set = field(default_factory=set)
    tracks: list = field(default_factory=list)
    boxes: list = field(default_factory=list)

    images: list = field(default_factory=list)

    def add(self, box, track, image):
        if track not in self.tracks:
            self.tracks.append(track)
        self.images.append(image)
        self.boxes.append((box, self.tracks.index(track)))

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

    def encode(self, plan, tiles, digs, *, coverage=False):
        from PIL import Image

        if not self.boxes:
            return
        if len(self.boxes) > ROW:
            raise ValueError("dashboard layer index exceeds seven bits")
        alpha = np.frombuffer(plan.rgba, np.uint8).reshape(plan.height, plan.width, 4)[:, :, 3]
        guards = list(_guard_boxes(self.boxes, self.tracks, digs)) if coverage else []
        for i, (box, index) in enumerate(self.boxes):
            x0, x1, y0, y1 = box
            a, b, c, d = tiles[i]
            tile = _filtered_tile(self.images[i], (b - a, d - c))
            plan.blit(a - 1, c - 1, Image.fromarray(np.pad(tile, ((1, 1), (1, 1), (0, 0)), mode="edge")))
            data = bytearray(self.tracks[index].pack())
            struct.pack_into("<4H", data, 52, *box)
            struct.pack_into("<4H", data, HALF + 52, *tiles[i])
            raster = guards[i] if coverage else box
            # Byte 60 is padding between the presentation box and TACH_MAX.
            # Old packages and overlapping layers retain centre sampling.
            if raster != box:
                data[60] = 255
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
            digs.append((*raster, (x0, y0, x1, y1), (-code, 0)))
        plan.tracks = self.tracks
        plan.layers = [(box, tiles[i], index) for i, (box, index) in enumerate(self.boxes)]


def _ramp_slide(slide, channels):
    """A single curve drives RGB exactly when the channels' normalized keys
    (including both handles) agree. Constant channels carry no motion."""
    if len(channels) != 3 or not 0 < slide["dur"] < 65536:
        return None
    common = None
    for keys in channels.values():
        if not 1 <= len(keys) <= KEYS:
            return None
        base = keys[0][1]
        span = keys[-1][1] - base
        if not span:
            if any(k[1] != base for k in keys) or any(k[3] != base or k[5] != base for k in keys[:-1]):
                return None
            continue
        points = []
        for j, (t, v, _, a, _, b) in enumerate(keys):
            if j == len(keys) - 1:
                a = b = v
            u, c1, c2 = ((x - base) * 100 / span for x in (v, a, b))
            if not (0 <= t <= slide["dur"] and min(u, c1, c2) >= 0 and max(u, c1, c2) <= 100):
                return None
            points.append((t, u, 0, c1, 0, c2))
        curve = Slide(slide["dur"], tuple(points))
        if common and common.pack() != curve.pack():
            return None
        common = curve
    return common


def _channels(dash, slide):
    channels = {}
    for entry in slide["entries"]:
        for on, index in entry["tracks"]:
            if not on:
                continue
            tr = dash.bgf["tracks"][index]
            channel = ds.HP.get(tr["prop"] & 0xFFFFFF)
            if channel not in ("diffuse.r", "diffuse.g", "diffuse.b"):
                return {}
            model = dash.E[tr["elem"]].parent
            channels.setdefault(model, {})[channel] = tr["keys"]
    return channels


def _colour_tracks(dash, comp, tach_max):
    """An RGB ramp can also end in a FLASH slide holding its endpoint."""
    slides = {s["name"].upper(): s for s in dash.slides[comp]}
    slide = slides.get("PROGRESS")
    if not slide or not 0 <= tach_max < 65536 or int(tach_max) != tach_max:
        return {}
    channels = _channels(dash, slide)
    flash = None
    if not tach_max:
        hold = slides.get("FLASH")
        if not hold or not 0 < hold["dur"] < 65536:
            return {}
        constants = _channels(dash, hold)
        if constants.keys() != channels.keys():
            return {}
        for model, rgb in channels.items():
            if constants[model].keys() != rgb.keys():
                return {}
            for channel, keys in rgb.items():
                end = constants[model][channel]
                if len(end) != 1 or not keys or end[0][1] != keys[-1][1]:
                    return {}
        flash = Slide(hold["dur"], ((0, 100, 0, 0, 0, 0),))
    result = {}
    for model, rgb in channels.items():
        curve = _ramp_slide(slide, rgb)
        if not curve:
            return {}
        result[model] = Track(curve, flash, int(tach_max))
    return result


def _colour_layers(dash, view, tach_max, shown, layers, key):
    """Preserve the scene at rest, including black ticks. For a colour ramp the
    full-composite endpoint includes the static overlays above each tick.
    Source-over with fixed alpha is affine in the model's RGB, so interpolation
    between these endpoints is exact on disjoint supports."""
    comp = dash.bound(key)
    if comp is None or key in layers.meters:
        return
    if key == "METER_SHIFT_LIGHTS":
        if dash.behaviours.get(comp) != "SHIFT_LIGHTS":
            return
        tach_max = 0
    elif tach_max <= 0:
        return
    curves = _colour_tracks(dash, comp, tach_max)
    if not curves or len(layers.boxes) + len(curves) > ROW:
        return
    saved = dash.comp_state[comp]

    def composite():
        return np.asarray(
            ds.render(dash, ds.PRES_W, keep=lambda i: i not in layers.elements, ss=1, view=view, edram=True)
        )

    try:
        dash.set_slide(comp, "PROGRESS", frac=0)
        base = composite()
        dash.set_slide(comp, "PROGRESS", frac=1)
        full = composite()
        support = shown & np.any(base[:, :, :3] != full[:, :, :3], axis=2)
        used = np.zeros_like(shown)
        pieces = []
        for item in dash.drawables():
            model = item[-2]
            if model not in curves:
                continue
            layer = _layer(dash, item, view)
            if not layer:
                continue
            (x0, x1, y0, y1), image = layer
            rect = np.s_[y0 - view[2] : y1 - view[2], x0 - view[0] : x1 - view[0]]
            hit = (image[:, :, 3] != 0) & support[rect]
            if not hit.any():
                continue
            if (used[rect] & hit).any():
                return
            used[rect] |= hit
            image[:, :, :3] = full[rect][:, :, :3]
            image[:, :, 3] = hit * 255
            pieces.append(((x0, x1, y0, y1), curves[model], image))
        if not pieces or len(layers.boxes) + len(pieces) > ROW or not np.array_equal(used, support):
            return
        layers.meters.add(key)
        for box, track, image in pieces:
            layers.add(box, track, image)
    finally:
        dash.comp_state[comp] = saved


def _visible_models(dash, view, shown, curves):
    for item in dash.drawables(opaque=curves):
        i = item[-2]
        if i not in curves:
            continue
        result = _layer(dash, item, view)
        if not result:
            continue
        box, image = result
        x0, x1, y0, y1 = box
        rect = np.s_[y0 - view[2] : y1 - view[2], x0 - view[0] : x1 - view[0]]
        if shown[rect].any():
            yield i, (box, curves[i], image, rect)


def _opacity_layers(dash, view, layers, models, exclude):
    if not models:
        return
    items = dash.drawables(opaque=layers.elements)
    # Consecutive models share the same foreground. Rebuild only when a
    # static drawable intervenes. Draw the suffix in original scene order.
    foreground = None
    for j in reversed(range(len(items))):
        i = items[j][-2]
        if i in exclude:
            continue
        if i not in layers.elements:
            foreground = None
        elif i in models:
            if foreground is None:
                foreground = ds.Canvas(
                    ds.PRES_W,
                    ss=1,
                    view=view,
                    cache=dash.quad_cache,
                    square_mesh_alpha=bool(getattr(dash, "is_fm4", False)),
                )
                above = [d for d in items[j + 1 :] if d[-2] not in layers.elements and d[-2] not in exclude]
                ds._draw_list(foreground, dash, above)
            _, _, image, rect = models[i]
            _under_foreground(image, foreground, rect)
    for item in items:
        if item[-2] in models:
            box, track, image, _ = models[item[-2]]
            layers.add(box, track, image)


def collect(dash, view, tach_max, shown, *, exclude=()):
    layers = Layers()
    models = {}
    for key in ("METER_SHIFT_LIGHTS", "METER_TACH"):
        curves = _tracks(dash, key, tach_max)
        if not curves:
            continue
        visible = dict(_visible_models(dash, view, shown, curves))
        if visible and len(models) + len(visible) <= ROW:
            layers.meters.add(key)
            layers.elements.update(curves)
            models.update(visible)
    _opacity_layers(dash, view, layers, models, exclude)
    for key in ("METER_SHIFT_LIGHTS", "METER_TACH"):
        _colour_layers(dash, view, tach_max, shown, layers, key)
    return layers
