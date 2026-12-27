"""Working lamps for converted Forza cars: vertex light bytes and the UPVH light table.

How vanilla DSF lamps work (research/lights.md, confirmed-static):

- The UPVH light table holds one 0x40-byte entry per lamp: vec4 position,
  vec4 direction (car space, +z forward, +x the car's left), f32 pi, f32 pi,
  u32 id, u32 flags, 16 constant bytes. Type-17 hierarchy records point at
  the entries (+0x30) and hang under the part the lamp belongs to.
- flags byte 3 is the lamp's function, an index into a table in Driver.exe
  (file 0xA38F98) that gives the Lua light-type mask
  (GameVehicleResource.setLights): 1 Headlights, 2 Brakes, 4 DaytimeRunning,
  8 LeftIndicator, 16 RightIndicator, 32 Reverse, 64 Siren, 128
  DippedHeadlights, 256 FogLights. Byte 2 is the colour (4 amber, 6 red,
  8 white, 9 white/xenon), byte 0 a small variant number (2 on indicators, 1
  on centre brake lamps, phases on sirens).
- Every vertex of a lamp carries the lamp in vertex semantic 9, byte 2:
  light id + 1 (0 = not a lamp). 247 of 247 (light byte, id) pairs in nine
  sampled vehicles sit within 0.25 m of the entry with that id. Lamp
  geometry uses the vehicle's Lights material (alpha = glow mask) in the
  full and exterior entries.

Converted cars used to give every lamp triangle byte 0, so no lamp could
light, and kept the host's lamp positions. `LampPlan` classifies each Forza
lamp triangle by its technique (head_light, tail_light, indicator_left...)
and side and groups them into lamps. generated_lights assigns one ID per
drawn group when its damage parent is known and all groups fit. Otherwise
LampPlan.assign uses the host table. Unused donor entries are switched
off (function 0) and parked on the nearest lamp of the same end.

    uv run dsff lights plan out/cache/fh1/NIS_370Z_10 [--host-upvh upvh.bin]
    uv run dsff lights table <archive> --id 304
"""

from __future__ import annotations

import argparse
import math
import re
import struct
import sys
from dataclasses import dataclass, field
from pathlib import Path

from dsfforza.convert import fh4_lamps
from dsfforza.convert.forza_materials import glass_name
from dsfforza.game import game_paths

# Lamp functions: (type byte, colour byte, variant byte). Type bytes index the
# exe's table: 1 Headlights, 2 Brakes, 3 DaytimeRunning, 4/5 Left/Right
# indicator, 6/7 Brakes+Left/Right, 8 Reverse, 0x0C Fog, 0x14/0x15
# DRL+Left/Right, 0x18 DRL+Brakes (tail and stop), 0x19/0x1A DRL+Brakes+L/R.
WHITE, XENON, AMBER, RED = 8, 9, 4, 6
LIGHT_TYPE_MASK = [
    0x0,
    0x1,
    0x2,
    0x4,
    0x8,
    0x10,
    0xA,
    0x12,
    0x20,
    0x40,
    0x80,
    0x41,
    0x100,
    0x40,
    0x40,
    0x40,
    0x800,
    0x1000,
    0x4,
    0x44,
    0xC,
    0x14,
    0xC,
    0x14,
    0x6,
    0xE,
    0x16,
    0xE,
    0x16,
    0x5,
]
# How bright the game draws a lamp (research/lights-re.md, "Lamp state in Driver.exe"): the
# colour it uploads is vehColourBoost x LAMP_COLOUR[b2] x TYPE_SCALE[b3] x brightness, and
# the glow of a texel is its alpha times that.
TYPE_SCALE = [0, 2, 1, 2, 0.5, 0.5, 0.5, 0.5, 1, *[10] * 9, 3, 10, *[1] * 9, 10]  # 0x00F3FB68
# The lights manager's colour table (0x008E6F00), linear, as read back in game.
LAMP_COLOUR = {
    0: (0, 0.0687686, 0.587755),
    1: (0, 0, 0.587755),
    2: (0.0591351, 0.411908, 0),
    3: (0, 0.587755, 0),
    4: (1, 0.229057, 0.00124854),
    5: (1, 0.36075, 0),
    6: (0.587755, 0, 0),
    7: (0.620376, 0, 0.0502853),
    8: (1, 0.957607, 0.760489),
    9: (0.875801, 0.891845, 1),
    10: (1, 0.640408, 0.000514284),
    11: (1, 0.916208, 0.000183946),
}


# A combined type (0x00E3AA98) with only DaytimeRunning of its functions on is drawn at this
# level (scale x brightness; 0x008E6C80); with another of its functions on, at its scale.
RUNNING_LEVEL = {**dict.fromkeys(range(0x18, 0x1D), 0.2), 0x13: 1.0, 0x1D: 1.0}
VEH_COLOUR_BOOST = 5.0  # the mood's lamp tint: 5 in every gameplay mood (10 in Fog)


def lamp_level(type_byte: int, mask: int) -> float:
    """Scale x brightness of a lamp of this type with the Lua light mask `mask` on, steady
    (blinking left out). In free roam the mask is DaytimeRunning (4), plus Brakes (2) or
    Reverse (32) from the driver; nothing sets Headlights (1)."""
    if not 0 < type_byte < len(LIGHT_TYPE_MASK):
        return 0.0
    on = LIGHT_TYPE_MASK[type_byte] & mask
    if not on:
        return 0.0
    if type_byte in RUNNING_LEVEL and on == 4:
        return RUNNING_LEVEL[type_byte]
    return float(TYPE_SCALE[type_byte])


MASK_NAMES = {
    1: "Headlights",
    2: "Brakes",
    4: "DaytimeRunning",
    8: "LeftIndicator",
    16: "RightIndicator",
    32: "Reverse",
    64: "Siren",
    128: "DippedHeadlights",
    256: "FogLights",
}

HEAD, POSITION, TAIL, BRAKE, REVERSE, INDICATOR, FOG, BRAKE_IND, DRL_IND, LENS = (
    "head",
    "position",
    "tail",
    "brake",
    "reverse",
    "indicator",
    "fog",
    "brake_ind",
    "drl_ind",
    "lens",
)

# Forza technique -> lamp function. Side-specific names carry the side.
TECHNIQUE_FUNCTION: dict[str, tuple[str, str | None]] = {}


def _add(function: str, names: str, side: str | None = None) -> None:
    for name in names.split():
        TECHNIQUE_FUNCTION[name] = (function, side)


_add(HEAD, "head_light head_light2 hidhead xenonhead oldhead fullbeam lights_gls_hidhead lights_gls_oldhead")
_add(POSITION, "drlwhite drlwhiteswitch drlred drlorange slorange")
_add(
    TAIL,
    "tail_light tail_light_lod0 tail_light_on tail_light2 taillightst taillight2S drlbrakered "
    "drlbrakeorange lights_gls_tail_light lights_gls_taillightst lights_gls_taillight2S",
)
_add(BRAKE, "white_brake")
_add(REVERSE, "reverse_light reverse_light_lod0 brkreverse lights_gls_reverse_light")
_add(INDICATOR, "indicator_left lights_gls_indicator_left linred", "L")
_add(INDICATOR, "indicator_right lights_gls_indicator_right rinred", "R")
# lindtailside/rindtailside (tail, brake and indicator in one: the Corvette ZR1 09's four round
# lamps) brake: the cars that set them in ShaderSettings.xml give them a BrakeColor (Camaro ZL1
# 12, Cuda 426 71, Charger R/T 69, Explorer 10...; issue #103). As DRL + indicator (0x14/0x15)
# the ZR1 braked with 50 of its 630 cm2 of red lamps.
_add(BRAKE_IND, "brinl lindtailside", "L")
_add(BRAKE_IND, "brinr rindtailside", "R")
# Dual-intensity FH1 DRL / sidelight + indicator shaders: colour * primary * (0.5 + 0.5 * ind)
# (research/forza-lenses-re.md section 2; forza_render._FH1_DUAL_GLOW).
_add(DRL_IND, "drlinlorange drlinlred drlinlwhite slinlorange", "L")
_add(DRL_IND, "drlinrorange drlinrred drlinrwhite slinrorange", "R")
_add(FOG, "fogwhite fogred")
# Lenses take their function from their colour and position (legacy non-native path only): red at
# the rear is a tail lamp, amber an indicator, clear the nearest lamp of its cluster.
_add(LENS, "detail_glass_red detail_glass_amber detail_glass_clear detail_glass_fh4")
for _lamp in sorted({*fh4_lamps.FRONT.values(), *fh4_lamps.REAR.values(), "indicator_left", "indicator_right"}):
    TECHNIQUE_FUNCTION[fh4_lamps.EMITTING_LENS + _lamp] = TECHNIQUE_FUNCTION[_lamp]

# FH1 emitting low-beam headlamp techniques (`dynamicLights2.x`, research/forza-lenses-re.md §2).
# When an FH1 car has any of these, `head_light`/`head_light2` has no shader glow and is passive.
FH1_HEAD_EMITTERS = frozenset({"oldhead", "hidhead", "xenonhead", "lights_gls_oldhead", "lights_gls_hidhead"})

# Default colour per function (lenses and fog lamps use the technique's own).
FUNCTION_COLOUR = {
    HEAD: WHITE,
    POSITION: WHITE,
    TAIL: RED,
    BRAKE: RED,
    REVERSE: WHITE,
    INDICATOR: AMBER,
    FOG: WHITE,
    BRAKE_IND: RED,
    DRL_IND: AMBER,
}
TECHNIQUE_COLOUR = {
    "hidhead": XENON,
    "xenonhead": XENON,
    "lights_gls_hidhead": XENON,
    "drlred": RED,
    "drlorange": AMBER,
    "slorange": AMBER,
    "fogred": RED,
    "linred": RED,
    "rinred": RED,
    "drlinlred": RED,
    "drlinrred": RED,
    "lindtailside": RED,
    "rindtailside": RED,
    "drlbrakeorange": AMBER,
    "drlinlwhite": WHITE,
    "drlinrwhite": WHITE,
}

