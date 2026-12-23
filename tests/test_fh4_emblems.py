"""Stock FH4 manufacturer masks on sharp wheel draws."""

import io
import struct
import unittest
from types import SimpleNamespace as Obj
from unittest.mock import patch

import numpy as np

from dsfforza.convert import decals, fh4, fh4_emblems, fh4_paint
from dsfforza.formats import carbin, dds

PATH = r"Game:\Media\cars\_library\textures\mfr\swatches\badge.swatchbin"


def material():
    fields = {
        259058124: Obj(value=False),
        1898331831: Obj(value=False),
        200487307: Obj(value=False),
        2797540840: Obj(value=True),
        1334899531: Obj(value=(1, 1)),
        237580586: Obj(type=1, value=(0.5, 1, 0, 0)),
        530277512: Obj(type=0, value=(0.5, 1, 1, 1)),
        1770825295: Obj(path=PATH),
    }
    return Obj(name="wheel_emblem|lf", params=Obj(shader_name="m_ch1normglossalphaemissive", parameters=fields))


class WheelEmblems(unittest.TestCase):
    def setUp(self):
        # Two BC4 blocks, transparent then opaque. The colour's W is zero.
        header = dds.dds_header(8, 4, 1, fourcc=b"DX10") + struct.pack("<5I", 80, 3, 0, 1, 0)
        self.data = header + bytes(8) + bytes([255, 0]) + bytes(6)
        keys = Obj(UniqueBaseColorSwitchBool=1, CH1DiffuseTextureSwitchBool=2, ColorGroupSwitchBool=3)
        self.ns = {"ShaderParameterName": keys, "Texture": Obj(from_path=lambda _: Obj(buffer=self.data))}

    def test_parameter_reader_retains_only_the_multiplier(self):
        class Stream(io.BytesIO):
            def __getitem__(self, key):
                return self.getvalue()[key]

        class Parameter:
            def deserialize(self, stream):
                stream.read(16)

        fh4_emblems.bind({"ShaderParameter": Parameter})
        data = struct.pack("<4f", 0.5, 1, 0, 1)
        for key, kind in ((530277512, 0), (530277512, 5), (0, 0)):
            param = Parameter()
            param.type, param.hash = kind, key
            stream = Stream(data)
            param.deserialize(stream)
            self.assertEqual(stream.tell(), len(data))
            expected = (0.5, 1, 0, 1) if kind == 0 and key == 530277512 else None
            self.assertEqual(getattr(param, "value", None), expected)

    def test_unmodified_stock_wheel_slots_only(self):
        mat = material()
        lib = Obj(ns=self.ns, model=lambda _: Obj(materials=[mat]), read=lambda _: None)
        for wheel, flags in ((False, {mat.name: 0}), (True, {"wheel_emblem": 0}), (True, {mat.name: 1})):
            fh4_paint.apply(lib, Obj(path="", paint_flags=flags), wheel=wheel)
            self.assertFalse(hasattr(mat, "wheel_emblem"))
        fh4_paint.apply(lib, Obj(path="", paint_flags={mat.name: 0}), wheel=True)
        self.assertEqual(mat.wheel_emblem, ((137, 255, 0), self.data))

    def test_other_shader_branches_and_missing_inputs_keep_the_swatch(self):
        for key in material().params.parameters:
            mat = material()
            del mat.params.parameters[key]
            self.assertIsNone(fh4_emblems.image(self.ns, mat))
        for key, value in (
            (259058124, True),
            (1898331831, True),
            (200487307, True),
            (2797540840, False),
            (1334899531, (1, 2)),
        ):
            mat = material()
            mat.params.parameters[key].value = value
            self.assertIsNone(fh4_emblems.image(self.ns, mat))
        mat = material()
        mat.params.shader_name = "m_ch2normglossalphaemissive"
        self.assertIsNone(fh4_emblems.image(self.ns, mat))
        mat = material()
        mat.params.parameters[1770825295].path = PATH.replace("mfr", "screws")
        self.assertIsNone(fh4_emblems.image(self.ns, mat))
        self.data = self.data[:128] + struct.pack("<I", 81) + self.data[132:]
        self.assertIsNone(fh4_emblems.image(self.ns, material()))
        with patch.object(self.ns["Texture"], "from_path", side_effect=KeyError):
            self.assertIsNone(fh4_emblems.image(self.ns, material()))

    def test_decal_preserves_alpha_uv_and_blur_fallback(self):
        mat = material()
        mat.wheel_emblem = fh4_emblems.image(self.ns, mat)
        model = Obj(uvs=[[(0, 0), (-0.25, 1), (1, 0), (0, 1)]])
        sheets = Obj(uv=lambda *_args, **_kw: [(0.5, 0.5)] * 3)
        xyz = np.eye(3)
        with patch.object(fh4, "decode", return_value=(xyz, xyz, 1, np.arange(3))):
            _, verts, indices, _ = fh4.mesh_data(model, None, mat, "wheel", 0, sheets)
        self.assertEqual([v.uv0 for v in verts], [(0.5, 0.5)] * 3)
        sections = {}
        for lod in (1, 2, 3):
            fh4.add(sections, "wheel", lod, "rim", verts, indices, emblem=mat.wheel_emblem)
        wheel = sections["wheel"]
        plan = decals.Plan()
        fh4_emblems.plan(plan, [wheel, wheel], {1, 3})
        first, _, last = wheel.subsections
        self.assertEqual(set(plan.routes), {id(first), id(last)})
        np.testing.assert_array_equal(plan.routes[id(first)].uv, [[[-0.25, 0], [1, 1], [0, 0]]])
        self.assertEqual(first.material, "rim")
        (texture,) = plan.textures.values()
        self.assertEqual(texture[128:136] + texture[144:152], self.data[148:])
        self.assertTrue(struct.unpack_from("<I", texture, 108)[0] & 0x8000)
        _, _, raw = dds.decode_dds(texture)
        self.assertEqual(list(raw[3:32:4]), [0] * 4 + [255] * 4)
        self.assertEqual(next(iter(plan.materials.values()))[1], decals.spec("wheel_emblem", {}))

    def test_axles_share_only_identical_artwork(self):
        verts = [carbin.Vertex(tuple(p), (0, 0), (0, 0), (1, 0, 0)) for p in np.eye(3)]
        sections = {}
        for name, rgb in (("front", (255, 0, 0)), ("rear", (255, 0, 0)), ("other", (0, 255, 0))):
            fh4.add(sections, name, 1, "rim", verts, np.arange(3), emblem=(rgb, self.data))
        front, rear, other = (s.subsections[0] for s in sections.values())
        self.assertEqual(front, rear)
        self.assertNotEqual(front, other)
        plan = decals.Plan()
        fh4_emblems.plan(plan, sections.values(), {1})
        self.assertEqual(len(plan.textures), 2)
        self.assertEqual(plan.routes[id(front)].name, plan.routes[id(rear)].name)
        self.assertNotEqual(plan.routes[id(front)].name, plan.routes[id(other)].name)
