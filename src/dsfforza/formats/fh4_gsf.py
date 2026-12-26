"""FH4 Granny animation graph gauge scales from Animations/*.gsf.

See research/fh4-gauges.md. Read the named parameter and track edges,
rather than assuming a node label or a fixed position within the graph.
"""

from __future__ import annotations

import math
import struct
import zlib
from collections import defaultdict
from dataclasses import dataclass

import numpy as np

# Granny file magic for little-endian 32- or 64-bit pointers.
_POINTER = {
    bytes.fromhex("29de6cc0baa4532b25f5b7a5f666e2ee"): 4,
    bytes.fromhex("e59b495e6f631f141e13eba990beedc4"): 8,
}
_SLOTS = {"speedometer": "speed", "tachometer": "tach"}
_FULL = 0xFFFF  # RemapPoints.x and .y are normalized unsigned 16-bit codes.


@dataclass(frozen=True)
class AeroStage:
    """One DSF-compatible active-aero stage decoded from an FH4 GSF state machine."""

    kind: int  # 1 = speed, 0 = speed-gated air brake
    clip: str  # Animations/<clip>.gr2 stem


@dataclass(frozen=True)
class _Identity:
    maximum: float
    codes: tuple[int, ...]


_AERO_SM = frozenset({"activeaero", "active aero"})
_OP_LT, _OP_GT, _OP_LE, _OP_GE = 0, 1, 2, 3
_SPEED_PARAM = ("dynamics", "speedmphlongitudinal")
_BRAKE_PARAM = ("dynamics", "brakeinput")


