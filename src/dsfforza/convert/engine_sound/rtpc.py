"""Wwise RTPC curve evaluation, coordinate warping, and volume/fade tables."""

from __future__ import annotations

import itertools
import math

import numpy as np

from dsfforza.formats import wwise_bank as wb

from .constants import PITCH_LIMIT, RPM, RPM_JITTER, RPM_NOISE


def warp(points: list[tuple[float, float]], x: float) -> float:
    """Piecewise-linear coordinate map, clamped at both ends. For bank curves use curve_at."""
    if x <= points[0][0]:
        return points[0][1]
    for (x0, y0), (x1, y1) in itertools.pairwise(points):
        if x <= x1:
            return y0 if x1 == x0 else y0 + (y1 - y0) * (x - x0) / (x1 - x0)
    return points[-1][1]


def warp_many(points: list[tuple[float, float]], xs: np.ndarray) -> np.ndarray:
    """[warp(points, x) for x in xs] as a float array: clamped below points[0][0]
    and above points[-1][0], taking the first bracketing segment with warp's float
    operations."""
    out = np.empty(len(xs), dtype=np.float64)
    below = xs <= points[0][0]
    out[below] = points[0][1]
    left = ~below
    for (x0, y0), (x1, y1) in itertools.pairwise(points):
        at = left & (xs <= x1)
        out[at] = y0 if x1 == x0 else y0 + (y1 - y0) * (xs[at] - x0) / (x1 - x0)
        left &= ~at
    if left.any():
        out[left] = points[-1][1]
    return out


def warp_map(old: list[float], new: list[float], top: float = 12000.0) -> list[tuple[float, float]]:
    pts = [(0.0, 0.0)] + list(zip(old, new)) + [(top, max(top, new[-1] * 1.05))]
    out = []
    for p in pts:  # keep it strictly increasing
        if not out or (p[0] > out[-1][0] and p[1] > out[-1][1]):
            out.append(p)
    return out


def cents(x: float, rpm: float) -> float:
    """The pitch a loop recorded at `rpm` needs at vehicle_rpm x, in the curves' clamp."""
    return -PITCH_LIMIT if x <= 0 else max(-PITCH_LIMIT, min(PITCH_LIMIT, 1200 * math.log2(x / rpm)))


def vehicle_rpm_span(lo: float, hi: float, engine_rpm: tuple[float, float, float] | None = None) -> tuple[float, float]:
    """The vehicle_rpm range the game sends a bank whose VSVH+94/+98 are lo/hi, with p596 0
    (research/engine-sound.md, "rpm path"). FUN_00552920 sends lo + (hi - lo) * n, at least lo,
    n = (rpm - p40) / (p42 - p40). engine_rpm = (p40, p42, p364): the engine's torque reaches 0
    at p42 * (1 + p364) (FUN_008C3CF0, research/handling.md), the top of what it drives itself
    to. Without it, the top is the redline (n = 1). Both ends widened by the noise and jitter."""
    n_top = 1.0
    if engine_rpm is not None:
        p40, p42, p364 = engine_rpm
        if p42 > p40:
            n_top = max(1.0, (p42 * (1 + p364) * (1 + RPM_NOISE) - p40) / (p42 - p40))
    return lo * (1 - RPM_JITTER), (lo + (hi - lo) * n_top) * (1 + RPM_JITTER)


def support(points) -> tuple[float, float]:
    """(a, b): a crossfade curve's gain is above 0 for a < x < b (the gain holds its first and
    last values beyond the ends)."""
    live = [k for k, p in enumerate(points) if p[1] > 0]
    if not live:
        return (0.0, 0.0)
    a = points[live[0] - 1][0] if live[0] > 0 else -math.inf
    b = points[live[-1] + 1][0] if live[-1] < len(points) - 1 else math.inf
    return (a, b)


def _rpm_volume(rt):
    return rt["rtpc"] == RPM and rt["param"] == 0 and rt["scaling"] == 2


# Driver.exe 1.04 0x00c54917..492b, 0x00c674d0..75c4 and 0x00c85600.
# The three [0, 1] tables store float samples of double-argument functions.
_RTPC_INTERVALS = 333 - 1


def _rtpc_tables():
    u = np.arange(_RTPC_INTERVALS + 1) / _RTPC_INTERVALS
    # 0x00c85740 (double at 0x00ea7020), 0x00c85750 (0x00de3010), 0x00c85930.
    power = u**1.41
    recip = 1 - np.sin((1 - u) * float(np.float32(math.pi / 2)))
    return tuple(a.astype(np.float32) for a in (power, recip, u**3))


_POWER, _RECIP, _CUBIC = _rtpc_tables()


def _lookup(table, pos):
    # 0x00c856e0 truncates the index and retains the fraction on the x87
    # stack. At the upper endpoint use the last interval at fraction 1.
    i = np.minimum(pos.astype(np.intp), len(table) - 2)
    a = table[i].astype(np.float64)
    return a + (pos - i) * (table[i + 1] - a)


