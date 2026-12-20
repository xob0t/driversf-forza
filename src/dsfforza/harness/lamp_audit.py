"""Multi-state DSF vs exact Forza lamp audit oracle (`dsff lamp_audit`).

Compares every built DSF car against the exact decoded Forza race shader reference
(`harness/forza_render.py`, `research/forza-lenses-re.md` §1, §2, §7) across real
in-game lamp states on zoomed rear and front views:

- Rear:  `off`, `running` (DaytimeRunning=4), `brake` (DaytimeRunning|Brakes=6),
         `reverse` (pure reverse delta 36 - 4), `indicator` (pure indicator delta 24 - 0)
- Front: `off`, `running` (DaytimeRunning|Headlights=5, plus DaytimeRunning=4 glare),
         `indicator` (pure indicator delta 24 - 0)

`views.rear.brake.running_to_brake` reports the signed change from running
to braking on the same source pixels, alongside the brake-vs-off score.
It measures linear red and displayed 8-bit red under the same audit lighting
and DSF display transform on both cars, without bloom or grain.
The reference uses the actual shader states even where running is dark (FM4).
This is a diagnostic, with no minimum contrast or penalty.

FM4's `brakeReverseAmount` only has brake and reverse (no running tail or headlamp
shader glow, and no indicator shader). To evaluate real-game DSF behaviour without
false positives:
- Rear `running` on FM4 (and FH1 `tail_light`-only cars where Forza `running` has no
  glow) checks DSF `running` spatial pattern, hue, and unlit bleed against Forza's
  `brake` spatial mask at DSF's 0.2x running scale (`mode="fm4_proxy"`).
- Front `running` on FM4 (and FH1 `head_light`-only cars) builds a Forza headlamp
  spatial/colour reference by illuminating Forza's `head_light*` (or bare clear-covered
  front reflectors) through Forza's exact front lens/cover `sqrt(linear)` stack
  (`mode="fm4_head_proxy"`), catching blocked front covers, amber turn-signal bleed,
  and yellow-lens hue mismatches cleanly.
- Indicators on FM4 report `mode="fm4_no_forza_state"` and check DSF indicator hue
  and non-overlap with reverse/head lamps rather than flagging against an unlit shader.

    uv run dsff lamp_audit run --build out/build --out out/lamp-audit --jobs 4
    uv run dsff lamp_audit sheet out/lamp-audit --build out/build
"""

from __future__ import annotations

import argparse
import dataclasses
import itertools
import json
import math
import os
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from dsfforza import _accel
from dsfforza.build import port_batch
from dsfforza.game import car_render as cr
from dsfforza.harness import forza_render as fr
from dsfforza.harness import render_compare as rc

DEFAULT_SIZE = (400, 225)
ZOOM_DEPTH = rc.ZOOM_DEPTH
REAR_CAMERA = cr.Camera(168.0, 7.0, 1.6)
FRONT_CAMERA = cr.Camera(12.0, 7.0, 1.6)

# DSF Lua light masks (research/lights-re.md §2).
MASK_OFF = 0
MASK_RUN = 4  # DaytimeRunning
MASK_HEAD = 5  # DaytimeRunning | Headlights
MASK_BRAKE = 6  # DaytimeRunning | Brakes
MASK_IND = 24  # LeftIndicator | RightIndicator
MASK_REV = 36  # DaytimeRunning | Reverse

# Forza indicator delta states (include drl+sidelight in both base & active so
# drlin* and slin* techniques isolate cleanly without lighting pure drlwhite/slorange).
_FORZA_IND_BASE = fr.ForzaLampState(drl=1.0, sidelight=1.0)
_FORZA_IND_ON = fr.ForzaLampState(
    indicator_l=1.0, indicator_r=1.0, ind_mode_l=1.0, ind_mode_r=1.0, drl=1.0, sidelight=1.0
)

MIN_ROI_PX = 80
MIN_LIT_PX = 25
GLOW_ON_FLOOR = 0.03
GLOW_OFF_CEIL = 0.015
GLOW_REL_SHARE = 0.10
DEAD_LAMP_WEIGHT = 3.5  # Same severity for a lost cabin lamp as for a whole dark end.

# Thresholds for flagging per-state failures (objective visual/physical criteria).
LIMITS = {
    "missing": 0.25,
    "non_lamp_prog": 0.25,
    "off_dL": 18.0,
    "off_dE": 22.0,
    "off_ssim": 0.55,
    "dead_frac": 0.35,
    "bleed_frac": 0.25,
    "bleed_px": 40,
    "bleed_chamber_frac": 0.08,
    "bleed_chamber_px": 80,
    "iou": 0.45,
    "spatial_corr": 0.50,
    "lit_ssim": 0.50,
    "bright_lo": 0.25,
    "bright_hi": 4.0,
    "hue_deg": 20.0,
    "chroma_err": 0.18,
    "flat_spread_ratio": 0.45,
    "glare_drl": 4.3,
    "stray_px": 40,
}

# Root-cause architecture categories for taxonomy grouping.
RC_COVER_BLOCKED = "lights_glass_cover_blocked"
RC_COVER_GEOM_ORDER = "lights_glass_geometry_or_order"
RC_LIGHTS_GLS = "lights_gls_translucency_or_shader"
RC_DETAIL_GLASS = "detail_glass_optics_or_fallback"
RC_BACKING_UNLIT = "backing_unlit_shading_mismatch"
RC_GLOW_CLIP_SCALE = "glow_8bit_clipping_or_scale"
RC_UNLIT_BLEED = "unlit_bleed_or_wrong_slot"
RC_MISSING_SLOT = "missing_or_wrong_lamp_slot"
RC_HUE_COLOUR = "hue_or_colour_mismatch"
RC_GEOM_PROG = "geometry_or_program_mismatch"


@dataclass(frozen=True)
class AuditInput:
    """Loaded exterior DSF scene and exact Forza reference scene for one car."""

    media: str
    spool_id: int
    game: str
    ours: cr.Scene
    ref: cr.Scene
    origins: list[fr.Origin]
    lamp_settings: dict
    box: tuple[np.ndarray, np.ndarray]


def _resolve_car_source(build: Path, media: str, spool_id: int) -> Path | tuple[Path, Path]:
    """Return either `dngvehicles.sp` or `(vanilla_sp, work/<media>.chnk)` read-only."""
    sp = Path(build) / "dngvehicles.sp"
    if sp.is_file():
        return sp
    found = rc.merge_plan(build)
    if found is None:
        raise FileNotFoundError(f"{build}: neither dngvehicles.sp nor {rc.MERGE_PLAN}")
    vanilla_sp, plan = found
    by_sid = {int(c["spool_id"]): Path(c["chunk"]) for c in plan}
    chunk = by_sid.get(spool_id)
    if chunk is None or not chunk.is_file():
        chunk = Path(build) / "work" / f"{media}.chnk"
    if not chunk.is_file():
        raise FileNotFoundError(f"{media}: missing chunk {chunk}")
    return (vanilla_sp, chunk)


def load_audit_input(build: Path, media: str, spool_id: int) -> AuditInput:
    """Load DSF exterior scene (no interior) and Forza exact shader reference (no LampPlan)."""
    report = rc.car_report(build, media)
    if report is None or "entry" not in report:
        raise FileNotFoundError(f"{media}: missing converter report work/{media}.json")
    rep = report["entry"]
    lod = int(rep["lods"]["exterior"])
    source = _resolve_car_source(build, media, spool_id)
    ours = cr.load_scene(source, spool_id, interior=False, entry="exterior", physical=True)
    folder = rc._cache_dir(media, report)
    fs = fr.body_scene(folder, media, rep["placement"], lod, ours.info["paint"], hubs=None, plan_lamps=False)
    wheel = ours.info["wheel"]
    body_pts = ours.pos[~wheel].reshape(-1, 3) if (~wheel).any() else ours.pos.reshape(-1, 3)
    box = (body_pts.min(axis=0), body_pts.max(axis=0))
    return AuditInput(
        media=media,
        spool_id=spool_id,
        game=str(fs.notes.get("game", report.get("game", "FM4"))),
        ours=ours,
        ref=fs.scene,
        origins=fs.origins,
        lamp_settings=fs.notes.get("lamp_settings", {}),
        box=box,
    )


def _view_box(end: str, box: tuple[np.ndarray, np.ndarray]) -> tuple[np.ndarray, np.ndarray]:
    lo, hi = np.array(box[0], np.float64), np.array(box[1], np.float64)
    if end == "front":
        lo[2] = hi[2] - ZOOM_DEPTH
    else:
        hi[2] = lo[2] + ZOOM_DEPTH
    return lo, hi


def _lighting(mask: int) -> cr.Lighting:
    return cr.Lighting("audit", lamps=mask, exposure=1.7, white=5.0)


def _shade_dsf(scene: cr.Scene, frame: cr.Frame, mask: int) -> np.ndarray:
    h, w = frame.view.height, frame.view.width
    lt = _lighting(mask)
    lrgb = cr.dsf_lamp_rgb(scene.lamps, lt) if mask else None
    col, _ = cr.shade(scene, frame, lt, lrgb, shadow=False)
    return col.reshape(h, w, 3)


