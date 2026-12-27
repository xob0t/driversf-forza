"""Plan mirror mounts, renumber panels and remount mirrors on the drawn body."""

from __future__ import annotations

from collections import defaultdict

import numpy as np

from dsfforza.convert.damage import independent as panel_binding
from dsfforza.convert.damage.assign_map import _AssignMap
from dsfforza.convert.damage.core import MIRRORS, MOUNT_REACH, MOUNT_TOUCH, POSITION_UNITS, role_name
from dsfforza.convert.damage.host import host_panels
from dsfforza.convert.damage.plan_fields import _remap_host_free_field
from dsfforza.convert.damage.tree import _move_in_turn, _parents, move_subtrees_renumber
from dsfforza.formats import upvh as upvh_mod
from dsfforza.formats.vehicle_mesh import child, payload


class _MirrorsMixin:
    # A side mirror's record hangs under the record of what the mirror is mounted on,
    # and moves with it: vanilla mirrors sit on the door skin and hang under the door
    # record (253 of 277), the rest under the front structure, the chassis or the
    # bonnet (276, 197, 232...). Forza mirrors are often mounted on the A-pillar or the
    # sail ahead of the window, which the converted car draws through the chassis
    # (or on a door held shut, DamagePlan.bound). Under the host's door record they
    # swung out with the door whenever a crash knocked it ajar, and floated beside the
    # body (Devon GTX, Lancer Evo X). Such a mirror goes under the record
    # that moves its mount as drawn.

    def _restore_lid_boxes(self, assign: _AssignMap, lod: int) -> None:
        """Keep the pre-accessory panel shapes even when the full entry starts at a coarser LOD."""
        affected = {pair for votes in assign.box_votes.values() for pair in votes}
        for sid in assign.box_votes:
            affected.update(assign.sub_pairs(sid))
        original = self._finest_panel_points(lod=lod, pairs=affected)
        for pair in affected:
            if pair in original:
                self.boxes[pair] = original[pair].tolist()
            else:
                self.boxes.pop(pair, None)

    def _finest_panel_points(self, *, lod=None, pairs=None) -> dict[tuple, np.ndarray]:
        """Placed, quantised panel points without DSF buffers. Mirror planning
        uses the finest body LOD. Box restoration uses the full entry's LOD."""
        from dsfforza.convert import forza_materials as fm
        from dsfforza.formats.carbin import pool_arrays

        lods = [sub.lod for s in self.car.body for sub in s.subsections if sub.lod > 0]
        if not lods:
            return {}
        finest = min(lods) if lod is None else lod
        assign = self.assignment(self.car.body, finest)
        dy, dz = self.place.dy, self.place.dz
        chunks: dict[tuple, list[np.ndarray]] = defaultdict(list)
        pool_pos: dict[int, np.ndarray] = {}
        for section in self.car.body:
            for sub in section.subsections:
                if sub.lod != finest or fm.classify(sub.material)[0] == fm.SKIP:
                    continue
                t_arr = sub.tri_array()
                if not len(t_arr):
                    continue
                pool = section.vertices_for(sub)
                pid = id(pool)
                placed = pool_pos.get(pid)
                if placed is None:
                    p = pool_arrays(pool)[0]
                    raw = np.column_stack((-p[:, 0], p[:, 1] + dy, -p[:, 2] + dz))
                    placed = np.clip(np.rint(raw * POSITION_UNITS), -32768.0, 32767.0) / POSITION_UNITS
                    pool_pos[pid] = placed
                sid = id(sub)
                if isinstance(assign, _AssignMap):
                    by_p = assign.box_votes.get(sid) or assign.sub_pairs_ks(sid, len(t_arr))
                else:
                    by_p = defaultdict(list)
                    for k in range(len(t_arr)):
                        pr = assign.get((sid, k))
                        if pr is not None:
                            by_p[pr].append(k)
                n_t = len(t_arr)
                for pr, ks in by_p.items():
                    owner = self._box_owner(pr)
                    if owner is not None and (pairs is None or owner in pairs):
                        if isinstance(ks, np.ndarray) and len(ks) == n_t and int(ks[0]) == 0 and int(ks[-1]) == n_t - 1:
                            chunks[owner].append(placed[np.unique(t_arr)])
                        else:
                            chunks[owner].append(placed[np.unique(t_arr[ks])])
        return {pr: (arrs[0] if len(arrs) == 1 else np.concatenate(arrs, axis=0)) for pr, arrs in chunks.items()}

    def _remap_independent(self, moved: np.ndarray, new_upvh: bytes) -> None:
        """Keep independent panel bindings aligned after mirror renumbering."""
        ind = self.independent
        if ind is None:
            return

        def mp(pair: tuple[int, int]) -> tuple[int, int]:
            return (int(moved[0, pair[0]]), int(moved[1, pair[1]]))

        ind.hierarchy = new_upvh
        ind.owners = {mp(pair): mp(owner) for pair, owner in ind.owners.items()}
        ind.reserved_owners = frozenset(mp(owner) for owner in ind.reserved_owners)
        ind.sections = {name: mp(pair) for name, pair in ind.sections.items()}
        ind.groups = {mp(pair): group for pair, group in ind.groups.items()}
        unique_owners = sorted(set(ind.owners.values()))
        self.report["independent_panels"] = {
            "owner": unique_owners[0] if len(unique_owners) == 1 else unique_owners,
            "groups": [
                {
                    "sections": group.sections,
                    "pair": pair,
                    "owner": ind.owners[pair],
                    "owner_role": group.owner_role,
                    "part": self.panels[pair].part,
                    "hinge": self.panels[pair].record.hinge,
                }
                for pair, group in ind.groups.items()
            ],
        }

    def _plan_renumber_moves(self, data: bytes, pending: dict) -> list[tuple[int, int, tuple, tuple, int, int]]:
        """Resolve `(mirror_rec_idx, target_rec_idx, pair, mount, from_role, to_role)` for
        each mirror still blocked after the order-preserving remount pass."""
        h = upvh_mod.parse(data)
        par = _parents(h)
        chassis = next((r for r in h.records if r.type == 1 and r.role == 38), None)
        moves: list[tuple[int, int, tuple, tuple, int, int]] = []
        for pair, mount in pending.items():
            slot = self.bound(mount)[0]
            mirror = next((r for r in h.records if r.type == 1 and (r.slot, r.model) == pair), None)
            if mirror is None or par[mirror.index] is None:
                continue
            parent = h.records[par[mirror.index]]
            parent_slot = parent.slot if parent.slot >= 0 else self.chassis[0]
            if parent_slot == slot:
                continue
            target = next((r for r in h.records if r.type == 1 and (r.slot, r.model) == mount), None)
            if target is None or target.slot != slot:
                target = chassis if slot == self.chassis[0] else None
            if target is None and chassis is not None and parent_slot != self.chassis[0]:
                target = chassis
            if target is None or target.index == parent.index:
                continue
            moves.append((mirror.index, target.index, pair, mount, parent.role, target.role))
        moves.sort(key=lambda item: item[0])
        return moves

    def _commit_renumbered_mirrors(
        self,
        old_upvh: bytes,
        new_upvh: bytes,
        moved: np.ndarray,
        pass1_moves: dict[tuple, tuple[tuple, dict]],
        moves: list[tuple[int, int, tuple, tuple, int, int]],
    ) -> None:
        stream, full, exterior, interior = self._entries
        nonr = child(full, "NONR")
        modl_data = payload(stream, child(nonr, "MODL"))
        new_panels = host_panels(new_upvh, modl_data)
        self.upvh = child(nonr, "UPVH").payload = new_upvh
        self.panels = new_panels
        if self._host_free_mesh:
            self.full_field = self.ext_field = _remap_host_free_field(self.full_field, moved)
            self.int_uv1 = None
        else:
            fields = panel_binding.rebind_fields(stream, (full, exterior, interior), moved)
            self.full_field, self.ext_field, self.int_uv1 = fields
        self.chassis = (0, 0) if (0, 0) in self.panels else min(self.panels)
        self._host_cache = None
        self._assign.clear()
        self._members.clear()
        self.swinging.clear()
        self._motion, self._grids, self._disp_cache, self._uv1_cache = {}, {}, {}, {}
        self.__dict__.pop("_mixed_mounts", None)
        self.__dict__.pop("_int_field", None)
        ind_report = self.report.get("independent_panels")
        self.report.clear()
        self.report["panels"] = {}
        if ind_report is not None:
            self.report["independent_panels"] = ind_report
        self._remap_independent(moved, new_upvh)

        def remap_pair(p: tuple[int, int]) -> tuple[int, int]:
            return (int(moved[0, p[0]]), int(moved[1, p[1]]))

        n_renumbered = sum(
            1
            for r in upvh_mod.parse(old_upvh).records
            if r.type == 1
            and ((r.slot >= 0 and moved[0, r.slot] != r.slot) or (r.model >= 0 and moved[1, r.model] != r.model))
        )
        plan_rep: dict[str, dict] = {}
        for old_pair, (old_mount, entry) in pass1_moves.items():
            plan_rep[self.label(remap_pair(old_pair))] = {**entry, "mount": self.label(remap_pair(old_mount))}
        for _, _, old_pair, old_mount, from_role, to_role in moves:
            new_pair = remap_pair(old_pair)
            new_mount = remap_pair(old_mount)
            plan_rep[self.label(new_pair)] = {
                "mount": self.label(new_mount),
                "from": role_name(from_role),
                "to": role_name(to_role),
                "renumbered": {
                    "from": list(old_pair),
                    "to": list(new_pair),
                    "records": n_renumbered,
                },
            }
        self._mirror_plan_report = plan_rep

    def plan_mirrors(self) -> np.ndarray | None:
        """Remount any mirror blocked by record-slot order before lights and geometry are
        built, renumbering UPVH part records and rebinding donor fields so every vertex
        buffer, caliper and generated light uses the final (slot, model) pairs (#269).

        When every mirror moves without renumbering (or needs no move), returns None and
        leaves the hierarchy untouched for patch_upvh._remount_mirrors."""
        if not any(p.role in MIRRORS for p in self.panels.values()):
            return None
        boxes = self._finest_panel_points()
        pending = {
            pair: mount
            for pair, panel in sorted(self.panels.items())
            if panel.role in MIRRORS and pair in boxes and (mount := self._mirror_mount(pair, boxes=boxes)) is not None
        }
        if not pending:
            return None
        trial = self.upvh
        drawn = set(boxes)
        pass1_moves: dict[tuple, tuple[tuple, dict]] = {}
        while pending:
            moved_any = False
            for pair, mount in list(pending.items()):
                out, entry = self._remount(trial, pair, mount, drawn=drawn)
                if out is not None:
                    trial, moved_any = out, True
                    del pending[pair]
                    if entry:
                        pass1_moves[pair] = (mount, entry)
            if not moved_any:
                break
        if not pending:
            return None
        moves = self._plan_renumber_moves(trial, pending)
        if not moves:
            return None
        res = move_subtrees_renumber(trial, [(m_idx, t_idx) for m_idx, t_idx, *_ in moves])
        if res is None:
            return None
        new_upvh, moved = res
        self._commit_renumbered_mirrors(trial, new_upvh, moved, pass1_moves, moves)
        return moved

    def _mirror_mount(self, pair, *, boxes=None) -> tuple | None:
        """The panel a mirror panel is mounted on: the one with the most mirror points
        within MOUNT_TOUCH of its own (finest full-entry LOD), else the nearest within
        MOUNT_REACH; None if no panel is that close."""
        src = self.boxes if boxes is None else boxes
        pts = np.asarray(src.get(pair, ()), dtype=float).reshape(-1, 3)
        if not len(pts):
            return None
        lo, hi = pts.min(0) - MOUNT_REACH, pts.max(0) + MOUNT_REACH
        best = None
        for other, opts in src.items():
            panel = self.panels.get(other)
            if other == pair or panel is None or panel.role in MIRRORS:
                continue
            q = np.asarray(opts, dtype=float).reshape(-1, 3)
            q = q[((q >= lo) & (q <= hi)).all(1)]
            if not len(q):
                continue
            d = np.full(len(pts), np.inf)
            for k in range(0, len(q), 2048):
                d = np.minimum(d, np.sqrt(((pts[:, None, :] - q[None, k : k + 2048, :]) ** 2).sum(-1)).min(1))
            if d.min() > MOUNT_REACH:
                continue
            score = (int((d <= MOUNT_TOUCH).sum()), -float(d.min()))
            if best is None or score > best[0]:
                best = (score, other)
        return best[1] if best else None

    def _remount_mirrors(self, data: bytes) -> tuple[bytes, dict]:
        """Put each mirror record under the record whose transform slot draws its
        mount (DamagePlan.bound), where its host parent is another (move_subtree).
        When that record can't take it in slot order, under the chassis' instead: a
        mirror on a bonnet the door record held (ARX-01b), or on a door the bonnet
        record held (DBR9), stays on the body rather than leaving with a panel it
        isn't on."""
        report = {}
        pending = {}
        for pair, panel in sorted(self.panels.items()):
            if panel.role in MIRRORS and pair in self.boxes:
                mount = self._mirror_mount(pair)
                if mount is not None:
                    pending[pair] = mount
        # Both mirrors under one record (the DBR9's bonnet): the one with the higher slot
        # has to leave first, so the rest are tried again until none moves.
        while pending:
            moved = False
            for pair, mount in list(pending.items()):
                out, entry = self._remount(data, pair, mount)
                if out is not None:
                    data, moved = out, True
                    del pending[pair]
                    if entry:
                        report[self.label(pair)] = entry
            if not moved:
                break
        for pair, mount in pending.items():
            report[self.label(pair)] = {"mount": self.label(mount), "kept": "host parent"}
        return data, report

    def _remount(self, data: bytes, pair, mount, *, drawn=None) -> tuple[bytes | None, dict | None]:
        """One mirror of _remount_mirrors: (the hierarchy, what moved), the hierarchy
        unchanged and None if its parent already moves its mount, (None, None) if it
        can't move in slot order (yet)."""
        slot = self.bound(mount)[0]
        h = upvh_mod.parse(data)
        par = _parents(h)
        mirror = next((r for r in h.records if r.type == 1 and (r.slot, r.model) == pair), None)
        if mirror is None or par[mirror.index] is None:
            return data, None
        parent = h.records[par[mirror.index]]
        # A record without a slot of its own (the front structure) moves with the chassis.
        parent_slot = parent.slot if parent.slot >= 0 else self.chassis[0]
        if parent_slot == slot:
            return data, None
        chassis = next((r for r in h.records if r.type == 1 and r.role == 38), None)
        target = next((r for r in h.records if r.type == 1 and (r.slot, r.model) == mount), None)
        if target is None or target.slot != slot:
            target = chassis if slot == self.chassis[0] else None
        targets = [target] if target is not None else []
        if chassis is not None and target is not chassis and parent_slot != self.chassis[0]:
            targets.append(chassis)
        blockers = self._blockers(h, par, mirror, drawn=drawn)
        for to in targets:
            for k in range(len(blockers) + 1 if to is chassis else 1):
                out = _move_in_turn(data, blockers[:k][::-1] + [mirror], to)
                if out is not None:
                    entry = {"mount": self.label(mount), "from": role_name(parent.role), "to": role_name(to.role)}
                    if k:
                        entry["with"] = [self.label((max(r.slot, 0), r.model)) for r in blockers[:k]]
                    return out, entry
        return None, None

    # On 22 hosts the door record holds a door-glass record after the mirror (the DB9's
    # host 133: door slot 8 / index 10, mirror 9 / 11, glass index 12), so the mirror
    # alone has no place outside the door that keeps both orders. The
    # converted car draws nothing through those glass records (the side windows are on
    # their door's or the chassis' panel, section_rule), so they go under the chassis
    # first, last one first, then the mirror between the door and them. Markers (the
    # door's role 65/67) stay where they are.

    def _blockers(self, h, par, mirror, *, drawn=None) -> list:
        """The part records after a mirror among its siblings that may leave with it, in
        record order: up to the first that is a mirror, holds a record other than parts
        and markers, or has a part drawn through its own transform slot. They only go
        under the chassis."""
        if drawn is None:
            drawn = set(self.boxes) | self.drawn
        out = []
        c = mirror.index + mirror.subtree
        stop = par[mirror.index] + h.records[par[mirror.index]].subtree
        while c < stop:
            sub = h.records[c : c + h.records[c].subtree]
            c += sub[0].subtree
            if sub[0].type != 1 and not any(r.type == 1 for r in sub):
                continue  # markers, lights, seats: no numbers in the way
            if any(r.type not in (1, 3) or r.role in MIRRORS for r in sub) or any(
                r.type == 1
                and r.slot >= 0
                and (r.slot, r.model) in drawn
                and self.bound((r.slot, r.model))[0] == r.slot
                for r in sub
            ):
                break
            out.append(sub[0])
        return out
