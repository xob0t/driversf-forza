"""Prepare matching full and exterior material bindings for the converter."""

from __future__ import annotations

import struct
from pathlib import Path

from dsfforza.convert import forza_materials as fm
from dsfforza.convert.dsf_materials.base import DEFAULT_PLAIN, DEFAULT_SIZE, GLASS_TEMPLATES
from dsfforza.convert.dsf_materials.binding import Binding
from dsfforza.convert.dsf_materials.macos import (
    Installed,
    _find_lights_template,
    _install_optics_macos,
    _with_wheel_rims,
    gloss_uid,
    host_texture,
    install_exterior,
    install_full,
)
from dsfforza.convert.dsf_materials.texturing import Texturing
from dsfforza.convert.dsf_materials.wheel import SPOKE_DISC_MATERIALS, WHEEL_RIM_TEMPLATES
from dsfforza.formats.chnk import Entry, child
from dsfforza.formats.dds import DEFAULT_MIPS


def _prepare_ext_binding(
    stream,
    exterior_vehc: Entry | None,
    interior_vehc: Entry | None,
    full_drsp: Entry,
    full: Installed,
    t: Texturing,
    seed: bytes,
    blur_ext,
    wheel_rims_ext,
    ext_glass_tpl: Entry | None,
    host: bytes | None,
    *,
    use_native_optics: bool,
    defer_dds: bool,
) -> Binding | None:
    if exterior_vehc is None:
        return None
    ext_drsp = child(child(exterior_vehc, "MDXN"), "DRSP")
    fallback = ([child(child(interior_vehc, "MDXN"), "DRSP")] if interior_vehc is not None else []) + [full_drsp]
    ext = install_exterior(
        stream,
        ext_drsp,
        full,
        fallback=fallback,
        gloss=t.gloss_materials,
        gloss_prefix=seed[:3] + bytes([seed[3] ^ 0xC3]),
        blur=blur_ext,
    )
    _with_wheel_rims(stream, ext_drsp, ext, wheel_rims_ext, lod1=True)
    ext_lights_tpl = _find_lights_template(stream, ext_drsp, fallback)
    if use_native_optics:
        _install_optics_macos(stream, ext_drsp, ext, t, seed, ext_glass_tpl, lod1=True)
    return Binding(
        t,
        ext,
        _dds_template=host,
        _dds_finalized=not defer_dds,
        _uid_seed=seed,
        _lights_template=ext_lights_tpl,
        _glass_template=ext_glass_tpl,
        _lod1=True,
    )


def _atlas_dims(host: bytes | None, size: tuple[int, int] | None, mips: int | None) -> tuple[tuple[int, int], int]:
    if host is None:
        return size or DEFAULT_SIZE, mips or DEFAULT_MIPS
    height, width = struct.unpack_from("<II", host, 12)
    return size or (width, height), mips or struct.unpack_from("<I", host, 28)[0] or DEFAULT_MIPS


def _install_wheel_blur_order(installed: Installed, t: Texturing, *, lod1: bool) -> None:
    if not getattr(t, "wheel_blur_enabled", False):
        return
    from dsfforza.convert.dsf_common import SPOKE_DISC, SPOKE_DISC_LOD1, WHEEL_BLUR_SHARED, WHEEL_BLUR_SHARED_LOD1

    installed.optics_order.setdefault(WHEEL_BLUR_SHARED_LOD1 if lod1 else WHEEL_BLUR_SHARED, 0)
    installed.optics_order.setdefault(SPOKE_DISC_LOD1 if lod1 else SPOKE_DISC, 2)


def _wheel_rims_arg(t: Texturing, blur_materials: dict, seed: bytes, n: int, xor: int):
    specs = getattr(t, "wheel_rim_specs", None)
    if not specs:
        return None
    source = blur_materials.get(WHEEL_RIM_TEMPLATES[n]) or blur_materials.get(SPOKE_DISC_MATERIALS[n])
    if source is None:
        return None
    return (source, specs, seed[:3] + bytes([seed[3] ^ xor]))


