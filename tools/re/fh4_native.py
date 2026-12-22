"""Build a standalone FH4 RX-7 spike. See research/fh4-native.md."""

from __future__ import annotations

import argparse
import ast
import contextlib
import hashlib
import io
import json
import math
import os
import struct
import zipfile
import zlib
from collections import defaultdict
from pathlib import Path
from unittest.mock import patch
from uuid import UUID

import numpy as np
from PIL import Image

from dsfforza import REPO
from dsfforza.build import car_package, dsfcar, gentle, jobpool, port_batch, port_car
from dsfforza.convert import active_aero, cockpit, dsf_materials, paint
from dsfforza.convert import forza_materials as fm
from dsfforza.convert.cockpit import geometry as instruments
from dsfforza.convert.damage import plan as damage_plan
from dsfforza.convert.forza2dsf.car import CarDims, ForzaCar, tyre_centre, tyre_size
from dsfforza.formats import carbin, panel_animation
from dsfforza.formats import forza_gr2 as gr
from dsfforza.formats.chnk import read_chunk, write_chunk

MEDIA = "MAZ_RX7_97"
# ForzaTech-extraction-tools d126767b, scripts/carbin_importer.py, normalized LF.
READER = "edb0636ece7ff59473c637618100561837224c424941d395030145ebefaeec84"


def reader():
    """Use the pinned local Blender importer's data classes without running its scene/UI code."""
    path = REPO / "_ref/ForzaTech-extraction-tools/scripts/carbin_importer.py"
    if not path.is_file():
        raise FileNotFoundError(f"Install ForzaTech-extraction-tools d126767b under _ref, missing {path}")
    source = path.read_text(encoding="utf-8")
    if hashlib.sha256(source.encode()).hexdigest() != READER:
        raise ValueError(f"Need ForzaTech-extraction-tools d126767b at {path}")
    tree = ast.parse(source)
    tree.body = [node for node in tree.body if isinstance(node, ast.ClassDef)]
    # Reference importer settings for Horizon, all seven LOD bits, no Blender materials.
    ns = {
        "io": io,
        "os": os,
        "math": math,
        "struct": struct,
        "UUID": UUID,
        "defaultdict": defaultdict,
        "series": 2,
        "series_is_weak": False,
        "use_materials": False,
        "shader_processor": 0,
        "requested_level_of_detail": 127,
    }
    exec(compile(tree, str(path), "exec"), ns)
    # The importer keeps views into parent BytesIO streams. Keep the backing bytes alive instead.
    ns["BinaryStream"].__getitem__ = lambda self, key: memoryview(self._stream.getvalue())[key]
    return ns


def stock(scene):
    for part in scene.upgradable_parts:
        ids = {u.id for u in part.upgrades.values() if u.is_stock and u.parent_is_stock}
        for item in part.models:
            if ids.intersection(item.upgrade_ids):
                yield item.model
    yield from scene.part_wheels.models


class Library:
    """Resolve reference-reader GAME: paths only inside the supplied media ZIPs."""

    def __init__(self, stack, cars, archive, ns):
        self.ns = ns
        self.index = {}
        self.mount(archive, "cars/" + MEDIA)
        for root, directory in [(cars, "cars/_library"), (cars.parent, "_library")]:
            for name in ("Materials", "Textures", "Shaders"):
                for path in sorted((root / "_library").glob(name + "*.zip")):
                    self.mount(stack.enter_context(zipfile.ZipFile(path)), directory + "/" + name)
        ns["path_resolver"] = self
        ns["open"] = self.open
        ns["MaterialInstance"].deserialize = self.bind(ns)

    def mount(self, z, directory):
        for name in z.namelist():
            path = f"game:/media/{directory}/{name}".lower()
            self.index[path] = z, name

    def resolve(self, path):
        return path.replace("\\", "/").lower()

    def read(self, path):
        archive, member = self.index[self.resolve(path)]
        return archive.read(member)

    def open(self, path, *_args):
        return io.BytesIO(self.read(path))

    @staticmethod
    def bind(ns):
        def load(instance, blob):
            instance.name = blob.metadata[ns["Tag"].Name].read_string()
            instance.params = ns["MaterialSystemObject"]()
            instance.params.deserialize(blob.stream)

        return load

    def model(self, data):
        model = self.ns["Modelbin"]()
        self.ns["s"] = self.ns["BinaryStream"](data)
        model.deserialize(self.ns["s"])
        return model