def _shade_forza(scene: cr.Scene, frame: cr.Frame, state: fr.ForzaLampState) -> np.ndarray:
    h, w = frame.view.height, frame.view.width
    col, _ = cr.shade(scene, frame, cr.DAY, None, shadow=False, forza_state=state)
    return col.reshape(h, w, 3)


def _shade_forza_head_proxy(scene: cr.Scene, frame: cr.Frame, origins: list[fr.Origin]) -> np.ndarray:
    """Render Forza front headlamp spatial/colour target through Forza's exact lens/cover stack.

    Used only for FM4 (and FH1 `head_light`-only) cars where Forza's race shader has no
    headlamp emission constant: illuminates `head_light`/`head_light2` (or bare front
    reflectors when no `head_light*` exists) by texture alpha `A` behind Forza's exact
    `detail_glass_*` / `lights_glass` / `glass` `sqrt(linear)` compositing stack. FM4
    `head_light` has no glow term in Forza so its RGB is unlit chrome diffuse (often dark),
    not an emission mask.
    """
    h, w = frame.view.height, frame.view.width
    has_head = any(o.region == fr.FRONT_LAMPS and o.technique.lower().startswith("head_light") for o in origins)
    head_origs = {
        i
        for i, o in enumerate(origins)
        if o.region == fr.FRONT_LAMPS
        and (
            o.technique.lower().startswith("head_light")
            if has_head
            else o.technique.lower() in ("textured_reflector", "reflector")
        )
    }
    if not head_origs or scene.tag is None:
        return _shade_forza(scene, frame, fr.FORZA_STATES["off"])
    tag_in = np.array([i in head_origs for i in range(len(origins))], bool)
    tri_on = tag_in[scene.tag]
    lamp = np.where(tri_on, 0, -1).astype(np.int32)

    # Use a temporary Scene view carrying the proxy lamp on head_light* triangles; pass
    # forza_state=None so _resolve_glow lights ONLY those triangles (keeping all passive
    # covers/lenses at zero emission!) through exact sqrt(linear). FM4 head_light is opaque
    # with no glow term, so its texture alpha can be unused 0.0 (e.g. LOT_Eleven_56,
    # AST_007_AMRLola_09, MER_300SEL_72) and its RGB is unlit diffuse; set proxy alpha=1.
    def _proxy_mat(m: cr.Material) -> cr.Material:
        fl = m.forza_lamp
        if fl is None:
            return m
        is_target = (
            fl.technique.startswith("head_light") if has_head else fl.technique in ("textured_reflector", "reflector")
        )
        if not is_target:
            return m
        new_fl = dataclasses.replace(fl, technique="head_light", family="lamp")
        if m.texture is not None and m.texture.shape[-1] == 4:
            tex = m.texture.copy()
            tex[..., 3] = 1.0
            return dataclasses.replace(m, forza_lamp=new_fl, texture=tex)
        return dataclasses.replace(m, forza_lamp=new_fl)

    mats = [_proxy_mat(m) for m in scene.materials]
    proxy_scene = dataclasses.replace(scene, materials=mats, lamp=lamp, lamps=[cr.LampInfo(0x1D, 8)])
    # Use VEH_COLOUR_BOOST (5.0) white so headlamps behind high-opacity front lights_glass covers
    # (e.g. BMW_M5_95, VOL_850_97 at a=0.90) stay cleanly above GLOW_ON_FLOOR in Forza's sqrt-RT.
    lrgb = np.array([[5.0, 5.0, 5.0]], dtype=np.float32)
    col, _ = cr.shade(proxy_scene, frame, cr.DAY, lrgb, shadow=False, forza_state=None)
    return col.reshape(h, w, 3)


def _ref_lamp_mask(frame: cr.Frame, origins: list[fr.Origin], region_name: str, scene: cr.Scene) -> np.ndarray:
    is_reg = np.array([o.region == region_name for o in origins], bool)
    return _origin_mask(frame, scene, is_reg)


def _origin_mask(frame: cr.Frame, scene: cr.Scene, is_reg: np.ndarray) -> np.ndarray:
    h, w = frame.view.height, frame.view.width
    mask = np.zeros(h * w, bool)
    hit = frame.tri >= 0
    if hit.any():
        mask[hit] = is_reg[scene.tag[frame.tri[hit]]]
    for on, gtri in reversed(frame.layers):
        mask[on] |= is_reg[scene.tag[gtri]]
    return mask.reshape(h, w)


def _bound_triangles(scene: cr.Scene, source: np.ndarray, mask: int) -> int:
    """Count matches even if hidden by the roof or too small to rasterize.
    Compare the three corners, consuming a drawn triangle only once."""
    from dsfforza.convert import lights
    from dsfforza.formats.vehicle_mesh import POSITION_SCALE

    if scene.lamp is None or not scene.lamps:
        return 0
    active = np.array([lights.lamp_level(lp.type, mask) > lights.lamp_level(lp.type, MASK_RUN) for lp in scene.lamps])
    drawn = scene.pos[(scene.lamp >= 0) & active[scene.lamp]]
    # Half a DSF position step plus half a unit of the four-decimal dy/dz
    # in the placement report (conversion.py). Triangle order can change.
    tolerance = POSITION_SCALE / 2 + 0.0001 / 2
    used = np.zeros(len(drawn), bool)
    centres = drawn.mean(axis=1)
    for tri in source:
        near = np.flatnonzero(~used & (np.abs(centres - tri.mean(axis=0)).max(axis=1) <= tolerance))
        for k in near:
            if any(np.abs(drawn[k, order] - tri).max() <= tolerance for order in itertools.permutations(range(3))):
                used[k] = True
                break
    return int(used.sum())


def _audit_cabin_lamp(inp, frame, mask, ours_delta, ref_delta, metrics, flags):
    """Large working side clusters can hide a missing window lamp or bulb
    in the whole-end metrics (#816). Check the cabin emitters separately."""
    from dsfforza.convert import lights

    state = {MASK_BRAKE: "brake", MASK_REV: "reverse"}[mask]

    def responds(origin):
        if mask == MASK_REV:
            return origin.function == lights.REVERSE
        # tail_light* reads the brake register in both games. The
        # broader TAIL family also includes running-only taillightst.
        return origin.technique.lower() in lights.FH1_BRAKE_ONLY or origin.function == lights.BRAKE

    cabin = np.array(
        [
            o.region == fr.REAR_LAMPS and fr.CABIN_SECTION.match(o.section) is not None and responds(o)
            for o in inp.origins
        ]
    )
    if not cabin.any():
        return
    source = inp.ref.pos[cabin[inp.ref.tag]]
    bound = _bound_triangles(inp.ours, source, mask)
    lit = _origin_mask(frame, inp.ref, cabin) & (ref_delta.max(axis=-1) > GLOW_ON_FLOOR)
    responding = int((lit & (ours_delta.max(axis=-1) > GLOW_ON_FLOOR)).sum())
    metrics["cabin"] = {
        "triangles": len(source),
        "bound": bound,
        "ref_lit_px": int(lit.sum()),
        "responding_px": responding,
    }
    if bound < len(source) or (lit.any() and not responding):
        missing = 1 - bound / len(source) if bound < len(source) else 1.0
        flags.append(
            _flag_entry(
                "rear",
                state,
                "dead_cabin_lamp",
                missing,
                missing * DEAD_LAMP_WEIGHT,
                [RC_MISSING_SLOT if bound < len(source) else RC_GEOM_PROG],
                f"Cabin {state} lamp: {bound}/{len(source)} {state}-bound triangles, "
                f"{responding}/{lit.sum()} Forza {state} pixels respond",
            )
        )


def _dsf_maps(frame: cr.Frame, scene: cr.Scene) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(program_map (h,w), has_lamp_byte (h,w), dsf_lamp_mask (h,w)) for a DSF frame."""
    h, w = frame.view.height, frame.view.width
    progs = rc._program_ids(scene)
    pmap = rc.tri_map(frame, progs)
    behind = rc.tri_map(frame, progs, see_through=False)
    pmap = np.where((pmap == rc.PID["glass"]) & (behind != rc.PID["none"]), behind, pmap)
    has_lb = np.zeros(h * w, bool)
    if scene.lamp is not None:
        hit = frame.tri >= 0
        has_lb[hit] = scene.lamp[frame.tri[hit]] >= 0
        for on, gtri in reversed(frame.layers):
            has_lb[on] |= scene.lamp[gtri] >= 0
    has_lb = has_lb.reshape(h, w)
    is_lamp_prog = np.isin(pmap, [rc.PID["lights"], rc.PID["optics"]])
    return pmap, has_lb, (is_lamp_prog | has_lb)


# --- Objective image & glow metrics -------------------------------------------------------------


def _ssim_masked(a: np.ndarray, b: np.ndarray, mask: np.ndarray, radius: int = 3, data_range: float = 100.0) -> float:
    """Windowed SSIM (7x7 default) averaged over `mask` pixels."""
    if int(mask.sum()) < 16:
        return 1.0
    x = a.astype(np.float64)
    y = b.astype(np.float64)
    mu_x = rc._box_blur(x, radius)
    mu_y = rc._box_blur(y, radius)
    sig_x2 = np.maximum(rc._box_blur(x * x, radius) - mu_x * mu_x, 0.0)
    sig_y2 = np.maximum(rc._box_blur(y * y, radius) - mu_y * mu_y, 0.0)
    sig_xy = rc._box_blur(x * y, radius) - mu_x * mu_y
    c1 = (0.01 * data_range) ** 2
    c2 = (0.03 * data_range) ** 2
    num = (2.0 * mu_x * mu_y + c1) * (2.0 * sig_xy + c2)
    den = (mu_x * mu_x + mu_y * mu_y + c1) * (sig_x2 + sig_y2 + c2)
    val = num / np.maximum(den, 1e-12)
    return float(np.clip(val[mask], -1.0, 1.0).mean())


def _rgb_hue_deg(rgb: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(hue_deg [0, 360), saturation [0, 1]) for linear RGB (N, 3) >= 0."""
    mx = rgb.max(axis=1)
    mn = rgb.min(axis=1)
    delta = mx - mn
    sat = np.where(mx > 1e-6, delta / np.maximum(mx, 1e-6), 0.0)
    h = np.zeros(len(rgb), dtype=np.float64)
    nz = delta > 1e-6
    r, g, b = rgb[nz, 0], rgb[nz, 1], rgb[nz, 2]
    d = delta[nz]
    m = mx[nz]
    hr = ((g - b) / d) % 6.0
    hg = (b - r) / d + 2.0
    hb = (r - g) / d + 4.0
    h[nz] = np.where(m == r, hr, np.where(m == g, hg, hb)) * 60.0
    return h, sat


