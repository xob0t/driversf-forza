"""Kind-1 (DriverEye) painted body artwork over live vehicle paint (issue #1356).

Forza's exterior and cabin paint shaders (`body`, `body_2`, `body_3`, `cockpit_body`,
`headlight_paint`, `lights_body`; `research/forza-decal-re.md` §3.3 & §10) always sample
`baseSampler` (`nodamage_LOD0.xds` for LOD-0 cockpit sections, `nodamage.xds` for the
retained main-carbin shell and promoted swap sections, `lights_LOD0.xds` / `Lights.xds`
for `lights_body`) and blend `lerp(PaintColor * PaintScale, T.rgb, T.a)` under the live
clearcoat.

`decals.plan_cockpit` routes `STOCK_PAINT` surfaces only when `factory_livery=True`
(single-sheet race cars), leaving non-`factory_livery` cars with factory hood graphics,
stripes, contrasting mirrors/pillars/wings, or non-unit `PaintScale` on flat shared
`INTERIOR_PAINT` (`GLOBAL_Chassis_LOD1`).

`plan_cockpit_decals` extends `decals.plan_cockpit` with the exact same conservative
bilinear `alpha > 0` (and `PaintScale != 1.0`) selection used on the exterior by
`decals.plan`, packing only triangles that touch nonzero artwork alpha into kind 1's
1:1 block-aligned `FORZA_Decal_LOD1` DXT5 sheets while routing strictly alpha-zero
triangles to `INTERIOR_PAINT` via per-triangle material splitting.
"""

from __future__ import annotations

from itertools import chain

import numpy as np

from dsfforza.convert import decals
from dsfforza.convert import forza_materials as fm
from dsfforza.convert.cockpit.geometry import FORCE_FLAT
from dsfforza.formats import carbin


def split_tri_mask(mask: np.ndarray, ks, true_uid: bytes, false_uid: bytes) -> dict[bytes, object]:
    """Split triangle indices `ks` (or `0..len(mask)-1`) by boolean `mask`, preserving
    the first triangle's material order (matching `dsf_materials.Binding._split_tri_mask`)."""
    if ks is None:
        if not len(mask):
            return {}
        t_ks, f_ks, first_true = np.flatnonzero(mask), np.flatnonzero(~mask), bool(mask[0])
    else:
        k_arr = np.asarray(ks, dtype=np.int64)
        if not len(k_arr):
            return {}
        sel = mask[k_arr]
        t_ks, f_ks, first_true = k_arr[sel], k_arr[~sel], bool(sel[0])
    order = ((true_uid, t_ks), (false_uid, f_ks)) if first_true else ((false_uid, f_ks), (true_uid, t_ks))
    return {uid: arr for uid, arr in order if len(arr)}


def _alpha_pos_mask(
    atlases,
    cache: dict[str, tuple[np.ndarray, np.ndarray]],
    family: str,
    *,
    folder=None,
    base_textures=(),
    lod0: bool = True,
):
    cached = cache.get(family)
    if cached is not None:
        return cached
    paths = decals._cockpit_variant_paths(folder, family, base_textures, lod0=lod0) if folder is not None else None
    if paths is not None:
        by_path = {}
        variant_imgs = []
        for p in paths:
            rp = p.resolve()
            if rp not in by_path:
                by_path[rp] = decals._decoded_image(p)
            variant_imgs.append(by_path[rp])
        cached = decals._union_alpha_mask(variant_imgs, threshold=1)
        cache[family] = cached
        return cached
    try:
        w, h, raw = atlases.get(family)
    except FileNotFoundError:
        return None
    img = np.frombuffer(raw, np.uint8).reshape(h, w, 4)
    alpha_pos = img[:, :, 3] > 0
    summed_pos = np.pad(alpha_pos, ((1, 0), (1, 0))).cumsum(0, dtype=np.int32).cumsum(1, dtype=np.int32)
    cached = (summed_pos, alpha_pos)
    cache[family] = cached
    return cached


def _iter_cockpit_body_art(sections, *, classifier, outside):
    """Yield LOD-0 paint subsections that sample Forza's `baseSampler` (exterior
    `STOCK_PAINT` plus cabin `body`/`cockpit_body`, matching FH1 0x82da03d0 / FM4 0x828f9c30)."""
    seen: set[int] = set()
    for section in sections:
        if getattr(section, "flat", False):
            continue
        is_out = bool(outside(section))
        for sub in section.subsections:
            sid = id(sub)
            if sub.lod != 0 or sid in seen:
                continue
            seen.add(sid)
            tech = sub.material.lower()
            if tech not in decals.STOCK_PAINT or FORCE_FLAT.match(sub.material):
                continue
            if not is_out and tech not in {"body", "cockpit_body"}:
                continue
            role, family = decals._classify_cockpit_sub(classifier, sub.material, section.name)
            if role == fm.SKIP or family is None or not len(carbin.sub_tri_array(sub)):
                continue
            uv = decals.source_uv(section, sub)
            if np.isfinite(uv).all():
                yield section, sub, tech, family, is_out, uv


