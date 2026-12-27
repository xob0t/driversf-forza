"""Read stock scenes and resolve models and shared libraries from FH4 media."""

from __future__ import annotations

import ast
import hashlib
import io
import math
import os
import struct
import sys
import zipfile
from collections import defaultdict
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import override
from uuid import UUID

from dsfforza import REPO
from dsfforza.convert import fh4_calipers, fh4_emblems, fh4_forzavista, fh4_lamps, fh4_paint, paint

# ForzaTech-extraction-tools d126767b, scripts/carbin_importer.py, normalized LF.
READER = "edb0636ece7ff59473c637618100561837224c424941d395030145ebefaeec84"


def _signature(path):
    stat = path.stat()
    return path, stat.st_mtime_ns, stat.st_size


@lru_cache(maxsize=1)
def _reader_code(signature, pin):
    """Verify and compile only the pinned importer's class definitions."""
    path = signature[0]
    source = path.read_text(encoding="utf-8")
    if hashlib.sha256(source.encode()).hexdigest() != pin:
        raise ValueError(f"Need ForzaTech-extraction-tools d126767b at {path}")
    tree = ast.parse(source)
    tree.body = [node for node in tree.body if isinstance(node, ast.ClassDef)]
    return compile(tree, str(path), "exec")


def reader():
    """Create fresh classes and globals for each car's archive and method bindings."""
    override = os.environ.get("DSFF_FH4_READER")
    path = Path(override) if override else REPO / "_ref/ForzaTech-extraction-tools/scripts/carbin_importer.py"
    if not path.is_file():
        raise FileNotFoundError(f"Install ForzaTech-extraction-tools d126767b under _ref, missing {path}")
    code = _reader_code(_signature(path), READER)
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
    exec(code, ns)
    # The importer keeps views into parent BytesIO streams. Keep the backing bytes alive instead.
    ns["BinaryStream"].__getitem__ = lambda self, key: memoryview(self._stream.getvalue())[key]
    _retain_skin_buffers(ns)
    fh4_lamps.bind(ns)
    fh4_emblems.bind(ns)
    fh4_forzavista.bind(ns)
    fh4_paint.bind(ns)
    fh4_calipers.bind(ns)
    return ns


def _retain_skin_buffers(ns):
    """Keep the model bundle's Skin v1.0 bytes, without reparsing it or touching nested materials."""
    read_bundle = ns["Bundle"].deserialize
    read_model = ns["Modelbin"].deserialize
    tag = ns["Tag"]

    def bundle(self, stream):
        read_bundle(self, stream)
        if tag.Modl not in self.blobs:
            return
        buffers = stream.skin_buffers = {}
        for blob in self.blobs.get(0x536B696E, ()):  # Skin, absent from the pinned Tag enum
            key = blob.metadata.get(tag.Id)
            if key is None or key.version or len(key.stream[:]) != 4:
                continue
            index = key.read_s32()
            # Ambiguous IDs and other layouts cannot establish ownership.
            buffers[index] = blob.stream[:] if index not in buffers and blob.version.is_equal(1, 0) else None

    def model(self, stream):
        read_model(self, stream)
        self.skin_buffers = stream.skin_buffers

    ns["Bundle"].deserialize = bundle
    ns["Modelbin"].deserialize = model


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


def _library_paths(cars):
    paths = defaultdict(list)
    for root, directory in [(cars, "cars/_library"), (cars.parent, "_library")]:
        for name in ("Materials", "Textures", "Shaders"):
            prefix = f"game:/media/{directory}/{name.lower()}/"
            paths[prefix].extend(sorted((root / "_library").glob(name + "*.zip")))
    # The PG library is split by category, e.g. the Megane R26.R
    # references materialspg/characters/ZeroBlack.materialbin.
    for category in ("materialspg", "shaderspg", "texturespg"):
        for path in sorted((cars.parent / "_library" / category).glob("*.zip")):
            paths[f"game:/media/_library/{category}/{path.stem.lower()}/"].append(path)
    return paths


# A full FH4 media tree has about 25 shared ZIPs. Bound the number of
# cached directory versions when a worker sees multiple roots or updates.
@lru_cache(maxsize=32)
def _library_index(signature):
    """Parse a split library in overlay order. Only ZipInfo metadata survives."""
    index = {}
    for path, _, _ in signature:
        with zipfile.ZipFile(path) as archive:
            for info in archive.infolist():
                index[info.filename.lower()] = path, info
    return index


class _MemberZip(zipfile.ZipFile):
    """Per-car handle for read(ZipInfo), never used for name lookups."""

    @override
    def _RealGetContents(self):
        # Python 3.13 ZipFile.__init__ calls this to parse the central
        # directory. read(ZipInfo) already has the offsets and CRC from it.
        pass