def _hue_and_chroma_error(g_ours: np.ndarray, g_ref: np.ndarray, overlap: np.ndarray) -> tuple[float, float]:
    """(saturation-weighted hue error deg, L2 chromaticity error) on overlapping lit pixels."""
    if int(overlap.sum()) < 10:
        return 0.0, 0.0
    co = np.maximum(g_ours[overlap], 0.0).astype(np.float64)
    cf = np.maximum(g_ref[overlap], 0.0).astype(np.float64)
    so = co / np.maximum(co.sum(axis=1, keepdims=True), 1e-6)
    sf = cf / np.maximum(cf.sum(axis=1, keepdims=True), 1e-6)
    chroma_err = float(np.linalg.norm(so - sf, axis=1).mean())
    ho, sat_o = _rgb_hue_deg(co)
    hf, sat_f = _rgb_hue_deg(cf)
    # Compute hue error only on genuinely chromatic pixels (min saturation >= 0.30 on both
    # sides) so warm-white DSF vs neutral-white Forza reverse/head lamps never produce noisy
    # 150-degree hue angles; white-vs-colour (e.g. #416) is caught by `chroma_err`.
    w = np.where((sat_o >= 0.30) & (sat_f >= 0.30), np.minimum(sat_o, sat_f), 0.0)
    if float(w.sum()) < 3.0:
        return 0.0, chroma_err
    diff = np.abs(ho - hf)
    diff = np.minimum(diff, 360.0 - diff)
    hue_err = float((diff * w).sum() / w.sum())
    return hue_err, chroma_err


def score_off_state(
    ours_rgb: np.ndarray,
    ref_rgb: np.ndarray,
    ref_mask: np.ndarray,
    dsf_mask: np.ndarray,
    pmap: np.ndarray,
) -> dict:
    """Objective unlit lamp comparison over lamp ROI."""
    roi = ref_mask | dsf_mask
    n_ref, n_ours, n_roi = int(ref_mask.sum()), int(dsf_mask.sum()), int(roi.sum())
    if n_roi < MIN_ROI_PX:
        return {"ref_px": n_ref, "ours_px": n_ours, "roi_px": n_roi, "skipped": True}
    lo = rc._lab(ours_rgb, "day")
    lf = rc._lab(ref_rgb, "day")
    inner = rc._erode(roi, 1)
    if int(inner.sum()) < MIN_ROI_PX // 2:
        inner = roi
    a, b = lo[inner], lf[inner]
    de = np.linalg.norm(a - b, axis=1)
    ssim = _ssim_masked(lo[..., 0], lf[..., 0], inner, radius=3, data_range=100.0)
    ho = lo[..., 0] - rc._masked_mean(lo[..., 0], roi, 4)
    hf = lf[..., 0] - rc._masked_mean(lf[..., 0], roi, 4)
    x, y = ho[inner], hf[inner]
    den = math.sqrt(float((x * x).sum() * (y * y).sum()))
    struct_corr = float((x * y).sum() / den) if den > 1e-6 else 0.0
    c_o = float(rc._local_std(lo[..., 0], roi)[inner].mean())
    c_f = float(rc._local_std(lf[..., 0], roi)[inner].mean())
    ps = np.bincount(pmap[ref_mask], minlength=len(rc.PROGRAMS)) / max(n_ref, 1)
    drawn_as = {rc.PROGRAMS[i]: round(float(s), 3) for i, s in enumerate(ps) if s >= 0.02}
    non_lamp = sum(v for k, v in drawn_as.items() if k not in rc.LAMP_PROGRAMS)
    missing = float((ref_mask & (pmap == 0)).sum()) / max(n_ref, 1)
    return {
        "ref_px": n_ref,
        "ours_px": n_ours,
        "roi_px": n_roi,
        "missing_frac": round(missing, 3),
        "L_ours": round(float(a[:, 0].mean()), 1),
        "L_ref": round(float(b[:, 0].mean()), 1),
        "dL": round(float(a[:, 0].mean() - b[:, 0].mean()), 1),
        "dE_mean": round(float(de.mean()), 1),
        "dE_p90": round(float(np.percentile(de, 90)), 1),
        "ssim": round(ssim, 3),
        "struct_corr": round(struct_corr, 3),
        "contrast_ratio": round(c_o / max(c_f, 0.1), 3),
        "non_lamp_frac": round(non_lamp, 3),
        "drawn_as": drawn_as,
    }


def _brake_response(off: np.ndarray, running: np.ndarray, brake: np.ndarray) -> dict:
    """Median red levels and paired changes on the selected pixels (#820)."""

    # C0305A02 clips the scene before postprocessing (research/lights-re.md §1).
    # Quantize each frame first and subtract as signed values, as for two screenshots.
    def red(rgb: np.ndarray) -> np.ndarray:
        display = cr.display(np.clip(rgb, 0, 6), cr.DAY_LIT)
        return (cr._linear_to_srgb(display[:, 0]) * 255 + 0.5).astype(np.int16)

    r_run, r_brake = red(running), red(brake)
    return {
        "off_r8": float(np.median(red(off))),
        "running_r8": float(np.median(r_run)),
        "brake_r8": float(np.median(r_brake)),
        "delta_r8": float(np.median(r_brake - r_run)),
        "delta_linear_r": round(float(np.median(brake[:, 0] - running[:, 0])), 5),
    }


def _brake_contrast(
    ref_mask: np.ndarray,
    ref_off: np.ndarray,
    ref_run: np.ndarray,
    ref_brk: np.ndarray,
    ours_off: np.ndarray,
    ours_run: np.ndarray,
    ours_brk: np.ndarray,
) -> dict:
    # Start with the audit's brake-vs-off floor, excluding steady position lights.
    # Don't threshold the increment itself or require any response from the port.
    lit = ref_mask & ((ref_brk - ref_off).max(axis=-1) > GLOW_ON_FLOOR)
    pixels = lit & (ref_brk != ref_run).any(axis=-1)
    if not pixels.any():
        return {"pixels": 0}
    return {
        "pixels": int(pixels.sum()),
        "ref_running_px": int(((ref_run[pixels] - ref_off[pixels]).max(axis=-1) > GLOW_ON_FLOOR).sum()),
        "ref": _brake_response(ref_off[pixels], ref_run[pixels], ref_brk[pixels]),
        "ours": _brake_response(ours_off[pixels], ours_run[pixels], ours_brk[pixels]),
    }


def _dsf_type_mask(frame: cr.Frame, scene: cr.Scene, lamp_types: set[int]) -> np.ndarray:
    """(h, w) bool mask of pixels whose DSF UPVH lamp type is in `lamp_types`."""
    h, w = frame.view.height, frame.view.width
    mask = np.zeros(h * w, bool)
    if scene.lamp is None or not scene.lamps:
        return mask.reshape(h, w)
    match = np.array([lp.type in lamp_types for lp in scene.lamps], bool)
    hit = frame.tri >= 0
    if hit.any():
        li = scene.lamp[frame.tri[hit]]
        mask[hit] = np.where(li >= 0, match[np.maximum(li, 0)], False)
    for on, gtri in reversed(frame.layers):
        li = scene.lamp[gtri]
        mask[on] |= np.where(li >= 0, match[np.maximum(li, 0)], False)
    return mask.reshape(h, w)


