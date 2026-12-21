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
from dsfforza.convert.dsf_common import Placement
from dsfforza.formats import carbin, vehicle_mesh
from dsfforza.formats import forza_animation as fa
from dsfforza.formats import forza_gr2 as gr2
from dsfforza.formats import panel_animation as pa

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


def section(name):
    s = carbin.Section(name, (0,) * 3, (0,) * 3, (1,) * 3)
    s.lod_vertices = [carbin.Vertex((x, 0, 0), (0, 0), (0, 0), (0, 1, 0)) for x in range(3)]
    s.subsections = [carbin.SubSection("paint", lod, 4, (), [0, 1, 2]) for lod in (1, 4)]
    return s


def donor(*tracks):
    data = bytearray(test_panel_animation.fixture())
    struct.pack_into("<HH", data, 0x68, 1, 124)
    struct.pack_into("<h", data, 0x7C, 0 if tracks else -1)
    return pa.write(data, pa.Animation(tracks, {0: range(len(tracks))} if tracks else {}))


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
                for data in (b"<Car/>", attrs.replace(b"true", b"false"), attrs.replace(b"wing", b"headlight")):
                    attribs.write_bytes(data)
                    assert port_car.extract_animation(source, folder) is None
