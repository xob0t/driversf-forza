"""FH4 scene/*_skeleton.gr2, stock LE64 v7 profile. See research/fh4-skeleton.md."""

import struct
import zlib
from dataclasses import dataclass

import numpy as np

from dsfforza.formats import bitknit2, forza_gr2


@dataclass
class Bone:
    """Column-vector bind transforms in art space, before model placement."""

    parent: str | None
    parent_world: np.ndarray
    local: np.ndarray
    inverse_world: np.ndarray  # Stored inverse bind, including this bone.


@dataclass
class Skeleton:
    name: str
    basis: np.ndarray
    placement: np.ndarray
    bones: dict[str, Bone]


# Reader budgets for the file, names and hierarchy. Each of the four streams
# is also bounded by bitknit2.MAX_SIZE before expansion.
_MAX_FILE = 4 << 20
_MAX_NAME = 1024
_MAX_BONES = 4096
_MAGIC = bytes.fromhex("e59b495e6f631f141e13eba990beedc4")


def _header(blob):
    if (
        not 456 <= len(blob) <= _MAX_FILE
        or blob[:16] != _MAGIC
        or struct.unpack_from("<4I", blob, 16) != (456, 0, 0, 0)
    ):
        raise ValueError("Expected LE64 scene GR2")
    version, length, crc, table, count, types, root, section, offset, tag = struct.unpack_from("<10I", blob, 32)
    if (version, table, count, types, section, offset, tag) != (7, 72, 8, 6, 0, 0, 0x80000039) or root % 44:
        raise ValueError("Unsupported scene GR2 layout")
    if length != len(blob) or zlib.crc32(blob[104:]) != crc:
        raise ValueError("Bad scene GR2 length or CRC")
    return root


def _fixups(raw, size, sections):
    links = {}
    for src, section, dest in struct.iter_unpack("<III", raw):
        # Eight-byte pointer at a four-byte boundary. Type references
        # always address the first byte of a 44-byte member record.
        if src % 4 or src + 8 > size or src in links or src - 4 in links or src + 4 in links:
            raise ValueError("Invalid or overlapping GR2 pointer field")
        if section not in sections or dest >= len(sections[section]) or dest % (44 if section == 6 else 4):
            raise ValueError("Bad GR2 fixup target")
        links[src] = (section, dest)
    return links


def _sections(blob):
    # FH4 writes both payloads first, then their length-prefixed relocations.
    pos = 456
    sections = {}
    tables = {}
    for i in range(8):
        codec, start, n, size, align, stop16, stop8, rel, count, end, mixed = struct.unpack_from(
            "<11I", blob, 104 + 44 * i
        )
        if mixed or (i not in (0, 6) and (n or size or count)):
            raise ValueError("Unexpected GR2 section or mixed marshalling")
        if i not in (0, 6):
            continue
        if codec != 4 or align != 4 or stop16 != stop8 or stop8 > size or size % 4 or (i == 6 and size % 44):
            raise ValueError("Unsupported GR2 section layout")
        if start != pos or n % 4 or start + n > len(blob) or not 0 < count <= size // 8:
            raise ValueError("Invalid GR2 section bounds")
        pos += n
        sections[i] = bitknit2.decompress(blob[start:pos], size)
        tables[i] = (rel, count, end)
    links = {}
    for i, (rel, count, end) in tables.items():
        if rel != pos or rel + 4 > len(blob):
            raise ValueError("Invalid GR2 relocation offset")
        (length,) = struct.unpack_from("<I", blob, rel)
        stop = rel + 4 + length
        if end != (stop + 3) & ~3 or end > len(blob) or any(blob[stop:end]):
            raise ValueError("Invalid GR2 relocation length or padding")
        raw = bitknit2.decompress(blob[rel + 4 : stop], count * 12)
        links[i] = _fixups(raw, len(sections[i]), sections)
        pos = end
    if pos != len(blob):
        raise ValueError("Trailing GR2 sections")
    return sections[0], links[0], sections[6], links[6]


# Ordered LE64 member names and Granny kinds from the embedded definitions.
_FILE = (
    ("ArtToolInfo", 2),
    ("ExporterInfo", 2),
    ("FromFileName", 8),
    ("Textures", 4),
    ("Materials", 4),
    ("Skeletons", 4),
    ("VertexDatas", 4),
    ("TriTopologies", 4),
    ("Meshes", 4),
    ("Models", 4),
    ("TrackGroups", 4),
    ("Animations", 4),
    ("ExtendedData", 5),
)
_ART = (
    ("FromArtToolName", 8),
    ("ArtToolMajorRevision", 19),
    ("ArtToolMinorRevision", 19),
    ("ArtToolPointerSize", 19),
    ("UnitsPerMeter", 10),
    ("Origin", 10),
    ("RightVector", 10),
    ("UpVector", 10),
    ("BackVector", 10),
    ("ExtendedData", 5),
)
_MODEL = (("Name", 8), ("Skeleton", 2), ("InitialPlacement", 9), ("MeshBindings", 3), ("ExtendedData", 5))
_SKELETON = (("Name", 8), ("Bones", 3), ("LODType", 19), ("ExtendedData", 5))
_BONE = (
    ("Name", 8),
    ("ParentIndex", 19),
    ("Transform", 9),
    ("InverseWorldTransform", 10),
    ("LODError", 10),
    ("ExtendedData", 5),
)
_WIDTHS = {"Origin": 3, "RightVector": 3, "UpVector": 3, "BackVector": 3, "InverseWorldTransform": 16}


