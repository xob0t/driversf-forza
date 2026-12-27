"""Independent panel allocation and ownership with synthetic data."""

import struct
import unittest
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
from tests.test_upvh_writer import _model, _node, _tree

from dsfforza.convert.damage.core import Box
from dsfforza.convert.damage.host import host_panels
from dsfforza.convert.damage.independent import (
    PanelGroup,
    _renumber_with_new,
    allocate,
    is_spoiler_parent,
    native_spoiler_record,
    rebind_fields,
    validate_groups,
)
from dsfforza.convert.damage.plan import DamagePlan
from dsfforza.formats import panel_animation as pa
from dsfforza.formats import upvh
from dsfforza.formats.panel_animation import Key, Track
from dsfforza.formats.upvh_writer import Tree

_KEYS = (Key(0, 0, 0, 0), Key(0, 0, 0, 1))
_SPEED = Track(1, _KEYS, _KEYS, b"opaque")
_GROUP = PanelGroup(("blade",), (0, 1, -2), (_SPEED,))


_ARM = replace(_GROUP, sections=("arm",), pivot=(0, 0, -1))


def _fixture():
    tree = _tree()
    body = tree.root.children[0]
    spoiler = _node(1, 124, 3, 3, bodies=bytes(176))
    spoiler.collision = _model(1)
    bumper = _node(1, 36, 4, 4, bodies=bytes(176), hinges=b"b" * 48)
    bumper.collision = _model(2)
    body.children.extend((spoiler, bumper))
    ids = [b"mainpart"]
    for n in tree.root.walk():
        if n.record.uid:
            n.record.uid = len(ids).to_bytes(8, "little")
            ids.append(n.record.uid)
    modl = bytearray(16 + 96 * len(ids))
    struct.pack_into("<3I", modl, 0, len(ids), 0, len(modl))
    for i, uid in enumerate(ids):
        struct.pack_into("<8sII", modl, 16 + 96 * i + 64, uid, 0, len(modl))
    return tree, bytes(modl)


