"""Anark PROGRESS / FLASH opacity and colour tracks consumed by FORZA_Dashboard."""

from __future__ import annotations

import itertools
import math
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
# Byte 61 layer mode values (dash_shader.py):
#   0   (< 0.25): linear opacity / colour-ramp (FH1, colour ramps, FH4)
#   128 (0.25..0.75): monotonic reveal-threshold wipe
#   255 (> 0.75): FM4 squared opacity (FixedFunction PS 0x820db328)
WIPE_MODE = 128
# 1..253 hold active reveal thresholds; 255 marks static/never-lit texels with a
# 2-step float32 margin so w == 0 at frac == 1.0 even under GPU rounding.
WIPE_LEVELS = 253
# Exact O(log N) spatial-bisection wipe schedule: 16 coarse bins x 2^4 = 256 bins
# (matching 8-bit BC3 alpha precision).
WIPE_COARSE_STEPS = 16
WIPE_REFINE_LEVELS = 4
# 1 LSB of Xbox 360 COLOR_FORMAT_8_8_8_8 EDRAM (0x18280186, confirmed-static #813).
EDRAM_LSB = 1.0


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
    wipe: bool = False

    def pack(self) -> bytes:
        # Byte 60: guard coverage flag (set by Layers.encode).
        # Byte 61: 128 for monotonic reveal-threshold wipe;
        #          255 for FM4 opacity tracks (FixedFunction PS 0x820db328 squares oC0.w = (tex.a * op)^2);
        #          0 for FH1 tracks (0x82185bb8 linear alpha) and colour-ramp tracks.
        mode = WIPE_MODE if self.wipe else (255 if self.square_alpha else 0)
        return (
            self.progress.pack()[:-3]
            + bytes((mode,))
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


def _static_child_curves(dash, comp: int, names: tuple[str, ...], child: int, parent: dict[str, Slide]):
    """Multiply a group's slide curves by a static-opacity child model across `names`."""
    saved = dash.comp_state[comp]
    pair: dict[str, Slide] = {}
    active_names: list[str] = []
    sigs: list[tuple] = []
    try:
        for name in names:
            dash.set_slide(comp, name)
            props, active = dash.props(child)
            if not active:
                pair[name] = Slide(parent[name].duration, ((0, 0.0, 0, 0, 0, 0),))
            else:
                op = props.get("opacity", 100.0)
                if not 0.0 <= op <= 100.0:
                    return None
                active_names.append(name)
                sigs.append(_static_signature(dash, child))
                pair[name] = _scale_slide(parent[name], op / 100.0)
    finally:
        dash.comp_state[comp] = saved
    if not active_names or any(s != sigs[0] for s in sigs[1:]):
        return None
    return pair, active_names


def _push_group_to_child(
    dash,
    group: int,
    child: int,
    parent: dict[str, Slide],
    curves: dict,
    *,
    comp: int | None,
    names: tuple[str, ...] | None,
    group_alt: tuple[int, str] | None,
    alt_slides: dict | None,
    ancestors: dict | None,
) -> bool:
    if child in curves:
        for name, factor in parent.items():
            if _full(factor):
                continue
            if not _full(curves[child][name]):
                return False
            curves[child][name] = factor
        if group_alt is not None and alt_slides is not None and child not in alt_slides:
            alt_slides[child] = group_alt
        if ancestors is not None:
            ancestors.setdefault(child, set()).add(group)
        return True
    if comp is None or names is None:
        return False
    e = dash.E[child]
    obj = dash.objs.get(e.id)
    if e.type != 1 or obj is None or obj.type != 4:
        return False
    pushed = _static_child_curves(dash, comp, names, child, parent)
    if pushed is None:
        return False
    child_pair, active_names = pushed
    curves[child] = child_pair
    if alt_slides is not None:
        if group_alt is not None:
            alt_slides[child] = group_alt
        elif "PROGRESS" not in active_names:
            alt_slides[child] = (comp, active_names[0])
    if ancestors is not None:
        ancestors.setdefault(child, set()).add(group)
    return True


def _flatten_groups(
    dash,
    curves,
    *,
    comp: int | None = None,
    names: tuple[str, ...] | None = None,
    alt_slides: dict | None = None,
    ancestors: dict | None = None,
    blocked: set[int] = frozenset(),
):
    """Anark multiplies parent and child opacity. Keep one cubic per slide
    only when one of the factors is identically constant on that slide."""
    groups = [i for i in curves if dash.objs[dash.E[i].id].type == 0]
    for group in groups:
        parent = curves.pop(group)
        group_alt = alt_slides.pop(group, None) if alt_slides is not None else None
        children = dash.children.get(group, [])
        if not children:
            return {}
        for i in children:
            if i in groups or i in blocked:
                return {}
            if not _push_group_to_child(
                dash,
                group,
                i,
                parent,
                curves,
                comp=comp,
                names=names,
                group_alt=group_alt,
                alt_slides=alt_slides,
                ancestors=ancestors,
            ):
                return {}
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


def _expand_nested_comp(
    dash,
    comp_elem: int,
    parent_slide: Slide,
    *,
    tach_max: int,
    square_alpha: bool,
) -> tuple[dict[int, Track], dict[int, set[int]]] | None:
    """Expand a static-child nested type-7 sub-component into per-model Tracks.

    Only static-child sub-components (0 active tracks on the active slide) map
    exactly onto FORZA_Dashboard's tach_max PROGRESS curve without a shader ABI
    change. Looping mode=0 flash sub-components gated by an arbitrary METER_TACH
    RPM threshold are rejected here (left for a future shader ABI that carries
    the parent RPM gate instead of reusing SHIFT_LIGHTS' 0.9 * redline).
    """
    sls = None if comp_elem in dash.behaviours else dash.slides.get(comp_elem)
    if not sls:
        return None
    si = 1 if len(sls) > 1 else 0
    sl = sls[si]
    models, has_nested = _subtree_models(dash, comp_elem)
    if has_nested or not models:
        return None
    if any(on == 1 for en in sl["entries"] for on, _ in en["tracks"]):
        return None

    saved = dash.comp_state.get(comp_elem)
    tracks: dict[int, Track] = {}
    ancestors: dict[int, set[int]] = {}
    try:
        dash.comp_state[comp_elem] = (si, 0.0)
        for m in models:
            chain = _chain_to_ancestor(dash, m, comp_elem)
            factor = 1.0
            active = True
            for n in chain:
                props, is_act = dash.props(n)
                if not is_act:
                    active = False
                    break
                factor *= max(0.0, min(100.0, props.get("opacity", 100.0))) / 100.0
            if not active or factor <= 0.0:
                continue
            tracks[m] = Track(_scale_slide(parent_slide, factor), None, tach_max, square_alpha=square_alpha)
            ancestors[m] = {comp_elem, *chain}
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


def _is_partially_excluded_group(dash, elem: int, exclude: set[int]) -> bool:
    """True when `elem` is a turning Group in `exclude` with unextracted sibling children (e.g. Viper Hub)."""
    if elem not in exclude:
        return False
    e = dash.E[elem]
    obj = dash.objs.get(e.id)
    if e.type != 1 or obj is None or obj.type != 0:
        return False
    children = dash.children.get(elem, [])
    return bool(children) and not all(c in exclude for c in children)


def _is_excluded_track(dash, elem: int, prop_name: str | None, comp: int, exclude: set[int]) -> bool:
    if not exclude:
        return False
    if elem in exclude:
        if _is_partially_excluded_group(dash, elem, exclude):
            return bool(prop_name and prop_name.startswith("rotation"))
        return True
    cur = dash.E[elem].parent
    while cur >= 0 and cur != comp:
        if cur in exclude and not _is_partially_excluded_group(dash, cur, exclude):
            return True
        cur = dash.E[cur].parent
    return False


def _classify_meter_tracks(dash, comp: int, slides: dict, names: tuple[str, ...], *, exclude: set[int] = frozenset()):
    """Inspect all active tracks on `names` for component `comp`, skipping elements in `exclude`."""
    op_curves: dict[int, dict[str, Slide]] = {}
    nested_curves: dict[int, Slide] = {}
    colour_models: set[int] = set()
    colour_tracks: dict[int, dict[str, dict[str, tuple]]] = {}
    unsupported: set[int] = set()
    excluded_tracks = 0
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
                if _is_excluded_track(dash, i, prop_name, comp, exclude):
                    excluded_tracks += 1
                    continue
                e = dash.E[i]
                obj = dash.objs.get(e.id)
                if prop_name in _COLOUR_CHANNELS and e.type == 5:
                    colour_models.add(e.parent)
                    colour_tracks.setdefault(e.parent, {}).setdefault(name, {})[prop_name] = tuple(tr["keys"])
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
    return op_curves, nested_curves, colour_models, colour_tracks, unsupported, excluded_tracks


def _eval_packed_slide(raw: bytes, t: float) -> float:
    """Evaluate a u16-quantized `Slide.pack()` buffer identically to `FORZA_Dashboard` `opacity()`."""
    _, count = struct.unpack_from("<HB", raw, 0)
    t0, v0 = struct.unpack_from("<2H", raw, 3)
    v0 /= 65535.0
    for i in range(1, count):
        k = 3 + 8 * i
        t1, v1 = struct.unpack_from("<2H", raw, k)
        v1 /= 65535.0
        if t <= t1:
            s = min(1.0, max(0.0, (t - t0) / (t1 - t0))) if t1 > t0 else (1.0 if t > t0 else 0.0)
            r = 1.0 - s
            h1, h2 = struct.unpack_from("<2H", raw, k - 4)
            v0 = r * r * r * v0 + 3 * r * r * s * (h1 / 65535.0) + 3 * r * s * s * (h2 / 65535.0) + s * s * s * v1
            break
        t0, v0 = t1, v1
    return v0


def _fit_cubic_slide(dur: int, t0: int, t1: int, fn, *, max_keys: int = 5) -> Slide | None:
    """Fit `fn(t)` in [0, 1] on `[t0, t1]` into a `<= max_keys` cubic Bezier `Slide`."""
    n_segs = max(1, min(max_keys, KEYS) - 1)
    ts = sorted({int(round(t0 + (t1 - t0) * j / n_segs)) for j in range(n_segs + 1)})
    if len(ts) < 2 or len(ts) > KEYS or ts[0] != t0 or ts[-1] != t1:
        return None
    s_grid = np.linspace(0.0, 1.0, 17)[1:-1]
    r_grid = 1.0 - s_grid
    basis = np.column_stack([3.0 * r_grid * r_grid * s_grid, 3.0 * r_grid * s_grid * s_grid])
    keys = []
    for j in range(len(ts) - 1):
        ta, tb = ts[j], ts[j + 1]
        v0 = float(np.clip(fn(ta), 0.0, 1.0))
        v1 = float(np.clip(fn(tb), 0.0, 1.0))
        ys = np.array([float(np.clip(fn(ta + s * (tb - ta)), 0.0, 1.0)) for s in s_grid])
        rhs = ys - (r_grid**3) * v0 - (s_grid**3) * v1
        h, _, _, _ = np.linalg.lstsq(basis, rhs, rcond=None)
        h1 = float(np.clip(h[0], 0.0, 1.0))
        h2 = float(np.clip(h[1], 0.0, 1.0))
        keys.append((ta, v0 * 100.0, 0, h1 * 100.0, 0, h2 * 100.0))
    keys.append((ts[-1], float(np.clip(fn(ts[-1]), 0.0, 1.0)) * 100.0, 0, -1.0, 0, -1.0))
    slide = Slide(dur, tuple(keys))
    return slide if _valid_opacity_keys(slide.keys) else None


def _chord_weights(a_t: float, c_e: np.ndarray, c0_e: np.ndarray, dc: np.ndarray, dc2: float) -> tuple[float, float]:
    """Exact 2-layer stacked linear weights `(w1, w2)` for `(1 - a_t)*B + a_t*C_e` along `c0_e -> c1_e`."""
    p = float(np.clip(np.dot(c_e - c0_e, dc) / dc2, 0.0, 1.0))
    w2 = a_t * p
    w1 = 0.0 if w2 >= 1.0 - 1e-12 else (a_t - w2) / (1.0 - w2)
    return w1, w2


def _max_two_layer_error(
    a_t: float, c_e: np.ndarray, w1: float, w2: float, c0_q: np.ndarray, c1_q: np.ndarray
) -> float:
    """Worst-case EDRAM error (in 0..255 LSBs) over all backgrounds `B in [0, 1]^3`."""
    alpha_diff = (1.0 - w2) * (1.0 - w1) - (1.0 - a_t)
    beta = (1.0 - w2) * w1 * c0_q + w2 * c1_q - a_t * c_e
    return float(np.max(np.maximum(np.abs(beta), np.abs(alpha_diff + beta)))) * 255.0


def _static_signature_no_colour(dash, elem: int, mat_idx: int) -> tuple:
    props, _ = dash.props(elem)
    sig = tuple(sorted((k, v) for k, v in props.items() if k != "opacity"))
    mprops, _ = dash.props(mat_idx)
    msig = tuple(sorted((k, v) for k, v in mprops.items() if k not in _COLOUR_CHANNELS))
    return (sig, msig)


def _dual_flash_slides(
    dash,
    comp: int,
    flash_dur: int,
    model: int,
    mat_idx: int,
    c0_e: np.ndarray,
    dc: np.ndarray,
    dc2: float,
    c0_q: np.ndarray,
    c1_q: np.ndarray,
    *,
    square_alpha: bool,
) -> tuple[Slide, Slide] | None:
    """Build and verify constant 2-layer FLASH slides matching the static `(opacity, diffuse)` hold."""
    saved = dash.comp_state[comp]
    try:
        dash.set_slide(comp, "FLASH")
        props, active = dash.props(model)
        if not active:
            return None
        op_fl = float(props.get("opacity", 100.0))
        if not 0.0 <= op_fl <= 100.0:
            return None
        mprops, _ = dash.props(mat_idx)
        mat_obj = dash.objs.get(dash.E[mat_idx].id)
        amb = mat_obj.props["ambient"] if mat_obj is not None and "ambient" in mat_obj.props else [1.0, 1.0, 1.0, 1.0]
        c_fl_srgb = [
            float(mprops[ch]) / 255.0 if ch in mprops else float(amb[j]) for j, ch in enumerate(_COLOUR_CHANNELS)
        ]
    finally:
        dash.comp_state[comp] = saved
    u_fl = op_fl / 100.0
    a_fl = u_fl * u_fl if square_alpha else u_fl
    c_fl_e = np.array([ds.srgb_to_edram(x) for x in c_fl_srgb], dtype=np.float64)
    w1_fl, w2_fl = _chord_weights(a_fl, c_fl_e, c0_e, dc, dc2)
    f1 = Slide(flash_dur, ((0, w1_fl * 100.0, 0, 0, 0, 0),))
    f2 = Slide(flash_dur, ((0, w2_fl * 100.0, 0, 0, 0, 0),))
    err = _max_two_layer_error(
        a_fl, c_fl_e, _eval_packed_slide(f1.pack(), 0.0), _eval_packed_slide(f2.pack(), 0.0), c0_q, c1_q
    )
    return (f1, f2) if err < EDRAM_LSB else None


def _ancestors_opaque_active(dash, model: int) -> bool:
    """Return True iff every ancestor of `model` up to the scene root is active at 100% opacity."""
    cur = dash.E[model].parent
    while cur >= 0:
        props, active = dash.props(cur)
        if not active or float(props.get("opacity", 100.0)) != 100.0:
            return False
        cur = dash.E[cur].parent
    return True


def _dual_model_rgb_keys(dash, comp: int, names: tuple[str, ...], model: int, rgb_by_slide: dict):
    """Validate an untextured solid-colour model across `names` and return `(mat_idx, rgb_keys)` or `None`."""
    e = dash.E[model]
    obj = dash.objs.get(e.id)
    mat = dash._mat_child.get(model)
    if e.type != 1 or obj is None or obj.type != 4 or mat is None:
        return None
    if any(dash.E[c].type == 6 for c in dash.children.get(mat.index, [])):
        return None
    if "PROGRESS" not in rgb_by_slide or any(n != "PROGRESS" for n in rgb_by_slide):
        return None
    saved = dash.comp_state[comp]
    try:
        sigs = []
        for name in names:
            dash.set_slide(comp, name)
            _, active = dash.props(model)
            if not active or not _ancestors_opaque_active(dash, model):
                return None
            sigs.append(_static_signature_no_colour(dash, model, mat.index))
        if any(s != sigs[0] for s in sigs[1:]):
            return None
        dash.set_slide(comp, "PROGRESS")
        mprops_p, _ = dash.props(mat.index)
    finally:
        dash.comp_state[comp] = saved
    mat_obj = dash.objs.get(mat.id)
    amb = mat_obj.props["ambient"] if mat_obj is not None and "ambient" in mat_obj.props else [1.0, 1.0, 1.0, 1.0]
    rgb_prog = rgb_by_slide["PROGRESS"]
    rgb_keys = tuple(
        rgb_prog[ch]
        if ch in rgb_prog
        else ((0, float(mprops_p[ch]) if ch in mprops_p else float(amb[j]) * 255.0, 0, 0, 0, 0),)
        for j, ch in enumerate(_COLOUR_CHANNELS)
    )
    return mat.index, rgb_keys


def _cubic_bezier_extrema(keys: tuple) -> list[float]:
    """Return exact interior timestamps where a cubic Bezier track's derivative vanishes."""
    out: list[float] = []
    for k0, k1 in itertools.pairwise(keys):
        t0, v0, _, h1, _, h2 = k0
        t1, v1 = k1[0], k1[1]
        if t1 <= t0:
            continue
        d0, d1, d2 = h1 - v0, h2 - h1, v1 - h2
        a, b, c = d0 - 2.0 * d1 + d2, d1 - d0, d0
        roots: list[float] = []
        if abs(a) > 1e-12:
            disc = b * b - a * c
            if disc >= 0.0:
                sq = disc**0.5
                roots.extend(((-b - sq) / a, (-b + sq) / a))
        elif abs(b) > 1e-12:
            roots.append(-c / (2.0 * b))
        for s in roots:
            if 0.0 < s < 1.0:
                out.append(float(t0 + s * (t1 - t0)))
    return out


def _dual_verification_samples(
    dur: int, t0: int, t1: int, all_tracks: tuple, fitted_slides: tuple[Slide, Slide]
) -> list[float]:
    """Dense global + per-segment + endpoint-clustered samples plus exact cubic extrema."""
    knots = {0.0, float(dur)}
    extrema: list[float] = []
    for ks in (*all_tracks, *(sl.keys for sl in fitted_slides)):
        for k in ks:
            t = float(k[0])
            if 0.0 <= t <= dur:
                knots.add(t)
        extrema.extend(t for t in _cubic_bezier_extrema(ks) if 0.0 <= t <= dur)
    ordered = sorted(knots)
    samples = set(ordered) | set(extrema) | {float(t) for t in np.linspace(float(t0), float(t1), 1001)}
    seg_s = (
        *(k / 16.0 for k in range(1, 16)),
        *((k / 16.0) ** 2 for k in range(1, 5)),
        *(1.0 - (k / 16.0) ** 2 for k in range(1, 5)),
    )
    for ta, tb in itertools.pairwise(ordered):
        span = tb - ta
        for s in seg_s:
            samples.add(ta + s * span)
    return sorted(samples)


def _verify_two_layer_progress(
    dur: int,
    t0: int,
    t1: int,
    all_tracks: tuple,
    prog1: Slide,
    prog2: Slide,
    eval_true,
    c0_q: np.ndarray,
    c1_q: np.ndarray,
) -> bool:
    """Verify u16-quantized 2-layer error < EDRAM_LSB across dense samples + local bracket refinement."""
    raw1, raw2 = prog1.pack(), prog2.pack()

    def err_at(tc: float) -> float:
        a_t, ce = eval_true(tc)
        return _max_two_layer_error(a_t, ce, _eval_packed_slide(raw1, tc), _eval_packed_slide(raw2, tc), c0_q, c1_q)

    samples = _dual_verification_samples(dur, t0, t1, all_tracks, (prog1, prog2))
    errs = [err_at(tc) for tc in samples]
    if max(errs) >= EDRAM_LSB:
        return False
    # Two-level bracketed local refinement around the highest-error samples to catch sharp endpoint spikes.
    ranked = sorted(range(len(errs)), key=lambda idx: errs[idx], reverse=True)[:8]
    brackets = [(samples[max(0, idx - 1)], samples[min(len(samples) - 1, idx + 1)]) for idx in ranked]
    for _ in range(2):
        next_brackets = []
        for lo, hi in brackets:
            if hi <= lo:
                continue
            grid = np.linspace(lo, hi, 33)
            g_errs = [err_at(float(tc)) for tc in grid]
            best = int(np.argmax(g_errs))
            if g_errs[best] >= EDRAM_LSB:
                return False
            next_brackets.append((float(grid[max(0, best - 1)]), float(grid[min(len(grid) - 1, best + 1)])))
        brackets = next_brackets
    return True


def _decompose_opacity_rgb_model(
    dash,
    comp: int,
    slides: dict,
    names: tuple[str, ...],
    model: int,
    op_slide: Slide,
    rgb_by_slide: dict[str, dict[str, tuple]],
    tach_max: float,
    *,
    square_alpha: bool,
) -> tuple[Track, Track, np.ndarray, np.ndarray] | None:
    """Decompose an animated-opacity + animated-solid-colour model into two exact `byte 61 = 0` layers.

    For an untextured model whose E-space colour curve `C_T(t) = sqrt(srgb_to_linear(C(t)))` stays
    within `< EDRAM_LSB` of the chord `C0_e -> C1_e`, stacking Layer A (`C0_e`, weight `w1`) under
    Layer B (`C1_e`, weight `w2 = a_T * p`, `w1 = (a_T - w2) / (1 - w2)`) reproduces FM4's squared
    opacity + RGB blend with `< 1` EDRAM LSB worst-case error across all backgrounds `B in [0, 1]^3`.
    """
    resolved = _dual_model_rgb_keys(dash, comp, names, model, rgb_by_slide)
    if resolved is None:
        return None
    mat_idx, rgb_keys = resolved
    dur = op_slide.duration
    all_tracks = (op_slide.keys, *rgb_keys)
    t0 = int(min(k[0][0] for k in all_tracks))
    t1 = int(max(k[-1][0] for k in all_tracks))
    if not (0 <= t0 < t1 <= dur < 65536):
        return None

    c0_e = np.array([ds.srgb_to_edram(ds.track_value(k, t0) / 255.0) for k in rgb_keys], dtype=np.float64)
    c1_e = np.array([ds.srgb_to_edram(ds.track_value(k, t1) / 255.0) for k in rgb_keys], dtype=np.float64)
    dc = c1_e - c0_e
    dc2 = float(np.dot(dc, dc))
    if dc2 <= 1e-12:
        return None
    c0_u8 = np.rint(c0_e * 255.0).astype(np.uint8)
    c1_u8 = np.rint(c1_e * 255.0).astype(np.uint8)
    c0_q = c0_u8.astype(np.float64) / 255.0
    c1_q = c1_u8.astype(np.float64) / 255.0

    def eval_true(t: float) -> tuple[float, np.ndarray]:
        u = max(0.0, min(1.0, ds.track_value(op_slide.keys, t) / 100.0))
        a_t = u * u if square_alpha else u
        ce = np.array([ds.srgb_to_edram(ds.track_value(k, t) / 255.0) for k in rgb_keys], dtype=np.float64)
        return a_t, ce

    prog1 = _fit_cubic_slide(dur, t0, t1, lambda t: _chord_weights(*eval_true(t), c0_e, dc, dc2)[0])
    prog2 = _fit_cubic_slide(dur, t0, t1, lambda t: _chord_weights(*eval_true(t), c0_e, dc, dc2)[1])
    if prog1 is None or prog2 is None:
        return None
    if not _verify_two_layer_progress(dur, t0, t1, all_tracks, prog1, prog2, eval_true, c0_q, c1_q):
        return None

    flash1 = flash2 = None
    shift = "FLASH" in names
    if shift:
        fl = _dual_flash_slides(
            dash, comp, slides["FLASH"]["dur"], model, mat_idx, c0_e, dc, dc2, c0_q, c1_q, square_alpha=square_alpha
        )
        if fl is None:
            return None
        flash1, flash2 = fl

    t_max = 0 if shift else int(tach_max)
    return (
        Track(prog1, flash1, t_max, square_alpha=False),
        Track(prog2, flash2, t_max, square_alpha=False),
        c0_u8,
        c1_u8,
    )


def _resolve_dual_models(
    dash,
    comp: int,
    slides: dict,
    names: tuple[str, ...],
    op_curves: dict,
    nested_curves: dict,
    colour_models: set[int],
    colour_tracks: dict,
    unsupported: set[int],
    tach_max: float,
    *,
    square_alpha: bool,
) -> dict[int, tuple[Track, Track, np.ndarray, np.ndarray]]:
    """Decompose eligible simultaneous opacity + solid-RGB models, removing them from `op_curves`/`colour_models`."""
    dual: dict[int, tuple[Track, Track, np.ndarray, np.ndarray]] = {}
    animated_ancestors = unsupported | set(op_curves) | set(nested_curves)
    for m in sorted(set(op_curves) & colour_models):
        if m in unsupported:
            continue
        parent = dash.E[m].parent
        if parent >= 0 and _has_ancestor(dash, parent, -1, animated_ancestors):
            continue
        if "PROGRESS" not in op_curves[m] or any(n != "PROGRESS" for n in op_curves[m]):
            continue
        decomp = _decompose_opacity_rgb_model(
            dash,
            comp,
            slides,
            names,
            m,
            op_curves[m]["PROGRESS"],
            colour_tracks.get(m, {}),
            tach_max,
            square_alpha=square_alpha,
        )
        if decomp is not None:
            dual[m] = decomp
            op_curves.pop(m)
            colour_models.discard(m)
    return dual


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


def _extract_opacity_meter(dash, key: str, tach_max: float, *, exclude: set[int] = frozenset()):
    """Extract opacity, decomposed 2-layer opacity+RGB, and static-child nested type-7 tracks for `key`.

    Returns `(tracks, dual_layers, alt_slides, opaque_ancestors, full_meter, has_unsupported, has_colour)`
    where `full_meter` is True iff every non-excluded animated track on `comp` is accounted for.
    """
    empty = ({}, {}, {}, {}, False, False, False)
    comp = dash.bound(key)
    shift = key == "METER_SHIFT_LIGHTS"
    if comp is None or (shift and dash.behaviours.get(comp) != "SHIFT_LIGHTS"):
        return empty
    if not shift and not (0 < tach_max < 65536 and int(tach_max) == tach_max):
        return empty
    names = ("PROGRESS", "FLASH") if shift else ("PROGRESS",)
    slides = {s["name"].upper(): s for s in dash.slides.get(comp, [])}
    classified = _classify_meter_tracks(dash, comp, slides, names, exclude=exclude)
    if classified is None:
        return empty
    op_curves, nested_curves, colour_models, colour_tracks, unsupported, excluded_tracks = classified
    sq = bool(getattr(dash, "is_fm4", False))
    dual_layers = _resolve_dual_models(
        dash,
        comp,
        slides,
        names,
        op_curves,
        nested_curves,
        colour_models,
        colour_tracks,
        unsupported,
        tach_max,
        square_alpha=sq,
    )
    if shift and (colour_models or unsupported or nested_curves):
        return empty

    blocked = unsupported | colour_models
    op_curves = {i: pair for i, pair in op_curves.items() if not _has_ancestor(dash, i, comp, blocked)}
    nested_curves = {c: sl for c, sl in nested_curves.items() if not _has_ancestor(dash, c, comp, blocked)}
    if not op_curves and not nested_curves and not dual_layers:
        # All active tracks on this meter were already extracted as DSF needles.
        only_excluded = bool(excluded_tracks) and not unsupported and not colour_models
        return ({}, {}, {}, {}, only_excluded, bool(unsupported), bool(colour_models))

    alt_slides = _resolve_opacity_slides(dash, comp, slides, names, op_curves)
    if alt_slides is None:
        return ({}, {}, {}, {}, False, True, bool(colour_models))
    had_op = bool(op_curves)
    ancestors: dict[int, set[int]] = {}
    op_curves = _flatten_groups(
        dash,
        op_curves,
        comp=comp,
        names=names,
        alt_slides=alt_slides,
        ancestors=ancestors,
        blocked=blocked | set(dual_layers),
    )
    flatten_failed = had_op and not op_curves
    if not op_curves and not nested_curves and not dual_layers:
        return ({}, {}, {}, {}, False, True, bool(colour_models))

    tracks: dict[int, Track] = {
        i: Track(pair["PROGRESS"], pair.get("FLASH"), 0 if shift else int(tach_max), square_alpha=sq)
        for i, pair in op_curves.items()
    }
    nested_failed = False
    for c, parent_slide in nested_curves.items():
        expanded = _expand_nested_comp(dash, c, parent_slide, tach_max=int(tach_max), square_alpha=sq)
        if expanded is None:
            nested_failed = True
            continue
        sub_tracks, sub_anc = expanded
        if any(m in tracks or m in dual_layers for m in sub_tracks):
            nested_failed = True
            continue
        tracks.update(sub_tracks)
        ancestors.update(sub_anc)

    has_unsupported = bool(unsupported) or nested_failed or flatten_failed
    full_meter = not has_unsupported and not colour_models
    return tracks, dual_layers, alt_slides, ancestors, full_meter, has_unsupported, bool(colour_models)


def _tracks(dash, key, tach_max):
    """Only opacity-only components with the same visible model on both slides."""
    tracks, dual_layers, _alt, _anc, full_meter, _unsup, _col = _extract_opacity_meter(dash, key, tach_max)
    return tracks if full_meter and not dual_layers else {}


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


def _voronoi_fill(val: np.ndarray, mask: np.ndarray) -> np.ndarray:
    """Extend a scalar field from `mask` to all pixels via Jump Flooding nearest-neighbour."""
    h, w = mask.shape
    yy, xx = np.mgrid[0:h, 0:w].astype(np.int32)
    sy = np.where(mask, yy, -1)
    sx = np.where(mask, xx, -1)
    best_d2 = np.where(mask, 0, np.int32(1 << 29))
    step = 1
    while step < max(h, w):
        step <<= 1
    step >>= 1
    while step >= 1:
        for dy in (-step, 0, step):
            y0_d, y1_d = max(0, dy), min(h, h + dy)
            y0_s, y1_s = max(0, -dy), min(h, h - dy)
            if y0_d >= y1_d:
                continue
            for dx in (-step, 0, step):
                if dy == 0 and dx == 0:
                    continue
                x0_d, x1_d = max(0, dx), min(w, w + dx)
                x0_s, x1_s = max(0, -dx), min(w, w - dx)
                if x0_d >= x1_d:
                    continue
                cy = sy[y0_s:y1_s, x0_s:x1_s]
                cx = sx[y0_s:y1_s, x0_s:x1_s]
                valid = cy >= 0
                if not valid.any():
                    continue
                dy_c = yy[y0_d:y1_d, x0_d:x1_d] - cy
                dx_c = xx[y0_d:y1_d, x0_d:x1_d] - cx
                d2 = dy_c * dy_c + dx_c * dx_c
                better = valid & (d2 < best_d2[y0_d:y1_d, x0_d:x1_d])
                if better.any():
                    best_d2[y0_d:y1_d, x0_d:x1_d] = np.where(better, d2, best_d2[y0_d:y1_d, x0_d:x1_d])
                    sy[y0_d:y1_d, x0_d:x1_d] = np.where(better, cy, sy[y0_d:y1_d, x0_d:x1_d])
                    sx[y0_d:y1_d, x0_d:x1_d] = np.where(better, cx, sx[y0_d:y1_d, x0_d:x1_d])
        step >>= 1
    return val[np.maximum(sy, 0), np.maximum(sx, 0)]


def _pad_edge_block(arr: np.ndarray, cw: int, ch: int) -> np.ndarray:
    """Place `arr` (th, tw, ...) at (1, 1) inside a (ch, cw, ...) BC3-aligned canvas with edge clamping."""
    th, tw = arr.shape[:2]
    out = np.empty((ch, cw, *arr.shape[2:]), arr.dtype)
    out[1 : 1 + th, 1 : 1 + tw] = arr
    out[0, 1 : 1 + tw] = arr[0]
    out[1 + th :, 1 : 1 + tw] = arr[-1:]
    out[:, 0] = out[:, 1]
    out[:, 1 + tw :] = out[:, tw : tw + 1]
    return out


def _filtered_wipe_tile(
    full_edram: np.ndarray,
    t_act: np.ndarray,
    changed: np.ndarray,
    box: tuple[int, int, int, int],
    tile_rect: tuple[int, int, int, int],
    protect_rects: list[tuple[float, float, float, float]],
) -> np.ndarray:
    """Build a BC3-block-aligned wipe tile: sRGB(E_full^2) RGB + 1..253 reveal-threshold alpha (255 = static)."""
    from PIL import Image

    a, b, c, d = tile_rect
    tw, th = b - a, d - c
    cw, ch = ((tw + 5) // 4) * 4, ((th + 5) // 4) * 4

    # Encode full EDRAM state into the same sRGB(E^2) space as base artwork.
    full_srgb = ds.edram_to_srgb_u8(full_edram.astype(np.float32) * np.float32(1.0 / 255.0))
    rgb_res = np.asarray(Image.fromarray(full_srgb, mode="RGB").resize((tw, th), Image.LANCZOS), np.uint8)
    pad_rgb = _pad_edge_block(rgb_res, cw, ch)

    # Extend t_act smoothly across static neighbours before bilinear resizing so silhouette
    # boundaries and 4x4 BC3 alpha blocks never mix active thresholds with 255.
    t_smooth = _voronoi_fill(t_act, changed)
    t_res = np.asarray(Image.fromarray(t_smooth, mode="F").resize((tw, th), Image.BILINEAR), np.float32)
    pad_t = _pad_edge_block(t_res, cw, ch)

    # Build protected mask for live digit/gear cells and sibling layer rects inside the wipe bbox.
    prot = np.zeros((ch, cw), bool)
    x0, x1, y0, y1 = box
    dx, dy = max(1e-9, float(x1 - x0)), max(1e-9, float(y1 - y0))
    for rx0, rx1, ry0, ry1 in protect_rects:
        if rx1 <= x0 or rx0 >= x1 or ry1 <= y0 or ry0 >= y1:
            continue
        u0 = max(0, int(np.floor((rx0 - x0) * tw / dx)))
        u1 = min(cw, int(np.ceil((rx1 - x0) * tw / dx)) + 2)
        v0 = max(0, int(np.floor((ry0 - y0) * th / dy)))
        v1 = min(ch, int(np.ceil((ry1 - y0) * th / dy)) + 2)
        if u1 > u0 and v1 > v0:
            prot[v0:v1, u0:u1] = True

    # Active mask at tile resolution (BOX keeps any sub-pixel changed contribution nonzero).
    ch_u8 = changed.astype(np.uint8) * 255
    ch_res = np.asarray(Image.fromarray(ch_u8, mode="L").resize((tw, th), Image.BOX), np.uint8) > 0
    pad_ch = np.zeros((ch, cw), bool)
    pad_ch[1 : 1 + th, 1 : 1 + tw] = ch_res
    # Dilate by 1 texel for bilinear tap safety, then expand only blocks that contain at least one
    # unprotected active texel to whole 4x4 BC3 blocks (blocks shared with protected rects keep
    # protected texels at 255 so w == 0 there; unprotected wipe neighbors inside those shared blocks
    # incur 8-level BC3 alpha quantization against 255).
    dil = pad_ch.copy()
    dil[1:] |= pad_ch[:-1]
    dil[:-1] |= pad_ch[1:]
    dil[:, 1:] |= pad_ch[:, :-1]
    dil[:, :-1] |= pad_ch[:, 1:]
    blk_active = (dil & ~prot).reshape(ch // 4, 4, cw // 4, 4).any(axis=(1, 3))
    tex_active = np.repeat(np.repeat(blk_active, 4, axis=0), 4, axis=1)

    t_byte = np.clip(np.rint(pad_t * WIPE_LEVELS + 0.5), 1, WIPE_LEVELS).astype(np.uint8)
    pad_a = np.where(tex_active & ~prot, t_byte, np.uint8(255))
    return np.concatenate((pad_rgb, pad_a[..., None]), axis=-1)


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
        if not tracks[index].tach_max or tracks[index].wipe:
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
    wipes: dict = field(default_factory=dict)

    def add(self, box, track, image, *, wipe_data=None):
        if track not in self.tracks:
            self.tracks.append(track)
        idx = len(self.images)
        self.images.append(image)
        self.boxes.append((box, self.tracks.index(track)))
        if wipe_data is not None:
            self.wipes[idx] = wipe_data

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
        digit_rects = [d[:4] for d in digs]
        guards = list(_guard_boxes(self.boxes, self.tracks, digs)) if coverage else []
        for i, (box, index) in enumerate(self.boxes):
            x0, x1, y0, y1 = box
            a, b, c, d = tiles[i]
            if i in self.wipes:
                other_layers = [ob for j, (ob, _) in enumerate(self.boxes) if j != i]
                t_act, changed = self.wipes[i]
                padded = _filtered_wipe_tile(
                    self.images[i][:, :, :3], t_act, changed, box, tiles[i], digit_rects + other_layers
                )
                plan.blit(a - 1, c - 1, Image.fromarray(padded))
            else:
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


def _channels(dash, slide, *, skip_models=()):
    """Collect pure-RGB (diffuse.r/g/b) tracks on `slide`, skipping already-extracted opacity models."""
    channels = {}
    for entry in slide["entries"]:
        for on, index in entry["tracks"]:
            if on != 1:
                continue
            tr = dash.bgf["tracks"][index]
            channel = ds.HP.get(tr["prop"] & 0xFFFFFF)
            if channel in _COLOUR_CHANNELS:
                model = dash.E[tr["elem"]].parent
                if model in skip_models:
                    return {}
                channels.setdefault(model, {})[channel] = tr["keys"]
            elif channel == "opacity" and dash.E[tr["elem"]].type == 1 and tr["elem"] in skip_models:
                continue
            elif channel == "opacity" and dash.E[tr["elem"]].type == 7:
                sub_models, has_nested = _subtree_models(dash, tr["elem"])
                if not has_nested and sub_models and all(m in skip_models for m in sub_models):
                    continue
                return {}
            else:
                return {}
    return channels


def _colour_tracks(dash, comp, tach_max, *, skip_models=()):
    """A pure-RGB ramp (fixed opacity) can also end in a FLASH slide holding its endpoint."""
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
        constants = _channels(dash, hold, skip_models=skip_models)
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
        if (
            not pieces
            or len(layers.boxes) + len(pieces) > ROW
            or not np.array_equal(used, support)
            or _boxes_overlap_existing(pieces, layers.boxes)
        ):
            return
        layers.meters.add(key)
        for box, track, image in pieces:
            layers.add(box, track, image)
    finally:
        dash.comp_state[comp] = saved


def _fallback_changed_mask(dash, view: tuple, excluded: set[int], native_meters: set[str]) -> np.ndarray:
    """Pixels changed by all remaining non-native RPM_METERS across digital_dash.RPM_STEPS."""
    from dsfforza.convert import digital_dash as dd

    comps = [c for k in dd.RPM_METERS if k not in native_meters and (c := dash.bound(k)) is not None]
    w, h = view[1] - view[0], view[3] - view[2]
    changed = np.zeros((h, w), bool)
    if not comps:
        return changed
    saved = {c: dash.comp_state[c] for c in comps}

    def keep(i: int) -> bool:
        return i not in excluded and dash.E[i].type != 4

    try:
        for c in comps:
            dash.set_slide(c, "PROGRESS", frac=0.0)
        frames = [[d for d in dash.drawables() if keep(d[-2])]]
        for k in range(1, dd.RPM_STEPS + 1):
            frac = k / dd.RPM_STEPS
            for c in comps:
                dash.set_slide(c, "PROGRESS", frac=frac)
            frames.append([d for d in dash.drawables() if keep(d[-2])])
    finally:
        for c, st in saved.items():
            dash.comp_state[c] = st
    it = ds.iter_frame_diffs_rgb(dash, frames, ds.PRES_W, view=view)
    _, base_u8 = next(it)
    for dirty, crop_u8 in it:
        if crop_u8 is None:
            continue
        x0, x1, y0, y1 = dirty
        changed[y0:y1, x0:x1] |= np.any(crop_u8 != base_u8[y0:y1, x0:x1], axis=2)
    return changed


def _filter_disjoint_partial(
    dash, view: tuple, visible: dict, base_excluded: set[int], native_meters: set[str]
) -> dict:
    """Drop any partial-extraction candidate overlapping remaining fallback pixels, iterating to a fixpoint."""
    kept = dict(visible)
    while kept:
        xf_mask = _fallback_changed_mask(dash, view, base_excluded | set(kept), native_meters)
        nxt = {
            i: v
            for i, v in kept.items()
            if not xf_mask[v[0][2] - view[2] : v[0][3] - view[2], v[0][0] - view[0] : v[0][1] - view[0]].any()
        }
        if len(nxt) == len(kept):
            return kept
        kept = nxt
    return {}


def _visible_models_pass(dash, view, shown, curves, dual_layers, opaque_set):
    out = {}
    dual_rejected = False
    for item in dash.drawables(opaque=opaque_set):
        i = item[-2]
        if i not in curves and i not in dual_layers:
            continue
        result = _layer(dash, item, view)
        if not result:
            continue
        box, image = result
        x0, x1, y0, y1 = box
        rect = np.s_[y0 - view[2] : y1 - view[2], x0 - view[0] : x1 - view[0]]
        if not shown[rect].any():
            continue
        if i in dual_layers:
            alpha = image[:, :, 3]
            if ((alpha != 0) & (alpha != 255)).any():
                dual_rejected = True
                continue
            track_a, track_b, c0_u8, c1_u8 = dual_layers[i]
            mask = alpha == 255
            img_a = np.zeros_like(image)
            img_b = np.zeros_like(image)
            img_a[mask, :3] = c0_u8
            img_b[mask, :3] = c1_u8
            img_a[:, :, 3] = alpha
            img_b[:, :, 3] = alpha
            out[i] = (box, [(track_a, img_a), (track_b, img_b)], rect)
        else:
            out[i] = (box, [(curves[i], image)], rect)
    return out, dual_rejected


def _visible_models(dash, view, shown, curves, *, dual_layers=None, alt_slides=None, opaque_ancestors=()):
    dual_layers = dual_layers or {}
    alt_slides = alt_slides or {}
    opaque_set = set(curves) | set(dual_layers) | set(opaque_ancestors)
    default_curves = {i: tr for i, tr in curves.items() if i not in alt_slides}
    default_dual = {i: dl for i, dl in dual_layers.items() if i not in alt_slides}
    if default_curves or default_dual:
        visible, dual_rejected = _visible_models_pass(dash, view, shown, default_curves, default_dual, opaque_set)
    else:
        visible, dual_rejected = {}, False
    by_slide: dict[tuple[int, str], dict[int, Track]] = {}
    for i, target in alt_slides.items():
        if i in curves:
            by_slide.setdefault(target, {})[i] = curves[i]
    for (comp, slide_name), sub_curves in by_slide.items():
        saved = dash.comp_state[comp]
        try:
            dash.set_slide(comp, slide_name)
            sub_vis, sub_rej = _visible_models_pass(dash, view, shown, sub_curves, {}, opaque_set)
            visible.update(sub_vis)
            dual_rejected = dual_rejected or sub_rej
        finally:
            dash.comp_state[comp] = saved
    return visible, dual_rejected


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
            _, pairs, rect = subset_models[i]
            for _, image in pairs:
                _under_foreground(image, foreground, rect)
    out = []
    for item in items:
        i = item[-2]
        if i in subset_models:
            box, pairs, _ = subset_models[i]
            for sub_idx, (track, image) in enumerate(pairs):
                out.append(((-float(item[1][3, 2]), item[-1], sub_idx), box, track, image))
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


def _split_dynamic_span(frames_drawables: list[list]) -> tuple[int, int]:
    """Return `(prefix, suffix)` lengths of drawables identical across all frames."""
    ref = frames_drawables[0]
    pref = len(ref)
    for fr in frames_drawables[1:]:
        n = min(pref, len(fr))
        k = 0
        while k < n and ds._drawable_key(ref[k]) == ds._drawable_key(fr[k]):
            k += 1
        pref = k
    suff = len(ref) - pref
    for fr in frames_drawables[1:]:
        n = min(suff, len(fr) - pref)
        k = 0
        while k < n and ds._drawable_key(ref[len(ref) - 1 - k]) == ds._drawable_key(fr[len(fr) - 1 - k]):
            k += 1
        suff = k
    return pref, suff


def _update_channel_monotonic(
    cur_sub: np.ndarray,
    b_sub: np.ndarray,
    d_sub: np.ndarray,
    sgn_sub: np.ndarray,
    abs_d_sub: np.ndarray,
    prev_s_sub: np.ndarray,
    sub_ch: np.ndarray,
) -> bool:
    """Verify per-pixel, per-channel monotonicity along `base -> full` within EDRAM_LSB and update `prev_s_sub`."""
    if not sub_ch.any():
        return True
    # 8-bit EDRAM rounding of a monotonic blend stays in [-0.5, |d| + 0.5] and drops by <= 1 LSB.
    delta = cur_sub - b_sub
    prog = delta * sgn_sub
    bad_ch = (
        ((d_sub == 0) & (np.abs(delta) > EDRAM_LSB))
        | (prog < -EDRAM_LSB)
        | (prog > abs_d_sub + EDRAM_LSB)
        | (prev_s_sub - prog > EDRAM_LSB)
    )
    if bad_ch[sub_ch].any():
        return False
    np.maximum(prev_s_sub, prog, out=prev_s_sub)
    return True


def _dropped_outside_dirty(ch_crop: np.ndarray, prev_s: np.ndarray, oy0: int, oy1: int, ox0: int, ox1: int) -> bool:
    """Return True if any changed pixel outside the current dirty slice previously progressed past EDRAM_LSB."""
    bh, bw = ch_crop.shape
    if oy0 == 0 and oy1 == bh and ox0 == 0 and ox1 == bw:
        return False
    out_ch = ch_crop.copy()
    out_ch[oy0:oy1, ox0:ox1] = False
    return bool(out_ch.any() and (prev_s[out_ch] > EDRAM_LSB).any())


def _coarse_wipe_bins(
    crops: list[tuple],
    base_u8: np.ndarray,
    full_u8: np.ndarray,
    shown: np.ndarray,
) -> tuple | None:
    """Verify monotonic reveal fidelity over the coarse sweep and return per-pixel coarse bins.

    Accepts iff changed pixels exist on `shown`, every changed pixel progresses monotonically
    per channel from `base` toward `full` within `EDRAM_LSB`, and the mean EDRAM reconstruction
    error across all ever-changing shown pixels (including transient/returning pixels) is <
    `EDRAM_LSB` (1/255 of Xbox 360 COLOR_FORMAT_8_8_8_8 EDRAM 0x18280186).
    """
    n_coarse = len(crops)
    b_f = base_u8.astype(np.float32)
    f_f = full_u8.astype(np.float32)
    d_f = f_f - b_f
    changed = (np.max(np.abs(d_f), axis=-1) > EDRAM_LSB) & shown
    if not changed.any():
        return None
    ever = changed.copy()
    for dirty, crop_u8 in crops:
        if crop_u8 is None:
            continue
        x0, x1, y0, y1 = dirty
        ever[y0:y1, x0:x1] |= (
            np.max(np.abs(crop_u8.astype(np.float32) - b_f[y0:y1, x0:x1]), axis=-1) > EDRAM_LSB
        ) & shown[y0:y1, x0:x1]

    ys, xs = np.nonzero(changed)
    bx0, bx1, by0, by1 = int(xs.min()), int(xs.max()) + 1, int(ys.min()), int(ys.max()) + 1
    bh, bw = by1 - by0, bx1 - bx0
    ch_crop = changed[by0:by1, bx0:bx1]
    b_crop = b_f[by0:by1, bx0:bx1]
    d_crop = d_f[by0:by1, bx0:bx1]
    d2_crop = np.sum(d_crop * d_crop, axis=-1)
    inv_d2 = np.where(ch_crop, 1.0 / np.maximum(d2_crop, 1e-6), 0.0)

    bin_idx = np.full((bh, bw), n_coarse - 1, np.int32)
    prev_hi = np.zeros((bh, bw), bool)
    prev_a = np.zeros((bh, bw), np.float32)
    prev_s = np.zeros((bh, bw, 3), np.float32)
    sgn, abs_d = np.sign(d_crop), np.abs(d_crop)
    err_sum = 0.0
    ever_count = int(ever.sum())

    for k, (dirty, crop_u8) in enumerate(crops, start=1):
        if crop_u8 is None:
            if (prev_s[ch_crop] > EDRAM_LSB).any():
                return None
            continue
        cx0, cx1, cy0, cy1 = dirty
        sub_c = crop_u8.astype(np.float32)
        # Transient/returning error on shown pixels outside `changed` (e.g. passing needles).
        ret_mask = ever[cy0:cy1, cx0:cx1] & (~changed[cy0:cy1, cx0:cx1])
        if ret_mask.any():
            err_sum += float(np.max(np.abs(sub_c - b_f[cy0:cy1, cx0:cx1]), axis=-1)[ret_mask].sum())
        ix0, ix1 = max(cx0, bx0), min(cx1, bx1)
        iy0, iy1 = max(cy0, by0), min(cy1, by1)
        if ix1 <= ix0 or iy1 <= iy0:
            if (prev_s[ch_crop] > EDRAM_LSB).any():
                return None
            continue
        oy0, oy1, ox0, ox1 = iy0 - by0, iy1 - by0, ix0 - bx0, ix1 - bx0
        if _dropped_outside_dirty(ch_crop, prev_s, oy0, oy1, ox0, ox1):
            return None
        cur_sub = sub_c[iy0 - cy0 : iy1 - cy0, ix0 - cx0 : ix1 - cx0]
        sub_ch = ch_crop[oy0:oy1, ox0:ox1]
        if not _update_channel_monotonic(
            cur_sub,
            b_crop[oy0:oy1, ox0:ox1],
            d_crop[oy0:oy1, ox0:ox1],
            sgn[oy0:oy1, ox0:ox1],
            abs_d[oy0:oy1, ox0:ox1],
            prev_s[oy0:oy1, ox0:ox1],
            sub_ch,
        ):
            return None
        proj = (
            np.sum((cur_sub - b_crop[oy0:oy1, ox0:ox1]) * d_crop[oy0:oy1, ox0:ox1], axis=-1) * inv_d2[oy0:oy1, ox0:ox1]
        )
        alpha = np.clip(proj, 0.0, 1.0)
        mono = np.maximum(prev_a[oy0:oy1, ox0:ox1], alpha)
        prev_a[oy0:oy1, ox0:ox1] = mono
        recon = b_crop[oy0:oy1, ox0:ox1] + mono[..., None] * d_crop[oy0:oy1, ox0:ox1]
        err_sum += float(np.max(np.abs(cur_sub - recon), axis=-1)[sub_ch].sum())
        hi = sub_ch & (alpha >= 0.5)
        rise = hi & (~prev_hi[oy0:oy1, ox0:ox1])
        if rise.any():
            bin_idx[oy0:oy1, ox0:ox1][rise] = k - 1
        prev_hi[oy0:oy1, ox0:ox1] = hi

    if err_sum / max(1, ever_count * n_coarse) >= EDRAM_LSB:
        return None
    return (bx0, bx1, by0, by1), ch_crop, b_crop, d_crop, inv_d2, bin_idx, ever


def _validate_wipe_thresholds(
    crops: list,
    base_u8: np.ndarray,
    full_u8: np.ndarray,
    box_rel: tuple[int, int, int, int],
    ch_crop: np.ndarray,
    t_act: np.ndarray,
    ever: np.ndarray,
    bin_idx: np.ndarray | None = None,
) -> bool:
    """Validate the actual quantized shader step w = saturate((p - q/255)*255 + 1) against `crops`.

    Uses only the hardware quantization unit `EDRAM_LSB = 1.0` (1 LSB of Xbox 360
    COLOR_FORMAT_8_8_8_8 EDRAM 0x18280186, #813) and the shader's exact transition window:
    - Overall mean quantized EDRAM error across all ever-changing shown pixels and coarse frames
      must be < EDRAM_LSB (rejects gradual fades and non-step ramps).
    - Every off-edge pixel (strictly outside its own coarse transition step `k == bin_idx + 1` and
      the shader's ramp + quantization window `|p - (q - 0.5/255)| <= 1.5/255`, including all
      returning pixels in `ever & ~changed`) must match the shader within `<= EDRAM_LSB` (rejects
      any non-monotonic transient or flash regardless of image size).
    """
    n_coarse = len(crops)
    bx0, bx1, by0, by1 = box_rel
    b_f = base_u8.astype(np.float32)
    d_crop = full_u8[by0:by1, bx0:bx1].astype(np.float32) - b_f[by0:by1, bx0:bx1]
    q = np.clip(np.rint(t_act * WIPE_LEVELS + 0.5), 1, WIPE_LEVELS).astype(np.float32) / 255.0
    ever_count = int(ever.sum())
    if ever_count <= 0:
        return False

    err_sum = 0.0
    for k, (dirty, crop_u8) in enumerate(crops, start=1):
        if crop_u8 is None:
            continue
        p = (k / n_coarse) * (WIPE_LEVELS / 255.0)
        w = np.clip((p - q) * 255.0 + 1.0, 0.0, 1.0)
        # Shader ramp [q-1, q] has half-width 0.5/255 around q-0.5/255; add 0.5/255 for q
        # rounding and 0.5/256 for 256-bin bisection -> 1.5/255 total half-width.
        near_edge = np.abs(p - (q - 0.5 / 255.0)) <= (1.5 / 255.0)
        if bin_idx is not None:
            near_edge |= bin_idx == (k - 1)
        cx0, cx1, cy0, cy1 = dirty
        sub_c = crop_u8.astype(np.float32)
        recon = b_f[cy0:cy1, cx0:cx1].copy()
        ev_sub = ever[cy0:cy1, cx0:cx1]
        off_edge = ev_sub.copy()
        ix0, ix1 = max(cx0, bx0), min(cx1, bx1)
        iy0, iy1 = max(cy0, by0), min(cy1, by1)
        if ix1 > ix0 and iy1 > iy0:
            oy0, oy1, ox0, ox1 = iy0 - by0, iy1 - by0, ix0 - bx0, ix1 - bx0
            sub_ch = ch_crop[oy0:oy1, ox0:ox1]
            sub_w = np.where(sub_ch, w[oy0:oy1, ox0:ox1], 0.0)
            recon[iy0 - cy0 : iy1 - cy0, ix0 - cx0 : ix1 - cx0] += sub_w[..., None] * d_crop[oy0:oy1, ox0:ox1]
            off_edge[iy0 - cy0 : iy1 - cy0, ix0 - cx0 : ix1 - cx0] &= ~(sub_ch & near_edge[oy0:oy1, ox0:ox1])
        err = np.max(np.abs(sub_c - recon), axis=-1)
        if ev_sub.any():
            err_sum += float(err[ev_sub].sum())
        if off_edge.any():
            off_vals = err[off_edge]
            if float(off_vals.max()) > EDRAM_LSB or float(off_vals.mean()) >= EDRAM_LSB:
                return False
    return err_sum / (ever_count * n_coarse) < EDRAM_LSB


def _refine_wipe_thresholds(
    dash,
    comp: int,
    sub_view: tuple[int, int, int, int],
    coarse_fr0: list,
    pref: int,
    suff: int,
    keep,
    ch_crop: np.ndarray,
    b_crop: np.ndarray,
    d_crop: np.ndarray,
    inv_d2: np.ndarray,
    bin_idx: np.ndarray,
) -> np.ndarray:
    """Refine coarse bins to 256 levels via 4-level spatial-bisection rasterization."""
    is_fm4 = bool(getattr(dash, "is_fm4", False))
    bh, bw = ch_crop.shape
    scale = 1 << WIPE_REFINE_LEVELS
    total_bins = WIPE_COARSE_STEPS * scale

    bg_cv = ds.Canvas(ds.PRES_W, ss=1, view=sub_view, cache=dash.quad_cache, square_mesh_alpha=is_fm4)
    ds._draw_list(bg_cv, dash, coarse_fr0[:pref])
    fg_cv = ds.Canvas(ds.PRES_W, ss=1, view=sub_view, cache=dash.quad_cache, square_mesh_alpha=is_fm4)
    if suff:
        ds._draw_list(fg_cv, dash, coarse_fr0[len(coarse_fr0) - suff :])
    bg_rgb = bg_cv.rgb.copy()
    fg_rgb = fg_cv.rgb.copy()
    fg_inv_a = (1.0 - fg_cv.alpha)[..., None]

    intervals = []
    for k in range(WIPE_COARSE_STEPS):
        m = ch_crop & (bin_idx == k)
        if m.any():
            intervals.append((k * scale, (k + 1) * scale, m))

    for _ in range(WIPE_REFINE_LEVELS):
        next_intervals = []
        for a_n, b_n, mask in intervals:
            mid_n = (a_n + b_n) // 2
            mys, mxs = np.nonzero(mask)
            ry0, ry1 = int(mys.min()), int(mys.max()) + 1
            rx0, rx1 = int(mxs.min()), int(mxs.max()) + 1
            dash.set_slide(comp, "PROGRESS", frac=mid_n / total_bins)
            fr = [d for d in dash.drawables() if keep(d[-2])]
            end = len(fr) - suff if suff else len(fr)
            cv = ds.Canvas(
                ds.PRES_W,
                ss=1,
                view=sub_view,
                buf_rect=(rx0, rx1, ry0, ry1),
                cache=dash.quad_cache,
                square_mesh_alpha=is_fm4,
            )
            cv.rgb[:] = bg_rgb[ry0:ry1, rx0:rx1]
            ds._draw_list(cv, dash, fr[pref:end])
            if suff:
                cv.rgb *= fg_inv_a[ry0:ry1, rx0:rx1]
                cv.rgb += fg_rgb[ry0:ry1, rx0:rx1]
            cur = np.clip(cv.rgb, 0.0, 1.0) * 255.0
            sub_m = mask[ry0:ry1, rx0:rx1]
            proj = (
                np.sum((cur - b_crop[ry0:ry1, rx0:rx1]) * d_crop[ry0:ry1, rx0:rx1], axis=-1) * inv_d2[ry0:ry1, rx0:rx1]
            )
            hit_hi = sub_m & (proj >= 0.5)
            hit_lo = sub_m & (~hit_hi)
            if hit_hi.any():
                m1 = np.zeros((bh, bw), bool)
                m1[ry0:ry1, rx0:rx1] = hit_hi
                next_intervals.append((a_n, mid_n, m1))
            if hit_lo.any():
                m2 = np.zeros((bh, bw), bool)
                m2[ry0:ry1, rx0:rx1] = hit_lo
                next_intervals.append((mid_n, b_n, m2))
        intervals = next_intervals

    t_act = np.zeros((bh, bw), np.float32)
    for a_n, b_n, mask in intervals:
        t_act[mask] = (a_n + b_n) * 0.5 / total_bins
    return t_act


def _has_shown_change(crops: list[tuple], base_u8: np.ndarray, shown: np.ndarray) -> bool:
    """Return True iff any pixel on `shown` differs from `base_u8` across `crops`."""
    for dirty, crop_u8 in crops:
        if crop_u8 is None:
            continue
        x0, x1, y0, y1 = dirty
        if (np.any(crop_u8 != base_u8[y0:y1, x0:x1], axis=-1) & shown[y0:y1, x0:x1]).any():
            return True
    return False


_OFF_PATCH_PROPS = frozenset(
    {
        "opacity",
        "diffuse.r",
        "diffuse.g",
        "diffuse.b",
        "diffuse.a",
        "position.x",
        "position.y",
        "position.z",
        "rotation.x",
        "rotation.y",
        "rotation.z",
        "scale.x",
        "scale.y",
        "scale.z",
        "pivot.x",
        "pivot.y",
        "pivot.z",
        "positionu",
        "positionv",
    }
)


def _iv_add(a: tuple[float, float], b: tuple[float, float]) -> tuple[float, float]:
    return (a[0] + b[0], a[1] + b[1])


def _iv_sub(a: tuple[float, float], b: tuple[float, float]) -> tuple[float, float]:
    return (a[0] - b[1], a[1] - b[0])


def _iv_mul(a: tuple[float, float], b: tuple[float, float]) -> tuple[float, float]:
    p = (a[0] * b[0], a[0] * b[1], a[1] * b[0], a[1] * b[1])
    return (min(p), max(p))


def _iv_cos(lo: float, hi: float) -> tuple[float, float]:
    if hi - lo >= 2.0 * math.pi:
        return (-1.0, 1.0)
    vals = [math.cos(lo), math.cos(hi)]
    for k in range(math.ceil(lo / math.pi), math.floor(hi / math.pi) + 1):
        vals.append(1.0 if k % 2 == 0 else -1.0)
    return (min(vals), max(vals))


def _iv_rot2d(u: tuple[float, float], v: tuple[float, float], ang: tuple[float, float]):
    if ang[0] == 0.0 and ang[1] == 0.0:
        return u, v
    c = _iv_cos(ang[0], ang[1])
    s = _iv_cos(ang[0] - math.pi / 2.0, ang[1] - math.pi / 2.0)
    return _iv_sub(_iv_mul(u, c), _iv_mul(v, s)), _iv_add(_iv_mul(u, s), _iv_mul(v, c))


def _bezier_sub_bounds(keys: tuple, ta: float, tb: float) -> tuple[float, float]:
    """Exact cubic Bezier convex-hull enclosure over `[ta, tb]` via de Casteljau subdivision."""
    if not keys:
        return (0.0, 0.0)
    lo, hi = math.inf, -math.inf
    if ta <= keys[0][0]:
        v = float(keys[0][1])
        lo, hi = min(lo, v), max(hi, v)
    if tb >= keys[-1][0]:
        v = float(keys[-1][1])
        lo, hi = min(lo, v), max(hi, v)
    for k in keys:
        if ta <= k[0] <= tb:
            v = float(k[1])
            lo, hi = min(lo, v), max(hi, v)
    for k0, k1 in itertools.pairwise(keys):
        t0, v0, _, h1, _, h2 = k0
        t1, v1 = k1[0], k1[1]
        if t1 <= t0 or tb < t0 or ta > t1:
            continue
        u0 = max(0.0, (ta - t0) / (t1 - t0))
        u1 = min(1.0, (tb - t0) / (t1 - t0))
        p0, p1, p2, p3 = float(v0), float(h1), float(h2), float(v1)
        q0 = p0
        q1 = p0 + (p1 - p0) * u1
        p12 = p1 + (p2 - p1) * u1
        p23 = p2 + (p3 - p2) * u1
        q2 = q1 + (p12 - q1) * u1
        q3 = q2 + (p12 + (p23 - p12) * u1 - q2) * u1
        r = 0.0 if u1 <= 0.0 else u0 / u1
        r3 = q3
        r2 = q2 + (q3 - q2) * r
        q12 = q1 + (q2 - q1) * r
        q01 = q0 + (q1 - q0) * r
        r1 = q12 + (r2 - q12) * r
        r0 = (q01 + (q12 - q01) * r) + (r1 - (q01 + (q12 - q01) * r)) * r
        lo = min(lo, r0, r1, r2, r3)
        hi = max(hi, r0, r1, r2, r3)
    return (lo, hi)


def _mesh_local_aabb(dash, model: int):
    obj = dash.objs.get(dash.E[model].id)
    if obj is None or obj.type != 4:
        return None
    mi = obj.props.get("mesh")
    heads = dash.fbf["meshes"]["heads"]
    if mi is None or mi >= len(heads):
        return None
    mesh = heads[mi]
    if mesh["a"] == 18:
        return ((-50.0, 50.0), (-50.0, 50.0), (0.0, 0.0))
    verts = mesh.get("verts")
    if not verts:
        return None
    v = np.asarray(verts, dtype=np.float64)
    return (
        (float(v[:, 0].min()), float(v[:, 0].max())),
        (float(v[:, 1].min()), float(v[:, 1].max())),
        (float(v[:, 2].min()), float(v[:, 2].max())),
    )


def _is_fully_excluded(dash, elem: int, comp: int, exclude: set[int]) -> bool:
    """True iff `elem` or an ancestor up to `comp` is fully excluded (not a partially excluded group)."""
    if not exclude:
        return False
    cur = elem
    while cur >= 0 and cur != comp:
        if cur in exclude and not _is_partially_excluded_group(dash, cur, exclude):
            return True
        cur = dash.E[cur].parent
    return False


def _collect_prog_anim_state(dash, comp: int, prog: dict, exclude_set: set[int], extracted: set[int]):
    """Collect active track dict, merged knots, and animated element set on `prog`, or `None` if unknown."""
    dur = float(prog["dur"])
    tracks_by_elem: dict[int, dict[str, tuple]] = {}
    knots = {0.0, dur}
    for entry in prog["entries"]:
        for on, index in entry["tracks"]:
            if on != 1:
                continue
            tr = dash.bgf["tracks"][index]
            el = tr["elem"]
            pname = ds.HP.get(tr["prop"] & 0xFFFFFF)
            if el in extracted or _is_fully_excluded(dash, el, comp, exclude_set):
                continue
            if pname not in _OFF_PATCH_PROPS:
                return None
            tracks_by_elem.setdefault(el, {})[pname] = tuple(tr["keys"])
            for k in tr["keys"]:
                if 0.0 <= k[0] <= dur:
                    knots.add(float(k[0]))
    anim_roots = set()
    for el in tracks_by_elem:
        owner = el
        while owner >= 0 and dash.E[owner].type not in (1, 4, 7) and owner != comp:
            owner = dash.E[owner].parent
        anim_roots.add(owner if owner >= 0 else el)
    anim_all = set(anim_roots)
    stack = list(anim_roots)
    while stack:
        cur = stack.pop()
        for ch in dash.children.get(cur, []):
            if ch not in anim_all:
                anim_all.add(ch)
                stack.append(ch)
    return tracks_by_elem, sorted(knots), anim_all


def _interval_world_box(local_box, chain: list[int], node_static: dict, tracks_by_elem: dict, ta: float, tb: float):
    """Conservative interval world-space AABB for a model over `[ta, tb]` matching `Dash.local_matrix`."""
    bx, by, bz = local_box
    for n in chain:
        sp = node_static[n]
        nt = tracks_by_elem.get(n, {})

        def piv(name: str, default: float = 0.0, _sp=sp, _nt=nt) -> tuple[float, float]:
            if name in _nt:
                return _bezier_sub_bounds(_nt[name], ta, tb)
            v = float(_sp.get(name, default))
            return (v, v)

        bx = _iv_mul(_iv_sub(bx, piv("pivot.x")), piv("scale.x", 1.0))
        by = _iv_mul(_iv_sub(by, piv("pivot.y")), piv("scale.y", 1.0))
        bz = _iv_mul(_iv_sub(bz, piv("pivot.z")), piv("scale.z", 1.0))
        by, bz = _iv_rot2d(by, bz, piv("rotation.x"))
        bz, bx = _iv_rot2d(bz, bx, piv("rotation.y"))
        bx, by = _iv_rot2d(bx, by, piv("rotation.z"))
        bx = _iv_add(bx, piv("position.x"))
        by = _iv_add(by, piv("position.y"))
        bz = _iv_add(bz, piv("position.z"))
    return bx, by, bz


def _anim_models_possibly_visible(
    dash, anim_all: set[int], tracks_by_elem: dict, exclude_set: set[int], extracted: set[int]
) -> list[int] | None:
    """Return animated Model elements not statically hidden on `PROGRESS`, or `None` if an animated text exists."""
    models = []
    for el in sorted(anim_all):
        if el in exclude_set or el in extracted:
            continue
        e = dash.E[el]
        if e.type == 4:
            return None
        obj = dash.objs.get(e.id)
        if e.type != 1 or obj is None or obj.type != 4:
            continue
        cur = el
        visible = True
        while cur >= 0:
            props, active = dash.props(cur)
            if not active or ("opacity" not in tracks_by_elem.get(cur, {}) and props.get("opacity", 100.0) <= 0.0):
                visible = False
                break
            cur = dash.E[cur].parent
        if visible:
            models.append(el)
    return models


def _confirm_off_patch(
    dash,
    comp: int,
    prog: dict,
    view: tuple[int, int, int, int],
    shown: np.ndarray,
    exclude_set: set[int],
    extracted: set[int],
) -> bool:
    """Prove via interval Bezier convex-hull enclosure that no animated model can touch unoccluded `shown`."""
    state = _collect_prog_anim_state(dash, comp, prog, exclude_set, extracted)
    if state is None:
        return False
    tracks_by_elem, ordered, anim_all = state
    dash.set_slide(comp, "PROGRESS", frac=0.0)
    anim_models = _anim_models_possibly_visible(dash, anim_all, tracks_by_elem, exclude_set, extracted)
    if anim_models is None:
        return False
    if not anim_models:
        return True

    static_d = [
        d for d in dash.drawables() if d[-2] not in anim_all and d[-2] not in exclude_set and d[-2] not in extracted
    ]
    vx0, vx1, vy0, vy1 = view
    unocc_cache: dict[tuple[int, ...], np.ndarray] = {}
    origin_box = ((0.0, 0.0), (0.0, 0.0), (0.0, 0.0))

    def get_unocc(z_min: float) -> np.ndarray:
        # Match dash_scene.drawables() painter-order sort (-d[1][3, 2], draw_idx): only static
        # drawables strictly in front of the model's transformed origin Z can occlude it.
        above = [d for d in static_d if float(d[1][3, 2]) < z_min - 1e-9]
        key = tuple(d[-1] for d in above)
        if key not in unocc_cache:
            if not above:
                unocc_cache[key] = shown
            else:
                cv = ds.Canvas(ds.PRES_W, ss=1, view=view, square_mesh_alpha=bool(getattr(dash, "is_fm4", False)))
                ds._draw_list(cv, dash, above)
                unocc_cache[key] = shown & (cv.alpha < 1.0)
        return unocc_cache[key]

    node_static = {}
    for m in anim_models:
        local_box = _mesh_local_aabb(dash, m)
        if local_box is None:
            return False
        chain = []
        cur = m
        while cur >= 0:
            chain.append(cur)
            if cur not in node_static:
                node_static[cur] = dash.props(cur)[0]
            cur = dash.E[cur].parent
        for ta, tb in itertools.pairwise(ordered):
            if any(
                "opacity" in tracks_by_elem.get(n, {})
                and _bezier_sub_bounds(tracks_by_elem[n]["opacity"], ta, tb)[1] <= 0.0
                for n in chain
            ):
                continue
            bx, by, _ = _interval_world_box(local_box, chain, node_static, tracks_by_elem, ta, tb)
            _, _, oz = _interval_world_box(origin_box, chain, node_static, tracks_by_elem, ta, tb)
            rx0 = max(vx0, math.floor(ds.PRES_W / 2.0 + bx[0]) - 1)
            rx1 = min(vx1, math.ceil(ds.PRES_W / 2.0 + bx[1]) + 1)
            ry0 = max(vy0, math.floor(ds.PRES_H / 2.0 - by[1]) - 1)
            ry1 = min(vy1, math.ceil(ds.PRES_H / 2.0 - by[0]) + 1)
            if rx1 > rx0 and ry1 > ry0 and get_unocc(oz[0])[ry0 - vy0 : ry1 - vy0, rx0 - vx0 : rx1 - vx0].any():
                return False
    return True


def _wipe_layers(dash, view, tach_max: float, shown: np.ndarray, layers: Layers, exclude_set: set[int]) -> None:
    """Extract a monotonic continuous-wipe METER_TACH into one reveal-threshold FORZA_Dashboard layer."""
    key = "METER_TACH"
    comp = dash.bound(key)
    if (
        comp is None
        or key in layers.meters
        or len(layers.boxes) >= ROW
        or dash.behaviours.get(comp) == "GEARED_RPM_PROGRESS_BAR"
        or not (0 < tach_max < 65536 and int(tach_max) == tach_max)
    ):
        return
    slides = {s["name"].upper(): s for s in dash.slides.get(comp, [])}
    prog = slides.get("PROGRESS")
    if not prog or not 0 < prog["dur"] < 65536:
        return

    saved = dash.comp_state[comp]

    def keep(i: int) -> bool:
        return i not in exclude_set and i not in layers.elements

    try:
        coarse_fr = []
        for k in range(WIPE_COARSE_STEPS + 1):
            dash.set_slide(comp, "PROGRESS", frac=k / WIPE_COARSE_STEPS)
            coarse_fr.append([d for d in dash.drawables() if keep(d[-2])])
        it = ds.iter_frame_diffs_rgb(dash, coarse_fr, ds.PRES_W, view=view, edram=True)
        _, base_u8 = next(it)
        crops = list(it)
        if not _has_shown_change(crops, base_u8, shown):
            if _confirm_off_patch(dash, comp, prog, view, shown, exclude_set, layers.elements):
                # Off-patch / zero-pixel meter: proved disjoint from unoccluded `shown` across all PROGRESS t.
                layers.meters.add(key)
            return
        full_u8 = base_u8.copy()
        if crops[-1][1] is not None:
            x0, x1, y0, y1 = crops[-1][0]
            full_u8[y0:y1, x0:x1] = crops[-1][1]

        coarse = _coarse_wipe_bins(crops, base_u8, full_u8, shown)
        if coarse is None:
            return
        (bx0, bx1, by0, by1), ch_crop, b_crop, d_crop, inv_d2, bin_idx, ever = coarse
        # Changed wipe pixels must not overlap any existing native layer box.
        for (lx0, lx1, ly0, ly1), _ in layers.boxes:
            ox0, ox1 = max(lx0 - view[0], bx0), min(lx1 - view[0], bx1)
            oy0, oy1 = max(ly0 - view[2], by0), min(ly1 - view[2], by1)
            if ox1 > ox0 and oy1 > oy0 and ch_crop[oy0 - by0 : oy1 - by0, ox0 - bx0 : ox1 - bx0].any():
                return

        pref, suff = _split_dynamic_span(coarse_fr)
        sub_view = (view[0] + bx0, view[0] + bx1, view[2] + by0, view[2] + by1)
        t_act = _refine_wipe_thresholds(
            dash, comp, sub_view, coarse_fr[0], pref, suff, keep, ch_crop, b_crop, d_crop, inv_d2, bin_idx
        )
        if not _validate_wipe_thresholds(crops, base_u8, full_u8, (bx0, bx1, by0, by1), ch_crop, t_act, ever, bin_idx):
            return
        full_rgba = np.empty((by1 - by0, bx1 - bx0, 4), np.uint8)
        full_rgba[:, :, :3] = full_u8[by0:by1, bx0:bx1]
        full_rgba[:, :, 3] = 255
        slide = Slide(prog["dur"], ((0, 0.0, 0, 0.0, 0, 100.0), (prog["dur"], 100.0, 0, -1.0, 0, -1.0)))
        track = Track(slide, None, int(tach_max), wipe=True)
        layers.meters.add(key)
        layers.add(sub_view, track, full_rgba, wipe_data=(t_act, ch_crop))
    finally:
        dash.comp_state[comp] = saved


def collect(dash, view, tach_max, shown, *, exclude=()):
    layers = Layers()
    models = {}
    alt_slides: dict[int, tuple[int, str]] = {}
    opaque_ancestors: set[int] = set()
    exclude_set = set(exclude)
    for key in ("METER_SHIFT_LIGHTS", "METER_TACH"):
        curves, dual_layers, comp_alt, comp_anc, full_meter, has_unsupported, has_colour = _extract_opacity_meter(
            dash, key, tach_max, exclude=exclude_set
        )
        curves = {i: tr for i, tr in curves.items() if i not in exclude_set}
        dual_layers = {i: dl for i, dl in dual_layers.items() if i not in exclude_set}
        if not curves and not dual_layers:
            if full_meter:
                layers.meters.add(key)
            continue
        all_anc = {a for i in (*curves, *dual_layers) for a in comp_anc.get(i, ())}
        visible, dual_rejected = _visible_models(
            dash, view, shown, curves, dual_layers=dual_layers, alt_slides=comp_alt, opaque_ancestors=all_anc
        )
        if dual_rejected:
            if key == "METER_SHIFT_LIGHTS":
                continue
            full_meter = False
            has_unsupported = True
        if not visible:
            if full_meter:
                layers.meters.add(key)
            continue
        if has_unsupported or has_colour:
            visible = _filter_disjoint_partial(dash, view, visible, layers.elements | exclude_set, layers.meters)
            if not visible:
                continue
        cur_layers = sum(len(pairs) for _, pairs, _ in models.values())
        add_layers = sum(len(pairs) for _, pairs, _ in visible.values())
        if cur_layers + add_layers <= ROW:
            if full_meter:
                layers.meters.add(key)
                layers.elements.update(curves)
                layers.elements.update(dual_layers)
            else:
                layers.elements.update(visible)
            models.update(visible)
            alt_slides.update({i: comp_alt[i] for i in visible if i in comp_alt})
            for i in visible:
                opaque_ancestors.update(comp_anc.get(i, ()))
    _opacity_layers(dash, view, layers, models, exclude_set, alt_slides=alt_slides, opaque_ancestors=opaque_ancestors)
    for key in ("METER_SHIFT_LIGHTS", "METER_TACH"):
        _colour_layers(dash, view, tach_max, shown, layers, key)
    _wipe_layers(dash, view, tach_max, shown, layers, exclude_set)
    return layers
