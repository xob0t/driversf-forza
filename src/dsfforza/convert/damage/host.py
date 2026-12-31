"""The host's panels: its part-0 vertices as a HostField, the panels they form, and the rules
that give a Forza section a panel."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from dsfforza.convert.damage.core import BODY, DOORS, PAINT_MATERIALS, Box, Grid, load_mesh
from dsfforza.convert.damage.uv import Uv1Field
from dsfforza.convert.forza_materials import glass_name
from dsfforza.formats import upvh as upvh_mod
from dsfforza.formats import vehicle_mesh as vm

# --- the host's panels ------------------------------------------------------------


@dataclass
class Panel:
    pair: tuple[int, int]  # s9 bytes 0, 1
    records: list  # upvh.Record(s) with this pair (normally one)
    part: int | None  # full-entry MODL part of the record
    role: int

    @property
    def record(self):
        return self.records[0]


@dataclass
class HostField:
    """Vanilla vertices of one entry's part 0: position, s12 - position, panel pair."""

    points: list
    disp: list
    pairs: list
    box: Box
    by_pair: dict = field(default_factory=dict)  # pair -> Grid (normalised coordinates)
    all_grid: Grid | None = None
    uv1: Uv1Field | None = None  # decal-atlas UVs (32-byte vertices)
    local: set = field(default_factory=set)  # material UIDs the entry defines itself
    tris: list = field(default_factory=list)  # (normalised corners, pair, unit face normal, paint), part 0

    def normalise(self, p):
        c, s = self.box.centre, self.box.size
        return tuple((p[a] - c[a]) / (s[a] / 2) for a in range(3))


def _vb_decoded(vb: vm.VertexBuffer, cache: dict):
    """Cached (pos_f64 (N,3), e12_f64 (N,3) | None, s9_u8 (N,2) | None) per vertex buffer."""
    hit = cache.get(vb.uid)
    if hit is not None:
        return hit
    pos = vm.element_array(vb, vb.elements[0])[:, :3].astype(np.float64) * vm.POSITION_SCALE
    e12 = vb.element(12)
    arr12 = vm.element_array(vb, e12)[:, :3].astype(np.float64) if e12 is not None else None
    e9 = vb.element(9)
    arr9 = vm.element_array(vb, e9)[:, :2] if e9 is not None else None
    hit = (pos, arr12, arr9)
    cache[vb.uid] = hit
    return hit


def read_part0(stream, vehc, mask: int, mesh: vm.Mesh | None = None, _vb_cache: dict | None = None) -> list[tuple]:
    """(position, s12 - position, (s9 byte 0, byte 1)) for every vertex in the
    entry's MODL part 0 at `mask` that has semantic 12 (`mesh`: the entry's,
    if already loaded)."""
    mesh = load_mesh(stream, vehc) if mesh is None else mesh
    vb_cache = _vb_cache if _vb_cache is not None else {}
    seen_masks: dict[bytes, np.ndarray] = {}
    out: list[tuple] = []
    for lod in mesh.parts[0].lods:
        if lod.mask != mask:
            continue
        for n in lod.submodels:
            sub = mesh.submodels[n]
            vb = mesh.vertex_buffers[sub.vertex_buffer]
            pos, arr12, arr9 = _vb_decoded(vb, vb_cache)
            if arr12 is None:
                continue
            tris = vm.submodel_tris(mesh, sub)
            if not len(tris):
                continue
            flat = tris.ravel()
            smask = seen_masks.get(vb.uid)
            if smask is None:
                smask = np.zeros(vb.count, dtype=bool)
                seen_masks[vb.uid] = smask
            uniq_i, first_pos = np.unique(flat, return_index=True)
            ordered = uniq_i[np.argsort(first_pos)]
            fresh = ordered[~smask[ordered]]
            if not len(fresh):
                continue
            smask[fresh] = True
            p_sub = pos[fresh]
            d_sub = arr12[fresh] - p_sub
            p_list = p_sub.tolist()
            d_list = d_sub.tolist()
            if arr9 is not None:
                s9_list = arr9[fresh].tolist()
                out.extend(
                    ((p[0], p[1], p[2]), (d[0], d[1], d[2]), (s[0], s[1]))
                    for p, d, s in zip(p_list, d_list, s9_list, strict=True)
                )
            else:
                out.extend(
                    ((p[0], p[1], p[2]), (d[0], d[1], d[2]), (0, 0)) for p, d in zip(p_list, d_list, strict=True)
                )
    return out


