"""Unit tests for FH4 active-aero GSF parsing, multi-level skeleton sampling, rake pitch, and spatial hash."""

from __future__ import annotations

import io
import math
import struct
import unittest
import zipfile
import zlib
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
from tests import test_fh4_gsf
from tests.test_independent_panels import _fixture
from tests.test_upvh_writer import _model, _node

from dsfforza.convert import active_aero, fh4_aero
from dsfforza.convert.damage import independent
from dsfforza.convert.damage.core import MOUNT_TOUCH
from dsfforza.convert.dsf_common import Placement
from dsfforza.formats import carbin, fh4_gsf, fh4_skeleton, panel_animation, upvh
from dsfforza.formats import forza_gr2 as gr


class AeroGraph(test_fh4_gsf.Graph):
    """Extend the synthetic GSF builder with containers, transitions, and scalar_compare nodes."""

    def __init__(self, width: int):
        super().__init__(width)
        self._schemas: dict[str, int] = {}

    def _schema(self, kind: str) -> int:
        if kind not in self._schemas:
            schema = len(self.types)
            self.types.extend(struct.pack("<I", 20) + bytes(12 + 4 * self.width))
            self.text(schema + 4, "ContextUID_" + kind, 6)
            self._schemas[kind] = schema
        return self._schemas[kind]

    def _variant_ref(self, field: int, kind: str, obj: int) -> None:
        self.links[0].append((field, 6, self._schema(kind)))
        self.ref(field + self.width, obj)

    def _make_node(self, kind: str, name: str, *, inputs=(), outputs=(), extra_ptrs=1):
        p = self.width
        schema = self._schema(kind)
        variant = self.reserve(2 * p)
        self.links[0].append((variant, 6, schema))
        token = self.reserve(4 + (1 + extra_ptrs) * p)
        self.ref(variant + p, token)
        # nodeToken: Name(p), NameIsDefault(4), X(4), Y(4), InputEdges(4+p), OutputEdges(4+p), Transitions(4+p)
        header = self.reserve(4 * p + 24)
        self.ref(token + 4, header)
        self.text(header, name)
        if inputs:
            start = self.array(header + p + 12, len(inputs), self.stride)
            for i, (edge, dest, index) in enumerate(inputs):
                at = start + i * self.stride
                self.text(at, edge)
                if dest is not None:
                    self.ref(at + 12 + 2 * p, dest)
                self.number(at + 12 + 3 * p, index)
        if outputs:
            start = self.array(header + 2 * p + 16, len(outputs), self.stride)
            for i, edge in enumerate(outputs):
                self.text(start + i * self.stride, edge)
        return token, header

    def container(self, kind: str, name: str, children: list[tuple[str, int]], *, start_state: int = 0, inputs=()):
        p = self.width
        extra = 2 if kind == "state_machine" else 1
        token, header = self._make_node(kind, name, inputs=inputs, extra_ptrs=extra)
        ct = self.reserve(4 + p)
        self.ref(token + 4 + p, ct)
        if children:
            arr = self.array(ct, len(children), 2 * p)
            for i, (ckind, ctok) in enumerate(children):
                self._variant_ref(arr + i * 2 * p, ckind, ctok)
        if kind == "state_machine":
            sm_tok = self.reserve(8)
            self.ref(token + 4 + 2 * p, sm_tok)
            self.number(sm_tok, start_state)
        return token, header

    def anim_source(self, name: str, clip: str):
        p = self.width
        token, header = self._make_node("anim_source", name)
        payload = self.reserve(p)
        self.ref(token + 4 + p, payload)
        slot = self.reserve(p)
        self.ref(payload, slot)
        self.text(slot, clip)
        return token, header

    def params(self, name: str, outputs: tuple[str, ...]):
        token, header = self._make_node("parameters", name, outputs=outputs)
        payload = self.reserve(4 + self.width)
        self.ref(token + 4 + self.width, payload)
        return token, header

    def scalar_compare(self, clauses: list[tuple[str, int, int, int, float]], *, is_and: bool = True):
        """clauses: list of (node_kind, node_tok, out_idx, op, value)."""
        p = self.width
        schema = self._schema("scalar_compare")
        variant = self.reserve(2 * p)
        self.links[0].append((variant, 6, schema))
        token = self.reserve(4 + 2 * p)
        self.ref(variant + p, token)
        ctok = self.reserve(p + 8)
        self.ref(token + 4, ctok)
        self.text(ctok, "cmp")
        sc_tok = self.reserve(8 + p)
        self.ref(token + 4 + p, sc_tok)
        arr = self.array(sc_tok, len(clauses), 2 * p + 12)
        for i, (okind, otok, oidx, op, val) in enumerate(clauses):
            at = arr + i * (2 * p + 12)
            self._variant_ref(at, okind, otok)
            struct.pack_into("<IIf", self.data, at + 2 * p, oidx, op, val)
        self.number(sc_tok + 4 + p, 1 if is_and else 0)
        return token

    def transition(
        self,
        kind: str,
        start: tuple[str, int],
        end: tuple[str, int],
        conds: list[int] = (),
        *,
        and_conds: bool = False,
        invs: list[int] = (),
    ):
        p = self.width
        schema = self._schema(kind)
        variant = self.reserve(2 * p)
        self.links[0].append((variant, 6, schema))
        token = self.reserve(4 + 2 * p)
        self.ref(variant + p, token)
        ttok = self.reserve(8 * p + 40)
        self.ref(token + 4, ttok)
        self.text(ttok, "tr")
        self._variant_ref(ttok + p, start[0], start[1])
        self._variant_ref(ttok + 3 * p + 8, end[0], end[1])
        struct.pack_into("<fI", self.data, ttok + 5 * p + 16, 0.25, 1 if and_conds else 0)
        if conds:
            arr = self.array(ttok + 5 * p + 24, len(conds), 2 * p)
            for i, ctok in enumerate(conds):
                self._variant_ref(arr + i * 2 * p, "scalar_compare", ctok)
        if invs:
            arr = self.array(ttok + 6 * p + 28, len(invs), 1)
            for i, v in enumerate(invs):
                self.data[arr + i] = v
        return token

    def set_transitions(self, header: int, trs: list[tuple[str, int]]) -> None:
        p = self.width
        arr = self.array(header + 3 * p + 20, len(trs), 2 * p)
        for i, (tkind, ttok) in enumerate(trs):
            self._variant_ref(arr + i * 2 * p, tkind, ttok)


