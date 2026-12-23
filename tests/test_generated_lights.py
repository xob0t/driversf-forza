"""Generated light leaves, switch groups, optical bindings and the 31-colour limit."""

from __future__ import annotations

import struct
import unittest
from types import SimpleNamespace

from dsfforza.convert import generated_lights as gen
from dsfforza.convert import lights
from dsfforza.formats import upvh


def lamp(fn, cluster=0, side="L", *, front=False, colour=lights.WHITE):
    result = lights.Lamp(fn, side, front, colour, cluster=cluster)
    result.measure(1, 1.0, (cluster, 0, 2 if front else -2), (0, 0, 1))
    return result


def make_plan(group):
    plan = lights.LampPlan()
    for i, l in enumerate(group):
        plan.lamps[l.key] = l
        plan.tri_lamp[(1, i)] = l.key
    return plan


class Allocation(unittest.TestCase):
    def test_all_31_colours(self):
        lamps = [lamp(lights.POSITION, i) for i in range(28)] + [
            lamp(lights.REVERSE),
            lamp(lights.BRAKE),
            lamp(lights.FOG),
        ]
        plan = make_plan(lamps)
        self.assertIsNone(plan.emit_light_map_by_id(1))
        parents = {l.key: i for i, l in enumerate(lamps)}
        entries = gen.allocate(plan, parents)
        self.assertEqual(len(entries), 31)
        self.assertEqual(set(plan.emit_light_map_by_id(1).values()), set(range(1, 32)))
        self.assertFalse(plan.unlit)
        for l in lamps:
            self.assertEqual(entries[l.light_id], gen.Entry(parents[l.key], l))

    def test_overflow_without_a_parent_change_keeps_entire_donor_plan(self):
        lamps = [lamp(lights.POSITION, i) for i in range(32)]
        plan = make_plan(lamps)
        with self.assertRaisesRegex(gen.UnsupportedError, "32 emitting"):
            gen.allocate(plan, {l.key: 1 for l in lamps})
        self.assertFalse(plan.slots)
        self.assertTrue(all(l.light_id is None for l in lamps))
        sub = SimpleNamespace(lod=1)
        plan.tri_lamp = {(id(sub), i): l.key for i, l in enumerate(lamps)}
        record = upvh.parse(hierarchy()).records[1]
        dmg = SimpleNamespace(
            car=SimpleNamespace(body=[SimpleNamespace(subsections=[sub])]),
            panels={1: SimpleNamespace(records=[record], record=record, part=0)},
            assignment=lambda *_: dict.fromkeys(plan.tri_lamp, 1),
        )
        entries, reason = gen.assign(plan, hierarchy(), dmg)
        self.assertIsNone(entries)
        self.assertIn("32 emitting", reason)
        expected = make_plan([lamp(lights.POSITION, i) for i in range(32)]).assign(hierarchy())
        self.assertEqual(plan.report(), expected.report())
        self.assertEqual(plan.patch_upvh(hierarchy()), expected.patch_upvh(hierarchy()))

    def test_native_shared_donor_byte_preserves_both_sides(self):
        from dsfforza.convert.dsf_materials import Texturing

        for sides in ("LR", "RL"):
            plan = make_plan([lamp(lights.TAIL, side=side) for side in sides])
            for l in plan.lamps.values():
                l.light_id = 0
            info = Texturing._lamp_info_by_lb(plan, front=False)
            result = [Texturing._cover_lamp_info(plan, info, 1, i, 1) for i in range(2)]
            self.assertEqual(result, [(lights.TAIL, side) for side in sides])
            spec = SimpleNamespace(glow_rgb_lin=(1, 0, 0), glow_run_rgb_lin=(1, 0, 0), inv_slot_scale=1, run_lvl=0.2)
            channels, _ = Texturing._resolve_v4_cover_channels(
                {lights.TAIL: [(1, side, spec, 1) for _, side in result]}, {lights.TAIL: 0}
            )
            self.assertEqual((channels.slot_l[0], channels.slot_r[0]), (1, 1))

    def test_shatter_only_and_empty_groups(self):
        sub, glass = object(), object()
        head = lamp(lights.HEAD, front=True)
        empty = lamp(lights.POSITION, front=True)
        plan = lights.LampPlan(lamps={l.key: l for l in (head, empty)}, tri_lamp={(id(sub), 0): head.key})
        result = gen.allocate(plan, {head.key: 1})
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].lamp.type, lights.HEAD_DAYTIME)
        plan.optics_tri_lamp[(id(glass), 0)] = head.key
        self.assertEqual(plan.s9(glass, 0, bytes([3, 4, 0, 1])), bytes([3, 4, 1, 1]))
        self.assertEqual(plan.sub_light_map(glass), plan.emit_light_map(sub))
        self.assertIsNone(plan.emit_light_map(glass))
        self.assertIsNone(empty.light_id)

    def test_multi_lod_parent_disagreement(self):
        a, b = SimpleNamespace(lod=1), SimpleNamespace(lod=3)
        stop = lamp(lights.BRAKE)
        plan = lights.LampPlan(lamps={stop.key: stop}, tri_lamp={(id(a), 0): stop.key, (id(b), 0): stop.key})
        record = SimpleNamespace(uid=b"trunkuid", role=5, slot=3, model=5)
        panel = SimpleNamespace(records=[record], record=record, part=1)
        assigned = {(id(a), 0): (3, 5), (id(b), 0): (0, 0)}
        dmg = SimpleNamespace(
            car=SimpleNamespace(body=[SimpleNamespace(subsections=[a, b])]),
            panels={(3, 5): panel},
            assignment=lambda *_: assigned,
        )
        self.assertEqual(gen.parents(plan, dmg), {stop.key: None})
        assigned[(id(b), 0)] = (3, 5)
        self.assertEqual(gen.parents(plan, dmg), {stop.key: (b"trunkuid", 5, 3, 5)})
        record.role = 50  # Express glassLHL also spans the rear.
        self.assertEqual(gen.parents(plan, dmg), {stop.key: None})
        record.role = 5
        filtered = [SimpleNamespace(subsections=[a])]
        dmg.assignment = lambda sections, _lod: {(id(a), 0): (0, 0)} if sections is filtered else assigned
        self.assertEqual(gen.parents(plan, dmg, (filtered, 1)), {stop.key: None})
        dmg.assignment = lambda *_: {}
        with self.assertRaisesRegex(gen.UnsupportedError, "missing damage assignment"):
            gen.parents(plan, dmg)
        dmg.assignment = lambda *_: assigned
        panel.records.append(record)
        with self.assertRaisesRegex(gen.UnsupportedError, "unique MODL"):
            gen.parents(plan, dmg)


