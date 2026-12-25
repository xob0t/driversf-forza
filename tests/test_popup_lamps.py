"""Pop-up / hidden headlamps (#122): tracks, role-37 panel allocation, hinge preservation and lamp binding."""

import math
import struct
import unittest
from dataclasses import replace

import numpy as np
from tests import test_active_aero, test_panel_animation
from tests.test_upvh_writer import _model, _node, _tree

from dsfforza.convert import active_aero as aero
from dsfforza.convert import lights
from dsfforza.convert.damage import independent
from dsfforza.convert.damage.host import host_panels
from dsfforza.convert.damage.plan import DamagePlan
from dsfforza.convert.dsf_common import Placement
from dsfforza.formats import carbin, upvh
from dsfforza.formats import forza_animation as fa
from dsfforza.formats import forza_gr2 as gr2
from dsfforza.formats import panel_animation as pa

POPUP_EVENTS = b"""<CarAnimationEvents><Part Name="headlight" DefaultState="Closed">
<State Name="Closed"><Trigger Target="Open" AnimationName="lightsdown_to_lightsup" Duration="1.000000">
<Condition InputType="Headlight" Operator="GreaterOrEqual" Value="0.1"/></Trigger></State>
<State Name="Open"><Trigger Target="Closed" AnimationName="lightsup_to_lightsdown" Duration="1.000000">
<Condition InputType="Headlight" Operator="LessOrEqual" Value="0.9"/></Trigger></State>
</Part></CarAnimationEvents>"""

PLACE = Placement(-0.5, 0.25)


def _popup_source(*, duration: float = 3.333333, start_offset: float = 0.0, angle_rad: float = math.pi / 3):
    """Two pop-up headlamp pods (left/right) with configurable start residual and opening angle."""
    left_pivot = np.eye(4)
    left_pivot[:3, 3] = (-0.6, 0.5, -1.5)
    right_pivot = np.eye(4)
    right_pivot[:3, 3] = (0.6, 0.5, -1.5)
    bones = [
        gr2.Bone("headlight", -1, np.eye(4), np.eye(4)),
        gr2.Bone("hinge_L", 0, left_pivot, np.linalg.inv(left_pivot)),
        gr2.Bone("headlightL_LOD0", 1, np.eye(4), np.linalg.inv(left_pivot)),
        gr2.Bone("hinge_R", 0, right_pivot, np.linalg.inv(right_pivot)),
        gr2.Bone("headlightR_LOD0", 3, np.eye(4), np.linalg.inv(right_pivot)),
    ]
    model = gr2.Model(
        "headlight",
        bones,
        {
            "headlightL_LOD0": "headlight|hinge_L|headlightL_LOD0",
            "headlightR_LOD0": "headlight|hinge_R|headlightR_LOD0",
        },
        np.eye(4),
    )
    knots = np.array([0.0, 0.0, 1.66])
    s0 = math.sin(start_offset * 0.5)
    c0 = math.cos(start_offset * 0.5)
    s1 = math.sin(angle_rad * 0.5)
    c1 = math.cos(angle_rad * 0.5)
    rot_curve = gr2.Curve(8, knots, np.array([[s0, 0, 0, c0], [s0, 0, 0, c0], [s1, 0, 0, c1]]))
    scale = test_active_aero.constant(np.eye(3).ravel())
    ident = test_active_aero.constant([0, 0, 0, 1])
    zero = test_active_aero.constant([0, 0, 0])
    tracks = {
        "headlight": gr2.Track(ident, zero, scale),
        "hinge_L": gr2.Track(rot_curve, test_active_aero.constant([-0.6, 0.5, -1.5]), scale),
        "headlightL_LOD0": gr2.Track(ident, zero, scale),
        "hinge_R": gr2.Track(rot_curve, test_active_aero.constant([0.6, 0.5, -1.5]), scale),
        "headlightR_LOD0": gr2.Track(ident, zero, scale),
    }
    animation = gr2.Animation(duration, 1 / 60, {"headlight": tracks}, model.basis)
    clips = [
        fa.Clip("lightsdown_to_lightsup", "headlight", 0.0, 1.66, True),
        fa.Clip("lightsup_to_lightsdown", "headlight", 1.66, 3.33, True),
    ]
    return fa.Source(clips, fa.read_events(POPUP_EVENTS), {"headlight": model}, animation)