def _wrap_inrace(g: AeroGraph, children: list[tuple[str, int]], *, sm_name: str = "ActiveAero", start_state: int = 0):
    sm_tok, _ = g.container("state_machine", sm_name, children, start_state=start_state)
    inrace, _ = g.container("blend_graph", "InRace_Focus", [("state_machine", sm_tok)])
    g.container("state_machine", "LODSelect", [("blend_graph", inrace)])
    return sm_tok


def _build_speed_graph(
    width: int,
    *,
    clip_open="wing_open",
    clip_close="wing_close",
    high_clip=None,
    airbrake=False,
    param_name="speedmphlongitudinal",
):
    g = AeroGraph(width)
    dyn, _ = g.params("dynamics", (param_name, "brakeinput"))
    idle, idle_h = g.container("blend_graph", "Idle", [])
    up, up_h = g.anim_source("wing_open", clip_open)
    down, down_h = g.anim_source("wing_close", clip_close)
    c_open = g.scalar_compare([("parameters", dyn, 0, 3, 60.0), ("parameters", dyn, 1, 0, 0.5)], is_and=True)
    c_close = g.scalar_compare([("parameters", dyn, 0, 2, 40.0)], is_and=False)

    states = [("blend_graph", idle), ("anim_source", up), ("anim_source", down)]
    up_trs = [
        ("tr_onconditional", g.transition("tr_onconditional", ("anim_source", up), ("anim_source", down), [c_close]))
    ]

    if high_clip is not None:
        hi, hi_h = g.anim_source("highSpeed", high_clip)
        states.append(("anim_source", hi))
        c_hi = g.scalar_compare([("parameters", dyn, 0, 1, 150.0), ("parameters", dyn, 1, 0, 0.5)], is_and=True)
        up_trs.append(
            ("tr_onconditional", g.transition("tr_onconditional", ("anim_source", up), ("anim_source", hi), [c_hi]))
        )
        g.set_transitions(
            hi_h,
            [
                (
                    "tr_onconditional",
                    g.transition("tr_onconditional", ("anim_source", hi), ("anim_source", up), [c_open]),
                )
            ],
        )

    if airbrake:
        ab, ab_h = g.anim_source("Airbrake", "airBrake_open")
        states.append(("anim_source", ab))
        c_ab = g.scalar_compare([("parameters", dyn, 0, 3, 60.0), ("parameters", dyn, 1, 3, 0.5)], is_and=True)
        c_rel = g.scalar_compare([("parameters", dyn, 0, 3, 60.0), ("parameters", dyn, 1, 0, 0.5)], is_and=True)
        up_trs.append(
            ("tr_onconditional", g.transition("tr_onconditional", ("anim_source", up), ("anim_source", ab), [c_ab]))
        )
        g.set_transitions(
            ab_h,
            [("tr_onconditional", g.transition("tr_onconditional", ("anim_source", ab), ("anim_source", up), [c_rel]))],
        )

    g.set_transitions(
        idle_h,
        [("tr_onconditional", g.transition("tr_onconditional", ("blend_graph", idle), ("anim_source", up), [c_open]))],
    )
    g.set_transitions(up_h, up_trs)
    g.set_transitions(
        down_h,
        [("tr_onconditional", g.transition("tr_onconditional", ("anim_source", down), ("anim_source", up), [c_open]))],
    )
    _wrap_inrace(g, states, start_state=0)
    return g.blob()