class PartialAllocation(unittest.TestCase):
    def setUp(self):
        data = bytearray(hierarchy())
        # The boot also has a marker, reachable when its last light moves.
        data[upvh.HEADER_SIZE + 4 * upvh.RECORD_SIZE + 12] |= 4
        h = upvh.parse(bytes(data))
        self.body, self.boot = gen.identity(h.records[1]), gen.identity(h.records[4])
        # Two rear rows with IDs in reverse order. A stale offset or a
        # lookup by index would exchange the chassis and boot.
        group = [lamp(lights.TAIL), lamp(lights.REVERSE)]
        self.data = gen.rebuild(
            h.data, gen.allocate(make_plan(group), {group[0].key: self.boot, group[1].key: self.body})
        )

    def front_donor(self, role):
        raw = bytearray(hierarchy())
        struct.pack_into("<H", raw, upvh.HEADER_SIZE + 4 * upvh.RECORD_SIZE + 10, role)
        front = gen.identity(upvh.parse(bytes(raw)).records[4])
        head, tail = lamp(lights.HEAD, front=True), lamp(lights.TAIL)
        entries = gen.allocate(make_plan([head, tail]), {head.key: front, tail.key: self.body})
        return gen.rebuild(bytes(raw), entries), front

    def test_chassis_guard_keeps_front_parent_and_splits_running_borrower(self):
        data, front = self.front_donor(50)
        head, position, tail = group = [
            lamp(lights.HEAD, front=True),
            lamp(lights.POSITION, 1, front=True),
            lamp(lights.TAIL),
        ]
        plan = make_plan(group).assign(data)
        self.assertEqual(position.light_id, head.light_id)
        parents = {head.key: self.body, position.key: self.body, tail.key: None}
        guarded = gen.guard_front(plan, parents, data)
        self.assertEqual(guarded, {head.key: front, position.key: front})
        entries, _ = gen.allocate_with_donor(plan, parents | guarded, data)
        self.assertNotEqual(position.light_id, head.light_id)
        self.assertEqual(entries[position.light_id], gen.Entry(front, position))
        self.assertEqual(entries[head.light_id], gen.Entry(front, head))
        self.assertNotEqual(head.flags, position.flags)
        self.assertEqual(entries[tail.light_id].parent, self.body)
        gen.rebuild(data, entries)

    def test_complete_chassis_guard_changes_only_parent(self):
        data, front = self.front_donor(37)
        head, position, tail = group = [
            lamp(lights.HEAD, front=True),
            lamp(lights.POSITION, 1, front=True),
            lamp(lights.TAIL),
        ]
        plan = make_plan(group)
        parents = dict.fromkeys(plan.lamps, self.body)
        before = plan.report()
        guarded = gen.guard_front(plan, parents, data)
        self.assertEqual(plan.report(), before)
        self.assertFalse(plan.slots)
        self.assertEqual(guarded, {head.key: front, position.key: front})
        entries = gen.allocate(plan, parents | guarded)
        self.assertFalse(head.daytime)
        self.assertEqual([e.parent for e in entries if e.lamp.front], [front, front])
        self.assertEqual(entries[tail.light_id].parent, self.body)

    def test_unsupported_mirror_donor_keeps_existing_assignment_on_each_path(self):
        data, _ = self.front_donor(40)
        head, tail = lamp(lights.HEAD, front=True), lamp(lights.TAIL)
        plan = make_plan([head, tail])
        parents = {head.key: self.body, tail.key: self.body}
        self.assertEqual(gen.guard_front(plan, parents, data), {})
        parents[tail.key] = None
        self.assertEqual(gen.guard_front(plan.assign(data), parents, data), {head.key: None})

    def test_unlabelled_front_structure_child_keeps_its_own_identity(self):
        raw = bytearray(hierarchy())
        struct.pack_into("<H", raw, upvh.HEADER_SIZE + upvh.RECORD_SIZE + 10, 37)
        offset = upvh.HEADER_SIZE + 4 * upvh.RECORD_SIZE + 10
        for role in (0, 40):
            struct.pack_into("<H", raw, offset, role)
            h = upvh.parse(bytes(raw))
            path = gen._front_path(h)
            self.assertIn(gen.identity(h.records[1]), path)
            self.assertEqual(gen.identity(h.records[4]) in path, role == 0)

    def test_production_assignment_uses_guard_on_complete_and_partial_plans(self):
        data, front = self.front_donor(37)
        for mixed in (True, False):
            head, tail = lamp(lights.HEAD, front=True), lamp(lights.TAIL)
            plan = make_plan([head, tail])
            sub = SimpleNamespace(lod=1)
            plan.tri_lamp = {(id(sub), 0): head.key, (id(sub), 1): tail.key, (id(sub), 2): tail.key}
            assigned = {(id(sub), 0): 1, (id(sub), 1): 1, (id(sub), 2): 2 if mixed else 1}
            body = upvh.parse(data).records[1]
            dmg = SimpleNamespace(
                car=SimpleNamespace(body=[SimpleNamespace(subsections=[sub])]),
                panels={1: SimpleNamespace(records=[body], record=body, part=0)},
                assignment=lambda *_, mapping=assigned: mapping,
            )
            entries, reason = gen.assign(plan, data, dmg)
            self.assertIn("front", reason)
            self.assertEqual(entries[head.light_id].parent, front)
            self.assertEqual(entries[tail.light_id].parent, self.body)
            gen.rebuild(data, entries)

    def test_mixed_owner_keeps_flare_and_switch_borrowers_split_and_fog_lights(self):
        tail, reverse, right, fog = group = [
            lamp(lights.TAIL),
            lamp(lights.REVERSE),
            lamp(lights.REVERSE, side="R"),
            lamp(lights.FOG),
        ]
        plan = make_plan(group).assign(self.data)
        self.assertEqual(plan.unlit, [fog.key])
        self.assertEqual(reverse.light_id, right.light_id)
        self.assertEqual(plan.emit_light_map_by_id(1)[2], 1)
        parents = {tail.key: self.body, reverse.key: None, right.key: self.boot, fog.key: self.boot}
        entries, _ = gen.allocate_with_donor(plan, parents, self.data)
        self.assertFalse(plan.unlit)
        self.assertEqual(entries[reverse.light_id], gen.Entry(self.boot, reverse, 0))
        self.assertEqual(entries[right.light_id], gen.Entry(self.boot, right))
        self.assertEqual(entries[tail.light_id], gen.Entry(self.body, tail))
        self.assertEqual(set(plan.emit_light_map_by_id(1).values()), {1, 2, 3, 4})
        gen.rebuild(self.data, entries)

    def test_mixed_borrower_retains_actual_owner_once(self):
        tail, position, fog = group = [lamp(lights.TAIL), lamp(lights.POSITION), lamp(lights.FOG)]
        plan = make_plan(group).assign(hierarchy())
        self.assertEqual(position.light_id, tail.light_id)
        parents = {tail.key: self.boot, position.key: None, fog.key: self.boot}
        entries, _ = gen.allocate_with_donor(plan, parents, hierarchy())
        self.assertEqual(entries, [gen.Entry(self.body, tail, 0), gen.Entry(self.boot, fog)])
        self.assertEqual(plan.emit_light_map_by_id(1), {0: 1, 1: 1, 2: 2})
        self.assertIs(plan.slots[0][2], tail)
        self.assertNotEqual(tail.flags, position.flags)

    def test_unassigned_mixed_fog_stays_dark(self):
        tail, fog = group = [lamp(lights.TAIL), lamp(lights.FOG)]
        plan = make_plan(group).assign(hierarchy())
        entries, _ = gen.allocate_with_donor(plan, {tail.key: self.boot, fog.key: None}, hierarchy())
        self.assertEqual(entries, [gen.Entry(self.boot, tail)])
        self.assertIsNone(fog.light_id)
        self.assertEqual(plan.unlit, [fog.key])

    def test_preserve_car_wide_daytime_when_unsharing_positions(self):
        head, position, tail = group = [
            lamp(lights.HEAD, front=True),
            lamp(lights.POSITION, 1, front=True),
            lamp(lights.TAIL),
        ]
        plan = make_plan(group).assign(hierarchy())
        self.assertEqual(head.type, lights.HEAD_DAYTIME)
        parents = {head.key: self.body, position.key: self.body, tail.key: None}
        entries, _ = gen.allocate_with_donor(plan, parents, hierarchy())
        self.assertEqual(entries[head.light_id].lamp.type, lights.HEAD_DAYTIME)
        self.assertNotEqual(head.light_id, position.light_id)

    def test_overflow_moves_only_unanimous_ids_without_changing_rows(self):
        for conflict in ("parent", "side", "colour", "mixed"):
            tails = [lamp(lights.TAIL, i) for i in range(31)]
            reverse = lamp(lights.REVERSE)
            if conflict == "side":
                tails[-1].side = "R"
            if conflict == "colour":
                tails[-1].colour = lights.RED
            plan = make_plan([*tails, reverse]).assign(self.data)
            before = plan.patch_upvh(self.data)
            parents = dict.fromkeys(plan.lamps, self.boot)
            parents[reverse.key] = self.body
            if conflict in ("parent", "mixed"):
                parents[tails[-1].key] = self.body if conflict == "parent" else None
            entries, _ = gen.allocate_with_donor(plan, parents, self.data)
            self.assertEqual(entries, [gen.Entry(self.body, reverse), gen.Entry(self.body, tails[0], 1)])
            after = gen.rebuild(self.data, entries)
            self.assertEqual(sorted(upvh.parse(before).table("lights")), sorted(upvh.parse(after).table("lights")))
            self.assertEqual({l.light_id for l in tails}, {1})
            self.assertEqual(reverse.light_id, 0)

    def test_coincident_flares_keep_donor_partition_and_move_unanimous_ids(self):
        # A tail and a position emitter in different places in double
        # precision, but at one float32 position in the light table.
        tail, reverse, position = group = [lamp(lights.TAIL), lamp(lights.REVERSE), lamp(lights.POSITION)]
        position.per_lod[1][1][2] -= 1e-9
        plan = make_plan(group).assign(self.data)
        parents = {tail.key: self.boot, reverse.key: self.body, position.key: self.boot}
        entries, reason = gen.allocate_with_donor(plan, parents, self.data)
        self.assertEqual(reason, "coincident flare positions")
        self.assertEqual(entries, [gen.Entry(self.body, reverse), gen.Entry(self.body, tail, 1)])
        self.assertEqual(position.light_id, tail.light_id)


