"""FH4 primary paint flags and solid stock wheel finishes."""

import io
import struct
import unittest
from types import SimpleNamespace as Obj

from dsfforza.convert import fh4, fh4_paint


class Stream(io.BytesIO):
    def read_u32(self):
        return struct.unpack("<I", self.read(4))[0]

    def read_string(self):
        return self.read(self.read_u32()).decode()


def counted(text):
    return struct.pack("<I", len(text)) + text.encode()


def material(name, **changes):
    params = {
        "unique_on": False,
        "texture_on": False,
        "group_on": False,
        "unique": (1, 0, 0, 1),
        "paint": (0, 1, 0, 1),
    }
    fields = {k: Obj(value=v) for k, v in (params | changes).items()}
    return Obj(name=name, params=Obj(shader_name="carpaint_standard", parameters=fields))


class PaintTests(unittest.TestCase):
    def setUp(self):
        self.keys = Obj(
            UniqueBaseColorSwitchBool="unique_on",
            CH1DiffuseTextureSwitchBool="texture_on",
            ColorGroupSwitchBool="group_on",
            PaintColorColorParam="paint",
        )
        self.ns = {"ShaderParameterName": self.keys}

    def apply(self, mat, flags, *, wheel=False):
        lib = Obj(ns=self.ns, read=lambda path: path, model=lambda _: Obj(materials=[mat]))
        model = fh4_paint.apply(lib, Obj(path="model", paint_flags=flags), wheel=wheel)
        return model.materials[0]

    def test_model_flags_and_override_bundle(self):
        data = counted("door") + bytes(66) + counted("<root>") + bytes(7)
        data += struct.pack("<I", 1) + counted("changed") + counted("bundle")
        data += struct.pack("<I", 3) + counted("changed") + struct.pack("<I", 1)
        data += counted("black|doorlr_a") + struct.pack("<I", 1) + counted("rim") + bytes(4)
        stream = Stream(data + b"next")
        self.assertEqual(fh4_paint.material_flags(stream), {"black|doorlr_a": 1, "rim": 0})
        self.assertEqual(stream.read(), b"next")

    def test_binding_restores_the_reader_position_and_leaves_unknown_versions_alone(self):
        class Attachment:
            def deserialize(self, stream):
                self.version = struct.unpack("<H", stream.read(2))[0]
                stream.seek(-4, io.SEEK_END)

        fh4_paint.bind({"CarRenderModel11": Attachment})
        data = counted("panel") + bytes(66) + counted("<root>") + bytes(7)
        data += struct.pack("<II", 0, 1) + counted("slot") + struct.pack("<I", 4)
        for version in (16, 17):
            stream = Stream(b"prefix" + struct.pack("<H", version) + data + b"suffixnext")
            stream.seek(6)
            attachment = Attachment()
            attachment.deserialize(stream)
            self.assertEqual(stream.read(), b"next")
            self.assertEqual(getattr(attachment, "paint_flags", None), {"slot": 4} if version == 16 else None)

    def test_exact_primary_flags_only(self):
        for flag in (1, 4, 8, 16, 0, 2, 128, 256):
            mat = self.apply(material("black|doorlr_a"), {"black|doorlr_a": flag})
            expected = "body_fh4" if flag in (1, 4, 8, 16) else "dsf_trim_art"
            self.assertEqual(fh4.role("Doors", "doorlr", mat), expected)
        other = self.apply(material("black|doorlr_a"), {"black|doorlf_a": 1})
        self.assertEqual(fh4.role("Doors", "doorlr", other), "dsf_trim_art")
        chrome = self.apply(material("chrome"), {"chrome": 1})
        self.assertEqual(fh4.role("Doors", "doorlr", chrome), "chrome")

    def test_wheel_uses_enabled_paint(self):
        rim = self.apply(material("rim"), {"rim": 0}, wheel=True)
        self.assertEqual(fh4.swatch(self.ns, rim), (0, 255, 0))
        self.assertEqual(fh4.role("Wheels", "wheel", rim), "rim")

    def test_leave_unknown_overridden_and_textured_wheels_alone(self):
        for flags in ({}, {"rim": 1}, {"rim": 256}):
            self.assertFalse(hasattr(self.apply(material("rim"), flags, wheel=True), "wheel_paint"))
        for switch in ("unique_on", "texture_on", "group_on"):
            mat = material("rim", **{switch: True})
            self.assertFalse(hasattr(self.apply(mat, {"rim": 0}, wheel=True), "wheel_paint"))
        mat = material("rim")
        del mat.params.parameters["texture_on"]
        self.assertFalse(hasattr(self.apply(mat, {"rim": 0}, wheel=True), "wheel_paint"))
        mat = material("rim")
        mat.params.shader_name = "carpaint_standard_interior"
        self.assertFalse(hasattr(self.apply(mat, {"rim": 0}, wheel=True), "wheel_paint"))

    def test_wheel_badge_and_colorgroup_cutout_routing(self):
        from dsfforza.convert import fh4_emblems
        from dsfforza.formats import dds

        bc4 = dds.dds_header(8, 4, 1, fourcc=b"DX10") + struct.pack("<5I", 80, 3, 0, 1, 0) + bytes(16)
        rgba = dds.dds_header(8, 4, 1, fourcc=b"DX10") + struct.pack("<5I", 28, 3, 0, 1, 0) + bytes(8 * 4 * 4)
        self.ns["Texture"] = Obj(from_path=lambda p: Obj(buffer=rgba if "nrml" in p else bc4))
        mfr = r"Game:\Media\cars\_library\textures\mfr\swatches\hon_badge_007_opac.swatchbin"
        cg = material("wheel_badge|lf", group_on=True)
        cg.params.parameters.update(
            {
                2518010538: Obj(value=False),
                3494355569: Obj(value=False),
                3780761211: Obj(value=True),
                1948413061: Obj(type=2, value=1.0),
                1352962: Obj(type=1, value=(0.5, 0.0, 0.0, 1.0)),
                3719701651: Obj(path=mfr),
            }
        )
        applied = self.apply(cg, {"wheel_badge|lf": 0}, wheel=True)
        self.assertIsInstance(applied.wheel_emblem, fh4_emblems.PaintCutout)
        self.assertFalse(hasattr(applied, "wheel_paint"))

        # Unsupported slot names like valve_stem stay on their existing path.
        stem = Obj(
            name="valve_stem",
            params=Obj(
                shader_name="badge_simplemetal",
                parameters={
                    4111874494: Obj(type=1, value=(0.5, 0.5, 0.5, 1.0)),
                    2485952580: Obj(type=11, value=(1.0, 1.0)),
                    2560295535: Obj(type=3, value=False),
                    2797540840: Obj(type=3, value=True),
                    4192733069: Obj(path=mfr.replace("opac", "nrml")),
                },
            ),
        )
        self.assertFalse(hasattr(self.apply(stem, {"valve_stem": 0}, wheel=True), "wheel_emblem"))
        stem.name = "wheel_emblem"
        self.assertIsInstance(self.apply(stem, {"wheel_emblem": 0}, wheel=True).wheel_emblem, fh4_emblems.BadgeMetal)
