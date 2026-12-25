"""Synthetic AWHF trees. No game files needed."""

import struct
import unittest

from dsfforza import REPO
from dsfforza.formats import panel_animation as pa
from dsfforza.formats import upvh
from dsfforza.formats.upvh_writer import Node, Tree, make_header, make_record


def _node(kind, role, slot=-1, model=-1, *, tracks=(-1, 0), **entries):
    header = bytearray(96)
    struct.pack_into("<4s8xII", header, 0, b"AWHF", 26, 1)
    raw = bytearray(b"\xff" * 80)
    raw[12:20] = bytes(8)
    raw[68:] = bytes(range(12))  # unknown words survive a rebuild
    struct.pack_into("<HH", raw, 8, kind, role)
    struct.pack_into("<bBh", raw, 40, *tracks, model)
    struct.pack_into("<h", raw, 52, slot)
    if kind in (1, 2):
        raw[:8] = b"abcd1234"
    return Node(upvh.parse(bytes(header + raw)).records[0], entries)


def _model(n):
    return struct.pack("<IIfI", 16 + 96 * n, 96 * n, 1.25, n) + bytes(96 * n)


def _tree():
    root = _node(4, 0)
    root.collision = _model(3)
    body = _node(1, 38, 0, 0, bodies=bytes(176))
    door = _node(1, 32, 1, 1, hinges=b"d" * 48)
    door.collision = _model(1)
    mirror = _node(1, 41, 2, 2, mirrors=bytes(16))
    mirror.children.append(_node(3, 73, markers=b"a" * 32))
    door.children.append(mirror)
    body.children = [door, _node(3, 92, markers=b"b" * 32)]
    root.children = [body]
    return Tree(struct.pack("<4s8xI80x", b"AWHF", 26), root)