def score_lit_state(
    ours_lit: np.ndarray,
    ours_base: np.ndarray,
    ref_lit: np.ndarray,
    ref_base: np.ndarray,
    roi: np.ndarray,
    *,
    mode: str,
    expected_scale: float = 1.0,
    exclude_ref_mask: np.ndarray | None = None,
) -> dict:
    """Objective lit-state comparison on linear glow delta and tone-mapped display."""
    g_ours = np.maximum(ours_lit - ours_base, 0.0)
    g_ref = np.maximum(ref_lit - ref_base, 0.0)
    m_ours = g_ours.max(axis=-1)
    m_ref = g_ref.max(axis=-1)
    ref_roi = roi & ~exclude_ref_mask if exclude_ref_mask is not None else roi
    # Compute lit masks in Reinhard-compressed perceptual space t = m / (1 + m) in [0, 1)
    # so HDR hotspots (e.g. Forza BrakeColor=590 or Reverse=95 linear on an uncovered edge)
    # cannot raise the linear threshold above 1.0 and hide genuine glowing pixels behind covers.
    on_floor_o = GLOW_ON_FLOOR * min(expected_scale, 1.0)
    pos_o = roi & (m_ours > on_floor_o)
    pos_f = ref_roi & (m_ref > GLOW_ON_FLOOR)
    p95_o = float(np.percentile(m_ours[pos_o], 95)) if pos_o.any() else 0.0
    p95_f = float(np.percentile(m_ref[pos_f], 95)) if pos_f.any() else 0.0
    tm_o = m_ours / (1.0 + m_ours)
    tm_f = m_ref / (1.0 + m_ref)
    tp95_o = float(np.percentile(tm_o[pos_o], 95)) if pos_o.any() else 0.0
    tp95_f = float(np.percentile(tm_f[pos_f], 95)) if pos_f.any() else 0.0
    thr_o = max(on_floor_o / (1.0 + on_floor_o), GLOW_REL_SHARE * tp95_o)
    thr_f = max(GLOW_ON_FLOOR / (1.0 + GLOW_ON_FLOOR), GLOW_REL_SHARE * tp95_f)
    lit_o = roi & (tm_o > thr_o)
    lit_f = ref_roi & (tm_f > thr_f)
    n_lo, n_lf = int(lit_o.sum()), int(lit_f.sum())
    stray_px = int(((m_ours > max(GLOW_ON_FLOOR, 0.15)) & ~roi).sum())
    out: dict = {
        "mode": mode,
        "ref_lit_px": n_lf,
        "ours_lit_px": n_lo,
        "ref_p95": round(p95_f, 3),
        "ours_p95": round(p95_o, 3),
        "stray_px": stray_px,
    }
    if n_lo >= 10:
        out["ours_p50"] = round(float(np.percentile(m_ours[lit_o], 50)), 3)
        out["spread_ours"] = round(float(np.std(m_ours[lit_o]) / max(float(np.mean(m_ours[lit_o])), 1e-6)), 3)
    if n_lf >= 10:
        out["ref_p50"] = round(float(np.percentile(m_ref[lit_f], 50)), 3)
        out["spread_ref"] = round(float(np.std(m_ref[lit_f]) / max(float(np.mean(m_ref[lit_f])), 1e-6)), 3)
    if mode == "fm4_no_forza_state":
        if n_lo >= 10:
            co = g_ours[lit_o].mean(axis=0)
            s = float(co.sum()) or 1.0
            out["ours_chroma"] = [round(float(x / s), 3) for x in co]
        return out
    if n_lf < MIN_LIT_PX and n_lo < MIN_LIT_PX:
        out["mode"] = "none"
        return out
    union = lit_f | lit_o
    inter = lit_f & lit_o
    dead_frac = float((lit_f & (m_ours < on_floor_o)).sum()) / n_lf if n_lf else 0.0
    bleed_mask = lit_o & (m_ref < GLOW_OFF_CEIL)
    bleed_px = int(bleed_mask.sum())
    bleed_frac = bleed_px / n_lo if n_lo else 0.0
    iou = float(inter.sum()) / max(int(union.sum()), 1)
    # Perceptual sqrt-space spatial correlation over the full lamp ROI (lit + unlit chambers)
    # so uniform lit chambers with high IoU score near +1 while stripes/triangles/missing
    # chambers drop sharply.
    corr_mask = ref_roi if exclude_ref_mask is not None else roi
    if int(corr_mask.sum()) >= 16:
        xo = np.sqrt(m_ours[corr_mask].astype(np.float64))
        xf = np.sqrt(m_ref[corr_mask].astype(np.float64))
        xo_c, xf_c = xo - xo.mean(), xf - xf.mean()
        den = math.sqrt(float((xo_c * xo_c).sum() * (xf_c * xf_c).sum()))
        sp_corr = float((xo_c * xf_c).sum() / den) if den > 1e-9 else (1.0 if iou > 0.9 else 0.0)
    else:
        sp_corr = 0.0
    disp_o = cr.display(ours_lit, cr.DAY_LIT) @ cr.REC709
    disp_f = cr.display(ref_lit, cr.DAY_LIT) @ cr.REC709
    lit_ssim = _ssim_masked(disp_o, disp_f, roi, radius=3, data_range=1.0)
    hue_deg, chroma_err = _hue_and_chroma_error(g_ours, g_ref, inter)
    b_ratio = (p95_o / max(p95_f * expected_scale, 1e-4)) if n_lf >= MIN_LIT_PX else None
    out.update(
        {
            "dead_frac": round(dead_frac, 3),
            "bleed_frac": round(bleed_frac, 3),
            "bleed_px": bleed_px,
            "iou": round(iou, 3),
            "spatial_corr": round(sp_corr, 3),
            "ssim": round(lit_ssim, 3),
            "hue_err_deg": round(hue_deg, 1),
            "chroma_err": round(chroma_err, 3),
            "brightness_ratio": round(b_ratio, 3) if b_ratio is not None else None,
        }
    )
    return out


# --- Metadata extraction & automatic root-cause classification ----------------------------------


def _collect_dsf_view_info(
    ours: cr.Scene, ours_frame: cr.Frame, flat_roi: np.ndarray
) -> tuple[list[cr.Material], bool, list[list[int]]]:
    """Collect visible DSF materials, cover-behind-lens flag, and UPVH lamp (type, colour) pairs."""
    vis_mats: set[int] = set()
    lamp_types: set[tuple[int, int]] = set()
    cover_orders: list[int] = []
    mul_orders: list[int] = []

    def _scan_tris(tris: np.ndarray) -> None:
        if not len(tris):
            return
        vis_mats.update(int(m) for m in np.unique(ours.mat[tris]))
        if ours.lamp is not None and ours.lamps:
            for li in np.unique(ours.lamp[tris]):
                if li >= 0:
                    lp = ours.lamps[int(li)]
                    lamp_types.add((lp.type, lp.colour))

    hit = np.flatnonzero((ours_frame.tri >= 0) & flat_roi)
    if len(hit):
        _scan_tris(ours_frame.tri[hit])
    for on, gtri in ours_frame.layers:
        sel = flat_roi[on]
        if not sel.any():
            continue
        gt = gtri[sel]
        _scan_tris(gt)
        if ours.trans_order is not None:
            ords = ours.trans_order[gt]
            valid = ords >= 0
            for tri_i, ord_i in zip(gt[valid], ords[valid], strict=True):
                k = ours.materials[ours.mat[tri_i]].kind
                if k == "optics_cover":
                    cover_orders.append(int(ord_i))
                elif k == "optics_mul":
                    mul_orders.append(int(ord_i))
    mats_vis = [ours.materials[m] for m in vis_mats]
    behind_lens = bool(cover_orders and mul_orders and min(cover_orders) < max(mul_orders))
    return mats_vis, behind_lens, sorted([list(x) for x in lamp_types])


def extract_end_meta(
    inp: AuditInput,
    end: str,
    ours_frame: cr.Frame,
    pmap: np.ndarray,
    ref_mask: np.ndarray,
) -> dict:
    """Layer/technique metadata for one end (`rear` or `front`) from Forza + built DSF."""
    region_name = fr.FRONT_LAMPS if end == "front" else fr.REAR_LAMPS
    techs = sorted({o.technique.lower() for o in inp.origins if o.region == region_name})
    mats_vis, behind_lens, lamp_types = _collect_dsf_view_info(inp.ours, ours_frame, ref_mask.ravel())

    max_brake, max_rev = 0.0, 0.0
    lg_max_op = None
    for t in techs:
        spec = fr.forza_lamp_spec(t, inp.lamp_settings, fm4=inp.game == "FM4")
        max_brake = max(max_brake, *spec.glow_color("brakecolor"))
        max_rev = max(max_rev, *spec.glow_color("reverselightcolor"))
        if t == "lights_glass":
            lg_max_op = round(spec.glass_max_opacity, 3)

    n_ref = max(int(ref_mask.sum()), 1)
    non_lamp_frac = float(np.isin(pmap[ref_mask], [rc.PID[p] for p in rc.LAMP_PROGRAMS], invert=True).sum()) / n_ref
    return {
        "game": inp.game,
        "techniques": techs,
        "has_detail_glass": any(t.startswith("detail_glass") for t in techs),
        "has_lights_glass": "lights_glass" in techs,
        "has_plain_glass": any(t in fr.UNTEXTURED_GLASS for t in techs),
        "has_lights_gls": any(t.startswith("lights_gls_") and t != "lights_gls_noemit" for t in techs),
        "has_lights_gls_noemit": "lights_gls_noemit" in techs,
        "has_reflector": any(t in ("textured_reflector", "reflector") for t in techs),
        "has_fog": any(t in ("fogred", "fogwhite") for t in techs),
        "has_drl": any(t.startswith("drl") for t in techs),
        "has_slorange": any(t.startswith(("slorange", "slin")) for t in techs),
        "max_brake_lin": round(max_brake, 2),
        "max_reverse_lin": round(max_rev, 2),
        "lights_glass_max_op": lg_max_op,
        "dsf_has_optics_mul": any(m.kind == "optics_mul" for m in mats_vis),
        "dsf_has_optics_refl": any(m.kind == "optics_refl" for m in mats_vis),
        "dsf_has_optics_cover": any(m.kind == "optics_cover" for m in mats_vis),
        "dsf_has_cover_emit_map": any(
            m.kind == "optics_cover" and m.optics is not None and m.optics.emit_max > 0.0 for m in mats_vis
        ),
        "dsf_cover_behind_lens": behind_lens,
        "dsf_lamp_types": lamp_types,
        "dsf_non_lamp_frac": round(non_lamp_frac, 3),
    }