class _Scene(forza_gr2._Data):
    def __init__(self, blob):
        root = _header(blob)
        self.data, self.links, self.schema, self.types = _sections(blob)
        refs = self._members(root, _FILE)
        self._members(refs["ArtToolInfo"], _ART)
        model = self._members(refs["Models"], _MODEL)
        if model["Skeleton"] != refs["Skeletons"]:
            raise ValueError("Mismatched GR2 skeleton types")
        skeleton = self._members(refs["Skeletons"], _SKELETON)
        self._members(skeleton["Bones"], _BONE)

    def _string(self, pos):
        end = self.data.find(b"\0", pos, pos + _MAX_NAME + 1)
        if end <= pos:
            raise ValueError("Empty or unterminated GR2 name")
        return self.data[pos:end].decode("ascii")

    def name(self, field):
        return self._string(self.ptr(field))

    def _members(self, pos, expected):
        if pos + 44 * (len(expected) + 1) > len(self.schema):
            raise ValueError("Truncated GR2 type")
        refs = {}
        for name, kind in expected:
            section, offset = self.types.get(pos + 4, (None, None))
            if section != 0 or self._string(offset) != name:
                raise ValueError(f"Expected GR2 member {name}")
            if struct.unpack_from("<I16xI", self.schema, pos) != (kind, _WIDTHS.get(name, 0)):
                raise ValueError(f"Unsupported GR2 field type for {name}")
            if kind in (2, 3, 4):
                section, target = self.types.get(pos + 12, (None, None))
                if section != 6:
                    raise ValueError(f"Missing GR2 type for {name}")
                refs[name] = target
            pos += 44
        if struct.unpack_from("<I", self.schema, pos) != (0,):
            raise ValueError("Unexpected extra GR2 member")
        return refs

    def _single(self, field, size):
        if self.read(field) != (1,):
            raise ValueError("Expected one GR2 model and skeleton")
        (pos,) = self.refs(field)
        if pos + size > len(self.data):
            raise ValueError("Truncated GR2 object")
        return pos

    def skeleton(self):
        if len(self.data) < 148 or self.ptr(0) + 88 > len(self.data):
            raise ValueError("Truncated GR2 file or art info")
        basis = self.basis()
        if not np.array_equal(basis, np.diag([1, 1, -1, 1])):
            raise ValueError("Unsupported GR2 scene basis")
        sk = self._single(48, 40)
        model = self._single(96, 112)
        name = self.name(sk)
        if self.ptr(model + 8) != sk or name != self.name(model) or name != "GrannyRootBone":
            raise ValueError("Mismatched GR2 model and skeleton")
        placement = forza_gr2.transform(
            self.read(model + 20, "3f"), self.read(model + 32, "4f"), self.read(model + 48, "9f")
        )
        if self.read(model + 16) != (0,) or not np.array_equal(placement, np.eye(4)):
            raise ValueError("Unsupported GR2 model placement")
        records = self.array(sk + 8, 164)
        if not 0 < len(records) <= _MAX_BONES:
            raise ValueError("Invalid GR2 bone count")
        bones = {}
        worlds = []
        for index, pos in enumerate(records):
            b = forza_gr2._bone(self, pos, index)
            if b.name in bones or (index == 0 and b.name != name) or (index and b.parent < 0):
                raise ValueError("Duplicate GR2 bone or unexpected root")
            parent, world = worlds[b.parent] if index else (None, np.eye(4))
            bones[b.name] = Bone(parent, world, b.local, b.inverse_world)
            worlds.append((b.name, world @ b.local))
        _validate_matrices(bones, worlds)
        return Skeleton(name, basis, placement, bones)


def _validate_matrices(bones, worlds):
    inverse = np.stack([b.inverse_world for b in bones.values()])
    if not (inverse[:, 3] == [0, 0, 0, 1]).all():
        raise ValueError("Non-affine GR2 inverse bind")
    for batch in (inverse, np.stack([m for _, m in worlds])):
        if not np.isfinite(batch).all() or (np.linalg.slogdet(batch)[0] == 0).any():
            raise ValueError("Invalid GR2 bind transform")


def read_skeleton(blob: bytes) -> Skeleton:
    """Read one stock FH4 scene hierarchy. Raise ValueError for bad or unsupported data."""
    try:
        with np.errstate(over="raise", invalid="raise", divide="raise"):
            return _Scene(blob).skeleton()
    except (struct.error, ArithmeticError, np.linalg.LinAlgError) as exc:
        raise ValueError("Invalid GR2 scene data") from exc
