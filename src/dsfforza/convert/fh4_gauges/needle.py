"""AnalogSpeed and Tach 2D rotating needle storyboard recognition, extraction and binding."""

from __future__ import annotations

import math
import re
import struct
from dataclasses import dataclass
from types import SimpleNamespace
from xml.etree import ElementTree as ET

import numpy as np

from dsfforza.convert import digital_dash
from dsfforza.convert.fh4_gauges.canvas import _eval_node, _make_eval_state
from dsfforza.convert.fh4_gauges.geometry import (
    _clamped_bc3_crop,
    _consistent_uv_winding,
    _is_planar_3d,
    _locate_island,
    _pad_clamped_rgb,
    _tris_intersecting_disk,
)
from dsfforza.convert.fh4_gauges.resources import (
    _LOCAL,
    _MPH_PER_MS,
    _NEEDLE_LINEAR_TOL_DEG,
    _NEEDLE_SOURCE,
    _PAGE,
    _PLANAR_MAX_DEV_M,
    _SIZE,
    _TARGET_REF,
    _UI,
    _X,
    _Font,
    _mask,
)
from dsfforza.convert.fh4_gauges.storyboards import (
    _has_default_timing,
    _is_single_play,
    _page_context,
    _page_max_rpm,
    _parse_double_keyframe,
    _parse_vis_op_track,
)
from dsfforza.formats import carbin

# --- Live AnalogSpeed (GAUGE_IDS["speed"] = 2) and Tach (GAUGE_IDS["tach"] = 1) 2D rotating needles ---

_TACH_NEEDLE_SOURCE = "FH4 Tach 2D needle"
_NEEDLE_SOURCES = {"speed": _NEEDLE_SOURCE, "tach": _TACH_NEEDLE_SOURCE}
_ANY_RESOURCE_REF = re.compile(r"(?:Static|Dynamic)Resource\s+([^}]+)")


@dataclass(frozen=True)
class _NeedlePlan:
    family: str  # "speed" | "tach"
    sb_key: str
    target_name: str
    max_value: float  # MaxSpeed (m/s) for "speed"; MaxRpm (rpm) for "tach"
    a0: float
    a1: float

    @property
    def max_speed_ms(self) -> float:
        return self.max_value

    @property
    def max_rpm(self) -> int:
        return int(self.max_value)


_AnalogSpeedPlan = _NeedlePlan


@dataclass
class _NeedleIsland:
    family: str  # "speed" | "tach"
    section: str
    subsection: carbin.SubSection
    selected: np.ndarray
    orig_xy: np.ndarray  # Canvas (x, y) matching np.unique(subsection.indices[selected])
    uv: np.ndarray  # normalized into 512x512 atlas at (dst_x, dst_y)
    scale: float
    pixels: np.ndarray  # static dial face WITHOUT the needle
    dst_x: int
    dst_y: int
    max_value: float  # MaxSpeed (m/s) for "speed"; MaxRpm (rpm) for "tach"
    a0: float
    a1: float
    pivot_canvas: tuple[float, float]
    rt_corners: tuple[tuple[float, float], tuple[float, float], tuple[float, float], tuple[float, float]]
    needle_rgba: np.ndarray  # straight-alpha sRGB sprite at native resolution
    target_name: str
    swept_radius: float = 0.0
    shared_island: bool = False

    @property
    def max_speed_ms(self) -> float:
        return self.max_value

    @property
    def max_rpm(self) -> int:
        return int(self.max_value)


_SpeedNeedleIsland = _NeedleIsland


def _page_max_speed(page: ET.Element) -> float | None:
    """Read FH4's `<local:DigitalGaugeConfig MaxSpeed="..."/>` (metres per second)."""
    cfgs = list(page.iter(f"{_LOCAL}DigitalGaugeConfig"))
    if len(cfgs) != 1:
        return None
    raw = cfgs[0].get("MaxSpeed")
    if raw is None:
        return None
    try:
        val = float(raw)
    except ValueError:
        return None
    return val if math.isfinite(val) and val > 0.0 else None


