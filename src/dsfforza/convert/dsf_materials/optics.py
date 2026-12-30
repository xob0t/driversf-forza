"""Identify native lamp optics and resolve the depth order of lenses and covers."""

from __future__ import annotations

import math

import numpy as np

from dsfforza.convert import fh4_lamps
from dsfforza.convert import forza_materials as fm
from dsfforza.convert.dsf_materials.base import TEXTURED_COVERS, VISIBLE_STEP, WINDOW_SECTIONS
from dsfforza.convert.dsf_materials.zbuffer import _zbuffer_fragments


class _OpticsMixin:
    @staticmethod
    def _sub_has_ends(section, sub) -> tuple[bool, bool]:
        """Return ``(has_front, has_rear)`` in Forza coords (-z front, +z rear) for ``sub``."""
        from dsfforza.formats.carbin import pool_arrays, sub_tri_array

        pool = section.vertices_for(sub)
        if not pool:
            return False, False
        t_arr = sub_tri_array(sub)
        if not len(t_arr):
            return False, False
        z = pool_arrays(pool)[0][:, 2][t_arr]
        cz = (z[:, 0] + z[:, 1] + z[:, 2]) / 3.0
        return bool((cz <= 0.0).any()), bool((cz > 0.0).any())

    def _reset_native_optics_state(self) -> None:
        self.optics_mul_specs = []
        self.fh4_backings = {}
        self.fh4_emissions = {}
        self.emitting_lenses = set()
        self.knockout_lenses = set()
        self.optics_mul_map = {}
        self.optics_cov_specs = []
        self.optics_cov_map = {}
        self.optics_cov_dual_end = {}
        self.optics_backing_subs = {}
        self.optics_glass_subs = {}
        self.optics_glass_behind = {}
        self.optics_backing_specs = []
        self.optics_glass_specs = []
        self.optics_backing_map = {}
        self.optics_glass_map = {}
        self.optics_sub_lb_map = {}

    def _collect_backing(self, sid, material, settings, sheets):
        from dsfforza.convert import lenses

        emit = sheets.emission(material.bounds) if sheets is not None and hasattr(sheets, "emission") else None
        if isinstance(emit, tuple) and len(emit) == 3:
            self.fh4_emissions[sid] = emit
        t = material.technique.lower()
        glass = (t.startswith(lenses.LAMP_GLASS) and t not in TEXTURED_COVERS) or t == "reflector"
        if glass and float(settings.get(t, {}).get("glassmaxopacity", 1.0)) < 0.999:
            self.optics_glass_subs[sid] = t
            return
        # Active twins are installed after slot assignment. Only passive
        # glass belongs in the shatter-only optics_mul_map.
        self.optics_backing_subs[sid] = t
        if t.startswith(fh4_lamps.EMITTING_LENS):
            self.emitting_lenses.add(sid)
        elif sheets is not None and (pbr := sheets.backing(material.bounds)) is not None:
            self.fh4_backings[sid] = pbr

    def _has_knockout_alpha(self, material) -> bool:
        """True when a detail_glass_fh4 cell carries fractional/zero alpha coverage (cov < 1)."""
        if material.kind == "swatch":
            colour = getattr(material, "colour", None)
            if isinstance(colour, tuple) and len(colour) == 4:
                return colour[3] < 255
        elif material.kind != "textured":
            return False
        if material.bounds is None or self.atlases is None:
            return False
        bounds = material.bounds
        if not isinstance(bounds, (tuple, list)) or len(bounds) != 4:
            return False
        if not all(isinstance(v, (int, float)) and math.isfinite(float(v)) for v in bounds):
            return False
        try:
            w, h, raw = self.atlases.get(fm.LIGHTS_FH4)
        except (FileNotFoundError, KeyError, ValueError, TypeError):
            return False
        if not isinstance(w, int) or not isinstance(h, int) or w <= 0 or h <= 0 or len(raw) != w * h * 4:
            return False
        u0, v0, u1, v1 = bounds
        x0 = max(0, min(w - 1, int(math.floor(u0 * w))))
        x1 = max(x0 + 1, min(w, int(math.ceil(u1 * w))))
        y0 = max(0, min(h - 1, int(math.floor(v0 * h))))
        y1 = max(y0 + 1, min(h, int(math.ceil(v1 * h))))
        alpha = np.frombuffer(raw, np.uint8).reshape(h, w, 4)[y0:y1, x0:x1, 3]
        return bool(alpha.size and (alpha < 255).any())

    def _register_knockout_lens(self, section, sub, m, raw_families) -> None:
        import dataclasses

        sid = id(sub)
        self.optics_backing_subs[sid] = "detail_glass_fh4"
        self.emitting_lenses.add(sid)
        self.knockout_lenses.add(sid)
        self.optics_sub_info[sid] = (section.name, sub.material)
        self.resolved[(id(section), sid)] = dataclasses.replace(m, family=fm.LIGHTS_FH4)
        raw_families.add(fm.LIGHTS_FH4)

    def _collect_native_optics(self, body) -> None:
        """Route detail_glass_*, non-window lights_glass, lamp-cover glass, translucent
        lights_gls_*/reflector (FORZA_LampGlass), and all opaque Forza backing lamps
        (FORZA_LampBacking) onto native GPU GPCH shaders sampling the raw Lights sheet."""
        import dataclasses

        from dsfforza.convert import lamp_shaders

        full_settings = lamp_shaders.parse_lamp_settings(self.car_dir)
        # The PC sheet already encodes sRGB. Only the disc atlas needs Xenos PWL.
        backing_family = fm.LIGHTS_FH4 if fm.decoded_atlas(self.car_dir) is not None else fm.LIGHTS_RAW
        self._reset_native_optics_state()
        sheets = fm.scene_sheets(self.car_dir)
        mul_by_spec: dict = {}
        cov_by_spec: dict = {}
        raw_families = set()
        win_secs = set(WINDOW_SECTIONS)

        def _add_cov(spec) -> int:
            idx = cov_by_spec.setdefault(spec, len(self.optics_cov_specs))
            if idx == len(self.optics_cov_specs):
                self.optics_cov_specs.append(spec)
            return idx

        for section in body:
            for sub in section.subsections:
                m = self.resolved.get((id(section), id(sub)))
                if m is None:
                    continue
                t = m.technique.lower()
                if (
                    t.startswith("detail_glass_")
                    and not t.startswith(fh4_lamps.EMITTING_LENS)
                    and m.family == fm.LIGHTS
                    and m.kind in ("textured", "swatch")
                ):
                    if t == "detail_glass_fh4" and self._has_knockout_alpha(m):
                        self._register_knockout_lens(section, sub, m, raw_families)
                        continue
                    spec = lamp_shaders.lens_mul_spec(t, full_settings)
                    idx = mul_by_spec.setdefault(spec, len(self.optics_mul_specs))
                    if idx == len(self.optics_mul_specs):
                        self.optics_mul_specs.append(spec)
                    self.optics_mul_map[id(sub)] = idx
                    self.optics_sub_info[id(sub)] = (section.name, sub.material)
                    family = fm.LIGHTS_FH4 if t == "detail_glass_fh4" else fm.LIGHTS_RAW
                    self.resolved[(id(section), id(sub))] = dataclasses.replace(m, family=family)
                    raw_families.add(family)
                elif (
                    t in TEXTURED_COVERS
                    and fm.glass_name(section.name) not in win_secs
                    and m.family == fm.LIGHTS
                    and m.kind in ("textured", "swatch")
                ):
                    has_front, has_rear = self._sub_has_ends(section, sub)
                    if has_front and has_rear:
                        f_idx = _add_cov(lamp_shaders.cover_spec("lights_glass", full_settings, is_rear=False))
                        r_idx = _add_cov(lamp_shaders.cover_spec("lights_glass", full_settings, is_rear=True))
                        self.optics_cov_dual_end[id(sub)] = (f_idx, r_idx)
                        idx = r_idx
                    else:
                        idx = _add_cov(lamp_shaders.cover_spec("lights_glass", full_settings, is_rear=has_rear))
                    self.optics_cov_map[id(sub)] = idx
                    self.optics_sub_info[id(sub)] = (section.name, sub.material)
                    m_raw = dataclasses.replace(m, role=fm.TEXTURED, family=fm.LIGHTS_RAW)
                    self.resolved[(id(section), id(sub))] = m_raw
                    raw_families.add(fm.LIGHTS_RAW)
                elif lamp_shaders.is_lamp_cover_glass(section.name, sub.material, win_secs):
                    idx = _add_cov(lamp_shaders.cover_spec("glass", full_settings))
                    self.optics_cov_map[id(sub)] = idx
                    self.optics_sub_info[id(sub)] = (section.name, sub.material)
                elif m.family == fm.LIGHTS and m.kind in ("textured", "swatch") and m.role == fm.TEXTURED:
                    self._collect_backing(id(sub), m, full_settings, sheets)
                    self.optics_sub_info[id(sub)] = (section.name, sub.material)
                    self.resolved[(id(section), id(sub))] = dataclasses.replace(m, family=backing_family)
                    raw_families.add(backing_family)
        for family in sorted(raw_families.difference(self.families)):
            self.families = tuple(self.families) + (family,)
            self.weights.setdefault(family, self.weights.get(fm.LIGHTS, 1.0))
        self._resolve_cover_behind_lens(body)

    def _collect_end_depth_tris(self, body, *, rear: bool):
        """Collect finest-LOD lens (`optics_mul_map`), cover/lamp-glass (`optics_cov_map` |
        `optics_glass_subs`), and opaque triangles at one end (`rear=True`: z > 0; `rear=False`: z < 0)."""
        from dsfforza.formats.carbin import pool_arrays, sub_tri_array

        mul_by_lod: dict[int, list] = {}
        cov_by_lod: dict[int, dict[int, list]] = {}
        op_by_lod: dict[int, list] = {}
        win_secs = set(WINDOW_SECTIONS)
        for section in body:
            sec_is_win = fm.glass_name(section.name) in win_secs
            for sub in section.subsections:
                sid = id(sub)
                pool = section.vertices_for(sub)
                if not pool:
                    continue
                t_arr = sub_tri_array(sub)
                if not len(t_arr):
                    continue
                pos = pool_arrays(pool)[0][t_arr]
                cz = pos[..., 2].mean(axis=1)
                sel = cz > 0.0 if rear else cz < 0.0
                if not sel.any():
                    continue
                p_end = pos[sel]
                if sid in self.optics_mul_map or sid in self.emitting_lenses:
                    mul_by_lod.setdefault(sub.lod, []).append(p_end)
                elif sid in self.optics_cov_map or sid in self.optics_glass_subs:
                    cov_by_lod.setdefault(sub.lod, {}).setdefault(sid, []).append(p_end)
                elif not sec_is_win and sub.material.lower() not in ("window", "glass"):
                    op_by_lod.setdefault(sub.lod, []).append(p_end)
        if not mul_by_lod or not cov_by_lod:
            return None
        p_mul = np.concatenate(mul_by_lod[min(mul_by_lod)], axis=0)
        cov_l = {sid: np.concatenate(arrs, axis=0) for sid, arrs in cov_by_lod[min(cov_by_lod)].items()}
        p_op = np.concatenate(op_by_lod[min(op_by_lod)], axis=0) if op_by_lod else None
        return p_mul, cov_l, p_op

    @staticmethod
    def _raster_nearest_z(pts: np.ndarray, x0: float, y0: float, w: int, h: int, *, rear: bool) -> np.ndarray:
        """Nearest-to-camera z-buffer on a VISIBLE_STEP XY grid (+z for rear, -z for front)."""
        z = np.full(w * h, -np.inf if rear else np.inf, dtype=np.float64)
        if not len(pts):
            return z
        dummy_uv = np.zeros((len(pts), 3, 2), dtype=np.float64)
        samp, zf, _, _ = _zbuffer_fragments(
            pts, dummy_uv, x0, y0, w, h, cull_sign=1 if rear else -1, step_x=VISIBLE_STEP, step_y=VISIBLE_STEP
        )
        if len(samp):
            if rear:
                np.maximum.at(z, samp, zf)
            else:
                np.minimum.at(z, samp, zf)
        return z

    def _cover_behind_lens_states(self, body) -> dict[tuple[str, str], str]:
        """Classify each overlapping cover `(section_name, material)` as `'behind'` or `'front'`
        relative to mutually visible `detail_glass_*` lenses at the same end."""
        sub_state: dict[tuple[str, str], str] = {}
        for rear in (True, False):
            got = self._collect_end_depth_tris(body, rear=rear)
            if got is None:
                continue
            p_mul, cov_l, p_op = got
            all_cov = np.concatenate(list(cov_l.values()), axis=0)
            x0 = float(min(p_mul[..., 0].min(), all_cov[..., 0].min())) - VISIBLE_STEP
            x1 = float(max(p_mul[..., 0].max(), all_cov[..., 0].max())) + VISIBLE_STEP
            y0 = float(min(p_mul[..., 1].min(), all_cov[..., 1].min())) - VISIBLE_STEP
            y1 = float(max(p_mul[..., 1].max(), all_cov[..., 1].max())) + VISIBLE_STEP
            w = max(1, int(math.ceil((x1 - x0) / VISIBLE_STEP)))
            h = max(1, int(math.ceil((y1 - y0) / VISIBLE_STEP)))
            z_mul = self._raster_nearest_z(p_mul, x0, y0, w, h, rear=rear)
            if p_op is not None:
                m_box = (
                    (p_op[..., 0].max(axis=1) >= x0)
                    & (p_op[..., 0].min(axis=1) <= x1)
                    & (p_op[..., 1].max(axis=1) >= y0)
                    & (p_op[..., 1].min(axis=1) <= y1)
                )
                z_op = self._raster_nearest_z(p_op[m_box], x0, y0, w, h, rear=rear)
            else:
                z_op = np.full(w * h, -np.inf if rear else np.inf, dtype=np.float64)
            mul_vis = np.isfinite(z_mul) & ((z_mul >= z_op - 1e-4) if rear else (z_mul <= z_op + 1e-4))
            for sid, p_cov in cov_l.items():
                z_cov = self._raster_nearest_z(p_cov, x0, y0, w, h, rear=rear)
                cov_vis = np.isfinite(z_cov) & ((z_cov >= z_op - 1e-4) if rear else (z_cov <= z_op + 1e-4))
                ov = mul_vis & cov_vis
                if not ov.any():
                    continue
                diff = (z_mul[ov] - z_cov[ov]) if rear else (z_cov[ov] - z_mul[ov])
                behind_px = int((diff > 1e-4).sum())
                front_px = int((diff < -1e-4).sum())
                key = self.optics_sub_info.get(sid)
                if key is None or (behind_px == 0 and front_px == 0):
                    continue
                st = "behind" if behind_px > front_px else "front"
                if sub_state.get(key) != "behind":
                    sub_state[key] = st
        return sub_state

    def _resolve_cover_behind_lens(self, body) -> None:
        """Determine per-CoverSpec and per-FORZA_LampGlass draw order against `FORZA_LensMultiply`
        (`detail_glass_*`) from actual 3D depth on mutually visible (unoccluded) overlapping pixels."""
        import dataclasses

        if not (self.optics_mul_map or self.emitting_lenses) or (
            not self.optics_cov_map and not self.optics_glass_subs
        ):
            return
        sub_state = self._cover_behind_lens_states(body)
        if not sub_state:
            return
        for sid in self.optics_glass_subs:
            if sub_state.get(self.optics_sub_info.get(sid)) == "behind":
                self.optics_glass_behind[sid] = True
        by_idx: dict[int, list[int]] = {}
        for sid, idx in self.optics_cov_map.items():
            by_idx.setdefault(idx, []).append(sid)
        for idx, sids in list(by_idx.items()):
            states = {
                sub_state[self.optics_sub_info[sid]] for sid in sids if self.optics_sub_info.get(sid) in sub_state
            }
            if not states or states == {"front"}:
                continue
            if states == {"behind"}:
                self.optics_cov_specs[idx] = dataclasses.replace(self.optics_cov_specs[idx], behind_lens=True)
                continue
            new_idx = len(self.optics_cov_specs)
            self.optics_cov_specs.append(dataclasses.replace(self.optics_cov_specs[idx], behind_lens=True))
            for sid in sids:
                if sub_state.get(self.optics_sub_info.get(sid)) == "behind":
                    self.optics_cov_map[sid] = new_idx

    def _plan_native_optics(self, work) -> None:
        """Resolve exterior body subsections and route Forza lenses, covers, translucent
        lamp glass, and backing lamps onto v4 GPU shaders sampling the raw Lights sheet."""
        body = []
        for section, section_lods in work:
            if id(section) in self.wheel_ids:
                continue
            body.append(section)
            for sub in section.subsections:
                if sub.lod in section_lods:
                    self.resolved[(id(section), id(sub))] = self._resolve(section, sub)
        self._collect_native_optics(body)
