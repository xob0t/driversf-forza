"""Plan wheel textures, sharp rims, rotor samples and the speed-blur disc."""

from __future__ import annotations

import numpy as np

from dsfforza.convert import forza_materials as fm
from dsfforza.convert.dsf_materials.base import CHASSIS, CHASSIS_ALPHA_GAIN, CHASSIS_ALPHA_LUM
from dsfforza.convert.dsf_materials.gloss import GLOSS_PREFIX
from dsfforza.convert.dsf_materials.wheel import (
    _BLUR_MU,
    _BLUR_W_MU,
    CHASSIS_SPECULAR_INTENSITY,
    CHASSIS_SPECULAR_POWER,
    LIGHTS_FRESNEL_MIN,
    TYRE_FRESNEL_MIN,
    TYRE_REFLECTION_AMOUNT,
    TYRE_SPECULAR_POWER,
    TYRE_SWATCH_GREEN,
    TYRE_SWATCH_RED,
    WHEEL_BLUR_ANGLES,
    WHEEL_BLUR_RINGS,
    WHEEL_RIM_PREFIX,
    WheelRimSpec,
    _disc_map,
    _srgb_decode,
    _srgb_decode_u8_lut,
    _srgb_encode,
    wheel_blur_gloss_hdr,
    wheel_blur_ramp,
)


