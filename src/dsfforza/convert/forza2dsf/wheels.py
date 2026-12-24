"""Wheels: roles and materials, tyre maps, the speed-blur disc, brake rotors, baked wheel sky
and axle fits."""

from __future__ import annotations

import contextlib
import math
import re
import weakref
from bisect import bisect_right
from dataclasses import dataclass, field
from itertools import pairwise
from pathlib import Path

import numpy as np

from dsfforza.convert.dsf_common import (  # noqa: F401 - SPOKE_DISC_LOD1 re-exported for forza2dsf.__init__
    SPOKE_DISC,
    SPOKE_DISC_LOD1,
    TYRE,
    WHEEL_BLUR_SHARED,
)
from dsfforza.formats import carbin
from dsfforza.formats.vo3d import VO3D

# --- wheels ------------------------------------------------------------------------
#
# The Forza wheel section is one wheel in its own frame: hub at the origin, spin axis x,
# tyre centred on x = 0, and the rim face (spokes, lug nuts, centre cap, blur discs) at -x,
# which is the car's left in Forza space. DSF wheel models face +x: the UPVH wheel table gives
# the +x wheels the identity and the -x wheels a 180-degree turn about y ((0, 1, 0, 0)), so one
# model serves both sides (vanilla 227 and 266: centre cap and spoke disc at x +0.05..+0.12). The
# Forza wheel is turned 180 degrees about y like the body (Placement), which puts the face at +x
# (unturned, all four wheels would show the back of the rim outwards). Vanilla wheels use the shared tyre texture (GLOBAL_Tyre, 512x512 DXT1: red is the grey
# level, green the gloss, blue 255), never Forza's tiling tyre/rim UVs; the tyre is unwrapped onto
# the texture's tread strip and sidewall ring like vanilla tyres (TyreMap; the "tyre" swatch is only
# the fallback). Forza's rims sample the car's own wheel.xds (media/wheels/<car>, port_car.
# extract_wheel): with textures, rims go through the car's atlas on the Chassis material
# (wheel_material, dsf_materials.Texturing.plan(wheels=...)). Without the texture each rim
# material gets a uniform swatch of the tyre texture: the Desanne's rim grey, a dark inner-rim
# grey, bright chrome (research/wheels.md); every rim came out plain silver that way.
# The brake rotor (brake_rotor_section) draws on the shared tyre material (GLOBAL_Tyre,
# 00122b7bf7fa1227, stride 20). Forza's stock <car>_rotor*_LOD0.carbin meshes bind the car's own
# nodamage_LOD0.xds (FH1 0x82da3394, FM4 0x828fc82c; Xenos piecewise-linear gamma fetch sign_xyz=3,
# research/forza-lenses-re.md) and rewrite drawn subsections to the `rotor` technique in races
# (FH1 0x82da0514, FM4 0x828f9cb0; PS FH1 0xe10c8 / FM4 0x41178: diffuse PWL(tex.rgb) * PaintScale,
# Phong specular, zero cubemap reflection). Each rotor UV chart's area-weighted Forza linear
# luminance and derived specular flux are matched to the closest DXT1-RGB565-uniform 4-mip swatch
# of vanilla GLOBAL_Tyre (all 68 distinct RG pairs in ROTOR_TYRE_SWATCHES, measured directly from
# 00122b7bf7fa1227). Without nodamage_LOD0.xds (untextured builds, unmapped traffic boxes), fallback
# swatches come from Xenos-decoded shared/rotor0.xds (FH1 0x82da29d0, FM4 0x828fbe64) steel ring
# and hub centre: FH1 PaintScale 0.6 -> R 128 / G 240 and R 21 / G 0 (ROTOR_DISC / ROTOR_HUB);
# FM4 PaintScale 1.0 -> R 161 / G 38 and R 28 / G 4.
ROTOR_DISC = "dsf_rotor_disc"  # FH1 fallback disc swatch (shared/rotor0.xds steel ring, R 128, G 240)
ROTOR_HUB = "dsf_rotor_hub"  # FH1 fallback hub swatch (shared/rotor0.xds centre, R 21, G 0)
_ROTOR_DISC_FM4 = "dsf_rotor_r161_g38"  # FM4 fallback disc swatch (shared/rotor0.xds steel ring)
_ROTOR_HUB_FM4 = "dsf_rotor_r28_g4"  # FM4 fallback hub swatch (shared/rotor0.xds centre)
# All 68 distinct (R, G) DXT1-RGB565-uniform 4-mip swatches measured from vanilla GLOBAL_Tyre
# (SSIC 00122b7bf7fa1227, 512x512 DXT1, 4 mips): aligned 8x8 mip0 blocks (one mip3 texel) whose
# total min-to-max spread across all 4 mips stays within one DXT1 RGB565 quantization step
# (R <= 255/31, G <= 255/63), picking the block with smallest normalized RGB565 spread per distinct
# centre RG (texel-centre UVs): (role_name, (u, v), red_srgb, green_srgb).
ROTOR_TYRE_SWATCHES: tuple[tuple[str, tuple[float, float], int, int], ...] = (
    ("dsf_rotor_r21_g0", (0.008789, 0.696289), 21, 0),
    ("dsf_rotor_r26_g1", (0.133789, 0.993164), 26, 1),
    ("dsf_rotor_r26_g2", (0.165039, 0.446289), 26, 2),
    ("dsf_rotor_r26_g4", (0.821289, 0.415039), 26, 4),
    ("dsf_rotor_r26_g5", (0.618164, 0.196289), 26, 5),
    ("dsf_rotor_r28_g2", (0.165039, 0.415039), 28, 2),
    ("dsf_rotor_r28_g4", (0.274414, 0.258789), 28, 4),
    ("dsf_rotor_r29_g1", (0.852539, 0.852539), 29, 1),
    ("dsf_rotor_r29_g2", (0.290039, 0.227539), 29, 2),
    ("dsf_rotor_r29_g4", (0.227539, 0.305664), 29, 4),
    ("dsf_rotor_r29_g5", (0.555664, 0.180664), 29, 5),
    ("dsf_rotor_r29_g10", (0.915039, 0.602539), 29, 10),
    ("dsf_rotor_r32_g1", (0.243164, 0.758789), 32, 1),
    ("dsf_rotor_r32_g2", (0.227539, 0.774414), 32, 2),
    ("dsf_rotor_r32_g4", (0.727539, 0.258789), 32, 4),
    ("dsf_rotor_r32_g5", (0.446289, 0.180664), 32, 5),
    ("dsf_rotor_r35_g1", (0.508789, 0.133789), 35, 1),
    ("dsf_rotor_r35_g2", (0.211914, 0.805664), 35, 2),
    ("dsf_rotor_r35_g5", (0.180664, 0.946289), 35, 5),
    ("dsf_rotor_r36_g2", (0.227539, 0.727539), 36, 2),
    ("dsf_rotor_r37_g1", (0.165039, 0.290039), 37, 1),
    ("dsf_rotor_r37_g2", (0.102539, 0.477539), 37, 2),
    ("dsf_rotor_r38_g1", (0.227539, 0.258789), 38, 1),
    ("dsf_rotor_r38_g2", (0.868164, 0.477539), 38, 2),
    ("dsf_rotor_r40_g2", (0.758789, 0.196289), 40, 2),
    ("dsf_rotor_r41_g2", (0.883789, 0.383789), 41, 2),
    ("dsf_rotor_r41_g4", (0.086914, 0.946289), 41, 4),
    ("dsf_rotor_r43_g1", (0.477539, 0.899414), 43, 1),
    ("dsf_rotor_r43_g2", (0.602539, 0.118164), 43, 2),
    ("dsf_rotor_r43_g4", (0.118164, 0.774414), 43, 4),
    ("dsf_rotor_r45_g2", (0.196289, 0.243164), 45, 2),
    ("dsf_rotor_r45_g4", (0.836914, 0.649414), 45, 4),
    ("dsf_rotor_r46_g2", (0.243164, 0.086914), 46, 2),
    ("dsf_rotor_r46_g4", (0.461914, 0.524414), 46, 4),
    ("dsf_rotor_r46_g5", (0.040039, 0.977539), 46, 5),
    ("dsf_rotor_r49_g2", (0.211914, 0.118164), 49, 2),
    ("dsf_rotor_r49_g4", (0.071289, 0.930664), 49, 4),
    ("dsf_rotor_r49_g5", (0.102539, 0.836914), 49, 5),
    ("dsf_rotor_r51_g2", (0.430664, 0.930664), 51, 2),
    ("dsf_rotor_r51_g4", (0.961914, 0.415039), 51, 4),
    ("dsf_rotor_r51_g5", (0.321289, 0.602539), 51, 5),
    ("dsf_rotor_r53_g4", (0.305664, 0.977539), 53, 4),
    ("dsf_rotor_r54_g4", (0.040039, 0.415039), 54, 4),
    ("dsf_rotor_r54_g5", (0.415039, 0.071289), 54, 5),
    ("dsf_rotor_r57_g4", (0.946289, 0.477539), 57, 4),
    ("dsf_rotor_r59_g5", (0.055664, 0.415039), 59, 5),
    ("dsf_rotor_r59_g6", (0.821289, 0.211914), 59, 6),
    ("dsf_rotor_r61_g6", (0.118164, 0.274414), 61, 6),
    ("dsf_rotor_r62_g4", (0.493164, 0.055664), 62, 4),
    ("dsf_rotor_r62_g5", (0.633789, 0.071289), 62, 5),
    ("dsf_rotor_r62_g6", (0.243164, 0.133789), 62, 6),
    ("dsf_rotor_r65_g4", (0.446289, 0.055664), 65, 4),
    ("dsf_rotor_r65_g6", (0.899414, 0.290039), 65, 6),
    ("dsf_rotor_r65_g8", (0.290039, 0.102539), 65, 8),
    ("dsf_rotor_r68_g6", (0.868164, 0.243164), 68, 6),
    ("dsf_rotor_r90_g42", (0.165039, 0.602539), 90, 42),
    ("dsf_rotor_r98_g53", (0.165039, 0.555664), 98, 53),
    ("dsf_rotor_r102_g56", (0.149414, 0.540039), 102, 56),
    ("dsf_rotor_r106_g58", (0.008789, 0.571289), 106, 58),
    ("dsf_rotor_r115_g26", (0.352539, 0.399414), 115, 26),
    ("dsf_rotor_r119_g28", (0.461914, 0.321289), 119, 28),
    ("dsf_rotor_r128_g240", (0.993164, 0.024414), 128, 240),
    ("dsf_rotor_r131_g190", (0.899414, 0.008789), 131, 190),
    ("dsf_rotor_r131_g240", (0.993164, 0.008789), 131, 240),
    ("dsf_rotor_r156_g36", (0.446289, 0.274414), 156, 36),
    ("dsf_rotor_r158_g37", (0.274414, 0.430664), 158, 37),
    ("dsf_rotor_r161_g38", (0.290039, 0.368164), 161, 38),
    ("dsf_rotor_r164_g38", (0.368164, 0.274414), 164, 38),
)
WHEEL_UV = {
    "tyre": (0.5, 0.0078),
    "rim": (0.906, 0.0078),
    "inner": (0.4375, 0.0547),
    "chrome": (0.117, 0.0078),
    ROTOR_DISC: (0.993164, 0.024414),
    ROTOR_HUB: (0.008789, 0.696289),
    **{name: uv for name, uv, _, _ in ROTOR_TYRE_SWATCHES},
}


def wheel_role(material: str) -> str | None:
    """Which tyre-texture swatch a Forza wheel subsection gets; None = leave out (blur discs,
    shadows, alpha-cut emblems)."""
    if material.startswith("dsf_rotor_") and material in WHEEL_UV:
        return material
    n = material.lower()
    if "blur" in n or "shadow" in n or "emblem" in n or n.startswith("ghost"):
        return None
    if n.startswith(("tire", "tyre", "tread", "sidewall")):
        return "tyre"
    if "inner" in n:
        return "inner"
    if "chrome" in n:
        return "chrome"
    return "rim"


def wheel_material(textures, section, sub, shared: dict) -> bytes | None:
    """DSF material of a Forza wheel subsection; None = leave it out. With the car's
    wheel texture in the atlas (dsf_materials.Texturing.plan(wheels=...)), rims,
    caps and wheel emblems use the entry's Chassis material and their own
    artwork, as vanilla centre caps do (the wheel parts of 110 of the 140 four-wheeled
    vanilla vehicles mix GLOBAL_Tyre with 4 to 244 triangles on the vehicle's own
    Chassis material, in both entries); the tyre stays on the shared tyre material
    (stride 20, like vanilla wheels). Without it, every part is on the shared tyre
    with a uniform swatch per wheel_role (WHEEL_UV)."""
    tyre = shared.get("tyre") or TYRE
    if is_rotor(sub):  # brake_rotor_section: swatches on the tyre material, never the atlas
        return tyre
    if textures is not None:
        from dsfforza.convert import dsf_materials

        if id(sub) in getattr(textures, "decals", {}):
            return textures.material(section, sub, shared)
        kind = textures.texturing.material(section, sub)
        if dsf_materials.is_atlas_kind(kind):  # Chassis, a gloss copy of Lights, the blur disc's copy
            return textures.material(section, sub, shared)
        if kind == "skip" and not is_blur_disc(sub):
            return None
    if is_blur_disc(sub):  # no blur picture in the atlas: the shared disc and its texture
        return shared.get("spoke_disc") or SPOKE_DISC
    role = wheel_role(sub.material)
    if role is None:
        return None
    if (
        role in ("rim", "inner", "chrome")
        and textures is not None
        and getattr(textures.texturing, "wheel_blur_enabled", False)
    ):
        return shared.get("wheel_blur") or WHEEL_BLUR_SHARED
    return tyre


def is_blur_disc(sub) -> bool:
    """A subsection of wheel_blur_section's disc."""
    from dsfforza.convert import forza_materials as fm

    return sub.material == fm.WHEEL_BLUR_TECHNIQUE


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


# --- wheel speed blur (research/wheels.md, "Speed blur") ---------------------------------
#
# Vanilla wheels fade a blurred disc in as they spin. Their wheel parts draw the sharp rim on
# GLOBAL_Wheel_Blur and a disc over the rim face on GLOBAL_Wheel_Blur_SpokeDisc (or _Disc),
# both alpha-blended, MODL flag 7, stride 20. The blur programs (SSIC GPCH 21 to 40) take the
# opacity from vertex semantic 9 byte 3 and the wheel's blur amount b (1.15 x
# g_v4PerPanelData[s9 byte 1].y, set by the engine per wheel): byte 3 = 0 fades out
# (1.15 - b), 1 stays opaque, 2 fades in (2.5 b - 0.15, opaque from b ~ 0.46). Of the 140
# four-wheeled vanilla vehicles, 116 put their sharp rim on byte 3 = 0, 93 add a SpokeDisc
# and 26 a Disc on byte 3 = 2; caps on the vehicle's Chassis material stay at byte 3 = 1.
# The SpokeDisc pixel shader draws grey (texel red) x g_vec4WheelBlurColour (the vehicle's
# SPSR third set), gloss from green, alpha = blue x opacity.
#
# A port's sharp rims fade out via FORZA_WheelRim (s9.byte3 = 0, rs_zwriteenable = 1, PS clip
# at zero opacity) or vanilla GLOBAL_Wheel_Blur (cars without wheel.xds / tiling rims, no PS
# clip). The blur disc (wheel_blur_section) sits flush on the front-most front-facing sharp-rim
# swept envelope x_env(r) sampled on dsf_materials.WHEEL_BLUR_RINGS x WHEEL_BLUR_ANGLES (64 x 180)
# via face_raster, simplified by Douglas-Peucker within WHEEL_BLUR_FLAT (1 mm) and refined to
# WHEEL_BLUR_NORMAL_FLAT (0.05) on rotational-mean 3D normals, out to the outboard tyre inner
# bead radius. Lifting by WHEEL_BLUR_LIFT (WHEEL_BLUR_FLAT + 1 DSF stride-20 int16 LSB = 1.244 mm)
# keeps the rs_zwriteenable = 0 disc strictly in front of the rs_zwriteenable = 1 sharp rim
# across the 15 mph cross-fade and on vanilla GLOBAL_Wheel_Blur wheels without inflating deep
# dishes or overhanging the tyre sidewall (research/wheels.md, "Speed blur").
# Both UVs map the disc like vanilla discs (u = 0.5 - z / 2R, v = 0.5 - y / 2R in the DSF wheel
# frame): UV0 into that slot, R the largest edge of the disc's LODs (one map for all of them,
# as they share the slot's ramp); UV1 onto the shared SpokeDisc's texture, R each LOD's edge.
# Without the picture (no wheel archive, --textures none) the disc uses the shared SpokeDisc.
# Forza's own LOD 5 wheel (503 of the 573 roster cars; 17 at LOD 3) has no sharp rim at all,
# only its blur_rim disc; there the disc is the rim and stays (byte 3 = 1).
WHEEL_BLUR_SECTION = "dsf_wheel_blur"
WHEEL_BLUR_FADE_OUT = bytes((0, 0, 0, 0))  # s9: sharp rim fades out with the wheel's speed
WHEEL_BLUR_FADE_IN = bytes((0, 0, 0, 2))  # s9: fades in with the wheel's speed
WHEEL_BLUR_ALWAYS = bytes((0, 0, 0, 1))  # s9: always drawn (a LOD whose rim is the disc)
WHEEL_BLUR_FLAT = 0.001  # m: radial polyline simplification bound on the rim depth profile x_env(r)
# ~2 DSF s5 spherical-normal quantization steps (pi / 127 ~= 0.0247 rad in vertices.spherical);
# segment RMS normal error above this inserts a knot, paralleling WHEEL_BLUR_FLAT.
WHEEL_BLUR_NORMAL_FLAT = 0.05
WHEEL_BLUR_SEGMENTS = 24
# Axial clearance over x_env(r): one radial polyline tolerance (WHEEL_BLUR_FLAT = 1 mm) plus two
# DSF stride-20 short4 position LSBs (2/4096 m ~= 0.488 mm, vertices.py: +/-0.5 LSB rounding on
# rim and disc plus 1 LSB strict separation), keeping the zwrite=0 blur disc strictly in front of
# the zwrite=1 sharp rim even after int16 quantization during the 15 mph cross-fade and on vanilla
# GLOBAL_Wheel_Blur wheels (GPCH 124, no PS clip).
WHEEL_BLUR_LIFT = WHEEL_BLUR_FLAT + 2.0 / 4096.0


def _collect_blur_lod_geometry(sections, lod: int, centre, *, has_rim: bool):
    """Front-facing rim triangles, their vertex normals, and outboard tyre inner bead radius at
    `lod` (Forza wheel frame: axle along x, rim face toward -x). Excludes shadows, ghosts, our own
    blur disc, and Forza's `blur_*` subsections when a sharp rim exists at `lod`."""
    _, cy, cz = centre
    tri_chunks, nrm_chunks, tyre_chunks = [], [], []
    for s in sections:
        for sub in s.subsections:
            n = sub.material.lower()
            if sub.lod != lod or "shadow" in n or n.startswith("ghost") or is_blur_disc(sub):
                continue
            t_arr = carbin.sub_tri_array(sub)
            if not len(t_arr):
                continue
            arrs = carbin.pool_arrays(s.vertices_for(sub))
            tris = arrs[0][t_arr]
            if wheel_role(sub.material) == "tyre":
                tyre_chunks.append(tris.reshape(-1, 3))
                continue
            if has_rim and "blur" in n:
                continue
            tri_chunks.append(tris)
            nrm_chunks.append(arrs[1][t_arr])
    if not tri_chunks:
        return None, None, 0.0
    tris = np.concatenate(tri_chunks, axis=0)
    nrms = np.concatenate(nrm_chunks, axis=0)
    # D3D9 backface culling when viewing the rim face from outside (-x): keep front-facing winding.
    fn_x = (tris[:, 1, 1] - tris[:, 0, 1]) * (tris[:, 2, 2] - tris[:, 0, 2]) - (tris[:, 1, 2] - tris[:, 0, 2]) * (
        tris[:, 2, 1] - tris[:, 0, 1]
    )
    front = fn_x < 0.0
    if front.any():
        tris, nrms = tris[front], nrms[front]
    edge = float(np.hypot(tris[..., 1] - cy, tris[..., 2] - cz).max())
    if tyre_chunks:
        tv = np.concatenate(tyre_chunks, axis=0)
        tr = np.hypot(tv[:, 1] - cy, tv[:, 2] - cz)
        r_max = float(tr.max())
        # Split pooled tyre vertices at the tyre's own axial midpoint to measure the outboard
        # sidewall inner bead (avoids clamping to a smaller inboard tyre bead on 253/721 Forza
        # cars, up to 27.5 mm on SUZ_1_SX4_11). DOD_ViperSRT10_03 also closes the wheel at r = 0,
        # hence the > 0.5 * r_max guard.
        tx_mid = 0.5 * (float(tv[:, 0].min()) + float(tv[:, 0].max()))
        out_r = tr[tv[:, 0] < tx_mid]
        outer = out_r[out_r > 0.5 * r_max]
        if not len(outer):
            outer = tr[tr > 0.5 * r_max]
        if len(outer):
            edge = min(edge, float(outer.min()))
    return tris, nrms, edge


