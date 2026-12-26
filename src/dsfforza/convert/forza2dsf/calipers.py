"""Stock Forza brake calipers. Each corner has its own already clocked LOD0 mesh.

See research/wheels.md, "Non-spinning calipers". Rotor and wheel fitting are
independent of these files. In particular there is no mirrored fallback for a
missing corner and no generic upgrade brake on a stock drum.
"""

from __future__ import annotations

import json
import sqlite3
import struct
import weakref
from contextlib import closing
from dataclasses import asdict, dataclass, field
from pathlib import Path

import numpy as np

from dsfforza.convert import forza_materials as fm
from dsfforza.convert.forza2dsf import hubs, vertices, wheels
from dsfforza.convert.forza2dsf.car import cached_gamedb, find_file
from dsfforza.formats import carbin

# Suffixes in the stock car archive, after the media name. The archive prefix
# need not agree with Data_Car.MediaName (same as port_car.extract_brakes).
FILES = {corner: f"caliper{corner}_LOD0.carbin" for corner in ("LF", "RF", "LR", "RR")}
FAMILY = "caliper_lod0"


def tint(rgb: int | None) -> tuple[float, float, float]:
    """Both axles use paint slot 3. FH1 0x82543904 / FM4 0x82407c40
    read CaliperRGBFront (fallback 0xffb2b2b2), then 0x82548f18 / 0x8241215c
    multiply the R, G, B bytes by 1/255 into the slot's +0x30 vector.
    """
    value = 0xB2B2B2 if rgb is None else rgb
    return ((value >> 16 & 255) / 255, (value >> 8 & 255) / 255, (value & 255) / 255)