def hierarchy():
    """One light on a chassis with two markers out of index order and a tracked boot."""

    def record(kind, role, count, pair=-1):
        raw = bytearray(upvh.RECORD_SIZE)
        raw[:8] = upvh.NONE_UID if kind != 1 else bytes([role]) * 8
        struct.pack_into("<HHH", raw, 8, kind, role, int(kind == 4 or role == 38))
        struct.pack_into("<H", raw, 0x14, count)
        struct.pack_into("<hhhi", raw, 0x1A, -1, -1, -1, -1)
        struct.pack_into("<bb", raw, 0x26, -1, -1)
        struct.pack_into("<bBh", raw, 0x28, -1, 0, pair)
        struct.pack_into("<h", raw, 0x30, -1)
        struct.pack_into("<h", raw, 0x34, pair)
        struct.pack_into("<hhh", raw, 0x3E, -1, -1, -1)
        return raw

    rows = [
        record(4, 0, 6),
        record(1, 38, 5, 0),
        record(17, 0, 1),
        record(3, 47, 1),
        record(1, 5, 2, 1),
        record(3, 64, 1),
    ]
    struct.pack_into("<h", rows[2], 0x30, 0)
    struct.pack_into("<h", rows[3], 0x1A, 1)
    struct.pack_into("<h", rows[5], 0x1A, 0)
    struct.pack_into("<bB", rows[4], 0x28, 0, 1)
    header = bytearray(upvh.HEADER_SIZE)
    header[:4] = b"AWHF"
    struct.pack_into("<III", header, 0x10, len(rows), 1, 16)
    struct.pack_into("<HH", header, 0x26, 4, 2)
    struct.pack_into("<H", header, 0x2E, 1)
    struct.pack_into("<H", header, 0x32, 1)
    return (
        bytes(header)
        + b"".join(rows)
        + bytes(range(64))
        + bytes(range(80))
        + bytes(48)
        + b"T" * 16
        + struct.pack("<4I", 1, 0, 0, 16)
    )