# Centre lamps (#430). A lamp piece (_pieces) that straddles the centre line, its corners on both
# sides of x = 0, is a centre lamp, side "C" (_on_centre_line); any other piece is the side its
# triangles are on. That is vanilla's convention (research/lights.md, "Centre lamps and the high
# stop lamp"): of the lamp pieces of the 150 vanilla vehicles' exterior entries, every red lamp
# that straddles x = 0 is one centre entry (0x02, one 0x0C fog), no tail lamp (0x18, 0x03) does,
# and lamps on one side near it are left and right pairs (Buggy_Boxy's head lamps at |x| 0.09 to
# 0.21, the 1968 Camaro's 0x03 at 0.15 to 0.29). The 0.3 m threshold this replaces made such
# Forza pairs centre lamps (the ARX-01b's tails at |x| 0.06 to 0.12, the Integra Type R's reverse
# lamps).
# TODO(fit, #512): FM4 centre tails outside the cabin still use the unsourced 8 cm rise.
# FM4 has no running state to distinguish a tail from a stop. On FH1 the lamp states decide.
HIGH_BRAKE_RISE = 0.08

# Group priority when the host has fewer light entries than the car has lamps;
# lower first. Groups that miss out share an entry of the same function and
# side, else of their fallback() function (same side first, then any side at the
# same end), else stay unlit. BRAKE_IND (FH1 lindtailside/rindtailside/brinl/brinr)
# is the car's rear indicator and shares priority 3 with INDICATOR / DRL_IND.
PRIORITY = {HEAD: 0, TAIL: 1, BRAKE: 2, INDICATOR: 3, DRL_IND: 3, BRAKE_IND: 3, REVERSE: 4, POSITION: 5, FOG: 6}


# Functions whose table type doesn't depend on the side: a left and a right lamp of one of these
# can share an entry (assign). Indicators and the combined types with one are per side.
SIDELESS = (HEAD, POSITION, TAIL, BRAKE, REVERSE, FOG)


def fallback(function: str, front: bool) -> str | None:
    """The function whose entry a lamp left without one shares: a
    brake-and-indicator lamp still brakes with the tail lamp, a position lamp
    lights with the head lamp (front) or the tail lamp (rear)."""
    if function == BRAKE_IND:
        return TAIL
    if function == POSITION:
        return HEAD if front else TAIL
    return None


def entry_places(upvh: bytes, offsets) -> dict:
    """Where each host light entry (its offset in `upvh`) sits as shipped: {offset: (front,
    side)}, front by its position's z (+z forward), side "L" (+x), "R" or "C". The entry's record
    hangs under the part at that place (headlamp parts and the front bumper at the front; tails
    under the body, boot or rear bumper).

    A centre entry is one that no other entry stands nearer to its mirror image (x -> -x) than
    itself (#430): vanilla's side entries come in mirrored pairs, its centre ones sit on the
    centre line. Of the 2,179 entries of the 150 vanilla vehicles, the centre lamps' entries are
    at |x| 0.002 m or less (the centroid of a lamp symmetric about x = 0), and every entry from
    0.05 m out has its mirror partner within 5 mm (the reverse lamps of 62, 172 and 288 at
    +-0.123, the sirens at +-0.075) except three lone siren and roof lamps (118 and 277 at +0.131,
    123 at -0.111). The 0.15 m threshold this replaces took those pairs for centre entries."""
    pos = {o: struct.unpack_from("<3f", upvh, o) for o in offsets}
    out = {}
    for o, (x, y, z) in pos.items():
        mirror, own = (-x, y, z), abs(2 * x)
        centre = all(math.dist(mirror, q) >= own for p, q in pos.items() if p != o)
        out[o] = (z > 0, "C" if centre else ("L" if x > 0 else "R"))
    return out


def _pair_entry(lamp, order, entries, taken, free, *, any_end: bool = False):
    """An entry freed by merging two distinct-slot SIDELESS lamps of one function and end.

    Tier 1 (`any_end=False`): merges a same-end non-HEAD SIDELESS pair (e.g. rear TAIL L+R
    or BRAKE C+L) so damage stays on `lamp`'s own end (#146).
    Tier 2 (`any_end=True`): last-resort merge across either end (including HEAD L+R last)
    when the host has zero free slots left anywhere and a real emitter would otherwise stay
    completely dead (e.g. MAZ_Miata_94 and BMW_2002Turbo_73 on 8-slot host 126)."""
    if not any_end and lamp.front:
        return None
    entry_by_id = {e[1]: e for e in entries}
    pairs = []
    for a in order:
        if a.light_id is None or a.function not in SIDELESS:
            continue
        if not any_end and (a.front != lamp.front or a.function == HEAD):
            continue
        for b in order:
            if (
                b is not a
                and b.light_id is not None
                and b.light_id != a.light_id
                and b.front == a.front
                and b.function == a.function
                and a.side < b.side
                and taken.get(entry_by_id.get(b.light_id)) is b
            ):
                pairs.append((a, b))
    if not pairs:
        return None

    def _pair_rank(p):
        fn = p[0].function
        prio = -1 if fn == HEAD else PRIORITY.get(fn, 9)
        return (p[0].front == lamp.front, prio, -p[0].area - p[1].area)

    a, b = max(pairs, key=_pair_rank)
    old_id = b.light_id
    entry = entry_by_id[old_id]
    del taken[entry]
    free.append(entry)
    for other in order:
        if other.light_id == old_id:
            other.light_id = a.light_id
    return entry


def _best_entry(lamp, candidates, place):
    """The candidate entry on the lamp's side (centre entries next, then any), first in table
    order; None without candidates."""
    for want in (lamp.side, "C", None):
        pick = next((e for e in candidates if want is None or place[e][1] == want), None)
        if pick is not None:
            return pick
    return None


HEAD_DAYTIME = 0x1D  # Headlights + DaytimeRunning
DAYTIME_SHARE = 0.25  # a front's own position lamps at least this share of its head lamps' area keep them 0x01


def type_byte(function: str, side: str) -> int:
    if function == HEAD:
        return 0x01
    if function == POSITION:
        return 0x03
    if function == TAIL:
        return 0x18
    if function == BRAKE:
        return 0x02
    if function == REVERSE:
        return 0x08
    if function == FOG:
        return 0x0C
    if function == INDICATOR:
        return 0x05 if side == "R" else 0x04
    if function == BRAKE_IND:
        return 0x1A if side == "R" else 0x19
    if function == DRL_IND:
        return 0x15 if side == "R" else 0x14
    raise ValueError(function)


def variant_byte(function: str) -> int:
    if function in (INDICATOR, BRAKE_IND, DRL_IND):
        return 2
    if function == BRAKE:
        return 1
    return 0


@dataclass
class Lamp:
    """One lamp: the triangles of one function on one side at one end.
    Position and direction come from the finest Forza LOD that has it."""

    function: str
    side: str  # "L" (DSF +x, the car's left), "R" or "C"
    front: bool
    colour: int
    per_lod: dict = field(default_factory=dict)  # lod -> [area, centre sum xyz, normal sum xyz, triangles]
    light_id: int | None = None  # host light entry id; vertices get id + 1
    cluster: int = 0  # 0 = the largest lamp of its function, side and end
    daytime: bool = False  # a head lamp that also lights with DaytimeRunning (0x1D; LampPlan.assign)
    popup: bool = False  # emitter on a moving pop-up headlamp pod (stays 0x01, open-pose table position)
    popup_position: tuple[float, float, float] | None = None

    def measure(self, lod: int, area: float, centre, normal) -> None:
        acc = self.per_lod.get(lod)
        if acc is None:
            acc = [0.0, [0.0, 0.0, 0.0], [0.0, 0.0, 0.0], 0]
            self.per_lod[lod] = acc
        acc[0] += area
        c_acc = acc[1]
        n_acc = acc[2]
        c_acc[0] += centre[0] * area
        c_acc[1] += centre[1] * area
        c_acc[2] += centre[2] * area
        n_acc[0] += normal[0] * area  # area-weighted, so small facets don't tilt it
        n_acc[1] += normal[1] * area
        n_acc[2] += normal[2] * area
        acc[3] += 1

    @property
    def _best(self):
        return self.per_lod[min(self.per_lod)] if self.per_lod else [0.0, [0.0, 0.0, 0.0], [0.0, 0.0, 0.0], 0]

    @property
    def area(self) -> float:
        return self._best[0]

    @property
    def triangles(self) -> int:
        return self._best[3]

    @property
    def key(self) -> tuple:
        return (self.function, self.side, self.front, self.cluster)

    @property
    def position(self) -> tuple[float, float, float]:
        best = self._best
        area, centre = best[0] or 1.0, best[1]
        return (centre[0] / area, centre[1] / area, centre[2] / area)

    @property
    def table_position(self) -> tuple[float, float, float]:
        """Position written into the UPVH light table (open pose for moving pop-up pods)."""
        return self.popup_position if self.popup_position is not None else self.position

    @property
    def direction(self) -> tuple[float, float, float]:
        if self.function == HEAD:
            return (0.0, 0.0, 1.0)
        n = self._best[2]
        length = math.sqrt(n[0] * n[0] + n[1] * n[1] + n[2] * n[2])
        if length < 1e-6:
            return (0.0, 0.0, 1.0 if self.front else -1.0)
        return (n[0] / length, n[1] / length, n[2] / length)

    @property
    def flags(self) -> int:
        return self.type << 24 | self.colour << 16 | variant_byte(self.function)

    @property
    def type(self) -> int:
        return HEAD_DAYTIME if self.function == HEAD and self.daytime else type_byte(self.function, self.side)