def _blur_rim_profile(tris: np.ndarray, nrms: np.ndarray, centre, edge: float):
    """Combined axial outer-envelope depth profile `x_env(r)`, rotational-mean outward normal
    profile `(u_ax(r), u_rad(r))`, and per-ring radial coverage mask `ring_cov` of the front-most
    rim surface on `dsf_materials.WHEEL_BLUR_RINGS` x `WHEEL_BLUR_ANGLES` (64 x 180) plus endpoints
    `r = 0` and `r = edge` (Forza wheel frame: axle along x, rim face toward -x, outward radial
    vector e_r in (y, z)).
    Returns `(r_grid, x_env, normal_profile, ring_cov)` where `normal_profile = (rr, u_ax, u_rad,
    weight)` (or None if no normals were sampled)."""
    from dsfforza.convert.dsf_materials import WHEEL_BLUR_ANGLES as _ANGLES
    from dsfforza.convert.dsf_materials import WHEEL_BLUR_RINGS as _RINGS

    if edge <= 0.0 or tris is None or not len(tris):
        return None, None, None, None
    cy, cz = centre[1], centre[2]
    rr = (np.arange(_RINGS) + 0.5) / _RINGS * edge
    # Sample r = 0 and just inside edge (0.999 * edge so polygonal rim outer chords still hit)
    # alongside the 64 interior rings in a single face_raster pass.
    r_sample = np.concatenate(([0.0], rr, [edge * 0.999]))
    idx, bw = face_raster(tris, (cy, cz), r_sample, _ANGLES)
    cov = idx >= 0
    if not cov.any():
        return None, None, None, None
    rx = (bw * tris[np.where(cov, idx, 0), :, 0]).sum(-1)
    x_env = np.array([float(rx[k, cov[k]].min()) if cov[k].any() else np.nan for k in range(len(r_sample))])
    if not cov[-1].any():
        v = tris.reshape(-1, 3)
        vr = np.hypot(v[:, 1] - cy, v[:, 2] - cz)
        rim_edge = (vr >= rr[-1]) & (vr <= edge + 1e-6)
        if rim_edge.any():
            x_env[-1] = float(v[rim_edge, 0].min())
    ok_x = np.isfinite(x_env)
    x_env = np.interp(r_sample, r_sample[ok_x], x_env[ok_x])
    r_grid = r_sample.copy()
    r_grid[-1] = edge

    # Rotational-mean outward normals on the 64 interior rings (research/forza-lamps-blur-re.md 2.7).
    idx_in, bw_in, cov_in = idx[1:-1], bw[1:-1], cov[1:-1]
    ring_cov = cov_in.any(1)
    hit_n = (bw_in[..., None] * nrms[np.where(cov_in, idx_in, 0)]).sum(-2)
    nlen = np.linalg.norm(hit_n, axis=-1, keepdims=True)
    ok_n = cov_in & np.isfinite(hit_n).all(-1) & (nlen[..., 0] > 1e-6) & (hit_n[..., 0] < 0.0)
    if not ok_n.any():
        return r_grid, x_env, None, ring_cov
    hit_n = np.where(ok_n[..., None], hit_n / np.where(ok_n[..., None], nlen, 1.0), 0.0)
    theta = (np.arange(_ANGLES) + 0.5) / _ANGLES * 2 * np.pi
    cos, sin = np.cos(theta), np.sin(theta)
    cnt = ok_n.sum(1)
    m_ax = np.where(cnt > 0, (hit_n[..., 0] * ok_n).sum(1) / np.maximum(cnt, 1), -1.0)
    m_rad = np.where(
        cnt > 0,
        ((hit_n[..., 1] * cos[None, :] + hit_n[..., 2] * sin[None, :]) * ok_n).sum(1) / np.maximum(cnt, 1),
        0.0,
    )
    length = np.hypot(m_ax, m_rad)
    u_ax = np.where(length > 1e-6, m_ax / np.maximum(length, 1e-6), -1.0)
    u_rad = np.where(length > 1e-6, m_rad / np.maximum(length, 1e-6), 0.0)
    weight = rr * (cnt / _ANGLES)
    return r_grid, x_env, (rr, u_ax, u_rad, weight), ring_cov


def _blur_rim_normal_profile(sections, lod: int, centre, edge: float):
    """Rotational-mean outward normal (u_ax(r), u_rad(r)) of the front-most rim surface at `lod`."""
    has_rim = wheel_has_rim(sections, lod, centre)
    tris, nrms, _ = _collect_blur_lod_geometry(sections, lod, centre, has_rim=has_rim)
    if tris is None:
        return None
    _, _, normal_profile, _ = _blur_rim_profile(tris, nrms, centre, edge)
    return normal_profile


def _knot_normals(knots: np.ndarray, profile) -> tuple[np.ndarray, np.ndarray]:
    """Fit unit (n_ax, n_rad) at the disc's ring radii `knots` to `_blur_rim_normal_profile`,
    linear between rings and area-weighted like `_knot_skies`, with the hub axis (`knots[0] = 0`)
    pinned to `(-1, 0)` by rotational symmetry and bounded by the rim's own normal range."""
    ax_k = np.full(len(knots), -1.0, dtype=np.float64)
    rad_k = np.zeros(len(knots), dtype=np.float64)
    if profile is None or len(knots) < 2 or knots[-1] <= 0.0:
        return ax_k, rad_k
    rr, u_ax, u_rad, weight = profile
    on = weight > 0.0
    if not on.any():
        return ax_k, rad_k
    basis = np.stack([np.interp(rr, knots, np.eye(len(knots))[j]) for j in range(len(knots))], 1)
    root = np.sqrt(weight[on])
    b0 = basis[on, 0]
    a = basis[on, 1:] * root[:, None]
    # Require non-trivial hat-basis support (> 1e-5) so rounding noise (~1e-16..5e-10 when a knot
    # sits at rr[-1]) never yields a rank-deficient lstsq column that snaps the outer lip to (-1, 0).
    seen = basis[on, 1:].max(0) > 1e-5
    if seen.any():
        ax_fit = np.linalg.lstsq(a[:, seen], (u_ax[on] + b0) * root, rcond=None)[0]
        rad_fit = np.linalg.lstsq(a[:, seen], u_rad[on] * root, rcond=None)[0]
        seen_idx = np.concatenate([[0], np.flatnonzero(seen) + 1])
        ax_k = np.interp(knots, knots[seen_idx], np.concatenate([[-1.0], ax_fit]))
        rad_k = np.interp(knots, knots[seen_idx], np.concatenate([[0.0], rad_fit]))
    ax_lo, ax_hi = float(u_ax[on].min()), float(u_ax[on].max())
    rad_lo, rad_hi = float(u_rad[on].min()), float(u_rad[on].max())
    ax_k[1:] = np.clip(ax_k[1:], min(ax_lo, -1e-3), min(ax_hi, -1e-3))
    rad_k[1:] = np.clip(rad_k[1:], rad_lo, rad_hi)
    ax_k[0], rad_k[0] = -1.0, 0.0
    norm = np.hypot(ax_k, rad_k)
    return ax_k / norm, rad_k / norm


def _select_blur_knots(r_grid: np.ndarray, x_env: np.ndarray, profile) -> list[int]:
    """Select ring knots on `r_grid` (endpoints 0 and edge always kept) so BOTH hold on exit:
    1. max |x_interp - x_env| <= WHEEL_BLUR_FLAT (1 mm) everywhere (Douglas-Peucker);
    2. every interval with >= 2 covered normal rings has area-weighted RMS normal chord error
       against `_knot_normals` <= WHEEL_BLUR_NORMAL_FLAT (0.05).
    Looping depth + normal refinement guarantees that inserting a normal knot never leaves a split
    sub-interval exceeding WHEEL_BLUR_FLAT; strictly increasing len(keep) <= len(r_grid) bounds
    termination."""
    keep = [0, len(r_grid) - 1]
    rr = u_ax = u_rad = weight = on = None
    if profile is not None:
        rr, u_ax, u_rad, weight = profile
        on = weight > 0.0
        if not on.any():
            on = None
    while True:
        while True:
            errs = np.abs(x_env - np.interp(r_grid, r_grid[keep], x_env[keep]))
            errs[keep] = 0.0
            worst = int(np.argmax(errs))
            if float(errs[worst]) <= WHEEL_BLUR_FLAT:
                break
            keep.append(worst)
            keep.sort()
        if on is None:
            return keep
        knots_r = r_grid[keep]
        ax_k, rad_k = _knot_normals(knots_r, profile)
        ax_hat = np.interp(rr, knots_r, ax_k)
        rad_hat = np.interp(rr, knots_r, rad_k)
        err2 = (u_ax - ax_hat) ** 2 + (u_rad - rad_hat) ** 2
        best_idx = None
        best_rms = WHEEL_BLUR_NORMAL_FLAT
        for ka, kb in pairwise(keep):
            if kb - ka < 2:
                continue
            a, b = float(r_grid[ka]), float(r_grid[kb])
            sel = on & (rr > a) & (rr < b)
            if int(sel.sum()) < 2:
                continue
            rms = math.sqrt(float((err2[sel] * weight[sel]).sum() / weight[sel].sum()))
            if rms > best_rms:
                best_rms = rms
                j_rr = int(np.flatnonzero(sel)[int(np.argmax(err2[sel]))])
                cands = r_grid[ka + 1 : kb]
                best_idx = ka + 1 + int(np.argmin(np.abs(cands - rr[j_rr])))
        if best_idx is None:
            return keep
        keep.append(best_idx)
        keep.sort()


def _build_blur_dish(
    verts: list[carbin.Vertex],
    rings: np.ndarray,
    face: np.ndarray,
    ax: np.ndarray,
    rad: np.ndarray,
    *,
    cy: float,
    cz: float,
    edge: float,
    slot: float,
    lod: int,
    has_rim: bool,
) -> carbin.SubSection:
    """Append one LOD's blur-disc vertices and return its SubSection."""
    from dsfforza.convert import forza_materials as fm

    base = len(verts)

    def add(x: float, y: float, z: float, normal: tuple[float, float, float]) -> None:
        dy, dz = y - cy, z - cz
        plain = (0.5 + dz / (2 * edge), 0.5 - dy / (2 * edge))  # the vanilla map, before the turn
        uv0 = (0.5 + dz / (2 * slot), 0.5 - dy / (2 * slot))
        verts.append(carbin.Vertex((x, y, z), uv0, plain, normal))

    add(float(face[0]) - WHEEL_BLUR_LIFT, cy, cz, (-1.0, 0.0, 0.0))
    count = WHEEL_BLUR_SEGMENTS
    for k in range(1, len(rings)):
        n_ax, n_rad = float(ax[k]), float(rad[k])
        rk = float(rings[k])
        xk = float(face[k]) - WHEEL_BLUR_LIFT
        for j in range(count):
            a = 2 * math.pi * j / count
            sin_a, cos_a = math.sin(a), math.cos(a)
            add(xk, cy + rk * sin_a, cz + rk * cos_a, (n_ax, n_rad * sin_a, n_rad * cos_a))
    idx: list[int] = []
    for j in range(count):  # the centre fan
        idx += [base, base + 1 + j, base + 1 + (j + 1) % count]
    for k in range(1, len(rings) - 1):
        inner, outer = base + 1 + (k - 1) * count, base + 1 + k * count
        for j in range(count):
            a, b = inner + j, inner + (j + 1) % count
            c, d = outer + j, outer + (j + 1) % count
            idx += [a, c, d, a, d, b]
    sub = carbin.SubSection(fm.WHEEL_BLUR_TECHNIQUE, lod, 4, (0.0, 1.0, 0.0, 1.0, 0.0, 1.0, 0.0, 1.0), idx)
    sub.always = not has_rim
    return sub


def wheel_has_rim(sections, lod: int, centre=(0.0, 0.0, 0.0)) -> bool:
    """Whether the wheel model has a sharp rim at `lod`, not just its blur disc (Forza's
    LOD 5 on 503 roster cars): a subsection the converter draws from the wheel texture
    (fm.classify_wheel; DOD_StealthTurbo_96's whole rim is `wheel_emblem`), not the inner
    rim, reaching half the radius of the wheel's non-tyre geometry (a lone centre cap is
    not a rim)."""
    from dsfforza.convert import forza_materials as fm

    rim = whole = 0.0
    cy, cz = centre[1], centre[2]
    for s in sections:
        for sub in s.subsections:
            n = sub.material.lower()
            role, family = fm.classify_wheel(n)
            if sub.lod != lod or role == fm.TYRE or is_blur_disc(sub):
                continue
            t_arr = carbin.sub_tri_array(sub)
            if not len(t_arr):
                continue
            pos = carbin.pool_arrays(s.vertices_for(sub))[0][np.unique(t_arr)]
            reach = float(np.hypot(pos[:, 1] - cy, pos[:, 2] - cz).max())
            whole = max(whole, reach)
            if role == fm.TEXTURED and family == fm.WHEEL and "inner" not in n:
                rim = max(rim, reach)
    return rim > 0 and rim >= 0.5 * whole


def _incomplete_rim_coverage(ring_cov: np.ndarray | None) -> bool:
    """Whether a front-facing sharp rim leaves over half of either the inner (r < 0.5*edge) or
    outer (r >= 0.5*edge) radial band uncovered (e.g. hollow-barrel LOD 5 rims where Forza's
    blur_rim/blur_lip carries the face; across all 728 cached cars every real sharp rim covers
    >= 22/32 inner rings and 32/32 outer rings, while the 12 hollow/partial LOD 5 wheels cover
    0/32 inner or <= 7/32 outer rings)."""
    if ring_cov is None:
        return True
    half = len(ring_cov) // 2
    return int(ring_cov[:half].sum()) < half // 2 or int(ring_cov[half:].sum()) < half // 2


def _lod_blur_profile(sections, lod: int, centre):
    """Resolve `(r_grid, x_env, own_profile, edge, has_rim)` for one wheel LOD, falling back to
    the LOD's own `blur_*` geometry (`has_rim = False`, `always = True`) when `wheel_has_rim` is
    True only because of an edge-on/tapered barrel or partial hubcap/emblem and Forza's `blur_*`
    fills the missing face."""
    has_rim = wheel_has_rim(sections, lod, centre)
    tris, nrms, edge = _collect_blur_lod_geometry(sections, lod, centre, has_rim=has_rim)
    if tris is None or edge < 0.05:
        return None
    r_grid, x_env, own_profile, ring_cov = _blur_rim_profile(tris, nrms, centre, edge)
    if has_rim:
        b_tris, b_nrms, b_edge = _collect_blur_lod_geometry(sections, lod, centre, has_rim=False)
        incomplete = _incomplete_rim_coverage(ring_cov) or (b_tris is not None and edge < 0.75 * b_edge)
        if incomplete and b_tris is not None and b_edge >= 0.05:
            b_rg, b_xe, b_prof, b_cov = _blur_rim_profile(b_tris, b_nrms, centre, b_edge)
            rim_n = 0 if ring_cov is None else int(ring_cov.sum())
            blur_n = 0 if b_cov is None else int(b_cov.sum())
            if b_rg is not None and (blur_n > rim_n or b_edge > edge):
                return b_rg, b_xe, b_prof, b_edge, False
    if r_grid is None:
        return None
    return r_grid, x_env, own_profile, edge, has_rim


def wheel_blur_section(sections, lods, centre=(0.0, 0.0, 0.0)) -> carbin.Section | None:
    """The speed-blur disc of the Forza wheel model (Forza wheel frame, like the model):
    for each Forza wheel LOD in `lods`, a dish round the axle through `centre`
    (CarDims.tyre_centre) hugging the front-most front-facing sharp-rim swept envelope x_env(r)
    (sampled on 64 rings x 180 angles via face_raster, simplified to WHEEL_BLUR_FLAT = 1 mm on
    depth and WHEEL_BLUR_NORMAL_FLAT = 0.05 on rotational-mean normals, lifted by WHEEL_BLUR_LIFT),
    out to the rim's edge clamped by the outboard tyre inner bead radius. One subsection per LOD,
    technique fm.WHEEL_BLUR_TECHNIQUE: UV0 the vanilla disc map over the largest edge of all the
    LODs (the slot dsf_materials writes the disc's texels into), UV1 the vanilla disc map over the
    LOD's own edge (the shared SpokeDisc's texture), and `always` when the LOD has no sharp rim
    (wheel_has_rim). None without a rim."""
    _, cy, cz = centre  # the face's x is the model's own
    raw_dishes = []  # (lod, r_grid, x_env, own_normal_profile, edge, has_rim)
    for lod in sorted(set(lods)):
        resolved = _lod_blur_profile(sections, lod, centre)
        if resolved is not None:
            raw_dishes.append((lod, *resolved))
    finest_rim = min((d[0] for d in raw_dishes if d[5]), default=None)
    profiles: dict[tuple[int, float], tuple | None] = {
        (lod, float(edge)): prof for lod, _, _, prof, edge, _ in raw_dishes
    }
    dishes = []  # (lod, rings, face, ax, rad, edge, has_rim)
    for lod, r_grid, x_env, own_profile, edge, has_rim in raw_dishes:
        src_lod = lod if has_rim or finest_rim is None else finest_rim
        key = (src_lod, float(edge))
        if key not in profiles:
            profiles[key] = own_profile if src_lod == lod else _blur_rim_normal_profile(sections, src_lod, centre, edge)
        prof = profiles[key]
        keep = _select_blur_knots(r_grid, x_env, prof)
        rings = r_grid[keep]
        ax, rad = _knot_normals(rings, prof)
        dishes.append((lod, rings, x_env[keep], ax, rad, edge, has_rim))
    # UV0: one map for every LOD, the largest edge at the slot's border, so the LODs share the
    # slot's radial ramp (dsf_materials._disc_map inverts it) and no vertex leaves the slot.
    slot = max((d[5] for d in dishes), default=1.0)
    verts: list[carbin.Vertex] = []
    subs = [
        _build_blur_dish(verts, rings, face, ax, rad, cy=cy, cz=cz, edge=edge, slot=slot, lod=lod, has_rim=has_rim)
        for lod, rings, face, ax, rad, edge, has_rim in dishes
    ]
    if not subs:
        return None
    lo = tuple(min(v.position[k] for v in verts) for k in range(3))
    hi = tuple(max(v.position[k] for v in verts) for k in range(3))
    version = sections[0].version if sections else 0
    return carbin.Section(WHEEL_BLUR_SECTION, (0.0, 0.0, 0.0), lo, hi, verts, [], subs, version)