def _flag_entry(
    view: str, state: str, what: str, value: float, severity: float, causes: list[str], detail: str
) -> dict:
    return {
        "view": view,
        "state": state,
        "what": what,
        "value": round(float(value), 3),
        "severity": round(float(severity), 3),
        "root_causes": sorted(set(causes)),
        "detail": detail,
    }


def _off_flags(view: str, m: dict, meta: dict) -> list[dict]:
    if m.get("skipped"):
        return []
    flags: list[dict] = []
    if m["missing_frac"] >= LIMITS["missing"]:
        flags.append(
            _flag_entry(
                view,
                "off",
                "missing",
                m["missing_frac"],
                m["missing_frac"] * 3.0,
                [RC_GEOM_PROG],
                f"{m['missing_frac']:.0%} lamp pixels missing",
            )
        )
    if m["non_lamp_frac"] >= LIMITS["non_lamp_prog"]:
        flags.append(
            _flag_entry(
                view,
                "off",
                "non_lamp_program",
                m["non_lamp_frac"],
                m["non_lamp_frac"] * 2.5,
                [RC_GEOM_PROG],
                f"{m['non_lamp_frac']:.0%} drawn as non-lamp program ({m['drawn_as']})",
            )
        )
    if abs(m["dL"]) >= LIMITS["off_dL"] or m["dE_mean"] >= LIMITS["off_dE"]:
        causes = _off_tone_causes(meta)
        sev = max(abs(m["dL"]) / 25.0, m["dE_mean"] / 30.0)
        flags.append(
            _flag_entry(
                view,
                "off",
                "unlit_tone",
                m["dE_mean"],
                sev,
                causes,
                f"unlit dE={m['dE_mean']} dL={m['dL']:+.1f} (L* {m['L_ours']} vs {m['L_ref']})",
            )
        )
    if m["ssim"] < LIMITS["off_ssim"]:
        causes = _off_struct_causes(meta)
        sev = (LIMITS["off_ssim"] - m["ssim"]) * 3.0
        flags.append(
            _flag_entry(
                view,
                "off",
                "unlit_structure",
                m["ssim"],
                sev,
                causes,
                f"unlit SSIM={m['ssim']:.3f} struct={m['struct_corr']:.3f}",
            )
        )
    return flags


def _off_tone_causes(meta: dict) -> list[str]:
    causes: list[str] = []
    if meta["has_lights_gls"] or meta["has_lights_gls_noemit"]:
        causes.append(RC_LIGHTS_GLS)
    if meta["has_detail_glass"] and not meta["dsf_has_optics_mul"]:
        causes.append(RC_DETAIL_GLASS)
    if meta["has_lights_glass"] and not meta["dsf_has_optics_cover"]:
        causes.append(RC_COVER_GEOM_ORDER)
    if not causes:
        causes.append(RC_BACKING_UNLIT)
    return causes


def _off_struct_causes(meta: dict) -> list[str]:
    causes: list[str] = []
    if meta["has_lights_glass"]:
        causes.append(RC_COVER_GEOM_ORDER)
    if meta["has_detail_glass"]:
        causes.append(RC_DETAIL_GLASS)
    if meta["has_lights_gls"] or meta["has_lights_gls_noemit"]:
        causes.append(RC_LIGHTS_GLS)
    if not causes:
        causes.append(RC_BACKING_UNLIT)
    return causes


def _lit_flags(view: str, state: str, m: dict, meta: dict) -> list[dict]:
    mode = m.get("mode", "none")
    if mode in ("none", "fm4_no_forza_state"):
        return []
    flags: list[dict] = []
    ref_lit = m.get("ref_lit_px", 0)
    ours_lit = m.get("ours_lit_px", 0)

    # 1. Dead / dark lamp pixels (Forza lit, DSF dark).
    dead = m.get("dead_frac", 0.0)
    if ref_lit >= MIN_LIT_PX and dead >= LIMITS["dead_frac"]:
        causes = _dead_causes(meta)
        flags.append(
            _flag_entry(
                view,
                state,
                "dead_lamp",
                dead,
                dead * DEAD_LAMP_WEIGHT,
                causes,
                f"{dead:.0%} Forza lit pixels dead in DSF (ref={ref_lit}px, ours={ours_lit}px)",
            )
        )

    # 2. Unlit bleed (DSF lit where Forza is off — catches both large share and distinct unlit chambers like #563).
    bleed = m.get("bleed_frac", 0.0)
    bleed_px = m.get("bleed_px", 0)
    bleed_hit = (bleed >= LIMITS["bleed_frac"] and bleed_px >= LIMITS["bleed_px"]) or (
        bleed >= LIMITS["bleed_chamber_frac"] and bleed_px >= LIMITS["bleed_chamber_px"]
    )
    if ours_lit >= MIN_LIT_PX and bleed_hit:
        causes = [RC_UNLIT_BLEED]
        if meta["has_lights_glass"]:
            causes.append(RC_COVER_GEOM_ORDER)
        flags.append(
            _flag_entry(
                view,
                state,
                "unlit_bleed",
                bleed,
                max(bleed * 2.8, bleed_px / 120.0),
                causes,
                f"{bleed:.0%} ({bleed_px}px) DSF lit where Forza is off",
            )
        )

    # 3. Spatial geometry / pattern mismatch (diagonal triangles, zebra stripes, missing chambers).
    iou = m.get("iou", 1.0)
    sp = m.get("spatial_corr", 1.0)
    if (
        ref_lit >= MIN_LIT_PX
        and ours_lit >= MIN_LIT_PX
        and dead < LIMITS["dead_frac"]
        and (iou < LIMITS["iou"] or sp < LIMITS["spatial_corr"])
    ):
        causes = _spatial_causes(meta)
        sev = max((LIMITS["iou"] - iou) * 3.0, (LIMITS["spatial_corr"] - sp) * 2.5)
        flags.append(
            _flag_entry(
                view,
                state,
                "spatial_mismatch",
                min(iou, sp),
                sev,
                causes,
                f"IoU={iou:.3f} spatial_corr={sp:.3f} (ref={ref_lit}px, ours={ours_lit}px)",
            )
        )

    # 4. Brightness scale / 8-bit clipping (direct rear/indicator states; front Headlights=5 uses
    # DSF's 0x1D TYPE_SCALE=10 high-beam multiplier by design and is checked via drl_glare instead).
    br = m.get("brightness_ratio")
    if mode == "direct" and br is not None and ref_lit >= MIN_LIT_PX and ours_lit >= MIN_LIT_PX and dead < 0.8:
        if br < LIMITS["bright_lo"]:
            causes = [RC_COVER_BLOCKED] if meta["has_lights_glass"] else [RC_GLOW_CLIP_SCALE]
            flags.append(
                _flag_entry(
                    view,
                    state,
                    "too_dim",
                    br,
                    (LIMITS["bright_lo"] / max(br, 0.02)) * 0.5,
                    causes,
                    f"glow ratio={br:.2f}x (ours p95={m['ours_p95']} vs ref={m['ref_p95']})",
                )
            )
        elif br > LIMITS["bright_hi"] and not (view == "front" and state == "running"):
            causes = [RC_GLOW_CLIP_SCALE]
            if meta["has_lights_gls"]:
                causes.append(RC_LIGHTS_GLS)
            flags.append(
                _flag_entry(
                    view,
                    state,
                    "too_bright",
                    br,
                    min(br / LIMITS["bright_hi"], 4.0),
                    causes,
                    f"glow ratio={br:.2f}x (ours p95={m['ours_p95']} vs ref={m['ref_p95']})",
                )
            )

    # 5. Flat 8-bit clipped glow on HDR Forza lamps.
    so, sf = m.get("spread_ours"), m.get("spread_ref")
    if (
        mode == "direct"
        and so is not None
        and sf is not None
        and sf >= 0.25
        and m.get("ref_p95", 0.0) >= 2.5
        and so < LIMITS["flat_spread_ratio"] * sf
    ):
        flags.append(
            _flag_entry(
                view,
                state,
                "flat_clipped_glow",
                so / max(sf, 1e-6),
                (1.0 - so / sf) * 1.5,
                [RC_GLOW_CLIP_SCALE],
                f"spread {so:.2f} vs Forza {sf:.2f} (ref p95={m['ref_p95']})",
            )
        )

    # 6. Hue / chromaticity mismatch (wrong UPVH colour, white under yellow lens, red over reverse).
    hue_deg = m.get("hue_err_deg", 0.0)
    chroma_err = m.get("chroma_err", 0.0)
    if (
        ref_lit >= MIN_LIT_PX
        and ours_lit >= MIN_LIT_PX
        and (hue_deg >= LIMITS["hue_deg"] or chroma_err >= LIMITS["chroma_err"])
    ):
        causes = [RC_HUE_COLOUR]
        if meta["has_detail_glass"]:
            causes.append(RC_DETAIL_GLASS)
        sev = max(hue_deg / 30.0, chroma_err / 0.25)
        flags.append(
            _flag_entry(
                view,
                state,
                "hue_mismatch",
                max(hue_deg, chroma_err * 100.0),
                sev,
                causes,
                f"hue_err={hue_deg:.1f}deg chroma_err={chroma_err:.3f}",
            )
        )

    # 7. Free-roam DRL glare or front lights_glass blocking (front/running only).
    if view == "front" and state == "running":
        _append_front_drl_flags(flags, m, meta, ref_lit)

    return flags


