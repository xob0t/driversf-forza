"""Offline checks for the GPCH -> offscreen draw path. No game, VM or GPU required."""

import struct
import tempfile
from dataclasses import replace
from pathlib import Path
from unittest import TestCase

import numpy as np
from PIL import Image

from dsfforza.formats import sm3
from dsfforza.formats import vehicle_mesh as vm
from dsfforza.game import car_render as cr
from dsfforza.harness import headless
from dsfforza.harness import headless_gpu as gpu
from dsfforza.harness import headless_scene as scene


def test_ctab_and_token_lengths():
    table = struct.pack("<7I", 28, 0, 0, 1, 28, 0, 0) + struct.pack("<IHHHHII", 48, 3, 6, 1, 0, 0, 0) + b"map\0"
    comment = b"CTAB" + table
    code = gpu.words(0xFFFF0300, 0xFFFE | (len(comment) // 4) << 16) + comment + gpu.words(0xFFFF)
    assert list(sm3.shaders(b"fx" + code)) == [("ps", 2, code)]
    assert sm3.samplers(code) == {6: "map"}
    assert not list(sm3.shaders(code[:-1]))


def test_cube_dds_mips():
    data = bytearray(128)
    data[:4] = b"DDS "
    struct.pack_into("<5I", data, 12, 4, 4, 8, 0, 3)
    data[84:88] = b"DXT1"
    struct.pack_into("<I", data, 112, 0xFE00)
    faces = [bytes([n]) * 8 for n in range(18)]
    data += b"".join(faces)
    assert gpu.diffuse(data) == gpu.words(4, 4, 0x31545844, 0x80000003) + b"".join(gpu.blob(b) for b in faces)
    with TestCase().assertRaises(ValueError):
        gpu.diffuse(data[:-1])


def test_pitch_padding():
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "light.tex"
        path.write_bytes(b"TEX type=3 faces=1 fmt=21 w=1 h=2 pitch=8 rows=2\nabcd....efgh....")
        assert gpu.captured_texture(path) == gpu.words(1, 2, 21, 1, 8) + b"abcdefgh"


def test_world_texture_identified_by_frame_and_pointer():
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        capture = scene.Capture(1, scene.PAINT_PS, "", (), (), {}, {}, {3: "AABB"}, folder / "f000004-d0001.bin")
        (folder / "f000003-s3-AABB.tex").touch()
        with TestCase().assertRaisesRegex(ValueError, "found 0"):
            scene.world_texture(capture, 3)
        shared = folder / "f000004-s2-AABB.tex"
        shared.touch()
        assert scene.world_texture(capture, 3) == shared


def test_palette_preserves_other_registers():
    constants = np.ones((256 + 224, 4), "<f4")
    p = cr.Paint((0.25, 0.5, 0.75), (1, 1, 1), power=8, bias=0.25, reflection_power=3)
    names = (
        "g_hSecondSpecularIntensity",
        "g_hSecondSpecularPower",
        "g_vec3TintColour2",
        "g_vec3TintColour3MinusTintColour2",
        "g_hCustomFresnelPower",
        "g_hCustomReflectionAmount",
        "g_fresnelbias",
        "g_OneMinusFresnelbias",
        "g_fresnelpower",
    )
    gp26 = dict(zip(names, (14, 15, 16, 17, 18, 21, 42, 43, 44)))
    decal = dict(zip(names, (36, 37, 31, 32, 33, 34, 39, 40, 38)))
    output = scene.recolour(constants.tobytes(), p, gp26)
    fixed_power = gp26.copy()
    del fixed_power["g_hCustomFresnelPower"]
    fixed = np.frombuffer(scene.recolour(constants.tobytes(), p, fixed_power), "<f4").reshape(-1, 4)[256:]
    assert np.all(fixed[18] == 1)
    assert tuple(fixed[16]) == (*p.c2, 1)
    shifted = np.frombuffer(scene.recolour(constants.tobytes(), p, decal), "<f4").reshape(-1, 4)[256:]
    assert tuple(shifted[31]) == (*p.c2, 1)
    assert tuple(shifted[38:41, 0]) == (8, 0.25, 0.75)
    assert np.all(shifted[16] == 1)
    decal["g_vec4TintColour1_Alpha"] = 44
    striped = replace(p, stripe=(0.25, 0.5, 0.75), metallic=True)
    live = scene.recolour(constants.tobytes(), striped, decal)
    assert tuple(np.frombuffer(live, "<f4").reshape(-1, 4)[256 + 44]) == (0.25, 1, 0.5, -1.75)
    reset = scene.recolour(live, p, decal)
    assert tuple(np.frombuffer(reset, "<f4").reshape(-1, 4)[256 + 44]) == (0, 0, 0, 1)
    vs_ps = np.frombuffer(output, "<f4").reshape(-1, 4)
    assert np.all(vs_ps[:256] == 1)
    ps = vs_ps[256:]
    assert tuple(ps[16]) == (*p.c2, 1)
    assert tuple(ps[17]) == (0.75, 0.5, 0.25, 1)
    assert tuple(ps[42:45, 0]) == (0.25, 0.75, 8)
    assert np.all(ps[45:] == 1)


def test_submission_uses_archive_geometry_and_keeps_instances():
    mesh = vm.Mesh()
    mesh.vertex_buffers[b"v"] = vm.VertexBuffer(b"v", 4, 4, [], b"skipAAAABBBBCCCC")
    mesh.index_buffers[b"i"] = struct.pack("<6H", 0, 0, 0, 2, 0, 1)
    sub = vm.SubModel(b"sub", b"mat", b"v", 1, b"i", 3, 3)
    mesh.submodels = [sub, replace(sub, uid=b"variant")]
    mesh.parts = [vm.Part(b"p", (), [vm.Lod(2, [0, 1], [5, 5])], 0)]
    program = scene.Program(b"vs", b"ps", {}, {}, scene.PAINT_PS)
    car = scene.Exterior(mesh, {b"mat": program}, {}, [])
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        log = folder / "paintprobe.log"
        states = " ".join(f"s{i}=" + ",".join(["1"] * 13) for i in range(16))
        captures = []
        for d in range(2):
            captures.append(
                f" draw f=7 paint ps=761B0520 vs={sm3.fnv(program.vs)} rt=0001 d={d}\n"
                f" state f=7 d={d} dip=4,0,0,4,3,1 vp=0,0,4,5,0,1 rs=22:2 {states}\n"
            )
            (folder / f"f000007-d{d:04d}.bin").write_bytes(
                bytes([d]) * 7680 + bytes(8) + bytes.fromhex("ff00000011000000")
            )
        other_rt = captures[0].replace("rt=0001", "rt=0002").replace("d=0", "d=2").replace("761B0520", "00000000")
        log.write_text("".join(captures) + other_rt + " exposure f=7 La=0.25\nend dump f=7 draws=3 cap=4\n")
        draws, la = scene.scenario(log, folder, 7)
        size, textures, packets, report = scene.submit(car, draws, None)
        assert [c.index for c in draws] == [0, 1]
        assert la == 0.25 and size == (4, 5) and not textures and not report["unmatched"]
        assert [d.constants[0] for d in packets] == [0, 1]
        assert packets[0].vertices == b"AAAABBBBCCCC"
        assert packets[0].indices == struct.pack("<3H", 2, 0, 1)
        assert packets[0].encode().startswith(gpu.words(4, 2, 12) + b"AAAABBBBCCCC")
        assert len(list(scene._paint_only(car, draws[0]))) == 1
        alternate = replace(program, vs=b"pass4", pass_index=4, variants={})
        program.variants[sm3.fnv(alternate.vs)] = alternate
        selected = [draws[0], replace(draws[1], vs=sm3.fnv(alternate.vs))]
        _, _, packets, report = scene.submit(car, selected, None)
        assert [packet.vs for packet in packets] == [b"vs", b"pass4"]
        assert [r["pass"] for r in report["submitted"]] == [0, 4]
        with TestCase().assertRaisesRegex(ValueError, "unknown vertex shader"):
            scene.submit(car, [replace(draws[0], vs="unknown")], None)
        shifted = replace(draws[0], index=2, dip=(4, 1, 0, 4, 3, 1))
        short = replace(draws[0], index=3, dip=(4, 0, 0, 3, 3, 1))
        assert not list(scene._matched(car, [shifted, short]))
        mesh.submodels.pop()
        mesh.parts[0].lods[0].submodels.pop()
        sub.first_index = 0
        with TestCase().assertRaisesRegex(ValueError, "paint range"):
            scene.submit(car, draws, None)
        with TestCase().assertRaisesRegex(ValueError, "incomplete scenario"):
            scene.scenario(log, folder, 8)
        log.write_text(log.read_text().replace("cap=4", "cap=3"))
        with TestCase().assertRaisesRegex(ValueError, "draw cap"):
            scene.scenario(log, folder, 7)


def test_reference_orientation_and_scoring():
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        rgb = np.arange(12, dtype=np.uint8).reshape(2, 2, 3)
        Image.fromarray(np.pad(rgb, ((1, 1), (1, 1), (0, 0)))).save(folder / "f000005-final.bmp")
        (folder / "f000005-scene.pfm").write_bytes(b"PF\n2 2\n-1.0\n" + rgb[::-1].astype("<f4").tobytes())
        hdr, screen = headless.references(folder, 5, (2, 2))
        assert np.array_equal(hdr, rgb) and np.array_equal(screen, rgb)
        screen = screen.copy()
        screen[0, 0] = 255
        screen[1, 1] = 0
        metrics = headless.errors(screen, hdr, np.array([[False, False], [False, True]]))
        assert metrics["mae_rgb"] == [9, 10, 11]


def test_transfer_applies_chassis_pose_to_hidden_and_moving_panels():
    registers = np.arange((256 + 224) * 4, dtype="<f4").reshape(-1, 4)
    registers[33:36] = 0
    rigid = np.frombuffer(scene.rigid_pose(registers.tobytes()), "<f4").reshape(-1, 4)
    assert np.array_equal(rigid[:96], np.tile(registers[:3], (32, 1)))
    assert np.array_equal(rigid[96:], registers[96:])
