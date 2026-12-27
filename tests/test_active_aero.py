"""Active-aero rear wings: native/trackless controllers, multi-arm linkages, 3D rotations and air brakes."""

import math
import struct
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import numpy as np
from tests import test_dlc, test_panel_animation
from tools.re import active_aero as audit

from dsfforza.build import port_car
from dsfforza.convert import active_aero as aero
from dsfforza.convert.damage import independent as ind
from dsfforza.convert.dsf_common import Placement
from dsfforza.formats import carbin, upvh, vehicle_mesh
from dsfforza.formats import forza_animation as fa
from dsfforza.formats import forza_gr2 as gr2
from dsfforza.formats import panel_animation as pa
from dsfforza.formats.upvh_writer import Tree

EVENTS = b"""<CarAnimationEvents><Part Name="RearWing" DefaultState="rest">
<State Name="up"><Trigger Target="rest" AnimationName="down" Duration="1">
<Condition InputType="SpeedMPH" Operator="StrictlyLess"/></Trigger></State>
<State Name="rest"><Trigger Target="up" AnimationName="raise" Duration="1">
<Condition InputType="SpeedMPH" Operator="GreaterOrEqual"/></Trigger></State>
</Part></CarAnimationEvents>"""

STAGED_EVENTS = b"""<CarAnimationEvents><Part Name="RearWing" DefaultState="rest">
<State Name="rest"><Trigger Target="up" AnimationName="raise" Duration="1.0">
<Condition InputType="SpeedMPH" Operator="GreaterOrEqual"/></Trigger></State>
<State Name="up">
<Trigger Target="rest" AnimationName="down" Duration="1.0">
<Condition InputType="SpeedMPH" Operator="StrictlyLess"/></Trigger>
<Trigger Target="brake" AnimationName="airbrake" Duration="0.4">
<Condition InputType="SpeedMPH" Operator="GreaterOrEqual"/>
<Condition InputType="BrakeInput" Operator="GreaterOrEqual"/></Trigger>
</State>
<State Name="brake">
<Trigger Target="up" AnimationName="release" Duration="0.4">
<Condition InputType="BrakeInput" Operator="StrictlyLess"/></Trigger>
</State>
</Part></CarAnimationEvents>"""

AIRBRAKE_EVENTS = b"""<CarAnimationEvents><Part Name="RearWing" DefaultState="rest">
<State Name="rest"><Trigger Target="brake" AnimationName="airbrake" Duration="0.5">
<Condition InputType="SpeedMPH" Operator="GreaterOrEqual"/>
<Condition InputType="BrakeInput" Operator="GreaterOrEqual"/></Trigger></State>
<State Name="brake">
<Trigger Target="rest" AnimationName="release" Duration="0.5">
<Condition InputType="BrakeInput" Operator="StrictlyLess"/></Trigger>
<Trigger Target="rest" AnimationName="release" Duration="0.5">
<Condition InputType="SpeedMPH" Operator="StrictlyLess"/></Trigger>
</State>
</Part></CarAnimationEvents>"""

PLACE = Placement(-0.5, 0.25)


def section(name, pts=None):
    s = carbin.Section(name, (0,) * 3, (0,) * 3, (1,) * 3)
    verts = pts if pts is not None else [(x, 0, 0) for x in range(3)]
    s.lod_vertices = [carbin.Vertex(p, (0, 0), (0, 0), (0, 1, 0)) for p in verts]
    s.subsections = [carbin.SubSection("paint", lod, 4, (), [0, 1, 2]) for lod in (1, 4)]
    return s


def donor(*tracks):
    data = bytearray(test_panel_animation.fixture())
    # Record 0: chassis (type 1, role 38, subtree=2) parenting record 1 (type 1, role 124).
    struct.pack_into("<HH", data, 0x68, 1, 38)
    struct.pack_into("<H", data, 0x74, 2)
    struct.pack_into("<h", data, 0x7C, -1)
    struct.pack_into("<HH", data, 0xB8, 1, 124)
    struct.pack_into("<H", data, 0xC4, 1)
    struct.pack_into("<h", data, 0xCC, 0 if tracks else -1)
    return pa.write(data, pa.Animation(tracks, {1: range(len(tracks))} if tracks else {}))


def constant(value):
    return gr2.Curve(3, np.zeros(1), np.array([value]))


def linkage():
    pivot = np.eye(4)
    pivot[:3, 3] = (0, 1, 2)
    inv = np.linalg.inv(pivot)
    bones = [gr2.Bone("hinge", -1, pivot, inv), gr2.Bone("wing_LOD0", 0, np.eye(4), inv)]
    model = gr2.Model("hinge", bones, {"wing_LOD0": "hinge|wing_LOD0"}, np.eye(4))
    # Quadratic ease-in over two source seconds plus rotation about the parent.
    position = gr2.Curve(18, np.array([0, 0, 2]), np.array([[0, 1, 2], [0, 1, 2], [0, 2, 3]]))
    identity = [0, 0, 0, 1]
    rotation = gr2.Curve(8, position.knots, np.array([identity, identity, [0.5, 0, 0, math.sqrt(0.75)]]))
    scale = constant(np.eye(3).ravel())
    tracks = {
        "hinge": gr2.Track(rotation, position, scale),
        "wing_LOD0": gr2.Track(constant(identity), constant([0, 0, 0]), scale),
    }
    animation = gr2.Animation(4, 1 / 60, {"hinge": tracks}, model.basis)
    clips = [fa.Clip("down", "hinge", 2, 4, True), fa.Clip("raise", "hinge", 0, 2, True)]
    return fa.Source(clips, fa.read_events(EVENTS), {"hinge": model}, animation)