class _Graph:
    def __init__(self, blob):
        self.width = _POINTER.get(blob[:16])
        if self.width is None or len(blob) < 456:
            raise ValueError("Not a Granny GSF")
        version, length, crc, table, count, ts, _, section, base, tag = struct.unpack_from("<10I", blob, 32)
        if (
            (version, table, count, ts, section, base, tag) != (7, 72, 8, 6, 0, 0, 0x806574E2)
            or len(blob) != length
            or zlib.crc32(blob[104:]) != crc
        ):
            raise ValueError("Unexpected FH4 GSF header")
        self.data, self.links = self._section(blob, 0)
        schema, refs = self._section(blob, 6)
        # The first member of each concrete node schema is ContextUID_<kind>.
        # The corresponding variant references precede each instance pointer.
        types = {}
        for field, (target, offset) in refs.items():
            if target == 0 and self.data.startswith(b"ContextUID_", offset):
                kind = self._text(offset).removeprefix("ContextUID_")
                if kind == "linear_remap" and not self._remap_schema(schema, refs, field - 4):
                    continue
                types[field - 4] = kind
        self.nodes = {}
        for field, (target, offset) in self.links.items():
            if target == 6 and offset in types and field + self.width in self.links:
                self.nodes[self.ptr(field + self.width)] = types[offset]

    def _remap_schema(self, schema, refs, node):
        # Granny member records are 32 (LE32) or 44 (LE64) bytes. Follow
        # linear_remapToken -> RemapPoints -> two scalar u16 members.
        stride = 20 + 3 * self.width

        def member(at, kind, name):
            target, pos = refs.get(at + 4, (None, None))
            return (
                target == 0
                and self.data.startswith(name + b"\0", pos)
                and struct.unpack_from("<I", schema, at)[0] == kind
                and struct.unpack_from("<I", schema, at + 4 + 2 * self.width)[0] == 0
            )

        field = node + 2 * stride
        for kind, name in ((2, b"linear_remapToken"), (3, b"RemapPoints")):
            if not member(field, kind, name):
                return False
            section, field = refs.get(field + 4 + self.width, (None, None))
            if section != 6:
                return False
        return (
            member(field, 16, b"x")
            and member(field + stride, 16, b"y")
            and schema[field + 2 * stride : field + 2 * stride + 4] == bytes(4)
        )

    def _section(self, blob, index):
        codec, pos, n, size, _, _, _, reloc, count = struct.unpack_from("<9I", blob, 104 + 44 * index)
        if pos + n > len(blob) or reloc + 12 * count > len(blob):
            raise ValueError("Truncated GSF section")
        if codec or n != size:
            raise ValueError("Unsupported GSF section")
        links = {}
        for src, target, dest in struct.iter_unpack("<III", blob[reloc : reloc + 12 * count]):
            if src + self.width > size or target not in (0, 6) or src in links:
                raise ValueError("Invalid GSF relocation")
            links[src] = (target, dest)
        return blob[pos : pos + n], links

    def ptr(self, field):
        target, offset = self.links.get(field, (None, None))
        if target != 0 or offset >= len(self.data):
            raise ValueError("Bad GSF node pointer")
        return offset

    def _text(self, pos):
        return self.data[pos : self.data.index(0, pos)].decode("ascii")

    def name(self, field):
        return self._text(self.ptr(field))

    def u32(self, pos):
        return struct.unpack_from("<I", self.data, pos)[0]

    def array(self, field, stride):
        n = self.u32(field)
        if not n:
            return range(0)
        start = self.ptr(field + 4)
        end = start + n * stride
        if end > len(self.data):
            raise ValueError("Bad GSF array")
        return range(start, end, stride)

    def edges(self, node, *, outputs=False):
        # nodeToken.Name pointer, NameIsDefault and X,Y, then InputEdges and OutputEdges.
        base = self.ptr(node + 4) + self.width + 12
        if outputs:
            base += 4 + self.width
        return self.array(base, 16 + 3 * self.width)

    def other(self, edge):
        # EdgeName, EdgeType, IsInternal, ForwardEdge, OtherNode variant, OtherNodeEdge.
        field = edge + 12 + 2 * self.width
        # Unconnected sockets have no OtherNode relocation. Keep the other
        # branches readable, while still rejecting invalid non-null pointers.
        if field not in self.links:
            return None, None
        return self.ptr(field), self.u32(edge + 12 + 3 * self.width)

    def payload(self, node):
        return self.ptr(node + 4 + self.width)

    def _opt_ptr(self, field):
        if field not in self.links:
            return None
        return self.ptr(field)

    def _variant_ptr(self, field):
        return self._opt_ptr(field + self.width)

    def _node_name(self, node):
        return self.name(self.ptr(node + 4))

    def _children(self, node):
        # state_machine and blend_graph store containerToken at +4 + width,
        # whose first member is ChildTokens (array of VariantReference, stride 2 * width).
        container = self.ptr(node + 4 + self.width)
        return [ch for pos in self.array(container, 2 * self.width) if (ch := self._variant_ptr(pos)) is not None]

    def _transitions(self, node):
        # nodeToken: Name(w), NameIsDefault(4), X(4), Y(4), InputEdges(4+w), OutputEdges(4+w), Transitions(4+w).
        header = self.ptr(node + 4)
        base = header + 3 * self.width + 20
        return [tr for pos in self.array(base, 2 * self.width) if (tr := self._variant_ptr(pos)) is not None]

    def _start_state(self, state_machine):
        # state_machineToken sits after containerToken at +4 + 2 * width; +0 is StartState u32.
        token = self.ptr(state_machine + 4 + 2 * self.width)
        return self.u32(token)

    def _param_ref(self, node, out_idx):
        seen = set()
        while node is not None and (node, out_idx) not in seen:
            seen.add((node, out_idx))
            kind = self.nodes.get(node)
            if kind == "parameters":
                outputs = self.edges(node, outputs=True)
                if out_idx < len(outputs):
                    return self._node_name(node).casefold(), self.name(outputs[out_idx]).casefold()
                return None
            if kind not in ("blend_graph", "state_machine"):
                return None
            inputs = self.edges(node)
            if out_idx >= len(inputs):
                return None
            node, out_idx = self.other(inputs[out_idx])
        return None

    def _parse_compare(self, cond, *, invert=False):
        if self.nodes.get(cond) != "scalar_compare":
            return None
        token = self.ptr(cond + 4 + self.width)
        p = self.width
        and_cond = bool(self.u32(token + 4 + p))
        clauses = []
        for pos in self.array(token, 2 * p + 12):
            onode = self._variant_ptr(pos)
            oidx, op, value = struct.unpack_from("<IIf", self.data, pos + 2 * p)
            if onode is None or op not in (0, 1, 2, 3) or not math.isfinite(value):
                return None
            param = self._param_ref(onode, oidx)
            if param is None:
                return None
            clauses.append((param, op ^ 3 if invert else op, value))
        if not clauses:
            return None
        return (not and_cond if invert else and_cond), tuple(clauses)

    def _parse_transition(self, tr):
        kind = self.nodes.get(tr)
        if kind not in ("tr_onconditional", "tr_onloop"):
            return None
        token = self.ptr(tr + 4)
        p = self.width
        end_node = self._variant_ptr(token + 3 * p + 8)
        and_cond = bool(self.u32(token + 5 * p + 20))
        conds = [self._variant_ptr(pos) for pos in self.array(token + 5 * p + 24, 2 * p)]
        invs = [bool(self.data[pos]) for pos in self.array(token + 6 * p + 28, 1)]
        if kind == "tr_onloop":
            return kind, end_node, ()
        if not conds or (invs and len(invs) != len(conds)):
            return None
        parsed = []
        for idx, cond in enumerate(conds):
            if cond is None:
                return None
            item = self._parse_compare(cond, invert=invs[idx] if invs else False)
            if item is None:
                return None
            parsed.append(item)
        # Normalise: if the transition ANDs multiple scalar_compare blocks that are each ANDs,
        # flatten them into a single AND block; otherwise treat each block as an OR branch.
        if and_cond and len(parsed) > 1:
            if not all(is_and or len(cs) == 1 for is_and, cs in parsed):
                return None
            combined = tuple(c for _, cs in parsed for c in cs)
            return kind, end_node, ((True, combined),)
        return kind, end_node, tuple(parsed)

    def _has_linear_remap(self, node, seen=None):
        if seen is None:
            seen = set()
        if node in seen:
            return False
        seen.add(node)
        kind = self.nodes.get(node)
        if kind == "linear_remap":
            return True
        if kind in ("blend_graph", "state_machine"):
            return any(self._has_linear_remap(ch, seen) for ch in self._children(node))
        return False

    def _state_clip(self, node, seen=None):
        """Unique anim_source clip stem inside a state node, None if empty, False if ambiguous."""
        if seen is None:
            seen = set()
        if node in seen:
            return None
        seen.add(node)
        kind = self.nodes.get(node)
        if kind == "anim_source":
            payload = self.payload(node)
            return self.name(self.ptr(payload)) if payload in self.links else False
        if kind == "blend_graph":
            clips = set()
            for ch in self._children(node):
                ck = self.nodes.get(ch)
                if ck == "linear_remap":
                    return False
                if ck in ("anim_source", "blend_graph"):
                    found = self._state_clip(ch, seen)
                    if found is False:
                        return False
                    if found is not None:
                        clips.add(found)
            if len(clips) > 1:
                return False
            return next(iter(clips)) if clips else None
        return None

    def _hold_state(self, state, clips):
        """Follow a single unconditional tr_onloop from a transient engage state to its hold state."""
        trs = [self._parse_transition(tr) for tr in self._transitions(state)]
        if len(trs) == 1 and trs[0] is not None and trs[0][0] == "tr_onloop":
            nxt = trs[0][1]
            if nxt in clips and clips[nxt] == clips[state]:
                return nxt
        return state

    def _aero_state_machine(self):
        found = []
        for node, kind in self.nodes.items():
            if kind != "state_machine" or self._node_name(node).casefold() != "lodselect":
                continue
            for lod in self._children(node):
                if self._node_name(lod).casefold() != "inrace_focus":
                    continue
                for child in self._children(lod):
                    if self.nodes.get(child) == "state_machine" and self._node_name(child).casefold() in _AERO_SM:
                        found.append(child)
        return found[0] if len(found) == 1 else None

    def _parsed_out(self, state, clips):
        out = []
        for tr in self._transitions(state):
            info = self._parse_transition(tr)
            if info is not None and info[1] in clips:
                out.append(info)
        return out

    def _staged_brake_stage(self, deploy, rest, close_state, open_clip, close_clip, clips) -> AeroStage | None:
        brake_targets = [
            target
            for kind, target, blocks in self._parsed_out(deploy, clips)
            if kind == "tr_onconditional" and target not in (deploy, rest, close_state) and _is_brake_open(blocks)
        ]
        if len(brake_targets) != 1:
            return None
        brake_state = self._hold_state(brake_targets[0], clips)
        brake_clip = clips[brake_state]
        if not _valid_wing_clip(brake_clip) or brake_clip in (open_clip, close_clip):
            return None
        if any(
            kind == "tr_onconditional" and target in (deploy, rest, close_state) and _is_brake_release(blocks)
            for kind, target, blocks in self._parsed_out(brake_state, clips)
        ):
            return AeroStage(0, brake_clip)
        return None

    def _speed_stages(self, rest, clips) -> tuple[AeroStage, ...] | None:
        """Match reversible speed stage (kind 1) + optional air brake (kind 0).

        Returns `None` if no speed-open transition leaves `rest` (allowing pure air-brake
        fallback), or `()` if a speed stage was rejected (e.g. speed-window retractor).
        """
        speed_targets = [
            target
            for kind, target, blocks in self._parsed_out(rest, clips)
            if kind == "tr_onconditional" and target != rest and _is_speed_open(blocks)
        ]
        if len(speed_targets) != 1:
            return None
        deploy = self._hold_state(speed_targets[0], clips)
        open_clip = clips[deploy]
        if not _valid_wing_clip(open_clip):
            return ()
        close_targets = [
            target
            for kind, target, blocks in self._parsed_out(deploy, clips)
            if kind == "tr_onconditional" and target != deploy and _is_speed_close(blocks)
        ]
        if len(close_targets) != 1:
            return None
        close_state = close_targets[0]
        close_clip = clips[close_state]
        if not (isinstance(close_clip, str) and close_clip != open_clip and _valid_wing_clip(close_clip)):
            return ()
        # Reject speed-window retractors (FER_Enzo_02 parity): any high-speed
        # transition leaving deploy to a state that plays close_clip (or rest).
        for kind, target, blocks in self._parsed_out(deploy, clips):
            if kind == "tr_onconditional" and target not in (deploy, close_state) and _is_speed_open(blocks):
                high_clip = clips[self._hold_state(target, clips)]
                if high_clip is None or high_clip == close_clip:
                    return ()
        brake = self._staged_brake_stage(deploy, rest, close_state, open_clip, close_clip, clips)
        return (AeroStage(1, open_clip), brake) if brake is not None else (AeroStage(1, open_clip),)

    def aero_stages(self) -> tuple[AeroStage, ...]:
        """Extract DSF-compatible speed (kind 1) and/or air-brake (kind 0) rear-wing clips."""
        sm = self._aero_state_machine()
        if sm is None or self._has_linear_remap(sm):
            return ()
        states = self._children(sm)
        start_idx = self._start_state(sm)
        if not states or start_idx >= len(states):
            return ()
        rest = states[start_idx]
        clips = {st: self._state_clip(st) for st in states}
        if clips[rest] is not None:
            return ()

        speed = self._speed_stages(rest, clips)
        if speed is not None:
            return speed

        # Pure speed-gated air brake (kind 0 only, including MCL_P1_13 ignoring >135 mph DRS).
        brake_targets = [
            target
            for kind, target, blocks in self._parsed_out(rest, clips)
            if kind == "tr_onconditional" and target != rest and _is_brake_open(blocks)
        ]
        if len(brake_targets) == 1:
            brake_state = self._hold_state(brake_targets[0], clips)
            brake_clip = clips[brake_state]
            if _valid_wing_clip(brake_clip) and any(
                kind == "tr_onconditional" and target != brake_state and _is_brake_release(blocks)
                for kind, target, blocks in self._parsed_out(brake_state, clips)
            ):
                return (AeroStage(0, brake_clip),)
        return ()

    def _parameter(self, node, index, family):
        # Public output names run parallel to the 36-byte records.
        if self.name(self.ptr(node + 4)).casefold() != "gauges":
            return None
        records = self.array(self.payload(node), 36)
        outputs = self.edges(node, outputs=True)
        if index >= len(records) or len(outputs) != len(records) or self.name(outputs[index]).casefold() != family:
            return None
        low, _, high = struct.unpack_from("<fff", self.data, records[index])
        if low != 0 or high <= 0 or not math.isfinite(high):
            return None
        return high

    def _maximum(self, node, family):
        # Follow the time node's sole edge through the state-machine and blend
        # graph sockets. Autovista and InRace_Focus have separate branches.
        edges = self.edges(node)
        if len(edges) != 1:
            return None
        edge = edges[0]
        seen = set()
        while edge not in seen:
            seen.add(edge)
            parent, index = self.other(edge)
            kind = self.nodes.get(parent)
            if kind == "parameters":
                return self._parameter(parent, index, family)
            if kind not in ("blend_graph", "state_machine"):
                return None
            inputs = self.edges(parent)
            if index >= len(inputs):
                return None
            edge = inputs[index]
        return None

    def _equation(self, node, family):
        if self.nodes.get(node) != "linear_equation":
            return None
        a, b = struct.unpack_from("<ff", self.data, self.payload(node))
        if a <= 0 or not math.isfinite(a) or b != 0:
            return None
        maximum = self._maximum(node, family)
        return (maximum, a) if maximum is not None else None

    def _remap(self, node, family):
        try:
            inputs = self.edges(node)
            if len(inputs) != 1 or self.name(inputs[0]) != "Input":
                return None
            outputs = self.edges(node, outputs=True)
            if len(outputs) != 1 or self.name(outputs[0]) != "Output":
                return None
            maximum = self._maximum(node, family)
            points = self.array(self.payload(node), 4)
            if maximum is None or not 2 <= len(points) <= _FULL + 1:
                return None
            codes = []
            for pos in points:
                x, y = struct.unpack_from("<HH", self.data, pos)
                if x != y or (codes and x <= codes[-1]):
                    return None
                codes.append(x)
            if codes[0] == 0 and codes[-1] == _FULL:
                return _Identity(maximum, tuple(codes))
        except (struct.error, ValueError):
            return None
        return None

    def _slot(self, edge):
        source, index = self.other(edge)
        if self.nodes.get(source) == "anim_source":
            payload = self.payload(source)
            if payload in self.links:
                return _SLOTS.get(self.name(self.ptr(payload)).casefold()), index
        return None, None

    def _branches(self):
        slopes = defaultdict(list)
        for node, kind in self.nodes.items():
            if kind != "timeselect":
                continue
            # Pose must refer to the slot of the corresponding GR2. Several
            # builds use generic node labels "Time select" and "Linear Eq.".
            edges = defaultdict(list)
            for edge in self.edges(node):
                edges[self.name(edge).casefold()].append(edge)
            for pose in edges["pose"]:
                family, pose_index = self._slot(pose)
                if family is None:
                    continue
                slope = None
                if len(edges["pose"]) == len(edges["time"]) == 1 and self.u32(self.payload(node)) == 1:
                    time, index = self.other(edges["time"][0])
                    if self.nodes.get(time) == "linear_remap" and index == pose_index == 0:
                        slope = self._remap(time, family)
                    else:
                        slope = self._equation(time, family)
                slopes[family].append(slope)
        return slopes

    def scales(self, archive=None):
        scales = {}
        for family, branches in self._branches().items():
            if None in branches or len(set(branches)) != 1:
                continue
            scale = branches[0]
            if isinstance(scale, _Identity):
                # Require both stock selectors, including the same interior
                # marks. Only reduce to t = input / MaxValue with a clip.
                if len(branches) != 2 or archive is None or not _matches_clip(archive, family, scale):
                    continue
                scale = scale.maximum, 1 / scale.maximum
            scales[family] = scale
        return scales


