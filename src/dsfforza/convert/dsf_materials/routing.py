"""Resolve materials and map subsection and triangle UVs to the atlas."""

from __future__ import annotations

import math

import numpy as np

from dsfforza.convert import forza_materials as fm
from dsfforza.convert.dsf_materials.base import (
    CHASSIS,
    DROP,
    GREY_TECHNIQUES,
    LIGHTS_MAT,
    OPTICS_BACKING_PREFIX,
    OPTICS_COV_PLAIN_PREFIX,
    OPTICS_COV_TEX_PREFIX,
    OPTICS_GLASS_PREFIX,
    OPTICS_MUL_PREFIX,
)
from dsfforza.convert.dsf_materials.gloss import GLOSS_PREFIX
from dsfforza.convert.dsf_materials.regions import PAD, SOLID_CELL
from dsfforza.convert.dsf_materials.tiles import TileWrapped, lights_image, triangle_uv, unwrap_tiles
from dsfforza.convert.dsf_materials.wheel import WHEEL_BLUR_MAT, WHEEL_RIM_PREFIX, _srgb_encode


def is_atlas_kind(kind) -> bool:
    """Texturing.material kinds drawn through the atlas: the host Chassis and Lights
    materials, the gloss copies of the Lights one (GLOSS_PREFIX), the wheel sharp rims
    (WHEEL_RIM_PREFIX), the wheel's blur disc (WHEEL_BLUR_MAT), and textured native
    lamp-optics materials (OPTICS_MUL_PREFIX, OPTICS_COV_TEX_PREFIX,
    OPTICS_BACKING_PREFIX, OPTICS_GLASS_PREFIX)."""
    return kind in (CHASSIS, LIGHTS_MAT, WHEEL_BLUR_MAT) or (
        isinstance(kind, str)
        and kind.startswith(
            (
                GLOSS_PREFIX,
                WHEEL_RIM_PREFIX,
                OPTICS_MUL_PREFIX,
                OPTICS_COV_TEX_PREFIX,
                OPTICS_BACKING_PREFIX,
                OPTICS_GLASS_PREFIX,
            )
        )
    )


