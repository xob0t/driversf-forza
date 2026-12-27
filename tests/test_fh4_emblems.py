"""Stock FH4 manufacturer cutouts and opaque finishes on sharp wheel draws."""

import io
import struct
import unittest
from types import SimpleNamespace as Obj
from unittest.mock import patch

import numpy as np

from dsfforza.convert import decals, dsf_materials, fh4, fh4_emblems, fh4_paint
from dsfforza.formats import carbin, dds

PATH = r"Game:\Media\cars\_library\textures\mfr\swatches\badge.swatchbin"
LOCAL = r"Game:\Media\cars\car\textures\symbols\swatches\car_doortags_diff_001.swatchbin"
SHARED = "game:/media/cars/_library/textures/variant/symbols/swatches/car_doortags_diff_002.swatchbin"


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


def badge():
    fields = {
        1870714593: Obj(value=False),
        582772019: Obj(value=True),
        200487307: Obj(value=False),
        2680666280: Obj(value=False),
        2964886654: Obj(type=2, value=2),
        3436818853: Obj(type=2, value=1.5),
        2434032491: Obj(type=0, value=(0.125, 0.25, 0, 1)),
        237580586: Obj(type=1, value=(0.5, 1, 1, 0)),
        530277512: Obj(type=0, value=(0.5, 1, 1, 1)),
        2837404023: Obj(path=PATH.replace("mfr", "roughness")),
    }
    return Obj(name="wheel_badge|lf", params=Obj(shader_name="m_ch2normglossalphaemissive", parameters=fields))


def diffuse():
    fields = {
        1: Obj(value=False),
        2: Obj(value=True),
        3: Obj(value=False),
        3780761211: Obj(value=True),
        1948413061: Obj(type=2, value=1.0),
        3165326196: Obj(path=PATH),
    }
    return Obj(name="detail|lf", params=Obj(shader_name="carpaint_standard", parameters=fields))


def aftermarket(name, *, cutout):
    mat = diffuse()
    mat.name = name
    mat.params.parameters[3165326196].path = PATH.replace("mfr", "amw_badges")
    mat.params.parameters[3780761211].value = cutout
    return mat


def symbols(name, path):
    mat = diffuse()
    mat.name = name
    mat.params.parameters[3165326196].path = path
    return mat


def embossed(path=SHARED):
    fields = {
        83425786: Obj(value=False),
        4285728127: Obj(value=False),
        2797540840: Obj(value=True),
        1334899531: Obj(value=(1, 1)),
        4111874494: Obj(type=1, value=(0.25, 1, 0, 0)),
        1770825295: Obj(path=path.replace("doortags_diff", "symbols_embossed_opac")),
        2582529718: Obj(path=PATH.replace("mfr", "globaltextures").replace("badge", "flatcolor_maskonechnblack_001")),
    }
    return Obj(name="wheel_emblem", params=Obj(shader_name="ch1diffnormglossalphaemissive", parameters=fields))


def wheel_plan(ns, materials, *, inset=0):
    lib = Obj(ns=ns, model=lambda _: Obj(materials=materials), read=lambda _: None)
    fh4_paint.apply(lib, Obj(path="", paint_flags=dict.fromkeys((m.name for m in materials), 0)), wheel=True)
    verts = [carbin.Vertex(tuple(p), (0, 0), tuple(inset + (1 - 2 * inset) * p[:2]), (1, 0, 0)) for p in np.eye(3)]
    sections = {}
    for mat in materials:
        fh4.add(sections, mat.name, 1, "rim", verts, np.arange(3), emblem=mat.wheel_emblem)
    plan = decals.Plan()
    fh4_emblems.plan(plan, sections.values(), {1})
    return plan


def bc7(fmt=99, rgb=(254, 0, 0), alphas=(126, 128)):
    # BC7 mode 6, constant endpoints. Two 4x4 blocks with caller-chosen alphas.
    def block(alpha):
        bits = 1 << 6
        r, g, b = rgb
        for i, value in enumerate((r, r, g, g, b, b, alpha, alpha)):
            bits |= (value >> 1) << (7 + 7 * i)
        return bits.to_bytes(16, "little")

    return (
        dds.dds_header(8, 4, 1, fourcc=b"DX10")
        + struct.pack("<5I", fmt, 3, 0, 1, 0)
        + block(alphas[0])
        + block(alphas[1])
    )


