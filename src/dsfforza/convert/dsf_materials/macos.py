"""Install textures and local MACOs in full and exterior DRSP entries."""

from __future__ import annotations

import copy
import struct
from dataclasses import dataclass, field

from dsfforza.convert.dsf_materials.base import (
    CHASSIS,
    LIGHTS_MAT,
    OPTICS_COV_PLAIN_PREFIX,
    OPTICS_COV_TEX_PREFIX,
    OPTICS_MUL_PREFIX,
    material_kind,
)
from dsfforza.convert.dsf_materials.gloss import GLOSS_PREFIX
from dsfforza.convert.dsf_materials.marp import (
    current,
    material_info,
    parse_marp,
    retarget_material,
    set_material_params,
)
from dsfforza.convert.dsf_materials.texturing import Texturing
from dsfforza.convert.dsf_materials.wheel import (
    SPOKE_DISC_TEXTURE,
    WHEEL_BLUR_LAYOUT,
    WHEEL_BLUR_MAT,
    WHEEL_RIM_LAYOUT,
    WHEEL_RIM_PREFIX,
    WheelRimSpec,
)
from dsfforza.formats.chnk import Entry, child
from dsfforza.formats.vehicle_mesh import payload


def blur_disc_material(
    stream,
    drsp: Entry,
    source: Entry,
    texture: bytes,
    uid: bytes,
    params: dict[str, float] | None = None,
    *,
    lod1: bool | None = None,
) -> bytes:
    """Add to `drsp` (after its last TEXC/MACO) a wheel blur disc MACO sampling `texture`
    under `uid`. When `lod1` is given (True/False), builds a native FORZA_WheelBlur(_LOD1/_Full)
    MACO with live HDR spherical env map (LOD1), Schlick Fresnel, and separate specular alpha;
    otherwise clones the legacy SpokeDisc MACO `source` directly."""
    kids = list(drsp.children)
    at = max([i for i, e in enumerate(kids) if e.tag in ("TEXC", "MACO")], default=-1) + 1
    if lod1 is not None:
        from dsfforza.convert import wheel_shaders as ws

        gpch = ws.UIDS[ws.BLUR_EXTERIOR if lod1 else ws.BLUR_FULL]
        name = f"{ws.MAT_PREFIX_BLUR}{'LOD1' if lod1 else 'Full'}"
        maco = ws.build_wheel_maco(
            stream,
            source,
            uid,
            name,
            gpch,
            ws.make_blur_marps(texture, lod1=lod1, params=params),
            zwrite_depth=False,
        )
    else:
        maco = retarget_material(stream, source, {SPOKE_DISC_TEXTURE: texture}, uid)
        if params:
            set_material_params(stream, maco, params)
    kids.insert(at, maco)
    drsp.children = kids
    return uid


def add_wheel_rims(
    stream,
    drsp: Entry,
    source: Entry,
    texture: bytes,
    specs: list[WheelRimSpec],
    prefix: bytes,
    *,
    lod1: bool,
) -> dict[str, bytes]:
    """Add one FORZA_WheelRim(_Full/_LOD1) MACO per WheelRimSpec to `drsp`."""
    from dsfforza.convert import wheel_shaders as ws

    if not specs:
        return {}
    kids = list(drsp.children)
    at = max([i for i, e in enumerate(kids) if e.tag in ("TEXC", "MACO")], default=-1) + 1
    gpch = ws.UIDS[ws.RIM_EXTERIOR if lod1 else ws.RIM_FULL]
    tag = "LOD1" if lod1 else "Full"
    out: dict[str, bytes] = {}
    for n, spec in enumerate(specs):
        uid = gloss_uid(prefix, n)
        maco = ws.build_wheel_maco(
            stream,
            source,
            uid,
            f"{ws.MAT_PREFIX_RIM}{tag}_{n}",
            gpch,
            ws.make_rim_marps(
                texture,
                lod1=lod1,
                intensity=spec.intensity,
                power=spec.power,
                reflection=spec.reflection,
                fresnel_power=spec.fresnel_power,
                bias=spec.bias,
                fresnel_min=spec.fresnel_min,
                spec_alpha_mask=spec.spec_alpha_mask,
            ),
            zwrite_depth=True,
        )
        kids.insert(at + n, maco)
        out[f"{WHEEL_RIM_PREFIX}{n}"] = uid
    drsp.children = kids
    return out