class TestAero(unittest.TestCase):
    def test_audit_counts_indexed_pairs_and_rejects_split_triangles(self):
        mesh = vehicle_mesh.Mesh()
        elem = vehicle_mesh.VertexElement(9, 4, 2, 0, 0)
        skin = bytes([0, 0, 0, 0]) + bytes([7, 9, 0, 0]) * 3
        mesh.vertex_buffers[b"v"] = vehicle_mesh.VertexBuffer(b"v", 4, 4, [elem], skin)
        mesh.index_buffers[b"i"] = struct.pack("<6H", 0, 0, 0, 1, 2, 3)
        mesh.submodels.append(vehicle_mesh.SubModel(b"s", b"m", b"v", 0, b"i", 0, 6))
        mesh.parts.append(vehicle_mesh.Part(b"p", (), [vehicle_mesh.Lod(4, [0], [])], 0))
        assert audit._bound(mesh, 0, [7, 9]) == {4: 1}
        assert audit._bound(mesh, 0, [7, 0]) == {4: 0}
        mesh.index_buffers[b"i"] = struct.pack("<6H", 0, 0, 0, 0, 2, 3)
        with self.assertRaisesRegex(ValueError, "mixed animation binding"):
            audit._bound(mesh, 0, [7, 9])

    def test_transverse_hinge_and_native_clock(self):
        source = linkage()
        data = donor(test_panel_animation.TRACK)
        (group,) = aero.groups(source, [section("deck"), section("Wing")], PLACE, data)
        assert group.sections == ("Wing",)
        assert group.pivot == (0, 0.5, -1.75)
        (track,) = pa.read(pa.write(data, pa.Animation(group.tracks, {0: range(1)}))).tracks
        assert track.tail == b"opaque" and track.kind == 1 and len(track.translation) == 121
        np.testing.assert_allclose(track.pose(0.5)[0], [0, 0.25, -0.25])
        np.testing.assert_allclose(track.pose(1), [[0, 1, -1], [-math.pi / 3, 0, 0]], rtol=1e-6)

    def test_multi_arm_rotary_linkage_and_trackless_host(self):
        source = linkage()
        model = source.models["hinge"]
        # Pure rotary arm under hinge (constant position, varying orientation) + undrawn LOD0-only mesh.
        arm = np.eye(4)
        arm[2, 3] = 1
        inv = np.linalg.inv(model.world()["hinge"] @ arm)
        model.bones.extend(
            [
                gr2.Bone("arm_bone", 0, arm, inv),
                gr2.Bone("arm_LOD0", 2, np.eye(4), inv),
                gr2.Bone("lod0only_LOD0", 0, np.eye(4), model.bones[0].inverse_world),
            ]
        )
        model.meshes["arm_LOD0"] = "hinge|arm_bone|arm_LOD0"
        model.meshes["lod0only_LOD0"] = "hinge|lod0only_LOD0"
        tracks = source.animation.groups["hinge"]
        identity = [0, 0, 0, 1]
        arm_rot = gr2.Curve(
            8, np.array([0, 0, 2]), np.array([identity, identity, [0, 0, math.sin(0.2), math.cos(0.2)]])
        )
        tracks["arm_bone"] = replace(tracks["wing_LOD0"], orientation=arm_rot, position=constant([0, 0, 1]))
        tracks["arm_LOD0"] = tracks["wing_LOD0"]
        tracks["lod0only_LOD0"] = tracks["wing_LOD0"]
        body = [section("wing"), section("arm")]
        # Trackless donor derives timing from Forza Trigger/@Duration (1 s -> 120 ticks) and zero padding.
        groups = aero.groups(source, body, PLACE, donor())
        assert [g.sections for g in groups] == [("wing",), ("arm",)]
        for group in groups:
            (track,) = group.tracks
            assert track.kind == 1 and track.tail == b"\x00" * 6 and len(track.translation) == 121
        # Verify 3D rotation round-trip on the arm via Driver.exe 00514150 Rodrigues formula.
        arm_group = groups[1]
        M1 = source.sample(source.clips[1], 1.0)["arm_LOD0"]
        _disp, rv = arm_group.tracks[0].pose(1.0)
        R_dsf = audit._rotation_matrix(rv)
        A = np.diag((-1.0, 1.0, -1.0))
        np.testing.assert_allclose(R_dsf, A @ M1[:3, :3] @ A, atol=1e-6)
        # Native donor preserves its own speed timing/tail on all arms.
        native_groups = aero.groups(source, body, PLACE, donor(test_panel_animation.TRACK))
        assert all(g.tracks[0].tail == b"opaque" for g in native_groups)

    def test_staged_speed_and_airbrake_and_pure_airbrake(self):
        source = linkage()
        source.clips.extend([fa.Clip("airbrake", "hinge", 2, 3, True), fa.Clip("release", "hinge", 3, 4, True)])
        source.events = fa.read_events(STAGED_EVENTS)
        speed = test_panel_animation.TRACK
        # Donor has speed (1 s, opaque) but no air brake -> brake uses XML 0.4 s (48 ticks, zero tail).
        (group,) = aero.groups(source, [section("wing")], PLACE, donor(speed))
        assert [t.kind for t in group.tracks] == [1, 0]
        assert len(group.tracks[0].translation) == 121 and group.tracks[0].tail == b"opaque"
        assert len(group.tracks[1].translation) == 49 and group.tracks[1].tail == b"\x00" * 6
        # Donor with both speed and air brake preserves both timings.
        brake = replace(speed, kind=0, tail=b"brktal")
        (group2,) = aero.groups(source, [section("wing")], PLACE, donor(speed, brake))
        assert [t.tail for t in group2.tracks] == [b"opaque", b"brktal"]
        # Pure speed-gated air-brake (SLR / Ultimate Aero) emits kind 0 only.
        source.events = fa.read_events(AIRBRAKE_EVENTS)
        (ab_group,) = aero.groups(source, [section("wing")], PLACE, donor())
        assert [t.kind for t in ab_group.tracks] == [0]
        assert len(ab_group.tracks[0].translation) == 61 and ab_group.tracks[0].tail == b"\x00" * 6

    def test_rotvec_3d_and_near_pi_continuity(self):
        # Pure 180-degree rotation about a YZ axis and continuous branch selection across pi.
        u = np.array([0.0, 0.6, 0.8])
        R_pi = 2.0 * np.outer(u, u) - np.eye(3)
        M = np.eye(4)
        M[:3, :3] = R_pi
        rv = aero._rotvec(M)
        assert rv is not None
        A = np.diag((-1.0, 1.0, -1.0))
        np.testing.assert_allclose(audit._rotation_matrix(tuple(rv)), A @ R_pi @ A, atol=1e-6)
        # Antipodal branch alignment keeps consecutive vectors near pi on the same side
        # without ever drifting past 2*pi across repeated near-pi keys.
        prev = np.array([0.0, 0.6, -0.8]) * 3.14
        for _ in range(5):
            cur = -np.array([0.0, 0.6, -0.8]) * 3.141
            prev = aero._align_rotvec(prev, cur)
            assert float(np.linalg.norm(prev)) < math.pi + 0.01
        # Near-pi rotation (pi - 1e-3) stays accurate to 1e-6 via Shepperd's method.
        R_near = audit._rotation_matrix(tuple(u * (math.pi - 1e-3)))
        M_near = np.eye(4)
        M_near[:3, :3] = A @ R_near @ A
        rv_near = aero._rotvec(M_near)
        assert rv_near is not None
        np.testing.assert_allclose(audit._rotation_matrix(tuple(rv_near)), R_near, atol=1e-6)
        assert aero._rotvec(np.diag([1, 2, 1, 1])) is None
        assert aero._rotvec(np.diag([-1, 1, 1, 1])) is None

    def test_incompatible_controllers(self):
        source = linkage()
        speed = test_panel_animation.TRACK
        body = [section("wing")]
        # Unrelated track kind (e.g. throttle vent kind 3) on the spoiler rejects.
        assert not aero.groups(source, body, PLACE, donor(replace(speed, kind=3)))
        # Ambiguous duplicate section names in body reject.
        assert not aero.groups(source, body * 2, PLACE, donor(speed))
        for events in (EVENTS.replace(b"SpeedMPH", b"ThrottleInput"), EVENTS.replace(b"RearWing", b"EngineVent")):
            source.events = fa.read_events(events)
            assert not aero.opening(source)
        source.events = fa.read_events(EVENTS)
        source.clips[0] = replace(source.clips[0], name="raise")
        assert not aero.opening(source)

    def test_optional_dlc_members(self):
        attrs = b'<Car><Animations><Animation inrace="true" rootbone="wing"/></Animations></Car>'
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            attribs = folder / "CarAttribs.xml"
            attribs.write_bytes(attrs)
            members = {
                "media/cars/X/CarAttribs.xml": attrs,
                "media/cars/X/CarAnimationEvents.XML": EVENTS,
                "media/cars/X/CAR_Skeleton_LOD05.gr2": b"skeleton",
                "media/cars/other/CAR_Skeleton_LOD05.gr2": b"other",
                "media/cars/X/car_animations_lod05.gr2": b"motion",
            }

            def package(name):
                file = folder / name
                file.write_bytes(test_dlc._live({"a.zip": test_dlc._zip(members)}, name))
                return port_car.Source("FM4", "pack", "a.zip::media/cars/X/", 0, 0, "car", "", str(file))

            source = package("first")
            with patch.object(fa, "read", side_effect=lambda *args: args):
                expected = (attrs, EVENTS, b"skeleton", b"motion")
                with port_car._shared_car_zip(source):
                    assert port_car.extract_animation(source, folder) == expected
                with patch.object(port_car, "open_car_zip", side_effect=AssertionError):
                    assert port_car.extract_animation(source, folder) == expected
                (folder / "animation/car_skeleton_lod05.gr2").unlink()
                assert port_car.extract_animation(source, folder) == expected
                del members["media/cars/X/CAR_Skeleton_LOD05.gr2"]
                assert port_car.extract_animation(package("second"), folder) is None
                members["media/cars/X/CAR_Skeleton_LOD05.gr2"] = b"new"
                assert port_car.extract_animation(package("third"), folder)[2] == b"new"
            messages = []
            assert port_car.extract_animation(package("malformed"), folder, messages.append) is None
            assert "Skipping optional wing" in messages[0]
            members["media/cars/X/CarAttribs.xml"] = b"<broken"
            assert port_car.extract_animation(package("broken"), folder, messages.append) is None
            assert len(messages) == 2
            with patch.object(port_car, "open_car_zip", side_effect=AssertionError):
                for data in (b"<Car/>", attrs.replace(b"true", b"false"), attrs.replace(b"wing", b"door")):
                    attribs.write_bytes(data)
                    assert port_car.extract_animation(source, folder) is None

    def test_native_non124_aero_owner_and_multi_124_rejection(self):
        from tests.test_independent_panels import _fixture
        from tests.test_upvh_writer import _model, _node

        source = linkage()
        source.clips = [fa.Clip("airbrake", "hinge", 0, 2, True), fa.Clip("release", "hinge", 2, 4, True)]
        source.events = fa.read_events(AIRBRAKE_EVENTS)

        # Host 224 shape: no role-124 record, unique role-0 record bound to kind 0 with own slot/body/hinge/collision.
        tree, modl = _fixture()
        body_node = tree.root.children[0]
        flap = body_node.children[-2]
        flap.record = replace(flap.record, role=0)
        flap.entries["hinges"] = bytes(48)
        raw_tree = tree.encode()
        brake = replace(test_panel_animation.TRACK, kind=0, tail=b"f1tail")
        data_224 = pa.write(raw_tree, pa.Animation((brake,), {6: range(1)}))

        (group,) = aero.groups(source, [section("wing")], PLACE, data_224)
        assert group.owner_role == 124 and group.reuse_owner
        assert len(group.tracks) == 1 and group.tracks[0].kind == 0 and group.tracks[0].tail == b"f1tail"
        alloc = ind.allocate(data_224, modl, (group,), b"seed")
        assert alloc.owner == (3, 3) and alloc.modl == modl
        assert alloc.finish(alloc.hierarchy) == alloc.hierarchy

        # Multiple role-124 records (host 217 shape) must be rejected without falling back to role 5/38.
        tree_217, _ = _fixture()
        second = _node(1, 124, 5, 5, bodies=bytes(176))
        second.collision = _model(3)
        second.record.uid = (99).to_bytes(8, "little")
        tree_217.root.children[0].children.append(second)
        assert not aero.groups(source, [section("wing")], PLACE, tree_217.encode())

        # Multiple non-124 kind-0/1 aero records on a no-124 host must also be rejected.
        data_ambig = pa.write(raw_tree, pa.Animation((brake, brake), {6: range(1), 7: range(1, 2)}))
        assert not aero.groups(source, [section("wing")], PLACE, data_ambig)

    def test_no124_structural_mount_choice_boot_vs_chassis(self):
        from tests.test_independent_panels import _fixture
        from tests.test_upvh_writer import _model

        source = linkage()
        # No-124 donor with a unique role-5 boot and chassis collision body (re-role the fixture's role-124 leaf to role 5).
        tree, modl = _fixture()
        chassis = tree.root.children[0]
        chassis.entries["bodies"] = bytes(176)
        chassis.collision = _model(0)
        boot = chassis.children[-2]
        boot.record = replace(boot.record, role=5)
        boot.entries["hinges"] = bytes(48)
        data_with_boot = tree.encode()

        wing_pts = [(0.0, 0.80, 1.90), (0.10, 0.80, 1.90), (0.0, 0.80, 2.00)]
        near_pts = [(0.0, 0.79, 1.90), (0.10, 0.79, 1.90), (0.0, 0.79, 2.00)]  # 1 cm <= MOUNT_TOUCH (2 cm)
        far_pts = [(0.0, 0.50, 1.50), (0.10, 0.50, 1.50), (0.0, 0.50, 1.60)]

        # Wing contacts trunk within 2 cm -> mounts under role 5 (boot), reuse_owner=False.
        body_trunk = [section("wing", wing_pts), section("trunk", near_pts), section("body", far_pts)]
        (g_boot,) = aero.groups(source, body_trunk, PLACE, data_with_boot)
        assert g_boot.owner_role == 5 and not g_boot.reuse_owner
        a_boot = ind.allocate(data_with_boot, modl, (g_boot,), b"seed")
        assert a_boot.owner == (3, 3) and a_boot.sections == {"wing": (4, 3)}
        assert a_boot.finish(a_boot.hierarchy) == a_boot.hierarchy

        # Wing contacts body (not trunk) -> mounts under role 38 (chassis), reuse_owner=False.
        body_chassis = [section("wing", wing_pts), section("trunk", far_pts), section("body", near_pts)]
        (g_body,) = aero.groups(source, body_chassis, PLACE, data_with_boot)
        assert g_body.owner_role == 38 and not g_body.reuse_owner
        a_body = ind.allocate(data_with_boot, modl, (g_body,), b"seed")
        assert a_body.owner == (0, 0) and a_body.sections == {"wing": (5, 5)}
        assert a_body.finish(a_body.hierarchy) == a_body.hierarchy

        # Donor with no role-5 boot falls back cleanly to role 38 even when wing contacts trunk.
        boot.record = replace(boot.record, role=35)
        data_no_boot = tree.encode()
        (g_fb,) = aero.groups(source, body_trunk, PLACE, data_no_boot)
        assert g_fb.owner_role == 38 and not g_fb.reuse_owner

        # Donor whose role-5 boot has a kind-2 animation (tow ramp 289) falls back to role 38.
        boot.record = replace(boot.record, role=5)
        ramp = replace(test_panel_animation.TRACK, kind=2)
        data_ramp = pa.write(tree.encode(), pa.Animation((ramp,), {6: range(1)}))
        (g_ramp,) = aero.groups(source, body_trunk, PLACE, data_ramp)
        assert g_ramp.owner_role == 38 and not g_ramp.reuse_owner

    @staticmethod
    def _bumper_spoiler_donor(*, with_light: bool = False, dup_role124: bool = False):
        from tests.test_independent_panels import _fixture
        from tests.test_upvh_writer import _model, _node

        tree, _ = _fixture()
        chassis = tree.root.children[0]
        chassis.entries["bodies"] = bytes(176)
        chassis.collision = _model(0)
        boot = chassis.children[-2]
        boot.record = replace(boot.record, role=5)
        boot.entries["hinges"] = bytes(48)
        bumper = chassis.children[-1]
        # Host 163/244 shape: unique trackless role-124 spoiler parented under rear bumper (role 36).
        spoiler = _node(1, 124, 5, 5, bodies=bytes(176))
        spoiler.collision = _model(3)
        if with_light:
            spoiler.children.append(_node(17, 0, lights=bytes(64)))
        bumper.children.append(spoiler)
        if dup_role124:
            extra = _node(1, 124, 6, 6, bodies=bytes(176))
            extra.collision = _model(4)
            chassis.children.append(extra)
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

    def test_bumper_parented_role124_structural_fallback_and_rejections(self):
        source = linkage()
        wing_pts = [(0.0, 0.80, 1.90), (0.10, 0.80, 1.90), (0.0, 0.80, 2.00)]
        near_pts = [(0.0, 0.79, 1.90), (0.10, 0.79, 1.90), (0.0, 0.79, 2.00)]
        far_pts = [(0.0, 0.50, 1.50), (0.10, 0.50, 1.50), (0.0, 0.50, 1.60)]
        body_chassis = [section("wing", wing_pts), section("trunk", far_pts), section("body", near_pts)]
        body_trunk = [section("wing", wing_pts), section("trunk", near_pts), section("body", far_pts)]

        # 1. Chassis-mounted fallback (e.g. POR_718CaymanGTS_18, POR_992_19, fer_488gtb_16):
        #    bumper-parented trackless role-124 stays stationary; active wing mounts under role 38.
        data_244, modl_244 = self._bumper_spoiler_donor(with_light=True)
        (g38,) = aero.groups(source, body_chassis, PLACE, data_244)
        assert g38.owner_role == 38 and not g38.reuse_owner
        assert g38.tracks[0].tail == b"\x00" * 6 and len(g38.tracks[0].translation) == 121
        a38 = ind.allocate(data_244, modl_244, (g38,), b"seed")
        assert a38.owner == (0, 0) and a38.reserved_owners == frozenset()
        h38 = upvh.parse(a38.finish(a38.hierarchy))
        r124_38 = [r for r in h38.records if r.type == 1 and r.role == 124]
        assert len(r124_38) == 1 and r124_38[0].index not in pa.read(a38.hierarchy).bindings
        assert h38.records[upvh.parents(h38)[r124_38[0].index]].role == 36

        # 2. Boot-mounted fallback (e.g. koe_regera_16): wing mounts under role 5, sharing boot's model.
        (g5,) = aero.groups(source, body_trunk, PLACE, data_244)
        assert g5.owner_role == 5 and not g5.reuse_owner
        a5 = ind.allocate(data_244, modl_244, (g5,), b"seed")
        assert a5.owner == (3, 3) and a5.sections == {"wing": (4, 3)}
        assert a5.reserved_owners == frozenset()
        h5 = upvh.parse(a5.finish(a5.hierarchy))
        r124_5 = [r for r in h5.records if r.type == 1 and r.role == 124]
        assert len(r124_5) == 1 and r124_5[0].index not in pa.read(a5.hierarchy).bindings
        assert h5.records[upvh.parents(h5)[r124_5[0].index]].role == 36

        # 3. Animated role-124 under rear bumper (incompatible native controller) must reject.
        h_raw = upvh.parse(data_244)
        r124_idx = next(r.index for r in h_raw.records if r.type == 1 and r.role == 124)
        for bad_track in (test_panel_animation.TRACK, replace(test_panel_animation.TRACK, kind=3)):
            data_anim = pa.write(data_244, pa.Animation((bad_track,), {r124_idx: range(1)}))
            assert not aero.groups(source, body_chassis, PLACE, data_anim)
            assert not aero.groups(source, body_trunk, PLACE, data_anim)

        # 4. Duplicate role-124 owners (e.g. host 217) stay rejected even when one is under bumper 36.
        data_dup, _ = self._bumper_spoiler_donor(dup_role124=True)
        assert not aero.groups(source, body_chassis, PLACE, data_dup)
        assert not aero.groups(source, body_trunk, PLACE, data_dup)

        # 5. Fixed-wing source (no RearWing stages) produces no groups on bumper-parented donors.
        fixed_source = replace(source, events=fa.read_events(EVENTS.replace(b"RearWing", b"FixedWing")))
        assert not aero.groups(fixed_source, body_chassis, PLACE, data_244)

    def _make_8part_wing(self, *, hierarchical: bool):
        identity = [0, 0, 0, 1]
        scale = constant(np.eye(3).ravel())
        p_root = np.eye(4)
        p_root[:3, 3] = (0.0, 0.8, 1.9)
        inv_root = np.linalg.inv(p_root)
        bones = [
            gr2.Bone("wing", -1, np.eye(4), np.eye(4)),
            gr2.Bone("bone_winga_LOD0", 0, p_root, inv_root),
            gr2.Bone("winga_LOD0", 1, np.eye(4), inv_root),
        ]
        meshes = {"winga_LOD0": "wing|bone_winga_LOD0|winga_LOD0"}
        tracks = {
            "wing": gr2.Track(constant(identity), constant([0, 0, 0]), scale),
            "bone_winga_LOD0": gr2.Track(
                gr2.Curve(
                    8, np.array([0, 0, 1]), np.array([identity, identity, [math.sin(0.15), 0, 0, math.cos(0.15)]])
                ),
                gr2.Curve(18, np.array([0, 0, 1]), np.array([[0, 0.8, 1.9], [0, 0.8, 1.9], [0, 0.95, 1.95]])),
                scale,
            ),
            "winga_LOD0": gr2.Track(constant(identity), constant([0, 0, 0]), scale),
        }
        body = [section("winga")]
        for k in range(1, 8):
            parent_idx = 1 if hierarchical else 0
            parent_path = "wing|bone_winga_LOD0" if hierarchical else "wing"
            loc = np.eye(4)
            loc[:3, 3] = (0.1 * k - 0.4, 0.02 * k, 0.05)
            inv = np.linalg.inv((p_root @ loc) if hierarchical else loc)
            bname, mname = f"bone_part{k}_LOD0", f"part{k}_LOD0"
            bi = len(bones)
            bones.append(gr2.Bone(bname, parent_idx, loc, inv))
            bones.append(gr2.Bone(mname, bi, np.eye(4), inv))
            meshes[mname] = f"{parent_path}|{bname}|{mname}"
            axis = np.array([0.3, 0.4, 0.866])
            axis /= np.linalg.norm(axis)
            ang = 0.05 * k
            q = [*(axis * math.sin(ang / 2)), math.cos(ang / 2)]
            end_pos = (loc[:3, 3] + np.array([0.02 * k, 0.01 * k, -0.01])).tolist()
            tracks[bname] = gr2.Track(
                gr2.Curve(8, np.array([0, 0, 1]), np.array([identity, identity, q])),
                gr2.Curve(18, np.array([0, 0, 1]), np.array([loc[:3, 3].tolist(), loc[:3, 3].tolist(), end_pos])),
                scale,
            )
            tracks[mname] = gr2.Track(constant(identity), constant([0, 0, 0]), scale)
            body.append(section(f"part{k}"))
        model = gr2.Model("wing", bones, meshes, np.eye(4))
        anim = gr2.Animation(2, 1 / 60, {"wing": tracks}, np.eye(4))
        clips = [fa.Clip("raise", "wing", 0, 1, True), fa.Clip("down", "wing", 1, 2, True)]
        return fa.Source(clips, fa.read_events(EVENTS), {"wing": model}, anim), body

    def test_option_b_slot_reclamation_and_world_space_equivalence(self):
        from tests.test_independent_panels import _fixture
        from tests.test_upvh_writer import _node

        def dsf_mat(pivot, disp, rv):
            r_mat = aero.rodrigues_matrix(rv)
            p = np.asarray(pivot, dtype=float)
            m = np.eye(4)
            m[:3, :3] = r_mat
            m[:3, 3] = p + np.asarray(disp, dtype=float) - r_mat @ p
            return m

        # Donor with max_slot = 24 (like host 206): 24 + 8 = 32 overflows by 1, Option B reclaims 1 -> 31 < 32.
        tree, _ = _fixture()
        body_node = tree.root.children[0]
        for i in range(5, 25):
            body_node.children.append(_node(1, 36, i, i))
        ids = [b"mainpart"]
        for n in tree.root.walk():
            if n.record.uid:
                n.record.uid = len(ids).to_bytes(8, "little")
                ids.append(n.record.uid)
        modl = bytearray(16 + 96 * len(ids))
        struct.pack_into("<3I", modl, 0, len(ids), 0, len(modl))
        for i, uid in enumerate(ids):
            struct.pack_into("<8sII", modl, 16 + 96 * i + 64, uid, 0, len(modl))
        donor_206 = tree.encode()

        src_h, body_h = self._make_8part_wing(hierarchical=True)
        groups_h = aero.groups(src_h, body_h, PLACE, donor_206)
        assert len(groups_h) == 8
        assert groups_h[0].sections == ("winga",) and groups_h[0].reuse_owner is True
        assert all(not g.reuse_owner for g in groups_h[1:])

        alloc = ind.allocate(donor_206, bytes(modl), groups_h, b"seed")
        Tree.decode(alloc.hierarchy)
        assert alloc.finish(alloc.hierarchy) == alloc.hierarchy
        h = upvh.parse(alloc.hierarchy)
        assert max(r.slot for r in h.records) == 31
        assert alloc.sections["winga"] == alloc.owner

        # Exact world-space equivalence D_parent(t_i) @ D_rel(t_i) == D_child(t_i) at every tick!
        anim = pa.read(alloc.hierarchy)
        p_mat = np.eye(4)
        p_mat[:3, :3] = np.diag((-1.0, 1.0, -1.0))
        p_mat[1, 3], p_mat[2, 3] = PLACE.dy, PLACE.dz
        p_inv = np.linalg.inv(p_mat)
        root_rec = next(r for r in h.records if r.type == 1 and (r.slot, r.model) == alloc.sections["winga"])
        root_track = anim.tracks[anim.bindings[root_rec.index].start]
        root_piv = h.vec4s("hinges")[root_rec.hinge][:3]
        for k in range(1, 8):
            crec = next(r for r in h.records if r.type == 1 and (r.slot, r.model) == alloc.sections[f"part{k}"])
            ctrack = anim.tracks[anim.bindings[crec.index].start]
            cpiv = h.vec4s("hinges")[crec.hinge][:3]
            for i in (0, 30, 60, 90, 120):
                kp_t, kp_r = root_track.translation[i], root_track.rotation[i]
                kc_t, kc_r = ctrack.translation[i], ctrack.rotation[i]
                composed = dsf_mat(root_piv, (kp_t.x, kp_t.y, kp_t.z), (kp_r.x, kp_r.y, kp_r.z)) @ dsf_mat(
                    cpiv, (kc_t.x, kc_t.y, kc_t.z), (kc_r.x, kc_r.y, kc_r.z)
                )
                expected = p_mat @ src_h.sample(src_h.clips[0], i / 120.0)[f"part{k}_LOD0"] @ p_inv
                np.testing.assert_allclose(composed, expected, atol=1e-6)

        # Non-hierarchical 8-part assembly on the same max_slot=24 donor cannot reclaim and rejects cleanly.
        src_flat, body_flat = self._make_8part_wing(hierarchical=False)
        groups_flat = aero.groups(src_flat, body_flat, PLACE, donor_206)
        assert all(g.reuse_owner for g in groups_flat)
        with self.assertRaisesRegex(ValueError, "limit"):
            ind.allocate(donor_206, bytes(modl), groups_flat, b"seed")

        # When plenty of slot headroom exists (max_slot + 8 < 32), Option B stays off (legacy all-children preserved).
        tree_small, _ = _fixture()
        groups_small = aero.groups(src_h, body_h, PLACE, tree_small.encode())
        assert len(groups_small) == 8 and all(g.reuse_owner for g in groups_small)

    @staticmethod
    def _popup_donor(*, max_vis_model: int = 10):
        from tests.test_independent_panels import _fixture
        from tests.test_upvh_writer import _model, _node

        tree, _ = _fixture()
        chassis = tree.root.children[0]
        front = _node(1, 37, -1, 5, bodies=bytes(176))
        front.collision = _model(2)
        chassis.children.append(front)
        slot_cur = 5
        for m in range(6, max_vis_model + 1):
            slot = slot_cur if slot_cur < 23 else -1
            if slot >= 0:
                slot_cur += 1
            chassis.children.append(_node(1, 36, slot, m))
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

    @staticmethod
    def _make_hinge_pair(
        base_name: str,
        pivot: np.ndarray,
        axis: np.ndarray,
        angle_deg: float,
        *,
        pitch: float = 0.0,
        step: float = 6.7e-6,
        noise_scale: float = 0.0,
        uv_shift: float = 0.0,
        lod5_deform: float = 0.0,
    ):
        axis = axis / np.linalg.norm(axis)
        rv = axis * math.radians(angle_deg)
        rot = aero.rodrigues_matrix(tuple(rv))
        # Non-coplanar 6-vertex pod across LODs 1..5.
        base_pts = np.array(
            [
                [-0.12, -0.05, -0.10],
                [0.12, -0.05, -0.10],
                [0.12, 0.06, -0.04],
                [-0.12, 0.06, -0.04],
                [0.0, 0.04, 0.08],
                [0.0, -0.04, 0.08],
            ],
            dtype=np.float64,
        )
        p_down = pivot + np.array([0.0, -0.08, -0.12]) + base_pts
        p_up = pivot + (p_down - pivot) @ rot.T + pitch * axis
        if noise_scale:
            rng = np.random.default_rng(42)
            p_up = p_up + rng.uniform(-noise_scale, noise_scale, size=p_up.shape)
        p_up_lod5 = p_up.copy()
        if lod5_deform:
            p_up_lod5[0, 1] += lod5_deform
        n_down = np.tile(np.array([[0.0, 1.0, 0.0]]), (len(p_down), 1))
        n_up = n_down @ rot.T
        uv0 = np.array([[0.1 * i, 0.15 * i] for i in range(len(p_down))], dtype=np.float64)
        uv0_u = uv0 + uv_shift
        uv1 = np.zeros_like(uv0)

        def _pool(pts, nrms, uvs):
            return carbin._VertexPool(
                None,
                (pts, nrms, uvs, uv1, None),
                position_step=(step, step, step),
            )

        # Combine LOD1..4 vertices (0..5) and LOD5 vertices (6..11) in the same pool.
        down_sec = carbin.Section(f"{base_name}down", (0,) * 3, (0,) * 3, (1,) * 3)
        up_sec = carbin.Section(f"{base_name}up", (0,) * 3, (0,) * 3, (1,) * 3)
        down_sec.lod_vertices = _pool(np.vstack([p_down, p_down]), np.vstack([n_down, n_down]), np.vstack([uv0, uv0]))
        up_sec.lod_vertices = _pool(np.vstack([p_up, p_up_lod5]), np.vstack([n_up, n_up]), np.vstack([uv0_u, uv0_u]))
        tris_l1 = [0, 1, 2, 0, 2, 3]
        tris_l1_b = [3, 2, 4, 0, 5, 1]
        tris_l5 = [6, 7, 8, 6, 8, 9]
        uv_xf = (0.0, 1.0, 0.0, 1.0, 0.0, 1.0, 0.0, 1.0)
        for lod in (1, 2, 3, 4):
            down_sec.subsections.append(carbin.SubSection("body", lod, 4, uv_xf, list(tris_l1)))
            down_sec.subsections.append(carbin.SubSection("head_light", lod, 4, uv_xf, list(tris_l1_b)))
            up_sec.subsections.append(carbin.SubSection("body", lod, 4, uv_xf, list(tris_l1)))
            up_sec.subsections.append(carbin.SubSection("head_light", lod, 4, uv_xf, list(tris_l1_b)))
        down_sec.subsections.append(carbin.SubSection("body", 5, 4, uv_xf, list(tris_l5)))
        up_sec.subsections.append(carbin.SubSection("body", 5, 4, uv_xf, list(tris_l5)))
        return down_sec, up_sec

    def test_popup_mesh_pair_groups_pure_hinge_and_host175_headroom(self):
        # Synthetic pure-hinge L/R pair matching Daytona's 53.888 deg and 16-bit quantization bound.
        piv_l = np.array([-0.50, 0.43, -2.58])
        piv_r = np.array([0.50, 0.43, -2.58])
        axis = np.array([1.0, 0.0, 0.0])
        dl, ul = self._make_hinge_pair("headlightL", piv_l, axis, 53.888, noise_scale=3e-6)
        dr, ur = self._make_hinge_pair("headlightR", piv_r, axis, 53.888, noise_scale=3e-6)
        body = [section("body"), dl, dr]
        sections = [*body, ul, ur]

        # Works on both standard donor and host-175 shape (max_vis_model = 30 -> 31 < 32).
        for max_vis in (10, 30):
            donor_upvh, donor_modl = self._popup_donor(max_vis_model=max_vis)
            groups = aero.popup_mesh_pair_groups(sections, body, PLACE, donor_upvh)
            assert [g.sections for g in groups] == [("headlightLdown",), ("headlightRdown",)]
            for grp, down_sec, up_sec in zip(groups, (dl, dr), (ul, ur), strict=True):
                assert grp.owner_role == 37 and not grp.reuse_owner and grp.needs_hinge and grp.vmask == 0xFFFF
                (trk,) = grp.tracks
                assert trk.kind == pa.POPUP_HEADLAMP and trk.tail == b"\x00" * 6
                assert trk.pose(0.0) == ((0.0, 0.0, 0.0), (0.0, 0.0, 0.0))
                disp, rv = trk.pose(trk.translation[-1].time)
                assert disp == (0.0, 0.0, 0.0)
                assert abs(math.degrees(math.hypot(*rv)) - 53.888) < 1e-2
                rot_dsf = aero.rodrigues_matrix(rv)
                piv_dsf = np.asarray(grp.pivot, dtype=float)
                q_bound = aero._position_quant_bound(down_sec, up_sec)
                p_d = carbin.pool_arrays(down_sec.lod_vertices)[0][:6]
                p_u = carbin.pool_arrays(up_sec.lod_vertices)[0][:6]
                for pd_pt, pu_pt in zip(p_d, p_u, strict=True):
                    got = piv_dsf + rot_dsf @ (np.asarray(PLACE.point(pd_pt)) - piv_dsf)
                    exp = np.asarray(PLACE.point(pu_pt))
                    assert float(np.linalg.norm(got - exp)) <= q_bound
            alloc = ind.allocate(donor_upvh, donor_modl, groups, b"seed")
            assert alloc.finish(alloc.hierarchy) == alloc.hierarchy
            h = upvh.parse(alloc.hierarchy)
            got_vis = max(r.model for r in h.records if r.type == 1 and upvh.read_variant_mask(r.raw) != 0)
            assert got_vis == max_vis + 1 < 32

    def test_popup_mesh_pair_groups_rejects_screw_uv_lod_mismatch_and_fh1(self):
        piv_l = np.array([-0.50, 0.43, -2.58])
        piv_r = np.array([0.50, 0.43, -2.58])
        axis = np.array([1.0, 0.0, 0.0])
        donor_upvh, _ = self._popup_donor()

        # Pure hinge baseline passes.
        dl, ul = self._make_hinge_pair("headlightL", piv_l, axis, 35.116)
        dr, ur = self._make_hinge_pair("headlightR", piv_r, axis, 35.116)
        assert len(aero.popup_mesh_pair_groups([dl, dr, ul, ur], [dl, dr], PLACE, donor_upvh)) == 2

        # Axial screw slide (0.66 mm pitch > Q_bound) rejects cleanly.
        dl_s, ul_s = self._make_hinge_pair("headlightL", piv_l, axis, 52.266, pitch=0.00066)
        dr_s, ur_s = self._make_hinge_pair("headlightR", piv_r, axis, 52.266, pitch=0.00066)
        assert aero.popup_mesh_pair_groups([dl_s, dr_s, ul_s, ur_s], [dl_s, dr_s], PLACE, donor_upvh) == ()

        # All-or-nothing: one pure side + one screw side rejects both.
        assert aero.popup_mesh_pair_groups([dl, dr_s, ul, ur_s], [dl, dr_s], PLACE, donor_upvh) == ()

        # Non-rigid noise exceeding Q_bound rejects cleanly.
        dl_n, ul_n = self._make_hinge_pair("headlightL", piv_l, axis, 35.116, noise_scale=5e-4)
        assert aero.popup_mesh_pair_groups([dl_n, ul_n], [dl_n], PLACE, donor_upvh) == ()

        # UV0 shift exceeding 16-bit quantization rejects cleanly.
        dl_u, ul_u = self._make_hinge_pair("headlightL", piv_l, axis, 35.116, uv_shift=1e-3)
        assert aero.popup_mesh_pair_groups([dl_u, ul_u], [dl_u], PLACE, donor_upvh) == ()

        # LOD1 exact pure hinge but LOD5 deformed > Q_bound rejects cleanly.
        dl_5, ul_5 = self._make_hinge_pair("headlightL", piv_l, axis, 35.116, lod5_deform=1e-3)
        assert aero.popup_mesh_pair_groups([dl_5, ul_5], [dl_5], PLACE, donor_upvh) == ()

        # FH1 cars (headlight_articulated == True) always skip mesh-pair derivation.
        with patch("dsfforza.convert.damage.host.headlight_articulated", return_value=True):
            assert aero.popup_mesh_pair_groups([dl, dr, ul, ur], [dl, dr], PLACE, donor_upvh, Path("fh1")) == ()

    def test_allocate_panels_headlight_guard_accepts_fm4_pairs_only(self):
        from types import SimpleNamespace

        from dsfforza.convert.damage.plan import DamagePlan

        donor_upvh, donor_modl = self._popup_donor()
        piv_l = np.array([-0.50, 0.43, -2.58])
        dl, ul = self._make_hinge_pair("headlightL", piv_l, np.array([1.0, 0.0, 0.0]), 53.888)
        groups = aero.popup_mesh_pair_groups([dl, ul], [dl], PLACE, donor_upvh)
        assert len(groups) == 1

        def _fake_plan(car_body, car_sections):
            dp = object.__new__(DamagePlan)
            dp.car = SimpleNamespace(folder=Path("fm4"), body=car_body, sections=car_sections, scene=None)
            dp.upvh = donor_upvh
            h = upvh.parse(donor_upvh)
            r37 = next(r for r in h.records if r.type == 1 and r.role == 37)
            dp.full_field = SimpleNamespace(by_pair={(max(r37.slot, 0), r37.model): object()})
            return dp

        with patch("dsfforza.convert.damage.plan.headlight_articulated", return_value=False):
            # FM4 paired `<base>down`/`<base>up` passes the guard and allocates cleanly.
            alloc = _fake_plan([dl], [dl, ul])._allocate_panels(groups, donor_modl, b"seed")
            assert "headlightLdown" in alloc.sections

            # Unrelated car (no `<base>up` counterpart) is still rejected by the guard.
            with self.assertRaisesRegex(ValueError, "no in-race source headlight"):
                _fake_plan([dl], [dl])._allocate_panels(groups, donor_modl, b"seed")

            # Non-paired section on an FM4 car is still rejected.
            bogus = (replace(groups[0], sections=("body",)),)
            with self.assertRaisesRegex(ValueError, "no in-race source headlight"):
                _fake_plan([section("body"), dl], [section("body"), dl, ul])._allocate_panels(
                    bogus, donor_modl, b"seed"
                )