_RASTER_CELLS = 1 << 21  # (triangle, angle) pairs tested at a time (memory only)
# Barycentric slack: a sample on an edge two triangles share is inside both despite rounding
# (without it the samples on a fan's spokes fell through to the surface behind).
_EDGE = 1e-9


def face_raster(tris, centre, radii, angles: int):
    """What a spinning wheel shows round the axle: on each ring of `radii` round `centre`
    ((y, z), Forza wheel frame: axle along x, the face toward -x), at `angles` angles
    ((k + 0.5) / angles of a turn), the front-most triangle of `tris` ((n, 3, 3) positions)
    along the axle (smallest x). Triangles seen edge on (no area across the axle) or with
    non-finite corners cover nothing. Returns (triangle index (rings, angles), -1 where
    none covers the sample; barycentric weights of the sample in it (rings, angles, 3))."""
    tris = np.asarray(tris, dtype=np.float64).reshape(-1, 3, 3)
    radii = np.asarray(radii, dtype=np.float64).reshape(-1)
    if not len(tris) or not len(radii):
        return np.full((len(radii), angles), -1, dtype=np.int64), np.zeros((len(radii), angles, 3))
    theta = (np.arange(angles) + 0.5) / angles * 2 * np.pi
    cos, sin = np.cos(theta), np.sin(theta)
    from dsfforza import _accel

    fast = _accel.wheel_face_raster(tris, (float(centre[0]), float(centre[1])), radii, cos, sin, _EDGE)
    if fast is not None:
        return fast
    index = np.full((len(radii), angles), -1, dtype=np.int64)
    weights = np.zeros((len(radii), angles, 3))
    y = tris[..., 1] - centre[0]
    z = tris[..., 2] - centre[1]
    x = tris[..., 0]
    dz12 = z[:, 1] - z[:, 2]
    dy21 = y[:, 2] - y[:, 1]
    dz20 = z[:, 2] - z[:, 0]
    dy02 = y[:, 0] - y[:, 2]
    d = dz12 * (y[:, 0] - y[:, 2]) + dy21 * (z[:, 0] - z[:, 2])
    ok = np.isfinite(tris).all((1, 2)) & (np.abs(d) > 1e-12)
    lo_y, hi_y, lo_z, hi_z = y.min(1), y.max(1), z.min(1), z.max(1)
    # The ring crosses the triangle's box only between the box's nearest and farthest points.
    near = np.hypot(np.maximum(0.0, np.maximum(lo_y, -hi_y)), np.maximum(0.0, np.maximum(lo_z, -hi_z)))
    far = np.hypot(np.maximum(np.abs(lo_y), np.abs(hi_y)), np.maximum(np.abs(lo_z), np.abs(hi_z)))
    every = np.arange(angles)
    for k, r in enumerate(radii):
        cand = np.flatnonzero(ok & (near <= r) & (far >= r))
        if not len(cand):
            continue
        py, pz = r * cos, r * sin
        depth = np.full(angles, np.inf)
        step = max(1, _RASTER_CELLS // angles)
        for s0 in range(0, len(cand), step):
            c = cand[s0 : s0 + step]
            qy = py[None, :] - y[c, 2:3]
            qz = pz[None, :] - z[c, 2:3]
            dc = d[c, None]
            l1 = (dz12[c, None] * qy + dy21[c, None] * qz) / dc
            l2 = (dz20[c, None] * qy + dy02[c, None] * qz) / dc
            l3 = 1.0 - l1 - l2
            at = l1 * x[c, 0:1] + l2 * x[c, 1:2] + l3 * x[c, 2:3]
            at = np.where((l1 >= -_EDGE) & (l2 >= -_EDGE) & (l3 >= -_EDGE), at, np.inf)
            j = np.argmin(at, axis=0)  # the first of equals, as a strict test in triangle order
            best = at[j, every]
            nearer = best < depth
            if not nearer.any():
                continue
            depth[nearer] = best[nearer]
            index[k, nearer] = c[j[nearer]]
            weights[k, nearer] = np.stack([l1[j, every], l2[j, every], l3[j, every]], 1)[nearer]
    return index, weights


def wheel_blur_skies(sections, lod: int, skies_at, drawn, albedo=None, *, sections_at=None) -> dict:
    """{(id(pool), index): s0.w} for the blur disc's vertices at `lod` (wheel_blur_section,
    among `sections`): the baked sky of the rim the disc stands for, ring by ring
    (research/forza-lamps-blur-re.md 2.4; #407).

    The disc and the rim draw with the same light function (GPCH 120 and 124, the Lights and
    Chassis programs: research/wheels.md, "What the engine does with s0.w"), which is affine
    in the vertex's sky `ao`: `L(ao) = amb x ao + dir x (1 + k (ao - 1))`. Round a ring of
    radius r the spinning rim shows mean(L(ao) x albedo) = L(S(r) / M(r)) x M(r), with
    M(r) = mean(albedo) and S(r) = mean(ao x albedo) (luminance; gaps draw nothing), and the
    disc's texels give it M(r) (dsf_materials.wheel_blur_ramp). So the disc's sky at r is
    S(r) / M(r), the rim's sky weighted by the luminance it is drawn with there. The disc
    interpolates its vertex skies linearly between its rings, so they are the values whose
    interpolation brings ao(r) x M(r) closest to S(r) over the disc's area (least squares on
    dsf_materials.WHEEL_BLUR_RINGS rings out to the disc's edge), kept within the range of the
    rim's own skies.

    The rim is the front-most surface along the axle (face_raster) among the subsections
    `drawn(section, sub)` accepts at that LOD, the tyre and the disc left out (the brake rotor
    counts where it is among the sections). A disc LOD without a sharp rim (`always`) stands
    for the rim of the finest LOD that has one, as its texels do; when `sections_at(source)` is
    given, that source LOD's sections (including its axle-specific brake rotor) supply the rim
    geometry independently of the destination LOD's drawn sections.

    skies_at(lod) -> {(id(pool), index): s0.w} of that LOD's wheel vertices (wheel_skies);
    albedo(section, sub) -> colours(triangle index, barycentric weights (k, 3)) -> linear RGB
    (k, 3), or None where it isn't known (then, as on a rim drawn all black, every covered
    sample weighs alike). A disc nothing covers draws black texels; its sky is 0."""
    from dsfforza.convert.dsf_materials import WHEEL_BLUR_ANGLES, WHEEL_BLUR_RINGS

    out: dict = {}
    for disc_section in sections:
        for sub in disc_section.subsections:
            if sub.lod != lod or not is_blur_disc(sub):
                continue
            source = lod
            if getattr(sub, "always", False):
                rims = [d.lod for d in disc_section.subsections if is_blur_disc(d) and not getattr(d, "always", False)]
                source = min(rims, default=lod)
            src_sections = sections if source == lod or sections_at is None else sections_at(source)
            pool = disc_section.vertices_for(sub)
            t_arr = carbin.sub_tri_array(sub)
            if not len(t_arr):
                continue
            ids_arr = np.unique(t_arr)
            ids = ids_arr.tolist()
            yz = carbin.pool_arrays(pool)[0][ids_arr, 1:]
            centre = yz.mean(0)  # the dish is rings of evenly spaced vertices round the axle
            radius = np.hypot(yz[:, 0] - centre[0], yz[:, 1] - centre[1])
            knots, ring_of = np.unique(np.round(radius, 9), return_inverse=True)
            rr = (np.arange(WHEEL_BLUR_RINGS) + 0.5) / WHEEL_BLUR_RINGS * knots[-1]
            mean, lit, sky_range = _rim_rings(
                src_sections, source, skies_at, drawn, albedo, centre, rr, WHEEL_BLUR_ANGLES
            )
            values = _knot_skies(knots, rr, mean, lit, sky_range)
            for i, k in zip(ids, ring_of.reshape(-1), strict=True):
                out[(id(pool), i)] = round(float(values[k]), 4)
    return out


def _eval_sub_luma(fn, ks: np.ndarray, pos: np.ndarray, w_flat: np.ndarray, lum_flat: np.ndarray, luma: np.ndarray):
    batch_fn = getattr(fn, "batch", None)
    if batch_fn is not None:
        lum_flat[pos] = np.asarray(batch_fn(ks, w_flat[pos]), dtype=np.float64) @ luma
        return
    order = np.argsort(ks, kind="mergesort")
    s_ks = ks[order]
    s_pos = pos[order]
    cuts = np.flatnonzero(s_ks[1:] != s_ks[:-1]) + 1
    starts = np.empty(len(cuts) + 1, dtype=np.intp)
    starts[0] = 0
    starts[1:] = cuts
    stops = np.empty(len(cuts) + 1, dtype=np.intp)
    stops[:-1] = cuts
    stops[-1] = len(s_ks)
    for a, b in zip(starts.tolist(), stops.tolist(), strict=True):
        p_slice = s_pos[a:b]
        lum_flat[p_slice] = np.asarray(fn(int(s_ks[a]), w_flat[p_slice]), dtype=np.float64) @ luma


_rim_rings_cache: dict = {}


def _remap_sky_evaluator(fn, keep: np.ndarray):
    if fn is None:
        return None
    batch_fn = getattr(fn, "batch", None)

    def wrapped(k, wts):
        return fn(int(keep[k]), wts)

    if batch_fn is not None:

        def wrapped_batch(ks, wts):
            return batch_fn(keep[ks], wts)

        wrapped.batch = wrapped_batch
    return wrapped


def _rim_rings_collect(drawn_subs, skies, albedo):
    raw_items = []
    known = albedo is not None
    for section, sub in drawn_subs:
        pool = section.vertices_for(sub)
        fn = albedo(section, sub) if known else None
        known = known and fn is not None
        t_arr = carbin.sub_tri_array(sub)
        if not len(t_arr):
            continue
        pos = carbin.pool_arrays(pool)[0]
        pool_id = id(pool)
        skies_get = skies.get
        pool_sky = np.full(len(pos), np.nan, dtype=np.float64)
        for i in np.unique(t_arr).tolist():
            val = skies_get((pool_id, i))
            if val is not None:
                pool_sky[i] = val
        raw_items.append((pos[t_arr], pool_sky[t_arr], fn))
    if not raw_items:
        return None, None, [], False
    # Backface-cull rear-facing rim geometry (inner_rim backs) when viewing the face from -x,
    # matching _blur_rim_normal_profile and dsf_materials._wheel_blur_ramp (#974 Part B).
    cull_front = False
    for tri_pos, _, _ in raw_items:
        fn_x = (tri_pos[:, 1, 1] - tri_pos[:, 0, 1]) * (tri_pos[:, 2, 2] - tri_pos[:, 0, 2]) - (
            tri_pos[:, 1, 2] - tri_pos[:, 0, 2]
        ) * (tri_pos[:, 2, 1] - tri_pos[:, 0, 1])
        if (fn_x < 0.0).any():
            cull_front = True
            break
    tri_chunks, sky_chunks, sub_spans = [], [], []
    total_tris = 0
    for tri_pos, tri_sky, fn in raw_items:
        if cull_front:
            fn_x = (tri_pos[:, 1, 1] - tri_pos[:, 0, 1]) * (tri_pos[:, 2, 2] - tri_pos[:, 0, 2]) - (
                tri_pos[:, 1, 2] - tri_pos[:, 0, 2]
            ) * (tri_pos[:, 2, 1] - tri_pos[:, 0, 1])
            keep = np.flatnonzero(fn_x < 0.0)
            if not len(keep):
                continue
            tri_pos = tri_pos[keep]
            tri_sky = tri_sky[keep]
            fn = _remap_sky_evaluator(fn, keep)
        tri_chunks.append(tri_pos)
        sky_chunks.append(tri_sky)
        start_tri = total_tris
        total_tris += len(tri_pos)
        sub_spans.append((start_tri, total_tris, fn))
    if not total_tris:
        return None, None, [], False
    return np.concatenate(tri_chunks, axis=0), np.concatenate(sky_chunks, axis=0), sub_spans, known


def _rim_rings(sections, lod: int, skies_at, drawn, albedo, centre, radii, angles: int):
    """(M, S, (lowest, highest) sky) of the rim on each ring of `radii` (wheel_blur_skies): M the
    mean luminance it is drawn with, S the mean of sky x luminance (gaps 0); by coverage (1 where
    covered) when the albedo isn't known or is black wherever the rim is. Excludes brake rotors
    (which draw behind the transparent blur disc) and back-facing rim backs. None without a rim."""
    from dsfforza.convert.dsf_materials import _LUMA

    drawn_subs = [
        (section, sub)
        for section in sections
        for sub in section.subsections
        if sub.lod == lod
        and not is_blur_disc(sub)
        and not is_rotor(sub)
        and wheel_role(sub.material) != "tyre"
        and drawn(section, sub)
    ]
    if not drawn_subs:
        return None, None, None
    skies = skies_at(lod)
    albedo_owner = getattr(albedo, "__self__", albedo)
    albedo_func = getattr(albedo, "__func__", None)
    r_arr = np.asarray(radii, dtype=np.float64)
    cache_key = (
        tuple((id(sec), id(sub)) for sec, sub in drawn_subs),
        id(skies),
        id(albedo_owner),
        id(albedo_func),
        float(centre[0]),
        float(centre[1]),
        r_arr.tobytes(),
        int(angles),
    )
    hit = _rim_rings_cache.get(cache_key)
    if (
        hit is not None
        and hit[1] is skies
        and hit[2] is albedo_owner
        and all(a is b and c is d for (a, c), (b, d) in zip(hit[0], drawn_subs, strict=True))
    ):
        return hit[3]

    tris, sky, sub_spans, known = _rim_rings_collect(drawn_subs, skies, albedo)
    if tris is None:
        return None, None, None
    index, w = face_raster(tris, centre, r_arr, angles)
    covered = index >= 0
    ao = (w * sky[np.where(covered, index, 0)]).sum(-1)
    covered &= np.isfinite(ao)
    if not covered.any():
        result = (None, None, None)
    else:
        ao = np.where(covered, ao, 0.0)
        weight = covered.astype(np.float64)
        if known:
            lum = np.zeros(index.shape)
            flat_cov = np.flatnonzero(covered)
            cov_tris = index.ravel()[flat_cov]
            w_flat = w.reshape(-1, 3)
            lum_flat = lum.ravel()
            for start_tri, stop_tri, fn in sub_spans:
                mask_sub = (cov_tris >= start_tri) & (cov_tris < stop_tri)
                if mask_sub.any():
                    _eval_sub_luma(fn, cov_tris[mask_sub] - start_tri, flat_cov[mask_sub], w_flat, lum_flat, _LUMA)
            lum = np.where(covered, np.nan_to_num(np.maximum(lum, 0.0)), 0.0)
            if lum.any():
                weight = lum
        result = (weight.mean(1), (weight * ao).mean(1), (float(ao[covered].min()), float(ao[covered].max())))
    if len(_rim_rings_cache) > 32:
        _rim_rings_cache.clear()
    _rim_rings_cache[cache_key] = (list(drawn_subs), skies, albedo_owner, result)
    return result


def _knot_skies(knots, rr, mean, lit, sky_range) -> np.ndarray:
    """The disc's sky at its ring radii `knots` (wheel_blur_skies), linear between them: the least
    squares fit to the rim's weighted sky lit(r) / mean(r) on the rings `rr`, each ring weighted by
    the light it carries (its area x mean(r)). The interpolation reproduces a constant, so before
    clipping to `sky_range` the normal equations summed over the knots conserve the rim's total
    ambient light exactly over the whole disc, and match the radial profile as closely as the
    disc's rings can."""
    if mean is None or knots[-1] <= 0:
        return np.zeros(len(knots))
    basis = np.stack([np.interp(rr, knots, np.eye(len(knots))[j]) for j in range(len(knots))], 1)
    weight = rr * mean  # a ring's area is 2 pi r dr
    on = weight > 0
    values = np.zeros(len(knots))
    root = np.sqrt(weight[on])
    a = basis[on] * root[:, None]
    # Require non-trivial hat-basis support (> 1e-5) so rounding noise (~1e-16..5e-10 when a knot
    # sits at rr[-1] or after np.round(radius, 9)) never yields a rank-deficient lstsq column that
    # collapses the outer lip sky to sky_range[0].
    seen = basis[on].max(0) > 1e-5
    if seen.any():
        values[seen] = np.linalg.lstsq(a[:, seen], lit[on] / mean[on] * root, rcond=None)[0]
        values = np.interp(knots, knots[seen], values[seen])  # a ring nothing lights: its neighbours'
    return np.clip(values, *sky_range)


# Brake rotors (research/wheels.md, "Brake rotors"). Forza draws the disc and hub behind the
# spokes from separate carbins, <car>_rotor{LF,RF,LR,RR}_LOD0.carbin (LOD 0 only, in the hub's
# frame: spin axis x, the hub face at -x like the wheel's rim face; 567 of the 573 roster cars
# have them); vanilla DSF wheels have none, so through open spokes a port showed the dark inside
# of its barrel. The rotor turns with the wheel, so it goes into the wheel part: the front rotor
# into the front (or only) wheel part, the rear rotor into a rear one. One model serves both
# sides there, so the left rotors stand for the right ones (their mirror images). It keeps
# Forza's own size (the wheel part's fit scales the wheel model, not the rotor) and its place
# against the tyre's centre. It is drawn on the shared tyre material with swatches derived from
# the car's nodamage_LOD0.xds (FH1 0x82da3394, FM4 0x828fc82c) and the `rotor` pixel shader
# (FH1 0xe10c8, FM4 0x41178). Full source geometry is kept unless an entry exceeds DSF's engine
# limits in port_car.check_entry, which retries with plain_rotor before dropping rotors. Only on
# each entry's finest LOD (the exterior, the full entry's mask 4). Calipers, which don't turn,
# are left out.
ROTOR_CARBINS = {"front": "rotorLF_LOD0.carbin", "rear": "rotorLR_LOD0.carbin"}  # port_car.extract_brakes
BRAKE_ROTOR_SECTION = "dsf_brake_rotor"
# Untextured fallback hub-to-outer-radius ratio measured from Forza's Shared.zip/rotor0.xds
# steel quadrant (FH1 0x82da29d0 256x256, FM4 0x828fbe64 512x512; the same Forza asset that
# supplies ROTOR_DISC / ROTOR_HUB and _ROTOR_DISC_FM4 / _ROTOR_HUB_FM4): two-level linear-
# luminance radial split after Xenos PWLGammaToLinear over opaque steel-quadrant texels
# (FH1 41.970 / 63.973 = 0.6561, FM4 83.759 / 127.994 = 0.6544; used only without
# nodamage_LOD0.xds, i.e. --textures none or synthetic rotors, 0 real textured Forza cars).
_ROTOR0_HUB_RATIO_FH1 = 41.970 / 63.973
_ROTOR0_HUB_RATIO_FM4 = 83.759 / 127.994
ROTOR_RING = _ROTOR0_HUB_RATIO_FM4  # FM4 512x512 shared/rotor0.xds steel hub-to-ring ratio
PLAIN_ROTOR_SEGMENTS = 32
# Exact upper triangle count of a 32-segment plain_rotor: 4 disc quads (8) + up to 2 protruding
# hat walls (4) + 2 caps (2).
PLAIN_ROTOR_MAX_TRIANGLES = 14 * PLAIN_ROTOR_SEGMENTS
# Exact half-sheet quad area (0.5 minus one 16-bit UV quantisation step): the 12 FH1 8-tri
# traffic placeholder pyramids cover half the [0, 1]^2 exterior atlas per triangle (area = 0.50),
# whereas every real Forza rotor (1,399 axles) has >= 180 triangles and max UV area <= 0.010985.
_ROTOR_HALF_ATLAS_AREA = 0.5 - 1.0 / 65535.0
_ROTOR_LUMA = np.array([0.2126, 0.7152, 0.0722])
# Confirmed-static/runtime outdoor sun & specular luminance constants (research/paint-re.md
# sections 2 & 7; GPCH 104 TYRE_SPECULAR_POWER = 30.0):
#   DSF ClearDay s_LightDirectionalColour = (3, 2.923, 2.554) -> D_sun = 2.9127284
#   DSF ClearDay s_LightSpecularColour = (40, 39.125, 30.194) -> D_spec = 38.6662068
#   Forza outdoor sun shDirectionalColour luma = 0.60 (FH1 15:00 0.6006, FM4 24 tracks median 0.6000)
_DSF_SUN_LUM = float(np.array([3.0, 2.923, 2.554]) @ _ROTOR_LUMA)
_DSF_SPEC_LUM = float(np.array([40.0, 39.125, 30.194]) @ _ROTOR_LUMA)
_DSF_TYRE_SPEC_POWER = 30.0
_FORZA_SUN_LUM = 0.60
# Normal.xml <rotor><SpecularColor r="1" g="0.95" b="0.8"/> (before CPU sRGB-to-linear upload).
_ROTOR_DEFAULT_SPEC_RGB = (1.0, 0.95, 0.8)
_ROTOR_XML_BLOCK = re.compile(r"<rotor\b[^>]*>(.*?)</rotor>", re.IGNORECASE | re.DOTALL)
_ROTOR_XML_TAG = re.compile(r"<\s*([A-Za-z_]\w*)([^<>]*)/?>")
_ROTOR_XML_ATTR = re.compile(r'([A-Za-z_]\w*)\s*=\s*"([^"]*)"')
_ROTOR_SWATCH_NAMES = tuple(name for name, _, _, _ in ROTOR_TYRE_SWATCHES)
_ROTOR_SWATCH_D = np.array(
    [
        (r / 255.0) / 12.92 if (r / 255.0) <= 0.04045 else ((r / 255.0 + 0.055) / 1.055) ** 2.4
        for _, _, r, _ in ROTOR_TYRE_SWATCHES
    ],
    dtype=np.float64,
)
_ROTOR_SWATCH_G = np.array(
    [
        (g / 255.0) / 12.92 if (g / 255.0) <= 0.04045 else ((g / 255.0 + 0.055) / 1.055) ** 2.4
        for _, _, _, g in ROTOR_TYRE_SWATCHES
    ],
    dtype=np.float64,
)


def _pwl_gamma_to_linear(u8: np.ndarray) -> np.ndarray:
    """Xbox 360 Xenos piecewise-linear gamma decode (PWLGammaToLinear, research/forza-lenses-re.md
    section 1, tools/re/forza_lens.py:56): nodamage_LOD0.xds and shared/rotor0.xds fetch constants
    set sign_x/y/z = 3 (gamma) and sign_w = 0."""
    g = np.clip(u8.astype(np.float64) / 255.0, 0.0, 1.0)
    scale = np.where(
        g >= 192.0 / 255.0,
        8.0 / 1024.0,
        np.where(g >= 96.0 / 255.0, 4.0 / 1024.0, np.where(g >= 64.0 / 255.0, 2.0 / 1024.0, 1.0 / 1024.0)),
    )
    offset = np.where(
        g >= 192.0 / 255.0,
        -1024.0,
        np.where(g >= 96.0 / 255.0, -256.0, np.where(g >= 64.0 / 255.0, -64.0, 0.0)),
    )
    v = g * (255.0 * 1024.0 * scale) + offset
    v = v + np.trunc(v * scale)
    return v / 1023.0


def _srgb_scalar_to_linear(c: float) -> float:
    """CPU sRGB-to-linear transfer Forza applies to float4 ShaderSettings RGB before upload
    (research/forza-lenses-re.md section 7: FH1 0x8244d220, FM4 0x82346b90)."""
    c = max(0.0, c)
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def _rotor_shader_params(car_dir: Path, *, is_fm4: bool) -> tuple[float, float, float, float]:
    """Read unclamped <rotor> PaintScale, SpecularAmount, SpecularPower, and CPU-linearised
    SpecularColor Rec.709 luminance from car ShaderSettings.xml over Normal.xml defaults."""
    paint_scale = 1.0 if is_fm4 else 0.6
    spec_amount = 0.9 if is_fm4 else 2.0
    spec_power = 10.0
    spec_rgb = _ROTOR_DEFAULT_SPEC_RGB
    for name in ("ShaderSettings.xml", "shadersettings.xml"):
        path = car_dir / name
        if path.is_file():
            text = re.sub(r"<!--.*?-->", "", path.read_text(encoding="latin-1", errors="replace"), flags=re.DOTALL)
            for block in _ROTOR_XML_BLOCK.finditer(text):
                for tag_m in _ROTOR_XML_TAG.finditer(block.group(1)):
                    tag = tag_m.group(1).lower()
                    attrs = {k.lower(): v for k, v in _ROTOR_XML_ATTR.findall(tag_m.group(2))}
                    if tag == "paintscale" and "value" in attrs:
                        with contextlib.suppress(ValueError):
                            paint_scale = max(0.0, float(attrs["value"]))
                    elif tag == "specularamount" and "value" in attrs:
                        with contextlib.suppress(ValueError):
                            spec_amount = max(0.0, float(attrs["value"]))
                    elif tag == "specularpower" and "value" in attrs:
                        with contextlib.suppress(ValueError):
                            spec_power = max(0.0, float(attrs["value"]))
                    elif tag == "specularcolor" and {"r", "g", "b"} <= attrs.keys():
                        with contextlib.suppress(ValueError):
                            spec_rgb = (float(attrs["r"]), float(attrs["g"]), float(attrs["b"]))
            break
    spec_lin = np.array([_srgb_scalar_to_linear(c) for c in spec_rgb], dtype=np.float64)
    spec_col_lum = float(spec_lin @ _ROTOR_LUMA)
    return paint_scale, spec_amount, spec_power, spec_col_lum


def _rotor_radial_quantisation(rotor) -> float:
    """Upper bound on one 16-bit carbin radial position quantisation step in the rotor's (y, z)
    plane, derived from each section's decoded vertex pool (`carbin._decode_pool` scale and pool
    extrema: (tmax - tmin) / span * max(|s|) / 32767) with a fallback to the section's int16
    bounding box `(target_max - target_min) / 65535` for synthetic sections."""
    q_max = 0.0
    for s in rotor:
        used_pool = False
        for pool in (s.lod0_vertices, s.lod_vertices):
            step = getattr(pool, "position_step", None)
            if step is not None:
                q_max = max(q_max, math.hypot(step[1], step[2]))
                used_pool = True
        if not used_pool:
            q_max = max(
                q_max,
                math.hypot(
                    (s.target_max[1] - s.target_min[1]) / 65535.0, (s.target_max[2] - s.target_min[2]) / 65535.0
                ),
            )
    return q_max


_ROTOR_TRIS_CACHE: dict[tuple[int, ...], tuple[tuple, tuple[list, list[str], list]]] = {}


def _rotor_triangles_and_uvs(rotor) -> tuple[list, list[str], list]:
    """Drawn triangles ((3 positions, 3 normals)), their Forza techniques, and decompressed UV0s."""
    from dsfforza.formats.carbin import pool_arrays, sub_tri_array

    secs = tuple(rotor)
    key = tuple(id(s) for s in secs)
    hit = _ROTOR_TRIS_CACHE.get(key)
    if hit is not None and all(r() is s for r, s in zip(hit[0], secs, strict=True)):
        return hit[1]

    out = []
    materials = []
    uvs = []
    for section in secs:
        for sub in section.subsections:
            if "shadow" in sub.material.lower() or "blur" in sub.material.lower():
                continue
            t_arr = sub_tri_array(sub)
            if not len(t_arr):
                continue
            pos, nrm, uv0, *_ = pool_arrays(section.vertices_for(sub))
            u0, us, v0, vs = sub.uv_transform[:4]
            uv_scaled = np.empty_like(uv0)
            uv_scaled[:, 0] = uv0[:, 0] * us + u0
            uv_scaled[:, 1] = uv0[:, 1] * vs + v0
            materials.extend([sub.material] * len(t_arr))
            pos_l = pos[t_arr].tolist()
            nrm_l = nrm[t_arr].tolist()
            uv_l = uv_scaled[t_arr].tolist()
            for p, n, uv in zip(pos_l, nrm_l, uv_l, strict=True):
                out.append(
                    (
                        [(p[0][0], p[0][1], p[0][2]), (p[1][0], p[1][1], p[1][2]), (p[2][0], p[2][1], p[2][2])],
                        [(n[0][0], n[0][1], n[0][2]), (n[1][0], n[1][1], n[1][2]), (n[2][0], n[2][1], n[2][2])],
                    )
                )
                uvs.append(((uv[0][0], uv[0][1]), (uv[1][0], uv[1][1]), (uv[2][0], uv[2][1])))
    res = (out, materials, uvs)
    if len(_ROTOR_TRIS_CACHE) >= 32:
        _ROTOR_TRIS_CACHE.clear()
    _ROTOR_TRIS_CACHE[key] = (tuple(weakref.ref(s) for s in secs), res)
    return res


def _rotor_triangles(rotor) -> tuple[list, list[str]]:
    """Drawn triangles (3 positions, 3 normals) in the hub frame and their Forza techniques."""
    out, materials, _ = _rotor_triangles_and_uvs(rotor)
    return out, materials


def _pick_rotor_swatch(linear_luma: float, g_target_lin: float) -> str:
    """Closest mip0..mip3-clean GLOBAL_Tyre swatch to Forza's linear diffuse luminance,
    breaking equal-diffuse ties by closest gloss to Forza's specular flux."""
    d_err = np.abs(_ROTOR_SWATCH_D - linear_luma)
    cand = np.flatnonzero(d_err <= d_err.min() + 1e-9)
    best = int(cand[np.argmin(np.abs(_ROTOR_SWATCH_G[cand] - g_target_lin))])
    return _ROTOR_SWATCH_NAMES[best]


def _uv_charts(positions: list, uvs: list) -> list[list[int]]:
    """Partition triangle indices into Forza's authored UV charts: components connected by shared
    (3D position, UV0) vertex pairs."""
    n = len(positions)
    parent = list(range(n))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    vmap: dict = {}
    for k, (ps, us) in enumerate(zip(positions, uvs, strict=True)):
        for p, u in zip(ps, us, strict=True):
            key = (p, u)
            prev = vmap.get(key)
            if prev is None:
                vmap[key] = k
            else:
                ra, rb = find(prev), find(k)
                if ra != rb:
                    parent[ra] = rb
    groups: dict[int, list[int]] = {}
    for k in range(n):
        groups.setdefault(find(k), []).append(k)
    return list(groups.values())


def _radial_two_level_split(
    idxs: list[int],
    tri_r: np.ndarray,
    tri_lf: np.ndarray,
    tri_area: np.ndarray,
    q_rad: float,
) -> tuple[list[int], list[int], float] | None:
    """Two-level least-squares radial partition of `idxs` in linear luminance `tri_lf` (separating
    distinct radii past one carbin int16 radial quantisation step `q_rad`). Returns None when all
    triangles share one radius or identical luminance."""
    r, y, w = tri_r[idxs], tri_lf[idxs], tri_area[idxs]
    w_tot = float(w.sum())
    if w_tot <= 0.0 or float(y.max() - y.min()) <= 0.0:
        return None
    order = np.argsort(r)
    rs, ys, ws = r[order], y[order], w[order]
    cw = np.cumsum(ws)
    cy = np.cumsum(ws * ys)
    valid = np.flatnonzero((rs[:-1] < rs[1:] - q_rad) & (cw[:-1] > 0.0) & (cw[:-1] < w_tot))
    if not len(valid):
        return None
    w0 = cw[valid]
    w1 = w_tot - w0
    m0 = cy[valid] / w0
    m1 = (cy[-1] - cy[valid]) / w1
    bcv = (w0 * w1 / (w_tot * w_tot)) * (m0 - m1) ** 2
    best = int(np.argmax(bcv))
    if float(bcv[best]) <= 0.0:
        return None
    cut = int(valid[best]) + 1
    r_cut = 0.5 * (float(rs[cut - 1]) + float(rs[cut]))
    return [idxs[int(i)] for i in order[:cut]], [idxs[int(i)] for i in order[cut:]], r_cut


def _is_rotor_placeholder(triangles: list, uvs: list) -> bool:
    """Turn 10's 8-triangle exporter placeholder pyramid spanning the full [0, 1]^2 UV square
    (12 FH1 traffic cars, 24 axles: identical to the traffic caliper pyramids rejected by
    calipers._has_geometry; all 1,399 real Forza rotors have >= 180 triangles and max triangle
    UV area <= 0.010985)."""
    if len(triangles) != 8 or len(uvs) != 8:
        return False
    uv_arr = np.asarray(uvs, dtype=np.float64)
    eps = 1.0 / 65535.0
    if not (np.all(uv_arr.min(axis=(0, 1)) <= eps) and np.all(uv_arr.max(axis=(0, 1)) >= 1.0 - eps)):
        return False
    du1 = uv_arr[:, 1, 0] - uv_arr[:, 0, 0]
    dv1 = uv_arr[:, 1, 1] - uv_arr[:, 0, 1]
    du2 = uv_arr[:, 2, 0] - uv_arr[:, 0, 0]
    dv2 = uv_arr[:, 2, 1] - uv_arr[:, 0, 1]
    return float((0.5 * np.abs(du1 * dv2 - du2 * dv1)).max()) >= _ROTOR_HALF_ATLAS_AREA


def _sample_rotor_texture(
    triangles: list,
    uvs: list,
    car_dir: Path | None,
    version: int,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, float] | None:
    """Sample Forza's nodamage_LOD0.xds (FH1 0x82da3394, FM4 0x828fc82c) through Xenos
    piecewise-linear gamma (`sign_xyz = 3`) and the `rotor` pixel shader (FH1 0xe10c8, FM4
    0x41178). Returns (tri_lf, tri_r, tri_area, tri_area_yz, g_rotor) or None when no valid car
    rotor texture is present."""
    if car_dir is None or not uvs:
        return None
    from dsfforza.convert import forza_materials as fm

    try:
        tex_path = fm.texture_path(Path(car_dir), fm.NODAMAGE, lod0=True)
    except FileNotFoundError:
        return None
    if not tex_path.is_file() or tex_path.name.lower() != "nodamage_lod0.xds":
        return None
    uv_arr = np.asarray(uvs, dtype=np.float64)
    # Reject unmapped full-atlas meshes whose triangles cover half the unit exterior sheet
    # (area >= 0.5 - 1/65535); all 1,399 real Forza rotors have max area <= 0.010985.
    du1 = uv_arr[:, 1, 0] - uv_arr[:, 0, 0]
    dv1 = uv_arr[:, 1, 1] - uv_arr[:, 0, 1]
    du2 = uv_arr[:, 2, 0] - uv_arr[:, 0, 0]
    dv2 = uv_arr[:, 2, 1] - uv_arr[:, 0, 1]
    if float((0.5 * np.abs(du1 * dv2 - du2 * dv1)).max()) >= _ROTOR_HALF_ATLAS_AREA:
        return None
    try:
        width, height, rgba = fm._decoded(tex_path)
    except (OSError, ValueError):
        return None
    img = np.frombuffer(rgba, dtype=np.uint8).reshape(height, width, 4)
    is_fm4 = version == 2  # carbin.SECTION_VERSIONS: 2 = FM4, 3 = FH1
    paint_scale, spec_amount, spec_power, spec_col_lum = _rotor_shader_params(Path(car_dir), is_fm4=is_fm4)
    # Hemispherical specular-to-sun-diffuse flux transfer from Forza `rotor` PS to DSF GLOBAL_Tyre
    # (GPCH 104 ClearDay D_sun / D_spec and TYRE_SPECULAR_POWER = 30.0).
    # FH1 0xe10c8 multiplies specular by c42.w (shDirectionalColourAndLum.w), which FH1 CPU computes
    # with Rec. 601 (0.299, 0.587, 0.114) at 0x82001110 (vmsum3fp128 @ 0x824363d0, upload @
    # 0x82436424): c42.w / Rec.709 sun luma cancels exactly for neutral light and within ~0.18% for
    # coloured 15:00 sunlight (0.601736 vs 0.600639, zero swatch changes). FM4 0x41178 omits c42.w,
    # so divide by FORZA_SUN_LUM = 0.60 (research/paint-re.md section 7).
    forza_spec_rel = (spec_amount / _FORZA_SUN_LUM if is_fm4 else spec_amount) * spec_col_lum / (spec_power + 1.0)
    g_rotor = forza_spec_rel * (_DSF_SUN_LUM / _DSF_SPEC_LUM) * (_DSF_TYRE_SPEC_POWER + 1.0)
    # Four interior barycentric samples per triangle: centroid + 3 half-to-vertex midpoints.
    bary = np.array([[1 / 3, 1 / 3, 1 / 3], [0.5, 0.25, 0.25], [0.25, 0.5, 0.25], [0.25, 0.25, 0.5]])
    samples = np.einsum("kc,ncd->nkd", bary, uv_arr)
    xs = np.clip(((samples[..., 0] % 1.0) * width).astype(np.int64), 0, width - 1)
    ys = np.clip(((samples[..., 1] % 1.0) * height).astype(np.int64), 0, height - 1)
    px = img[ys, xs, :3]
    lin_rgb = _pwl_gamma_to_linear(px).mean(axis=1) * paint_scale
    tri_lf = np.maximum(lin_rgb @ _ROTOR_LUMA, 0.0)
    pos_arr = np.asarray([ps for ps, _ in triangles], dtype=np.float64)
    e1 = pos_arr[:, 1] - pos_arr[:, 0]
    e2 = pos_arr[:, 2] - pos_arr[:, 0]
    tri_area = 0.5 * np.linalg.norm(np.cross(e1, e2), axis=1)
    # Projected area onto the (y, z) disc plane (Area_3D * |n_x|): natural 2D measure r dr dtheta
    # for a radial step function L(r), giving zero weight to cylindrical rim/barrel walls.
    tri_area_yz = 0.5 * np.abs(e1[:, 1] * e2[:, 2] - e1[:, 2] * e2[:, 1])
    cen = pos_arr.mean(axis=1)
    tri_r = np.hypot(cen[:, 1], cen[:, 2])
    return tri_lf, tri_r, tri_area, tri_area_yz, g_rotor


def _textured_roles(
    triangles: list,
    materials: list[str],
    uvs: list,
    tex: tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, float],
    q_rad: float,
) -> list[str]:
    """Derive GLOBAL_Tyre swatch roles per (Forza subsection, UV chart). All drawn race rotor
    subsections use the `rotor` shader's specular flux (FH1 0x82da03d0, FM4 0x828f9c30). When an
    entire non-drum rotor sits on one single UV chart (planar-projected hub+disc), split radially
    by two-level least-squares linear luminance over disc-plane projected area if the two halves
    map to distinct swatches."""
    tri_lf, tri_r, tri_area, tri_area_yz, g_rotor = tex

    def part_swatch(idxs: list[int]) -> str:
        w = tri_area[idxs]
        lf_mean = float(np.average(tri_lf[idxs], weights=w)) if w.sum() > 0.0 else float(tri_lf[idxs].mean())
        return _pick_rotor_swatch(lf_mean, g_rotor)

    by_mat: dict[str, list[int]] = {}
    for k, m in enumerate(materials):
        by_mat.setdefault(m, []).append(k)
    charts_all: list[tuple[str, list[int]]] = []
    for m, idxs in by_mat.items():
        for chart in _uv_charts([triangles[k][0] for k in idxs], [uvs[k] for k in idxs]):
            charts_all.append((m, [idxs[i] for i in chart]))

    roles = [ROTOR_DISC] * len(triangles)
    if len(charts_all) == 1 and charts_all[0][0].lower() != "drum":
        c_idxs = charts_all[0][1]
        radial_w = tri_area_yz if float(tri_area_yz[c_idxs].sum()) > 0.0 else tri_area
        split = _radial_two_level_split(c_idxs, tri_r, tri_lf, radial_w, q_rad)
        if split is not None:
            s0, s1 = part_swatch(split[0]), part_swatch(split[1])
            if s0 != s1:
                for k in split[0]:
                    roles[k] = s0
                for k in split[1]:
                    roles[k] = s1
                return roles
    for _, c_idxs in charts_all:
        swatch = part_swatch(c_idxs)
        for k in c_idxs:
            roles[k] = swatch
    return roles


