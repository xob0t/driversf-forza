"""Anark PROGRESS / FLASH opacity and colour tracks consumed by FORZA_Dashboard."""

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
_COLOUR_CHANNELS = ("diffuse.r", "diffuse.g", "diffuse.b")
_RAMP_CHANNELS = (*_COLOUR_CHANNELS, "opacity")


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


def _valid_opacity_keys(keys) -> bool:
    if not 1 <= len(keys) <= KEYS:
        return False
    if any(not (0 <= k[0] < 65536 and 0 <= k[1] <= 100) for k in keys):
        return False
    return all(0 <= k[3] <= 100 and 0 <= k[5] <= 100 for k in keys[:-1])


def _scale_slide(slide: Slide, factor: float) -> Slide:
    if factor == 1.0:
        return slide
    scaled = []
    last = len(slide.keys) - 1
    for j, (t, v, a0, h1, b0, h2) in enumerate(slide.keys):
        if j == last:
            scaled.append((t, v * factor, a0, h1, b0, h2))
        else:
            scaled.append((t, v * factor, a0, h1 * factor, b0, h2 * factor))
    return Slide(slide.duration, tuple(scaled))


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


def _has_ancestor(dash, elem: int, stop: int, blocked: set[int]) -> bool:
    cur = elem
    while cur >= 0 and cur != stop:
        if cur in blocked:
            return True
        cur = dash.E[cur].parent
    return False


def _subtree_models(dash, root: int) -> tuple[list[int], bool]:
    """Return (descendant Model elements under root, has_nested_comp)."""
    models: list[int] = []
    stack = list(dash.children.get(root, []))
    while stack:
        cur = stack.pop(0)
        e = dash.E[cur]
        if e.type == 7:
            return [], True
        obj = dash.objs.get(e.id)
        if obj is not None and obj.type == 4 and e.type == 1:
            models.append(cur)
        stack.extend(dash.children.get(cur, []))
    return models, False


def _chain_to_ancestor(dash, elem: int, root: int) -> list[int]:
    """Nodes on the path from root (exclusive) down to elem (inclusive)."""
    chain = []
    cur = elem
    while cur >= 0 and cur != root:
        chain.append(cur)
        cur = dash.E[cur].parent
    chain.reverse()
    return chain


def _nested_model_track(
    dash, comp_elem: int, model: int, parent_slide: Slide, inner_tracks: dict, *, tach_max: int, square_alpha: bool
):
    """Build a Track and ancestor set for one model inside a nested type-7 sub-component."""
    chain = _chain_to_ancestor(dash, model, comp_elem)
    anim_nodes = [n for n in chain if n in inner_tracks]
    if len(anim_nodes) > 1 or (inner_tracks and not anim_nodes):
        return None
    factor = 1.0
    for n in chain:
        props, is_act = dash.props(n)
        if not is_act:
            return False, None, None
        if n not in inner_tracks:
            factor *= max(0.0, min(100.0, props.get("opacity", 100.0))) / 100.0
    if factor <= 0.0:
        return False, None, None
    if not inner_tracks:
        track = Track(_scale_slide(parent_slide, factor), None, tach_max, square_alpha=square_alpha)
    else:
        zero = Slide(1, ((0, 0.0, 0, 0, 0, 0),))
        flash_slide = _scale_slide(inner_tracks[anim_nodes[0]], factor)
        track = Track(zero, flash_slide, 0, square_alpha=square_alpha)
    return True, track, {comp_elem, *chain}


def _collect_nested_inner_tracks(dash, sl: dict) -> dict[int, Slide] | None:
    inner: dict[int, Slide] = {}
    for entry in sl["entries"]:
        for on, index in entry["tracks"]:
            if on != 1:
                continue
            tr = dash.bgf["tracks"][index]
            if (tr["prop"] & 0xFFFFFF) != ds.P["opacity"] or not _valid_opacity_keys(tr["keys"]):
                return None
            if not 0 < sl["dur"] < 65536:
                return None
            inner[tr["elem"]] = Slide(sl["dur"], tuple(tr["keys"]))
    return inner


