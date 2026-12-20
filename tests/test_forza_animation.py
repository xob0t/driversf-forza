"""Asset-free stock GR2, XML and indexed mesh checks."""

import struct
import unittest
import zlib
from unittest.mock import patch

import numpy as np
from tools.re import forza_animation as survey

from dsfforza.formats import carbin, forza_animation, forza_gr2, oodle1


class _Fixture:
    """Minimal section zero with actual GR2 relocations. No Forza assets."""

    def __init__(self):
        self.data = bytearray(1500)
        self.links = []
        self.link(0, 148)
        self.put(168, "13f", 20, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, -1, 0)
        self.data[240:245] = b"root\0"
        self.data[250:260] = b"flap_LOD0\0"

    def put(self, pos, fmt, *values):
        struct.pack_into("<" + fmt, self.data, pos, *values)

    def link(self, src, dest):
        self.links.append(struct.pack("<III", src, 0, dest))

    def array(self, pos, dest, count=1):
        self.put(pos, "I", count)
        self.link(pos + 4, dest)

    def skeleton(self):
        self.array(96, 300)
        self.link(300, 400)
        self.link(400, 240)
        self.link(408, 520)
        self.array(484, 600)
        self.link(600, 620)
        self.link(620, 250)
        self.links.append(struct.pack("<III", 680, 6, 0))
        self.link(688, 1100)
        self.link(1112, 1200)
        self.put(1200, "15s", b"root|flap_LOD0")
        self.put(1230, "9s", b"FullPath")
        self.types = bytearray(132)
        struct.pack_into("<I16xI", self.types, 0, 10, 3)  # float[3] before string
        struct.pack_into("<I", self.types, 44, 8)
        self.link(520, 240)
        self.array(528, 700, 2)
        for i, pos in enumerate((700, 864)):
            self.link(pos, 240 if not i else 250)
            self.put(pos + 8, "iI3f4f9f", i - 1, 1, 0, 0, 20, 0, 0, 0, 1, *np.eye(3).ravel())
            inverse = np.eye(4)
            inverse[3, 2] = -20 * (i + 1)
            self.put(pos + 80, "16f", *inverse.ravel())
        return self

    def animation(self):
        self.array(120, 300)
        self.link(300, 400)
        self.put(408, "ff", 2, 1 / 60)
        self.array(420, 440)
        self.link(440, 460)
        self.link(460, 240)
        self.array(480, 700, 2)
        for i, pos in enumerate((700, 760)):
            self.link(pos, 240 if not i else 250)
            self.link(pos + 20, 900)
            self.link(pos + 36, 920 if not i else 980)
            self.link(pos + 52, 1000)
        self.put(900, "BBH", 2, 0, 4)
        self.put(920, "BBH6f", 18, 2, 0x42FE, 0, 0, 1, 0, 0, 20)  # 127 ticks/s
        self.array(948, 960, 6)
        self.put(960, "6B", 0, 0, 254, 0, 10, 20)
        self.put(980, "BBH3f", 4, 0, 0, 0, 0, 20)
        self.put(1000, "BBH", 2, 0, 9)
        return self

    def blob(self):
        blob = bytearray(456) + b"".join(self.links)
        blob[:16] = bytes.fromhex("e59b495e6f631f141e13eba990beedc4")
        struct.pack_into("<10I", blob, 32, 7, len(blob), 0, 72, 8, 6, 0, 0, 0, 0x80000033)
        struct.pack_into("<9I", blob, 104, 2, 456, 0, len(self.data), 4, 0, 0, 456, len(self.links))
        if hasattr(self, "types"):
            struct.pack_into("<9I", blob, 104 + 6 * 44, 2, 456, 0, len(self.types), 4, 0, 0, len(blob), 2)
            blob.extend(struct.pack("<6I", 4, 0, 240, 48, 0, 1230))
            struct.pack_into("<I", blob, 36, len(blob))
        struct.pack_into("<I", blob, 40, zlib.crc32(blob[104:]))
        return blob


