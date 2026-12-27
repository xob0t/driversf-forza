"""723-car offline decal, badge, emblem, and paint-through audit & contact-sheet oracle.

Source and conversion checks for the native GPCH `FORZA_Decal` overhaul
(`research/forza-decal-re.md`):

1. `survey`: scans every cached Forza carbin (FH1 + FM4, LOD 1 body, wheels, and cockpit)
   at Idle priority via `jobpool`, optionally joined read-only against a built `out/build`
   directory (`work/<media>.json`, `work/<media>.log`, `work/<media>.chnk`). Measures:
   - every `ALPHA_TESTED` technique (cars, subsections, original Forza triangles vs
     `cutout.py` output triangles, explosion factor, `cutout.py` wall time, fallbacks,
     dropped/clipped triangles, and `badge` 0.5x / `emblem` 0.13x shader mismatches);
   - every `PAINT_TECHNIQUES` / paint-blending subsection on exterior and wheels (cars,
     subsections, triangles, mixed paint-through texels, lost live garage paint colour,
     and `trim_art.py` flat-bake / pixel-drop counts);
   - atlas resolution and crowding (`nodamage.xds` native 1024^2 vs repacked 512^2
     DSF `Chassis` atlas scale factor, #315);
   - `MODL` transparent submodel headroom (`T < 16` cap in `Driver.exe` `0x006C2663`)
     comparing transparent decals (`+K` slots) vs opaque `clip()` + `FORZA_DecalDepth`
     (`+0` slots).
2. `sheet`: renders the highest-ranked candidate cars with `forza_render` (corrected
   with decoded `badge` 0.5x `PaintScale` and `emblem` 0.13x + `CubeScale=0.8` shader
   equations) side-by-side against current DSF `car_render`, scores badge/decal ROI
   visual error, crops tightly to each car's worst badge/emblem/decal cluster, and writes
   a compact `< 500 KB` contact-sheet JPG.

    uv run dsff decal_audit survey --build <build_dir> --out out/decal-audit [--jobs 4]
    uv run dsff decal_audit sheet out/decal-audit --build <build_dir> [--top 16]
"""

from __future__ import annotations

import argparse
import contextlib
import json
import math
import re
import struct
import sys
import time
from collections import Counter
from pathlib import Path

import numpy as np

from dsfforza import REPO
from dsfforza.build import jobpool, port_batch
from dsfforza.convert import cutout, decals, forza2dsf, trim_art, trims
from dsfforza.convert import forza_materials as fm
from dsfforza.formats import carbin, chnk, vehicle_mesh
from dsfforza.game import car_render as cr
from dsfforza.harness import forza_render as fr
from dsfforza.harness import render_compare as rc

# Techniques that blend PaintColor behind baseSampler alpha in Forza's shaders_v16.fxobj
# (confirmed-static, research/forza-decal-re.md §3).
ALL_PAINT_BLEND_TECHS = frozenset(
    {
        "body",
        "body_2",
        "body_3",
        "body_traffic",
        "cockpit_body",
        "headlight_paint",
        "lights_body",
        "numberplate_body",
        "stripe_badge",
        "emblem",
        "badge2",
        "weatherstrip",
        "race_kit_red",
        "cage",
        "engine",
        "dullplastic",
    }
)

# Alpha-tested / cutout / soft-alpha decal techniques in Forza (confirmed-static:
# FH1 0x82d94080 / FM4 0x828eebc8 `IsAlphaTested` + fm.ALPHA_TESTED + defrost_lines).
AUDIT_ALPHA_TECHS = frozenset(fm.ALPHA_TESTED | {"defrost_lines"})

# Techniques that use PaintColor blending in Forza yet are NOT mapped to DSF's live
# GLOBAL_Chassis paint material in the current converter (losing live garage paint).
LIVE_PAINT_LOST_TECHS = frozenset(
    {
        "stripe_badge",
        "emblem",
        "badge2",
        "weatherstrip",
        "race_kit_red",
        "cage",
        "engine",
        "dullplastic",
    }
)

# Regex matching exterior/interior atlas scale lines in port_car logs.
_ATLAS_LOG_RE = re.compile(
    r"^(exterior|interior)?\s*atlas: atlas (\d+)x(\d+),.*?nodamage: (\d+) regions at ([0-9.]+)x",
    re.M,
)
_MODL_TRANSPARENT_BIT = 0x02  # MODL extra flag bit 1 (0x5 = opaque, 0x7 = 0x5|0x2 = transparent)
_MODL_TRANSPARENT_CAP = 16
_SHEET_MAX_BYTES = 490_000
_RENDER_SIZE = (640, 360)
_CELL_HALF = (280, 160)


def discover_cache_cars(cache_root: Path) -> list[tuple[str, str, Path]]:
    """Return sorted `(game, media, folder)` for every cached carbin folder under `cache_root`."""
    found: list[tuple[str, str, Path]] = []
    for game_dir_name in ("fh1", "fm4"):
        gdir = cache_root / game_dir_name
        if not gdir.is_dir():
            continue
        game = game_dir_name.upper()
        for entry in sorted(gdir.iterdir()):
            if entry.is_dir() and any(entry.glob("*.carbin")):
                found.append((game, entry.name, entry))
    return found


def _target_lod(sections: list[carbin.Section]) -> int:
    """LOD 1 (or the finest positive LOD present across `sections`)."""
    lods = sorted({sub.lod for sec in sections for sub in sec.subsections if sub.lod > 0})
    if not lods:
        return 0
    return 1 if 1 in lods else lods[0]


def _sample_sub_alpha(
    section: carbin.Section,
    sub: carbin.SubSection,
    atlas: tuple[int, int, bytearray] | None,
) -> dict[str, int]:
    """Count dropped, mixed-alpha, partial-alpha, and texel-alpha distribution for a subsection."""
    tris = sub.triangles()
    n_tris = len(tris)
    if n_tris == 0 or atlas is None:
        return {
            "tris": n_tris,
            "dropped_tris": 0,
            "mixed_tris": 0,
            "opaque_tris": 0,
            "trim_art_dropped_tris": 0,
            "px_total": 0,
            "px_opaque": 0,
            "px_paint": 0,
            "px_soft": 0,
        }
    width, height, rgba = atlas
    pool = section.vertices_for(sub)
    index = np.asarray(tris, dtype=np.int64).reshape(-1, 3)
    uv0 = carbin.pool_arrays(pool)[2]
    x_off, x_scale, y_off, y_scale = sub.uv_transform[:4]
    raw = uv0[index]
    pts = np.empty((len(index), 3, 2), dtype=np.float64)
    pts[:, :, 0] = (raw[:, :, 0] * x_scale + x_off) * width
    pts[:, :, 1] = (raw[:, :, 1] * y_scale + y_off) * height
    alpha_img = np.frombuffer(rgba, dtype=np.uint8)[3::4].reshape(height, width)
    rows, cols, offsets = trim_art.triangles_cells((height, width), pts)
    if len(rows) == 0:
        return {
            "tris": n_tris,
            "dropped_tris": 0,
            "mixed_tris": 0,
            "opaque_tris": 0,
            "trim_art_dropped_tris": 0,
            "px_total": 0,
            "px_opaque": 0,
            "px_paint": 0,
            "px_soft": 0,
        }
    all_a = alpha_img[rows, cols]
    counts = np.diff(offsets)
    nonempty = counts > 0
    starts = offsets[:-1][nonempty]
    ne_counts = counts[nonempty]
    op_flags = (all_a >= cutout.ALPHA_PASS).astype(np.int64)
    so_flags = ((all_a > 0) & (all_a < 255)).astype(np.int64)
    per_op = np.add.reduceat(op_flags, starts)
    per_pa = ne_counts - per_op
    min_keep = np.maximum(1.0, fm.ALPHA_KEEP_SHARE * ne_counts)
    is_dropped = per_op < min_keep
    is_mixed = (~is_dropped) & (per_pa > 0)
    is_opaque_only = (~is_dropped) & (per_pa == 0)
    is_trim_dropped = per_op < (trim_art.ART_MIN_OPAQUE * ne_counts)

    return {
        "tris": n_tris,
        "dropped_tris": int(is_dropped.sum()),
        "mixed_tris": int(is_mixed.sum()),
        "opaque_tris": int(is_opaque_only.sum()),
        "trim_art_dropped_tris": int(is_trim_dropped.sum()),
        "px_total": int(len(all_a)),
        "px_opaque": int(op_flags.sum()),
        "px_paint": int(len(all_a) - int(op_flags.sum())),
        "px_soft": int(so_flags.sum()),
    }


