"""Stock Forza brake calipers. Each corner has its own already clocked LOD0 mesh.

See research/wheels.md, "Non-spinning calipers". Rotor and wheel fitting are
independent of these files. In particular there is no mirrored fallback for a
missing corner and no generic upgrade brake on a stock drum.
"""

from __future__ import annotations

import json
import sqlite3
import struct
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


def _drawn_subsections(section: carbin.Section):
    # The source shadow passes do not produce a colour draw. Check the
    # same set before allocating an upright and before binding materials.
    for sub in section.subsections:
        if sub.material in {"ghost", "geoShadowBrake", "shadowMap", "SMask", "dropShadowBrake"}:
            continue
        if sub.lod == 0 and len(sub.tri_array()):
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
class Brakes:
    sections: dict[str, carbin.Section]
    mounts: dict[str, hubs.Hub]
    centres: dict[str, tuple[float, float, float]]
    tyre_x: float
    rgb: int | None
    skies: dict[int, np.ndarray] = field(default_factory=dict)

    def report(self):
        return {key: {**asdict(mount), "centre": self.centres[key]} for key, mount in self.mounts.items()}


def prepare(stream, full, exterior, interior, car, opts, seed, front, rear, tyre_x) -> Brakes | None:
    """Use the same axle centres as patch_hubs, before handling settles the car."""
    from dsfforza.convert.forza2dsf.wheels import _rotor_triangles

    if not opts.textures or not opts.brake_calipers or opts.brake_rotors in (False, "none") or opts.skip_full:
        return None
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


def restore_artwork(full, report, original, baseline, check, log):
    """Keep the stock build's mip levels. The two fresh conversions have
    identical source families, apart from the caliper. If the ordinary fit
    saved a caliper mip at another family's expense, redo that choice here
    with only the caliper eligible. Leave a failed trial to the caller."""
    from dsfforza.convert import decals

    data, stock = report["decals"], baseline["decals"]
    before, after = stock.get("mips_skipped", {}), data.setdefault("mips_skipped", {})
    restore = [k for k, n in after.items() if k != FAMILY and n > before.get(k, 0)]
    if not restore:
        return
    old, new = _textures(original, stock), _textures(full, data)
    for family in restore:
        if family not in old or family not in new or data["uids"][family] != stock["uids"][family]:
            return
        new[family].payload = old[family].payload
        data["bytes"][family] = stock["bytes"][family]
        if family in before:
            after[family] = before[family]
        else:
            del after[family]
    trial = {"uids": {FAMILY: data["uids"][FAMILY]}, "bytes": data["bytes"]}
    decals.fit(full, trial, check, log)
    if skipped := trial.get("mips_skipped", {}).get(FAMILY):
        after[FAMILY] = after.get(FAMILY, 0) + skipped


def plan(artwork, folder: Path, brakes: Brakes) -> None:
    """Contribute the stock LOD0 RGBA to the native decal material pass.
    The pixel shader evaluates the tint and the scale. Keep the source alpha.
    """
    from dsfforza.convert import decals

    path = fm.texture_path(folder, fm.NODAMAGE, lod0=True)
    w, h, rgba = fm.AtlasCache(folder, lod0=True).get(fm.NODAMAGE)
    settings = fm.shader_settings(folder)
    routes = {}
    for section in brakes.sections.values():
        for sub in _drawn_subsections(section):
            # FH1 0x82da05e8..0698 and FM4's matching remapper: the section
            # selects caliper even on "misc"/"badge". Only brake_badge keeps
            # its own colour pass, with alpha clip.
            tech = "brake_badge" if sub.material == "brake_badge" else "caliper"
            uv = decals.source_uv(section, sub)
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
        artwork.textures[FAMILY] = decals.pack(path, image, list(routes.values()))
        artwork.routes.update(routes)


def _hits(triangles, origins, directions):
    """Same single-sided intersection and near cut as vertices.body_sky."""
    from dsfforza import _accel

    if not len(triangles) or not len(origins):
        return np.zeros(len(origins), dtype=bool)
    bvh = _accel.body_sky_bvh_create(triangles)
    if bvh is not None:
        with bvh:
            # ray_hits uses > where the body bake uses >=.
            near = np.nextafter(vertices._BODY_SKY_T_MIN, 0.0)
            hit = bvh.ray_hits(origins, directions, t_min=near, two_sided=False)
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


def _sky(points, normals, fixed, spinning, *, rays=vertices.BODY_SKY_RAYS):
    """Cosine sky integral at a stationary upright, averaged over wheel angle.

    Keep the horizon, arch and brake fixed. Only surviving rays enter the
    spinning wheel's frame. See research/wheels.md, "Caliper sky".
    """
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
    clear = ~_hits(fixed, origins, directions)
    # Van der Corput's base-2 radical inverse supplies a third coordinate
    # independent of the Fibonacci hemisphere's radius and azimuth.
    bits = (rays - 1).bit_length()
    phase = np.array([int(f"{k:0{bits}b}"[::-1], 2) for k in range(rays)]) * (2 * np.pi / (1 << bits))
    angle = phase[j[clear]]
    blocked = _hits(spinning, _turn(origins[clear], angle), _turn(directions[clear], angle))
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


def bake(brakes, axle, arches, sections, lod, fit):
    spinning = _wheel_triangles(sections, lod, fit)
    corners = {"front": ("LF", "RF"), "rear": ("LR", "RR"), "both": ("LF", "RF", "LR", "RR")}
    for corner, arch in zip(corners[axle], arches.frames(), strict=True):
        if corner not in brakes.mounts:
            continue
        section = brakes.sections[corner]
        # WheelArches.frames turns the right hub back about Y. In both
        # frames +X is outboard and the tyre centre is the origin.
        sign = -1 if corner[0] == "L" else 1
        turn = (sign, 1, sign)
        pools, fixed = {}, [arch]
        for sub in _drawn_subsections(section):
            pool = section.vertices_for(sub)
            if id(pool) not in pools:
                pos, nrm, *_ = carbin.pool_arrays(pool)
                pools[id(pool)] = (pos * turn + (brakes.tyre_x, 0, 0), nrm * turn)
            fixed.append(pools[id(pool)][0][sub.tri_array()])
        triangles = np.concatenate(fixed)
        for key, (points, normals) in pools.items():
            brakes.skies[key] = _sky(points, normals, triangles, spinning)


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
        for sub in section.subsections:
            route = binding.decals.get(id(sub))
            if route is None:
                continue
            material = binding.installed.materials[decals.PREFIX + route.name]
            pool = section.vertices_for(sub)
            indices = sub.tri_array().reshape(-1)
            uv = route.uv.reshape(-1, 2)
            uv_f2 = uv.astype("<f2")
            keys_rec = np.empty(len(indices), dtype=[("i", "<i4"), ("u", "<f2"), ("v", "<f2")])
            keys_rec["i"] = indices
            keys_rec["u"] = uv_f2[:, 0]
            keys_rec["v"] = uv_f2[:, 1]
            _, first, inverse = np.unique(keys_rec, return_index=True, return_inverse=True)
            pick = indices[first]
            pos, nrm, *_ = carbin.pool_arrays(pool)
            # wheel_point without radial or axial tyre scaling, as on the rotor.
            xyz = pos[pick] * (-1, 1, -1) + centre
            normals = nrm[pick] * (-1, 1, -1)
            sky = brakes.skies[id(pool)][pick]
            raw = encode_vertices_batch(32, xyz, uv[first], uv[first], normals, panel * len(first), sky)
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