def _matches_clip(archive, family, remap):
    # Use the converter's exact clip, bone and long arc. Import locally
    # because the converter itself reads graph scales from this module.
    from dsfforza.convert import fh4

    try:
        duration, track, basis = fh4.motion(archive, family + "ometer", "bone" + family.title())
        curve = track.orientation
        first, last = curve.controls[[0, -1]]
        _, sweep = fh4.needle_arc(first, last, basis)
    except (ValueError, IndexError, KeyError, struct.error):
        return False
    if not math.isfinite(duration) or duration <= 0 or not 0 < sweep < 360:
        return False

    # DSF stores integer degrees per 80 mph or 5 krpm. Compare the
    # *encoded* constant rotation to the GR2 pose at every u16 time code.
    span = remap.maximum / (80 if family == "speed" else 5)
    word = round(sweep / span)
    if not 0 < word <= 0xFFFFFFFF:  # UPVH gauge sweep is a u32.
        return False
    t = np.arange(_FULL + 1) / _FULL
    samples = np.array([curve.sample(time) for time in t * duration])
    norms = np.linalg.norm(samples, axis=1)
    if not np.all(norms > 0):
        return False
    samples /= norms[:, None]
    # Great circle from first to last, preserving quaternion signs even
    # for sweeps over 180 degrees. This tests the rotation axis as well.
    start = first / np.linalg.norm(first)
    tangent = last - (start @ last) * start
    tangent /= np.linalg.norm(tangent)
    half = np.radians(t * word * span) / 2
    dot = np.cos(half) * (samples @ start) + np.sin(half) * (samples @ tangent)
    error = np.degrees(2 * np.arccos(np.clip(dot, -1, 1)))
    # At most half a sweep word over the full scale. Each authored mark
    # must also agree to half a word at its own input (fh4-gauges.md).
    marks = list(remap.codes[1:])
    return np.all(error < span / 2) and np.all(error[marks] < t[marks] * span / 2)