def _atlas_for_sub(
    atlases: fm.AtlasCache,
    family: str | None,
) -> tuple[int, int, bytearray] | None:
    if family is None:
        return None
    try:
        return atlases.get(family)
    except (OSError, ValueError, KeyError):
        return None


def _is_alpha_tech(name: str) -> bool:
    low = name.lower()
    if low == "badge_chrome":
        return False
    if name in AUDIT_ALPHA_TECHS or low in AUDIT_ALPHA_TECHS:
        return True
    return any(tok in low for tok in ("badge", "emblem", "stitching")) or (
        "grille" in low and low not in ("grille1", "grille2")
    )


def _scan_section_group(
    sections: list[carbin.Section],
    atlases: fm.AtlasCache,
    settings: dict,
    *,
    scope: str,
    target_lod: int | None,
    alpha_stats: dict[str, dict],
    paint_stats: dict[str, dict],
    factory_livery: bool = False,
) -> None:
    """Collect per-technique alpha-tested and paint-blending metrics over one section group."""
    for sec in sections:
        is_wheel = scope == "wheel"
        for sub in sec.subsections:
            if target_lod is not None and sub.lod != target_lod:
                continue
            tech = sub.material
            n_tris = len(sub.triangles())
            if n_tris == 0:
                continue
            _role, family = (
                fm.classify_wheel(tech)
                if is_wheel
                else fm.classify_cockpit(tech, sec.name)
                if scope == "cockpit"
                else fm.classify(tech)
            )
            if factory_livery and tech == "liveryBadge" and (scope == "body" or fm.is_cockpit_exterior(sec.name)):
                family = fm.NODAMAGE
            atlas = _atlas_for_sub(atlases, family)
            low = tech.lower()
            is_alpha = _is_alpha_tech(tech)
            is_paint = low in ALL_PAINT_BLEND_TECHS and not (factory_livery and low in decals.STOCK_RGB)
            if not is_alpha and not is_paint:
                continue
            sample = _sample_sub_alpha(sec, sub, atlas)
            if is_alpha:
                row = alpha_stats.setdefault(
                    tech,
                    {
                        "scope": scope,
                        "subs": 0,
                        "orig_tris": 0,
                        "dropped_tris": 0,
                        "mixed_tris": 0,
                        "opaque_tris": 0,
                        "px_total": 0,
                        "px_opaque": 0,
                        "px_soft": 0,
                        "badge_scale_bug_tris": 0,
                        "emblem_metallic_bug_tris": 0,
                    },
                )
                row["subs"] += 1
                row["orig_tris"] += sample["tris"]
                row["dropped_tris"] += sample["dropped_tris"]
                row["mixed_tris"] += sample["mixed_tris"]
                row["opaque_tris"] += sample["opaque_tris"]
                row["px_total"] += sample["px_total"]
                row["px_opaque"] += sample["px_opaque"]
                row["px_soft"] += sample["px_soft"]
                if scope == "cockpit" and low in {"badge", "cockpit_badge"}:
                    # Forza Normal.xml sets badge PaintScale=0.5; fm.TEXEL_PAINT_SCALE omits badge.
                    ps = float(settings.get(low, {}).get("PaintScale", 0.5))
                    if abs(ps - 1.0) > 1e-3:
                        row["badge_scale_bug_tris"] += sample["tris"]
                elif scope == "cockpit" and low == "emblem":
                    row["emblem_metallic_bug_tris"] += sample["tris"]

            if is_paint and scope != "cockpit":
                prow = paint_stats.setdefault(
                    tech,
                    {
                        "subs": 0,
                        "orig_tris": 0,
                        "mixed_tris": 0,
                        "opaque_tris": 0,
                        "paint_only_tris": 0,
                        "trim_art_dropped_tris": 0,
                        "px_total": 0,
                        "px_opaque": 0,
                        "px_paint": 0,
                        "px_soft": 0,
                        "lost_live_paint_tris": 0,
                    },
                )
                prow["subs"] += 1
                prow["orig_tris"] += sample["tris"]
                prow["mixed_tris"] += sample["mixed_tris"]
                prow["opaque_tris"] += sample["opaque_tris"]
                prow["paint_only_tris"] += sample["dropped_tris"]
                prow["trim_art_dropped_tris"] += sample["trim_art_dropped_tris"]
                prow["px_total"] += sample["px_total"]
                prow["px_opaque"] += sample["px_opaque"]
                prow["px_paint"] += sample["px_paint"]
                prow["px_soft"] += sample["px_soft"]
                if low in LIVE_PAINT_LOST_TECHS - decals.EXTERIOR and sample["px_paint"] > 0:
                    prow["lost_live_paint_tris"] += sample["mixed_tris"] + sample["dropped_tris"]


def _legacy_classify(tech):
    # Before Stage 2 both shaders read nodamage in the converter.
    return (fm.TEXTURED, fm.NODAMAGE) if tech in {"badge_chrome", "badge2"} else fm.classify(tech)


def _measure_cutout_lod1(sections: list[carbin.Section], atlases: fm.AtlasCache, target_lod: int, *, native=()) -> dict:
    """Time `cutout.cut_alpha_tested` on LOD 1 sections and return per-technique cut metrics."""
    t0 = time.perf_counter()
    if native:
        _, report = cutout.cut_alpha_tested(sections, atlases, lods={target_lod}, native=native)
    else:
        _, report = cutout.cut_alpha_tested(
            sections, atlases, lods={target_lod}, classifier=_legacy_classify, tested=fm.ALPHA_TESTED | {"badge_chrome"}
        )
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    by_tech: dict[str, dict] = {}
    for key, stats in report.items():
        tech = key.split("/", 1)[-1]
        agg = by_tech.setdefault(tech, {"cut": 0, "made": 0, "fallback": 0, "area": 0.0})
        agg["cut"] += int(stats.get("cut", 0))
        agg["made"] += int(stats.get("made", 0))
        agg["fallback"] += int(stats.get("fallback", 0))
        agg["area"] += float(stats.get("area", 0.0))
    return {"elapsed_ms": round(elapsed_ms, 2), "by_tech": by_tech}


