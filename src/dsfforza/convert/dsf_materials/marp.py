"""Read and edit the parameters and texture references of DSF materials."""

from __future__ import annotations

import copy
import struct
from dataclasses import dataclass

from dsfforza.formats.chnk import Entry, child, leaf_bytes

# --- DSF materials and textures in a DRSP ------------------------------------------


@dataclass
class Param:
    name: str
    value: bytes
    type: int


def parse_marp(data: bytes) -> Param:
    return Param(data[:32].split(b"\0", 1)[0].decode("latin-1"), data[32:48], struct.unpack_from("<I", data, 48)[0])


current = leaf_bytes


_MARP_NAME_CACHE: dict[bytes, str] = {}


def material_info(stream, maco: Entry) -> dict:
    """{uid, path, textures (set of UIDs in type-9 params), params (names)}."""
    uid = current(stream, child(maco, "MAHE"))[:8]
    path = current(stream, child(maco, "MATX")).split(b"\0", 1)[0].decode("latin-1")
    textures, names = set(), set()
    name_cache = _MARP_NAME_CACHE
    for marc in maco.children:
        if marc.tag != "MARC":
            continue
        for p in marc.children:
            if p.tag != "MARP":
                continue
            data = current(stream, p)
            raw_name = data[:32]
            name = name_cache.get(raw_name)
            if name is None:
                name = raw_name.split(b"\0", 1)[0].decode("latin-1")
                name_cache[raw_name] = name
            names.add(name)
            if name == "g_texDiffuseMap" and struct.unpack_from("<I", data, 48)[0] == 9:
                textures.add(data[32:40])
    return {"uid": uid, "path": path, "textures": textures, "params": names}


def retarget_material(stream, maco: Entry, textures: dict[bytes, bytes], new_uid: bytes | None = None) -> Entry:
    """Copy of a MACO whose g_texDiffuseMap UIDs are remapped through
    `textures` (old -> new) and, if given, whose own UID is `new_uid`."""
    e = copy.deepcopy(maco)
    mahe = child(e, "MAHE")
    if new_uid is not None:
        mahe.payload = new_uid + current(stream, mahe)[8:]
    for marc in e.children:
        if marc.tag != "MARC":
            continue
        for p in marc.children:
            if p.tag != "MARP":
                continue
            data = current(stream, p)
            param = parse_marp(data)
            if param.type == 9 and param.value[:8] in textures:
                p.payload = data[:32] + textures[param.value[:8]] + data[40:]
    return e


def set_material_params(stream, maco: Entry, values: dict[str, float]) -> int:
    """Set, in place, the float parameters named in `values` in every pass (MARC) of a
    MACO that has them (type-1 MARPs; the other parameters and passes are left alone).
    Returns how many MARPs changed."""
    changed = 0
    for marc in maco.children:
        if marc.tag != "MARC":
            continue
        for p in marc.children:
            if p.tag != "MARP":
                continue
            data = current(stream, p)
            param = parse_marp(data)
            if param.type == 1 and param.name in values:
                p.payload = data[:32] + struct.pack("<f", values[param.name]) + data[36:]
                changed += 1
    return changed


def material_params(stream, maco: Entry) -> dict[str, float]:
    """The float (type 1) parameters of a MACO's first pass that has each."""
    out: dict[str, float] = {}
    for marc in maco.children:
        if marc.tag != "MARC":
            continue
        for p in marc.children:
            if p.tag == "MARP":
                param = parse_marp(current(stream, p))
                if param.type == 1:
                    out.setdefault(param.name, struct.unpack_from("<f", param.value)[0])
    return out