# Single-car inputs for the experiment. The previous RX-7 conversion chose
# vanilla Pontiac Solstice GXP (research/fh4-native.md). Both builds use it.
HOST = 278
SPOOL = 1
# The same model's Data_Car front and rear tyre fields, entered explicitly
# because CarScene references the rim but does not include its stock sizes.
WIDTH, ASPECT, RIM = 225, 50, 16


def palette(data):
    if data[:6] != b"burG\x01\x01" or data[20:26] != b"LCNM\x01\x01":
        raise ValueError("Expected ManufacturerColors v1.1")
    s = io.BytesIO(data)
    if len(data) < 32:
        raise ValueError("Truncated ManufacturerColors header")
    pos = struct.unpack_from("<I", data, 28)[0]
    if not 32 <= pos < len(data):
        raise ValueError("Bad ManufacturerColors offset")
    s.seek(pos)
    colours = []
    for seq in range(s.read(1)[0]):
        record = s.read(18)
        if len(record) != 18:
            raise ValueError("Truncated manufacturer colour")
        flag, group, r, g, b, length = struct.unpack("<BI3fB", record)
        if not all(0 <= c <= 1 for c in (r, g, b)):
            raise ValueError("Bad manufacturer RGB")
        ref = s.read(length).decode("ascii").lower()
        if len(ref) != length or not ref.endswith(".materialbin") or flag != 1 or group != 29:
            raise ValueError(f"Unexpected colour {ref}")
        colours.append(paint.ForzaColour(seq, tuple(round(c * 255) for c in (r, g, b)), "metallic" in ref, ""))
    if s.read() or not colours:
        raise ValueError("Unread or missing colours")
    return colours


# Geometry groups for this scene. Main and driver-eye meshes come from the same car.
CABIN = {"CenterConsole", "Dash", "Details", "Floor", "Gauges", "Pillar", "Seats", "CenterStack", "InteriorLOD"}
PANELS = {
    "bumperf": "bumperFa",
    "bumperr": "bumperRa",
    "hood": "hooda",
    "hoodliner": "hooda",
    "headlightl": "headlightL",
    "headlightr": "headlightR",
    "glasslhl": "headlightL",
    "glassrhl": "headlightR",
    "trunk": "trunk",
    "trunkliner": "trunk",
    "wingmirrorl": "mirrorL",
    "wingmirrorr": "mirrorR",
    "glassf": "glassF",
    "glassr": "glassR",
    "glasslf": "glassLF",
    "glassrf": "glassRF",
    "steeringwheel": "steering_wheel",
    "exhaustr": "exhaust",
    "exhaustl": "exhaust",
}


def section_name(kind, part):
    if kind in ("Wheels", "TireCompound", "Brakes"):
        return "wheel"
    if part in PANELS:
        return PANELS[part]
    if kind in CABIN or part.startswith("doorcard"):
        return "interior"
    if kind == "BumperF":
        return "bumperFa"
    if kind == "BumperR" and part != "trunkbay":
        return "bumperRa"
    if kind == "SecondaryLights":
        return "taillight"
    return "body"


# FH4 material names in the RX-7 stock scene to DSF converter semantics.
ROLES = {
    "carpaint": "body_fh4",
    "mirrorleft": "mirrorLeft",
    "mirrorright": "mirrorRight",
    "mirror_center": "mirrorMiddle",
    "chrome": "chrome",
    "gls_window": "window",
    "gls_winddow": "window",
    "gls_windsheild": "window",
    "red_glass": "detail_glass_red",
    "amber_glass": "detail_glass_amber",
    "clear_glass": "detail_glass_clear",
    "clearglass": "detail_glass_clear",
    "brakelights": "tail_light",
    "turn_signal": "indicator_left",
    "reverse_lights": "reverse_light",
    "turnl": "indicator_left",
    "turnsignal": "indicator_left",
    "hl": "oldhead",
    "drl": "drlwhite",
    "driving_lights": "tail_light",
    "plate_light": "white_brake",
    "gls_sealedbeam_014": "glass",
    "gls_ridgesch1_003": "glass",
    "gls_patternch1_003": "glass",
    "gls_sealedbeam_014_custom": "glass",
    "gls_limotint": "black_glass",
    "blackglass": "black_glass",
    "gayge_001": "gauge_emissive",
}