def _append_front_drl_flags(flags: list[dict], m: dict, meta: dict, ref_lit: int) -> None:
    drl_p95 = m.get("drl_p95", 0.0)
    if drl_p95 > LIMITS["glare_drl"]:
        flags.append(
            _flag_entry(
                "front",
                "running",
                "drl_glare",
                drl_p95,
                (drl_p95 - LIMITS["glare_drl"]) * 0.5,
                [RC_GLOW_CLIP_SCALE],
                f"daytime running glare p95={drl_p95:.2f} > {LIMITS['glare_drl']}",
            )
        )
    has_1d = any(tp == 0x1D for tp, _ in meta.get("dsf_lamp_types", ()))
    if meta["has_lights_glass"] and has_1d and ref_lit >= MIN_LIT_PX and drl_p95 < 0.12:
        flags.append(
            _flag_entry(
                "front",
                "running",
                "front_cover_blocked",
                drl_p95,
                (0.12 - drl_p95) * 15.0 + 1.0,
                [RC_COVER_BLOCKED],
                f"front lights_glass blocks daytime 0x1D glow (drl_p95={drl_p95:.3f} < 0.12)",
            )
        )


def _dead_causes(meta: dict) -> list[str]:
    if meta["has_lights_glass"] and (not meta["dsf_has_cover_emit_map"] or meta["dsf_has_optics_cover"]):
        return [RC_COVER_BLOCKED]
    if meta["dsf_non_lamp_frac"] >= LIMITS["non_lamp_prog"]:
        return [RC_GEOM_PROG]
    if meta["has_detail_glass"]:
        return [RC_MISSING_SLOT, RC_DETAIL_GLASS]
    return [RC_MISSING_SLOT]


def _spatial_causes(meta: dict) -> list[str]:
    causes: list[str] = []
    if meta["has_lights_glass"]:
        causes.append(RC_COVER_GEOM_ORDER)
    if meta["has_detail_glass"]:
        causes.append(RC_DETAIL_GLASS)
    if meta["has_lights_gls"]:
        causes.append(RC_LIGHTS_GLS)
    if not causes:
        causes.append(RC_MISSING_SLOT)
    return causes


# --- Per-car audit execution --------------------------------------------------------------------


def audit_car(build: Path, media: str, spool_id: int, size: tuple[int, int] = DEFAULT_SIZE) -> dict:
    """Run the full multi-state DSF vs Forza lamp audit on one car."""
    t0 = time.time()
    try:
        inp = load_audit_input(build, media, spool_id)
        views_out: dict[str, dict] = {}
        meta_out: dict[str, dict] = {}
        flags: list[dict] = []
        for end, cam in (("rear", REAR_CAMERA), ("front", FRONT_CAMERA)):
            v_metrics, v_meta, v_flags = _audit_end(inp, end, cam, size)
            views_out[end] = v_metrics
            meta_out[end] = v_meta
            flags.extend(v_flags)
        rear_flags = [f for f in flags if f["view"] == "rear"]
        front_flags = [f for f in flags if f["view"] == "front"]
        rear_score = round(sum(f["severity"] for f in rear_flags), 3)
        front_score = round(sum(f["severity"] for f in front_flags), 3)
        worst_rear = max(rear_flags, key=lambda f: f["severity"])["state"] if rear_flags else None
        worst_front = max(front_flags, key=lambda f: f["severity"])["state"] if front_flags else None
        causes = sorted({c for f in flags for c in f["root_causes"]})
        return {
            "media": media,
            "spool_id": spool_id,
            "game": inp.game,
            "rear_score": rear_score,
            "front_score": front_score,
            "total_score": round(rear_score + front_score, 3),
            "rear_flagged": bool(rear_flags),
            "front_flagged": bool(front_flags),
            "worst_rear_state": worst_rear,
            "worst_front_state": worst_front,
            "root_causes": causes,
            "flags": sorted(flags, key=lambda f: -f["severity"]),
            "meta": meta_out,
            "views": views_out,
            "seconds": round(time.time() - t0, 2),
        }
    except (OSError, ValueError, KeyError, IndexError, RuntimeError) as e:
        return {
            "media": media,
            "spool_id": spool_id,
            "error": f"{type(e).__name__}: {e}",
            "rear_score": 0.0,
            "front_score": 0.0,
            "total_score": 0.0,
            "rear_flagged": False,
            "front_flagged": False,
            "root_causes": [],
            "flags": [],
            "seconds": round(time.time() - t0, 2),
        }


def _audit_end(inp: AuditInput, end: str, cam: cr.Camera, size: tuple[int, int]) -> tuple[dict, dict, list[dict]]:
    w, h = size
    box = _view_box(end, inp.box)
    ours_view = cr._View(inp.ours, cam, w, h, box=box)
    ref_view = cr._View(inp.ref, cam, w, h, box=box)
    ours_frame = cr.rasterize(inp.ours, ours_view)
    ref_frame = cr.rasterize(inp.ref, ref_view, layers=4)

    region_name = fr.FRONT_LAMPS if end == "front" else fr.REAR_LAMPS
    ref_mask = _ref_lamp_mask(ref_frame, inp.origins, region_name, inp.ref)
    pmap, _has_lb, dsf_mask = _dsf_maps(ours_frame, inp.ours)
    roi = ref_mask | dsf_mask

    meta = extract_end_meta(inp, end, ours_frame, pmap, ref_mask)
    ours_off = _shade_dsf(inp.ours, ours_frame, MASK_OFF)
    ref_off = _shade_forza(inp.ref, ref_frame, fr.FORZA_STATES["off"])

    metrics: dict[str, dict] = {"off": score_off_state(ours_off, ref_off, ref_mask, dsf_mask, pmap)}
    flags = _off_flags(end, metrics["off"], meta)

    if end == "rear":
        _score_rear_states(inp, ours_frame, ref_frame, ours_off, ref_off, roi, ref_mask, meta, metrics, flags)
    else:
        _score_front_states(inp, ours_frame, ref_frame, ours_off, ref_off, roi, meta, metrics, flags)
    return metrics, meta, flags


def _score_rear_states(
    inp: AuditInput,
    ours_frame: cr.Frame,
    ref_frame: cr.Frame,
    ours_off: np.ndarray,
    ref_off: np.ndarray,
    roi: np.ndarray,
    ref_mask: np.ndarray,
    meta: dict,
    metrics: dict[str, dict],
    flags: list[dict],
) -> None:
    ours_run = _shade_dsf(inp.ours, ours_frame, MASK_RUN)
    ours_brk = _shade_dsf(inp.ours, ours_frame, MASK_BRAKE)
    ours_rev = _shade_dsf(inp.ours, ours_frame, MASK_REV)
    ours_ind = _shade_dsf(inp.ours, ours_frame, MASK_IND)

    ref_run = _shade_forza(inp.ref, ref_frame, fr.FORZA_STATES["running"])
    ref_brk = _shade_forza(inp.ref, ref_frame, fr.FORZA_STATES["brake"])
    ref_rev = _shade_forza(inp.ref, ref_frame, fr.FORZA_STATES["reverse"])

    # Running: direct on FH1 cars with native running-tail glow; FM4 proxy against brake at 0.2x
    # (excluding DSF 0x02 brake-only CHMSL pixels, which are intentionally off in running state).
    ref_run_glow = np.maximum(ref_run - ref_off, 0.0).max(axis=-1)
    has_native_run = int((roi & (ref_run_glow > GLOW_ON_FLOOR)).sum()) >= MIN_LIT_PX
    if has_native_run:
        metrics["running"] = score_lit_state(ours_run, ours_off, ref_run, ref_off, roi, mode="direct")
    else:
        brake_only = _dsf_type_mask(ours_frame, inp.ours, {0x02})
        metrics["running"] = score_lit_state(
            ours_run,
            ours_off,
            ref_brk,
            ref_off,
            roi,
            mode="fm4_proxy",
            expected_scale=0.2,
            exclude_ref_mask=brake_only,
        )
    flags.extend(_lit_flags("rear", "running", metrics["running"], meta))

    # Brake: direct 1:1 on both FH1 and FM4!
    metrics["brake"] = score_lit_state(ours_brk, ours_off, ref_brk, ref_off, roi, mode="direct")
    metrics["brake"]["running_to_brake"] = _brake_contrast(
        ref_mask, ref_off, ref_run, ref_brk, ours_off, ours_run, ours_brk
    )
    _audit_cabin_lamp(inp, ref_frame, MASK_BRAKE, ours_brk - ours_run, ref_brk - ref_run, metrics["brake"], flags)
    flags.extend(_lit_flags("rear", "brake", metrics["brake"], meta))

    # Reverse: pure reverse delta isolates reverse lamps cleanly from running tails.
    ref_rev_base = ref_run if has_native_run else ref_off
    metrics["reverse"] = score_lit_state(ours_rev, ours_run, ref_rev, ref_rev_base, roi, mode="direct")
    _audit_cabin_lamp(inp, ref_frame, MASK_REV, ours_rev - ours_run, ref_rev - ref_rev_base, metrics["reverse"], flags)
    flags.extend(_lit_flags("rear", "reverse", metrics["reverse"], meta))

    # Indicator: FH1 pure indicator delta; FM4 has no indicator shader.
    if inp.game == "FM4":
        metrics["indicator"] = score_lit_state(ours_ind, ours_off, ref_off, ref_off, roi, mode="fm4_no_forza_state")
    else:
        ref_ind_base = _shade_forza(inp.ref, ref_frame, _FORZA_IND_BASE)
        ref_ind_on = _shade_forza(inp.ref, ref_frame, _FORZA_IND_ON)
        metrics["indicator"] = score_lit_state(ours_ind, ours_off, ref_ind_on, ref_ind_base, roi, mode="direct")
    flags.extend(_lit_flags("rear", "indicator", metrics["indicator"], meta))