def _expand_nested_comp(
    dash,
    comp_elem: int,
    parent_slide: Slide,
    *,
    tach_max: int,
    square_alpha: bool,
) -> tuple[dict[int, Track], dict[int, set[int]]] | None:
    """Expand an opacity-gated nested type-7 sub-component (Flashing / SHIFT_LIGHT_FLASH)
    into per-model Tracks without changing the FORZA_Dashboard shader ABI."""
    sls = None if comp_elem in dash.behaviours else dash.slides.get(comp_elem)
    if not sls:
        return None
    si = 1 if len(sls) > 1 else 0
    sl = sls[si]
    models, has_nested = _subtree_models(dash, comp_elem)
    inner_tracks = None if (has_nested or not models) else _collect_nested_inner_tracks(dash, sl)
    if inner_tracks is None:
        return None
    if inner_tracks and (sl["mode"] != 0 or parent_slide.keys[0][1] != 0 or parent_slide.keys[-1][1] != 100):
        return None

    saved = dash.comp_state.get(comp_elem)
    tracks: dict[int, Track] = {}
    ancestors: dict[int, set[int]] = {}
    try:
        dash.comp_state[comp_elem] = (si, 0.0)
        for m in models:
            res = _nested_model_track(
                dash, comp_elem, m, parent_slide, inner_tracks, tach_max=tach_max, square_alpha=square_alpha
            )
            if res is None:
                return None
            ok, track, anc = res
            if ok:
                tracks[m] = track
                ancestors[m] = anc
    finally:
        if saved is not None:
            dash.comp_state[comp_elem] = saved
    return tracks, ancestors


def _static_signature(dash, elem: int) -> tuple:
    props, _ = dash.props(elem)
    sig = tuple(sorted((k, v) for k, v in props.items() if k != "opacity"))
    mat = dash._mat_child.get(elem)
    if mat is not None:
        mprops, _ = dash.props(mat.index)
        msig = tuple(sorted(mprops.items()))
        return (sig, msig)
    return (sig, ())


def _classify_meter_tracks(dash, comp: int, slides: dict, names: tuple[str, ...]):
    """Inspect all active tracks on `names` for component `comp`."""
    op_curves: dict[int, dict[str, Slide]] = {}
    nested_curves: dict[int, Slide] = {}
    colour_models: set[int] = set()
    unsupported: set[int] = set()
    for name in names:
        slide = slides.get(name)
        if not slide or not 0 < slide["dur"] < 65536:
            return None
        for entry in slide["entries"]:
            for on, index in entry["tracks"]:
                if on != 1:
                    continue
                tr = dash.bgf["tracks"][index]
                i = tr["elem"]
                prop_name = ds.HP.get(tr["prop"] & 0xFFFFFF)
                e = dash.E[i]
                obj = dash.objs.get(e.id)
                if prop_name in _COLOUR_CHANNELS and e.type == 5:
                    colour_models.add(e.parent)
                elif prop_name == "opacity" and e.type == 7 and name == "PROGRESS" and _valid_opacity_keys(tr["keys"]):
                    nested_curves[i] = Slide(slide["dur"], tuple(tr["keys"]))
                elif (
                    prop_name == "opacity"
                    and obj is not None
                    and obj.type in (0, 4)
                    and e.type == 1
                    and _valid_opacity_keys(tr["keys"])
                ):
                    op_curves.setdefault(i, {})[name] = Slide(slide["dur"], tuple(tr["keys"]))
                else:
                    owner = i
                    while owner >= 0 and dash.E[owner].type != 1 and owner != comp:
                        owner = dash.E[owner].parent
                    unsupported.add(owner if owner >= 0 else i)
    return op_curves, nested_curves, colour_models, unsupported


def _resolve_opacity_slides(dash, comp: int, slides: dict, names: tuple[str, ...], op_curves: dict):
    """Fill missing slide curves (treating active==0 as constant 0 opacity) and track alternate slides."""
    alt_slide: dict[int, tuple[int, str]] = {}
    saved = dash.comp_state[comp]
    try:
        for i, pair in list(op_curves.items()):
            active_names: list[str] = []
            sigs: list[tuple] = []
            for name in names:
                dash.set_slide(comp, name)
                props, active = dash.props(i)
                if not active:
                    if name in pair:
                        return None
                    pair[name] = Slide(slides[name]["dur"], ((0, 0.0, 0, 0, 0, 0),))
                else:
                    active_names.append(name)
                    sigs.append(_static_signature(dash, i))
                    if name not in pair:
                        value = props.get("opacity", 100.0)
                        pair[name] = Slide(slides[name]["dur"], ((0, value, 0, 0, 0, 0),))
            if not active_names:
                op_curves.pop(i)
                continue
            if any(s != sigs[0] for s in sigs[1:]):
                return None
            if "PROGRESS" not in active_names:
                alt_slide[i] = (comp, active_names[0])
    finally:
        dash.comp_state[comp] = saved
    return alt_slide