class Writer(unittest.TestCase):
    def test_remount_recomputes_door_flag_and_pops(self):
        data = _tree().encode()
        before = upvh.parse(data)
        self.assertEqual(upvh.read_tree_fields(before.records[2].raw), (1, 0, 1))
        self.assertEqual(upvh.read_tree_fields(before.records[4].raw), (0, 1, 1))
        tree = Tree.decode(data)
        body = tree.root.children[0]
        body.children.insert(1, body.children[0].children.pop())
        after = upvh.parse(tree.encode())
        self.assertEqual(upvh.parents(after), [None, 0, 1, 1, 3, 1])
        self.assertEqual(upvh.read_tree_fields(after.records[2].raw), (0, 1, 1))
        self.assertEqual(upvh.read_tree_fields(after.records[4].raw), (0, 0, 0))
        self.assertEqual(after.records[3].raw[68:], bytes(range(12)))
        broken = bytearray(after.data)
        broken[96 + 2 * 80 + 12] |= 1
        with self.assertRaisesRegex(ValueError, "stale tree"):
            Tree.decode(bytes(broken))

    def test_permuted_tables_and_selective_reindex(self):
        tree = Tree.decode(_tree().encode())
        body = tree.root.children[0]
        body.children.reverse()
        data = tree.encode(preserve_indices=True)
        self.assertEqual(Tree.decode(data).encode(preserve_indices=True), data)
        self.assertEqual(upvh.parse(data).table("markers"), [b"a" * 32, b"b" * 32])
        body.children.insert(0, _node(17, 0, lights=bytes(64)))
        after = upvh.parse(tree.encode(reindex={"lights"}))
        self.assertEqual(after.table("markers"), upvh.parse(data).table("markers"))
        self.assertEqual(after.records[2].light, 0)
        self.assertEqual(upvh.parse(tree.encode()).table("markers"), [b"b" * 32, b"a" * 32])
        body.children.append(_node(17, 0, lights=bytes(64)))
        with self.assertRaisesRegex(ValueError, "order"):
            tree.encode()

    def test_pdl_offsets_and_unreferenced_tail(self):
        tree = _tree()
        tree.trailing_models = (_model(4),)
        tree = Tree.decode(tree.encode())
        tree.root.children[0].children[0].collision = _model(2)
        data = tree.encode()
        h = upvh.parse(data)
        self.assertEqual(h.records[0].collision, len(_model(2)))
        self.assertEqual(h.records[2].collision, 0)
        self.assertEqual(data[h.pdl_offset + 16 :], _model(2) + _model(3) + _model(4))
        self.assertEqual(struct.unpack_from("<4I", data, h.pdl_offset), (1, 3, h.pdl_size - 16, 16))
        self.assertEqual(Tree.decode(data).encode(), data)
        broken = bytearray(data)
        broken[96 + 32] += 1
        with self.assertRaisesRegex(ValueError, "offset"):
            Tree.decode(bytes(broken))
        tree.root.collision = _model(1)[:-1]
        with self.assertRaisesRegex(ValueError, "length"):
            tree.encode()

    def test_shared_parts_and_unbound_animation(self):
        tree = _tree()
        tree.anim_descriptors = bytes(range(48))
        tree.anim_keys = bytes(range(48, 240))
        tree.header = tree.header[:0x30] + b"XY" + tree.header[0x32:]
        body = tree.root.children[0]
        body.children.append(_node(1, 124, -1, 2, tracks=(1, 2)))
        for role in (27, 28):
            body.children.append(_node(2, role, 0, 0, wheels=bytes(32)))
        data = tree.encode()
        self.assertEqual(Tree.decode(data).encode(), data)
        h = upvh.parse(data)
        self.assertEqual(h.records[-1].uid, h.records[-2].uid)
        self.assertEqual(h.records[-1].uid, b"1234abcd")
        self.assertEqual([r.raw[12] & 2 for r in h.records], [2, 2, 0, 0, 0, 0, 0, 0, 0])
        self.assertEqual(h.counts["anim_keys"], 12)
        self.assertEqual(data[0x2E:0x32], b"\x03\x00XY")
        self.assertEqual(h.records[6].raw[40:42], b"\x01\x02")
        self.assertEqual(b"".join(h.table("anim_keys")), tree.anim_keys)
        self.assertEqual(b"".join(h.table("anim_descriptors")), tree.anim_descriptors)
        tree.anim_descriptors = tree.anim_descriptors[:32]
        with self.assertRaisesRegex(ValueError, "animation range"):
            tree.encode()

    def test_four_plus_two_keys_bound_and_disabled(self):
        tree = _tree()
        tree.root.children[0].children.insert(0, _node(17, 0, lights=bytes(64)))
        data = tree.encode()
        keys = tuple(pa.Key(0, i, 0, i) for i in range(4))
        track = pa.Track(1, keys, keys[:2], b"opaque")
        start = upvh.parse(data).offsets["lights"]
        for bindings in ({3: range(1)}, {}):
            animation = pa.Animation((track,), bindings)
            result = pa.write(data, animation)
            h = upvh.parse(result)
            self.assertEqual((h.counts["anim_descriptors"], h.counts["anim_keys"]), (1, 6))
            self.assertEqual(h.offsets["anim_keys"], start + 16)
            self.assertEqual(h.offsets["lights"], start + 7 * 16)
            self.assertEqual(result[start + 7 * 16 :], data[start:])
            self.assertEqual(Tree.decode(result).encode(), result)
            self.assertEqual(pa.read(result), animation)
            self.assertEqual(pa.write(result, pa.Animation((), {})), data)

    def test_independent_u16_counts_and_limits(self):
        tree = _tree()
        tree.anim_descriptors = bytes(256 * 16)
        tree.anim_keys = bytes(1025 * 16)
        data = tree.encode()
        self.assertEqual(Tree.decode(data).encode(), data)
        for name in ("anim_keys", "anim_descriptors"):
            for invalid in (bytes(15), bytes(65536 * 16)):
                tree = _tree()
                setattr(tree, name, invalid)
                with self.assertRaisesRegex(ValueError, name):
                    tree.encode()

    def test_last_dispatchable_descriptor(self):
        tree = _tree()
        tree.anim_descriptors = bytes(256 * 16)
        tree.anim_keys = bytes(1024 * 16)
        body = tree.root.children[0]
        body.children.append(_node(1, 124, 3, 3, tracks=(127, 128)))
        self.assertEqual(Tree.decode(tree.encode()).anim_descriptors, tree.anim_descriptors)
        body.children[-1] = _node(1, 124, 3, 3, tracks=(127, 129))
        with self.assertRaisesRegex(ValueError, "animation range"):
            tree.encode()

    def test_limits_and_order(self):
        tree = _tree()
        body = tree.root.children[0]
        for i in range(3, 64):
            body.children.append(_node(1, 0, i if i < 32 else -1, i))
        body.children.extend(_node(3, 77, markers=bytes(32)) for _ in range(4))
        Tree.decode(tree.encode())
        for extra in (
            _node(1, 0, 32, 63),
            _node(1, 0, -1, 64),
            _node(3, 77, markers=bytes(32)),
            _node(1, 0, -1, 1),
            _node(1, 0, 3, 63),
            body,
        ):
            body.children.append(extra)
            with self.assertRaises(ValueError):
                tree.encode()
            body.children.pop()

    def test_bad_subtrees_and_indices(self):
        data = _tree().encode()
        for offset, value in ((96 + 80 + 20, 0), (96 + 160 + 20, 5), (96 + 4 * 80 + 26, 1)):
            broken = bytearray(data)
            broken[offset] = value
            with self.assertRaises(ValueError):
                Tree.decode(bytes(broken))

    def test_headlight_exception_is_import_only(self):
        tree = _tree()
        outer = _node(1, 51, 3, 3)
        outer.children.append(_node(1, 51, 4, 4))
        tree.root.children[0].children.append(outer)
        raw = bytearray(tree.encode())
        self.assertEqual(raw[96 + 6 * 80 + 24], 0)
        raw[96 + 6 * 80 + 24] = 1
        decoded = Tree.decode(bytes(raw))
        self.assertEqual(decoded.encode(), raw)
        decoded.root.children[0].children[-1].children.clear()
        with self.assertRaisesRegex(ValueError, "headlight pop"):
            decoded.encode()