def parse_modl_transparent_counts(chunk_path: Path) -> dict:
    """Read actual built `MODL` transparent submodel counts (`extra & 0x10`) from a `.chnk`."""
    out = {"ext_max_t": 0, "full_max_t": 0, "ext_lods": [], "full_lods": []}
    if not chunk_path.is_file():
        return out
    with chunk_path.open("rb") as stream:
        root = chnk.read_chunk(stream, 0)
        vehcs = [e for e in root.entries if e.tag == "VEHC"]
        for idx, vehc in enumerate(vehcs):
            if idx not in (0, 2):
                continue
            mdxn = chnk.child(vehc, "MDXN")
            nonr = chnk.child(vehc, "NONR")
            if mdxn is None or nonr is None:
                continue
            drsp = chnk.child(mdxn, "DRSP")
            modl = chnk.child(nonr, "MODL")
            if drsp is None or modl is None:
                continue
            subs: list[vehicle_mesh.SubModel] = []
            for entry in drsp.children:
                if entry.tag == "SBMC":
                    d = chnk.leaf_bytes(stream, chnk.child(entry, "SBBH"))
                    (base_v,) = struct.unpack_from("<I", d, 0x20)
                    first, count = struct.unpack_from("<II", d, 0x38)
                    subs.append(vehicle_mesh.SubModel(d[0:8], d[8:16], d[16:24], base_v, d[0x30:0x38], first, count))
            parts = vehicle_mesh.parse_modl(chnk.leaf_bytes(stream, modl), subs)
            lod_t = [
                {
                    "mask": lod.mask,
                    "total": len(lod.submodels),
                    "t": sum(1 for e in lod.extra if e & _MODL_TRANSPARENT_BIT),
                }
                for part in parts
                for lod in part.lods
            ]
            max_t = max((row["t"] for row in lod_t), default=0)
            if idx == 2:
                out["ext_max_t"] = max_t
                out["ext_lods"] = lod_t
            else:
                out["full_max_t"] = max_t
                out["full_lods"] = lod_t
    return out


def _read_build_metadata(build_dir: Path | None, media: str) -> dict:
    """Read-only extraction of built `cutout`, `trim_art`, atlas scale, and `MODL` `T` counts."""
    if build_dir is None:
        return {}
    work = build_dir / "work"
    rep_path = work / f"{media}.json"
    log_path = work / f"{media}.log"
    chnk_path = work / f"{media}.chnk"
    meta: dict = {}
    if rep_path.is_file():
        try:
            raw = json.loads(rep_path.read_text(encoding="utf-8"))
            entry = raw.get("entry", {})
            meta["spool_id"] = raw.get("spool_id")
            meta["build_seconds"] = raw.get("seconds")
            meta["build_game"] = raw.get("game")
            meta["built_cutout"] = entry.get("cutout", {})
            meta["built_decals"] = entry.get("decals", {})
            meta["built_trim_art"] = entry.get("trim_art", {})
            meta["built_lods"] = entry.get("lods", {})
        except (OSError, ValueError):
            pass
    if log_path.is_file():
        try:
            txt = log_path.read_text(encoding="utf-8", errors="replace")
            for kind, w, h, regs, scale in _ATLAS_LOG_RE.findall(txt):
                tag = "interior_atlas" if kind == "interior" else "exterior_atlas"
                meta[tag] = {"w": int(w), "h": int(h), "nodamage_regions": int(regs), "nodamage_scale": float(scale)}
        except OSError:
            pass
    if chnk_path.is_file():
        with contextlib.suppress(OSError, ValueError, struct.error):
            meta["modl"] = parse_modl_transparent_counts(chnk_path)
    return meta


def _load_cockpit_sections(folder: Path, media: str) -> list[carbin.Section]:
    for cand in (folder / f"{media}_cockpit.carbin", folder / "cockpit.carbin"):
        if cand.is_file():
            try:
                return carbin.parse(cand.read_bytes())
            except (OSError, ValueError, carbin.CarbinError):
                return []
    return []


def _trim_audit(car, target_lod, atlases, direct):
    """Stock body only. Keep legacy chart and new route counts separate from cockpit badges."""
    stock = Counter()
    all_lods = Counter()
    for section in car.body:
        for sub in section.subsections:
            t = sub.material.lower()
            if t in trims.TECHNIQUES | {"carbon_fiber_aniso"}:
                count = len(carbin.sub_tri_array(sub))
                all_lods[t] += count
                if sub.lod == target_lod:
                    stock[t] += count
    _, old = trim_art.split_trim_art(car.body, atlases, lods={target_lod}, native=decals.TRIMS | decals.CUTOUT)
    charts = Counter()
    for key, row in old.items():
        charts[key.rsplit("/", 1)[-1].lower()] += row["triangles"]
    params = trims.settings(car.folder)
    return {
        "stock": +stock,
        "all_lods": +all_lods,
        "legacy_atlas": charts,
        "legacy_shared": stock - charts,
        "native": {t: direct[t] for t in stock if t in direct},
        "scale": {
            t: trims.surface(t, params[t]).scale for t in (trims.CARBON | trims.GRILLES) & params.keys() & stock.keys()
        },
    }