def shared_macos(stream, entries, uids) -> dict[bytes, Entry]:
    """{uid: MACO} of these shared materials in the archive's SSIC chunk."""
    from dsfforza.formats.vehicles import find

    found: dict[bytes, Entry] = {}
    wanted = set(uids)

    def walk(e):
        if e.tag == "MACO":
            uid = current(stream, child(e, "MAHE"))[:8]
            if uid in wanted:
                found[uid] = e
            return
        for c in e.children or []:
            walk(c)

    walk(find(entries, "SSIC"))
    return found


def gloss_uid(prefix: bytes, n: int) -> bytes:
    """UID of gloss material n: forza2dsf.Builder.new_uid's vanilla-looking layout (byte 1
    0x12, byte 7 0x2D with its top bit clear) on its own 4-byte prefix."""
    n += 1
    return bytes([(n << 4) & 0xFF, 0x12, n >> 4, prefix[0], prefix[1], prefix[2], prefix[3] & 0x7F, 0x2D])


def add_gloss(stream, drsp: Entry, lights: Entry, gloss: list, prefix: bytes, textures=None) -> dict[str, bytes]:
    """Add one copy of the Lights MACO `lights` per GlossMaterial to `drsp` (after its
    last TEXC/MACO), each with its parameters and a UID from `prefix` (gloss_uid);
    `textures` remaps their texture UIDs (retarget_material). Returns {kind: UID}."""
    kids = list(drsp.children)
    at = max([i for i, e in enumerate(kids) if e.tag in ("TEXC", "MACO")], default=-1) + 1
    out = {}
    for n, mat in enumerate(gloss):
        uid = gloss_uid(prefix, n)
        e = retarget_material(stream, lights, textures or {}, uid)
        set_material_params(stream, e, mat.params())
        kids.insert(at + n, e)
        out[f"{GLOSS_PREFIX}{n}"] = uid
    drsp.children = kids
    return out


def texture_entry(texc: Entry, dds: bytes, new_uid: bytes | None = None) -> Entry:
    """Copy of a TEXC holding `dds` (and `new_uid`, if given)."""
    e = copy.deepcopy(texc)
    child(e, "DXTC").payload = dds
    if new_uid is not None:
        child(e, "UIDC").payload = new_uid
    return e


@dataclass
class Installed:
    """What a converter needs after installing the atlas in one entry."""

    materials: dict[str, bytes]  # "chassis"/"lights"/"optics_*" -> material UID to use in SBBH
    texture: bytes  # TEXC UID the materials sample
    layout: dict[bytes, tuple[int, int]]  # material UID -> (vertex stride, MODL flag)
    mul_to_refl: dict[bytes, bytes] = field(default_factory=dict)  # FORZA_LensMultiply UID -> FORZA_LensReflect UID
    optics_order: dict[bytes, int] = field(
        default_factory=dict
    )  # custom optics UID -> -1(inner cover)/0(mul)/1(refl)/2(outer cover)


STRIDES = {CHASSIS: (28, 5), LIGHTS_MAT: (32, 5)}


def host_materials(stream, drsp: Entry, lod1: bool = False) -> dict[str, tuple[Entry, dict]]:
    """Chassis/Lights materials a DRSP defines, first of each kind. With `lod1`,
    only the exterior's *_LOD1 ones (a full entry may define both)."""
    found = {}
    for e in drsp.children:
        if e.tag == "MACO":
            info = material_info(stream, e)
            kind = material_kind(info)
            if lod1 and "_lod1" not in info["path"].lower():
                continue
            if kind and kind not in found:
                found[kind] = (e, info)
    return found