def _extract_opacity_meter(dash, key: str, tach_max: float):
    """Extract opacity and nested-flash tracks for `key`.

    Returns `(tracks, alt_slides, opaque_ancestors, full_meter, has_unsupported, has_colour)`
    where `full_meter` is True iff every animated track on `comp` is accounted for by `tracks`.
    """
    empty = ({}, {}, {}, False, False, False)
    comp = dash.bound(key)
    shift = key == "METER_SHIFT_LIGHTS"
    if comp is None or (shift and dash.behaviours.get(comp) != "SHIFT_LIGHTS"):
        return empty
    if not shift and not (0 < tach_max < 65536 and int(tach_max) == tach_max):
        return empty
    names = ("PROGRESS", "FLASH") if shift else ("PROGRESS",)
    slides = {s["name"].upper(): s for s in dash.slides.get(comp, [])}
    classified = _classify_meter_tracks(dash, comp, slides, names)
    if classified is None:
        return empty
    op_curves, nested_curves, colour_models, unsupported = classified
    # For METER_SHIFT_LIGHTS, if colour tracks are present alongside opacity
    # (e.g. Wiesmann GTMF5 synchronized opacity + diffuse ramp), let _colour_layers
    # handle the whole meter together.
    if shift and (colour_models or unsupported or nested_curves):
        return empty

    blocked = unsupported | colour_models
    op_curves = {i: pair for i, pair in op_curves.items() if not _has_ancestor(dash, i, comp, blocked)}
    nested_curves = {c: sl for c, sl in nested_curves.items() if not _has_ancestor(dash, c, comp, blocked)}
    if not op_curves and not nested_curves:
        return ({}, {}, {}, False, bool(unsupported), bool(colour_models))

    alt_slides = _resolve_opacity_slides(dash, comp, slides, names, op_curves)
    if alt_slides is None:
        return ({}, {}, {}, False, True, bool(colour_models))
    op_curves = _flatten_groups(dash, op_curves)
    if not op_curves and not nested_curves:
        return ({}, {}, {}, False, True, bool(colour_models))

    sq = bool(getattr(dash, "is_fm4", False))
    tracks: dict[int, Track] = {
        i: Track(pair["PROGRESS"], pair.get("FLASH"), 0 if shift else int(tach_max), square_alpha=sq)
        for i, pair in op_curves.items()
    }
    ancestors: dict[int, set[int]] = {}
    nested_failed = False
    for c, parent_slide in nested_curves.items():
        expanded = _expand_nested_comp(dash, c, parent_slide, tach_max=int(tach_max), square_alpha=sq)
        if expanded is None:
            nested_failed = True
            continue
        sub_tracks, sub_anc = expanded
        if any(m in tracks for m in sub_tracks):
            nested_failed = True
            continue
        tracks.update(sub_tracks)
        ancestors.update(sub_anc)

    has_unsupported = bool(unsupported) or nested_failed
    full_meter = not has_unsupported and not colour_models
    return tracks, alt_slides, ancestors, full_meter, has_unsupported, bool(colour_models)


def _tracks(dash, key, tach_max):
    """Only opacity-only components with the same visible model on both slides."""
    tracks, _alt, _anc, full_meter, _unsup, _col = _extract_opacity_meter(dash, key, tach_max)
    return tracks if full_meter else {}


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
    """A single curve drives all animated channels on a model exactly when their
    normalized keys (including both handles) agree. Constant channels carry no motion."""
    if not channels or not 0 < slide["dur"] < 65536:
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