def audit_car_static(game: str, media: str, folder: Path, build_dir: Path | None = None) -> dict:
    """Audit one cached Forza car's badges, emblems, paint-through decals, atlas, and MODL headroom."""
    t0 = time.perf_counter()
    try:
        car = forza2dsf.load_car(folder, media)
        atlases = fm.AtlasCache(folder, lod0=False)
        atlases_lod0 = fm.AtlasCache(folder, lod0=True)
        settings = fm.shader_settings(folder)
        target_lod = _target_lod(car.body)
        wheel_secs = list(car.wheel) if car.wheel else []
        wheel_lod = _target_lod(wheel_secs) if wheel_secs else None
        cockpit_secs = _load_cockpit_sections(folder, media)

        alpha_stats: dict[str, dict] = {}
        paint_stats: dict[str, dict] = {}
        _scan_section_group(
            car.body,
            atlases,
            settings,
            scope="body",
            factory_livery=car.factory_livery,
            target_lod=target_lod,
            alpha_stats=alpha_stats,
            paint_stats=paint_stats,
        )
        if wheel_secs:
            _scan_section_group(
                wheel_secs,
                atlases,
                settings,
                scope="wheel",
                target_lod=wheel_lod,
                alpha_stats=alpha_stats,
                paint_stats=paint_stats,
            )
        if cockpit_secs:
            _scan_section_group(
                cockpit_secs,
                atlases_lod0,
                settings,
                scope="cockpit",
                factory_livery=car.factory_livery,
                target_lod=0,
                alpha_stats=alpha_stats,
                paint_stats=paint_stats,
            )

        legacy = _measure_cutout_lod1(car.body, atlases, target_lod)
        cutout_lod1 = _measure_cutout_lod1(
            car.body, atlases, target_lod, native=decals.CUTOUT | (trims.CLIPPED & trims.settings(folder).keys())
        )
        native = decals.plan(
            folder, car.body, {target_lod}, (wheel_secs, {wheel_lod}), factory_livery=car.factory_livery, encode=False
        ).report()
        native["legacy_cutout"] = legacy["by_tech"]
        # Native atlas sizes & LOD 1 nodamage UV footprint crowding against a 512x512 DSF Chassis atlas.
        native_atlases: dict[str, list[int]] = {}
        for cache_obj, fam, key in (
            (atlases, fm.NODAMAGE, "nodamage"),
            (atlases_lod0, fm.NODAMAGE, "nodamage_lod0"),
            (atlases, fm.WHEEL, "wheel"),
            (atlases, fm.BADGE2, "badge2"),
            (atlases_lod0, fm.INTERIOR, "interior_lod0"),
        ):
            at = _atlas_for_sub(cache_obj, fam)
            if at is not None:
                native_atlases[key] = [at[0], at[1]]

        nodamage_uv_px = 0
        badge_uv_px = 0
        nd_size = native_atlases.get("nodamage")
        if nd_size is not None:
            nw, nh = nd_size
            for sec in car.body:
                for sub in sec.subsections:
                    if sub.lod != target_lod:
                        continue
                    role, fam = fm.classify(sub.material, factory_livery=car.factory_livery)
                    if fam != fm.NODAMAGE or role not in (fm.TEXTURED, fm.TRIM):
                        continue
                    tris = sub.triangles()
                    if not tris:
                        continue
                    pool = sec.vertices_for(sub)
                    uv0 = carbin.pool_arrays(pool)[2][np.unique(tris)]
                    xo, xs, yo, ys = sub.uv_transform[:4]
                    with np.errstate(invalid="ignore"):
                        us = uv0[:, 0] * xs + xo
                        vs = uv0[:, 1] * ys + yo
                    finite = np.isfinite(us) & np.isfinite(vs)
                    if not finite.any():
                        continue
                    bw = min(nw, max(1.0, float(us[finite].max() - us[finite].min()) * nw))
                    bh = min(nh, max(1.0, float(vs[finite].max() - vs[finite].min()) * nh))
                    area = int(round(bw * bh))
                    if role == fm.TEXTURED:
                        nodamage_uv_px += area
                        if _is_alpha_tech(sub.material):
                            badge_uv_px += area
        est_512_scale = round(min(1.0, math.sqrt((512 * 512) / max(nodamage_uv_px, 1))), 4) if nodamage_uv_px else 1.0

        # Count unique exterior alpha-tested material slots if decals were transparent submodels.
        ext_alpha_techs = sorted(
            {
                sub.material
                for sec in car.body
                for sub in sec.subsections
                if sub.lod == target_lod
                and _is_alpha_tech(sub.material)
                and (sub.material != "liveryBadge" or car.factory_livery)
                and len(sub.triangles()) > 0
            }
        )
        ext_alpha_part_techs = sum(
            len(
                {
                    sub.material
                    for sub in sec.subsections
                    if sub.lod == target_lod
                    and _is_alpha_tech(sub.material)
                    and (sub.material != "liveryBadge" or car.factory_livery)
                    and len(sub.triangles()) > 0
                }
            )
            for sec in car.body
        )

        build_meta = _read_build_metadata(build_dir, media)
        return {
            "game": game,
            "media": media,
            "folder": str(folder),
            "alpha": alpha_stats,
            "paint": paint_stats,
            "cutout_lod1": cutout_lod1,
            "native_lod1": native,
            "exterior_trim": _trim_audit(car, target_lod, atlases, native["triangles"]),
            "native_atlases": native_atlases,
            "nodamage_uv_px": nodamage_uv_px,
            "badge_uv_px": badge_uv_px,
            "est_512_scale": est_512_scale,
            "ext_alpha_techs": ext_alpha_techs,
            "ext_alpha_part_techs": ext_alpha_part_techs,
            "build": build_meta,
            "seconds": round(time.perf_counter() - t0, 2),
        }
    except (OSError, ValueError, KeyError, IndexError, RuntimeError) as exc:
        return {
            "game": game,
            "media": media,
            "folder": str(folder),
            "error": f"{type(exc).__name__}: {exc}",
            "seconds": round(time.perf_counter() - t0, 2),
        }


def score_car(rec: dict) -> dict:
    """Compute deterministic severity score & primary defect tags for ranking worst decal cars."""
    if "error" in rec:
        return {"score": 0.0, "tags": ["error"], "cut_made": 0, "cut_in": 0, "lost_paint_tris": 0, "atlas_blur": 1.0}
    cut_by_tech = rec.get("cutout_lod1", {}).get("by_tech", {})
    cut_in = sum(v["cut"] for v in cut_by_tech.values())
    cut_made = sum(v["made"] for v in cut_by_tech.values())
    fallbacks = sum(v["fallback"] for v in cut_by_tech.values())
    built_cut = rec.get("build", {}).get("built_cutout", {})
    built_made = sum(int(v.get("made", 0)) for v in built_cut.values())
    built_in = sum(int(v.get("cut", 0)) for v in built_cut.values())

    alpha = rec.get("alpha", {})
    badge_scale_tris = sum(v.get("badge_scale_bug_tris", 0) for v in alpha.values())
    emblem_tris = sum(v.get("emblem_metallic_bug_tris", 0) for v in alpha.values())
    dropped_tris = sum(v.get("dropped_tris", 0) for v in alpha.values())
    soft_px = sum(v.get("px_soft", 0) for v in alpha.values())

    paint = rec.get("paint", {})
    lost_paint_tris = sum(v.get("lost_live_paint_tris", 0) for v in paint.values())
    non_body_mixed = sum(v.get("mixed_tris", 0) for k, v in paint.items() if k.lower() != "body")

    ext_atlas = rec.get("build", {}).get("exterior_atlas", {})
    int_atlas = rec.get("build", {}).get("interior_atlas", {})
    atlas_scale = float(ext_atlas["nodamage_scale"]) if ext_atlas else float(rec.get("est_512_scale", 1.0))
    int_scale = float(int_atlas["nodamage_scale"]) if int_atlas else 1.0
    atlas_blur = round(1.0 / max(min(atlas_scale, int_scale), 0.05), 2)

    score = (
        (cut_made / 500.0)
        + (built_made / 1500.0)
        + (fallbacks * 1.5)
        + (badge_scale_tris / 80.0)
        + (emblem_tris / 60.0)
        + (lost_paint_tris / 120.0)
        + (non_body_mixed / 150.0)
        + (max(0.0, atlas_blur - 2.0) * 1.5 if cut_in > 0 else 0.0)
    )
    tags: list[str] = []
    if cut_made >= 1500 or built_made >= 4000:
        tags.append("cutout_explosion")
    if fallbacks > 0:
        tags.append("cutout_fallback")
    if badge_scale_tris > 0:
        tags.append("badge_paintscale_0.5")
    if emblem_tris > 0:
        tags.append("emblem_metallic")
    if lost_paint_tris > 0:
        tags.append("lost_live_paint")
    if atlas_blur >= 3.0 and (cut_in > 0 or badge_scale_tris > 0):
        tags.append("atlas_blur")
    if dropped_tris >= 20:
        tags.append("alpha_dropped")
    if soft_px >= 2000:
        tags.append("soft_alpha_edges")
    return {
        "score": round(score, 2),
        "tags": tags,
        "cut_in": cut_in,
        "cut_made": cut_made,
        "built_in": built_in,
        "built_made": built_made,
        "fallbacks": fallbacks,
        "badge_scale_tris": badge_scale_tris,
        "emblem_tris": emblem_tris,
        "lost_paint_tris": lost_paint_tris,
        "atlas_scale": round(atlas_scale, 4),
        "atlas_blur": atlas_blur,
    }


