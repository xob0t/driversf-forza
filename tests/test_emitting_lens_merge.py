"""Offline unit tests for FH4 shared FORZA_LensMultiply MACO and per-LOD submodel merging (#1270)."""

from __future__ import annotations

import io
import struct
import unittest
from collections import Counter
from types import SimpleNamespace

import numpy as np

from dsfforza.convert import dsf_materials as dm
from dsfforza.convert import lamp_shaders as ls
from dsfforza.convert.dsf_materials.base import OPTICS_BACKING_PREFIX, OPTICS_MUL_PREFIX
from dsfforza.convert.dsf_materials.binding import Binding
from dsfforza.convert.dsf_materials.emission import NativeLampBundle
from dsfforza.convert.dsf_materials.macos import Installed, _install_optics_macos
from dsfforza.convert.forza2dsf import entry as f2d_entry
from dsfforza.convert.forza2dsf.builder import Builder
from dsfforza.formats import chnk, upvh
from dsfforza.game import car_render as cr


def _leaf(tag: str, data: bytes) -> chnk.Entry:
    return chnk.Entry(tag, 0, len(data), 1, 2, None, None, payload=data)


def _container(tag: str, children: list[chnk.Entry]) -> chnk.Entry:
    return chnk.Entry(tag, 0, 0, 1, 2, None, children)


def _synthetic_ssic() -> tuple[io.BytesIO, chnk.Entry]:
    drsp0 = _container("DRSP", [])
    drsp1 = _container("DRSP", [])
    drsp2 = _container("DRSP", [])
    drsp3 = _container("DRSP", [])
    drsp4 = _container("DRSP", [_leaf("MDID", b"\x11\x22\x33\x44\x55\x66\x77\x88")])
    ssic = _container("SSIC", [_container("MDXN", [drsp0, drsp1, drsp2, drsp3, drsp4])])
    return io.BytesIO(), ssic


def _template_maco(uid: bytes, name: str) -> chnk.Entry:
    marcs = []
    for ph in sorted(ls.COLOUR_PASSES):
        marh = bytearray(40)
        struct.pack_into("<I", marh, 0, ph)
        marp = _leaf("MARP", ls.marp_float("g_fDamageEnabled", 0.0))
        marcs.append(_container("MARC", [_leaf("MARH", bytes(marh)), marp]))
    return _container(
        "MACO",
        [
            _leaf("MAHE", uid + bytes(8)),
            _leaf("MATX", f"R:\\Resources\\Vehicles\\{name}.matxml\x00".encode("latin-1")),
            *marcs,
        ],
    )


def _synthetic_drsp(tex_uid: bytes, extra_macos: list[chnk.Entry] | None = None) -> chnk.Entry:
    texc = _container("TEXC", [_leaf("UIDC", tex_uid), _leaf("DXTC", b"\x00" * 16)])
    sbmc_t = _container("SBMC", [_leaf("SBBH", bytes(0x40))])
    vxhd_32 = b"\xaa" * 8 + struct.pack("<II", 0, 32)
    vxck_32 = _container("VXCK", [_leaf("VXHD", vxhd_32), _leaf("VXDP", b""), _leaf("VXDT", b"")])
    vxhd_28 = b"\xab" * 8 + struct.pack("<II", 0, 28)
    vxck_28 = _container("VXCK", [_leaf("VXHD", vxhd_28), _leaf("VXDP", b""), _leaf("VXDT", b"")])
    ixck = _container(
        "IXCK",
        [
            _leaf("IXHD", b"\xbb" * 8 + struct.pack("<III", 0, 2, 0)),
            _leaf("IXDP", b""),
            _leaf("IXDT", b""),
        ],
    )
    mdid = _leaf("MDID", b"")
    return _container("DRSP", [texc, *(extra_macos or []), sbmc_t, vxck_32, vxck_28, ixck, mdid])