def _with_gloss(installed: Installed, gloss: dict[str, bytes]) -> Installed:
    installed.materials.update(gloss)
    installed.layout.update(dict.fromkeys(gloss.values(), STRIDES[LIGHTS_MAT]))
    return installed


def install_full(
    stream,
    drsp: Entry,
    dds: bytes,
    gloss: list | None = None,
    gloss_prefix: bytes = b"\x00\x00\x5a\x3c",
    blur: tuple[Entry, bytes] | None = None,
) -> Installed:
    """Install the atlas in a full (kind 0) entry's DRSP, in place.

    The host TEXC that the Chassis/Lights materials sample gets the new DDS;
    every UID stays (exterior/interior references and the paint overlay keep
    working). The entry's size grows by the difference in DDS size only.
    gloss:   GlossMaterials (Texturing.gloss_materials): copies of the Lights
             material, UIDs from `gloss_prefix` (add_gloss), kinds "gloss<n>".
    blur:    (shared SpokeDisc MACO, UID): its copy sampling the atlas, kind
             WHEEL_BLUR_MAT (blur_disc_material).
    """
    installed = _install_full(stream, drsp, dds, gloss, gloss_prefix)
    return _with_blur(stream, drsp, installed, blur)


def _with_blur(stream, drsp: Entry, installed: Installed, blur: tuple | None, *, lod1: bool | None = None) -> Installed:
    if blur is not None:
        params = blur[2] if len(blur) > 2 else None
        use_lod1 = blur[3] if len(blur) > 3 else lod1
        uid = blur_disc_material(stream, drsp, blur[0], installed.texture, blur[1], params=params, lod1=use_lod1)
        installed.materials[WHEEL_BLUR_MAT] = uid
        installed.layout[uid] = WHEEL_BLUR_LAYOUT
        installed.optics_order[uid] = 2
    return installed


def _with_wheel_rims(
    stream,
    drsp: Entry,
    installed: Installed,
    wheel_rims: tuple | None,
    *,
    lod1: bool,
) -> Installed:
    if wheel_rims is not None:
        source, specs, prefix = wheel_rims
        uids = add_wheel_rims(stream, drsp, source, installed.texture, specs, prefix, lod1=lod1)
        installed.materials.update(uids)
        installed.layout.update(dict.fromkeys(uids.values(), WHEEL_RIM_LAYOUT))
        for u in uids.values():
            installed.optics_order[u] = 0
    return installed


def _install_full(stream, drsp, dds, gloss, gloss_prefix) -> Installed:
    found = host_materials(stream, drsp)
    if set(found) != {CHASSIS, LIGHTS_MAT}:
        raise ValueError(f"host entry needs a Chassis and a Lights material, found {sorted(found)}")
    texcs = {payload(stream, child(e, "UIDC"))[:8]: e for e in drsp.children if e.tag == "TEXC"}
    host_tex = next(iter(found[CHASSIS][1]["textures"]))
    if host_tex not in texcs:
        raise ValueError(f"chassis texture {host_tex.hex()} not in this entry")
    if dds is not None:
        child(texcs[host_tex], "DXTC").payload = dds
    installed = Installed(
        {k: v[1]["uid"] for k, v in found.items()}, host_tex, {v[1]["uid"]: STRIDES[k] for k, v in found.items()}
    )
    return _with_gloss(installed, add_gloss(stream, drsp, found[LIGHTS_MAT][0], gloss or [], gloss_prefix))