def _parse_needle_track(tr: ET.Element) -> tuple[str, float, float] | None:
    """Validate one linear single-play `RotateTransform.Angle` keyframe track over `KeyTime` in `[0, 1]`."""
    if (
        not _is_single_play(tr)
        or not _has_default_timing(tr)
        or "Duration" in tr.attrib
        or "By" in tr.attrib
        or "EasingFunction" in tr.attrib
        or tr.get("IsAdditive", "False") != "False"
        or tr.get("IsCumulative", "False") != "False"
    ):
        return None
    if tr.tag.split("}")[-1] != "DoubleAnimationUsingKeyFrames" or len(tr) < 2:
        return None
    target = next((v for k, v in tr.items() if k.endswith("TargetName")), None)
    prop = tr.get("Storyboard.TargetProperty", "")
    if not target or not (
        prop.startswith("(UIElement.RenderTransform).") and prop.endswith(".(RotateTransform.Angle)")
    ):
        return None
    parsed = [_parse_double_keyframe(kf, unit_range=False) for kf in tr]
    if any(p is None or p[2] for p in parsed):
        return None
    kfs = [(p[0], p[1]) for p in parsed if p is not None]
    if kfs[0][0] != 0.0 or kfs[-1][0] != 1.0 or any(kfs[i + 1][0] <= kfs[i][0] for i in range(len(kfs) - 1)):
        return None
    a0, a1 = kfs[0][1], kfs[-1][1]
    if abs(a1 - a0) <= 1e-3:
        return None
    if any(abs(ai - (a0 + ti * (a1 - a0))) > _NEEDLE_LINEAR_TOL_DEG for ti, ai in kfs):
        return None
    return target, a0, a1


_parse_analog_speed_track = _parse_needle_track


def _target_exclusive_to_storyboard(page: ET.Element, sb: ET.Element, target_name: str) -> bool:
    """True when no other `<Storyboard>` on `page` targets `target_name`."""
    for other_sb in page.findall(f".//{_UI}Storyboard"):
        if other_sb is sb:
            continue
        for e in other_sb.iter():
            if next((v for k, v in e.items() if k.endswith("TargetName")), None) == target_name:
                return False
    return True


def _storyboard_exclusive_controller(page: ET.Element, sb_key: str, expected_seek: str) -> bool:
    """True when `sb_key` is targeted by exactly one `<StoryboardController>`, with `SeekPct == expected_seek`."""
    hits: list[str | None] = []
    for ctrl in page.findall(f".//{_LOCAL}StoryboardController"):
        match = _ANY_RESOURCE_REF.search(ctrl.get("Target", ""))
        if match is not None and match.group(1).strip() == sb_key:
            hits.append(ctrl.get("SeekPct"))
    return hits == [expected_seek]


def _is_single_play_storyboard(sb: ET.Element) -> bool:
    return _is_single_play(sb) and _has_default_timing(sb) and "Duration" not in sb.attrib


def _parse_analog_speed(page: ET.Element) -> _NeedlePlan | None:
    """Parse single-track linear `<StoryboardController SeekPct="{Binding AnalogSpeed}"/>` + `MaxSpeed`."""
    max_speed = _page_max_speed(page)
    if max_speed is None:
        return None
    ctrls = [c for c in page.findall(f".//{_LOCAL}StoryboardController") if c.get("SeekPct") == "{Binding AnalogSpeed}"]
    if len(ctrls) != 1:
        return None
    match = _TARGET_REF.search(ctrls[0].get("Target", ""))
    if match is None:
        return None
    sb_key = match.group(1).strip()
    sbs = [sb for sb in page.findall(f".//{_UI}Storyboard") if sb.get(f"{_X}Key") == sb_key]
    if len(sbs) != 1:
        return None
    sb = sbs[0]
    if not _is_single_play_storyboard(sb) or len(sb) != 1:
        return None
    parsed = _parse_needle_track(sb[0])
    if parsed is None:
        return None
    target_name, a0, a1 = parsed
    if not _storyboard_exclusive_controller(page, sb_key, "{Binding AnalogSpeed}"):
        return None
    if not _target_exclusive_to_storyboard(page, sb, target_name):
        return None
    return _NeedlePlan("speed", sb_key, target_name, max_speed, a0, a1)


def _collect_page_storyboards(page: ET.Element) -> tuple[dict[str, ET.Element], set[str]]:
    sbs: dict[str, ET.Element] = {}
    dup_keys: set[str] = set()
    for sb in page.findall(f".//{_UI}Storyboard"):
        k = sb.get(f"{_X}Key", "")
        if k in sbs:
            dup_keys.add(k)
        sbs[k] = sb
    return sbs, dup_keys


