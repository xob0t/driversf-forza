"""Static suspension compression and wheel offsets."""

from __future__ import annotations

from dsfforza.formats.vo3d import VO3D

# --- static wheel offset and arch geometry (research/wheels.md) ----------------------

# FUN_0088D750: sag = -p140 * p0 / (wheels * 25) / p1, p140 = -17 on every vanilla car.
SAG_PER_KG = 17.0 / (4 * 25)
DEAD_ZONE_RAMP = 0.1  # m: FUN_008BA900 ramps the force from 0 at p4 to full at p4 + 0.1


def _param(params: dict[int, float], pid: int) -> float:
    """A VO3D parameter, or the engine's default when the VO3D leaves it out."""
    return params[pid] if pid in params else VO3D(0, {}).get(pid)


def spring_force(c: float, k: float, travel: float, dead: float, progression: float) -> float:
    """FUN_008BA900's spring force for compression c (per unit of p1 x axle scale = k)."""
    if c > travel:
        eff = (c - travel) * 5.0 + travel
    elif c <= dead:
        eff = 0.0
    elif c < dead + DEAD_ZONE_RAMP:
        eff = (c - dead) / DEAD_ZONE_RAMP * (DEAD_ZONE_RAMP + dead)
    else:
        eff = c
    return k * (1 + min(max(c / travel, 0.0), 1.0) * progression) * eff


def rest_compression(load: float, k: float, travel: float, dead: float, progression: float) -> float:
    lo, hi = 0.0, 5.0
    for _ in range(60):
        mid = (lo + hi) / 2
        if spring_force(mid, k, travel, dead, progression) < load:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def rest_offsets(params: dict[int, float], front_z: float, rear_z: float) -> dict[str, float]:
    """How far above its hub-table position the engine draws each axle's wheels at rest (m)."""

    def p(pid):
        return _param(params, pid)

    mass, k, travel, dead = p(0), p(1), p(3), p(4)
    sag = max(dead, SAG_PER_KG * mass / k)
    share_front = min(max((p(32) - rear_z) / (front_z - rear_z), 0.05), 0.95) if front_z != rear_z else 0.5
    out = {}
    for axle, share, scale in (("front", share_front, 1.0), ("rear", 1 - share_front, p(505))):
        load = SAG_PER_KG * mass * 2 * share
        c = rest_compression(load, k * scale, travel, dead, p(507))
        up = c * (1 - k / p(469)) - sag - p(25)
        out[axle] = min(max(up, p(292)), p(188))
    return out