class SourceReplay(unittest.TestCase):
    def test_missing_marker_needs_unique_section_pair_and_body(self):
        from tools.re import upvh_survey

        from dsfforza.convert.exhaust import Tip

        tree = _tree()
        body = tree.root.children[0]
        tips = [Tip((0, 0, -2), (0, 0, -1), (0.1, 0.1))]
        named = [("exhausta", tips)]
        sections = {"1": {"exhausta": {"0,0 chassis": 5}}}
        resolve = upvh_survey._new_parents
        self.assertEqual(resolve(tree, named, tips, sections), [body])
        self.assertEqual(resolve(tree, named * 2, tips, sections), "no unique section")
        self.assertEqual(resolve(tree, named, tips, {"1": {}}), "no unique damage pair")
        mixed = {**sections, "3": {"exhausta": {"1,1 door": 2}}}
        self.assertEqual(resolve(tree, named, tips, mixed), "no unique damage pair")
        body.children.insert(0, _node(1, 0, -1, 0))
        self.assertEqual(resolve(tree, named, tips, sections), "no unique body")
        body.children.pop(0)
        body.entries.clear()
        self.assertEqual(resolve(tree, named, tips, sections), "no unique body")

    def test_shared_wheel_uses_front_size_for_both_cylinders(self):
        from tools.re import upvh_survey

        from dsfforza.convert.forza2dsf.car import CarDims

        template = bytearray(_model(1))
        struct.pack_into("<I", template, 84, 0x901)
        dims = CarDims(2.5, 0, 1.75, 0.25, 0.25, "test")
        tyres = {"front": (0.5, 0.25), "rear": (0.75, 0.375)}
        for split in (False, True):
            tree = _tree()
            for role in (28, 27, 30, 29):
                wheel = _node(2, role, 0, 0, wheels=bytes(32), hinges=bytes(48))
                wheel.collision = bytes(template)
                tree.root.children[0].children.append(wheel)
            upvh_survey._axles(tree, dims, tyres, {}, split=split)
            data = upvh_survey._wheel_data(Tree.decode(tree.encode()))
            for role, (hub, hinge, model) in data.items():
                self.assertEqual(hub[:12], hinge[:12])
                diameter, width = tyres["rear" if split and role in (29, 30) else "front"]
                self.assertEqual(struct.unpack_from("<3f", model, 96), (width / 2, diameter / 2, 0))
                x, _, z = struct.unpack_from("<3f", hub)
                self.assertEqual(x, (1.75 - width) / 2 * (1 if role in (27, 29) else -1))
                self.assertEqual(z, 1.25 if role in (27, 28) else -1.25)

    def test_new_exhaust_leaves_and_ambiguous_parents(self):
        from tools.re import upvh_survey

        from dsfforza.convert.exhaust import Tip

        tree = _tree()
        body = tree.root.children[0]
        body.children.append(_node(3, 77, markers=bytes(32)))
        tips = [Tip((x, 0, -2), (0, 0, -1), (0.1, 0.1)) for x in (-0.5, 0.5)]
        self.assertEqual(upvh_survey._exhausts(tree, tips), "generated")
        result = Tree.decode(tree.encode())
        markers = upvh_survey._markers(result)
        self.assertEqual([struct.unpack_from("<4f", m) for _, _, m in markers], [(*t.centre, 1) for t in tips])
        self.assertEqual([role for _, role, _ in markers], [38, 38])
        body.children[0].children.append(body.children.pop())
        before = tree.encode()
        self.assertEqual(upvh_survey._exhausts(tree, tips[:1]), "multiple parents")
        self.assertEqual(tree.encode(), before)


