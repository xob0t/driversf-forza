"""Bind a texture plan to one vehicle entry and install its final DDS and lamp data."""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from dsfforza.convert.dsf_materials.base import (
    OPTICS_BACKING_PREFIX,
    OPTICS_COV_TEX_PREFIX,
    OPTICS_GLASS_PREFIX,
    PAINT_TEXEL_UV,
)
from dsfforza.convert.dsf_materials.emission import NativeLampBundle
from dsfforza.convert.dsf_materials.macos import (
    Installed,
    _patch_cover_emit_maco,
    _upsert_drsp_entry,
    gloss_uid,
    texture_entry,
)
from dsfforza.convert.dsf_materials.marp import current
from dsfforza.convert.dsf_materials.texturing import Texturing
from dsfforza.formats.chnk import Entry, child
from dsfforza.formats.vehicle_mesh import payload


@dataclass
class Binding:
    """Texturing bound to one entry's materials: what add_geometry needs."""

    texturing: Texturing
    installed: Installed
    _dds_template: bytes | None = None
    _dds_finalized: bool = True
    _uid_seed: bytes = b"\x00\x00\x00\x00"
    _lights_template: Entry | None = None
    _glass_template: Entry | None = None
    _lod1: bool = False
    decals: dict = field(default_factory=dict)

    @staticmethod
    def _split_tri_mask(mask: np.ndarray, ks, true_uid: bytes, false_uid: bytes) -> dict[bytes, object]:
        if ks is None:
            if not len(mask):
                return {}
            t_ks, f_ks, first_true = np.flatnonzero(mask), np.flatnonzero(~mask), bool(mask[0])
        else:
            k_arr = np.asarray(ks, dtype=np.int64)
            if not len(k_arr):
                return {}
            sel = mask[k_arr]
            t_ks, f_ks, first_true = k_arr[sel], k_arr[~sel], bool(sel[0])
        order = ((true_uid, t_ks), (false_uid, f_ks)) if first_true else ((false_uid, f_ks), (true_uid, t_ks))
        return {uid: arr for uid, arr in order if len(arr)}

    def sub_tri_materials(self, section, sub, material: bytes, lamps, ks=None) -> dict[bytes, object] | None:
        """Per-triangle material routing for the rare subsections whose triangles map to >1
        material UID without slicing geometry: (a) triangle-split trim/decal routes,
        (b) dual-end `lights_glass` covers (3 cars) and (c) backing/glass subsections whose
        triangles span >1 DSF `(b3, b2)` `BackingSpec`."""
        sid = id(sub)
        route = self.decals.get(sid)
        if route is not None and route.coarse is not None and route.coarse.any() and not route.coarse.all():
            from dsfforza.convert.decals import PREFIX

            coarse_uid = self.installed.materials[PREFIX + route.name + ".coarse"]
            return self._split_tri_mask(route.coarse, ks, coarse_uid, material)
        if route is not None and not route.selected.all():
            from dsfforza.convert.dsf_common import PAINT, PAINT_LOD1

            paint = PAINT_LOD1 if self._lod1 else PAINT
            return self._split_tri_mask(route.selected, ks, material, paint)
        dual = self.texturing.optics_cov_dual_end.get(sid)
        if dual is not None:
            f_uid = self.installed.materials.get(f"{OPTICS_COV_TEX_PREFIX}{dual[0]}")
            r_uid = self.installed.materials.get(f"{OPTICS_COV_TEX_PREFIX}{dual[1]}")
            if f_uid is not None and r_uid is not None and f_uid != r_uid:
                from dsfforza.formats.carbin import pool_arrays, sub_tri_array

                t_arr = sub_tri_array(sub)
                k_arr = np.arange(len(t_arr), dtype=np.int64) if ks is None else np.asarray(ks, dtype=np.int64)
                if not len(k_arr):
                    return {}
                pos = pool_arrays(section.vertices_for(sub))[0]
                t_sel = t_arr[k_arr]
                cz = (pos[t_sel[:, 0], 2] + pos[t_sel[:, 1], 2] + pos[t_sel[:, 2], 2]) / 3.0
                is_rear = cz > 0.0
                r_ks = k_arr[is_rear]
                f_ks = k_arr[~is_rear]
                order = ((r_uid, r_ks), (f_uid, f_ks)) if bool(is_rear[0]) else ((f_uid, f_ks), (r_uid, r_ks))
                return {uid: arr for uid, arr in order if len(arr)}
        lb_kinds = self.texturing.optics_sub_lb_map.get(sid)
        if lb_kinds is not None and lamps is not None:
            ks_iter = range(len(sub.triangles())) if ks is None else ks
            by_mat: dict[bytes, list[int]] = {}
            for k in ks_iter:
                lb = lamps.light_byte(sub, k)
                kind = lb_kinds.get(lb) or lb_kinds.get(0)
                uid = self.installed.materials.get(kind, material) if kind is not None else material
                by_mat.setdefault(uid, []).append(k)
            return by_mat
        return None

    def material(self, section, sub, shared: dict[str, bytes | None]) -> bytes | None:
        """DSF material UID for a subsection; `shared` maps the roles paint,
        glass, trim, tyre (and skip -> None) to DSF's shared materials."""
        if route := self.decals.get(id(sub)):
            from dsfforza.convert.decals import PREFIX

            name = route.name + ".coarse" if route.coarse is not None and route.coarse.all() else route.name
            return self.installed.materials[PREFIX + name]
        kind = self.texturing.material(section, sub)
        if kind in self.installed.materials:
            return self.installed.materials[kind]
        return shared.get(kind)

    @property
    def mul_to_refl(self) -> dict[bytes, bytes]:
        return self.installed.mul_to_refl

    @property
    def optics_order(self) -> dict[bytes, int]:
        return self.installed.optics_order

    def sub_uv_fn(self, section, sub):
        if route := self.decals.get(id(sub)):
            if route.regions is not None:
                return lambda k, _raw: (route.uv[k].tolist(), tuple(route.regions[k].tolist()))
            return lambda k, _raw: (route.uv[k].tolist(), "decal")
        return self.texturing.sub_uv_fn(section, sub)

    def sub_uv_batch(self, section, sub, k_arr, raw_uv0):
        if route := self.decals.get(id(sub)):
            if route.regions is not None:
                offsets, tag_ids = np.unique(route.regions[k_arr], axis=0, return_inverse=True)
                return None, route.uv[k_arr], tag_ids.reshape(-1), list(map(tuple, offsets))
            return None, route.uv[k_arr], None, ("decal",)
        return self.texturing.sub_uv_batch(section, sub, k_arr, raw_uv0)

    def triangle_uvs(self, section, sub, triangle_index: int, raw_uvs):
        return self.texturing.triangle_uvs(section, sub, triangle_index, raw_uvs)

    def _write_dds(self, stream, vehc: Entry) -> tuple[bytes, bytes | None]:
        """Encode the atlas DDS and install it on `vehc`'s TEXC; returns (dds, host_template)."""
        drsp = child(child(vehc, "MDXN"), "DRSP")
        texc = next(
            e
            for e in drsp.children
            if e.tag == "TEXC" and payload(stream, child(e, "UIDC"))[:8] == self.installed.texture
        )
        dxtc = child(texc, "DXTC")
        host = self._dds_template if self._dds_template is not None else payload(stream, dxtc)
        dds = self.texturing.dds(template=host)
        dxtc.payload = dds
        self._dds_finalized = True
        self._last_dds = dds
        return dds, host

    def install_dds_bytes(self, stream, vehc: Entry, dds: bytes) -> None:
        """Install pre-encoded DDS bytes on `vehc`'s TEXC (retry cache)."""
        drsp = child(child(vehc, "MDXN"), "DRSP")
        texc = next(
            e
            for e in drsp.children
            if e.tag == "TEXC" and payload(stream, child(e, "UIDC"))[:8] == self.installed.texture
        )
        child(texc, "DXTC").payload = dds
        self._dds_finalized = True
        self._last_dds = dds

    def finalize_dds(self, stream, vehc: Entry, log=None) -> bool:
        """Encode and install the atlas DDS if prepare(defer_dds=True) deferred it."""
        if self._dds_finalized:
            return False
        dds, host = self._write_dds(stream, vehc)
        if log is not None:
            log(
                f"{self.texturing.summary()}; texture {self.installed.texture.hex()}, "
                f"DDS {len(dds):#x} bytes (host {len(host) if host else 0:#x})"
            )
        return True

    def release_encode_caches(self) -> None:
        """Drop DDS/render scratch caches on the shared Texturing after final encoding."""
        self.texturing.__dict__.pop("_dds_reuse", None)
        self.texturing.__dict__.pop("_render_kept", None)

    def _shared_fh4_mul(self, stream, drsp, lens, fallback_uid: bytes) -> bytes:
        """Return the single shared `FORZA_LensMultiply` MACO UID for FH4 lenses,
        reusing an already-installed passive `detail_glass_fh4` MACO when its MARPs
        match identically, or installing one `FORZA_LensMultiply_FH4` MACO once."""
        from dsfforza.convert import lamp_shaders as ls
        from dsfforza.convert.dsf_materials.base import OPTICS_MUL_PREFIX

        want_marps = ls.make_mul_marps(lens, self.installed.texture)
        for i, s in enumerate(self.texturing.optics_mul_specs):
            if ls.make_mul_marps(s, self.installed.texture) == want_marps:
                existing = self.installed.materials.get(f"{OPTICS_MUL_PREFIX}{i}")
                if existing is not None:
                    return existing
        mul_maco = ls.build_optics_maco(
            stream,
            self._glass_template,
            fallback_uid,
            f"{ls.MAT_PREFIX_MUL}FH4",
            ls.UID_LENS_MUL,
            want_marps,
        )
        _upsert_drsp_entry(drsp, stream, "MACO", "MAHE", fallback_uid, mul_maco)
        self.installed.layout[fallback_uid] = (32, 7)
        self.installed.optics_order[fallback_uid] = 0
        return fallback_uid

    def _install_emitting_lens(self, stream, drsp, k, spec, shared_mul: bytes, refl: bytes):
        from dsfforza.convert import lamp_shaders as ls

        if self._glass_template is None:
            raise ValueError("Missing transparent lamp template")
        lod1 = self._lod1
        tag = "LOD1" if lod1 else "Full"
        lens = ls.lens_mul_spec("detail_glass_fh4", {})
        refl_maco = ls.build_optics_maco(
            stream,
            self._glass_template,
            refl,
            f"{ls.MAT_PREFIX_EMISSIVE_REFL}{tag}_{k}",
            ls.UID_EMISSIVE_REFL_LOD1 if lod1 else ls.UID_EMISSIVE_REFL_FULL,
            ls.make_refl_marps(lens, lod1=lod1, emitter=spec, tex_uid=self.installed.texture),
        )
        _upsert_drsp_entry(drsp, stream, "MACO", "MAHE", refl, refl_maco)
        self.installed.layout[refl] = (32, 7)
        self.installed.optics_order[refl] = 1
        self.installed.mul_to_refl[refl] = shared_mul
        self.installed.materials[f"{OPTICS_BACKING_PREFIX}{k}"] = refl

    def _install_backing_and_glass_macos(self, stream, vehc: Entry, data: NativeLampBundle) -> None:
        """Install deduplicated opaque `FORZA_LampBacking` and translucent `FORZA_LampGlass` MACOs."""
        from dsfforza.convert import lamp_shaders as ls

        drsp = child(child(vehc, "MDXN"), "DRSP")
        seed = self._uid_seed
        lod1 = self._lod1
        tag = "LOD1" if lod1 else "Full"
        if data.backing_specs and self._lights_template is not None:
            b_prefix = seed[:3] + bytes([seed[3] ^ (0xEA if lod1 else 0xE2)])
            shared_fh4_mul: bytes | None = None
            for k, spec in enumerate(data.backing_specs):
                uid = gloss_uid(b_prefix, k)
                if spec.emitting_lens:
                    if self._glass_template is None:
                        raise ValueError("Missing transparent lamp template")
                    if shared_fh4_mul is None:
                        lens = ls.lens_mul_spec("detail_glass_fh4", {})
                        shared_fh4_mul = self._shared_fh4_mul(stream, drsp, lens, uid)
                    refl = gloss_uid(b_prefix, len(data.backing_specs) + k)
                    self._install_emitting_lens(stream, drsp, k, spec, shared_fh4_mul, refl)
                    continue
                if spec.fh4_pbr is not None:
                    name = ls.MAT_PREFIX_FH4_BACKING
                    b_gpch = ls.UID_FH4_BACKING_LOD1 if lod1 else ls.UID_FH4_BACKING_FULL
                else:
                    name = ls.MAT_PREFIX_BACKING
                    b_gpch = ls.UID_LAMP_BACKING_LOD1 if lod1 else ls.UID_LAMP_BACKING_FULL
                maco = ls.build_optics_maco(
                    stream,
                    self._lights_template,
                    uid,
                    f"{name}{tag}_{k}",
                    b_gpch,
                    ls.make_backing_marps(spec, self.installed.texture, lod1=lod1, translucent=False),
                    opaque=True,
                )
                _upsert_drsp_entry(drsp, stream, "MACO", "MAHE", uid, maco)
                self.installed.materials[f"{OPTICS_BACKING_PREFIX}{k}"] = uid
                self.installed.layout[uid] = (32, 5)
        if data.glass_specs and self._glass_template is not None:
            g_gpch = ls.UID_LAMP_GLASS_LOD1 if lod1 else ls.UID_LAMP_GLASS_FULL
            g_prefix = seed[:3] + bytes([seed[3] ^ (0xEB if lod1 else 0xE3)])
            for k, spec in enumerate(data.glass_specs):
                uid = gloss_uid(g_prefix, k)
                maco = ls.build_optics_maco(
                    stream,
                    self._glass_template,
                    uid,
                    f"{ls.MAT_PREFIX_LAMP_GLASS}{tag}_{k}",
                    g_gpch,
                    ls.make_lamp_glass_marps(spec, self.installed.texture, lod1=lod1),
                    opaque=False,
                )
                _upsert_drsp_entry(drsp, stream, "MACO", "MAHE", uid, maco)
                self.installed.materials[f"{OPTICS_GLASS_PREFIX}{k}"] = uid
                self.installed.layout[uid] = (32, 7)
                self.installed.optics_order[uid] = -2 if spec.behind_lens else 2

    def install_native_lamps_data(
        self,
        stream,
        full_vehc: Entry,
        exterior_vehc: Entry | None,
        ext_binding: Binding | None,
        data: NativeLampBundle | None,
    ) -> bool:
        """Install v4 `FORZA_LampBacking` + `FORZA_LampGlass` MACOs and patch unsplit per-end
        `FORZA_LampCover` MACOs in-place with their 4-channel `g_texCoverEmitMap` (zero cloning)."""
        if data is None:
            return False
        t = self.texturing
        t.optics_backing_specs = list(data.backing_specs)
        t.optics_glass_specs = list(data.glass_specs)
        t.optics_backing_map = dict(data.backing_map)
        t.optics_glass_map = dict(data.glass_map)
        t.optics_sub_lb_map = {k: dict(v) for k, v in data.sub_lb_map.items()}

        self._install_backing_and_glass_macos(stream, full_vehc, data)
        if exterior_vehc is not None and ext_binding is not None:
            ext_binding._install_backing_and_glass_macos(stream, exterior_vehc, data)

        if data.cover_emits:
            seed = self._uid_seed
            full_drsp = child(child(full_vehc, "MDXN"), "DRSP")
            host_texc = next(
                e
                for e in full_drsp.children
                if e.tag == "TEXC" and payload(stream, child(e, "UIDC"))[:8] == self.installed.texture
            )
            full_macos = {current(stream, child(e, "MAHE"))[:8]: e for e in full_drsp.children if e.tag == "MACO"}
            ext_drsp = child(child(exterior_vehc, "MDXN"), "DRSP") if exterior_vehc is not None else None
            ext_macos = (
                {current(stream, child(e, "MAHE"))[:8]: e for e in ext_drsp.children if e.tag == "MACO"}
                if ext_drsp is not None
                else {}
            )
            for end_idx, (_end, ce) in enumerate(sorted(data.cover_emits.items())):
                emit_uid = gloss_uid(seed[:3] + bytes([seed[3] ^ 0xE7]), end_idx)
                _upsert_drsp_entry(
                    full_drsp, stream, "TEXC", "UIDC", emit_uid, texture_entry(host_texc, ce.dds, emit_uid)
                )
                for k in sorted(ce.cov_specs):
                    key = f"{OPTICS_COV_TEX_PREFIX}{k}"
                    uid = self.installed.materials.get(key)
                    if uid is not None and uid in full_macos:
                        _patch_cover_emit_maco(stream, full_macos[uid], emit_uid, ce.emit_uv, ce.channels)
                    if ext_binding is not None:
                        ext_uid = ext_binding.installed.materials.get(key)
                        if ext_uid is not None and ext_uid in ext_macos:
                            _patch_cover_emit_maco(stream, ext_macos[ext_uid], emit_uid, ce.emit_uv, ce.channels)
        return True

    def install_native_lamps(
        self,
        stream,
        full_vehc: Entry,
        exterior_vehc: Entry | None,
        ext_binding: Binding | None,
        sections,
        lamps=None,
        place=None,
    ) -> NativeLampBundle | None:
        """Build and install v4 `FORZA_LampBacking`, `FORZA_LampGlass`, and unsplit `FORZA_LampCover`
        4-channel cross-term emit maps from the finalized `LampPlan`."""
        data = self.texturing.build_native_lamp_bundle(sections, lamps, place=place)
        if data is not None:
            self.install_native_lamps_data(stream, full_vehc, exterior_vehc, ext_binding, data)
        return data

    @property
    def paint_uv(self) -> tuple[float, float]:
        # The paint block of the shared paint texture, whatever the mode (the
        # atlas's plain cell was wrong: paint doesn't sample the vehicle texture).
        return PAINT_TEXEL_UV

    @property
    def layout(self) -> dict[bytes, tuple[int, int]]:
        return self.installed.layout