def _score_front_states(
    inp: AuditInput,
    ours_frame: cr.Frame,
    ref_frame: cr.Frame,
    ours_off: np.ndarray,
    ref_off: np.ndarray,
    roi: np.ndarray,
    meta: dict,
    metrics: dict[str, dict],
    flags: list[dict],
) -> None:
    ours_head = _shade_dsf(inp.ours, ours_frame, MASK_HEAD)
    ours_drl = _shade_dsf(inp.ours, ours_frame, MASK_RUN)
    ours_ind = _shade_dsf(inp.ours, ours_frame, MASK_IND)

    ref_head = _shade_forza(inp.ref, ref_frame, fr.FORZA_STATES["head"])
    ref_head_glow = np.maximum(ref_head - ref_off, 0.0).max(axis=-1)
    has_native_head = int((roi & (ref_head_glow > GLOW_ON_FLOOR)).sum()) >= MIN_LIT_PX

    if has_native_head:
        m_run = score_lit_state(ours_head, ours_off, ref_head, ref_off, roi, mode="direct")
    else:
        ref_proxy = _shade_forza_head_proxy(inp.ref, ref_frame, inp.origins)
        m_run = score_lit_state(ours_head, ours_off, ref_proxy, ref_off, roi, mode="fm4_head_proxy")

    # Record DaytimeRunning=4 free-roam glare alongside Headlights=5.
    drl_g = np.maximum(ours_drl - ours_off, 0.0).max(axis=-1)
    m_run["drl_p95"] = round(float(np.percentile(drl_g[roi], 95)), 3) if roi.any() else 0.0
    m_run["drl_lit_px"] = int((roi & (drl_g > GLOW_ON_FLOOR)).sum())
    metrics["running"] = m_run
    flags.extend(_lit_flags("front", "running", m_run, meta))

    if inp.game == "FM4":
        metrics["indicator"] = score_lit_state(ours_ind, ours_off, ref_off, ref_off, roi, mode="fm4_no_forza_state")
    else:
        ref_ind_base = _shade_forza(inp.ref, ref_frame, _FORZA_IND_BASE)
        ref_ind_on = _shade_forza(inp.ref, ref_frame, _FORZA_IND_ON)
        metrics["indicator"] = score_lit_state(ours_ind, ours_off, ref_ind_on, ref_ind_base, roi, mode="direct")
    flags.extend(_lit_flags("front", "indicator", metrics["indicator"], meta))


# --- Parallel roster runner & taxonomy aggregation ----------------------------------------------


def _audit_worker(args: tuple) -> list[dict]:
    rc.idle_priority()
    build_str, out_str, cars, size, resume = args
    build, out = Path(build_str), Path(out_str)
    cars_dir = out / "cars"
    cars_dir.mkdir(parents=True, exist_ok=True)
    results = []
    for c in cars:
        media, sid = c["media"], int(c["spool_id"])
        dest = cars_dir / f"{media}.json"
        if resume and dest.is_file():
            try:
                prev = json.loads(dest.read_text(encoding="utf-8"))
                if "views" in prev and not prev.get("error"):
                    results.append(prev)
                    continue
            except (OSError, ValueError):
                pass
        res = audit_car(build, media, sid, size)
        dest.write_text(json.dumps(res, indent=1), encoding="utf-8")
        tag = f"R={res['rear_score']:.2f} F={res['front_score']:.2f}" if not res.get("error") else res["error"]
        print(f"{media:28s} {tag} ({res['seconds']}s)", flush=True)
        results.append(res)
    return results


def summarize_results(results: list[dict], build: Path, seconds: float, size: tuple[int, int]) -> tuple[dict, dict]:
    """Build `(summary, taxonomy)` dicts from per-car audit results."""
    ok = [r for r in results if not r.get("error")]
    errs = [r for r in results if r.get("error")]
    state_stats: dict[str, dict[str, int]] = {}
    for end, states in (
        ("rear", ("off", "running", "brake", "reverse", "indicator")),
        ("front", ("off", "running", "indicator")),
    ):
        for st in states:
            key = f"{end}/{st}"
            tested = 0
            flagged = 0
            for r in ok:
                m = r.get("views", {}).get(end, {}).get(st, {})
                if st == "off":
                    if not m.get("skipped"):
                        tested += 1
                elif m.get("mode") not in (None, "none", "fm4_no_forza_state"):
                    tested += 1
                if any(f["view"] == end and f["state"] == st for f in r.get("flags", [])):
                    flagged += 1
            state_stats[key] = {
                "tested": tested,
                "flagged": flagged,
                "pass_rate": round(1.0 - flagged / max(tested, 1), 4),
            }

    by_cause: dict[str, list[dict]] = {}
    for r in ok:
        seen_car: dict[str, dict] = {}
        for f in r.get("flags", []):
            for c in f["root_causes"]:
                cur = seen_car.get(c)
                if cur is None or f["severity"] > cur["severity"]:
                    seen_car[c] = {
                        "media": r["media"],
                        "spool_id": r["spool_id"],
                        "game": r["game"],
                        "view": f["view"],
                        "state": f["state"],
                        "what": f["what"],
                        "severity": f["severity"],
                        "detail": f["detail"],
                        "rear_score": r["rear_score"],
                        "front_score": r["front_score"],
                    }
        for c, entry in seen_car.items():
            by_cause.setdefault(c, []).append(entry)

    taxonomy = {}
    for c, rows in sorted(by_cause.items(), key=lambda kv: -len(kv[1])):
        rows_sorted = sorted(rows, key=lambda x: -x["severity"])
        taxonomy[c] = {
            "cars": len(rows_sorted),
            "rear_cars": sum(1 for x in rows_sorted if x["view"] == "rear"),
            "front_cars": sum(1 for x in rows_sorted if x["view"] == "front"),
            "worst": rows_sorted[:25],
        }

    ranking_rear = sorted(ok, key=lambda r: -r["rear_score"])
    ranking_front = sorted(ok, key=lambda r: -r["front_score"])
    ranking_total = sorted(ok, key=lambda r: -r["total_score"])

    def _slim(r: dict) -> dict:
        return {
            "media": r["media"],
            "spool_id": r["spool_id"],
            "game": r["game"],
            "rear_score": r["rear_score"],
            "front_score": r["front_score"],
            "total_score": r["total_score"],
            "worst_rear_state": r["worst_rear_state"],
            "worst_front_state": r["worst_front_state"],
            "root_causes": r["root_causes"],
            "flags": [f"{f['view']}/{f['state']}:{f['what']}({f['severity']})" for f in r["flags"][:5]],
        }

    summary = {
        "build": str(build),
        "size": list(size),
        "seconds": round(seconds, 1),
        "total_cars": len(results),
        "audited": len(ok),
        "errors": len(errs),
        "error_cars": [{"media": r["media"], "error": r["error"]} for r in errs],
        "rear_flagged": sum(1 for r in ok if r["rear_flagged"]),
        "front_flagged": sum(1 for r in ok if r["front_flagged"]),
        "any_flagged": sum(1 for r in ok if r["rear_flagged"] or r["front_flagged"]),
        "states": state_stats,
        "taxonomy_counts": {k: v["cars"] for k, v in taxonomy.items()},
        "top_rear": [_slim(r) for r in ranking_rear[:40]],
        "top_front": [_slim(r) for r in ranking_front[:40]],
        "ranking": [_slim(r) for r in ranking_total],
    }
    return summary, taxonomy