def _stock(name: str, gamedb: Path) -> tuple | None:
    with closing(sqlite3.connect(gamedb.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        return db.execute(
            """SELECT f.PartName, r.PartName, c.CaliperRGBFront
                 FROM Data_Car c
                 JOIN List_UpgradeBrakes b ON b.Ordinal=c.Id AND b.IsStock=1
                 JOIN List_BrakeType f ON f.BrakeTypeID=b.FrontBrakeTypeID
                 JOIN List_BrakeType r ON r.BrakeTypeID=b.RearBrakeTypeID
                WHERE c.MediaName=? COLLATE NOCASE""",
            (name,),
        ).fetchone()


def _stock_brake_types(name: str, gamedb: Path) -> tuple[str, str] | None:
    """Front and rear stock brake PartName ('Drum' vs 'Rotor_*') across FH4/FH1/FM4."""
    try:
        with closing(sqlite3.connect(gamedb.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            row = db.execute(
                """SELECT f.PartName, r.PartName
                     FROM Data_Car c
                     JOIN List_UpgradeBrakes b ON b.Ordinal=c.Id AND b.IsStock=1
                     JOIN List_BrakeType f ON f.BrakeTypeID=b.FrontBrakeTypeID
                     JOIN List_BrakeType r ON r.BrakeTypeID=b.RearBrakeTypeID
                    WHERE c.MediaName=? COLLATE NOCASE""",
                (name,),
            ).fetchone()
    except sqlite3.Error:
        return None
    return (row[0], row[1]) if row is not None else None


def _drawn_subsections(section: carbin.Section, *, lod: int | None = 0):
    # The source shadow passes do not produce a colour draw. Check the
    # same set before allocating an upright and before binding materials.
    for sub in section.subsections:
        if sub.material in {"ghost", "geoShadowBrake", "shadowMap", "SMask", "dropShadowBrake"}:
            continue
        if (lod is None or sub.lod == lod) and len(sub.tri_array()):
            yield sub


def _has_geometry(section: carbin.Section) -> bool:
    # Traffic placeholders are eight-triangle pyramids spanning the entire
    # UV unit square. The show Mini has a single dummy triangle at the rear.
    subs = list(_drawn_subsections(section))
    if not subs:
        return False
    indices = np.concatenate([s.tri_array() for s in subs])
    if len(indices) == 8:
        uv = carbin.pool_arrays(section.lod0_vertices)[2][indices]
        if np.all(uv.min(axis=(0, 1)) == 0) and np.all(uv.max(axis=(0, 1)) == 1):
            return False
    points = carbin.pool_arrays(section.lod0_vertices)[0][np.unique(indices)]
    return np.linalg.matrix_rank(points - points[0]) == 3


def read_corner(path: Path, corner: str) -> carbin.Section | None:
    """Reject partial files, mislabeled corners and placeholder meshes."""
    try:
        result = carbin.parse_full(path.read_bytes())
        if result.complete and len(result.sections) == 1:
            section = result.sections[0]
            if section.name.lower() == "caliper" + corner.lower() and _has_geometry(section):
                return section
    except (carbin.CarbinError, IndexError, struct.error):
        return None
    return None


def load(folder: Path, name: str, gamedb: Path) -> tuple[dict[str, carbin.Section], int | None]:
    """Read the stamped files for this source. Old or changed sources can
    leave loose brake files in the cache that no longer belong to the car."""
    stamp = folder / "brake_source.json"
    try:
        stored = json.loads(stamp.read_text(encoding="utf-8"))
    except FileNotFoundError:
        files = set(FILES.values())  # standalone extracted directory
    except (OSError, ValueError):
        return {}, None
    else:
        if not isinstance(stored, dict) or not isinstance(stored.get("files"), list):
            return {}, None
        files = {name for name in stored["files"] if isinstance(name, str)}
    if files.isdisjoint(FILES.values()):
        return {}, None
    stock = _stock(name, gamedb)
    if stock is None:
        return {}, None
    front, rear, rgb = stock
    sections = {}
    for corner, filename in FILES.items():
        if filename not in files or (front if corner.endswith("F") else rear) == "Drum":
            continue
        path = find_file(folder, filename)
        if path is not None and (section := read_corner(path, corner)) is not None:
            sections[corner] = section
    return sections, rgb


@dataclass
class ClippedMesh:
    """Triangles split along [0, 1] tile boundaries for CLAMP_TO_EDGE UVs.

    Each output triangle references an original triangle's three pool indices
    and gives barycentric weights (w0, w1, w2) for each of its three corners.
    """

    tri_indices: np.ndarray  # (M, 3) int32 pool indices
    bary: np.ndarray  # (M, 3, 3) float64 barycentric weights


@dataclass
class Brakes:
    sections: dict[str, carbin.Section]
    mounts: dict[str, hubs.Hub]
    centres: dict[str, tuple[float, float, float]]
    tyre_x: float
    rgb: int | None
    skies: dict[int, np.ndarray] = field(default_factory=dict)
    clips: dict[int, ClippedMesh] = field(default_factory=dict)
    atlas: bytes | None = None

    def report(self):
        return {key: {**asdict(mount), "centre": self.centres[key]} for key, mount in self.mounts.items()}


def prepare(stream, full, exterior, interior, car, opts, seed, front, rear, tyre_x) -> Brakes | None:
    """Use the same axle centres as patch_hubs, before handling settles the car."""
    from dsfforza.convert.forza2dsf.wheels import _rotor_triangles

    if not opts.textures or not opts.brake_calipers or opts.brake_rotors in (False, "none") or opts.skip_full:
        return None
    scene_cal = getattr(getattr(car, "scene", None), "calipers", None)
    if scene_cal is not None:
        db = next((Path(g) for g in opts.gamedbs if g and Path(g).is_file()), None)
        drums: set[str] = set()
        if db is not None and (bt := _stock_brake_types(car.name, db)) is not None:
            if bt[0] == "Drum":
                drums.add("front")
            if bt[1] == "Drum":
                drums.add("rear")
        axles = scene_cal.axles - drums
        sections = {
            k: v
            for k, v in scene_cal.sections.items()
            if ("front" if k[1] == "F" else "rear") in axles and _has_geometry(v)
        }
        if not sections:
            return None
        mounts = hubs.install(stream, full, exterior, interior, sections, seed[:3] + bytes([seed[3] ^ 0x46]))
        if not mounts:
            return None
        centres = {}
        for corner in mounts:
            x, y, z = front if corner[1] == "F" else rear
            centres[corner] = (x if corner[0] == "L" else -x, y, z)
        return Brakes(sections, mounts, centres, 0.0, 0xFFFFFF, atlas=scene_cal.atlas)
    db = next((Path(g) for g in opts.gamedbs if g and Path(g).is_file()), None) or cached_gamedb(car.folder)
    if db is None:
        return None
    sections, rgb = load(car.folder, car.name, db)
    # A parsed rotor may have no drawn sections (MAZ_Roadster_07). Use
    # brake_rotor_section's actual triangle filter before inserting a part.
    axles = {axle for axle, rotor in car.rotors.items() if rotor and _rotor_triangles(rotor)[0]}
    sections = {k: v for k, v in sections.items() if ("front" if k[1] == "F" else "rear") in axles}
    if not sections:
        return None
    try:
        fm.texture_path(car.folder, fm.NODAMAGE, lod0=True)
    except FileNotFoundError:
        return None
    # A distinct Builder namespace. The UID encoding masks the high bit.
    mounts = hubs.install(stream, full, exterior, interior, sections, seed[:3] + bytes([seed[3] ^ 0x46]))
    if not mounts:
        return None
    centres = {}
    for corner in mounts:
        x, y, z = front if corner[1] == "F" else rear
        centres[corner] = (x if corner[0] == "L" else -x, y, z)
    return Brakes(sections, mounts, centres, tyre_x, rgb)


def needs_comparison(report):
    """Check against a real build without calipers if another family lost a
    mip or the chase cabin stepped down. Some cars already do both at stock."""
    skipped = report.get("decals", {}).get("mips_skipped", {})
    return bool(skipped.keys() - {FAMILY}) or report.get("chase_cabin", {}).get("cabin") not in (
        None,
        "whole cockpit cabin",
    )


def keeps_detail(candidate, original, *, rotor_mode):
    """Only spend caliper mips. Other artwork, the cabin and the rotors
    retain at least the detail that fits without the optional parts."""
    # A fitting LOD 1 cabin is provisional when the baseline will still
    # try plain rotors to recover its cockpit. Never end that retry early.
    if rotor_mode is True and original.get("brake_rotors_crowded_cabin"):
        return False
    if candidate.get("brake_rotors") != original.get("brake_rotors"):
        return False
    if candidate.get("chase_cabin", {}).get("cabin") != original.get("chase_cabin", {}).get("cabin"):
        return False
    before = original.get("decals", {}).get("mips_skipped", {})
    after = candidate.get("decals", {}).get("mips_skipped", {})
    return all(name == FAMILY or count <= before.get(name, 0) for name, count in after.items())


def _textures(full, info):
    from dsfforza.formats.chnk import child

    names = {bytes.fromhex(uid): name for name, uid in info["uids"].items()}
    drsp = child(child(full, "MDXN"), "DRSP")
    return {
        names[uid]: child(e, "DXTC")
        for e in drsp.children
        if e.tag == "TEXC" and (uid := child(e, "UIDC").payload) in names
    }


def texture_blob(full, report) -> bytes | None:
    """Return the serialized caliper DDS payload in `full`, if present."""
    if not report or FAMILY not in report.get("uids", {}):
        return None
    tex = _textures(full, report).get(FAMILY)
    return None if tex is None else bytes(tex.payload)


def fit_texture(full, report, check, log) -> bool:
    """Try spending caliper mips alone before touching any other artwork family.

    Returns True if shrinking `caliper_lod0` resolved the full-entry overflow;
    otherwise restores the original `caliper_lod0` payload so the caller's
    normal `decals.fit` sees unmodified inputs.
    """
    from dsfforza.convert import decals

    if not report or FAMILY not in report.get("uids", {}):
        return False
    tex = _textures(full, report).get(FAMILY)
    if tex is None:
        return False
    original = tex.payload
    messages: list[str] = []
    trial = {"uids": {FAMILY: report["uids"][FAMILY]}, "bytes": dict(report["bytes"])}
    decals.fit(full, trial, check, messages.append)
    if any(p.startswith(("VEHC read size", "MDXN ")) for p in check(full)):
        tex.payload = original
        return False
    for msg in messages:
        log(msg)
    if skipped := trial.get("mips_skipped", {}).get(FAMILY):
        report["bytes"][FAMILY] = trial["bytes"][FAMILY]
        mips = report.setdefault("mips_skipped", {})
        mips[FAMILY] = mips.get(FAMILY, 0) + skipped
    return True


def restore_artwork(full, report, original, baseline, check, log, *, caliper_blob: bytes | None = None):
    """Keep the stock build's exact mip levels on all non-caliper families.

    The two fresh conversions have identical source families apart from the
    caliper. Sync every non-caliper family whose mip count differs from the
    baseline (both over-shrunk and under-shrunk families), reset `caliper_lod0`
    to its full packed size when supplied, and refit with only the caliper
    eligible. Leave a failed trial to the caller.
    """
    from dsfforza.convert import decals

    data, stock = report["decals"], baseline["decals"]
    before, after = stock.get("mips_skipped", {}), data.setdefault("mips_skipped", {})
    sync = [k for k in (before.keys() | after.keys()) - {FAMILY} if after.get(k, 0) != before.get(k, 0)]
    if not sync:
        return
    old, new = _textures(original, stock), _textures(full, data)
    for family in sync:
        if family not in old or family not in new or data["uids"][family] != stock["uids"][family]:
            return
        new[family].payload = old[family].payload
        data["bytes"][family] = stock["bytes"][family]
        if family in before:
            after[family] = before[family]
        else:
            after.pop(family, None)
    if caliper_blob is not None and FAMILY in new:
        new[FAMILY].payload = caliper_blob
        data["bytes"][FAMILY] = len(caliper_blob)
        after.pop(FAMILY, None)
    trial = {"uids": {FAMILY: data["uids"][FAMILY]}, "bytes": data["bytes"]}
    decals.fit(full, trial, check, log)
    if skipped := trial.get("mips_skipped", {}).get(FAMILY):
        after[FAMILY] = after.get(FAMILY, 0) + skipped


def _split_poly(poly: list[tuple[np.ndarray, np.ndarray]], axis: int, bound: float):
    """Split a convex polygon of (bary3, uv2) vertices along `uv[axis] == bound`."""
    lo, hi = [], []
    n = len(poly)
    for idx in range(n):
        b0, uv0 = poly[idx]
        b1, uv1 = poly[(idx + 1) % n]
        d0, d1 = float(uv0[axis] - bound), float(uv1[axis] - bound)
        if d0 <= 0.0:
            lo.append((b0, uv0))
        if d0 >= 0.0:
            hi.append((b0, uv0))
        if (d0 < 0.0 < d1) or (d1 < 0.0 < d0):
            t = (bound - float(uv0[axis])) / float(uv1[axis] - uv0[axis])
            bi = b0 + t * (b1 - b0)
            uvi = uv0 + t * (uv1 - uv0)
            uvi = uvi.copy()
            uvi[axis] = bound
            lo.append((bi, uvi))
            hi.append((bi, uvi))
    out = []
    if len(lo) >= 3:
        out.append(lo)
    if len(hi) >= 3:
        out.append(hi)
    return out


def _clip_clamp_uv(tris: np.ndarray, uv: np.ndarray) -> tuple[np.ndarray, ClippedMesh | None]:
    """Model Forza's confirmed-static CLAMP_TO_EDGE sampler (AddressU=AddressV=2).

    Triangles wholly inside [0, 1]^2 are untouched. Triangles wholly outside a
    boundary clamp directly without splitting. Triangles straddling u=0, u=1,
    v=0 or v=1 are split cleanly along those boundaries so the interior retains
    its exact UV gradient and the exterior clamps onto the edge texel without
    stretching or creating T-junctions against in-bounds neighbours.
    """
    if (uv >= 0.0).all() and (uv <= 1.0).all():
        return uv, None
    u, v = uv[:, :, 0], uv[:, :, 1]
    straddle = (
        ((u.min(axis=1) < 0.0) & (u.max(axis=1) > 0.0))
        | ((u.min(axis=1) < 1.0) & (u.max(axis=1) > 1.0))
        | ((v.min(axis=1) < 0.0) & (v.max(axis=1) > 0.0))
        | ((v.min(axis=1) < 1.0) & (v.max(axis=1) > 1.0))
    )
    if not straddle.any():
        return np.clip(uv, 0.0, 1.0), None
    keep_idx = np.flatnonzero(~straddle)
    out_tris = [tris[keep_idx].astype(np.int32)]
    out_bary = [np.broadcast_to(np.eye(3, dtype=np.float64), (len(keep_idx), 3, 3)).copy()]
    out_uv = [np.clip(uv[keep_idx], 0.0, 1.0)]
    eye = np.eye(3, dtype=np.float64)
    split_tris, split_bary, split_uv = [], [], []
    for ti in np.flatnonzero(straddle):
        polys = [[(eye[c], uv[ti, c].astype(np.float64)) for c in range(3)]]
        for axis, bound in ((0, 0.0), (0, 1.0), (1, 0.0), (1, 1.0)):
            next_polys = []
            for poly in polys:
                vals = [p[1][axis] for p in poly]
                if min(vals) < bound < max(vals):
                    next_polys.extend(_split_poly(poly, axis, bound))
                else:
                    next_polys.append(poly)
            polys = next_polys
        tri_pool = tris[ti].astype(np.int32)
        for poly in polys:
            b0, u0 = poly[0]
            for k in range(1, len(poly) - 1):
                b1, u1 = poly[k]
                b2, u2 = poly[k + 1]
                split_tris.append(tri_pool)
                split_bary.append(np.stack((b0, b1, b2)))
                split_uv.append(np.clip(np.stack((u0, u1, u2)), 0.0, 1.0))
    if split_tris:
        out_tris.append(np.asarray(split_tris, dtype=np.int32))
        out_bary.append(np.asarray(split_bary, dtype=np.float64))
        out_uv.append(np.asarray(split_uv, dtype=np.float64))
    all_uv = np.concatenate(out_uv)
    return all_uv, ClippedMesh(np.concatenate(out_tris), np.concatenate(out_bary))


def _pack_clamped(path: Path, image: np.ndarray, routes: list) -> bytes:
    """Pack caliper regions with CLAMP_TO_EDGE borders (AddressU=AddressV=2).

    Replicates edge texels into out-of-bounds 4-texel guard borders instead of
    wrapping across the opposite edge of `nodamage_LOD0.xds`. Preserves
    original BC3 alpha block bits for every in-bounds block while keeping the
    clamped edge-texel DXT5 alpha on out-of-bounds guard blocks.
    """
    from dsfforza.convert import decals
    from dsfforza.convert import lamp_shaders as ls
    from dsfforza.formats import dds

    h, w = image.shape[:2]
    uv = np.concatenate([r.uv[r.selected] for r in routes])
    layout = decals._layout(uv, w, h)
    if layout is None:
        # Full sheet fallback: DSF's decal sampler uses WRAP, so inset UVs to
        # the outer texel centres [0.5/w, 1-0.5/w] x [0.5/h, 1-0.5/h] to keep
        # CLAMP_TO_EDGE behaviour at mip 0 without opposite-edge wrap bleed.
        lo = np.array([0.5 / w, 0.5 / h], dtype=np.float64)
        hi = 1.0 - lo
        for r in routes:
            r.uv[r.selected] = np.clip(r.uv[r.selected], lo, hi)
        width, height, rects = w, h, [((0, 0), (w, h), (0, 0))]
    else:
        width, height, mapped, rects = layout
        start = 0
        for r in routes:
            end = start + int(r.selected.sum())
            r.uv[r.selected] = mapped[start:end]
            start = end
    rgba = np.zeros((height, width, 4), np.uint8)
    blocks, sw, sh, fmt = decals._untiled(path)
    src = np.frombuffer(blocks, np.uint8).reshape(h // 4, w // 4, 16) if fmt == b"DXT5" and (sw, sh) == (w, h) else None
    for (x, y), (dx, dy), (u, v) in rects:
        ys = np.clip(np.arange(y, y + dy), 0, h - 1)[:, None]
        xs = np.clip(np.arange(x, x + dx), 0, w - 1)
        rgba[v : v + dy, u : u + dx] = image[ys, xs]
    rgba[:, :, :3] = ls.PWL_TO_SRGB_LUT[rgba[:, :, :3]]
    data = bytearray(dds.dds_file(rgba.tobytes(), width, height, fourcc=b"DXT5"))
    struct.pack_into("<I", data, 108, struct.unpack_from("<I", data, 108)[0] | 0x8000)
    if src is not None:
        dst = np.frombuffer(data, np.uint8, width * height, 128).reshape(height // 4, width // 4, 16)
        bh, bw = h // 4, w // 4
        for (x, y), (dx, dy), (u, v) in rects:
            # Copy bit-exact BC3 alpha only for in-bounds source blocks; guard
            # border blocks outside [0, w) x [0, h) keep their clamped-edge DXT5 alpha.
            bx0, by0 = x // 4, y // 4
            nbx, nby = dx // 4, dy // 4
            du0, dv0 = u // 4, v // 4
            ix0, ix1 = max(0, -bx0), min(nbx, bw - bx0)
            iy0, iy1 = max(0, -by0), min(nby, bh - by0)
            if ix0 < ix1 and iy0 < iy1:
                dst[dv0 + iy0 : dv0 + iy1, du0 + ix0 : du0 + ix1, :8] = src[
                    by0 + iy0 : by0 + iy1, bx0 + ix0 : bx0 + ix1, :8
                ]
    return bytes(data)


def plan(artwork, folder: Path, brakes: Brakes) -> None:
    """Contribute the stock LOD0 RGBA to the native decal material pass.
    The pixel shader evaluates the tint and the scale. Keep the source alpha.
    FH1 (shaders_v16.fxobj ss=0xf8350, default.xex 0x8244c590/0x823f0be8/0x82467430)
    and FM4 (ss=0x4c950, 0x82350698/0x8239b728/0x822a7500) set AddressU=AddressV=2
    (D3DTADDRESS_CLAMP) and MipFilter=1 (LINEAR) on baseSampler for caliper/brake_badge.
    """
    from dsfforza.convert import decals

    if brakes.atlas is not None:
        # Pre-packed FH4 caliper atlas (sRGB DXT5) with identity UV0 coordinates on
        # LOD0 (exterior) and LOD1 (full) subsections.
        routes = {}
        brakes.clips.clear()
        for section in brakes.sections.values():
            for sub in _drawn_subsections(section, lod=None):
                tech = "brake_badge" if sub.material == "brake_badge" else "caliper"
                uv = decals.source_uv(section, sub)
                name = "brake_badge.caliper" if tech == "brake_badge" else tech
                routes[id(sub)] = decals.Route(name, uv, np.ones(len(uv), dtype=bool), lod=sub.lod)
                spec = decals.spec(tech, {})
                if tech == "caliper":
                    spec = decals.Spec(
                        -1.0, (1.0, 0.0, 0.0, 0.0), (*spec.gloss[:2], 0.0, 0.0), (*tint(brakes.rgb), 0.0)
                    )
                artwork.materials[name] = (FAMILY, spec)
        if routes:
            artwork.textures[FAMILY] = brakes.atlas
            artwork.routes.update(routes)
        return

    path = fm.texture_path(folder, fm.NODAMAGE, lod0=True)
    w, h, rgba = fm.AtlasCache(folder, lod0=True).get(fm.NODAMAGE)
    settings = fm.shader_settings(folder)
    routes = {}
    brakes.clips.clear()
    for section in brakes.sections.values():
        for sub in _drawn_subsections(section):
            # FH1 0x82da05e8..0698 and FM4's matching remapper: the section
            # selects caliper even on "misc"/"badge". Only brake_badge keeps
            # its own colour pass, with alpha clip.
            tech = "brake_badge" if sub.material == "brake_badge" else "caliper"
            tris = carbin.sub_tri_array(sub)
            uv, clipped = _clip_clamp_uv(tris, decals.source_uv(section, sub))
            if clipped is not None:
                brakes.clips[id(sub)] = clipped
            # Keep the base technique before the dot for colour/depth lint.
            name = "brake_badge.caliper" if tech == "brake_badge" else tech
            routes[id(sub)] = decals.Route(name, uv, np.ones(len(uv), dtype=bool))
            spec = decals.spec(tech, settings)
            if tech == "caliper":
                # FH1 0xe0ab8, FM4 0x40a94. Both Normal.xml files default
                # PaintScale to 1. No Fresnel or cube sampler in either PS.
                scale = settings.get(tech, {}).get("PaintScale", 1.0)
                spec = decals.Spec(-1.0, (scale, 0.0, 0.0, 0.0), (*spec.gloss[:2], 0.0, 0.0), (*tint(brakes.rgb), 0.0))
            artwork.materials[name] = (FAMILY, spec)
    if routes:
        image = np.frombuffer(rgba, np.uint8).reshape(h, w, 4)
        artwork.textures[FAMILY] = _pack_clamped(path, image, list(routes.values()))
        artwork.routes.update(routes)


_CALIPER_BODY_BVH_CACHE: dict = {}
_CALIPER_BODY_BVH_KEEP = 4


def _cached_arch_body_bvh(arches):
    from dsfforza import _accel

    if _accel.load() is None:
        return None
    secs = arches.sections
    key = arches.body_ids
    hit = _CALIPER_BODY_BVH_CACHE.get(key)
    if hit is not None and not hit[1].closed and all(r() is s for r, s in zip(hit[0], secs, strict=True)):
        _CALIPER_BODY_BVH_CACHE[key] = _CALIPER_BODY_BVH_CACHE.pop(key)
        return hit[1]
    body = arches._body_tris()
    if not len(body):
        return None
    bvh = _accel.body_sky_bvh_create(body)
    if bvh is None:
        return None
    while len(_CALIPER_BODY_BVH_CACHE) >= _CALIPER_BODY_BVH_KEEP:
        _, old = _CALIPER_BODY_BVH_CACHE.pop(next(iter(_CALIPER_BODY_BVH_CACHE)))
        old.close()
    _CALIPER_BODY_BVH_CACHE[key] = (tuple(weakref.ref(s) for s in secs), bvh)
    return bvh


def _hits(triangles, origins, directions, *, bvh=None):
    """Same single-sided intersection and near cut as vertices.body_sky."""
    from dsfforza import _accel

    if not len(origins):
        return np.zeros(0, dtype=bool)
    near = float(np.nextafter(vertices._BODY_SKY_T_MIN, 0.0))
    if bvh is not None:
        hit = bvh.ray_hits(origins, directions, t_min=near, two_sided=False)
        if hit is not None:
            return hit
    if not len(triangles):
        return np.zeros(len(origins), dtype=bool)
    local_bvh = _accel.body_sky_bvh_create(triangles)
    if local_bvh is not None:
        with local_bvh:
            # ray_hits uses > where the body bake uses >=.
            hit = local_bvh.ray_hits(origins, directions, t_min=near, two_sided=False)
            if hit is not None:
                return hit
    # The native tree skips non-finite faces. Keep them out of NumPy's bounds too.
    valid = triangles[np.isfinite(triangles).all(axis=(1, 2))]
    if not len(valid):
        return np.zeros(len(origins), dtype=bool)
    return vertices._trace_packet_bvh(vertices._build_sky_bvh(valid), *origins.T, *directions.T)


def _turn(v, angle):
    c, s = np.cos(angle), np.sin(angle)
    x, y, z = v.T
    return np.column_stack((x, c * y - s * z, s * y + c * z))


def _sky(
    points,
    normals,
    fixed,
    spinning,
    *,
    rays=vertices.BODY_SKY_RAYS,
    caliper_bvh=None,
    body_bvh=None,
    body_hub=None,
    body_side: float = 1.0,
    spinning_bvh=None,
):
    """Cosine sky integral at a stationary upright, averaged over wheel angle.

    Keep the horizon, arch and brake fixed. Only surviving rays enter the
    spinning wheel's frame. See research/wheels.md, "Caliper sky".
    """
    from dsfforza import _accel

    p, n, inverse = vertices._dedup_pos_nrm(points, normals)
    length = np.linalg.norm(n, axis=1)
    valid = np.flatnonzero(length > 0)
    basis = np.array(vertices._tangent_basis(n[valid], length[valid])).T.reshape(-1, 3, 3)
    normal, tangent, bitangent = basis.transpose(1, 0, 2)
    u, v, w = vertices._body_hemisphere(rays).T
    d = tangent[:, None] * u[:, None] + bitangent[:, None] * v[:, None] + normal[:, None] * w[:, None]
    i, j = np.nonzero(d[:, :, 1] > 0)
    origins = (p[valid] + vertices.BODY_SKY_EPS * normal)[i]
    directions = d[i, j]
    if caliper_bvh is not None and body_bvh is not None and body_hub is not None:
        near = float(np.nextafter(vertices._BODY_SKY_T_MIN, 0.0))
        hit_cal = caliper_bvh.ray_hits(origins, directions, t_min=near, two_sided=False)
        if hit_cal is not None:
            surv = np.flatnonzero(~hit_cal)
            clear = ~hit_cal
            if len(surv):
                hit_body = _accel.ray_hits_bvh_transformed(
                    body_bvh,
                    origins[surv],
                    directions[surv],
                    body_hub,
                    body_side,
                    t_min=near,
                    two_sided=False,
                )
                if hit_body is not None:
                    clear[surv] = ~hit_body
                else:
                    clear = ~_hits(fixed, origins, directions)
        else:
            clear = ~_hits(fixed, origins, directions)
    else:
        clear = ~_hits(fixed, origins, directions)
    # Van der Corput's base-2 radical inverse supplies a third coordinate
    # independent of the Fibonacci hemisphere's radius and azimuth.
    bits = (rays - 1).bit_length()
    phase = np.array([int(f"{k:0{bits}b}"[::-1], 2) for k in range(rays)]) * (2 * np.pi / (1 << bits))
    angle = phase[j[clear]]
    turned_o = _turn(origins[clear], angle)
    turned_d = _turn(directions[clear], angle)
    blocked = (
        _hits(spinning, turned_o, turned_d)
        if spinning_bvh is None
        else _hits(spinning, turned_o, turned_d, bvh=spinning_bvh)
    )
    visible = valid[i[clear][~blocked]]
    return np.bincount(visible, minlength=len(p))[inverse] / rays


def _wheel_triangles(sections, lod, fit):
    """Same sharp geometry as wheel_skies, including the fitted rotor."""
    lod = wheels.wheel_lod(sections, lod)
    parts = []
    for section in sections:
        for sub in section.subsections:
            if sub.lod != lod or fm.classify_wheel(sub.material)[0] == fm.SKIP or wheels.is_blur_disc(sub):
                continue
            pos = carbin.pool_arrays(section.vertices_for(sub))[0]
            parts.append(pos[carbin.sub_tri_array(sub)])
    if not parts:
        return np.empty((0, 3, 3))
    sx, sr, cx, cy, cz = fit
    return (np.concatenate(parts) - (cx, cy, cz)) * (-sx, sr, -sr)


def _bake_corner_shared(brakes, corner, hub, side, body_bvh, spinning, spinning_bvh):
    from dsfforza import _accel

    section = brakes.sections[corner]
    sign = -1 if corner[0] == "L" else 1
    turn = (sign, 1, sign)
    pools, cal_parts = {}, []
    lod_filter = None if brakes.atlas is not None else 0
    for sub in _drawn_subsections(section, lod=lod_filter):
        pool = section.vertices_for(sub)
        if id(pool) not in pools:
            pos, nrm, *_ = carbin.pool_arrays(pool)
            pools[id(pool)] = (pos * turn + (brakes.tyre_x, 0, 0), nrm * turn)
        if sub.lod == 0:
            cal_parts.append(pools[id(pool)][0][sub.tri_array()])
    cal_tris = np.concatenate(cal_parts) if cal_parts else np.empty((0, 3, 3), dtype=np.float64)
    cal_bvh = _accel.body_sky_bvh_create(cal_tris) if len(cal_tris) else None
    try:
        for key, (points, normals) in pools.items():
            brakes.skies[key] = _sky(
                points,
                normals,
                None,
                spinning,
                caliper_bvh=cal_bvh,
                body_bvh=body_bvh,
                body_hub=hub,
                body_side=float(side),
                spinning_bvh=spinning_bvh,
            )
    finally:
        if cal_bvh is not None:
            cal_bvh.close()


def bake(brakes, axle, arches, sections, lod, fit):
    from dsfforza import _accel

    spinning = _wheel_triangles(sections, lod, fit)
    corners = {"front": ("LF", "RF"), "rear": ("LR", "RR"), "both": ("LF", "RF", "LR", "RR")}
    use_shared_body = _accel.load() is not None and isinstance(arches, wheels.WheelArches)
    body_bvh = _cached_arch_body_bvh(arches) if use_shared_body else None
    spinning_bvh = _accel.body_sky_bvh_create(spinning) if len(spinning) and _accel.load() is not None else None
    try:
        if body_bvh is not None:
            for corner, (hub, side) in zip(corners[axle], arches.hubs, strict=True):
                if corner in brakes.mounts:
                    _bake_corner_shared(brakes, corner, hub, side, body_bvh, spinning, spinning_bvh)
        else:
            for corner, arch in zip(corners[axle], arches.frames(), strict=True):
                if corner not in brakes.mounts:
                    continue
                section = brakes.sections[corner]
                # WheelArches.frames turns the right hub back about Y. In both
                # frames +X is outboard and the tyre centre is the origin.
                sign = -1 if corner[0] == "L" else 1
                turn = (sign, 1, sign)
                pools, fixed = {}, [arch]
                lod_filter = None if brakes.atlas is not None else 0
                for sub in _drawn_subsections(section, lod=lod_filter):
                    pool = section.vertices_for(sub)
                    if id(pool) not in pools:
                        pos, nrm, *_ = carbin.pool_arrays(pool)
                        pools[id(pool)] = (pos * turn + (brakes.tyre_x, 0, 0), nrm * turn)
                    if sub.lod == 0:
                        fixed.append(pools[id(pool)][0][sub.tri_array()])
                triangles = np.concatenate(fixed)
                for key, (points, normals) in pools.items():
                    brakes.skies[key] = _sky(points, normals, triangles, spinning, spinning_bvh=spinning_bvh)
    finally:
        if spinning_bvh is not None:
            spinning_bvh.close()


def add_parts(builder, lods, mask, binding, brakes: Brakes, *, exterior):
    """Skinned body draw plus corresponding individual parts. Preserve seams at
    region boundaries even when the source triangles shared a pool index."""
    from dsfforza.convert import decals
    from dsfforza.convert.forza2dsf.vertices import encode_vertices_batch

    for corner, hub in brakes.mounts.items():
        section = brakes.sections[corner]
        panel = bytes((hub.slot, hub.model, 0, 1))
        centre = np.asarray(brakes.centres[corner], dtype=float)
        centre[0] += brakes.tyre_x if corner[0] == "L" else -brakes.tyre_x
        part = hub.exterior if exterior else hub.full
        if brakes.atlas is not None:
            want_lod = (
                0
                if exterior
                else (1 if any(s.lod == 1 and id(s) in binding.decals for s in section.subsections) else 0)
            )
        else:
            want_lod = None
        for sub in section.subsections:
            if want_lod is not None and sub.lod != want_lod:
                continue
            route = binding.decals.get(id(sub))
            if route is None:
                continue
            material = binding.installed.materials[decals.PREFIX + route.name]
            pool = section.vertices_for(sub)
            pos, nrm, *_ = carbin.pool_arrays(pool)
            uv = route.uv.reshape(-1, 2)
            clipped = brakes.clips.get(id(sub))
            if clipped is None:
                indices = sub.tri_array().reshape(-1)
                uv_f2 = uv.astype("<f2")
                keys_rec = np.empty(len(indices), dtype=[("i", "<i4"), ("u", "<f2"), ("v", "<f2")])
                keys_rec["i"] = indices
                keys_rec["u"] = uv_f2[:, 0]
                keys_rec["v"] = uv_f2[:, 1]
                _, first, inverse = np.unique(keys_rec, return_index=True, return_inverse=True)
                pick = indices[first]
                # wheel_point without radial or axial tyre scaling, as on the rotor.
                xyz = pos[pick] * (-1, 1, -1) + centre
                normals = nrm[pick] * (-1, 1, -1)
                sky = brakes.skies[id(pool)][pick]
                uv_first = uv[first]
            else:
                ti, bary = clipped.tri_indices, clipped.bary
                xyz_all = np.einsum("mij,mjk->mik", bary, pos[ti]).reshape(-1, 3) * (-1, 1, -1) + centre
                nrm_all = np.einsum("mij,mjk->mik", bary, nrm[ti]).reshape(-1, 3) * (-1, 1, -1)
                nlen = np.linalg.norm(nrm_all, axis=1, keepdims=True)
                nrm_all = np.divide(nrm_all, nlen, out=np.zeros_like(nrm_all), where=nlen > 0)
                sky_all = np.einsum("mij,mj->mi", bary, brakes.skies[id(pool)][ti]).reshape(-1)
                raw_all = encode_vertices_batch(32, xyz_all, uv, uv, nrm_all, panel * len(xyz_all), sky_all)
                verts = np.frombuffer(raw_all, dtype="V32")
                _, first, inverse = np.unique(verts, return_index=True, return_inverse=True)
                raw = verts[first].tobytes()
                draw = builder.add_flat(material, raw, inverse.ravel().tolist())
                lods[0][mask].append(draw)
                lods.setdefault(part, {}).setdefault(mask, []).append(draw)
                continue
            raw = encode_vertices_batch(32, xyz, uv_first, uv_first, normals, panel * len(first), sky)
            draw = builder.add_flat(material, raw, inverse.ravel().tolist())
            lods[0][mask].append(draw)
            lods.setdefault(part, {}).setdefault(mask, []).append(draw)


def settle(stream, full, exterior, report):
    """Follow the actual post-handling wheel table, including retry cache
    hits. The panel matrix rotates around the settled pivot in body space."""
    from dsfforza.convert.forza2dsf.materials import POSITION_SCALE
    from dsfforza.formats import upvh

    node = upvh.child(upvh.child(full, "NONR"), "UPVH")
    points = upvh.parse(upvh.leaf_bytes(stream, node)).vec4s("wheels")
    for vehc in (full, exterior):
        if vehc is None:
            continue
        for target, data, panel, stride in hubs._buffers(stream, vehc):
            if stride != 32:
                continue
            y = np.ndarray(len(panel), "<i2", data, 2, (stride,))
            crushed = np.ndarray(len(panel), "<f2", data, 26, (stride,))
            for item in report.values():
                delta = points[item["wheel"]][1] - item["centre"][1]
                sel = (panel[:, 0] == item["slot"]) & (panel[:, 1] == item["model"])
                y[sel] += round(delta * POSITION_SCALE)
                crushed[sel] = y[sel] / POSITION_SCALE
            target.payload = bytes(data)