class _RoutingMixin:
    def _resolve(self, section, sub) -> fm.SubMaterial:
        if id(section) in self.wheel_ids:
            m = fm.resolve(section, sub, fm.classify_wheel)
            chrome_diff = fm.chrome_diffuse_scale(self._wheel_settings(), sub.material)
            if chrome_diff is not None and m.family == fm.WHEEL:
                # Confirmed-static (FH1 ps 0xe9304 / 0xe9ae8, FM4 ps 0x44d48): chrome_rim and
                # chrome_rim_V2 have no baseSampler fetch; their diffuse albedo is scalar
                # ChromeDiffuseScale in linear light, encoded to sRGB for DSF's sRGB sampler.
                import dataclasses

                c = int(round(float(_srgb_encode(np.array(chrome_diff))) * 255.0))
                return dataclasses.replace(m, kind="swatch", colour=(c, c, c, 255))
            return m
        m = fm.resolve(section, sub, self.classifier or fm.classify)
        technique, scale = fm.technique_scale(m.technique)
        if scale != 1.0 and m.family:
            import dataclasses

            m = dataclasses.replace(m, family=fm.scaled_family(m.family, scale))
        if technique in GREY_TECHNIQUES and self.atlases is not None and m.kind == "textured":
            return self._art_swatch(section, sub, m)
        tiling_lamp = m.role == fm.TEXTURED and fm.base_family(m.family) == fm.LIGHTS and m.kind == "tiling"
        if tiling_lamp and self.atlases is not None and self.classifier is None:
            return unwrap_tiles(section, sub, m, lights_image(self.atlases)) or self._tiling_swatch(section, sub, m)
        return m

    def _uses_atlas(self, m: fm.SubMaterial) -> bool:
        if m.family is None or m.family not in self.families:
            return False
        return m.role == fm.TEXTURED

    # -- per-subsection answers --
    def submaterial(self, section, sub) -> fm.SubMaterial:
        """The subsection's material as plan() resolved it, also when a later pass (plates,
        damage.split_exposed) hands it in inside a new section object; a subsection those
        passes make (a plate, a split piece) is a new object, resolved here. Resolved again,
        a planned subsection lost what plan() decided after _resolve, and with no atlas cell
        it drew as shared trim in the exterior entry, the one the player's car draws:
        - a tiling lamp part sampled the Lights atlas after lenses.bake had written into it
          and a plain lamp swatch had no colour (the Mustang GT 05's head lamp bowls never
          glowed, issue #158), and lamp glass baked as a lens (_bake_lenses) drew as window
          glass;
        - trim artwork (trim_art) became a fresh grey swatch (_art_swatch) or, drawn flat
          (art_flat), its textured self, and never reached its gloss material (issue #173)."""
        key = (id(section), id(sub))
        if key not in self.resolved:
            planned = self.planned.get(id(sub))
            self.resolved[key] = planned[1] if planned and planned[0] is sub else self._resolve(section, sub)
        return self.resolved[key]

    @property
    def native_lens_subs(self) -> frozenset[int]:
        """id(sub) of subsections rendered via native GPU optics (cannot emit light themselves)."""
        return frozenset(self.optics_mul_map) | frozenset(self.optics_cov_map)

    def material(self, section, sub) -> str:
        sid = id(sub)
        if sid in self.cutout:
            return fm.SKIP
        m = self.submaterial(section, sub)
        has_tex = (m.kind == "textured" and sid in self.atlas_subs) or (m.kind == "swatch" and self._has_cell(m))
        if sid in self.optics_mul_map and has_tex:
            return f"{OPTICS_MUL_PREFIX}{self.optics_mul_map[sid]}"
        if sid in self.optics_cov_map:
            idx = self.optics_cov_map[sid]
            spec = self.optics_cov_specs[idx]
            if not spec.is_textured:
                return f"{OPTICS_COV_PLAIN_PREFIX}{idx}"
            if has_tex:
                return f"{OPTICS_COV_TEX_PREFIX}{idx}"
        if sid in self.optics_backing_map and has_tex:
            return f"{OPTICS_BACKING_PREFIX}{self.optics_backing_map[sid]}"
        if sid in self.optics_glass_map and has_tex:
            return f"{OPTICS_GLASS_PREFIX}{self.optics_glass_map[sid]}"
        if self._uses_atlas(m) and has_tex:
            if m.family in (fm.LIGHTS, fm.LIGHTS_RAW):
                return LIGHTS_MAT
            if m.family == fm.WHEEL_BLUR:
                return WHEEL_BLUR_MAT
            if sid in self.wheel_rim_map:
                return f"{WHEEL_RIM_PREFIX}{self.wheel_rim_map[sid]}"
            if sid in self.gloss:
                return f"{GLOSS_PREFIX}{self.gloss[sid]}"
            return CHASSIS
        if m.role == fm.TEXTURED:
            return fm.TRIM  # tiling/procedural lamp parts: untextured
        return m.role

    def _has_cell(self, m: fm.SubMaterial) -> bool:
        """Whether a swatch has its colour cell: a subsection at a LOD plan() didn't lay
        out (the cockpit's shell of exterior sections) has none; a trim_art grey cell
        there gets a colour from _resolve all the same, and draws as shared trim."""
        return m.colour is not None and ("swatch",) + self._convert_texel(m.family, *m.colour) in self.solids

    def solid_uv(self, key) -> tuple[float, float]:
        x, y = self.solids[key]
        return (x + SOLID_CELL / 2) / self.size[0], (y + SOLID_CELL / 2) / self.size[1]

    @property
    def paint_uv(self) -> tuple[float, float]:
        return self.solid_uv(("paint",))

    def sub_uv_fn(self, section, sub):
        """Fast per-subsection triangle_uvs callable (hoists submaterial/material/region setup)."""
        sub_id = id(sub)
        dropped = self.dropped
        m = self.submaterial(section, sub)
        is_atlas = is_atlas_kind(self.material(section, sub))
        is_tile = isinstance(m, TileWrapped)
        m_uv = m.uv
        if not is_atlas:
            if not dropped:
                if is_tile:
                    return lambda _k, raw: (m.triangle(raw), None)
                return lambda _k, raw: ([m_uv(r) for r in raw], None)

            def _non_atlas(k, raw):
                if (sub_id, k) in dropped:
                    return None, DROP
                return (m.triangle(raw) if is_tile else [m_uv(r) for r in raw]), None

            return _non_atlas
        if m.kind == "swatch":
            key = ("swatch",) + self._convert_texel(m.family, *m.colour)
            suv = self.solid_uv(key)
            if not dropped:
                return lambda _k, raw, _suv=suv, _key=key: ([_suv] * len(raw), _key)

            def _swatch(k, raw, _suv=suv, _key=key):
                if (sub_id, k) in dropped:
                    return None, DROP
                return [_suv] * len(raw), _key

            return _swatch
        family = m.family
        regions = self.regions[family]
        sub_own = self._sub_owners(sub_id)
        owners = self.owners
        src_size = self.src_sizes[family]
        dst_size = self.size
        scales = [self._scale_of(r) for r in regions]
        tags = [(family, i) for i in range(len(regions))]
        sub_dropped = self._sub_dropped(sub_id) if dropped else None

        def _atlas_fn(k, raw):
            if sub_dropped is not None and k in sub_dropped:
                return None, DROP
            n = sub_own if isinstance(sub_own, int) else (sub_own[k] if sub_own is not None else owners[(sub_id, k)])
            rmap = regions[n].map
            sc = scales[n]
            uvs = m.triangle(raw) if is_tile else [m_uv(r0) for r0 in raw]
            mapped = [rmap(min(1.0, max(0.0, u)), min(1.0, max(0.0, v)), src_size, sc, dst_size) for u, v in uvs]
            return mapped, ((family, n, m.tile(raw)) if is_tile else tags[n])

        return _atlas_fn

    def _sub_owners(self, sub_id: int):
        """Cached per-sub owner lookup: single region index int, or {k: region_idx}."""
        cache = self.__dict__.get("_owners_by_sub")
        if cache is None:
            tmp: dict[int, dict[int, int]] = {}
            for (sid, k), n in self.owners.items():
                tmp.setdefault(sid, {})[k] = n
            cache = {}
            for sid, d in tmp.items():
                vals = set(d.values())
                cache[sid] = next(iter(vals)) if len(vals) == 1 else d
            self._owners_by_sub = cache
        return cache.get(sub_id)

    def _sub_dropped(self, sub_id: int) -> set[int] | None:
        if not self.dropped:
            return None
        cache = self.__dict__.get("_dropped_by_sub")
        if cache is None:
            cache = {}
            for sid, k in self.dropped:
                cache.setdefault(sid, set()).add(k)
            self._dropped_by_sub = cache
        return cache.get(sub_id)

    def _sub_uv_tile_wrapped(self, m: TileWrapped, u_raw, v_raw):
        """Apply TileWrapped per-triangle tile shift, clamp, and collapse to (T, 3) UVs."""
        # Fast float64 sum for interior triangles; recompute integer-boundary centroids with
        # Python's compensated sum() so TileWrapped.tile() parity holds to the last bit.
        u_mean = ((u_raw[:, 0] + u_raw[:, 1]) + u_raw[:, 2]) / 3.0
        v_mean = ((v_raw[:, 0] + v_raw[:, 1]) + v_raw[:, 2]) / 3.0
        tx = np.floor(u_mean).astype(np.int64)
        ty = np.floor(v_mean).astype(np.int64)
        if m.collapse is not None:
            if m.collapse[0] == 0:
                tx = np.zeros_like(tx)
            else:
                ty = np.zeros_like(ty)
        if m.collapse is None or m.collapse[0] != 0:
            amb_u = np.flatnonzero(np.abs(u_mean - np.rint(u_mean)) < 1e-12)
            for idx in amb_u.tolist():
                tx[idx] = math.floor(sum(u_raw[idx].tolist()) / 3)
        if m.collapse is None or m.collapse[0] != 1:
            amb_v = np.flatnonzero(np.abs(v_mean - np.rint(v_mean)) < 1e-12)
            for idx in amb_v.tolist():
                ty[idx] = math.floor(sum(v_raw[idx].tolist()) / 3)
        u_s = u_raw - tx[:, None]
        v_s = v_raw - ty[:, None]
        u = np.where(np.isnan(u_s), 0.0, np.clip(u_s, 0.0, 1.0))
        v = np.where(np.isnan(v_s), 0.0, np.clip(v_s, 0.0, 1.0))
        if m.collapse is not None:
            if m.collapse[0] == 0:
                u[:] = m.collapse[1]
            else:
                v[:] = m.collapse[1]
        return u, v, tx, ty

    def sub_uv_batch(self, section, sub, k_arr, raw_uv0):
        """Vectorized batch equivalent of sub_uv_fn (including TileWrapped)."""
        m = self.submaterial(section, sub)
        is_tw = isinstance(m, TileWrapped)
        sub_id = id(sub)
        sub_drop = self._sub_dropped(sub_id)
        if sub_drop:
            keep = np.fromiter((int(k) not in sub_drop for k in k_arr.tolist()), dtype=bool, count=len(k_arr))
            if not keep.any():
                return keep, None, None, (None,)
            k_arr = k_arr[keep]
            raw_uv0 = raw_uv0[keep]
        else:
            keep = None
        is_atlas = is_atlas_kind(self.material(section, sub))
        x_off, x_scale, y_off, y_scale = m.uv_transform
        u_raw = raw_uv0[:, :, 0] * x_scale + x_off
        v_raw = raw_uv0[:, :, 1] * y_scale + y_off
        if is_tw:
            u, v, tx, ty = self._sub_uv_tile_wrapped(m, u_raw, v_raw)
        else:
            u, v, tx, ty = u_raw, v_raw, None, None
        if not is_atlas:
            return keep, np.stack((u, v), axis=2), None, (None,)
        if m.kind == "swatch":
            key = ("swatch",) + self._convert_texel(m.family, *m.colour)
            return keep, self.solid_uv(key), None, (key,)
        family = m.family
        regions = self.regions[family]
        src_w, src_h = self.src_sizes[family]
        dst_w, dst_h = self.size
        if not is_tw:
            # Match scalar min(1.0, max(0.0, x)) which clamps NaN to 0.0 (np.clip preserves NaN).
            u = np.where(np.isnan(u), 0.0, np.clip(u, 0.0, 1.0))
            v = np.where(np.isnan(v), 0.0, np.clip(v, 0.0, 1.0))
        own = self._sub_owners(sub_id)
        if isinstance(own, int):
            r = regions[own]
            sc = self._scale_of(r)
            mx = (r.dst[0] + PAD + (u * src_w - r.src[0]) * sc) / dst_w
            my = (r.dst[1] + PAD + (v * src_h - r.src[1]) * sc) / dst_h
            if not is_tw:
                return keep, np.stack((mx, my), axis=2), None, ((family, own),)
            reg_arr = np.full(len(tx), own, dtype=np.int64)
        else:
            reg_idx = np.fromiter((own[int(k)] for k in k_arr.tolist()), dtype=np.int32, count=len(k_arr))
            scales = np.array([self._scale_of(r) for r in regions], dtype=np.float64)
            dst_x = np.array([r.dst[0] for r in regions], dtype=np.float64)
            dst_y = np.array([r.dst[1] for r in regions], dtype=np.float64)
            src_x = np.array([r.src[0] for r in regions], dtype=np.float64)
            src_y = np.array([r.src[1] for r in regions], dtype=np.float64)
            sc = scales[reg_idx][:, None]
            mx = (dst_x[reg_idx][:, None] + PAD + (u * src_w - src_x[reg_idx][:, None]) * sc) / dst_w
            my = (dst_y[reg_idx][:, None] + PAD + (v * src_h - src_y[reg_idx][:, None]) * sc) / dst_h
            if not is_tw:
                tags = tuple((family, i) for i in range(len(regions)))
                return keep, np.stack((mx, my), axis=2), reg_idx, tags
            reg_arr = reg_idx.astype(np.int64)
        uniq_rows, tag_ids = np.unique(np.column_stack((reg_arr, tx, ty)), axis=0, return_inverse=True)
        tags = tuple((family, int(r), (int(cx), int(cy))) for r, cx, cy in uniq_rows.tolist())
        return keep, np.stack((mx, my), axis=2), tag_ids.astype(np.int32), tags

    def triangle_uvs(self, section, sub, triangle_index: int, raw_uvs) -> tuple[list, object]:
        """Atlas UVs for one triangle of a textured subsection (forza UVs
        transformed for anything else), plus a tag for vertex sharing; the
        tag is DROP for triangles to leave out."""
        if (id(sub), triangle_index) in self.dropped:
            return None, DROP
        m = self.submaterial(section, sub)
        uvs = triangle_uv(m, raw_uvs)
        if not is_atlas_kind(self.material(section, sub)):
            return uvs, None
        if m.kind == "swatch":
            key = ("swatch",) + self._convert_texel(m.family, *m.colour)
            return [self.solid_uv(key)] * len(uvs), key
        sub_own = self._sub_owners(id(sub))
        if isinstance(sub_own, int):
            n = sub_own
        elif sub_own is not None:
            n = sub_own[triangle_index]
        else:
            n = self.owners[(id(sub), triangle_index)]
        region = self.regions[m.family][n]
        mapped = [
            region.map(
                min(1.0, max(0.0, u)),
                min(1.0, max(0.0, v)),
                self.src_sizes[m.family],
                self._scale_of(region),
                self.size,
            )
            for u, v in uvs
        ]
        if isinstance(m, TileWrapped):
            # A vertex in triangles laid from two tiles has a UV in each.
            return mapped, (m.family, n, m.tile(raw_uvs))
        return mapped, (m.family, n)
