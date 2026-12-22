"""Read stock FH4 car scenes, shared materials, meshes and animation clips."""

from __future__ import annotations

import ast
import contextlib
import hashlib
import io
import math
import os
import struct
import zipfile
import zlib
from collections import defaultdict
from dataclasses import dataclass
from functools import partial
from uuid import UUID

import numpy as np
from PIL import Image

from dsfforza import REPO
from dsfforza.convert import active_aero, paint
from dsfforza.convert.cockpit import geometry as instruments
from dsfforza.convert.forza2dsf.car import CarDims, ForzaCar, SceneInputs, tyre_centre, tyre_size
from dsfforza.formats import carbin, panel_animation
from dsfforza.formats import forza_gr2 as gr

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
    # CarScene also has fixed parts. Some cars keep the entire platform here.
    for part in scene.parts:
        if part is not scene.part_wheels and part is not scene.part_brakes:
            yield from part.models
    for part in scene.upgradable_parts:
        ids = {u.id for u in part.upgrades.values() if u.is_stock and u.parent_is_stock}
        for item in part.models:
            if ids.intersection(item.upgrade_ids):
                yield item.model
    yield from scene.part_wheels.models


class Library:
    """Resolve reference-reader GAME: paths only inside the supplied media ZIPs."""

    def __init__(self, stack, cars, archive, ns, media):
        self.ns = ns
        self.index = {}
        self.mount(archive, "cars/" + media)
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


@dataclass(frozen=True)
class Spec:
    media: str
    ordinal: int
    make: str
    model: str
    year: int
    host: int
    tyre: tuple[int, int, int]
    tyre_model: str
    provenance: str
    speed_kmh: float | None
    tach_rpm: float | None

    @property
    def display(self):
        return f"{self.year} {self.make} {self.model}"


def scene_file(ns, z, media):
    scene = ns["CarScene"]()
    stream = ns["BinaryStream"](z.read(member(z, media + ".carbin")))
    scene.deserialize(stream)
    if scene.media_name.casefold() != media.casefold() or stream.read():
        raise ValueError(f"{media}: inconsistent FH4 CarScene")
    return scene


def member(z, name):
    matches = [x for x in z.namelist() if x.casefold() == name.casefold()]
    if len(matches) != 1:
        raise ValueError(f"{z.filename}: expected one {name}")
    return matches[0]


def palette(data):
    """Every surveyed finish has one group 29, sometimes after other layers."""
    if data[:6] != b"burG\x01\x01" or data[20:26] != b"LCNM\x01\x01":
        raise ValueError("Expected ManufacturerColors v1.1")
    if len(data) < 44:
        raise ValueError("Truncated ManufacturerColors header")
    pos, size, raw = struct.unpack_from("<III", data, 32)
    if pos != 44 or not size or size != raw or len(data) != ((pos + size + 3) & ~3) or any(data[pos + size :]):
        raise ValueError("Bad ManufacturerColors payload")
    s = io.BytesIO(data[pos : pos + size])
    colours = []
    for seq in range(s.read(1)[0]):
        layers = s.read(1)
        if not layers or not layers[0]:
            raise ValueError("Missing primary colour")
        primary = []
        for _ in range(layers[0]):
            record = s.read(17)
            if len(record) != 17:
                raise ValueError("Truncated manufacturer colour")
            group, r, g, b, length = struct.unpack("<I3fB", record)
            ref = s.read(length).decode("ascii").lower()
            if len(ref) != length or not ref.endswith(".materialbin"):
                raise ValueError(f"Unexpected colour {ref}")
            if group != 29:
                continue
            if not all(0 <= c <= 1 for c in (r, g, b)):
                raise ValueError("Bad primary colour")
            primary.append(paint.ForzaColour(seq, tuple(round(c * 255) for c in (r, g, b)), "metallic" in ref, ""))
        if len(primary) != 1:
            raise ValueError("Expected one group 29 per finish")
        colours.extend(primary)
    if s.read():
        raise ValueError("Unread manufacturer colours")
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