def _channels(dash, slide, *, skip_models=()):
    """Collect colour (diffuse.r/g/b) and synchronized opacity tracks on `slide`."""
    channels = {}
    for entry in slide["entries"]:
        for on, index in entry["tracks"]:
            if on != 1:
                continue
            tr = dash.bgf["tracks"][index]
            channel = ds.HP.get(tr["prop"] & 0xFFFFFF)
            if channel in _COLOUR_CHANNELS:
                model = dash.E[tr["elem"]].parent
            elif channel == "opacity" and dash.E[tr["elem"]].type == 1:
                model = tr["elem"]
            elif channel == "opacity" and dash.E[tr["elem"]].type == 7:
                if all(m in skip_models for m in _subtree_models(dash, tr["elem"])[0]):
                    continue
                return {}
            else:
                return {}
            if model in skip_models:
                continue
            channels.setdefault(model, {})[channel] = tr["keys"]
    return channels


def _flash_matches_static_hold(dash, comp: int, channels: dict) -> bool:
    """Verify FLASH holds every animated model's final PROGRESS values via static slide props."""
    saved = dash.comp_state.get(comp)
    try:
        if not dash.set_slide(comp, "FLASH"):
            return False
        for model, ch_map in channels.items():
            mprops, active = dash.props(model)
            if not active:
                return False
            mat = dash._mat_child.get(model)
            mat_props = dash.props(mat.index)[0] if mat is not None else {}
            for ch, keys in ch_map.items():
                if not keys:
                    return False
                val = mprops.get("opacity", 100.0) if ch == "opacity" else mat_props.get(ch)
                if val is None or abs(val - keys[-1][1]) > 1e-4:
                    return False
    finally:
        if saved is not None:
            dash.comp_state[comp] = saved
    return True


def _colour_tracks(dash, comp, tach_max, *, skip_models=()):
    """An RGB (or synchronized RGB+opacity) ramp can also end in a FLASH slide holding its endpoint."""
    slides = {s["name"].upper(): s for s in dash.slides[comp]}
    slide = slides.get("PROGRESS")
    if not slide or not 0 <= tach_max < 65536 or int(tach_max) != tach_max:
        return {}
    channels = _channels(dash, slide, skip_models=skip_models)
    if not channels:
        return {}
    flash = None
    if not tach_max:
        hold = slides.get("FLASH")
        if not hold or not 0 < hold["dur"] < 65536:
            return {}
        has_any_flash_track = any(on == 1 for en in hold["entries"] for on, _ in en["tracks"])
        if has_any_flash_track:
            constants = _channels(dash, hold, skip_models=skip_models)
            if constants.keys() != channels.keys():
                return {}
            for model, ch_map in channels.items():
                if constants[model].keys() != ch_map.keys():
                    return {}
                for channel, keys in ch_map.items():
                    end = constants[model][channel]
                    if len(end) != 1 or not keys or end[0][1] != keys[-1][1]:
                        return {}
        elif not _flash_matches_static_hold(dash, comp, channels):
            return {}
        flash = Slide(hold["dur"], ((0, 100, 0, 0, 0, 0),))
    result = {}
    for model, ch_map in channels.items():
        if any(c in ch_map for c in _COLOUR_CHANNELS) and not all(c in ch_map for c in _COLOUR_CHANNELS):
            return {}
        curve = _ramp_slide(slide, ch_map)
        if not curve:
            return {}
        result[model] = Track(curve, flash, int(tach_max))
    return result