class _WheelPlanMixin:
    def _plan_wheel_rims(self, work) -> None:
        """Route wheel sharp-rim subsections onto dedicated stride-20 FORZA_WheelRim(_Full/_LOD1)
        materials (s9.byte3=0 fade-out) and prune wheel-only GlossMaterial copies from body gloss."""
        from dsfforza.convert.forza2dsf.wheels import is_blur_disc

        spec_idx: dict[WheelRimSpec, int] = {}
        wheel_sids: set[int] = set()
        for section, section_lods in work:
            if id(section) not in self.wheel_ids:
                continue
            for sub in section.subsections:
                if sub.lod not in section_lods or is_blur_disc(sub):
                    continue
                sid = id(sub)
                if sid in self.wheel_rim_map:
                    continue
                kind = self.material(section, sub)
                if isinstance(kind, str) and kind.startswith(GLOSS_PREFIX):
                    gm = self.gloss_materials[int(kind[len(GLOSS_PREFIX) :])]
                    spec = WheelRimSpec(
                        gm.intensity,
                        gm.power,
                        gm.reflection,
                        gm.fresnel_power,
                        gm.bias,
                        LIGHTS_FRESNEL_MIN,
                        0.0,
                    )
                elif kind == CHASSIS:
                    spec = WheelRimSpec(
                        CHASSIS_SPECULAR_INTENSITY,
                        CHASSIS_SPECULAR_POWER,
                        0.0,
                        1.0,
                        0.0,
                        LIGHTS_FRESNEL_MIN,
                        1.0,
                    )
                else:
                    continue
                idx = spec_idx.setdefault(spec, len(self.wheel_rim_specs))
                if idx == len(self.wheel_rim_specs):
                    self.wheel_rim_specs.append(spec)
                self.wheel_rim_map[sid] = idx
                wheel_sids.add(sid)
        if not wheel_sids or not self.gloss:
            return
        # Remove wheel subsections from body gloss and drop any GlossMaterial no body trim uses.
        for sid in wheel_sids:
            self.gloss.pop(sid, None)
        used = sorted(set(self.gloss.values()))
        if len(used) < len(self.gloss_materials):
            remap = {old: new for new, old in enumerate(used)}
            self.gloss_materials = [self.gloss_materials[old] for old in used]
            self.gloss = {sid: remap[old] for sid, old in self.gloss.items()}
            self.gloss_report = {
                tech: {remap[old]: n for old, n in per.items() if old in remap}
                for tech, per in self.gloss_report.items()
            }
            self.gloss_report = {tech: per for tech, per in self.gloss_report.items() if per}

    @staticmethod
    def _fill_empty_rings(rr: np.ndarray, cov_on: np.ndarray, arr: np.ndarray) -> np.ndarray:
        """Fill uncovered rings (cov == 0) from nearest covered ring along radius so bilinear
        filtering across spoke-to-gap boundaries never bleeds black into covered rings."""
        if cov_on.all() or not cov_on.any():
            return arr
        out = arr.copy()
        r_on = rr[cov_on]
        if out.ndim == 1:
            out[~cov_on] = np.interp(rr[~cov_on], r_on, arr[cov_on])
        else:
            for j in range(out.shape[1]):
                out[~cov_on, j] = np.interp(rr[~cov_on], r_on, arr[cov_on, j])
        return out

    def _wheel_blur_ramp(self, sections, lods, w: int, h: int):
        """The blur disc's texels, tint and FORZA_WheelBlur MACO float parameters for the picture
        slot (w x h) from the converted rim spinning (#974 Part B):
        - front-facing rim triangles ONLY (excluding tyre, blur disc, and brake rotor, since the
          real 3D rotor & stationary caliper draw behind the transparent blur disc);
        - per-ring spoke coverage cov(r) -> sRGB-encoded tex.b(r) so hardware sRGB decode gives
          exact linear alpha = cov(r) * opacity;
        - rim-conditioned albedo M_rim(r), reflection tex.g(r), and linear specular tex.a(r)
          (never diluted by empty spoke gaps, avoiding cov(r)^2 double-attenuation)."""
        from dsfforza.convert.forza2dsf.car import tyre_centre
        from dsfforza.convert.forza2dsf.wheels import face_raster

        disc_map = _disc_map(sections)
        if disc_map is None:
            return None
        to_yz, disc_yz = disc_map
        rims = [s for s in sections if not any(sub.material == fm.WHEEL_BLUR_TECHNIQUE for sub in s.subsections)]
        try:
            cy, cz = tyre_centre(rims)[1:]
        except ValueError:
            cy, cz = 0.0, 0.0
        finest = min(lods)
        tris, sub_spans = self._drawn_wheel_spans(rims, finest, include_rotor=False, front_facing=True)
        if tris is None:
            return None
        radius = float(max(np.hypot(disc_yz[:, 0] - cy, disc_yz[:, 1] - cz).max(), 1e-3))
        rr = (np.arange(WHEEL_BLUR_RINGS) + 0.5) / WHEEL_BLUR_RINGS * radius
        index, weights = face_raster(tris, (cy, cz), rr, WHEEL_BLUR_ANGLES)
        n_cells = WHEEL_BLUR_RINGS * WHEEL_BLUR_ANGLES
        rgb = np.zeros((n_cells, 3))
        spec_i = np.zeros(n_cells)
        spec_e = np.zeros(n_cells)
        refl_mu = np.zeros((n_cells, len(_BLUR_MU)))
        flat_idx = index.ravel()
        flat_cov = np.flatnonzero(flat_idx >= 0)
        if len(flat_cov):
            cov_tris = flat_idx[flat_cov]
            w_flat = weights.reshape(-1, 3)
            for start_tri, stop_tri, fn, gfn in sub_spans:
                mask_sub = (cov_tris >= start_tri) & (cov_tris < stop_tri)
                if not mask_sub.any():
                    continue
                pos = flat_cov[mask_sub]
                ks = cov_tris[mask_sub] - start_tri
                wts = w_flat[pos]
                rgb[pos] = fn.batch(ks, wts)
                si, se, rmu, _ = gfn.batch(ks, wts)
                spec_i[pos] = si
                spec_e[pos] = se
                refl_mu[pos] = rmu
        cov_mask = index >= 0
        cnt = cov_mask.sum(1)
        cov = cnt / float(WHEEL_BLUR_ANGLES)
        denom = np.maximum(cnt, 1).astype(np.float64)
        cov_on = cnt > 0
        rgb_rim = self._fill_empty_rings(
            rr, cov_on, rgb.reshape(WHEEL_BLUR_RINGS, WHEEL_BLUR_ANGLES, 3).sum(1) / denom[:, None]
        )
        spec_i_rim = self._fill_empty_rings(
            rr, cov_on, spec_i.reshape(WHEEL_BLUR_RINGS, WHEEL_BLUR_ANGLES).sum(1) / denom
        )
        spec_e_rim = self._fill_empty_rings(
            rr, cov_on, spec_e.reshape(WHEEL_BLUR_RINGS, WHEEL_BLUR_ANGLES).sum(1) / denom
        )
        refl_mu_rim = self._fill_empty_rings(
            rr, cov_on, refl_mu.reshape(WHEEL_BLUR_RINGS, WHEEL_BLUR_ANGLES, len(_BLUR_MU)).sum(1) / denom[:, None]
        )
        green, alpha_spec, params = wheel_blur_gloss_hdr(rr, spec_i_rim, spec_e_rim, refl_mu_rim, cov=cov)
        gu, gv = np.meshgrid((np.arange(w) + 0.5) / w, (np.arange(h) + 0.5) / h)
        yz = np.stack([gu, gv, np.ones_like(gu)], -1) @ to_yz
        texel_r = np.minimum(np.hypot(yz[..., 0] - cy, yz[..., 1] - cz), radius)
        rgba, tint = wheel_blur_ramp(texel_r, rr, rgb_rim, green, cov=cov, alpha=alpha_spec)
        return rgba, tint, params

    def _drawn_wheel_spans(self, rims, lod: int, *, include_rotor: bool = True, front_facing: bool = False):
        """(triangles (n, 3, 3), [(start_tri, stop_tri, colours_fn, gloss_fn), ...]) for the
        wheel as the build draws it at `lod`. When `front_facing=True`, keeps front-facing
        rim triangles (`fn_x < 0` in Forza wheel frame) matching D3D9 backface culling."""
        from dsfforza.convert.forza2dsf.wheels import is_blur_disc, is_rotor, wheel_role
        from dsfforza.formats.carbin import pool_arrays, sub_tri_array

        raw_items = []
        for s in rims:
            for sub in s.subsections:
                if sub.lod != lod or is_blur_disc(sub) or is_rotor(sub) or wheel_role(sub.material) == "tyre":
                    continue
                fn = self.wheel_albedo(s, sub)
                if fn is None:  # not drawn (Forza's blur discs, shadows)
                    continue
                gfn = self.wheel_gloss(s, sub)
                t_arr = sub_tri_array(sub)
                if not len(t_arr):
                    continue
                pos = pool_arrays(s.vertices_for(sub))[0][t_arr]
                raw_items.append((pos, fn, gfn))
        if not raw_items:
            return None, None
        tri_chunks, sub_spans, total = self._filter_front_facing(raw_items, front_facing=front_facing)
        if not tri_chunks:
            return None, None
        if include_rotor:
            rotor = self._front_rotor(lod)  # the brake rotor behind the spokes, as it is drawn
            if rotor is not None:
                r_pos = pool_arrays(rotor.lod_vertices)[0]
                for sub in rotor.subsections:
                    fn = self.wheel_albedo(rotor, sub)
                    gfn = self.wheel_gloss(rotor, sub)
                    t_arr = sub_tri_array(sub)
                    if not len(t_arr):
                        continue
                    tri_chunks.append(r_pos[t_arr])
                    start_tri = total
                    total += len(t_arr)
                    sub_spans.append((start_tri, total, fn, gfn))
        return np.concatenate(tri_chunks, axis=0), sub_spans

    def _drawn_wheel(self, rims, lod: int):
        """(triangles (n, 3, 3), colours, gloss) of the wheel as the build draws it at `lod`: the
        rim subsections (on the wheel atlas or GLOBAL_Tyre's swatches, wheel_albedo / wheel_gloss)
        and the front brake rotor (its swatches). (None, None, None) without a rim."""
        tris, sub_spans = self._drawn_wheel_spans(rims, lod)
        if tris is None:
            return None, None, None
        owner = []
        for start_tri, stop_tri, fn, gfn in sub_spans:
            for k in range(stop_tri - start_tri):
                owner.append((fn, gfn, k))

        def colours(t, wts):
            fn, _, k = owner[t]
            return fn(k, wts)

        def gloss_eval(t, wts):
            _, gfn, k = owner[t]
            return gfn(k, wts)

        return tris, colours, gloss_eval

    @staticmethod
    def _make_wheel_gloss_evaluators(gm, sources, swatch_g, g_lin_map, th: int, tw: int):
        fres = np.maximum(LIGHTS_FRESNEL_MIN, (1.0 - _BLUR_MU) ** gm.fresnel_power + gm.bias)
        fres_hem = float(fres @ _BLUR_W_MU)
        s_e = gm.intensity / (gm.power + 1.0)

        def eval_gloss(k, wts):
            n = len(wts)
            if sources is None:
                g_lin = np.full(n, swatch_g)
            else:
                uv = wts @ sources[k]
                x = np.clip(((uv[:, 0] % 1.0) * tw).astype(int), 0, tw - 1)
                y = np.clip(((uv[:, 1] % 1.0) * th).astype(int), 0, th - 1)
                g_lin = g_lin_map[y, x]
            rb = g_lin * gm.reflection
            return (
                np.full(n, gm.intensity),
                np.full(n, s_e),
                rb[:, None] * fres[None, :],
                rb * (fres_hem * gm.reflection),
            )

        def eval_gloss_batch(ks, wts):
            n = len(wts)
            if sources is None:
                g_lin = np.full(n, swatch_g)
            else:
                s = sources[ks]
                u = wts[:, 0] * s[:, 0, 0] + wts[:, 1] * s[:, 1, 0] + wts[:, 2] * s[:, 2, 0]
                v = wts[:, 0] * s[:, 0, 1] + wts[:, 1] * s[:, 1, 1] + wts[:, 2] * s[:, 2, 1]
                x = np.clip(((u % 1.0) * tw).astype(int), 0, tw - 1)
                y = np.clip(((v % 1.0) * th).astype(int), 0, th - 1)
                g_lin = g_lin_map[y, x]
            rb = g_lin * gm.reflection
            return (
                np.full(n, gm.intensity),
                np.full(n, s_e),
                rb[:, None] * fres[None, :],
                rb * (fres_hem * gm.reflection),
            )

        eval_gloss.batch = eval_gloss_batch
        return eval_gloss

    @staticmethod
    def _make_wheel_chassis_evaluators(sources, swatch_a, chassis_a_map, th: int, tw: int):
        zero_mu = np.zeros(len(_BLUR_MU))

        def eval_chassis(k, wts):
            n = len(wts)
            if sources is None:
                s_val = np.full(n, CHASSIS_SPECULAR_INTENSITY * swatch_a)
            else:
                uv = wts @ sources[k]
                x = np.clip(((uv[:, 0] % 1.0) * tw).astype(int), 0, tw - 1)
                y = np.clip(((uv[:, 1] % 1.0) * th).astype(int), 0, th - 1)
                s_val = CHASSIS_SPECULAR_INTENSITY * chassis_a_map[y, x]
            return (
                s_val,
                s_val / (CHASSIS_SPECULAR_POWER + 1.0),
                np.broadcast_to(zero_mu, (n, len(_BLUR_MU))),
                np.zeros(n),
            )

        def eval_chassis_batch(ks, wts):
            n = len(wts)
            if sources is None:
                s_val = np.full(n, CHASSIS_SPECULAR_INTENSITY * swatch_a)
            else:
                s = sources[ks]
                u = wts[:, 0] * s[:, 0, 0] + wts[:, 1] * s[:, 1, 0] + wts[:, 2] * s[:, 2, 0]
                v = wts[:, 0] * s[:, 0, 1] + wts[:, 1] * s[:, 1, 1] + wts[:, 2] * s[:, 2, 1]
                x = np.clip(((u % 1.0) * tw).astype(int), 0, tw - 1)
                y = np.clip(((v % 1.0) * th).astype(int), 0, th - 1)
                s_val = CHASSIS_SPECULAR_INTENSITY * chassis_a_map[y, x]
            return (
                s_val,
                s_val / (CHASSIS_SPECULAR_POWER + 1.0),
                np.broadcast_to(zero_mu, (n, len(_BLUR_MU))),
                np.zeros(n),
            )

        eval_chassis.batch = eval_chassis_batch
        return eval_chassis

    def wheel_gloss(self, section, sub):
        """gloss(triangle index k, barycentric weights (n, 3)) -> (spec_i, spec_e, refl_mu,
        refl_amt_w) for triangle k of `sub` as DSF draws it (GlossMaterial GPCH 155, host Chassis
        GPCH 133, or GLOBAL_Tyre GPCH 104). None when wheel_albedo is None."""
        from dsfforza.convert.forza2dsf.wheels import is_blur_disc, is_rotor, wheel_role

        m = self.submaterial(section, sub)
        atlas = (
            not is_rotor(sub)
            and m.family == fm.WHEEL
            and m.kind in ("textured", "swatch")
            and self.atlases is not None
            and self.wheel_texture()
        )
        if not atlas:
            role = sub.material if is_rotor(sub) else wheel_role(sub.material)
            if is_blur_disc(sub) or role not in TYRE_SWATCH_GREEN:
                return None
            g_lin = float(_srgb_decode(np.array(TYRE_SWATCH_GREEN[role] / 255.0)))
            fres = np.maximum(TYRE_FRESNEL_MIN, 1.0 - _BLUR_MU)
            r_m = g_lin * TYRE_REFLECTION_AMOUNT * fres
            r_amt = float(r_m @ _BLUR_W_MU) * TYRE_REFLECTION_AMOUNT
            s_e = g_lin / (TYRE_SPECULAR_POWER + 1.0)

            def eval_tyre(_k, wts):
                return (
                    np.full(len(wts), g_lin),
                    np.full(len(wts), s_e),
                    np.broadcast_to(r_m, (len(wts), len(_BLUR_MU))),
                    np.full(len(wts), r_amt),
                )

            eval_tyre.batch = eval_tyre
            return eval_tyre
        mat_kind = self.material(section, sub)
        g_lin_map, chassis_a_map = self._wheel_gloss_maps()
        th, tw = g_lin_map.shape
        if m.kind == "swatch" and m.colour is not None:
            conv = self._convert_texel(m.family, *m.colour)
            swatch_g = float(_srgb_decode(np.array(conv[1] / 255.0)))
            swatch_a = conv[3] / 255.0
            sources = None
        else:
            from dsfforza.formats.carbin import pool_arrays, sub_tri_array

            pool = section.vertices_for(sub)
            t_arr = sub_tri_array(sub)
            sources = m.uv_array(pool_arrays(pool)[2])[t_arr] if len(t_arr) else np.empty((0, 3, 2), dtype=np.float64)
            swatch_g = swatch_a = 0.0
        if mat_kind.startswith(WHEEL_RIM_PREFIX):
            spec = self.wheel_rim_specs[int(mat_kind[len(WHEEL_RIM_PREFIX) :])]
            if spec.spec_alpha_mask >= 0.5:
                return self._make_wheel_chassis_evaluators(sources, swatch_a, chassis_a_map, th, tw)
            return self._make_wheel_gloss_evaluators(spec, sources, swatch_g, g_lin_map, th, tw)
        if mat_kind.startswith(GLOSS_PREFIX):
            gm = self.gloss_materials[int(mat_kind[len(GLOSS_PREFIX) :])]
            return self._make_wheel_gloss_evaluators(gm, sources, swatch_g, g_lin_map, th, tw)
        return self._make_wheel_chassis_evaluators(sources, swatch_a, chassis_a_map, th, tw)

    def _wheel_gloss_maps(self) -> tuple[np.ndarray, np.ndarray]:
        """(linear green (h, w), linear Chassis alpha (h, w)) of the wheel atlas after
        _wheel_paint_scale, cached once per plan."""
        tw, th, texels = self.atlases.get(fm.WHEEL)
        key = (id(texels), tw, th)
        hit = self.__dict__.get("_wheel_gloss_cache")
        if hit is None or hit[0] != key:
            px = np.frombuffer(bytes(texels), dtype=np.uint8).reshape(th, tw, 4)
            g_lin = _srgb_decode(px[..., 1] / 255.0)
            lum = px[..., :3].mean(-1)
            a_lin = np.clip(((lum - CHASSIS_ALPHA_LUM) * CHASSIS_ALPHA_GAIN).astype(np.int64), 0, 255) / 255.0
            hit = (key, (g_lin, a_lin))
            self.__dict__["_wheel_gloss_cache"] = hit
        return hit[1]

    def wheel_albedo(self, section, sub):
        """colours(triangle index k, barycentric weights (n, 3)) -> the linear RGB (n, 3) the
        build draws triangle k of the wheel subsection `sub` with (forza2dsf.wheel_material):
        a rim on the wheel atlas (fm.resolve kind textured or swatch, with the car's wheel
        texture) its texel (Forza's texel x PaintScale, _wheel_paint_scale) decoded from sRGB,
        nearest-sampled; a brake rotor (forza2dsf.brake_rotor_section) or a rim on GLOBAL_Tyre
        (no wheel texture, or Forza UVs that tile) its swatch grey (TYRE_SWATCH_RED). None for
        what isn't drawn (Forza's blur discs, shadows; an emblem off the atlas) and the tyre."""
        from dsfforza.convert.forza2dsf.wheels import is_blur_disc, is_rotor, wheel_role

        m = self.submaterial(section, sub)
        atlas = (
            not is_rotor(sub)
            and m.family == fm.WHEEL
            and m.kind in ("textured", "swatch")
            and self.atlases is not None
            and self.wheel_texture()
        )
        if not atlas:
            role = sub.material if is_rotor(sub) else wheel_role(sub.material)
            if is_blur_disc(sub) or role not in TYRE_SWATCH_RED:
                return None
            grey = float(_srgb_decode(np.array(TYRE_SWATCH_RED[role] / 255.0)))

            def const_colours(_k, wts):
                return np.full((len(wts), 3), grey)

            const_colours.batch = const_colours
            return const_colours
        if m.kind == "swatch" and m.colour is not None:
            conv = self._convert_texel(m.family, *m.colour)
            rgb = _srgb_decode(np.array(conv[:3], dtype=np.float64) / 255.0)

            def swatch_colours(_k, wts):
                return np.broadcast_to(rgb, (len(wts), 3))

            swatch_colours.batch = swatch_colours
            return swatch_colours
        from dsfforza.formats.carbin import pool_arrays, sub_tri_array

        linear = self._wheel_linear()
        th, tw = linear.shape[:2]
        pool = section.vertices_for(sub)
        t_arr = sub_tri_array(sub)
        sources = m.uv_array(pool_arrays(pool)[2])[t_arr] if len(t_arr) else np.empty((0, 3, 2), dtype=np.float64)

        def colours(k, wts):
            uv = wts @ sources[k]
            x = np.clip(((uv[:, 0] % 1.0) * tw).astype(int), 0, tw - 1)
            y = np.clip(((uv[:, 1] % 1.0) * th).astype(int), 0, th - 1)
            return linear[y, x]

        def colours_batch(ks, wts):
            s = sources[ks]
            u = wts[:, 0] * s[:, 0, 0] + wts[:, 1] * s[:, 1, 0] + wts[:, 2] * s[:, 2, 0]
            v = wts[:, 0] * s[:, 0, 1] + wts[:, 1] * s[:, 1, 1] + wts[:, 2] * s[:, 2, 1]
            x = np.clip(((u % 1.0) * tw).astype(int), 0, tw - 1)
            y = np.clip(((v % 1.0) * th).astype(int), 0, th - 1)
            return linear[y, x]

        colours.batch = colours_batch
        return colours

    def _wheel_linear(self) -> np.ndarray:
        """The wheel atlas's RGB decoded from sRGB, (h, w, 3), once per plan (after
        _wheel_paint_scale has scaled it)."""
        tw, th, texels = self.atlases.get(fm.WHEEL)
        key = (id(texels), tw, th)
        hit = self.__dict__.get("_wheel_linear_cache")
        if hit is None or hit[0] != key:
            px = np.frombuffer(bytes(texels), dtype=np.uint8).reshape(th, tw, 4)
            hit = (key, _srgb_decode_u8_lut()[px[..., :3]])
            self.__dict__["_wheel_linear_cache"] = hit
        return hit[1]

    def _front_rotor(self, lod: int):
        """The front brake rotor section as the build draws it (forza2dsf.brake_rotor_section of
        the car's rotor carbin with the wheel part's fit, rotor_fits), in the wheel model's frame,
        or None without one. The fit puts the rotor at Forza's own size once the wheel model is
        scaled by it, so against the unscaled rim the rotor is 1 / fit of its own size, as on
        the car (research/wheels.md, "Brake rotors"; #596)."""
        from dsfforza.convert.forza2dsf.car import load_rotors
        from dsfforza.convert.forza2dsf.wheels import (
            PLAIN_ROTOR_MAX_TRIANGLES,
            _rotor_triangles,
            brake_rotor_section,
        )

        if not self.brake_rotors or self.brake_rotors == "none":
            return None
        try:
            rotors = load_rotors(self.car_dir)
        except (OSError, ValueError):
            return None
        axle = "front" if rotors.get("front") else "rear"
        rotor = rotors.get(axle)
        if not rotor:
            return None
        want_plain = self.brake_rotors == "plain" and len(_rotor_triangles(rotor)[0]) > PLAIN_ROTOR_MAX_TRIANGLES
        car_dir = self.car_dir if self.car_dir.is_dir() else None
        return brake_rotor_section(rotor, lod, self.rotor_fits.get(axle, (1.0, 1.0)), car_dir=car_dir, plain=want_plain)

    @staticmethod
    def _wheel_paint_groups(sections, lods, settings, size, scales, *, skip=()):
        """UV triangles by scale, most frequent first so smaller groups draw on top."""
        from dsfforza.formats.carbin import pool_arrays, sub_tri_array

        w, h = size
        tri_chunks: dict[float, list] = {}
        tri_counts: dict[float, int] = {}
        for section in sections:
            for sub in section.subsections:
                if sub.lod not in lods or id(sub) in skip:
                    continue
                m = fm.resolve(section, sub, fm.classify_wheel)
                if m.family != fm.WHEEL or m.kind not in ("textured", "swatch"):
                    continue
                k = fm.wheel_paint_scale(sub.material, settings)
                scales[sub.material] = k
                # chrome_rim / chrome_rim_V2 never sample baseSampler (wheel.xds) in Forza
                # (FH1 ps 0xe9304 / 0xe9ae8, FM4 ps 0x44d48); they resolve to a solid
                # ChromeDiffuseScale swatch, so skip their unused UVs here to avoid
                # overwriting rim / inner_rim texels in wheel.xds.
                if fm.chrome_diffuse_scale(settings, sub.material) is not None:
                    continue
                t_arr = sub_tri_array(sub)
                if not len(t_arr):
                    tri_chunks.setdefault(k, [])
                    tri_counts.setdefault(k, 0)
                    continue
                uv = m.uv_array(pool_arrays(section.vertices_for(sub))[2])[t_arr]
                uv[..., 0] *= w
                uv[..., 1] *= h
                tri_chunks.setdefault(k, []).append(uv)
                tri_counts[k] = tri_counts.get(k, 0) + len(t_arr)
        return {k: tri_chunks[k] for k in sorted(tri_chunks, key=lambda k: -tri_counts[k])}

    def _scene_wheel_solids(self, sections, lods, settings, atlas, scales):
        # FH4 Sheets.solid interns by RGB. Two techniques can point at the
        # same texel but need different PaintScale values. Resolve the colour
        # per draw before layout deduplicates the *scaled* swatches. This also
        # supplies wheel_albedo and wheel_gloss with the correct blur inputs.
        textured = False
        for section in sections:
            for sub in section.subsections:
                if sub.lod not in lods:
                    continue
                m = self.submaterial(section, sub)
                if m.family != fm.WHEEL or m.kind not in ("textured", "swatch"):
                    continue
                k = scales[sub.material] = fm.wheel_paint_scale(sub.material, settings)
                if m.colour is not None:  # e.g. chrome has its own constant
                    continue
                if m.bounds[:2] != m.bounds[2:]:
                    textured = True
                    continue
                r, g, b, a = fm.footprint_colour(atlas, m.bounds)
                m.colour = (*map(int, fm.scale_texels((r, g, b), k)), a)
        return not textured

    def _wheel_paint_scale(self, sections, lods, *, shared_rim=None) -> dict[str, float]:
        """Scale, in place, the RGB of the wheel texture's texels by the PaintScale
        of the rim technique whose UV triangles cover them (fm.wheel_paint_scale):
        Forza's rim shaders multiply the texel by it, DSF's Chassis material draws
        the texel as is. Texels no triangle covers take the scale that covers the
        most texels. Without it a light grey rim texture (the Lotus Carlton's 182,
        the median rim 156) drew near white (research/wheels.md, "Rim
        brightness"). Returns {technique: scale} of the wheel's techniques."""
        from dsfforza import _accel
        from dsfforza.convert import _geom

        settings = fm.wheel_shader_settings(self.car_dir)
        scales: dict[str, float] = {}
        scene = fm.decoded_atlas(self.car_dir)
        if scene is not None and self._scene_wheel_solids(sections, lods, settings, scene, scales):
            return scales
        w, h, rgba = self.atlases.get(fm.WHEEL)
        primary = self._wheel_paint_groups(shared_rim or sections, lods, settings, (w, h), scales)
        extra = {}
        if shared_rim:
            # Keep the common rim's original paint priority and blur picture.
            # Only the independent LR brake can introduce new swatches.
            seen = {id(sub) for section in shared_rim for sub in section.subsections}
            extra = self._wheel_paint_groups(sections, lods, settings, (w, h), scales, skip=seen)
        order = list(primary | extra)
        if not order or all(k == 1.0 for k in order):
            return scales
        px = np.frombuffer(rgba, dtype=np.uint8).reshape(h, w, 4)
        # Forza's rim / inner_rim / outer_rim pixel shaders (FH1 0xe87d0 / 0xeb8e4 / 0xea2cc,
        # FM4 0x44104 / 0x4587c) multiply linear baseSampler RGB by PaintScale, and DSF's
        # g_samDiffuseMap is sRGB-decoded by D3D9 (dwCaps 0x409008 & 0x8000): scale in linear
        # light before sRGB encoding (matching fm.scale_texels).
        lin = _srgb_decode(np.arange(256, dtype=np.float64) / 255.0)
        luts = np.rint(_srgb_encode(np.array(order, dtype=np.float64)[:, None] * lin[None, :]) * 255.0).astype(np.uint8)
        if len(order) == 1:
            px[:, :, :3] = luts[0, px[:, :, :3]]
            return scales

        label = np.full((h, w), -1, dtype=np.int16)
        for k, chunks in primary.items():
            if chunks:
                ys, xs, _ = _geom.triangles_cells((h, w), np.concatenate(chunks))
                label[ys, xs] = order.index(k)
        if extra:
            # Freeze the front fallback before adding rear-only coverage so
            # even unreferenced texels keep their original scale.
            free = label < 0
            covered = label[~free]
            label[free] = int(np.bincount(covered).argmax()) if len(covered) else 0
            for k, chunks in extra.items():
                if chunks:
                    ys, xs, _ = _geom.triangles_cells((h, w), np.concatenate(chunks))
                    take = free[ys, xs]
                    label[ys[take], xs[take]] = order.index(k)
        if not _accel.wheel_paint_scale_apply(px, label, luts):
            covered = label[label >= 0]
            base = int(np.bincount(covered).argmax()) if len(covered) else 0
            label[label < 0] = base
            px[:, :, :3] = luts[label[:, :, None], px[:, :, :3]]
        return scales

    def wheel_texture(self) -> bool:
        """Whether the car folder holds the wheel texture (port_car.extract_wheel)."""
        return fm.decoded_atlas(self.car_dir) is not None or self._has(fm.WHEEL)

    def _wheel_settings(self) -> dict[str, dict[str, float]]:
        hit = self.__dict__.get("_wheel_settings_cache")
        if hit is None:
            try:
                hit = fm.wheel_shader_settings(self.car_dir)
            except OSError:
                hit = {}
            self.__dict__["_wheel_settings_cache"] = hit
        return hit