def host_field(stream, vehc, mask: int) -> HostField:
    mesh = load_mesh(stream, vehc)
    vb_cache: dict = {}
    rows = read_part0(stream, vehc, mask, mesh, vb_cache)
    if not rows:
        raise ValueError(f"{vehc.name}: no semantic-12 vertices in MODL part 0 mask {mask}")
    pts_all = [r[0] for r in rows]
    f = HostField(pts_all, [r[1] for r in rows], [r[2] for r in rows], Box.of(pts_all))
    c0, c1, c2 = f.box.centre
    hs0, hs1, hs2 = f.box.size[0] / 2, f.box.size[1] / 2, f.box.size[2] / 2
    pts_arr = np.asarray(pts_all, dtype=np.float64)
    norm_arr = np.empty_like(pts_arr)
    norm_arr[:, 0] = (pts_arr[:, 0] - c0) / hs0
    norm_arr[:, 1] = (pts_arr[:, 1] - c1) / hs1
    norm_arr[:, 2] = (pts_arr[:, 2] - c2) / hs2
    norm_pts = [(r[0], r[1], r[2]) for r in norm_arr.tolist()]
    groups = defaultdict(list)
    for n, pair in enumerate(f.pairs):
        groups[pair].append(n)
    for pair, ns in groups.items():
        f.by_pair[pair] = Grid([norm_pts[n] for n in ns], ns)
    f.all_grid = Grid(norm_pts, list(range(len(f.points))))
    c_arr = np.array([c0, c1, c2], dtype=np.float64)
    hs_arr = np.array([hs0, hs1, hs2], dtype=np.float64)
    f_tris = f.tris
    for lod in mesh.parts[0].lods:
        if lod.mask != mask:
            continue
        for n in lod.submodels:
            sub = mesh.submodels[n]
            vb = mesh.vertex_buffers[sub.vertex_buffer]
            pos, arr12, arr9 = _vb_decoded(vb, vb_cache)
            if arr12 is None:
                continue
            tris = vm.submodel_tris(mesh, sub)
            if not len(tris):
                continue
            tp = pos[tris]  # (T, 3, 3)
            ab = tp[:, 1] - tp[:, 0]
            ac = tp[:, 2] - tp[:, 0]
            cx = ab[:, 1] * ac[:, 2] - ab[:, 2] * ac[:, 1]
            cy = ab[:, 2] * ac[:, 0] - ab[:, 0] * ac[:, 2]
            cz = ab[:, 0] * ac[:, 1] - ab[:, 1] * ac[:, 0]
            ln = np.sqrt(cx * cx + cy * cy + cz * cz)
            ok = ln > 1e-12
            if not ok.any():
                continue
            tp_ok = (tp[ok] - c_arr) / hs_arr
            ln_ok = ln[ok]
            nx = (cx[ok] / ln_ok).tolist()
            ny = (cy[ok] / ln_ok).tolist()
            nz = (cz[ok] / ln_ok).tolist()
            is_paint = sub.material in PAINT_MATERIALS
            tp_list = tp_ok.tolist()
            if arr9 is not None:
                s9_list = arr9[tris[ok, 0]].tolist()
                f_tris.extend(
                    (
                        ((p[0][0], p[0][1], p[0][2]), (p[1][0], p[1][1], p[1][2]), (p[2][0], p[2][1], p[2][2])),
                        (s[0], s[1]),
                        (x, y, z),
                        is_paint,
                    )
                    for p, s, x, y, z in zip(tp_list, s9_list, nx, ny, nz, strict=True)
                )
            else:
                f_tris.extend(
                    (
                        ((p[0][0], p[0][1], p[0][2]), (p[1][0], p[1][1], p[1][2]), (p[2][0], p[2][1], p[2][2])),
                        (0, 0),
                        (x, y, z),
                        is_paint,
                    )
                    for p, x, y, z in zip(tp_list, nx, ny, nz, strict=True)
                )
    return f


def host_panels(upvh_data: bytes, modl_data: bytes) -> dict[tuple, Panel]:
    """Panel pair -> Panel, from the records that carry a +0x2A index. The
    chassis is (0, 0) (role 38); records without a +0x34 slot use transform 0."""
    h = upvh_mod.parse(upvh_data)
    parts = upvh_mod.modl_part_uids(modl_data)
    out: dict[tuple, Panel] = {}
    for r in h.records:
        if r.model < 0 or r.type != 1:
            continue
        pair = (max(r.slot, 0) & 0xFF, r.model & 0xFF)
        part = parts.index(r.uid) if r.uid in parts else None
        if pair in out:
            out[pair].records.append(r)
        else:
            out[pair] = Panel(pair, [r], part, r.role)
    return out


# --- section rules ----------------------------------------------------------------


def _rootbone_articulated(folder: Path, token: str) -> bool | None:
    from dsfforza.convert.forza2dsf import find_file

    path = find_file(folder, "CarAttribs.xml")
    if path is None:
        return None
    try:
        animations = ET.parse(path).findall("Animations/*")
    except ET.ParseError:
        return None
    return any(
        track.tag.lower() == "animation"
        and track.get("inrace", "").lower() in ("1", "true")
        and token in track.get("rootbone", "").lower()
        for track in animations
    )


