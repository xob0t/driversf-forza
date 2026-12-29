"""Unit tests for FH4 stock non-spinning brake calipers and calipers.py integration."""

from __future__ import annotations

import io
import sqlite3
import struct
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace as Obj

import numpy as np
from tests.test_calipers import _with_drsp
from tests.test_rear_wheel_part import _host

from dsfforza.convert import decals, fh4_calipers, paint
from dsfforza.convert.forza2dsf import calipers, wheels
from dsfforza.convert.forza2dsf.builder import Builder
from dsfforza.convert.forza2dsf.car import SceneInputs
from dsfforza.formats import dds, upvh


class _Stream(io.BytesIO):
    def __getitem__(self, key):
        return memoryview(self.getvalue())[key]

    def read_u32(self):
        return struct.unpack("<I", self.read(4))[0]

    def read_string(self):
        return self.read(self.read_u32()).decode()


def _counted(text: str | bytes) -> bytes:
    raw = text.encode() if isinstance(text, str) else text
    return struct.pack("<I", len(raw)) + raw


def _bc4_dds(w: int, h: int, val: int) -> bytes:
    """Minimal DX10 BC4_UNORM DDS with constant alpha/mask value."""
    hdr = dds.dds_header(w, h, 1, fourcc=b"DX10")
    dx10 = struct.pack("<5I", 80, 3, 0, 1, 0)
    # BC4 block: a0=val, a1=val, all selectors 0 -> constant `val`.
    block = bytes([val, val, 0, 0, 0, 0, 0, 0])
    return hdr + dx10 + block * ((w // 4) * (h // 4))


def _rgba8_dds(w: int, h: int, rgba: tuple[int, int, int, int]) -> bytes:
    hdr = dds.dds_header(w, h, 1, fourcc=b"DX10")
    dx10 = struct.pack("<5I", 28, 3, 0, 1, 0)
    return hdr + dx10 + bytes(rgba) * (w * h)


def _mfr_bin(layers: list[tuple[int, tuple[float, float, float], str]]) -> bytes:
    payload = bytearray([1, len(layers)])
    for group, (r, g, b), ref in layers:
        raw = ref.encode("ascii")
        payload += struct.pack("<I3fB", group, r, g, b, len(raw)) + raw
    padded = bytes(payload) + b"\x00" * ((4 - len(payload) % 4) % 4)
    header = b"burG\x01\x01" + bytes(14) + b"LCNM\x01\x01" + bytes(6)
    header += struct.pack("<III", 44, len(payload), len(payload))
    return header + padded


def _cube_raw_mesh(offset=(0.0, 0.0, 0.0), size=0.05):
    """Build a 24-tri (subdivided cube-like, >12 tris) non-degenerate 3D mesh in Blender process_mesh coords."""
    # Vertices in FH4 native space (x_nat, y_nat, z_nat)
    ox, oy, oz = offset
    pts_nat = []
    # 2x2x2 corners plus 6 face centres -> 24 triangles (4 per face), strictly outward normals.
    corners = [
        (ox + sx * size, oy + sy * size, oz + sz * size)
        for sx in (-1.0, 1.0)
        for sy in (-1.0, 1.0)
        for sz in (-1.0, 1.0)
    ]
    pts_nat.extend(corners)
    face_defs = [
        ((1, 0, 0), (4, 6, 7, 5)),
        ((-1, 0, 0), (0, 1, 3, 2)),
        ((0, 1, 0), (2, 3, 7, 6)),
        ((0, -1, 0), (0, 4, 5, 1)),
        ((0, 0, 1), (1, 5, 7, 3)),
        ((0, 0, -1), (0, 2, 6, 4)),
    ]
    faces = []
    for (nx, ny, nz), (a, b, c, d) in face_defs:
        ci = len(pts_nat)
        pts_nat.append((ox + nx * size, oy + ny * size, oz + nz * size))
        # Consistent perimeter winding around the face centre
        faces.extend([(a, b, ci), (b, c, ci), (c, d, ci), (d, a, ci)])
    pts_arr = np.asarray(pts_nat, dtype=np.float64)
    nrms_arr = pts_arr - np.asarray(offset, dtype=np.float64)
    nrms_arr /= np.linalg.norm(nrms_arr, axis=1, keepdims=True)
    # process_mesh returns (-x, -z, y)
    pts_pm = np.column_stack((-pts_arr[:, 0], -pts_arr[:, 2], pts_arr[:, 1]))
    nrms_pm = np.column_stack((-nrms_arr[:, 0], -nrms_arr[:, 2], nrms_arr[:, 1]))
    uvs = [(0.25, 0.25) if i % 2 == 0 else (0.75, 0.75) for i in range(len(pts_nat))]
    return faces, pts_pm.tolist(), nrms_pm.tolist(), uvs


class _FakeModel:
    def __init__(self, meshes, materials, bones=(), uvs=None):
        self.meshes = meshes
        self.materials = materials
        self.skeleton = Obj(bones=list(bones))
        self.uvs = [uvs or []]

    def process_mesh(self, mesh):
        return (mesh.name, mesh._faces, mesh._pts, mesh._nrms, 0, None)


def _mat(name: str, shader: str, params: dict, parent: str | None = None):
    wrapped = {}
    for k, v in params.items():
        if isinstance(v, str):
            wrapped[k] = Obj(type=6, path=v)
        elif isinstance(v, bool):
            wrapped[k] = Obj(type=3, value=v)
        elif isinstance(v, tuple) and len(v) == 2:
            wrapped[k] = Obj(type=11, value=v)
        elif isinstance(v, tuple) and len(v) == 4:
            wrapped[k] = Obj(type=1, value=v)
        else:
            wrapped[k] = Obj(type=2, value=v)
    return Obj(name=name, parent_material=parent, params=Obj(shader_name=shader, parameters=wrapped))


def _mesh(name: str, mat_id: int, lod_mask: int, render_pass: int, geom):
    faces, pts, nrms, _ = geom
    return Obj(
        name=name,
        material_id=mat_id,
        levels_of_detail=lod_mask,
        render_pass=render_pass,
        _faces=faces,
        _pts=pts,
        _nrms=nrms,
    )


def _identity_mat4(tx=0.0, ty=0.0, tz=0.0, scale=1.0, *, flip_z=False):
    m = np.eye(4, dtype=np.float64)
    m[0, 0] = scale
    m[1, 1] = scale
    m[2, 2] = -scale if flip_z else scale
    m[3, :3] = (tx, ty, tz)
    return m.tolist()


class FH4CaliperMathTests(unittest.TestCase):
    def test_bind_captures_v16_overrides_flags_and_type0_vectors(self):
        class Param:
            def deserialize(self, stream):
                self.type = 0
                self.hash = 2475239088
                stream.seek(16, io.SEEK_CUR)

        class CRM:
            def deserialize(self, stream):
                self.version = struct.unpack("<H", stream.read(2))[0]
                stream.seek(-4, io.SEEK_END)

        ns = {"ShaderParameter": Param, "CarRenderModel11": CRM}
        fh4_calipers.bind(ns)

        p = Param()
        p.deserialize(_Stream(struct.pack("<4f", 0.25, 0.5, 0.75, 1.0)))
        self.assertEqual(p.value, (0.25, 0.5, 0.75, 1.0))

        body = _counted("cal.modelbin") + bytes(66) + _counted("hubLF") + bytes(7)
        body += struct.pack("<I", 1) + _counted("metal_satin") + _counted(b"OVB")
        body += struct.pack("<I", 2) + _counted("metal_satin") + struct.pack("<I", 4096)
        body += _counted("frame") + struct.pack("<I", 0)
        stream = _Stream(b"HEAD" + struct.pack("<H", 16) + body + b"TAIL")
        stream.seek(4)
        crm = CRM()
        crm.deserialize(stream)
        self.assertEqual(stream.read(), b"TAIL")
        self.assertEqual(crm.material_overrides, {"metal_satin": b"OVB"})
        self.assertEqual(crm.all_paint_flags, {"metal_satin": 4096, "frame": 0})

    def test_rotor_center_priority(self):
        def bone(name, x):
            m = np.eye(4).tolist()
            m[3][0] = x
            return Obj(name=name, transform=m)

        m1 = Obj(skeleton=Obj(bones=[bone("rotorLF_center", 0.1), bone("rotorRF_center", 0.2)]))
        self.assertAlmostEqual(fh4_calipers.rotor_center_x(m1, "RF"), 0.2)

        m2 = Obj(skeleton=Obj(bones=[bone("rotor_center", 0.15), bone("rotorLF_center", 0.1)]))
        self.assertAlmostEqual(fh4_calipers.rotor_center_x(m2, "RR"), 0.15)

        m3 = Obj(skeleton=Obj(bones=[bone("rotorLF_center", 0.06)]))
        self.assertAlmostEqual(fh4_calipers.rotor_center_x(m3, "LR"), 0.06)

        m4 = Obj(skeleton=Obj(bones=[bone("rotor_rear_center", 0.07)]))
        self.assertAlmostEqual(fh4_calipers.rotor_center_x(m4, "RR"), 0.07)

        m5 = Obj(skeleton=Obj(bones=[bone("root", 0.5)]))
        self.assertEqual(fh4_calipers.rotor_center_x(m5, "LF"), 0.0)

    def test_opaque_shader_reflectance_evaluation(self):
        # 1. ch2diffnormglossalphaemissive: R = diff*(1 - F0) + F0
        rgb = fh4_calipers.evaluate_opaque_swatch(
            {},
            "ch2diffnormglossalphaemissive",
            {
                fh4_calipers._DIFF_CH2: Obj(value=(0.7157, 0.4020, 0.0382, 1.0)),
                fh4_calipers._F0_COLOR: Obj(value=(1.0, 1.0, 1.0, 1.0)),
                fh4_calipers._F0_SCALE: Obj(value=(0.04, 0.04, 0.04, 1.0)),
            },
        )
        expected = tuple(round(paint.linear_to_srgb(d * 0.96 + 0.04) * 255) for d in (0.7157, 0.4020, 0.0382))
        self.assertEqual(rgb, expected)

        # 2. ch1ch2normlerpch1glossdiff (MER_AMGGTR_17 gold: F0 = lerp([3]*[4], 0.04, 0.5))
        gold = fh4_calipers.evaluate_opaque_swatch(
            {},
            "ch1ch2normlerpch1glossdiff",
            {
                fh4_calipers._DIFF_CH2: Obj(value=(0.0048, 0.0048, 0.0048, 1.0)),
                fh4_calipers._F0_SCALE: Obj(value=(0.9132, 0.9215, 0.9245, 1.0)),
                fh4_calipers._F0_AMBAKES: Obj(value=(1.0, 0.5457, 0.0931, 0.0)),
                fh4_calipers._SW_CH1_LERP: Obj(value=False),
            },
        )
        self.assertGreater(gold[0], 170)
        self.assertGreater(gold[1], 130)
        self.assertLess(gold[2], 90)

        # 3. ext_simplemetal: pure metal F0 = [0]*[1]
        metal = fh4_calipers.evaluate_opaque_swatch(
            {},
            "ext_simplemetal",
            {
                fh4_calipers._F0_COLOR: Obj(value=(1.0, 1.0, 1.0, 1.0)),
                fh4_calipers._F0_SIMPLE: Obj(value=(0.22, 0.22, 0.22, 1.0)),
            },
        )
        self.assertEqual(metal, (round(paint.linear_to_srgb(0.22) * 255),) * 3)

        # 4. ambakes_genericmaterials: diff=[0], F0=[1]*[2]
        amb = fh4_calipers.evaluate_opaque_swatch(
            {},
            "ambakes_genericmaterials",
            {
                fh4_calipers._DIFF_CH2: Obj(value=(0.2622, 0.0048, 0.0, 1.0)),
                fh4_calipers._F0_SCALE: Obj(value=(0.913, 0.921, 0.925, 1.0)),
                fh4_calipers._F0_AMBAKES: Obj(value=(0.2622, 0.0048, 0.0, 1.0)),
            },
        )
        self.assertGreater(amb[0], 160)
        self.assertLess(amb[1], 40)

        # 5. carpaint_standard: PaintColorColorParam [2] (Z06 yellow)
        z06 = fh4_calipers.evaluate_opaque_swatch(
            {},
            "carpaint_standard",
            {
                fh4_calipers._PAINT_UNIQUE_SW: Obj(value=False),
                fh4_calipers._PAINT_GROUP_SW: Obj(value=False),
                fh4_calipers._PAINT_BASE_COL: Obj(value=(0.8632, 0.4851, 0.0030, 1.0)),
            },
        )
        self.assertGreater(z06[0], 230)
        self.assertGreater(z06[1], 175)
        self.assertLess(z06[2], 30)

        # 6. ManufacturerColors default finish overrides when paint_mask hits a group
        mfr = fh4_calipers.parse_manufacturer_groups(_mfr_bin([(4194304, (0.0, 0.4706, 0.6392), "bug.materialbin")]))
        chiron = fh4_calipers.evaluate_opaque_swatch(
            {},
            "ch2diffnormglossalphaemissive",
            {fh4_calipers._DIFF_CH2: Obj(value=(0.0, 0.0, 0.0, 1.0))},
            paint_mask=4194304,
            mfr_groups=mfr,
        )
        self.assertEqual(chiron, (0, 120, 163))

    def test_int_simplediffuse_multiplies_f0_before_diffuse_attenuation(self):
        fields = _mat(
            "metal",
            "int_simplediffuse",
            {
                1472405926: (0.25, 0.5, 0.75, 1.0),
                2475239088: (0.4, 0.2, 0.1, 1.0),
                237580586: (0.5, 0.0, 1.0, 0.0),
            },
        ).params.parameters
        # F0 = (.2, 0, .1), R = D*(1-F0)+F0. Exterior simplediffuse has no C2.
        for shader, linear in (("int_simplediffuse", (0.4, 0.5, 0.775)), ("simplediffuse", (0.55, 0.6, 0.775))):
            self.assertEqual(
                fh4_calipers.evaluate_opaque_swatch({}, shader, fields),
                tuple(round(paint.linear_to_srgb(c) * 255) for c in linear),
            )

    def test_clc_clean_reflectance(self):
        knockout = "clc_ch2norm_ch1knockoutmask"
        fields = _mat(
            "aluminium",
            knockout,
            {
                2475239088: (0.971519, 0.959915, 0.915324, 1.0),
                1472405926: (1.0, 1.0, 1.0, 0.0),
            },
        ).params.parameters
        self.assertEqual(fh4_calipers.evaluate_opaque_swatch({}, knockout, fields), (252, 250, 245))
        fields[1472405926].value = (0.0, 0.5, 1.0, 0.0)
        self.assertEqual(fh4_calipers.evaluate_opaque_swatch({}, knockout, fields), (0, 184, 245))

        metal = "clc_metalch2normalch1mask"
        fields = _mat(
            "carbon",
            metal,
            {
                1940513503: (0.2, 0.4, 0.6, 1.0),
                2221386404: (0.5, 1.0, 0.0, 1.0),
                2475239088: (0.2, 0.8, 0.4, 1.0),
                2263846833: 0.75,
            },
        ).params.parameters
        # Mix D with C1*C2, without applying the generic (1-F0) factor to D.
        self.assertEqual(
            fh4_calipers.evaluate_opaque_swatch({}, metal, fields),
            tuple(round(paint.linear_to_srgb(c) * 255) for c in (0.125, 0.7, 0.15)),
        )

    def test_ch2_metal_unconditional_mask_and_optional_tint(self):
        shader = "m_ch1norm_ch2gloss_sch1lerp"
        fields = _mat(
            "steel",
            shader,
            {
                2434032491: (0.1, 0.2, 0.3, 1.0),
                237580586: (0.5, 0.4, 0.2, 1.0),
                530277512: (0.6, 0.5, 0.8, 1.0),
                1870714593: False,
                1898331831: False,
                582772019: False,
                2837404023: "mask",
                1284940182: "tint",
                2675727233: 0.75,
                3810360922: 0.25,
            },
        ).params.parameters
        mask = _rgba8_dds(4, 4, (0, 0, 0, 0))[:-64] + b"".join(bytes((r, 255, 0, 0)) for r in (0, 85, 170, 255)) * 4
        tint = bytearray(_rgba8_dds(4, 4, (255, 0, 128, 0)))
        struct.pack_into("<I", tint, dds.DDS_HEADER_SIZE, 29)  # RGBA8_UNORM_SRGB
        cache = {"mask": mask, "tint": bytes(tint)}
        for enabled, high in ((False, (0.3, 0.2, 0.16)), (True, (0.6, 0.0, 0.8 * paint.srgb_to_linear(128 / 255)))):
            fields[1870714593].value = enabled
            _, tile, tiling = fh4_calipers.decode_textured_opaque({}, shader, fields, cache)
            self.assertEqual(tiling, (0.75, 0.25))
            low = np.array([0.1, 0.2, 0.3])
            self.assertEqual(
                fh4_calipers.evaluate_opaque_swatch({}, shader, fields, tex_cache=cache),
                tuple(round(paint.linear_to_srgb(c) * 255) for c in (low + high) / 2),
            )
            for x in range(4):
                expected = low + (high - low) * (x / 3)
                np.testing.assert_array_equal(
                    tile[0, x], [*(round(paint.linear_to_srgb(c) * 255) for c in expected), 255]
                )

    def test_ch1_cutout_lerps_linear_f0_in_both_directions(self):
        shader = "m_ch1normglossalphaemissive"
        fields = _mat(
            "screw",
            shader,
            {
                1898331831: True,
                2434032491: (0.04, 0.55, 0.5, 1.0),
                237580586: (1.0, 0.4, 0.5, 1.0),
                530277512: (0.91, 0.55, 1.0, 1.0),
                1770825295: "opacity",
                2837404023: "gloss",
                1334899531: (2.0, 1.0),
                1711498804: (1.0, 2.0),
            },
        ).params.parameters
        # One period contains two T16 repeats across and two T17 repeats down.
        # At the finer grid's first/last columns T17 filters across the seam.
        row = bytes((0, 255, 0, 0, 255, 0, 0, 0))
        cache = {
            "opacity": _rgba8_dds(2, 2, (0, 0, 0, 0))[:-16] + row * 2,
            "gloss": _rgba8_dds(2, 2, (0, 0, 0, 0))[:-16] + row + row[4:] + row[:4],
        }
        key, tile, tiling = fh4_calipers.decode_cutout_tile({}, shader, fields, tex_cache=cache)
        self.assertEqual(tiling, (1.0, 1.0))
        np.testing.assert_array_equal(tile[:, :, 3], [[0, 255, 0, 255]] * 4)
        first = np.array([0.04, 0.55, 0.5])
        second = np.array([0.91, 0.22, 0.5])
        weights = np.array([[0.25, 0.25, 0.75, 0.75], [0.75, 0.75, 0.25, 0.25]] * 2)
        expected = first + weights[:, :, None] * (second - first)
        np.testing.assert_array_equal(tile[:, :, :3], np.rint(255 * paint.encode_srgb(expected)))
        fields[1711498804].value = (2.0, 1.0)
        other_key, tile, tiling = fh4_calipers.decode_cutout_tile({}, shader, fields, tex_cache=cache)
        self.assertNotEqual(key, other_key)
        self.assertEqual(tiling, (2.0, 1.0))
        np.testing.assert_array_equal(tile[0, :, :3], np.rint(255 * paint.encode_srgb(np.stack([first, second]))))

    def test_ch1_cutout_disabled_or_missing_gloss_keeps_solid_and_opacity(self):
        shader = "m_ch1normglossalphaemissive"
        fields = _mat(
            "rivet",
            shader,
            {
                1898331831: False,
                2434032491: (0.55, 0.55, 0.55, 1.0),
                237580586: (0.4, 0.4, 0.4, 1.0),
                530277512: (0.55, 0.55, 0.55, 1.0),
                1770825295: "opacity",
                2837404023: "gloss",
                1334899531: (0.5, 1.0),
            },
        ).params.parameters
        cache = {"opacity": _bc4_dds(4, 4, 192), "gloss": _bc4_dds(8, 8, 0)}
        key, tile, tiling = fh4_calipers.decode_cutout_tile({}, shader, fields, tex_cache=cache)
        self.assertEqual(tiling, (0.5, 1.0))
        self.assertEqual(key, ("cutout_solid", (129, 129, 129), "opacity"))
        np.testing.assert_array_equal(tile, np.full((4, 4, 4), (129, 129, 129, 192)))
        fields[1898331831].value = True
        _, blended, _ = fh4_calipers.decode_cutout_tile({}, shader, fields, tex_cache=cache)
        # Default gloss tiling (1,1) repeats twice across one (0.5,1) opacity period.
        np.testing.assert_array_equal(blended, np.full((8, 16, 4), (196, 196, 196, 192)))
        cache["gloss"] = None
        missing_key, missing, uv = fh4_calipers.decode_cutout_tile({}, shader, fields, tex_cache=cache)
        self.assertEqual((missing_key, uv), (key, tiling))
        np.testing.assert_array_equal(missing, tile)

    def test_cutout_decoding_and_skip_undecoded(self):
        bc4 = _bc4_dds(8, 8, 200)
        rgba = _rgba8_dds(8, 8, (128, 128, 255, 180))
        tex_ns = {
            "Texture": Obj(
                from_path=lambda p: (
                    Obj(buffer=bc4)
                    if "opac" in p
                    else (Obj(buffer=rgba) if "nrml" in p else (_ for _ in ()).throw(KeyError(p)))
                )
            )
        }
        # ch1diffnormglossalphaemissive cutout succeeds
        res = fh4_calipers.decode_cutout_tile(
            tex_ns,
            "ch1diffnormglossalphaemissive",
            {
                fh4_calipers._DIFF_CH1: Obj(value=(0.8, 0.0, 0.0, 1.0)),
                fh4_calipers._F0_COLOR: Obj(value=(1.0, 1.0, 1.0, 1.0)),
                fh4_calipers._F0_SCALE: Obj(value=(0.04, 0.04, 0.04, 1.0)),
                fh4_calipers._TEX_OPAC: Obj(path="logo_opac.swatchbin"),
                fh4_calipers._TILE_OPAC: Obj(value=(1.0, 1.0)),
            },
        )
        self.assertIsNotNone(res)
        self.assertEqual(int(res[1][0, 0, 3]), 200)

        # badge_simplemetal reads alpha from RGBA8 normal map channel 3
        res_m = fh4_calipers.decode_cutout_tile(
            tex_ns,
            "badge_simplemetal",
            {
                fh4_calipers._SW_METAL_MODE: Obj(value=True),
                fh4_calipers._F0_COLOR: Obj(value=(1.0, 1.0, 1.0, 1.0)),
                fh4_calipers._F0_SCALE: Obj(value=(0.9, 0.9, 0.9, 1.0)),
                fh4_calipers._TEX_NRML: Obj(path="badge_nrml.swatchbin"),
                fh4_calipers._TILE_NRML: Obj(value=(1.0, 1.0)),
            },
        )
        self.assertIsNotNone(res_m)
        self.assertEqual(int(res_m[1][0, 0, 3]), 180)

        # Missing texture -> returns None (skipped cleanly, NEVER opaque fallback)
        missing = fh4_calipers.decode_cutout_tile(
            tex_ns,
            "ch1diffnormglossalphaemissive",
            {
                fh4_calipers._TEX_OPAC: Obj(path="missing.swatchbin"),
                fh4_calipers._TILE_OPAC: Obj(value=(1.0, 1.0)),
            },
        )
        self.assertIsNone(missing)

        # Unknown opac shader -> returns None
        self.assertIsNone(fh4_calipers.decode_cutout_tile(tex_ns, "unknown_cutout_shader", {}))


class FH4CaliperReadAndPipelineTests(unittest.TestCase):
    def _build_scene_and_lib(
        self,
        *,
        rf_scale: float = 1.0,
        rf_flip_z: bool = False,
        rear_drum_file: bool = False,
        include_lod1: bool = True,
        with_override: bool = False,
        with_bad_cutout: bool = False,
        with_backfacing_real: bool = False,
    ):
        geom_l0 = _cube_raw_mesh(offset=(0.0, 0.15, 0.02), size=0.04)
        geom_l1 = _cube_raw_mesh(offset=(0.0, 0.15, 0.02), size=0.03)
        bc4 = _bc4_dds(16, 16, 220)
        ns = {
            "Texture": Obj(
                from_path=lambda p: Obj(buffer=bc4) if "logo_opac" in p else (_ for _ in ()).throw(KeyError(p))
            ),
            "BinaryStream": lambda b: b,
            "MaterialSystemObject": lambda: Obj(
                shader_name="ch2diffnormglossalphaemissive",
                parameters={
                    fh4_calipers._DIFF_CH2: Obj(value=(0.0, 0.8, 0.0, 1.0)),
                    fh4_calipers._F0_COLOR: Obj(value=(1.0, 1.0, 1.0, 1.0)),
                    fh4_calipers._F0_SCALE: Obj(value=(0.04, 0.04, 0.04, 1.0)),
                },
                deserialize=lambda _s: None,
            ),
        }

        def make_cal_model(corner: str):
            mats = [
                _mat(
                    "caliper_body",
                    "ch2diffnormglossalphaemissive",
                    {
                        fh4_calipers._DIFF_CH2: (0.7, 0.0, 0.0, 1.0),
                        fh4_calipers._F0_COLOR: (1.0, 1.0, 1.0, 1.0),
                        fh4_calipers._F0_SCALE: (0.04, 0.04, 0.04, 1.0),
                        fh4_calipers._SW_USE_OPAC_CH2: False,
                    },
                ),
                _mat(
                    "caliper_logo",
                    "ch1diffnormglossalphaemissive",
                    {
                        fh4_calipers._DIFF_CH1: (0.9, 0.9, 0.9, 1.0),
                        fh4_calipers._F0_COLOR: (1.0, 1.0, 1.0, 1.0),
                        fh4_calipers._F0_SCALE: (0.04, 0.04, 0.04, 1.0),
                        fh4_calipers._SW_USE_OPAC_CH1: True,
                        fh4_calipers._TEX_OPAC: "logo_opac.swatchbin",
                        fh4_calipers._TILE_OPAC: (1.0, 1.0),
                    },
                ),
                _mat("nodraw", "nodraw", {}),
                _mat("backfacinggeo", "simplediffuse", {}, parent="backfacinggeo.materialbin"),
            ]
            meshes = [
                _mesh(f"body_{corner}_0", 0, 2, 0x11, geom_l0),
                _mesh(f"logo_{corner}_0", 1, 2, 0x38, geom_l0),
                _mesh(f"nd_{corner}_0", 2, 2, 0x38, geom_l0),
                _mesh(f"bf_{corner}_0", 3, 2, 0x11, geom_l0),
            ]
            if include_lod1:
                meshes.append(_mesh(f"body_{corner}_1", 0, 4, 0x11, geom_l1))
            if with_bad_cutout:
                mats.append(
                    _mat(
                        "bad_logo",
                        "ch1diffnormglossalphaemissive",
                        {fh4_calipers._SW_USE_OPAC_CH1: True, fh4_calipers._TEX_OPAC: "missing.swatchbin"},
                    )
                )
                meshes.append(_mesh(f"bad_{corner}", len(mats) - 1, 2, 0x38, geom_l0))
            if with_backfacing_real:
                mats.append(
                    _mat(
                        "backfacinggeo",
                        "ch1ch2normlerpch1glossdiff",
                        {
                            fh4_calipers._DIFF_CH2: (0.04, 0.04, 0.04, 1.0),
                            fh4_calipers._F0_SCALE: (0.1, 0.1, 0.1, 1.0),
                            fh4_calipers._F0_AMBAKES: (1.0, 1.0, 1.0, 0.0),
                        },
                        parent="painted_metal_cast.materialbin",
                    )
                )
                meshes.append(_mesh(f"real_bf_{corner}", len(mats) - 1, 2, 0x11, geom_l0))
            return _FakeModel(meshes, mats, uvs=geom_l0[3])

        spindle_bone = Obj(name="spindle", transform=_identity_mat4(tx=0.14))
        wheel_model = _FakeModel([], [], bones=[spindle_bone])

        def make_rotor_model(corner: str):
            rc = Obj(name=f"rotor{corner}_center", transform=_identity_mat4(tx=0.05))
            return _FakeModel([], [], bones=[rc])

        models = {
            "wheel.modelbin": wheel_model,
            **{f"rotor_{c}.modelbin": make_rotor_model(c) for c in ("LF", "RF", "LR", "RR")},
            **{f"drum_{c}.modelbin": make_rotor_model(c) for c in ("LR", "RR")},
            **{f"cal_{c}.modelbin": make_cal_model(c) for c in ("LF", "RF", "LR", "RR")},
        }
        lib = Obj(ns=ns, read=lambda p: p, model=lambda p: models[p])
        wheel_mds = [
            Obj(bone_name="spindle" + c, path="wheel.modelbin", draw_groups=1, transform=_identity_mat4())
            for c in ("LF", "RF", "LR", "RR")
        ]
        brake_mds = []
        for c in ("LF", "RF", "LR", "RR"):
            is_rear = c[1] == "R"
            rpath = f"drum_{c}.modelbin" if (rear_drum_file and is_rear) else f"rotor_{c}.modelbin"
            brake_mds.append(
                Obj(
                    bone_name="spindle" + c,
                    path=rpath,
                    draw_groups=1,
                    levels_of_detail=6,
                    transform=_identity_mat4(ty=0.35, tz=1.3 if not is_rear else -1.3),
                )
            )
            scale = rf_scale if c == "RF" else 1.0
            flip = rf_flip_z if c == "RF" else False
            cal_md = Obj(
                bone_name="hub" + c,
                path=f"cal_{c}.modelbin",
                draw_groups=1,
                levels_of_detail=6,
                transform=_identity_mat4(ty=0.36, tz=1.31 if not is_rear else -1.29, scale=scale, flip_z=flip),
                material_overrides={"caliper_body": b"OV"} if (with_override and c == "LF") else {},
                all_paint_flags={},
            )
            brake_mds.append(cal_md)
        scene = Obj(ordinal=100, part_wheels=Obj(models=wheel_mds), part_brakes=Obj(models=brake_mds))
        spec = Obj(media="TEST_CAR", ordinal=100, tyre=(260, 35, 20), rear_tyre=(300, 30, 20))
        return lib, scene, spec

    def test_ch2_metal_uses_second_uv_channel_on_both_lods(self):
        lib, scene, spec = self._build_scene_and_lib()
        model = lib.model("cal_LF.modelbin")
        model.materials[0] = _mat(
            "steel",
            "m_ch1norm_ch2gloss_sch1lerp",
            {
                2434032491: (0.1, 0.1, 0.1, 1.0),
                237580586: (1.0, 1.0, 1.0, 1.0),
                530277512: (0.4, 0.4, 0.4, 1.0),
                2837404023: "logo_opac.swatchbin",
                2675727233: 1.0,
                3810360922: 1.0,
            },
        )
        # CH1 alternates along a diagonal. CH2 varies only in V on the first edge.
        model.uvs.append([(0.5, 0.25), (0.5, 0.75)] * (len(model.uvs[0]) // 2))
        lf = fh4_calipers.read(lib, scene, spec).sections["LF"]
        for pool in (lf.lod0_vertices, lf.lod_vertices):
            self.assertEqual(pool[0].uv0[0], pool[1].uv0[0])
            self.assertGreater(pool[0].uv0[1], pool[1].uv0[1])
            self.assertEqual(pool[0].uv0, lf.lod_vertices[0].uv0)

    def test_transform_symmetry_scaling_winding_and_lods(self):
        lib, scene, spec = self._build_scene_and_lib(rf_scale=1.25, rf_flip_z=True)
        res = fh4_calipers.read(lib, scene, spec, front_tyre_centre=(0.01, 0.0, 0.0))
        self.assertIsNotNone(res)
        self.assertEqual(set(res.sections), {"LF", "RF", "LR", "RR"})
        # Each corner merges opaque + cutout into at most 2 LOD0 subsections + 1 LOD1 subsection
        lf = res.sections["LF"]
        self.assertEqual(
            [(s.lod, s.material) for s in lf.subsections], [(0, "caliper"), (0, "brake_badge"), (1, "caliper")]
        )
        # Verify x_off sign: front spindle_x=0.14, rc=0.05, width_m=0.26 -> 0.14 + 0.05 - 0.13 = +0.06
        # LF subtracts front_tyre_centre.x (+0.01) -> +0.05; RF has -0.06 - (-0.01) = -0.05!
        lf_pts = np.array([v.position for v in lf.lod0_vertices])
        rf_pts = np.array([v.position for v in res.sections["RF"].lod0_vertices])
        self.assertAlmostEqual(float(lf_pts[:, 0].mean()), 0.05, places=4)
        self.assertAlmostEqual(float(rf_pts[:, 0].mean()), -0.05, places=4)
        # RF scaled by 1.25 -> bounding span in X is 1.25x LF!
        self.assertAlmostEqual(float(np.ptp(rf_pts[:, 0]) / np.ptp(lf_pts[:, 0])), 1.25, places=4)
        # Verify RF reflection (det < 0) flipped winding so face normals agree with vertex normals!
        rf_sub = res.sections["RF"].subsections[0]
        rf_tris = rf_pts[rf_sub.tri_array()]
        rf_nrms = np.array([v.normal for v in res.sections["RF"].lod0_vertices])[rf_sub.tri_array()].mean(axis=1)
        fn = np.cross(rf_tris[:, 1] - rf_tris[:, 0], rf_tris[:, 2] - rf_tris[:, 0])
        dots = (fn * rf_nrms).sum(axis=1)
        # Compare sign consistency against LF (det > 0)
        lf_sub = lf.subsections[0]
        lf_tris = lf_pts[lf_sub.tri_array()]
        lf_nrms = np.array([v.normal for v in lf.lod0_vertices])[lf_sub.tri_array()].mean(axis=1)
        lf_dots = (np.cross(lf_tris[:, 1] - lf_tris[:, 0], lf_tris[:, 2] - lf_tris[:, 0]) * lf_nrms).sum(axis=1)
        self.assertEqual(np.sign(dots.mean()), np.sign(lf_dots.mean()))
        # sRGB flag set on packed DXT5 DDS
        self.assertTrue(struct.unpack_from("<I", res.atlas, 108)[0] & 0x8000)

    def test_drum_file_and_db_rejection_and_lod1_fallback(self):
        # Rotor filename with "drum" drops rear corners; missing LOD1 falls back to LOD0.
        lib, scene, spec = self._build_scene_and_lib(rear_drum_file=True, include_lod1=False)
        st = {}
        res = fh4_calipers.read(lib, scene, spec, stats=st)
        self.assertIsNotNone(res)
        self.assertEqual(set(res.sections), {"LF", "RF"})
        self.assertEqual(st["lod1_fallbacks"], 2)
        self.assertTrue(any(s.lod == 1 for s in res.sections["LF"].subsections))

        # DB Drum rejection drops rear axle even when rotor filename is normal.
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "fh4.slt"
            with closing(sqlite3.connect(db)) as conn:
                conn.executescript("""
                    CREATE TABLE Data_Car (Id, MediaName);
                    CREATE TABLE List_UpgradeBrakes (Ordinal, IsStock, FrontBrakeTypeID, RearBrakeTypeID);
                    CREATE TABLE List_BrakeType (BrakeTypeID, PartName);
                    INSERT INTO Data_Car VALUES (100, 'TEST_CAR');
                    INSERT INTO List_UpgradeBrakes VALUES (100, 1, 2, 1);
                    INSERT INTO List_BrakeType VALUES (1, 'Drum'), (2, 'Rotor_Steel');
                """)
            lib2, scene2, spec2 = self._build_scene_and_lib()
            res2 = fh4_calipers.read(lib2, scene2, spec2, database=db)
            self.assertEqual(set(res2.sections), {"LF", "RF"})

    def test_override_bad_cutout_skip_and_nonbacking_backfacinggeo(self):
        lib, scene, spec = self._build_scene_and_lib(
            with_override=True, with_bad_cutout=True, with_backfacing_real=True
        )
        st = {}
        res = fh4_calipers.read(lib, scene, spec, stats=st)
        self.assertIsNotNone(res)
        # 4 corners skipped the undecodable cutout (never fell back to opaque)
        self.assertEqual(st["cutout_skipped"], 4)
        # Non-backing backfacinggeo kept (24 + 24 = 48 opaque tris per corner), simplediffuse backing dropped
        lf_opaque_tris = sum(
            len(s.indices) // 3 for s in res.sections["LF"].subsections if s.lod == 0 and s.material == "caliper"
        )
        self.assertEqual(lf_opaque_tris, 48)
        # Material override on LF added an extra green swatch (2 opaque swatches: red + green, plus 1 logo tile)
        self.assertEqual(st["swatches"], 3)  # red, green override, dark cast grey

    def test_calipers_pipeline_integration_dual_lod_and_no_calipers_flag(self):
        lib, scene, spec = self._build_scene_and_lib()
        scene_cal = fh4_calipers.read(lib, scene, spec)
        full, ext = _host()
        for vehc in (full, ext):
            _with_drsp(vehc)
        node = upvh.child(upvh.child(full, "NONR"), "UPVH")
        raw = bytearray(node.payload)
        for i, role in enumerate((28, 27, 30, 29)):
            struct.pack_into("<H", raw, upvh.HEADER_SIZE + i * upvh.RECORD_SIZE + 10, role)
        node.payload = bytes(raw)

        car = Obj(
            name="TEST_CAR",
            folder=Path(),
            rotors={},
            scene=SceneInputs([], {}, [], calipers=scene_cal),
        )
        opts_off = Obj(textures="replace", brake_calipers=False, brake_rotors=True, skip_full=False, gamedbs=[])
        self.assertIsNone(
            calipers.prepare(None, full, ext, None, car, opts_off, b"seed", (0.8, 0.3, 1.3), (0.8, 0.3, -1.3), 0.0)
        )

        opts = Obj(textures="replace", brake_calipers=True, brake_rotors=True, skip_full=False, gamedbs=[])
        brakes = calipers.prepare(None, full, ext, None, car, opts, b"seed", (0.8, 0.3, 1.3), (0.8, 0.3, -1.3), 0.0)
        self.assertIsNotNone(brakes)
        self.assertEqual(set(brakes.mounts), {"LF", "RF", "LR", "RR"})
        self.assertEqual(brakes.atlas, scene_cal.atlas)

        art = decals.Plan()
        calipers.plan(art, Path(), brakes)
        self.assertEqual(art.textures[calipers.FAMILY], scene_cal.atlas)
        self.assertIn("caliper", art.materials)
        self.assertIn("brake_badge.caliper", art.materials)
        self.assertEqual(art.materials["brake_badge.caliper"][1].clip, 0.5)

        arches = wheels.WheelArches((), (((0, 0, 0), -1), ((0, 0, 0), 1)))
        calipers.bake(brakes, "front", arches, [], 1, (1, 1, 0, 0, 0))
        # Both lod0_vertices and lod_vertices pools received sky arrays!
        self.assertIn(id(brakes.sections["LF"].lod0_vertices), brakes.skies)
        self.assertIn(id(brakes.sections["LF"].lod_vertices), brakes.skies)

        # Full uses LOD1 (1 submodel/corner), exterior uses LOD0 (2 submodels/corner: caliper + brake_badge).
        calipers.bake(brakes, "rear", arches, [], 1, (1, 1, 0, 0, 0))
        uid_c, uid_b = b"CALIPER1", b"CALBADG1"
        binding = Obj(
            decals=art.routes,
            installed=Obj(materials={decals.PREFIX + "caliper": uid_c, decals.PREFIX + "brake_badge.caliper": uid_b}),
        )
        b_full = Builder(b"test", layout={uid_c: (32, 5), uid_b: (32, 5)})
        lods_full = {0: {4: []}}
        calipers.add_parts(b_full, lods_full, 4, binding, brakes, exterior=False)
        self.assertEqual(len(b_full.subs), 4)  # 4 corners * 1 LOD1 draw

        b_ext = Builder(b"test", layout={uid_c: (32, 5), uid_b: (32, 5)})
        lods_ext = {0: {2: []}}
        calipers.add_parts(b_ext, lods_ext, 2, binding, brakes, exterior=True)
        self.assertEqual(len(b_ext.subs), 8)  # 4 corners * 2 LOD0 draws (caliper + brake_badge)

    def test_bc4_snorm_mask_decoding_and_full_width_atlas_pack(self):
        # DXGI_FORMAT_BC4_SNORM (81) 4x4 block: a=+127, b=-127, selectors alternating 0 (+1.0) and 1 (-1.0 -> 0).
        header = bytearray(128 + 20)
        header[:4] = b"DDS "
        struct.pack_into("<II", header, 4, 124, 0x1007)
        struct.pack_into("<II", header, 12, 4, 4)
        header[84:88] = b"DX10"
        struct.pack_into("<I", header, 128, 81)
        # First 8 pixels select 0 (+127 -> 255), last 8 pixels select 1 (-127 -> 0).
        sel = sum((0 if i < 8 else 1) << (3 * i) for i in range(16))
        block = struct.pack("<bb", 127, -127) + sel.to_bytes(6, "little")
        decoded = fh4_calipers._decode_dds_rgba(bytes(header) + block)
        self.assertIsNotNone(decoded)
        rgba, fmt = decoded
        self.assertEqual(fmt, 81)
        self.assertEqual(rgba.shape, (4, 4, 4))
        self.assertTrue(np.all(rgba[:2, :, 0] == 255))
        self.assertTrue(np.all(rgba[2:, :, 0] == 0))

        # Full-width 512x128 logo tile + 3 swatches packs into 512x256 (no horizontal guard bloat to 1024).
        tile = np.full((128, 512, 4), 255, dtype=np.uint8)
        blob, swatch_uv, tile_rect = fh4_calipers._pack_atlas(
            [(220, 170, 70), (60, 60, 60), (240, 240, 240)], {("logo",): tile}
        )
        ah, aw = struct.unpack_from("<II", blob, 12)
        self.assertEqual((aw, ah), (512, 256))
        self.assertTrue(struct.unpack_from("<I", blob, 108)[0] & 0x8000)
        tx, _ty, tw, th, raw_w, raw_h = tile_rect[("logo",)]
        self.assertEqual((tx, tw, th, raw_w, raw_h), (0, 512, 128, 512, 256))
        self.assertEqual(len(swatch_uv), 3)

    def test_hub_spindle_skeleton_correction_applies_only_when_missed(self):
        # Rotor disc at local x = +0.035 (offset=(0.035, 0.18, 0.0), size=0.015), rc = +0.035.
        rf, rp, rn, ru = _cube_raw_mesh(offset=(0.035, 0.18, 0.0), size=0.015)
        rot_mesh = Obj(name="r", material_id=0, render_pass=0x11, levels_of_detail=2, _faces=rf, _pts=rp, _nrms=rn)
        rot_model = _FakeModel(
            [rot_mesh],
            [_mat("r", "rotor", {})],
            bones=[Obj(name="rotorLF_center", transform=_identity_mat4(tx=0.035))],
            uvs=ru,
        )
        # Skeleton has hubLF at -0.80 and child spindleLF at -0.95 -> inboard offset +0.15.
        skel_model = _FakeModel(
            [],
            [],
            bones=[
                Obj(name="root", parent_index=-1, transform=_identity_mat4()),
                Obj(name="hubLF", parent_index=0, transform=_identity_mat4(tx=-0.80, ty=0.23, tz=1.36)),
                Obj(name="spindleLF", parent_index=1, transform=_identity_mat4(tx=-0.95, ty=0.23, tz=1.36)),
            ],
        )
        models = {"game:/media/cars/test/scene/test_skeleton.modelbin": skel_model}
        lib = Obj(read=lambda p: p, model=lambda p: models[p])
        rot_md = Obj(levels_of_detail=6)
        cal_md = Obj(levels_of_detail=6)

        # Case 1 (MCL_Speedtail_19): caliper authored at x = -0.15 +/- 0.05 -> misses disc (+0.035),
        # skeleton +0.15 puts it right on disc_mid = +0.035.
        cf1, cp1, cn1, cu1 = _cube_raw_mesh(offset=(-0.15, 0.0, 0.0), size=0.05)
        cm1 = Obj(name="c1", material_id=0, render_pass=0x11, levels_of_detail=2, _faces=cf1, _pts=cp1, _nrms=cn1)
        cal_missed = _FakeModel([cm1], [_mat("c", "simplediffuse", {})], uvs=cu1)
        hs1 = fh4_calipers._hub_spindle_x_correction(
            lib, "test", "LF", rot_model, rot_md, cal_missed, cal_md, np.eye(3), 0.035
        )
        self.assertAlmostEqual(hs1, 0.15, places=5)

        # Case 2 (MAS_Ghibli_14): caliper centered at x = 0.0 +/- 0.05 already straddles disc -> returns 0.0.
        cf2, cp2, cn2, cu2 = _cube_raw_mesh(offset=(0.0, 0.0, 0.0), size=0.05)
        cm2 = Obj(name="c2", material_id=0, render_pass=0x11, levels_of_detail=2, _faces=cf2, _pts=cp2, _nrms=cn2)
        cal_centered = _FakeModel([cm2], [_mat("c", "simplediffuse", {})], uvs=cu2)
        hs2 = fh4_calipers._hub_spindle_x_correction(
            lib, "test", "LF", rot_model, rot_md, cal_centered, cal_md, np.eye(3), 0.035
        )
        self.assertEqual(hs2, 0.0)

    def test_badge_ch1difnormglossao_f0_lerp_and_build_forwards_database(self):
        nrml_dds = _rgba8_dds(4, 4, (255, 255, 255, 255))
        # 4x4 RGBA8 diffuse map: dark diffuse (0.02 linear), top half alpha=0 (chrome f0_lo), bottom half alpha=255 (dielectric f0_hi).
        diff_rgba = np.zeros((4, 4, 4), dtype=np.uint8)
        diff_rgba[:, :, :3] = 5  # ~0.02 linear
        diff_rgba[:2, :, 3] = 0
        diff_rgba[2:, :, 3] = 255
        diff_dds = dds.dds_header(4, 4, 1, fourcc=b"DX10") + struct.pack("<5I", 28, 3, 0, 1, 0) + diff_rgba.tobytes()
        tex_map = {"nrml.swatchbin": nrml_dds, "diff.swatchbin": diff_dds}
        ns = {"Texture": Obj(from_path=lambda p: Obj(buffer=tex_map[p]))}

        # Case 1: BASE_MAP=True, LERP=True (AUD_S1_15 / MIN_* chrome-vs-paint badge).
        f_base = _mat(
            "s1",
            "badge_ch1difnormglossao",
            {
                fh4_calipers._TEX_NRML: "nrml.swatchbin",
                fh4_calipers._TEX_DIFF: "diff.swatchbin",
                fh4_calipers._SW_BASE_MAP: True,
                fh4_calipers._SW_CH1_LERP: True,
                fh4_calipers._F0_FIRST: (0.43, 0.436, 0.434, 1.0),
                fh4_calipers._F0_COLOR: (1.0, 1.0, 1.0, 1.0),
                fh4_calipers._F0_SCALE: (0.04, 0.04, 0.04, 1.0),
            },
        ).params.parameters
        res1 = fh4_calipers.decode_cutout_tile(ns, "badge_ch1difnormglossao", f_base)
        self.assertIsNotNone(res1)
        _key1, tile1, _t1 = res1
        # Top half (t16.a=0 -> F0=0.43, R~0.44 -> sRGB ~178) much brighter than bottom half (t16.a=255 -> F0=0.04, R~0.06 -> sRGB ~69).
        self.assertGreater(int(tile1[0, 0, 0]), 165)
        self.assertLess(int(tile1[3, 0, 0]), 85)

        # Case 2: BASE_MAP=False, LERP=True (KOE_Jesko_20 constant diffuse with per-pixel F0 lerp).
        f_const = _mat(
            "jesko",
            "badge_ch1difnormglossao",
            {
                fh4_calipers._TEX_NRML: "nrml.swatchbin",
                fh4_calipers._TEX_DIFF: "diff.swatchbin",
                fh4_calipers._SW_BASE_MAP: False,
                fh4_calipers._SW_CH1_LERP: True,
                fh4_calipers._DIFF_CH1: (0.716, 0.716, 0.716, 1.0),
                fh4_calipers._F0_FIRST: (0.5, 0.5, 0.5, 1.0),
                fh4_calipers._F0_COLOR: (1.0, 1.0, 1.0, 1.0),
                fh4_calipers._F0_SCALE: (0.02, 0.02, 0.02, 1.0),
            },
        ).params.parameters
        res2 = fh4_calipers.decode_cutout_tile(ns, "badge_ch1difnormglossao", f_const)
        self.assertIsNotNone(res2)
        _key2, tile2, _t2 = res2
        # Top half (F0=0.5 -> R=0.716*0.5+0.5=0.858 -> sRGB ~238) > bottom half (F0=0.02 -> R=0.722 -> sRGB ~220).
        self.assertGreater(int(tile2[0, 0, 0]), int(tile2[3, 0, 0]) + 10)

        # Case 3: _resolve_spindle_x Right-side fallback pairs spindleRF and negates delta.
        w_lf = Obj(bone_name="spindleLF", transform=_identity_mat4(tx=-0.90), draw_groups=1)
        w_rf = Obj(bone_name="spindleRF", transform=_identity_mat4(tx=0.90), draw_groups=1)
        r_rf = Obj(bone_name="spindleRF", transform=_identity_mat4(tx=0.78))
        sx_rf = fh4_calipers._resolve_spindle_x(
            None,
            None,
            set(),
            {"spindleLF": w_lf, "spindleRF": w_rf},
            r_rf,
            0.25,
            {False: None},
            is_rear=False,
            is_right=True,
        )
        self.assertAlmostEqual(sx_rf, 0.12, places=5)

        # Case 4: build/fh4.py run() forwards database=database to read_car().
        from unittest import mock

        from dsfforza.build import fh4 as fh4_build

        sentinel_db = Path("dummy_fh4.slt")
        seen = {}

        def _fake_read_car(*_args, **kwargs):
            seen.update(kwargs)
            raise RuntimeError("stop-after-read-car")

        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(fh4_build, "_stock_inputs", return_value=(None, None)),
            mock.patch.object(fh4_build, "read_car", side_effect=_fake_read_car),
        ):
            spec = Obj(media="TEST_CAR")
            with self.assertRaisesRegex(RuntimeError, "stop-after-read-car"):
                fh4_build.run(Path(tmp), Path(tmp) / "out", spec, database=sentinel_db)
        self.assertEqual(seen.get("database"), sentinel_db)


if __name__ == "__main__":
    unittest.main()