def _tri_geometry(pts, normals):
    a0, a1, a2 = pts[1][0] - pts[0][0], pts[1][1] - pts[0][1], pts[1][2] - pts[0][2]
    b0, b1, b2 = pts[2][0] - pts[0][0], pts[2][1] - pts[0][1], pts[2][2] - pts[0][2]
    cx, cy, cz = a1 * b2 - a2 * b1, a2 * b0 - a0 * b2, a0 * b1 - a1 * b0
    area = 0.5 * math.sqrt(cx * cx + cy * cy + cz * cz)
    centre = (
        (pts[0][0] + pts[1][0] + pts[2][0]) / 3,
        (pts[0][1] + pts[1][1] + pts[2][1]) / 3,
        (pts[0][2] + pts[1][2] + pts[2][2]) / 3,
    )
    normal = (
        normals[0][0] + normals[1][0] + normals[2][0],
        normals[0][1] + normals[1][1] + normals[2][1],
        normals[0][2] + normals[1][2] + normals[2][2],
    )
    return area, centre, normal


def _tri_geometry_arrays(pts_np, nrm_np):
    """Vectorized exact _tri_geometry over (T, 3, 3) float64 corner & normal arrays."""
    import numpy as np

    e1 = pts_np[:, 1] - pts_np[:, 0]
    e2 = pts_np[:, 2] - pts_np[:, 0]
    cx = e1[:, 1] * e2[:, 2] - e1[:, 2] * e2[:, 1]
    cy = e1[:, 2] * e2[:, 0] - e1[:, 0] * e2[:, 2]
    cz = e1[:, 0] * e2[:, 1] - e1[:, 1] * e2[:, 0]
    areas = 0.5 * np.sqrt(cx * cx + cy * cy + cz * cz)
    centres = (pts_np[:, 0] + pts_np[:, 1] + pts_np[:, 2]) / 3.0
    normals = nrm_np[:, 0] + nrm_np[:, 1] + nrm_np[:, 2]
    return areas, centres, normals


# TODO(fit, #515): metres between triangle centres that still belong to one lamp. No source: neither
# vanilla's lamps nor Forza's merge distances show a lamp distance (research/lights.md, #430).
CLUSTER_GAP = 0.2
CLEAR_LENS_REACH = 0.35  # m: how deep a lamp may lie behind a passive lens/cover (bind_native_optics)
CLEAR_PIECE_SNAP = 0.001  # m: clear lens, cover or reflector triangles with corners this close are one piece
CLEAR_SAME_PLANE = 0.01  # m: a lamp surface this far in front of a lens triangle still lies behind it
# Lens texel colour (texel_class): saturated texels whose hue (degrees from
# red towards yellow) is below LENS_RED_HUE are red, up to 60 amber. Fleet
# (finest LOD, mean texel per triangle): 99% of `detail_glass_red` triangles at
# the rear sit at -15 to +10, `detail_glass_amber` at the front mostly at 10 to
# 35 (out/brakes/lensfleet.py).
LENS_MIN_SATURATION = 0.35
# Texels this transparent are glass, whatever their colour: VAU_Agila_11's
# clear lens over its reverse lamps samples (123, 0, 0) at alpha 0, and Lights
# alpha is the glow mask, so they never glow red anyway.
LENS_MIN_ALPHA = 64
LENS_RED_HUE = 10.0
# A front `detail_glass_amber` lens this yellow (mean texel hue, degrees) is a selective-
# yellow head lamp cover, not an indicator: the Panoz Esperante GTLM's lexan (hue 49 to 51)
# over its head lamps. Front amber lenses over indicators sit at 0 to 35 in the roster (CHR_
# Cuda426_71's 43 next).
YELLOW_LENS_HUE = 45.0


def texel_class(texel) -> str | None:
    """ "red", "amber" or "white" (clear, grey, transparent or not red at
    all) for a mean texel (r, g, b, a); None without one."""
    if texel is None:
        return None
    r, g, b = texel[:3]
    hi, lo = max(r, g, b), min(r, g, b)
    if hi < 8 or (hi - lo) / hi < LENS_MIN_SATURATION or r < hi or texel[3] < LENS_MIN_ALPHA:
        return "white"
    return "red" if 60 * (g - b) / (hi - lo) < LENS_RED_HUE else "amber"


def yellow_lens(texel) -> bool:
    """Whether a mean lens texel (r, g, b, a) is a selective-yellow lens (YELLOW_LENS_HUE)."""
    if texel_class(texel) != "amber":
        return False
    r, g, b = texel[:3]
    return 60 * (g - b) / (max(r, g, b) - min(r, g, b)) >= YELLOW_LENS_HUE


def _sub_texel_pts(m, pool, sub, tris, w: int, h: int, dsf_materials):
    import numpy as np

    from dsfforza.formats.carbin import pool_arrays, sub_tri_array

    if isinstance(m, dsf_materials.TileWrapped):
        return [[(u * w, v * h) for u, v in dsf_materials.triangle_uv(m, [pool[i].uv0 for i in t])] for t in tris]
    t_arr = sub_tri_array(sub)
    if not len(t_arr):
        return np.empty((0, 3, 2), dtype=np.float64)
    uv0_arr = pool_arrays(pool)[2]
    x_off, x_scale, y_off, y_scale = m.uv_transform
    uv_t = uv0_arr[t_arr]
    pts = np.empty_like(uv_t)
    pts[:, :, 0] = (uv_t[:, :, 0] * x_scale + x_off) * w
    pts[:, :, 1] = (uv_t[:, :, 1] * y_scale + y_off) * h
    return pts


def texel_sampler(atlases):
    """(section, sub, triangle) -> the mean Forza texel (r, g, b, a) under one
    triangle of a Lights-texture subsection, else None. atlases: a
    forza_materials.AtlasCache of the car."""
    import numpy as np

    from dsfforza.convert import _geom, dsf_materials
    from dsfforza.convert import forza_materials as fm

    images: dict = {}
    materials: dict = {}
    # (id(section), id(sub)) -> (section, sub, {triangle: mean}): the texels
    # of all a subsection's triangles from one lookup (trim_art.triangles_texels: the same texels
    # as triangle_texels one by one), the first time one of them is asked for, and their means
    # (integer sums, exact in any order, over the count: what texels.mean(0) gives).
    found: dict = {}

    def _mean(section, sub, m, image, tri):
        """Mean texel as floats or None for one triangle."""
        h, w = image.shape[:2]
        pool = section.vertices_for(sub)
        key = (id(section), id(sub))
        if key not in found or found[key][0] is not section or found[key][1] is not sub:
            tris = [tuple(t) for t in sub.triangles()]
            pts = _sub_texel_pts(m, pool, sub, tris, w, h, dsf_materials)
            every, at = _geom.triangles_texels(image, pts)
            counts = np.diff(at)
            full = np.nonzero(counts)[0]
            means = {}
            if len(full):
                sums = np.add.reduceat(every, at[:-1][full], axis=0).astype(np.float64)
                means = dict(zip(full.tolist(), (sums / counts[full, None]).tolist(), strict=True))
            found[key] = (section, sub, {t: means.get(k) for k, t in enumerate(tris)})
        if tri not in found[key][2]:  # not one of the subsection's own triangles
            uvs = dsf_materials.triangle_uv(m, [pool[i].uv0 for i in tri])
            texels = _geom.triangle_texels(image, [(u * w, v * h) for u, v in uvs])
            return texels.mean(0).tolist() if len(texels) else None
        return found[key][2][tri]

    def sample(section, sub, tri):
        key = id(sub)
        if key not in materials:
            materials[key] = dsf_materials.resolve_lamp(section, sub, fm.classify, atlases)
        m = materials[key]
        if m.family != fm.LIGHTS or m.kind not in ("textured", "swatch"):
            return None
        if fm.LIGHTS not in images:
            try:
                w, h, rgba = atlases.get(fm.LIGHTS)
            except (FileNotFoundError, OSError):
                images[fm.LIGHTS] = None
            else:
                import numpy as np

                images[fm.LIGHTS] = np.frombuffer(bytes(rgba), dtype=np.uint8).reshape(h, w, 4)
        image = images[fm.LIGHTS]
        if image is None:
            return None
        mean = _mean(section, sub, m, image, tuple(tri))
        return tuple(mean) if mean is not None else None

    return sample


@dataclass
class Tri:
    sub: object
    k: int
    function: str
    side: str
    front: bool
    colour: int
    area: float
    centre: tuple
    normal: tuple
    lod: int
    pts: tuple = ()
    section: str = ""