def _merge_same_track_pieces(raw_pieces: list, full: np.ndarray, view: tuple):
    """Merge overlapping colour-ramp models that share the exact same Track curve.

    Rejects any overlap between models driven by different Track curves."""
    h, w = full.shape[:2]
    vx0, _, vy0, _ = view
    # Group overlapping pieces with identical Track via union-find.
    n = len(raw_pieces)
    parent = list(range(n))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i in range(n):
        (ax0, ax1, ay0, ay1), ti, hi = raw_pieces[i]
        for j in range(i + 1, n):
            (bx0, bx1, by0, by1), tj, hj = raw_pieces[j]
            ox0, ox1 = max(ax0, bx0), min(ax1, bx1)
            oy0, oy1 = max(ay0, by0), min(ay1, by1)
            if ox0 >= ox1 or oy0 >= oy1:
                continue
            sub_i = hi[oy0 - ay0 : oy1 - ay0, ox0 - ax0 : ox1 - ax0]
            sub_j = hj[oy0 - by0 : oy1 - by0, ox0 - bx0 : ox1 - bx0]
            if not (sub_i & sub_j).any():
                continue
            if ti.pack() != tj.pack():
                return None
            ri, rj = find(i), find(j)
            if ri != rj:
                parent[rj] = ri

    groups: dict[int, list[int]] = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(i)

    merged = []
    used = np.zeros((h, w), bool)
    for idxs in groups.values():
        track = raw_pieces[idxs[0]][1]
        x0 = min(raw_pieces[i][0][0] for i in idxs)
        x1 = max(raw_pieces[i][0][1] for i in idxs)
        y0 = min(raw_pieces[i][0][2] for i in idxs)
        y1 = max(raw_pieces[i][0][3] for i in idxs)
        hit = np.zeros((y1 - y0, x1 - x0), bool)
        for i in idxs:
            (px0, px1, py0, py1), _, phit = raw_pieces[i]
            hit[py0 - y0 : py1 - y0, px0 - x0 : px1 - x0] |= phit
        rect = np.s_[y0 - vy0 : y1 - vy0, x0 - vx0 : x1 - vx0]
        if (used[rect] & hit).any():
            return None
        used[rect] |= hit
        image = np.zeros((y1 - y0, x1 - x0, 4), np.uint8)
        image[:, :, :3] = full[rect][:, :, :3]
        image[:, :, 3] = hit * 255
        merged.append(((x0, x1, y0, y1), track, image))
    return merged, used


def _raw_colour_pieces(dash, curves: dict, support: np.ndarray, view: tuple) -> list:
    raw = []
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
        if hit.any():
            raw.append(((x0, x1, y0, y1), curves[model], hit))
    return raw


def _boxes_overlap_existing(pieces: list, existing: list) -> bool:
    return any(
        u0 < x1 and u1 > x0 and v0 < y1 and v1 > y0
        for (x0, x1, y0, y1), _, _ in pieces
        for (u0, u1, v0, v1), _ in existing
    )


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
    curves = _colour_tracks(dash, comp, tach_max, skip_models=layers.elements)
    if not curves:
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
        raw_pieces = _raw_colour_pieces(dash, curves, support, view)
        merged_res = _merge_same_track_pieces(raw_pieces, full, view) if raw_pieces else None
        if merged_res is None:
            return
        pieces, used = merged_res
        if (
            len(layers.boxes) + len(pieces) > ROW
            or not np.array_equal(used, support)
            or _boxes_overlap_existing(pieces, layers.boxes)
        ):
            return
        layers.meters.add(key)
        for box, track, image in pieces:
            layers.add(box, track, image)
    finally:
        dash.comp_state[comp] = saved


def _fallback_changed_mask(dash, comp: int, view: tuple, candidate_models: set[int]) -> np.ndarray:
    """Pixels changed by the remaining non-candidate elements of `comp` across PROGRESS."""
    saved = dash.comp_state[comp]
    w, h = view[1] - view[0], view[3] - view[2]
    changed = np.zeros((h, w), bool)

    def keep(i: int) -> bool:
        return i not in candidate_models

    try:
        dash.set_slide(comp, "PROGRESS", frac=0.0)
        r0 = np.asarray(ds.render(dash, ds.PRES_W, keep=keep, ss=1, view=view), np.uint8)
        for frac in (0.25, 0.5, 0.75, 1.0):
            dash.set_slide(comp, "PROGRESS", frac=frac)
            rf = np.asarray(ds.render(dash, ds.PRES_W, keep=keep, ss=1, view=view), np.uint8)
            changed |= np.any(rf != r0, axis=2)
    finally:
        dash.comp_state[comp] = saved
    return changed


def _visible_models_pass(dash, view, shown, curves, opaque_set):
    out = {}
    for item in dash.drawables(opaque=opaque_set):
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
            out[i] = (box, curves[i], image, rect)
    return out


