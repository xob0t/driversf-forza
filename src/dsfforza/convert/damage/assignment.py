"""Panel assignment helpers for body, cabin, glass and mixed lamp sections."""

from __future__ import annotations

import math
from collections import Counter, defaultdict

import numpy as np

from dsfforza.convert.damage.assign_map import _field_token
from dsfforza.convert.damage.exposed import smooth_labels, smooth_labels_arrays
from dsfforza.convert.damage.host import HostField, section_rule
from dsfforza.convert.damage.mounts import (
    _boxes_overlap,
    _head_assembly_boxes,
    _mount_surface_db,
    _nearest_mount_panel,
    _tri_components,
)
from dsfforza.convert.damage.parts import CARD_DEPTH, PART_MARGIN, in_door_card, part_components, part_components_arrays

# Front structure (37) is the parent of headlights (50/51) in DSF hierarchies;
# forward components of a mixed lamp section sitting on it stay on the headlights,
# while components physically mounted on mirrors, chassis, wings, doors, bonnet or
# front bumper follow their mounting panel (#847).
_KEEP_HEAD_MOUNT_ROLES = frozenset({37, 50, 51})


def _skin_edges(triangles):
    for tri in triangles.tolist():
        a, b, c = map(tuple, tri)
        yield ((a, b), (b, c), (c, a))


def _wing_strips(triangles, owners, contacts, chassis, wings):
    """A return must straddle a split inside one oriented paint surface (#966)."""
    edges = list(_skin_edges(triangles))
    groups = part_components([[frozenset(edge) for edge in tri] for tri in edges])
    candidates = set()
    for hits in contacts:
        group = groups[hits[0]]
        if all(groups[i] == group for i in hits):
            candidates.add(group)
    islands = defaultdict(list)
    for i, group in enumerate(groups):
        if group in candidates:
            islands[group].append(i)
    for indices in islands.values():
        # Group by undirected edge first so a third incidence or duplicate
        # winding vetoes the entire island, including the remote end of a split.
        directed = [edge for i in indices for edge in edges[i]]
        if len(set(directed)) != len(directed) or any(a == b for a, b in directed):
            continue
        pairs = {owners[i] for i in indices}
        if len(pairs) != 2 or chassis not in pairs:
            continue
        (wing,) = pairs - {chassis}
        if wing not in wings or not (triangles[indices, :, 0] * wings[wing] > 0).all():
            continue
        yield wing, indices


def _arch_contacts(backing, lod, assign, chassis, wings):
    draws = defaultdict(list)
    for piece in backing:
        if piece.lod != lod or piece.required_role is not None or not piece.contacts:
            continue
        sub = piece.contacts[0][0]
        if sub.material != "body_fh4" or any(s is not sub for s, _ in piece.contacts):
            continue
        hits = [k for _, k in piece.contacts]
        pairs = {assign.get((id(sub), k)) for k in hits}
        if len(pairs) == 2 and chassis in pairs and pairs - {chassis} <= wings.keys():
            draws[id(sub)].append(hits)
    return draws


def _packed_edges(place, triangles):
    from dsfforza.convert.damage.core import POSITION_UNITS
    from dsfforza.convert.damage.seam_cells import _pack_raw_codes

    xyz = place.points_array(triangles.reshape(-1, 3))
    # SHORT4 position, as in forza2dsf.vertices.encode_vertices_batch.
    raw = np.clip(np.rint(xyz * POSITION_UNITS), -32768, 32767)
    for a, b, c in _pack_raw_codes(raw).reshape(-1, 3).tolist():
        yield ((min(a, b), max(a, b)), (min(b, c), max(b, c)), (min(c, a), max(c, a)))


def _arch_clear(place, sections, lod, backing, assign, wing, island, triangles):
    """Packed coincidence can veto a move, never supply a join.

    Include the free sides of every newly drawn or transferred return. Even
    an unambiguous paint contact can leave the other edge on fixed trim.
    """
    changed = {edge for tri in _packed_edges(place, triangles) for edge in tri}
    fixed = set()
    for piece in backing:
        if piece.lod != lod:
            continue
        before = piece.owner(assign)
        keys = {(id(s), k) for s, k in piece.contacts}
        after = {wing if key in island else assign.get(key) for key in keys}
        if before is not None and len(after) != 1:
            return False
        if len(after) != 1 or before == wing:
            continue
        if after == {wing} and not keys <= island:
            return False
        target = changed if after == {wing} else fixed
        target.update(edge for tri in _packed_edges(place, piece.positions[piece.triangles]) for edge in tri)
    return fixed.isdisjoint(changed) and not _crosses_panel(place, sections, lod, assign, wing, island, changed)


def _crosses_panel(place, sections, lod, assign, wing, island, changed):
    from dsfforza.formats.carbin import pool_arrays

    for section in sections:
        for sub in section.subsections:
            if sub.lod != lod:
                continue
            xyz = pool_arrays(section.vertices_for(sub))[0]
            for k, tri in enumerate(_packed_edges(place, xyz[sub.tri_array()])):
                if not changed.isdisjoint(tri) and (id(sub), k) not in island and assign.get((id(sub), k)) != wing:
                    return True
    return False


