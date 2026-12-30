"""Plan lamp backing materials and encode the front and rear cover emission maps."""

from __future__ import annotations

import math
from dataclasses import dataclass, field, replace

import numpy as np

from dsfforza.convert import fh4_lamps
from dsfforza.convert import forza_materials as fm
from dsfforza.convert.dsf_materials.base import (
    OPTICS_BACKING_PREFIX,
    OPTICS_GLASS_PREFIX,
    VISIBLE_STEP,
    _pwl_lin_lut,
    fm4_car,
)
from dsfforza.convert.dsf_materials.tiles import TileWrapped, triangle_uv
from dsfforza.convert.dsf_materials.zbuffer import _zbuffer_fragments
from dsfforza.formats.dds import dds_header, encode_dxt5


@dataclass
class CoverEndEmit:
    """Unsplit 4-channel cross-term emit map and VS slot config for one cover end (`rear` or `front`)."""

    dds: bytes
    emit_uv: tuple[float, float, float, float]
    channels: object  # lamp_shaders.CoverEmitChannels
    cov_specs: frozenset[int] = field(default_factory=frozenset)


@dataclass
class NativeLampBundle:
    """Finalized v4 native lamp specs (`FORZA_LampBacking`, `FORZA_LampGlass`) and unsplit
    per-end `FORZA_LampCover` 4-channel cross-term maps."""

    backing_specs: list = field(default_factory=list)
    glass_specs: list = field(default_factory=list)
    backing_map: dict[int, int] = field(default_factory=dict)
    glass_map: dict[int, int] = field(default_factory=dict)
    sub_lb_map: dict[int, dict[int, str]] = field(default_factory=dict)
    cover_emits: dict[str, CoverEndEmit] = field(default_factory=dict)