def prepare(
    stream,
    full_vehc: Entry,
    exterior_vehc: Entry | None,
    car_dir: Path,
    sections,
    lods,
    size: tuple[int, int] | None = None,
    mips: int | None = None,
    log=print,
    interior_vehc: Entry | None = None,
    wheels=None,
    uid_seed: bytes | None = None,
    blur_materials: dict | None = None,
    rotor_fits: dict | None = None,
    *,
    brake_rotors: bool | str = True,
    defer_dds: bool = False,
    retry_cache: dict | None = None,
    glass_materials: dict | None = None,
    shared_rim=None,
) -> tuple[Binding, Binding | None]:
    """Plan and encode the car's atlas and install it in a host vehicle's full
    entry (and its clean exterior entry). Call before rebuilding the DRSPs,
    and keep the entries' TEXC/MACO (forza2dsf.rebuild_drsp with
    keep_host_materials=True). Atlas size and mip count default to the host
    chassis texture's, leaving the entry size unchanged.
    wheels: (wheel sections, LODs), see Texturing.plan. blur_materials: the shared
    SpokeDisc MACOs (shared_macos(SPOKE_DISC_MATERIALS)); with them the wheel's blur disc
    samples Forza's spinning-wheel picture (Texturing.plan(wheel_blur=True)). rotor_fits:
    axle -> the wheel part's fit (Texturing.rotor_fits)."""
    full_drsp = child(child(full_vehc, "MDXN"), "DRSP")
    host = host_texture(stream, full_drsp)
    size, mips = _atlas_dims(host, size, mips)
    # The atlas's background and plain cell: the Desanne's neutral texel (paint
    # itself samples the shared paint texture, PAINT_TEXEL_UV).
    plain = DEFAULT_PLAIN
    blur_materials = blur_materials or {}
    glass_materials = glass_materials or {}
    use_blur = all(u in blur_materials for u in SPOKE_DISC_MATERIALS)
    use_native_optics = all(u in glass_materials for u in GLASS_TEMPLATES)
    tex_key = (
        (
            "tex_plan",
            tuple(sorted(lods)),
            tuple(sorted(wheels[1])) if wheels is not None else (),
            tuple(id(s) for s in wheels[0]) if wheels is not None else (),
            tuple(id(s) for s in shared_rim) if shared_rim is not None else (),
            use_blur,
            use_native_optics,
            size,
            mips,
            tuple(sorted((rotor_fits or {}).items())),
            brake_rotors,
            tuple(id(s) for s in sections),
        )
        if retry_cache is not None
        else None
    )
    t = retry_cache.get(tex_key) if tex_key is not None else None
    if t is None:
        t = Texturing(
            Path(car_dir),
            size=size,
            mips=mips,
            plain=plain,
            rotor_fits=dict(rotor_fits or {}),
            brake_rotors=brake_rotors,
            native_decals=True,
            native_optics=use_native_optics,
        )
        t.plan(sections, set(lods), wheels=wheels, wheel_blur=use_blur, shared_rim=shared_rim)
        if tex_key is not None:
            retry_cache[tex_key] = t
    if wheels is not None and fm.WHEEL not in t.families:
        log(f"no {fm.FAMILY_FILES[fm.WHEEL][0]} in {car_dir}: rims keep flat swatches")
    if defer_dds:
        dds = None
    else:
        dds_key = ("tex_dds", tex_key, host) if tex_key is not None else None
        dds = retry_cache.get(dds_key) if dds_key is not None else None
        if dds is None:
            dds = t.dds(template=host)
            if dds_key is not None:
                retry_cache[dds_key] = dds
    # The gloss materials' UIDs: the car's own (uid_seed, forza2dsf.Builder's), apart for each entry.
    seed = uid_seed or b"\x00\x00\x00\x00"
    blurred = fm.WHEEL_BLUR in t.families

    def blur(n: int, xor: int):
        source = blur_materials.get(SPOKE_DISC_MATERIALS[n])
        if not (blurred and source):
            return None
        uid = gloss_uid(seed[:3] + bytes([seed[3] ^ xor]), 0)
        return (source, uid, t.wheel_blur_params, n == 1)

    full = install_full(
        stream,
        full_drsp,
        dds,
        gloss=t.gloss_materials,
        gloss_prefix=seed[:3] + bytes([seed[3] ^ 0x3C]),
        blur=blur(0, 0x5B),
    )
    _with_wheel_rims(stream, full_drsp, full, _wheel_rims_arg(t, blur_materials, seed, 0, 0x4A), lod1=False)
    _install_wheel_blur_order(full, t, lod1=False)
    if use_native_optics:
        _install_optics_macos(stream, full_drsp, full, t, seed, glass_materials[GLASS_TEMPLATES[0]], lod1=False)
    if t.gloss_materials:
        log(
            "gloss materials (Lights copies; intensity/power/reflection/fresnel power/bias): "
            + "; ".join(
                f"{n}: {m.intensity:g}/{m.power:g}/{m.reflection:g}/{m.fresnel_power:g}/{m.bias:g}"
                for n, m in enumerate(t.gloss_materials)
            )
            + " for "
            + ", ".join(f"{k} {v}" for k, v in sorted(t.gloss_report.items()))
        )
    full_lights_tpl = _find_lights_template(stream, full_drsp)
    full_glass_tpl = glass_materials.get(GLASS_TEMPLATES[0]) if use_native_optics else None
    ext_glass_tpl = glass_materials.get(GLASS_TEMPLATES[1]) if use_native_optics else None
    ext_binding = _prepare_ext_binding(
        stream,
        exterior_vehc,
        interior_vehc,
        full_drsp,
        full,
        t,
        seed,
        blur(1, 0xB5),
        _wheel_rims_arg(t, blur_materials, seed, 1, 0x4B),
        ext_glass_tpl,
        host,
        use_native_optics=use_native_optics,
        defer_dds=defer_dds,
    )
    if ext_binding is not None:
        _install_wheel_blur_order(ext_binding.installed, t, lod1=True)
    if not defer_dds:
        log(
            f"{t.summary()}; texture {full.texture.hex()}, DDS {len(dds):#x} bytes (host {len(host) if host else 0:#x})"
        )
    full_binding = Binding(
        t,
        full,
        _dds_template=host,
        _dds_finalized=not defer_dds,
        _uid_seed=seed,
        _lights_template=full_lights_tpl,
        _glass_template=full_glass_tpl,
        _lod1=False,
    )
    if use_native_optics and not defer_dds:
        full_binding.install_native_lamps(stream, full_vehc, exterior_vehc, ext_binding, sections, None)
    return full_binding, ext_binding