def _build_airbrake_graph(width: int, *, include_drs: bool = False):
    g = AeroGraph(width)
    dyn, _ = g.params("dynamics", ("speedmphlongitudinal", "brakeinput"))
    idle, idle_h = g.container("blend_graph", "Idle", [])
    ab, ab_h = g.anim_source("airBrake", "wing_airBrake" if include_drs else "airBrake_open")
    c_ab = g.scalar_compare([("parameters", dyn, 0, 1, 55.0), ("parameters", dyn, 1, 1, 0.4)], is_and=True)
    c_rel = g.scalar_compare(
        [("parameters", dyn, 0, 0, 135.0), ("parameters", dyn, 1, 0, 0.4)]
        if include_drs
        else [("parameters", dyn, 1, 2, 0.5)],
        is_and=True,
    )
    states = [("blend_graph", idle), ("anim_source", ab)]
    idle_trs = [
        ("tr_onconditional", g.transition("tr_onconditional", ("blend_graph", idle), ("anim_source", ab), [c_ab]))
    ]
    if include_drs:
        drs, drs_h = g.anim_source("DRS", "DRS")
        states.append(("anim_source", drs))
        c_drs = g.scalar_compare([("parameters", dyn, 0, 1, 135.0), ("parameters", dyn, 1, 0, 0.4)], is_and=True)
        idle_trs.append(
            ("tr_onconditional", g.transition("tr_onconditional", ("blend_graph", idle), ("anim_source", drs), [c_drs]))
        )
        g.set_transitions(
            drs_h,
            [
                (
                    "tr_onconditional",
                    g.transition("tr_onconditional", ("anim_source", drs), ("blend_graph", idle), [c_rel]),
                )
            ],
        )
    g.set_transitions(idle_h, idle_trs)
    g.set_transitions(
        ab_h,
        [("tr_onconditional", g.transition("tr_onconditional", ("anim_source", ab), ("blend_graph", idle), [c_rel]))],
    )
    _wrap_inrace(g, states, sm_name="active aero", start_state=0)
    return g.blob()


def _const_curve(value):
    return gr.Curve(3, np.zeros(1), np.array([value], dtype=float))


def _section(name, pts):
    s = carbin.Section(name, (0,) * 3, (0,) * 3, (1,) * 3)
    s.lod_vertices = [carbin.Vertex(tuple(p), (0, 0), (0, 0), (0, 1, 0)) for p in pts]
    s.subsections = [carbin.SubSection("paint", 1, 4, (), list(range(len(pts))))]
    return s