class _EmissionMixin:
    # -- rendering --
    def _collect_v4_cover_tris(self, sections, *, front: bool = False):
        """Collect finest-LOD rear (`front=False`) or front (`front=True`) textured
        `FORZA_LampCover` triangles: `(P, cov_spec_indices)` or None."""
        per_lod: dict[int, tuple[list, set[int]]] = {}
        for section in sections:
            for sub in section.subsections:
                sid = id(sub)
                dual = self.optics_cov_dual_end.get(sid)
                if dual is not None:
                    cov_idx = dual[0] if front else dual[1]
                else:
                    cov_idx = self.optics_cov_map.get(sid)
                if cov_idx is None:
                    continue
                spec = self.optics_cov_specs[cov_idx]
                if not spec.is_textured:
                    continue
                if dual is None and bool(spec.is_rear) == front:
                    continue
                pool = section.vertices_for(sub)
                if not pool:
                    continue
                bucket = per_lod.setdefault(sub.lod, ([], set()))
                for k, tri in enumerate(sub.triangles()):
                    if (sid, k) in self.dropped:
                        continue
                    pts = [pool[i].position for i in tri]
                    z_sum = pts[0][2] + pts[1][2] + pts[2][2]
                    if (z_sum >= 0.0) if front else (z_sum <= 0.0):
                        continue
                    bucket[0].append(pts)
                    bucket[1].add(cov_idx)
        non_empty = {lod: v for lod, v in per_lod.items() if v[0]}
        if not non_empty:
            return None
        p_list, spec_idxs = non_empty[min(non_empty)]
        return np.asarray(p_list, dtype=np.float64), frozenset(spec_idxs)

    @staticmethod
    def _lamp_slot_by_lb(lamps) -> dict[int, object]:
        slot_by_id = {lid: sl for _, lid, sl in getattr(lamps, "slots", ()) if sl is not None}
        lamps_dict = getattr(lamps, "lamps", None)
        if not isinstance(lamps_dict, dict):
            return {}
        return {
            int(lamp.light_id) + 1: slot_by_id.get(lamp.light_id, lamp)
            for lamp in lamps_dict.values()
            if getattr(lamp, "light_id", None) is not None
        }

    @staticmethod
    def _lamp_info_by_lb(lamps, *, front: bool) -> dict[int, tuple[str, str]]:
        """Map `light_byte -> (function, side)` for assigned lamps at `front`."""
        lamps_dict = getattr(lamps, "lamps", None)
        if not isinstance(lamps_dict, dict):
            return {}
        out: dict[int, tuple[str, str]] = {}
        for lamp in lamps_dict.values():
            lid = getattr(lamp, "light_id", None)
            if lid is None or bool(getattr(lamp, "front", False)) != front:
                continue
            out[int(lid) + 1] = (str(getattr(lamp, "function", "other")), str(getattr(lamp, "side", "C")))
        return out

    @staticmethod
    def _cover_lamp_info(lamps, lb_info, sid, k, lb):
        # Two same-function emitters can share a donor byte (#831). Keep
        # each triangle's own side for the channel's L/R area totals. Leave
        # the switch choice on cross-function fallbacks unchanged.
        fn, side = lb_info[lb]
        key = getattr(lamps, "tri_lamp", {}).get((sid, k))
        if key is not None and lamps.lamps[key].function == fn:
            side = lamps.lamps[key].side
        return fn, side

    def _resolve_backing_spec_entry(
        self,
        sid: int,
        tech: str,
        slot,
        settings,
        *,
        is_fm4: bool,
        has_head: bool,
        has_fh1_head: bool,
        behind: bool,
    ):
        from dsfforza.convert import lamp_shaders as ls

        spec = ls.backing_spec(
            tech.removeprefix(fh4_lamps.EMITTING_LENS),
            settings,
            fm4=is_fm4,
            dsf_type=getattr(slot, "type", None),
            dsf_colour=getattr(slot, "colour", None),
            has_head_tech=has_head,
            has_fh1_head_emitter=has_fh1_head,
            behind_lens=behind,
        )
        if tech.startswith(fh4_lamps.EMITTING_LENS):
            spec = replace(spec, emitting_lens=True, mask_mode=0)
        elif (pbr := getattr(self, "fh4_backings", {}).get(sid)) is not None:
            spec = replace(spec, fh4_pbr=pbr, mask_mode=0)
        fh4_emits = getattr(self, "fh4_emissions", None)
        if isinstance(fh4_emits, dict) and (chroma := fh4_emits.get(sid)) is not None:
            spec = ls.apply_fh4_chromaticity(spec, chroma)
        return spec

    def plan_backing_specs(self, sections, lamps=None) -> tuple[list, list, dict, dict, dict]:
        """Resolve and deduplicate `BackingSpec`s for all opaque (`FORZA_LampBacking`) and
        translucent (`FORZA_LampGlass`) native lamp subsections from the finalized `LampPlan`."""
        from dsfforza.convert import lamp_shaders as ls

        self.optics_backing_specs = []
        self.optics_glass_specs = []
        self.optics_backing_map = {}
        self.optics_glass_map = {}
        self.optics_sub_lb_map = {}
        if not self.optics_backing_subs and not self.optics_glass_subs:
            return [], [], {}, {}, {}

        is_fm4 = fm4_car(self.car_dir)
        settings = ls.parse_lamp_settings(self.car_dir)
        all_techs = set(self.optics_backing_subs.values()) | set(self.optics_glass_subs.values())
        has_fh1_head = (not is_fm4) and bool(all_techs & ls.FH1_HEAD_EMITTER_TECHS)
        has_head_any = bool(all_techs & ls.HEAD_TECHS)
        lb_slot = self._lamp_slot_by_lb(lamps) if lamps is not None else {}
        by_sid = {id(sub): sub for section in sections for sub in section.subsections}
        head_lods = {
            by_sid[sid].lod
            for sub_dict in (self.optics_backing_subs, self.optics_glass_subs)
            for sid, tech in sub_dict.items()
            if sid in by_sid and tech in ls.HEAD_TECHS
        }

        bak_idx_by_spec: dict = {}
        gls_idx_by_spec: dict = {}

        def _add_spec(spec, *, is_glass: bool) -> int:
            if is_glass:
                idx = gls_idx_by_spec.setdefault(spec, len(self.optics_glass_specs))
                if idx == len(self.optics_glass_specs):
                    self.optics_glass_specs.append(spec)
                return idx
            idx = bak_idx_by_spec.setdefault(spec, len(self.optics_backing_specs))
            if idx == len(self.optics_backing_specs):
                self.optics_backing_specs.append(spec)
            return idx

        knockout_lenses = getattr(self, "knockout_lenses", ())
        for is_glass, sub_dict in ((False, self.optics_backing_subs), (True, self.optics_glass_subs)):
            prefix = OPTICS_GLASS_PREFIX if is_glass else OPTICS_BACKING_PREFIX
            dest_map = self.optics_glass_map if is_glass else self.optics_backing_map
            for sid, tech in sub_dict.items():
                if not is_glass and sid in knockout_lenses:
                    dest_map[sid] = _add_spec(ls.knockout_lens_spec(), is_glass=False)
                    continue
                sub = by_sid.get(sid)
                if lamps is not None and sub is not None:
                    sub_lmap = (
                        lamps.emit_light_map(sub) if hasattr(lamps, "emit_light_map") else lamps.sub_light_map(sub)
                    )
                else:
                    sub_lmap = {}
                lbs = sorted(set(sub_lmap.values())) if sub_lmap else [0]
                if sub is not None and sub_lmap and len(sub_lmap) < len(sub.triangles()):
                    lbs = [0, *lbs]
                behind = bool(self.optics_glass_behind.get(sid, False)) if is_glass else False
                has_head = (sub.lod in head_lods) if sub is not None else has_head_any
                lb_to_idx: dict[int, int] = {}
                for lb in lbs:
                    slot = lb_slot.get(lb) if lb > 0 else None
                    spec = self._resolve_backing_spec_entry(
                        sid,
                        tech,
                        slot,
                        settings,
                        is_fm4=is_fm4,
                        has_head=has_head,
                        has_fh1_head=has_fh1_head,
                        behind=behind,
                    )
                    lb_to_idx[lb] = _add_spec(spec, is_glass=is_glass)
                unique_idxs = sorted(set(lb_to_idx.values()))
                dest_map[sid] = unique_idxs[0]
                if len(unique_idxs) > 1:
                    self.optics_sub_lb_map[sid] = {lb: f"{prefix}{idx}" for lb, idx in lb_to_idx.items()}

        return (
            self.optics_backing_specs,
            self.optics_glass_specs,
            self.optics_backing_map,
            self.optics_glass_map,
            self.optics_sub_lb_map,
        )

    def _backing_spec_for_tri(self, sid: int, lb: int):
        """Return resolved `BackingSpec` for triangle `(sid, lb)`, or None."""
        lb_map = self.optics_sub_lb_map.get(sid)
        if lb_map is not None:
            kind = lb_map.get(lb) or lb_map.get(0)
            if kind is None:
                return None
            if kind.startswith(OPTICS_BACKING_PREFIX):
                return self.optics_backing_specs[int(kind[len(OPTICS_BACKING_PREFIX) :])]
            if kind.startswith(OPTICS_GLASS_PREFIX):
                return self.optics_glass_specs[int(kind[len(OPTICS_GLASS_PREFIX) :])]
            return None
        if sid in self.optics_backing_map:
            return self.optics_backing_specs[self.optics_backing_map[sid]]
        if sid in self.optics_glass_map:
            return self.optics_glass_specs[self.optics_glass_map[sid]]
        return None

    @staticmethod
    def _assign_cover_channels(funcs: list[str], *, front: bool) -> dict[str, int]:
        """Assign emitting lamp functions behind one cover end to channels 0..3.

        Channel 0 (DXT5 A) supports two-state `col0_run/run_lvl0` and gets `tail` (rear) or
        `head` (front); channel 1 (R) gets `reverse`/`position`; channel 2 (G) gets `indicator`;
        channel 3 (B) gets any remaining function (`brake`, `brake_ind`, `drl_ind`, `fog`, etc.).
        When a rear end has >4 functions because one side uses `tail` (`0x18`) and the other
        `brake_ind` (`0x19`/`0x1A`, identical `inv_slot_scale` & `run_frac=0.2`), `brake_ind`
        shares channel 0 via its per-side `slot_l`/`slot_r` uniform. If >4 incompatible
        functions still remain (e.g. `fog`, which DSF never lights, alongside 4 active rear
        functions on `fh1/FER_F50_95`), keep the 4 highest-priority functions (`lights.PRIORITY`)
        in the cross-term map; omitted functions still transmit `(1 - a)^2 * B_emit` directly
        from `FORZA_LampBacking` (#1050)."""
        from dsfforza.convert import lights

        preferred = (
            {0: ("head",), 1: ("position",), 2: ("indicator",), 3: ("drl_ind", "tail", "fog")}
            if front
            else {0: ("tail",), 1: ("reverse",), 2: ("indicator",), 3: ("brake", "brake_ind", "drl_ind", "fog")}
        )
        out: dict[str, int] = {}
        used_ch: set[int] = set()
        for ch, names in preferred.items():
            for fn in names:
                if fn in funcs and fn not in out and ch not in used_ch:
                    out[fn] = ch
                    used_ch.add(ch)
                    break
        if not front and "brake_ind" in funcs and "brake_ind" not in out and "tail" in out and len(funcs) > 4:
            out["brake_ind"] = out["tail"]
        free_ch = [c for c in range(4) if c not in used_ch]
        remaining = sorted((fn for fn in funcs if fn not in out), key=lambda fn: (lights.PRIORITY.get(fn, 9), fn))
        for fn in remaining:
            if not free_ch:
                break
            out[fn] = free_ch.pop(0)
        return out

    @staticmethod
    def _encode_cover_emit_v4_dds(ch_lin: np.ndarray, ew: int, eh: int) -> bytes | None:
        """Encode 4-channel linear backing masks `(4, eh, ew)` in `[0, 1]` into a linear DXT5 DDS
        (ch0->A, ch1->R, ch2->G, ch3->B), downsampling in linear space BEFORE `sqrt()`."""
        if float(ch_lin.max()) <= 1e-4:
            return None
        mips = max(1, int(math.log2(min(ew, eh))) - 1)
        levels: list[bytes] = []
        cur = ch_lin
        w, h = ew, eh
        for lvl in range(mips):
            enc = np.clip(np.rint(np.sqrt(np.clip(cur, 0.0, 1.0)) * 255.0), 0, 255).astype(np.uint8)
            rgba = np.empty((h, w, 4), dtype=np.uint8)
            rgba[..., 0] = enc[1]  # R = ch1
            rgba[..., 1] = enc[2]  # G = ch2
            rgba[..., 2] = enc[3]  # B = ch3
            rgba[..., 3] = enc[0]  # A = ch0 (independent DXT5 alpha block)
            levels.append(encode_dxt5(rgba.tobytes(), w, h))
            if lvl + 1 >= mips or w < 8 or h < 8:
                break
            cur = 0.25 * (cur[:, 0::2, 0::2] + cur[:, 0::2, 1::2] + cur[:, 1::2, 0::2] + cur[:, 1::2, 1::2])
            w //= 2
            h //= 2
        return dds_header(ew, eh, len(levels), template=None, fourcc=b"DXT5") + b"".join(levels)

    def _collect_v4_backing_end(self, sections, lamps, *, front: bool):
        """Collect finest-LOD backing triangles (both opaque `FORZA_LampBacking` and translucent
        `FORZA_LampGlass`) at `front`: returns `(groups, func_specs)` where each group is keyed by
        `(func, lb, spec, sw_col)` and non-emitting occluders carry `func=None`."""
        by_sub = {sub_id: m for (_, sub_id), m in self.resolved.items()}
        bak_subs = [
            (section, sub, by_sub[id(sub)])
            for section in sections
            for sub in section.subsections
            if id(sub) in by_sub
            and (id(sub) in self.optics_backing_subs or id(sub) in self.optics_glass_subs)
            and by_sub[id(sub)].kind in ("textured", "swatch")
        ]
        if not bak_subs:
            return None
        lamp_lod = min(sub.lod for _, sub, _ in bak_subs)
        lb_info = self._lamp_info_by_lb(lamps, front=front)
        groups: dict[tuple, tuple[list, list]] = {}
        active_funcs: dict[str, list[tuple[int, str, object, float]]] = {}
        from dsfforza.formats.carbin import pool_arrays, sub_tri_array

        for section, sub, m in bak_subs:
            if sub.lod != lamp_lod:
                continue
            pool = section.vertices_for(sub)
            if not pool:
                continue
            t_arr = sub_tri_array(sub)
            if not len(t_arr):
                continue
            sid = id(sub)
            sw_col = m.colour if m.kind == "swatch" else None
            pos_arr, _, uv0_arr, *_ = pool_arrays(pool)
            pts_all = pos_arr[t_arr]
            z_sum = pts_all[:, 0, 2] + pts_all[:, 1, 2] + pts_all[:, 2, 2]
            keep = np.flatnonzero(z_sum < 0.0 if front else z_sum > 0.0)
            if not len(keep):
                continue
            pts_k = pts_all[keep]
            if front:
                pts_k = pts_k.copy()
                pts_k[:, :, 2] = -pts_k[:, :, 2]
            e1 = pts_k[:, 1] - pts_k[:, 0]
            e2 = pts_k[:, 2] - pts_k[:, 0]
            areas_k = 0.5 * np.linalg.norm(np.cross(e1, e2), axis=1)
            pts_list = pts_k.tolist()
            areas_list = areas_k.tolist()
            uv_all = (
                None
                if sw_col is not None
                else (None if isinstance(m, TileWrapped) else m.uv_array(uv0_arr)[t_arr[keep]].tolist())
            )
            uv0_list = uv0_arr[t_arr[keep]].tolist() if (sw_col is None and uv_all is None) else None
            for idx_i, k in enumerate(keep.tolist()):
                pts_i = pts_list[idx_i]
                pts = [
                    (pts_i[0][0], pts_i[0][1], pts_i[0][2]),
                    (pts_i[1][0], pts_i[1][1], pts_i[1][2]),
                    (pts_i[2][0], pts_i[2][1], pts_i[2][2]),
                ]
                lb = lamps.light_byte(sub, k) if lamps is not None else 0
                spec = self._backing_spec_for_tri(sid, lb) if lb > 0 else None
                is_emit = (
                    spec is not None
                    and spec.mask_mode < 3
                    and spec.inv_slot_scale > 0.0
                    and (max(spec.glow_rgb_lin) > 0.0 or max(spec.glow_run_rgb_lin) > 0.0)
                    and lb in lb_info
                )
                if is_emit:
                    fn, side = self._cover_lamp_info(lamps, lb_info, sid, k, lb)
                    active_funcs.setdefault(fn, []).append((lb, side, spec, areas_list[idx_i]))
                    gkey = (fn, lb, spec, sw_col)
                else:
                    gkey = (None, 0, None, sw_col)
                if sw_col is not None:
                    uvs = [(0.0, 0.0), (0.0, 0.0), (0.0, 0.0)]
                elif uv_all is not None:
                    u_i = uv_all[idx_i]
                    uvs = [(u_i[0][0], u_i[0][1]), (u_i[1][0], u_i[1][1]), (u_i[2][0], u_i[2][1])]
                else:
                    uvs = triangle_uv(m, uv0_list[idx_i])
                p_list, u_list = groups.setdefault(gkey, ([], []))
                p_list.append(pts)
                u_list.append(uvs)
        return (groups, active_funcs) if active_funcs else None

    @staticmethod
    def _resolve_v4_cover_channels(active_funcs: dict, func_to_ch: dict[str, int]):
        """Resolve per-channel L/R uniform VS slots, inverse scales, and Forza HDR colors."""
        from dsfforza.convert import lamp_shaders as ls

        by_ch: dict[int, list] = {}
        for fn, entries in active_funcs.items():
            ch = func_to_ch.get(fn)
            if ch is not None:
                by_ch.setdefault(ch, []).extend(entries)
        slot_l = [0.0, 0.0, 0.0, 0.0]
        slot_r = [0.0, 0.0, 0.0, 0.0]
        inv_sc = [0.0, 0.0, 0.0, 0.0]
        ch_cols: list[tuple[float, float, float]] = [(0.0, 0.0, 0.0)] * 4
        ch_peak = [0.0, 0.0, 0.0, 0.0]
        col0_run = (0.0, 0.0, 0.0)
        run_lvl0 = 0.0
        for ch, entries in by_ch.items():
            area_l: dict[int, float] = {}
            area_r: dict[int, float] = {}
            best_spec = None
            best_peak = -1.0
            for lb, side, spec, area in entries:
                if side in ("L", "C"):
                    area_l[lb] = area_l.get(lb, 0.0) + area
                if side in ("R", "C"):
                    area_r[lb] = area_r.get(lb, 0.0) + area
                pk = max(*spec.glow_rgb_lin, *spec.glow_run_rgb_lin)
                if pk > best_peak:
                    best_peak = pk
                    best_spec = spec
            if area_l:
                slot_l[ch] = float(max(area_l, key=area_l.__getitem__))
            if area_r:
                slot_r[ch] = float(max(area_r, key=area_r.__getitem__))
            if best_spec is not None:
                inv_sc[ch] = best_spec.inv_slot_scale
                ch_cols[ch] = best_spec.glow_rgb_lin
                ch_peak[ch] = max(best_peak, 1e-6)
                if ch == 0 and best_spec.run_lvl > 0.0:
                    col0_run = best_spec.glow_run_rgb_lin
                    run_lvl0 = best_spec.run_lvl
        channels = ls.CoverEmitChannels(
            slot_l=tuple(slot_l),
            slot_r=tuple(slot_r),
            inv_scale=tuple(inv_sc),
            col0=ch_cols[0],
            col0_run=col0_run,
            run_lvl0=run_lvl0,
            col1=ch_cols[1],
            col2=ch_cols[2],
            col3=ch_cols[3],
        )
        return channels, ch_peak

    @staticmethod
    def _eval_v4_group_mask(
        spec, sw_col, ratio: float, u_f: np.ndarray, v_f: np.ndarray, raw_img: np.ndarray, pwl_lut: np.ndarray
    ) -> np.ndarray:
        if spec.mask_mode == 2:
            return np.full(len(u_f), ratio, dtype=np.float64)
        if sw_col is not None:
            if spec.mask_mode == 1:
                gsum = max(sum(spec.glow_rgb_lin), 1e-6)
                m0 = sum(float(pwl_lut[sw_col[i]]) * spec.glow_rgb_lin[i] for i in range(3)) / gsum
            else:
                m0 = sw_col[3] / 255.0
            return np.full(len(u_f), m0 * ratio, dtype=np.float64)
        sh, sw = raw_img.shape[:2]
        lu = (u_f.clip(0.0, 1.0) * sw).astype(np.int64).clip(0, sw - 1)
        lv = (v_f.clip(0.0, 1.0) * sh).astype(np.int64).clip(0, sh - 1)
        if spec.mask_mode == 1:
            rgb = pwl_lut[raw_img[lv, lu, :3]]
            g = np.asarray(spec.glow_rgb_lin, dtype=np.float64)
            return (rgb @ g) / max(float(g.sum()), 1e-6) * ratio
        return (raw_img[lv, lu, 3].astype(np.float64) / 255.0) * ratio

    def _build_end_cover_emit_v4(self, sections, lamps, *, front: bool, place=None) -> CoverEndEmit | None:
        """Build ONE unsplit 4-channel linear DXT5 cross-term emit map and uniform VS slot
        config (`CoverEmitChannels`) for one cover end (`front` or `rear`)."""
        cov = self._collect_v4_cover_tris(sections, front=front)
        if cov is None:
            return None
        p_cov, cov_specs = cov
        bak = self._collect_v4_backing_end(sections, lamps, front=front)
        if bak is None:
            return None
        groups, active_funcs = bak
        func_to_ch = self._assign_cover_channels(sorted(active_funcs), front=front)
        channels, ch_peak = self._resolve_v4_cover_channels(active_funcs, func_to_ch)

        x_min, x_max = float(p_cov[..., 0].min()), float(p_cov[..., 0].max())
        y_min, y_max = float(p_cov[..., 1].min()), float(p_cov[..., 1].max())
        dx, dy = max(x_max - x_min, VISIBLE_STEP), max(y_max - y_min, VISIBLE_STEP)
        ew = min(512, max(64, 1 << (max(1, math.ceil(dx / VISIBLE_STEP) + 4) - 1).bit_length()))
        eh = min(256, max(32, 1 << (max(1, math.ceil(dy / VISIBLE_STEP) + 4) - 1).bit_length()))
        step_x, step_y = dx / max(ew - 4, 1), dy / max(eh - 4, 1)
        x0, y0 = 0.5 * (x_min + x_max) - 0.5 * ew * step_x, 0.5 * (y_min + y_max) - 0.5 * eh * step_y
        x1, y1 = x0 + ew * step_x, y0 + eh * step_y

        sw, sh, raw_src = self.atlases.get(fm.LIGHTS_RAW)
        raw_img = np.frombuffer(bytes(raw_src), np.uint8).reshape(sh, sw, 4)
        pwl_lut, cull_sign = _pwl_lin_lut(), (-1 if front else 1)

        p_cov_use = p_cov.copy() if front else p_cov
        if front:
            p_cov_use[..., 2] = -p_cov_use[..., 2]
        cov_z = np.full(eh * ew, -np.inf, dtype=np.float64)
        cs, cz, _, _ = _zbuffer_fragments(
            p_cov_use,
            np.zeros((len(p_cov_use), 3, 2), dtype=np.float64),
            x0,
            y0,
            ew,
            eh,
            cull_sign=cull_sign,
            step_x=step_x,
            step_y=step_y,
        )
        if not len(cs):
            return None
        np.maximum.at(cov_z, cs, cz)

        bak_z, ch_buf = np.full(eh * ew, -np.inf, dtype=np.float64), np.zeros((4, eh * ew), dtype=np.float64)
        for (fn, _lb, spec, sw_col), (p_list, u_list) in groups.items():
            samp, z_f, u_f, v_f = _zbuffer_fragments(
                np.asarray(p_list, dtype=np.float64),
                np.asarray(u_list, dtype=np.float64),
                x0,
                y0,
                ew,
                eh,
                cull_sign=cull_sign,
                step_x=step_x,
                step_y=step_y,
            )
            if not len(samp):
                continue
            order = np.lexsort((z_f, samp))
            s_o = samp[order]
            last = np.ones(len(s_o), dtype=bool)
            last[:-1] = s_o[:-1] != s_o[1:]
            idx = order[last]
            better = z_f[idx] > bak_z[samp[idx]]
            if not better.any():
                continue
            win = idx[better]
            s_w = samp[win]
            bak_z[s_w], ch_buf[:, s_w] = z_f[win], 0.0
            if fn is None or spec is None:
                continue
            ch = func_to_ch.get(fn)
            if ch is None:
                continue
            ratio = min(1.0, max(*spec.glow_rgb_lin, *spec.glow_run_rgb_lin) / ch_peak[ch])
            ch_buf[ch, s_w] = np.clip(
                self._eval_v4_group_mask(spec, sw_col, ratio, u_f[win], v_f[win], raw_img, pwl_lut), 0.0, 1.0
            )

        ok = np.isfinite(cov_z) & np.isfinite(bak_z) & (cov_z >= bak_z - 1e-4)
        ch_buf[:, ~ok] = 0.0
        dds = self._encode_cover_emit_v4_dds(ch_buf.reshape(4, eh, ew), ew, eh)
        if dds is None:
            return None
        if place is not None:
            dx0, dy0, _ = place.point((x0, y0, 0.0))
            dx1, dy1, _ = place.point((x1, y1, 0.0))
        else:
            dx0, dy0, dx1, dy1 = -x0, y0, -x1, y1
        sx, sy = 1.0 / (dx1 - dx0), 1.0 / (dy1 - dy0)
        return CoverEndEmit(dds=dds, emit_uv=(sx, sy, -dx0 * sx, -dy0 * sy), channels=channels, cov_specs=cov_specs)

    def build_cover_emit_maps(self, sections, lamps, place=None) -> dict[str, CoverEndEmit] | None:
        """Build ONE 4-channel linear DXT5 cross-term emit map per cover end (`rear`, `front`)
        for unsplit v4 `FORZA_LampCover` MACOs (zero triangle slicing, zero cover MACO cloning)."""
        if (
            not self.optics_cov_map
            or self.atlases is None
            or fm.LIGHTS_RAW not in self.families
            or not any(s.is_textured for s in self.optics_cov_specs)
        ):
            return None
        out: dict[str, CoverEndEmit] = {}
        for end, front in (("rear", False), ("front", True)):
            built = self._build_end_cover_emit_v4(sections, lamps, front=front, place=place)
            if built is not None:
                out[end] = built
        return out or None

    def build_native_lamp_bundle(self, sections, lamps=None, place=None) -> NativeLampBundle | None:
        """Build deduplicated v4 `FORZA_LampBacking` / `FORZA_LampGlass` specs and unsplit
        per-end `FORZA_LampCover` 4-channel cross-term maps from the finalized `LampPlan`."""
        if not self.native_optics:
            return None
        b_specs, g_specs, b_map, g_map, sub_lb_map = self.plan_backing_specs(sections, lamps)
        cover_emits = self.build_cover_emit_maps(sections, lamps, place=place) if lamps is not None else None
        if not b_specs and not g_specs and not cover_emits:
            return None
        return NativeLampBundle(
            backing_specs=list(b_specs),
            glass_specs=list(g_specs),
            backing_map=dict(b_map),
            glass_map=dict(g_map),
            sub_lb_map={k: dict(v) for k, v in sub_lb_map.items()},
            cover_emits=cover_emits or {},
        )