def _valid_wing_clip(clip) -> bool:
    return isinstance(clip, str) and bool(clip) and not clip.casefold().startswith(("vent", "bodyvent"))


def _speed_brake_only(clauses) -> bool:
    return bool(clauses) and all(param in (_SPEED_PARAM, _BRAKE_PARAM) for param, _, _ in clauses)


def _is_speed_open_block(clauses, *, is_and: bool) -> bool:
    if not _speed_brake_only(clauses) or (not is_and and len(clauses) > 1):
        return False
    has_speed_hi = any(p == _SPEED_PARAM and op in (_OP_GT, _OP_GE) and v > 0 for p, op, v in clauses)
    has_brake_hi = any(p == _BRAKE_PARAM and op in (_OP_GT, _OP_GE) for p, op, _ in clauses)
    return has_speed_hi and not has_brake_hi


def _is_speed_open(blocks) -> bool:
    return bool(blocks) and all(_is_speed_open_block(cs, is_and=is_and) for is_and, cs in blocks)


def _is_speed_close(blocks) -> bool:
    return bool(blocks) and all(
        cs and all(p == _SPEED_PARAM and op in (_OP_LT, _OP_LE) and v > 0 for p, op, v in cs) for _, cs in blocks
    )


def _is_brake_open(blocks) -> bool:
    if not blocks:
        return False
    for is_and, cs in blocks:
        if not _speed_brake_only(cs) or (not is_and and len(cs) > 1):
            return False
        has_speed_hi = any(p == _SPEED_PARAM and op in (_OP_GT, _OP_GE) and v > 0 for p, op, v in cs)
        has_brake_hi = any(p == _BRAKE_PARAM and op in (_OP_GT, _OP_GE) and v > 0 for p, op, v in cs)
        if not (has_speed_hi and has_brake_hi):
            return False
    return True