def wing_articulated(folder: Path) -> bool | None:
    """Forza's in-race wing tracks, independent of showroom and headlight animations."""
    return _rootbone_articulated(folder, "wing")


def headlight_articulated(folder: Path) -> bool | None:
    """Forza's in-race pop-up / hidden headlamp tracks, independent of wing animations."""
    return _rootbone_articulated(folder, "headlight")


def section_rule(name: str) -> tuple[str, tuple]:
    """How a Forza main-carbin section is put on host panels:
    ("fixed", roles) the first role the host has; ("side", roles) the record of
    those roles on the section's side; ("glass", (front|rear)); ("majority",
    roles) the panel most of its triangles are nearest to; ("nearest", roles)
    per triangle."""
    # lexanF is a windscreen like glassF. Read as a body section, the JT1's was
    # split between the chassis and the front structure: that band crushed and
    # cracked on its own, a triangle of glass missing after a front hit (#411).
    # Vanilla windscreens are on the glass record, which doesn't crush.
    n = glass_name(name)
    plate = re.fullmatch(r"(.*)_plate_(front|rear)", n)
    if plate:
        # Licence plates (src/dsfforza/convert/plates.py): the panel of the section they sit
        # on (bumper, boot lid), whole: one panel per plate, like vanilla. On a
        # plain body section: at the front the bumper (vanilla: 121 of 131 front
        # plates), at the rear the nearest of rear bumper, boot lid, chassis
        # (vanilla: 73, 34, 32 of 141).
        kind, roles = section_rule(plate.group(1))
        if kind == "nearest":
            if plate.group(2) == "front":
                return "fixed", (35, 37, 38)
            return "majority", (36, 5, 38)
        return kind, roles
    if n == "steering_wheel":
        return "fixed", (1,)
    # The bumper frames sit right behind the bumper skins. On the chassis or
    # front structure they crushed less than the skin and poked through it
    # (the M5's rear frame showed as a white chevron on the damaged bumper),
    # so they go with their bumper, as vanilla bumper
    # parts carry their own trim.
    if n.startswith("bumperframef"):
        return "fixed", (35, 37, 38)
    if n.startswith("bumperframer"):
        return "fixed", (36, 38)
    if n.startswith("bumperf"):
        return "fixed", (35, 37, 38)
    if n.startswith("bumperr"):
        return "fixed", (36, 38)
    if n.startswith("hood"):
        return "fixed", (4, 37, 38)
    if n.startswith("trunk"):
        return "fixed", (5, 124, 38)
    if n.startswith("headlight") or n in ("glasslhl", "glassrhl"):
        return "side", (50, 51)
    if n.startswith("mirror"):
        return "side", (40, 41)
    if n.startswith("exhaust"):
        return "side", (136, 15)
    # A front-door insert belongs to the same moving panel as its
    # surround. Vanilla roles 31 and 32 are the two front doors.
    if name in ("glassLF_fh4", "glassRF_fh4"):
        return "side", (31, 32)
    if n == "glassf":
        return "glass", ("front",)
    if n == "glassr":
        return "glass", ("rear",)
    # Roof glazing (glassT / lexanT: sunroofs, T-tops, cabin partitions) stays on
    # the chassis like vanilla DSF sunroofs (147, 196, 224, 239) rather than voting
    # against opening doors, whose Z-span steals steep perimeter bevels (#1328).
    # Components embedded solely in an opening lid (hood* role 4 / trunk* role 5,
    # e.g. fh1/CHE_CorvetteZR1_09's supercharger hood window) are rebound to that
    # lid by side_glass.bind_lid_glass (#1342).
    if n == "glasst":
        return "fixed", (38,)
    if n == "taillight_trunk":
        return "fixed", (5, 124, 38)
    if n == "taillight_bumperr":
        return "fixed", (36, 38)
    if n == "taillight_body":
        return "fixed", (38,)
    if n.startswith("frontlight_body") or n == "front_struct_fh4":
        return "fixed", (37, 38)
    if n.startswith("engine"):
        # Front-half driving engines belong to front structure (37) so they crush on
        # frontal impact, while mid/rear-engine sections stay on chassis (38).
        return "majority", (37, 38)
    if n.startswith("taillight") or n in ("glassltl", "glassrtl"):
        return "majority", (5, 38, 36)
    if n.startswith(("glass", "window")):
        return "majority", DOORS + (38,)  # side windows: their door, or fixed glass
    if n.startswith(("wing", "spoiler")):
        return "majority", (5, 124, 38)
    if n in ("interior", "cagerace") or n.startswith(("seat", "undercarriage")):
        return "fixed", (38,)
    return "nearest", BODY


def mirror_key(name: str) -> str:
    """Section name with its side letter blanked: taillightL/R -> taillight?,
    glassLTL/glassRTL -> glass?TL."""
    return re.sub(r"(?<=[a-z])[LR](?=[A-Z]|$)", "?", name)