def _front_fixture(*, with_spoiler: bool = False, with_variants: bool = False):
    """Synthetic UPVH+MODL with role 37 (slot -1), later gauge (role 185) and bumper."""
    tree = _tree()
    body = tree.root.children[0]
    front = _node(1, 37, -1, 3, bodies=bytes(176))
    front.collision = _model(1)
    body.children.append(front)
    next_slot, next_model = 3, 4
    if with_variants:
        # Two variant headlight records sharing one model index (like hosts 210, 211, 217).
        v0 = _node(1, 50, next_slot, next_model, bodies=bytes(176))
        v0.collision = _model(2)
        v1 = _node(1, 50, next_slot + 1, next_model, bodies=bytes(176))
        v1.collision = _model(3)
        raw0 = bytearray(v0.record.raw)
        struct.pack_into("<H", raw0, 0x32, 0xFFFE)
        v0.record = replace(v0.record, raw=bytes(raw0))
        raw1 = bytearray(v1.record.raw)
        struct.pack_into("<H", raw1, 0x32, 0x0001)
        v1.record = replace(v1.record, raw=bytes(raw1))
        body.children.extend((v0, v1))
        next_slot += 2
        next_model += 1
    if with_spoiler:
        spoiler = _node(1, 124, next_slot, next_model, bodies=bytes(176))
        spoiler.collision = _model(4)
        body.children.append(spoiler)
        next_slot += 1
        next_model += 1
    # Later gauge with its own hinge index that MUST NOT shift when pop-up hinges are added.
    gauge = _node(1, 185, next_slot, next_model, hinges=b"g" * 48)
    body.children.append(gauge)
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


def _lamp_section(name: str, mat: str, centre: tuple[float, float, float]) -> carbin.Section:
    x, y, z = centre
    s = carbin.Section(name, (0,) * 3, (0,) * 3, (1,) * 3)
    s.lod_vertices = [
        carbin.Vertex((x - 0.05, y, z), (0, 0), (0, 0), (0, 0, -1)),
        carbin.Vertex((x + 0.05, y, z), (0, 0), (0, 0), (0, 0, -1)),
        carbin.Vertex((x, y + 0.05, z), (0, 0), (0, 0), (0, 0, -1)),
    ]
    s.subsections = [carbin.SubSection(mat, 1, 4, (), [0, 1, 2])]
    return s