def _aggregate_alpha(ok_recs: list[dict]) -> dict[str, dict]:
    table: dict[str, dict] = {}
    for rec in ok_recs:
        cut_by_tech = rec.get("cutout_lod1", {}).get("by_tech", {})
        built_cut = rec.get("build", {}).get("built_cutout", {})
        built_by_tech: dict[str, dict] = {}
        for key, st in built_cut.items():
            t = key.split("/", 1)[-1]
            b = built_by_tech.setdefault(t, {"cut": 0, "made": 0, "fallback": 0, "area": 0.0})
            b["cut"] += int(st.get("cut", 0))
            b["made"] += int(st.get("made", 0))
            b["fallback"] += int(st.get("fallback", 0))
            b["area"] += float(st.get("area", 0.0))

        for tech, st in rec.get("alpha", {}).items():
            row = table.setdefault(
                tech,
                {
                    "cars": 0,
                    "subs": 0,
                    "orig_tris": 0,
                    "dropped_tris": 0,
                    "mixed_tris": 0,
                    "opaque_tris": 0,
                    "lod1_cut_in": 0,
                    "lod1_cut_out": 0,
                    "lod1_fallbacks": 0,
                    "built_cut_in": 0,
                    "built_cut_out": 0,
                    "built_fallbacks": 0,
                    "px_total": 0,
                    "px_opaque": 0,
                    "px_soft": 0,
                    "badge_scale_bug_tris": 0,
                    "emblem_metallic_bug_tris": 0,
                },
            )
            row["cars"] += 1
            for k in (
                "subs",
                "orig_tris",
                "dropped_tris",
                "mixed_tris",
                "opaque_tris",
                "px_total",
                "px_opaque",
                "px_soft",
                "badge_scale_bug_tris",
                "emblem_metallic_bug_tris",
            ):
                row[k] += int(st.get(k, 0))
            if tech in cut_by_tech:
                row["lod1_cut_in"] += int(cut_by_tech[tech]["cut"])
                row["lod1_cut_out"] += int(cut_by_tech[tech]["made"])
                row["lod1_fallbacks"] += int(cut_by_tech[tech]["fallback"])
            if tech in built_by_tech:
                row["built_cut_in"] += built_by_tech[tech]["cut"]
                row["built_cut_out"] += built_by_tech[tech]["made"]
                row["built_fallbacks"] += built_by_tech[tech]["fallback"]

    for row in table.values():
        row["lod1_explosion"] = round(row["lod1_cut_out"] / row["lod1_cut_in"], 2) if row["lod1_cut_in"] else 0.0
        row["built_explosion"] = round(row["built_cut_out"] / row["built_cut_in"], 2) if row["built_cut_in"] else 0.0
    return dict(sorted(table.items(), key=lambda kv: -kv[1]["cars"]))


def _aggregate_paint(ok_recs: list[dict]) -> dict[str, dict]:
    table: dict[str, dict] = {}
    for rec in ok_recs:
        for tech, st in rec.get("paint", {}).items():
            row = table.setdefault(
                tech,
                {
                    "cars": 0,
                    "subs": 0,
                    "orig_tris": 0,
                    "mixed_cars": 0,
                    "mixed_tris": 0,
                    "opaque_tris": 0,
                    "paint_only_tris": 0,
                    "trim_art_dropped_tris": 0,
                    "lost_live_paint_cars": 0,
                    "lost_live_paint_tris": 0,
                    "px_total": 0,
                    "px_opaque": 0,
                    "px_paint": 0,
                    "px_soft": 0,
                },
            )
            row["cars"] += 1
            if st.get("mixed_tris", 0) > 0:
                row["mixed_cars"] += 1
            if st.get("lost_live_paint_tris", 0) > 0:
                row["lost_live_paint_cars"] += 1
            for k in (
                "subs",
                "orig_tris",
                "mixed_tris",
                "opaque_tris",
                "paint_only_tris",
                "trim_art_dropped_tris",
                "lost_live_paint_tris",
                "px_total",
                "px_opaque",
                "px_paint",
                "px_soft",
            ):
                row[k] += int(st.get(k, 0))
    return dict(sorted(table.items(), key=lambda kv: -kv[1]["cars"]))


def _aggregate_atlas_and_modl(unique_recs: list[dict]) -> tuple[dict, dict]:
    native_sizes = Counter(
        f"{rec['native_atlases']['nodamage'][0]}x{rec['native_atlases']['nodamage'][1]}"
        for rec in unique_recs
        if "nodamage" in rec.get("native_atlases", {})
    )
    lod0_sizes = Counter(
        f"{rec['native_atlases']['nodamage_lod0'][0]}x{rec['native_atlases']['nodamage_lod0'][1]}"
        for rec in unique_recs
        if "nodamage_lod0" in rec.get("native_atlases", {})
    )
    ext_scales = [
        float(rec["build"]["exterior_atlas"]["nodamage_scale"])
        for rec in unique_recs
        if "exterior_atlas" in rec.get("build", {})
    ]
    int_scales = [
        float(rec["build"]["interior_atlas"]["nodamage_scale"])
        for rec in unique_recs
        if "interior_atlas" in rec.get("build", {})
    ]
    est_scales = [float(rec["est_512_scale"]) for rec in unique_recs if rec.get("nodamage_uv_px", 0) > 0]
    atlas_summary = {
        "native_nodamage_sizes": dict(native_sizes),
        "native_nodamage_lod0_sizes": dict(lod0_sizes),
        "est_512_cars": len(est_scales),
        "est_512_scale_min": round(min(est_scales), 4) if est_scales else None,
        "est_512_scale_p10": round(float(np.percentile(est_scales, 10)), 4) if est_scales else None,
        "est_512_scale_median": round(float(np.median(est_scales)), 4) if est_scales else None,
        "exterior_atlas_cars": len(ext_scales),
        "exterior_scale_min": round(min(ext_scales), 4) if ext_scales else None,
        "exterior_scale_p10": round(float(np.percentile(ext_scales, 10)), 4) if ext_scales else None,
        "exterior_scale_median": round(float(np.median(ext_scales)), 4) if ext_scales else None,
        "exterior_scale_max": round(max(ext_scales), 4) if ext_scales else None,
        "interior_atlas_cars": len(int_scales),
        "interior_scale_min": round(min(int_scales), 4) if int_scales else None,
        "interior_scale_p10": round(float(np.percentile(int_scales, 10)), 4) if int_scales else None,
        "interior_scale_median": round(float(np.median(int_scales)), 4) if int_scales else None,
    }

    ext_t_hist: Counter[int] = Counter()
    full_t_hist: Counter[int] = Counter()
    overflow_tech_trans = 0
    overflow_part_trans = 0
    overflow_opaque_clip = 0
    max_t_ext_trans_tech = 0
    max_t_ext_trans_part = 0
    built_modl_cars = 0

    for rec in unique_recs:
        modl = rec.get("build", {}).get("modl")
        if not modl:
            continue
        built_modl_cars += 1
        et = int(modl.get("ext_max_t", 0))
        ft = int(modl.get("full_max_t", 0))
        ext_t_hist[et] += 1
        full_t_hist[ft] += 1
        add_tech = len(rec.get("ext_alpha_techs", []))
        add_part = int(rec.get("ext_alpha_part_techs", 0))
        t_tech = et + add_tech
        t_part = et + add_part
        max_t_ext_trans_tech = max(max_t_ext_trans_tech, t_tech)
        max_t_ext_trans_part = max(max_t_ext_trans_part, t_part)
        if t_tech >= _MODL_TRANSPARENT_CAP or (ft + add_tech) >= _MODL_TRANSPARENT_CAP:
            overflow_tech_trans += 1
        if t_part >= _MODL_TRANSPARENT_CAP or (ft + add_part) >= _MODL_TRANSPARENT_CAP:
            overflow_part_trans += 1
        if et >= _MODL_TRANSPARENT_CAP or ft >= _MODL_TRANSPARENT_CAP:
            overflow_opaque_clip += 1

    modl_summary = {
        "built_cars": built_modl_cars,
        "cap": _MODL_TRANSPARENT_CAP,
        "ext_max_t_hist": {str(k): v for k, v in sorted(ext_t_hist.items())},
        "full_max_t_hist": {str(k): v for k, v in sorted(full_t_hist.items())},
        "current_max_t_ext": max(ext_t_hist.keys(), default=0),
        "current_max_t_full": max(full_t_hist.keys(), default=0),
        "max_t_if_transparent_per_tech": max_t_ext_trans_tech,
        "max_t_if_transparent_per_part": max_t_ext_trans_part,
        "overflow_cars_transparent_per_tech": overflow_tech_trans,
        "overflow_cars_transparent_per_part": overflow_part_trans,
        "overflow_cars_opaque_clip": overflow_opaque_clip,
    }
    return atlas_summary, modl_summary


