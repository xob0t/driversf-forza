"""Stock speed controllers, source poses and optional car ZIP members."""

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
<State Name="up"><Trigger Target="rest" AnimationName="down">
<Condition InputType="SpeedMPH" Operator="StrictlyLess"/></Trigger></State>
<State Name="rest"><Trigger Target="up" AnimationName="raise" Duration="7">
<Condition InputType="SpeedMPH" Operator="GreaterOrEqual"/></Trigger></State>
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

    def test_multiple_meshes_cannot_establish_a_controller(self):
        source = linkage()
        model = source.models["hinge"]
        support = np.eye(4)
        support[2, 3] = 1
        inv = np.linalg.inv(model.world()["hinge"] @ support)
        model.bones.extend([gr2.Bone("post", 0, support, inv), gr2.Bone("rod_LOD0", 2, np.eye(4), inv)])
        model.meshes["rod_LOD0"] = "hinge|post|rod_LOD0"
        tracks = source.animation.groups["hinge"]
        pos = gr2.Curve(18, np.array([0, 0, 2]), np.array([[0, 0, 1], [0, 0, 1], [0, 1, 1]]))
        tracks["post"] = replace(tracks["wing_LOD0"], position=pos)
        tracks["rod_LOD0"] = tracks["wing_LOD0"]
        body = [section("wing"), section("rod")]
        assert len(aero._pivots(source, aero.opening(source), body)) == 2
        assert not aero.groups(source, body, PLACE, donor())
        assert not aero.groups(source, body, PLACE, donor(test_panel_animation.TRACK))
        assert not aero.groups(source, [section("wing")], PLACE, donor())

    def test_incompatible_controllers(self):
        source = linkage()
        speed = test_panel_animation.TRACK
        body = [section("wing")]
        assert not aero.groups(source, body, PLACE, donor(speed, replace(speed, kind=0)))
        assert not aero.groups(source, body * 2, PLACE, donor(speed))
        assert not aero.groups(source, body, PLACE, donor())
        for events in (EVENTS.replace(b"SpeedMPH", b"ThrottleInput"), EVENTS.replace(b"RearWing", b"EngineVent")):
            source.events = fa.read_events(events)
            assert not aero.opening(source)
        source.events = fa.read_events(EVENTS)
        source.clips[0] = replace(source.clips[0], name="raise")
        assert not aero.opening(source)
        assert aero._pitch(np.diag([1, 2, 1, 1])) is None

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