PART_TYPES = {
    k.casefold(): k
    for k in CABIN
    | {
        "PrimaryLights",
        "SecondaryLights",
        "TireCompound",
        "Wheels",
        "Brakes",
        "BumperF",
        "BumperR",
        "ControlArm",
        "InteriorWindows",
        "Plate",
    }
}
PART_TYPES.update({"plates": "Plate", "seat": "Seats", "interior": "InteriorLOD"})


def part_type(name):
    return PART_TYPES.get(name.casefold(), name)


def section_name(kind, part):
    kind = part_type(kind)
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
    "turnr": "indicator_right",
    "reverse": "reverse_light",
    "brake_and_headlight": "drlbrakered",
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


# Functions explicitly named in FH4 lighting shader instances. CHMSL is the
# centre high-mounted stop lamp. Unlabelled material slots remain unclassified.
REAR_FUNCTIONS = {
    "(daytbra)": "drlbrakered",
    "(dayt)": "drlred",
    "(reverse)": "reverse_light",
    "_headbr": "drlbrakered",
    "_br": "tail_light",
    "_re": "reverse_light",
}


def lamp_role(kind, part, name, shader):
    if kind == "PrimaryLights":
        if name == "gls_sealedbeam_014":
            return "oldhead"
        if shader.startswith("lighting_") and (
            part in {"headlightlbulbs", "headlightrbulbs"} or name.endswith(("_head", "(headlight)"))
        ):
            return "oldhead"
    if kind != "SecondaryLights":
        return None
    if "bulbs" in part:
        if name.endswith("_custom_brake"):
            return "tail_light"
        if name.endswith("_custom_reverse"):
            return "reverse_light"
    if shader.startswith("lighting_"):
        if part == "taillightchmsl":
            return "tail_light"
        if name == "turn" and part.endswith(("l", "r")):
            return "indicator_right" if part.endswith("r") else "indicator_left"
        return next((role for suffix, role in REAR_FUNCTIONS.items() if name.endswith(suffix)), None)
    return None


def role(kind, part, mat):
    kind = part_type(kind)
    name = mat.name.lower().split("|")[0]
    if kind == "TireCompound":
        return "tire"
    if kind == "Brakes":
        return "inner_rim"
    if kind == "Wheels":
        return "rim" if name == "wheel_emblem" else name
    if gauge_art(mat):
        return "gauge_emissive"
    if name in ART and name != "gayge_001" and ART[name][0] in mat.params.parameters:
        return "cockpit_badge"
    if lamp := lamp_role(kind, part, name, mat.params.shader_name):
        return lamp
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


def gauge_art(mat):
    texture = mat.params.parameters.get(DIFFUSE)
    return texture is not None and "gauges_diff" in texture.path.lower()