def _synthetic_modl(n_parts: int = 1, lod_masks: tuple[int, ...] = (2,)) -> bytes:
    lod_table_off = 0x10 + n_parts * 0x60
    header = struct.pack("<4I", n_parts, n_parts * len(lod_masks), lod_table_off, 0)
    parts = bytearray()
    lod_table = bytearray()
    for p in range(n_parts):
        part_lod_off = lod_table_off + len(lod_table)
        rec = bytearray(0x60)
        struct.pack_into("<Q", rec, 0x00, 0x1000 + p)
        struct.pack_into("<II", rec, 0x48, len(lod_masks), part_lod_off)
        parts += rec
        for mask in lod_masks:
            lod_table += struct.pack("<4I", mask, 0, 0, 0)
    return bytes(header + parts + lod_table)


def _emitting_spec(idx: int) -> ls.BackingSpec:
    return ls.BackingSpec(
        glass_rgb_lin=(1.0, 1.0, 1.0),
        paint_scale=1.0,
        ambient_rgb_lin=(0.0, 0.0, 0.0),
        cube_scale=0.0,
        f0=0.04,
        fresnel_scalar=1.0,
        env_dampner=0.0,
        is_lamp_glass=False,
        is_fm4=False,
        mask_mode=0,
        inv_slot_scale=0.5,
        glow_rgb_lin=(float(idx + 1), 0.25 * idx, 0.0),
        emitting_lens=True,
    )


def _maco_names(drsp: chnk.Entry) -> list[str]:
    out = []
    for e in drsp.children:
        if e.tag != "MACO":
            continue
        raw = chnk.child(e, "MATX").payload
        out.append(raw.split(b"\0", 1)[0].decode("latin-1").rsplit("\\", 1)[-1])
    return out


