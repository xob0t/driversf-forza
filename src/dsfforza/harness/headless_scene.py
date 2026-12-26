"""Join the clean exterior in a DSF archive to a frozen paintprobe scenario."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import numpy as np

from dsfforza.convert import dsf_materials, paint
from dsfforza.formats import chnk, sm3, vehicles
from dsfforza.formats import vehicle_mesh as vm
from dsfforza.formats.chnk import child, leaf_bytes
from dsfforza.game import car_render as cr
from dsfforza.harness import headless_gpu as gpu

PAINT_PS = "761B0520"  # GPCH 26, research/paint-re.md section 1


@dataclass
class Program:
    vs: bytes
    ps: bytes
    samplers: dict[int, str]
    sources: dict[str, bytes]
    hash: str


@dataclass
class Exterior:
    mesh: vm.Mesh
    programs: dict[bytes, Program]
    textures: dict[bytes, bytes]
    palette: list[cr.Paint]


def _program(stream, mac, programs):
    # Clean colour pass 0, MARH +16 -> GPCI, research/lights-re.md section 1.
    marc = child(mac, "MARC")
    uid = leaf_bytes(stream, child(marc, "MARH"))[16:24]
    params = [dsf_materials.parse_marp(leaf_bytes(stream, e)) for e in marc.children if e.tag == "MARP"]
    sources = {p.name: p.value[:8] for p in params if p.type == 9}
    code = leaf_bytes(stream, child(programs[uid], "GPUS"))
    shaders = {kind: b for kind, _, b in sm3.shaders(code)}
    ps = shaders["ps"]
    return Program(shaders["vs"], ps, sm3.samplers(ps), sources, sm3.fnv(ps))


def exterior(archive: Path, sid: int) -> Exterior:
    """Resolve archive UIDs in shared, full, interior, exterior order. Submit only mask 2."""
    with archive.open("rb") as stream:
        roots, ssic, records = vehicles.open_shallow(stream)
        indices = {key: i for key, i, _ in records}
        if sid not in indices or sid + 2000 not in indices:
            raise ValueError(f"no clean exterior for spool ID {sid}")
        entries = [chnk.parse_entry(stream, roots[indices[k]]) for k in (sid, sid + 1000, sid + 2000) if k in indices]
        _, mesh = vm.load(archive, len(entries) - 1, entries)
        leaves = [e for _, e in chnk.walk([ssic, *entries])]

        def index(tag, key):
            return {leaf_bytes(stream, child(e, key))[:8]: e for e in leaves if e.tag == tag}

        effects = index("GPCH", "GPCI")
        materials = index("MACO", "MAHE")
        textures = index("TEXC", "UIDC")
        used = {sub.material for sub in vm.lod_submodels(mesh, 2)}
        programs = {uid: _program(stream, materials[uid], effects) for uid in used}
        needed = {key for program in programs.values() for key in program.sources.values()}
        data = {uid: leaf_bytes(stream, child(textures[uid], "DXTC")) for uid in needed if uid in textures}
        palette = paint.palette_set(stream, entries[0])
        colours = [cr.Paint.entry(paint.spsp_params(stream, p)) for p in palette.children] if palette else []
        return Exterior(mesh, programs, data, colours)


def _pairs(line):
    return dict(token.split("=", 1) for token in line.split() if "=" in token)


@dataclass
class Capture:
    index: int
    ps: str
    vs: str
    dip: tuple[int, ...]
    viewport: tuple[float, ...]
    render: dict[int, int]
    samplers: dict[int, list[int]]
    refs: dict[int, str]
    path: Path

    def binary(self) -> tuple[bytes, bytes]:
        data = self.path.read_bytes()
        # paintprobe writes all VS and PS registers, then D3DVERTEXELEMENT9 through D3DDECL_END.
        cut = (256 + 224) * 16
        declaration = data[cut:]
        if len(declaration) < 16 or len(declaration) % 8 or declaration[-8:] != bytes.fromhex("ff00000011000000"):
            raise ValueError(f"incomplete vertex declaration in {self.path}")
        return data[:cut], declaration


def _capture(folder, frame, index, draw, state):
    dip = tuple(map(int, state["dip"].split(",")))
    vp = tuple(map(float, state["vp"].split(",")))
    if len(dip) != 6 or dip[0] != 4 or len(vp) != 6 or vp[:2] != (0, 0) or vp[4:] != (0, 1):
        raise ValueError(f"unsupported primitive or viewport for draw {index}")
    rs = dict(tuple(map(int, p.split(":"))) for p in state["rs"].split(","))
    samplers = {i: list(map(int, state[f"s{i}"].split(","))) for i in range(16)}
    if any(len(values) != 13 for values in samplers.values()):
        raise ValueError(f"incomplete sampler states for draw {index}")
    # D3DRS_SCISSORTESTENABLE. The offscreen target only supports the full viewport.
    if rs.get(174) and tuple(map(int, state["scissor"].split(","))) != (0, 0, *vp[2:4]):
        raise ValueError(f"unsupported scissor rectangle for draw {index}")
    refs = {i: draw[f"s{i}"].split(":")[0] for i in range(16) if f"s{i}" in draw}
    return Capture(
        index, draw["ps"], draw["vs"], dip, vp, rs, samplers, refs, folder / f"f{frame:06d}-d{index:04d}.bin"
    )


def scenario(log: Path, folder: Path, frame: int) -> tuple[list[Capture], float]:
    draws, states = {}, {}
    la = None
    end = None
    for line in log.read_text(errors="replace").splitlines():
        if not line.lstrip().startswith(
            (f"draw f={frame} ", f"state f={frame} ", f"exposure f={frame} ", f"end dump f={frame} ")
        ):
            continue
        fields = _pairs(line)
        if "draws" in fields:
            end = int(fields["draws"])
            if "cap" in fields and end >= int(fields["cap"]):
                raise ValueError(f"draw cap reached in frame {frame}")
        elif "La" in fields:
            la = float(fields["La"])
        elif "d" in fields:
            table = states if "dip" in fields else draws
            index = int(fields["d"])
            if index in table:
                raise ValueError(f"duplicate draw {index} in frame {frame}")
            table[index] = fields
    if not draws or end != len(draws) or draws.keys() != set(range(end)) or draws.keys() != states.keys():
        raise ValueError(f"incomplete scenario for frame {frame}")
    if la is None or not np.isfinite(la) or la <= 0:
        raise ValueError(f"incomplete scenario or missing exposure for frame {frame}")
    targets = {d["rt"] for d in draws.values() if d["ps"] == PAINT_PS}
    if len(targets) != 1:
        raise ValueError(f"expected one player paint target in frame {frame}")
    return [_capture(folder, frame, i, draws[i], states[i]) for i in range(end) if draws[i]["rt"] in targets], la


def geometry(mesh: vm.Mesh, sub: vm.SubModel) -> tuple[int, bytes, bytes]:
    """Slice VXDT at SBBH base_vertex. IXDT indices are relative to that vertex."""
    vb = mesh.vertex_buffers[sub.vertex_buffer]
    ib = mesh.index_buffers[sub.index_buffer]
    idx = ib[2 * sub.first_index : 2 * (sub.first_index + sub.index_count)]
    if not idx or len(idx) != 2 * sub.index_count or sub.index_count % 3:
        raise ValueError("invalid SBBH index range")
    end = sub.base_vertex + int(np.frombuffer(idx, "<u2").max()) + 1
    if end > vb.count or end * vb.stride > len(vb.data):
        raise ValueError("index outside VXDT")
    return vb.stride, vb.data[sub.base_vertex * vb.stride : end * vb.stride], idx


def recolour(constants: bytes, p: cr.Paint, registers: dict[str, int]) -> bytes:
    """GPCH 26 and FORZA_Decal share palette names, but use different register ranges."""
    if "g_vec3TintColour2" not in registers:
        return constants
    data = bytearray(constants)
    ps = np.frombuffer(data, "<f4", offset=256 * 16).reshape(224, 4)
    # research/paint-re.md section 1, convert/decal_shaders.py's live paint path.
    values = {
        "g_vec3TintColour2": p.c2,
        "g_vec3TintColour3MinusTintColour2": np.asarray(p.c3) - p.c2,
        "g_hCustomFresnelPower": (p.reflection_power,),
        "g_hCustomReflectionAmount": (p.reflection,),
        "g_hSecondSpecularIntensity": (p.sheen,),
        "g_hSecondSpecularPower": (p.sheen_power,),
        "g_fresnelbias": (p.bias,),
        "g_OneMinusFresnelbias": (1 - p.bias,),
        "g_fresnelpower": (p.power,),
    }
    for name, value in values.items():
        # GPCH 14 (also on some clean exteriors) fixes custom Fresnel
        # power at one, so its CTAB has no register for that field.
        if name in registers:
            ps[registers[name], : len(value)] = value
    return bytes(data)


# These three maps are generated by the world renderer. GPCH 26 names them
# in its CTAB, but e.g. GPCH 41 reads light and shadow at s1/s2 instead.
WORLD = {"g_samSphericalEnvMap": 1, "g_samLightMap": 2, "g_sPSSM": 3}


def world_texture(draw: Capture, slot: int) -> Path:
    ptr = draw.refs[slot]
    if not ptr.isalnum():
        raise ValueError(f"missing GPCH 26 input s{slot}")
    prefix = draw.path.name.split("-")[0]
    # The probe saves each pointer once per frame, under its first sampler
    # number. A world texture can be used at different slots across shaders.
    matches = list(draw.path.parent.glob(f"{prefix}-s*-{ptr}.tex"))
    if len(matches) != 1:
        raise ValueError(f"expected one texture for {prefix} s{slot} pointer {ptr}, found {len(matches)}")
    return matches[0]


def _bindings(program, car, anchor, cache):
    slots = {}
    for slot, name in program.samplers.items():
        if name in WORLD:
            if name not in cache:
                cache[name] = gpu.captured_texture(world_texture(anchor, WORLD[name]))
            source = name
        else:
            key = name.replace("g_sam", "g_tex", 1)
            source = program.sources[key]
            if source not in cache:
                cache[source] = gpu.diffuse(car.textures[source])
        slots[slot] = list(cache).index(source)
    return slots


def _unique(mesh):
    # chassis_variants.fill gives aliases new UIDs without copying either buffer.
    seen = set()
    for sub in vm.lod_submodels(mesh, 2):
        key = (sub.vertex_buffer, sub.index_buffer, sub.first_index, sub.index_count, sub.base_vertex, sub.material)
        if key not in seen:
            seen.add(key)
            yield sub


def _key(car, sub):
    # DSF supplies the whole VB range to DIP, even for nonzero SBBH
    # offsets (research/headless.md, VM validation). geometry() uses SBBH.
    vb = car.mesh.vertex_buffers[sub.vertex_buffer]
    return car.programs[sub.material].hash, 0, 0, vb.count, sub.first_index, sub.index_count // 3


def _matched(car, captures):
    """The IB range separates materials sharing a shader. Keep repeated wheel instances in draw order."""
    by_key = {}
    for sub in _unique(car.mesh):
        key = _key(car, sub)
        if by_key.setdefault(key, sub) != sub:
            raise ValueError(f"ambiguous exterior range {key}")
    for c in captures:
        sub = by_key.get((c.ps, *c.dip[1:]))
        if sub is not None:
            yield c, sub


def _paint_only(car, anchor):
    # Reuse the body transform and shader inputs on a different clean exterior.
    # This is a controlled paint test. Moving panel poses are specific to the donor.
    for sub in _unique(car.mesh):
        if car.programs[sub.material].hash == PAINT_PS:
            yield anchor, sub


def submit(car: Exterior, captures: list[Capture], palette: int | None, *, paint_only: bool = False):
    choices = [c for c in captures if c.ps == PAINT_PS]
    if not choices:
        raise ValueError("no player paint draw in this scenario")
    anchor = max(choices, key=lambda c: c.dip[-1])
    draws, cache, records = [], {}, []
    if paint_only and palette is None:
        raise ValueError("paint transfer requires an archive palette index")
    if palette is not None and not 0 <= palette < len(car.palette):
        raise ValueError(f"palette index {palette} outside archive")
    pairs = _paint_only(car, anchor) if paint_only else _matched(car, captures)
    for c, sub in pairs:
        if c.viewport != anchor.viewport:
            raise ValueError("mixed viewports")
        program = car.programs[sub.material]
        stride, vertices, indices = geometry(car.mesh, sub)
        constants, decl = c.binary()
        if palette is not None:
            constants = recolour(constants, car.palette[palette], sm3.registers(program.ps, 2))  # D3DXRS_FLOAT4
        slots = _bindings(program, car, anchor, cache)
        draws.append(
            gpu.Draw(stride, vertices, indices, decl, program.vs, program.ps, constants, slots, c.render, c.samplers)
        )
        records.append(
            {
                "draw": c.index,
                "ps": c.ps,
                "archive_vs": sm3.fnv(program.vs),
                "runtime_vs": c.vs,
                "submodel": sub.uid.hex(),
                "triangles": sub.index_count // 3,
            }
        )
    if not any(r["draw"] == anchor.index for r in records):
        raise ValueError("paint range does not match the captured car")
    used = {r["submodel"] for r in records}
    missing = sorted({s.uid.hex() for s in _unique(car.mesh)} - used)
    submitted = {r["draw"] for r in records}
    ignored = [{"draw": c.index, "ps": c.ps, "dip": c.dip} for c in captures if c.index not in submitted]
    return (
        tuple(map(int, anchor.viewport[2:4])),
        list(cache.values()),
        draws,
        {"submitted": records, "unmatched": missing, "other_scene_draws": ignored},
    )