class FirstLights(unittest.TestCase):
    def setUp(self):
        from dataclasses import replace

        from dsfforza.formats.upvh_writer import Tree

        tree = Tree.decode(hierarchy())
        root = tree.root
        root.record = replace(root.record, raw=root.record.raw[:0x44] + struct.pack("<III", 1, 4, 1234))
        body = root.children[0]
        body.children.pop(0)
        front = body.children[-1]
        raw = bytearray(front.record.raw)
        struct.pack_into("<bB", raw, 0x28, -1, 0)
        front.record = replace(front.record, role=50, raw=bytes(raw))
        tree.anim_descriptors = tree.anim_keys = b""
        self.empty = tree.encode(reindex={"lights"})
        body.entries["mirrors"] = b"A" * 16
        front.entries["mirrors"] = b"B" * 16
        self.data = tree.encode(reindex={"lights", "mirrors"})
        self.body, self.front = (r for r in upvh.parse(self.data).records if r.type == 1)

    def assign(self, data, groups):
        sub = SimpleNamespace(lod=1)
        plan = make_plan([lamp for lamp, _ in groups])
        plan.tri_lamp = {}
        assigned = {}
        for group, records in groups:
            for record in records:
                tri = (id(sub), len(assigned))
                plan.tri_lamp[tri] = group.key
                assigned[tri] = record.index
        damage = SimpleNamespace(
            car=SimpleNamespace(body=[SimpleNamespace(subsections=[sub])]),
            panels={r.index: SimpleNamespace(records=[r], record=r, part=0) for r in (self.body, self.front)},
            assignment=lambda *_: assigned,
        )
        return plan, *gen.assign(plan, data, damage)

    def test_first_rows_and_unproven_groups(self):
        head = lamp(lights.HEAD, front=True)
        mixed = lamp(lights.HEAD, side="R", front=True)
        position = lamp(lights.POSITION, front=True)
        tail = lamp(lights.TAIL)
        plan, entries, reason = self.assign(
            self.data,
            [(head, [self.front]), (mixed, [self.front, self.body]), (position, [self.body]), (tail, [self.body])],
        )
        self.assertIsNone(reason)
        self.assertEqual({head.light_id, tail.light_id}, {0, 1})
        self.assertEqual(head.type, lights.HEAD_DAYTIME)
        self.assertCountEqual(plan.unlit, [position.key, mixed.key])
        self.assertIsNone(mixed.light_id)
        self.assertIsNone(position.light_id)
        result = gen.rebuild(self.data, entries)
        self.assertEqual(gen.rebuild(result, entries), result)
        h = upvh.parse(result)
        self.assertEqual(gen._invariants(h), gen._invariants(upvh.parse(self.data)))
        self.assertEqual([r.type for r in h.records], [4, 1, 17, 3, 1, 17, 3])
        self.assertEqual([r.marker for r in h.records if r.type == 3], [1, 0])
        rows = h.table("lights")
        self.assertEqual(
            [struct.unpack_from("<II", r, 0x28) for r in rows],
            [(tail.light_id, tail.flags), (head.light_id, head.flags)],
        )
        for r in (h.records[2], h.records[5]):
            self.assertEqual(rows[r.light][0x30:], b"B" * 16)
            self.assertEqual(r.raw[0x44:], h.records[0].raw[0x44:])
            self.assertEqual(r.raw[0x24:0x30], bytes.fromhex("ffff ffff ff00 ffff 0300 ffff"))
            self.assertEqual(r.raw[0x32:0x44], b"\xff" * 10 + b"\0\0" + b"\xff" * 6)
            self.assertEqual(r.raw[0x0C:0x14], bytes(8))

    def test_daytime_head_and_indicator_coincide_in_packed_table(self):
        head = lamp(lights.HEAD, front=True)
        indicator = lamp(lights.INDICATOR, front=True)
        # Distinct centres round to the same float32 position. Only the
        # daytime switch makes the head a second flare at that point.
        indicator.measure(1, 1.0, (0, 0, 2 + 2**-24), (0, 0, 1))
        self.assertNotEqual(head.table_position, indicator.table_position)
        plan, entries, reason = self.assign(self.data, [(head, [self.front]), (indicator, [self.front])])
        self.assertEqual(reason, "coincident flare positions")
        self.assertIsNone(entries)
        self.assertFalse(plan.slots)
        self.assertCountEqual(plan.unlit, [head.key, indicator.key])
        self.assertFalse(head.daytime)
        self.assertIsNone(head.light_id)
        self.assertIsNone(indicator.light_id)
        self.assertEqual(plan.patch_upvh(self.data), self.data)

    def test_no_proven_parent_or_padding_keeps_empty_table(self):
        unknown = bytearray(self.data)
        unknown[upvh.HEADER_SIZE + 0x44] = 0
        for data, parent in ((self.data, self.body), (self.empty, self.front), (bytes(unknown), self.front)):
            head = lamp(lights.HEAD, front=True)
            plan, entries, reason = self.assign(data, [(head, [parent])])
            self.assertIsNone(entries)
            self.assertTrue(reason)
            self.assertEqual(plan.unlit, [head.key])
            self.assertIsNone(head.light_id)
            self.assertEqual(plan.patch_upvh(data), data)

    def test_no_mirrors_uses_last_gauge_vector(self):
        # Exercise the serialized table lookup in isolation.
        raw = bytearray(self.empty)
        offset = upvh.parse(self.empty).offsets["seats"]
        raw[0x2C] = 1
        raw[offset:offset] = bytes(32) + b"G" * 16
        self.assertEqual(gen._first_tail(upvh.parse(bytes(raw))), b"G" * 16)

    def test_new_tracks_do_not_supply_row_padding(self):
        from dsfforza.formats.upvh_writer import Tree

        head = lamp(lights.HEAD, front=True)
        _, entries, _ = self.assign(self.data, [(head, [self.front])])
        tree = Tree.decode(self.data)
        tree.anim_descriptors = b"D" * 16
        tree.anim_keys = b"K" * 64
        tracked = tree.encode(preserve_indices=True)
        new = gen.rebuild(tracked, entries)
        self.assertEqual(upvh.parse(new).table("lights")[0][0x30:], b"B" * 16)
        self.assertEqual(gen._invariants(upvh.parse(tracked)), gen._invariants(upvh.parse(new)))
        _, untouched, reason = self.assign(tracked, [(lamp(lights.HEAD, front=True), [self.front])])
        self.assertIsNone(untouched)
        self.assertIn("layout", reason)