def _radius(p):
    return math.hypot(p[1], p[2])


def _rotor_mat_group(material: str) -> str:
    m = material.lower().rstrip("_")
    if m.endswith("_noocclude"):
        m = m[:-10].rstrip("_")
    return m


def _is_hub_material(material: str) -> bool:
    return _rotor_mat_group(material) in {"hub", "badge"}


def _rotor_joint(triangles, materials) -> float | None:
    """Outer radius of the hub where it joins the disc (research/wheels.md, #524).

    Check the two techniques against the mesh. Separate vertex pools and UV seams can
    duplicate vertices, so match exact decoded positions. All 459 qualifying axles also
    have a closed loop of shared edges in the 721-car survey.
    """
    if set(materials) not in ({"hub", "brake"}, {"hub", "rotor"}):
        return None
    hub, disc = set(), set()
    for (ps, _), material in zip(triangles, materials, strict=True):
        (hub if material == "hub" else disc).update(ps)
    joint = hub & disc
    if not joint or not hub - joint or not disc - joint:
        return None
    # The joint surrounds the spin axis iff its points lie in no closed half-plane
    # through the axis, i.e. no angular gap of half a turn or more.
    angles = sorted(math.atan2(z, y) for _, y, z in joint)
    if any(b - a >= math.pi for a, b in zip(angles, [*angles[1:], angles[0] + math.tau], strict=True)):
        return None
    inner, outer = min(map(_radius, joint)), max(map(_radius, joint))
    if max(map(_radius, hub - joint)) >= inner or max(map(_radius, disc)) <= outer:
        return None
    # The hat projects outboard (-x). A disc may have a centre vertex on its back
    # cap, but nothing inside the joint in front of or alongside the hub.
    if min(hub)[0] >= min(disc)[0]:
        return None
    back = max(hub)[0]
    if any(_radius(p) <= outer and p[0] <= back for p in disc - joint):
        return None
    return outer