class IndependentPanels(unittest.TestCase):
    def test_exact_section_ownership(self):
        body = [SimpleNamespace(name=name) for name in ("blade", "base", "arm")]
        arm = replace(_GROUP, sections=("arm", "base"), tracks=(_SPEED, replace(_SPEED, kind=0)))
        validate_groups((_GROUP, arm), body)
        validate_groups((replace(_GROUP, tracks=(replace(_SPEED, kind=0),)),), body)
        for bad in (
            _GROUP,
            replace(arm, sections=()),
            replace(arm, sections=("Arm",)),
            replace(arm, sections=("base", "base")),
            replace(arm, tracks=()),
            replace(arm, tracks=(replace(_SPEED, kind=4),)),
            replace(arm, pivot=(0, float("nan"), 0)),
        ):
            with self.assertRaises(ValueError):
                validate_groups((_GROUP, bad), body)
        with self.assertRaises(ValueError):
            validate_groups((_GROUP,), body + body)

    def test_reuse_and_replacement_keep_unrelated_and_disabled_tracks(self):
        tree, modl = _fixture()
        spoiler = tree.root.children[0].children[-2]
        spoiler.entries["hinges"] = bytes(48)
        other = replace(_SPEED, kind=3)
        data = pa.write(tree.encode(), pa.Animation((other, _SPEED, _SPEED), {2: range(1), 6: range(1, 2)}))
        a = allocate(data, modl, (_GROUP,), b"seed")
        self.assertEqual(a.modl, modl)
        self.assertEqual(a.owner, (3, 3))
        self.assertEqual(a.sections, {"blade": (3, 3)})
        anim = pa.read(a.hierarchy)
        self.assertEqual(anim.bindings, {2: range(1), 6: range(3, 4)})
        self.assertEqual(anim.tracks, (other, _SPEED, _SPEED, _SPEED))
        h = upvh.parse(a.hierarchy)
        self.assertEqual(h.vec4s("hinges")[h.records[6].hinge][:3], _GROUP.pivot)
        self.assertEqual(h.table("bodies"), upvh.parse(data).table("bodies"))
        self.assertEqual(h.data[h.pdl_offset :], data[upvh.parse(data).pdl_offset :])
        plan = object.__new__(DamagePlan)
        plan.independent = a
        self.assertEqual(
            plan.panel_skin({"blade": b"abcd", "fixed": b"1234"}), {"blade": b"\x03\x03cd", "fixed": b"1234"}
        )

    def test_damage_report_keeps_placed_pivot(self):
        tree, modl = _fixture()
        a = allocate(tree.encode(), modl, (_GROUP,), b"seed")
        plan = object.__new__(DamagePlan)
        plan.independent = a
        plan.panels = host_panels(a.hierarchy, a.modl)
        plan.boxes = {a.owner: [(-1, 0.2, -3), (1, 1.2, -1)]}
        plan.opts = SimpleNamespace(hull=False)
        plan.report = {}
        plan.car = SimpleNamespace(folder=None)
        with (
            patch.object(plan, "_host_box", return_value=Box((-1, 0, -3), (1, 1, -1))),
            patch.object(plan, "_remount_mirrors", side_effect=lambda data: (data, {})),
            patch("dsfforza.convert.damage.plan.wing_articulated", return_value=True),
        ):
            data, report = plan.patch_upvh(a.hierarchy)
        h = upvh.parse(data)
        pivot = h.vec4s("hinges")[h.records[6].hinge][:3]
        self.assertEqual(pivot, _GROUP.pivot)
        self.assertEqual(report["record 6"]["hinge"], list(pivot))

    def test_children_remap_bumper_without_stealing_its_body(self):
        tree, modl = _fixture()
        data = tree.encode()
        a = allocate(data, modl, (_GROUP, _ARM), b"seed")
        plan = object.__new__(DamagePlan)
        plan.independent = a
        plan.panels = host_panels(a.hierarchy, a.modl)
        self.assertEqual(plan.panels_with((124,)), [])
        h = upvh.parse(a.hierarchy)
        self.assertEqual(a.sections, {"blade": (4, 3), "arm": (5, 3)})
        self.assertEqual(upvh.parents(h)[6:], [1, 6, 6, 1])
        self.assertEqual(h.records[6].raw[12], 1)
        self.assertEqual([r.hinge for r in h.records[6:]], [-1, 2, 3, 1])
        self.assertEqual([r.body for r in h.records[6:]], [1, -1, -1, 2])
        self.assertEqual(h.table("hinges")[1], b"b" * 48)
        self.assertEqual(a.moved[:, 4].tolist(), [6, 4])
        self.assertEqual([(r.slot, r.model) for r in h.records[6:]], [(3, 3), (4, 3), (5, 3), (6, 4)])
        self.assertEqual(pa.read(a.hierarchy).bindings, {7: range(1), 8: range(1, 2)})
        self.assertEqual([r.uid for r in h.records[7:9]], upvh.modl_part_uids(a.modl)[-2:])
        self.assertEqual(h.data[h.pdl_offset :], data[upvh.parse(data).pdl_offset :])
        self.assertEqual(
            [n.collision for n in Tree.decode(a.hierarchy).root.walk()][6:], [_model(1), None, None, _model(2)]
        )
        # Spoiler with an existing type-17 CHMSL light child (hosts 225, 274, 275):
        # lights stay first under the owner, new type-1 children follow after.
        tree_l, modl_l = _fixture()
        spoiler_l = tree_l.root.children[0].children[-2]
        spoiler_l.children.append(_node(17, 0, lights=bytes(64)))
        al = allocate(tree_l.encode(), modl_l, (_GROUP, _ARM), b"seed")
        hl = upvh.parse(al.hierarchy)
        self.assertEqual([r.type for r in hl.records[6:10]], [1, 17, 1, 1])
        self.assertEqual(pa.read(al.hierarchy).bindings, {8: range(1), 9: range(1, 2)})
        # Single-mesh reuse on a spoiler with a type-17 light child adds a hinge to the owner.
        al1 = allocate(tree_l.encode(), modl_l, (_GROUP,), b"seed")
        hl1 = upvh.parse(al1.hierarchy)
        self.assertGreaterEqual(hl1.records[6].hinge, 0)
        self.assertEqual(pa.read(al1.hierarchy).bindings, {6: range(1)})
        # An earlier insertion cannot change which pivots are restored.
        later = Tree.decode(a.hierarchy)
        later.root.children[0].children.insert(0, _node(17, 0, lights=bytes(64)))
        later.root.children[0].children[-2].children[1].entries["hinges"] = bytes(48)
        result = upvh.parse(a.finish(later.encode()))
        self.assertEqual(result.vec4s("hinges")[result.records[9].hinge][:3], _ARM.pivot)

    def test_detect_even_decodable_stale_writes_after_table_edits(self):
        tree, modl = _fixture()
        a = allocate(tree.encode(), modl, (_GROUP, _ARM), b"seed")
        edited = Tree.decode(a.hierarchy)
        body = edited.root.children[0]
        body.children.insert(0, _node(3, 77, markers=b"x" * 32))
        body.children.insert(0, _node(17, 0, lights=bytes(64)))
        data = edited.encode()
        self.assertEqual(a.finish(data), data)
        h = upvh.parse(data)
        self.assertEqual(pa.read(data).bindings, {9: range(1), 10: range(1, 2)})
        # +10 is the opaque descriptor tail. A changed key component and
        # exchanged bindings also pass the codec's structural checks.
        for at in (h.offsets["anim_descriptors"] + 10, h.offsets["anim_keys"] + 16):
            bad = bytearray(data)
            bad[at] ^= 1
            pa.read(bytes(bad))
            with self.assertRaisesRegex(ValueError, "changed after allocation"):
                a.finish(bytes(bad))
        bad = bytearray(data)
        for i in (9, 10):
            bad[upvh.HEADER_SIZE + i * upvh.RECORD_SIZE + 0x28] ^= 1
        pa.read(bytes(bad))
        with self.assertRaisesRegex(ValueError, "changed after allocation"):
            a.finish(bytes(bad))

    def test_capacity_and_unsupported_ownership(self):
        for slots, models, hinges in ((31, 31, 1), (4, 63, 1), (4, 4, 31)):
            tree, modl = _fixture()
            body = tree.root.children[0]
            for i in range(5, models + 1):
                body.children.append(_node(1, 36, i if i <= slots else -1, i))
            for _ in range(hinges - 2):
                body.children.append(_node(3, 10, markers=bytes(32), hinges=bytes(48)))
            with self.assertRaisesRegex(ValueError, "limit"):
                allocate(tree.encode(), modl, (_GROUP, _ARM), b"seed")
        tree, modl = _fixture()
        body = tree.root.children[0]
        body.children[-1].record.uid = body.children[-2].record.uid
        with self.assertRaisesRegex(ValueError, "shared"):
            allocate(tree.encode(), modl, (_GROUP,), b"seed")

    def test_allocate_accepts_32_slots_and_rejects_33(self):
        # Issue #1060: g_PanelTransforms[32] holds slots 0..31 (32 slots total).
        # 30 existing slots (0..29) + 2 new children = 32 slots (0..31) must succeed.
        tree, modl = _fixture()
        body = tree.root.children[0]
        for i in range(5, 30):
            body.children.append(_node(1, 36, i, i))
        a = allocate(tree.encode(), modl, (_GROUP, _ARM), b"seed")
        Tree.decode(a.hierarchy)
        h = upvh.parse(a.hierarchy)
        slots = [r.slot for r in h.records if r.type == 1 and r.slot >= 0]
        self.assertEqual(slots, list(range(32)))

        # 31 existing slots (0..30) + 1 non-reused child = 32 slots (0..31) must also succeed.
        tree1, modl1 = _fixture()
        body1 = tree1.root.children[0]
        for i in range(5, 31):
            body1.children.append(_node(1, 36, i, i))
        a1 = allocate(tree1.encode(), modl1, (replace(_GROUP, reuse_owner=False),), b"seed")
        Tree.decode(a1.hierarchy)
        h1 = upvh.parse(a1.hierarchy)
        self.assertEqual([r.slot for r in h1.records if r.type == 1 and r.slot >= 0], list(range(32)))

        # 31 existing slots (0..30) + 2 new children = 33 slots must still fail.
        with self.assertRaisesRegex(ValueError, "limit"):
            allocate(tree1.encode(), modl1, (_GROUP, _ARM), b"seed")

    def test_visible_model_limit_enforced_without_deferred_hidden(self):
        # Issue #932: Driver.exe 0088CD89 builds variant_initial_mask with a 32-bit
        # shift (1u << model) for vmask != 0 records and 008E63E0 zeroes the upper
        # 32 bits, so any visible record at model >= 32 is invisible in game.
        # _renumber_with_new must reject visible model >= 32 even when there are no
        # deferred vmask == 0 hidden swap nodes.
        tree, _ = _fixture()
        body = tree.root.children[0]
        for m in range(5, 32):
            body.children.append(_node(1, 8, -1, m))
        extra = _node(1, 0, 5, 0)
        body.children.append(extra)
        with self.assertRaisesRegex(ValueError, "32-bit variant mask limit"):
            _renumber_with_new(tree, {extra})

        # Even single-group reuse on a donor that already has visible model 32 must reject.
        tree_over, _ = _fixture()
        body_over = tree_over.root.children[0]
        for m in range(5, 33):
            body_over.children.append(_node(1, 8, -1, m))
        ids = [b"mainpart"]
        for n in tree_over.root.walk():
            if n.record.uid:
                n.record.uid = len(ids).to_bytes(8, "little")
                ids.append(n.record.uid)
        modl_over = bytearray(16 + 96 * len(ids))
        struct.pack_into("<3I", modl_over, 0, len(ids), 0, len(modl_over))
        for i, uid in enumerate(ids):
            struct.pack_into("<8sII", modl_over, 16 + 96 * i + 64, uid, 0, len(modl_over))
        with self.assertRaisesRegex(ValueError, "limit"):
            allocate(tree_over.encode(), bytes(modl_over), (_GROUP,), b"seed")

    def test_multi_group_spoiler_shares_owner_model_below_32(self):
        # Host 225 (MCL_MP412C_11) after rear hubs: max_vis_model == 29 with role 124
        # at the end carrying a type-17 CHMSL light child. All 3 moving wing parts
        # must share role 124's model (29 < 32) while getting distinct slots and hinges.
        tree = _tree()
        body = tree.root.children[0]
        for m in range(3, 29):
            body.children.append(_node(1, 8, -1, m))
        spoiler = _node(1, 124, 3, 29, bodies=bytes(176), hinges=bytes(48))
        spoiler.collision = _model(1)
        spoiler.children.append(_node(17, 0, lights=bytes(64)))
        body.children.append(spoiler)
        ids = [b"mainpart"]
        for n in tree.root.walk():
            if n.record.uid:
                n.record.uid = len(ids).to_bytes(8, "little")
                ids.append(n.record.uid)
        modl = bytearray(16 + 96 * len(ids))
        struct.pack_into("<3I", modl, 0, len(ids), 0, len(modl))
        for i, uid in enumerate(ids):
            struct.pack_into("<8sII", modl, 16 + 96 * i + 64, uid, 0, len(modl))
        piston = replace(_GROUP, sections=("winga_piston",), pivot=(0, 0.2, -1.5))
        arm = replace(_GROUP, sections=("winga_arm",), pivot=(0, 0.4, -1.7))
        blade = replace(_GROUP, sections=("winga",), pivot=(0, 0.6, -1.9))
        a = allocate(tree.encode(), bytes(modl), (piston, arm, blade), b"seed")
        Tree.decode(a.hierarchy)
        h = upvh.parse(a.hierarchy)
        vis_models = [r.model for r in h.records if r.type == 1 and upvh.read_variant_mask(r.raw) != 0]
        self.assertLess(max(vis_models), 32)
        self.assertEqual(a.owner, (3, 29))
        self.assertEqual(a.sections, {"winga_piston": (4, 29), "winga_arm": (5, 29), "winga": (6, 29)})
        self.assertEqual(len({r.hinge for r in h.records if r.type == 1 and (r.slot, r.model) in a.groups}), 3)
        self.assertEqual(a.finish(a.hierarchy), a.hierarchy)

    def test_rollback_on_field_failure(self):
        target = SimpleNamespace(payload=b"old")
        buf = bytearray(b"\x04\x04XY")
        moved = np.tile(np.arange(256, dtype=np.uint8), (2, 1))
        moved[:, 4] = [6, 7]
        rows = [(target, buf, np.frombuffer(buf, np.uint8).reshape(1, 4), 4)]
        with (
            patch("dsfforza.convert.forza2dsf.hubs._buffers", return_value=rows),
            patch("dsfforza.convert.damage.host_cache.host_setup", side_effect=ValueError("invalid donor")),
            self.assertRaisesRegex(ValueError, "invalid donor"),
        ):
            rebind_fields(None, (object(), None, None), moved)
        self.assertEqual(target.payload, b"old")
        self.assertEqual(buf, b"\x06\x07XY")

    def test_bind_and_assign_after_failed_preflight(self):
        tree, modl = _fixture()
        h = SimpleNamespace(tag="UPVH", payload=tree.encode())
        m = SimpleNamespace(tag="MODL", payload=modl)
        full = SimpleNamespace(children=[SimpleNamespace(tag="NONR", children=[h, m])])
        plan = object.__new__(DamagePlan)
        plan._entries = (None, full, None, None)
        plan.upvh = h.payload
        plan._assign, plan._members, plan.report = {}, {}, {}
        cache = {"original": True}
        plan._host_cache = cache
        plan.full_field = SimpleNamespace(by_pair={(3, 3): object()})
        plan.chassis = (0, 0)
        plan.place = SimpleNamespace(dy=0, dz=0)

        def section(name):
            return SimpleNamespace(
                name=name,
                subsections=[SimpleNamespace(lod=i, tri_array=lambda: np.array([[0, 1, 2]])) for i in (1, 3, 4, 5)],
            )

        blade, deck = section("blade"), section("trunk")
        plan.car = SimpleNamespace(folder=None, body=[blade, deck])
        with patch("dsfforza.convert.damage.plan.wing_articulated", return_value=True):
            bad = replace(_GROUP, tracks=(replace(_SPEED, rotation=_KEYS[:1]),))
            self.assertFalse(plan.bind_panels((bad,), seed=b"seed"))
            self.assertIs(plan._host_cache, cache)
            self.assertIsNone(plan.independent)
            self.assertEqual((m.payload, h.payload), (modl, tree.encode()))
            self.assertTrue(plan.bind_panels((_GROUP,), seed=b"seed"))
        self.assertEqual(cache, {"original": True})
        self.assertIsNone(plan._host_cache)
        self.assertEqual(plan.upvh, h.payload)
        self.assertEqual(pa.read(h.payload).bindings, {6: range(1)})
        for moving, fixed in zip(blade.subsections, deck.subsections, strict=True):
            assign = plan.assignment(plan.car.body, moving.lod)
            self.assertEqual(assign, {(id(moving), 0): (3, 3), (id(fixed), 0): (0, 0)})
        with self.assertRaisesRegex(ValueError, "before assigning"):
            plan.bind_panels((_GROUP,), seed=b"seed")

    def test_native_non124_spoiler_and_multi_124_rejection(self):
        tree, modl = _fixture()
        flap = tree.root.children[0].children[-2]
        flap.record = replace(flap.record, role=0)
        flap.entries["hinges"] = bytes(48)
        brake = replace(_SPEED, kind=0)
        data = pa.write(tree.encode(), pa.Animation((brake,), {6: range(1)}))
        a = allocate(data, modl, (replace(_GROUP, tracks=(brake,)),), b"seed")
        self.assertEqual(a.owner, (3, 3))
        self.assertEqual(a.reserved_owners, frozenset({(3, 3)}))
        self.assertEqual(a.modl, modl)
        self.assertEqual(pa.read(a.hierarchy).bindings, {6: range(1, 2)})
        self.assertEqual(a.finish(a.hierarchy), a.hierarchy)

        # Two role-124 records (host 217) must fail allocation.
        tree_dup, _ = _fixture()
        extra = _node(1, 124, 5, 5, bodies=bytes(176))
        extra.collision = _model(3)
        extra.record.uid = (99).to_bytes(8, "little")
        tree_dup.root.children[0].children.append(extra)
        with self.assertRaisesRegex(ValueError, "expected one spoiler"):
            allocate(tree_dup.encode(), modl, (_GROUP,), b"seed")

    def test_structural_boot_and_chassis_spoiler_owners(self):
        # Role 5 (boot) with a type-17 CHMSL light AND a pre-existing type-1 child (host 203 shape):
        # new bodyless spoiler children insert right after the type-17 light, share boot's model
        # (tying 008A456B visibility to boot detachment, 0 extra < 32 visible models), and leave
        # the boot unreserved for stationary trunk geometry.
        tree, _ = _fixture()
        chassis = tree.root.children[0]
        chassis.entries["bodies"] = bytes(176)
        chassis.collision = _model(0)
        boot = chassis.children[-2]
        boot.record = replace(boot.record, role=5)
        boot.entries["hinges"] = bytes(48)
        boot.children.append(_node(17, 0, lights=bytes(64)))
        existing_sub = _node(1, 0, 4, 4, bodies=bytes(176))
        existing_sub.collision = _model(3)
        boot.children.append(existing_sub)
        bumper = tree.root.children[0].children[-1]
        bumper.record = replace(bumper.record, slot=5, model=5)
        ids = [b"mainpart"]
        for n in tree.root.walk():
            if n.record.uid:
                n.record.uid = len(ids).to_bytes(8, "little")
                ids.append(n.record.uid)
        modl = bytearray(16 + 96 * len(ids))
        struct.pack_into("<3I", modl, 0, len(ids), 0, len(modl))
        for i, uid in enumerate(ids):
            struct.pack_into("<8sII", modl, 16 + 96 * i + 64, uid, 0, len(modl))
        data = tree.encode()

        g1 = replace(_GROUP, owner_role=5, reuse_owner=False)
        g2 = replace(_ARM, owner_role=5, reuse_owner=False)
        validate_groups((g1, g2), [SimpleNamespace(name="blade"), SimpleNamespace(name="arm")])
        a5 = allocate(data, bytes(modl), (g1, g2), b"seed")
        Tree.decode(a5.hierarchy)
        h5 = upvh.parse(a5.hierarchy)
        self.assertEqual(a5.owner, (3, 3))
        self.assertEqual(a5.reserved_owners, frozenset())
        self.assertEqual(a5.sections, {"blade": (4, 3), "arm": (5, 3)})
        # Boot (idx 6) -> CHMSL light (idx 7) -> blade (idx 8) -> arm (idx 9) -> pre-existing sub (idx 10).
        self.assertEqual([r.type for r in h5.records[6:11]], [1, 17, 1, 1, 1])
        self.assertEqual([(r.slot, r.model) for r in h5.records[8:11]], [(4, 3), (5, 3), (6, 4)])
        self.assertEqual(a5.finish(a5.hierarchy), a5.hierarchy)

        # Role 38 (chassis) appends children at the end sharing 1 new visible model index (< 32).
        c1 = replace(_GROUP, owner_role=38, reuse_owner=False)
        c2 = replace(_ARM, owner_role=38, reuse_owner=False)
        validate_groups((c1, c2), [SimpleNamespace(name="blade"), SimpleNamespace(name="arm")])
        a38 = allocate(data, bytes(modl), (c1, c2), b"seed")
        Tree.decode(a38.hierarchy)
        h38 = upvh.parse(a38.hierarchy)
        self.assertEqual(a38.owner, (0, 0))
        self.assertEqual(a38.reserved_owners, frozenset())
        self.assertEqual(a38.sections, {"blade": (6, 6), "arm": (7, 6)})
        self.assertEqual(max(r.model for r in h38.records if r.type == 1), 6)
        self.assertEqual(a38.finish(a38.hierarchy), a38.hierarchy)

    def test_structural_spoiler_negative_controls(self):
        tree, modl = _fixture()
        chassis = tree.root.children[0]
        chassis.entries["bodies"] = bytes(176)
        chassis.collision = _model(0)
        boot = chassis.children[-2]
        boot.record = replace(boot.record, role=5)
        boot.entries["hinges"] = bytes(48)
        data = tree.encode()

        g1 = replace(_GROUP, owner_role=5, reuse_owner=False)
        c1 = replace(_GROUP, owner_role=38, reuse_owner=False)
        # reuse_owner=True on 5/38, animated boot (289), and max_vis == 31 on role 38 (186).
        for role in (5, 38):
            with self.assertRaisesRegex(ValueError, "structural spoiler"):
                validate_groups((replace(_GROUP, owner_role=role, reuse_owner=True),), [SimpleNamespace(name="blade")])
        data_ramp = pa.write(data, pa.Animation((replace(_SPEED, kind=2),), {6: range(1)}))
        with self.assertRaisesRegex(ValueError, "animated boot"):
            allocate(data_ramp, modl, (g1,), b"seed")

        tree_full, _ = _fixture()
        body_full = tree_full.root.children[0]
        body_full.entries["bodies"] = bytes(176)
        body_full.collision = _model(0)
        body_full.children[-2].record = replace(body_full.children[-2].record, role=35)
        for m in range(5, 32):
            body_full.children.append(_node(1, 8, -1, m))
        ids_f = [b"mainpart"]
        for n in tree_full.root.walk():
            if n.record.uid:
                n.record.uid = len(ids_f).to_bytes(8, "little")
                ids_f.append(n.record.uid)
        modl_f = bytearray(16 + 96 * len(ids_f))
        struct.pack_into("<3I", modl_f, 0, len(ids_f), 0, len(modl_f))
        for i, uid in enumerate(ids_f):
            struct.pack_into("<8sII", modl_f, 16 + 96 * i + 64, uid, 0, len(modl_f))
        with self.assertRaisesRegex(ValueError, "limit"):
            allocate(tree_full.encode(), bytes(modl_f), (c1,), b"seed")

    def test_option_b_root_reuse_and_mixed_invalid_controls(self):
        # Host 206 shape: max_slot=24, max_vis=31, 8-part hierarchical wing (1 reuse_owner=True + 7 False)
        # fits in 31 < 32 slots and 31 < 32 visible models; 25 + 7 or mixed 2-True rejects cleanly.
        tree, _ = _fixture()
        body = tree.root.children[0]
        for i in range(5, 25):
            body.children.append(_node(1, 36, i, i))
        for m in range(25, 32):
            body.children.append(_node(1, 8, -1, m))
        ids = [b"mainpart"]
        for n in tree.root.walk():
            if n.record.uid:
                n.record.uid = len(ids).to_bytes(8, "little")
                ids.append(n.record.uid)
        modl = bytearray(16 + 96 * len(ids))
        struct.pack_into("<3I", modl, 0, len(ids), 0, len(modl))
        for i, uid in enumerate(ids):
            struct.pack_into("<8sII", modl, 16 + 96 * i + 64, uid, 0, len(modl))
        data = tree.encode()

        root_g = replace(_GROUP, sections=("winga",), reuse_owner=True)
        child_gs = tuple(
            replace(_ARM, sections=(f"part{k}",), pivot=(0.1 * k, 0.0, -1.0), reuse_owner=False) for k in range(1, 8)
        )
        a = allocate(data, bytes(modl), (root_g, *child_gs), b"seed")
        Tree.decode(a.hierarchy)
        h = upvh.parse(a.hierarchy)
        self.assertEqual(max(r.slot for r in h.records), 31)
        self.assertEqual(max(r.model for r in h.records if r.type == 1), 31)
        self.assertEqual(a.sections["winga"], (3, 3))
        self.assertEqual([a.sections[f"part{k}"] for k in range(1, 8)], [(4 + k - 1, 3) for k in range(1, 8)])
        self.assertEqual(a.finish(a.hierarchy), a.hierarchy)
        # Verify tree_fields pops on the nested hinged owner + 7 hinged children.
        stray = [
            r.index
            for r, f in zip(h.records, upvh.tree_fields([r.raw for r in h.records]), strict=True)
            if upvh.read_tree_fields(r.raw) != f
        ]
        self.assertEqual(stray, [])

        # Mixed invalid reuse_owner (2 True + 1 False) rejects.
        bad_mixed = (root_g, replace(child_gs[0], reuse_owner=True), child_gs[1])
        with self.assertRaisesRegex(ValueError, "at most one"):
            allocate(data, bytes(modl), bad_mixed, b"seed")

        # 25 existing slots (0..25 -> max_slot=25) + 7 children = 32 >= 32 -> rejects.
        body.children.append(_node(1, 36, 25, 31))
        with self.assertRaisesRegex(ValueError, "limit"):
            allocate(tree.encode(), bytes(modl), (root_g, *child_gs), b"seed")

    def test_spoiler_parent_predicate_and_bumper_parented_role124_coexistence(self):
        # Shared predicate accepts only type-1 boot (role 5) and chassis (role 38).
        self.assertFalse(is_spoiler_parent(None))
        self.assertTrue(is_spoiler_parent(_node(1, 5, 1, 1).record))
        self.assertTrue(is_spoiler_parent(_node(1, 38, 0, 0).record))
        for bad_type, bad_role in ((1, 36), (1, 0), (1, 124), (4, 38), (3, 5)):
            self.assertFalse(is_spoiler_parent(_node(bad_type, bad_role, 1, 1).record))

        # Donor with role-124 parented under rear bumper (role 36, hosts 163/244/265) or role 0 (host 181):
        # native_spoiler_record agrees with _spoiler that role 124 is ineligible, while structural owners
        # (role 5 boot and role 38 chassis) allocate cleanly leaving role 124 stationary and remapped.
        for parent_role in (36, 0):
            with self.subTest(parent_role=parent_role):
                tree, _ = _fixture()
                chassis = tree.root.children[0]
                chassis.entries["bodies"] = bytes(176)
                chassis.collision = _model(0)
                boot = chassis.children[-2]
                boot.record = replace(boot.record, role=5)
                boot.entries["hinges"] = bytes(48)
                holder = chassis.children[-1]
                holder.record = replace(holder.record, role=parent_role)
                spoiler = _node(1, 124, 5, 5, bodies=bytes(176))
                spoiler.collision = _model(3)
                holder.children.append(spoiler)
                ids = [b"mainpart"]
                for n in tree.root.walk():
                    if n.record.uid:
                        n.record.uid = len(ids).to_bytes(8, "little")
                        ids.append(n.record.uid)
                modl = bytearray(16 + 96 * len(ids))
                struct.pack_into("<3I", modl, 0, len(ids), 0, len(modl))
                for i, uid in enumerate(ids):
                    struct.pack_into("<8sII", modl, 16 + 96 * i + 64, uid, 0, len(modl))
                data = tree.encode()

                h = upvh.parse(data)
                anim = pa.read(data)
                self.assertIsNone(native_spoiler_record(h, anim))
                with self.assertRaisesRegex(ValueError, "unsupported spoiler parent"):
                    allocate(data, bytes(modl), (_GROUP,), b"seed")

                # Structural chassis (38) and boot (5) allocations both succeed and preserve stationary role 124.
                for role, exp_owner in ((38, (0, 0)), (5, (3, 3))):
                    grp = replace(_GROUP, owner_role=role, reuse_owner=False)
                    alloc = allocate(data, bytes(modl), (grp,), b"seed")
                    self.assertEqual(alloc.owner, exp_owner)
                    self.assertEqual(alloc.reserved_owners, frozenset())
                    h_after = upvh.parse(alloc.finish(alloc.hierarchy))
                    r124 = [r for r in h_after.records if r.type == 1 and r.role == 124]
                    self.assertEqual(len(r124), 1)
                    self.assertNotIn(r124[0].index, pa.read(alloc.hierarchy).bindings)
                    self.assertEqual(h_after.records[upvh.parents(h_after)[r124[0].index]].role, parent_role)
                    self.assertEqual((r124[0].slot, r124[0].model), (int(alloc.moved[0, 5]), int(alloc.moved[1, 5])))
