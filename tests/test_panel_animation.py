"""Standalone AWHF fixtures, with no game data."""

import struct
import unittest
from dataclasses import replace

from dsfforza.formats import panel_animation as pa
from dsfforza.formats import upvh

# Three records, one entry of every table except animation, distinctive PDL.
START = 0x60 + 3 * 0x50 + 0x30 + 0xB0 + 0x20 + 0x30 + 0x10
SUFFIX = bytes(range(0x40 + 0x10 + 0x20 + 0x20)) + b"pdl!"
ZERO = pa.Key(0, 0, 0, 0)
TRACK = pa.Track(1, (ZERO, pa.Key(0, 1, -1, 1)), (ZERO, pa.Key(1, 0, 0, 1)), b"opaque")


def fixture() -> bytes:
    data = bytearray(START)
    struct.pack_into("<4s8x4I", data, 0, b"AWHF", 26, 3, 999, 4)
    struct.pack_into("<H4B", data, 0x28, 1, 1, 1, 1, 1)
    struct.pack_into("<3H", data, 0x32, 1, 0xCE8, 1)
    struct.pack_into("<HH", data, 0x50, 1, 1)
    for i in range(3):
        struct.pack_into("<bBh", data, 0x60 + i * 0x50 + 0x28, -1, 0, i)
    return bytes(data) + SUFFIX


class PanelAnimationTest(unittest.TestCase):
    def test_pose_uses_independent_intervals_and_holds_endpoints(self):
        track = replace(
            TRACK,
            translation=(ZERO, pa.Key(1, -2, 0, 0.25), pa.Key(3, 0, -1, 0.75)),
            rotation=(pa.Key(0.25, 0, 0, 0), pa.Key(0, 0.5, 0, 1)),
        )
        self.assertEqual(track.pose(0.25), ((1, -2, 0), (0.1875, 0.125, 0)))
        self.assertEqual(track.pose(0.5), ((2, -1, -0.5), (0.125, 0.25, 0)))
        self.assertEqual(track.pose(0.875), ((3, 0, -1), (0.03125, 0.4375, 0)))
        self.assertEqual(track.pose(2), ((3, 0, -1), (0, 0.5, 0)))
        self.assertEqual(TRACK.pose(0.001)[1], (0, 0, 0))
        self.assertEqual(TRACK.pose(0.002)[1], (0.002, 0, 0))
        tiny = replace(TRACK, rotation=(ZERO, pa.Key(0.001, 0, 0, 1)))
        data = pa.write(fixture(), pa.Animation((tiny,), {}))
        self.assertEqual(pa.read(data).tracks[0].pose(1)[1], (0, 0, 0))
        with self.assertRaises(ValueError):
            replace(TRACK, kind=4).pose(1)
        with self.assertRaises(ValueError):
            track.pose(-1)

    def test_stock_and_disabled_range(self):
        data = bytearray(fixture())
        struct.pack_into("<H", data, 0x26, 4)
        struct.pack_into("<H", data, 0x2E, 1)
        data[START:START] = struct.pack(
            "<5H6s16f", 1, 0, 2, 2, 2, b"opaque", 0, 0, 0, 0, 0, 1, -1, 1, 0, 0, 0, 0, 1, 0, 0, 1
        )
        # Like a fixed wing cleared by #825. The descriptor is still present.
        self.assertEqual(pa.read(data), pa.Animation((TRACK,), {}))
        self.assertEqual(pa.write(data, pa.read(data)), data)
        data[0xD8:0xDA] = b"\0\1"
        self.assertEqual(pa.read(data), pa.Animation((TRACK,), {1: range(1)}))
        self.assertEqual(pa.write(data, pa.Animation((), {})), fixture())

    def test_ranges_and_offsets(self):
        pair = (replace(TRACK, kind=0), TRACK)
        table = pa.Animation(pair + pair, {0: range(2), 2: range(2, 4)})
        data = pa.write(fixture(), table)
        self.assertEqual(pa.read(data), table)
        self.assertEqual(data[0x128:0x12A], b"\2\2")
        self.assertEqual(struct.unpack_from("<5H", data, START + 48), (1, 12, 2, 14, 2))
        self.assertEqual(upvh.parse(data).offsets["lights"], START + 4 * 80)
        self.assertEqual(pa.write(data, pa.Animation((), {})), fixture())

    def test_independent_counts(self):
        extra = replace(TRACK, translation=(ZERO, pa.Key(0, 1, 0, 0.25), replace(ZERO, time=1)))
        table = pa.Animation((extra, TRACK), {1: range(2)})
        data = pa.write(fixture(), table)
        self.assertEqual(struct.unpack_from("<H", data, 0x26), (9,))
        self.assertEqual(struct.unpack_from("<H", data, 0x2E), (2,))
        self.assertEqual(struct.unpack_from("<5H", data, START + 16), (1, 5, 2, 7, 2))
        self.assertEqual(data[START + 11 * 16 :], SUFFIX)
        self.assertEqual(pa.read(data), table)
        self.assertEqual(pa.write(data, pa.Animation((), {})), fixture())

    def test_reject_bad_ranges_and_lengths(self):
        data = pa.write(fixture(), pa.Animation((TRACK,), {1: range(1)}))
        for offset, value in (
            (0xD8, 1),
            (0xD9, 2),
            (0xD8, 255),
            (START, 5),
            (START + 2, 1),
            (START + 8, 3),
            (0x26, 5),
            (0x2E, 2),
        ):
            with self.subTest(offset=offset, value=value), self.assertRaises(ValueError):
                pa.read(data[:offset] + bytes([value]) + data[offset + 1 :])
        for bad in (b"", data[:0x60], data[:-1], data + b"X"):
            with self.assertRaises(ValueError):
                pa.read(bad)

    def test_reject_invalid_output(self):
        for bad in (
            {3: range(1)},
            {-1: range(1)},
            {0: range(2)},
            {0: range(0)},
            {0: range(128, 129)},
            {0: range(0, 1, 2)},
        ):
            with self.subTest(bindings=bad), self.assertRaises(ValueError):
                pa.write(fixture(), pa.Animation((TRACK,), bad))
        for bad in (
            replace(TRACK, tail=b""),
            replace(TRACK, kind=5),
            replace(TRACK, translation=()),
            replace(TRACK, rotation=()),
            replace(TRACK, translation=(ZERO,)),
            replace(TRACK, rotation=(ZERO,)),
            replace(TRACK, kind=4, rotation=(ZERO,)),
            replace(TRACK, translation=(ZERO, replace(ZERO, time=1e100))),
            replace(TRACK, translation=(ZERO, ZERO)),
            replace(TRACK, rotation=(ZERO, replace(ZERO, x=float("nan"), time=1))),
            replace(TRACK, rotation=(ZERO, replace(ZERO, time=1), replace(ZERO, time=1 + 1e-9))),
        ):
            with self.subTest(track=bad), self.assertRaises(ValueError):
                pa.write(fixture(), pa.Animation((bad,), {}))


if __name__ == "__main__":
    unittest.main()