class TestFh4AeroGsf(unittest.TestCase):
    def test_speed_and_staged_le32_le64(self):
        for width in (4, 8):
            with self.subTest(width=width):
                self.assertEqual(
                    fh4_gsf.read_aero(_build_speed_graph(width)),
                    (fh4_gsf.AeroStage(1, "wing_open"),),
                )
                self.assertEqual(
                    fh4_gsf.read_aero(_build_speed_graph(width, airbrake=True)),
                    (fh4_gsf.AeroStage(1, "wing_open"), fh4_gsf.AeroStage(0, "airBrake_open")),
                )
                # Non-retracting highSpeed_open top-speed trim is allowed (Chiron/918/VeyronSS).
                self.assertEqual(
                    fh4_gsf.read_aero(_build_speed_graph(width, high_clip="highSpeed_open")),
                    (fh4_gsf.AeroStage(1, "wing_open"),),
                )

    def test_speed_window_retractor_and_vent_and_non_speed_rejected(self):
        for width in (4, 8):
            with self.subTest(width=width):
                # HighSpeed -> wing_close retracts flat (FER_Enzo_02 parity) -> rejected.
                self.assertEqual(fh4_gsf.read_aero(_build_speed_graph(width, high_clip="wing_close")), ())
                # Engine cooling vents inside ActiveAero (LAM_Reventon_08) -> rejected.
                self.assertEqual(
                    fh4_gsf.read_aero(_build_speed_graph(width, clip_open="vent_open", clip_close="vent_close")),
                    (),
                )
                # Non-speed parameter (CHE_Chevelle_70 throttleinput) -> rejected.
                self.assertEqual(
                    fh4_gsf.read_aero(_build_speed_graph(width, param_name="throttleinput")),
                    (),
                )

    def test_pure_airbrake_and_p1_drs_ignored(self):
        for width in (4, 8):
            with self.subTest(width=width):
                self.assertEqual(
                    fh4_gsf.read_aero(_build_airbrake_graph(width, include_drs=False)),
                    (fh4_gsf.AeroStage(0, "airBrake_open"),),
                )
                self.assertEqual(
                    fh4_gsf.read_aero(_build_airbrake_graph(width, include_drs=True)),
                    (fh4_gsf.AeroStage(0, "wing_airBrake"),),
                )

    def test_linear_remap_slider_and_sibling_sms_rejected(self):
        # Steering/lateral-G linear_remap inside ActiveAero (Huayra/Zenvo/Esprit) -> rejected.
        g = AeroGraph(8)
        remap, _ = g._make_node("linear_remap", "Linear Remap")
        idle, _ = g.container("blend_graph", "Idle", [("linear_remap", remap)])
        _wrap_inrace(g, [("blend_graph", idle)], start_state=0)
        self.assertEqual(fh4_gsf.read_aero(g.blob()), ())

        # Sibling vent / frontActiveAero state machines are ignored.
        for sm_name in ("vent", "frontActiveAero"):
            g2 = AeroGraph(8)
            dyn, _ = g2.params("dynamics", ("speedmphlongitudinal", "brakeinput"))
            idle2, idle2_h = g2.container("blend_graph", "Idle", [])
            up2, up2_h = g2.anim_source("wing_open", "wing_open")
            down2, _ = g2.anim_source("wing_close", "wing_close")
            c_open = g2.scalar_compare([("parameters", dyn, 0, 3, 60.0)], is_and=True)
            c_close = g2.scalar_compare([("parameters", dyn, 0, 2, 40.0)], is_and=False)
            g2.set_transitions(
                idle2_h,
                [
                    (
                        "tr_onconditional",
                        g2.transition("tr_onconditional", ("blend_graph", idle2), ("anim_source", up2), [c_open]),
                    )
                ],
            )
            g2.set_transitions(
                up2_h,
                [
                    (
                        "tr_onconditional",
                        g2.transition("tr_onconditional", ("anim_source", up2), ("anim_source", down2), [c_close]),
                    )
                ],
            )
            _wrap_inrace(g2, [("blend_graph", idle2), ("anim_source", up2), ("anim_source", down2)], sm_name=sm_name)
            self.assertEqual(fh4_gsf.read_aero(g2.blob()), ())

    def test_one_section_gsf_returns_empty(self):
        # DON_D8GTO_13 / NUL_Car_00 1-section header returns () cleanly without raising.
        buf = bytearray(456)
        buf[:16] = next(k for k, v in fh4_gsf._POINTER.items() if v == 8)
        struct.pack_into("<10I", buf, 32, 7, len(buf), zlib.crc32(buf[104:]), 72, 1, 0, 0, 0, 0, 0x806574E2)
        with zipfile.ZipFile(io.BytesIO(), "w") as z:
            z.writestr("Animations/car.gsf", bytes(buf))
            self.assertEqual(fh4_gsf.read_aero_stages(z), ())