class HostFreeDerivation(unittest.TestCase):
    def test_hinge_axis_bit_and_record_flags(self):
        cases = [
            ((-1.0, 0.0, 0.0), 0x01),
            ((0.0, -0.9, 0.1), 0x02),
            ((0.0, 0.0, -1.0), 0x04),
            ((1.0, 0.0, 0.0), 0x08),
            ((0.1, 0.99, 0.0), 0x10),
            ((0.0, 0.0, 1.0), 0x20),
            ((0.0, 0.0, 0.0), 0x00),
        ]
        for axis, want in cases:
            self.assertEqual(upvh.hinge_axis_bit(axis), want)
        self.assertEqual(
            upvh.record_flags(1, can_detach=True, has_mirror=True, hinge_axis_bits=0x10),
            0x00100007,
        )
        self.assertEqual(upvh.record_flags(3), 0)
        self.assertEqual(upvh.record_flags(2, hinge_axis_bits=0x01), 0x00010000)

    def test_host_free_tree_from_scratch_and_derive_flags(self):
        def uid(n):
            return struct.pack("<Q", 0x1000 + n)

        root = Node(make_record(4, 0), collision=_model(3))
        chassis = Node(make_record(5, 256, uid=uid(1)))
        body = Node(make_record(1, 38, uid=uid(2), slot=0, model=0), {"bodies": bytes(0xB0)})
        light = Node(make_record(17, 0), {"lights": struct.pack("<10I24x", *([0] * 10))})
        door = Node(
            make_record(1, 32, uid=uid(3), slot=1, model=1, hinge_axis_bits=upvh.HINGE_AXIS_BITS["-Y"]),
            {"hinges": struct.pack("<12f", 0, 0, 0, 1, 0, -1, 0, 0, 0, 0, 0, 0)},
            collision=_model(1),
        )
        mirror = Node(
            make_record(1, 41, uid=uid(4), slot=2, model=2, can_detach=True),
            {"mirrors": bytes(0x10)},
        )
        mirror.children.append(Node(make_record(3, 73), {"markers": bytes(0x20)}))
        door.children.append(mirror)
        cluster = Node(make_record(1, 185, uid=uid(5), slot=3, model=3))
        cluster.children.append(Node(make_record(18, 0), {"seats": bytes(0x30)}))
        wheel = Node(
            make_record(2, 27, uid=uid(6), model=0, hinge_axis_bits=upvh.HINGE_AXIS_BITS["-X"]),
            {"wheels": bytes(0x20), "hinges": bytes(0x30)},
        )
        body.children = [light, door, cluster, wheel]
        root.children = [chassis, body]

        header = make_header(uid(1), hierarchy_id=266)
        tree = Tree(header, root)
        data = tree.encode(derive_flags=True)
        self.assertEqual(Tree.decode(data).encode(derive_flags=True), data)

        h = upvh.parse(data)
        self.assertEqual(h.hierarchy_id, 266)
        self.assertEqual(h.model_uid, uid(1))
        self.assertEqual(data[0x38:0x50], b"\xff" * 0x18)
        # Verify exact 32-bit +0x0C descendant masks for every node:
        # 0: root -> chassis(5), body(1), light(17), door(1,hinged), mirror(1), marker(3), cluster(1), seat(18), wheel(2,hinged)
        # 1: chassis -> leaf (0)
        # 2: body -> light(17), door(1,hinged), mirror(1), marker(3), cluster(1), seat(18), wheel(2,hinged)
        # 3: light -> leaf (0)
        # 4: door -> mirror(1), marker(3) (neither hinged)
        # 5: mirror -> marker(3)
        # 6: marker -> leaf (0)
        # 7: cluster -> seat(18)
        # 8: seat -> leaf (0)
        # 9: wheel -> leaf (0)
        want_masks = [
            (1 << 0) | (1 << 1) | (1 << 2) | (1 << 4) | (1 << 16) | (1 << 17) | upvh.SUBTREE_HINGED_BIT,
            0,
            (1 << 0) | (1 << 1) | (1 << 2) | (1 << 16) | (1 << 17) | upvh.SUBTREE_HINGED_BIT,
            0,
            (1 << 0) | (1 << 2),
            1 << 2,
            0,
            1 << 17,
            0,
            0,
        ]
        self.assertEqual([upvh.read_subtree_mask(r.raw) for r in h.records], want_masks)
        # Mirror record had has_mirror=False at make_record time, synced True by derive_flags=True.
        self.assertEqual(upvh.read_record_flags(h.records[5].raw), 0x00000007)
        # Removing mirror entry clears FLAG_HAS_MIRROR; dirty load-time zone bits 22..23 are cleared.
        t2 = Tree.decode(data)
        m_node = t2.root.children[1].children[1].children[0]
        del m_node.entries["mirrors"]
        dirty = bytearray(m_node.record.raw)
        struct.pack_into("<I", dirty, 0x10, upvh.read_record_flags(dirty) | upvh.FLAG_FRONT_ZONE | upvh.FLAG_REAR_ZONE)
        m_node.record = upvh.Record(*(getattr(m_node.record, f) for f in upvh.Record.__slots__[:-1]), bytes(dirty))
        h2 = upvh.parse(t2.encode(derive_flags=True))
        self.assertEqual(upvh.read_record_flags(h2.records[5].raw), 0x00000003)

    def test_make_header_and_record_validation(self):
        with self.assertRaisesRegex(ValueError, "8 bytes"):
            make_header(b"short")
        with self.assertRaisesRegex(ValueError, "part UID"):
            make_record(1, 38)
        with self.assertRaisesRegex(ValueError, "part UID"):
            make_record(3, 77, uid=b"12345678")
        with self.assertRaisesRegex(ValueError, "invalid MODL"):
            make_record(1, 38, uid=upvh.NONE_UID)
        # Header +0x28 marker count is u8 (00890326); >255 must raise ValueError.
        tree = _tree()
        body = tree.root.children[0]
        body.children.extend(_node(3, 92, markers=bytes(32)) for _ in range(256))
        with self.assertRaisesRegex(ValueError, "too many markers"):
            tree.encode()

    def test_header_marker_count_is_u8_ignoring_byte_29(self):
        # Driver.exe 00890326 reads +0x28 as u8 markers and +0x29 as a separate u8 count.
        data = bytearray(_tree().encode(derive_flags=True))
        self.assertEqual(upvh.parse(bytes(data)).counts["markers"], 2)
        data[0x29] = 1
        h = upvh.parse(bytes(data))
        self.assertEqual(h.counts["markers"], 2)

    def test_derive_flags_roundtrip_on_body_marker_part_chain(self):
        # Synthetic body -> marker -> part tree: +0x0C bit 0 must agree between
        # upvh.subtree_masks and upvh.tree_fields so Tree.decode round-trips cleanly.
        def uid(n):
            return struct.pack("<Q", 0x2000 + n)

        root = Node(make_record(4, 0), collision=_model(1))
        body = Node(make_record(1, 38, uid=uid(1), slot=0, model=0), {"bodies": bytes(0xB0)})
        marker = Node(make_record(3, 0), {"markers": bytes(0x20)})
        part = Node(make_record(1, 31, uid=uid(2), slot=1, model=1))
        marker.children.append(part)
        body.children.append(marker)
        root.children.append(body)

        data = Tree(make_header(uid(1), hierarchy_id=266), root).encode(derive_flags=True)
        h = upvh.parse(data)
        self.assertEqual(upvh.read_subtree_mask(h.records[1].raw) & 1, 1)
        self.assertEqual(upvh.tree_fields([r.raw for r in h.records])[1][0], 1)
        self.assertEqual(Tree.decode(data).encode(derive_flags=True), data)

    def test_all_150_vanilla_subtree_masks_and_host_free_reconstruction(self):
        vanilla = REPO / "out" / "vanilla" / "Install" / "dngvehicles.sp"
        if not vanilla.exists():
            self.skipTest("vanilla dngvehicles.sp not present")
        from dsfforza.formats.chnk import read_chunk
        from dsfforza.formats.vehicle_mesh import child, payload
        from dsfforza.formats.vehicles import find, parse_sslp

        checked_cars = 0
        checked_records = 0
        with vanilla.open("rb") as stream:
            root = read_chunk(stream, 0)
            ssic = find(root.entries, "SSIC")
            sslp = parse_sslp(payload(stream, find(find(ssic.children, "NONR").children, "SSLP")))
            for sid, idx, kind in sorted(sslp):
                if kind != 0:
                    continue
                data = payload(stream, child(child(root.entries[idx], "NONR"), "UPVH"))
                h = upvh.parse(data)
                checked_cars += 1
                raws = [r.raw for r in h.records]
                # 1. Exact 32-bit +0x0C mask matches 100% of records.
                self.assertEqual([upvh.read_subtree_mask(r) for r in raws], upvh.subtree_masks(raws))
                # 2. derive_flags=True roundtrips 100% byte-for-byte on every vanilla vehicle.
                decoded = Tree.decode(data)
                self.assertEqual(decoded.encode(preserve_indices=True, derive_flags=True), data)
                # 3. Reconstruct from scratch with ZERO host template bytes and compare every
                #    confirmed-static runtime-read header and record field.
                for node in decoded.root.walk():
                    r = node.record
                    checked_records += 1
                    fl = upvh.read_record_flags(r.raw)
                    hp_off, hp_cnt = upvh.read_hull_primitives(r.raw)
                    built = make_record(
                        r.type,
                        r.role,
                        uid=r.uid,
                        slot=r.slot,
                        model=r.model,
                        can_detach=bool(fl & upvh.FLAG_CAN_DETACH),
                        has_mirror=r.mirror >= 0,
                        hinge_axis_bits=(fl >> 16) & 0x3F,
                        vmask=upvh.read_variant_mask(r.raw),
                        tracks=struct.unpack_from("<bB", r.raw, 0x28),
                        hull_prim_offset=hp_off,
                        hull_prim_count=hp_cnt,
                        alt_collision=upvh.read_alt_collision(r.raw),
                    )
                    # Carry table indices only so preserve_indices=True keeps vanilla table order.
                    node.record = upvh.Record(
                        r.index,
                        built.uid,
                        built.type,
                        built.role,
                        built.subtree,
                        r.marker,
                        r.hinge,
                        r.body,
                        r.collision,
                        r.seat,
                        r.mirror,
                        built.model,
                        r.light,
                        built.slot,
                        r.lod_link,
                        r.attachment,
                        r.wheel,
                        built.raw,
                    )
                rebuilt = Tree(
                    make_header(h.model_uid, hierarchy_id=h.hierarchy_id, header_type=h.type),
                    decoded.root,
                    decoded.anim_descriptors,
                    decoded.anim_keys,
                    decoded.trailing_models,
                ).encode(preserve_indices=True, derive_flags=True)
                rh = upvh.parse(rebuilt)
                # Header runtime-read slices: 0x00..0x33, 0x36..0x37, 0x50..0x53.
                self.assertEqual(rebuilt[:0x34], data[:0x34], f"sid {sid} header[:0x34]")
                self.assertEqual(rebuilt[0x36:0x38], data[0x36:0x38], f"sid {sid} header[0x36:0x38]")
                self.assertEqual(rebuilt[0x50:0x54], data[0x50:0x54], f"sid {sid} header[0x50:0x54]")
                # Tables + PDL byte-for-byte identical.
                tables_start = upvh.HEADER_SIZE + len(h.records) * upvh.RECORD_SIZE
                self.assertEqual(rebuilt[tables_start:], data[tables_start:], f"sid {sid} tables+pdl")
                # Every runtime-read record field identical (modulo 14 wheel bit-0 quirks ignored by 00880460
                # and 3 nested-headlight pop quirks on 210/217).
                for orig, new in zip(h.records, rh.records, strict=True):
                    self.assertEqual(new.raw[:0x10], orig.raw[:0x10], f"sid {sid} rec {orig.index} [:0x10]")
                    of = upvh.read_record_flags(orig.raw) & upvh.FLAG_RUNTIME_MASK
                    nf = upvh.read_record_flags(new.raw) & upvh.FLAG_RUNTIME_MASK
                    if orig.type == 2:
                        of &= ~upvh.FLAG_CAN_OPEN
                    self.assertEqual(nf, of, f"sid {sid} rec {orig.index} +0x10 runtime flags")
                    if not (sid in (210, 217) and orig.role in (50, 51)):
                        self.assertEqual(new.raw[0x14:0x2C], orig.raw[0x14:0x2C], f"sid {sid} rec {orig.index} [14:2C]")
                    self.assertEqual(new.raw[0x2E:0x44], orig.raw[0x2E:0x44], f"sid {sid} rec {orig.index} [2E:44]")
        self.assertEqual(checked_cars, 150)
        self.assertEqual(checked_records, 10959)