def _rotor_hub_boundary(triangles, materials, q_rad: float = 0.0) -> float | None:
    """Outer radius of Forza's `hub` subsection when it forms a full inner hat inside the disc:
    either meeting along a closed seam (_rotor_joint, 459 axles) or a multi-material (`hub` +
    `brake`/`rotor`, including `_noocclude`/trailing-`_` variants and optional inner `badge` on the
    hub) axle whose `hub` surrounds the spin axis strictly inside the disc's outer radius beyond
    one carbin int16 radial quantisation step `q_rad` (422 axles: 411 plain two-material + 11 with
    `badge`/`_noocclude`/`_`; rejects LOT_Elise111S_05 front where `hub` reaches the outer rim
    within 3.54 um <= q_rad = 6.63 um)."""
    joint = _rotor_joint(triangles, materials)
    if joint is not None:
        return joint
    groups = [_rotor_mat_group(m) for m in materials]
    if set(groups) - {"badge"} not in ({"hub", "brake"}, {"hub", "rotor"}):
        return None
    hub = [p for (ps, _), g in zip(triangles, groups, strict=True) if g == "hub" for p in ps]
    badge = [p for (ps, _), g in zip(triangles, groups, strict=True) if g == "badge" for p in ps]
    disc = [p for (ps, _), g in zip(triangles, groups, strict=True) if g not in {"hub", "badge"} for p in ps]
    if not hub or not disc:
        return None
    r_hub = max(map(_radius, hub))
    r_disc = max(map(_radius, disc))
    if r_hub <= 0.0 or r_disc - r_hub <= q_rad:
        return None
    if badge and max(map(_radius, badge)) > r_hub + q_rad:
        return None
    angles = sorted(math.atan2(p[2], p[1]) for p in hub if _radius(p) > q_rad)
    if not angles or any(b - a >= math.pi for a, b in zip(angles, [*angles[1:], angles[0] + math.tau], strict=True)):
        return None
    return r_hub


def _rotor0_roles(
    triangles,
    *,
    ring_ratio: float = ROTOR_RING,
    disc_role: str = ROTOR_DISC,
    hub_role: str = ROTOR_HUB,
) -> list[str]:
    """Untextured fallback split using Forza's Shared.zip/rotor0.xds steel-quadrant hub ratio."""
    outer = max(_radius(p) for ps, _ in triangles for p in ps)
    return [disc_role if _radius(_centroid(ps)) >= ring_ratio * outer else hub_role for ps, _ in triangles]


def plain_rotor(
    triangles,
    roles,
    joint,
    *,
    disc_role: str | None = None,
    hub_role: str | None = None,
    uniform_role: str | None = None,
    hub_mask: list[bool] | None = None,
    ring_ratio: float = ROTOR_RING,
) -> tuple[list, list[str]]:
    """A plain stand-in of the rotor's size: the friction ring (both faces, its rim and its inner
    edge) over the ring triangles' axial extent, and a hat (a cylinder and its face) over the
    rest's, PLAIN_ROTOR_SEGMENTS round. With `uniform_role` (a uniform drum brake with no radial
    hub/disc step), builds a single closed cylinder of the rotor's full radius and thickness.
    Returns triangles and their roles."""
    pts = [p for ps, _ in triangles for p in ps]
    r1 = max(map(_radius, pts))
    d_role = disc_role or ROTOR_DISC
    h_role = hub_role or ROTOR_HUB
    n = PLAIN_ROTOR_SEGMENTS
    ang = [2 * math.pi * k / n for k in range(n + 1)]
    out = []
    generated = []

    def tri(a, b, c, normal):
        u = [b[k] - a[k] for k in range(3)]
        v = [c[k] - a[k] for k in range(3)]
        if (
            math.dist(
                (0.0, 0.0, 0.0), (u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0])
            )
            > 1e-12
        ):
            out.append(([a, b, c], [normal] * 3))  # no flat ones (a ring of no thickness has no rim)

    def quad(a, b, c, d, normal):
        tri(a, b, c, normal)
        tri(a, c, d, normal)

    def at(x, r, t):
        return (x, r * math.cos(t), r * math.sin(t))

    if uniform_role is not None:
        x0, x1 = min(p[0] for p in pts), max(p[0] for p in pts)
        for k in range(n):
            t0, t1 = ang[k], ang[k + 1]
            tm = (t0 + t1) / 2
            radial = (0.0, math.cos(tm), math.sin(tm))
            for x, nx in ((x0, -1.0), (x1, 1.0)):
                tri(at(x, 0.0, t0), at(x, r1, t0), at(x, r1, t1), (nx, 0.0, 0.0))
            quad(at(x0, r1, t0), at(x1, r1, t0), at(x1, r1, t1), at(x0, r1, t1), radial)
        return out, [uniform_role] * len(out)

    if hub_mask is not None:
        ring = [p for (ps, _), is_h in zip(triangles, hub_mask, strict=True) if not is_h for p in ps]
        hat = [p for (ps, _), is_h in zip(triangles, hub_mask, strict=True) if is_h for p in ps] or ring
    else:
        ring = [p for (ps, _), role in zip(triangles, roles, strict=True) if role == d_role for p in ps]
        hat = [p for (ps, _), role in zip(triangles, roles, strict=True) if role == h_role for p in ps] or ring
    r0 = joint if joint is not None else ring_ratio * r1
    rx = (
        (min(p[0] for p in ring), max(p[0] for p in ring)) if ring else (min(p[0] for p in pts), max(p[0] for p in pts))
    )
    hx = (min(p[0] for p in hat), max(p[0] for p in hat))
    # Hat and disc always meet cleanly at r0 (no floating gap between hat and friction ring).
    # Protruding sides emit cylinder walls strictly outside [rx[0], rx[1]] (both outboard and
    # inboard when a hat protrudes past both disc faces, e.g. AST_Rapide_10, BMW_M5_12); recessed
    # or flush hats (hx[0] >= rx[0] and hx[1] <= rx[1], e.g. SAL_S5SRaptor_10) sit inside the
    # disc's own inner bore wall with no overlapping cylindrical wall and close the bore with
    # cap(s) only.
    rh = r0
    protrudes_out = hx[0] < rx[0]
    protrudes_in = hx[1] > rx[1]
    for k in range(n):
        t0, t1 = ang[k], ang[k + 1]
        tm = (t0 + t1) / 2
        radial = (0.0, math.cos(tm), math.sin(tm))
        for x, nx in ((rx[0], -1.0), (rx[1], 1.0)):  # the ring's two faces
            quad(at(x, r0, t0), at(x, r1, t0), at(x, r1, t1), at(x, r0, t1), (nx, 0.0, 0.0))
        quad(at(rx[0], r1, t0), at(rx[1], r1, t0), at(rx[1], r1, t1), at(rx[0], r1, t1), radial)  # rim
        inward = (0.0, -radial[1], -radial[2])
        quad(at(rx[0], r0, t0), at(rx[1], r0, t0), at(rx[1], r0, t1), at(rx[0], r0, t1), inward)
        generated.extend([d_role] * (len(out) - len(generated)))
        if protrudes_out:
            quad(at(rx[0], rh, t0), at(hx[0], rh, t0), at(hx[0], rh, t1), at(rx[0], rh, t1), radial)
            tri(at(hx[0], 0.0, t0), at(hx[0], rh, t0), at(hx[0], rh, t1), (-1.0, 0.0, 0.0))
        if protrudes_in:
            quad(at(rx[1], rh, t0), at(hx[1], rh, t0), at(hx[1], rh, t1), at(rx[1], rh, t1), radial)
            tri(at(hx[1], 0.0, t0), at(hx[1], rh, t0), at(hx[1], rh, t1), (1.0, 0.0, 0.0))
        if not protrudes_out and not protrudes_in:
            out_nx = 1.0 if hx[0] == hx[1] == rx[1] and rx[1] > rx[0] else -1.0
            tri(at(hx[0], 0.0, t0), at(hx[0], rh, t0), at(hx[0], rh, t1), (out_nx, 0.0, 0.0))
            if hx[1] > hx[0]:
                tri(at(hx[1], 0.0, t0), at(hx[1], rh, t0), at(hx[1], rh, t1), (1.0, 0.0, 0.0))
        generated.extend([h_role] * (len(out) - len(generated)))
    return (
        out,
        generated
        if (joint is not None or disc_role is not None)
        else _rotor0_roles(out, ring_ratio=ring_ratio, disc_role=d_role, hub_role=h_role),
    )


def _winding(triangles) -> bool:
    """Whether most of `triangles` wind counter-clockwise about their vertex normals."""
    votes = 0
    for ps, ns in triangles:
        a, b, c = ps
        u = (b[0] - a[0], b[1] - a[1], b[2] - a[2])
        v = (c[0] - a[0], c[1] - a[1], c[2] - a[2])
        cross = (u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0])
        n = [sum(n[k] for n in ns) for k in range(3)]
        votes += 1 if sum(cross[k] * n[k] for k in range(3)) > 0 else -1
    return votes >= 0


def _centroid(ps):
    return tuple(sum(p[k] for p in ps) / 3 for k in range(3))


def _plain_rotor_from_texture(triangles, materials, joint, tex, q_rad: float) -> tuple[list, list[str]]:
    """Build plain_rotor with boundary and swatches derived from Forza's `hub`/`disc` geometry or
    nodamage_LOD0.xds radial brightness step over disc-plane projected area (uniform drum for
    `drum` or single-swatch rotors)."""
    tri_lf, tri_r, tri_area, tri_area_yz, g_rotor = tex

    def part_swatch(idxs: list[int]) -> str:
        w = tri_area[idxs]
        lf = float(np.average(tri_lf[idxs], weights=w)) if w.sum() > 0.0 else float(tri_lf[idxs].mean())
        return _pick_rotor_swatch(lf, g_rotor)

    if joint is not None:
        hub_mask = [_is_hub_material(m) for m in materials]
        hub_i = [k for k, h in enumerate(hub_mask) if h]
        disc_i = [k for k, h in enumerate(hub_mask) if not h]
        h_role = part_swatch(hub_i)
        d_role = part_swatch(disc_i)
        roles = [h_role if h else d_role for h in hub_mask]
        return plain_rotor(triangles, roles, joint, disc_role=d_role, hub_role=h_role, hub_mask=hub_mask)
    all_i = list(range(len(triangles)))
    if {m.lower() for m in materials} == {"drum"}:
        u_role = part_swatch(all_i)
        return plain_rotor(triangles, [u_role] * len(triangles), None, uniform_role=u_role)
    radial_w = tri_area_yz if float(tri_area_yz.sum()) > 0.0 else tri_area
    split = _radial_two_level_split(all_i, tri_r, tri_lf, radial_w, q_rad)
    if split is not None:
        inner_i, outer_i, r_cut = split
        h_role = part_swatch(inner_i)
        d_role = part_swatch(outer_i)
        if h_role != d_role:
            inner_set = set(inner_i)
            roles = [d_role] * len(triangles)
            for k in inner_i:
                roles[k] = h_role
            return plain_rotor(
                triangles,
                roles,
                r_cut,
                disc_role=d_role,
                hub_role=h_role,
                hub_mask=[k in inner_set for k in range(len(triangles))],
            )
    u_role = part_swatch(all_i)
    return plain_rotor(triangles, [u_role] * len(triangles), None, uniform_role=u_role)


def _untextured_rotor(triangles, materials, joint, version: int, *, plain: bool) -> tuple[list, list[str]]:
    """Untextured fallback (--textures none or synthetic rotors without nodamage_LOD0.xds):
    swatches and single-material hub-to-ring split from Forza's Shared.zip/rotor0.xds steel
    quadrant, uniform hub swatch for `drum` brakes, and exact `_rotor_hub_boundary` when known."""
    fb_disc, fb_hub = (_ROTOR_DISC_FM4, _ROTOR_HUB_FM4) if version == 2 else (ROTOR_DISC, ROTOR_HUB)
    ratio = _ROTOR0_HUB_RATIO_FM4 if version == 2 else _ROTOR0_HUB_RATIO_FH1
    if {m.lower() for m in materials} == {"drum"}:
        roles = [fb_hub] * len(triangles)
        return plain_rotor(triangles, roles, None, uniform_role=fb_hub) if plain else (triangles, roles)
    if joint is not None:
        hub_mask = [_is_hub_material(m) for m in materials]
        roles = [fb_hub if h else fb_disc for h in hub_mask]
        return (
            plain_rotor(triangles, roles, joint, disc_role=fb_disc, hub_role=fb_hub, hub_mask=hub_mask)
            if plain
            else (triangles, roles)
        )
    roles = _rotor0_roles(triangles, ring_ratio=ratio, disc_role=fb_disc, hub_role=fb_hub)
    if plain:
        return plain_rotor(triangles, roles, None, disc_role=fb_disc, hub_role=fb_hub, ring_ratio=ratio)
    return triangles, roles


_ROTOR_LAYOUT_CACHE: dict[tuple, tuple[tuple, tuple | None]] = {}


def _rotor_layout(rotor, car_dir: Path | None, *, plain: bool):
    from dsfforza.convert import forza_materials as fm

    secs = tuple(rotor)
    cacheable = car_dir is None or getattr(fm._decoded, "__module__", None) == fm.__name__
    key = (
        tuple(id(s) for s in secs),
        tuple(s.version for s in secs),
        str(car_dir) if car_dir is not None else None,
        bool(plain),
    )
    if cacheable:
        hit = _ROTOR_LAYOUT_CACHE.get(key)
        if hit is not None and all(r() is s for r, s in zip(hit[0], secs, strict=True)):
            return hit[1]
    triangles, materials, uvs = _rotor_triangles_and_uvs(rotor)
    if not triangles or _is_rotor_placeholder(triangles, uvs):
        layout = None
    else:
        q_rad = _rotor_radial_quantisation(rotor)
        joint = _rotor_hub_boundary(triangles, materials, q_rad)
        version = rotor[0].version
        tex = _sample_rotor_texture(triangles, uvs, car_dir, version)
        if plain:  # wound like the carbin's own triangles
            front = _winding(triangles)
            if tex is not None:
                triangles, roles = _plain_rotor_from_texture(triangles, materials, joint, tex, q_rad)
            else:
                triangles, roles = _untextured_rotor(triangles, materials, joint, version, plain=True)
            triangles = [(ps if _winding([(ps, ns)]) == front else [ps[0], ps[2], ps[1]], ns) for ps, ns in triangles]
        elif tex is not None:
            roles = _textured_roles(triangles, materials, uvs, tex, q_rad)
        else:
            triangles, roles = _untextured_rotor(triangles, materials, joint, version, plain=False)
        raw_verts: list[tuple[float, float, float, float, float, float]] = []
        remap: dict = {}
        indices: dict[str, list[int]] = {}
        for (ps, ns), role in zip(triangles, roles, strict=True):
            out = indices.setdefault(role, [])
            for (x, y, z), (nx, ny, nz) in zip(ps, ns):
                vkey = (x, y, z, nx, ny, nz)
                idx = remap.get(vkey)
                if idx is None:
                    idx = len(raw_verts)
                    remap[vkey] = idx
                    raw_verts.append(vkey)
                out.append(idx)
        layout = (raw_verts, sorted(indices.items()), version)
    if cacheable:
        if len(_ROTOR_LAYOUT_CACHE) >= 32:
            _ROTOR_LAYOUT_CACHE.clear()
        _ROTOR_LAYOUT_CACHE[key] = (tuple(weakref.ref(s) for s in secs), layout)
    return layout


def brake_rotor_section(
    rotor,
    lod: int,
    fit=(1.0, 1.0),
    *,
    car_dir: Path | None = None,
    plain: bool = False,
) -> carbin.Section | None:
    """The rotor carbin's sections as one wheel section at Forza `lod`, its vertices placed so
    that wheel_point(p, fit) lands them at Forza's own size: the wheel part's fit scales the
    wheel model, not the rotor. With `car_dir`, swatches and radial splits derive from the car's
    nodamage_LOD0.xds and Forza's `rotor` shader; without it, fallback swatches and hub ratio
    come from Xenos-decoded shared/rotor0.xds (FH1 R 128/21 at 0.6561, FM4 R 161/28 at 0.6544).
    Turn 10's 8-triangle unit-square traffic placeholder pyramids return None. Full source
    geometry is kept unless `plain=True` (engine-limit fallback in port_car.build_car). The
    section's `plain` says which. None without triangles."""
    layout = _rotor_layout(rotor, car_dir, plain=plain)
    if layout is None:
        return None
    raw_verts, sorted_indices, version = layout
    ax, rad = fit[0], fit[1]
    cx, cy, cz = fit[2:5] if len(fit) >= 5 else (0.0, 0.0, 0.0)
    z_uv = (0.0, 0.0)
    Vertex = carbin.Vertex
    verts = [
        Vertex((cx + (x - cx) / ax, cy + y / rad, cz + z / rad), z_uv, z_uv, (nx * ax, ny * rad, nz * rad))
        for x, y, z, nx, ny, nz in raw_verts
    ]
    identity = (0.0, 1.0, 0.0, 1.0, 0.0, 1.0, 0.0, 1.0)
    subs = [carbin.SubSection(role, lod, 4, identity, list(idx)) for role, idx in sorted_indices]
    lo = tuple(min(v.position[k] for v in verts) for k in range(3))
    hi = tuple(max(v.position[k] for v in verts) for k in range(3))
    section = carbin.Section(BRAKE_ROTOR_SECTION, (0.0, 0.0, 0.0), lo, hi, verts, verts, subs, version)
    section.plain = plain
    return section


def is_rotor(sub) -> bool:
    """A subsection of brake_rotor_section's rotor."""
    return sub.material.startswith("dsf_rotor_") and sub.material in WHEEL_UV