def _visible_models(dash, view, shown, curves, *, alt_slides=None, opaque_ancestors=()):
    alt_slides = alt_slides or {}
    opaque_set = set(curves) | set(opaque_ancestors)
    default_curves = {i: tr for i, tr in curves.items() if i not in alt_slides}
    visible = _visible_models_pass(dash, view, shown, default_curves, opaque_set) if default_curves else {}
    by_slide: dict[tuple[int, str], dict[int, Track]] = {}
    for i, target in alt_slides.items():
        if i in curves:
            by_slide.setdefault(target, {})[i] = curves[i]
    for (comp, slide_name), sub_curves in by_slide.items():
        saved = dash.comp_state[comp]
        try:
            dash.set_slide(comp, slide_name)
            visible.update(_visible_models_pass(dash, view, shown, sub_curves, opaque_set))
        finally:
            dash.comp_state[comp] = saved
    return visible


def _apply_foreground_for_items(dash, view, layers, items, subset_models, exclude) -> list:
    """Fold static foreground onto models in `subset_models` and return sorted layer entries."""
    foreground = None
    for j in reversed(range(len(items))):
        i = items[j][-2]
        if i in exclude:
            continue
        if i not in layers.elements:
            foreground = None
        elif i in subset_models:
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
            _, _, image, rect = subset_models[i]
            _under_foreground(image, foreground, rect)
    out = []
    for item in items:
        i = item[-2]
        if i in subset_models:
            box, track, image, _ = subset_models[i]
            out.append(((-float(item[1][3, 2]), item[-1]), box, track, image))
    return out


def _opacity_layers(dash, view, layers, models, exclude, *, alt_slides=None, opaque_ancestors=()):
    if not models:
        return
    alt_slides = alt_slides or {}
    opaque_set = layers.elements | set(opaque_ancestors)
    default_models = {i: v for i, v in models.items() if i not in alt_slides}
    entries = []
    if default_models:
        items = dash.drawables(opaque=opaque_set)
        entries.extend(_apply_foreground_for_items(dash, view, layers, items, default_models, exclude))
    by_slide: dict[tuple[int, str], dict] = {}
    for i, target in alt_slides.items():
        if i in models:
            by_slide.setdefault(target, {})[i] = models[i]
    for (comp, slide_name), sub_models in by_slide.items():
        saved = dash.comp_state[comp]
        try:
            dash.set_slide(comp, slide_name)
            items = dash.drawables(opaque=opaque_set)
            entries.extend(_apply_foreground_for_items(dash, view, layers, items, sub_models, exclude))
        finally:
            dash.comp_state[comp] = saved
    entries.sort(key=lambda e: e[0])
    for _, box, track, image in entries:
        layers.add(box, track, image)


def collect(dash, view, tach_max, shown, *, exclude=()):
    layers = Layers()
    models = {}
    alt_slides: dict[int, tuple[int, str]] = {}
    opaque_ancestors: set[int] = set()
    exclude_set = set(exclude)
    for key in ("METER_SHIFT_LIGHTS", "METER_TACH"):
        curves, comp_alt, comp_anc, full_meter, has_unsupported, _has_colour = _extract_opacity_meter(
            dash, key, tach_max
        )
        if not curves:
            continue
        curves = {i: tr for i, tr in curves.items() if i not in exclude_set}
        if not curves:
            continue
        all_anc = {a for i in curves for a in comp_anc.get(i, ())}
        visible = _visible_models(dash, view, shown, curves, alt_slides=comp_alt, opaque_ancestors=all_anc)
        if not visible:
            continue
        if has_unsupported:
            comp = dash.bound(key)
            xf_mask = _fallback_changed_mask(dash, comp, view, set(curves))
            visible = {
                i: v
                for i, v in visible.items()
                if not xf_mask[v[0][2] - view[2] : v[0][3] - view[2], v[0][0] - view[0] : v[0][1] - view[0]].any()
            }
            if not visible:
                continue
        if len(models) + len(visible) <= ROW:
            if full_meter:
                layers.meters.add(key)
                layers.elements.update(curves)
            elif not has_unsupported:
                layers.elements.update(curves)
            else:
                layers.elements.update(visible)
            models.update(visible)
            alt_slides.update({i: comp_alt[i] for i in visible if i in comp_alt})
            for i in visible:
                opaque_ancestors.update(comp_anc.get(i, ()))
    _opacity_layers(dash, view, layers, models, exclude_set, alt_slides=alt_slides, opaque_ancestors=opaque_ancestors)
    for key in ("METER_SHIFT_LIGHTS", "METER_TACH"):
        _colour_layers(dash, view, tach_max, shown, layers, key)
    return layers