def _is_brake_release(blocks) -> bool:
    if not blocks:
        return False
    saw_brake_lo = False
    for _, cs in blocks:
        if not _speed_brake_only(cs):
            return False
        if any(p == _BRAKE_PARAM and op in (_OP_GT, _OP_GE) for p, op, _ in cs):
            return False
        if any(p == _BRAKE_PARAM and op in (_OP_LT, _OP_LE) for p, op, _ in cs):
            saw_brake_lo = True
    return saw_brake_lo


def read_aero(blob: bytes) -> tuple[AeroStage, ...]:
    """Read DSF-compatible active-aero stages from one GSF blob."""
    try:
        return _Graph(blob).aero_stages()
    except (struct.error, ValueError):
        return ()


def read_aero_stages(archive) -> tuple[AeroStage, ...]:
    """Read DSF-compatible active-aero rear-wing stages from the archive's sole Animations/*.gsf."""
    files = [
        name
        for name in archive.namelist()
        if name.casefold().startswith("animations/") and name.casefold().endswith(".gsf")
    ]
    if len(files) != 1:
        return ()
    return read_aero(archive.read(files[0]))


def read_archive(archive):
    """Read the car's sole animation graph. Missing or ambiguous graphs keep static needles."""
    files = [
        name
        for name in archive.namelist()
        if name.casefold().startswith("animations/") and name.casefold().endswith(".gsf")
    ]
    if len(files) != 1:
        return {}
    return read_scales(archive.read(files[0]), archive=archive)


