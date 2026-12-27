"""Core constants, dataclasses, display patches, and strip-mesh helpers for digital dashboards."""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

# The vanilla Volt's digital material (entry 148, Chevrolet_Volt_2011_Digital_Dials.matxml):
# g_texDiffuseMap b012ecfc52fb762a. Its submodel sits in the
# interior's needle part with MODL flag 1, in a needle-layout buffer.
VANILLA_MATERIAL = bytes.fromhex("e012cc80f0aa8829")
VANILLA_TEXTURE = bytes.fromhex("b012ecfc52fb762a")
MODL_FLAG = 1

RPM = (1, 0)  # (id, comp): rpm / redline x 0.5
SPEED_DIGITS = [(2, k) for k in range(4)]  # units, tens, hundreds, thousands
GEAR = (6, 0)  # gear / 7, 0 = reverse
KMH_DIGITS = [(3, k) for k in range(4)]  # km/h digits: dsfcars.asi [dash] writes them (mod_dash.cpp)
TACH_DIGITS = [(4, k) for k in range(4)] + [(5, 1)]  # id 5.0 stays static
STATIC = (5, 0)  # never written: no offset
DIGIT_PITCH = 23 / 256  # v between digit cells (blank, 0..9)
# Two 11-cell RPM strips per column. DSF and the ASI supply normalized
# offsets, so the pitch stays fixed as the physical texture grows.
TACH_PITCH = DIGIT_PITCH / 2
GEAR_PITCH = 1 / 7  # v between gear cells (R, 1..6)
# The midpoint is a BC3 block boundary at both resolutions. FUN_00891670
# adds 0.5 at redline. Keep a texel clear of the wrap at rest.
BAR_LIT_FROM = 0.5


def bar_v(threshold, height):
    half = 0.5 / height
    return BAR_LIT_FROM + half - min(BAR_LIT_FROM - half, threshold)


# Reflections's DDS sRGB flag: Driver.exe parse_dds_header (0xbc017e) reads bit 15 (0x8000) of
# DDS_HEADER.dwCaps (offset 0x6c) into desc.is_srgb -> SamplerStateCache::Flush (0xbc3b3c) sets
# D3DSAMP_SRGBTEXTURE = 1. Set on 14/14 vanilla *_Digital_Dials textures (0x409008 / 0x009000).
DDS_CAPS_SRGB = 0x8000
# km per mile: the international mile is 1609.344 m exactly (1959 international yard
# and pound agreement); dsfcars.asi's km/h digits use the same (mod_dash.cpp kKmhPerMph).
KMH_PER_MPH = 1.609344


@dataclass
class Quad:
    corners: list  # 4 Forza-space points, in order round the quad (more for a bar piece)
    uvs: list  # a (u, v) texture coordinate per corner
    slot: tuple  # (id, comp)
    tris: list | None = None  # triangles over the corners; None: the quad's two
    single_sided: bool = False  # True when tris are already oriented towards the eye

    def triangles(self) -> list:
        return self.tris if self.tris is not None else [(0, 1, 2), (0, 2, 3)]


@dataclass
class DigitalPlan:
    """What a car's digital displays add to its interior: one texture and quads."""

    width: int
    height: int
    rgba: bytearray
    quads: list = field(default_factory=list)
    report: dict = field(default_factory=dict)
    needles: list = field(default_factory=list)  # _needles: needles for DSF's gauge needles
    patches: list = field(default_factory=list)  # the DisplayPatches it is drawn on
    tracks: list = field(default_factory=list)
    layers: list = field(default_factory=list)
    filter_cells: dict = field(default_factory=dict)

    def blit(self, x: int, y: int, image) -> None:
        """Paste an RGBA PIL image at texel (x, y) (top left)."""
        w, h = image.size
        buf = np.frombuffer(self.rgba, dtype=np.uint8).reshape(self.height, self.width, 4)
        buf[y : y + h, x : x + w] = np.asarray(image, dtype=np.uint8)

    def fill(self, x0: int, y0: int, x1: int, y1: int, colour) -> None:
        buf = np.frombuffer(self.rgba, dtype=np.uint8).reshape(self.height, self.width, 4)
        buf[y0:y1, x0:x1] = colour


VANILLA_STRIDE = 16  # the Volt's digital buffer: s0 position 4 x i16, s8 4 x f16 (u, v, id, comp)