def _parse_tach_needle(page: ET.Element) -> _NeedlePlan | None:
    """Parse single-track linear `<StoryboardController SeekPct="{Binding Tach}"/>` + `MaxRpm`.

    Allows coexisting pure Visibility/Opacity `{Binding Tach}` storyboards (e.g. `Shift Lights Progress`)
    on separate islands while failing closed on any multi-track transform/composite tach animation or
    conflicting storyboard targeting the needle.
    """
    max_rpm = _page_max_rpm(page)
    if max_rpm is None:
        return None
    ctrls = [c for c in page.findall(f".//{_LOCAL}StoryboardController") if c.get("SeekPct") == "{Binding Tach}"]
    if not ctrls:
        return None
    sbs, dup_keys = _collect_page_storyboards(page)
    sb_keys: list[str] = []
    for ctrl in ctrls:
        match = _TARGET_REF.search(ctrl.get("Target", ""))
        if match is None:
            return None
        sk = match.group(1).strip()
        if sk in dup_keys or sk not in sbs:
            return None
        if sk not in sb_keys:
            sb_keys.append(sk)
    candidates: list[tuple[str, str, float, float]] = []
    for sk in sb_keys:
        sb = sbs[sk]
        if not _is_single_play_storyboard(sb) or not len(sb):
            return None
        if len(sb) == 1 and (parsed := _parse_needle_track(sb[0])) is not None:
            candidates.append((sk, *parsed))
            continue
        if any(_parse_vis_op_track(tr) is None for tr in sb):
            return None
    if len(candidates) != 1:
        return None
    sb_key, target_name, a0, a1 = candidates[0]
    if not _storyboard_exclusive_controller(page, sb_key, "{Binding Tach}"):
        return None
    if not _target_exclusive_to_storyboard(page, sbs[sb_key], target_name):
        return None
    return _NeedlePlan("tach", sb_key, target_name, float(max_rpm), a0, a1)


def _needle_canvas_mapper(
    rx: float,
    ry: float,
    rw: float,
    rh: float,
    rto_x: float,
    rto_y: float,
    sx: float,
    sy: float,
    tx: float,
    ty: float,
    sw: int,
    sh: int,
    ang_deg: float,
):
    piv_x = rx + rto_x * rw + tx
    piv_y = ry + rto_y * rh + ty
    rad = math.radians(ang_deg)
    ca, sa = math.cos(rad), math.sin(rad)

    def map_pt(u_px: float, v_px: float) -> tuple[float, float]:
        lx = ((u_px / sw) - rto_x) * rw * sx
        ly = ((v_px / sh) - rto_y) * rh * sy
        return piv_x + lx * ca - ly * sa, piv_y + lx * sa + ly * ca

    return (piv_x, piv_y), map_pt


def _pack_static_box(
    w: int, h: int, right_x: int, occupied: list[tuple[int, int, int, int]], *, atlas_h: int = _SIZE
) -> tuple[int, int] | None:
    """Pack a BC3-aligned (w, h) box inside [0, right_x) x [0, atlas_h), clear of `occupied`."""
    if w <= 0 or h <= 0 or w > right_x or h > atlas_h:
        return None
    cand_xs = sorted({0, *(ox1 for _, _, ox1, _ in occupied)})
    cand_ys = sorted({0, *(oy1 for _, _, _, oy1 in occupied)})
    for cy in cand_ys:
        if cy + h > atlas_h:
            continue
        for cx in cand_xs:
            if cx + w > right_x:
                continue
            if all(cx + w <= ox0 or cx >= ox1 or cy + h <= oy0 or cy >= oy1 for ox0, oy0, ox1, oy1 in occupied):
                return cx, cy
    return None


def _swept_disk_mask_clear(
    painted: np.ndarray,
    crop_s: tuple[int, int, int, int],
    scale: float,
    piv: tuple[float, float],
    radius: float,
) -> bool:
    """Confirm no painted-alpha pixel after the needle intersects the needle's swept disk."""
    if not np.any(painted):
        return True
    ox, oy, x_end, y_end = crop_s
    yy, xx = np.mgrid[oy:y_end, ox:x_end]
    cx = (xx + 0.5) / scale
    cy = (yy + 0.5) / scale
    inside = (cx - piv[0]) ** 2 + (cy - piv[1]) ** 2 <= (radius + 1.0 / scale) ** 2
    return not np.any(painted & inside)