def aggregate_survey(records: list[dict]) -> dict:
    """Aggregate per-car audit records into roster-wide tables and ranked worst cars."""
    ok = [r for r in records if "error" not in r]
    errors = [r for r in records if "error" in r]
    # Deduplicate by media (prefer FH1 over FM4, matching port_batch) for built-car metrics.
    by_media: dict[str, dict] = {}
    for rec in ok:
        m = rec["media"]
        if m not in by_media or rec["game"] == "FH1":
            by_media[m] = rec
    unique_ok = list(by_media.values())

    cutout_lod1_total_s = round(sum(r.get("cutout_lod1", {}).get("elapsed_ms", 0.0) for r in ok) / 1000.0, 2)
    alpha_table = _aggregate_alpha(ok)
    paint_table = _aggregate_paint(ok)
    atlas_summary, modl_summary = _aggregate_atlas_and_modl(unique_ok)

    ranked = []
    for rec in unique_ok:
        sc = score_car(rec)
        ranked.append({"media": rec["media"], "game": rec["game"], **sc})
    ranked.sort(key=lambda r: (-r["score"], r["media"]))

    tag_counts = Counter(tag for r in ranked for tag in r["tags"])
    return {
        "total_cached_cars": len(records),
        "ok_cached_cars": len(ok),
        "unique_media": len(unique_ok),
        "exterior_trim_cars": {
            key: dict(Counter(t for r in unique_ok for t in r.get("exterior_trim", {}).get(key, {})))
            for key in ("stock", "all_lods", "legacy_atlas", "legacy_shared", "native")
        },
        "native_cars": sum(bool(r.get("native_lod1", {}).get("triangles")) for r in unique_ok),
        "native_by_tech": dict(
            Counter(tech for r in unique_ok for tech in r.get("native_lod1", {}).get("triangles", {}))
        ),
        "errors": [{"game": r["game"], "media": r["media"], "error": r["error"]} for r in errors],
        "cutout_lod1_total_s": cutout_lod1_total_s,
        "alpha_techniques": alpha_table,
        "paint_techniques": paint_table,
        "atlas": atlas_summary,
        "modl_headroom": modl_summary,
        "tag_counts": dict(tag_counts.most_common()),
        "ranked_cars": ranked,
    }


def _survey_chunk(args: tuple) -> list[dict]:
    rc.idle_priority()
    chunk, build_str = args
    build_dir = Path(build_str) if build_str else None
    return [audit_car_static(g, m, Path(f), build_dir) for g, m, f in chunk]