def install_exterior(
    stream,
    drsp: Entry,
    full: Installed,
    fallback: list[Entry] | None = None,
    gloss: list | None = None,
    gloss_prefix: bytes = b"\x00\x00\x5a\xc3",
    blur: tuple[Entry, bytes] | None = None,
) -> Installed:
    """Use the clean exterior (kind 2) entry's own Chassis/Lights materials;
    they sample the full entry's TEXC by UID.

    Most vanilla vehicles define one or both of their exterior's _LOD1
    materials in the interior or the full entry instead (the Desanne and 370Z
    keep both in the exterior); the `fallback` DRSPs (interior, full) are
    searched for the missing *_LOD1 ones, which the exterior then uses by
    UID, as vanilla exteriors do. blur: as for install_full (the _LOD1 SpokeDisc)."""
    installed = _install_exterior(stream, drsp, full, fallback, gloss, gloss_prefix)
    return _with_blur(stream, drsp, installed, blur)


def _install_exterior(stream, drsp, full, fallback, gloss, gloss_prefix) -> Installed:
    found = host_materials(stream, drsp)
    for other in fallback or []:
        for kind, value in host_materials(stream, other, lod1=True).items():
            found.setdefault(kind, value)
    if set(found) != {CHASSIS, LIGHTS_MAT}:
        raise ValueError(f"exterior entry needs a Chassis and a Lights material, found {sorted(found)}")
    gloss_uids = add_gloss(stream, drsp, found[LIGHTS_MAT][0], gloss or [], gloss_prefix)
    installed = Installed(
        {k: v[1]["uid"] for k, v in found.items()},
        full.texture,
        {v[1]["uid"]: STRIDES[k] for k, v in found.items()},
    )
    return _with_gloss(installed, gloss_uids)


def host_texture(stream, drsp: Entry) -> bytes | None:
    """The DDS the host's Chassis material samples (its header, size and mip count)."""
    found = host_materials(stream, drsp)
    if CHASSIS not in found:
        return None
    tex = next(iter(found[CHASSIS][1]["textures"]))
    for e in drsp.children:
        if e.tag == "TEXC" and payload(stream, child(e, "UIDC"))[:8] == tex:
            return payload(stream, child(e, "DXTC"))
    return None


def _upsert_drsp_entry(drsp: Entry, stream, tag: str, id_tag: str, uid: bytes, entry: Entry) -> None:
    """Replace an existing `tag` child matching `uid` in `drsp`, or insert after the last `tag`."""
    kids = list(drsp.children)
    existing = next(
        (i for i, e in enumerate(kids) if e.tag == tag and current(stream, child(e, id_tag))[:8] == uid), None
    )
    if existing is not None:
        kids[existing] = entry
    else:
        at = max([i for i, e in enumerate(kids) if e.tag == tag], default=-1) + 1
        kids.insert(at, entry)
    drsp.children = kids


def _patch_cover_emit_maco(
    stream, maco: Entry, emit_uid: bytes, emit_uv: tuple[float, float, float, float], ch
) -> None:
    """Bind v4 4-channel `g_texCoverEmitMap`, `g_v4CoverEmitUv`, uniform VS slot constants, and
    per-channel Forza linear HDR colors in-place on every colour pass of unsplit `maco`."""
    vec4_updates = {
        "g_v4CoverEmitParams": (1.0, 0.0, 0.0, 0.0),
        "g_v4CoverEmitUv": emit_uv,
        "g_v4CoverSlotL": ch.slot_l,
        "g_v4CoverSlotR": ch.slot_r,
        "g_v4CoverInvScale": ch.inv_scale,
        "g_v4CoverCol0": (*ch.col0, 0.0),
        "g_v4CoverCol0Run": (*ch.col0_run, ch.run_lvl0),
        "g_v4CoverCol1": (*ch.col1, 0.0),
        "g_v4CoverCol2": (*ch.col2, 0.0),
        "g_v4CoverCol3": (*ch.col3, 0.0),
    }
    for marc in maco.children:
        if marc.tag != "MARC":
            continue
        for p in marc.children:
            if p.tag != "MARP":
                continue
            data = current(stream, p)
            param = parse_marp(data)
            if param.type == 9 and param.name == "g_texCoverEmitMap":
                p.payload = data[:32] + emit_uid + data[40:]
            elif param.type == 3 and param.name in vec4_updates:
                p.payload = data[:32] + struct.pack("<4f", *(float(x) for x in vec4_updates[param.name])) + data[48:]