def run_audit(
    build: Path,
    out: Path,
    cars: list[dict],
    jobs: int = 1,
    size: tuple[int, int] = DEFAULT_SIZE,
    *,
    resume: bool = False,
) -> dict:
    """Run multi-state lamp audit across `cars` using `jobpool` at Idle priority."""
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    if cars:
        _accel.warn_if_unavailable()
    t0 = time.time()
    jobs = max(1, min(jobs, len(cars) or 1))
    if jobs == 1:
        results = _audit_worker((str(build), str(out), cars, size, resume))
    else:
        from dsfforza.build import jobpool

        os.environ.setdefault("OMP_NUM_THREADS", "1")
        chunks = [cars[i::jobs] for i in range(jobs)]
        with jobpool.executor(jobs, "lamp_audit", port_batch.COMPARE_RAM) as pool:
            parts = pool.map(_audit_worker, [(str(build), str(out), c, size, resume) for c in chunks])
            results = [r for part in parts for r in part]

    # Merge any pre-existing per-car results on resume.
    done = {r["media"]: r for r in results}
    for p in sorted((out / "cars").glob("*.json")):
        if p.stem not in done:
            try:
                done[p.stem] = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
    summary, taxonomy = summarize_results(list(done.values()), build, time.time() - t0, size)
    (out / "summary.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    (out / "taxonomy.json").write_text(json.dumps(taxonomy, indent=1), encoding="utf-8")
    return summary


# --- Compact contact-sheet JPG generator --------------------------------------------------------


def _render_pair_crop(
    build: Path,
    media: str,
    spool_id: int,
    end: str,
    state: str,
    size: tuple[int, int] = (480, 270),
) -> tuple[np.ndarray, np.ndarray]:
    """Render `(forza_srgb, dsf_srgb)` cropped tightly around the end's lamp ROI."""
    inp = load_audit_input(build, media, spool_id)
    cam = REAR_CAMERA if end == "rear" else FRONT_CAMERA
    w, h = size
    box = _view_box(end, inp.box)
    ours_f = cr.rasterize(inp.ours, cr._View(inp.ours, cam, w, h, box=box))
    ref_f = cr.rasterize(inp.ref, cr._View(inp.ref, cam, w, h, box=box), layers=4)
    region_name = fr.FRONT_LAMPS if end == "front" else fr.REAR_LAMPS
    ref_mask = _ref_lamp_mask(ref_frame := ref_f, inp.origins, region_name, inp.ref)
    _, _, dsf_mask = _dsf_maps(ours_f, inp.ours)
    roi = ref_mask | dsf_mask

    dsf_mask_bits = {
        "off": MASK_OFF,
        "running": MASK_HEAD if end == "front" else MASK_RUN,
        "brake": MASK_BRAKE,
        "reverse": MASK_REV,
        "indicator": MASK_IND,
    }[state]
    ours_lin = _shade_dsf(inp.ours, ours_f, dsf_mask_bits)
    if state == "off":
        ref_lin = _shade_forza(inp.ref, ref_frame, fr.FORZA_STATES["off"])
        lt = cr.DAY
    elif end == "front" and state == "running":
        ref_h = _shade_forza(inp.ref, ref_frame, fr.FORZA_STATES["head"])
        ref_off = _shade_forza(inp.ref, ref_frame, fr.FORZA_STATES["off"])
        has_native = int((roi & (np.maximum(ref_h - ref_off, 0.0).max(axis=-1) > GLOW_ON_FLOOR)).sum()) >= MIN_LIT_PX
        ref_lin = ref_h if has_native else _shade_forza_head_proxy(inp.ref, ref_frame, inp.origins)
        lt = cr.DAY_LIT
    elif end == "rear" and state == "running":
        ref_r = _shade_forza(inp.ref, ref_frame, fr.FORZA_STATES["running"])
        ref_off = _shade_forza(inp.ref, ref_frame, fr.FORZA_STATES["off"])
        has_native = int((roi & (np.maximum(ref_r - ref_off, 0.0).max(axis=-1) > GLOW_ON_FLOOR)).sum()) >= MIN_LIT_PX
        ref_lin = ref_r if has_native else _shade_forza(inp.ref, ref_frame, fr.FORZA_STATES["brake"])
        lt = cr.DAY_LIT
    elif state == "indicator":
        ref_lin = _shade_forza(inp.ref, ref_frame, _FORZA_IND_ON)
        lt = cr.DAY_LIT
    else:
        ref_lin = _shade_forza(inp.ref, ref_frame, fr.FORZA_STATES[state])
        lt = cr.DAY_LIT

    def _to_u8(lin: np.ndarray) -> np.ndarray:
        s = cr._linear_to_srgb(cr.display(lin, lt))
        return np.clip(s * 255.0 + 0.5, 0, 255).astype(np.uint8)

    r_u8, o_u8 = _to_u8(ref_lin), _to_u8(ours_lin)
    ys, xs = np.nonzero(roi)
    if len(xs):
        pad_x, pad_y = 24, 18
        x0, x1 = max(0, int(xs.min()) - pad_x), min(w, int(xs.max()) + pad_x)
        y0, y1 = max(0, int(ys.min()) - pad_y), min(h, int(ys.max()) + pad_y)
        r_u8, o_u8 = r_u8[y0:y1, x0:x1], o_u8[y0:y1, x0:x1]
    return r_u8, o_u8


def build_contact_sheet(
    build: Path,
    entries: list[dict],
    end: str,
    dest_jpg: Path,
    *,
    cols: int = 2,
    tile_w: int = 240,
    tile_h: int = 100,
    max_bytes: int = 480_000,
) -> Path:
    """Render a side-by-side (Forza | DSF) contact-sheet JPG under `max_bytes`."""
    from PIL import Image, ImageDraw

    if not entries:
        raise ValueError("no entries for contact sheet")
    cap_h = 18
    cell_w = tile_w * 2 + 4
    cell_h = tile_h + cap_h + 4
    rows = math.ceil(len(entries) / cols)
    sheet = Image.new("RGB", (cols * cell_w + 4, rows * cell_h + 4), (24, 24, 24))
    draw = ImageDraw.Draw(sheet)

    for idx, entry in enumerate(entries):
        state = entry.get(f"worst_{end}_state") or ("brake" if end == "rear" else "running")
        try:
            ref_u8, ours_u8 = _render_pair_crop(build, entry["media"], int(entry["spool_id"]), end, state)
        except (OSError, ValueError):
            continue
        r_im = Image.fromarray(ref_u8).resize((tile_w, tile_h), Image.BILINEAR)
        o_im = Image.fromarray(ours_u8).resize((tile_w, tile_h), Image.BILINEAR)
        cx = (idx % cols) * cell_w + 2
        cy = (idx // cols) * cell_h + 2
        sheet.paste(r_im, (cx, cy + cap_h))
        sheet.paste(o_im, (cx + tile_w + 2, cy + cap_h))
        sc = entry.get(f"{end}_score", 0.0)
        rc_lbl = entry["root_causes"][0] if entry.get("root_causes") else ""
        label = f"{entry['media']} ({entry['game']}) [{state}] s={sc:.1f} {rc_lbl[:24]}"
        draw.text((cx + 4, cy + 2), f"Forza | DSF  {label}", fill=(235, 235, 235))

    dest_jpg = Path(dest_jpg)
    dest_jpg.parent.mkdir(parents=True, exist_ok=True)
    for q in (84, 76, 68, 60):
        sheet.save(dest_jpg, "JPEG", quality=q, optimize=True)
        if dest_jpg.stat().st_size <= max_bytes:
            break
    return dest_jpg


# --- CLI ----------------------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="dsff lamp_audit",
        description=__doc__.split("\n\n")[0],
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("run", help="audit built cars against the exact Forza lamp oracle")
    p.add_argument("--build", type=Path, required=True, help="build folder (read-only)")
    p.add_argument("--out", type=Path, required=True, help="output folder for JSON reports and summary")
    p.add_argument("--cars", help="comma-separated media names or spool IDs (default: all)")
    p.add_argument("--jobs", type=int, default=1)
    p.add_argument("--size", default=f"{DEFAULT_SIZE[0]}x{DEFAULT_SIZE[1]}")
    p.add_argument("--resume", action="store_true", help="skip cars already audited in --out/cars/")

    s = sub.add_parser("sheet", help="generate compact side-by-side JPG contact sheets of worst outliers")
    s.add_argument("run_dir", type=Path, help="lamp_audit output directory containing summary.json")
    s.add_argument("--build", type=Path, required=True, help="build folder (read-only)")
    s.add_argument("--top-rear", type=int, default=20)
    s.add_argument("--top-front", type=int, default=12)
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.cmd == "run":
        rc.idle_priority()
        cars = rc.pick_cars(rc.roster(args.build), args.cars)
        size = rc.parse_size(args.size)
        summary = run_audit(args.build, args.out, cars, args.jobs, size, resume=args.resume)
        print(
            f"audited {summary['audited']}/{summary['total_cars']} cars in {summary['seconds']}s "
            f"(errors={summary['errors']}, rear_flagged={summary['rear_flagged']}, "
            f"front_flagged={summary['front_flagged']}, any={summary['any_flagged']})"
        )
        return 0
    if args.cmd == "sheet":
        rc.idle_priority()
        summary = json.loads((args.run_dir / "summary.json").read_text(encoding="utf-8"))
        rear_jpg = build_contact_sheet(
            args.build, summary["top_rear"][: args.top_rear], "rear", args.run_dir / "worst-rear.jpg"
        )
        front_jpg = build_contact_sheet(
            args.build, summary["top_front"][: args.top_front], "front", args.run_dir / "worst-front.jpg"
        )
        print(
            f"wrote {rear_jpg} ({rear_jpg.stat().st_size // 1024} KiB), {front_jpg} ({front_jpg.stat().st_size // 1024} KiB)"
        )
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