def role(kind, part, mat):
    name = mat.name.lower().split("|")[0]
    if kind == "TireCompound":
        return "tire"
    if kind == "Brakes":
        return "inner_rim"
    if kind == "Wheels":
        return "rim" if name == "wheel_emblem" else name
    if name in ART and name != "gayge_001":
        return "cockpit_badge"
    if kind == "PrimaryLights" and name == "gls_sealedbeam_014":
        return "oldhead"
    if name in {"gls_clear", "backfacinggeo"}:
        return None
    if name == "gls_winddow" and part == "glassf":
        return "frontwindow"
    if name == "turn_signal" and part.endswith("r"):
        return "indicator_right"
    return ROLES.get(name, "interior" if section_name(kind, part) in ("interior", "steering_wheel") else "dsf_trim_art")


def swatch(ns, mat):
    keys = ns["ShaderParameterName"]
    params = mat.params.parameters
    # Named diffuse constants from the reference reader, then the glass tint.
    for k in (
        keys.DiffuseColorAColorParam,
        keys.ColorColorParam,
        keys.ColorGroupColorParam,
        keys.DiffuseColorGroupColorParam,
        keys.DiffuseColorColorParam,
        keys.UniqueBaseColorColorParam,
        keys.PaintColorGroupColorParam,
        keys.PaintColorColorParam,
        421910975,  # RX-7 red_glass and amber_glass RGBA
        3272132913,  # RX-7 turn_signal and wheel_emblem RGBA
    ):
        if k in params:
            return tuple(round(paint.linear_to_srgb(x) * 255) for x in params[k].value[:3])
    return None


# FH4 RX-7 int_gauges / int_symbols diffuse and int_ch1_normdiffuseopacity mask hashes.
# Sheet layout is internal. Leave the bottom 256 rows for solid swatches.
DIFFUSE = 2165207588
OPACITY = 1770825295
SIZE = 2048
ART = {
    "gayge_001": (DIFFUSE, 0, 0, 2048, 1024),
    "symbols": (DIFFUSE, 0, 1024, 768, 768),
    "symbols_embossed": (OPACITY, 768, 1024, 512, 512),
    "leather_embossedch1_001": (OPACITY, 768, 1536, 512, 128),
    "int_symbolscustom_001": (OPACITY, 1280, 1024, 256, 256),
    "rivet_003": (OPACITY, 1280, 1280, 256, 256),
}