ATTRIBS = b"""<CarAttributes><Animations>
<Animation TriggerName="garage" RootBone="other" StartTime="0" EndTime="10"/>
<animation triggerName="up" ROOTBONE="root" startTime="0" endTime="2" InRace="TRUE"/>
<animation triggerName="down" rootBone="root" startTime="2" endTime="3" inrace="1"/>
</Animations></CarAttributes>"""
EVENTS = b"""<CarAnimationEvents>
<Part Name="rear"><State Name="off"><Trigger AnimationName="up" Duration="1">
<Condition InputType="SpeedMPH"/></Trigger></State></Part>
<PhysicsPart Name="front"><Slider AnimationName="down"><Input InputType="BrakeInput">
<Condition InputType="LateralGees"/></Input></Slider></PhysicsPart>
</CarAnimationEvents>"""


class AnimationTests(unittest.TestCase):
    def test_oodle1(self):
        params = struct.pack("<II4B", 256 + (1000 << 9), 256 + (1 << 19), 65, 65, 65, 65) * 3
        # First literal A, then a distance-one overlapping copy of length three.
        data = params + bytes.fromhex("010010") + bytes(8)
        assert oodle1.decompress(data, 4, 4, 4) == b"AAAA"
        assert oodle1.decompress(params + bytes(32), 4, 6, 8) == bytes(8)
        with self.assertRaises(ValueError):
            oodle1.decompress(data, 3, 3, 3)
        with self.assertRaises(ValueError):
            oodle1.decompress(data[:36], 4, 4, 4)

    def test_join_and_pose(self):
        sk = _Fixture().skeleton()
        anim = _Fixture().animation()
        with patch.object(oodle1, "decompress", side_effect=[sk.data, sk.types, anim.data]):
            source = forza_animation.read(ATTRIBS, EVENTS, sk.blob(), anim.blob())
        assert [c.name for c in source.clips] == ["up", "down"]
        assert [list(e.names()) for e in source.events] == [["up"], ["down"]]
        assert source.events[1].children[0].children[0].children[0].attributes == {"inputtype": "LateralGees"}
        for phase in (0, 0.5, 1):
            matrix = source.sample(source.clips[0], phase)["flap_LOD0"]
            expected = np.eye(4)
            expected[1, 3] = phase
            np.testing.assert_allclose(matrix, expected)
        with self.assertRaises(ValueError):
            source.sample(source.clips[0], 1.1)

    def test_invalid_layout(self):
        sk = _Fixture().skeleton()
        bad = sk.blob()
        bad[-1] ^= 1
        with self.assertRaisesRegex(ValueError, "CRC"):
            forza_gr2.read_models(bad)
        sk.put(872, "i", 1)
        with (
            patch.object(oodle1, "decompress", side_effect=[sk.data, sk.types]),
            self.assertRaisesRegex(ValueError, "parent"),
        ):
            forza_gr2.read_models(sk.blob())

    def test_wrong_parent_path(self):
        sk = _Fixture().skeleton()
        sk.data[1200:1204] = b"rear"
        with (
            patch.object(oodle1, "decompress", side_effect=[sk.data, sk.types]),
            self.assertRaisesRegex(ValueError, "FullPath"),
        ):
            forza_gr2.read_models(sk.blob())

    def test_inventory_repeated_triggers(self):
        sk = _Fixture().skeleton()
        anim = _Fixture().animation()
        # Same trigger at two different XML times, as on the Huayra.
        with patch.object(oodle1, "decompress", side_effect=[sk.data, sk.types, anim.data]):
            source = forza_animation.read(
                ATTRIBS.replace(b"down", b"up"), EVENTS.replace(b"down", b"up"), sk.blob(), anim.blob()
            )
        section = carbin.Section("flap", (0,) * 3, (0,) * 3, (1,) * 3)
        section.lod_vertices = [carbin.Vertex((x, 0, 0), (0, 0), (0, 0), (0, 1, 0)) for x in range(3)]
        section.subsections = [carbin.SubSection("paint", 1, 4, (), [0, 1, 2])]
        with patch.object(carbin, "parse_full", return_value=carbin.ParseResult([section], 0, 1, 0)):
            result = survey.describe(source, {"test.carbin": b""})
        (draw,) = result["models"]["root"]["draws"]
        assert [c["clip_index"] for c in draw["clips"]] == [0, 1]
        np.testing.assert_allclose([c["samples"][0]["max_distance_m"] for c in draw["clips"]], [0, 1])

    def test_position_codecs(self):
        for fmt, width, payload in ((11, "B", [1, 2, 3] * 3), (17, "H", [2] * 3)):
            fixture = _Fixture().animation()
            fixture.put(920, "BBH6f", fmt, 2, 0x42FE, 1, 2, 3, 0, 1, 2)
            fixture.put(948, "I", 3 + len(payload))
            fixture.put(960, f"{3 + len(payload)}{width}", 0, 0, 254, *payload)
            with patch.object(oodle1, "decompress", return_value=fixture.data):
                anim = forza_gr2.read_animation(fixture.blob())
            position = anim.groups["root"]["root"].position
            np.testing.assert_allclose(position.knots, [0, 0, 2])
            np.testing.assert_allclose(position.sample(1), [1, 5, 11] if fmt == 11 else [2, 5, 8])

    def test_uncompressed_curve(self):
        fixture = _Fixture().animation()
        fixture.put(920, "BBH", 1, 2, 0)
        fixture.array(924, 1100, 3)
        fixture.array(936, 1120, 9)
        fixture.put(1100, "3f", 0, 0, 2)
        fixture.put(1120, "9f", 0, 0, 0, 0, 0, 1, 0, 0, 4)
        with patch.object(oodle1, "decompress", return_value=fixture.data):
            anim = forza_gr2.read_animation(fixture.blob())
        np.testing.assert_allclose(anim.groups["root"]["root"].position.sample(1), [0, 0, 1.5])

    def test_index_membership(self):
        sk = _Fixture().skeleton()
        with patch.object(oodle1, "decompress", side_effect=[sk.data, sk.types]):
            model = forza_gr2.read_models(sk.blob())["root"]
        section = carbin.Section("Flap", (0,) * 3, (0,) * 3, (1,) * 3)
        section.lod_vertices = [None] * 6
        section.lod0_vertices = [None] * 3
        section.subsections = [
            carbin.SubSection("paint", 1, 4, (), [0, 2, 4]),
            carbin.SubSection("glass", 1, 4, (), [2, 4, 5]),
            carbin.SubSection("metal", 0, 4, (), [0, 1, 2]),
            carbin.SubSection("empty", 2, 6, (), [1, 1, 1]),
        ]
        fixed = carbin.Section("flapRace", (0,) * 3, (0,) * 3, (1,) * 3)
        draws = forza_animation.draws(model, [fixed, section])
        assert [(d.section_index, d.lod, d.triangles, d.vertices.tolist()) for d in draws] == [
            (1, 0, 1, [0, 1, 2]),
            (1, 1, 2, [0, 2, 4, 5]),
        ]
        section.subsections[2].indices = [0, 1, 3]
        with self.assertRaisesRegex(ValueError, "outside"):
            forza_animation.draws(model, [section])

    def test_curve_codes_and_spline(self):
        for bits in (8, 16):
            top = 1 << (bits - 1)
            values = np.array([0, top, top, top, 0, top])
            q = forza_gr2._quaternions(values, 0x7777, bits)
            np.testing.assert_allclose(q, [[0, 0, 0, 1], [0, -1, 0, 0]])
            # Three distinct D4n selectors, including a negated one.
            # All high bits set select a negative omitted W.
            den = top - 1
            x, y, z = den // 2, den // 4, den // 3
            values = np.array([top + x, top + y, top + z])
            xyz = np.array([8 * x / den - 4, 4 * y / den - 2, 2 - 2 * z / den]) / np.sqrt(128)
            q = forza_gr2._quaternions(values, 0x7D31, bits)
            np.testing.assert_allclose(q[0], [*xyz, -np.sqrt(1 - xyz @ xyz)])
        curve = forza_gr2.Curve(1, np.array([0, 0, 1, 2]), np.array([[0], [2], [4], [0]]))
        # Two joined quadratic spans, with value 3 and slope 2 at the join.
        np.testing.assert_allclose([curve.sample(t)[0] for t in (-1, 0.5, 1, 1.5, 3)], [0, 1.75, 3, 2.75, 0])