def _install_optics_macos(
    stream,
    drsp: Entry,
    installed: Installed,
    texturing: Texturing,
    seed: bytes,
    glass_template: Entry,
    *,
    lod1: bool,
) -> None:
    """Install local FORZA_LensMultiply, FORZA_LensReflect and FORZA_LampCover MACOs into `drsp`."""
    from dsfforza.convert import lamp_shaders

    mul_specs = texturing.optics_mul_specs
    cov_specs = texturing.optics_cov_specs
    if not mul_specs and not cov_specs:
        return
    kids = list(drsp.children)
    at = max([i for i, e in enumerate(kids) if e.tag in ("TEXC", "MACO")], default=-1) + 1
    xor = 0xD7 if lod1 else 0x7D
    prefix = seed[:3] + bytes([seed[3] ^ xor])
    uid_n = 0
    added: list[Entry] = []

    for k, spec in enumerate(mul_specs):
        mul_uid = gloss_uid(prefix, uid_n)
        uid_n += 1
        refl_uid = gloss_uid(prefix, uid_n)
        uid_n += 1
        mul_maco = lamp_shaders.build_optics_maco(
            stream,
            glass_template,
            mul_uid,
            f"{lamp_shaders.MAT_PREFIX_MUL}{k}",
            lamp_shaders.UID_LENS_MUL,
            lamp_shaders.make_mul_marps(spec, installed.texture),
        )
        refl_gpch = lamp_shaders.UID_LENS_REFL_LOD1 if lod1 else lamp_shaders.UID_LENS_REFL_FULL
        refl_maco = lamp_shaders.build_optics_maco(
            stream,
            glass_template,
            refl_uid,
            f"{lamp_shaders.MAT_PREFIX_REFL}{'LOD1' if lod1 else 'Full'}_{k}",
            refl_gpch,
            lamp_shaders.make_refl_marps(spec, lod1=lod1),
        )
        added.extend([mul_maco, refl_maco])
        installed.materials[f"{OPTICS_MUL_PREFIX}{k}"] = mul_uid
        installed.layout[mul_uid] = (32, 7)
        installed.layout[refl_uid] = (32, 7)
        installed.mul_to_refl[mul_uid] = refl_uid
        installed.optics_order[mul_uid] = 0
        installed.optics_order[refl_uid] = 1

    for k, spec in enumerate(cov_specs):
        cov_uid = gloss_uid(prefix, uid_n)
        uid_n += 1
        cov_gpch = lamp_shaders.UID_LAMP_COVER_LOD1 if lod1 else lamp_shaders.UID_LAMP_COVER_FULL
        cov_maco = lamp_shaders.build_optics_maco(
            stream,
            glass_template,
            cov_uid,
            f"{lamp_shaders.MAT_PREFIX_COVER}{'LOD1' if lod1 else 'Full'}_{k}",
            cov_gpch,
            lamp_shaders.make_cover_marps(spec, installed.texture, lod1=lod1),
        )
        added.append(cov_maco)
        key = f"{OPTICS_COV_TEX_PREFIX}{k}" if spec.is_textured else f"{OPTICS_COV_PLAIN_PREFIX}{k}"
        installed.materials[key] = cov_uid
        installed.layout[cov_uid] = (32, 7)
        installed.optics_order[cov_uid] = -1 if spec.behind_lens else 3

    kids[at:at] = added
    drsp.children = kids


def _find_lights_template(stream, drsp: Entry | None, fallback: list[Entry] | None = None) -> Entry | None:
    if drsp is None:
        return None
    found = host_materials(stream, drsp)
    for other in fallback or ():
        for kind, value in host_materials(stream, other, lod1=True).items():
            found.setdefault(kind, value)
    return found[LIGHTS_MAT][0] if LIGHTS_MAT in found else None