class GeneratedHierarchy(unittest.TestCase):
    def test_donor_refresh_preserves_marker_traversal_and_other_bits(self):
        data = bytearray(hierarchy())
        boot = upvh.HEADER_SIZE + 4 * upvh.RECORD_SIZE
        struct.pack_into("<I", data, boot + 12, 0x10004)
        expected = data.copy()
        for index in (0, 1, 4):
            expected[upvh.HEADER_SIZE + index * upvh.RECORD_SIZE + 14] ^= 1
        self.assertEqual(gen.refresh_flags(bytes(data)), expected)
        self.assertEqual(gen.refresh_flags(bytes(expected)), expected)
        data[boot + 12] = 0
        with self.assertRaisesRegex(ValueError, "hide a marker"):
            gen.refresh_flags(bytes(data))

    def test_inserted_exhaust_survives_light_reindex_and_flag_clear(self):
        from dataclasses import replace

        from dsfforza.formats.upvh_writer import Node, Tree

        tree = Tree.decode(hierarchy())
        chassis = tree.root.children[0]
        boot = chassis.children[-1]
        raw = bytearray(boot.record.raw)
        struct.pack_into("<I", raw, 12, 0x10004)
        boot.record = replace(boot.record, raw=bytes(raw))
        marker = replace(boot.children[0].record, role=77)
        row = struct.pack("<8f", 0, 0, -2, 1, 0, 0, 0, 1)
        boot.children.append(Node(marker, {"markers": row}))
        data = tree.encode(reindex={"markers"})
        reverse, stop = lamp(lights.REVERSE), lamp(lights.BRAKE)
        entries = gen.allocate(
            make_plan([reverse, stop]), dict.fromkeys([reverse.key, stop.key], gen.identity(chassis.record))
        )
        for out in (gen.refresh_flags(data), gen.rebuild(data, entries)):
            h = upvh.parse(out)
            (leaf,) = [r for r in h.records if r.type == 3 and r.role == 77]
            self.assertEqual(h.table("markers")[leaf.marker], row)
            par = upvh.parents(h)
            parent = h.records[par[leaf.index]]
            self.assertEqual(gen.identity(parent), gen.identity(boot.record))
            self.assertEqual(int.from_bytes(parent.raw[12:16], "little"), 4)
            i = par[leaf.index]
            while i is not None:
                self.assertTrue(any(h.records[i].raw[12:16]))
                i = par[i]

    def test_refresh_light_ancestors_in_both_directions(self):
        data = bytearray(hierarchy())
        # An unrelated high bit on every record, a stale flag on a marker
        # and no flag on the root, like a tree after moving subtrees.
        for i in range(6):
            data[upvh.HEADER_SIZE + i * upvh.RECORD_SIZE + 0x0E] = 0x81 if i == 3 else 0x80
        h = upvh.parse(bytes(data))
        chassis, boot = gen.identity(h.records[1]), gen.identity(h.records[4])
        stop = lamp(lights.BRAKE)
        stop.light_id = 0
        under_boot = gen.rebuild(bytes(data), [gen.Entry(boot, stop)])
        self.assertEqual([r.raw[0x0E] for r in upvh.parse(under_boot).records], [129, 129, 128, 129, 128, 128])
        under_chassis = gen.rebuild(under_boot, [gen.Entry(chassis, stop)])
        self.assertEqual([r.raw[0x0E] for r in upvh.parse(under_chassis).records], [129, 129, 128, 128, 128, 128])

    def test_donor_patch_resolves_rows_after_track_insertion(self):
        from dsfforza.formats.upvh_writer import Tree

        data = hierarchy()
        reverse = lamp(lights.REVERSE)
        plan = make_plan([reverse]).assign(data)
        tree = Tree.decode(data)
        tree.anim_descriptors += b"D" * 16
        tree.anim_keys += b"K" * 32
        moved = tree.encode()
        h = upvh.parse(moved)
        self.assertEqual(h.offsets["lights"], plan.slots[0][0] + 48)
        patched = plan.patch_upvh(moved)
        self.assertEqual(patched[: h.offsets["lights"]], moved[: h.offsets["lights"]])
        self.assertEqual(struct.unpack_from("<II", upvh.parse(patched).table("lights")[0], 0x28), (0, reverse.flags))
        invalid = bytearray(moved)
        struct.pack_into("<I", invalid, h.offsets["lights"] + 0x28, 1)
        with self.assertRaisesRegex(ValueError, "donor light IDs"):
            plan.patch_upvh(bytes(invalid))

    def test_independent_animation_counts_survive_resizing(self):
        from dsfforza.formats.upvh_writer import Tree

        tree = Tree.decode(hierarchy())
        tree.anim_keys += b"K" * 16
        parent = gen.identity(tree.root.children[0].record)
        plan = make_plan([lamp(lights.REVERSE), lamp(lights.BRAKE)])
        entries = gen.allocate(plan, dict.fromkeys(plan.lamps, parent))
        out = Tree.decode(gen.rebuild(tree.encode(), entries))
        self.assertEqual(out.anim_descriptors, tree.anim_descriptors)
        self.assertEqual(out.anim_keys, tree.anim_keys)

    def test_replace_and_reread_after_renumbering(self):
        before = hierarchy()
        h = upvh.parse(before)
        a, b = gen.identity(h.records[1]), gen.identity(h.records[4])
        reverse, stop, tail = lamp(lights.REVERSE), lamp(lights.BRAKE), lamp(lights.TAIL)
        plan = make_plan([reverse, stop, tail])
        entries = gen.allocate(plan, {reverse.key: a, stop.key: b, tail.key: a})
        after = gen.rebuild(before, entries)
        self.assertEqual(gen.rebuild(after, entries), after)
        h = upvh.parse(after)
        self.assertEqual([r.type for r in h.records], [4, 1, 17, 17, 3, 1, 17, 3])
        self.assertEqual([r.marker for r in h.records if r.type == 3], [1, 0])
        self.assertEqual(h.records[5].raw[0x28:0x2A], b"\x00\x01")
        self.assertEqual(after[h.offsets["anim_descriptors"] : h.offsets["lights"]], bytes(range(80)))
        self.assertEqual([struct.unpack_from("<I", e, 0x28)[0] for e in h.table("lights")], [2, 0, 1])
        self.assertEqual([e[0x30:] for e in h.table("lights")], [b"T" * 16] * 3)
        entries[0] = gen.Entry((b"wronguid", 38, 0, 0), entries[0].lamp)
        with self.assertRaisesRegex(ValueError, "parent changed"):
            gen.rebuild(before, entries)