def _weight(kind, t):
    """Driver.exe 0x00c678b0, jump table 0x00c67b04. SSE inputs, x87 blends."""
    if kind in (3, 5):
        # InvSCurve (0x00c67a7a) and SCurve (0x00c679f3) each use two
        # half-height reciprocal sine arcs, one of them reflected.
        upper = t >= 0.5
        reflect = upper if kind == 5 else ~upper
        u = np.where(upper, t - 0.5, t) * 2
        y = _lookup(_RECIP, np.where(reflect, 1 - u, u).astype(np.float64) * _RTPC_INTERVALS)
        return (upper + np.where(reflect, 1 - y, y)) * 0.5
    # Log3/Sine/Log1 reflect Exp3/SineRecip/Exp1 in both axes.
    table = {0: _CUBIC, 1: _RECIP, 2: _POWER, 6: _POWER, 7: _RECIP, 8: _CUBIC}[kind]
    u = 1 - t if kind < 3 else t
    y = _lookup(table, u.astype(np.float64) * _RTPC_INTERVALS)
    return 1 - y if kind < 3 else y


def curve_at(points, x: float) -> float:
    return float(curve_at_many(points, np.array([x]))[0])


def curve_at_many(points, xs: np.ndarray) -> np.ndarray:
    """Evaluate bank (x, y, interp) knots before scaling. Bare pairs are linear maps."""
    if len(points[0]) == 2:
        return warp_many(points, xs)
    # 0x00c659a8..65a72: stop at the first knot >= x. Only strictly
    # interior samples use the lower knot's type, even for Constant (9).
    xs = np.asarray(xs, dtype=np.float32)
    if np.any(xs[1:] < xs[:-1]):
        grid, sample = np.unique(xs, return_inverse=True)
        return curve_at_many(points, grid)[sample]
    # The sweep grid is sorted. Slice each interval once instead of
    # scanning the whole grid for every pitch knot.
    knots, values, kinds = np.asarray(points, dtype=np.float32).T
    left = np.searchsorted(xs, knots)
    right = np.searchsorted(xs, knots, side="right")
    out = np.empty_like(xs)
    start = right[0]
    out[:start] = values[0]
    for i, kind in enumerate(kinds[:-1]):
        if right[i + 1] <= start:
            continue
        a, b = values[i : i + 2]
        at = slice(start, left[i + 1])
        start = right[i + 1]
        out[at.stop : start] = b
        if kind >= 9 or a == b:  # 9 holds, higher IDs fall through with weight 0 at 0x00c678bd.
            out[at] = a
            continue
        t = (xs[at] - knots[i]) / (knots[i + 1] - knots[i])
        if kind == 4:  # SSE subss/divss/mulss/addss at 0x00c659f2
            out[at] = a + t * (b - a)
        else:
            out[at] = float(a) + _weight(int(kind), t) * (float(b) - float(a))
    out[start:] = values[-1]
    return out.astype(np.float64)


# Scaling 2 follows interpolation (0x00c65a8c). 0x00c676e7..771e builds
# another 333 floats over the float32 endpoints of 0x00c85800.
_DB_MAX = float(np.float32(wb.DB963_MAX))
_DB_SCALE = float(np.float32(_RTPC_INTERVALS / (2 * _DB_MAX)))
_DB_TABLE = np.array([wb.db963_to_db(y) for y in np.linspace(-_DB_MAX, _DB_MAX, _RTPC_INTERVALS + 1)], dtype=np.float32)


def _volume_curve(rt, xs):
    y = curve_at_many(rt["points"], xs)
    if rt["scaling"] != 2:
        return y
    # 0x00c858d0 clamps to the actual first/last samples outside the domain.
    pos = np.where(y >= _DB_MAX, _RTPC_INTERVALS, np.maximum(y + _DB_MAX, 0) * _DB_SCALE)
    return _lookup(_DB_TABLE, pos).astype(np.float32).astype(np.float64)


# 0x00c8be79 passes scaling 1 for layer associations. 0x00c67693..76ba
# builds one float per integer 0..255 with 0x00c857b0 (zero is special).
_FADE_MAX = 255
_FADE_TABLE = np.zeros(_FADE_MAX + 1, dtype=np.float32)
_FADE_TABLE[1:] = (20 * np.log10(np.arange(1, _FADE_MAX + 1) / _FADE_MAX) + wb.DB963_MAX) * (_FADE_MAX / wb.DB963_MAX)


def _voice_db(db, fade):
    # 0x00c65a9e scales the interpolated knot value. 0x00c758f0..75994
    # applies this mute ratio to the distance from -96.3 dB after the ceiling.
    scaled = _lookup(_FADE_TABLE, fade).astype(np.float32)
    ratio = scaled * np.float32(1 / _FADE_MAX)
    capped = np.minimum(np.float32(db), 0)
    return (capped + _DB_MAX) * ratio - _DB_MAX


def _voice_gain(db, fade):
    effective = _voice_db(db, fade).astype(np.float64)
    return np.where(fade > 0, 10.0 ** (effective / 20.0), 0.0)