# --- Forza's dash scenes -> DSF digital dials ------------------------------------------
RT_W, RT_H = 1280, 720  # the scene's presentation (render-target) size
SCALE = 2  # render-target pixels are drawn this many texels wide before fitting
RPM_STEPS = 40  # rpm thresholds tried for the bar pieces (0 .. the scene's tach full scale)
# TODO(fit, #506): RPM-piece discretization heuristics below stay only for the remaining
# non-monotonic scenes (VIP_Viper_13 rotating needle+fan, KOE_Agera_11 rotating textured
# arc, and WIE_GTMF5_10/11 FM4 squared-alpha opacity+RGB shift lights); monotonic
# continuous-wipe tachometers use native FORZA_Dashboard reveal-threshold layers.
LIT_DIFFERENCE = 0.06  # a pixel is lit when its colour moved this far from the rest state
MAX_BAR_COLUMNS = 16  # bar columns at most (rarer colour sequences fold onto these)
PALETTE = 12  # flat colours of the bar pieces (one texture column each)
COLUMN = 4  # texels per bar colour column (a DXT block)
# Existing build_plan minimum artwork width. This is an atlas budget, not a
# property of the source scene. Keep the same reserve when adding RPM cells.
MIN_ARTWORK = 64
CELL_MARGIN = 2  # texels kept clear round each digit/gear cell
# DSF's Digital_Dials vertex shader (Dashboard_Functions.hlsl lines 205 & 220, Volt vs_3_0)
# transforms vertices through raw San Francisco world coordinates (g_ObjectToWorld -> s_WorldToScreen
# in float32; Driver.exe 0x005aba02..0x005abbba, 0x008a5c90), adding up to ~1.5-2.9 mm of
# per-vertex float32 depth jitter at |W| = 2000-4000 m. Volt ps_3_0 is opaque (no alpha test:
# texkill(1 - 0.5) is a no-op). Stacking lifted bar/digit layers over static artwork z-fights
# in game (#195), so all digital display layers are partitioned coplanar on the DisplayPatch
# surface (zero overlap, shared i16 boundary vertices).
# Affine-planar threshold for skipping internal-diagonal splits of flat components: strictly
# below one DSF i16 vertex quantization step (1/4096 m = 0.244 mm).
PLANAR_TOLERANCE = 0.0002
# Front-sheet occlusion bounds (m along towards_eye) for overlapping digital_gauge layers
# (e.g. HON_S2000_03 2.09 mm, LEX_LFA_10 4.72 mm): > 0.5 mm distinguishes stacked layers from
# coplanar meshes; > 3.5 mm clears float32 world-space depth jitter across San Francisco (<= 2.9 mm
# at |W| = 4000 m plus 0.42 mm i16 step) so occluded rear artwork needs no bar cutouts.
SHEET_SEPARATION_MIN = 0.0005
SHEET_SAFE_DEPTH = 0.0035
# TODO(fit, #506): bar-piece cell/segment/static-detail thresholds below are tuned on
# S2000, GranTurismo S, Viper 2013, and Zonda Cinque; keep until scene-graph extraction
# replaces pixel-diff segmentation.
PIECE_SIZE = 0.001
CELL_SHOWN = 0.9  # share of a cell on the displays' triangles for it to be drawn
EDGE_SHOWN = 0.6  # share of an edge piece's box on the display
SEGMENT_STEPS = 6  # rpm steps a segment may light over (it lights at their median; GranTurismo S: 4 to 5)
SEGMENT_HULL = 1.3  # a group lit at one step is a segment when its convex hull is at most this x its area
SEGMENT_FOREIGN = 0.08  # share of a segment's hull that may be other lit pixels (antialiased rims)
SEGMENT_DETAIL = 0.02  # ... and static detail or pixels off the display
STATIC_DETAIL = 0.2  # rest luminance (0..1) off the bar's that makes a never-lit pixel detail
STATIC_SHARE = 0.05  # share of a cell that may be static detail for it to be drawn
CELL_BLUR = 0.4  # cell colours are blurred first, by a Gaussian this many cells wide (sigma)
CHANGES = 2  # colour changes per pixel the rpm makes (rest -> lit -> warning)
SPEED_SLOTS = 3  # digits laid out for the speed readout (units, tens, hundreds)
GEAR_CHARS = "R123456"  # g_fDigiData gear: 0 = reverse, then 1..6 (no neutral in DSF)
BLANK_TEXT = (  # readouts DSF has no value for: drawn empty
    "TEXT_CURRENT_LAP",
    "TEXT_MAX_LAPS",
    "PLACE",
    "PLACE_OF",
    "TEXT_CURRENT_LAP_TIME",
    "TEXT_LAST_LAP_TIME",
    "TEXT_BEST_LAP_TIME",
)
# METER_TACH_MEMORY (only fh1/LEX_LFA_10 and fh1/VIP_Viper_13) is a peak-hold ghost
# needle (opacity 0 at rest); DSF's FUN_00891670 has no peak-hold RPM channel, and
# scrubbing it on instantaneous RPM only leaves a spurious frozen needle tip at redline.
RPM_METERS = ("METER_TACH", "METER_SHIFT_LIGHTS")