class Sheets:
    """In-memory diffuse textures, kept out of the disc cache."""

    def __init__(self, ns):
        self.ns = ns
        self.cells = {}
        self.images = {}
        self.logo = None
        self.unresolved = set()

    def texture(self, path):
        dds = self.ns["Texture"].from_path(path)
        return Image.open(io.BytesIO(dds.buffer))

    def uv(self, mat, model, start, count):
        name = mat.name.lower().split("|")[0]
        params = mat.params.parameters
        if name == "wheel_emblem" and self.logo is None:
            self.logo = self.texture(params[OPACITY].path).convert("L")
        if name in ART:
            key, x, y, w, h = ART[name]
            if name not in self.images:
                src = self.texture(params[key].path)
                im = src.convert("RGBA")
                if key == OPACITY:
                    im = Image.new("RGBA", src.size, "white")
                    im.putalpha(src.convert("L"))
                self.images[name] = im.resize((w, h), Image.Resampling.LANCZOS)
            return [((x + u * w) / SIZE, (y + (1 - v) * h) / SIZE) for u, v in model.uvs[0][start : start + count]]
        rgb = swatch(self.ns, mat)
        if rgb is None:
            self.unresolved.add(name)
            rgb = (255, 255, 255)
        k = self.cells.setdefault(rgb, len(self.cells))
        if k >= 128:
            raise ValueError("too many source swatches")
        return [((k % 16 + 0.5) / 16, (k // 16 + 56.5) / 64)] * count

    def finish(self):
        self.sheet = Image.new("RGBA", (SIZE, SIZE))
        for name, im in self.images.items():
            self.sheet.paste(im, ART[name][1:3])
        for rgb, i in self.cells.items():
            x, y = i % 16 * SIZE // 16, (56 + i // 16) * SIZE // 64
            self.sheet.paste((*rgb, 255), (x, y, x + SIZE // 16, y + SIZE // 64))
        self.raw = self.sheet.tobytes()
        print("Unresolved swatches:", sorted(self.unresolved))

    def get(self, cache, family):
        if family not in cache._cache:
            cache._cache[family] = (
                self.sheet.width,
                self.sheet.height,
                self.raw if cache.read_only else bytearray(self.raw),
            )
        return cache._cache[family]


def decode(model, mesh, shift=0):
    _, faces, points, normals, start, _ = model.process_mesh(mesh)
    if np.shape(points) != (len(points), 3) or np.shape(normals) != np.shape(points) or not len(points):
        raise ValueError(f"Invalid positions or normals in {mesh.name}")
    if np.shape(faces) != (len(faces), 3) or not len(faces):
        raise ValueError(f"Invalid triangles in {mesh.name}")
    xyz = np.asarray(points, dtype=float)[:, [0, 2, 1]] * (-1, 1, 1)
    nrm = np.asarray(normals)[:, [0, 2, 1]] * (-1, 1, 1)
    xyz[:, 0] += shift
    indices = np.asarray(faces, dtype=np.int64)
    if not np.isfinite(xyz).all() or not np.isfinite(nrm).all() or indices.min() < 0 or indices.max() >= len(points):
        raise ValueError(mesh.name)
    return xyz, nrm, start, indices.ravel()


def add(sections, name, lod, tech, vertices, indices):
    zero = (0.0, 0.0, 0.0)
    sec = sections.setdefault(name, carbin.Section(name, zero, zero, zero))
    pool = sec.lod_vertices if lod else sec.lod0_vertices
    sub = carbin.SubSection(tech, lod, 4, (0.0, 1.0, 0.0, 1.0) * 2, (indices + len(pool)).tolist())
    pool.extend(vertices)
    sec.subsections.append(sub)


def models(lib, scene, cars):
    for md in stock(scene):
        if not md.draw_groups & 1 or md.type in ("InteriorWindows", "ControlArm", "Plate"):
            continue
        if md.type == "Wheels" and md.bone_name != "spindleLF":
            continue
        model = lib.model(lib.read(md.path))
        if md.type == "Wheels":
            model.set_weights(((RIM - 10) / 14, (1 - WIDTH / 1000) / 0.9), 1)
        elif md.bone_name != "<root>":
            raise ValueError(md.bone_name)
        yield md.type, model, md.levels_of_detail, -WIDTH / 2000 if md.type == "Wheels" else 0
    # Supplied FH4 standard tyre library. Morph basis in the reference TireCompound reader.
    with zipfile.ZipFile(cars / "_library/scene/tires/tire_c.zip") as z:
        model = lib.model(z.read("tireL_c.modelbin"))
        model.set_weights(((WIDTH * ASPECT / 100 - 225 + RIM * 12.7) / 275, (RIM - 10) / 14, 0, 0, 0), WIDTH / 1000)
        yield "TireCompound", model, 127, -WIDTH / 2000
    lf = next(m for m in scene.part_wheels.models if m.bone_name == "spindleLF")
    for md in scene.part_brakes.models:
        if md.bone_name == "spindleLF" and "rotor" in md.path:
            yield (
                "Brakes",
                lib.model(lib.read(md.path)),
                md.levels_of_detail,
                md.transform[3][0] - lf.transform[3][0] - WIDTH / 2000,
            )


def dimensions(scene, wheel):
    p = {m.bone_name: m.transform[3] for m in scene.part_wheels.models}
    front, rear = p["spindleLF"], p["spindleLR"]
    radius, width = tyre_size(wheel)
    return CarDims(
        front[2] - rear[2],
        -(front[2] + rear[2]) / 2,
        p["spindleRF"][0] - front[0],
        radius,
        width,
        "FH4 spindle transforms",
        radius - front[1],
        p["spindleRR"][0] - rear[0],
        tyre_centre(wheel),
    )


class ClipData(gr._Data):
    """FH4 RX-7 writes uncompressed LE64 sections. Reuse the typed curve reader."""

    def __init__(self, blob):
        if len(blob) < 456 or blob[:16] != bytes.fromhex("e59b495e6f631f141e13eba990beedc4"):
            raise ValueError("expected LE64 GR2")
        version, length, crc, table, count, _, _, section, offset, tag = struct.unpack_from("<10I", blob, 32)
        if (
            (version, table, count, section, offset, tag) != (7, 72, 8, 0, 0, 0x80000039)
            or len(blob) != length
            or zlib.crc32(blob[104:]) != crc
        ):
            raise ValueError("unexpected FH4 GR2 header")
        codec, pos, n, size, _, _, _, reloc, num = struct.unpack_from("<9I", blob, 104)
        if codec or n != size or pos + n > length or reloc + num * 12 > length:
            raise ValueError("bad raw GR2 section")
        self.data = blob[pos : pos + n]
        self.links = {}
        for src, target, dest in struct.iter_unpack("<III", blob[reloc : reloc + 12 * num]):
            if src + 8 > size or src in self.links or target not in (0, 6):
                raise ValueError("bad relocation")
            self.links[src] = target, dest


def motion(z, name, bone):
    data = ClipData(z.read("Animations/" + name + ".gr2"))
    (animation,) = data.refs(120)
    duration, _step = data.read(animation + 8, "ff")
    tracks = [b for pos in data.refs(animation + 20) for b in data.array(pos + 20, 60) if data.name(b) == bone]
    (base,) = tracks
    track = gr.Track(*(gr._curve(data, data.ptr(base + off), dim) for off, dim in ((20, 4), (36, 3), (52, 9))))
    return duration, track, data.basis()


def pivot(model, mesh):
    x, y, z, _ = model.skeleton.bones[mesh.bone_index].transform[3]
    return (x, y, -z)


def popups(z, pivots):
    tracks = {}
    for side in ("L", "R"):
        name = "headlight" + side
        seconds, track, basis = motion(z, name + "_open", "boneHeadlight" + side)
        origin = track.matrix(0)
        inv = np.linalg.inv(origin)
        rot = []
        disp = []
        ticks = round(seconds * active_aero._TICKS)
        if ticks <= 0:
            raise ValueError("Expected a positive headlamp clip duration")
        for i in range(ticks + 1):
            t = i / active_aero._TICKS
            pose = track.matrix(seconds * i / ticks)
            if not np.array_equal(origin[:3, 3], pose[:3, 3]):
                raise ValueError("moving lamp hinge")
            matrix = basis @ pose @ inv @ basis
            rv = active_aero._rotvec(matrix)
            if rv is None:
                raise ValueError("lamp rotation")
            disp.append(panel_animation.Key(0.0, 0.0, 0.0, t))
            rot.append(panel_animation.Key(*rv, t) if i else disp[-1])
        tracks[name] = (
            pivots[name],
            panel_animation.Track(panel_animation.POPUP_HEADLAMP, tuple(disp), tuple(rot), active_aero._ZERO_TAIL),
        )
    return tracks


def groups(tracks, _body, place, _donor):
    return tuple(
        active_aero.PanelGroup((name,), place.point(hinge), (track,), owner_role=37, reuse_owner=False)
        for name, (hinge, track) in tracks.items()
    )


def gauges(z, pivots, cabin):
    # Dial endpoints from the RX-7 gauge face artwork. Source units km/h and x1000 RPM.
    for family, file, limit in [("speed", "speedometer", 180 / 1.609344), ("tach", "tachometer", 9000.0)]:
        _, track, _ = motion(z, file, "bone" + family.title())
        first, last = track.orientation.controls[[0, -1]]
        # Preserve quaternion hemisphere continuity for sweeps beyond 180 degrees.
        sweep = math.degrees(2 * math.acos(float(first @ last)))
        if last[2] >= 0:
            raise ValueError("unexpected needle direction")
        g = instruments.Gauge(family, pivots[family], (0.0, 0.0, -1.0), sweep, cabin[family + "_min"])
        cal = instruments.calibrate_gauge(g, None, limit)
        cal.source = "FH4 GR2 sweep and printed dial endpoints"
        yield family, (g, cal)


def read_car(cars, folder):
    ns = reader()
    sheets = Sheets(ns)
    sections = {}
    cabin = {}
    pivots = {}
    with contextlib.ExitStack() as stack:
        z = stack.enter_context(zipfile.ZipFile(cars / (MEDIA + ".zip")))
        scene = ns["CarScene"]()
        stream = ns["BinaryStream"](z.read(MEDIA + ".carbin"))
        scene.deserialize(stream)
        if scene.media_name.upper() != MEDIA or scene.ordinal != 424 or stream.read():
            raise ValueError("Expected the FH4 1997 Mazda RX-7 scene")
        colours = palette(z.read("ManufacturerColors.bin"))
        lib = Library(stack, cars, z, ns)
        for kind, model, mask, shift in models(lib, scene, cars):
            for mesh in model.meshes:
                if (
                    not mesh.render_pass & 16
                    or mesh.material_id < 0
                    or (kind in ("Wheels", "TireCompound") and mesh.render_pass & 4)
                ):
                    continue
                part = mesh.name.split("_")[0].lower()
                mat = model.materials[mesh.material_id]
                name = section_name(kind, part)
                tech = role(kind, part, mat)
                if not tech or tech.startswith("blur"):
                    continue
                # Exterior slot 1 is FH4 LOD0. The others use matching numbered coarser LODs.
                lods = [
                    lod for lod in (1, 2, 3, 4, 5) if mesh.levels_of_detail & mask & (2 << (0 if lod == 1 else lod))
                ]
                if not lods:
                    continue
                xyz, nrm, start, indices = decode(model, mesh, shift)
                uv = sheets.uv(mat, model, start, len(xyz))
                vertices = [
                    carbin.Vertex(tuple(p), u, u, tuple(n))
                    for p, n, u in zip(xyz.tolist(), nrm.tolist(), uv, strict=True)
                ]
                for lod in lods:
                    add(sections, name, lod, tech, vertices, indices)
                if 1 in lods and part in ("tach", "speed"):
                    pivots[part] = pivot(model, mesh)
                    add(cabin, part + "_min", 0, tech, vertices, indices)
                    continue
                if 1 in lods and kind == "PrimaryLights":
                    pivots[name] = pivot(model, mesh)
                if 1 in lods and name in (
                    "interior",
                    "steering_wheel",
                    "hooda",
                    "mirrorL",
                    "mirrorR",
                    "headlightL",
                    "headlightR",
                ):
                    add(cabin, name, 0, tech, vertices, indices)
        tracks = popups(z, pivots)
        dials = dict(gauges(z, pivots, cabin))
    sheets.finish()
    wheel = [sections.pop("wheel")]
    body = list(sections.values())
    car = ForzaCar(MEDIA, folder, body + wheel, body, wheel)
    return car, dimensions(scene, wheel), list(cabin.values()), sheets, colours, tracks, dials


def run(cars, out):
    out.mkdir(parents=True, exist_ok=False)
    work = out / "work"
    work.mkdir()
    folder = out / MEDIA
    folder.mkdir()
    car, dims, cabin, sheets, colours, tracks, dials = read_car(cars, folder)
    print(dims, colours)
    print({s.name: sum(len(m.indices) // 3 for m in s.subsections if m.lod == 1) for s in car.sections})
    dsf = REPO / "out/vanilla/Install/dngvehicles.sp"
    dest = out / "dngvehicles.sp"
    args = port_car.build_parser().parse_args(
        [
            "--dsf",
            str(dsf),
            "--out",
            str(dest),
            "--car",
            MEDIA,
            "--vehicle-buffer",
            "--no-handling",
            "--no-forza-sound",
            "--damage",
            "hull",
            "--glass-links",
        ]
    )
    chunk = work / (MEDIA + ".chnk")
    with dsf.open("rb") as stream:
        root = read_chunk(stream, 0)
        entries = root.entries
        limits = port_car.build_limits(stream, entries, args)
        fit = cockpit.fit
        install = paint.install

        def read_sheet(cache, family):
            return sheets.get(cache, family)

        def install_palette(stream, full, _colours, **kwargs):
            return install(stream, full, colours, **kwargs)

        def fit_native(*args, **kwargs):
            cf = fit(*args, **kwargs)
            for family, (g, cal) in dials.items():
                cf.gauges[family] = g
                cf.calibration[family] = cal
            return cf

        with (
            patch.object(active_aero, "all_groups", groups),
            patch.object(
                damage_plan, "headlight_articulated", return_value=set(tracks) == {"headlightL", "headlightR"}
            ),
            patch.object(cockpit, "fit", fit_native),
            patch.object(cockpit, "load_cockpit", return_value=cabin),
            patch.object(fm.AtlasCache, "get", read_sheet),
            patch.object(paint, "install", install_palette),
            patch.object(paint, "find_gamedb", return_value=None),
            patch.object(dsf_materials.Texturing, "wheel_texture", return_value=True),
        ):
            clones, report = port_car.build_car(
                stream, entries, HOST, SPOOL, car, dims, args, *limits, print, game="FH4", animation=tracks
            )
        report["fh4"] = {
            "unresolved_swatches": sorted(sheets.unresolved),
            "dial_sweeps": {k: g.sweep_deg for k, (g, _) in dials.items()},
            "lamp_hinges": {k: p for k, (p, _) in tracks.items()},
        }
        if "fallback" in report["damage"]["independent_panels"] or report["paint"]["installed"] != len(colours):
            raise ValueError("Incomplete panel or palette conversion")
        (out / "report.json").write_text(json.dumps(report, indent=2, default=str))
        with chunk.open("wb") as handle:
            write_chunk(handle, stream, clones, root.version)
        port_car.clone_vehicle.register_clones(stream, entries, clones, HOST, SPOOL)
        memo = {}
        version = port_car.vehicle_spool.output_version(entries, memo, merged=True)
        with dest.open("wb") as handle:
            write_chunk(handle, stream, entries, version, memo)
    ok, text = port_car.run_lint(dest, SPOOL, dsf, HOST)
    print(text)
    if not ok:
        raise ValueError("Archive lint failed")
    (out / "dngvehicles.lua").write_text(
        port_car.lua_snippet(
            {
                "archive": "dngvehicles.sp",
                "cars": [
                    {
                        "host": HOST,
                        "spool_id": SPOOL,
                        "media": MEDIA,
                        "name": "1997 Mazda RX-7",
                        "make": "Mazda",
                        "model": "RX-7",
                        "year": 1997,
                        "game": "FH4",
                    }
                ],
            }
        )
    )
    return chunk, dsf, sheets.logo


def images(out, logo, backdrop):
    from dsfforza.game import gui_assets as gui

    rgba = Image.new("RGBA", logo.size, "white")
    rgba.putalpha(logo)
    badge = gui.Image(*logo.size, rgba.tobytes()).fit(*gui.BADGE_BOX)
    plate = gui.nameplate("RX-7")
    scene = gui.render_car(out / "dngvehicles.sp", SPOOL)
    picture = gui.finish_picture(scene, badge, plate, backdrop, None, out / "garage.png")
    return {
        dsfcar.PICTURE: picture,
        dsfcar.BADGE: dsfcar._png_bytes(badge),
        dsfcar.PLATE: dsfcar._png_bytes(plate),
        dsfcar.EMBLEM: gui.picture_dds(gui.forza_emblem_image(badge)),
    }


def package(chunk, dsf, out, logo, backdrop):
    model_id, raw = car_package.make_bytes(chunk, None, HOST, dsf)
    key = dsfcar.key_of("FH4", MEDIA)
    manifest = {
        "format": dsfcar.FORMAT,
        "format_version": dsfcar.FORMAT_VERSION,
        "key": key,
        "version": 1,
        "source": {"game": "FH4", "media": MEDIA},
        "car": {"model_id": model_id, "host": HOST},
        "names": {"display": "1997 Mazda RX-7", "make": "Mazda", "model": "RX-7", "year": 1997, "maker_group": "Mazda"},
        "requires": [*dsfcar.PIPELINE_REQUIRES, *dsfcar.shader_requirements(raw)],
    }
    path = out / "packages" / (key + ".dsfcar")
    dsfcar.write(path, manifest, raw, images(out, logo, backdrop))
    errors = dsfcar.validate(path)
    if errors:
        raise ValueError(errors)
    print(path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cars", type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    gentle.set_idle()
    with jobpool.acquire("FH4 RX-7", port_batch.WORKER_RAM):
        chunk, dsf, logo = run(args.cars, args.out)
    from dsfforza.game import gui_assets as gui

    # Backdrop recovery takes its own slot. Its cache is local to this worktree.
    backdrop, _ = gui.vanilla_backdrop_with_coverage(
        jobs=1, cache_dir=REPO / "out" / "fh4-gui-cache", fill_unknown=True
    )
    with jobpool.acquire("FH4 garage", port_batch.WORKER_RAM):
        package(chunk, dsf, args.out, logo, backdrop)


if __name__ == "__main__":
    main()
