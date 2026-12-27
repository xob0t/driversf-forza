"""The optional FH4 printed face must leave a usable baseline on every refusal."""

import struct
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
from PIL import Image
from tests.test_fh4_dials import part, planned

from dsfforza.build import clone_vehicle
from dsfforza.build import fh4_dial_art as art
from dsfforza.convert import chassis_variants, fh4, fh4_dials
from dsfforza.convert.forza2dsf.builder import Builder, NewSub
from dsfforza.formats import vehicle_mesh as vm
from dsfforza.formats.chnk import Entry, child


def node(tag, *children, data=None):
    return Entry(tag, 0, 0, 4, 0, None, list(children), payload=data)


def batch(indices=(0, 1, 2, 3, 4, 5, 6, 7, 8)):
    header = b"S" * 8 + b"M" * 8 + b"V" * 8 + bytes(8) + struct.pack("<I", 12) + bytes(12)
    header += b"I" * 8 + struct.pack("<II", 0, len(indices)) + bytes(8)
    ix = node(
        "IXCK",
        node("IXHD", data=b"I" * 8 + struct.pack("<II", len(indices), 2)),
        node("IXDT", data=np.asarray(indices, "<u2").tobytes()),
    )
    return node("DRSP", ix, node("SBMC", node("SBBH", data=header)))


def _synthetic_vehicle(ext_mat_owner: int):
    """Build a minimal 3-entry VEHC tree with two chassis-variant consumers per view."""
    prefix = b"abcd"

    def uid(i):
        return clone_vehicle.vanilla_like_uid(prefix, i)

    def make_modl(part_lods):
        hdr = bytearray(0x10 + len(part_lods) * 0x60)
        struct.pack_into("<4I", hdr, 0, len(part_lods), 0, len(hdr), 0)
        return node("MODL", data=chassis_variants._write_modl(bytes(hdr), part_lods))

    def make_tex(tid, fourcc, levels):
        raw = bytearray(128)
        raw[:4] = b"DDS "
        raw[84:88] = fourcc
        raw[109] = 0x80
        struct.pack_into("<II8xI", raw, 12, 2048, 2048, levels)
        return node("TEXC", node("UIDC", data=tid), node("DXTC", data=bytes(raw)))

    def make_mac(mid, tid, kind):
        suffix = b"Car_Interior.matxml" if kind == 1 else b"Car_Chassis_LOD1.matxml"
        passes = [
            node(
                "MARC",
                node("MARH", data=bytes(16) + bytes.fromhex(p)),
                node("MARP", data=struct.pack("<32s16sI", b"g_texDiffuseMap", tid, 9)),
            )
            for p in art._PROGRAMS[kind].split()
        ]
        return node("MACO", node("MAHE", data=mid), node("MATX", data=suffix), *passes)

    def make_geom(vb_uid, ib_uid, mat_uid, sb_uids, *, base_vertex=2):
        # 12 vertices: 0..1 pad, 2..4 baseline tri, 5..7 dial tri, 8..10 tail tri, 11 spare.
        vdcl = struct.pack("<I4I", 1, 8, 2, 8, 0)
        uvs = np.full((12, 2), 0.25, dtype=np.float16)
        vx = node(
            "VXCK",
            node("VXHD", data=vb_uid + struct.pack("<II", 12, 4)),
            node("VDCL", data=vdcl),
            node("VXDT", data=uvs.tobytes()),
            node("VXDP", data=b"".join(sb_uids) + bytes(len(sb_uids))),
        )
        indices = np.arange(9, dtype="<u2")
        ix = node(
            "IXCK",
            node("IXHD", data=ib_uid + struct.pack("<II", len(indices), 2)),
            node("IXDT", data=indices.tobytes()),
            node("IXDP", data=b"".join(sb_uids)),
        )
        sbs = [
            node(
                "SBMC",
                node(
                    "SBBH",
                    data=sb
                    + mat_uid
                    + vb_uid
                    + bytes(8)
                    + struct.pack("<I", base_vertex)
                    + bytes(12)
                    + ib_uid
                    + struct.pack("<II", 0, len(indices))
                    + bytes(8),
                ),
            )
            for sb in sb_uids
        ]
        return vx, ix, sbs

    t_int, t_ext, m_int, m_ext = uid(1), uid(2), uid(3), uid(4)
    vb0, ib0, sb0 = uid(5), uid(6), uid(7)
    vb1, ib1, sb1_p0, sb1_p1 = uid(8), uid(9), uid(10), uid(11)
    vb2, ib2, sb2_p0, sb2_p1 = uid(12), uid(13), uid(14), uid(15)

    vx0, ix0, sbs0 = make_geom(vb0, ib0, m_ext, [sb0])
    vx1, ix1, sbs1 = make_geom(vb1, ib1, m_int, [sb1_p0, sb1_p1])
    vx2, ix2, sbs2 = make_geom(vb2, ib2, m_ext, [sb2_p0, sb2_p1])

    drsp0 = [make_tex(t_ext, b"DXT5", 4), *sbs0, vx0, ix0, node("MDID", data=b"")]
    drsp1 = [make_tex(t_int, b"DXT1", 10), make_mac(m_int, t_int, 1)]
    drsp2 = []
    (drsp1 if ext_mat_owner == 1 else drsp2).append(make_mac(m_ext, t_ext, 2))
    drsp1.extend([*sbs1, vx1, ix1, node("MDID", data=b"")])
    drsp2.extend([*sbs2, vx2, ix2, node("MDID", data=b"")])

    clones = [
        node("VEHC", node("NONR", make_modl([[(4, [sb0], [0])]])), node("MDXN", node("DRSP", *drsp0))),
        node(
            "VEHC",
            node("NONR", make_modl([[(64, [sb1_p0], [1])], [(64, [sb1_p1], [1])]])),
            node("MDXN", node("DRSP", *drsp1)),
        ),
        node(
            "VEHC",
            node("NONR", make_modl([[(2, [sb2_p0], [3])], [(2, [sb2_p1], [3])]])),
            node("MDXN", node("DRSP", *drsp2)),
        ),
    ]
    return clones, (vb1, ib1, sb1_p0, sb1_p1), (vb2, ib2, sb2_p0, sb2_p1)


