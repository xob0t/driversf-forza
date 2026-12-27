"""Lay out atlas regions and swatches with per-family scales and texel density floors."""

from __future__ import annotations

import math

import numpy as np

from dsfforza.convert import forza_materials as fm
from dsfforza.convert.dsf_materials.regions import (
    FLOOR_DENSITY,
    FLOOR_MAX_SHARE,
    FLOOR_MIN_AREA,
    FLOOR_MIN_COVER,
    PAD,
    SOLID_CELL,
    Region,
    _find_regions_arr,
    _round_up,
    find_regions,
    skyline_pack,
)


class _LayoutMixin:
    def _resolve(self, section, sub) -> fm.SubMaterial:
        """Separate trim pictures from paint before the planner collects families."""
        m = super()._resolve(section, sub)
        if (
            self.atlases is not None
            and m.kind == "textured"
            and m.technique.startswith(("dsf_trim_art", "dsf_trim_detail"))
        ):
            from dsfforza.convert import trim_art

            source = fm.technique_source(m.technique).lower()
            if source in trim_art.BASE_RGB_TRIMS and fm.base_family(m.family) == fm.NODAMAGE:
                _, scale = fm.technique_scale(m.technique)
                m.family = self._trim_family(scale, premultiply=source in trim_art.PREMUL_ALPHA_TRIMS)
        return m

    def _art_swatch(self, section, sub, m: fm.SubMaterial) -> fm.SubMaterial:
        """Mean shader colour under the triangles, including pictures flattened for space."""
        import dataclasses

        from dsfforza.convert import trim_art

        source = fm.technique_source(m.technique).lower()
        chart = source in trim_art.BASE_RGB_TRIMS and fm.base_family(m.family) == fm.NODAMAGE
        w, h, rgba = self.atlases.get(fm.NODAMAGE if chart else m.family)
        image = np.frombuffer(rgba, dtype=np.uint8).reshape(h, w, 4)
        pool = section.vertices_for(sub)
        from dsfforza.formats.carbin import sub_tri_array

        ys, xs, _ = trim_art.triangles_cells(image.shape, trim_art.texel_points(m, pool, sub_tri_array(sub), w, h))
        texels = image[ys, xs]
        if chart:
            _, scale = fm.technique_scale(m.technique)
            rgb = trim_art.chart_rgb(texels, scale, premultiply=source in trim_art.PREMUL_ALPHA_TRIMS)
            colour = (*map(round, rgb.mean(0)), 255)
        else:
            colour = tuple(map(round, texels.mean(0)))
        return dataclasses.replace(m, kind="swatch", colour=colour)

    def _tiling_swatch(self, section, sub, m: fm.SubMaterial) -> fm.SubMaterial:
        """A lamp part that tiles the Lights atlas (UVs past 0..1) and that unwrap_tiles can't
        lay on the atlas (triangles across a tile edge) as one flat Lights colour: the
        mean texel at its corners and centres, UVs wrapped as Forza's sampler does. The
        atlas regions can't hold a tiling footprint, and as untextured trim the bowls
        drew in the shared trim's dark texel: the Mustang's head lamps were a black strip
        (issue #158)."""
        import dataclasses

        w, h, rgba = self.atlases.get(m.family)
        image = np.frombuffer(bytes(rgba), dtype=np.uint8).reshape(h, w, 4)
        pool = section.vertices_for(sub)
        uvs = np.array([[m.uv(pool[i].uv0) for i in tri] for tri in sub.triangles()], float)
        if not len(uvs):
            return m
        uvs = np.concatenate([uvs.reshape(-1, 2), uvs.mean(1)]) % 1.0
        texels = image[(uvs[:, 1] * h).astype(int).clip(0, h - 1), (uvs[:, 0] * w).astype(int).clip(0, w - 1)]
        colour = tuple(int(round(c)) for c in texels.astype(float).mean(0))
        return dataclasses.replace(m, kind="swatch", colour=colour)

    @staticmethod
    def _pack_fam_chunks(fam_chunks: dict[str, list]) -> dict[str, tuple]:
        """Concatenate per-family triangle chunk lists into flat NumPy arrays + sub spans."""
        out: dict[str, tuple] = {}
        for fam, chunks in fam_chunks.items():
            if not chunks:
                out[fam] = (
                    np.empty((0, 3, 2), dtype=np.float64),
                    np.empty(0, dtype=np.int64),
                    np.empty(0, dtype=np.int32),
                    np.empty(0, dtype=np.float64),
                    np.empty(0, dtype=bool),
                    np.empty(0, dtype=bool),
                    [],
                )
                continue
            uvs = np.concatenate([c[1] for c in chunks], axis=0)
            ks = np.concatenate([c[2] for c in chunks], axis=0)
            areas = np.concatenate([c[4] for c in chunks], axis=0)
            n = len(uvs)
            lods = np.empty(n, dtype=np.int32)
            outside = np.empty(n, dtype=bool)
            tested = np.empty(n, dtype=bool)
            spans: list[tuple[int, int, int]] = []
            pos = 0
            for sid, uv_c, _, lod, _, not_cab, alpha_t in chunks:
                end = pos + len(uv_c)
                lods[pos:end] = lod
                outside[pos:end] = not_cab
                tested[pos:end] = alpha_t
                spans.append((sid, pos, end))
                pos = end
            out[fam] = (uvs, ks, lods, areas, outside, tested, spans)
        return out

    @staticmethod
    def _filter_fam_data(fam_tuple, excluded: frozenset[int]):
        uvs, ks, lods, areas, outside, tested, spans = fam_tuple
        if not excluded:
            return spans, uvs, ks, lods, areas, outside, tested
        kept_spans = [(sid, a, b) for sid, a, b in spans if sid not in excluded]
        if not kept_spans:
            return kept_spans, uvs[:0], ks[:0], lods[:0], areas[:0], outside[:0], tested[:0]
        if len(kept_spans) == len(spans):
            return kept_spans, uvs, ks, lods, areas, outside, tested
        mask = np.ones(len(uvs), dtype=bool)
        for sid, a, b in spans:
            if sid in excluded:
                mask[a:b] = False
        return kept_spans, uvs[mask], ks[mask], lods[mask], areas[mask], outside[mask], tested[mask]

    @staticmethod
    def _record_sub_owners(owners_by_sub: dict, kept_spans, owner_arr, ks_use) -> None:
        pos = 0
        for sid, a, b in kept_spans:
            ln = b - a
            own_s = owner_arr[pos : pos + ln]
            ks_s = ks_use[pos : pos + ln]
            pos += ln
            o0 = int(own_s[0])
            if (own_s == o0).all():
                prev = owners_by_sub.get(sid)
                if prev is None or prev == o0:
                    owners_by_sub[sid] = o0
                elif isinstance(prev, dict):
                    for k_i in ks_s.tolist():
                        prev[k_i] = o0
                else:
                    owners_by_sub[sid] = dict.fromkeys(ks_s.tolist(), o0)
            else:
                d = owners_by_sub.get(sid)
                if not isinstance(d, dict):
                    d = {}
                    owners_by_sub[sid] = d
                d.update(zip(ks_s.tolist(), own_s.tolist(), strict=True))

    def _layout_arrays(
        self,
        fam_data: dict[str, tuple],
        swatches,
        extra_solids,
        *,
        region_cache: dict,
        excluded: frozenset[int],
        pack: bool = True,
        build_sub_owners: bool = True,
    ) -> None:
        """Array-native _layout: avoids per-triangle Python list/tuple and owners dict churn."""
        self.regions, self.owners, self.alpha_only = {}, {}, set()
        self.solids, self.solid_colours, self.scale = {}, {}, {}
        self._render_kept = None
        self.__dict__.pop("_owners_by_sub", None)
        self.__dict__.pop("_dropped_by_sub", None)
        owners_by_sub: dict[int, int | dict[int, int]] = {}
        fam_owners: dict[str, tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]] = {}
        finest_lod: int | None = None
        for family in self.families:
            w, h, _ = self.atlases.get(family)
            self.src_sizes[family] = (w, h)
            uvs, _, lods, *_ = fam_data[family]
            if len(lods):
                fl = int(lods.min())
                finest_lod = fl if finest_lod is None else min(finest_lod, fl)
            if not len(uvs):
                self.regions[family] = []
                continue
            kept_spans, uv_use, ks_use, lod_use, area_use, out_use, test_use = self._filter_fam_data(
                fam_data[family], excluded
            )
            if not kept_spans:
                self.regions[family] = []
                continue
            ck = (family, frozenset(sid for sid, _, _ in kept_spans))
            cached = region_cache.get(ck)
            if cached is None:
                cached = _find_regions_arr(uv_use, (w, h))
                region_cache[ck] = cached
            rects, owner_arr = cached
            n_reg = len(rects)
            self.regions[family] = [Region(family, r) for r in rects]
            if n_reg:
                has_any = np.bincount(owner_arr, minlength=n_reg) > 0
                has_non = np.bincount(owner_arr[~test_use], minlength=n_reg) > 0
                self.alpha_only.update((family, n) for n in np.flatnonzero(has_any & ~has_non).tolist())
            fam_owners[family] = (uv_use, lod_use, area_use, out_use, owner_arr)
            if build_sub_owners:
                self._record_sub_owners(owners_by_sub, kept_spans, owner_arr, ks_use)
        if build_sub_owners:
            self._owners_by_sub = owners_by_sub
        self._floors_arrays(fam_owners, finest_lod)
        self._finish_layout_swatches(swatches, extra_solids, pack=pack)

    def _floors_arrays(self, fam_owners: dict, finest: int | None) -> None:
        self.raised = {}
        if self.classifier is not None or not self.use_floors or finest is None:
            return
        width, height = self.size
        demand = []
        for family in self.families:
            if fm.base_family(family) != fm.NODAMAGE or family not in fam_owners:
                continue
            uv, lods, areas, outside, owner = fam_owners[family]
            n_reg = len(self.regions[family])
            if not n_reg:
                continue
            sel = (lods == finest) & outside
            if not sel.any():
                continue
            w, h = self.src_sizes[family]
            uv_s = uv[sel]
            own_s = owner[sel]
            area = np.bincount(own_s, weights=areas[sel], minlength=n_reg)
            u0, v0 = uv_s[:, 0, 0], uv_s[:, 0, 1]
            u1, v1 = uv_s[:, 1, 0], uv_s[:, 1, 1]
            u2, v2 = uv_s[:, 2, 0], uv_s[:, 2, 1]
            tri_tex = 0.5 * np.abs((u1 - u0) * (v2 - v0) - (u2 - u0) * (v1 - v0)) * w * h
            texels = np.bincount(own_s, weights=tri_tex, minlength=n_reg)
            for n, r in enumerate(self.regions[family]):
                rect = (r.src[2] - r.src[0]) * (r.src[3] - r.src[1])
                a_n, t_n = float(area[n]), float(texels[n])
                if a_n < FLOOR_MIN_AREA or t_n <= 0 or t_n < FLOOR_MIN_COVER * rect:
                    continue
                density = math.sqrt(t_n / a_n)
                r.floor = min(1.0, FLOOR_DENSITY / density)
                demand.append((family, n, r))
        cost = sum((r.src[2] - r.src[0]) * (r.src[3] - r.src[1]) * r.floor**2 for _, _, r in demand)
        if cost > FLOOR_MAX_SHARE * width * height:
            for _, _, r in demand:
                r.floor *= math.sqrt(FLOOR_MAX_SHARE * width * height / cost)
        for family, n, r in demand:
            self.raised[(family, n)] = r.floor

    def _finish_layout_swatches(self, swatches, extra_solids, *, pack: bool = True) -> None:
        fm.sample_colours([m for _, m in swatches if m.colour is None], self.atlases)
        for sub, m in swatches:
            if m.technique in fm.ALPHA_TESTED and m.colour[3] < 128:
                self.cutout.add(id(sub))
                continue
            if m.family in self.filler and m.colour[3] < 128:
                m.colour = tuple(self.filler[m.family][:3]) + (m.colour[3],)
            colour = self._convert_texel(m.family, *m.colour)
            self.solid_colours[("swatch",) + colour] = colour
        self.solid_colours[("paint",)] = self.plain
        for key, colour in (extra_solids or {}).items():
            self.solid_colours[key] = tuple(colour)
        if pack:
            self._pack()
        else:
            self.solids = {k: (i, 0) for i, k in enumerate(self.solid_colours)}
            self.scale = dict.fromkeys(self.families, 1.0)

    def _layout(
        self,
        tris,
        keys,
        tested,
        swatches,
        extra_solids,
        *,
        region_cache: dict | None = None,
        excluded: frozenset[int] | None = None,
        pack: bool = True,
    ) -> None:
        """Regions, swatch cells and packing for these atlas triangles and swatches."""
        self.regions, self.owners, self.alpha_only = {}, {}, set()
        self.solids, self.solid_colours, self.scale = {}, {}, {}
        self._render_kept = None  # render's blocks
        self.__dict__.pop("_owners_by_sub", None)
        for family in self.families:
            w, h, _ = self.atlases.get(family)
            self.src_sizes[family] = (w, h)
            if not tris[family]:
                rects, owner = [], []
            elif region_cache is not None and excluded is not None:
                fam_sids = {k[0] for k in keys[family]}
                ck = (family, frozenset(fam_sids))
                cached = region_cache.get(ck)
                if cached is None:
                    cached = find_regions(tris[family], (w, h))
                    region_cache[ck] = cached
                rects, owner = cached
            else:
                rects, owner = find_regions(tris[family], (w, h))
            self.regions[family] = [Region(family, r) for r in rects]
            for key, n in zip(keys[family], owner):
                self.owners[key] = n
            mixed = {n for n, t in zip(owner, tested[family]) if not t}
            self.alpha_only |= {(family, n) for n in set(owner) - mixed}
        self._floors(tris, keys)
        self._finish_layout_swatches(swatches, extra_solids, pack=pack)

    def _floors(self, tris, keys) -> None:
        """Region.floor for the regions drawn over a large surface outside the cabin
        (FLOOR_DENSITY, FLOOR_MIN_AREA, FLOOR_MAX_SHARE): from each region's triangles at
        the finest LOD planned, its source texels per metre on the car. Exterior atlases
        only (no classifier: the cockpit weights its own families)."""
        self.raised = {}
        if self.classifier is not None or not self.use_floors:
            return
        lods = [v[0] for v in self.tri_area.values()]
        if not lods:
            return
        finest = min(lods)
        width, height = self.size
        demand = []
        for family in self.families:
            if fm.base_family(family) != fm.NODAMAGE:  # the car's artwork; lamps keep the uniform scale
                continue
            w, h = self.src_sizes[family]
            area = [0.0] * len(self.regions[family])
            texels = [0.0] * len(self.regions[family])
            for uvs, key in zip(tris[family], keys[family]):
                lod, a, outside = self.tri_area.get(key, (None, 0.0, False))
                if lod != finest or not outside:
                    continue
                n = self.owners[key]
                (u0, v0), (u1, v1), (u2, v2) = uvs[:3]
                area[n] += a
                texels[n] += 0.5 * abs((u1 - u0) * (v2 - v0) - (u2 - u0) * (v1 - v0)) * w * h
            for n, r in enumerate(self.regions[family]):
                rect = (r.src[2] - r.src[0]) * (r.src[3] - r.src[1])
                if area[n] < FLOOR_MIN_AREA or texels[n] <= 0 or texels[n] < FLOOR_MIN_COVER * rect:
                    continue
                density = math.sqrt(texels[n] / area[n])  # source texels per metre
                r.floor = min(1.0, FLOOR_DENSITY / density)
                demand.append((family, n, r))
        cost = sum((r.src[2] - r.src[0]) * (r.src[3] - r.src[1]) * r.floor**2 for _, _, r in demand)
        if cost > FLOOR_MAX_SHARE * width * height:
            for _, _, r in demand:
                r.floor *= math.sqrt(FLOOR_MAX_SHARE * width * height / cost)
        for family, n, r in demand:
            self.raised[(family, n)] = r.floor

    def _pack(self) -> None:
        width, height = self.size
        regions = [r for family in self.families for r in self.regions[family]]
        solid_keys = list(self.solid_colours)

        def attempt(s: float):
            sizes = [
                (
                    _round_up((r.src[2] - r.src[0]) * self._region_scale(s, r)) + 2 * PAD,
                    _round_up((r.src[3] - r.src[1]) * self._region_scale(s, r)) + 2 * PAD,
                )
                for r in regions
            ]
            sizes += [(SOLID_CELL, SOLID_CELL)] * len(solid_keys)
            pos = skyline_pack(sizes, width, height)
            return (s, sizes, pos) if pos is not None else None

        # Largest uniform scale (never above the Forza resolution) that packs.
        best = attempt(1.0)
        lo, hi = 0.0, 1.0
        while best is None or (best[0] < 1.0 and hi - lo > 0.002):
            s = (lo + hi) / 2
            if s < 0.02:
                raise ValueError(f"textured regions don't fit a {width}x{height} atlas")
            result = attempt(s)
            if result is not None:
                best, lo = result, s
            else:
                hi = s
        s, sizes, pos = best
        for r, size, p in zip(regions, sizes, pos):
            r.dst, r.size, r.scale = p, size, self._region_scale(s, r)
        for key, p in zip(solid_keys, pos[len(regions) :]):
            self.solids[key] = p
        self.scale = {family: self._family_scale(s, family) for family in self.families}
        self.pack_scale = s

    def _scale_of(self, r: Region) -> float:
        """The scale _pack gave a region; its family's for one laid out by hand."""
        return r.scale or self.scale[r.family]

    def _region_scale(self, s: float, r: Region) -> float:
        """A region's scale: its family's, or its floor (_floors) where that is higher."""
        return max(self._family_scale(s, r.family), r.floor)

    def _family_scale(self, s: float, family: str) -> float:
        """DSF texels per source texel for a family: the weighted uniform
        scale, never above the Forza resolution (a weighted family would
        otherwise be upscaled while the others still need room)."""
        return min(1.0, s * self.weights[family])