@dataclass
class DisplayPatch:
    """One digital_gauge subsection: its triangles (Forza space, UV0) and the window of
    the scene it shows (render-target uv = uv0 x scale + offset)."""

    section: str
    subsection: int
    transform: tuple  # (x_off, x_scale, y_off, y_scale)
    points: list  # per triangle: 3 Forza-space points
    uv0: list  # per triangle: 3 UV0
    towards_eye: tuple  # unit normal of the display, towards the driver

    def rt(self, uv):
        xo, xs, yo, ys = self.transform
        return ((uv[0] * xs + xo) * RT_W, (uv[1] * ys + yo) * RT_H)

    def _tri_meta(self) -> list:
        cached = self.__dict__.get("_cached_tri_meta")
        if cached is not None and cached[0] == len(self.uv0):
            return cached[1]
        xo, xs, yo, ys = self.transform
        out = []
        for k, tri in enumerate(self.uv0):
            ax, ay = (tri[0][0] * xs + xo) * RT_W, (tri[0][1] * ys + yo) * RT_H
            bx, by = (tri[1][0] * xs + xo) * RT_W, (tri[1][1] * ys + yo) * RT_H
            cx, cy = (tri[2][0] * xs + xo) * RT_W, (tri[2][1] * ys + yo) * RT_H
            d = (by - cy) * (ax - cx) + (cx - bx) * (ay - cy)
            if abs(d) < 1e-12:
                continue
            edge = max(math.dist((ax, ay), (bx, by)), math.dist((bx, by), (cx, cy)), math.dist((cx, cy), (ax, ay)))
            xlo = min(ax, bx, cx)
            xhi = max(ax, bx, cx)
            ylo = min(ay, by, cy)
            yhi = max(ay, by, cy)
            out.append((k, ax, ay, bx, by, cx, cy, d, edge / abs(d), xlo, xhi, ylo, yhi))
        self._cached_tri_meta = (len(self.uv0), out)
        return out

    def window(self) -> tuple:
        """(x0, x1, y0, y1) render-target pixels the triangles show."""
        pts = [self.rt(uv) for tri in self.uv0 for uv in tri]
        return (min(p[0] for p in pts), max(p[0] for p in pts), min(p[1] for p in pts), max(p[1] for p in pts))

    def _locate(self, x: float, y: float):
        """Triangle and barycentric coordinates of the frontmost hit or nearest extrapolation."""
        best, best_d, best_z = None, None, None
        points = self.points
        te0, te1, te2 = self.towards_eye
        for k, ax, ay, bx, by, cx, cy, d, _, _, _, _, _ in self._tri_meta():
            l1 = ((by - cy) * (x - cx) + (cx - bx) * (y - cy)) / d
            l2 = ((cy - ay) * (x - cx) + (ax - cx) * (y - cy)) / d
            l3 = 1 - l1 - l2
            miss = -min(l1, l2, l3, 0.0)
            if miss == 0.0:
                p0, p1, p2 = points[k]
                ox = l1 * p0[0] + l2 * p1[0] + l3 * p2[0]
                oy = l1 * p0[1] + l2 * p1[1] + l3 * p2[1]
                oz = l1 * p0[2] + l2 * p1[2] + l3 * p2[2]
                z_eye = ox * te0 + oy * te1 + oz * te2
                if best_d != 0.0 or z_eye > best_z:
                    best, best_d, best_z = (k, l1, l2, l3), 0.0, z_eye
            elif best_d is None or miss < best_d:
                best, best_d = (k, l1, l2, l3), miss
        return best

    def point(self, x: float, y: float, lift: float = 0.0):
        """The Forza-space point showing render-target pixel (x, y): barycentric in the
        frontmost triangle holding it (else the nearest, extrapolated), `lift` towards the eye."""
        k, l1, l2, l3 = self._locate(x, y)
        p = self.points[k]
        out = tuple(l1 * p[0][i] + l2 * p[1][i] + l3 * p[2][i] for i in range(3))
        return tuple(out[i] + self.towards_eye[i] * lift for i in range(3))

    def contains(self, x: float, y: float) -> bool:
        x0, x1, y0, y1 = self.window()
        return x0 <= x <= x1 and y0 <= y <= y1

    def covers(self, x: float, y: float, tolerance: float = 0.5) -> bool:
        """Whether render-target pixel (x, y) lies on one of the display's triangles
        (within `tolerance` pixels), not just inside its window."""
        for _, ax, ay, bx, by, cx, cy, d, e_over_d, xlo, xhi, ylo, yhi in self._tri_meta():
            if x < xlo - tolerance or x > xhi + tolerance or y < ylo - tolerance or y > yhi + tolerance:
                continue
            l1 = ((by - cy) * (x - cx) + (cx - bx) * (y - cy)) / d
            l2 = ((cy - ay) * (x - cx) + (ax - cx) * (y - cy)) / d
            l3 = 1 - l1 - l2
            # barycentric slack worth `tolerance` pixels along the triangle's shortest height
            slack = tolerance * e_over_d
            if l1 >= -slack and l2 >= -slack and l3 >= -slack:
                return True
        return False


