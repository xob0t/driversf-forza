"""DSF PC panel tracks in an AWHF payload. See research/panel-playback.md.

The engine stores the descriptor and key counts independently. Keep even
unbound tracks (a disabled donor binding can leave the whole table intact).
This codec handles the stock packing order, with at least two keys per run.
"""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass

from dsfforza.formats import upvh

# 00890371..0089038D advances by 16 bytes per descriptor, then 16 per key.
_DESCRIPTOR = struct.Struct("<5H6s")
_KEY = struct.Struct("<4f")
_BINDING = struct.Struct("<bB")  # record +28, signed first index at 0088EF5C
# DAT_00DD6EA8, compared at 0089A1CB and 0089A66A. Round like the stored keys.
_MIN_ANGLE = struct.unpack("<f", struct.pack("<f", 0.001))[0]


@dataclass(frozen=True)
class Key:
    x: float
    y: float
    z: float
    time: float


type Vector = tuple[float, float, float]


def _sample(keys: tuple[Key, ...], time: float) -> Vector:
    """00899F92 and 0089A0D0 search translation and rotation separately."""
    if not keys:
        raise ValueError("pose sampling requires both channels")
    left = keys[0]
    for right in keys[1:]:
        if time < right.time:
            weight = (time - left.time) / (right.time - left.time)
            return (
                left.x + weight * (right.x - left.x),
                left.y + weight * (right.y - left.y),
                left.z + weight * (right.z - left.z),
            )
        left = right
    return left.x, left.y, left.z


@dataclass(frozen=True)
class Track:
    kind: int
    translation: tuple[Key, ...]  # metres
    rotation: tuple[Key, ...]  # rotation vector in radians, not Euler angles
    tail: bytes  # descriptor +0A..0F, opaque even on a newly bound panel

    def pose(self, seconds: float) -> tuple[Vector, Vector]:
        """Local displacement and rotation vector at clip time, before body overrides.

        Sample a two-channel clip in either direction. This models the curves,
        without the engine's float32 tick accumulation or transition state.
        Kind 4 has a separate light-driven yaw integrator.
        """
        if self.kind == 4:
            raise ValueError("rotating lights use the light controller")
        if not math.isfinite(seconds) or seconds < 0:
            raise ValueError("expected nonnegative finite clip time")
        displacement = _sample(self.translation, seconds)
        vector = _sample(self.rotation, seconds)
        return displacement, vector if math.hypot(*vector) > _MIN_ANGLE else (0.0, 0.0, 0.0)


@dataclass(frozen=True)
class Animation:
    tracks: tuple[Track, ...]
    bindings: dict[int, range]  # UPVH record index -> descriptor range


def _layout(data: bytes) -> tuple[int, int, int, int]:
    """Locate animation without upvh.parse's stock four-keys-per-descriptor assumption."""
    if len(data) < upvh.HEADER_SIZE or data[:4] != b"AWHF":
        raise ValueError("expected a complete AWHF header")
    type_, records, _, pdl = struct.unpack_from("<4I", data, 0x0C)
    if type_ != 26 or any(data[0x1C:0x26]) or data[0x30:0x32] != b"\0\0":
        raise ValueError("unsupported UPVH layout")
    keys, markers, extra, hinges, bodies, seats, mirrors, tracks = struct.unpack_from("<H6BH", data, 0x26)
    lights, _, links = struct.unpack_from("<3H", data, 0x32)
    attachments, wheels = struct.unpack_from("<HH", data, 0x50)
    sizes = dict(upvh.TABLES)
    start = upvh.HEADER_SIZE + records * upvh.RECORD_SIZE
    start += hinges * sizes["hinges"] + bodies * sizes["bodies"] + markers * sizes["markers"]
    start += seats * sizes["seats"] + mirrors * sizes["mirrors"]
    end = start + tracks * _DESCRIPTOR.size + keys * _KEY.size
    suffix = lights * sizes["lights"] + links * sizes["lod_links"]
    suffix += attachments * sizes["attachments"] + wheels * sizes["wheels"] + pdl
    if extra or end + suffix != len(data):
        raise ValueError("UPVH table counts do not match payload")
    return records, start, tracks, end