class Library:
    """Resolve reference-reader GAME: paths only inside the supplied media ZIPs."""

    def __init__(self, stack, cars, archive, ns, media):
        self.ns = ns
        self.stack = stack
        self.cars = Path(os.path.normcase(cars.resolve()))
        self.index = {}
        self.paths = _library_paths(self.cars)
        self.indices = {}
        self.handles = {}
        self.mount(archive, "cars/" + media)
        ns["path_resolver"] = self
        ns["open"] = self.open
        ns["MaterialInstance"].deserialize = self.bind(ns)

    def mount(self, z, directory):
        for name in z.namelist():
            path = f"game:/media/{directory}/{name}".lower()
            self.index[path] = z, name

    def resolve(self, path):
        return path.replace("\\", "/").lower()

    def _shared_read(self, key):
        # Discover overlays per car and validate each prefix on first use.
        for prefix, paths in self.paths.items():
            if key.startswith(prefix):
                if prefix not in self.indices:
                    self.indices[prefix] = _library_index(tuple(map(_signature, paths)))
                hit = self.indices[prefix].get(key[len(prefix) :])
                if hit is None:
                    return None
                path, info = hit
                if path not in self.handles:
                    self.handles[path] = self.stack.enter_context(_MemberZip(path))
                return self.handles[path].read(info)
        return None

    @staticmethod
    def _is_safe_archive(path: Path) -> bool:
        if not path.is_symlink():
            return True
        # Emscripten WORKERFS mounts FH4 archives into flat backing directories and exposes
        # the canonical `media/` tree via MEMFS symlinks under `/repo/assets/.fh4_raw/`.
        if sys.platform == "emscripten":
            try:
                return path.resolve().is_relative_to(Path("/repo/assets"))
            except OSError:
                return False
        return False

    def read(self, path):
        key = self.resolve(path)
        if key not in self.index and key.startswith(("game:/media/cars/_library/", "game:/media/_library/")):
            data = self._shared_read(key)
            if data is not None:
                return data
        if key not in self.index and key.startswith("game:/media/cars/"):
            # Some materials are inherited from another car (Bone Shaker
            # references Twin Mill). Only mount a sibling archive by stem.
            media = key.split("/")[3]
            for sibling in self.cars.glob("*.zip"):
                if sibling.stem.casefold() == media and self._is_safe_archive(sibling):
                    self.mount(self.stack.enter_context(zipfile.ZipFile(sibling)), "cars/" + media)
                    break
        if key not in self.index and key.endswith(".swatchbin"):
            return self.sibling_texture(key.rsplit("/", 1)[-1])
        archive, member = self.index[key]
        return archive.read(member)

    def sibling_texture(self, filename):
        # Some alternate library references retain the base car's filename
        # and GUID (650S Spider). Never substitute a different GUID.
        try:
            UUID(filename.removesuffix(".swatchbin").rsplit("_", 1)[-1])
        except ValueError as exc:
            raise KeyError(filename) from exc
        matches = []
        for path in self.cars.glob("*.zip"):
            if filename.startswith(path.stem.casefold() + "_") and self._is_safe_archive(path):
                with zipfile.ZipFile(path) as archive:
                    matches.extend(
                        archive.read(n) for n in archive.namelist() if n.rsplit("/", 1)[-1].casefold() == filename
                    )
        if len(matches) != 1:
            raise KeyError(filename)
        return matches[0]

    def open(self, path, *_args):
        return io.BytesIO(self.read(path))

    @staticmethod
    def bind(ns):
        def load(instance, blob):
            instance.name = blob.metadata[ns["Tag"].Name].read_string()
            instance.params = ns["MaterialSystemObject"]()
            instance.parent_material = None
            # Empty slots (ErrorShader, wheel_badge2) have a name but no
            # material bundle. Report them as unresolved like other absent swatches.
            if not blob.stream._stream.getvalue():
                instance.params.shader_name = ""
                return
            if instance.name.lower().split("|")[0] == "backfacinggeo":
                instance.parent_material = _parent_material(ns, blob.stream)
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
    rear_tyre: tuple[int, int, int] | None = None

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


def _parent_material(ns, stream):
    start = stream.tell()
    bundle = ns["Bundle"]()
    bundle.deserialize(stream)
    stream.seek(start)
    blobs = bundle.blobs[ns["Tag"].MATI] or bundle.blobs[ns["Tag"].MATL]
    if not blobs:
        return None
    return blobs[0].stream.read_7bit_string()