# Baked sky term (s0.w) of the wheel model. Forza's wheel vertices carry no AO byte
# (all 0 on the 40 testdrive cars), so vertex_sky gave every wheel vertex
# DEFAULT_AO x the hemisphere factor of its wheel-local normal: about 0.42 on the rim
# face, the back of the spokes and the inside of the barrel alike. Vanilla wheels bake
# their own occlusion (wheel parts of the 140 four-wheeled vanilla vehicles, exterior
# entry, median of per-vehicle medians): outward faces 0.64, inward faces 0.02, the
# barrel's inside 0.15, the tread 0.29, with no up/down term (the wheel turns). With
# the flat 0.42 the inside of a wheel lit like its face: the 205 T16's white rim read
# as a plain disc, its holes showing the white barrel behind (research/wheels.md,
# "Wheel shading"). Each escaping ray points above the horizon for half a
# revolution. Its upper half-turn is then clipped against the body at each hub
# sharing the part (research/wheels.md, "Wheel sky term", #525).
WHEEL_SKY_OPEN = 0.5
# The isolated wheel has no arch. tools/re/sky_bake.py varies this diagnostic
# weight for exits through the sides of the voxel box. Ports test ALL exits.
WHEEL_SKY_SIDE = 1.0
WHEEL_AO_RAYS = 24
WHEEL_AO_VOXEL = 0.003  # metres
WHEEL_AO_SKIP = 3  # voxels
WHEEL_AO_BLOCK = 16  # ray steps at a time


def _hemisphere(count: int):
    """Cosine-weighted unit vectors about +z (Hammersley points)."""
    import numpy as np

    k = np.arange(count)
    u = (k + 0.5) / count
    v = np.array([int(f"{n:016b}"[::-1], 2) / 65536.0 for n in k])
    r, phi = np.sqrt(u), 2 * np.pi * v
    return np.stack([r * np.cos(phi), r * np.sin(phi), np.sqrt(1 - u)], 1)


_VOXEL_UV_CACHE: dict[int, tuple] = {}
_VOXEL_UV_CACHE_MAX = 64


def _voxel_uv(n: int):
    hit = _VOXEL_UV_CACHE.get(n)
    if hit is None:
        import numpy as np

        i, j = np.mgrid[0 : n + 1, 0 : n + 1]
        keep = i + j <= n
        hit = ((i[keep] / n)[None, :], (j[keep] / n)[None, :])
        if len(_VOXEL_UV_CACHE) >= _VOXEL_UV_CACHE_MAX:
            _VOXEL_UV_CACHE.clear()
        _VOXEL_UV_CACHE[n] = hit
    return hit


def wheel_sky(points, normals, triangles, *, arches=()) -> list[float]:
    """s0.w for wheel vertices (DSF wheel frame: outboard +x): WHEEL_SKY_OPEN x the
    unoccluded share of each vertex's hemisphere, the wheel's own `triangles`
    ((n, 3, 3) positions) as occluders and the inboard half-space closed.
    Each arch is the body in one hub frame. Average the clear upper arc
    of each surviving ray over all instances of this part."""
    import numpy as np

    pts = np.asarray(points, float).reshape(-1, 3)
    if not len(pts):
        return []
    nrm = np.asarray(normals, float).reshape(-1, 3)
    nrm = nrm / np.maximum(np.linalg.norm(nrm, axis=1, keepdims=True), 1e-12)
    pn = np.ascontiguousarray(np.hstack((pts, nrm)))
    _, uniq_idx, inv_idx = np.unique(
        pn.view(np.dtype((np.void, pn.dtype.itemsize * 6))).ravel(),
        return_index=True,
        return_inverse=True,
    )
    if len(uniq_idx) < len(pts):
        pts, nrm = pts[uniq_idx], nrm[uniq_idx]
    else:
        inv_idx = None
    tri = np.asarray(triangles, float).reshape(-1, 3, 3)
    h = WHEEL_AO_VOXEL
    from dsfforza import _accel

    side = 1.0 if arches else WHEEL_SKY_SIDE
    light = _accel.wheel_rays(pts, nrm, tri, _hemisphere(WHEEL_AO_RAYS), h, WHEEL_AO_SKIP, WHEEL_AO_BLOCK, side)
    if light is None:
        light = _wheel_rays_py(pts, nrm, tri, h, side)
    if arches:
        _shade_escapes(light, pts, nrm, arches)
    vis = light.mean(axis=1)
    if inv_idx is not None:
        vis = vis[inv_idx]
    return [round(float(WHEEL_SKY_OPEN * v), 4) for v in vis]


def _wheel_rays_py(pts, nrm, tri, h: float, side: float):
    import numpy as np

    corners = np.concatenate([tri.reshape(-1, 3), pts])
    lo = corners.min(0) - 2 * h
    dims = np.ceil((corners.max(0) + 2 * h - lo) / h).astype(int) + 1
    d0, d1, d2 = int(dims[0]), int(dims[1]), int(dims[2])
    grid = np.zeros((d0, d1, d2), bool)
    solid = grid.reshape(-1)
    if len(tri):  # each triangle sampled at half-voxel spacing
        a, b, c = tri[:, 0], tri[:, 1], tri[:, 2]
        ba, ca = b - a, c - a
        longest = np.max([np.linalg.norm(ba, axis=1), np.linalg.norm(c - b, axis=1), np.linalg.norm(ca, axis=1)], 0)
        steps = np.maximum(1, np.ceil(longest / (0.5 * h)).astype(int))
        dim_t = (d0, d1, d2)
        for n in np.unique(steps):
            sel = steps == n
            fu, fv = _voxel_uv(int(n))
            # Per axis, a + fu (b - a) + fv (c - a) and its voxel, in place.
            cell = None
            for x in range(3):
                ax = a[sel, x][:, None]
                s = fu * ba[sel, x][:, None]
                s += ax
                s += fv * ca[sel, x][:, None]
                s -= lo[x]
                s /= h
                k = np.floor(s, out=s).astype(np.int32)
                cell = k if cell is None else cell * dim_t[x] + k
            solid[cell.reshape(-1)] = True
    dirs = _wheel_directions(nrm)
    pos = np.repeat(pts + nrm * h, WHEEL_AO_RAYS, 0)
    light = np.zeros(len(dirs))  # per ray: 1 out of the wheel's face, WHEEL_SKY_SIDE out of its side
    # Each ray steps h along its direction until it leaves the grid, or (once
    # WHEEL_AO_SKIP voxels out) enters a wheel voxel, for at most the grid's
    # diagonal; inboard rays are the car's (closed). The steps go WHEEL_AO_BLOCK
    # at a time: add.accumulate adds `step` in order, as one step after another.
    ticks, travelled, length = [], 0.0, float(np.linalg.norm(dims * h))
    while travelled < length:
        ticks.append(travelled >= WHEEL_AO_SKIP * h)  # per step: hits count
        travelled += h
    ticks = np.array(ticks, bool)
    idx = np.flatnonzero(dirs[:, 0] >= 0)
    pos = [np.ascontiguousarray(pos[idx, x]) for x in range(3)]
    step = [dirs[idx, x] * h for x in range(3)]
    strides = (d1 * d2, d2, 1)
    dim_t = (d0, d1, d2)
    inv_h = 1.0 / h
    for s0 in range(0, len(ticks), WHEEL_AO_BLOCK):
        if not len(idx):
            break
        m = min(WHEEL_AO_BLOCK, len(ticks) - s0)
        path = np.empty((len(idx), m), dtype=np.float64)
        inside, cell, front = None, None, None
        for axis in range(3):
            path[:, 0], path[:, 1:] = pos[axis], step[axis][:, None]
            np.add.accumulate(path, axis=1, out=path)
            pos[axis] = path[:, m - 1] + step[axis]
            path -= lo[axis]
            path *= inv_h
            np.floor(path, out=path)
            lim = dim_t[axis]
            if axis == 0:
                front = path >= lim
                inside = (path >= 0) & ~front
                np.clip(path, 0, lim - 1, out=path)
                cell = path.astype(np.int32) * strides[0]
            else:
                inside &= (path >= 0) & (path < lim)
                np.clip(path, 0, lim - 1, out=path)
                cell += path.astype(np.int32) * strides[axis]
        hit = solid[cell]
        end = ~inside | (hit & ticks[None, s0 : s0 + m])
        stops = end.any(1)
        if stops.any():
            rays = np.flatnonzero(stops)
            at = end[rays].argmax(1)
            out = ~inside[rays, at]
            if out.any():
                ro = rays[out]
                light[idx[ro]] = np.where(front[ro, at[out]], 1.0, side)
            go = ~stops
            idx, pos, step = idx[go], [c[go] for c in pos], [c[go] for c in step]
    return light.reshape(-1, WHEEL_AO_RAYS)


def _wheel_directions(nrm):
    hemi = _hemisphere(WHEEL_AO_RAYS)
    helper = np.where(np.abs(nrm[:, :1]) < 0.9, [[1.0, 0.0, 0.0]], [[0.0, 1.0, 0.0]])
    t = np.cross(nrm, helper)
    t /= np.linalg.norm(t, axis=1, keepdims=True)
    bt = np.cross(nrm, t)
    return (
        hemi[None, :, :1] * t[:, None] + hemi[None, :, 1:2] * bt[:, None] + hemi[None, :, 2:] * nrm[:, None]
    ).reshape(-1, 3)


_ARCH_BODY_CACHE: dict[tuple, tuple] = {}
_ARCH_TREE_CACHE: dict[tuple, tuple] = {}


@dataclass(frozen=True)
class WheelArches:
    """The unsteered hubs that share one bake, in Forza body coordinates."""

    sections: tuple = field(compare=False)
    hubs: tuple
    body_ids: tuple = field(init=False)

    def __post_init__(self):
        # Keep the sections alive for as long as their IDs are in the bake cache.
        object.__setattr__(self, "body_ids", tuple(map(id, self.sections)))

    def _body_tris_and_x(self) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        hit = _ARCH_BODY_CACHE.get(self.body_ids)
        if hit is not None and len(hit[0]) == len(self.sections) and all(a is b for a, b in zip(hit[0], self.sections)):
            return hit[1], hit[2], hit[3]
        from dsfforza.convert import forza_materials as fm

        # The same finest exterior geometry for every wheel LOD (as in car._arch_fit_wheels).
        lod = min((s.lod for section in self.sections for s in section.subsections if s.lod > 0), default=1)
        parts = [
            carbin.pool_arrays(section.vertices_for(sub))[0][sub.tri_array()]
            for section in self.sections
            for sub in section.subsections
            if sub.lod == lod and fm.classify(sub.material)[0] not in (fm.SKIP, fm.GLASS)
        ]
        body = np.concatenate(parts) if parts else np.empty((0, 3, 3))
        if len(body):
            body = body[np.isfinite(body).all((1, 2))]
        body_min_x = body[:, :, 0].min(1) if len(body) else np.empty(0, dtype=np.float64)
        body_max_x = body[:, :, 0].max(1) if len(body) else np.empty(0, dtype=np.float64)
        if len(_ARCH_BODY_CACHE) >= 8:
            _ARCH_BODY_CACHE.clear()
        _ARCH_BODY_CACHE[self.body_ids] = (self.sections, body, body_min_x, body_max_x)
        return body, body_min_x, body_max_x

    def _body_tris(self) -> np.ndarray:
        return self._body_tris_and_x()[0]

    def frames(self):
        body = self._body_tris()
        # Placement turns about y. The negative DSF side turns back again (UPVH).
        return tuple((body - hub) * (side, 1, side) for hub, side in self.hubs)

    def trees(self, min_x: float | None = None):
        """Cached (_arch_tree(tri)) per hub (pre-filtered for finite triangles and optional min_x)."""
        q_min_x = math.floor(min_x * 10.0) / 10.0 if min_x is not None and math.isfinite(min_x) else None
        out = []
        body = body_min_x = body_max_x = None
        for hub, side in self.hubs:
            tkey = (self.body_ids, hub, side, q_min_x)
            hit = _ARCH_TREE_CACHE.get(tkey)
            if (
                hit is not None
                and len(hit[0]) == len(self.sections)
                and all(a is b for a, b in zip(hit[0], self.sections))
            ):
                out.append(hit[1])
                continue
            if body is None:
                body, body_min_x, body_max_x = self._body_tris_and_x()
            if q_min_x is not None and len(body):
                if side > 0:
                    sel = body[body_max_x >= hub[0] + q_min_x / side - 1e-9]
                elif side < 0:
                    sel = body[body_min_x <= hub[0] + q_min_x / side + 1e-9]
                else:
                    sel = body
            else:
                sel = body
            tri = (sel - hub) * (side, 1, side) if len(sel) else np.empty((0, 3, 3))
            if q_min_x is not None and len(tri):
                tri = tri[tri[:, :, 0].max(1) >= q_min_x]
            tree = _arch_tree(tri) if len(tri) else None
            if len(_ARCH_TREE_CACHE) >= 32:
                _ARCH_TREE_CACHE.clear()
            _ARCH_TREE_CACHE[tkey] = (self.sections, tree)
            out.append(tree)
        return tuple(out)


def wheel_arches(body, place, front, rear):
    def pair(half_track, y, z):
        return tuple((place.forza((side * half_track, y, z)), -side) for side in (1, -1))

    f, r = pair(*front), pair(*rear)
    return {k: WheelArches(tuple(body), hubs) for k, hubs in (("front", f), ("rear", r), ("both", f + r))}