class TestFh4AeroKinematics(unittest.TestCase):
    def _make_plan(self, *, z_sign: float = 1.0):
        basis = np.diag([1.0, 1.0, -1.0, 1.0])
        # Multi-level 3-bone chain in art space (where Forza z = -art_z):
        # root -> lower_piston (translates +Y/+Z_forza) -> blade (rotates about X) -> upper_cap (fixed descendant).
        l_root = np.eye(4)
        l_piston = np.eye(4)
        l_piston[:3, 3] = (0.0, 0.5, -1.8 * z_sign)
        l_blade = np.eye(4)
        l_blade[:3, 3] = (0.0, 0.2, -0.1 * z_sign)
        l_cap = np.eye(4)
        l_cap[:3, 3] = (0.0, 0.05, 0.0)

        w_piston = l_root @ l_piston
        w_blade = w_piston @ l_blade
        w_cap = w_blade @ l_cap

        bones = {
            "GrannyRootBone": fh4_skeleton.Bone(None, np.eye(4), l_root, np.eye(4)),
            "bonePiston": fh4_skeleton.Bone("GrannyRootBone", l_root, l_piston, np.linalg.inv(w_piston)),
            "boneWing": fh4_skeleton.Bone("bonePiston", w_piston, l_blade, np.linalg.inv(w_blade)),
            "boneCap": fh4_skeleton.Bone("boneWing", w_blade, l_cap, np.linalg.inv(w_cap)),
        }
        skel = fh4_skeleton.Skeleton("GrannyRootBone", basis, np.eye(4), bones)
        ident_q = [0.0, 0.0, 0.0, 1.0]
        eye_s = _const_curve(np.eye(3).ravel())
        ang = math.radians(25.0)
        piston_pos = gr.Curve(
            1,
            np.array([0.0, 0.5, 1.0]),
            np.array([[0.0, 0.5, -1.8 * z_sign], [0.0, 0.6, -1.85 * z_sign], [0.0, 0.7, -1.9 * z_sign]]),
        )
        blade_rot = gr.Curve(
            1,
            np.array([0.0, 0.5, 1.0]),
            np.array(
                [
                    ident_q,
                    [math.sin(ang / 4), 0.0, 0.0, math.cos(ang / 4)],
                    [math.sin(ang / 2), 0.0, 0.0, math.cos(ang / 2)],
                ]
            ),
        )
        tracks = {
            "bonePiston": gr.Track(_const_curve(ident_q), piston_pos, eye_s),
            "boneWing": gr.Track(blade_rot, _const_curve([0.0, 0.2, -0.1 * z_sign]), eye_s),
        }
        stage = fh4_aero._StageClip(1, "wing_open", 1.0, tracks, basis, np.linalg.inv(basis))
        affected = frozenset({"bonePiston", "boneWing", "boneCap"})
        origins = {b: (basis @ (bones[b].parent_world @ bones[b].local))[:3, 3].copy() for b in affected}
        return fh4_aero.Fh4AeroPlan((stage,), skel, affected, origins)

    def test_multi_level_chain_and_rake_pitch_roundtrip(self):
        plan = self._make_plan(z_sign=1.0)
        # Verify section_for_bone routes rigid matching bone, skips skinned and mismatched-origin meshes.
        for bone_name in ("bonePiston", "boneWing", "boneCap"):
            p = plan.bind_origins[bone_name]
            mb = SimpleNamespace(
                name=bone_name, transform=[[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [p[0], p[1], -p[2], 1.0]]
            )
            model = SimpleNamespace(skeleton=SimpleNamespace(bones=[mb]))
            rigid = SimpleNamespace(skinning_elements_count=0, bone_index=0)
            skinned = SimpleNamespace(skinning_elements_count=4, bone_index=0)
            self.assertEqual(fh4_aero.section_for_bone(plan, model, rigid), "wing_fh4_" + bone_name)
            self.assertIsNone(fh4_aero.section_for_bone(plan, model, skinned))

        # Apply a non-zero rake pitch (3 degrees) and verify DSF Rodrigues round-trip against P_rake @ M_forza @ P_rake^-1.
        rake_pose = (0.35, 0.05, math.radians(3.0))
        rake = fh4_aero._rake_matrices(rake_pose)
        assert rake is not None
        place = Placement(-0.4, 0.15)
        p_mat = np.eye(4)
        p_mat[:3, :3] = np.diag((-1.0, 1.0, -1.0))
        p_mat[1, 3], p_mat[2, 3] = place.dy, place.dz
        p_inv = np.linalg.inv(p_mat)

        tree, modl = _fixture()
        chassis = tree.root.children[0]
        chassis.entries["bodies"] = bytes(176)
        chassis.collision = _model(0)
        donor = tree.encode()

        body = [
            _section("wing_fh4_bonePiston", [(0.0, 0.5, 1.8), (0.1, 0.5, 1.8), (0.0, 0.6, 1.8)]),
            _section("wing_fh4_boneWing", [(0.0, 0.7, 1.9), (0.5, 0.7, 1.9), (0.0, 0.7, 2.0)]),
            _section("wing_fh4_boneCap", [(0.0, 0.75, 1.9), (0.2, 0.75, 1.9), (0.0, 0.75, 1.95)]),
        ]
        grps = fh4_aero.groups(plan, rake_pose, body, place, donor)
        self.assertEqual(len(grps), 3)
        alloc = independent.allocate(donor, modl, grps, b"seed")
        final = alloc.finish(alloc.hierarchy)
        h = upvh.parse(final)
        anim = panel_animation.read(final)

        for g in grps:
            bone = g.sections[0].removeprefix("wing_fh4_")
            pair = alloc.sections[g.sections[0]]
            rec = next(r for r in h.records if r.type == 1 and (r.slot, r.model) == pair)
            piv = h.vec4s("hinges")[rec.hinge][:3]
            track = anim.tracks[anim.bindings[rec.index].start]
            for ti in (0, 30, 60, 90, 120):
                kt, kr = track.translation[ti], track.rotation[ti]
                r_mat = active_aero.rodrigues_matrix((kr.x, kr.y, kr.z))
                act = np.eye(4)
                act[:3, :3] = r_mat
                act[:3, 3] = np.asarray(piv) + np.array([kt.x, kt.y, kt.z]) - r_mat @ np.asarray(piv)
                m_forza = plan.sample(plan.stages[0], ti / 120.0)[bone]
                exp = p_mat @ (rake[0] @ m_forza @ rake[1]) @ p_inv
                np.testing.assert_allclose(act, exp, atol=1e-6)

    def test_front_only_rejected(self):
        plan = self._make_plan(z_sign=-1.0)
        # All moving bone origins have Forza z < 0 -> prepare() rejects front-only assemblies.
        stage = plan.stages[0]
        with zipfile.ZipFile(io.BytesIO(), "w") as z:
            z.writestr("scene/car_skeleton.gr2", b"skel")
            with (
                patch.object(fh4_gsf, "read_aero_stages", return_value=(fh4_gsf.AeroStage(1, "wing_open"),)),
                patch.object(fh4_skeleton, "read_skeleton", return_value=plan.skeleton),
                patch.object(fh4_aero, "_read_clip", return_value=stage),
            ):
                self.assertIsNone(fh4_aero.prepare(z))

        # Rear assembly (z > 0) passes prepare() and expands descendants (boneCap under boneWing).
        rear = self._make_plan(z_sign=1.0)
        with zipfile.ZipFile(io.BytesIO(), "w") as z:
            z.writestr("scene/car_skeleton.gr2", b"skel")
            with (
                patch.object(fh4_gsf, "read_aero_stages", return_value=(fh4_gsf.AeroStage(1, "wing_open"),)),
                patch.object(fh4_skeleton, "read_skeleton", return_value=rear.skeleton),
                patch.object(fh4_aero, "_read_clip", return_value=rear.stages[0]),
            ):
                got = fh4_aero.prepare(z)
                self.assertIsNotNone(got)
                assert got is not None
                self.assertEqual(got.affected_bones, frozenset({"bonePiston", "boneWing", "boneCap"}))

    def test_option_b_slot_reclamation(self):
        plan = self._make_plan(z_sign=1.0)
        plan.drawn_bones.update({"bonePiston", "boneWing", "boneCap"})
        # Build a donor with max_slot = 29 so 29 + 3 = 32 triggers Option B slot reclamation (29 + 2 = 31 < 32).
        tree, _ = _fixture()
        body_node = tree.root.children[0]
        for i in range(5, 30):
            body_node.children.append(_node(1, 36, i, i))
        ids = [b"mainpart"]
        for n in tree.root.walk():
            if n.record.uid:
                n.record.uid = len(ids).to_bytes(8, "little")
                ids.append(n.record.uid)
        modl = bytearray(16 + 96 * len(ids))
        struct.pack_into("<3I", modl, 0, len(ids), 0, len(modl))
        for i, uid in enumerate(ids):
            struct.pack_into("<8sII", modl, 16 + 96 * i + 64, uid, 0, len(modl))
        donor = tree.encode()
        body = [
            _section("wing_fh4_bonePiston", [(0.0, 0.5, 1.8), (0.1, 0.5, 1.8), (0.0, 0.6, 1.8)]),
            _section("wing_fh4_boneWing", [(0.0, 0.7, 1.9), (0.5, 0.7, 1.9), (0.0, 0.7, 2.0)]),
            _section("wing_fh4_boneCap", [(0.0, 0.75, 1.9), (0.2, 0.75, 1.9), (0.0, 0.75, 1.95)]),
        ]
        grps = fh4_aero.groups(plan, None, body, Placement(-0.4, 0.15), donor)
        self.assertEqual(len(grps), 3)
        self.assertEqual(grps[0].sections, ("wing_fh4_bonePiston",))
        self.assertTrue(grps[0].reuse_owner)
        self.assertTrue(all(not g.reuse_owner for g in grps[1:]))
        alloc = independent.allocate(donor, bytes(modl), grps, b"seed")
        self.assertEqual(max(r.slot for r in upvh.parse(alloc.hierarchy).records), 31)

    def test_contact_score_spatial_hash_matches_bruteforce(self):
        rng = np.random.default_rng(42)

        def brute(w, t):
            if not len(w) or not len(t):
                return (0, -math.inf)
            lo = w.min(axis=0) - MOUNT_TOUCH
            hi = w.max(axis=0) + MOUNT_TOUCH
            near = t[((t >= lo) & (t <= hi)).all(axis=1)]
            if not len(near):
                return (0, -math.inf)
            d2 = np.sum((w[:, None, :] - near[None, :, :]) ** 2, axis=2).min(axis=1)
            hits = int((d2 <= MOUNT_TOUCH * MOUNT_TOUCH).sum())
            return (hits, -math.sqrt(float(d2.min()))) if hits else (0, -math.inf)

        for scale in (0.05, 0.5, 2.0):
            w = rng.uniform(-scale, scale, size=(250, 3))
            t = rng.uniform(-scale, scale, size=(600, 3))
            # Include exact-boundary pairs at distance == MOUNT_TOUCH.
            t[0] = w[0] + np.array([MOUNT_TOUCH, 0.0, 0.0])
            t[1] = w[1] + np.array([0.0, MOUNT_TOUCH * 0.999999, 0.0])
            self.assertEqual(active_aero._contact_score(w, t), brute(w, t))
        # Empty and disjoint cases
        self.assertEqual(active_aero._contact_score(np.empty((0, 3)), np.ones((5, 3))), (0, -math.inf))
        self.assertEqual(active_aero._contact_score(np.zeros((5, 3)), np.ones((5, 3)) * 5.0), (0, -math.inf))

    def test_legacy_bumper_parented_role124_fallback_chassis_and_boot(self):
        # Legacy donors 163/244 parent a unique trackless role-124 record under rear bumper role 36.
        # FH4 active wings must fall back to structural chassis (role 38) or boot (role 5) owners
        # while keeping the bumper-parented role-124 record stationary, and rejecting duplicate or
        # animated role-124 owners cleanly.
        def make_legacy_donor(*, dup_role124: bool = False):
            tree, _ = _fixture()
            chassis = tree.root.children[0]
            chassis.entries["bodies"] = bytes(176)
            chassis.collision = _model(0)
            boot = chassis.children[-2]
            boot.record = replace(boot.record, role=5)
            boot.entries["hinges"] = bytes(48)
            bumper = chassis.children[-1]
            spoiler = _node(1, 124, 5, 5, bodies=bytes(176))
            spoiler.collision = _model(3)
            bumper.children.append(spoiler)
            if dup_role124:
                extra = _node(1, 124, 6, 6, bodies=bytes(176))
                extra.collision = _model(4)
                chassis.children.append(extra)
            ids = [b"mainpart"]
            for n in tree.root.walk():
                if n.record.uid:
                    n.record.uid = len(ids).to_bytes(8, "little")
                    ids.append(n.record.uid)
            modl = bytearray(16 + 96 * len(ids))
            struct.pack_into("<3I", modl, 0, len(ids), 0, len(modl))
            for i, uid in enumerate(ids):
                struct.pack_into("<8sII", modl, 16 + 96 * i + 64, uid, 0, len(modl))
            return tree.encode(), bytes(modl)

        plan = self._make_plan(z_sign=1.0)
        plan.drawn_bones.update({"bonePiston", "boneWing", "boneCap"})
        place = Placement(-0.4, 0.15)
        wing_secs = [
            _section("wing_fh4_bonePiston", [(0.0, 0.5, 1.8), (0.1, 0.5, 1.8), (0.0, 0.6, 1.8)]),
            _section("wing_fh4_boneWing", [(0.0, 0.7, 1.9), (0.5, 0.7, 1.9), (0.0, 0.7, 2.0)]),
            _section("wing_fh4_boneCap", [(0.0, 0.75, 1.9), (0.2, 0.75, 1.9), (0.0, 0.75, 1.95)]),
        ]
        near_pts = [(0.0, 0.51, 1.8), (0.1, 0.51, 1.8), (0.0, 0.61, 1.8)]
        far_pts = [(0.0, 0.1, 0.0), (0.1, 0.1, 0.0), (0.0, 0.2, 0.0)]
        body_chassis = [*wing_secs, _section("trunk", far_pts), _section("body", near_pts)]
        body_boot = [*wing_secs, _section("trunk", near_pts), _section("body", far_pts)]

        donor, modl = make_legacy_donor()
        for body, exp_role, exp_owner in ((body_chassis, 38, (0, 0)), (body_boot, 5, (3, 3))):
            with self.subTest(owner_role=exp_role):
                grps = fh4_aero.groups(plan, None, body, place, donor)
                self.assertEqual(len(grps), 3)
                self.assertTrue(all(g.owner_role == exp_role and not g.reuse_owner for g in grps))
                self.assertTrue(all(g.tracks[0].tail == active_aero._ZERO_TAIL for g in grps))
                alloc = independent.allocate(donor, modl, grps, b"seed")
                self.assertEqual(alloc.owner, exp_owner)
                self.assertEqual(alloc.reserved_owners, frozenset())
                final = alloc.finish(alloc.hierarchy)
                h = upvh.parse(final)
                anim = panel_animation.read(final)
                r124 = [r for r in h.records if r.type == 1 and r.role == 124]
                self.assertEqual(len(r124), 1)
                self.assertNotIn(r124[0].index, anim.bindings)
                self.assertEqual(h.records[upvh.parents(h)[r124[0].index]].role, 36)

        # Duplicate role-124 and animated bumper-parented role-124 stay rejected; fixed-wing (plan=None) is empty.
        dup_donor, _ = make_legacy_donor(dup_role124=True)
        self.assertEqual(fh4_aero.groups(plan, None, body_chassis, place, dup_donor), ())
        r124_idx = next(r.index for r in upvh.parse(donor).records if r.type == 1 and r.role == 124)
        k = (panel_animation.Key(0, 0, 0, 0), panel_animation.Key(0, 0, 0, 1))
        anim_donor = panel_animation.write(
            donor, panel_animation.Animation((panel_animation.Track(1, k, k, b"opaque"),), {r124_idx: range(1)})
        )
        self.assertEqual(fh4_aero.groups(plan, None, body_chassis, place, anim_donor), ())
        self.assertEqual(fh4_aero.groups(None, None, body_chassis, place, donor), ())