class _AssignmentMixin:
    def _side_panel(self, roles, centroid) -> tuple | None:
        """The record of `roles` on the section's side (or a centred one: a
        twin exhaust); None (the chassis) if the host has none there. A part
        never goes on the other side's record: both mirrors on one panel came
        off together, as one body centred between them (testdrive9: the S2000's
        mirror hung in the air, host 278 has no +x mirror in its full entry)."""
        cands = [p for p in self.panels_with(roles) if self._host_box(p.pair) is not None]
        if not cands:
            return None
        if abs(centroid[0]) > 0.1 * self.forza_box.size[0] / 2:
            reach = 0.1 * self.full_field.box.size[0] / 2

            def fits(p):
                box = self._host_box(p.pair)
                return (box.lo[0] < -reach and box.hi[0] > reach) or (box.centre[0] > 0) == (centroid[0] > 0)

            cands = [p for p in cands if fits(p)]
            if not cands:
                return None
        q = self._forza_norm(centroid)
        return min(cands, key=lambda p: math.dist(q, self.full_field.normalise(self._host_box(p.pair).centre))).pair

    def _glass_panel(self, which: str) -> tuple | None:
        """The host's centred glass panel (role 8) in the front (z > 0) or rear
        half: windscreen or rear window. None if the host has none there (the
        vanilla 370Z's rear window is part of its hatch)."""
        cands = [
            p
            for p in self.panels_with((8,))
            if p.pair in self.full_field.by_pair
            and abs(self._host_box(p.pair).centre[0]) < 0.3
            and (self._host_box(p.pair).centre[2] > 0) == (which == "front")
        ]
        if not cands:
            return None
        return (max if which == "front" else min)(cands, key=lambda p: self._host_box(p.pair).centre[2]).pair

    def _first(self, roles) -> tuple | None:
        for role in roles:
            for p in self.panels_with((role,)):
                if p.pair in self.full_field.by_pair or role == 1:
                    return p.pair
        return None

    def _assign_cache_key(self, sections, lod: int):
        if self._host_cache is None:
            return None
        geo_sig = tuple(
            (
                id(sub),
                id(idx),
                len(idx) if idx is not None else len(sub.triangles()),
                len(s.vertices_for(sub)),
            )
            for s in sections
            for sub in getattr(s, "subsections", ())
            if sub.lod == lod
            for idx in (getattr(sub, "indices", None),)
        )
        return ("dmg_assign", _field_token(self.full_field), tuple(id(s) for s in sections), lod, geo_sig)

    def _assign_cache_get(self, sections, lod: int):
        hc = self._host_cache
        if hc is None:
            return None
        hit = hc.get(self._assign_cache_key(sections, lod))
        if hit is None:
            return None
        out, members, swinging, shut_line, tears, islands, sec_rep, finest_span = hit
        key = (id(sections), lod)
        self._assign[key] = out
        self._members[key] = members
        if swinging is not None:
            self.swinging = set(swinging)
        if finest_span is not None:
            self.__dict__.setdefault("_finest_spans", {})[
                (_field_token(self.full_field), tuple(id(s) for s in sections))
            ] = dict(finest_span)
        if shut_line is not None and "shut_line_parts" not in self.report:
            self.report["shut_line_parts"] = shut_line
        if tears is not None:
            self.report.setdefault("door_tears_m", {})[str(lod)] = list(tears)
        if islands is not None:
            self.report.setdefault("islands_merged", {})[str(lod)] = islands
        self.report.setdefault("sections", {})[str(lod)] = sec_rep
        return out

    def _assign_arch_strips(self, sections, lod, out, members, sec_rep):
        from dsfforza.formats.carbin import pool_arrays

        if not self._host_free_mesh:
            return
        backing = getattr(getattr(self.car, "scene", None), "exterior_backing", ())
        if not backing:
            return
        # Leave the finest level's shut lines, collision boxes and swing
        # decisions intact. Forza x is reversed in DSF (core.ROLES 33/34).
        if not any(0 < sub.lod < lod for s in sections for sub in s.subsections):
            return
        wings = {p: -1 if self.panels[p].role == 33 else 1 for p in self.swinging if self.panels[p].role in (33, 34)}
        contacts = _arch_contacts(backing, lod, out, self.chassis, wings)
        if not contacts:
            return
        for section in sections:
            for sub in section.subsections:
                if id(sub) not in contacts:
                    continue
                xyz = pool_arrays(section.vertices_for(sub))[0][sub.tri_array()]
                owners = [out[id(sub), i] for i in range(len(xyz))]
                for wing, indices in _wing_strips(xyz, owners, contacts[id(sub)], self.chassis, wings):
                    island = {(id(sub), i) for i in indices}
                    moved = [i for i in indices if owners[i] == self.chassis]
                    if not _arch_clear(self.place, sections, lod, backing, out, wing, island, xyz[moved]):
                        continue
                    # The full entry can start at this coarse LOD. Preserve its
                    # original collision and hinge inputs across both sides.
                    if id(sub) not in out.box_votes:
                        out.box_votes[id(sub)] = out.sub_pairs_ks(id(sub), len(xyz))
                    for i in moved:
                        out[id(sub), i] = wing
                    counts = sec_rep[section.name]
                    counts[self.label(wing)] += len(moved)
                    counts[self.label(self.chassis)] -= len(moved)
                    if not counts[self.label(self.chassis)]:
                        del counts[self.label(self.chassis)]
                        members[self.chassis].discard(id(section))
                        if not members[self.chassis]:
                            del members[self.chassis]

    def _assign_cache_put(self, sections, lod: int, out, members, sec_rep) -> None:
        # Always finalize after part_trim, including builds without a host cache.
        self._assign_arch_strips(sections, lod, out, members, sec_rep)
        hc = self._host_cache
        if hc is None:
            return
        fspan = self.__dict__.get("_finest_spans", {}).get(
            (_field_token(self.full_field), tuple(id(s) for s in sections))
        )
        hc[self._assign_cache_key(sections, lod)] = (
            out,
            members,
            set(self.swinging),
            self.report.get("shut_line_parts"),
            self.report.get("door_tears_m", {}).get(str(lod)),
            self.report.get("islands_merged", {}).get(str(lod)),
            sec_rep,
            dict(fspan) if fspan is not None else None,
        )

    def _mixed_lamps(self):
        """Identify both-end sections from the source techniques across all LODs (#842)."""
        from dsfforza.convert import lights
        from dsfforza.convert.forza_materials import glass_name

        mixed = set()
        for section in self.car.body:
            name = glass_name(section.name)
            if name not in ("glasslhl", "glassrhl", "taillightl", "taillightr"):
                continue
            functions = {lights.TECHNIQUE_FUNCTION.get(u.material, (None,))[0] for u in section.subsections}
            if name.startswith("glass") and lights.TAIL in functions:
                mixed.add(name)
            if name.startswith("taillight") and lights.HEAD in functions:
                mixed.update((name, "glass" + name[-1] + "tl"))
        return mixed

    def _rear_lens_votes(self, tris, shape, rear):
        """Run the tail majority rule on just the rear of a mixed section (#842)."""
        _, roles = section_rule("glassLTL")
        f = self.full_field
        allowed = {p.pair for p in self.panels_with(roles)} & set(f.by_pair) or {self.chassis}
        points = [tris[i][2] for i in rear]
        normals = [shape[i][0] for i in rear]
        labels = [
            pair or self.chassis
            for pair in self._nearest_pairs(points, allowed, f, normals, [shape[i][3] for i in rear])
        ]
        picks = [(tris[i][0], tris[i][1], p, tris[i][2], shape[i][0]) for i, p in zip(rear, labels, strict=True)]
        return picks, Counter(labels)

    def _ensure_mixed_mounts(self, mixed: set[str], lod: int, sections, out: dict) -> tuple[list, dict]:
        """Finest-LOD headlamp assembly boxes and exterior mounting surfaces (#847)."""
        cached = self.__dict__.get("_mixed_mounts")
        if cached is not None:
            return cached
        body = self.car.body
        finest = min(sub.lod for s in body for sub in s.subsections if sub.lod > 0)
        dy, dz = self.place.dy, self.place.dz
        head_boxes = _head_assembly_boxes(body, finest, mixed, dy, dz)
        if not head_boxes:
            result: tuple[list, dict] = ([], {})
        else:
            finest_assign = out if (sections is body and lod == finest) else self.assignment(body, finest)
            surface_db = _mount_surface_db(body, finest, finest_assign, self.panels, mixed, dy, dz)
            result = (head_boxes, surface_db)
        self._mixed_mounts = result
        return result

    def _assign_side_tris(self, name: str, roles, tris: list, out: dict, per_section: dict) -> None:
        """Assign sided lamp triangles (both sides split across x=0, else one side)."""
        if not tris:
            return
        off = 0.1 * self.forza_box.size[0] / 2
        votes = Counter()
        if min(t[2][0] for t in tris) < -off and max(t[2][0] for t in tris) > off:
            halves = {s: [t for t in tris if (t[2][0] > 0) == s] for s in (True, False)}
            for half in halves.values():
                if not half:
                    continue
                c = tuple(sum(t[2][a] for t in half) / len(half) for a in range(3))
                p = self._side_panel(roles, c) or self.chassis
                for sid, k, _ in half:
                    out[(sid, k)] = p
                votes[p] += len(half)
        else:
            centroid = tuple(sum(t[2][a] for t in tris) / len(tris) for a in range(3))
            pair = self._side_panel(roles, centroid) or self.chassis
            for sid, k, _ in tris:
                out[(sid, k)] = pair
            votes[pair] += len(tris)
        per_section.setdefault(name, Counter()).update(votes)

    def _assign_mixed_front(
        self, mixed_front: list, mixed: set[str], lod: int, sections, out: dict, per_section: dict
    ) -> None:
        """Assign forward faces of mixed lamp sections: headlamp assemblies keep the
        headlight split (50/51), while separate cab, side, mirror, wing and bumper
        markers follow the exterior panel they physically mount on (#847)."""
        from dsfforza.convert import lights

        _, roles = section_rule("glassLHL")
        head_boxes, surface_db = self._ensure_mixed_mounts(mixed, lod, sections, out)
        for name, tris, fwd_pts in mixed_front:
            if not head_boxes or not surface_db:
                self._assign_side_tris(name, roles, tris, out, per_section)
                continue
            stay = []
            mounted = Counter()
            for idxs in _tri_components(fwd_pts, lights.CLEAR_PIECE_SNAP):
                pts = fwd_pts[idxs].reshape(-1, 3)
                lo, hi = pts.min(axis=0), pts.max(axis=0)
                if any(_boxes_overlap(lo, hi, hlo, hhi) for hlo, hhi in head_boxes):
                    stay.extend(tris[i] for i in idxs)
                    continue
                u_pts = np.unique(np.round(pts, 4), axis=0)
                mount = _nearest_mount_panel(u_pts, surface_db)
                if mount is not None and self.panels[mount].role not in _KEEP_HEAD_MOUNT_ROLES:
                    for i in idxs:
                        sid, k, _ = tris[i]
                        out[(sid, k)] = mount
                    mounted[mount] += len(idxs)
                else:
                    stay.extend(tris[i] for i in idxs)
            if mounted:
                per_section.setdefault(name, Counter()).update(mounted)
            self._assign_side_tris(name, roles, stay, out, per_section)

    @staticmethod
    def _get_placed_pool(section, sub, pool_cache: dict, dy: float, dz: float):
        from dsfforza.formats.carbin import pool_arrays

        pool = section.vertices_for(sub)
        pid = id(pool)
        cached = pool_cache.get(pid)
        if cached is None:
            p_pos = pool_arrays(pool)[0]
            placed_arr = np.column_stack((-p_pos[:, 0], p_pos[:, 1] + dy, -p_pos[:, 2] + dz))
            cached = [pool, placed_arr, None]
            pool_cache[pid] = cached
        return pid, cached

    def _assign_interior_fast(
        self, section, lod: int, roles, dy: float, dz: float, pool_cache: dict, out, per_section, cabin
    ) -> None:
        sub_spans: list[tuple[int, int]] = []
        cents_chunks: list[np.ndarray] = []
        nrms_chunks: list[np.ndarray] = []
        good_chunks: list[np.ndarray] = []
        for sub in section.subsections:
            if sub.lod != lod:
                continue
            t_arr = sub.tri_array()
            n_t = len(t_arr)
            if not n_t:
                continue
            _, cached = self._get_placed_pool(section, sub, pool_cache, dy, dz)
            placed_arr = cached[1]
            p0, p1, p2 = placed_arr[t_arr[:, 0]], placed_arr[t_arr[:, 1]], placed_arr[t_arr[:, 2]]
            cents_chunks.append((p0 + p1 + p2) / 3.0)
            cr = np.cross(p1 - p0, p2 - p0)
            clen = np.sqrt((cr * cr).sum(axis=1))
            good = clen > 1e-12
            safe = np.where(good, clen, 1.0)[:, None]
            nrms_chunks.append(np.where(good[:, None], cr / safe, 0.0))
            good_chunks.append(good)
            sub_spans.append((id(sub), n_t))
        if not sub_spans:
            return
        pair = self._first(roles) or self.chassis
        total_t = 0
        for sid, cnt in sub_spans:
            out.set_sub_uniform(sid, pair, cnt)
            total_t += cnt
        per_section[section.name] = Counter({pair: total_t})
        cents_arr = cents_chunks[0] if len(cents_chunks) == 1 else np.concatenate(cents_chunks, axis=0)
        nrms_arr = nrms_chunks[0] if len(nrms_chunks) == 1 else np.concatenate(nrms_chunks, axis=0)
        good_arr = good_chunks[0] if len(good_chunks) == 1 else np.concatenate(good_chunks)
        cabin.append(("arr", section.name, sub_spans, cents_arr, nrms_arr, good_arr, pair))

    def _assign_side_fast(
        self, section, lod: int, roles, dy: float, dz: float, pool_cache: dict, out, per_section
    ) -> None:
        sub_spans: list[tuple[int, int]] = []
        cents_chunks: list[np.ndarray] = []
        for sub in section.subsections:
            if sub.lod != lod:
                continue
            t_arr = sub.tri_array()
            n_t = len(t_arr)
            if not n_t:
                continue
            _, cached = self._get_placed_pool(section, sub, pool_cache, dy, dz)
            placed_arr = cached[1]
            p0, p1, p2 = placed_arr[t_arr[:, 0]], placed_arr[t_arr[:, 1]], placed_arr[t_arr[:, 2]]
            cents_chunks.append((p0 + p1 + p2) / 3.0)
            sub_spans.append((id(sub), n_t))
        if not sub_spans:
            return
        cents_arr = cents_chunks[0] if len(cents_chunks) == 1 else np.concatenate(cents_chunks, axis=0)
        n_t = len(cents_arr)
        off = 0.1 * self.forza_box.size[0] / 2
        if float(cents_arr[:, 0].min()) < -off and float(cents_arr[:, 0].max()) > off:
            pos_m = cents_arr[:, 0] > 0
            p_pos = self._side_panel(roles, tuple(cents_arr[pos_m].mean(axis=0).tolist())) or self.chassis
            p_neg = self._side_panel(roles, tuple(cents_arr[~pos_m].mean(axis=0).tolist())) or self.chassis
            cursor = 0
            for sid, cnt in sub_spans:
                sm = pos_m[cursor : cursor + cnt]
                cursor += cnt
                if p_pos == p_neg or sm.all():
                    out.set_sub_uniform(sid, p_pos, cnt)
                elif not sm.any():
                    out.set_sub_uniform(sid, p_neg, cnt)
                else:
                    out.set_sub_array(sid, np.where(sm, 0, 1).astype(np.int16), [p_pos, p_neg])
            votes = Counter()
            votes[p_pos] += int(pos_m.sum())
            votes[p_neg] += int((~pos_m).sum())
            per_section[section.name] = votes
            return
        centroid = tuple(cents_arr.mean(axis=0).tolist())
        pair = self._side_panel(roles, centroid) or self.chassis
        for sid, cnt in sub_spans:
            out.set_sub_uniform(sid, pair, cnt)
        per_section[section.name] = Counter({pair: n_t})

    @staticmethod
    def _pool_q2000(cached: list):
        if cached[2] is None:
            placed_arr = cached[1]
            q_arr = np.rint(placed_arr * 2000.0).astype(np.int64)
            q_ok = len(q_arr) == 0 or (int(q_arr.min()) >= -0x100000 and int(q_arr.max()) < 0x100000)
            q_code = (
                ((q_arr[:, 0] + 0x100000) << 42) | ((q_arr[:, 1] + 0x100000) << 21) | (q_arr[:, 2] + 0x100000)
                if q_ok
                else None
            )
            cached[2] = (q_arr, q_code)
        return cached[2]

    def _repartition_nearest_labels(
        self,
        pass1,
        sub_spans: list[tuple[int, int]],
        cents_arr: np.ndarray,
        nrms_arr: np.ndarray,
        good_arr: np.ndarray,
        paint_arr: np.ndarray,
        allowed: set,
        f: HostField,
    ) -> list:
        """Reuse Pass-1 raw votes for triangles outside the removed pairs' 7-cell reach."""
        if pass1 is None or "_forza_norm" in self.__dict__ or not hasattr(self, "forza_box"):
            return self._nearest_pairs_arrays(cents_arr, allowed, f, nrms_arr, good_arr, paint_arr)
        allowed_1, p1_spans, p1_raw = pass1
        if not (allowed <= allowed_1):
            return self._nearest_pairs_arrays(cents_arr, allowed, f, nrms_arr, good_arr, paint_arr)
        want_sids = {sid for sid, _ in sub_spans}
        kept_raw: list = []
        matched_spans: list[tuple[int, int]] = []
        off = 0
        for sid, cnt in p1_spans:
            if sid in want_sids:
                kept_raw.extend(p1_raw[off : off + cnt])
                matched_spans.append((sid, cnt))
            off += cnt
        if matched_spans != sub_spans or len(kept_raw) != len(cents_arr):
            return self._nearest_pairs_arrays(cents_arr, allowed, f, nrms_arr, good_arr, paint_arr)
        removed = allowed_1 - allowed
        if not removed:
            return kept_raw
        affected = np.fromiter((pr in removed for pr in kept_raw), dtype=bool, count=len(kept_raw))
        _, cell, lo_all, hi_all, pairs_all, _ = self._tri_meta(f)
        by_rem: dict[tuple, list[int]] = defaultdict(list)
        for ti, pr in enumerate(pairs_all):
            if pr in removed:
                by_rem[pr].append(ti)
        if by_rem:
            fc = np.asarray(self.forza_box.centre, dtype=np.float64)
            fhs = np.asarray(self.forza_box.size, dtype=np.float64) / 2.0
            qk = np.floor(((cents_arr - fc) / fhs) / cell).astype(np.int64)
            # 7-cell _vote radius + 1 cell margin for floor(q/cell) vs floor(q*(1/cell)) boundaries.
            pad = 8
            for idxs in by_rem.values():
                idx_a = np.asarray(idxs, dtype=np.intp)
                lo_r = lo_all[idx_a].min(axis=0)
                hi_r = hi_all[idx_a].max(axis=0)
                affected |= (
                    (qk[:, 0] >= int(lo_r[0]) - pad)
                    & (qk[:, 0] <= int(hi_r[0]) + pad)
                    & (qk[:, 1] >= int(lo_r[1]) - pad)
                    & (qk[:, 1] <= int(hi_r[1]) + pad)
                    & (qk[:, 2] >= int(lo_r[2]) - pad)
                    & (qk[:, 2] <= int(hi_r[2]) + pad)
                )
        if affected.all():
            return self._nearest_pairs_arrays(cents_arr, allowed, f, nrms_arr, good_arr, paint_arr)
        if affected.any():
            aff_idx = np.flatnonzero(affected)
            updated = self._nearest_pairs_arrays(
                cents_arr[aff_idx], allowed, f, nrms_arr[aff_idx], good_arr[aff_idx], paint_arr[aff_idx]
            )
            for idx_i, pr in zip(aff_idx.tolist(), updated, strict=True):
                kept_raw[idx_i] = pr
        return kept_raw

    def _resolve_nearest_labels(
        self,
        section,
        lod: int,
        pool_cache: dict,
        sub_spans: list[tuple[int, int]],
        cents_arr: np.ndarray,
        nrms_arr: np.ndarray,
        good_arr: np.ndarray,
        paint_arr: np.ndarray,
        allowed: set,
        f: HostField,
        exclude,
        skip_subs,
    ) -> list:
        p1_key = ("_pass1_nearest", id(section), lod)
        if exclude:
            return self._repartition_nearest_labels(
                pool_cache.get(p1_key), sub_spans, cents_arr, nrms_arr, good_arr, paint_arr, allowed, f
            )
        raw_labels = self._nearest_pairs_arrays(cents_arr, allowed, f, nrms_arr, good_arr, paint_arr)
        if not skip_subs:
            pool_cache[p1_key] = (allowed, sub_spans, raw_labels)
        return raw_labels

    def _assign_nearest_fast(
        self,
        section,
        lod: int,
        roles,
        f: HostField,
        dy: float,
        dz: float,
        pool_cache: dict,
        pending,
        keys_of,
        *,
        exclude=None,
        skip_subs=None,
    ) -> bool:
        from dsfforza.convert import forza_materials as fm

        sub_spans: list[tuple[int, int]] = []
        cents_chunks: list[np.ndarray] = []
        nrms_chunks: list[np.ndarray] = []
        good_chunks: list[np.ndarray] = []
        area_chunks: list[np.ndarray] = []
        paint_chunks: list[np.ndarray] = []
        sec_pool_offs: dict[int, int] = {}
        sec_n_verts = 0
        sec_q2000_chunks: list[np.ndarray] = []
        sec_vid_chunks: list[np.ndarray] = []
        sec_qcode_chunks: list[np.ndarray] = []
        for sub in section.subsections:
            if sub.lod != lod or (skip_subs and id(sub) in skip_subs):
                continue
            t_arr = sub.tri_array()
            n_t = len(t_arr)
            if not n_t:
                continue
            pid, cached = self._get_placed_pool(section, sub, pool_cache, dy, dz)
            q_arr_p, q_code_p = self._pool_q2000(cached)
            if q_code_p is None:
                return False
            placed_arr = cached[1]
            p0, p1, p2 = placed_arr[t_arr[:, 0]], placed_arr[t_arr[:, 1]], placed_arr[t_arr[:, 2]]
            cents_chunks.append((p0 + p1 + p2) / 3.0)
            cr = np.cross(p1 - p0, p2 - p0)
            clen = np.sqrt((cr * cr).sum(axis=1))
            good = clen > 1e-12
            nrms_chunks.append(np.where(good[:, None], cr / np.where(good, clen, 1.0)[:, None], 0.0))
            good_chunks.append(good)
            area_chunks.append(clen * 0.5)
            paint_chunks.append(np.full(n_t, fm.classify(sub.material)[0] == fm.PAINT, dtype=bool))
            p_off = sec_pool_offs.get(pid)
            if p_off is None:
                p_off = sec_n_verts
                sec_pool_offs[pid] = p_off
                sec_n_verts += len(q_arr_p)
                sec_q2000_chunks.append(q_arr_p)
            sec_vid_chunks.append(t_arr.astype(np.int32) + p_off)
            sec_qcode_chunks.append(q_code_p[t_arr])
            sub_spans.append((id(sub), n_t))
        if not sub_spans:
            return True
        cents_arr = cents_chunks[0] if len(cents_chunks) == 1 else np.concatenate(cents_chunks, axis=0)
        nrms_arr = nrms_chunks[0] if len(nrms_chunks) == 1 else np.concatenate(nrms_chunks, axis=0)
        good_arr = good_chunks[0] if len(good_chunks) == 1 else np.concatenate(good_chunks)
        areas_list = (area_chunks[0] if len(area_chunks) == 1 else np.concatenate(area_chunks)).tolist()
        paint_arr = paint_chunks[0] if len(paint_chunks) == 1 else np.concatenate(paint_chunks)
        allowed = ({p.pair for p in self.panels_with(roles)} & set(f.by_pair) - (exclude or set())) or {self.chassis}
        raw_labels = self._resolve_nearest_labels(
            section,
            lod,
            pool_cache,
            sub_spans,
            cents_arr,
            nrms_arr,
            good_arr,
            paint_arr,
            allowed,
            f,
            exclude,
            skip_subs,
        )
        labels = [pr or self.chassis for pr in raw_labels]
        tri_vids = sec_vid_chunks[0] if len(sec_vid_chunks) == 1 else np.concatenate(sec_vid_chunks, axis=0)
        tri_qcodes = sec_qcode_chunks[0] if len(sec_qcode_chunks) == 1 else np.concatenate(sec_qcode_chunks, axis=0)
        q2000_verts = sec_q2000_chunks[0] if len(sec_q2000_chunks) == 1 else np.concatenate(sec_q2000_chunks, axis=0)
        labels, merged = smooth_labels_arrays(labels, areas_list, tri_qcodes)
        self.report.setdefault("islands_merged", {})[str(lod)] = (
            self.report.get("islands_merged", {}).get(str(lod), 0) + merged
        )
        pending.append(
            (
                section.name,
                ("arr", sub_spans, cents_arr),
                areas_list,
                part_components_arrays(tri_vids, sec_n_verts),
                labels,
            )
        )
        keys_of[section.name] = ("arr", tri_vids, q2000_verts)
        return True

    def _assign_split_door_sub(
        self, sub, pair: tuple, cents: np.ndarray, split, out, counts: Counter, by_pair: dict
    ) -> bool:
        """Assign a bilateral coarse-LOD front or rear DoorSection per side across x = 0."""
        own_mask, opp_mask, partner_pair = split
        if not own_mask.any() and partner_pair is None:
            return False
        pair_table = [self.chassis]
        pair_ids = np.zeros(len(cents), dtype=np.int16)

        def _claim(mask: np.ndarray, target: tuple) -> None:
            if not mask.any():
                return
            if target in pair_table:
                pid = pair_table.index(target)
            else:
                pid = len(pair_table)
                pair_table.append(target)
            pair_ids[mask] = pid
            by_pair[target].append(cents[mask])

        _claim(own_mask, pair)
        if partner_pair is not None:
            _claim(opp_mask, partner_pair)
        out.set_sub_array(id(sub), pair_ids, pair_table)
        for pid, pr in enumerate(pair_table):
            cnt = int((pair_ids == pid).sum())
            if cnt:
                counts[pr] += cnt
        return True

    def _swinging_front_partner(self, bone: str, active_doors: dict) -> tuple | None:
        from dsfforza.convert import fh4_doors

        role = fh4_doors._FRONT_BONE_PARTNER_ROLE.get(bone)
        if role is None or fh4_doors._DOOR_PARTNER[bone] in active_doors:
            return None
        panels = self.panels_with((role,))
        if len(panels) != 1:
            return None
        panel = panels[0]
        if panel.pair in self.swinging and panel.pair[0] and panel.part and panel.record.hinge >= 0:
            return panel.pair
        return None

    def _assign_fh4_body_doors(
        self, sections, lod: int, dy: float, dz: float, pool_cache: dict, active_doors: dict, out, per_section: dict
    ) -> tuple[set[int], dict, dict[str, Counter]]:
        """Assign proved rigid FH4 door body subsections directly to their swinging door."""
        from dsfforza.convert import fh4_doors, fh4_glass

        skip_subs: set[int] = set()
        by_pair: dict[tuple, list[np.ndarray]] = defaultdict(list)
        door_counts: dict[str, Counter] = {}
        side_split_bones = {b for b in active_doors if fh4_doors.is_side_split_door(sections, b, active_doors)}
        front_partners = {b: self._swinging_front_partner(b, active_doors) for b in side_split_bones}
        for section in sections:
            if section_rule(section.name)[0] != "nearest":
                continue
            counts = Counter()
            for sub in section.subsections:
                if sub.lod != lod or not isinstance(sub, fh4_glass.DoorSection):
                    continue
                bone = sub.origin.bone
                pair = active_doors.get(bone)
                if pair is None:
                    continue
                t_arr = sub.tri_array()
                n_t = len(t_arr)
                if not n_t:
                    continue
                _, cached = self._get_placed_pool(section, sub, pool_cache, dy, dz)
                placed_arr = cached[1]
                cents = (placed_arr[t_arr[:, 0]] + placed_arr[t_arr[:, 1]] + placed_arr[t_arr[:, 2]]) / 3.0
                split = (
                    fh4_doors.split_door_side_tris(
                        bone,
                        placed_arr[t_arr, 0],
                        active_doors,
                        dsf_space=True,
                        fallback_partner=front_partners[bone],
                    )
                    if bone in side_split_bones
                    else None
                )
                if split is None:
                    skip_subs.add(id(sub))
                    out.set_sub_uniform(id(sub), pair, n_t)
                    counts[pair] += n_t
                    by_pair[pair].append(cents)
                elif self._assign_split_door_sub(sub, pair, cents, split, out, counts, by_pair):
                    skip_subs.add(id(sub))
            if counts:
                door_counts[section.name] = counts
                per_section[section.name] = counts.copy()
        door_spans = {pair: fh4_doors.span_from_centroids(chunks) for pair, chunks in by_pair.items()}
        return skip_subs, door_spans, door_counts

    def _assign_nearest_slow(
        self,
        section,
        lod: int,
        roles,
        f: HostField,
        dy: float,
        dz: float,
        pool_cache: dict,
        pending,
        keys_of,
        exclude,
        skip_subs,
    ) -> None:
        from dsfforza.convert import forza_materials as fm

        tris, shape = [], []
        for sub in section.subsections:
            if sub.lod != lod or (skip_subs and id(sub) in skip_subs):
                continue
            t_arr = sub.tri_array()
            if not len(t_arr):
                continue
            pid, cached_pool = self._get_placed_pool(section, sub, pool_cache, dy, dz)
            placed_arr = cached_pool[1]
            sid = id(sub)
            i0, i1, i2 = t_arr[:, 0], t_arr[:, 1], t_arr[:, 2]
            p0, p1, p2 = placed_arr[i0], placed_arr[i1], placed_arr[i2]
            cents = (p0 + p1 + p2) / 3.0
            cents_list = list(zip(cents[:, 0].tolist(), cents[:, 1].tolist(), cents[:, 2].tolist(), strict=True))
            cr = np.cross(p1 - p0, p2 - p0)
            clen = np.sqrt((cr * cr).sum(axis=1))
            good = clen > 1e-12
            safe = np.where(good, clen, 1.0)[:, None]
            nrms = np.where(good[:, None], cr / safe, 0.0)
            nrms_list = [
                nrm if ok else None
                for nrm, ok in zip(
                    zip(nrms[:, 0].tolist(), nrms[:, 1].tolist(), nrms[:, 2].tolist(), strict=True),
                    good.tolist(),
                    strict=True,
                )
            ]
            is_paint = fm.classify(sub.material)[0] == fm.PAINT
            areas = (clen * 0.5).tolist()
            q_arr_p = np.rint(placed_arr * 2000.0).astype(np.int64)
            q2000 = list(zip(q_arr_p[:, 0].tolist(), q_arr_p[:, 1].tolist(), q_arr_p[:, 2].tolist(), strict=True))
            i0_l, i1_l, i2_l = i0.tolist(), i1.tolist(), i2.tolist()
            for k in range(len(t_arr)):
                a0, a1, a2 = i0_l[k], i1_l[k], i2_l[k]
                tris.append((sid, k, cents_list[k]))
                shape.append(
                    (
                        nrms_list[k],
                        areas[k],
                        [q2000[a0], q2000[a1], q2000[a2]],
                        is_paint,
                        [(pid, a0), (pid, a1), (pid, a2)],
                    )
                )
        if not tris:
            return
        allowed = ({p.pair for p in self.panels_with(roles)} & set(f.by_pair) - exclude) or {self.chassis}
        labels = [
            pair or self.chassis
            for pair in self._nearest_pairs(
                [t[2] for t in tris], allowed, f, [s[0] for s in shape], [s[3] for s in shape]
            )
        ]
        labels, merged = smooth_labels(labels, [s[1] for s in shape], [s[2] for s in shape])
        self.report.setdefault("islands_merged", {})[str(lod)] = (
            self.report.get("islands_merged", {}).get(str(lod), 0) + merged
        )
        comps = part_components([s[4] for s in shape])
        pending.append((section.name, tris, [s[1] for s in shape], comps, labels))
        keys_of[section.name] = [(s[4], s[2]) for s in shape]

    def _repartition_fh4_body(
        self,
        sections,
        lod: int,
        f: HostField,
        dy: float,
        dz: float,
        pool_cache: dict,
        active_doors: dict,
        out,
        per_section,
    ):
        """Re-run nearest-surface body voting at finest LOD excluding proved swinging doors."""
        active_pairs = set(active_doors.values())
        self.report.setdefault("islands_merged", {})[str(lod)] = 0
        skip_subs, door_spans, door_counts = self._assign_fh4_body_doors(
            sections, lod, dy, dz, pool_cache, active_doors, out, per_section
        )
        pending, keys_of = [], {}
        use_fast = "_nearest_pairs" not in self.__dict__ and hasattr(self, "_grids")
        for section in sections:
            kind, roles = section_rule(section.name)
            if kind != "nearest":
                continue
            if use_fast and self._assign_nearest_fast(
                section,
                lod,
                roles,
                f,
                dy,
                dz,
                pool_cache,
                pending,
                keys_of,
                exclude=active_pairs,
                skip_subs=skip_subs,
            ):
                continue
            self._assign_nearest_slow(
                section, lod, roles, f, dy, dz, pool_cache, pending, keys_of, active_pairs, skip_subs
            )
        return pending, keys_of, door_spans, door_counts

    @staticmethod
    def _apply_cabin_door_cards(cabin: list, doors: list, span: dict, out, per_section: dict) -> None:
        for entry in cabin:
            if entry[0] == "arr":
                _, name, sub_spans, cents_arr, nrms_arr, good_arr, base_pair = entry
                if not doors:
                    continue
                n_t = len(cents_arr)
                door_idx = np.full(n_t, -1, dtype=np.int16)
                for di in range(len(doors) - 1, -1, -1):
                    sp = span[doors[di]]
                    m = (
                        good_arr
                        & (cents_arr[:, 2] >= sp[0])
                        & (cents_arr[:, 2] <= sp[1])
                        & (cents_arr[:, 0] * sp[2] > 0)
                        & (np.abs(cents_arr[:, 0]) >= sp[3] - CARD_DEPTH)
                        & (cents_arr[:, 1] >= sp[4] - PART_MARGIN)
                        & (cents_arr[:, 1] <= sp[5] + PART_MARGIN)
                        & (nrms_arr[:, 0] * sp[2] < -0.3)
                    )
                    if m.any():
                        door_idx[m] = di
                if not (door_idx >= 0).any():
                    continue
                ptable = [base_pair, *doors]
                pid_all = (door_idx + 1).astype(np.int16)
                cursor = 0
                counts = Counter()
                for sid, cnt in sub_spans:
                    sub_ids = pid_all[cursor : cursor + cnt]
                    cursor += cnt
                    first_id = int(sub_ids[0])
                    if (sub_ids == first_id).all():
                        out.set_sub_uniform(sid, ptable[first_id], cnt)
                        counts[ptable[first_id]] += cnt
                    else:
                        out.set_sub_array(sid, sub_ids.copy(), list(ptable))
                        for pid, c in enumerate(np.bincount(sub_ids, minlength=len(ptable)).tolist()):
                            if c:
                                counts[ptable[pid]] += c
                per_section[name] = counts
            else:
                name, tris, normals = entry
                for (sid, k, c), normal in zip(tris, normals):
                    hit = [d for d in doors if in_door_card(c, normal, span[d])]
                    if hit:
                        out[(sid, k)] = hit[0]
                per_section[name] = Counter(out[(sid, k)] for sid, k, _ in tris)