def _swept_disk_unchanged(
    before: np.ndarray,
    after: np.ndarray,
    crop_s: tuple[int, int, int, int],
    scale: float,
    piv: tuple[float, float],
    radius: float,
) -> bool:
    """Confirm no layer after the needle painted pixels inside the needle's swept disk."""
    return _swept_disk_mask_clear(np.any(before != after, axis=-1), crop_s, scale, piv, radius)


def _validate_needle_hit(
    hit: tuple,
    plan: _NeedlePlan,
    pts: np.ndarray,
    render_s: tuple[int, int, int, int],
    scale: float,
    post_rgb: np.ndarray,
    final_rgb: np.ndarray,
    *,
    check_swept_unchanged: bool = True,
    post_painted: np.ndarray | None = None,
) -> tuple[tuple[float, float], float, tuple, np.ndarray] | None:
    """Validate pivot-in-island, swept-disk invariance, and extract straight-alpha needle geometry."""
    rx, ry, rw, rh, rto_x, rto_y, sx, sy, tx, ty, sprite = hit
    ys, xs = np.nonzero(digital_dash.needle_mask(sprite))
    if not len(xs):
        return None
    sh, sw = sprite.shape[:2]
    piv, map_pt = _needle_canvas_mapper(rx, ry, rw, rh, rto_x, rto_y, sx, sy, tx, ty, sw, sh, plan.a0)
    rx0, ry0, rx1, ry1 = render_s
    rw_s, rh_s = rx1 - rx0, ry1 - ry0
    tri_mask = _mask(pts * scale - (rx0, ry0), rw_s, rh_s)
    px_i, py_i = int(math.floor(piv[0] * scale)) - rx0, int(math.floor(piv[1] * scale)) - ry0
    if not (0 <= px_i < rw_s and 0 <= py_i < rh_s and tri_mask[py_i, px_i]):
        return None
    # The WPF rotation preserves radius. Use the farthest corner of each covered texel after Stretch and Scale.
    dx = np.maximum(abs(xs - sw * rto_x), abs(xs + 1 - sw * rto_x)) * rw * abs(sx) / sw
    dy = np.maximum(abs(ys - sh * rto_y), abs(ys + 1 - sh * rto_y)) * rh * abs(sy) / sh
    radius = float(np.hypot(dx, dy).max())
    if radius <= 1.0:
        return None
    if check_swept_unchanged:
        if not _swept_disk_unchanged(post_rgb, final_rgb, render_s, scale, piv, radius):
            return None
        if post_painted is not None and not _swept_disk_mask_clear(post_painted, render_s, scale, piv, radius):
            return None
    # _eval_needle_image validates premultiplied sRGB; map full image through WPF transform and unpremultiply.
    rt_corners = (map_pt(0, 0), map_pt(sw, 0), map_pt(sw, sh), map_pt(0, sh))
    rgba = sprite.copy()
    rgba[..., :3] = np.rint(sprite[..., :3].astype(float) * 255 / np.maximum(sprite[..., 3:], 1))
    return piv, radius, rt_corners, rgba