def _shade_escapes(light, pts, nrm, arches):
    """The wheel rotates rigidly. Only the rays surviving its march need a body test."""
    idx = np.flatnonzero(light)
    if not len(idx):
        return
    p = (pts + nrm * WHEEL_AO_VOXEL)[idx // WHEEL_AO_RAYS]
    d = _wheel_directions(nrm)[idx]
    # Shift the start angle for each ray so d points up in yz. Then sky is
    # -pi/2 < angle < pi/2. Rotate the origin by the SAME angle as the ray.
    r = np.hypot(d[:, 1], d[:, 2])
    # Exactly axial directions stay on the horizon for the whole turn.
    if np.any(r == 0):
        light.flat[idx[r == 0]] = 0
        keep = r > 0
        idx, p, d, r = idx[keep], p[keep], d[keep], r[keep]
        if not len(idx):
            return
    rays = np.column_stack(
        (p[:, 0], (p[:, 1] * d[:, 1] + p[:, 2] * d[:, 2]) / r, (p[:, 2] * d[:, 1] - p[:, 1] * d[:, 2]) / r, d[:, 0], r)
    )
    blocked = sum(_blocked_turn(rays, tri) for tri in arches)
    light.flat[idx] = np.maximum(0, 1 - blocked / (len(arches) * np.pi))


def _arch_bounds(tri):
    """Conservative axial and squared-radius bounds of each triangle."""
    lo, hi = tri.min(1), tri.max(1)
    near = np.maximum(0, np.maximum(lo[:, 1:], -hi[:, 1:]))
    return np.column_stack((lo[:, 0], hi[:, 0], (near**2).sum(1), (tri[:, :, 1:] ** 2).sum(2).max(1)))


def _overlap(rays, bounds):
    # In the ray's frame r(t)^2 = (y + t*dy)^2 + z^2. Test its range in the
    # triangle's x slab, scaling by dx^2 to include even axial-plane rays.
    x, y, z, dx, dy = rays.T
    lo, hi, rmin, rmax = bounds.T
    a = y * dx + dy * np.maximum(0, lo - x)
    b = y * dx + dy * (hi - x)
    near = np.maximum(0, np.maximum(a, -b))
    far = np.maximum(-a, b)
    return (x <= hi) & (near**2 <= (rmax - z * z) * dx**2) & ((dx == 0) | (far**2 >= (rmin - z * z) * dx**2))


def _arch_tree(tri):
    """Binary bounds tree, leaves n..2n-1 ordered by distance from axle."""
    n = len(tri)
    bounds = np.zeros((2 * n, 4))
    boxes = _arch_bounds(tri)
    order = np.argsort(boxes[:, 2] + boxes[:, 3])
    bounds[n:] = boxes[order]
    stop = n
    while stop > 1:
        start = (stop + 1) // 2
        children = bounds[2 * start : 2 * stop].reshape(-1, 2, 4)
        bounds[start:stop, ::2] = children[:, :, ::2].min(1)
        bounds[start:stop, 1::2] = children[:, :, 1::2].max(1)
        stop = start
    a = tri[order]
    b = a[:, [1, 2, 0]]
    normal = np.cross(a[:, 1] - a[:, 0], a[:, 2] - a[:, 0])
    edges = np.concatenate((b - a, np.cross(a, b)), axis=2)
    plane = np.column_stack((normal, a[:, 0]))
    return bounds, np.concatenate((edges, plane[:, None, :]), axis=1)


def _arch_pairs(rays, bounds):
    n = len(bounds) // 2
    i = np.arange(len(rays))
    j = np.ones(len(i), int)
    while len(i):
        hit = _overlap(rays[i], bounds[j])
        leaf = hit & (j >= n)
        if leaf.any():
            yield i[leaf], j[leaf] - n
        branch = hit & (j < n)
        i = np.tile(i[branch], 2)
        j = np.concatenate((2 * j[branch], 2 * j[branch] + 1))


def _turn_intervals(rays, tri):
    """For each edge test dot(d, cross(A-p,B-p)) and the plane test
    dot(A-p,N), split at its zeros in t = tan(angle/2). See wheels.md."""
    x, y, z, dx, dy = rays.T[:, :, None]
    ex, ey, ez, cx, cy, cz = np.moveaxis(tri[:, :3], 2, 0)
    nx, ny, nz, ax, ay, az = tri[:, 3].T[:, :, None]
    # dot(d, cross(A,B)) + dot(cross(p,d), B-A), plus the plane numerator.
    const = np.hstack((dx * cx - z * dy * ex, (ax - x) * nx + ay * ny + az * nz))
    cos = np.hstack((dy * cy + z * dx * ey + (x * dy - y * dx) * ez, -y * ny - z * nz))
    sin = np.hstack((dy * cz - (x * dy - y * dx) * ey + z * dx * ez, z * ny - y * nz))
    a, b, c = const - cos, 2 * sin, const + cos
    disc = b * b - 4 * a * c
    q = -0.5 * (b + np.copysign(np.sqrt(np.maximum(0, disc)), b))
    roots = np.hstack(
        [np.divide(u, v, out=np.ones_like(u), where=(disc >= 0) & (abs(u) < abs(v))) for u, v in ((q, a), (c, q))]
    )
    cuts = np.sort(roots, axis=1)
    lo = np.pad(cuts, ((0, 0), (1, 0)), constant_values=-1)
    hi = np.pad(cuts, ((0, 0), (0, 1)), constant_values=1)
    pair, k = np.nonzero(hi > lo)
    left, right = lo[pair, k], hi[pair, k]
    mid = ((left + right) / 2)[:, None]
    value = (a[pair] * mid + b[pair]) * mid + c[pair]
    hit = (value >= 0).all(1) | (value <= 0).all(1)
    hit &= value[:, :3].sum(1) != 0
    return pair[hit], left[hit], right[hit]


def _blocked_turn(rays, tri):
    """Measure the union of blocked intervals on each ray's upper half-turn."""
    from dsfforza import _accel

    if tri is None:
        return np.zeros(len(rays))
    if isinstance(tri, tuple) and len(tri) == 2:
        bounds, faces = tri
        if not len(faces):
            return np.zeros(len(rays))
    else:
        tri = tri[np.isfinite(tri).all((1, 2))]
        tri = tri[tri[:, :, 0].max(1) >= rays[:, 0].min()]
        if not len(tri):
            return np.zeros(len(rays))
        bounds, faces = _arch_tree(tri)
    blocked = _accel.wheel_turn(rays, bounds, faces)
    if blocked is not None:
        return blocked
    out = np.zeros(len(rays))
    # Bound peak scratch space in the NumPy fallback.
    block_size = 512
    for start in range(0, len(rays), block_size):
        block = rays[start : start + block_size]
        pairs = list(_arch_pairs(block, bounds))
        if not pairs:
            continue
        i, j = map(np.concatenate, zip(*pairs))
        pair, a, b = _turn_intervals(block[i], faces[j])
        if not len(pair):
            continue
        # Sort all starts and ends together. The bracket count returns to
        # zero at each union boundary (and always between different rays).
        ids = np.tile(i[pair], 2)
        ends = np.concatenate((a, b))
        order = np.lexsort((ends, ids))
        depth = np.cumsum(np.where(order < len(a), 1, -1))
        end = order[depth == 0]
        begin = order[np.roll(depth == 0, 1)]
        angles = 2 * (np.arctan(ends[end]) - np.arctan(ends[begin]))
        out[start : start + len(block)] = np.bincount(ids[end], angles, minlength=len(block))
    return out


_wheel_sky_cache: dict = {}


def wheel_skies(sections, lod: int, fit=(1.0, 1.0), *, arches=None) -> dict:
    """{(id(pool), index): s0.w} for the vertices of the wheel model's drawn
    subsections at `lod` (wheel_sky over those triangles, in the fitted frame).
    Cached per (sections, lod, fit, arches): the full and exterior entries draw the same LODs."""
    from dsfforza.convert import forza_materials as fm

    non_blur = [s for s in sections if not (s.subsections and all(is_blur_disc(sub) for sub in s.subsections))]
    wheel_sig = tuple(
        (
            id(sub),
            id(pool),
            len(pool) if pool is not None else 0,
            id(idx),
            len(idx) if idx is not None else 0,
            getattr(sub, "index_type", None),
        )
        for s in non_blur
        for sub in s.subsections
        if sub.lod == lod
        for pool in (s.vertices_for(sub),)
        for idx in (getattr(sub, "indices", None),)
    )
    key = (tuple(id(s) for s in non_blur), lod, tuple(fit), arches)
    hit = _wheel_sky_cache.get(key)
    if hit is not None and hit[1] == wheel_sig and all(a is b for a, b in zip(hit[0], non_blur)):
        return hit[2]
    tri_chunks = []
    keys = []
    pt_chunks = []
    nrm_chunks = []
    seen_pools: dict[int, set[int]] = {}
    sx, sr = fit[0], fit[1]
    cx, cy, cz = fit[2:5] if len(fit) >= 5 else (0.0, 0.0, 0.0)
    for section in non_blur:
        for sub in section.subsections:
            if sub.lod != lod or fm.classify_wheel(sub.material)[0] == fm.SKIP or is_blur_disc(sub):
                continue
            t_arr = carbin.sub_tri_array(sub)
            if not len(t_arr):
                continue
            pool = section.vertices_for(sub)
            pos, nrm, *_ = carbin.pool_arrays(pool)
            fitted_pos = np.empty_like(pos)
            fitted_pos[:, 0] = -(pos[:, 0] - cx) * sx
            fitted_pos[:, 1] = (pos[:, 1] - cy) * sr
            fitted_pos[:, 2] = -(pos[:, 2] - cz) * sr
            tri_chunks.append(fitted_pos[t_arr])
            pid = id(pool)
            seen = seen_pools.setdefault(pid, set())
            new_idx = [i for i in t_arr.ravel().tolist() if i not in seen and not seen.add(i)]
            if new_idx:
                idx_arr = np.asarray(new_idx, dtype=np.intp)
                keys.extend((pid, i) for i in new_idx)
                pt_chunks.append(fitted_pos[idx_arr])
                fn_out = np.empty((len(idx_arr), 3), dtype=np.float64)
                fn_out[:, 0] = -nrm[idx_arr, 0] / sx
                fn_out[:, 1] = nrm[idx_arr, 1] / sr
                fn_out[:, 2] = -nrm[idx_arr, 2] / sr
                nrm_chunks.append(fn_out)
    tris = np.concatenate(tri_chunks, axis=0) if tri_chunks else np.empty((0, 3, 3), dtype=np.float64)
    points = np.concatenate(pt_chunks, axis=0) if pt_chunks else np.empty((0, 3), dtype=np.float64)
    normals = np.concatenate(nrm_chunks, axis=0) if nrm_chunks else np.empty((0, 3), dtype=np.float64)
    if arches is None:
        skies = wheel_sky(points, normals, tris)
    else:
        if isinstance(arches, WheelArches):
            min_x = float(points[:, 0].min()) - WHEEL_AO_VOXEL if len(points) else None
            arch_data = arches.trees(min_x=min_x)
        elif hasattr(arches, "trees"):
            arch_data = arches.trees()
        else:
            arch_data = arches.frames()
        skies = wheel_sky(points, normals, tris, arches=arch_data)
    out = dict(zip(keys, skies))
    if len(_wheel_sky_cache) > 32:
        _wheel_sky_cache.clear()
    _wheel_sky_cache[key] = (list(non_blur), wheel_sig, out)
    return out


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


# --- static wheel offset and arch geometry (research/wheels.md) ----------------------

# FUN_0088D750: sag = -p140 * p0 / (wheels * 25) / p1, p140 = -17 on every vanilla car.
SAG_PER_KG = 17.0 / (4 * 25)
DEAD_ZONE_RAMP = 0.1  # m: FUN_008BA900 ramps the force from 0 at p4 to full at p4 + 0.1
SAMPLE_STEP = 0.008  # m between sample points on body triangles near a wheel

ARCH_RAY_DEG = 70.0  # the lip rays, either side of straight up
ARCH_BIN_DEG = 5.0
ARCH_ROUNDS = 4
ARCH_MIN_LIPS = 8  # fewer lip points: no arch fitted
ARCH_REACH = 2.5  # rays out to this many tyre radii from the tyre's centre
ARCH_INNER = 0.6  # ... from this share of the radius (inside: hubs, calipers)
ARCH_LIP_DEG = 60.0  # the fender line: the arch edge within this of straight up
ARCH_CELL = 0.005  # m: the side view's depth cells
ARCH_SIDE_HEIGHTS = (0.3, 0.91, 0.05)  # fore/aft: the arch's sides at these heights (tyre radii above its centre)

# The 5th and 95th percentiles of the vanilla cars and SUVs (120 of the 140 four-wheeled
# vehicles: no trucks, buses, vans, pickups or the trailer), per axle, from `wheel_fit survey`
# on the vanilla archive (research/wheels.md, "Wheel fit"): a yardstick for surveys only
# (in_band); the converter does not use it (car.arch_fit uses physical tyre-to-arch geometry).
VANILLA_BAND = {
    ("fore_aft_mm", "front"): (-12.5, 16.6),
    ("fore_aft_mm", "rear"): (-17.5, 12.5),
    ("top_gap_mm", "front"): (-18.2, 117.8),
    ("top_gap_mm", "rear"): (3.4, 141.3),
    ("lateral_mm", "front"): (-99.9, 16.2),
    ("lateral_mm", "rear"): (-90.7, 20.2),
}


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


def _tri_max_edges(tris: np.ndarray) -> np.ndarray:
    e0 = tris[:, 1] - tris[:, 0]
    e1 = tris[:, 2] - tris[:, 1]
    e2 = tris[:, 0] - tris[:, 2]
    return np.sqrt(
        np.maximum(
            np.maximum((e0 * e0).sum(axis=1), (e1 * e1).sum(axis=1)),
            (e2 * e2).sum(axis=1),
        )
    )


def near_points(
    body: np.ndarray, hub: np.ndarray, reach: float, step: float = SAMPLE_STEP, *, bounds=None, tri_edges=None
) -> np.ndarray:
    """Points on the body triangles within ``reach`` of the hub (box test), sampled about
    every ``step`` metres."""
    lo, hi = hub - reach, hub + reach
    tmin, tmax = bounds if bounds is not None else (body.min(axis=1), body.max(axis=1))
    mask = np.all((tmax >= lo) & (tmin <= hi), axis=1)
    sel = body[mask]
    if not len(sel):
        return np.zeros((0, 3))
    edges = tri_edges[mask] if tri_edges is not None else _tri_max_edges(sel)
    ns = np.clip(np.ceil(edges / step).astype(int), 1, 80)
    out = []
    order = np.argsort(ns, kind="mergesort")
    s_ns = ns[order]
    cuts = np.flatnonzero(s_ns[1:] != s_ns[:-1]) + 1
    starts = np.r_[0, cuts]
    stops = np.r_[cuts, len(s_ns)]
    for a, b in zip(starts.tolist(), stops.tolist(), strict=True):
        n = int(s_ns[a])
        tri = sel[order[a:b]]
        w = _bary_weights(n)
        b_mat = np.ascontiguousarray(tri.transpose(1, 0, 2).reshape(3, -1))
        pts_n = (w @ b_mat).reshape(len(w), len(tri), 3).transpose(1, 0, 2).reshape(-1, 3)
        out.append(pts_n)
    pts = out[0] if len(out) == 1 else np.concatenate(out)
    return pts[np.all((pts >= lo) & (pts <= hi), axis=1)]


def _arch_wheel_gap(
    body: np.ndarray,
    centre: np.ndarray,
    radius: float,
    width: float,
    _outboard: float,
    reach: float,
    *,
    bounds=None,
    tri_edges=None,
) -> float:
    """Exact equivalent of ``wheel_clearance.gap(near_points(body, centre, reach), Wheel(...))``
    for an unsteered wheel at ``centre`` with zero offset, pre-culling triangles strictly inboard
    of ``centre[0]`` or strictly inside ``TYRE_CORE * radius`` before sampling."""
    from dsfforza.convert.wheel_clearance import TYRE_CORE

    lo, hi = centre - reach, centre + reach
    tmin, tmax = bounds if bounds is not None else (body.min(axis=1), body.max(axis=1))
    cx, cy, cz = float(centre[0]), float(centre[1]), float(centre[2])
    mask = (
        (tmax[:, 0] >= lo[0])
        & (tmin[:, 0] <= hi[0])
        & (tmax[:, 1] >= lo[1])
        & (tmin[:, 1] <= hi[1])
        & (tmax[:, 2] >= lo[2])
        & (tmin[:, 2] <= hi[2])
    )
    # Only points with (pt_x - cx) * outboard >= 0 contribute to wc.gap (convex combination).
    if cx > 0.0:
        mask &= tmax[:, 0] >= cx - 1e-12
    else:
        mask &= tmin[:, 0] <= cx + 1e-12
    sel_idx = np.flatnonzero(mask)
    if not len(sel_idx):
        return math.inf
    sel = body[sel_idx]
    core_r = TYRE_CORE * radius
    # Distance to axis (cy, cz) is convex, so its max on a triangle is at one of the 3 corners.
    r2_max = ((sel[:, :, 1] - cy) ** 2 + (sel[:, :, 2] - cz) ** 2).max(axis=1)
    keep_core = r2_max > (core_r - 1e-9) ** 2
    if not keep_core.any():
        return math.inf
    if not keep_core.all():
        sel_idx = sel_idx[keep_core]
        sel = sel[keep_core]
    edges = tri_edges[sel_idx] if tri_edges is not None else _tri_max_edges(sel)
    ns = np.clip(np.ceil(edges / SAMPLE_STEP).astype(int), 1, 80)
    tri_all_in = (
        (tmin[sel_idx, 0] >= lo[0])
        & (tmax[sel_idx, 0] <= hi[0])
        & (tmin[sel_idx, 1] >= lo[1])
        & (tmax[sel_idx, 1] <= hi[1])
        & (tmin[sel_idx, 2] >= lo[2])
        & (tmax[sel_idx, 2] <= hi[2])
    )
    half_w = width / 2.0
    best = math.inf
    order = np.argsort(ns, kind="mergesort")
    s_ns = ns[order]
    cuts = np.flatnonzero(s_ns[1:] != s_ns[:-1]) + 1
    starts = np.r_[0, cuts]
    stops = np.r_[cuts, len(s_ns)]
    for a, b in zip(starts.tolist(), stops.tolist(), strict=True):
        n = int(s_ns[a])
        grp = order[a:b]
        tri = sel[grp]
        w = _bary_weights(n)
        b_mat = np.ascontiguousarray(tri.transpose(1, 0, 2).reshape(3, -1))
        pts = (w @ b_mat).reshape(len(w), len(tri), 3).transpose(1, 0, 2).reshape(-1, 3)
        if not bool(tri_all_in[grp].all()):
            pts = pts[
                (pts[:, 0] >= lo[0])
                & (pts[:, 0] <= hi[0])
                & (pts[:, 1] >= lo[1])
                & (pts[:, 1] <= hi[1])
                & (pts[:, 2] >= lo[2])
                & (pts[:, 2] <= hi[2])
            ]
            if not len(pts):
                continue
        dx = pts[:, 0] - cx
        out = dx if cx > 0.0 else -dx
        keep_x = out >= 0.0
        if not keep_x.any():
            continue
        r = np.hypot(pts[keep_x, 1] - cy, pts[keep_x, 2] - cz)
        keep_r = r > core_r
        if not keep_r.any():
            continue
        q1 = r[keep_r] - radius
        q2 = out[keep_x][keep_r] - half_w
        sdf = np.minimum(np.maximum(q1, q2), 0.0) + np.hypot(np.maximum(q1, 0.0), np.maximum(q2, 0.0))
        val = float(sdf.min())
        best = min(best, val)
    return best


def in_band(measure: str, axle: str, value_mm) -> bool:
    """Whether a reading (mm) lies within vanilla's range (VANILLA_BAND)."""
    lo, hi = VANILLA_BAND[(measure, axle)]
    return value_mm is not None and lo <= value_mm <= hi


def side_depth(pts: np.ndarray, centre: np.ndarray, outboard: float, extent: float, radius: float, face: float):
    """The wheel and the body round it as seen from the wheel's side, orthographic: per
    ARCH_CELL square of the side view (forward, up) round ``centre``, the outermost x (times
    ``outboard``) of what is there, NaN where nothing is. The tyre is a disc of ``radius`` at its
    outer face's x (``face``, times ``outboard``) that hides the body points inside it and inboard
    of that face (the wheel-well liner, suspension). Returns (depth grid, its origin)."""
    n = int(math.ceil(2 * extent / ARCH_CELL))
    origin = np.array([centre[2] - extent, centre[1] - extent])
    inv_cell = 1.0 / ARCH_CELL
    f = pts[:, 2]
    u = pts[:, 1]
    x = pts[:, 0] * outboard
    fi = np.floor((f - origin[0]) * inv_cell).astype(np.int64)
    ui = np.floor((u - origin[1]) * inv_cell).astype(np.int64)
    ok = (fi >= 0) & (fi < n) & (ui >= 0) & (ui < n)
    r2 = radius * radius
    df = f - centre[2]
    du = u - centre[1]
    ok &= ~((df * df + du * du < r2) & (x < face))
    depth_flat = np.full(n * n, -np.inf)
    if ok.any():
        np.maximum.at(depth_flat, fi[ok] * n + ui[ok], x[ok])
    depth = depth_flat.reshape(n, n)
    gf, gu = np.meshgrid(
        origin[0] + (np.arange(n) + 0.5) * ARCH_CELL, origin[1] + (np.arange(n) + 0.5) * ARCH_CELL, indexing="ij"
    )
    tyre = (gf - centre[2]) ** 2 + (gu - centre[1]) ** 2 < r2
    depth[tyre] = np.maximum(depth[tyre], face)
    depth[np.isinf(depth)] = np.nan
    return depth, origin


_BARY_CACHE: dict[int, np.ndarray] = {}


def _bary_weights(n: int) -> np.ndarray:
    w = _BARY_CACHE.get(n)
    if w is None:
        i, j = np.meshgrid(np.arange(n + 1), np.arange(n + 1), indexing="ij")
        keep = i + j <= n
        a, b = i[keep] / n, j[keep] / n
        w = np.stack((1 - a - b, a, b), axis=1)
        _BARY_CACHE[n] = w
    return w


def _cull_occluded_tris(idx_n, tri_max_x, tri_bounds, depth_grid):
    fi0, fi1, ui0, ui1 = tri_bounds
    f0, f1, u0, u1 = fi0[idx_n], fi1[idx_n], ui0[idx_n], ui1[idx_n]
    single = (f0 == f1) & (u0 == u1)
    if single.all():
        return idx_n[tri_max_x[idx_n] > depth_grid[f0, u0]]
    keep = np.zeros(len(idx_n), dtype=bool)
    if single.any():
        keep[single] = tri_max_x[idx_n[single]] > depth_grid[f0[single], u0[single]]
    for pos in np.flatnonzero(~single).tolist():
        ti = int(idx_n[pos])
        if tri_max_x[ti] > float(depth_grid[fi0[ti] : fi1[ti] + 1, ui0[ti] : ui1[ti] + 1].min()):
            keep[pos] = True
    return idx_n[keep]


def _scatter_depth_needed(tc, w, *, all_in: bool, depth_flat, needed_flat, params) -> None:
    from dsfforza import _accel

    if (
        _accel.wheel_side_depth_scatter(
            tc, w, all_in=all_in, depth_flat=depth_flat, needed_flat=needed_flat, params=params
        )
        is not None
    ):
        return
    n_grid, oz, oy, inv_cell, cz, cy, r2, face, outboard, box = params
    lo0, lo1, lo2, hi0, hi1, hi2 = box
    mt = len(tc)
    pz_m = w @ tc[:, :, 2].T
    pz_m -= oz
    pz_m *= inv_cell
    np.floor(pz_m, out=pz_m)
    fi = pz_m.ravel().astype(np.int32)
    ok = (fi >= 0) & (fi < n_grid)
    if not ok.any():
        return
    py_m = w @ tc[:, :, 1].T
    py_m -= oy
    py_m *= inv_cell
    np.floor(py_m, out=py_m)
    ui = py_m.ravel().astype(np.int32)
    ok &= (ui >= 0) & (ui < n_grid)
    if not ok.any():
        return
    ok_idx = np.flatnonzero(ok)
    flat_idx = fi[ok_idx] * n_grid + ui[ok_idx]
    hit = needed_flat[flat_idx]
    if not hit.any():
        return
    hit_pos = ok_idx[hit]
    hit_flat = flat_idx[hit]
    wi, ti = np.divmod(hit_pos, mt)
    w0, w1, w2 = w[wi, 0], w[wi, 1], w[wi, 2]
    t_hit = tc[ti]
    px = w0 * t_hit[:, 0, 0] + w1 * t_hit[:, 1, 0] + w2 * t_hit[:, 2, 0]
    pyh = w0 * t_hit[:, 0, 1] + w1 * t_hit[:, 1, 1] + w2 * t_hit[:, 2, 1]
    pzh = w0 * t_hit[:, 0, 2] + w1 * t_hit[:, 1, 2] + w2 * t_hit[:, 2, 2]
    if not all_in:
        in_box = (px >= lo0) & (px <= hi0) & (pyh >= lo1) & (pyh <= hi1) & (pzh >= lo2) & (pzh <= hi2)
        if not in_box.any():
            return
        px, pyh, pzh, hit_flat = px[in_box], pyh[in_box], pzh[in_box], hit_flat[in_box]
    x = px * outboard
    above = x > depth_flat[hit_flat]
    if above.any():
        x_ab, fi_ab = x[above], hit_flat[above]
        keep_ab = ~(((pzh[above] - cz) ** 2 + (pyh[above] - cy) ** 2 < r2) & (x_ab < face))
        if keep_ab.any():
            np.maximum.at(depth_flat, fi_ab[keep_ab], x_ab[keep_ab])


def _scatter_depth_full(tc, w, *, all_in: bool, depth_flat, params) -> int:
    from dsfforza import _accel

    fast = _accel.wheel_side_depth_scatter(tc, w, all_in=all_in, depth_flat=depth_flat, needed_flat=None, params=params)
    if fast is not None:
        return fast
    n_grid, oz, oy, inv_cell, cz, cy, r2, face, outboard, box = params
    lo0, lo1, lo2, hi0, hi1, hi2 = box
    w0, w1, w2 = w[:, 0:1], w[:, 1:2], w[:, 2:3]
    px = ((w0 * tc[:, 0, 0] + w1 * tc[:, 1, 0]) + w2 * tc[:, 2, 0]).ravel()
    py = ((w0 * tc[:, 0, 1] + w1 * tc[:, 1, 1]) + w2 * tc[:, 2, 1]).ravel()
    pz = ((w0 * tc[:, 0, 2] + w1 * tc[:, 1, 2]) + w2 * tc[:, 2, 2]).ravel()
    if all_in:
        cnt = len(px)
    else:
        in_box = (px >= lo0) & (px <= hi0) & (py >= lo1) & (py <= hi1) & (pz >= lo2) & (pz <= hi2)
        cnt = int(in_box.sum())
        if not cnt:
            return 0
        px, py, pz = px[in_box], py[in_box], pz[in_box]
    x = px * outboard
    fi = np.floor((pz - oz) * inv_cell).astype(np.int32)
    ui = np.floor((py - oy) * inv_cell).astype(np.int32)
    ok = (fi >= 0) & (fi < n_grid) & (ui >= 0) & (ui < n_grid)
    if ok.any():
        flat_idx, x_ok = fi[ok] * n_grid + ui[ok], x[ok]
        above = x_ok > depth_flat[flat_idx]
        if above.any():
            x_ab, fi_ab = x_ok[above], flat_idx[above]
            keep_ab = ~(((pz[ok][above] - cz) ** 2 + (py[ok][above] - cy) ** 2 < r2) & (x_ab < face))
            if keep_ab.any():
                np.maximum.at(depth_flat, fi_ab[keep_ab], x_ab[keep_ab])
    return cnt


def _filter_needed_tris(sel, fi0, fi1, ui0, ui1, needed, n_grid: int, sel_edges=None):
    sat = np.zeros((n_grid + 1, n_grid + 1), dtype=np.int32)
    sat[1:, 1:] = needed.cumsum(axis=0).cumsum(axis=1)
    touches = (sat[fi1 + 1, ui1 + 1] - sat[fi0, ui1 + 1] - sat[fi1 + 1, ui0] + sat[fi0, ui0]) > 0
    edges_out = sel_edges[touches] if sel_edges is not None else None
    return sel[touches], fi0[touches], fi1[touches], ui0[touches], ui1[touches], edges_out


def _scatter_side_depth_pass(
    p_idx,
    *,
    cull_upfront: bool,
    cull_groups: bool,
    sel,
    ns,
    tri_max_x,
    tri_bounds,
    tri_all_in,
    depth_grid,
    depth_flat,
    needed_flat,
    params,
    total_pts: int,
) -> int:
    if not len(p_idx):
        return total_pts
    if cull_upfront and total_pts >= 20:
        p_idx = _cull_occluded_tris(p_idx, tri_max_x, tri_bounds, depth_grid)
        if not len(p_idx):
            return total_pts
    p_ns = ns[p_idx]
    order = np.argsort(-p_ns, kind="mergesort")
    s_idx = p_idx[order]
    s_ns = p_ns[order]
    cuts = np.flatnonzero(s_ns[1:] != s_ns[:-1]) + 1
    starts = np.r_[0, cuts]
    stops = np.r_[cuts, len(s_ns)]
    for a, b in zip(starts.tolist(), stops.tolist(), strict=True):
        n = int(s_ns[a])
        idx_n = s_idx[a:b]
        if cull_groups and total_pts >= 20:
            idx_n = _cull_occluded_tris(idx_n, tri_max_x, tri_bounds, depth_grid)
            if not len(idx_n):
                continue
        tri, all_in_n = sel[idx_n], tri_all_in[idx_n]
        w = _bary_weights(n)
        chunk_t = max(1, 200_000 // max(1, len(w)))
        for start in range(0, len(tri), chunk_t):
            tc = tri[start : start + chunk_t]
            all_in = bool(all_in_n[start : start + chunk_t].all())
            if needed_flat is not None:
                _scatter_depth_needed(
                    tc, w, all_in=all_in, depth_flat=depth_flat, needed_flat=needed_flat, params=params
                )
            else:
                total_pts += _scatter_depth_full(tc, w, all_in=all_in, depth_flat=depth_flat, params=params)
    return total_pts


def _side_depth_from_tris(
    body: np.ndarray,
    centre: np.ndarray,
    outboard: float,
    extent: float,
    radius: float,
    face: float,
    *,
    bounds=None,
    needed: np.ndarray | None = None,
    tri_edges=None,
):
    """Exact equivalent of near_points + side_depth, streaming each triangle-subdivision
    group straight into the depth grid without materialising the full point cloud.
    When `needed` (bool grid of queried cells) is given, only triangles whose 2D bbox
    touches `needed` are rasterized and `depth_grid[~needed]` is left NaN."""
    lo, hi = centre - extent, centre + extent
    tmin, tmax = bounds if bounds is not None else (body.min(axis=1), body.max(axis=1))
    box_mask = np.all((tmax >= lo) & (tmin <= hi), axis=1)
    sel_idx = np.flatnonzero(box_mask)
    if not len(sel_idx):
        return None
    sel = body[sel_idx]
    n_grid = int(math.ceil(2 * extent / ARCH_CELL))
    origin = np.array([centre[2] - extent, centre[1] - extent])
    inv_cell, r2 = 1.0 / ARCH_CELL, radius * radius
    cz, cy, oz, oy = float(centre[2]), float(centre[1]), float(origin[0]), float(origin[1])
    box = (float(lo[0]), float(lo[1]), float(lo[2]), float(hi[0]), float(hi[1]), float(hi[2]))
    use_needed = needed is not None and int(((sel >= lo) & (sel <= hi)).all(axis=2).sum()) >= 20
    total_pts = 20 if use_needed else 0
    fi0 = np.clip(np.floor((sel[:, :, 2].min(axis=1) - oz) * inv_cell).astype(np.int32), 0, n_grid - 1)
    fi1 = np.clip(np.floor((sel[:, :, 2].max(axis=1) - oz) * inv_cell).astype(np.int32), 0, n_grid - 1)
    ui0 = np.clip(np.floor((sel[:, :, 1].min(axis=1) - oy) * inv_cell).astype(np.int32), 0, n_grid - 1)
    ui1 = np.clip(np.floor((sel[:, :, 1].max(axis=1) - oy) * inv_cell).astype(np.int32), 0, n_grid - 1)
    sel_edges = tri_edges[sel_idx] if tri_edges is not None else None
    if use_needed:
        sel, fi0, fi1, ui0, ui1, sel_edges = _filter_needed_tris(sel, fi0, fi1, ui0, ui1, needed, n_grid, sel_edges)
    gf = origin[0] + (np.arange(n_grid) + 0.5) * ARCH_CELL
    gu = origin[1] + (np.arange(n_grid) + 0.5) * ARCH_CELL
    in_circ = (gf[:, None] - cz) ** 2 + (gu[None, :] - cy) ** 2 < r2
    depth_flat = np.full(n_grid * n_grid, np.inf if use_needed else -np.inf)
    depth_grid = depth_flat.reshape(n_grid, n_grid)
    if use_needed:
        depth_grid[needed] = -np.inf
        depth_grid[needed & in_circ] = face
        needed_flat = needed.ravel()
    else:
        depth_grid[in_circ] = face
        needed_flat = None
    params = (n_grid, oz, oy, inv_cell, cz, cy, r2, face, outboard, box)
    if len(sel):
        edges = sel_edges if sel_edges is not None else _tri_max_edges(sel)
        ns = np.clip(np.ceil(edges / (ARCH_CELL / 2)).astype(int), 1, 80)
        tri_max_x = (sel[:, :, 0] * outboard).max(axis=1)
        tri_bounds = (fi0, fi1, ui0, ui1)
        tri_all_in = (sel.min(axis=1) >= lo).all(axis=1) & (sel.max(axis=1) <= hi).all(axis=1)
        outer = tri_max_x >= face - 0.05
        for pass_i, pass_mask in enumerate((outer, ~outer)):
            total_pts = _scatter_side_depth_pass(
                np.flatnonzero(pass_mask),
                cull_upfront=pass_i == 1,
                cull_groups=pass_i == 0,
                sel=sel,
                ns=ns,
                tri_max_x=tri_max_x,
                tri_bounds=tri_bounds,
                tri_all_in=tri_all_in,
                depth_grid=depth_grid,
                depth_flat=depth_flat,
                needed_flat=needed_flat,
                params=params,
                total_pts=total_pts,
            )
    if total_pts < 20:
        return None
    depth_grid[(~needed | np.isinf(depth_grid)) if use_needed else np.isinf(depth_grid)] = np.nan
    return depth_grid, origin


def step_edge(v: np.ndarray):
    """(edge index, crest value) of the first step out along a depth profile (NaN: nothing
    there): the profile split into climbs (runs where the surface keeps stepping out), the
    first climb that rises at least half as much as the profile's biggest one, and in it the
    first cell at least halfway up; the crest is the climb's top, the fender's surface. None
    without a climb."""
    idx = np.flatnonzero(np.isfinite(v))
    if len(idx) < 2:
        return None
    w = v[idx]
    climbs, start = [], 0
    for k in range(1, len(w) + 1):
        if k == len(w) or w[k] < w[k - 1]:
            if k - 1 > start:
                climbs.append((start, k - 1, w[k - 1] - w[start]))
            start = k
    if not climbs:
        return None
    biggest = max(c[2] for c in climbs)
    if biggest <= 0:
        return None
    a, b, rise = next(c for c in climbs if c[2] >= 0.5 * biggest)
    half = w[a] + rise / 2
    k = a + int(np.flatnonzero(w[a : b + 1] >= half)[0])
    return int(idx[k]), float(w[b])


def arch_edge(depth, origin, centre2, radius: float, angles) -> np.ndarray:
    """Per ray from ``centre2`` (forward, up) at each angle (degrees from straight up, + forward),
    the arch's visible edge, from ARCH_INNER to ARCH_REACH tyre radii out: the first step from
    the wheel well out to the fender, at half its height (step_edge). Rows (forward, up, the
    fender's x at the step's crest, the edge's x)."""
    n = depth.shape[0]
    radii = np.arange(ARCH_INNER * radius, ARCH_REACH * radius, ARCH_CELL)
    out = []
    for a in np.radians(angles):
        f = centre2[0] + radii * math.sin(a)
        u = centre2[1] + radii * math.cos(a)
        i = np.floor((f - origin[0]) / ARCH_CELL).astype(int)
        j = np.floor((u - origin[1]) / ARCH_CELL).astype(int)
        ok = (i >= 0) & (i < n) & (j >= 0) & (j < n)
        v = np.full(len(radii), np.nan)
        v[ok] = depth[i[ok], j[ok]]
        found = step_edge(v)
        if found is None:
            continue  # no step out along the ray: no opening here
        k, crest = found
        out.append((f[k], u[k], crest, v[k]))
    return np.array(out).reshape(-1, 4)


def arch_sides(depth, origin, centre2, radius: float, heights) -> np.ndarray:
    """The arch's front and rear edges at each height (m above ``centre2``, the tyre's centre in
    the side view (forward, up)): going forward and back from the tyre's centre line, the step
    out to the fender at half its height (arch_edge's rule). Rows (height, front edge, rear
    edge), forward coordinates; rows without both edges are left out."""
    n = depth.shape[0]
    out = []
    reach = np.arange(0.0, ARCH_REACH * radius, ARCH_CELL)
    for h in heights:
        j = int(math.floor((centre2[1] + h - origin[1]) / ARCH_CELL))
        if not 0 <= j < n:
            continue
        edges = []
        for sign in (1.0, -1.0):
            f = centre2[0] + sign * reach
            i = np.floor((f - origin[0]) / ARCH_CELL).astype(int)
            ok = (i >= 0) & (i < n)
            v = np.full(len(reach), np.nan)
            v[ok] = depth[i[ok], j]
            found = step_edge(v)
            if found is None:
                break
            edges.append(f[found[0]])
        if len(edges) == 2:
            out.append((h, edges[0], edges[1]))
    return np.array(out).reshape(-1, 3)


def fit_arch(depth, origin, centre2, radius: float):
    """(centre (forward, up), radius, rms, edge points (arch_edge rows)) of the circle
    through the arch's visible edge (arch_edge on rays ARCH_BIN_DEG apart within ARCH_RAY_DEG
    of straight up, cast again from the fitted centre ARCH_ROUNDS times), or None with fewer
    than ARCH_MIN_LIPS edge points."""
    c = np.asarray(centre2, float)
    angles = np.arange(-ARCH_RAY_DEG, ARCH_RAY_DEG + 1e-9, ARCH_BIN_DEG)
    edge = None
    for _ in range(ARCH_ROUNDS):
        edge = arch_edge(depth, origin, c, radius, angles)
        if len(edge) < ARCH_MIN_LIPS:
            return None
        pts = edge[:, :2]
        a = np.c_[2 * pts, np.ones(len(pts))]
        sol = np.linalg.lstsq(a, (pts**2).sum(1), rcond=None)[0]
        c = sol[:2]
        rad = math.sqrt(max(sol[2] + c @ c, 0.0))
    res = np.hypot(*(edge[:, :2] - c).T) - rad
    return c, rad, float(np.sqrt((res**2).mean())), edge


def measure_wheel(
    body: np.ndarray,
    centre: np.ndarray,
    radius: float,
    width: float,
    outboard: float,
    *,
    full: bool = True,
    bounds=None,
):
    """(fore_aft, arch_up, arch_radius, top_gap, lateral, rms, edge points) in metres for a tyre
    whose centre is ``centre`` (car frame: +x left, +y up, +z forward); outboard: +1 for a wheel
    on the +x side, -1 on the -x side. With ``full=False``, only ``top_gap`` and ``lateral``
    are computed (what ``arch_fit`` reads)."""
    extent = ARCH_REACH * radius + 0.05
    c0 = np.array([centre[2], centre[1]])
    needed = None
    if not full:
        n_grid = int(math.ceil(2 * extent / ARCH_CELL))
        oz, oy = float(centre[2] - extent), float(centre[1] - extent)
        radii = np.arange(ARCH_INNER * radius, ARCH_REACH * radius, ARCH_CELL)
        angles = np.radians(np.unique(np.append(np.arange(-ARCH_LIP_DEG, ARCH_LIP_DEG + 1e-9, ARCH_BIN_DEG), 0.0)))
        ii = np.floor((c0[0] + np.outer(np.sin(angles), radii) - oz) / ARCH_CELL).astype(np.int32)
        jj = np.floor((c0[1] + np.outer(np.cos(angles), radii) - oy) / ARCH_CELL).astype(np.int32)
        ok = (ii >= 0) & (ii < n_grid) & (jj >= 0) & (jj < n_grid)
        needed = np.zeros((n_grid, n_grid), dtype=bool)
        needed[ii[ok], jj[ok]] = True
    got = _side_depth_from_tris(
        body, centre, outboard, extent, radius, abs(centre[0]) + width / 2, bounds=bounds, needed=needed
    )
    if got is None:
        return None
    depth, origin = got
    top = arch_edge(depth, origin, c0, radius, [0.0])
    top_gap = float(top[0, 1] - c0[1] - radius) if len(top) else None
    fan = arch_edge(depth, origin, c0, radius, np.arange(-ARCH_LIP_DEG, ARCH_LIP_DEG + 1e-9, ARCH_BIN_DEG))
    lateral = abs(centre[0]) + width / 2 - float(fan[:, 2].max()) if len(fan) else None
    if not full:
        return None, None, None, top_gap, lateral, None, 0
    sides = arch_sides(depth, origin, c0, radius, radius * np.arange(*ARCH_SIDE_HEIGHTS))
    fore_aft = float(np.median((sides[:, 1] + sides[:, 2]) / 2) - c0[0]) if len(sides) else None
    fit = fit_arch(depth, origin, c0, radius)
    if fit is None:
        return fore_aft, None, None, top_gap, lateral, None, 0
    c, rad, rms, edge = fit
    return fore_aft, float(c[1] - c0[1]), rad, top_gap, lateral, rms, len(edge)


# Minimum vertical cosine span across arch_edge rays for arch_vertical_offset: half of the
# full [-60 deg, +60 deg] fan's cos(0) - cos(60 deg) = 0.50 span, preventing narrowly
# clustered top-only rays from amplifying grid jitter into multi-metre vertical slopes.
ARCH_MIN_COS_SPAN = 0.25


def arch_vertical_offset(edge: np.ndarray, centre2: np.ndarray) -> float | None:
    """Vertical offset (m, + arch above wheel) of a round arch's centre from ``centre2``, from
    the first-order relation ``d(theta) = R + dy * cos(theta)`` over the ``arch_edge`` points.
    Avoids circle-fit blowup on flat-topped arches; returns None with fewer than
    ``ARCH_MIN_LIPS`` edge points or when ``cos(theta)`` spans less than ``ARCH_MIN_COS_SPAN``."""
    if len(edge) < ARCH_MIN_LIPS:
        return None
    df = edge[:, 0] - centre2[0]
    du = edge[:, 1] - centre2[1]
    d = np.hypot(df, du)
    ok = d > 1e-6
    if int(ok.sum()) < ARCH_MIN_LIPS:
        return None
    c = du[ok] / d[ok]
    if float(c.max() - c.min()) < ARCH_MIN_COS_SPAN:
        return None
    dc = c - c.mean()
    denom = float((dc * dc).sum())
    if denom <= 1e-9:
        return None
    return float((dc * (d[ok] - d[ok].mean())).sum() / denom)


def arch_fit_wheel(
    body: np.ndarray,
    centre: np.ndarray,
    radius: float,
    width: float,
    outboard: float,
    *,
    bounds=None,
    tri_edges=None,
) -> tuple[float, float | None, float | None]:
    """Physical wheel-to-arch readings for one wheel at ``centre`` on ``body`` (metres):
    ``(gap, lateral, dy)`` where ``gap`` is the 3D clearance from the tyre's outboard half to
    the body (``wheel_clearance.gap``; negative = penetrates body), ``lateral`` is the tyre's
    outer sidewall minus the arch's fender crest (positive = protrudes outside fender), and
    ``dy`` is the vertical offset of the arch opening's centre from the tyre's centre
    (``arch_vertical_offset``; 0 = concentric)."""
    reach = math.hypot(radius, width / 2) + 0.08
    gap = _arch_wheel_gap(body, centre, radius, width, outboard, reach, bounds=bounds, tri_edges=tri_edges)

    extent = ARCH_REACH * radius + 0.05
    c0 = np.array([centre[2], centre[1]])
    n_grid = int(math.ceil(2 * extent / ARCH_CELL))
    oz, oy = float(centre[2] - extent), float(centre[1] - extent)
    radii = np.arange(ARCH_INNER * radius, ARCH_REACH * radius, ARCH_CELL)
    angles_deg = np.arange(-ARCH_LIP_DEG, ARCH_LIP_DEG + 1e-9, ARCH_BIN_DEG)
    angles = np.radians(angles_deg)
    ii = np.floor((c0[0] + np.outer(np.sin(angles), radii) - oz) / ARCH_CELL).astype(np.int32)
    jj = np.floor((c0[1] + np.outer(np.cos(angles), radii) - oy) / ARCH_CELL).astype(np.int32)
    ok = (ii >= 0) & (ii < n_grid) & (jj >= 0) & (jj < n_grid)
    needed = np.zeros((n_grid, n_grid), dtype=bool)
    needed[ii[ok], jj[ok]] = True
    got = _side_depth_from_tris(
        body,
        centre,
        outboard,
        extent,
        radius,
        abs(centre[0]) + width / 2,
        bounds=bounds,
        needed=needed,
        tri_edges=tri_edges,
    )
    if got is None:
        return gap, None, None
    depth, origin = got
    fan = arch_edge(depth, origin, c0, radius, angles_deg)
    lateral = abs(centre[0]) + width / 2 - float(fan[:, 2].max()) if len(fan) else None
    dy = arch_vertical_offset(fan, c0)
    return gap, lateral, dy