def _inside_xy_batch(rs, corners, keys, z, *, skip_degen: bool = False, min_depth: float = -CLEAR_SAME_PLANE):
    """Batched equivalent of per-r _inside_xy + nearest depth lookup for a clear piece `rs`."""
    import numpy as np

    if not keys or not rs:
        return {}
    rc = np.array([r.centre for r in rs], dtype=np.float64)
    rx, ry, rz = rc[:, 0], rc[:, 1], rc[:, 2]
    front = rs[0].front
    # Piece-level AABB pre-filter over (x, y, z) trims candidate lamp triangles by 10-50x.
    x_lo, x_hi = float(rx.min()), float(rx.max())
    y_lo, y_hi = float(ry.min()), float(ry.max())
    z_lo, z_hi = float(rz.min()), float(rz.max())
    c_x = corners[:, :, 0]
    c_y = corners[:, :, 1]
    z_pad = max(-min_depth, 0.0)
    z_ok = (
        (z < z_hi + z_pad) & (z > z_lo - CLEAR_LENS_REACH)
        if front
        else (z > z_lo - z_pad) & (z < z_hi + CLEAR_LENS_REACH)
    )
    # Degenerate/collinear triangles evaluate d1==d2==d3==0 in _inside_xy even outside their XY AABB.
    degen = (
        np.abs((c_x[:, 1] - c_x[:, 0]) * (c_y[:, 2] - c_y[:, 0]) - (c_y[:, 1] - c_y[:, 0]) * (c_x[:, 2] - c_x[:, 0]))
        <= 1e-12
    )
    in_aabb = (
        (c_x.max(axis=1) >= x_lo) & (c_x.min(axis=1) <= x_hi) & (c_y.max(axis=1) >= y_lo) & (c_y.min(axis=1) <= y_hi)
    )
    cand = np.flatnonzero(z_ok & (~degen & in_aabb if skip_degen else (degen | in_aabb)))
    if not len(cand):
        return {}
    cc = corners[cand]
    zc = z[cand][None, :]
    ax, ay = cc[:, 0, 0][None, :], cc[:, 0, 1][None, :]
    bx, by = cc[:, 1, 0][None, :], cc[:, 1, 1][None, :]
    cx, cy = cc[:, 2, 0][None, :], cc[:, 2, 1][None, :]
    abx, aby = bx - ax, by - ay
    bcx, bcy = cx - bx, cy - by
    cax, cay = ax - cx, ay - cy
    got = {}
    step = max(1, 32768 // max(1, len(cand)))
    for s0 in range(0, len(rs), step):
        s1 = min(len(rs), s0 + step)
        x = rx[s0:s1, None]
        y = ry[s0:s1, None]
        zv = rz[s0:s1, None]
        depth = zv - zc if front else zc - zv
        d1 = abx * (y - ay) - aby * (x - ax)
        d2 = bcx * (y - by) - bcy * (x - bx)
        d3 = cax * (y - cy) - cay * (x - cx)
        inside = ((d1 >= 0) & (d2 >= 0) & (d3 >= 0)) | ((d1 <= 0) & (d2 <= 0) & (d3 <= 0))
        hit = (depth > min_depth) & (depth < CLEAR_LENS_REACH) & inside
        any_hit = hit.any(axis=1)
        if any_hit.any():
            rows = np.flatnonzero(any_hit)
            best = np.where(hit[rows], depth[rows], np.inf).argmin(axis=1)
            for row, bi in zip(rows.tolist(), best.tolist(), strict=True):
                got[id(rs[s0 + row])] = keys[int(cand[bi])]
    return got


def _pieces(triangles) -> list[list[int]]:
    """Indices of `triangles` (corner points) grouped into connected pieces: triangles with a
    corner within CLEAR_PIECE_SNAP of each other's are one piece."""
    n_tris = len(triangles)
    if not n_tris:
        return []
    import numpy as np

    arr = triangles if isinstance(triangles, np.ndarray) else np.asarray(triangles, dtype=np.float64)
    q = np.rint(arr / CLEAR_PIECE_SNAP).astype(np.int64)
    parent = list(range(n_tris))

    def root(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    seen: dict = {}
    if int(q.min()) >= -0x100000 and int(q.max()) < 0x100000:
        codes = ((q[:, :, 0] + 0x100000) << 42) | ((q[:, :, 1] + 0x100000) << 21) | (q[:, :, 2] + 0x100000)
        for n, (c0, c1, c2) in enumerate(codes.tolist()):
            for k in (c0, c1, c2):
                other = seen.get(k)
                if other is None:
                    seen[k] = n
                else:
                    ra, rb = root(n), root(other)
                    if ra != rb:
                        parent[ra] = rb
    else:
        for n, tri in enumerate(q.tolist()):
            for pt in tri:
                k = (pt[0], pt[1], pt[2])
                other = seen.get(k)
                if other is None:
                    seen[k] = n
                else:
                    ra, rb = root(n), root(other)
                    if ra != rb:
                        parent[ra] = rb
    groups: dict[int, list[int]] = {}
    for n in range(n_tris):
        groups.setdefault(root(n), []).append(n)
    return list(groups.values())


def _on_centre_line(pts_all) -> list[float | None]:
    """Per triangle (its corner points, DSF space): the |x| its piece (_pieces) reaches when the
    piece straddles the centre line, corners on both sides of x = 0, else None (centre lamps,
    #430)."""
    import numpy as np

    n_tris = len(pts_all)
    out: list[float | None] = [None] * n_tris
    if not n_tris:
        return out
    arr = pts_all if isinstance(pts_all, np.ndarray) else np.asarray(pts_all, dtype=np.float64)
    x_arr = arr[:, :, 0]
    for piece in _pieces(arr):
        px = x_arr[piece]
        lo_x = float(px.min())
        hi_x = float(px.max())
        if lo_x < 0 < hi_x:
            reach = max(-lo_x, hi_x)
            for k in piece:
                out[k] = reach
    return out


def _joined_centre(records, reach: dict) -> None:
    """A piece across the centre line that reaches out to the side lamps of its colour at its
    end (its |x| at least the innermost |x| of theirs, same LOD) is those lamps joined across
    the car, not a centre lamp: its triangles take the side they are on, as before #430 (the
    Charger 12's tail ring, which touches its tail lamps' pieces). Vanilla's centre lamps never
    do: all 81 non-siren lamps that straddle x = 0 at the rear of the 150 vanilla vehicles (high
    stops, centre reverse and fog lamps) stay inside the same-colour side lamps' inner edge, and
    vanilla draws a bar across the car as a left and a right lamp (no tail lamp straddles x = 0).
    reach: id(record) -> the |x| its piece reaches (_on_centre_line)."""
    inner: dict[tuple, float] = {}
    for r in records:
        if r.side in ("L", "R") and r.pts:
            key = (r.colour, r.front, r.lod)
            inner[key] = min(inner.get(key, math.inf), *(abs(q[0]) for q in r.pts))
    for r in records:
        if r.side == "C" and id(r) in reach and reach[id(r)] >= inner.get((r.colour, r.front, r.lod), math.inf):
            r.side = "L" if r.centre[0] > 0 else "R"


def _single_link(points, gap: float) -> list[list[int]]:
    """Indices of `points` grouped so that points closer than `gap` share a group."""
    if not points:
        return []
    from dsfforza import _accel

    roots = _accel.single_link(points, gap)
    if roots is not None:
        groups: dict[int, list[int]] = {}
        for i, r in enumerate(roots.tolist()):
            groups.setdefault(r, []).append(i)
        return list(groups.values())
    cells: dict[tuple, list[int]] = {}
    for i, p in enumerate(points):
        cells.setdefault(tuple(int(math.floor(c / gap)) for c in p), []).append(i)
    parent = list(range(len(points)))

    def root(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for (cx, cy, cz), members in cells.items():
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for dz in (-1, 0, 1):
                    for j in cells.get((cx + dx, cy + dy, cz + dz), ()):
                        for i in members:
                            if i < j and math.dist(points[i], points[j]) < gap:
                                parent[root(i)] = root(j)
    groups: dict[int, list[int]] = {}
    for i in range(len(points)):
        groups.setdefault(root(i), []).append(i)
    return list(groups.values())


def _high_brake(records, cabin_subs: set[int]) -> None:
    """FM4 centre window stops are brake-only. Keep the height fallback for other mounts."""

    def mean_y(rs):
        finest = min(r.lod for r in rs)
        rs = [r for r in rs if r.lod == finest]
        return sum(r.centre[1] * r.area for r in rs) / (sum(r.area for r in rs) or 1.0)

    centre = [r for r in records if r.function == TAIL and r.side == "C" and not r.front]
    sides = [r for r in records if r.function == TAIL and r.side != "C" and not r.front]
    # Preserve the original sample for the fallback. The same lamp can move between
    # interior and body across LODs (Kia Forte Koup). Only promote the cabin pieces
    # themselves on section evidence. Vanilla 249's window stop is 0x02, its sides
    # 0x18. See research/lamp-sources.md. Side lamps can also be on interior (MX-5).
    high = bool(centre and sides) and mean_y(centre) > mean_y(sides) + HIGH_BRAKE_RISE
    for r in centre:
        if id(r.sub) in cabin_subs or high:
            r.function = BRAKE


# FH1's tail techniques that glow only when braking: `BrakeColor x dynamicLightsAmount.x`
# (research/forza-lenses-re.md section 2, decoded from FH1's shaders and checked against the emulator),
# `lights_gls_tail_light` as the lamp of the same name. The others glow while running: `taillightst`
# (`TailLightColor x dynamicLights2.x`, lamps on), `taillight2S` (lerp of both, lamps on or braking),
# `l/rindtailside`, and their `lights_gls_*` glass. `white_brake` is a stop lamp already (BRAKE).
FH1_BRAKE_ONLY = ("tail_light", "tail_light_lod0", "tail_light_on", "tail_light2", "lights_gls_tail_light")


def _brake_only(records) -> None:
    """FH1 cars (#422 item 3, #430): a rear tail lamp triangle Forza lights only when braking is a
    stop lamp, DSF type 0x02 (Brakes), whatever its side; one Forza lights while running stays a
    tail lamp (0x18). Replaces the height rule (HIGH_BRAKE_RISE) on FH1 cars."""
    for r in records:
        if (
            not r.front
            and r.function == TAIL
            and r.sub.material.removeprefix(fh4_lamps.EMITTING_LENS) in FH1_BRAKE_ONLY
        ):
            r.function = BRAKE


def _mean_texel(section, sub, tris, texel):
    """Mean of texel (texel_sampler) over a subsection's triangles; None without one."""
    got = [t for tri in tris if (t := texel(section, sub, tri)) is not None]
    return tuple(sum(t[c] for t in got) / len(got) for c in range(4)) if got else None


REFLECTORS = ("textured_reflector", "reflector")
LAMP_COVERS = ("glass", "lights_glass", "lights_gls_noemit")  # = glass.LAMP_MATERIALS
HEAD_UNIT_DEPTH = 0.3  # m behind a headlight section's cover
HEAD_UNIT_PAD = 0.02  # m round its outline
# Head lamp sections: headlightL/R and their covers glassLHL/RHL (lexanLHL/RHL on race cars,
# forza_materials.glass_name), matched on the lower-case name.
HEAD_SECTION = re.compile(r"headlight|glass[lr]hl")


def _is_coloured_lamp_cover(section, sub, tris, texel) -> bool:
    """Whether a textured headlight-section lamp cover (`lights_glass`, `lights_gls_noemit`) is
    coloured red or amber (e.g. a corner turn signal or side marker), not a clear or selective-
    yellow headlight cover. Plain untextured `glass` ignores `Lights.xds` UVs and is never skipped."""
    if texel is None or sub.material == "glass":
        return False
    mean = _mean_texel(section, sub, tris, texel)
    return texel_class(mean) in ("red", "amber") and not yellow_lens(mean)


def _bare_head_boxes(sections, place, mid_z: float, heads, texel, cover_materials=LAMP_COVERS) -> list[tuple]:
    """Axis-aligned search boxes behind clear headlight-section covers that hold no head lamp."""
    import numpy as np

    boxes = []
    for section in sections:
        if not HEAD_SECTION.match(glass_name(section.name)):
            continue
        for sub in section.subsections:
            if sub.material not in cover_materials:
                continue
            tris = list(sub.triangles())
            if not tris or _is_coloured_lamp_cover(section, sub, tris, texel):
                continue
            pool = section.vertices_for(sub)
            pts = np.array([place.point(pool[i].position) for t in tris for i in t]).reshape(-1, 3)
            if not len(pts) or pts[:, 2].mean() <= mid_z:
                continue
            # One box per side: a section may hold both covers.
            for side in (pts[:, 0] > 0, pts[:, 0] <= 0):
                if side.sum() < 3:
                    continue
                q = pts[side]
                lo = q.min(0) - (HEAD_UNIT_PAD, HEAD_UNIT_PAD, HEAD_UNIT_DEPTH)
                hi = q.max(0) + HEAD_UNIT_PAD
                if not (((heads >= lo) & (heads <= hi)).all(1)).any():
                    boxes.append((lo, hi))
    return boxes


def _filter_bare_head_reflectors(candidates: list[Tri], sections, texel) -> list[Tri]:
    """Drop amber/red corner turn-signal and side-marker reflectors from `_bare_head_units`
    candidates: any subsection whose candidate triangles inside the cover boxes are red/amber
    on average (e.g. `BMW_E36M3_97` clear-lens corner signals with silver rim highlights,
    `BMW_M635CSi_84`, `LEX_GS350_13`, `MAS_GranTurismoMC_10`), plus individual red/amber
    triangles inside a shared white reflector."""
    if texel is None or not candidates:
        return candidates
    sub_sec = {id(sub): section for section in sections for sub in section.subsections}
    sub_tris: dict[int, list] = {}
    tri_texels: list[tuple[float, float, float, float] | None] = []
    by_sub: dict[int, list[tuple[float, float, float, float]]] = {}
    for r in candidates:
        sid = id(r.sub)
        tris = sub_tris.get(sid)
        if tris is None:
            tris = list(r.sub.triangles())
            sub_tris[sid] = tris
        t = texel(sub_sec[sid], r.sub, tris[r.k])
        tri_texels.append(t)
        if t is not None:
            by_sub.setdefault(sid, []).append(t)
    coloured_subs = {
        sid
        for sid, ts in by_sub.items()
        if texel_class((*(sum(t[c] for t in ts) / len(ts) for c in range(3)), 255)) in ("red", "amber")
    }
    return [
        r
        for r, t in zip(candidates, tri_texels, strict=True)
        if id(r.sub) not in coloured_subs and (t is None or texel_class((*t[:3], 255)) not in ("red", "amber"))
    ]


def _bare_head_units(sections, place, mid_z: float, records, texel=None, cover_materials=LAMP_COVERS) -> list[Tri]:
    """Head-lamp triangles for the head lamp units of a car that draws its head lamps elsewhere
    with a head lamp technique: the front reflectors (any section) behind a headlight
    section's clear cover (headlightL/R, glassLHL/RHL; up to HEAD_UNIT_DEPTH behind it, inside
    its outline) with no head lamp triangle in it. The Ford Mustang GT 05's round bowls are a
    tiling textured_reflector in `body` under the plain glass of headlightL/R, and its only
    head lamp technique is the head_light under the amber bumper lenses, so the bowls got no
    light byte and never glowed (issue #158).

    Coloured (red/amber) textured covers and red/amber opaque reflectors are corner turn signals
    or side markers (e.g. BMW M635CSi 84, BMW E36 M3 97, AMC Pacer 77, Lexus GS350 13,
    Maserati GranTurismo MC 10, Focus RS500 10) and are never promoted to white headlights."""
    import numpy as np

    heads = np.array([r.centre for r in records if r.function == HEAD and r.front]).reshape(-1, 3)
    boxes = _bare_head_boxes(sections, place, mid_z, heads, texel, cover_materials=cover_materials)
    if not boxes:
        return []
    candidates = [
        r
        for r in _front_tris(sections, REFLECTORS, place, mid_z)
        if any(((np.array(r.centre) >= lo) & (np.array(r.centre) <= hi)).all() for lo, hi in boxes)
    ]
    return [
        Tri(r.sub, r.k, HEAD, "L" if r.centre[0] > 0 else "R", True, WHITE, r.area, r.centre, r.normal, r.lod, r.pts)
        for r in _filter_bare_head_reflectors(candidates, sections, texel)
    ]


def _front_tris(
    sections, materials, place, mid_z: float, reach: dict | None = None, skip_subs: frozenset = frozenset()
) -> list[Tri]:
    """Head lamp triangles from the front triangles of these sections' subsections of these
    materials, side by their piece (_on_centre_line). reach: id(Tri) -> the |x| a centre piece
    reaches is added here (_joined_centre)."""
    out = []
    for section in sections:
        for sub in section.subsections:
            if sub.material not in materials or id(sub) in skip_subs:
                continue
            pool = section.vertices_for(sub)
            tris = list(sub.triangles())
            if not tris:
                continue
            pts_all = [[place.point(pool[i].position) for i in t] for t in tris]
            on_centre = _on_centre_line(pts_all)
            for k, (t, pts) in enumerate(zip(tris, pts_all)):
                area, centre, normal = _tri_geometry(pts, [place.normal(pool[i].normal) for i in t])
                if centre[2] <= mid_z:
                    continue
                side = "C" if on_centre[k] is not None else ("L" if centre[0] > 0 else "R")
                out.append(Tri(sub, k, HEAD, side, True, WHITE, area, centre, normal, sub.lod, tuple(pts)))
                if reach is not None and on_centre[k] is not None:
                    reach[id(out[-1])] = on_centre[k]
    return out


def _promote_fm4_bare_heads(sections, place, mid_z: float, records: list[Tri], reach: dict, native_lenses, texel):
    """Promote front headlamp reflector bowls ONLY on FM4 LODs that have NO `head_light*`
    emitting technique at all (e.g. POR_7_RSSpyder_08, POR_16_RSSpyder_08 LOD 1,
    CHE_CorvetteGS_10, PEU_3_905EVO_93). Passive glass covers (MIT_HKS_06) are never promoted."""
    all_lods = sorted({sub.lod for s in sections for sub in s.subsections})
    bare_lods = {lod for lod in all_lods if not any(r.function == HEAD and r.front and r.lod == lod for r in records)}
    if not bare_lods:
        return []
    head_secs = [s for s in sections if HEAD_SECTION.match(glass_name(s.name))]
    refl_all = _front_tris(head_secs, REFLECTORS, place, mid_z, reach, skip_subs=native_lenses)
    added: list[Tri] = []
    cover_mats = (*LAMP_COVERS, "detail_glass_clear")
    for lod in sorted(bare_lods):
        refl = [r for r in refl_all if r.lod == lod]
        bare = [
            r
            for r in _bare_head_units(
                sections,
                place,
                mid_z,
                [r for r in records if r.lod == lod] + refl,
                texel=texel,
                cover_materials=cover_mats,
            )
            if r.lod == lod
        ]
        added.extend(refl)
        added.extend(bare)
    return added


@dataclass
class LampPlan:
    """Lamp per Forza triangle, and the host light entries the lamps use.

    Build with `LampPlan.build(sections, place, mid_z)`, then `assign(upvh)`.
    `s9(sub, k, s9)` gives a triangle's vertex semantic-9 bytes with the light
    byte set; `patch_upvh(upvh)` rewrites the light table."""

    lamps: dict = field(default_factory=dict)  # key -> Lamp
    tri_lamp: dict = field(default_factory=dict)  # (id(sub), triangle index) -> lamp key
    unlit: list = field(default_factory=list)  # lamp keys that got no entry
    slots: list = field(default_factory=list)  # per host light entry: (offset, id, Lamp | None)
    optics_tri_lamp: dict = field(default_factory=dict)  # (id(sub), tri_idx) -> lamp key (non-emitting shatter/s9 only)

    @classmethod
    def build(
        cls,
        sections,
        place,
        mid_z: float,
        texel=None,
        *,
        fh1: bool = False,
        native_lenses: frozenset = frozenset(),
        popup_transforms: dict | None = None,
        popup_stowed: frozenset[str] = frozenset(),
        popup_raised: frozenset[str] = frozenset(),
    ) -> LampPlan:
        """Native v4 GPU lamp planning: use Forza's emitting techniques as ground truth.

        Passive optical layers (`detail_glass_*`, `lights_glass`, `glass`, `lights_gls_noemit`,
        `textured_reflector`, `reflector`) never create lamps or steal UPVH slots here; they only
        receive broken-lamp shatter `s9.byte2` later via `bind_native_optics()`. Only genuine
        bare-headlight FM4 LODs (with zero `head_light*` emitter) promote front reflector bowls.

        sections: Forza body sections (all LODs). place: forza2dsf.Placement.
        mid_z: DSF z of the wheelbase midpoint (front lamps are ahead of it).
        texel: (section, sub, triangle) -> mean Forza texel or None (`texel_sampler`); used on
        bare-headlight FM4 cars to reject red/amber corner covers and reflectors.
        fh1: the car is FH1's, whose tail techniques' lamp states say which rear lamps brake only
        (`_brake_only`); FM4 uses the cabin section and a height fallback (`_high_brake`, #512).
        """
        plan = cls()
        has_fh1_head_emitter = fh1 and any(
            sub.material.removeprefix(fh4_lamps.EMITTING_LENS).lower() in FH1_HEAD_EMITTERS
            for s in sections
            for sub in s.subsections
        )
        records: list[Tri] = []
        reach: dict = {}
        from dsfforza.formats import carbin

        for section in sections:
            for sub in section.subsections:
                mat = sub.material.removeprefix(fh4_lamps.EMITTING_LENS)
                if fh1 and (mat == "fullbeam" or (has_fh1_head_emitter and mat in ("head_light", "head_light2"))):
                    continue
                entry = TECHNIQUE_FUNCTION.get(mat)
                if entry is None or entry[0] == LENS:
                    continue
                function, named_side = entry
                t_arr = carbin.sub_tri_array(sub)
                if not len(t_arr):
                    continue
                pos_arr, nrm_arr = carbin.pool_arrays(section.vertices_for(sub))[:2]
                p_fn = getattr(place, "points_array", None)
                if p_fn is not None:
                    pts_np = p_fn(pos_arr)[t_arr]
                    nrm_np = (nrm_arr * (-1.0, 1.0, -1.0))[t_arr]
                else:
                    import numpy as np

                    pts_np = np.array(
                        [[place.point(p) for p in tri] for tri in pos_arr[t_arr].tolist()], dtype=np.float64
                    )
                    nrm_np = np.array(
                        [[place.normal(n) for n in tri] for tri in nrm_arr[t_arr].tolist()], dtype=np.float64
                    )
                on_centre = _on_centre_line(pts_np)
                areas_a, cents_a, nrms_a = _tri_geometry_arrays(pts_np, nrm_np)
                colour = TECHNIQUE_COLOUR.get(mat, FUNCTION_COLOUR.get(function, WHITE))
                pts_rows = pts_np.tolist()
                areas_l = areas_a.tolist()
                cents_l = cents_a.tolist()
                nrms_l = nrms_a.tolist()
                is_popup_stowed = function == HEAD and section.name in popup_stowed
                for k in range(len(t_arr)):
                    c_row = cents_l[k]
                    centre = (c_row[0], c_row[1], c_row[2])
                    front = centre[2] > mid_z
                    if (function == HEAD and not front) or is_popup_stowed:
                        continue
                    r = pts_rows[k]
                    pts_t = ((r[0][0], r[0][1], r[0][2]), (r[1][0], r[1][1], r[1][2]), (r[2][0], r[2][1], r[2][2]))
                    n_row = nrms_l[k]
                    normal = (n_row[0], n_row[1], n_row[2])
                    oc = on_centre[k]
                    side = named_side or ("C" if oc is not None else ("L" if centre[0] > 0 else "R"))
                    c = (WHITE if front else RED) if (function == POSITION and mat not in TECHNIQUE_COLOUR) else colour
                    records.append(
                        Tri(sub, k, function, side, front, c, areas_l[k], centre, normal, sub.lod, pts_t, section.name)
                    )
                    if side == "C" and oc is not None:
                        reach[id(records[-1])] = oc
        if not fh1:
            records += _promote_fm4_bare_heads(sections, place, mid_z, records, reach, native_lenses, texel)
        _joined_centre(records, reach)
        if fh1:
            _brake_only(records)
        else:
            cabin_subs = {id(sub) for s in sections if s.name.lower() == "interior" for sub in s.subsections}
            _high_brake(records, cabin_subs)
        plan._cluster(records, popup_transforms=popup_transforms, popup_raised=popup_raised)
        return plan

    def _cluster(
        self,
        records,
        *,
        popup_transforms: dict | None = None,
        popup_raised: frozenset[str] = frozenset(),
    ) -> None:
        """Group triangles by (function, side, end) and split each group into
        lamps CLUSTER_GAP apart on its finest LOD: a side repeater is not the
        headlamp's indicator, a bumper driving lamp not the headlamp. Other
        LODs' triangles join the nearest lamp of their group.

        When `popup_transforms` or `popup_raised` is supplied, triangles on moving
        or swapped pop-up headlamp sections are clustered separately from stationary
        sections so they keep their own damage parent, stay 0x01 (Headlights-only),
        and record their open-pose table position (#122).
        """
        popups = popup_transforms or {}
        raised = popup_raised or frozenset()
        has_raised_head = any(r.function == HEAD and r.front and r.section in raised for r in records)
        # Hideaway cover-only swap (e.g. CHE_CamaroZ28_69): `<base>up` holds only the
        # retracted doors, while fixed `HEAD` emitters sit behind `<base>down` in `body`.
        # Keep those covered front `HEAD` emitters 0x01 (never glowing through closed doors).
        cover_only_swap = bool(raised) and not has_raised_head
        groups: dict[tuple, list] = {}
        for r in records:
            groups.setdefault((r.function, r.side, r.front), []).append(r)
        for (function, side, front), rs in groups.items():
            sub_groups: dict[str | None, list] = {}
            for r in rs:
                tag = r.section if (r.section in popups or r.section in raised) else None
                sub_groups.setdefault(tag, []).append(r)
            lamps_with_tag: list[tuple[Lamp, str | None]] = []
            for tag, srs in sub_groups.items():
                finest = min(r.lod for r in srs)
                base = [r for r in srs if r.lod == finest]
                is_popup = tag is not None or (cover_only_swap and function == HEAD and front)
                for members in _single_link([r.centre for r in base], CLUSTER_GAP):
                    lamp = Lamp(function, side, front, base[members[0]].colour, popup=is_popup)
                    for m in members:
                        lamp.measure(finest, base[m].area, base[m].centre, base[m].normal)
                    lamps_with_tag.append((lamp, tag))
            # The main lamp first: the largest, but for indicators the one at the
            # car's end (the headlamp or tail-lamp indicator, not the side repeater).
            lamps_with_tag.sort(key=lambda item: -abs(item[0].position[2]) if function == INDICATOR else -item[0].area)
            anchors_by_tag: dict[str | None, list[tuple[Lamp, tuple]]] = {}
            for n, (lamp, tag) in enumerate(lamps_with_tag):
                lamp.cluster = n
                self.lamps[lamp.key] = lamp
                anchors_by_tag.setdefault(tag, []).append((lamp, lamp.position))
            for tag, srs in sub_groups.items():
                finest = min(r.lod for r in srs)
                anchors = anchors_by_tag[tag]
                for r in srs:
                    lamp = min(anchors, key=lambda a: math.dist(a[1], r.centre))[0]
                    if r.lod != finest:
                        lamp.measure(r.lod, r.area, r.centre, r.normal)
                    self.tri_lamp[(id(r.sub), r.k)] = lamp.key
            for lamp, tag in lamps_with_tag:
                if tag is not None and tag in popups:
                    mat = popups[tag]
                    px, py, pz = lamp.position
                    ox = float(mat[0, 0] * px + mat[0, 1] * py + mat[0, 2] * pz + mat[0, 3])
                    oy = float(mat[1, 0] * px + mat[1, 1] * py + mat[1, 2] * pz + mat[1, 3])
                    oz = float(mat[2, 0] * px + mat[2, 1] * py + mat[2, 2] * pz + mat[2, 3])
                    lamp.popup_position = (ox, oy, oz)

    def drawn_lamps(self) -> list[Lamp]:
        """Nonempty groups with emitting triangles, in existing entry priority order (#264)."""
        drawn = set(self.tri_lamp.values())
        return sorted(
            (l for k, l in self.lamps.items() if l.area and k in drawn),
            key=lambda l: (PRIORITY.get(l.function, 9) + 10 * min(l.cluster, 1), not l.front, l.side),
        )

    # -- host light entries --
    def assign(self, upvh: bytes) -> LampPlan:
        """Give lamps the host's light entries, most important first, each an
        entry at its own end of the host and on its own side (entry_places). A
        lamp breaks with its entry's panel: the game breaks a light when the part
        its record hangs under is damaged, so a head lamp on an entry the host
        used for a tail lamp broke in rear collisions and not in front ones
        (issue #132). Lamps left over share an entry of the same function, end
        and side if there is one (their geometry lights with it), else a
        fallback lamp's at their end; only then a free entry at the other end;
        else they stay unlit."""
        from dsfforza.formats import upvh as uv

        h = uv.parse(upvh)
        base = h.offsets["lights"]
        entries = []
        for i in range(h.counts["lights"]):
            o = base + i * 0x40
            entries.append((o, struct.unpack_from("<I", h.data, o + 40)[0]))
        at = entry_places(h.data, [e[0] for e in entries])
        place = {e: at[e[0]] for e in entries}
        order = self.drawn_lamps()
        free = list(entries)
        taken = {}

        def take(lamp, entry):
            free.remove(entry)
            lamp.light_id = entry[1]
            taken[entry] = lamp

        def same_partner(lamp):
            """A lit lamp whose entry this one can share with identical lighting behaviour: same
            function, end and side, else same function and end when SIDELESS."""
            lit = [l for l in order if l.light_id is not None and l.front == lamp.front]
            twin = next((l for l in lit if l.function == lamp.function and l.side == lamp.side), None)
            if twin is None and lamp.function in SIDELESS:
                twin = next((l for l in lit if l.function == lamp.function), None)
            return twin

        def fallback_partner(lamp):
            """A lit lamp of `lamp`'s fallback function at the same end (same side first)."""
            other = fallback(lamp.function, lamp.front)
            if other is None:
                return None
            near = [l for l in order if l.light_id is not None and l.front == lamp.front and l.function == other]
            return next((l for l in near if l.side == lamp.side), near[0] if near else None)

        # Most important first, each an entry at its end. A real emitter with none left there frees
        # an own-end slot via _pair_entry, else takes a free opposite-end slot, else last-resort
        # cross-end pairing (only when a car has more real functions than host slots). FOG never
        # pairs or crosses ends (#146); POSITION falls back to HEAD/TAIL at its own end (#250).
        for lamp in order:
            pick = _best_entry(lamp, [e for e in free if place[e][0] == lamp.front], place)
            if pick is None and same_partner(lamp) is None and lamp.function not in (FOG, POSITION):
                pick = (
                    _pair_entry(lamp, order, entries, taken, free)
                    or _best_entry(lamp, free, place)
                    or _pair_entry(lamp, order, entries, taken, free, any_end=True)
                )
            if pick is not None:
                take(lamp, pick)
        for lamp in order:
            if lamp.light_id is None:
                twin = same_partner(lamp) or fallback_partner(lamp)
                if twin is not None:
                    lamp.light_id = twin.light_id
                else:
                    self.unlit.append(lamp.key)
        self.slots = [(o, lid, taken.get((o, lid))) for o, lid in entries]
        self.set_daytime(order, [l for _, _, l in self.slots if l is not None])
        return self

    @staticmethod
    def set_daytime(order: list[Lamp], owners: list[Lamp]) -> None:
        # Day-time running: a front without lamps of its own that light with
        # DaytimeRunning gets head lamps that do (0x1D, Headlights +
        # DaytimeRunning), as 31 vanilla vehicles draw theirs; the other vanilla
        # cars but 10 have white position lamps (0x03) in their head-lamp
        # clusters. Forza's lamps mostly have no position-lamp technique, so
        # ported head lamps (0x01) stayed dark by day while vanilla cars' glowed
        # (player report; 66 of 573 ported cars had a front DRL lamp).
        # A position lamp a fraction the head lamp's size doesn't count
        # (CHR_Cuda426_71: 10 triangles beside 109).
        # The choice is the car's, not each side's: 136 of the 137 vanilla
        # vehicles with a head lamp entry on each side give both the same type
        # (104 0x01, 31 0x1D, one both on each side; the RUF CTR3 alone mixes 0x01
        # and 0x1D, with a DRL entry on each side). Per side, the BMW M3 E92 08's
        # left `drlinrwhite` (a side named by the indicator it follows: right, in
        # Forza's shader) and the Bugatti EB110 SS's right-only LOD 5 `drlwhite`
        # lit one head lamp by day and not the other (#573).
        entered = {id(l) for l in owners}
        running = sum(l.area for l in order if l.front and l.function in (POSITION, DRL_IND) and id(l) in entered)
        daytime = running < DAYTIME_SHARE * sum(l.area for l in order if l.front and l.function == HEAD)
        for lamp in order:
            if lamp.function == HEAD and lamp.front and not lamp.popup:
                lamp.daytime = daytime

    def _assigned_lamp_surfaces(self, sections, place, mid_z: float, optics_subs: set[int] | frozenset[int]):
        """Collect (surface_cache, own, by_end_side) of already-assigned backing lamps."""
        import numpy as np

        surfaces: dict[tuple[int, bool], tuple[list, list]] = {}
        own: dict[tuple[str, int, bool], set] = {}
        from dsfforza.formats import carbin

        by_end_side: dict[tuple[bool, str], set] = {}
        p_fn = getattr(place, "points_array", None)
        for section in sections:
            for sub in section.subsections:
                sid = id(sub)
                if sid in optics_subs:
                    continue
                emit_map = self.emit_light_map_by_id(sid)
                if not emit_map:
                    continue
                t_arr = carbin.sub_tri_array(sub)
                if not len(t_arr):
                    continue
                pos_arr = carbin.pool_arrays(section.vertices_for(sub))[0]
                placed = p_fn(pos_arr) if p_fn is not None else None
                pts_np = placed[t_arr] if placed is not None else None
                for k in sorted(emit_map):
                    key = self.tri_lamp[(sid, k)]
                    lamp = self.lamps[key]
                    if pts_np is not None:
                        r = pts_np[k].tolist()
                        pts = ((r[0][0], r[0][1], r[0][2]), (r[1][0], r[1][1], r[1][2]), (r[2][0], r[2][1], r[2][2]))
                    else:
                        t = t_arr[k]
                        pts = tuple(place.point(pos_arr[i].tolist()) for i in t)
                    front = (pts[0][2] + pts[1][2] + pts[2][2]) / 3.0 > mid_z
                    s_pts, s_keys = surfaces.setdefault((sub.lod, front), ([], []))
                    s_pts.append(pts)
                    s_keys.append(key)
                    own.setdefault((section.name, sub.lod, front), set()).add(key)
                    by_end_side.setdefault((front, lamp.side), set()).add(key)
        surface_cache: dict[tuple[int, bool], tuple[np.ndarray, list, np.ndarray]] = {}
        for sk, (pts_list, key_list) in surfaces.items():
            arr = np.array(pts_list, dtype=np.float64).reshape(-1, 3, 3)
            surface_cache[sk] = (arr, key_list, arr[:, :, 2].mean(1))
        return surface_cache, own, by_end_side

    def _bind_optics_piece(self, rs, corners, keys, z, sec_keys, same_side) -> None:
        import numpy as np

        got = _inside_xy_batch(rs, corners, keys, z)
        behind = set(got.values())
        if not behind and sec_keys:
            sec_pos = {k: self.lamps[k].position for k in sec_keys}
            behind = {k for k, pos in sec_pos.items() if any(math.dist(pos, r.centre) < CLEAR_LENS_REACH for r in rs)}
        if not behind:
            pts = np.array([r.pts for r in rs], dtype=np.float64).reshape(-1, 3)
            lo, hi = pts.min(0), pts.max(0)
            c_lo, c_hi = corners.min(1), corners.max(1)
            hit = (
                (c_lo[:, 0] < hi[0])
                & (c_hi[:, 0] > lo[0])
                & (c_lo[:, 1] < hi[1])
                & (c_hi[:, 1] > lo[1])
                & (c_hi[:, 2] > lo[2] - CLEAR_LENS_REACH)
                & (c_lo[:, 2] < hi[2] + CLEAR_LENS_REACH)
            )
            behind = {keys[i] for i in np.nonzero(hit)[0]}
        if not behind and same_side:
            side_pos = {k: self.lamps[k].position for k in same_side}
            behind = {k for k, pos in side_pos.items() if any(math.dist(pos, r.centre) < CLEAR_LENS_REACH for r in rs)}
        if not behind:
            return
        sid = id(rs[0].sub)
        behind_pos = [(k, self.lamps[k].position) for k in behind]
        for r in rs:
            key = got.get(id(r))
            if key is None:
                rc = r.centre
                key = min(behind_pos, key=lambda kp: (math.dist(kp[1], rc), kp[0]))[0]
            self.optics_tri_lamp[(sid, r.k)] = key

    def bind_native_optics(self, sections, place, mid_z: float, optics_subs: set[int] | frozenset[int]) -> LampPlan:
        """Assign s9.byte2 (`lightId + 1`) to non-emitting native-optics triangles (detail_glass_*,
        lights_glass, lamp-cover glass, passive reflectors, lights_gls_noemit) strictly for
        broken-lamp shatter (`decalA`), NEVER for emission (v4 FORZA_LampCover reads uniform MARP
        slot constants in the VS; FORZA_LampBacking resolves glow only from `emit_light_map`).

        Populates only `self.optics_tri_lamp`, leaving `self.lamps`, `self.tri_lamp`, `self.slots`,
        `report()`, and `patch_upvh()` untouched."""
        self.optics_tri_lamp.clear()
        self.__dict__.pop("_by_sub_light", None)
        self.__dict__.pop("_by_sub_emit_light", None)
        if not optics_subs or not self.tri_lamp:
            return self
        surface_cache, own, by_end_side = self._assigned_lamp_surfaces(sections, place, mid_z, optics_subs)
        if not surface_cache:
            return self

        from dsfforza.formats import carbin

        p_fn = getattr(place, "points_array", None)
        for section in sections:
            for sub in section.subsections:
                if id(sub) not in optics_subs:
                    continue
                t_arr = carbin.sub_tri_array(sub)
                if not len(t_arr):
                    continue
                pos_arr, nrm_arr = carbin.pool_arrays(section.vertices_for(sub))[:2]
                if p_fn is not None:
                    pts_np = p_fn(pos_arr)[t_arr]
                    nrm_np = (nrm_arr * (-1.0, 1.0, -1.0))[t_arr]
                else:
                    import numpy as np

                    pts_np = np.array(
                        [[place.point(p) for p in tri] for tri in pos_arr[t_arr].tolist()], dtype=np.float64
                    )
                    nrm_np = np.array(
                        [[place.normal(n) for n in tri] for tri in nrm_arr[t_arr].tolist()], dtype=np.float64
                    )
                areas_a, cents_a, nrms_a = _tri_geometry_arrays(pts_np, nrm_np)
                pts_rows = pts_np.tolist()
                areas_l = areas_a.tolist()
                cents_l = cents_a.tolist()
                nrms_l = nrms_a.tolist()
                by_end: dict[tuple[bool, str], list[Tri]] = {}
                for k in range(len(t_arr)):
                    r = pts_rows[k]
                    pts = ((r[0][0], r[0][1], r[0][2]), (r[1][0], r[1][1], r[1][2]), (r[2][0], r[2][1], r[2][2]))
                    c_row = cents_l[k]
                    centre = (c_row[0], c_row[1], c_row[2])
                    n_row = nrms_l[k]
                    normal = (n_row[0], n_row[1], n_row[2])
                    front = centre[2] > mid_z
                    side = "L" if centre[0] > 0 else "R"
                    by_end.setdefault((front, side), []).append(
                        Tri(sub, k, LENS, side, front, WHITE, areas_l[k], centre, normal, sub.lod, pts)
                    )
                for (front, side), group in by_end.items():
                    surf = surface_cache.get((sub.lod, front))
                    if surf is None:
                        cands = [sl for (sl, sf) in surface_cache if sf == front]
                        surf = surface_cache[(min(cands, key=lambda sl: abs(sl - sub.lod)), front)] if cands else None
                    if surf is None:
                        continue
                    corners, keys, z = surf
                    sec_keys = own.get((section.name, sub.lod, front), set())
                    same_side = by_end_side.get((front, side), set()) | by_end_side.get((front, "C"), set())
                    for members in _pieces([r.pts for r in group]):
                        self._bind_optics_piece(
                            [group[m] for m in members],
                            corners,
                            keys,
                            z,
                            sec_keys,
                            same_side,
                        )
        return self

    def light_byte(self, sub, k) -> int:
        key = self.tri_lamp.get((id(sub), k))
        if key is None:
            key = self.optics_tri_lamp.get((id(sub), k))
        if key is None:
            return 0
        lamp = self.lamps.get(key)
        return 0 if lamp is None or lamp.light_id is None else lamp.light_id + 1

    def emit_light_map(self, sub) -> dict[int, int] | None:
        """{tri_index: light_byte} for emitting triangles of `sub` (`tri_lamp` only, excluding
        shatter-only `optics_tri_lamp` bindings), or None if no triangles emit."""
        return self.emit_light_map_by_id(id(sub))

    def emit_light_map_by_id(self, sid: int) -> dict[int, int] | None:
        by_sub = self.__dict__.get("_by_sub_emit_light")
        if by_sub is None:
            by_sub = {}
            lamps = self.lamps
            for (sub_id, k), key in self.tri_lamp.items():
                lamp = lamps.get(key)
                if lamp is not None and lamp.light_id is not None:
                    by_sub.setdefault(sub_id, {})[k] = lamp.light_id + 1
            self._by_sub_emit_light = by_sub
        return by_sub.get(sid)

    def sub_light_map(self, sub) -> dict[int, int] | None:
        """{tri_index: light_byte} for `sub` (non-zero bytes only), or None if no triangles are lit."""
        by_sub = self.__dict__.get("_by_sub_light")
        if by_sub is None:
            by_sub = {}
            lamps = self.lamps
            for (sid, k), key in self.tri_lamp.items():
                lamp = lamps.get(key)
                if lamp is not None and lamp.light_id is not None:
                    by_sub.setdefault(sid, {})[k] = lamp.light_id + 1
            for (sid, k), key in self.optics_tri_lamp.items():
                lamp = lamps.get(key)
                if lamp is not None and lamp.light_id is not None:
                    by_sub.setdefault(sid, {}).setdefault(k, lamp.light_id + 1)
            self._by_sub_light = by_sub
        return by_sub.get(id(sub))

    def s9(self, sub, k, s9: bytes) -> bytes:
        b = self.light_byte(sub, k)
        if not b:
            return s9
        return s9[:2] + bytes([b]) + s9[3:]

    def patch_upvh(self, upvh: bytes) -> bytes:
        """Rewrite position, direction and flags of every host light entry:
        used ones from their lamp, spare ones off (flags 0) at the nearest lamp
        of the same end (or where they were)."""
        from dsfforza.formats import upvh as uv

        # Panel binding can insert records, animation descriptors and keys
        # ahead of this table. Geometry refers to IDs, never saved offsets.
        h = uv.parse(upvh)
        offsets = {
            struct.unpack_from("<I", row, 0x28)[0]: h.offsets["lights"] + i * len(row)
            for i, row in enumerate(h.table("lights"))
        }
        if (
            len(offsets) != h.counts["lights"]
            or len(offsets) != len(self.slots)
            or offsets.keys() != {lid for _, lid, _ in self.slots}
        ):
            raise ValueError("donor light IDs changed after assignment")
        data = bytearray(upvh)
        used = [lamp for _, _, lamp in self.slots if lamp is not None]
        for _, lid, lamp in self.slots:
            o = offsets[lid]
            if lamp is not None:
                struct.pack_into("<3f", data, o, *lamp.table_position)
                struct.pack_into("<3f", data, o + 16, *lamp.direction)
                struct.pack_into("<I", data, o + 44, lamp.flags)
                continue
            old = struct.unpack_from("<3f", data, o)
            front = old[2] > 0
            near = [l for l in used if l.front == front] or used
            if near:
                park = min(near, key=lambda l: math.dist(l.table_position, old))
                struct.pack_into("<3f", data, o, *park.table_position)
                struct.pack_into("<3f", data, o + 16, *park.direction)
            struct.pack_into("<I", data, o + 44, 0)
        return bytes(data)

    def report(self) -> dict:
        lamps = []
        for lamp in sorted(self.lamps.values(), key=lambda l: (not l.front, l.function, l.side)):
            mask = LIGHT_TYPE_MASK[lamp.type]
            lamps.append(
                {
                    "function": lamp.function,
                    "side": lamp.side,
                    "front": lamp.front,
                    "light_id": lamp.light_id,
                    "flags": f"{lamp.flags:#010x}",
                    "lua": "+".join(n for b, n in MASK_NAMES.items() if mask & b),
                    "position": [round(c, 3) for c in lamp.table_position],
                    "triangles": lamp.triangles,
                }
            )
        return {
            "lamps": lamps,
            "unlit": [list(k) for k in self.unlit],
            "spare_entries": sum(1 for _, _, l in self.slots if l is None),
        }


def read_table(upvh: bytes) -> list[dict]:
    from dsfforza.formats import upvh as uv

    h = uv.parse(upvh)
    out = []
    for i in range(h.counts["lights"]):
        o = h.offsets["lights"] + i * 0x40
        pos = struct.unpack_from("<3f", h.data, o)
        direction = struct.unpack_from("<3f", h.data, o + 16)
        lid, flags = struct.unpack_from("<2I", h.data, o + 40)
        t = flags >> 24
        mask = LIGHT_TYPE_MASK[t] if t < len(LIGHT_TYPE_MASK) else None
        out.append(
            {
                "index": i,
                "id": lid,
                "flags": flags,
                "position": pos,
                "direction": direction,
                "lua": "+".join(n for b, n in MASK_NAMES.items() if mask and mask & b) or "-",
            }
        )
    return out


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("plan", help="classify a Forza car's lamps on a vanilla host (default the Desanne)")
    p.add_argument("car", type=Path)
    p.add_argument("--dsf", type=Path, default=None, help="vanilla dngvehicles.sp (default: from $DSF_GAME_DIR)")
    p.add_argument("--host", type=int, default=266)
    t = sub.add_parser("table", help="print a vehicle's light table")
    t.add_argument("archive", type=Path)
    t.add_argument("--id", type=int, required=True)
    args = parser.parse_args(argv)
    if args.cmd == "plan":
        args.dsf = game_paths.vanilla(args.dsf)  # the original when a dsfforza install replaced it

    from dsfforza.formats import upvh as uv
    from dsfforza.formats import vehicle_mesh as vm
    from dsfforza.formats.chnk import read_chunk

    archive = args.dsf if args.cmd == "plan" else args.archive
    spool = args.host if args.cmd == "plan" else args.id
    with archive.open("rb") as stream:
        root = read_chunk(stream, 0)
        full = uv.entries_for(stream, root.entries, spool, None)[0]
        upvh = vm.payload(stream, vm.child(vm.child(full, "NONR"), "UPVH"))
        modl = vm.payload(stream, vm.child(vm.child(full, "NONR"), "MODL"))
    if args.cmd == "table":
        for e in read_table(upvh):
            print(
                f"{e['index']:2} id {e['id']:2} flags {e['flags']:#010x} {e['lua']:28} "
                f"pos ({', '.join(f'{c:+.2f}' for c in e['position'])}) "
                f"dir ({', '.join(f'{c:+.2f}' for c in e['direction'])})"
            )
        return
    from dsfforza.convert import forza2dsf

    car = forza2dsf.load_car(args.car, args.car.name)
    dims = forza2dsf.car_dims(car)
    # Placed on the host's own wheels, as forza2dsf.convert does (this used the
    # Desanne's hub height and axle midpoint whatever --host was).
    hw = forza2dsf.host_wheels(upvh, modl)
    place = forza2dsf.Placement(dy=hw.hub_y - dims.radius + dims.ride_height, dz=hw.axle_mid + dims.mid_z)
    from dsfforza.convert import forza_materials as fm

    texel = texel_sampler(fm.AtlasCache(car.folder))
    plan = LampPlan.build(car.body, place, hw.axle_mid, texel=texel, fh1=car.game == "FH1").assign(upvh)
    import json

    print(json.dumps(plan.report(), indent=1))


if __name__ == "__main__":
    sys.exit(main())
