"""Wheel transforms, tyre UVs and per-axle sizing."""

from __future__ import annotations

import math
from bisect import bisect_right
from dataclasses import dataclass
from pathlib import Path


def wheel_point(p, fit=(1.0, 1.0)) -> tuple[float, float, float]:
    """Forza wheel frame -> DSF wheel frame: from the tyre's centre (fit[2:5], CarDims.
    tyre_centre; the origin when not given), 180 degrees about y, then the axle's size
    (fit[:2] = (axial scale, radial scale), 1 for the model's own size)."""
    cx, cy, cz = fit[2:5] if len(fit) >= 5 else (0.0, 0.0, 0.0)
    return (-(p[0] - cx) * fit[0], (p[1] - cy) * fit[1], -(p[2] - cz) * fit[1])


def wheel_normal(n, fit=(1.0, 1.0)) -> tuple[float, float, float]:
    return (-n[0] / fit[0], n[1] / fit[1], -n[2] / fit[1])  # inverse transpose; encoding normalises


def wheel_lod(sections, lod: int) -> int:
    """The Forza wheel LOD to use for body LOD `lod`: `lod` itself if it has a tyre
    subsection, else the nearest LOD that has one (the finer on a tie). Some Forza wheels
    have a LOD made of other materials: RX-7 '97 and Civic Type R '04 LOD 1 and M3 E30 LOD 2
    are the whole wheel on 'body' plus an 'interior' lip ring, which came out as one
    rim-grey blob; the Golf R and DMC-12 have a wheel at LOD 1 only (no wheels in the full
    entry), the Durango and Express LOD 5 is one 'wheel_LOD5' mesh."""
    have = {sub.lod for s in sections for sub in s.subsections if sub.material.lower().startswith(("tire", "tyre"))}
    if not have or lod in have:
        return lod
    return min(have, key=lambda l: (abs(l - lod), l))


# Vanilla tyres (research/wheels.md, 30 hosts surveyed): GLOBAL_Tyre has no normal map, the
# tread and sidewall detail is all in the diffuse atlas. Tread: the fine tread strip, u
# across the tyre (0.505..0.75 with the shoulders), v one tile along the circumference
# (0.897..0.989), repeated round the tyre. Sidewalls (both): the lower half-ring centred on
# (0.5, 1.0), each 180 degrees of the tyre on the whole half-ring, the rim edge at ring
# radius ~0.33 (lettering band 0.33..0.39) and the tread edge at ~0.49.
TYRE_TREAD_UV = (0.507, 0.749, 0.897, 0.989)
TYRE_RING_UV = (0.5, 1.0, 0.33, 0.492)  # centre u, v; ring radius at the rim edge, at the tread edge