def read_scales(blob: bytes, *, archive=None) -> dict[str, tuple[float, float]]:
    """Read linear scales. Identity tables also need a matching GR2 in the archive."""
    try:
        return _Graph(blob).scales(archive)
    except (struct.error, ValueError):
        # An unreadable optional animation graph keeps the original static cabin.
        return {}


def dial_limit(scale: tuple[float, float], family: str, sweep: float) -> float | None:
    """Check the maximum and linear coefficient at DSF precision.

    For identity tables the coefficient is derived. Their independent
    check against the actual clip has already taken place in _matches_clip.
    """
    maximum, a = scale
    # DSF writes integer degrees per 80 mph / 5000 rpm and stores the top mark
    # to tenths in GaugeCalibration (convert/cockpit/geometry.py). GSF uses
    # mph and thousands of rpm. See research/fh4-gauges.md for the dial faces.
    if family not in _SLOTS.values() or any(not math.isfinite(v) or v <= 0 for v in (*scale, sweep)):
        return None
    units = 1000 if family == "tach" else 1
    top = maximum * units
    end = units / a
    if round(top, 1) <= 0:
        return None
    per = (5000 if family == "tach" else 80) * sweep
    if round(top, 1) == round(end, 1) and round(per / top) == round(per / end):
        return top
    return None