class PrivateFace(unittest.TestCase):
    def test_exterior_compact_and_rebase(self):
        builder = Builder(b"abcd")
        first = NewSub(b"a", b"m", 20, 12, 0, 6, 5)
        second = NewSub(b"b", b"m", 20, 4, 6, 3, 5)
        merged = NewSub(b"c", b"m", 20, 4, 21, 9, 5)
        builder.dial_trace = [(3, np.arange(3), np.zeros((1, 3, 2)))]
        builder.rebase_dial([(merged, [second, first])])
        (trace,) = builder.dial_trace
        self.assertEqual(trace[0], 27)
        np.testing.assert_array_equal(trace[1], [8, 9, 10])
        builder.rebase_dial([(merged, [second])])
        self.assertEqual(builder.dial_trace, [])

    def test_donor_owner_sampler_and_mip_checks(self):
        mat, tex = b"M" * 8, b"T" * 8
        passes = [
            node(
                "MARC",
                node("MARH", data=bytes(16) + bytes.fromhex(p)),
                node("MARP", data=struct.pack("<32s16sI", b"g_texDiffuseMap", tex, 9)),
            )
            for p in art._PROGRAMS[1].split()
        ]
        mac = node("MACO", node("MAHE", data=mat), node("MATX", data=b"Car_Interior.matxml"), *passes)
        dds = bytearray(128)
        dds[:4] = b"DDS "
        dds[84:88] = b"DXT1"
        dds[109] = 128
        struct.pack_into("<II8xI", dds, 12, 2048, 2048, 10)
        texture = node("TEXC", node("DXTC", data=dds))
        resources = {mat: (1, mac), tex: (1, texture)}
        self.assertEqual(art._donor(None, resources, 1, mat)[-1], 9)
        for uid in (mat, tex):
            with self.assertRaises(ValueError):
                art._donor(None, {**resources, uid: (0, resources[uid][1])}, 1, mat)
        for value in (4, 0):
            dds[28] = value
            with self.assertRaises(ValueError):
                art._donor(None, resources, 1, mat)
        dds[28] = 10
        passes[0].children.append(node("MARP", data=struct.pack("<32s16sI", b"ss_addressu", b"", 1)))
        with self.assertRaises(ValueError):
            art._donor(None, resources, 1, mat)

    def test_budget_failure_discards_both_views(self):
        winner = [node("VEHC", data=b"unchanged") for _ in range(3)]
        report = {"exterior": {"_dial": [1]}, "cockpit": {"interior": {"_dial": [1]}}, "sizes": {"0": {}}}
        face = SimpleNamespace(image=Image.new("RGBA", (1, 1)))

        def attach(_stream, trial, *_args):
            trial[0].payload = b"changed"

        with (
            patch.object(art, "_resources", return_value={}),
            patch.object(clone_vehicle, "part_uids", return_value=[]),
            patch.object(art, "_attach", side_effect=attach) as add,
            patch.object(art, "_links"),
            patch.object(art.port_car, "check_entry", side_effect=[({}, []), ({}, []), ({}, ["VEHC read"])]),
        ):
            result = art.install(None, winner, report, face, None, ({}, {}), 10)
        self.assertEqual(add.call_count, 2)
        self.assertIs(result, winner)
        self.assertEqual(result[0].payload, b"unchanged")
        self.assertEqual(report["sizes"], {"0": {}})
        self.assertEqual(report["printed_gauge"]["skipped"], "VEHC read")

    def test_only_overflow_and_exact_source(self):
        draw = part()
        model = draw[1]
        mesh = model.meshes[0]
        mesh.uv_transforms[0] = ((0, 1), (0, 1))
        with patch.object(fh4.sheets, "gauge_face", return_value=Image.new("RGBA", (1024, 1024))):
            sheets = planned(draw)
            self.assertFalse(sheets.images)
            self.assertFalse(sheets.counts.get("gayge_001"))
            self.assertIsNone(sheets.printed_gauge)
            self.assertIs(sheets.private_gauge.mesh, mesh)
            self.assertIsNone(planned(draw, part()).private_gauge)
            self.assertIsNone(planned(part("Dash")).private_gauge)
            mesh.render_pass = 0x18
            self.assertIsNone(planned(draw).private_gauge)

    def test_retained_indices_in_actual_emission_order(self):
        mesh = object()
        face = fh4_dials.PrivateGauge(mesh, Image.new("RGBA", (1024, 1024)))
        reader = np.array([[0, 1], [0.25, 0.5], [0.5, 1], [0.75, 1]])
        indices = np.array([0, 1, 2, 1, 3, 2])
        uv = face.vertex_uv(mesh, reader, indices)
        self.assertIsNone(face.vertex_uv(object(), reader, indices))
        sections = {}
        fh4.add(sections, "interior", 0, "interior", [None] * 3, np.arange(3))
        fh4.add(sections, "interior", 0, "interior", [object() for _ in range(4)], indices, dial=uv)
        pool = sections["interior"].lod0_vertices
        sub = sections["interior"].subsections[-1]
        trace = sub.dial_trace([*pool, object()], 3, [6, 5, 4], [3, 4, 5])
        run = art._run(batch(), [trace])
        np.testing.assert_array_equal(run.vertices, [15, 16, 17])
        np.testing.assert_array_equal(run.uv, uv[[3, 2, 1]])
        for bad in (
            sub.dial_trace(list(reversed(pool)), 3, [6, 5, 4], [3, 4, 5]),
            sub.dial_trace(pool, 3, [2, 5, 4], [3, 4, 5]),
            sub.dial_trace(pool, 3, [6, 5, 4], [4, 3, 5]),
            sub.dial_trace(pool, 3, [], []),
        ):
            with self.assertRaises(ValueError):
                art._run(batch(), [bad])

    def test_refuse_other_consumers(self):
        trace = [(3, np.array([3, 4, 5]), np.zeros((1, 3, 2)))]
        with self.assertRaisesRegex(ValueError, "shared"):
            art._run(batch((1, 2, 5, 3, 4, 5, 6, 7, 8)), trace)
        d = batch()
        h = child(child(d, "SBMC"), "SBBH").payload
        d.children.append(node("SBMC", node("SBBH", data=b"T" * 8 + h[8:])))
        self.assertEqual(len(art._run(d, trace).headers), 2)
        child(d.children[-1], "SBBH").payload = b"T" * 16 + h[16:]
        with self.assertRaisesRegex(ValueError, "shared"):
            art._run(d, trace)

    def test_uid_limit_includes_last_buffer(self):
        prefix = b"abcd"
        used = {clone_vehicle.vanilla_like_uid(prefix, 4094)}
        ids = art._allocate(prefix, used)
        self.assertEqual(next(ids), clone_vehicle.vanilla_like_uid(prefix, 4095))
        with self.assertRaises(ValueError):
            next(ids)

    def test_missing_trace_keeps_winner(self):
        report = {"cockpit": None, "exterior": {"_dial": [object()]}}
        winner = [object()]
        self.assertIs(art.install(None, winner, report, object(), None, None, None), winner)
        self.assertEqual(report["exterior"], {})
        self.assertIn("skipped", report["printed_gauge"])

    def test_install_end_to_end_variants_and_exterior_owners(self):
        dial_uv = np.array([[[-0.125, 0.375], [0.5, 0.75], [0.875, -0.25]]], dtype=float)
        trace = [(3, np.array([3, 4, 5]), dial_uv)]
        face = SimpleNamespace(image=Image.new("RGBA", (1024, 1024), (80, 120, 160, 255)))
        limits = ({0: 1 << 20, 1: 1 << 20, 2: 1 << 20}, {0: 1 << 24, 1: 1 << 24, 2: 1 << 24})

        for ext_mat_owner in (1, 2):
            clones, (vb1, ib1, sb1_p0, sb1_p1), (vb2, ib2, sb2_p0, sb2_p1) = _synthetic_vehicle(ext_mat_owner)
            report = {
                "cockpit": {"interior": {"submodels": 1, "_dial": list(trace)}},
                "exterior": {"submodels": 1, "_dial": list(trace)},
                "chassis_variants": {"1": {"parts": [1], "submodels": 1}, "2": {"parts": [1], "submodels": 1}},
            }
            with tempfile.TemporaryDirectory() as tmp:
                result = art.install(None, clones, report, face, Path(tmp), limits, 1 << 25)
            self.assertIsNot(result, clones)
            self.assertNotIn("printed_gauge", report)
            self.assertEqual(report["cockpit"]["interior"]["submodels"], 3)
            self.assertEqual(report["exterior"]["submodels"], 3)
            self.assertEqual(report["chassis_variants"]["1"]["submodels"], 3)
            self.assertEqual(report["chassis_variants"]["2"]["submodels"], 3)

            res = art._resources(None, result)
            views = (
                (1, report["cockpit"]["interior"], 64, 1, 1, 699176, b"DXT1", 9, vb1, ib1, (sb1_p0, sb1_p1), 1),
                (2, report["exterior"], 2, ext_mat_owner, 0, 1392768, b"DXT5", 4, vb2, ib2, (sb2_p0, sb2_p1), 3),
            )
            for kind, view, mask, m_owner, t_owner, dds_len, fourcc, mips, vb_id, ib_id, old_sbs, flag in views:
                pg = view["printed_gauge"]
                mu, tu = bytes.fromhex(pg["material"]), bytes.fromhex(pg["texture"])
                self.assertEqual((pg["triangles"], pg["extra"], res[mu][0], res[tu][0]), (1, 2, m_owner, t_owner))
                raw = child(res[tu][1], "DXTC").payload
                self.assertEqual((len(raw), raw[84:88], struct.unpack_from("<I", raw, 28)[0]), (dds_len, fourcc, mips))
                parts = chassis_variants._parts_lods(child(child(result[kind], "NONR"), "MODL").payload)
                for p, old_sb in enumerate(old_sbs):
                    m, uids, flags = parts[p][0]
                    self.assertEqual((m, len(uids), uids[0], flags), (mask, 3, old_sb, [flag] * 3))
                vx = res[vb_id][1]
                vb = vm.VertexBuffer(
                    b"0" * 8, 12, 4, vm.parse_vdcl(child(vx, "VDCL").payload), child(vx, "VXDT").payload
                )
                uv_after = vm.element_array(vb, vb.element(8))
                np.testing.assert_array_equal(uv_after[5:8], dial_uv[0].astype(np.float16))
                np.testing.assert_array_equal(uv_after[[0, 1, 2, 3, 4, 8, 9, 10, 11]], np.float16(0.25))
                self.assertEqual(len(child(vx, "VXDP").payload), 6 * 8 + 6)
                self.assertEqual(len(child(res[ib_id][1], "IXDP").payload), 6 * 8)
                self.assertIn(tu, child(art._drsp(result[t_owner]), "MDID").payload)
                self.assertIn(mu, child(art._drsp(result[m_owner]), "MDID").payload)
            self.assertEqual(len(child(art._resources(None, clones)[vb1][1], "VXDP").payload), 2 * 8 + 2)