def run_survey(
    cache_root: Path,
    out_dir: Path,
    build_dir: Path | None = None,
    jobs: int = 4,
    cars_filter: set[str] | None = None,
) -> dict:
    """Run the full cached-roster decal/badge/paint-through survey via `jobpool` at Idle priority."""
    t0 = time.perf_counter()
    cars = discover_cache_cars(cache_root)
    if cars_filter:
        cars = [c for c in cars if c[1] in cars_filter]
    out_dir.mkdir(parents=True, exist_ok=True)
    if not cars:
        summary = aggregate_survey([])
        (out_dir / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
        return summary

    workers = max(1, min(jobs, len(cars)))
    chunk_size = max(1, (len(cars) + workers * 4 - 1) // (workers * 4))
    chunks = [[(g, m, str(f)) for g, m, f in cars[i : i + chunk_size]] for i in range(0, len(cars), chunk_size)]
    records: list[dict] = []
    build_str = str(build_dir) if build_dir is not None else ""

    if workers <= 1 or len(chunks) == 1:
        rc.idle_priority()
        for ch in chunks:
            records.extend(jobpool.on_slot("decal_audit", port_batch.COMPARE_RAM, _survey_chunk, (ch, build_str)))
    else:
        with jobpool.executor(workers, "decal_audit", port_batch.COMPARE_RAM) as pool:
            for batch in pool.map(_survey_chunk, [(ch, build_str) for ch in chunks]):
                records.extend(batch)

    summary = aggregate_survey(records)
    summary["elapsed_s"] = round(time.perf_counter() - t0, 2)
    (out_dir / "records.json").write_text(json.dumps(records, indent=2), encoding="utf-8")
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return summary


# --- Visual oracle & contact-sheet generator ----------------------------------------------------


def _decal_roi_mask(
    frame: cr.Frame,
    origins: list[fr.Origin],
    scene: cr.Scene,
) -> tuple[np.ndarray, np.ndarray, list[str]]:
    """Return `(all_decal_mask, badge_focus_mask, sorted_techs)` over visible decal/badge pixels."""
    h, w = frame.view.height, frame.view.width
    badge_set = frozenset({"badge", "badge2", "emblem", "stripe_badge", "wheel_emblem", "wheel_emblem_v2"})
    is_target = np.array(
        [
            _is_alpha_tech(o.technique) or o.technique.lower() in LIVE_PAINT_LOST_TECHS or o.region == fr.BADGES
            for o in origins
        ],
        dtype=bool,
    )
    is_focus = np.array(
        [o.technique.lower() in badge_set or o.region == fr.BADGES for o in origins],
        dtype=bool,
    )
    mask = np.zeros(h * w, dtype=bool)
    focus = np.zeros(h * w, dtype=bool)
    hit = frame.tri >= 0
    tags_seen: set[int] = set()
    if hit.any():
        t_tags = scene.tag[frame.tri[hit]]
        sel = is_target[t_tags]
        mask[hit] = sel
        focus[hit] = is_focus[t_tags]
        if sel.any():
            tags_seen.update(int(x) for x in np.unique(t_tags[sel]))
    for on, gtri in reversed(frame.layers):
        t_tags = scene.tag[gtri]
        sel = is_target[t_tags]
        mask[on] |= sel
        focus[on] |= is_focus[t_tags]
        if sel.any():
            tags_seen.update(int(x) for x in np.unique(t_tags[sel]))
    techs = sorted({origins[i].technique for i in tags_seen})
    return mask.reshape(h, w), focus.reshape(h, w), techs


def _crop_around_mask(
    ref_img: np.ndarray,
    ours_img: np.ndarray,
    mask: np.ndarray,
    target_wh: tuple[int, int] = _CELL_HALF,
) -> tuple[np.ndarray, np.ndarray]:
    """Crop tightly around the bounding box of `mask` (preserving aspect ratio) and resize."""
    from PIL import Image

    h, w = mask.shape
    ys, xs = np.nonzero(mask)
    tw, th = target_wh
    if len(xs) < 10:
        x0, y0, x1, y1 = 0, 0, w, h
    else:
        bx0, bx1 = int(xs.min()), int(xs.max()) + 1
        by0, by1 = int(ys.min()), int(ys.max()) + 1
        bw = max(bx1 - bx0, 80)
        bh = max(by1 - by0, 48)
        pad_x = max(24, int(bw * 0.35))
        pad_y = max(18, int(bh * 0.35))
        cw = min(w, bw + 2 * pad_x)
        ch = min(h, bh + 2 * pad_y)
        aspect = tw / th
        if cw / max(ch, 1) > aspect:
            ch = min(h, int(round(cw / aspect)))
        else:
            cw = min(w, int(round(ch * aspect)))
        cx = (bx0 + bx1) // 2
        cy = (by0 + by1) // 2
        x0 = max(0, min(w - cw, cx - cw // 2))
        y0 = max(0, min(h - ch, cy - ch // 2))
        x1, y1 = x0 + cw, y0 + ch

    def _to_u8(arr: np.ndarray) -> np.ndarray:
        srgb = cr._linear_to_srgb(cr.display(arr[y0:y1, x0:x1], cr.DAY))
        u8 = np.clip(srgb * 255.0 + 0.5, 0.0, 255.0).astype(np.uint8)
        pil = Image.fromarray(u8, "RGB")
        return np.asarray(pil.resize((tw, th), Image.Resampling.LANCZOS), dtype=np.uint8)

    return _to_u8(ref_img), _to_u8(ours_img)


def _render_candidate_views(build_dir: Path, media: str, spool_id: int) -> dict | None:
    """Render front/rear/side views of one car and return the worst badge/decal crop & Lab dE."""
    report = rc.car_report(build_dir, media)
    if report is None or "entry" not in report:
        return None
    rep = report["entry"]
    lod = int(rep["lods"]["exterior"])
    plan_info = rc.merge_plan(build_dir)
    if plan_info is None:
        return None
    vanilla_sp, plan = plan_info
    plan_row = next((c for c in plan if Path(c["chunk"]).stem == media), None)
    if plan_row is None:
        return None
    chunk = Path(plan_row["chunk"])
    if not chunk.is_file():
        return None

    ours = cr.load_scene((vanilla_sp, chunk), spool_id, interior=False, entry="exterior", physical=True)
    folder = rc._cache_dir(media, report)
    fs = fr.body_scene(
        folder, media, rep["placement"], lod, ours.info["paint"], hubs=ours.info["hubs"], plan_lamps=False
    )
    ref_scene = fs.scene
    wheel = ours.info["wheel"]
    body_pts = ours.pos[~wheel].reshape(-1, 3) if (~wheel).any() else ours.pos.reshape(-1, 3)
    box = (body_pts.min(axis=0), body_pts.max(axis=0))

    cams = [
        ("rear", cr.Camera(168.0, 8.0, 1.45), "rear"),
        ("front", cr.Camera(12.0, 8.0, 1.45), "front"),
        ("side", cr.Camera(90.0, 5.0, 1.3), ""),
    ]
    w, h = _RENDER_SIZE
    best: dict | None = None
    for vname, cam, zoom in cams:
        lo, hi = np.array(box[0], np.float64), np.array(box[1], np.float64)
        if zoom == "front":
            lo[2] = hi[2] - rc.ZOOM_DEPTH
        elif zoom == "rear":
            hi[2] = lo[2] + rc.ZOOM_DEPTH
        ov = cr._View(ours, cam, w, h, box=(lo, hi))
        rv = cr._View(ref_scene, cam, w, h, box=(lo, hi))
        of = cr.rasterize(ours, ov)
        rf = cr.rasterize(ref_scene, rv, layers=4)
        mask, focus_mask, techs = _decal_roi_mask(rf, fs.origins, ref_scene)
        score_mask = focus_mask if int(focus_mask.sum()) >= 35 else mask
        n_px = int(score_mask.sum())
        if n_px < 35:
            continue
        ours_col, _ = cr.shade(ours, of, cr.DAY, None, shadow=False)
        ref_col, _ = cr.shade(ref_scene, rf, cr.DAY, None, shadow=False, forza_state=fr.FORZA_STATES["off"])
        ours_rgb = ours_col.reshape(h, w, 3)
        ref_rgb = ref_col.reshape(h, w, 3)
        lo_lab = rc._lab(ours_rgb, "day")
        lf_lab = rc._lab(ref_rgb, "day")
        de = float(np.linalg.norm(lo_lab[score_mask] - lf_lab[score_mask], axis=1).mean())
        view_boost = 1.25 if vname in ("rear", "front") else 1.0
        vis_score = de * math.log10(max(n_px, 10)) * view_boost
        if best is None or vis_score > best["vis_score"]:
            crop_ref, crop_ours = _crop_around_mask(ref_rgb, ours_rgb, score_mask)
            best = {
                "media": media,
                "game": str(fs.notes.get("game", report.get("game", "FM4"))),
                "view": vname,
                "roi_px": n_px,
                "mean_de": round(de, 2),
                "vis_score": round(vis_score, 2),
                "techs": techs,
                "crop_ref": crop_ref,
                "crop_ours": crop_ours,
            }
    return best


def _save_jpeg_under_limit(image, out_path: Path, max_bytes: int = _SHEET_MAX_BYTES) -> int:
    """Save PIL image as progressive JPEG, stepping down quality until under `max_bytes`."""
    for quality in (88, 82, 76, 70, 64, 56):
        image.save(out_path, format="JPEG", quality=quality, optimize=True, progressive=True)
        size = out_path.stat().st_size
        if size <= max_bytes:
            return size
    return out_path.stat().st_size


def _compose_contact_sheet(items: list[dict], out_path: Path) -> int:
    """Compose a 2-column side-by-side (`Forza ref | Current DSF`) contact-sheet JPG (< 500 KB)."""
    from PIL import Image, ImageDraw, ImageFont

    tw, th = _CELL_HALF
    cols = 2
    rows = max(1, (len(items) + cols - 1) // cols)
    bar_h = 22
    gap = 6
    hdr_h = 28
    pair_w = tw * 2 + 2
    pair_h = th + bar_h
    canvas_w = cols * pair_w + (cols + 1) * gap
    canvas_h = hdr_h + rows * pair_h + (rows + 1) * gap
    sheet = Image.new("RGB", (canvas_w, canvas_h), (24, 24, 28))
    draw = ImageDraw.Draw(sheet)
    font = ImageFont.load_default()
    draw.text(
        (gap, 7),
        f"FORZA_Decal audit    {len(items)} cars    |    Forza reference on the left, DSF on the right",
        fill=(235, 235, 240),
        font=font,
    )

    for idx, item in enumerate(items):
        r, c = divmod(idx, cols)
        x = gap + c * (pair_w + gap)
        y = hdr_h + gap + r * (pair_h + gap)
        sheet.paste(Image.fromarray(item["crop_ref"], "RGB"), (x, y))
        sheet.paste(Image.fromarray(item["crop_ours"], "RGB"), (x + tw + 2, y))
        draw.line([(x + tw + 1, y), (x + tw + 1, y + th)], fill=(200, 180, 60), width=2)
        draw.rectangle([(x, y + th), (x + pair_w, y + pair_h)], fill=(36, 36, 42))
        tech_str = ",".join(item["techs"][:3])
        label = (
            f"#{idx + 1} {item['media']} ({item['game']}, {item['view']}) "
            f"[{tech_str}] dE={item['mean_de']:.1f} cut={item.get('cut_in', 0)}->{item.get('cut_made', 0)}"
        )
        draw.text((x + 4, y + th + 5), label[:92], fill=(235, 235, 235), font=font)

    return _save_jpeg_under_limit(sheet, out_path)


def generate_sheet(
    audit_dir: Path,
    build_dir: Path,
    *,
    top: int = 16,
    candidates: int = 32,
    out_jpg: Path | None = None,
) -> dict:
    """Render top candidate worst decal cars and write the side-by-side contact-sheet JPG."""
    rc.idle_priority()
    summary = json.loads((audit_dir / "summary.json").read_text(encoding="utf-8"))
    ranked = summary.get("ranked_cars", [])
    plan_info = rc.merge_plan(build_dir)
    if plan_info is None:
        raise FileNotFoundError(f"no merge plan or manifest in {build_dir}")
    _, plan = plan_info
    spool_by_media = {Path(c["chunk"]).stem: int(c["spool_id"]) for c in plan}

    # Select diverse high-scoring candidates (cutout explosion, badge 0.5x, emblem, lost paint, blur).
    picks: list[dict] = []
    seen: set[str] = set()
    for row in ranked:
        if len(picks) >= candidates:
            break
        m = row["media"]
        if m in seen or m not in spool_by_media:
            continue
        seen.add(m)
        picks.append(row)

    rendered: list[dict] = []
    for row in picks:
        m = row["media"]
        try:
            res = jobpool.on_slot(
                "decal sheet", port_batch.COMPARE_RAM, _render_candidate_views, build_dir, m, spool_by_media[m]
            )
        except (OSError, ValueError, KeyError, IndexError, RuntimeError):
            res = None
        if res is None:
            continue
        res["cut_in"] = row.get("cut_in", 0)
        res["cut_made"] = row.get("cut_made", 0)
        res["static_score"] = row.get("score", 0.0)
        res["tags"] = row.get("tags", [])
        rendered.append(res)

    rendered.sort(key=lambda r: -(r["vis_score"] + r["static_score"] * 0.6))
    chosen = rendered[:top]
    jpg_path = out_jpg or (audit_dir / "worst-decals.jpg")
    jpg_bytes = _compose_contact_sheet(chosen, jpg_path) if chosen else 0
    report = {
        "candidates_tried": len(picks),
        "candidates_rendered": len(rendered),
        "sheet_cars": len(chosen),
        "jpg_path": str(jpg_path),
        "jpg_bytes": jpg_bytes,
        "cars": [{k: v for k, v in item.items() if k not in ("crop_ref", "crop_ours")} for item in chosen],
    }
    (audit_dir / "sheet.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


def _print_summary(summary: dict) -> None:
    print(
        f"Decal audit: {summary['ok_cached_cars']}/{summary['total_cached_cars']} cached cars "
        f"({summary['unique_media']} unique media, {len(summary['errors'])} errors), "
        f"LOD1 cutout={summary['cutout_lod1_total_s']}s"
    )
    print(f"Native LOD 1, unique cars: {summary['native_cars']} {summary['native_by_tech']}")
    print("\nTop ALPHA_TESTED techniques:")
    for tech, row in list(summary["alpha_techniques"].items())[:15]:
        print(
            f"  {tech:22s} cars={row['cars']:3d} subs={row['subs']:4d} orig={row['orig_tris']:6d} "
            f"lod1={row['lod1_cut_in']:5d}->{row['lod1_cut_out']:7d} ({row['lod1_explosion']:5.1f}x) "
            f"built={row['built_cut_in']:6d}->{row['built_cut_out']:7d} ({row['built_explosion']:5.1f}x)"
        )
    print("\nTop PAINT_TECHNIQUES:")
    for tech, row in list(summary["paint_techniques"].items())[:15]:
        print(
            f"  {tech:22s} cars={row['cars']:3d} tris={row['orig_tris']:8d} "
            f"mixed_cars={row['mixed_cars']:3d} mixed_tris={row['mixed_tris']:7d} "
            f"lost_live_paint={row['lost_live_paint_cars']:3d} cars ({row['lost_live_paint_tris']:6d} tris)"
        )
    mh = summary["modl_headroom"]
    print(
        f"\nMODL headroom ({mh['built_cars']} built cars, cap < {mh['cap']}): "
        f"max T ext={mh['current_max_t_ext']} full={mh['current_max_t_full']} | "
        f"overflows transparent per-tech={mh['overflow_cars_transparent_per_tech']}, "
        f"per-part={mh['overflow_cars_transparent_per_part']}, "
        f"opaque+clip={mh['overflow_cars_opaque_clip']}"
    )


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="723-car offline decal/badge/paint-through audit & contact-sheet oracle.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sv = sub.add_parser("survey", help="Survey all cached Forza cars (and optional read-only build dir).")
    sv.add_argument("--cache", type=Path, default=REPO / "out" / "cache")
    sv.add_argument("--build", type=Path, default=None)
    sv.add_argument("--out", type=Path, default=REPO / "out" / "decal-audit")
    sv.add_argument("--jobs", type=int, default=4)
    sv.add_argument("--cars", default="", help="Comma-separated media filter (optional).")

    sh = sub.add_parser("sheet", help="Render top worst badge/emblem/decal cars into a < 500 KB contact sheet.")
    sh.add_argument("audit_dir", type=Path)
    sh.add_argument("--build", type=Path, required=True)
    sh.add_argument("--top", type=int, default=16)
    sh.add_argument("--candidates", type=int, default=32)
    sh.add_argument("--out", type=Path, default=None)
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.cmd == "survey":
        filt = {c.strip() for c in args.cars.split(",") if c.strip()} or None
        summary = run_survey(args.cache, args.out, build_dir=args.build, jobs=args.jobs, cars_filter=filt)
        _print_summary(summary)
        return 0
    if args.cmd == "sheet":
        report = generate_sheet(
            args.audit_dir,
            args.build,
            top=args.top,
            candidates=args.candidates,
            out_jpg=args.out,
        )
        print(
            f"Contact sheet: {report['jpg_path']} ({report['jpg_bytes'] / 1024:.1f} KB, "
            f"{report['sheet_cars']} cars from {report['candidates_rendered']}/{report['candidates_tried']} rendered)"
        )
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