def _binding_offset(record: int) -> int:
    return upvh.HEADER_SIZE + record * upvh.RECORD_SIZE + 0x28


def _validate_channels(kind: int, nt: int, nr: int) -> None:
    # Supported subset from panel-playback.md. Stock uses two keys per run.
    # Kind 4 divides by the final rotation time at 008E7F10.
    if not 0 <= kind <= 4 or nt < 2 or nr < 2:
        raise ValueError("unsupported animation kind or channel length")


def _validate_keys(run: tuple[Key, ...]) -> None:
    # A zero first time and strict order make the forward and reverse searches
    # at 00899F92 and 0089A460 well-defined, including after float32 rounding.
    last = None
    for key in run:
        if not all(map(math.isfinite, (key.x, key.y, key.z, key.time))):
            raise ValueError("non-finite animation key")
        if (last is None and key.time != 0) or (last is not None and key.time <= last):
            raise ValueError("animation key times must increase from zero")
        last = key.time


def read(data: bytes) -> Animation:
    records, start, count, end = _layout(data)
    key_start = start + count * _DESCRIPTOR.size
    keys = tuple(Key(*values) for values in _KEY.iter_unpack(data[key_start:end]))
    tracks = []
    cursor = 0
    for kind, t, nt, r, nr, tail in _DESCRIPTOR.iter_unpack(data[start:key_start]):
        _validate_channels(kind, nt, nr)
        if t != cursor or r != t + nt or r + nr > len(keys):
            raise ValueError("invalid or non-canonical animation key ranges")
        cursor = r + nr
        track = Track(kind, keys[t:r], keys[r:cursor], tail)
        _validate_keys(track.translation)
        _validate_keys(track.rotation)
        tracks.append(track)
    if cursor != len(keys):
        raise ValueError("unreferenced animation keys")
    bindings = {}
    for i in range(records):
        first, n = _BINDING.unpack_from(data, _binding_offset(i))
        if (first, n) == (-1, 0):
            continue
        if first < 0 or not n or first + n > count or first + n > 0xFF:
            raise ValueError(f"invalid animation binding at record {i}")
        bindings[i] = range(first, first + n)
    return Animation(tuple(tracks), bindings)


def write(data: bytes, animation: Animation) -> bytes:
    """Replace all bindings and tracks, preserving the other tables and record fields."""
    records, start, _, end = _layout(data)
    if any(i < 0 or i >= records for i in animation.bindings):
        raise ValueError("animation binding outside record table")
    out = bytearray(data[:start])
    for i in range(records):
        span = animation.bindings.get(i)
        if span is None:
            _BINDING.pack_into(out, _binding_offset(i), -1, 0)
            continue
        if span.step != 1 or not span or not 0 <= span.start <= 127 or span.stop > 0xFF:
            raise ValueError(f"unrepresentable animation binding at record {i}")
        _BINDING.pack_into(out, _binding_offset(i), span.start, len(span))
    keys = bytearray()
    total = 0
    for track in animation.tracks:
        nt, nr = len(track.translation), len(track.rotation)
        _validate_channels(track.kind, nt, nr)
        if len(track.tail) != 6 or total + nt + nr > 0xFFFF:
            raise ValueError("invalid animation descriptor or key count")
        out.extend(_DESCRIPTOR.pack(track.kind, total, nt, total + nt, nr, track.tail))
        total += nt + nr
        for key in (*track.translation, *track.rotation):
            try:
                keys.extend(_KEY.pack(key.x, key.y, key.z, key.time))
            except OverflowError as exc:
                raise ValueError("animation key exceeds float32 range") from exc
    struct.pack_into("<H", out, 0x26, total)
    struct.pack_into("<H", out, 0x2E, len(animation.tracks))
    out.extend(keys)
    out.extend(data[end:])
    result = bytes(out)
    read(result)  # check the actual float32 times and the new binding bounds
    return result