def coverage(patches: list, view: tuple, width: int, height: int):
    """Boolean (height, width) mask of the render-target pixels of `view` (x0, x1, y0,
    y1; one pixel per array cell) that the displays' triangles show. Pixels in a
    display's window but off its triangles (round dials, the corners of an oval) aren't
    drawn by Forza, and a live quad there would float off the display in its plane."""
    from PIL import Image, ImageDraw

    img = Image.new("L", (width, height), 0)
    draw = ImageDraw.Draw(img)
    for p in patches:
        for tri in p.uv0:
            draw.polygon([(p.rt(uv)[0] - view[0], p.rt(uv)[1] - view[2]) for uv in tri], fill=255, outline=255)
    return np.asarray(img) > 0


def pixel_size(patches: list) -> float:
    """Metres per render-target pixel on the finest of the displays (0 if none has area)."""
    best = 0.0
    for p in patches:
        area3, area2 = 0.0, 0.0
        for tri, uvs in zip(p.points, p.uv0, strict=True):
            a, b, c = (np.asarray(q, float) for q in tri)
            area3 += float(np.linalg.norm(np.cross(b - a, c - a))) / 2
            (ax, ay), (bx, by), (cx, cy) = (p.rt(uv) for uv in uvs)
            area2 += abs((bx - ax) * (cy - ay) - (cx - ax) * (by - ay)) / 2
        if area3 > 0 and area2 > 0:
            size = math.sqrt(area3 / area2)
            best = size if not best else min(best, size)
    return best


def run_outline(rows: list, i: int, run: tuple) -> tuple[list, list]:
    """The x (cell edges) along the top and the bottom of run `run` of row `i`: its ends
    and every end of the rows above and below inside it. Neighbouring pieces then share
    every vertex along their common edges, with no T-junction: positions are rounded to
    1/4096 m, and a vertex rounded off its neighbour's edge opens a crack."""

    def chain(other):
        inner = {e for r in other for e in r[:2] if run[0] < e < run[1]}
        return sorted({run[0], run[1]} | inner)

    above = rows[i - 1] if i > 0 else []
    below = rows[i + 1] if i + 1 < len(rows) else []
    return chain(above), chain(below)


def zipper(top: list, bottom: list) -> list:
    """Triangles over a strip between two chains of x that start and end together:
    corners 0..len(top)-1 along the top, then the bottom's."""
    tris, i, j, n = [], 0, 0, len(top)
    while i < len(top) - 1 or j < len(bottom) - 1:
        if j == len(bottom) - 1 or (i < len(top) - 1 and top[i + 1] <= bottom[j + 1]):
            tris.append((i, i + 1, n + j))
            i += 1
        else:
            tris.append((i, n + j + 1, n + j))
            j += 1
    return tris


# Roster-wide physical criterion across all 172 turning elements in 415 cached dash scenes:
# all 13 plain needles have aspect >= 4.91 (4.91..37.39), while all 159 rotating bar covers,
# masks, and fans (incl. Viper 2013's combined needle+fan at 2.98 and 30+ race MFDs at 3.18)
# have aspect <= 3.18.
NEEDLE_ASPECT = 4.0
NEEDLE_SAMPLES = 12  # poses the needle fit samples, up to full scale
NEEDLE_LIFT = 0.0025  # m towards the eye: a converted needle over the display
NEEDLE_METERS = {"METER_TACH": "tach", "METER_SPEED": "speed"}