def _iter_shell_body_art(shell, lod: int, *, lod0: bool):
    """Yield retained main-carbin shell paint subsections at `lod`."""
    for section in shell:
        for sub in section.subsections:
            tech = sub.material.lower()
            if sub.lod != lod or tech not in decals.STOCK_PAINT or not len(carbin.sub_tri_array(sub)):
                continue
            _, base_fam = fm.classify(sub.material)
            if base_fam not in fm.COCKPIT_MAIN:
                continue
            uv = decals.source_uv(section, sub)
            if np.isfinite(uv).all():
                yield section, sub, tech, (fm.COCKPIT_MAIN[base_fam] if lod0 else base_fam), True, uv


def plan_cockpit_decals(
    folder,
    sections,
    *,
    atlases,
    classifier,
    outside,
    settings: dict,
    factory_livery: bool = False,
    lod0: bool = True,
    shell=(),
    shell_lod: int = 1,
    encode: bool = True,
    base_textures=(),
    shared_textures: dict[str, list[bytes]] | None = None,
) -> decals.CockpitDecalPlan:
    """Plan kind-1 alpha cutouts, stock race liveries, and live paint-blending body
    artwork on shared 1:1 DXT5 `FORZA_Decal_LOD1` (or `FORZA_DecalMulti_LOD1`) sheets."""
    plan = decals.plan_cockpit(
        folder,
        sections,
        atlases=atlases,
        classifier=classifier,
        outside=outside,
        settings=settings,
        factory_livery=factory_livery,
        lod0=lod0,
        shell=shell,
        shell_lod=shell_lod,
        encode=False,
        base_textures=base_textures,
        shared_textures=shared_textures,
    )
    alpha_pos_cache: dict[str, tuple[np.ndarray, np.ndarray]] = {}
    if not factory_livery and fm.decoded_atlas(folder) is None:
        cp_iter = _iter_cockpit_body_art(sections, classifier=classifier, outside=outside)
        sh_iter = _iter_shell_body_art(shell, shell_lod, lod0=lod0)
        for _section, sub, tech, family, is_out, uv in chain(cp_iter, sh_iter):
            sid = id(sub)
            if sid in plan.routes or sid in plan.empty_subs:
                continue
            eff_tech = "cockpit_body" if (not is_out and tech == "body" and "cockpit_body" in settings) else tech
            cached = _alpha_pos_mask(
                atlases, alpha_pos_cache, family, folder=folder, base_textures=base_textures, lod0=lod0
            )
            if cached is None:
                continue
            if settings.get(eff_tech, {}).get("PaintScale", 1.0) == 1.0:
                summed_pos, alpha_pos = cached
                keep = decals.paint_mask(uv, summed_pos, alpha_pos)
                if not keep.any():
                    continue
            else:
                keep = np.ones(len(uv), dtype=bool)
            material = decals.spec(eff_tech, settings, factory_livery=False)
            mat_name = decals._cockpit_mat_name(eff_tech, family, is_out=is_out)
            if mat_name not in plan.materials:
                plan.materials[mat_name] = (family, material)
            plan.routes[sid] = decals.Route(mat_name, uv, keep, lod=sub.lod)
            plan.sub_info[sid] = (mat_name, family)
            plan.triangles[mat_name] = plan.triangles.get(mat_name, 0) + int(keep.sum())

    if alpha_pos_cache:
        plan.alpha_pos_masks = alpha_pos_cache

    if encode and plan.routes:
        images: dict[str, tuple[np.ndarray, np.ndarray, np.ndarray]] = {}
        fam_uvs: dict[str, list[np.ndarray]] = {}
        for sid, route in plan.routes.items():
            _, family = plan.sub_info[sid]
            fam_uvs.setdefault(family, []).append(route.uv[route.selected])
        decals._encode_cockpit_plan(
            plan,
            folder,
            atlases,
            images,
            fam_uvs,
            lod0=lod0,
            base_textures=base_textures,
            shared_textures=shared_textures,
        )
    return plan