def _needle_island_inner(
    page: ET.Element,
    resolve,
    fonts: dict[str, _Font],
    all_fonts: dict[str, _Font],
    plan: _NeedlePlan,
    xy: np.ndarray,
    triangles: np.ndarray,
    *,
    section: str,
    sub: carbin.SubSection,
    selected: np.ndarray,
    occupied: list[tuple[int, int, int, int]],
    right_limit: int,
    max_scale: float = 1.0,
    atlas_w: int = _SIZE,
    atlas_h: int = _SIZE,
) -> _NeedleIsland | None:
    if not _consistent_uv_winding(xy, triangles):
        return None
    pts = xy[triangles]
    lo_n, hi_n = pts.min((0, 1)), pts.max((0, 1))
    if (lo_n < 0).any() or (hi_n > _PAGE).any():
        return None
    (root,) = page.findall(_UI + "Canvas")
    page_ctx = _page_context(page)
    for scale in (s for s in (1.0, 0.5) if s <= max_scale):
        clamped = _clamped_bc3_crop(lo_n, hi_n, scale)
        if clamped is None:
            continue
        crop_s, render_s, box_n = clamped
        ox, oy, x_end, y_end = crop_s
        tw, th = x_end - ox, y_end - oy
        dst = _pack_static_box(tw, th, right_limit, occupied, atlas_h=atlas_h)
        if dst is None:
            continue
        st = _make_eval_state(
            render_s, box_n, scale, fonts, all_fonts, page_ctx, resolve, needle_target=plan.target_name
        )
        if not _eval_node(root, root, 0.0, 0.0, st) or st.rgb is None or st.post_needle_rgb is None:
            continue
        if len(st.needle_hits or ()) != 1 or st.gear_blocks or st.speed_blocks:
            continue
        post_painted = (st.post_needle_painted or {}).get(plan.target_name)
        validated = _validate_needle_hit(
            st.needle_hits[0],
            plan,
            pts,
            render_s,
            scale,
            st.post_needle_rgb,
            st.rgb,
            post_painted=post_painted,
        )
        if validated is None:
            continue
        piv, radius, rt_corners, rgba = validated
        pixels = _pad_clamped_rgb(st.rgb, crop_s, render_s)
        used = np.unique(triangles)
        uv_norm = np.column_stack(
            ((xy[used, 0] * scale - ox + dst[0]) / atlas_w, (xy[used, 1] * scale - oy + dst[1]) / atlas_h)
        )
        return _NeedleIsland(
            family=plan.family,
            section=section,
            subsection=sub,
            selected=selected,
            orig_xy=xy[used],
            uv=uv_norm,
            scale=scale,
            pixels=pixels,
            dst_x=dst[0],
            dst_y=dst[1],
            max_value=plan.max_value,
            a0=plan.a0,
            a1=plan.a1,
            pivot_canvas=piv,
            rt_corners=rt_corners,
            needle_rgba=rgba,
            target_name=plan.target_name,
            swept_radius=radius,
        )
    return None


def _needle_island(
    page,
    resolve,
    fonts,
    all_fonts,
    plan,
    xy,
    triangles,
    *,
    section,
    sub,
    selected,
    occupied,
    right_limit,
    max_scale: float = 1.0,
    atlas_w: int = _SIZE,
    atlas_h: int = _SIZE,
) -> _NeedleIsland | None:
    try:
        return _needle_island_inner(
            page,
            resolve,
            fonts,
            all_fonts,
            plan,
            xy,
            triangles,
            section=section,
            sub=sub,
            selected=selected,
            occupied=occupied,
            right_limit=right_limit,
            max_scale=max_scale,
            atlas_w=atlas_w,
            atlas_h=atlas_h,
        )
    except (KeyError, ValueError, OverflowError, IndexError, struct.error):
        return None