class TestPopupLamps(unittest.TestCase):
    def test_panel_animation_accepts_popup_kind_and_rejects_kind_5(self):
        track = replace(test_panel_animation.TRACK, kind=pa.POPUP_HEADLAMP, tail=b"\x00" * 6)
        data = pa.write(test_panel_animation.fixture(), pa.Animation((track,), {1: range(1)}))
        anim = pa.read(data)
        self.assertEqual(anim.tracks, (track,))
        self.assertEqual(anim.bindings, {1: range(1)})
        with self.assertRaises(ValueError):
            pa.write(test_panel_animation.fixture(), pa.Animation((replace(track, kind=5),), {}))

    def test_popup_groups_identity_rest_and_rx7_closing_duration(self):
        # RX-7 closing clip endtime (3.33 s) exceeds GR2 duration (3.266667 s), and
        # start sample has a small quantization residual (0.01 rad): t=0 must still
        # encode exact identity while t=1 matches GR2 open pose (including > 120 deg).
        src = _popup_source(duration=3.266667, start_offset=0.01, angle_rad=math.radians(126.0))
        tree, _ = _front_fixture()
        donor = tree.encode()
        body = [test_active_aero.section("headlightL"), test_active_aero.section("headlightR")]
        groups = aero.popup_groups(src, body, PLACE, donor)
        self.assertEqual(len(groups), 2)
        for group in groups:
            self.assertEqual(group.owner_role, 37)
            self.assertFalse(group.reuse_owner)
            (track,) = group.tracks
            self.assertEqual(track.kind, pa.POPUP_HEADLAMP)
            self.assertEqual(track.tail, b"\x00" * 6)
            self.assertEqual(len(track.translation), 121)
            self.assertEqual(track.pose(0.0), ((0.0, 0.0, 0.0), (0.0, 0.0, 0.0)))
            _disp, rv = track.pose(1.0)
            self.assertAlmostEqual(math.hypot(*rv), math.radians(126.0), places=5)

    def test_role37_allocation_preserves_hinges_and_shared_variants(self):
        tree, modl = _front_fixture(with_variants=True)
        data = tree.encode()
        h_before = upvh.parse(data)
        gauge_before = next(r for r in h_before.records if r.role == 185)
        track = replace(test_panel_animation.TRACK, kind=pa.POPUP_HEADLAMP, tail=b"\x00" * 6)
        groups = (
            independent.PanelGroup(("headlightL",), (0.6, 0.0, 1.75), (track,), owner_role=37, reuse_owner=False),
            independent.PanelGroup(("headlightR",), (-0.6, 0.0, 1.75), (track,), owner_role=37, reuse_owner=False),
        )
        alloc = independent.allocate(data, modl, groups, b"seed")
        h_after = upvh.parse(alloc.hierarchy)
        gauge_after = next(r for r in h_after.records if r.role == 185)
        # Existing gauge hinge index and row bytes are preserved verbatim.
        self.assertEqual(gauge_after.hinge, gauge_before.hinge)
        self.assertEqual(h_after.table("hinges")[gauge_after.hinge], b"g" * 48)
        # Variant pair kept its shared model index, shifted by +1 because both
        # animated role-37 pods share one bodyless visible model index (#932).
        variants = [r for r in h_after.records if r.role == 50]
        self.assertEqual(len(variants), 2)
        self.assertEqual(variants[0].model, variants[1].model)
        self.assertEqual(variants[0].model, 5)
        self.assertEqual(len({pair[1] for pair in alloc.groups}), 1)
        self.assertEqual(len({pair[0] for pair in alloc.groups}), 2)
        # Front structure (role 37) is NOT reserved so stationary front geometry still uses it.
        plan = object.__new__(DamagePlan)
        plan.independent = alloc
        plan.panels = host_panels(alloc.hierarchy, alloc.modl)
        self.assertEqual(len(plan.panels_with((37,))), 1)
        # Both children have active variant mask 0xFFFF and sit under role 37.
        par = upvh.parents(h_after)
        for pair in alloc.groups:
            (rec,) = [r for r in h_after.records if r.type == 1 and (r.slot, r.model) == pair]
            self.assertEqual(struct.unpack_from("<H", rec.raw, 0x32)[0], 0xFFFF)
            self.assertEqual(h_after.records[par[rec.index]].role, 37)

    def test_coexistence_with_active_aero_spoiler(self):
        tree, modl = _front_fixture(with_spoiler=True)
        data = tree.encode()
        wing_track = replace(test_panel_animation.TRACK, kind=1, tail=b"\x00" * 6)
        pop_track = replace(test_panel_animation.TRACK, kind=pa.POPUP_HEADLAMP, tail=b"\x00" * 6)
        groups = (
            independent.PanelGroup(("winga",), (0.0, 0.5, -1.8), (wing_track,), owner_role=124, reuse_owner=True),
            independent.PanelGroup(("headlightL",), (0.6, 0.0, 1.75), (pop_track,), owner_role=37, reuse_owner=False),
            independent.PanelGroup(("headlightR",), (-0.6, 0.0, 1.75), (pop_track,), owner_role=37, reuse_owner=False),
        )
        alloc = independent.allocate(data, modl, groups, b"seed")
        anim = pa.read(alloc.hierarchy)
        self.assertEqual([t.kind for t in anim.tracks], [1, pa.POPUP_HEADLAMP, pa.POPUP_HEADLAMP])
        self.assertEqual(len(anim.bindings), 3)
        xforms = aero.popup_open_transforms(alloc)
        self.assertEqual(set(xforms), {"headlightL", "headlightR"})

    def test_lamp_plan_splits_popup_from_bumper_and_uses_open_pose_and_0x01(self):
        # Stationary bumper oldhead sits < 0.2 m from moving headlightL oldhead:
        # popup_transforms must keep them separate, set popup headlamp to 0x01
        # (never 0x1D), and write its open-pose position to table_position.
        bumper = _lamp_section("bumperFa", "oldhead", (-0.55, 0.50, -1.65))
        pod = _lamp_section("headlightL", "oldhead", (-0.55, 0.55, -1.60))
        open_mat = np.eye(4)
        open_mat[1, 3] = 0.15  # lifts +15 cm in Y when open
        plan = lights.LampPlan.build(
            [bumper, pod],
            PLACE,
            0.0,
            fh1=True,
            popup_transforms={"headlightL": open_mat},
        )
        lamps = plan.drawn_lamps()
        self.assertEqual(len(lamps), 2)
        pop = next(l for l in lamps if l.popup)
        fixed = next(l for l in lamps if not l.popup)
        plan.set_daytime(lamps, lamps)
        self.assertEqual(pop.type, 0x01)
        self.assertEqual(fixed.type, 0x1D)
        self.assertAlmostEqual(pop.table_position[1] - pop.position[1], 0.15, places=6)
        self.assertEqual(fixed.table_position, fixed.position)

    def test_fixed_spoiler_unbind_after_popup_finish(self):
        # A fixed-wing pop-up car on a host with a stock spoiler track (e.g.
        # FER_F40_87 on host 225) unbinds role 124 without failing finish().
        tree, modl = _front_fixture(with_spoiler=True)
        spoiler_idx = next(r.index for r in upvh.parse(tree.encode()).records if r.role == 124)
        stock_track = replace(test_panel_animation.TRACK, kind=1, tail=b"\x00" * 6)
        data = pa.write(tree.encode(), pa.Animation((stock_track,), {spoiler_idx: range(1)}))
        pop_track = replace(test_panel_animation.TRACK, kind=pa.POPUP_HEADLAMP, tail=b"\x00" * 6)
        groups = (
            independent.PanelGroup(("headlightL",), (0.6, 0.0, 1.75), (pop_track,), owner_role=37, reuse_owner=False),
            independent.PanelGroup(("headlightR",), (-0.6, 0.0, 1.75), (pop_track,), owner_role=37, reuse_owner=False),
        )
        alloc = independent.allocate(data, modl, groups, b"seed")
        finished = alloc.finish(alloc.hierarchy)
        out = bytearray(finished)
        h_fin = upvh.parse(finished)
        spoiler_rec = next(r for r in h_fin.records if r.role == 124)
        self.assertEqual(spoiler_rec.raw[0x29], 1)
        # Unbinding fixed spoiler after finish leaves pop-up bindings intact.
        at = upvh.HEADER_SIZE + spoiler_rec.index * upvh.RECORD_SIZE + 0x28
        out[at : at + 2] = b"\xff\x00"
        anim = pa.read(bytes(out))
        self.assertEqual(len(anim.bindings), 2)
        for rng in anim.bindings.values():
            self.assertEqual([anim.tracks[i].kind for i in rng], [pa.POPUP_HEADLAMP])

    def test_popup_swap_pairs_general_rules_and_edge_cases(self):
        # Standard L/R down+up + extra plain headlightL/R (BMW 850CSi) + glass pairs (Starion).
        body = [
            _lamp_section("headlightL", "head_light", (-0.5, 0.35, -2.0)),
            _lamp_section("headlightR", "head_light", (0.5, 0.35, -2.0)),
            _lamp_section("headlightLdown", "body", (-0.5, 0.5, -1.9)),
            _lamp_section("headlightRdown", "body", (0.5, 0.5, -1.9)),
            _lamp_section("glassLHLdown", "detail_glass_clear", (-0.5, 0.4, -1.9)),
            _lamp_section("glassRHLdown", "detail_glass_clear", (0.5, 0.4, -1.9)),
        ]
        ups = [
            _lamp_section("headlightLUp", "head_light", (-0.5, 0.6, -1.9)),
            _lamp_section("headlightRUp", "head_light", (0.5, 0.6, -1.9)),
            _lamp_section("glassLHLup", "detail_glass_clear", (-0.5, 0.55, -1.9)),
            _lamp_section("glassRHLup", "detail_glass_clear", (0.5, 0.55, -1.9)),
        ]
        down_names, up_names = aero.popup_swap_pairs(body + ups, body)
        self.assertEqual(down_names, ("glassLHLdown", "glassRHLdown", "headlightLdown", "headlightRdown"))
        self.assertEqual(up_names, ("glassLHLup", "glassRHLup", "headlightLUp", "headlightRUp"))
        # Plain headlightL/R without down counterpart beside headlightLup/Rup (ALF Montreal) -> skipped.
        orphan_body = [_lamp_section("headlightL", "head_light", (-0.5, 0.35, -1.9))]
        orphan_up = [_lamp_section("headlightLup", "body", (-0.5, 0.25, -1.9))]
        self.assertEqual(aero.popup_swap_pairs(orphan_body + orphan_up, orphan_body), ((), ()))

    def test_popup_swap_allocation_defers_hidden_model_past_31_and_adds_zero_hinges(self):
        # Build a host with max_model == 30 (like host 175 for Daytona / Cougar):
        # DOWN (vmask 0xFFFF) must keep all visible models <= 31 (Driver.exe 0088CD89),
        # while UP (vmask 0x0000) is deferred to model 32 (< 64) with zero hinges added.
        tree, _ = _front_fixture()
        body = tree.root.children[0]
        # _front_fixture has models 0..4 (body=0, two template nodes 1..2, front=3, gauge=4).
        # Add 26 slot-less type-1 glass/panel nodes so max_model reaches 30.
        for m in range(5, 31):
            body.children.append(_node(1, 8, -1, m, bodies=bytes(176)))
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
        h_before = upvh.parse(data)
        self.assertEqual(max(r.model for r in h_before.records), 30)

        groups = aero.popup_swap_groups(("headlightLdown", "headlightRdown"), ("headlightLup", "headlightRup"), data)
        self.assertEqual(len(groups), 2)
        alloc = independent.allocate(data, bytes(modl), groups, b"seed")
        h_after = upvh.parse(alloc.hierarchy)
        # Zero new hinges added.
        self.assertEqual(h_after.counts["hinges"], h_before.counts["hinges"])
        # Every vmask != 0 type-1 record has model <= 31; UP (vmask == 0) has model == 32.
        vis_models = [r.model for r in h_after.records if r.type == 1 and struct.unpack_from("<H", r.raw, 0x32)[0] != 0]
        hid_models = [r.model for r in h_after.records if r.type == 1 and struct.unpack_from("<H", r.raw, 0x32)[0] == 0]
        self.assertEqual(max(vis_models), 31)
        self.assertEqual(hid_models, [32])
        # finish() succeeds for hinge-less POPUP_SWAP records.
        finished = alloc.finish(alloc.hierarchy)
        anim = pa.read(finished)
        self.assertEqual([t.kind for t in anim.tracks], [pa.POPUP_SWAP, pa.POPUP_SWAP])
        # popup_swap_sets recovers exact stowed/raised section sets.
        stowed, raised = aero.popup_swap_sets(alloc)
        self.assertEqual(stowed, frozenset({"headlightLdown", "headlightRdown"}))
        self.assertEqual(raised, frozenset({"headlightLup", "headlightRup"}))

    def test_role37_animated_pods_share_visible_model_and_enforce_32_limit(self):
        # Hosts 146/175 (CHE_CamaroSS_69, DOD_ChargerRT_69) reach max_vis_model == 30
        # before pop-up allocation. Sharing 1 bodyless visible model across L/R pods
        # keeps every visible model <= 31; max_vis_model == 31 must reject rather than
        # placing a visible pod at model 32 (invisible under 0088CD89 / 008E63E0, #932).
        def build_host(max_model: int):
            tree, _ = _front_fixture()
            body = tree.root.children[0]
            for m in range(5, max_model + 1):
                body.children.append(_node(1, 8, -1, m, bodies=bytes(176)))
            ids = [b"mainpart"]
            for n in tree.root.walk():
                if n.record.uid:
                    n.record.uid = len(ids).to_bytes(8, "little")
                    ids.append(n.record.uid)
            modl = bytearray(16 + 96 * len(ids))
            struct.pack_into("<3I", modl, 0, len(ids), 0, len(modl))
            for i, uid in enumerate(ids):
                struct.pack_into("<8sII", modl, 16 + 96 * i + 64, uid, 0, len(modl))
            return tree.encode(), bytes(modl)

        track = replace(test_panel_animation.TRACK, kind=pa.POPUP_HEADLAMP, tail=b"\x00" * 6)
        groups = (
            independent.PanelGroup(("headlightL",), (0.6, 0.0, 1.75), (track,), owner_role=37, reuse_owner=False),
            independent.PanelGroup(("headlightR",), (-0.6, 0.0, 1.75), (track,), owner_role=37, reuse_owner=False),
        )
        data30, modl30 = build_host(30)
        alloc = independent.allocate(data30, modl30, groups, b"seed")
        h = upvh.parse(alloc.hierarchy)
        vis_models = [r.model for r in h.records if r.type == 1 and upvh.read_variant_mask(r.raw) != 0]
        self.assertEqual(max(vis_models), 31)
        self.assertEqual(alloc.sections["headlightL"][1], alloc.sections["headlightR"][1])
        self.assertNotEqual(alloc.sections["headlightL"][0], alloc.sections["headlightR"][0])

        data31, modl31 = build_host(31)
        with self.assertRaisesRegex(ValueError, "limit"):
            independent.allocate(data31, modl31, groups, b"seed")

    def test_lamp_plan_popup_swap_suppresses_stowed_and_handles_cover_only(self):
        # 1. Standard pod swap: stowed down head_light suppressed, raised up head_light stays 0x01,
        #    fixed bumper head_light remains 0x1D.
        bumper = _lamp_section("bumperFa", "head_light", (-0.55, 0.35, -1.95))
        down = _lamp_section("headlightLdown", "head_light", (-0.55, 0.48, -1.85))
        up = _lamp_section("headlightLup", "head_light", (-0.55, 0.62, -1.85))
        plan = lights.LampPlan.build(
            [bumper, down, up],
            PLACE,
            0.0,
            fh1=False,
            popup_stowed=frozenset({"headlightLdown"}),
            popup_raised=frozenset({"headlightLup"}),
        )
        lamps = plan.drawn_lamps()
        self.assertEqual(len(lamps), 2)
        self.assertIsNone(plan.emit_light_map(down.subsections[0]))
        plan.set_daytime(lamps, lamps)
        pop = next(l for l in lamps if l.popup)
        fixed = next(l for l in lamps if not l.popup)
        self.assertEqual(pop.type, 0x01)
        self.assertEqual(fixed.type, 0x1D)

        # 2. Cover-only hideaway swap (CHE_CamaroZ28_69): fixed bulbs in body behind moving doors
        #    stay 0x01 so they never glow behind closed doors in daytime.
        body_bulb = _lamp_section("body", "head_light", (-0.6, 0.45, -2.1))
        door_down = _lamp_section("headlightLdown", "body", (-0.6, 0.45, -2.2))
        door_up = _lamp_section("headlightLup", "matte_colors", (-0.5, 0.45, -2.13))
        plan2 = lights.LampPlan.build(
            [body_bulb, door_down, door_up],
            PLACE,
            0.0,
            fh1=False,
            popup_stowed=frozenset({"headlightLdown"}),
            popup_raised=frozenset({"headlightLup"}),
        )
        lamps2 = plan2.drawn_lamps()
        self.assertEqual(len(lamps2), 1)
        plan2.set_daytime(lamps2, lamps2)
        self.assertEqual(lamps2[0].type, 0x01)


if __name__ == "__main__":
    unittest.main()