class TestEmittingLensSharingAndMerge(unittest.TestCase):
    def test_binding_reuses_passive_detail_glass_fh4_maco_across_emitting_lenses(self) -> None:
        stream = io.BytesIO()
        tex_uid = b"\x01\x02\x03\x04\x05\x06\x07\x08"
        drsp = _synthetic_drsp(tex_uid)
        vehc = _container("VEHC", [_container("MDXN", [drsp])])
        glass_tpl = _template_maco(b"\x99" * 8, "GLOBAL_Glass_LOD1")
        lights_tpl = _template_maco(b"\x88" * 8, "Car_Lights_LOD1")

        installed = Installed({}, tex_uid, {})
        texturing = SimpleNamespace(
            optics_mul_specs=[ls.lens_mul_spec("detail_glass_fh4", {})],
            optics_cov_specs=[],
        )
        seed = b"\x12\x34\x56\x78"
        _install_optics_macos(stream, drsp, installed, texturing, seed, glass_tpl, lod1=True)
        passive_mul_uid = installed.materials[f"{OPTICS_MUL_PREFIX}0"]
        passive_refl_uid = installed.mul_to_refl[passive_mul_uid]

        binding = Binding(
            texturing,
            installed,
            _uid_seed=seed,
            _lights_template=lights_tpl,
            _glass_template=glass_tpl,
            _lod1=True,
        )
        specs = [_emitting_spec(i) for i in range(6)]
        bundle = NativeLampBundle(specs, [], {}, {}, {}, {})
        binding._install_backing_and_glass_macos(stream, vehc, bundle)

        mul_names = [n for n in _maco_names(drsp) if n.startswith(ls.MAT_PREFIX_MUL)]
        emissive_names = [n for n in _maco_names(drsp) if n.startswith(ls.MAT_PREFIX_EMISSIVE_REFL)]
        self.assertEqual(mul_names, ["FORZA_LensMultiply_0.matxml"])
        self.assertEqual(len(emissive_names), 6)
        self.assertEqual(installed.mul_to_refl[passive_mul_uid], passive_refl_uid)
        for k in range(6):
            refl_uid = installed.materials[f"{OPTICS_BACKING_PREFIX}{k}"]
            self.assertNotEqual(refl_uid, passive_mul_uid)
            self.assertEqual(installed.mul_to_refl[refl_uid], passive_mul_uid)
            self.assertEqual(installed.optics_order[refl_uid], 1)

    def test_binding_installs_single_shared_mul_maco_without_passive_match(self) -> None:
        stream = io.BytesIO()
        tex_uid = b"\x01\x02\x03\x04\x05\x06\x07\x08"
        drsp = _synthetic_drsp(tex_uid)
        vehc = _container("VEHC", [_container("MDXN", [drsp])])
        glass_tpl = _template_maco(b"\x99" * 8, "GLOBAL_Glass_LOD1")
        lights_tpl = _template_maco(b"\x88" * 8, "Car_Lights_LOD1")

        # Install a non-matching FM4 detail_glass_red (scale != 1, bias != 0) to verify we never reuse it.
        red_spec = ls.lens_mul_spec("detail_glass_red", {"detail_glass_red": {"darkvalues": 0.25, "lightvalues": 0.9}})
        installed = Installed({}, tex_uid, {})
        texturing = SimpleNamespace(optics_mul_specs=[red_spec], optics_cov_specs=[])
        seed = b"\x22\x33\x44\x55"
        _install_optics_macos(stream, drsp, installed, texturing, seed, glass_tpl, lod1=True)
        red_mul_uid = installed.materials[f"{OPTICS_MUL_PREFIX}0"]

        binding = Binding(
            texturing,
            installed,
            _uid_seed=seed,
            _lights_template=lights_tpl,
            _glass_template=glass_tpl,
            _lod1=True,
        )
        specs = [_emitting_spec(i) for i in range(4)]
        binding._install_backing_and_glass_macos(stream, vehc, NativeLampBundle(specs, [], {}, {}, {}, {}))

        mul_names = [n for n in _maco_names(drsp) if n.startswith(ls.MAT_PREFIX_MUL)]
        self.assertEqual(mul_names, ["FORZA_LensMultiply_0.matxml", "FORZA_LensMultiply_FH4.matxml"])
        shared_uids = {installed.mul_to_refl[installed.materials[f"{OPTICS_BACKING_PREFIX}{k}"]] for k in range(4)}
        self.assertEqual(len(shared_uids), 1)
        shared_mul = next(iter(shared_uids))
        self.assertNotEqual(shared_mul, red_mul_uid)
        self.assertEqual(installed.optics_order[shared_mul], 0)

    def test_sagaris_six_emitting_lenses_plus_passive_stays_under_16_and_passes_upvh_lint(self) -> None:
        """Reproduces TVR_Sagaris_05 + #926 indicator cover: 1 cover + 1 glass + 1 passive + 6 emitting
        lenses = 16 transparent subs before merge -> 10 after merging shared FORZA_LensMultiply."""
        stream, ssic = _synthetic_ssic()
        ls.inject_ssic_gpchs(stream, ssic)
        tex_uid = b"\x01\x02\x03\x04\x05\x06\x07\x08"
        drsp = _synthetic_drsp(tex_uid)
        vehc = _container("VEHC", [_container("MDXN", [drsp])])
        glass_tpl = _template_maco(b"\x99" * 8, "GLOBAL_Glass_LOD1")
        lights_tpl = _template_maco(b"\x88" * 8, "Car_Lights_LOD1")

        seed = b"\x31\x41\x59\x26"
        installed = Installed({}, tex_uid, {})
        texturing = SimpleNamespace(
            optics_mul_specs=[ls.lens_mul_spec("detail_glass_fh4", {})],
            optics_cov_specs=[ls.cover_spec("glass", {})],
        )
        _install_optics_macos(stream, drsp, installed, texturing, seed, glass_tpl, lod1=True)
        binding = Binding(
            texturing,
            installed,
            _uid_seed=seed,
            _lights_template=lights_tpl,
            _glass_template=glass_tpl,
            _lod1=True,
        )
        binding._install_backing_and_glass_macos(
            stream, vehc, NativeLampBundle([_emitting_spec(i) for i in range(6)], [], {}, {}, {}, {})
        )

        win_uid = dm.GLASS_TEMPLATES[1]
        op_uid = b"\x77\x00\x00\x00\x00\x00\x00\x01"
        layout = {**installed.layout, win_uid: (28, 7), op_uid: (32, 0)}
        builder = Builder(seed, layout=layout)

        passive_mul_uid = installed.materials[f"{OPTICS_MUL_PREFIX}0"]
        cov_uid = installed.materials["optics_cov_plain_0"]

        # Add 1 opaque, 1 window, 1 cover, 1 passive lens, and 6 emitting lenses on part 0 mask 2.
        s_op = builder.add(op_uid, bytes(32 * 3), [(0, 1, 2)])
        s_win = builder.add(win_uid, bytes(28 * 3), [(0, 1, 2)])
        s_cov = builder.add(cov_uid, bytes(32 * 3), [(0, 1, 2)])
        s_pass = builder.add(passive_mul_uid, bytes(32 * 3), [(0, 1, 2)])
        emit_subs = [
            builder.add(installed.materials[f"{OPTICS_BACKING_PREFIX}{k}"], bytes(32 * 3), [(0, 1, 2)])
            for k in range(6)
        ]

        part_lods = {0: {2: [s_op, s_win, s_cov, s_pass, *emit_subs]}}
        twins = f2d_entry.rebuild_drsp(stream, drsp, builder, True, mul_to_refl=binding.mul_to_refl)
        modl = f2d_entry.rebuild_modl(
            _synthetic_modl(1, (2,)),
            part_lods,
            sub_twins=twins,
            optics_order=binding.optics_order,
        )

        # Verify MODL transparent count dropped from 16 to 10 (1 merged mul + 7 refl + 1 cover + 1 glass).
        _, off = struct.unpack_from("<II", modl, 0x10 + 0x48)
        mask, n_subs, uid_off, extra_off = struct.unpack_from("<4I", modl, off)
        self.assertEqual(mask, 2)
        self.assertEqual(n_subs, 11)
        flags = [struct.unpack_from("<I", modl, extra_off + i * 4)[0] for i in range(n_subs)]
        self.assertEqual(flags, [7] * 10 + [0])

        # Verify DRSP SBMC/VXDP/IXDP/MDID contain no orphaned pre-merge mul submodels.
        modl_uids = [modl[uid_off + i * 8 : uid_off + (i + 1) * 8] for i in range(n_subs)]
        sbmc_uids = [chnk.child(e, "SBBH").payload[:8] for e in drsp.children if e.tag == "SBMC"]
        self.assertEqual(set(sbmc_uids), set(modl_uids))
        self.assertEqual(len(sbmc_uids), 11)
        ixck = chnk.child(drsp, "IXCK")
        ixdp = chnk.child(ixck, "IXDP").payload
        self.assertEqual(len(ixdp), 11 * 8)

        # Verify full upvh._lint_lamp_optics passes with 0 problems on kind 2 (exterior).
        rows: list[tuple[bool, str]] = []
        upvh._lint_lamp_optics(
            upvh.LintContext(stream, [ssic]), {2: vehc}, {2: modl}, lambda ok, msg: rows.append((ok, msg))
        )
        self.assertEqual(len(rows), 3)
        self.assertTrue(all(ok for ok, _ in rows), rows)

    def test_multi_lod_and_multi_part_merge_stays_isolated_per_lod(self) -> None:
        """Full entry has multiple parts & LOD masks: merging must never bleed triangles across LODs."""
        stream, ssic = _synthetic_ssic()
        ls.inject_ssic_gpchs(stream, ssic)
        tex_uid = b"\x01\x02\x03\x04\x05\x06\x07\x08"
        drsp = _synthetic_drsp(tex_uid)
        vehc = _container("VEHC", [_container("MDXN", [drsp])])
        glass_tpl = _template_maco(b"\x99" * 8, "GLOBAL_Glass")
        lights_tpl = _template_maco(b"\x88" * 8, "Car_Lights")

        seed = b"\x11\x22\x33\x44"
        installed = Installed({}, tex_uid, {})
        texturing = SimpleNamespace(optics_mul_specs=[], optics_cov_specs=[])
        binding = Binding(
            texturing,
            installed,
            _uid_seed=seed,
            _lights_template=lights_tpl,
            _glass_template=glass_tpl,
            _lod1=False,
        )
        binding._install_backing_and_glass_macos(
            stream, vehc, NativeLampBundle([_emitting_spec(0), _emitting_spec(1)], [], {}, {}, {}, {})
        )
        r0 = installed.materials[f"{OPTICS_BACKING_PREFIX}0"]
        r1 = installed.materials[f"{OPTICS_BACKING_PREFIX}1"]

        builder = Builder(seed, layout=dict(installed.layout))
        # Part 0 mask 4 has 2 emitting lenses (2 tris total); part 0 mask 8 has 1 emitting lens (1 tri);
        # part 1 mask 4 has 2 emitting lenses (2 tris total).
        p0_m4 = [
            builder.add(r0, bytes(32 * 3), [(0, 1, 2)]),
            builder.add(r1, bytes(32 * 3), [(0, 1, 2)]),
        ]
        p0_m8 = [builder.add(r0, bytes(32 * 3), [(0, 1, 2)])]
        p1_m4 = [
            builder.add(r0, bytes(32 * 3), [(0, 1, 2)]),
            builder.add(r1, bytes(32 * 3), [(0, 1, 2)]),
        ]

        part_lods = {0: {4: p0_m4, 8: p0_m8}, 1: {4: p1_m4}}
        twins = f2d_entry.rebuild_drsp(stream, drsp, builder, True, mul_to_refl=binding.mul_to_refl)
        modl = f2d_entry.rebuild_modl(
            _synthetic_modl(2, (4, 8)),
            part_lods,
            sub_twins=twins,
            optics_order=binding.optics_order,
        )

        # Part 0 mask 4: 1 merged mul + 2 refl = 3 subs; part 0 mask 8: 1 mul + 1 refl = 2 subs;
        # part 1 mask 4: 1 merged mul + 2 refl = 3 subs.
        p0_lods = f2d_entry.modl_part_lods(modl, 0)
        p1_lods = f2d_entry.modl_part_lods(modl, 1)
        self.assertEqual(len(p0_lods[0][1]), 3)
        self.assertEqual(len(p0_lods[1][1]), 2)
        self.assertEqual(len(p1_lods[0][1]), 3)

        rows: list[tuple[bool, str]] = []
        upvh._lint_lamp_optics(
            upvh.LintContext(stream, [ssic]), {0: vehc}, {0: modl}, lambda ok, msg: rows.append((ok, msg))
        )
        self.assertTrue(all(ok for ok, _ in rows), rows)

    def test_merge_splits_safely_when_vertex_span_exceeds_uint16(self) -> None:
        stream, ssic = _synthetic_ssic()
        ls.inject_ssic_gpchs(stream, ssic)
        tex_uid = b"\x01\x02\x03\x04\x05\x06\x07\x08"
        drsp = _synthetic_drsp(tex_uid)
        vehc = _container("VEHC", [_container("MDXN", [drsp])])
        glass_tpl = _template_maco(b"\x99" * 8, "GLOBAL_Glass_LOD1")
        lights_tpl = _template_maco(b"\x88" * 8, "Car_Lights_LOD1")
        seed = b"\x55\x66\x77\x01"
        installed = Installed({}, tex_uid, {})
        texturing = SimpleNamespace(optics_mul_specs=[], optics_cov_specs=[])
        binding = Binding(
            texturing, installed, _uid_seed=seed, _lights_template=lights_tpl, _glass_template=glass_tpl, _lod1=True
        )
        binding._install_backing_and_glass_macos(
            stream, vehc, NativeLampBundle([_emitting_spec(0), _emitting_spec(1)], [], {}, {}, {}, {})
        )
        r0 = installed.materials[f"{OPTICS_BACKING_PREFIX}0"]
        r1 = installed.materials[f"{OPTICS_BACKING_PREFIX}1"]
        op_uid = b"\x77" * 8
        builder = Builder(seed, layout={**installed.layout, op_uid: (32, 0)})

        s0 = builder.add(r0, bytes(32 * 3), [(0, 1, 2)])
        # Insert 65,536 filler vertices so s0 (base 0) and s1 (base 65539) cannot fit in one uint16 index span.
        builder.buffers[32] += bytes(32 * 65536)
        s1 = builder.add(r1, bytes(32 * 3), [(0, 1, 2)])

        twins = f2d_entry.rebuild_drsp(stream, drsp, builder, True, mul_to_refl=binding.mul_to_refl)
        modl = f2d_entry.rebuild_modl(
            _synthetic_modl(1, (2,)), {0: {2: [s0, s1]}}, sub_twins=twins, optics_order=binding.optics_order
        )
        # Cannot merge across > 65535 vertices -> stays 2 mul + 2 refl = 4 subs, zero uint16 overflow!
        self.assertEqual(len(f2d_entry.modl_part_lods(modl, 0)[0][1]), 4)
        rows: list[tuple[bool, str]] = []
        upvh._lint_lamp_optics(
            upvh.LintContext(stream, [ssic]), {2: vehc}, {2: modl}, lambda ok, msg: rows.append((ok, msg))
        )
        self.assertTrue(all(ok for ok, _ in rows), rows)

    def test_fm4_passive_lens_path_returns_plain_dict_and_zero_extra_indices(self) -> None:
        stream = io.BytesIO()
        tex_uid = b"\x01\x02\x03\x04\x05\x06\x07\x08"
        drsp = _synthetic_drsp(tex_uid)
        glass_tpl = _template_maco(b"\x99" * 8, "GLOBAL_Glass_LOD1")
        seed = b"\x10\x20\x30\x40"
        installed = Installed({}, tex_uid, {})
        texturing = SimpleNamespace(
            optics_mul_specs=[ls.lens_mul_spec("detail_glass_red", {}), ls.lens_mul_spec("detail_glass_clear", {})],
            optics_cov_specs=[],
        )
        _install_optics_macos(stream, drsp, installed, texturing, seed, glass_tpl, lod1=True)
        builder = Builder(seed, layout=dict(installed.layout))
        s0 = builder.add(installed.materials[f"{OPTICS_MUL_PREFIX}0"], bytes(32 * 3), [(0, 1, 2)])
        s1 = builder.add(installed.materials[f"{OPTICS_MUL_PREFIX}1"], bytes(32 * 3), [(0, 1, 2)])

        twins = f2d_entry.rebuild_drsp(stream, drsp, builder, True, mul_to_refl=installed.mul_to_refl)
        self.assertIs(type(twins), dict)
        idx_before = list(builder.indices)
        modl = f2d_entry.rebuild_modl(
            _synthetic_modl(1, (2,)), {0: {2: [s0, s1]}}, sub_twins=twins, optics_order=installed.optics_order
        )
        self.assertEqual(builder.indices, idx_before)
        self.assertEqual(len(f2d_entry.modl_part_lods(modl, 0)[0][1]), 4)

    def test_check_optics_lod_validates_merged_mul_and_catches_coverage_errors(self) -> None:
        vb_uid = b"\xaa" * 8
        ib_uid = b"\xbb" * 8
        mul_uid = b"\x11" * 8
        r0_uid = b"\x22" * 8
        r1_uid = b"\x33" * 8
        uid_role = {mul_uid: "mul", r0_uid: "refl", r1_uid: "refl"}

        # Refl 0: base=0, indices [0, 1, 2] -> verts (0, 1, 2)
        # Refl 1: base=10, indices [0, 1, 2] -> verts (10, 11, 12)
        # Merged mul: base=0, indices [0, 1, 2, 10, 11, 12] -> exact union {(0,1,2), (10,11,12)}
        ix_good = struct.pack("<12H", 0, 1, 2, 0, 1, 2, 0, 1, 2, 10, 11, 12)
        ix_data = {ib_uid: (ix_good, 0, len(ix_good))}

        s_mul, s_r0, s_r1 = b"\x01" * 8, b"\x02" * 8, b"\x03" * 8
        sub_by_uid = {
            s_mul: (mul_uid, (vb_uid, ib_uid, 6, 6, 0)),
            s_r0: (r0_uid, (vb_uid, ib_uid, 0, 3, 0)),
            s_r1: (r1_uid, (vb_uid, ib_uid, 3, 3, 10)),
        }
        modl_uids = s_mul + s_r0 + s_r1
        self.assertEqual(upvh._check_optics_lod(2, 0, 2, 3, 0, [7, 7, 7], modl_uids, uid_role, sub_by_uid, ix_data), [])

        # Wrong pass order: refl before merged mul must fail.
        bad_order = upvh._check_optics_lod(2, 0, 2, 3, 0, [7, 7, 7], s_r0 + s_mul + s_r1, uid_role, sub_by_uid, ix_data)
        self.assertTrue(any("out of order" in m for m in bad_order), bad_order)

        # Missing triangle in merged mul (only 3 indices instead of 6) must fail.
        sub_missing = {**sub_by_uid, s_mul: (mul_uid, (vb_uid, ib_uid, 6, 3, 0))}
        bad_miss = upvh._check_optics_lod(2, 0, 2, 3, 0, [7, 7, 7], modl_uids, uid_role, sub_missing, ix_data)
        self.assertTrue(any("coverage mismatch" in m for m in bad_miss), bad_miss)

        # Wrong vertex / duplicated triangle in merged mul ((0,1,2) twice instead of (10,11,12)) must fail.
        ix_dup = struct.pack("<12H", 0, 1, 2, 0, 1, 2, 0, 1, 2, 0, 1, 2)
        bad_dup = upvh._check_optics_lod(
            2, 0, 2, 3, 0, [7, 7, 7], modl_uids, uid_role, sub_by_uid, {ib_uid: (ix_dup, 0, len(ix_dup))}
        )
        self.assertTrue(any("coverage mismatch" in m for m in bad_dup), bad_dup)

        # Wrong winding in merged mul ((10,12,11) instead of (10,11,12)) must fail.
        ix_wind = struct.pack("<12H", 0, 1, 2, 0, 1, 2, 0, 1, 2, 10, 12, 11)
        bad_wind = upvh._check_optics_lod(
            2, 0, 2, 3, 0, [7, 7, 7], modl_uids, uid_role, sub_by_uid, {ib_uid: (ix_wind, 0, len(ix_wind))}
        )
        self.assertTrue(any("coverage mismatch" in m for m in bad_wind), bad_wind)

    def test_car_render_merged_mul_produces_zero_pixel_diffs(self) -> None:
        """Merging identical FORZA_LensMultiply submodels into trans_order=0 is pixel-identical."""

        def quad(x0: float, x1: float, z: float):
            p = np.array(
                [
                    [[x0, -0.4, z], [x1, -0.4, z], [x1, 0.4, z]],
                    [[x0, -0.4, z], [x1, 0.4, z], [x0, 0.4, z]],
                ],
                np.float32,
            )
            n = np.broadcast_to(np.array([0.0, 0.0, 1.0], np.float32), p.shape).copy()
            uv = np.array(
                [[[0.0, 0.0], [1.0, 0.0], [1.0, 1.0]], [[0.0, 0.0], [1.0, 1.0], [0.0, 1.0]]],
                np.float32,
            )
            ao = np.ones((2, 3), np.float32)
            return p, n, uv, ao

        p_op, n_op, u_op, a_op = quad(-0.8, 0.8, 0.0)
        p_a, n_a, u_a, a_a = quad(-0.6, 0.1, 0.2)
        p_b, n_b, u_b, a_b = quad(-0.1, 0.6, 0.2)  # overlaps p_a on [-0.1, 0.1]

        tint_tex = np.full((4, 4, 4), [0.8, 0.2, 0.1, 0.7], np.float32)
        m_op = cr.Material("lights", np.ones((4, 4, 4), np.float32), np.ones(3, np.float32))
        m_mul = cr.Material("optics_mul", tint_tex, np.ones(3, np.float32), optics=cr.Optics("mul"))
        m_r0 = cr.Material(
            "optics_refl",
            tint_tex,
            np.ones(3, np.float32),
            optics=cr.Optics("refl", glow_color=(6.0, 0.5, 0.0), inv_slot_scale=0.5),
        )
        m_r1 = cr.Material(
            "optics_refl",
            tint_tex,
            np.ones(3, np.float32),
            optics=cr.Optics("refl", glow_color=(0.0, 2.0, 4.0), inv_slot_scale=0.5),
        )

        pos = np.concatenate([p_op, p_a, p_b, p_a, p_b])
        nrm = np.concatenate([n_op, n_a, n_b, n_a, n_b])
        uv = np.concatenate([u_op, u_a, u_b, u_a, u_b])
        ao = np.concatenate([a_op, a_a, a_b, a_a, a_b])
        mat = np.array([0, 0, 1, 1, 1, 1, 2, 2, 3, 3], np.int32)
        lamp = np.array([-1, -1, -1, -1, -1, -1, 0, 0, 1, 1], np.int32)
        lamps = [cr.LampInfo(0x18, 6), cr.LampInfo(0x04, 1)]

        # Unmerged: separate mul trans_orders (0, 1), refl trans_orders (2, 3).
        s_before = cr.Scene(
            pos,
            nrm,
            uv,
            ao,
            mat,
            [m_op, m_mul, m_r0, m_r1],
            lamp=lamp,
            lamps=lamps,
            trans_order=np.array([-1, -1, 0, 0, 1, 1, 2, 2, 3, 3], np.int32),
        )
        # Merged: single mul trans_order (0), refl trans_orders (1, 2).
        s_after = cr.Scene(
            pos,
            nrm,
            uv,
            ao,
            mat,
            [m_op, m_mul, m_r0, m_r1],
            lamp=lamp,
            lamps=lamps,
            trans_order=np.array([-1, -1, 0, 0, 0, 0, 1, 1, 2, 2], np.int32),
        )

        cam = cr.Camera(0.0, 0.0, 0.0, eye=(0.0, 0.0, 2.0), look=(0.0, 0.0, -1.0), fov=60.0)
        lt = cr.LIGHTINGS["day_lit"]
        lamp_rgb = cr.dsf_lamp_rgb(lamps, lt)
        c0, a0 = cr.shade(s_before, cr.rasterize(s_before, cr._View(s_before, cam, 32, 32)), lt, lamp_rgb, shadow=False)
        c1, a1 = cr.shade(s_after, cr.rasterize(s_after, cr._View(s_after, cam, 32, 32)), lt, lamp_rgb, shadow=False)
        self.assertTrue(np.array_equal(c0, c1))
        self.assertTrue(np.array_equal(a0, a1))
        self.assertEqual(Counter(s_after.trans_order.tolist())[0], 4)


if __name__ == "__main__":
    unittest.main()