def _occupied_boxes(
    static_hit, speed_hit, speed_needle_hit: _NeedleIsland | None = None, composites: tuple = ()
) -> list[tuple[int, int, int, int]]:
    occupied: list[tuple[int, int, int, int]] = []
    if static_hit is not None:
        sh, sw = static_hit.pixels.shape[:2]
        occupied.append((0, 0, ((sw + 3) // 4) * 4, ((sh + 3) // 4) * 4))
    if speed_hit is not None:
        ch, cw = speed_hit.comp_pixels.shape[:2]
        occupied.append(
            (
                speed_hit.comp_dst_x,
                speed_hit.comp_dst_y,
                speed_hit.comp_dst_x + ((cw + 3) // 4) * 4,
                speed_hit.comp_dst_y + ((ch + 3) // 4) * 4,
            )
        )
    if speed_needle_hit is not None and not speed_needle_hit.shared_island:
        nh, nw = speed_needle_hit.pixels.shape[:2]
        occupied.append(
            (
                speed_needle_hit.dst_x,
                speed_needle_hit.dst_y,
                speed_needle_hit.dst_x + ((nw + 3) // 4) * 4,
                speed_needle_hit.dst_y + ((nh + 3) // 4) * 4,
            )
        )
    for comp in composites:
        if comp.tach_range is not None:
            continue
        ch, cw = comp.comp_pixels.shape[:2]
        if comp.comp_padded:
            bw, bh = ((cw + 5) // 4) * 4, ((ch + 5) // 4) * 4
            occupied.append(
                (comp.comp_dst_x - 1, comp.comp_dst_y - 1, comp.comp_dst_x - 1 + bw, comp.comp_dst_y - 1 + bh)
            )
        else:
            occupied.append(
                (
                    comp.comp_dst_x,
                    comp.comp_dst_y,
                    comp.comp_dst_x + ((cw + 3) // 4) * 4,
                    comp.comp_dst_y + ((ch + 3) // 4) * 4,
                )
            )
    return occupied


def _find_needle_island(
    plan: _NeedlePlan | None,
    page,
    resolve,
    fonts,
    all_fonts,
    unclaimed,
    occupied: list[tuple[int, int, int, int]],
    right_limit: int,
    *,
    max_scale: float = 1.0,
    atlas_w: int = _SIZE,
    atlas_h: int = _SIZE,
) -> _NeedleIsland | None:
    if plan is None or not unclaimed:
        return None
    hit: _NeedleIsland | None = None
    for section, sub, selected, xy, sel_tris in unclaimed:
        ndata = _needle_island(
            page,
            resolve,
            fonts,
            all_fonts,
            plan,
            xy,
            sel_tris,
            section=section,
            sub=sub,
            selected=selected,
            occupied=occupied,
            right_limit=right_limit,
            max_scale=max_scale,
            atlas_w=atlas_w,
            atlas_h=atlas_h,
        )
        if ndata is not None:
            if hit is not None:
                return None
            hit = ndata
    return hit


def _find_speed_needle_island(
    page,
    resolve,
    fonts,
    all_fonts,
    unclaimed,
    static_hit,
    speed_hit,
    right_limit,
    *,
    composites: tuple = (),
    max_scale: float = 1.0,
    atlas_w: int = _SIZE,
    atlas_h: int = _SIZE,
) -> _NeedleIsland | None:
    return _find_needle_island(
        _parse_analog_speed(page),
        page,
        resolve,
        fonts,
        all_fonts,
        unclaimed,
        _occupied_boxes(static_hit, speed_hit, composites=composites),
        right_limit,
        max_scale=max_scale,
        atlas_w=atlas_w,
        atlas_h=atlas_h,
    )


def _find_tach_needle_island(
    page,
    resolve,
    fonts,
    all_fonts,
    unclaimed,
    static_hit,
    speed_hit,
    speed_needle_hit,
    right_limit,
    *,
    composites: tuple = (),
    max_scale: float = 1.0,
    atlas_w: int = _SIZE,
    atlas_h: int = _SIZE,
) -> _NeedleIsland | None:
    return _find_needle_island(
        _parse_tach_needle(page),
        page,
        resolve,
        fonts,
        all_fonts,
        unclaimed,
        _occupied_boxes(static_hit, speed_hit, speed_needle_hit, composites=composites),
        right_limit,
        max_scale=max_scale,
        atlas_w=atlas_w,
        atlas_h=atlas_h,
    )


def _fit_needle_plane(
    section: carbin.Section, verts: np.ndarray, xy: np.ndarray
) -> tuple[np.ndarray, np.ndarray, np.ndarray] | None:
    if len(verts) < 3:
        return None
    pos3 = np.asarray([section.lod0_vertices[int(vi)].position for vi in verts], dtype=float)
    if not _is_planar_3d(pos3):
        return None
    a_mat = np.column_stack((xy, np.ones(len(xy), dtype=float)))
    coef, _, _, _ = np.linalg.lstsq(a_mat, pos3, rcond=None)
    if float(np.linalg.norm(a_mat @ coef - pos3, axis=1).max()) > _PLANAR_MAX_DEV_M:
        return None
    n_cross = np.cross(coef[0], coef[1])
    if float(np.linalg.norm(n_cross)) <= 1e-9:
        return None
    return coef, pos3.mean(axis=0), n_cross


def _needle_plane(section: carbin.Section, isl: _NeedleIsland) -> tuple[np.ndarray, np.ndarray, np.ndarray] | None:
    """Verify 3D planarity and exact planar UV->3D affine mapping for a 2D needle island.

    Uses the full island when it is globally planar (preserving exact parity on flat dials),
    and narrows to triangles intersecting the needle's swept disk when outer bezel vertices
    bend out of plane while the dial face itself stays planar within `_PLANAR_MAX_DEV_M`.
    """
    if not any(getattr(sub, "_source_sub", sub) is isl.subsection for sub in section.subsections):
        return None
    orig_indices = np.asarray(isl.subsection.indices).reshape(-1, 3)
    sel_tris = orig_indices[isl.selected]
    used_verts = np.unique(sel_tris)
    if len(used_verts) != len(isl.orig_xy) or len(used_verts) < 3:
        return None
    full = _fit_needle_plane(section, used_verts, isl.orig_xy)
    if full is not None:
        return full
    if isl.swept_radius <= 0.0:
        return None
    local_tris = np.searchsorted(used_verts, sel_tris)
    xy_tris = isl.orig_xy[local_tris]
    disk_mask = _tris_intersecting_disk(xy_tris, isl.pivot_canvas[0], isl.pivot_canvas[1], isl.swept_radius)
    if not disk_mask.any():
        return None
    disk_verts = np.unique(sel_tris[disk_mask])
    disk_xy = isl.orig_xy[np.searchsorted(used_verts, disk_verts)]
    return _fit_needle_plane(section, disk_verts, disk_xy)


def _build_needle_dict(
    section: carbin.Section, isl: _NeedleIsland, eye: tuple[float, float, float] | tuple
) -> dict | None:
    plane = _needle_plane(section, isl)
    if plane is None:
        return None
    coef, centre, n_cross = plane
    n_unit = n_cross / float(np.linalg.norm(n_cross))
    if len(eye) == 3 and all(math.isfinite(c) for c in eye):
        eye_dir = np.asarray(eye, dtype=float) - centre
        towards = n_unit if float(np.dot(n_unit, eye_dir)) >= 0.0 else -n_unit
    else:
        # Forza cabin faces +z toward the driver.
        towards = n_unit if n_unit[2] >= 0.0 else -n_unit
    towards_t = (float(towards[0]), float(towards[1]), float(towards[2]))
    # Positive WPF RotateTransform.Angle turns +e_x toward +e_y (right-handed about n_cross).
    # DSF gauge normal = -towards_t (into the dash); reverse=True flips that axis.
    axis_sign = 1.0 if float(np.dot(n_cross, -towards)) > 0.0 else -1.0
    reverse = bool(axis_sign * (isl.a1 - isl.a0) < 0.0)
    top = isl.max_value * _MPH_PER_MS if isl.family == "speed" else isl.max_value
    per_unit = abs(isl.a1 - isl.a0) / top

    def map_3d(cx: float, cy: float, lift: float = 0.0) -> tuple[float, float, float]:
        p = cx * coef[0] + cy * coef[1] + coef[2] + lift * towards
        return (float(p[0]), float(p[1]), float(p[2]))

    lift = digital_dash.NEEDLE_LIFT
    return {
        "family": isl.family,
        "patch": SimpleNamespace(towards_eye=towards_t),
        "pivot": isl.pivot_canvas,
        "pivot3d": map_3d(*isl.pivot_canvas, 0.0),
        "rt": list(isl.rt_corners),
        "corners": [map_3d(cx, cy, lift) for cx, cy in isl.rt_corners],
        "rgba": isl.needle_rgba,
        "per_unit": per_unit,
        "rest_deg": 0.0,
        "reverse": reverse,
        "top": top,
    }


def _bind_needle_face(
    sections: list,
    isl: _NeedleIsland,
    rgba: np.ndarray,
    quads: list,
    removed: dict[tuple[int, int], np.ndarray],
) -> tuple[int, carbin.Section | None]:
    found = _locate_island(sections, isl)
    if found is None:
        return 0, None
    si, ui = found
    section = sections[si]
    sub = section.subsections[ui]
    if _needle_plane(section, isl) is None:
        return 0, None
    indices = np.asarray(isl.subsection.indices).reshape(-1, 3)
    vertices = np.unique(indices[isl.selected])
    visible = np.asarray(sub.indices).reshape(-1, 3)
    keep = np.isin(visible[:, 0], vertices)
    if not keep.any():
        return 0, None
    prev = removed.get((si, ui))
    removed[si, ui] = keep if prev is None else (prev | keep)
    chosen = visible[keep]
    used, local = np.unique(chosen, return_inverse=True)
    corners = [section.lod0_vertices[i].position for i in used]
    quads.append(
        digital_dash.Quad(
            corners,
            isl.uv[np.searchsorted(vertices, used)],
            digital_dash.STATIC,
            local.reshape(-1, 3).tolist(),
            single_sided=True,
        )
    )
    h, w = isl.pixels.shape[:2]
    rgba[isl.dst_y : isl.dst_y + h, isl.dst_x : isl.dst_x + w, :3] = isl.pixels
    return len(chosen), section


_build_speed_needle_dict = _build_needle_dict
_bind_speed_needle_face = _bind_needle_face