@dataclass
class TyreMap:
    """UVs for the tyre triangles of one wheel model (DSF wheel frame, after wheel_point):
    tread triangles onto the tread strip, tiled round the circumference, sidewall
    triangles (face normal within ~55 degrees of the axle) onto the sidewall ring, 180
    degrees of tyre per ring. Tile edges are snapped to the model's own vertex angles, so a
    triangle never spans two tiles (a seam inside it would smear the whole strip)."""

    r_in: float
    r_out: float
    x_min: float
    x_max: float
    tread_edges: list  # degrees, ascending, last = first + 360
    side_edges: list

    @staticmethod
    def build(tris: list) -> TyreMap | None:
        pts = [p for t in tris for p in t]
        if len(tris) < 8:
            return None
        rs = [math.hypot(p[1], p[2]) for p in pts]
        xs = [p[0] for p in pts]
        r_in, r_out = min(rs), max(rs)
        if r_out - r_in < 1e-3 or max(xs) - min(xs) < 1e-3:
            return None
        angles = sorted(
            {
                round(math.degrees(math.atan2(p[1], p[2])) % 360.0, 2)
                for p, r in zip(pts, rs)
                if r > r_out - 0.25 * (r_out - r_in)
            }
        )
        if len(angles) < 3:
            return None
        u0, u1, v0, v1 = TYRE_TREAD_UV
        target = math.degrees((v1 - v0) * (max(xs) - min(xs)) / (u1 - u0) / r_out)  # tile at texture scale

        def edges(count: int) -> list:
            ring = angles + [a + 360.0 for a in angles]
            out = [angles[0]]
            for k in range(1, max(1, count)):
                want = angles[0] + k * 360.0 / count
                snap = min(ring, key=lambda a: abs(a - want))
                if snap > out[-1] + 1e-6 and snap < angles[0] + 360.0 - 1e-6:
                    out.append(snap)
            return out + [angles[0] + 360.0]

        return TyreMap(r_in, r_out, min(xs), max(xs), edges(round(360.0 / target)), edges(2))

    def uvs(self, tri) -> list[tuple[float, float]]:
        (ax, ay, az), (bx, by, bz), (cx, cy, cz) = tri
        e1x, e1y, e1z = bx - ax, by - ay, bz - az
        e2x, e2y, e2z = cx - ax, cy - ay, cz - az
        nx = e1y * e2z - e1z * e2y
        ny = e1z * e2x - e1x * e2z
        nz = e1x * e2y - e1y * e2x
        length = math.sqrt(nx * nx + ny * ny + nz * nz) or 1.0
        side = abs(nx) / length > 0.55
        edges = self.side_edges if side else self.tread_edges
        sum_y = ay + by + cy
        sum_z = az + bz + cz
        centre = math.degrees(math.atan2(sum_y, sum_z)) if abs(sum_y) + abs(sum_z) > 1e-9 else 0.0
        e0 = edges[0]
        centre = e0 + (centre - e0) % 360.0
        j = bisect_right(edges, centre + 1e-6, 0, len(edges) - 1) - 1
        lo, hi = edges[j], edges[j + 1]
        span = hi - lo
        atan2 = math.atan2
        degrees = math.degrees
        a0 = degrees(atan2(ay, az))
        a0 += 360.0 * round((centre - a0) / 360.0)
        t0 = min(1.0, max(0.0, (a0 - lo) / span))
        a1 = degrees(atan2(by, bz))
        a1 += 360.0 * round((centre - a1) / 360.0)
        t1 = min(1.0, max(0.0, (a1 - lo) / span))
        a2 = degrees(atan2(cy, cz))
        a2 += 360.0 * round((centre - a2) / 360.0)
        t2 = min(1.0, max(0.0, (a2 - lo) / span))
        if side:
            cu, cv, ring_in, ring_out = TYRE_RING_UV
            r_in = self.r_in
            r_span = self.r_out - r_in
            ring_span = ring_out - ring_in
            hypot = math.hypot
            cos = math.cos
            sin = math.sin
            pi = math.pi
            f0 = min(1.0, max(0.0, (hypot(ay, az) - r_in) / r_span))
            rad0 = ring_in + f0 * ring_span
            phi0 = pi * (1.0 - t0)
            f1 = min(1.0, max(0.0, (hypot(by, bz) - r_in) / r_span))
            rad1 = ring_in + f1 * ring_span
            phi1 = pi * (1.0 - t1)
            f2 = min(1.0, max(0.0, (hypot(cy, cz) - r_in) / r_span))
            rad2 = ring_in + f2 * ring_span
            phi2 = pi * (1.0 - t2)
            return [
                (cu + rad0 * cos(phi0), cv - rad0 * sin(phi0)),
                (cu + rad1 * cos(phi1), cv - rad1 * sin(phi1)),
                (cu + rad2 * cos(phi2), cv - rad2 * sin(phi2)),
            ]
        u0, u1, v0, v1 = TYRE_TREAD_UV
        du = u1 - u0
        dv = v1 - v0
        x_min = self.x_min
        x_span = self.x_max - x_min
        return [
            (u0 + ((ax - x_min) / x_span) * du, v0 + t0 * dv),
            (u0 + ((bx - x_min) / x_span) * du, v0 + t1 * dv),
            (u0 + ((cx - x_min) / x_span) * du, v0 + t2 * dv),
        ]


def axle_tyres(name: str, gamedbs) -> dict | None:
    """{"front"|"rear": (diameter m, width m)} from gamedb.slt Data_Car tyre sizes."""
    import sqlite3

    for db in gamedbs or []:
        if not db or not Path(db).exists():
            continue
        con = sqlite3.connect(f"file:{Path(db).as_posix()}?mode=ro", uri=True)
        try:
            row = con.execute(
                "SELECT FrontTireWidthMM, FrontTireAspect, FrontWheelDiameterIN, RearTireWidthMM, "
                "RearTireAspect, RearWheelDiameterIN FROM Data_Car WHERE lower(MediaName) = lower(?)",
                (name,),
            ).fetchone()
        except sqlite3.Error:
            row = None
        finally:
            con.close()
        if row and all(row):
            fw, fa, fd, rw, ra, rd = row
            return {
                "front": ((fd * 25.4 + 2 * fw * fa / 100) / 1000, fw / 1000),
                "rear": ((rd * 25.4 + 2 * rw * ra / 100) / 1000, rw / 1000),
            }
    return None


def axle_fits(radius: float, width: float, tyres: dict | None) -> dict[str, tuple[float, float]]:
    """{"front"|"rear": (axial scale, radial scale)} that bring the wheel model (radius,
    width) to each axle's Data_Car tyre (axle_tyres), as Forza draws it (research/wheels.md,
    "How a port's wheels are placed"); (1, 1) without tyre sizes. Not clamped: Forza draws
    the model at the tyre's size whatever the ratio. The clamp this had (0.6..1.6 across,
    0.77..1.3 radially) had no source and bound only the rear width of AST_007_AMRLola_09,
    AST_6_AMRLola_11 and AUD_2_R15TDI_09 (1.65; research/wheels.md, "Fitted-rule audit")."""
    fits = {"front": (1.0, 1.0), "rear": (1.0, 1.0)}
    for axle in ("front", "rear") if tyres else ():
        diameter, tyre_width = tyres[axle]
        fits[axle] = (tyre_width / width, diameter / 2 / radius)
    return fits