class Sheets:
    """In-memory diffuse textures, kept out of the disc cache."""

    def __init__(self, ns):
        self.ns = ns
        self.cells = {}
        self.images = {}
        self.paths = {}
        self.unresolved = set()

    def texture(self, path):
        dds = self.ns["Texture"].from_path(path)
        return Image.open(io.BytesIO(dds.buffer))

    def uv(self, mat, model, start, count, *, samples=None):
        name = mat.name.lower().split("|")[0]
        params = mat.params.parameters
        if gauge_art(mat):
            name = "gayge_001"
        if name in ART and ART[name][0] in params:
            key, x, y, w, h = ART[name]
            path = params[key].path.casefold()
            slot = self.paths.setdefault((name, path), sum(n == name for n, _ in self.paths))
            if slot:
                # Spare sheet column beside rivets and symbols for distinct artwork.
                if slot != 1 or name not in ("leather_embossedch1_001", "int_symbolscustom_001"):
                    raise ValueError(f"Multiple textures in FH4 sheet slot {name}")
                x, y = (1536, 1536) if name == "leather_embossedch1_001" else (1536, 1024)
            if (x, y) not in self.images:
                src = self.texture(params[key].path)
                im = src.convert("RGBA")
                if key == OPACITY:
                    im = Image.new("RGBA", src.size, "white")
                    im.putalpha(src.convert("L"))
                self.images[x, y] = im.resize((w, h), Image.Resampling.LANCZOS)
            # Keep the bilinear footprint within this image, including both edges.
            uv = np.asarray(model.uvs[0][start : start + count], dtype=float) if samples is None else samples
            pixels = np.clip(uv * (w, h), 0.5, (w - 0.5, h - 0.5))
            return [((x + u) / SIZE, (y + h - v) / SIZE) for u, v in pixels]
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
        for pos, im in self.images.items():
            self.sheet.paste(im, pos)
        for rgb, i in self.cells.items():
            x, y = i % 16 * SIZE // 16, (56 + i // 16) * SIZE // 64
            self.sheet.paste((*rgb, 255), (x, y, x + SIZE // 16, y + SIZE // 64))
        self.raw = self.sheet.tobytes()
        print("Unresolved swatches:", sorted(self.unresolved))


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


def tiled_uv(xyz, normals, indices, uv):
    """Cut each face at whole repeats before putting its UVs in a single atlas cell."""
    from dsfforza.convert.forza2dsf.calipers import _split_poly

    if np.all((uv >= 0) & (uv <= 1)):
        return xyz, normals, indices, uv
    points, directions, faces, coords = [], [], [], []
    for tri in indices.reshape(-1, 3):
        src = uv[tri]
        polys = [list(zip(np.eye(3), src, strict=True))]
        for axis, values in enumerate(src.T):
            for line in range(math.floor(values.min()) + 1, math.ceil(values.max())):
                polys = [piece for poly in polys for piece in _split_poly(poly, axis, line)]
        for poly in polys:
            weights, samples = map(np.asarray, zip(*poly, strict=True))
            base = len(points)
            points.extend(weights @ xyz[tri])
            directions.extend(weights @ normals[tri])
            coords.extend(samples - np.floor(samples.min(axis=0)))
            for j in range(1, len(poly) - 1):
                faces.extend((base, base + j, base + j + 1))
    directions = np.asarray(directions)
    directions /= np.linalg.norm(directions, axis=1, keepdims=True)
    return np.asarray(points), directions, np.asarray(faces), np.asarray(coords)


def heater_lines(xyz, normals, indices, v, mask):
    """Clip a tiled binary row mask into geometry, preserving the source triangle winding."""
    from dsfforza.convert.forza2dsf.calipers import _split_poly

    if mask.ndim != 2 or not np.all(mask == mask[:, :1]) or not np.isin(mask, (0, 255)).all():
        raise ValueError("Unsupported heater opacity mask")
    edges = np.flatnonzero(np.diff(np.r_[False, mask[:, 0] == 255, False]))
    bands = edges.reshape(-1, 2) / len(mask)
    points = []
    directions = []
    faces = []
    basis = np.eye(3)
    for tri in indices.reshape(-1, 3):
        values = v[tri]
        low, high = values.min(), values.max()
        for offset in range(math.floor(low), math.floor(high) + 1):
            for start, end in bands + offset:
                if (high <= start and low < start) or low >= end:
                    continue
                poly = [(b, np.array([0.0, y])) for b, y in zip(basis, values, strict=True)]
                if low < start:
                    poly = _split_poly(poly, 1, start)[-1]
                if high > end:
                    poly = _split_poly(poly, 1, end)[0]
                weights = np.array([b for b, _ in poly])
                base = len(points)
                points.extend(weights @ xyz[tri])
                directions.extend(weights @ normals[tri])
                for j in range(1, len(poly) - 1):
                    faces.extend((base, base + j, base + j + 1))
    if not faces:
        raise ValueError("Empty heater mask")
    directions = np.asarray(directions)
    directions /= np.linalg.norm(directions, axis=1, keepdims=True)
    return np.asarray(points), directions, np.asarray(faces)


def indicator_faces(xyz, indices):
    """Merged markerL|markerR submeshes share one material. Split at the centre plane."""
    triangles = indices.reshape(-1, 3)
    x = xyz[triangles, 0]
    if ((x.min(axis=1) < 0) & (x.max(axis=1) > 0)).any():
        raise ValueError("Indicator triangle crosses vehicle centre")
    left = x.mean(axis=1) < 0
    for mask, side in ((left, "left"), (~left, "right")):
        if mask.any():
            used, local = np.unique(triangles[mask].ravel(), return_inverse=True)
            yield "indicator_" + side, used, local


def add(sections, name, lod, tech, vertices, indices):
    zero = (0.0, 0.0, 0.0)
    sec = sections.setdefault(name, carbin.Section(name, zero, zero, zero))
    pool = sec.lod_vertices if lod else sec.lod0_vertices
    sub = carbin.SubSection(tech, lod, 4, (0.0, 1.0, 0.0, 1.0) * 2, (indices + len(pool)).tolist())
    pool.extend(vertices)
    sec.subsections.append(sub)


def models(lib, scene, cars, spec):
    width, aspect, rim = spec.tyre
    for md in stock(scene):
        kind = part_type(md.type)
        if not md.draw_groups & 1 or kind in ("InteriorWindows", "ControlArm", "Plate"):
            continue
        if kind == "Wheels" and md.bone_name != "spindleLF":
            continue
        model = lib.model(lib.read(md.path))
        if kind == "Wheels":
            model.set_weights(((rim - 10) / 14, (1 - width / 1000) / 0.9), 1)
        elif md.bone_name != "<root>":
            raise ValueError(md.bone_name)
        yield kind, model, md.levels_of_detail, -width / 2000 if kind == "Wheels" else 0
    # Supplied FH4 standard tyre library. Morph basis in the reference TireCompound reader.
    with zipfile.ZipFile(cars / "_library/scene/tires" / f"tire_{spec.tyre_model}.zip") as z:
        model = lib.model(z.read(member(z, f"tireL_{spec.tyre_model}.modelbin")))
        model.set_weights(((width * aspect / 100 - 225 + rim * 12.7) / 275, (rim - 10) / 14, 0, 0, 0), width / 1000)
        yield "TireCompound", model, 127, -width / 2000
    lf = next(m for m in scene.part_wheels.models if m.bone_name == "spindleLF")
    for md in scene.part_brakes.models if scene.part_brakes is not None else ():
        if md.bone_name == "spindleLF" and "rotor" in md.path.lower():
            yield (
                "Brakes",
                lib.model(lib.read(md.path)),
                md.levels_of_detail,
                md.transform[3][0] - lf.transform[3][0] - width / 2000,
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
    data = ClipData(z.read(member(z, "Animations/" + name + ".gr2")))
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


def needle_arc(first, last, basis):
    # Rotation in the parent frame is last * conjugate(first). A reflected
    # frame transforms a rotation axis as an axial vector, det(B) B axis.
    first = first / np.linalg.norm(first)
    last = last / np.linalg.norm(last)
    xyz = first[3] * last[:3] - last[3] * first[:3] + np.cross(first[:3], last[:3])
    rotation = basis[:3, :3]
    axis = np.linalg.det(rotation) * rotation @ xyz
    length = np.linalg.norm(axis)
    if not np.isfinite(length) or not length:
        raise ValueError("Invalid dial sweep")
    sweep = math.degrees(2 * math.acos(float(np.clip(first @ last, -1, 1))))
    return tuple((axis / length).tolist()), sweep


def gauges(z, pivots, cabin, speed_kmh, tach_rpm):
    # Optional printed endpoints supplied by the caller. Never copy another model's dial.
    for family, file, limit in [
        ("speed", "speedometer", speed_kmh / 1.609344 if speed_kmh else None),
        ("tach", "tachometer", tach_rpm),
    ]:
        if limit is None:
            continue
        _, track, basis = motion(z, file, "bone" + family.title())
        first, last = track.orientation.controls[[0, -1]]
        axis, sweep = needle_arc(first, last, basis)
        g = instruments.Gauge(family, pivots[family], axis, sweep, cabin[family + "_min"])
        cal = instruments.calibrate_gauge(g, None, limit)
        cal.source = "FH4 GR2 sweep and printed dial endpoints"
        yield family, (g, cal)


def section_for_mesh(kind, part, model, mesh, pivots, *, articulated):
    if kind == "PrimaryLights":
        bone = model.skeleton.bones[mesh.bone_index].name
        if bone in ("boneHeadlightL", "boneHeadlightR"):
            name = "headlight" + bone[-1]
            if articulated:
                hinge = pivot(model, mesh)
                if pivots.setdefault(name, hinge) != hinge:
                    raise ValueError(f"Conflicting {bone} pivots")
            return name
        if articulated and section_name(kind, part) in ("headlightL", "headlightR"):
            return "body"
    return section_name(kind, part)


def mesh_data(model, mesh, mat, part, shift, sheets):
    xyz, nrm, start, indices = decode(model, mesh, shift)
    opacity = mat.params.parameters.get(OPACITY)
    if (
        part == "glassr"
        and mat.params.shader_name == "ch1_alphablend"
        and opacity
        and "defrostlines_" in opacity.path.lower()
    ):
        v = 1 - np.asarray(model.uvs[0][start : start + len(xyz)])[:, 1]
        stripe_mask = np.asarray(sheets.texture(opacity.path))
        xyz, nrm, indices = heater_lines(xyz, nrm, indices, v, stripe_mask)
    samples = None
    if mat.name.lower().split("|")[0] == "rivet_003" and opacity:
        source = np.asarray(model.uvs[0][start : start + len(xyz)], dtype=float)
        xyz, nrm, indices, samples = tiled_uv(xyz, nrm, indices, source)
    uv = sheets.uv(mat, model, start, len(xyz), samples=samples)
    vertices = [carbin.Vertex(tuple(p), u, u, tuple(n)) for p, n, u in zip(xyz.tolist(), nrm.tolist(), uv, strict=True)]
    return xyz, vertices, indices


def read_car(cars, folder, spec):
    ns = reader()
    sheets = Sheets(ns)
    sections = {}
    cabin = {}
    pivots = {}
    with contextlib.ExitStack() as stack:
        z = stack.enter_context(zipfile.ZipFile(cars / (spec.media + ".zip")))
        scene = scene_file(ns, z, spec.media)
        if scene.ordinal != spec.ordinal:
            raise ValueError("FH4 ordinal disagrees with specifications")
        colours = palette(z.read(member(z, "ManufacturerColors.bin")))
        has_clips = any(
            n.lower() in ("animations/headlightl_open.gr2", "animations/headlightr_open.gr2") for n in z.namelist()
        )
        lib = Library(stack, cars, z, ns, spec.media)
        for kind, model, mask, shift in models(lib, scene, cars, spec):
            for mesh in model.meshes:
                if (
                    not mesh.render_pass & 16
                    or mesh.material_id < 0
                    or (kind in ("Wheels", "TireCompound") and mesh.render_pass & 4)
                ):
                    continue
                part = mesh.name.split("_")[0].lower()
                mat = model.materials[mesh.material_id]
                name = section_for_mesh(kind, part, model, mesh, pivots, articulated=has_clips)
                tech = role(kind, part, mat)
                if not tech or tech.startswith("blur"):
                    continue
                # Exterior slot 1 is FH4 LOD0. The others use matching numbered coarser LODs.
                lods = [
                    lod for lod in (1, 2, 3, 4, 5) if mesh.levels_of_detail & mask & (2 << (0 if lod == 1 else lod))
                ]
                if not lods:
                    continue
                xyz, vertices, indices = mesh_data(model, mesh, mat, part, shift, sheets)
                if tech.startswith("indicator_") and "|" in mesh.name:
                    for side, used, local in indicator_faces(xyz, indices):
                        subset = [vertices[i] for i in used]
                        for lod in lods:
                            add(sections, name, lod, side, subset, local)
                    continue
                for lod in lods:
                    add(sections, name, lod, tech, vertices, indices)
                if 1 in lods and ((part == "tach" and spec.tach_rpm) or (part == "speed" and spec.speed_kmh)):
                    pivots[part] = pivot(model, mesh)
                    add(cabin, part + "_min", 0, tech, vertices, indices)
                    continue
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
        tracks = popups(z, pivots) if has_clips else {}
        dials = dict(gauges(z, pivots, cabin, spec.speed_kmh, spec.tach_rpm))
    missing = {"body", "interior", "steering_wheel", "wheel"} - sections.keys()
    if missing:
        raise ValueError(f"Missing stock sections: {sorted(missing)}")
    sheets.finish()
    wheel = [sections.pop("wheel")]
    body = list(sections.values())
    inputs = SceneInputs(list(cabin.values()), dials, colours, partial(groups, tracks) if tracks else None)
    car = ForzaCar(spec.media, folder, body + wheel, body, wheel, scene=inputs)
    return car, dimensions(scene, wheel), sheets, tracks