def rgba8_dds(w=8, h=4, alphas=None):
    pixels = np.zeros((h, w, 4), dtype=np.uint8)
    pixels[:, :, :3] = (128, 128, 255)
    if alphas is None:
        pixels[:, : w // 2, 3] = 0
        pixels[:, w // 2 :, 3] = 255
    else:
        pixels[:, :, 3] = alphas
    return dds.dds_header(w, h, 1, fourcc=b"DX10") + struct.pack("<5I", 28, 3, 0, 1, 0) + pixels.tobytes()


def paint_cutout_mat(name="wheel_emblem"):
    fields = {
        1: Obj(value=False),
        2: Obj(value=False),
        3: Obj(value=True),
        2518010538: Obj(value=False),
        3494355569: Obj(value=False),
        3780761211: Obj(value=True),
        1948413061: Obj(type=2, value=1.0),
        1352962: Obj(type=1, value=(0.5, 0.0, 0.0, 1.0)),
        3719701651: Obj(path=PATH),
    }
    return Obj(name=name, params=Obj(shader_name="carpaint_standard", parameters=fields))


def badge_metal_mat(name="wheel_emblem", *, metal=True):
    fields = {
        4111874494: Obj(type=1, value=(0.25, 0.5, 0.0, 1.0)),
        237580586: Obj(type=1, value=(1.0, 1.0, 1.0, 1.0)),
        530277512: Obj(type=0, value=(0.5, 0.25, 0.0, 1.0)),
        2485952580: Obj(type=11, value=(1.0, 1.0)),
        2560295535: Obj(type=3, value=metal),
        2797540840: Obj(type=3, value=True),
        4192733069: Obj(path=PATH.replace("mfr", "mfr_model")),
    }
    return Obj(name=name, params=Obj(shader_name="badge_simplemetal", parameters=fields))


def badge_diffuse_mat(name="wheel_badge", *, lerp=True, cutout=True):
    fields = {
        2434032491: Obj(type=0, value=(0.5, 0.5, 0.5, 1.0)),
        237580586: Obj(type=1, value=(1.0, 1.0, 1.0, 1.0)),
        530277512: Obj(type=0, value=(0.04, 0.04, 0.04, 1.0)),
        1972415244: Obj(type=11, value=(1.0, 1.0)),
        2485952580: Obj(type=11, value=(1.0, 1.0)),
        83425786: Obj(type=3, value=True),
        259058124: Obj(type=3, value=False),
        1898331831: Obj(type=3, value=lerp),
        2797540840: Obj(type=3, value=cutout),
        2165207588: Obj(path=PATH),
        4192733069: Obj(path=PATH.replace("badge", "badge_nrml")),
    }
    return Obj(name=name, params=Obj(shader_name="badge_ch1difnormglossao", parameters=fields))


def constant_badge():
    mat = badge_diffuse_mat()
    fields = mat.params.parameters
    fields[83425786].value = False
    fields[4111874494] = Obj(type=1, value=(0.007, 0.25, 0.9, 1))
    fields[1711498804] = Obj(type=11, value=(1, 1))
    fields[2837404023] = Obj(path=PATH.replace("badge", "badge_glos"))
    del fields[2165207588], fields[1972415244]
    return mat


def clc_badge():
    fields = {
        1661209993: Obj(type=1, value=(0.5776, 0, 0, 1)),
        530277512: Obj(type=0, value=(0.55, 0.56, 0.55, 1)),
        2434032491: Obj(type=0, value=(0.04, 0.04, 0.04, 1)),
        734603102: Obj(type=11, value=(1, 1)),
        2485952580: Obj(type=11, value=(1, 1)),
        94634471: Obj(type=3, value=False),
        145932671: Obj(type=3, value=True),
        3417561480: Obj(type=3, value=True),
        70589296: Obj(path=PATH.replace("badge", "badge_glos")),
        4192733069: Obj(path=PATH.replace("badge", "badge_nrml")),
    }
    return Obj(name="wheel_badge", params=Obj(shader_name="badge_clc_diffusemetallerpch1masknorm", parameters=fields))


def installed_uids(plan, key):
    bindings = [Obj(_lights_template=None, installed=Obj(materials={}, layout={})) for _ in range(2)]
    with (
        patch.object(decals, "child"),
        patch.object(decals, "_maco"),
        patch.object(dsf_materials, "texture_entry"),
        patch.object(dsf_materials, "_upsert_drsp_entry"),
    ):
        uids = decals.install(None, None, None, bindings, plan, b"1234", trim_lods=({1}, {1}))
    return uids[key], [b.installed.materials[decals.PREFIX + key] for b in bindings]


class WheelEmblems(unittest.TestCase):
    def setUp(self):
        # Two BC4 blocks, transparent then opaque. The colour's W is zero.
        header = dds.dds_header(8, 4, 1, fourcc=b"DX10") + struct.pack("<5I", 80, 3, 0, 1, 0)
        self.data = header + bytes(8) + bytes([255, 0]) + bytes(6)
        keys = Obj(UniqueBaseColorSwitchBool=1, CH1DiffuseTextureSwitchBool=2, ColorGroupSwitchBool=3)
        self.ns = {"ShaderParameterName": keys, "Texture": Obj(from_path=lambda _: Obj(buffer=self.data))}

    def test_parameter_reader_retains_only_the_two_colour_vectors(self):
        class Stream(io.BytesIO):
            def __getitem__(self, key):
                return self.getvalue()[key]

        class Parameter:
            def deserialize(self, stream):
                stream.read(16)

        fh4_emblems.bind({"ShaderParameter": Parameter})
        data = struct.pack("<4f", 0.5, 1, 0, 1)
        for key, kind in ((530277512, 0), (2434032491, 0), (530277512, 5), (0, 0)):
            param = Parameter()
            param.type, param.hash = kind, key
            stream = Stream(data)
            param.deserialize(stream)
            self.assertEqual(stream.tell(), len(data))
            expected = (0.5, 1, 0, 1) if kind == 0 and key else None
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
        with patch.object(fh4.mesh, "decode", return_value=(xyz, xyz, 1, np.arange(3))):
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

    def test_only_standalone_unmodified_wheel_badges(self):
        cap, logo = badge(), material()
        model = Obj(materials=[cap, logo])
        lib = Obj(ns=self.ns, model=lambda _: model, read=lambda _: None)
        attachment = Obj(path="", paint_flags={cap.name: 0, logo.name: 0})
        fh4_paint.apply(lib, attachment, wheel=True)
        self.assertFalse(hasattr(cap, "wheel_emblem"))
        self.assertIsNotNone(logo.wheel_emblem)
        model.materials = [cap]
        for name in ("lug", "hub", "wheel_badge2", "wheel_emblem"):
            cap.name = name
            attachment.paint_flags = {name: 0}
            fh4_paint.apply(lib, attachment, wheel=True)
            self.assertIsNone(getattr(cap, "wheel_emblem", None))
        cap.name = "wheel_badge|lf"
        for wheel, flags in ((False, {cap.name: 0}), (True, {"wheel_badge": 0}), (True, {cap.name: 1})):
            attachment.paint_flags = flags
            fh4_paint.apply(lib, attachment, wheel=wheel)
            self.assertIsNone(cap.wheel_emblem)
        attachment.paint_flags = {cap.name: 0}
        fh4_paint.apply(lib, attachment, wheel=True)
        self.assertEqual(cap.wheel_emblem, fh4_emblems.Badge((137, 255, 255), self.data, (0.5, 0.25, 0), (2, 1.5)))

    def test_badge_requires_the_opaque_two_colour_branch(self):
        for key in badge().params.parameters:
            mat = badge()
            del mat.params.parameters[key]
            self.assertIsNone(fh4_emblems.badge(self.ns, mat))
        for key, value in (
            (1870714593, True),
            (582772019, False),
            (200487307, True),
            (2680666280, True),
            (2964886654, float("nan")),
            (3436818853, 0),
            (2434032491, (0.25, 1, 1, 0)),
            (237580586, (0, 1, 1, 1)),
        ):
            mat = badge()
            mat.params.parameters[key].value = value
            self.assertIsNone(fh4_emblems.badge(self.ns, mat))
        mat = badge()
        mat.params.parameters[2837404023].path = PATH
        self.assertIsNone(fh4_emblems.badge(self.ns, mat))

    def test_mask_needs_complete_power_of_two_bc4_blocks(self):
        good = self.data
        for self.data in (good[:147], good[:-1], b"XXXX" + good[4:], good[:128] + struct.pack("<I", 81) + good[132:]):
            self.assertIsNone(fh4_emblems.badge(self.ns, badge()))
            self.assertIsNone(fh4_emblems.image(self.ns, material()))
        for h, w in ((0, 4), (4, 2), (6, 4), (4, 12)):
            self.data = good[:12] + struct.pack("<II", h, w) + good[20:] + bytes(64)
            self.assertIsNone(fh4_emblems.badge(self.ns, badge()))

    def test_badge_unflips_uv1_before_tiling_and_never_clips(self):
        mat = badge()
        mat.wheel_emblem = fh4_emblems.badge(self.ns, mat)
        model = Obj(uvs=[[(0, 0)] * 4, [(0, 0), (-0.25, 1), (1, 0), (0, 0.5)]])
        sheets = Obj(uv=lambda *_args, **_kw: [(0.5, 0.5)] * 3)
        xyz = np.eye(3)
        with patch.object(fh4.mesh, "decode", return_value=(xyz, xyz, 1, np.arange(3))):
            _, verts, indices, _ = fh4.mesh_data(model, None, mat, "wheel", 0, sheets)
        self.assertEqual([v.uv0 for v in verts], [(0.5, 0.5)] * 3)
        sections = {}
        fh4.add(sections, "front", 1, "rim", verts, indices, emblem=mat.wheel_emblem)
        fh4.add(sections, "rear", 1, "rim", verts, indices, emblem=fh4_emblems.image(self.ns, material()))
        plan = decals.Plan()
        fh4_emblems.plan(plan, sections.values(), {1})
        route = plan.routes[id(sections["front"].subsections[0])]
        np.testing.assert_array_equal(route.uv, [[[-0.5, 0], [2, 1.5], [0, 0.75]]])
        self.assertEqual(plan.materials["wheel_emblem.0"][1].clip, 0.5)
        spec = plan.materials[route.name][1]
        self.assertEqual(spec.clip, -1)
        self.assertEqual(spec.tint, (0.5, 0.25, 0, 0))
        texture = plan.textures[route.name]
        self.assertEqual(texture[128:136] + texture[144:152], self.data[148:])

    def test_crop_keeps_wrapped_blocks_and_their_texel_offsets(self):
        header = dds.dds_header(64, 64, 1, fourcc=b"DX10") + self.data[128:148]
        blocks = np.arange(256, dtype="<u8").reshape(16, 16)
        corners = np.array([[63, 63], [65, 63], [63, 65]])
        route = decals.Route("wheel_badge.0", corners[None] / 64, np.ones(1, bool), lod=1)
        result = fh4_emblems._crop(header + blocks.tobytes(), [route])
        h, w = struct.unpack_from("<II", result, 12)
        self.assertLess(w * h, 64 * 64)
        cropped = np.frombuffer(result, "<u8", offset=148).reshape(h // 4, w // 4)
        mapped = route.uv[0] * (w, h)
        np.testing.assert_array_equal(mapped % 4, corners % 4)
        x, y = mapped.astype(int).T // 4
        np.testing.assert_array_equal(cropped[y, x], [255, 240, 15])

    def test_wheel_paint_diffuse_uses_t17_rgb_and_alpha(self):
        self.data = bc7()
        mat = diffuse()
        lib = Obj(ns=self.ns, model=lambda _: Obj(materials=[mat]), read=lambda _: None)
        fh4_paint.apply(lib, Obj(path="", paint_flags={mat.name: 0}), wheel=True)
        self.assertEqual(mat.wheel_emblem, fh4_emblems.Diffuse(self.data))
        model = Obj(uvs=[[(0, 1), (1, 1), (0, 0)]])
        sheets = Obj(uv=lambda *_args, **_kw: [(0.5, 0.5)] * 3)
        with patch.object(fh4.mesh, "decode", return_value=(np.eye(3), np.eye(3), 0, np.arange(3))):
            _, verts, indices, _ = fh4.mesh_data(model, None, mat, "wheel", 0, sheets)
        self.assertEqual([v.uv0 for v in verts], [(0.5, 0.5)] * 3)
        sections = {}
        fh4.add(sections, "front", 1, "rim", verts, indices, emblem=mat.wheel_emblem)
        plan = decals.Plan()
        fh4_emblems.plan(plan, sections.values(), {1})
        (route,) = plan.routes.values()
        np.testing.assert_array_equal(route.uv, [[[0, 0], [1, 0], [0, 1]]])
        self.assertEqual(plan.materials[route.name][1].clip, 0.5)
        texture = plan.textures[route.name]
        self.assertTrue(struct.unpack_from("<I", texture, 108)[0] & 0x8000)
        _, _, raw = dds.decode_dds(texture)
        self.assertEqual(list(raw[:4]), [255, 0, 0, 126])
        self.assertEqual(list(raw[16:20]), [255, 0, 0, 128])

    def test_only_explicit_manufacturer_cutouts_on_stock_wheels(self):
        self.data = bc7()
        for key in diffuse().params.parameters:
            mat = diffuse()
            del mat.params.parameters[key]
            self.assertIsNone(fh4_emblems.diffuse(self.ns, mat))
        for key, value in ((1, True), (2, False), (3, True), (1948413061, 0.5), (3780761211, False)):
            mat = diffuse()
            mat.params.parameters[key].value = value
            self.assertIsNone(fh4_emblems.diffuse(self.ns, mat))
        mat = diffuse()
        mat.params.parameters[3165326196].path = PATH.replace("mfr", "symbols")
        self.assertIsNone(fh4_emblems.diffuse(self.ns, mat))
        mat = diffuse()
        mat.params.parameters[1948413061] = Obj(type=3, value=True)
        self.assertIsNone(fh4_emblems.diffuse(self.ns, mat))
        for self.data in (bc7()[:-1], bc7(97), bc7(80)):
            self.assertIsNone(fh4_emblems.diffuse(self.ns, diffuse()))
        self.data = bc7()
        for name, wheel, flag in (("detail", False, 0), ("detail", True, 1), ("rim", True, 0)):
            mat = diffuse()
            mat.name = name
            lib = Obj(ns=self.ns, model=lambda _, mat=mat: Obj(materials=[mat]), read=lambda _: None)
            fh4_paint.apply(lib, Obj(path="", paint_flags={name: flag}), wheel=wheel)
            self.assertFalse(hasattr(mat, "wheel_emblem"))

    def test_linear_manufacturer_rgb_is_encoded_once_and_alpha_stays_linear(self):
        for fmt, expected in ((98, [99, 137, 188]), (99, [32, 64, 128])):
            self.data = bc7(fmt, (32, 64, 128))
            mat = diffuse()
            mat.params.parameters[3165326196].path = PATH.replace("mfr", "mfr_model")
            with patch.object(fh4_emblems, "_srgb", wraps=fh4_emblems._srgb) as pack:
                plan = wheel_plan(self.ns, [mat])
            pixels = pack.call_args.args[0]
            self.assertEqual(pixels[0, 0].tolist(), [*expected, 126])
            self.assertEqual(pixels[0, 4].tolist(), [*expected, 128])
            texture = plan.textures["wheel_emblem.0"]
            self.assertTrue(struct.unpack_from("<I", texture, 108)[0] & 0x8000)
            _, _, raw = dds.decode_dds(texture)
            self.assertEqual(list(raw[3:32:4]), [126] * 4 + [128] * 4)
            self.assertEqual(plan.materials["wheel_emblem.0"][1].clip, 0.5)

    def test_same_detail2_texture_uses_each_axles_opacity_switch(self):
        self.data = bc7()
        front = aftermarket("detail2|lf", cutout=False)
        rear = aftermarket("detail2|lr", cutout=True)
        plan = wheel_plan(self.ns, [front, rear])
        self.assertNotEqual(front.wheel_emblem, rear.wheel_emblem)
        self.assertEqual(plan.textures["wheel_badge.0"], plan.textures["wheel_emblem.1"])
        self.assertEqual(plan.materials["wheel_badge.0"][1].clip, -1)
        self.assertEqual(plan.materials["wheel_badge.0"][1].tint, (1, 1, 1, 0))
        self.assertEqual(plan.materials["wheel_emblem.1"][1].clip, 0.5)
        for route in plan.routes.values():
            np.testing.assert_array_equal(route.uv, [[[1, 0], [0, 1], [0, 0]]])

    def test_aftermarket_requires_stock_slot_folder_srgb_and_explicit_opacity(self):
        self.data = bc7()
        mat = aftermarket("wheel_badge3|lf", cutout=True)
        self.assertEqual(fh4_emblems.diffuse(self.ns, mat), fh4_emblems.Diffuse(self.data))
        lib = Obj(ns=self.ns, model=lambda _: Obj(materials=[mat]), read=lambda _: None)
        for flags in ({"wheel_badge3": 0}, {mat.name: 1}):
            fh4_paint.apply(lib, Obj(path="", paint_flags=flags), wheel=True)
            self.assertFalse(hasattr(mat, "wheel_emblem"))
        for name in ("wheel_badge", "detail", "wheel_badge2"):
            self.assertIsNone(fh4_emblems.diffuse(self.ns, aftermarket(name, cutout=True)))
        for folder in ("mfr", "symbols", "mfr_partsbrands"):
            mat.params.parameters[3165326196].path = PATH.replace("mfr", folder)
            self.assertIsNone(fh4_emblems.diffuse(self.ns, mat))
        mat = aftermarket("detail2", cutout=False)
        del mat.params.parameters[3780761211]
        self.assertIsNone(fh4_emblems.diffuse(self.ns, mat))
        self.data = bc7(98)
        self.assertIsNone(fh4_emblems.diffuse(self.ns, aftermarket("detail2", cutout=False)))
        mat = aftermarket("detail2", cutout=True)
        mat.params.parameters[3165326196].path = PATH.replace(r"_library\textures\mfr", r"car\textures\symbols")
        self.assertIsNone(fh4_emblems.diffuse(self.ns, mat))

    def test_layered_standard_badge_preserves_emblem_uids_in_either_order(self):
        self.ns["Texture"].from_path = lambda path: Obj(buffer=self.data if path == PATH else bc7())
        previous = wheel_plan(self.ns, [material()])
        for cap_first in (True, False):
            logo, cap = material(), diffuse()
            cap.name = "wheel_badge|lf"
            cap.params.parameters[3165326196].path = PATH.replace("mfr", "mfr_model")
            plan = wheel_plan(self.ns, [cap, logo] if cap_first else [logo, cap])
            self.assertEqual(list(plan.textures), ["wheel_emblem.0", "wheel_emblem.1"])
            self.assertEqual(plan.textures["wheel_emblem.0"], previous.textures["wheel_emblem.0"])
            self.assertEqual(installed_uids(plan, "wheel_emblem.0"), installed_uids(previous, "wheel_emblem.0"))

    def test_symbol_sheets_require_the_verified_library_slot_and_linear_cutout(self):
        for slot, path in (("detail2|lf", LOCAL), ("wheel_badge2|lr", SHARED)):
            self.data = bc7(98)
            mat = symbols(slot, path)
            plan = wheel_plan(self.ns, [mat])
            self.assertEqual(mat.wheel_emblem, fh4_emblems.Diffuse(self.data))
            self.assertEqual(plan.materials["wheel_emblem.0"][1].clip, 0.5)
            for other in (path.replace("doortags", "symbols_embossed"), path.replace("symbols", "livery")):
                self.assertIsNone(fh4_emblems.diffuse(self.ns, symbols(slot, other)))
            mat.params.parameters[3780761211].value = False
            self.assertIsNone(fh4_emblems.diffuse(self.ns, mat))
            self.data = bc7(99)
            self.assertIsNone(fh4_emblems.diffuse(self.ns, symbols(slot, path)))
        self.data = bc7(98)
        for slot, path in (
            ("detail2", SHARED),
            ("detail2", LOCAL.replace(r"\car\textures", r"\_library\textures")),
            ("wheel_badge2", LOCAL),
            ("wheel_badge3", SHARED),
        ):
            self.assertIsNone(fh4_emblems.diffuse(self.ns, symbols(slot, path)))

    def test_embossed_uses_diffuse_rgb_and_separate_bc4_even_with_zero_colour_alpha(self):
        for path in (LOCAL, SHARED):
            mat = embossed(path)
            plan = wheel_plan(self.ns, [mat], inset=0.25)
            self.assertEqual(mat.wheel_emblem, fh4_emblems.Embossed((137, 255, 0), self.data))
            texture = plan.textures["wheel_emblem.0"]
            self.assertEqual(texture[128:136] + texture[144:152], self.data[148:])
            self.assertEqual(plan.materials["wheel_emblem.0"][1].clip, 0.5)

    def test_embossed_requires_constant_diffuse_black_emission_and_unit_opacity_uv(self):
        for key in embossed().params.parameters:
            mat = embossed()
            del mat.params.parameters[key]
            self.assertIsNone(fh4_emblems.image(self.ns, mat))
        for key, value in ((83425786, True), (4285728127, True), (2797540840, False), (1334899531, (2, 1))):
            mat = embossed()
            mat.params.parameters[key].value = value
            self.assertIsNone(fh4_emblems.image(self.ns, mat))
        for key in (1770825295, 2582529718):
            mat = embossed()
            mat.params.parameters[key].path = PATH
            self.assertIsNone(fh4_emblems.image(self.ns, mat))
        self.data = bc7(98)
        self.assertIsNone(fh4_emblems.image(self.ns, embossed()))

    def test_joined_embossed_spelling_requires_a_local_opacity_sheet(self):
        mat = embossed(LOCAL)
        opacity = mat.params.parameters[1770825295]
        path = opacity.path.replace("symbols_embossed", "symbolsembossed")
        opacity.path = path
        self.assertEqual(fh4_emblems.image(self.ns, mat), fh4_emblems.image(self.ns, embossed(LOCAL)))
        for other in (
            path.replace("_opac_", "_diff_"),
            path.replace("_opac_", "_nrml_"),
            path.replace(r"\car\textures", r"\_library\textures"),
            path.replace(r"\car\textures", r"\_library\textures\variant"),
        ):
            opacity.path = other
            self.assertIsNone(fh4_emblems.image(self.ns, mat))

    def test_wide_sheet_keeps_whole_bc4_and_checks_the_last_mip_per_draw(self):
        w = 512
        header = dds.dds_header(w, w, 1, fourcc=b"DX10") + struct.pack("<5I", 80, 3, 0, 1, 0)
        blocks = np.arange(w * w // 16, dtype="<u8").tobytes()
        binding = fh4_emblems.Embossed((220, 220, 220), header + blocks)
        sections = {}
        # At 64x64, a sample 4 source pixels from the edge is on the
        # first texel centre. The Audi's U can exceed one at every level.
        for lod, x in ((1, 4), (2, 3.75), (3, 513)):
            uv = np.array([[x, 64], [508, 64], [64, 508]]) / w
            verts = [carbin.Vertex(tuple(p), (0, 0), tuple(t), (1, 0, 0)) for p, t in zip(np.eye(3), uv, strict=True)]
            fh4.add(sections, "wheel", lod, "rim", verts, np.arange(3), emblem=binding)
        plan = decals.Plan()
        fh4_emblems.plan(plan, sections.values(), {1, 2, 3})
        (route,) = plan.routes.values()
        self.assertEqual(route.lod, 1)
        self.assertEqual(route.uv[0, 0, 0], 4 / w)
        texture = plan.textures["wheel_emblem.0"]
        self.assertEqual(struct.unpack_from("<II", texture, 12), (w, w))
        self.assertEqual(np.frombuffer(texture, "V8", w * w // 8, 128)[::2].tobytes(), blocks)

    def test_whole_sheet_checks_binary16_rounding_at_last_mip(self):
        # Last texel centre at mip 3 rounds to U=1 on a 16384-wide sheet.
        w, h = 16384, 512
        binding = fh4_emblems.Embossed((220, 220, 220), dds.dds_header(w, h, 1, fourcc=b"DX10"))
        uv = np.array([[[8, 8], [w - 4, 8], [8, h - 8]]]) / (w, h)
        self.assertEqual(float(np.float16(uv[0, 1, 0])), 1)
        self.assertFalse(fh4_emblems._embossed_draws(binding, {1: (uv, 1)}))
        uv[0, 1, 0] = 1 - 8 / w
        self.assertTrue(fh4_emblems._embossed_draws(binding, {1: (uv, 1)}))

    def test_embossed_companion_can_prevent_cropping_but_not_exempt_outside_uvs(self):
        w = 512
        header = dds.dds_header(w, w, 1, fourcc=b"DX10") + struct.pack("<5I", 80, 3, 0, 1, 0)
        binding = fh4_emblems.Embossed((220, 220, 220), header + bytes(w * w // 2))
        sections = {}
        # The wide L2 triangle forces the original sheet. Only L1 has
        # room for the last mip's bilinear taps among the edge draws.
        for lod, lo, hi in ((1, 4.75, 32), (2, 8, 504), (3, 224, 513), (4, 1, 32)):
            uv = np.array([[lo, lo], [hi, lo], [lo, hi]]) / w
            verts = [carbin.Vertex(tuple(p), (0, 0), tuple(t), (1, 0, 0)) for p, t in zip(np.eye(3), uv, strict=True)]
            fh4.add(sections, "wheel", lod, "rim", verts, np.arange(3), emblem=binding)
        alone = decals.Plan()
        fh4_emblems.plan(alone, sections.values(), {1})
        self.assertEqual([r.lod for r in alone.routes.values()], [1])
        self.assertLess(len(alone.textures["wheel_emblem.0"]), w * w)
        together = decals.Plan()
        fh4_emblems.plan(together, sections.values(), {1, 2, 3, 4})
        self.assertEqual([r.lod for r in together.routes.values()], [1, 2])
        self.assertEqual(struct.unpack_from("<II", together.textures["wheel_emblem.0"], 12), (w, w))

    def test_unsafe_wide_draw_does_not_prevent_companion_crop(self):
        w = 512
        header = dds.dds_header(w, w, 1, fourcc=b"DX10") + struct.pack("<5I", 80, 3, 0, 1, 0)
        binding = fh4_emblems.Embossed((220, 220, 220), header + bytes(w * w // 2))
        sections = {}
        for lod, lo, hi in ((1, 1, 504), (2, 48, 80)):
            uv = np.array([[lo, lo], [hi, lo], [lo, hi]]) / w
            verts = [carbin.Vertex(tuple(p), (0, 0), tuple(t), (1, 0, 0)) for p, t in zip(np.eye(3), uv, strict=True)]
            fh4.add(sections, "wheel", lod, "rim", verts, np.arange(3), emblem=binding)
        plan = decals.Plan()
        fh4_emblems.plan(plan, sections.values(), {1, 2})
        self.assertEqual([r.lod for r in plan.routes.values()], [2])
        self.assertLess(len(plan.textures["wheel_emblem.0"]), w * w)

    def test_embossed_keeps_existing_centre_lock_uids_in_either_order(self):
        self.ns["Texture"].from_path = lambda path: Obj(buffer=bc7(98) if path == SHARED else self.data)
        ring = symbols("wheel_badge2", SHARED)
        previous = wheel_plan(self.ns, [ring], inset=0.25)
        for order in ([ring, embossed()], [embossed(), ring]):
            plan = wheel_plan(self.ns, order, inset=0.25)
            self.assertEqual(list(plan.textures), ["wheel_emblem.0", "wheel_emblem.1"])
            self.assertEqual(plan.textures["wheel_emblem.0"], previous.textures["wheel_emblem.0"])
            self.assertEqual(installed_uids(plan, "wheel_emblem.0"), installed_uids(previous, "wheel_emblem.0"))

    def test_embossed_uncropped_requires_the_bilinear_footprint_inside_one_tile(self):
        sections = {}
        binding = fh4_emblems.image(self.ns, embossed())
        # 8 by 4 cannot be cropped. V=3.5/4 and V=-0.125 both address
        # the bottom texel centre, in two different repeats.
        for lod, v in ((1, 3.5 / 4), (2, 3.75 / 4), (3, 0.25 / 4), (4, -0.125), (5, 1.01)):
            verts = [carbin.Vertex(tuple(p), (0, 0), (0.25 + p[0] / 2, v), (1, 0, 0)) for p in np.eye(3)]
            fh4.add(sections, "wheel", lod, "rim", verts, np.arange(3), emblem=binding)
        plan = decals.Plan()
        fh4_emblems.plan(plan, sections.values(), {1, 2, 3, 4, 5})
        self.assertEqual([r.lod for r in plan.routes.values()], [1, 4])
        self.assertEqual(list(plan.routes.values())[1].uv[0, 0, 1], -0.125)

    def test_embossed_crop_keeps_packed_uvs_and_compression_blocks_at_every_mip(self):
        w, h = 512, 256
        header = dds.dds_header(w, h, 1, fourcc=b"DX10") + struct.pack("<5I", 80, 3, 0, 1, 0)
        blocks = np.random.default_rng(0).bytes(w * h // 2)
        binding = fh4_emblems.Embossed((220, 220, 220), header + blocks)
        # Rounding after translation would move the first vertex. The
        # rightmost mip-3 tap needs the block beyond x=320.
        uv = np.array([[289.08, 80], [316.25, 80], [289.08, 112]]) / (w, h)
        verts = [carbin.Vertex(tuple(p), (0, 0), tuple(t), (1, 0, 0)) for p, t in zip(np.eye(3), uv, strict=True)]
        sections = {}
        fh4.add(sections, "wheel", 1, "rim", verts, np.arange(3), emblem=binding)
        plan = decals.Plan()
        fh4_emblems.plan(plan, sections.values(), {1})
        (route,) = plan.routes.values()
        cropped = plan.textures["wheel_emblem.0"]
        full = fh4_emblems._pack(binding.rgb, binding.mask)
        self.assertEqual(struct.unpack_from("<II", cropped, 12), (64, 128))
        np.testing.assert_array_equal(
            route.uv[0].astype("f2").astype(float) * (128, 64) + (256, 64),
            uv.astype("f2").astype(float) * (w, h),
        )
        self.assertEqual(struct.unpack_from("<I", cropped, 28)[0], dds.DEFAULT_MIPS)
        for i in range(dds.DEFAULT_MIPS):
            src = np.frombuffer(full, "V16", (w >> i) * (h >> i) // 16, dds.dds_size(w, h, i))
            dst = np.frombuffer(cropped, "V16", (128 >> i) * (64 >> i) // 16, dds.dds_size(128, 64, i))
            region = src.reshape(-1, w >> (i + 2))[16 >> i : 32 >> i, 64 >> i : 96 >> i]
            np.testing.assert_array_equal(dst, region.ravel())

    def test_short_sheet_repeated_triangles_keep_all_three_mips(self):
        # A 16-high sheet ends at mip 2. The taps span three 16-wide
        # blocks, so the power-of-two crop must start one block earlier.
        header = dds.dds_header(128, 16, 1, fourcc=b"DX10") + self.data[128:148]
        binding = fh4_emblems.Embossed((220, 220, 220), header + np.random.default_rng(1).bytes(128 * 16 // 2))
        uv = np.array([[87, 2], [126, 2], [87, 14]]) / (128, 16)
        sections = {}
        verts = [
            carbin.Vertex(tuple(p), (0, 0), tuple(t + tile), (1, 0, 0))
            for tile in ((0, 0), (2, -1))
            for p, t in zip(np.eye(3), uv, strict=True)
        ]
        fh4.add(sections, "wheel", 2, "rim", verts, np.arange(6), emblem=binding)
        plan = decals.Plan()
        fh4_emblems.plan(plan, sections.values(), {2})
        (route,) = plan.routes.values()
        for mapped in route.uv:
            np.testing.assert_array_equal(mapped * (64, 16) + (64, 0), uv * (128, 16))
        cropped = plan.textures[route.name]
        full = fh4_emblems._pack(binding.rgb, binding.mask)
        self.assertEqual(struct.unpack_from("<II", cropped, 12), (16, 64))
        self.assertEqual(struct.unpack_from("<I", cropped, 28)[0], 3)
        for i in range(3):
            src = np.frombuffer(full, "V16", 128 >> (2 * i), dds.dds_size(128, 16, i))
            dst = np.frombuffer(cropped, "V16", 64 >> (2 * i), dds.dds_size(64, 16, i))
            np.testing.assert_array_equal(dst, src.reshape(-1, 32 >> i)[:, 16 >> i :].ravel())

    def test_embossed_repeat_rejects_the_draw_if_any_triangle_straddles_a_seam(self):
        binding = fh4_emblems.Embossed((220, 220, 220), dds.dds_header(512, 512, 1, fourcc=b"DX10"))
        good = np.array([[2.25, -0.5], [2.5, -0.5], [2.25, -0.75]])
        # Crossing a tile, lacking mip-3 clearance, or rounding to a
        # seam in binary16 invalidates the whole draw.
        for shift, u in ((0, 1.75), (0, 2 + 3.75 / 512), (30, 32 + 4 / 512)):
            bad = good + (shift, 0)
            bad[0, 0] = u
            draws = {1: (good[None], 1), 2: (np.stack([good, bad]), 2)}
            self.assertEqual(list(fh4_emblems._embossed_draws(binding, draws)), [1])

    def test_repeated_crop_falls_back_if_binary16_would_change_the_gradient(self):
        # Near zero, negative U has finer precision than its positive
        # equivalent in the right half of the sheet.
        uv = np.array([[[-0.25, 0.25], [-0.01, 0.25], [-0.25, 0.5]]], dtype="f2").astype(float)
        self.assertIsNone(fh4_emblems._embossed_layout(uv, 512, 512))

    def test_embossed_crop_excludes_unsafe_draws_and_skips_empty_materials(self):
        w, h = 512, 256
        header = dds.dds_header(w, h, 1, fourcc=b"DX10") + struct.pack("<5I", 80, 3, 0, 1, 0)
        binding = fh4_emblems.Embossed((220, 220, 220), header + bytes(w * h // 2))
        sections = {}
        for lod, x in ((1, 5), (2, 3.75), (3, w - 32 - 3.75)):
            uv = np.array([[x, 48], [x + 32, 48], [x, 80]]) / (w, h)
            verts = [carbin.Vertex(tuple(p), (0, 0), tuple(t), (1, 0, 0)) for p, t in zip(np.eye(3), uv, strict=True)]
            fh4.add(sections, "wheel", lod, "rim", verts, np.arange(3), emblem=binding)
        # Mip zero fits. The last mip would need a texel outside the sheet.
        plan = decals.Plan()
        fh4_emblems.plan(plan, sections.values(), {1, 2, 3})
        self.assertEqual([r.lod for r in plan.routes.values()], [1])
        self.assertLess(len(plan.textures["wheel_emblem.0"]), w * h)
        rejected = decals.Plan()
        fh4_emblems.plan(rejected, sections.values(), {2, 3})
        self.assertFalse(rejected.routes)
        self.assertFalse(rejected.materials)
        self.assertFalse(rejected.textures)

    def test_shared_sheet_keeps_per_draw_uv_and_missing_rear_level(self):
        self.data = bc7(98)
        mat = symbols("detail2", LOCAL)
        mat.wheel_emblem = fh4_emblems.diffuse(self.ns, mat)
        sheets = Obj(uv=lambda *_args, **_kw: [(0.5, 0.5)] * 3)
        sections = {}
        for axle, lod, u in (("front", 1, 0.125), ("front", 3, 0.625), ("rear", 1, 0.25)):
            model = Obj(uvs=[[(u, -0.0078125), (u, 0), (u + 0.0625, 0)]])
            decoded = np.eye(3), np.eye(3), 0, np.arange(3)
            _, verts, idx, _ = fh4.mesh_data(model, None, mat, "wheel", 0, sheets, decoded=decoded)
            self.assertEqual([v.uv0 for v in verts], [(0.5, 0.5)] * 3)
            fh4.add(sections, axle, lod, "rim", verts, idx, emblem=mat.wheel_emblem)
        plan = decals.Plan()
        fh4_emblems.plan(plan, sections.values(), {1, 3})
        self.assertEqual(list(plan.textures), ["wheel_emblem.0"])
        self.assertEqual(
            [(r.lod, *r.uv[0, 0]) for r in plan.routes.values()],
            [(1, 0.125, 1.0078125), (3, 0.625, 1.0078125), (1, 0.25, 1.0078125)],
        )

    def test_linear_detail_preserves_ch2_badge_uids_in_either_order(self):
        self.ns["Texture"].from_path = lambda path: Obj(buffer=bc7(98) if path == PATH else self.data)
        previous = wheel_plan(self.ns, [badge()])
        for order in ([badge(), diffuse()], [diffuse(), badge()]):
            plan = wheel_plan(self.ns, order)
            self.assertEqual(list(plan.textures), ["wheel_badge.0", "wheel_emblem.1"])
            self.assertEqual(plan.textures["wheel_badge.0"], previous.textures["wheel_badge.0"])
            self.assertEqual(plan.materials["wheel_badge.0"], previous.materials["wheel_badge.0"])
            self.assertEqual(installed_uids(plan, "wheel_badge.0"), installed_uids(previous, "wheel_badge.0"))

    def test_nonfinite_artwork_uv_keeps_the_rim(self):
        verts = [carbin.Vertex(tuple(p), (0, 0), (np.nan, 0), (1, 0, 0)) for p in np.eye(3)]
        sections = {}
        fh4.add(sections, "front", 1, "rim", verts, np.arange(3), emblem=fh4_emblems.Diffuse(bc7()))
        plan = decals.Plan()
        fh4_emblems.plan(plan, sections.values(), {1})
        self.assertFalse(plan.routes)
        self.assertFalse(plan.textures)

    def test_ch2_requires_representable_denominator_when_tint_is_nonzero(self):
        mat = badge()
        # sRGB 4 rounds to 0 in five bits, 1 in six bits.
        small = fh4.paint.srgb_to_linear(4 / 255)
        mat.params.parameters[530277512].value = (2 * small, small, 1, 1)
        self.assertIsNone(fh4_emblems.badge(self.ns, mat))
        mat.params.parameters[2434032491].value = (0, 0.25, 0, 1)
        self.assertIsNotNone(fh4_emblems.badge(self.ns, mat))

    def _wheel_with_layer(self, rim_pts, emb_pts, emb_uvs, *, binding=None):
        # Front-facing triangles in Forza wheel space (rim face toward -x, fn_x < 0 -> DSF fn_x > 0).
        sections = {}
        rim_v = [carbin.Vertex(tuple(p), (0, 0), (0, 0), (-1, 0, 0)) for p in rim_pts]
        emb_v = [carbin.Vertex(tuple(p), (0, 0), tuple(uv), (-1, 0, 0)) for p, uv in zip(emb_pts, emb_uvs, strict=True)]
        fh4.add(sections, "wheel", 1, "rim", rim_v, np.arange(len(rim_v)))
        fh4.add(
            sections,
            "wheel",
            1,
            "rim",
            emb_v,
            np.arange(len(emb_v)),
            emblem=((255, 255, 255), self.data) if binding is None else binding,
        )
        return sections["wheel"]

    def test_grid_clearance_fixes_subgrid_flat_tie_and_leaves_rim_untouched(self):
        q = 1.0 / 4096.0
        # Forza wheel space: -x is outward. Rim at x = -100.05*q, emblem +0.25*q in front (-100.30*q).
        # Both quantize to DSF +100*q (exact coplanar tie).
        rim_pts = [(-100.05 * q, 0.0, 0.0), (-100.05 * q, 0.0, 0.05), (-100.05 * q, 0.05, 0.0)]
        emb_pts = [(-100.30 * q, 0.005, 0.005), (-100.30 * q, 0.005, 0.03), (-100.30 * q, 0.03, 0.005)]
        # Right half of self.data (u in [0.5, 1.0]) is opaque (alpha=255).
        emb_uvs = [(0.6, 0.2), (0.9, 0.2), (0.6, 0.8)]
        wheel = self._wheel_with_layer(rim_pts, emb_pts, emb_uvs)
        rim_before = [wheel.lod_vertices[i].position for i in wheel.subsections[0].indices]
        plan = decals.Plan()
        fh4_emblems.plan(plan, [wheel], {1})
        emb_sub = wheel.subsections[1]
        self.assertIn(id(emb_sub), plan.routes)
        self.assertEqual(len(plan.routes), 1)
        # Rim vertices stay untouched; emblem advances to DSF +101*q (Forza -101*q).
        self.assertEqual([wheel.lod_vertices[i].position for i in wheel.subsections[0].indices], rim_before)
        xs = [round(-wheel.lod_vertices[i].position[0] * 4096) for i in emb_sub.indices]
        self.assertEqual(xs, [101, 101, 101])
        # Second pass is idempotent (no further shift).
        old_len = len(wheel.lod_vertices)
        fh4_emblems._clear_grid(plan, [wheel], {1}, None)
        self.assertEqual(len(wheel.lod_vertices), old_len)

    def test_grid_clearance_fixes_sloped_bevel_inversion_and_respects_fit_phase(self):
        q = 1.0 / 4096.0
        # Sloped bevel: rim rises from x_dsf = 411.6*q at y=0 to 412.6*q at y=0.04 (rounds up to 412..413).
        # Emblem sits +0.4*q strictly in front (412.25*q at y=0.01 to 412.45*q at y=0.018), rounding down to 412!
        rim_pts = [(-411.6 * q, 0.0, 0.0), (-411.6 * q, 0.0, 0.04), (-412.6 * q, 0.04, 0.0)]
        emb_pts = [(-412.25 * q, 0.01, 0.005), (-412.25 * q, 0.01, 0.015), (-412.45 * q, 0.018, 0.005)]
        emb_uvs = [(0.6, 0.2), (0.9, 0.2), (0.6, 0.8)]
        # Unshifted phase (front): inverts behind quantized rim -> shifts by +1 grid step.
        front = self._wheel_with_layer(rim_pts, emb_pts, emb_uvs)
        plan_f = decals.Plan()
        fh4_emblems.plan(plan_f, [front], {1}, fits={id(front): (1.0, 1.0, 0.0, 0.0, 0.0)})
        self.assertEqual(
            [round(-front.lod_vertices[i].position[0] * 4096) for i in front.subsections[1].indices], [413, 413, 413]
        )
        # Phase-shifted axle (cx = -0.35*q): rim rounds down (411.25->411, 412.25->412), emblem rounds up (411.9->412, 412.1->412).
        rear = self._wheel_with_layer(rim_pts, emb_pts, emb_uvs)
        orig_sub = rear.subsections[1]
        plan_r = decals.Plan()
        fh4_emblems.plan(plan_r, [rear], {1}, fits={id(rear): (1.0, 1.0, -0.35 * q, 0.0, 0.0)})
        self.assertIs(rear.subsections[1], orig_sub)

    def test_grid_clearance_ignores_transparent_occluded_penetrating_and_opaque_layers(self):
        q = 1.0 / 4096.0
        rim_pts = [(-100.05 * q, 0.0, 0.0), (-100.05 * q, 0.0, 0.05), (-100.05 * q, 0.05, 0.0)]
        emb_pts = [(-100.30 * q, 0.005, 0.005), (-100.30 * q, 0.005, 0.03), (-100.30 * q, 0.03, 0.005)]
        # Transparent half of self.data (u in [0.0, 0.45], alpha=0): untouched.
        w_trans = self._wheel_with_layer(rim_pts, emb_pts, [(0.1, 0.2), (0.4, 0.2), (0.1, 0.8)])
        orig_t = w_trans.subsections[1]
        fh4_emblems.plan(decals.Plan(), [w_trans], {1})
        self.assertIs(w_trans.subsections[1], orig_t)
        # Source-occluded (emblem behind rim in source): untouched.
        occ_pts = [(-99.80 * q, 0.005, 0.005), (-99.80 * q, 0.005, 0.03), (-99.80 * q, 0.03, 0.005)]
        w_occ = self._wheel_with_layer(rim_pts, occ_pts, [(0.6, 0.2), (0.9, 0.2), (0.6, 0.8)])
        orig_o = w_occ.subsections[1]
        fh4_emblems.plan(decals.Plan(), [w_occ], {1})
        self.assertIs(w_occ.subsections[1], orig_o)
        # Penetrating edge (one corner behind rim, two in front): untouched.
        pen_pts = [(-99.90 * q, 0.005, 0.005), (-100.30 * q, 0.005, 0.03), (-100.30 * q, 0.03, 0.005)]
        w_pen = self._wheel_with_layer(rim_pts, pen_pts, [(0.6, 0.2), (0.9, 0.2), (0.6, 0.8)])
        orig_p = w_pen.subsections[1]
        fh4_emblems.plan(decals.Plan(), [w_pen], {1})
        self.assertIs(w_pen.subsections[1], orig_p)
        # Opaque Badge (clip < 0): untouched.
        opaque_binding = fh4_emblems.Badge((200, 200, 200), self.data, (0.5, 0.5, 0.5), (1.0, 1.0))
        w_op = self._wheel_with_layer(rim_pts, emb_pts, [(0.6, 0.2), (0.9, 0.2), (0.6, 0.8)], binding=opaque_binding)
        orig_b = w_op.subsections[1]
        fh4_emblems.plan(decals.Plan(), [w_op], {1})
        self.assertIs(w_op.subsections[1], orig_b)

    def test_grid_clearance_handles_shared_emblem_forked_across_axles_and_half_ticks(self):
        from dataclasses import replace

        q = 1.0 / 4096.0
        # Exact .5 tick on emblem (100.5*q -> rint 100) over rim at 100.4*q (rint 100): must advance to 101.
        rim_pts = [(-100.4 * q, 0.0, 0.0), (-100.4 * q, 0.0, 0.05), (-100.4 * q, 0.05, 0.0)]
        emb_pts = [(-100.5 * q, 0.005, 0.005), (-100.5 * q, 0.005, 0.03), (-100.5 * q, 0.03, 0.005)]
        front = self._wheel_with_layer(rim_pts, emb_pts, [(0.6, 0.2), (0.9, 0.2), (0.6, 0.8)])
        # Fork like fh4.read_parts does for shared rims with distinct rear rotors (extra trailing vertex).
        rear = replace(
            front,
            lod_vertices=[*front.lod_vertices, carbin.Vertex((0.0, 0.0, 0.0), (0, 0), (0, 0), (-1, 0, 0))],
            subsections=front.subsections.copy(),
        )
        old_id = id(front.subsections[1])
        self.assertIs(front.subsections[1], rear.subsections[1])
        plan = decals.Plan()
        fh4_emblems.plan(plan, [front, rear], {1})
        self.assertNotIn(old_id, plan.routes)
        self.assertIn(id(front.subsections[1]), plan.routes)
        self.assertIn(id(rear.subsections[1]), plan.routes)
        self.assertIsNot(front.subsections[1], rear.subsections[1])
        for sec in (front, rear):
            xs = [round(-sec.lod_vertices[i].position[0] * 4096) for i in sec.subsections[1].indices]
            self.assertEqual(xs, [101, 101, 101])

    def test_grid_clearance_computes_multistep_deficit_when_sloped_bevel_exceeds_one_quantum(self):
        q = 1.0 / 4096.0
        # Steep bevel (dx/dy = 3): rim at x = 100 + 3*(y - 0.49), emblem +0.1*q strictly in front.
        # Rim y=0.49 rounds down to 0 (shifting x_R_q up by +1.47*q); emblem y=1.51 rounds up to 2
        # (shifting x_E_q down by -1.47*q), producing a >2-quantum deficit.
        rim_pts = [(-100.0 * q, 0.49 * q, 0.0), (-100.0 * q, 0.49 * q, 10.0 * q), (-112.0 * q, 4.49 * q, 0.0)]
        emb_pts = [(-103.16 * q, 1.51 * q, 1.0 * q), (-103.16 * q, 1.51 * q, 6.0 * q), (-109.16 * q, 3.51 * q, 1.0 * q)]
        wheel = self._wheel_with_layer(rim_pts, emb_pts, [(0.6, 0.2), (0.9, 0.2), (0.6, 0.8)])
        plan = decals.Plan()
        fh4_emblems.plan(plan, [wheel], {1})
        emb_sub = wheel.subsections[1]
        pos = carbin.pool_arrays(wheel.lod_vertices)[0]
        etris, ff = fh4_emblems._transform_wheel_tris(pos, emb_sub.tri_array(), fh4_emblems._DEFAULT_FIT)
        rtris = fh4_emblems._rim_triangles(wheel, emb_sub, fh4_emblems._DEFAULT_FIT)
        self.assertEqual(
            fh4_emblems._grid_steps(etris, plan.routes[id(emb_sub)].uv[ff], rtris, plan.textures["wheel_emblem.0"]), 0
        )
        xs = [round(-wheel.lod_vertices[i].position[0] * 4096) for i in emb_sub.indices]
        self.assertGreaterEqual(xs[0] - 103, 2)

    def test_clip_halfspace_never_extrapolates_near_negative_boundary(self):
        # Negative values straddling -_CLIP_EPS must yield an empty polygon rather than
        # extrapolating t = d0 / (d0 - d1) outside [0, 1].
        eps = fh4_emblems._CLIP_EPS
        poly = [(0.0, 0.0), (0.0, 0.05), (0.05, 0.0)]
        # d(y, z) = -0.5*eps - 20*eps*z: d = -0.5*eps at z=0, d = -1.5*eps at z=0.05 (all < 0).
        self.assertEqual(fh4_emblems._clip_halfspace(poly, -0.5 * eps, 0.0, -20.0 * eps), [])

        # End-to-end _pair_inv_min check: quantized clearance is strictly > _CLIP_EPS everywhere
        # (g_q in [1.5*eps, 2.5*eps]) so -g_q + eps is strictly negative and straddles -_CLIP_EPS.
        q = 1.0 / 4096.0
        tr = np.array([[100.0 * q, 0.0, 0.0], [100.0 * q, 0.0, 0.05], [100.0 * q, 0.05, 0.0]], dtype=np.float64)
        te = np.array([[101.0 * q, 0.0, 0.0], [101.0 * q, 0.0, 0.05], [101.0 * q, 0.05, 0.0]], dtype=np.float64)
        pe, peq = fh4_emblems._plane(te), (100.0 * q + 1.5 * eps, 0.0, 20.0 * eps)
        self.assertIsNone(fh4_emblems._pair_inv_min(te, te, tr, tr, pe, peq))

    def test_grid_clearance_keeps_unshifted_axle_route_when_only_one_forked_axle_shifts(self):
        from dataclasses import replace

        q = 1.0 / 4096.0
        # Sloped bevel: shifts on front (cx=0) but already clears on rear (cx=-0.35*q).
        rim_pts = [(-411.6 * q, 0.0, 0.0), (-411.6 * q, 0.0, 0.04), (-412.6 * q, 0.04, 0.0)]
        emb_pts = [(-412.25 * q, 0.01, 0.005), (-412.25 * q, 0.01, 0.015), (-412.45 * q, 0.018, 0.005)]
        front = self._wheel_with_layer(rim_pts, emb_pts, [(0.6, 0.2), (0.9, 0.2), (0.6, 0.8)])
        rear = replace(
            front,
            lod_vertices=[*front.lod_vertices, carbin.Vertex((0.0, 0.0, 0.0), (0, 0), (0, 0), (-1, 0, 0))],
            subsections=front.subsections.copy(),
        )
        old_sub = front.subsections[1]
        old_id = id(old_sub)
        self.assertIs(rear.subsections[1], old_sub)
        plan = decals.Plan()
        fh4_emblems.plan(
            plan,
            [front, rear],
            {1},
            fits={
                id(front): (1.0, 1.0, 0.0, 0.0, 0.0),
                id(rear): (1.0, 1.0, -0.35 * q, 0.0, 0.0),
            },
        )
        # Rear kept the shared Emblem so old_id must remain in plan.routes alongside front's new_id.
        self.assertIs(rear.subsections[1], old_sub)
        self.assertIsNot(front.subsections[1], old_sub)
        self.assertIn(old_id, plan.routes)
        self.assertIn(id(front.subsections[1]), plan.routes)
        self.assertEqual(
            [round(-front.lod_vertices[i].position[0] * 4096) for i in front.subsections[1].indices], [413, 413, 413]
        )

    def test_grid_clearance_wraps_negative_and_over_one_uvs_in_has_ink(self):
        # Right half (u in [0.5, 1.0]) of self.data is opaque; left half ([0.0, 0.5)) is transparent.
        q = 1.0 / 4096.0
        te = np.array([[100.0 * q, 0.0, 0.0], [100.0 * q, 0.0, 0.05], [100.0 * q, 0.05, 0.0]], dtype=np.float64)
        poly = [(0.005, 0.005), (0.005, 0.03), (0.03, 0.005)]
        plan = decals.Plan()
        w_tmp = self._wheel_with_layer(
            [(-100.05 * q, 0.0, 0.0), (-100.05 * q, 0.0, 0.05), (-100.05 * q, 0.05, 0.0)],
            [(-100.30 * q, 0.005, 0.005), (-100.30 * q, 0.005, 0.03), (-100.30 * q, 0.03, 0.005)],
            [(0.6, 0.2), (0.9, 0.2), (0.6, 0.8)],
        )
        fh4_emblems.plan(plan, [w_tmp], {1})
        alpha_pos = fh4_emblems._alpha_mask(plan.textures["wheel_emblem.0"])
        # Negative UV wrapping into [0.6, 0.9] -> ink present.
        uv_neg_ink = np.array([[-0.4, -0.8], [-0.1, -0.8], [-0.4, -0.2]], dtype=np.float64)
        self.assertTrue(fh4_emblems._has_ink(poly, te, uv_neg_ink, alpha_pos))
        # >1 UV wrapping into [0.6, 0.9] -> ink present.
        uv_pos_ink = np.array([[1.6, 2.2], [1.9, 2.2], [1.6, 2.8]], dtype=np.float64)
        self.assertTrue(fh4_emblems._has_ink(poly, te, uv_pos_ink, alpha_pos))
        # Negative UV wrapping into transparent [0.1, 0.4] -> no ink.
        uv_neg_clear = np.array([[-0.9, -0.8], [-0.6, -0.8], [-0.9, -0.2]], dtype=np.float64)
        self.assertFalse(fh4_emblems._has_ink(poly, te, uv_neg_clear, alpha_pos))

    def test_grid_clearance_odd_half_tick_non_unit_sx_packs_exact_step_via_encode_vertices_batch(self):
        import struct

        from dsfforza.convert.forza2dsf.vertices import encode_vertices_batch
        from dsfforza.convert.forza2dsf.wheels import wheel_point

        q = 1.0 / 4096.0
        sx, sr, cx = 1.137, 1.023, 0.015
        fit = (sx, sr, cx, 0.0, 0.0)
        # Sloped rim (dx/dy = 0.5): rim_src(y) = 100.265*q + 0.5*y, rim_q(y) = 101*q + 0.5*y.
        # Emblem vertices sit at odd .5 half-ticks (101.5*q -> rint 102, 103.5*q -> rint 104),
        # so emb_src(y) = 100.5*q + 0.5*y is strictly +0.235*q in front while emb_q ties rim_q.
        # Naive +1*q subtraction would land on 102.5*q / 104.5*q (still rint 102 / 104: 0 steps).
        rim_pts = [
            (cx - (100.51 * q) / sx, (0.49 * q) / sr, 0.0),
            (cx - (100.51 * q) / sx, (0.49 * q) / sr, (10.0 * q) / sr),
            (cx - (104.51 * q) / sx, (8.49 * q) / sr, 0.0),
        ]
        emb_pts = [
            (cx - (101.5 * q) / sx, (2.0 * q) / sr, (1.0 * q) / sr),
            (cx - (101.5 * q) / sx, (2.0 * q) / sr, (5.0 * q) / sr),
            (cx - (103.5 * q) / sx, (6.0 * q) / sr, (1.0 * q) / sr),
        ]
        wheel = self._wheel_with_layer(rim_pts, emb_pts, [(0.6, 0.2), (0.9, 0.2), (0.6, 0.8)])
        plan = decals.Plan()
        fh4_emblems.plan(plan, [wheel], {1}, fits={id(wheel): fit})
        emb_sub = wheel.subsections[1]
        pts = np.array([wheel_point(wheel.lod_vertices[i].position, fit) for i in emb_sub.indices], dtype=np.float32)
        n = len(pts)
        raw = encode_vertices_batch(
            32,
            pts,
            np.zeros((n, 2), dtype=np.float32),
            np.zeros((n, 2), dtype=np.float32),
            np.tile(np.array([[1.0, 0.0, 0.0]], dtype=np.float32), (n, 1)),
            [b"\x00\x00\x00\x01"] * n,
            np.ones(n, dtype=np.float32),
        )
        packed_x = [struct.unpack_from("<h", raw, i * 32)[0] for i in range(n)]
        # Odd half-ticks 101.5*q / 103.5*q shifted by +1 must pack to exact 103 / 105.
        self.assertEqual(packed_x, [103, 103, 105])

    def test_paint_cutout_colorgroup_uses_t16_bc4_and_colorgroup_rgb(self):
        for slot in ("wheel_emblem", "wheel_badge|lf", "wheel_badge3"):
            mat = paint_cutout_mat(slot)
            plan = wheel_plan(self.ns, [mat])
            expected_rgb = (round(fh4.paint.linear_to_srgb(0.5) * 255), 0, 0)
            self.assertEqual(mat.wheel_emblem, fh4_emblems.PaintCutout(expected_rgb, self.data))
            texture = plan.textures["wheel_emblem.0"]
            self.assertTrue(struct.unpack_from("<I", texture, 108)[0] & 0x8000)
            self.assertEqual(texture[128:136] + texture[144:152], self.data[148:])
            _, _, raw = dds.decode_dds(texture)
            self.assertEqual(list(raw[3:32:4]), [0] * 4 + [255] * 4)
            self.assertEqual(plan.materials["wheel_emblem.0"][1].clip, 0.5)

    def test_paint_cutout_rejects_wrong_switches_folders_and_formats(self):
        for key in paint_cutout_mat().params.parameters:
            mat = paint_cutout_mat()
            del mat.params.parameters[key]
            self.assertIsNone(fh4_emblems.paint_cutout(self.ns, mat))
        for key, value in (
            (1, True),
            (2, True),
            (3, False),
            (2518010538, True),
            (3494355569, True),
            (3780761211, False),
            (1948413061, 0.3),
            (1352962, (-0.1, 0, 0, 1)),
        ):
            mat = paint_cutout_mat()
            mat.params.parameters[key].value = value
            self.assertIsNone(fh4_emblems.paint_cutout(self.ns, mat))
        mat = paint_cutout_mat()
        mat.params.parameters[3719701651].path = PATH.replace("mfr", "amw_badges")
        self.assertIsNone(fh4_emblems.paint_cutout(self.ns, mat))
        self.data = bc7(99)
        self.assertIsNone(fh4_emblems.paint_cutout(self.ns, paint_cutout_mat()))

    def test_badge_simplemetal_supports_metallic_and_dielectric_branches(self):
        self.data = rgba8_dds()
        for metal, expected in ((True, (188, 137, 0)), (False, (137, 188, 0))):
            mat = badge_metal_mat("wheel_emblem", metal=metal)
            plan = wheel_plan(self.ns, [mat])
            self.assertEqual(mat.wheel_emblem, fh4_emblems.BadgeMetal(expected, self.data))
            texture = plan.textures["wheel_emblem.0"]
            self.assertTrue(struct.unpack_from("<I", texture, 108)[0] & 0x8000)
            _, _, raw = dds.decode_dds(texture)
            self.assertEqual(list(raw[3:32:4]), [0] * 4 + [255] * 4)
            self.assertEqual(plan.materials["wheel_emblem.0"][1].clip, 0.5)

    def test_badge_simplemetal_rejects_invalid_inputs(self):
        self.data = rgba8_dds()
        for key in (2485952580, 2560295535, 2797540840, 4192733069):
            mat = badge_metal_mat()
            del mat.params.parameters[key]
            self.assertIsNone(fh4_emblems.badge_metal(self.ns, mat))
        for key, value in ((2797540840, False), (2485952580, (2.0, 1.0)), (2560295535, 1)):
            mat = badge_metal_mat()
            mat.params.parameters[key].value = value
            self.assertIsNone(fh4_emblems.badge_metal(self.ns, mat))
        mat = badge_metal_mat()
        mat.params.parameters[4192733069].path = PATH.replace("mfr", "amw_badges")
        self.assertIsNone(fh4_emblems.badge_metal(self.ns, mat))
        for bad in (self.data[:-1], bc7(99)):
            self.data = bad
            self.assertIsNone(fh4_emblems.badge_metal(self.ns, badge_metal_mat()))

    def test_badge_diffuse_composites_metal_f0_clamped_diffuse_and_normal_alpha(self):
        # Exact normal-incidence inversion: R_fh4 = diff_lin * (1 - F0) + F0,
        # A = clip((R_fh4 - f0_dsf) / (1 - f0_dsf), 0, 1).
        f0_dsf = decals.spec("wheel_emblem", {}).gloss[2]

        def expect_srgb(diff_lin, f0):
            return [
                round(fh4.paint.linear_to_srgb(max(0.0, min(1.0, (d * (1 - f) + f - f0_dsf) / (1 - f0_dsf)))) * 255)
                for d, f in zip(diff_lin, f0, strict=True)
            ]

        nrm = rgba8_dds(8, 4, alphas=np.array([[255] * 4 + [0] * 4] * 4, dtype=np.uint8))
        w_hi = 254 / 255
        f0_right = tuple(0.5 * (1 - w_hi) + 0.04 * w_hi for _ in range(3))
        exp_left = expect_srgb((0.75, 0.02, 0.02), (0.5, 0.5, 0.5))
        exp_right = expect_srgb((0.75, 0.02, 0.02), f0_right)
        for fmt in (99, 98):
            diff = bc7(fmt, rgb=(254, 0, 0), alphas=(0, 254))
            self.ns["Texture"].from_path = lambda path, d=diff, n=nrm: Obj(buffer=n if "nrml" in path else d)
            mat = badge_diffuse_mat("wheel_badge", lerp=True, cutout=True)
            with patch.object(fh4_emblems, "_srgb", wraps=fh4_emblems._srgb) as pack:
                plan = wheel_plan(self.ns, [mat])
            pixels = pack.call_args.args[0]
            self.assertEqual(pixels[0, 0].tolist(), [*exp_left, 255])
            self.assertEqual(pixels[0, 4].tolist(), [*exp_right, 0])
            self.assertEqual(plan.materials["wheel_emblem.0"][1].clip, 0.5)

        # Mid-tone RGB (128, 64, 32) stays inside [0.02, 0.75] so DXGI 99 (sRGB) decodes
        # before clamping while DXGI 98 (linear) stays linear.
        for fmt, raw_lin in (
            (99, (fh4.paint.srgb_to_linear(128 / 255), fh4.paint.srgb_to_linear(64 / 255), 0.02)),
            (98, (128 / 255, 64 / 255, 32 / 255)),
        ):
            diff = bc7(fmt, rgb=(128, 64, 32), alphas=(254, 254))
            self.ns["Texture"].from_path = lambda path, d=diff, n=nrm: Obj(buffer=n if "nrml" in path else d)
            mat = badge_diffuse_mat("wheel_badge", lerp=False, cutout=True)
            with patch.object(fh4_emblems, "_srgb", wraps=fh4_emblems._srgb) as pack:
                wheel_plan(self.ns, [mat])
            self.assertEqual(pack.call_args.args[0][0, 0].tolist()[:3], expect_srgb(raw_lin, (0.04, 0.04, 0.04)))

    def test_badge_diffuse_inverted_endpoints_dielectric_both_ends_and_non_lerp_f0(self):
        f0_dsf = decals.spec("wheel_emblem", {}).gloss[2]

        def expect_srgb(diff_lin, f0):
            return [
                round(fh4.paint.linear_to_srgb(max(0.0, min(1.0, (d * (1 - f) + f - f0_dsf) / (1 - f0_dsf)))) * 255)
                for d, f in zip(diff_lin, f0, strict=True)
            ]

        nrm = rgba8_dds(8, 4, alphas=np.full((4, 8), 255, dtype=np.uint8))

        # 1. Inverted endpoints (MER_ProjectEAT_17 / POR_356ACoupe_59):
        # CB0[0][1] = 0.04 dielectric at t16.a==0, CB0[0][2]*CB0[0][3] = gold/chrome at t16.a==1.
        diff_inv = bc7(99, rgb=(0, 0, 0), alphas=(0, 254))
        self.ns["Texture"].from_path = lambda path: Obj(buffer=nrm if "nrml" in path else diff_inv)
        mat_inv = badge_diffuse_mat("detail2", lerp=True, cutout=True)
        mat_inv.params.parameters[2434032491].value = (0.04, 0.04, 0.04, 1.0)
        mat_inv.params.parameters[237580586].value = (1.0, 1.0, 1.0, 1.0)
        mat_inv.params.parameters[530277512].value = (1.0, 0.766, 0.336, 1.0)
        with patch.object(fh4_emblems, "_srgb", wraps=fh4_emblems._srgb) as pack:
            wheel_plan(self.ns, [mat_inv])
        pixels_inv = pack.call_args.args[0]
        # t16.a==0 black dielectric stays true black [0, 0, 0] (not lifted to gray).
        self.assertEqual(pixels_inv[0, 0].tolist()[:3], [0, 0, 0])
        # t16.a==254/255 takes the metallic gold CB0[0][2]*CB0[0][3].
        w_hi = 254 / 255
        f0_gold = tuple(0.04 * (1 - w_hi) + g * w_hi for g in (1.0, 0.766, 0.336))
        self.assertEqual(pixels_inv[0, 4].tolist()[:3], expect_srgb((0.02, 0.02, 0.02), f0_gold))

        # 2. Dielectric both ends with t16.a==0 bright red diffuse (HON_CivicTypeR_97 / SUB_WRXSTi_08):
        # t16.a only blends F0 (still 0.04) and never overwrites diffuse albedo with CB0[0][1].
        diff_red = bc7(99, rgb=(200, 0, 0), alphas=(0, 254))
        self.ns["Texture"].from_path = lambda path: Obj(buffer=nrm if "nrml" in path else diff_red)
        mat_diel = badge_diffuse_mat("wheel_emblem", lerp=True, cutout=True)
        mat_diel.params.parameters[2434032491].value = (0.04, 0.04, 0.04, 1.0)
        mat_diel.params.parameters[237580586].value = (1.0, 1.0, 1.0, 1.0)
        mat_diel.params.parameters[530277512].value = (0.04, 0.04, 0.04, 1.0)
        with patch.object(fh4_emblems, "_srgb", wraps=fh4_emblems._srgb) as pack:
            wheel_plan(self.ns, [mat_diel])
        red_lin = fh4.paint.srgb_to_linear(200 / 255)
        self.assertEqual(
            pack.call_args.args[0][0, 0].tolist()[:3], expect_srgb((red_lin, 0.02, 0.02), (0.04, 0.04, 0.04))
        )

        # 3. [9].z==False reads CB0[0][2]*CB0[0][3] (PS line 150) rather than hardcoding 0.04.
        diff_blk = bc7(99, rgb=(0, 0, 0), alphas=(0, 254))
        self.ns["Texture"].from_path = lambda path: Obj(buffer=nrm if "nrml" in path else diff_blk)
        mat_nolerp = badge_diffuse_mat("wheel_badge", lerp=False, cutout=True)
        del mat_nolerp.params.parameters[2434032491]
        mat_nolerp.params.parameters[237580586].value = (1.0, 1.0, 1.0, 1.0)
        mat_nolerp.params.parameters[530277512].value = (0.8, 0.8, 0.8, 1.0)
        with patch.object(fh4_emblems, "_srgb", wraps=fh4_emblems._srgb) as pack:
            wheel_plan(self.ns, [mat_nolerp])
        self.assertEqual(pack.call_args.args[0][0, 0].tolist()[:3], expect_srgb((0.02, 0.02, 0.02), (0.8, 0.8, 0.8)))

    def test_badge_diffuse_dielectric_only_opaque_and_mismatched_normal_size(self):
        f0_dsf = decals.spec("wheel_emblem", {}).gloss[2]
        diff = bc7(99, rgb=(254, 0, 0), alphas=(0, 254))
        small_nrm = rgba8_dds(4, 4, alphas=np.array([[0, 0, 255, 255]] * 4, dtype=np.uint8))
        self.ns["Texture"].from_path = lambda path: Obj(buffer=small_nrm if "nrml" in path else diff)

        # [9].z=False ignores CB0[0][1] and uses CB0[0][2]*CB0[0][3]=0.04, resizing 4x4 t23 to 8x4.
        mat_diel = badge_diffuse_mat("detail2", lerp=False, cutout=True)
        del mat_diel.params.parameters[2434032491]
        with patch.object(fh4_emblems, "_srgb", wraps=fh4_emblems._srgb) as pack:
            plan = wheel_plan(self.ns, [mat_diel])
        pixels = pack.call_args.args[0]
        exp_r = round(fh4.paint.linear_to_srgb((0.75 * 0.96 + 0.04 - f0_dsf) / (1 - f0_dsf)) * 255)
        self.assertEqual(pixels[0, 0].tolist()[:3], [exp_r, 0, 0])
        self.assertEqual(pixels[0, 0, 3], 0)
        self.assertEqual(pixels[0, 7, 3], 255)
        self.assertEqual(plan.materials["wheel_emblem.0"][1].clip, 0.5)

        # [10].z=False produces opaque wheel_badge.0 with clip=-1 and alpha=255 even without t23.
        mat_opaque = badge_diffuse_mat("wheel_badge", lerp=True, cutout=False)
        del mat_opaque.params.parameters[4192733069]
        with patch.object(fh4_emblems, "_srgb", wraps=fh4_emblems._srgb) as pack:
            plan_op = wheel_plan(self.ns, [mat_opaque])
        pixels_op = pack.call_args.args[0]
        self.assertTrue((pixels_op[:, :, 3] == 255).all())
        self.assertEqual(list(plan_op.textures), ["wheel_badge.0"])
        self.assertEqual(plan_op.materials["wheel_badge.0"][1].clip, -1.0)

    def test_constant_badges_use_distinct_diffuse_weights_and_alpha(self):
        nrm = rgba8_dds(alphas=np.array([64, 102, 153, 200] * 2))
        self.ns["Texture"].from_path = lambda path: Obj(buffer=nrm if "nrml" in path else self.data)
        dsf = decals.spec("wheel_emblem", {}).gloss[2]

        def expected(colour, f0):
            r = np.array(colour) * (1 - np.array(f0)) + f0
            return np.rint(255 * fh4.paint.encode_srgb(np.clip((r - dsf) / (1 - dsf), 0, 1))).tolist()

        # Include another emblem to exercise the Civic's layered dispatch.
        with patch.object(fh4_emblems, "_srgb", wraps=fh4_emblems._srgb) as pack:
            plan = wheel_plan(self.ns, [clc_badge(), material()])
        self.assertEqual(set(plan.materials), {"wheel_emblem.0", "wheel_emblem.1"})
        pixels = pack.call_args.args[0]
        self.assertEqual(pixels[0, 0, :3].tolist(), expected((0, 0, 0), (0.55, 0.56, 0.55)))
        self.assertEqual(pixels[0, 4, :3].tolist(), expected((0.5776, 0, 0), 0.04))
        self.assertEqual(pixels[0, :4, 3].tolist(), [0, 64, 191, 255])
        with patch.object(fh4_emblems, "_srgb", wraps=fh4_emblems._srgb) as pack:
            wheel_plan(self.ns, [constant_badge()])
        pixels = pack.call_args.args[0]
        for x, f0 in ((0, 0.5), (4, 0.04)):
            self.assertEqual(pixels[0, x, :3].tolist(), expected((0.007, 0.25, 0.9), f0))
        self.assertEqual(pixels[0, :4, 3].tolist(), [64, 102, 153, 200])

    def test_clc_mapped_diffuse_uses_unscaled_t17_and_its_alpha(self):
        mat = clc_badge()
        fields = mat.params.parameters
        fields[94634471].value = True
        fields[2165207588] = Obj(path=PATH)
        del fields[1661209993], fields[70589296], fields[734603102]
        nrm = rgba8_dds(alphas=255)
        data = bc7(99, rgb=(254, 128, 0), alphas=(0, 128))
        self.ns["Texture"].from_path = lambda path: Obj(buffer=nrm if "nrml" in path else data)
        with patch.object(fh4_emblems, "_srgb", wraps=fh4_emblems._srgb) as pack:
            wheel_plan(self.ns, [mat])
        pixels = pack.call_args.args[0]
        dsf = decals.spec("wheel_emblem", {}).gloss[2]
        for x, weight in ((0, 0), (4, 128 / 255)):
            diffuse = np.array([0.75, fh4.paint.srgb_to_linear(128 / 255), 0]) * weight
            f0 = np.array([0.55, 0.56, 0.55]) * (1 - weight) + 0.04 * weight
            albedo = (diffuse * (1 - f0) + f0 - dsf) / (1 - dsf)
            self.assertEqual(pixels[0, x, :3].tolist(), np.rint(255 * fh4.paint.encode_srgb(albedo)).tolist())
        # [7].y and .z off force w = 1 and coverage = 1, even on the alpha-zero block.
        fields[145932671].value = fields[3417561480].value = False
        del fields[4192733069], fields[530277512]
        with patch.object(fh4_emblems, "_srgb", wraps=fh4_emblems._srgb) as pack:
            plan = wheel_plan(self.ns, [mat])
        self.assertEqual(plan.materials["wheel_badge.0"][1].clip, -1)
        pixels = pack.call_args.args[0]
        self.assertEqual(pixels[0, 0].tolist(), pixels[0, 4].tolist())
        self.assertEqual(pixels[0, 0, 3], 255)
        self.assertGreater(pixels[0, 0, 0], 0)
        fields[2165207588].path = LOCAL
        self.assertIsNone(fh4_emblems.wheel_badge(self.ns, mat))

    def test_constant_badge_aftermarket_gloss_reads_linear_red(self):
        mat = constant_badge()
        fields = mat.params.parameters
        for key in (2837404023, 4192733069):
            fields[key].path = fields[key].path.replace("mfr", "amw_badges")
        nrm = rgba8_dds(4, 4)
        data = bc7(99, rgb=(128, 64, 0), alphas=(0, 254))
        self.ns["Texture"].from_path = lambda path: Obj(buffer=nrm if "nrml" in path else data)
        binding = fh4_emblems.wheel_badge(self.ns, mat)
        _, weight, shape = fh4_emblems._badge_inputs(binding)
        self.assertEqual(shape, (4, 4))
        np.testing.assert_allclose(weight, fh4.paint.srgb_to_linear(128 / 255))

    def test_clc_bc5_normal_has_no_alpha_channel(self):
        mat = clc_badge()
        normal = dds.dds_header(8, 4, 1, fourcc=b"DX10") + struct.pack("<5I", 83, 3, 0, 1, 0) + bytes(32)
        self.ns["Texture"].from_path = lambda path: Obj(buffer=normal if "nrml" in path else self.data)
        plan = wheel_plan(self.ns, [mat])
        self.assertEqual(plan.materials["wheel_badge.0"][1].clip, -1)
        normal = normal[:-1]
        self.assertIsNone(fh4_emblems.wheel_badge(self.ns, mat))

    def test_constant_badge_uses_only_enabled_maps(self):
        mat = constant_badge()
        mat.params.parameters[2797540840].value = False
        del mat.params.parameters[4192733069]
        plan = wheel_plan(self.ns, [mat])
        self.assertEqual(plan.materials["wheel_badge.0"][1].clip, -1)
        mat = constant_badge()
        mat.params.parameters[1898331831].value = False
        del mat.params.parameters[2837404023]
        self.ns["Texture"].from_path = lambda _: Obj(buffer=rgba8_dds())
        self.assertEqual(wheel_plan(self.ns, [mat]).materials["wheel_emblem.0"][1].clip, 0.5)

    def test_new_badges_follow_existing_ch1_uids_in_either_order(self):
        normal, diffuse_map = rgba8_dds(), bc7()
        self.ns["Texture"].from_path = lambda path: Obj(
            buffer=normal if "nrml" in path else self.data if "glos" in path else diffuse_map
        )
        existing = badge_diffuse_mat("wheel_emblem")
        original = wheel_plan(self.ns, [existing]).textures["wheel_emblem.0"]
        for new in (clc_badge(), constant_badge()):
            for pair in ([new, existing], [existing, new]):
                textures = wheel_plan(self.ns, pair).textures
                self.assertEqual(textures["wheel_emblem.0"], original)
                self.assertNotEqual(textures["wheel_emblem.1"], original)

    def test_constant_badges_reject_unsupported_inputs(self):
        self.ns["Texture"].from_path = lambda path: Obj(buffer=rgba8_dds() if "nrml" in path else self.data)
        for make, switches, colour, tiling, mask in (
            (clc_badge, (94634471, 145932671, 3417561480), 1661209993, 734603102, 70589296),
            (constant_badge, (83425786, 259058124), 4111874494, 1711498804, 2837404023),
        ):
            for key in (*switches, colour, tiling, mask, 4192733069, 2434032491, 530277512):
                mat = make()
                del mat.params.parameters[key]
                self.assertIsNone(fh4_emblems.wheel_badge(self.ns, mat), key)
            for key, value in ((tiling, (2, 1)), (colour, (0, 0, np.nan)), (switches[0], 0)):
                mat = make()
                mat.params.parameters[key].value = value
                self.assertIsNone(fh4_emblems.wheel_badge(self.ns, mat))
            for path in (LOCAL, PATH.replace("badge", "badge_nrml")):
                mat = make()
                mat.params.parameters[mask].path = path
                self.assertIsNone(fh4_emblems.wheel_badge(self.ns, mat))

    def test_badge_diffuse_rejects_invalid_switches_tiling_and_folders(self):
        diff = bc7(99)
        nrm = rgba8_dds()
        self.ns["Texture"].from_path = lambda path: Obj(buffer=nrm if "nrml" in path else diff)
        for key, value in (
            (83425786, False),
            (259058124, True),
            (1972415244, (2.0, 1.0)),
            (2485952580, (2.0, 1.0)),
            (1898331831, 1),
            (2797540840, 1),
            (530277512, (2.0, 0.0, 0.0, 1.0)),
        ):
            mat = badge_diffuse_mat()
            mat.params.parameters[key].value = value
            self.assertIsNone(fh4_emblems.badge_diffuse(self.ns, mat))
        for missing_key in (237580586, 530277512):
            mat = badge_diffuse_mat(lerp=False)
            del mat.params.parameters[missing_key]
            self.assertIsNone(fh4_emblems.badge_diffuse(self.ns, mat))
        mat = badge_diffuse_mat()
        mat.params.parameters[2165207588].path = PATH.replace("mfr", "amw_badges")
        self.assertIsNone(fh4_emblems.badge_diffuse(self.ns, mat))
        mat = badge_diffuse_mat()
        mat.params.parameters[4192733069].path = PATH.replace("mfr", "amw_badges")
        self.assertIsNone(fh4_emblems.badge_diffuse(self.ns, mat))

    def test_new_badge_types_preserve_existing_uids_in_either_order(self):
        # POR_Raymond_17 scenario: existing Diffuse wheel_badge2 stays wheel_emblem.0,
        # new BadgeMetal wheel_emblem appends as wheel_emblem.1.
        nrm = rgba8_dds()
        diff = bc7(98)
        self.ns["Texture"].from_path = lambda path: Obj(buffer=nrm if "mfr_model" in path else diff)
        ring = symbols("wheel_badge2", SHARED)
        rs_cap = badge_metal_mat("wheel_emblem")
        previous = wheel_plan(self.ns, [ring])
        for order in ([ring, rs_cap], [rs_cap, ring]):
            plan = wheel_plan(self.ns, order)
            self.assertEqual(list(plan.textures), ["wheel_emblem.0", "wheel_emblem.1"])
            self.assertEqual(plan.textures["wheel_emblem.0"], previous.textures["wheel_emblem.0"])
            self.assertEqual(installed_uids(plan, "wheel_emblem.0"), installed_uids(previous, "wheel_emblem.0"))

    def test_new_cutouts_inherit_grid_clearance_while_opaque_badge_diffuse_stays_unshifted(self):
        q = 1.0 / 4096.0
        rim_pts = [(-100.05 * q, 0.0, 0.0), (-100.05 * q, 0.0, 0.05), (-100.05 * q, 0.05, 0.0)]
        emb_pts = [(-100.30 * q, 0.005, 0.005), (-100.30 * q, 0.005, 0.03), (-100.30 * q, 0.03, 0.005)]
        emb_uvs = [(0.6, 0.2), (0.9, 0.2), (0.6, 0.8)]
        # BadgeMetal cutout shifts by +1 grid step to clear the flat tie.
        metal_binding = fh4_emblems.BadgeMetal((220, 220, 220), rgba8_dds())
        wheel_cut = self._wheel_with_layer(rim_pts, emb_pts, emb_uvs, binding=metal_binding)
        fh4_emblems.plan(decals.Plan(), [wheel_cut], {1})
        self.assertEqual(
            [round(-wheel_cut.lod_vertices[i].position[0] * 4096) for i in wheel_cut.subsections[1].indices],
            [101, 101, 101],
        )
        # Opaque BadgeDiffuse (clip < 0) stays unshifted.
        opaque_binding = fh4_emblems.BadgeDiffuse(bc7(99), None, (0.5, 0.5, 0.5), (0.04, 0.04, 0.04), cutout=False)
        wheel_op = self._wheel_with_layer(rim_pts, emb_pts, emb_uvs, binding=opaque_binding)
        orig_sub = wheel_op.subsections[1]
        fh4_emblems.plan(decals.Plan(), [wheel_op], {1})
        self.assertIs(wheel_op.subsections[1], orig_sub)
