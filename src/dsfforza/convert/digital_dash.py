"""Live digital displays in the cockpit view, through DSF's own digital dials.

Driver: San Francisco has a live digital-dashboard path of its own, used by 14
vanilla interiors (Volt, LP670, Alfa 8C, ...; research/cockpit.md, "Digital
displays"): materials `*_Digital_Dials.matxml` whose vertex shader adds
`g_fDigiData[(id - 1) * 4 + comp]` to the vertex's v texture coordinate. The
vertex format is the needles' (DashboardInstrument (u, v, id, comp)), and the
game fills, every frame (FUN_00891670):

    id 1, comp 0: rpm / redline x 0.5
    id 2, comp 0..3: mph digits, units to thousands: (digit + 1) x 23/256,
                     0 for a leading blank
    id 6, comp 0: gear / 7 (0 = reverse)
    id 7, comp 0: 0.5 when the gear isn't reverse
    ids 3..5: dsfcars.asi supplies km/h digits, rpm digits, the FLASH clock
              and needle RPM clamped to [p40,p42]. Component 5.x stays zero.

The Volt digital shader draws opaque digit and gear strips over their own
backgrounds. FORZA_Dashboard also evaluates Anark opacity curves for each visible
element, with control data in the same texture. Mixed transform tracks still
use the legacy sampled bar columns (research/cockpit.md, #506).
"""

from __future__ import annotations

import itertools
import math
import struct
from bisect import bisect_left, bisect_right
from dataclasses import dataclass, field

import numpy as np

from dsfforza.convert import dash_shader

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


def dxt5_dds(width: int, height: int, rgba: bytes | bytearray, template: bytes | None = None) -> bytes:
    """A single-mip sRGB DXT5 DDS (the vanilla digital textures are DXT5/DXT1 with
    dwCaps bit 15 = 0x8000 set so Driver.exe enables D3DSAMP_SRGBTEXTURE; a single mip
    is never dropped by texture-quality and keeps cells and bar columns from bleeding)."""
    from dsfforza.formats.dds import dds_file

    raw = bytearray(dds_file(rgba, width, height, 1, template))
    (caps,) = struct.unpack_from("<I", raw, 0x6C)
    struct.pack_into("<I", raw, 0x6C, caps | DDS_CAPS_SRGB)
    return bytes(raw)


VANILLA_STRIDE = 16  # the Volt's digital buffer: s0 position 4 x i16, s8 4 x f16 (u, v, id, comp)

_VANILLA: dict = {}  # id(stream) -> (the stream, so its id stays its own; its MACO)
_VANILLA_VB: dict = {}  # id(stream) -> (the stream; its VXCK)


def _volt_first(stream, entries):
    """Order root entries with the vanilla Volt interior (spool 1250, kind 1) first so
    lazy CHNK loading doesn't materialize ~148 unrelated vehicles before finding VANILLA_MATERIAL."""
    from dsfforza.build import clone_vehicle as cv

    hint = None
    try:
        for sid, index, kind in cv.sslp_records(stream, entries):
            if sid == 1250 and kind == 1 and 0 <= index < len(entries):
                hint = index
                break
    except (ValueError, KeyError, StopIteration):
        hint = None
    if hint is None:
        return entries
    return [entries[hint], *(e for i, e in enumerate(entries) if i != hint)]


def vanilla_buffer(stream):
    """The VXCK the vanilla Volt draws its digital dials from: its vertex declaration
    (no normal) is the one the digital-dials shaders are drawn with."""
    hit = _VANILLA_VB.get(id(stream))
    if hit is None or hit[0] is not stream:
        from dsfforza.convert import dsf_materials as dm
        from dsfforza.formats import chnk
        from dsfforza.formats.vehicle_mesh import child

        root = chnk.read_root(stream)
        vb, found = None, None
        for e in _volt_first(stream, root.entries):
            for _, c in chnk.walk([e]):
                if c.tag == "SBMC" and c.is_chunk:
                    d = dm.current(stream, child(c, "SBBH"))
                    if d[8:16] == VANILLA_MATERIAL:
                        vb = d[16:24]
            if vb is not None:
                for _, c in chnk.walk([e]):
                    if c.tag == "VXCK" and c.is_chunk and dm.current(stream, child(c, "VXHD"))[:8] == vb:
                        found = c
                break
        if found is None:
            raise ValueError("the vanilla Volt's digital-dials buffer is not in the source archive")
        _VANILLA_VB.clear()  # one source archive at a time
        hit = _VANILLA_VB[id(stream)] = (stream, found)
    return hit[1]


def vanilla_material(stream):
    """The vanilla Volt digital MACO (Entry) and its TEXC, from the source archive."""
    hit = _VANILLA.get(id(stream))
    if hit is None or hit[0] is not stream:
        from dsfforza.convert import dsf_materials as dm
        from dsfforza.formats import chnk

        root = chnk.read_root(stream)
        found = None
        for e in _volt_first(stream, root.entries):
            for _, c in chnk.walk([e]):
                if c.tag == "MACO" and c.is_chunk and dm.material_info(stream, c)["uid"] == VANILLA_MATERIAL:
                    found = c
                    break
            if found is not None:
                break
        if found is None:
            raise ValueError("vanilla digital material e012cc80f0aa8829 (Volt) not in the source archive")
        _VANILLA.clear()
        hit = _VANILLA[id(stream)] = (stream, found)
    return hit[1]


def _position_w(q, layer_count):
    if q.slot[0] < 0:
        return q.slot[0]
    if len(q.uvs[0]) == 4:
        # The first 128² negative values encode bare layer ranges. A
        # digit that also samples layers needs its DigiData channel and
        # the layer count (minus one) instead. See FORZA_Dashboard VS.
        channel = (q.slot[0] - 1) * 4 + q.slot[1]
        return -(128 * 128 + channel * 128 + layer_count)
    return 4096  # original Volt POSITION.w


def _vertices_stride16(plan: DigitalPlan, place) -> tuple[list[bytes], list[tuple[int, int, int]]]:
    """Fast path for `vertices()` at VANILLA_STRIDE (16 bytes, no normal)."""
    from dsfforza.convert import forza2dsf

    n_layers = len(plan.layers)
    active = []
    total_v = 0
    for q in plan.quads:
        q_tris = q.triangles()
        if not q_tris:
            continue
        nc = len(q.corners)
        active.append((q, q_tris, total_v, nc))
        total_v += nc
    if not active:
        return [], []
    pscale = forza2dsf.POSITION_SCALE
    pts = np.asarray([p for q, _q_tris, _off, _nc in active for p in q.corners], dtype=np.float64)
    counts = np.asarray([nc for _q, _q_tris, _off, nc in active], dtype=np.intp)
    w_vals = np.empty(len(active), dtype=np.int16)
    uv_rows: list[tuple[float, float, float, float]] = []
    uv_extend = uv_rows.extend
    filter_cells = plan.filter_cells
    plan_w = plan.width
    for qi, (q, _q_tris, _off, _nc) in enumerate(active):
        marker = _position_w(q, n_layers)
        if marker < 0:  # GPCH 163 and 157 both ignore position.w
            w_vals[qi] = marker
            uv_extend(q.uvs)
        else:
            # Positive short4.w is unused by Volt. For bounded HD fetches
            # store the width there and one normalised boundary in the
            # fractional part of comp. Truncation still selects the same
            # DigiData channel. Columns are BC3-aligned (4/2048 is exact
            # even at half-float comp 3), artwork height is on comp 0.
            width, edge = filter_cells.get(q.slot, (4096, 0))
            w_vals[qi] = width
            g0 = float(q.slot[0])
            g1 = float(q.slot[1]) + edge / plan_w
            uv_extend((u[0], u[1], g0, g1) for u in q.uvs)
    w_col = np.repeat(w_vals, counts)
    uv4 = np.asarray(uv_rows, dtype=np.float64)
    p_fn = getattr(place, "points_array", None)
    pp = p_fn(pts) if p_fn is not None else np.asarray([place.point(p) for p in pts.tolist()], dtype=np.float64)
    rec = np.empty(total_v, dtype=[("p", "<i2", 3), ("w", "<i2"), ("u", "<f2", 4)])
    rec["p"] = np.clip(np.rint(pp * pscale), -32768.0, 32767.0).astype("<i2")
    rec["w"] = w_col
    rec["u"] = uv4.astype("<f2")
    v16 = rec.view("V16")
    _, first, inv = np.unique(v16, return_index=True, return_inverse=True)
    order = np.argsort(first)
    rank = np.empty(len(first), dtype=np.intp)
    rank[order] = np.arange(len(first), dtype=np.intp)
    vidx = rank[inv].tolist()
    uniq_bytes = v16[first[order]].tobytes()
    verts = [uniq_bytes[i : i + 16] for i in range(0, len(uniq_bytes), 16)]
    tris: list[tuple[int, int, int]] = []
    t_append = tris.append
    for q, q_tris, off, _nc in active:
        single = q.single_sided
        for i, j, k in q_tris:
            ai, bi, ci = vidx[off + i], vidx[off + j], vidx[off + k]
            if ai in (bi, ci) or bi == ci:
                continue
            t_append((ai, bi, ci))
            if not single:
                t_append((ai, ci, bi))
    return verts, tris


def vertices(plan: DigitalPlan, place, stride: int) -> tuple[list[bytes], list[tuple[int, int, int]]]:
    """Needle-layout vertices (deduplicated) and triangles for the plan's quads.

    Quads marked `single_sided` are already oriented towards the eye (matching
    VANILLA_MATERIAL's `rs_cullmode = 1`, D3DCULL_CCW); others stay double-sided.
    """
    if stride == VANILLA_STRIDE:
        return _vertices_stride16(plan, place)
    from dsfforza.convert import cockpit

    verts: list[bytes] = []
    seen: dict[bytes, int] = {}
    tris: list[tuple[int, int, int]] = []
    for q in plan.quads:
        q_tris = q.triangles()
        if not q_tris:
            continue
        a, b, c = (q.corners[i] for i in q_tris[0])
        n = cockpit._norm(cockpit._cross(cockpit._sub(b, a), cockpit._sub(c, a)))
        pn = place.normal(n)
        idx = []
        for p, uv in zip(q.corners, q.uvs, strict=True):
            raw = cockpit._needle_vertex(place.point(p), uv, q.slot[0], pn, stride, q.slot[1])
            vi = seen.get(raw)
            if vi is None:
                vi = len(verts)
                seen[raw] = vi
                verts.append(raw)
            idx.append(vi)
        for i, j, k in q_tris:
            ai, bi, ci = idx[i], idx[j], idx[k]
            if len({ai, bi, ci}) < 3:
                continue
            tris.append((ai, bi, ci))
            if not q.single_sided:
                tris.append((ai, ci, bi))
    return verts, tris


# --- Forza's dash scenes -> DSF digital dials ------------------------------------------
RT_W, RT_H = 1280, 720  # the scene's presentation (render-target) size
SCALE = 2  # render-target pixels are drawn this many texels wide before fitting
RPM_STEPS = 40  # rpm thresholds tried for the bar pieces (0 .. the scene's tach full scale)
# TODO(fit, #506): RPM-piece discretization heuristics below stay until a scene-graph
# extraction handles both discrete opacity segments and continuous rotating/sliding/UV masks.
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
RPM_METERS = ("METER_TACH", "METER_TACH_MEMORY", "METER_SHIFT_LIGHTS")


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

    def point(self, x: float, y: float, lift: float = 0.0):
        """The Forza-space point showing render-target pixel (x, y): barycentric in the
        frontmost triangle holding it (else the nearest, extrapolated), `lift` towards the eye."""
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
        k, l1, l2, l3 = best
        p = points[k]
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


def _bbox(alpha, threshold: float = 0.02):
    ys, xs = np.nonzero(alpha > threshold)
    if not len(xs):
        return None
    return int(xs.min()), int(xs.max()) + 1, int(ys.min()), int(ys.max()) + 1


def _palette(colours, k: int):
    """k-means (a few rounds) of RGB rows; returns (centres, labels)."""
    colours = np.asarray(colours, np.float32)
    if len(colours) <= k:
        return colours, np.arange(len(colours))
    order = np.argsort(colours.sum(1))
    centres = colours[order[np.linspace(0, len(order) - 1, k).astype(int)]].copy()
    for _ in range(8):
        labels = ((colours[:, None, :] - centres[None]) ** 2).sum(-1).argmin(1)
        for j in range(k):
            sel = colours[labels == j]
            if len(sel):
                centres[j] = sel.mean(0)
    labels = ((colours[:, None, :] - centres[None]) ** 2).sum(-1).argmin(1)
    return centres, labels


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


def _blocks(a, c: int):
    """Sums of `a` over c x c blocks of its first two axes (padded with zeros)."""
    h, w = a.shape[:2]
    rows, cols = -(-h // c), -(-w // c)
    a = np.pad(a, [(0, rows * c - h), (0, cols * c - w)] + [(0, 0)] * (a.ndim - 2))
    return a.reshape(rows, c, cols, c, *a.shape[2:]).sum((1, 3))


def _block_values(a, c: int, fill):
    """(rows, cols, c * c): each block's values of a 2-D array (padded with `fill`)."""
    h, w = a.shape
    rows, cols = -(-h // c), -(-w // c)
    a = np.pad(a, [(0, rows * c - h), (0, cols * c - w)], constant_values=fill)
    return a.reshape(rows, c, cols, c).transpose(0, 2, 1, 3).reshape(rows, cols, c * c)


def _blur_fallback(a, weight, k, iy0, iy1, ix0, ix1, oh, ow, top_pad, bot_pad, left_pad, right_pad, c):
    from dsfforza import _accel

    w_sub = weight[iy0:iy1, ix0:ix1]
    ih, iw = iy1 - iy0, ix1 - ix0
    m = len(k)
    p0 = np.empty((top_pad + ih + bot_pad, iw, c + 1), np.float32)
    if top_pad:
        p0[:top_pad].fill(0.0)
    if bot_pad:
        p0[top_pad + ih :].fill(0.0)
    np.multiply(a[iy0:iy1, ix0:ix1], w_sub[..., None], out=p0[top_pad : top_pad + ih, :, :c])
    p0[top_pad : top_pad + ih, :, c] = w_sub
    res = _accel.dash_blur(p0, k, left_pad, right_pad, oh, ow)
    if res is not None:
        return res
    res = np.empty((oh, ow, c), np.float32)
    strip = max(1, (1 << 15) // max(1, iw * (c + 1)))
    for sy0 in range(0, oh, strip):
        sy1 = min(oh, sy0 + strip)
        sh = sy1 - sy0
        acc0 = np.zeros((sh, iw, c + 1), np.float32)
        scratch0 = np.empty_like(acc0)
        for t in range(m):
            np.multiply(p0[sy0 + t : sy1 + t], k[t], out=scratch0)
            acc0 += scratch0
        p1 = np.pad(acc0, ((0, 0), (left_pad, right_pad), (0, 0)))
        acc1 = np.zeros((sh, ow, c + 1), np.float32)
        scratch1 = np.empty_like(acc1)
        for t in range(m):
            np.multiply(p1[:, t : t + ow], k[t], out=scratch1)
            acc1 += scratch1
        res[sy0:sy1] = acc1[..., :c] / np.maximum(acc1[..., c : c + 1], np.float32(1e-6))
    return res


def _blur(
    a,
    weight,
    sigma: float,
    *,
    roi: tuple[int, int, int, int] | None = None,
    crop_out: bool = False,
    mul_w_out: bool = False,
):
    """`a` (H, W, C) blurred by a Gaussian of `sigma` pixels, each pixel counted by its
    `weight` (H, W): pixels of weight 0 (off the displays) don't bleed in."""
    if sigma <= 0:
        if crop_out and roi is not None:
            ry0, ry1, rx0, rx1 = roi
            y0, y1 = max(0, ry0), min(a.shape[0], ry1)
            x0, x1 = max(0, rx0), min(a.shape[1], rx1)
            out = a[y0:y1, x0:x1]
            return out * weight[y0:y1, x0:x1, None] if mul_w_out else out
        return a * weight[..., None] if mul_w_out else a
    r = int(math.ceil(3 * sigma))
    k = np.exp(-0.5 * (np.arange(-r, r + 1) / sigma) ** 2).astype(np.float32)
    h, w, c = a.shape
    if roi is not None:
        ry0, ry1, rx0, rx1 = roi
        oy0, oy1 = max(0, ry0), min(h, ry1)
        ox0, ox1 = max(0, rx0), min(w, rx1)
        if oy0 >= oy1 or ox0 >= ox1:
            return np.zeros((0, 0, c), np.float32) if crop_out else np.zeros((h, w, c), np.float32)
    else:
        nz = (weight != 0) & (a[..., 0] != 0 if c == 1 else (a != 0).any(axis=-1))
        ys = np.flatnonzero(nz.any(axis=1))
        if not len(ys):
            return np.zeros((h, w, c), np.float32)
        xs = np.flatnonzero(nz.any(axis=0))
        # Output can be nonzero only within radius r of nz; computing those pixels needs
        # weight within radius r of the output box (at most 2*r around nz).
        oy0, oy1 = max(0, int(ys[0]) - r), min(h, int(ys[-1]) + 1 + r)
        ox0, ox1 = max(0, int(xs[0]) - r), min(w, int(xs[-1]) + 1 + r)
    iy0, iy1 = max(0, oy0 - r), min(h, oy1 + r)
    ix0, ix1 = max(0, ox0 - r), min(w, ox1 + r)
    oh, ow = oy1 - oy0, ox1 - ox0
    top_pad = r - (oy0 - iy0)
    bot_pad = r - (iy1 - oy1)
    left_pad = r - (ox0 - ix0)
    right_pad = r - (ix1 - ox1)
    from dsfforza import _accel

    res = _accel.dash_blur_roi(
        a,
        weight,
        k,
        iy0,
        iy1,
        ix0,
        ix1,
        oy0,
        oy1,
        ox0,
        ox1,
        top_pad,
        bot_pad,
        left_pad,
        right_pad,
        mul_w_out=mul_w_out,
    )
    if res is None:
        res = _blur_fallback(a, weight, k, iy0, iy1, ix0, ix1, oh, ow, top_pad, bot_pad, left_pad, right_pad, c)
        if mul_w_out:
            np.multiply(res, weight[oy0:oy1, ox0:ox1, None], out=res)
    if crop_out or (oy0 == 0 and oy1 == h and ox0 == 0 and ox1 == w):
        return res
    out = np.zeros((h, w, c), np.float32)
    out[oy0:oy1, ox0:ox1] = res
    return out


def static_detail(base, ev_step, shown, c: int):
    """Shown pixels the rpm never changes that stand out from the bar at rest (the
    Viper 2013's numerals and ticks over its lit fan): a cell over them would draw them
    as its mean colour. Their rest luminance differs by STATIC_DETAIL or more from the
    mean rest luminance of the lit pixels near them (5 cells round)."""
    sigma = 2.5 * c
    if sigma > 0:
        from dsfforza import _accel

        r = int(math.ceil(3 * sigma))
        k = np.exp(-0.5 * (np.arange(-r, r + 1) / sigma) ** 2).astype(np.float32)
        fast = _accel.dash_static_detail(base, ev_step[0], shown, k, STATIC_DETAIL)
        if fast is not None:
            return fast
    lum = base[..., :3] @ np.array([0.299, 0.587, 0.114], np.float32)
    lit = (ev_step[0] >= 0).astype(np.float32)
    near = _blur((lum * lit)[..., None], lit, sigma)[..., 0]  # one channel: _blur's are independent
    seen = _blur(lit[..., None], np.ones_like(lit), sigma)[..., 0] > 0.01
    return shown & (ev_step[0] < 0) & seen & (np.abs(lum - near) >= STATIC_DETAIL)


def _lower_median_valid(vals: np.ndarray, valid: np.ndarray, out_fill: float = np.nan) -> np.ndarray:
    """Exact equivalent of np.nanpercentile(np.where(valid, vals, np.nan), 50, axis=-1, method='lower')
    without nanpercentile's per-slice Python wrapper."""
    rows, cols, _ = vals.shape
    out = np.full((rows, cols), out_fill, dtype=np.float32)
    cnt = valid.sum(axis=-1)
    has = cnt > 0
    if not has.any():
        return out
    ri, ci = np.nonzero(has)
    sub = np.where(valid[ri, ci], vals[ri, ci], np.float32(np.inf))
    sub.sort(axis=-1)
    mid = (cnt[ri, ci] - 1) // 2
    out[ri, ci] = sub[np.arange(len(ri)), mid]
    return out


def _bar_cell_steps(
    first, lit, count, ev_step, c: int, cy0: int, cy1: int, cx0: int, cx1: int, ry0: int, ry1: int, rx0: int, rx1: int
):
    shape = count.shape
    steps0 = np.full(shape, np.nan, np.float32)
    first_roi, lit_roi, count_roi = first[cy0:cy1, cx0:cx1], lit[cy0:cy1, cx0:cx1], count[cy0:cy1, cx0:cx1]
    steps0[cy0:cy1, cx0:cx1] = _lower_median_valid(first_roi, lit_roi)
    steps = [steps0]
    for level in range(1, CHANGES):
        s_out = np.full(shape, np.nan, np.float32)
        ev_roi = ev_step[level, ry0:ry1, rx0:rx1]
        if (ev_roi >= 0).any():
            later_roi = _block_values(ev_roi, c, -1).astype(np.float32)
            valid_g = lit_roi & (later_roi >= 0)
            has = (later_roi >= 0).sum(-1) * 2 >= np.maximum(count_roi, 1)
            mid = _lower_median_valid(later_roi - first_roi, valid_g)
            s_out[cy0:cy1, cx0:cx1] = np.where(has & (count_roi > 0), steps0[cy0:cy1, cx0:cx1] + mid, np.nan)
        steps.append(s_out)
    return np.stack([np.where(np.isnan(s), -1, s) for s in steps]).astype(np.int32)


def bar_cells(base, ev_step, ev_col, shown, c: int, blocked=None, detail=None):
    """What the rpm changes, filtered onto cells of c x c render-target pixels: (rest,
    colours, steps, drawn). Per cell, `rest` and each `colours[level]` are the mean colours
    of its shown pixels at rest and after each change (pixels that don't change keep their
    colour), blurred first: detail finer than a cell (the S2000's stripes, 3.5 pixels
    apart in cells of 4) would otherwise beat with the cells into a mottle of two shades.
    `steps[0]` is the median step its pixels first change at, and
    `steps[1]` the step of the second change if at least half of them have one (else -1).
    A cell is `drawn` when it is CELL_SHOWN on the displays, changes visibly, holds no more
    than STATIC_SHARE of static detail and no `blocked` pixel. `detail`: static_detail of
    these, if made already."""
    weight = shown.astype(np.float32)
    n = _blocks(weight, c)
    per = np.maximum(n, 1)[..., None]
    sigma = CELL_BLUR * c if c > 1 else 0.0
    first = _block_values(ev_step[0], c, -1).astype(np.float32)
    lit = first >= 0
    count = lit.sum(-1)
    h_img, w_img = shown.shape
    lit_cells = count > 0
    if not lit_cells.any():
        nr, nc = n.shape
        empty_rgb = np.zeros((nr, nc, 3), np.float32)
        return (
            empty_rgb,
            np.zeros((CHANGES, nr, nc, 3), np.float32),
            np.full((CHANGES, nr, nc), -1, np.int32),
            np.zeros((nr, nc), bool),
        )
    cy = np.flatnonzero(lit_cells.any(axis=1))
    cx = np.flatnonzero(lit_cells[int(cy[0]) : int(cy[-1]) + 1].any(axis=0))
    cy0, cy1 = int(cy[0]), int(cy[-1]) + 1
    cx0, cx1 = int(cx[0]), int(cx[-1]) + 1
    ry0, ry1 = cy0 * c, min(h_img, cy1 * c)
    rx0, rx1 = cx0 * c, min(w_img, cx1 * c)
    r_pad = int(math.ceil(3 * sigma)) if sigma > 0 else 0
    sy0, sy1 = max(0, ry0 - r_pad), min(h_img, ry1 + r_pad)
    sx0, sx1 = max(0, rx0 - r_pad), min(w_img, rx1 + r_pad)
    roi_sub = (ry0 - sy0, ry1 - sy0, rx0 - sx0, rx1 - sx0)
    w_crop = np.ascontiguousarray(weight[sy0:sy1, sx0:sx1])
    per_roi = per[cy0:cy1, cx0:cx1]

    def _blur_cells(img_sub):
        out_c = np.zeros((*n.shape, 3), np.float32)
        bl = _blur(img_sub, w_crop, sigma, roi=roi_sub, crop_out=True, mul_w_out=True)
        out_c[cy0:cy1, cx0:cx1] = _blocks(bl, c) / per_roi
        return out_c

    base_sub = np.ascontiguousarray(base[sy0:sy1, sx0:sx1, :3])
    rest = _blur_cells(base_sub)
    state, colours = base_sub, []
    for level in range(CHANGES):
        has_ev = ev_step[level, sy0:sy1, sx0:sx1] >= 0
        if has_ev.any():
            state = np.where(has_ev[..., None], ev_col[level, sy0:sy1, sx0:sx1], state)
            colours.append(_blur_cells(state))
        else:
            colours.append(colours[-1] if colours else rest)
    steps = _bar_cell_steps(first, lit, count, ev_step, c, cy0, cy1, cx0, cx1, ry0, ry1, rx0, rx1)
    change = np.abs(colours[0] - rest).max(-1)
    detail = static_detail(base, ev_step, shown, c) if detail is None else detail
    covers = _blocks(detail.astype(np.float32), c) > STATIC_SHARE * c * c
    if blocked is not None:  # pixels another piece covers: no overlap at all
        covers |= _blocks(blocked.astype(np.float32), c) > 0
    drawn = (count > 0) & (n >= CELL_SHOWN * c * c) & (change > LIT_DIFFERENCE) & ~covers
    steps[:, ~drawn] = -1
    return rest, np.stack(colours), steps, drawn


def cell_runs(step, column, drawn) -> list:
    """Per row of cells, the runs (j0, j1, step, column) of drawn cells with one step and
    one column."""
    n_rows, n_cols = drawn.shape
    if n_cols == 0:
        return [[] for _ in range(n_rows)]
    rows: list = []
    for i in range(n_rows):
        d_row = drawn[i]
        if not d_row.any():
            rows.append([])
            continue
        s_row = step[i]
        c_row = column[i]
        # Transition wherever drawn flips OR (both drawn and step or column changes).
        chg = np.empty(n_cols + 1, dtype=bool)
        chg[0] = True
        chg[n_cols] = True
        chg[1:n_cols] = (d_row[1:] != d_row[:-1]) | (
            d_row[1:] & ((s_row[1:] != s_row[:-1]) | (c_row[1:] != c_row[:-1]))
        )
        edges = np.flatnonzero(chg).tolist()
        d_l = d_row.tolist()
        s_l = s_row.tolist()
        c_l = c_row.tolist()
        rows.append([(a, b, s_l[a], c_l[a]) for a, b in itertools.pairwise(edges) if d_l[a]])
    return rows


def _union_adjacent_runs(sr_l: list[int], sc_l: list[int], ec_l: list[int]) -> list[int]:
    """Union-find parents for 8-connected horizontal runs."""
    n_runs = len(sr_l)
    parent = list(range(n_runs))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    row_ranges: list[tuple[int, int]] = []
    idx = 0
    while idx < n_runs:
        r0, j = sr_l[idx], idx + 1
        while j < n_runs and sr_l[j] == r0:
            j += 1
        row_ranges.append((idx, j))
        idx = j
    for (p0, p1), (c0, c1) in itertools.pairwise(row_ranges):
        if sr_l[c0] != sr_l[p0] + 1:
            continue
        pi, ci = p0, c0
        while pi < p1 and ci < c1:
            if sc_l[pi] <= ec_l[ci] and sc_l[ci] <= ec_l[pi]:
                ra, rb = find(pi), find(ci)
                if ra != rb:
                    parent[max(ra, rb)] = min(ra, rb)
            if ec_l[pi] < ec_l[ci]:
                pi += 1
            else:
                ci += 1
    return [find(i) for i in range(n_runs)]


def _mask_runs_cropped(mask):
    """Crop boolean mask to its tight True bbox and return (ry0, cx0, sr_l, sc_l, ec_l) or None."""
    row_any = mask.any(axis=1)
    if not row_any.any():
        return None
    ry = np.flatnonzero(row_any)
    ry0, ry1 = int(ry[0]), int(ry[-1]) + 1
    sub = mask[ry0:ry1]
    cx = np.flatnonzero(sub.any(axis=0))
    cx0, cx1 = int(cx[0]), int(cx[-1]) + 1
    sub = sub[:, cx0:cx1]
    sh, sw = sub.shape
    padded = np.zeros((sh, sw + 2), dtype=np.int8)
    padded[:, 1:-1] = sub
    diff = np.diff(padded, axis=1)
    sr, sc = np.nonzero(diff == 1)
    _, ec = np.nonzero(diff == -1)
    if not len(sr):
        return None
    return ry0, cx0, sr.tolist(), sc.tolist(), ec.tolist()


def _labels(mask):
    """The 8-connected groups of a boolean mask: (label image, -1 off the mask; their
    bounding boxes (x0, x1, y0, y1) by label)."""
    from dsfforza import _accel

    fast = _accel.dash_cc_labels(mask, need_labels=True)
    if fast is not None:
        return fast
    h, w = mask.shape
    labels = np.full((h, w), -1, np.int32)
    got = _mask_runs_cropped(mask)
    if got is None:
        return labels, []
    ry0, cx0, sr_l, sc_l, ec_l = got
    roots = _union_adjacent_runs(sr_l, sc_l, ec_l)
    root_to_lab: dict[int, int] = {}
    boxes_mut: list[list[int]] = []
    for rt, r, x0, x1 in zip(roots, sr_l, sc_l, ec_l, strict=True):
        ar, ax0, ax1 = r + ry0, x0 + cx0, x1 + cx0
        lab = root_to_lab.get(rt)
        if lab is None:
            lab = len(boxes_mut)
            root_to_lab[rt] = lab
            boxes_mut.append([ax0, ax1, ar, ar + 1])
        else:
            b = boxes_mut[lab]
            b[0] = min(b[0], ax0)
            b[1] = max(b[1], ax1)
            b[3] = max(b[3], ar + 1)
        labels[ar, ax0:ax1] = lab
    return labels, [tuple(b) for b in boxes_mut]


def _components(mask) -> list:
    """Bounding boxes (x0, x1, y0, y1) of the 8-connected groups of a boolean mask."""
    from dsfforza import _accel

    fast = _accel.dash_cc_labels(mask, need_labels=False)
    if fast is not None:
        return fast
    got = _mask_runs_cropped(mask)
    if got is None:
        return []
    ry0, cx0, sr_l, sc_l, ec_l = got
    roots = _union_adjacent_runs(sr_l, sc_l, ec_l)
    root_to_lab: dict[int, int] = {}
    boxes_mut: list[list[int]] = []
    for rt, r, x0, x1 in zip(roots, sr_l, sc_l, ec_l, strict=True):
        ar, ax0, ax1 = r + ry0, x0 + cx0, x1 + cx0
        lab = root_to_lab.get(rt)
        if lab is None:
            lab = len(boxes_mut)
            root_to_lab[rt] = lab
            boxes_mut.append([ax0, ax1, ar, ar + 1])
        else:
            b = boxes_mut[lab]
            b[0] = min(b[0], ax0)
            b[1] = max(b[1], ax1)
            b[3] = max(b[3], ar + 1)
    return [tuple(b) for b in boxes_mut]


def _hull(group, x0: int, y0: int, corners: bool = True) -> list:
    """Convex hull of the True pixels of `group` (a mask whose top left pixel is (x0, y0)):
    of their corners (a polygon covering them), or of their centres."""
    from dsfforza import _accel

    fast = _accel.dash_hull(group, x0, y0, corners=corners)
    if fast is not None:
        return fast
    col_any = group.any(axis=0)
    xs = np.flatnonzero(col_any)
    if not len(xs):
        return []
    sub = group[:, xs]
    ymin = np.argmax(sub, axis=0)
    ymax = group.shape[0] - 1 - np.argmax(sub[::-1], axis=0)
    if corners:
        pts_set = set()
        for x, y_lo, y_hi in zip(xs.tolist(), ymin.tolist(), ymax.tolist(), strict=True):
            xx = x0 + x
            pts_set.add((xx, y0 + y_lo))
            pts_set.add((xx + 1, y0 + y_lo))
            pts_set.add((xx, y0 + y_hi + 1))
            pts_set.add((xx + 1, y0 + y_hi + 1))
        pts = sorted(pts_set)
    else:
        pts_set = set()
        for x, y_lo, y_hi in zip(xs.tolist(), ymin.tolist(), ymax.tolist(), strict=True):
            xx = x0 + x + 0.5
            pts_set.add((xx, y0 + y_lo + 0.5))
            if y_hi != y_lo:
                pts_set.add((xx, y0 + y_hi + 0.5))
        pts = sorted(pts_set)
    if len(pts) < 3:
        return pts

    def half(points):
        out = []
        for q in points:
            qx, qy = q
            while len(out) >= 2:
                ox, oy = out[-2]
                ax, ay = out[-1]
                if (ax - ox) * (qy - oy) - (ay - oy) * (qx - ox) <= 0:
                    out.pop()
                else:
                    break
            out.append(q)
        return out

    lower, upper = half(pts), half(pts[::-1])
    return lower[:-1] + upper[:-1]


def _area(poly) -> float:
    return abs(sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(poly, poly[1:] + poly[:1], strict=True))) / 2


def _polygon_mask(poly, box):
    """Pixels of `box` (x0, x1, y0, y1) whose centres are inside the polygon."""
    from PIL import Image, ImageDraw

    x0, x1, y0, y1 = box
    img = Image.new("L", (x1 - x0, y1 - y0), 0)
    ImageDraw.Draw(img).polygon([(x - x0 - 0.5, y - y0 - 0.5) for x, y in poly], fill=255)
    return np.asarray(img) > 0


def _means(base, ev_step, ev_col, on, box, k: int):
    """(rest, colours, steps) of a piece lit at step k over the pixels `on` (a mask of
    `box`): their mean colours at rest and after each change, like bar_cells' cells; None
    if they hardly change."""
    x0, x1, y0, y1 = box
    on = on.reshape(-1)
    if not on.any():
        return None
    rest = base[y0:y1, x0:x1, :3].reshape(-1, 3)[on].mean(0)
    state, colours = base[y0:y1, x0:x1, :3], []
    for level in range(CHANGES):
        state = np.where((ev_step[level][y0:y1, x0:x1] >= 0)[..., None], ev_col[level][y0:y1, x0:x1], state)
        colours.append(state.reshape(-1, 3)[on].mean(0))
    if np.abs(colours[0] - rest).max() <= LIT_DIFFERENCE:
        return None
    first = ev_step[0][y0:y1, x0:x1].reshape(-1)[on]
    steps, lit = [int(k)], first >= 0
    for level in range(1, CHANGES):
        later = ev_step[level][y0:y1, x0:x1].reshape(-1)[on]
        has = lit & (later >= 0)
        steps.append(int(k + np.median(later[has] - first[has])) if has.sum() * 2 >= max(1, lit.sum()) else -1)
    return rest, np.stack(colours), steps


def _rect(box) -> list:
    x0, x1, y0, y1 = box
    return [(x0, y1), (x1, y1), (x1, y0), (x0, y0)]


def _segment_labels(mask):
    """The parts of a boolean mask joined only by bridges a pixel or two wide (the
    antialiased pixels under a segmented bar's separators): the mask opened (eroded by a
    pixel, labelled, grown back by two inside the mask). Pixels of no part are -1."""
    from dsfforza import _accel

    fast = _accel.dash_segment_labels(mask)
    if fast is not None:
        return fast
    m = np.pad(mask, 1)
    core = mask & m[:-2, 1:-1] & m[2:, 1:-1] & m[1:-1, :-2] & m[1:-1, 2:]
    labels, _ = _labels(core)
    for _ in range(2):
        grown = labels.copy()
        for dy, dx in ((-1, 0), (1, 0), (0, -1), (0, 1)):
            shifted = np.full(labels.shape, -1, np.int32)
            ys = slice(max(0, dy), labels.shape[0] + min(0, dy))
            yd = slice(max(0, -dy), labels.shape[0] + min(0, -dy))
            xs = slice(max(0, dx), labels.shape[1] + min(0, dx))
            xd = slice(max(0, -dx), labels.shape[1] + min(0, -dx))
            shifted[yd, xd] = labels[ys, xs]
            take = mask & (grown < 0) & (shifted >= 0)
            grown[take] = shifted[take]
        labels = grown
    count = int(labels.max()) + 1
    ys, xs = np.nonzero(labels >= 0)
    ns = labels[ys, xs]
    lo_x, lo_y = np.full(count, labels.shape[1]), np.full(count, labels.shape[0])
    hi_x, hi_y = np.zeros(count, int), np.zeros(count, int)
    np.minimum.at(lo_x, ns, xs)
    np.minimum.at(lo_y, ns, ys)
    np.maximum.at(hi_x, ns, xs + 1)
    np.maximum.at(hi_y, ns, ys + 1)
    return labels, [(int(a), int(b), int(c), int(d)) for a, b, c, d in zip(lo_x, hi_x, lo_y, hi_y, strict=True)]


def bar_segments(base, ev_step, ev_col, shown, detail, c: int):
    """Segments: parts of what the rpm lights (`_segment_labels`: joined to the rest by
    bridges a pixel or two wide at most) lit within SEGMENT_STEPS steps and nearly convex,
    each one piece over its convex hull, lit at its median step: shift lights and LEDs (the Zonda
    Cinque's, on displays of their own), the segments of segmented bars (GranTurismo S,
    599XX, LP700-4). Cells would cut a segment into parts, each mostly off a light's
    display or over the separators between segments. The hull is the segment's core's
    (its rim may reach over a separator); it takes in at most SEGMENT_FOREIGN of other
    lit pixels or earlier segments and SEGMENT_DETAIL of static detail or pixels off the
    display. Specks under half a cell (a needle's trace) are left to the cells,
    which average them as the eye would. Returns ([(outline, rest, colours, steps)], the
    pixels the segments cover)."""
    first = ev_step[0]
    lit_mask = first >= 0
    lit_padded = np.pad(lit_mask, 1)
    labels, boxes = _segment_labels(lit_mask)
    covered = np.zeros(first.shape, bool)
    out = []
    for n, (x0, x1, y0, y1) in enumerate(boxes):
        group = labels[y0:y1, x0:x1] == n
        s = first[y0:y1, x0:x1][group]
        if s.max() - s.min() > SEGMENT_STEPS or min(x1 - x0, y1 - y0) < c / 2 or group.sum() < c * c / 4:
            continue
        outline = _hull(group, x0, y0)
        if len(outline) < 3 or _area(outline) > SEGMENT_HULL * group.sum():
            continue  # not convex (an arc lit at one step): cells
        # The piece covers the segment's core (pixels whose 4 neighbours are lit too): its
        # antialiased rim may reach over a separator.
        lit = lit_padded[y0 : y1 + 2, x0 : x1 + 2]
        core = group & lit[:-2, 1:-1] & lit[2:, 1:-1] & lit[1:-1, :-2] & lit[1:-1, 2:]
        if core.sum() < 3:
            continue
        hull = _hull(core, x0, y0)
        box = (x0, x1, y0, y1)
        inside = _polygon_mask(_hull(core, x0, y0, corners=False), box) | core
        if (
            len(hull) < 3
            or (inside & (detail[y0:y1, x0:x1] | ~shown[y0:y1, x0:x1])).sum() > SEGMENT_DETAIL * inside.sum()
        ):
            continue
        other = (labels[y0:y1, x0:x1] != n) & (first[y0:y1, x0:x1] >= 0) | covered[y0:y1, x0:x1]
        if (inside & other).sum() > SEGMENT_FOREIGN * inside.sum():
            continue
        m = _means(base, ev_step, ev_col, group, box, int(np.median(s)))
        if m is None:
            continue
        covered[y0:y1, x0:x1] |= inside | group
        out.append((hull, *m))
    return out, covered


def edge_pieces(base, ev_step, ev_col, shown, in_cell, c: int, detail=None) -> list:
    """The rpm's changes the segments and cells leave out (a bar along a display's edge,
    where cells are mostly off the display), per step and connected group as one
    rectangle: its box if EDGE_SHOWN of it is on the display, else the rows and columns of
    the box CELL_SHOWN shown. Each is off every drawn cell and earlier piece, a cell or
    more on each side (no slivers), and takes the mean colours of its shown pixels:
    [(outline, rest, colours, steps)] like bar_segments. `detail`: static_detail of these,
    if made already."""
    first = ev_step[0]
    if detail is None:
        detail = static_detail(base, ev_step, shown, c)
    taken = in_cell | detail  # drawn cells, detail, then each edge piece
    left = (first >= 0) & ~taken
    if not left.any():
        return []
    ly_nz = np.flatnonzero(left.any(axis=1))
    lx_nz = np.flatnonzero(left.any(axis=0))
    ly0, ly1 = int(ly_nz[0]), int(ly_nz[-1]) + 1
    lx0, lx1 = int(lx_nz[0]), int(lx_nz[-1]) + 1
    left_sub = left[ly0:ly1, lx0:lx1]
    first_sub = first[ly0:ly1, lx0:lx1]
    out = []
    for k in np.unique(first_sub[left_sub]):
        for bx0, bx1, by0, by1 in _components(left_sub & (first_sub == k)):
            x0, x1, y0, y1 = lx0 + bx0, lx0 + bx1, ly0 + by0, ly0 + by1
            if taken[y0:y1, x0:x1].any() or shown[y0:y1, x0:x1].mean() < EDGE_SHOWN:
                free_box = shown[y0:y1, x0:x1] & ~taken[y0:y1, x0:x1]
                (a, b), (t, u) = _shown_box(free_box, (0, x1 - x0, 0, y1 - y0), CELL_SHOWN)
                nx0, nx1 = x0 + int(math.floor(a)), x0 + int(math.ceil(b))
                ny0, ny1 = y0 + int(math.floor(t)), y0 + int(math.ceil(u))
                x0, x1, y0, y1 = nx0, nx1, ny0, ny1
                if x1 <= x0 or y1 <= y0 or not (shown[y0:y1, x0:x1] & ~taken[y0:y1, x0:x1]).all():
                    continue
            if min(x1 - x0, y1 - y0) < c:
                continue
            m = _means(base, ev_step, ev_col, shown[y0:y1, x0:x1], (x0, x1, y0, y1), int(k))
            if m is None:
                continue
            taken[y0:y1, x0:x1] = True
            out.append((_rect((x0, x1, y0, y1)), *m))
    return out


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


def _shown_spans(slots: list) -> list:
    """Per slot rectangle (x0, x1, y0, y1), the x span it is drawn over: where two
    neighbours overlap, each keeps its side of the middle of the overlap."""
    spans = [[r[0], r[1]] for r in slots]
    order = sorted(range(len(slots)), key=lambda k: slots[k][0])
    for left, right in itertools.pairwise(order):
        if spans[left][1] > spans[right][0]:
            cut = (spans[left][1] + spans[right][0]) / 2
            spans[left][1], spans[right][0] = cut, cut
    return [tuple(s) for s in spans]


def _shown_box(shown, rect, full: float = CELL_SHOWN) -> tuple:
    """The part of `rect` (x0, x1, y0, y1, pixels of the `shown` mask) to keep on the
    display: ((x0, x1), (y0, y1)), first the rows at least `full` shown, then, in those,
    the columns. Used only by legacy `edge_pieces()` (passing `CELL_SHOWN`); digit and
    gear cells clip directly against the display triangles via `_emit_partitioned_quads`."""
    x0, x1 = max(0, math.floor(rect[0])), min(shown.shape[1], math.ceil(rect[1]))
    y0, y1 = max(0, math.floor(rect[2])), min(shown.shape[0], math.ceil(rect[3]))
    sub = shown[y0:y1, x0:x1]
    rows = np.flatnonzero(sub.mean(1) >= full) if sub.size else []
    if not len(rows):
        return (rect[0], rect[0]), (rect[2], rect[2])
    cols = np.flatnonzero(sub[rows[0] : rows[-1] + 1].mean(0) >= full)
    if not len(cols):
        return (rect[0], rect[0]), (rect[2], rect[2])
    xs = (rect[0] if cols[0] == 0 else x0 + cols[0], rect[1] if cols[-1] == sub.shape[1] - 1 else x0 + cols[-1] + 1)
    ys = (rect[2] if rows[0] == 0 else y0 + rows[0], rect[3] if rows[-1] == sub.shape[0] - 1 else y0 + rows[-1] + 1)
    return xs, ys


def _rgba(colour) -> tuple:
    return (*(int(round(float(v) * 255)) for v in colour[:3]), 255)


def _subtree(dash, root: int) -> set:
    out, todo = set(), [root]
    while todo:
        i = todo.pop()
        out.add(i)
        todo += dash.children.get(i, [])
    return out


def _supports_tach_digits(dash, index):
    """A strip per decade only works for right-aligned, tabular integers.

    FH1 0x826a6678 / FM4 0x824f5198 pick zero decimals for LIST_TACH_UNIT
    zero. No fixed slots for fractional, centred or proportional readouts.
    """
    unit = dash.field("LIST_TACH_UNIT")
    if not unit or (unit[0] >> 3) & 7 != 1 or dash.number("LIST_TACH_UNIT") != 0:
        return False
    props, active = dash.props(index)
    obj = dash.objs[dash.E[index].id]
    if not active or int(props.get("horzalign", obj.props["halign"])) != 2:
        return False
    font = dash.assets.font(obj.props["font"])
    if not font or not all(ord(c) in font.glyphs for c in "0123456789"):
        return False
    return len({font.glyphs[ord(c)].advance for c in "0123456789"}) == 1


def speed_units(dash) -> str:
    """FH1 0x826a5f10..54 maps the contract enum to units 0x15 and 0x16
    (mph and km/h, table at 0x834870e8). FM4 0x824f494c..90 maps 0 and 1
    to 0x14 and 0x15. Only fall back to labels without that enum."""
    field = dash.field("LIST_SPEED_UNIT")
    if field and (field[0] >> 3) & 7 == 1 and (unit := dash.number("LIST_SPEED_UNIT")) in (0, 1):
        return "kmh" if unit else "mph"

    import re

    words = []
    for o in dash.fbf["objects"]:
        words.append(o.name)
        words.append(str(o.props.get("path", "")))
        words.append(str(o.props.get("text", "")))
    text = " ".join(words).lower()
    kmh = re.search(r"km\s*/\s*h|kmh|km_h|kph", text) is not None
    mph = "mph" in text
    return "kmh" if kmh and not mph else "mph"


def _rest_state(dash, tach_max: float) -> None:
    dash.text_override.clear()
    dash.apply_state(0.0, 0.0, "", tach_max_default=tach_max)
    for key in ("TEXT_SPEED", "TEXT_GEAR", "TEXT_TACH", *BLANK_TEXT):
        dash.text(key, "")


def _layer(dash, element: int, view, only=None):
    """One element alone, RGBA at the render scale, over the view."""
    from dsfforza.convert import dash_scene as ds

    return np.asarray(ds.render(dash, RT_W * SCALE, keep=lambda i: i == element, only=only, alpha=True, view=view))


# Roster-wide physical criterion across all 172 turning elements in 415 cached dash scenes:
# all 13 plain needles have aspect >= 4.91 (4.91..37.39), while all 159 rotating bar covers,
# masks, and fans (incl. Viper 2013's combined needle+fan at 2.98 and 30+ race MFDs at 3.18)
# have aspect <= 3.18.
NEEDLE_ASPECT = 4.0
NEEDLE_SAMPLES = 12  # poses the needle fit samples, up to full scale
NEEDLE_LIFT = 0.0025  # m towards the eye: a converted needle over the display
NEEDLE_METERS = {"METER_TACH": "tach", "METER_SPEED": "speed"}


def _turning(dash) -> dict:
    """Elements an rpm or speed meter turns: {element: family} for those with a
    rotation track on the meter's PROGRESS slide."""
    from dsfforza.convert import dash_scene as ds

    out = {}
    for key, family in NEEDLE_METERS.items():
        c = dash.bound(key)
        for s in dash.slides.get(c, []) if c is not None else []:
            if s["name"].upper() != "PROGRESS":
                continue
            for en in s["entries"]:
                for on, ti in en["tracks"]:
                    name = ds.HP.get(dash.bgf["tracks"][ti]["prop"] & 0xFFFFFF, "")
                    if on and name.startswith("rotation"):
                        out.setdefault(en["elem"], family)
    return out


def _pose(dash, element: int):
    """(2 x 2 A, t) of the first quad drawn in an element's subtree: world = local @ A + t."""
    sub = _subtree(dash, element)
    for d in dash.drawables():
        if d[-2] in sub and d[0] in ("quad", "mesh"):
            m = d[1]
            return m[:2, :2].copy(), m[3, :2].copy()
    return None


def _set_meter(dash, family: str, value: float, tach_max: float, speed_max: float) -> None:
    if family == "tach":
        for key in RPM_METERS:
            if dash.bound(key) is not None:
                dash.progress(key, value / tach_max)
    else:
        dash.progress("METER_SPEED", value / speed_max)


def gauge_scale(family: str, per_unit: float, top: float, units: str) -> tuple[float, float]:
    """(degrees per gauge unit, top in gauge units) for a needle fitted in the scene's
    units. DSF's gauges count rpm and mph (cockpit.geometry.GAUGE_UNITS: gauge 2's input
    is mph x 0.0125, FUN_00891670), so a speed needle on a km/h scene (speed_units) turns
    KMH_PER_MPH times as far per mph as per km/h, and its top in mph is the km/h top over
    KMH_PER_MPH. The sweep over the face (per_unit x top) stays the scene's."""
    if family == "speed" and units == "kmh":
        return per_unit * KMH_PER_MPH, top / KMH_PER_MPH
    return per_unit, top


def _fit_needle_turn(pose0, poses, values, top: float):
    """Fit pivot (RT pixels) and linear turn rate/rest angle from sampled needle poses."""

    def turn(p, q):
        r = np.linalg.solve(p[0], q[0])  # local rotation from pose p to pose q
        return math.atan2(r[0, 1], r[0, 0])

    # the world point the rest and the full-scale pose both hold (scene units, y up)
    A = np.linalg.solve(pose0[0], poses[-1][0])
    t = poses[-1][1] - pose0[1] @ A
    try:
        fixed = np.linalg.solve(np.eye(2) - A.T, t)
    except np.linalg.LinAlgError:
        return None
    pivot = (fixed[0] + RT_W / 2, RT_H / 2 - fixed[1])  # render-target pixels
    # Angles from the rest pose, unwrapped step by step; DSF's needle is linear, so
    # fit unweighted OLS angle = rest + rate x value over the full 0..top range
    # (matching cockpit.geometry.calibrate_gauge).
    angles, last = [], 0.0
    for q in poses:
        a_ = turn(pose0, q)
        while a_ - last > math.pi:
            a_ -= 2 * math.pi
        while a_ - last < -math.pi:
            a_ += 2 * math.pi
        angles.append(a_)
        last = a_
    rate, rest = np.polyfit(np.array([0.0, *values]), np.array([0.0, *angles]), 1)
    return pivot, rate, rest, rate * top


def _needles(dash, view, patches, tach_max: float, top_rpm: float) -> tuple[list, set]:
    """Needles the scene turns with the rpm or the speed, as DSF needles: a flat quad
    over the needle's rest pose, turned by the engine (gauge id 1 or 2) about the pivot
    the scene turns it about, at the scene's degrees per rpm or speed unit (mph or km/h:
    build_plan turns them into the gauge's, gauge_scale). Returns ([needle dicts], the
    elements they are made of)."""
    # Forza's CDigitalGauge (FM4 0x824f4904) reads LONG_MAX_SPEED (SPEED_MAX) directly
    # from the Anark scene with no default; all 8 turning speed needles define it.
    speed_max = dash.number("SPEED_MAX")
    found, elements = [], set()
    for element, family in _turning(dash).items():
        if any(n["family"] == family for n in found) or (family == "speed" and not speed_max):
            continue
        _rest_state(dash, tach_max)
        from dsfforza.convert import dash_scene as ds

        keep_tree = _subtree(dash, element)
        nbox, img = ds.render_cropped(
            dash, RT_W * SCALE, keep=lambda i, ks=keep_tree: i in ks, view=view, threshold=0.3
        )
        if nbox is None or img is None:
            continue
        alpha = img[..., 3] / 255.0
        ys, xs = np.nonzero(alpha > 0.3)
        if len(xs) < 6:
            continue
        pts = np.stack([xs + nbox[0], ys + nbox[2]], 1).astype(np.float64) / SCALE + (view[0], view[2])
        centre = pts.mean(0)
        _, vecs = np.linalg.eigh(np.cov((pts - centre).T))
        major, minor = vecs[:, 1], vecs[:, 0]
        a = (pts - centre) @ major
        b = (pts - centre) @ minor
        if (a.max() - a.min()) < NEEDLE_ASPECT * max(1.0, b.max() - b.min()):
            continue  # a cover or mask turning over a bar, not a needle
        top = top_rpm if family == "tach" else speed_max
        pose0 = _pose(dash, element)
        values = [top * k / NEEDLE_SAMPLES for k in range(1, NEEDLE_SAMPLES + 1)]
        poses = []
        for value in values:
            _set_meter(dash, family, value, tach_max, speed_max)
            poses.append(_pose(dash, element))
        _rest_state(dash, tach_max)
        if pose0 is None or any(q is None for q in poses):
            continue
        fit = _fit_needle_turn(pose0, poses, values, top)
        if fit is None:
            continue
        pivot, rate, rest, full = fit
        p = next((q for q in patches if q.contains(*pivot)), None)
        if p is None or abs(full) < 1e-3:
            continue
        # the needle's quad turned to the fitted rest (0 rpm / 0 mph)
        c, sn = math.cos(rest), math.sin(rest)
        ends = [centre + major * a.min() + minor * b.min(), centre + major * a.max() + minor * b.min()]
        ends += [centre + major * a.max() + minor * b.max(), centre + major * a.min() + minor * b.max()]
        # render-target y is down: a scene angle r turns (dx, -dy) by r
        ends = [
            np.array(
                (
                    pivot[0] + (e[0] - pivot[0]) * c - (-(e[1] - pivot[1])) * sn,
                    pivot[1] - ((e[0] - pivot[0]) * sn + (-(e[1] - pivot[1])) * c),
                )
            )
            for e in ends
        ]
        corners = [p.point(float(x), float(y), NEEDLE_LIFT) for x, y in ends]
        colour = tuple(int(c) for c in (img[ys, xs, :3].mean(0)).round()) + (255,)
        # The scene turns counter-clockwise for positive angles (y up); seen on the
        # display the same, so a negative angle is clockwise for the driver.
        found.append(
            {
                "family": family,
                "patch": p,
                "pivot": pivot,  # render-target pixels
                "pivot3d": p.point(*pivot),
                "rt": [tuple(float(c) for c in e) for e in ends],
                "corners": corners,
                "colour": colour,
                "per_unit": float(abs(math.degrees(rate))),  # degrees per rpm or scene speed unit
                "rest_deg": float(math.degrees(rest)),
                "reverse": bool(full > 0),  # counter-clockwise as the driver sees it
                "top": float(top),
            }
        )
        elements |= _subtree(dash, element)
    return found, elements


def _layer_cropped(dash, element: int, view, only=None):
    """Render one element layer tightly cropped to its non-empty alpha bounding box so
    we never allocate or scan full-screen 2560x1440x4 transparent buffers for small glyphs.
    Returns raw EDRAM E = sqrt(linear) so build_plan composites glyphs over the background
    in Forza's EDRAM space before encoding linear_to_srgb(E^2)."""
    from dsfforza.convert import dash_scene as ds

    return ds.render_cropped(dash, RT_W * SCALE, keep=lambda i: i == element, only=only, view=view, edram=True)


def _pack_cell_crops(items: list[tuple], cell: tuple[int, int, int, int]) -> list:
    """Blit each (box, crop) into a tight (cell_h, cell_w, 4) array matching img[y0:y1, x0:x1]."""
    cx0, cx1, cy0, cy1 = cell
    ch, cw = cy1 - cy0, cx1 - cx0
    out = []
    for item in items:
        if item is None:
            out.append(None)
            continue
        box, crop = item
        tile = np.zeros((ch, cw, 4), dtype=np.uint8)
        if box is not None and crop is not None:
            bx0, bx1, by0, by1 = box
            tile[by0 - cy0 : by1 - cy0, bx0 - cx0 : bx1 - cx0] = crop
        out.append(tile)
    return out


def _apply_rpm_diff(
    k: int,
    diff_p: np.ndarray,
    crop: np.ndarray,
    base_crop: np.ndarray,
    cur_u8: np.ndarray,
    state: tuple,
    thresh_u8: np.uint8,
    inv255: np.float32,
) -> tuple[np.ndarray, np.ndarray] | None:
    """Update RPM event/colour/flicker arrays for changed pixels `diff_p`; return overflow coords or None."""
    ev_step_sub, ev_col_sub, count_sub, flicker_sub = state
    py_m, px_m = np.nonzero(diff_p)
    cp, bp, up = crop[py_m, px_m], base_crop[py_m, px_m], cur_u8[py_m, px_m]
    db = np.maximum(cp, bp) - np.minimum(cp, bp)
    on_m = (db[:, 0] >= thresh_u8) | (db[:, 1] >= thresh_u8) | (db[:, 2] >= thresh_u8)
    cnt_m = count_sub[py_m, px_m]
    flk = (cnt_m > 0) & ~on_m
    if flk.any():
        flicker_sub[py_m[flk], px_m[flk]] = True
    du = np.maximum(cp, up) - np.minimum(cp, up)
    chg_m = ((du[:, 0] >= thresh_u8) | (du[:, 1] >= thresh_u8) | (du[:, 2] >= thresh_u8)) & on_m
    has_changed = bool(chg_m.any())
    if has_changed:
        for level in range(CHANGES):
            sel = chg_m & (cnt_m == level)
            if sel.any():
                ys_s, xs_s = py_m[sel], px_m[sel]
                ev_step_sub[level, ys_s, xs_s] = k
                ev_col_sub[level, ys_s, xs_s] = cp[sel].astype(np.float32) * inv255
    # while a pixel settles (fades in) its latest colour refines the change
    settle_m = ~chg_m & on_m & (cnt_m > 0)
    if settle_m.any():
        for level in range(CHANGES):
            sel = settle_m & (cnt_m == level + 1)
            if sel.any():
                ev_col_sub[level, py_m[sel], px_m[sel]] = cp[sel].astype(np.float32) * inv255
    if not has_changed:
        return None
    ov = chg_m & (cnt_m == CHANGES)
    ys_c, xs_c = py_m[chg_m], px_m[chg_m]
    count_sub[ys_c, xs_c] = np.minimum(cnt_m[chg_m] + 1, CHANGES)
    cur_u8[ys_c, xs_c] = cp[chg_m]
    return (py_m[ov], px_m[ov]) if ov.any() else None


def _accumulate_rpm_events_accel(frames_iter, base_u8: np.ndarray, thresh_u8: int, inv255: float):
    """Fast native path for _accumulate_rpm_events on contiguous dirty-box buffers."""
    from dsfforza import _accel

    hgt, wid = base_u8.shape[:2]
    ev_step = np.full((CHANGES, hgt, wid), -1, np.int32)
    ev_col = np.zeros((CHANGES, hgt, wid, 3), np.float32)
    flicker = np.zeros((hgt, wid), bool)
    cur_u8 = prev_crop = base_crop = ov_flags = sub_box = sub_state = None
    has_ov = 0
    for k, (box, crop) in enumerate(frames_iter):
        if box is None or crop is None:
            continue
        if cur_u8 is None:
            dx0, dx1, dy0, dy1 = box
            bh, bw = dy1 - dy0, dx1 - dx0
            sub_box = box
            base_crop = np.ascontiguousarray(base_u8[dy0:dy1, dx0:dx1])
            cur_u8 = base_crop.copy()
            prev_crop = base_crop
            sub_state = (
                np.full((CHANGES, bh, bw), -1, np.int32),
                np.zeros((CHANGES, bh, bw, 3), np.float32),
                np.zeros((bh, bw), np.int32),
                np.zeros((bh, bw), bool),
            )
            ov_flags = np.zeros((bh, bw), np.uint8)
        if crop is prev_crop and not has_ov:
            continue
        crop_c = np.ascontiguousarray(crop)
        rc = _accel.dash_rpm_diff(
            k,
            CHANGES,
            thresh_u8,
            inv255,
            crop_c,
            prev_crop,
            base_crop,
            cur_u8,
            sub_state[0],
            sub_state[1],
            sub_state[2],
            sub_state[3],
            ov_flags,
        )
        assert rc is not None
        has_ov = rc
        prev_crop = crop_c
    if sub_state is not None and sub_box is not None:
        dx0, dx1, dy0, dy1 = sub_box
        ev_step[:, dy0:dy1, dx0:dx1] = sub_state[0]
        ev_col[:, dy0:dy1, dx0:dx1] = sub_state[1]
        flicker[dy0:dy1, dx0:dx1] = sub_state[3]
    return ev_step, ev_col, flicker


def _accumulate_rpm_events(frames_iter, base_u8: np.ndarray):
    """Accumulate per-pixel RPM step/colour/flicker arrays from an iter_frame_diffs_rgb stream."""
    from dsfforza import _accel

    # Exact uint8 equivalent of abs(a/255 - b/255) > LIT_DIFFERENCE (verified across all 65536 pairs).
    thresh_u8 = np.uint8(int(LIT_DIFFERENCE * 255) + 1)
    inv255 = np.float32(1.0 / 255.0)
    if _accel.load() is not None:
        return _accumulate_rpm_events_accel(frames_iter, base_u8, int(thresh_u8), float(inv255))
    hgt, wid = base_u8.shape[:2]
    ev_step = np.full((CHANGES, hgt, wid), -1, np.int32)
    ev_col = np.zeros((CHANGES, hgt, wid, 3), np.float32)
    count = np.zeros((hgt, wid), np.int32)
    flicker = np.zeros((hgt, wid), bool)
    cur_u8 = None
    prev_crop = None
    overflow: tuple[np.ndarray, np.ndarray] | None = None
    for k, (box, crop) in enumerate(frames_iter):
        if box is None or crop is None:
            continue
        dx0, dx1, dy0, dy1 = box
        if cur_u8 is None:
            cur_u8 = base_u8[dy0:dy1, dx0:dx1].copy()
            base_crop = base_u8[dy0:dy1, dx0:dx1]
            prev_crop = base_crop
            state = (
                ev_step[:, dy0:dy1, dx0:dx1],
                ev_col[:, dy0:dy1, dx0:dx1],
                count[dy0:dy1, dx0:dx1],
                flicker[dy0:dy1, dx0:dx1],
            )
        if crop is prev_crop:
            if overflow is not None:
                # A pixel that overflowed count == CHANGES on the prior frame settles here even if unchanged.
                state[1][CHANGES - 1, overflow[0], overflow[1]] = (
                    crop[overflow[0], overflow[1]].astype(np.float32) * inv255
                )
                overflow = None
            continue
        # Pixels identical to the previous frame cannot flip on/changed/flicker or refine ev_col,
        # except pixels that overflowed count == CHANGES on the previous frame (handled via `overflow`).
        diff_p = (
            (crop[..., 0] != prev_crop[..., 0])
            | (crop[..., 1] != prev_crop[..., 1])
            | (crop[..., 2] != prev_crop[..., 2])
        )
        if overflow is not None:
            diff_p[overflow[0], overflow[1]] = True
            overflow = None
        prev_crop = crop
        if diff_p.any():
            overflow = _apply_rpm_diff(k, diff_p, crop, base_crop, cur_u8, state, thresh_u8, inv255)
    return ev_step, ev_col, flicker


def _poly_area(poly: list[tuple[float, float]]) -> float:
    s = 0.0
    n = len(poly)
    for i in range(n):
        x0, y0 = poly[i]
        x1, y1 = poly[(i + 1) % n]
        s += x0 * y1 - x1 * y0
    return 0.5 * s


def _is_convex(poly: list[tuple[float, float]]) -> bool:
    if len(poly) < 3:
        return False
    pts = list(reversed(poly)) if _poly_area(poly) < 0 else poly
    n = len(pts)
    for i in range(n):
        ax, ay = pts[i]
        bx, by = pts[(i + 1) % n]
        cx, cy = pts[(i + 2) % n]
        if (bx - ax) * (cy - by) - (by - ay) * (cx - bx) < -1e-9:
            return False
    return True


def _clean_poly(pts: list[tuple[float, float]]) -> list[tuple[float, float]]:
    out: list[tuple[float, float]] = []
    for pt in pts:
        if not out or abs(pt[0] - out[-1][0]) > 1e-9 or abs(pt[1] - out[-1][1]) > 1e-9:
            out.append(pt)
    if len(out) > 1 and abs(out[0][0] - out[-1][0]) <= 1e-9 and abs(out[0][1] - out[-1][1]) <= 1e-9:
        out.pop()
    return out if len(out) >= 3 else []


def _clip_halfplane(
    poly: list[tuple[float, float]], a: float, b: float, c: float
) -> tuple[list[tuple[float, float]], list[tuple[float, float]]]:
    """Split convex 2D polygon by a*x + b*y + c >= 0 (pos) vs <= 0 (neg).
    Canonicalizes segment endpoints so shared edges compute bit-identical split points."""
    n = len(poly)
    if not n:
        return [], []
    eps = 1e-9
    vals = []
    all_pos = True
    all_neg = True
    for x, y in poly:
        v = a * x + b * y + c
        vals.append(v)
        if v < -eps:
            all_pos = False
        if v > eps:
            all_neg = False
    if all_pos:
        return poly, []
    if all_neg:
        return [], poly
    pos: list[tuple[float, float]] = []
    neg: list[tuple[float, float]] = []
    for i in range(n):
        p0, v0 = poly[i], vals[i]
        nxt = i + 1 if i + 1 < n else 0
        p1, v1 = poly[nxt], vals[nxt]
        if v0 >= -eps:
            pos.append(p0)
        if v0 <= eps:
            neg.append(p0)
        if (v0 > eps and v1 < -eps) or (v0 < -eps and v1 > eps):
            if p0 <= p1:
                t = v0 / (v0 - v1)
                mid = (p0[0] + t * (p1[0] - p0[0]), p0[1] + t * (p1[1] - p0[1]))
            else:
                t = v1 / (v1 - v0)
                mid = (p1[0] + t * (p0[0] - p1[0]), p1[1] + t * (p0[1] - p1[1]))
            pos.append(mid)
            neg.append(mid)
    return _clean_poly(pos), _clean_poly(neg)


def _poly_bbox(poly: list[tuple[float, float]]) -> tuple[float, float, float, float]:
    p0 = poly[0]
    x0 = x1 = p0[0]
    y0 = y1 = p0[1]
    for x, y in poly[1:]:
        if x < x0:
            x0 = x
        elif x > x1:
            x1 = x
        if y < y0:
            y0 = y
        elif y > y1:
            y1 = y
    return x0, x1, y0, y1


def _split_by_convex(
    polys: list[list[tuple[float, float]]], cutter: list[tuple[float, float]]
) -> tuple[list[list[tuple[float, float]]], list[list[tuple[float, float]]]]:
    """Partition convex 2D polygons against convex polygon `cutter` -> (inside, outside)."""
    if _poly_area(cutter) < 0:
        cutter = list(reversed(cutter))
    cx0, cx1, cy0, cy1 = _poly_bbox(cutter)
    edges = []
    m = len(cutter)
    for i in range(m):
        x0, y0 = cutter[i]
        x1, y1 = cutter[(i + 1) % m]
        a, b = -(y1 - y0), x1 - x0
        ln = math.hypot(a, b)
        if ln > 1e-12:
            edges.append((a / ln, b / ln, -(a * x0 + b * y0) / ln))
    inside_all, outside_all = [], []
    cx0_p, cx1_m, cy0_p, cy1_m = cx0 + 1e-9, cx1 - 1e-9, cy0 + 1e-9, cy1 - 1e-9
    for poly in polys:
        px0, px1, py0, py1 = _poly_bbox(poly)
        if px1 <= cx0_p or px0 >= cx1_m or py1 <= cy0_p or py0 >= cy1_m:
            outside_all.append(poly)
            continue
        cur = poly
        outs = []
        for a, b, c in edges:
            cur, out = _clip_halfplane(cur, a, b, c)
            if out and abs(_poly_area(out)) > 1e-7:
                outs.append(out)
            if not cur:
                break
        if cur and abs(_poly_area(cur)) > 1e-7:
            inside_all.append(cur)
            outside_all.extend(outs)
        else:
            outside_all.append(poly)
    return inside_all, outside_all


def _point_in_tris_2d(x: float, y: float, tris_2d: list) -> bool:
    for item in tris_2d:
        (ax, ay), (bx, by), (cx, cy), d = item[:4]
        if len(item) > 4:
            xlo, xhi, ylo, yhi = item[4]
            if x < xlo or x > xhi or y < ylo or y > yhi:
                continue
        l1 = ((by - cy) * (x - cx) + (cx - bx) * (y - cy)) / d
        l2 = ((cy - ay) * (x - cx) + (ax - cx) * (y - cy)) / d
        if l1 >= -1e-6 and l2 >= -1e-6 and 1.0 - l1 - l2 >= -1e-6:
            return True
    return False


def _rect_covered(rect: tuple[float, float, float, float], pad: float, fronts: list[list]) -> bool:
    if not fronts:
        return False
    x0, x1, y0, y1 = rect[0] - pad, rect[1] + pad, rect[2] - pad, rect[3] + pad
    corners = ((x0, y0), (x1, y0), (x1, y1), (x0, y1))
    return any(all(_point_in_tris_2d(cx, cy, f_t2d) for cx, cy in corners) for f_t2d in fronts)


def _patch_components(patch: DisplayPatch) -> list[dict]:
    """Group `patch`'s triangles into 3D connected components, sorted back-to-front along
    `patch.towards_eye`, with affine-planarity fit and 3D bounding boxes."""
    vmap: dict[tuple[float, float, float], int] = {}
    tri_v = []
    for tri in patch.points:
        tv = []
        for pt in tri:
            key = (round(pt[0], 5), round(pt[1], 5), round(pt[2], 5))
            vi = vmap.get(key)
            if vi is None:
                vi = len(vmap)
                vmap[key] = vi
            tv.append(vi)
        tri_v.append(tv)
    adj: list[set[int]] = [set() for _ in range(len(tri_v))]
    v2t: dict[int, list[int]] = {}
    for ti, tv in enumerate(tri_v):
        for vi in tv:
            for o in v2t.get(vi, ()):
                adj[ti].add(o)
                adj[o].add(ti)
            v2t.setdefault(vi, []).append(ti)
    seen: set[int] = set()
    n_eye = np.array(patch.towards_eye, dtype=np.float64)
    comps = []
    for ti in range(len(tri_v)):
        if ti in seen:
            continue
        comp = []
        stk = [ti]
        seen.add(ti)
        while stk:
            u = stk.pop()
            comp.append(u)
            for w in adj[u]:
                if w not in seen:
                    seen.add(w)
                    stk.append(w)
        rts = np.array([patch.rt(uv) for k in comp for uv in patch.uv0[k]], dtype=np.float64)
        pts = np.array([pt for k in comp for pt in patch.points[k]], dtype=np.float64)
        A = np.column_stack([rts, np.ones(len(rts))])
        coef, _, _, _ = np.linalg.lstsq(A, pts, rcond=None)
        err = float(np.linalg.norm(A @ coef - pts, axis=1).max())
        tris_2d = []
        for k in comp:
            (ax, ay), (bx, by), (cx, cy) = (patch.rt(uv) for uv in patch.uv0[k])
            d = (by - cy) * (ax - cx) + (cx - bx) * (ay - cy)
            if abs(d) > 1e-12:
                pad = 1e-3 * max(abs(bx - ax), abs(cx - ax), abs(by - ay), abs(cy - ay), 1.0)
                bbox = (min(ax, bx, cx) - pad, max(ax, bx, cx) + pad, min(ay, by, cy) - pad, max(ay, by, cy) + pad)
                tris_2d.append(((ax, ay), (bx, by), (cx, cy), d, bbox))
        comps.append(
            {
                "tris": comp,
                "is_planar": err < PLANAR_TOLERANCE,
                "coef": coef,
                "tris_2d": tris_2d,
                "z_mean": float((pts @ n_eye).mean()),
                "bmin": pts.min(axis=0),
                "bmax": pts.max(axis=0),
            }
        )
    comps.sort(key=lambda c: c["z_mean"])
    return comps


def _edge_tjunction_scan(
    ax: float,
    ay: float,
    dx: float,
    dy: float,
    seg2: float,
    cross_tol: float,
    prim: list[float],
    sec: list[float],
    orig: list[int],
    p_lo: float,
    p_hi: float,
    s_lo: float,
    s_hi: float,
    *,
    prim_is_x: bool,
) -> list[tuple[float, float]]:
    lo_i = bisect_left(prim, p_lo - 1e-6)
    hi_i = bisect_right(prim, p_hi + 1e-6)
    if lo_i >= hi_i:
        return []
    s_lo_t, s_hi_t = s_lo - 1e-6, s_hi + 1e-6
    if prim[lo_i] == prim[hi_i - 1]:
        lo_i = bisect_left(sec, s_lo_t, lo_i, hi_i)
        hi_i = bisect_right(sec, s_hi_t, lo_i, hi_i)
        if lo_i >= hi_i:
            return []
    hits = []
    for k in range(lo_i, hi_i):
        sv = sec[k]
        if sv < s_lo_t or sv > s_hi_t:
            continue
        pv = prim[k]
        cx, cy = (pv, sv) if prim_is_x else (sv, pv)
        if abs((cx - ax) * dy - (cy - ay) * dx) >= cross_tol:
            continue
        t = ((cx - ax) * dx + (cy - ay) * dy) / seg2
        if 1e-5 < t < 1.0 - 1e-5:
            hits.append((t, orig[k], cx, cy))
    if len(hits) > 1:
        hits.sort()
    return [(cx, cy) for _, _, cx, cy in hits]


def _edge_tjunction_hits(
    ax: float,
    ay: float,
    bx: float,
    by: float,
    xs: list[float],
    ys: list[float],
    orig_ids: list[int],
    y_index: tuple[list[float], list[float], list[int]] | None = None,
) -> list[tuple[float, float]]:
    dx, dy = bx - ax, by - ay
    seg2 = dx * dx + dy * dy
    if seg2 < 1e-12:
        return []
    cross_tol = 1e-5 * math.sqrt(seg2)
    xlo, xhi = (ax, bx) if ax <= bx else (bx, ax)
    ylo, yhi = (ay, by) if ay <= by else (by, ay)
    if y_index is not None and abs(dy) < abs(dx):
        ys_y, xs_y, orig_y = y_index
        return _edge_tjunction_scan(
            ax, ay, dx, dy, seg2, cross_tol, ys_y, xs_y, orig_y, ylo, yhi, xlo, xhi, prim_is_x=False
        )
    return _edge_tjunction_scan(ax, ay, dx, dy, seg2, cross_tol, xs, ys, orig_ids, xlo, xhi, ylo, yhi, prim_is_x=True)


def _tjunction_edge_cache_accel(piece_list: list, xs, ys, orig_ids, y_index) -> dict:
    from dsfforza import _accel

    edge_cache: dict[tuple[float, float, float, float], list[tuple[float, float]]] = {}
    if _accel.load() is None:
        return edge_cache
    uniq_edges: list[tuple[float, float, float, float]] = []
    edge_seen: set[tuple[float, float, float, float]] = set()
    for poly, _ in piece_list:
        n = len(poly)
        for i in range(n):
            ax, ay = poly[i]
            bx, by = poly[i + 1 if i + 1 < n else 0]
            ek = (ax, ay, bx, by)
            if ek not in edge_seen and (bx, by, ax, ay) not in edge_seen:
                edge_seen.add(ek)
                uniq_edges.append(ek)
    if not uniq_edges:
        return edge_cache
    fast_tj = _accel.dash_tjunction_hits(
        np.asarray(uniq_edges, dtype=np.float64),
        np.asarray(xs, dtype=np.float64),
        np.asarray(ys, dtype=np.float64),
        np.asarray(orig_ids, dtype=np.int32),
        (
            np.asarray(y_index[0], dtype=np.float64),
            np.asarray(y_index[1], dtype=np.float64),
            np.asarray(y_index[2], dtype=np.int32),
        ),
    )
    if fast_tj is None:
        return edge_cache
    offs_l, hx_l, hy_l = (a.tolist() for a in fast_tj)
    for ei, ek in enumerate(uniq_edges):
        a_i, b_i = offs_l[ei], offs_l[ei + 1]
        edge_cache[ek] = [] if a_i == b_i else list(zip(hx_l[a_i:b_i], hy_l[a_i:b_i], strict=True))
    return edge_cache


def _insert_tjunctions(piece_list: list) -> list:
    """Insert vertices from adjacent polygons onto any edge they lie strictly inside so
    shared boundaries between id=5, id=1, and digits have zero T-junctions."""
    pts_all = []
    seen = set()
    for poly, _ in piece_list:
        for x, y in poly:
            key = (round(x, 6), round(y, 6))
            if key not in seen:
                seen.add(key)
                pts_all.append((x, y))
    if not pts_all:
        return piece_list
    # Sort unique points by (x, y) and by (y, x) so identical-x / identical-y runs support binary search.
    # Keep original index for identical tie-breaking on equal projection parameter t.
    indexed_x = sorted(((x, y, idx) for idx, (x, y) in enumerate(pts_all)), key=lambda item: (item[0], item[1]))
    xs = [item[0] for item in indexed_x]
    ys = [item[1] for item in indexed_x]
    orig_ids = [item[2] for item in indexed_x]
    indexed_y = sorted(((y, x, idx) for idx, (x, y) in enumerate(pts_all)), key=lambda item: (item[0], item[1]))
    y_index = ([item[0] for item in indexed_y], [item[1] for item in indexed_y], [item[2] for item in indexed_y])
    edge_cache = _tjunction_edge_cache_accel(piece_list, xs, ys, orig_ids, y_index)
    out_list = []
    for poly, meta in piece_list:
        new_poly = []
        n = len(poly)
        for i in range(n):
            ax, ay = poly[i]
            bx, by = poly[i + 1 if i + 1 < n else 0]
            new_poly.append((ax, ay))
            ek = (ax, ay, bx, by)
            hits = edge_cache.get(ek)
            if hits is None:
                rev = edge_cache.get((bx, by, ax, ay))
                if rev is not None:
                    hits = rev[::-1] if len(rev) > 1 else rev
                else:
                    hits = _edge_tjunction_hits(ax, ay, bx, by, xs, ys, orig_ids, y_index)
                edge_cache[ek] = hits
            if hits:
                new_poly.extend(hits)
        out_list.append((new_poly, meta))
    return out_list


def _collect_planar_interior_runs(
    comp: dict,
    rows: dict,
    digs: list,
    segs: list,
    front_safe: list[list],
    front_near: list[list],
    cell_px: int,
) -> tuple[dict, list]:
    """On a flat affine-planar component, collect cell_runs strictly inside `comp` that don't
    overlap any digit or segment so they emit once without splitting across internal diagonals."""
    interior: dict[tuple[float, float], set[tuple[float, float]]] = {}
    pieces: list = []
    if not comp["is_planar"] or not rows:
        return interior, pieces
    tris_2d = comp["tris_2d"]
    seg_boxes = [
        (min(p[0] for p in sc), max(p[0] for p in sc), min(p[1] for p in sc), max(p[1] for p in sc))
        for scuts, _, _ in segs
        for sc in scuts
    ]
    for (y0, y1), rlist in rows.items():
        for x0, x1, u, v in rlist:
            rect = (x0, x1, y0, y1)
            if _rect_covered(rect, 0.0, front_safe):
                continue
            if not all(_point_in_tris_2d(cx, cy, tris_2d) for cx, cy in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))):
                continue
            if any(dx0 < x1 and x0 < dx1 and dy0 < y1 and y0 < dy1 for dx0, dx1, dy0, dy1, _, _ in digs):
                continue
            if any(sx0 < x1 and x0 < sx1 and sy0 < y1 and y0 < sy1 for sx0, sx1, sy0, sy1 in seg_boxes):
                continue
            interior.setdefault((y0, y1), set()).add((x0, x1))
            if not _rect_covered(rect, float(cell_px), front_near):
                pieces.append(([(x0, y0), (x1, y0), (x1, y1), (x0, y1)], (None, RPM, (u, v))))
    return interior, pieces


def _bary_3d(patch: DisplayPatch, k: int, x: float, y: float) -> tuple[float, float, float]:
    (ax, ay), (bx, by), (cx, cy) = (patch.rt(uv) for uv in patch.uv0[k])
    d = (by - cy) * (ax - cx) + (cx - bx) * (ay - cy)
    l1 = ((by - cy) * (x - cx) + (cx - bx) * (y - cy)) / d
    l2 = ((cy - ay) * (x - cx) + (ax - cx) * (y - cy)) / d
    l3 = 1.0 - l1 - l2
    pts = patch.points[k]
    return (
        l1 * pts[0][0] + l2 * pts[1][0] + l3 * pts[2][0],
        l1 * pts[0][1] + l2 * pts[1][1] + l3 * pts[2][1],
        l1 * pts[0][2] + l2 * pts[1][2] + l3 * pts[2][2],
    )


def _oriented_fan(corners: list[tuple[float, float, float]], towards_eye: tuple[float, float, float]) -> list:
    """Fan triangulation of a convex polygon oriented so cross(b-a, c-a) . towards_eye > 0."""
    n = len(corners)
    tris = [(0, i, i + 1) for i in range(1, n - 1)]
    for i, j, k in tris:
        a, b, c = corners[i], corners[j], corners[k]
        ux, uy, uz = b[0] - a[0], b[1] - a[1], b[2] - a[2]
        vx, vy, vz = c[0] - a[0], c[1] - a[1], c[2] - a[2]
        nx, ny, nz = uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx
        if nx * nx + ny * ny + nz * nz > 1e-20:
            if nx * towards_eye[0] + ny * towards_eye[1] + nz * towards_eye[2] < 0.0:
                return [(0, m + 1, m) for m in range(1, n - 1)]
            return tris
    return tris


def _clip_axis(
    poly: list[tuple[float, float]], axis: int, cut: float
) -> tuple[list[tuple[float, float]], list[tuple[float, float]]]:
    """Split on x (axis 0) or y (axis 1), keeping the positive side first.
    As in _clip_halfplane, order endpoints so adjacent edges split identically."""
    eps = 1e-9
    lo = hi = poly[0][axis]
    for point in poly[1:]:
        value = point[axis]
        if value < lo:
            lo = value
        elif value > hi:
            hi = value
    if lo >= cut - eps:
        return poly, []
    if hi <= cut + eps:
        return [], poly
    n = len(poly)
    pos: list[tuple[float, float]] = []
    neg: list[tuple[float, float]] = []
    for i in range(n):
        p0 = poly[i]
        v0 = p0[axis] - cut
        p1 = poly[i + 1 if i + 1 < n else 0]
        v1 = p1[axis] - cut
        if v0 >= -eps:
            pos.append(p0)
        if v0 <= eps:
            neg.append(p0)
        if (v0 > eps and v1 < -eps) or (v0 < -eps and v1 > eps):
            if p0 <= p1:
                t = v0 / (v0 - v1)
                mid = (p0[0] + t * (p1[0] - p0[0]), p0[1] + t * (p1[1] - p0[1]))
            else:
                t = v1 / (v1 - v0)
                mid = (p1[0] + t * (p0[0] - p1[0]), p1[1] + t * (p0[1] - p1[1]))
            pos.append(mid)
            neg.append(mid)
    return _clean_poly(pos), _clean_poly(neg)


def _slice_row_bands_prepared(
    rem: list[list[tuple[float, float]]],
    prepared_rows: list[tuple[tuple[float, float], list[tuple[float, float, float, float, bool]]]],
) -> tuple[dict[tuple[float, float], list], list]:
    """Slice remaining polygons horizontally at all active prepared row-band y-boundaries."""
    tx0 = min(pt[0] for p in rem for pt in p)
    tx1 = max(pt[0] for p in rem for pt in p)
    ty0 = min(pt[1] for p in rem for pt in p)
    ty1 = max(pt[1] for p in rem for pt in p)
    active = [
        rk
        for rk, rlist in prepared_rows
        if rk[1] > ty0 + 1e-9 and rk[0] < ty1 - 1e-9 and any(r[1] > tx0 + 1e-9 and r[0] < tx1 - 1e-9 for r in rlist)
    ]
    if not active:
        return {}, rem
    ys = sorted({v for rk in active for v in rk})
    bands: dict[tuple[float, float], list] = {}
    cur = [(poly, min(pt[1] for pt in poly), max(pt[1] for pt in poly)) for poly in rem]
    rem_out: list = []
    for yi, ycut in enumerate(ys):
        below, above = [], []
        for poly, py0, py1 in cur:
            if py0 >= ycut - 1e-9:
                above.append((poly, py0, py1))
            elif py1 <= ycut + 1e-9:
                below.append(poly)
            else:
                p_ab, p_bl = _clip_axis(poly, 1, ycut)
                if p_bl:
                    below.append(p_bl)
                if p_ab:
                    above.append((p_ab, ycut, py1))
        if yi == 0:
            rem_out.extend(below)
        else:
            bands[(ys[yi - 1], ycut)] = below
        cur = above
        if not cur:
            break
    rem_out.extend(poly for poly, _, _ in cur)
    return bands, rem_out


def _cut_row_runs_prepared(
    bands: dict,
    prepared_rows_map: dict[tuple[float, float], list[tuple[float, float, float, float, bool]]],
    k: int,
    out_pieces: list,
) -> list:
    """Split horizontal bands vertically at each active prepared cell_run; return remaining static polys."""
    rem_out: list = []
    for band_key, bpolys in bands.items():
        if not bpolys:
            continue
        rlist = prepared_rows_map.get(band_key)
        if not rlist:
            rem_out.extend(bpolys)
            continue
        cur = [(poly, min(pt[0] for pt in poly), max(pt[0] for pt in poly)) for poly in bpolys]
        bx0 = min(item[1] for item in cur)
        bx1 = max(item[2] for item in cur)
        for rx0, rx1, u, v, emit_here in rlist:
            if rx1 <= bx0 + 1e-9 or rx0 >= bx1 - 1e-9:
                continue
            next_b = []
            for poly, px0, px1 in cur:
                if px1 <= rx0 + 1e-9 or px0 >= rx1 - 1e-9:
                    next_b.append((poly, px0, px1))
                    continue
                r_part, l_part = _clip_axis(poly, 0, rx0)
                if l_part:
                    next_b.append((l_part, px0, rx0))
                if r_part:
                    rr_part, in_part = _clip_axis(r_part, 0, rx1)
                    if rr_part:
                        next_b.append((rr_part, rx1, px1))
                    if in_part and emit_here and abs(_poly_area(in_part)) > 1e-7:
                        out_pieces.append((in_part, (k, RPM, (u, v))))
            cur = next_b
            if not cur:
                break
        rem_out.extend(poly for poly, _, _ in cur)
    return rem_out


def _cut_tri_overlays_prepared(
    rem: list[list[tuple[float, float]]],
    tx0: float,
    tx1: float,
    ty0: float,
    ty1: float,
    prepared_digs: list,
    prepared_segs: list,
    k: int,
    pieces: list,
) -> list[list[tuple[float, float]]]:
    """Cut overlapping digit/gear boxes and RPM segments out of one triangle's remaining static polys."""
    for x0, x1, y0, y1, uvbox, slot, box_poly in prepared_digs:
        if x1 <= tx0 + 1e-9 or x0 >= tx1 - 1e-9 or y1 <= ty0 + 1e-9 or y0 >= ty1 - 1e-9:
            continue
        ins, rem = _split_by_convex(rem, box_poly)
        for g in ins:
            pieces.append((g, (k, slot, ((x0, x1, y0, y1), uvbox))))
        if not rem:
            return rem
    for sx0, sx1, sy0, sy1, sc, u, v, emit_near in prepared_segs:
        if sx1 <= tx0 + 1e-9 or sx0 >= tx1 - 1e-9 or sy1 <= ty0 + 1e-9 or sy0 >= ty1 - 1e-9:
            continue
        ins, rem = _split_by_convex(rem, sc)
        if emit_near:
            for g in ins:
                pieces.append((g, (k, RPM, (u, v))))
        if not rem:
            return rem
    return rem


def _prepare_partition_inputs(
    digs: list,
    segs: list,
    rows: dict,
    interior_runs: dict,
    front_safe: list[list],
    front_near: list[list],
    cell_px: int,
):
    prepared_digs = [
        (x0, x1, y0, y1, uvbox, slot, [(x0, y0), (x1, y0), (x1, y1), (x0, y1)])
        for x0, x1, y0, y1, uvbox, slot in digs
        if not _rect_covered((x0, x1, y0, y1), 0.0, front_safe)
    ]
    prepared_segs = []
    for scuts, u, v in segs:
        for sc in scuts:
            if abs(_poly_area(sc)) < 1e-7:
                continue
            sx0, sx1, sy0, sy1 = _poly_bbox(sc)
            rect = (sx0, sx1, sy0, sy1)
            if _rect_covered(rect, 0.0, front_safe):
                continue
            prepared_segs.append((sx0, sx1, sy0, sy1, sc, u, v, not _rect_covered(rect, float(cell_px), front_near)))
    prepared_rows: list[tuple[tuple[float, float], list[tuple[float, float, float, float, bool]]]] = []
    prepared_rows_map: dict[tuple[float, float], list[tuple[float, float, float, float, bool]]] = {}
    for rk in sorted(rows):
        int_set = interior_runs.get(rk, set())
        rlist = []
        for rx0, rx1, u, v in sorted(rows[rk]):
            rect = (rx0, rx1, rk[0], rk[1])
            if _rect_covered(rect, 0.0, front_safe):
                continue
            emit_here = (rx0, rx1) not in int_set and not _rect_covered(rect, float(cell_px), front_near)
            rlist.append((rx0, rx1, u, v, emit_here))
        if rlist:
            prepared_rows.append((rk, rlist))
            prepared_rows_map[rk] = rlist
    return prepared_digs, prepared_segs, prepared_rows, prepared_rows_map


def _partition_component(
    patch: DisplayPatch,
    comp: dict,
    front_safe: list[list],
    front_near: list[list],
    digs: list,
    segs: list,
    rows: dict,
    cell_px: int,
) -> list:
    """Partition all triangles of one connected component into mutually disjoint convex
    polygons for digits/gear, RPM bar pieces, and remaining static artwork."""
    interior_runs, pieces = _collect_planar_interior_runs(comp, rows, digs, segs, front_safe, front_near, cell_px)
    prepared_digs, prepared_segs, prepared_rows, prepared_rows_map = _prepare_partition_inputs(
        digs, segs, rows, interior_runs, front_safe, front_near, cell_px
    )
    for k in comp["tris"]:
        T = [patch.rt(uv) for uv in patch.uv0[k]]
        area = _poly_area(T)
        if abs(area) < 1e-7:
            continue
        if area < 0:
            T = [T[2], T[1], T[0]]
        tx0, tx1, ty0, ty1 = _poly_bbox(T)
        rem = _cut_tri_overlays_prepared([T], tx0, tx1, ty0, ty1, prepared_digs, prepared_segs, k, pieces)
        if prepared_rows and rem:
            bands, rem_out = _slice_row_bands_prepared(rem, prepared_rows)
            if bands:
                rem_out.extend(_cut_row_runs_prepared(bands, prepared_rows_map, k, pieces))
            rem = rem_out
        for g in rem:
            if abs(_poly_area(g)) > 1e-7:
                pieces.append((g, (k, STATIC, None)))
    return _insert_tjunctions(pieces) if (digs or segs or rows) else pieces


def _comp_rt_area(patch: DisplayPatch, comp: dict) -> float:
    return sum(abs(_poly_area([patch.rt(uv) for uv in patch.uv0[k]])) for k in comp["tris"])


def _drop_redundant_sheets(patch: DisplayPatch, comps: list[dict]) -> list[dict]:
    """Drop stacked duplicate sheets on the same physical display whose entire UV0 footprint
    is already covered by another sheet (e.g. HON_S2000_03's +2.09 mm masked glass strips
    100% inside its full backplate, or LEX_LFA_10's rear ring 100% behind its front oval).
    DSF's Digital_Dials pixel shader is opaque, so opaque duplicate sub-sheets parallax-clip
    the live screen behind them."""
    if len(comps) < 2:
        return comps
    areas = [_comp_rt_area(patch, c) for c in comps]
    pts_list = [[patch.rt(uv) for k in c["tris"] for uv in patch.uv0[k]] for c in comps]
    keep = []
    for i, ci in enumerate(comps):
        redundant = False
        for j, cj in enumerate(comps):
            if j == i:
                continue
            if abs(cj["z_mean"] - ci["z_mean"]) <= SHEET_SEPARATION_MIN:
                continue
            if not (np.all(ci["bmax"] + 0.01 >= cj["bmin"]) and np.all(cj["bmax"] + 0.01 >= ci["bmin"])):
                continue
            # Prefer the sheet with larger UV0 coverage; break ties by frontmost (higher z_mean).
            if areas[j] < areas[i] - 1e-3 or (abs(areas[j] - areas[i]) <= 1e-3 and cj["z_mean"] <= ci["z_mean"]):
                continue
            if pts_list[i] and all(_point_in_tris_2d(x, y, cj["tris_2d"]) for x, y in pts_list[i]):
                redundant = True
                break
        if not redundant:
            keep.append(ci)
    return keep


def _face_uvs(poly, slot, uv_info, art_uv, layers=()):
    if slot == STATIC:
        return [art_uv(x, y) for x, y in poly]
    if slot == RPM:
        return [uv_info] * len(poly)
    if slot[0] < 0:
        # Centre on the 1280x720 presentation before packing half floats.
        return [(*art_uv(x, y), x - RT_W / 2, y - RT_H / 2) for x, y in poly]
    (rx0, rx1, ry0, ry1), (u0, v0, u1, v1) = uv_info
    dx, dy = max(1e-9, rx1 - rx0), max(1e-9, ry1 - ry0)
    uvs = [(u0 + (u1 - u0) * (x - rx0) / dx, v0 + (v1 - v0) * (y - ry0) / dy) for x, y in poly]
    # The partition gives the cell one opaque draw. Preserve a light
    # crossing its background by supplying both the strip UV and scene XY.
    if any(x0 < rx1 and x1 > rx0 and y0 < ry1 and y1 > ry0 for (x0, x1, y0, y1), _, _ in layers):
        return [(*uv, x - RT_W / 2, y - RT_H / 2) for uv, (x, y) in zip(uvs, poly, strict=True)]
    return uvs


def _bar_layer_overlaps(layers, segs, rows):
    """Count potential conflicts before the partition gives live layers priority.

    Sampled bars lack the extra UVs that let a gear cell share a live layer.
    Segment bounds are conservative, so this is a diagnostic only.
    """
    if not layers or not (segs or rows):
        return 0
    boxes = [(x0, x1, y0, y1) for (y0, y1), runs in rows.items() for x0, x1, *_ in runs]
    boxes.extend(_poly_bbox(poly) for polys, _, _ in segs for poly in polys)
    return sum(
        1
        for (left, right, top, bottom), _, _ in layers
        for x0, x1, y0, y1 in boxes
        if left < x1 and right > x0 and top < y1 and bottom > y0
    )


def _pack_front_tris(fronts: list[list]) -> tuple[np.ndarray, np.ndarray]:
    if not fronts:
        return np.empty((0, 7), dtype=np.float64), np.zeros(1, dtype=np.int32)
    rows_t: list[tuple[float, float, float, float, float, float, float]] = []
    offs = [0]
    for grp in fronts:
        for item in grp:
            (ax, ay), (bx, by), (cx, cy), d = item[:4]
            rows_t.append((ax, ay, bx, by, cx, cy, d))
        offs.append(len(rows_t))
    return (
        np.asarray(rows_t, dtype=np.float64) if rows_t else np.empty((0, 7), dtype=np.float64),
        np.asarray(offs, dtype=np.int32),
    )


def _pack_partition_overlays(digs: list, segs: list, rows: dict, layers: list):
    dig_boxes = (
        np.asarray([(d[0], d[1], d[2], d[3]) for d in digs], dtype=np.float64)
        if digs
        else np.empty((0, 4), dtype=np.float64)
    )
    rpm_uvs: list[tuple[float, float]] = []
    seg_pts_list: list[tuple[float, float]] = []
    seg_poly_offs = [0]
    seg_uv_idx: list[int] = []
    for scuts, u, v in segs:
        uv_i = len(rpm_uvs)
        rpm_uvs.append((u, v))
        for sc in scuts:
            seg_pts_list.extend(sc)
            seg_poly_offs.append(len(seg_pts_list))
            seg_uv_idx.append(uv_i)
    seg_pts = np.asarray(seg_pts_list, dtype=np.float64) if seg_pts_list else np.empty((0, 2), dtype=np.float64)

    row_ys_list: list[tuple[float, float]] = []
    row_offs = [0]
    run_xs_list: list[tuple[float, float]] = []
    run_uv_idx: list[int] = []
    for (ry0, ry1), rlist in rows.items():
        row_ys_list.append((ry0, ry1))
        for rx0, rx1, u, v in rlist:
            uv_i = len(rpm_uvs)
            rpm_uvs.append((u, v))
            run_xs_list.append((rx0, rx1))
            run_uv_idx.append(uv_i)
        row_offs.append(len(run_xs_list))
    row_ys = np.asarray(row_ys_list, dtype=np.float64) if row_ys_list else np.empty((0, 2), dtype=np.float64)
    run_xs = np.asarray(run_xs_list, dtype=np.float64) if run_xs_list else np.empty((0, 2), dtype=np.float64)

    dig_meta = []
    for rx0, rx1, ry0, ry1, uvbox, slot in digs:
        has_layer = (
            slot[0] >= 0
            and bool(layers)
            and any(x0 < rx1 and x1 > rx0 and y0 < ry1 and y1 > ry0 for (x0, x1, y0, y1), _, _ in layers)
        )
        dig_meta.append((slot, ((rx0, rx1, ry0, ry1), uvbox), has_layer))

    arrays = (
        dig_boxes,
        seg_pts,
        np.asarray(seg_poly_offs, dtype=np.int32),
        np.asarray(seg_uv_idx, dtype=np.int32),
        row_ys,
        np.asarray(row_offs, dtype=np.int32),
        run_xs,
        np.asarray(run_uv_idx, dtype=np.int32),
    )
    return arrays, rpm_uvs, dig_meta


def _dig_piece_uvs(meta, poly, art_uv_slice, art_uv):
    slot, uv_info, has_layer = meta
    if slot[0] < 0:
        if art_uv_slice is not None:
            return [(u, v, x - RT_W / 2, y - RT_H / 2) for (u, v), (x, y) in zip(art_uv_slice, poly, strict=True)]
        return [(*art_uv(x, y), x - RT_W / 2, y - RT_H / 2) for x, y in poly]
    (rx0, rx1, ry0, ry1), (u0, v0, u1, v1) = uv_info
    dx, dy = max(1e-9, rx1 - rx0), max(1e-9, ry1 - ry0)
    if has_layer:
        return [
            (u0 + (u1 - u0) * (x - rx0) / dx, v0 + (v1 - v0) * (y - ry0) / dy, x - RT_W / 2, y - RT_H / 2)
            for x, y in poly
        ]
    return [(u0 + (u1 - u0) * (x - rx0) / dx, v0 + (v1 - v0) * (y - ry0) / dy) for x, y in poly]


def _append_partition_quads(plan: DigitalPlan, res, rpm_uvs, dig_meta, art_uv, fan_caches):
    poly_offs, piece_kind, piece_idx, piece_flip, pts_2d, pts_3d = res
    n_pieces = len(piece_kind)
    if not n_pieces:
        return
    pts_2d_all = list(zip(pts_2d[:, 0].tolist(), pts_2d[:, 1].tolist(), strict=True))
    pts_3d_all = list(zip(pts_3d[:, 0].tolist(), pts_3d[:, 1].tolist(), pts_3d[:, 2].tolist(), strict=True))
    try:
        au, av = art_uv(pts_2d[:, 0], pts_2d[:, 1])
        art_uv_all = list(zip(au.tolist(), av.tolist(), strict=True)) if isinstance(au, np.ndarray) else None
    except (TypeError, ValueError):
        art_uv_all = None

    fan_pos, fan_neg = fan_caches
    offs_l = poly_offs.tolist()
    kinds_l = piece_kind.tolist()
    idxs_l = piece_idx.tolist()
    flips_l = piece_flip.tolist()
    q_append = plan.quads.append
    for pi in range(n_pieces):
        s, e = offs_l[pi], offs_l[pi + 1]
        n_v = e - s
        poly = pts_2d_all[s:e]
        kind = kinds_l[pi]
        if kind == 0:
            slot = STATIC
            uvs = art_uv_all[s:e] if art_uv_all is not None else [art_uv(x, y) for x, y in poly]
        elif kind == 1:
            slot = RPM
            uvs = [rpm_uvs[idxs_l[pi]]] * n_v
        else:
            meta = dig_meta[idxs_l[pi]]
            slot = meta[0]
            uvs = _dig_piece_uvs(meta, poly, art_uv_all[s:e] if art_uv_all is not None else None, art_uv)
        flip = flips_l[pi]
        cache = fan_neg if flip else fan_pos
        fan = cache.get(n_v)
        if fan is None:
            fan = [(0, m + 1, m) for m in range(1, n_v - 1)] if flip else [(0, m, m + 1) for m in range(1, n_v - 1)]
            cache[n_v] = fan
        q = Quad(pts_3d_all[s:e], uvs, slot, fan, single_sided=True)
        q.rt = poly
        q_append(q)


def _emit_partitioned_quads_accel(
    plan: DigitalPlan,
    patches: list[DisplayPatch],
    digs: list,
    segs: list,
    rows: dict,
    cell_px: int,
    art_uv,
) -> bool:
    from dsfforza import _accel

    if _accel.load() is None:
        return False

    arrays, rpm_uvs, dig_meta = _pack_partition_overlays(digs, segs, rows, plan.layers)
    fan_caches: tuple[dict[int, list[tuple[int, int, int]]], dict[int, list[tuple[int, int, int]]]] = ({}, {})

    for patch in patches:
        comps = _drop_redundant_sheets(patch, _patch_components(patch))
        te_arr = np.asarray(patch.towards_eye, dtype=np.float64)
        for ci, comp in enumerate(comps):
            comp_tris = comp["tris"]
            if not comp_tris:
                continue
            front_safe: list[list] = []
            front_near: list[list] = []
            for oj, other in enumerate(comps):
                if oj <= ci:
                    continue
                dz = other["z_mean"] - comp["z_mean"]
                if dz > SHEET_SEPARATION_MIN and bool(
                    np.all(comp["bmax"] + 0.01 >= other["bmin"]) and np.all(other["bmax"] + 0.01 >= comp["bmin"])
                ):
                    (front_safe if dz > SHEET_SAFE_DEPTH else front_near).append(other["tris_2d"])
            tri_rt = np.empty((len(comp_tris), 6), dtype=np.float64)
            tri_p3 = np.empty((len(comp_tris), 9), dtype=np.float64)
            for ti, k in enumerate(comp_tris):
                (ax, ay), (bx, by), (cx, cy) = (patch.rt(uv) for uv in patch.uv0[k])
                tri_rt[ti] = (ax, ay, bx, by, cx, cy)
                p0, p1, p2 = patch.points[k]
                tri_p3[ti] = (p0[0], p0[1], p0[2], p1[0], p1[1], p1[2], p2[0], p2[1], p2[2])
            fs_t, fs_o = _pack_front_tris(front_safe)
            fn_t, fn_o = _pack_front_tris(front_near)
            res = _accel.dash_partition_component(
                tri_rt,
                tri_p3,
                comp["coef"],
                te_arr,
                fs_t,
                fs_o,
                fn_t,
                fn_o,
                *arrays,
                cell_px,
                is_planar=bool(comp["is_planar"]),
            )
            if res is None:
                return False
            _append_partition_quads(plan, res, rpm_uvs, dig_meta, art_uv, fan_caches)
    return True


def _emit_partitioned_quads(
    plan: DigitalPlan,
    patches: list[DisplayPatch],
    digs: list,
    segs: list,
    rows: dict,
    cell_px: int,
    art_uv,
) -> None:
    """Emit coplanar, non-overlapping, single-sided quads for every DisplayPatch."""
    if _emit_partitioned_quads_accel(plan, patches, digs, segs, rows, cell_px, art_uv):
        return
    for patch in patches:
        comps = _drop_redundant_sheets(patch, _patch_components(patch))
        for ci, comp in enumerate(comps):
            front_safe: list[list] = []
            front_near: list[list] = []
            for oj, other in enumerate(comps):
                if oj <= ci:
                    continue
                dz = other["z_mean"] - comp["z_mean"]
                if dz <= SHEET_SEPARATION_MIN:
                    continue
                if bool(np.all(comp["bmax"] + 0.01 >= other["bmin"]) and np.all(other["bmax"] + 0.01 >= comp["bmin"])):
                    (front_safe if dz > SHEET_SAFE_DEPTH else front_near).append(other["tris_2d"])
            pieces = _partition_component(patch, comp, front_safe, front_near, digs, segs, rows, cell_px)
            is_planar, coef = comp["is_planar"], comp["coef"]
            if is_planar:
                c00, c01, c02 = float(coef[0, 0]), float(coef[0, 1]), float(coef[0, 2])
                c10, c11, c12 = float(coef[1, 0]), float(coef[1, 1]), float(coef[1, 2])
                c20, c21, c22 = float(coef[2, 0]), float(coef[2, 1]), float(coef[2, 2])
            pt_cache: dict[tuple[float, float], tuple[float, float, float]] = {}
            for poly, (k, slot, uv_info) in pieces:
                corners = []
                for x, y in poly:
                    if is_planar:
                        key = (round(x, 6), round(y, 6))
                        p3 = pt_cache.get(key)
                        if p3 is None:
                            p3 = (
                                x * c00 + y * c10 + c20,
                                x * c01 + y * c11 + c21,
                                x * c02 + y * c12 + c22,
                            )
                            pt_cache[key] = p3
                    else:
                        p3 = _bary_3d(patch, k, x, y)
                    corners.append(p3)
                uvs = _face_uvs(poly, slot, uv_info, art_uv, plan.layers)
                tris = _oriented_fan(corners, patch.towards_eye)
                q = Quad(corners, uvs, slot, tris, single_sided=True)
                q.rt = poly
                plan.quads.append(q)


def _meter_gear_boxes(mask: np.ndarray, cell: int = 8) -> list[tuple[int, int, int, int]]:
    """Disjoint tight bounding boxes of changed pixels in a gear-picture mask,
    merging pixels within `cell` RT pixels into one indicator region."""
    h, w = mask.shape
    gh, gw = (h + cell - 1) // cell, (w + cell - 1) // cell
    grid = np.zeros((gh, gw), bool)
    ys, xs = np.nonzero(mask)
    if not len(xs):
        return []
    grid[ys // cell, xs // cell] = True
    seen = np.zeros_like(grid)
    boxes = []
    for r in range(gh):
        for c in range(gw):
            if not grid[r, c] or seen[r, c]:
                continue
            stack = [(r, c)]
            seen[r, c] = True
            r0 = r1 = r
            c0 = c1 = c
            while stack:
                cr, cc = stack.pop()
                r0, r1 = min(r0, cr), max(r1, cr)
                c0, c1 = min(c0, cc), max(c1, cc)
                for dr in (-1, 0, 1):
                    for dc in (-1, 0, 1):
                        nr, nc = cr + dr, cc + dc
                        if 0 <= nr < gh and 0 <= nc < gw and grid[nr, nc] and not seen[nr, nc]:
                            seen[nr, nc] = True
                            stack.append((nr, nc))
            sub = mask[r0 * cell : (r1 + 1) * cell, c0 * cell : (c1 + 1) * cell]
            sy, sx = np.nonzero(sub)
            boxes.append(
                (
                    c0 * cell + int(sx.min()),
                    c0 * cell + int(sx.max()) + 1,
                    r0 * cell + int(sy.min()),
                    r0 * cell + int(sy.max()) + 1,
                )
            )
    return boxes


def _meter_gear_strips(dash, view, shown: np.ndarray, keep_static, tach_max: float) -> list:
    """Render live 7-cell gear strips (GEAR_CHARS = R, 1..6) for PROGRESS_BAR
    CONTROL_PROGRESS_BAR_GEAR gauges (FH1 0x826ade64..0x826adf28, FM4
    0x82368d78..0x82368e30). Returns [(rect_scale, [7 RGB uint8 cell images])]."""
    from dsfforza.convert import dash_scene as ds

    mg = dash.bound("METER_GEAR")
    if mg is None or dash.behaviours.get(mg) != "PROGRESS_BAR":
        return []
    if not dash.flag("BOOLEAN_PROGRESS_BAR_GEAR_EXISTS", default=True):
        return []
    sub = {i for i in _subtree(dash, mg) if keep_static(i)}
    if not sub:
        return []
    lo, hi = dash.gear_range()
    clamped = [max(lo, min(hi, ds.parse_gear(ch))) for ch in GEAR_CHARS]
    uniq_gears = list(dict.fromkeys(clamped))
    if len(uniq_gears) < 2:
        return []
    sub_renders: dict[int, np.ndarray] = {}
    for gi in uniq_gears:
        _rest_state(dash, tach_max)
        dash._apply_gear(gi, 0.0, tach_max)
        sub_renders[gi] = np.asarray(
            ds.render(dash, RT_W, keep=lambda i, s=sub: i in s, alpha=True, view=view),
            np.uint8,
        )
    stack = np.stack([sub_renders[gi] for gi in uniq_gears], axis=0)
    diff = (stack != stack[0:1]).any(axis=(0, 3)) & shown
    if not diff.any():
        _rest_state(dash, tach_max)
        return []
    ux0, ux1, uy0, uy1 = view
    vw, vh = ux1 - ux0, uy1 - uy0
    strips = []
    for rx0, rx1, ry0, ry1 in _meter_gear_boxes(diff):
        bx0, bx1 = max(0, rx0 - 1), min(vw, rx1 + 1)
        by0, by1 = max(0, ry0 - 1), min(vh, ry1 + 1)
        sub_view = (ux0 + bx0, ux0 + bx1, uy0 + by0, uy0 + by1)
        full_renders: dict[int, np.ndarray] = {}
        for gi in uniq_gears:
            _rest_state(dash, tach_max)
            dash._apply_gear(gi, 0.0, tach_max)
            full_renders[gi] = np.asarray(ds.render(dash, RT_W * SCALE, keep=keep_static, view=sub_view), np.uint8)
        cells = [full_renders[gi] for gi in clamped]
        strips.append(((bx0 * SCALE, bx1 * SCALE, by0 * SCALE, by1 * SCALE), cells))
    _rest_state(dash, tach_max)
    return strips


def _pack_meter_gear(mg_strips: list, x: int, height: int) -> tuple[list, int]:
    """Pack METER_GEAR region columns into the atlas right-to-left starting at `x`,
    preserving each region's aspect ratio within one GEAR_PITCH band without starving
    artwork width."""
    if not mg_strips:
        return [], x
    pitch = int(GEAR_PITCH * height)
    ch = pitch - 2 * CELL_MARGIN
    budget = max(0, (x - MIN_ARTWORK) // 2)
    sizes = []
    for r, _ in mg_strips:
        rw, rh = max(1, r[1] - r[0]), max(1, r[3] - r[2])
        s = min(1.0, ch / rh)
        tw = max(4, int(math.ceil(rw * s / 4.0)) * 4)
        th = max(1, min(ch, int(round(rh * s))))
        sizes.append((rw, rh, tw, th))
    total_w = sum(tw + 2 * CELL_MARGIN for _, _, tw, _ in sizes)
    if total_w > budget >= len(sizes) * (4 + 2 * CELL_MARGIN):
        shrink = (budget - len(sizes) * 2 * CELL_MARGIN) / max(1, sum(tw for _, _, tw, _ in sizes))
        sizes = [
            (
                rw,
                rh,
                max(4, int(math.floor(tw * shrink / 4.0)) * 4),
                max(1, min(ch, int(round(th * shrink)))),
            )
            for rw, rh, tw, th in sizes
        ]
    elif total_w > budget:
        return [], x
    out = []
    for (r, cells), (_, _, tw, th) in zip(mg_strips, sizes, strict=True):
        cw = tw + 2 * CELL_MARGIN
        if x - cw < MIN_ARTWORK:
            break
        x -= cw
        out.append((x, cw, th, r, cells))
    return out, x


def _blit_meter_gear(plan: DigitalPlan, mg_cols: list, view: tuple, width: int, height: int, digs: list) -> None:
    """Blit 7-cell METER_GEAR strips onto the atlas and append their RT rectangles to `digs`."""
    from PIL import Image

    ux0, _, uy0, _ = view
    pitch = GEAR_PITCH * height
    for cx, cw, th, r, cells in mg_cols:
        tw = cw - 2 * CELL_MARGIN
        for n, img in enumerate(cells):
            tile = Image.fromarray(img).convert("RGBA").resize((tw, th), Image.LANCZOS)
            y = int(round(n * pitch)) + CELL_MARGIN
            plan.blit(cx + CELL_MARGIN, y, tile)
            t = np.asarray(tile)
            for m in range(CELL_MARGIN):
                plan.blit(cx + CELL_MARGIN, y - 1 - m, Image.fromarray(t[:1]))
                plan.blit(cx + CELL_MARGIN, y + th + m, Image.fromarray(t[-1:]))
        u0, u1 = (cx + CELL_MARGIN) / width, (cx + cw - CELL_MARGIN) / width
        v0, v1 = CELL_MARGIN / height, (CELL_MARGIN + th) / height
        rr = (ux0 + r[0] / SCALE, ux0 + r[1] / SCALE, uy0 + r[2] / SCALE, uy0 + r[3] / SCALE)
        digs.append((*rr, (u0, v0, u1, v1), GEAR))


def build_plan(dash, patches: list, redline: float, *, hd_dash: bool = False) -> DigitalPlan | None:
    """Build native needles, glyph strips and live opacity layers for a scene.
    Partition all of them against the display geometry in render-target space."""
    from PIL import Image

    from dsfforza.convert import dash_scene as ds

    if not patches:
        return None
    tach_max = dash.number("TACH_MAX") or redline
    units = speed_units(dash)
    report: dict = {"tach_max": tach_max, "patches": len(patches), "units": units}
    # The part of the scene the displays show (render-target pixels, whole).
    wins = [p.window() for p in patches]
    ux0, ux1 = max(0, math.floor(min(w[0] for w in wins))), min(RT_W, math.ceil(max(w[1] for w in wins)))
    uy0, uy1 = max(0, math.floor(min(w[2] for w in wins))), min(RT_H, math.ceil(max(w[3] for w in wins)))
    if ux1 - ux0 < 4 or uy1 - uy0 < 4:
        return None
    view = (ux0, ux1, uy0, uy1)
    # Needles become DSF needles and leave the artwork.
    found, needles = _needles(dash, view, patches, tach_max, min(tach_max, redline))
    for n in found:  # from the scene's speed units into the gauge's mph (#593)
        n["per_unit"], n["top"] = gauge_scale(n["family"], n["per_unit"], n["top"], units)
    report["needles"] = [n["family"] for n in found]

    from dsfforza.convert import dash_tracks

    _rest_state(dash, tach_max)
    shown = coverage(patches, view, ux1 - ux0, uy1 - uy0)
    layers = dash_tracks.collect(dash, view, tach_max, shown, exclude=needles)

    def keep_static(i):
        return i not in needles and i not in layers.elements

    # 1. The scene at rest.
    _rest_state(dash, tach_max)
    base_img = np.asarray(ds.render(dash, RT_W * SCALE, keep=keep_static, view=view), np.uint8)
    W = H = dash_shader.HD_SIZE if hd_dash else dash_shader.SIZE
    plan = DigitalPlan(W, H, bytearray(W * H * 4))

    # 2. Speed digits and gear: cells of the text element's glyphs (cropped tightly on render).
    columns = []  # (kind, cell images cropped to cell (None = blank), cell box, slot rects in render-scale px)
    for kind, key, count in (("speed", "TEXT_SPEED", SPEED_SLOTS), ("tach", "TEXT_TACH", len(TACH_DIGITS))):
        speed = dash.bound(key)
        if speed is None or (kind == "tach" and not _supports_tach_digits(dash, speed)):
            continue
        tmpl = "8" * count
        raw_cells: list = [None]
        for d in range(10):
            dash.text_override[speed] = tmpl[:-1] + str(d)
            raw_cells.append(_layer_cropped(dash, speed, view, {speed: {count - 1}}))
        dash.text_override[speed] = tmpl
        rects = [_layer_cropped(dash, speed, view, {speed: {count - 1 - j}})[0] for j in range(count)]
        boxes = [b for b, _ in raw_cells[1:] if b]
        _rest_state(dash, tach_max)
        if all(rects) and boxes:
            cell = (
                min(b[0] for b in boxes),
                max(b[1] for b in boxes),
                min(b[2] for b in boxes),
                max(b[3] for b in boxes),
            )
            # each slot: the '8' rect's offset applied to the cell box of slot 0
            slots = [(cell[0] + r[0] - rects[0][0], cell[1] + r[0] - rects[0][0], cell[2], cell[3]) for r in rects]
            columns.append((kind, _pack_cell_crops(raw_cells, cell), cell, slots))
    gear = dash.bound("TEXT_GEAR")
    if gear is not None:
        raw_cells = []
        for ch in GEAR_CHARS:
            dash.text_override[gear] = ch
            raw_cells.append(_layer_cropped(dash, gear, view))
        _rest_state(dash, tach_max)
        boxes = [b for b, _ in raw_cells if b]
        if boxes:
            cell = (
                min(b[0] for b in boxes),
                max(b[1] for b in boxes),
                min(b[2] for b in boxes),
                max(b[3] for b in boxes),
            )
            columns.append(("gear", _pack_cell_crops(raw_cells, cell), cell, [cell]))
    mg_strips = _meter_gear_strips(dash, view, shown, keep_static, tach_max)

    # 3. What the rpm changes: per pixel up to two changes (white -> green -> orange on
    # the LFA's ring), the step each happens at and the colour it brings. A pixel that
    # goes back to its rest colour (a needle sweeping past) stays at rest.
    # Text is handled by the separate digit strips above.
    def keep_rpm(i):
        return keep_static(i) and dash.E[i].type != 4

    # Up to the Forza redline, which the bar reaches at DSF's (the engine feeds
    # rpm / p42 x 0.5: the bar shows the rpm as a share of the redline).
    top = min(tach_max, redline)
    steps = [top * (k + 1) / RPM_STEPS for k in range(RPM_STEPS)]
    meters = [k for k in RPM_METERS if dash.bound(k) is not None and k not in layers.meters]
    frame_drawables = [[d for d in dash.drawables() if keep_rpm(d[-2])]]
    if meters:
        shift_ref = ds.SHIFT_LIGHTS_REDLINE_FRAC * max(1.0, redline)
        for rpm in steps:
            _rest_state(dash, tach_max)
            for key in meters:
                # Confirmed-static (FM4 0x82369a38, FH1 0x826ae994): SHIFT_LIGHTS uses rpm / (0.9 * redline),
                # scrubbing PROGRESS for <= 1.0 and playing looping FLASH for > 1.0.
                # TODO(fit, #506): only mixed/unsupported tracks reach this sampled
                # fallback. Opacity-only components use the live slides instead.
                dash.progress(key, rpm / shift_ref if key == "METER_SHIFT_LIGHTS" else rpm / tach_max)
            frame_drawables.append([d for d in dash.drawables() if keep_rpm(d[-2])])
        _rest_state(dash, tach_max)
    # Free ss=2 layers cached during base/needle renders before the ss=1 RPM sweep.
    if getattr(dash, "quad_cache", None) is not None:
        dash.quad_cache.layers.clear()
        dash.quad_cache.size = 0
    frames_iter = ds.iter_frame_diffs_rgb(dash, frame_drawables, RT_W, view=view)
    _, base_u8 = next(frames_iter)
    base1 = base_u8.astype(np.float32) * np.float32(1.0 / 255.0)
    hgt, wid = base1.shape[:2]
    if meters:
        ev_step, ev_col, flicker = _accumulate_rpm_events(frames_iter, base_u8)
    else:
        ev_step = np.full((CHANGES, hgt, wid), -1, np.int32)
        ev_col = np.zeros((CHANGES, hgt, wid, 3), np.float32)
        flicker = np.zeros((hgt, wid), bool)
    del frames_iter, frame_drawables
    if getattr(dash, "quad_cache", None) is not None:
        dash.quad_cache.layers.clear()
        dash.quad_cache.size = 0
    ev_step[:, flicker] = -1
    # Only what the displays' triangles show: Forza draws nothing of the scene off them.
    report["rpm_pixels_off_display"] = int(((ev_step[0] >= 0) & ~shown).sum())
    ev_step[:, ~shown] = -1
    report["rpm_pixels"] = int((ev_step[0] >= 0).sum())
    report["flicker_pixels"] = int(flicker.sum())
    # The bar pieces are drawn from cells no finer than PIECE_SIZE, box-filtered.
    size = pixel_size(patches)
    cell_px = max(1, math.ceil(PIECE_SIZE / size - 1e-6)) if size else 1
    detail = static_detail(base1, ev_step, shown, cell_px)
    segments, covered = bar_segments(base1, ev_step, ev_col, shown, detail, cell_px)
    rest_step = ev_step.copy()  # what the segments leave to the cells
    rest_step[:, covered] = -1
    rest_detail = (
        static_detail(base1, rest_step, shown, cell_px) if covered.any() else detail
    )  # for bar_cells and edge_pieces
    g_rest, g_col, g_step, lit = bar_cells(base1, rest_step, ev_col, shown, cell_px, covered, rest_detail)
    # lit pixels in no drawn cell (cells mostly off the display, or hardly changing)
    in_cell = np.repeat(np.repeat(lit, cell_px, 0), cell_px, 1)[:hgt, :wid] | covered
    edges = segments + edge_pieces(base1, rest_step, ev_col, shown, in_cell, cell_px, rest_detail)
    for outline, *_ in edges[len(segments) :]:
        (x0, y1), (x1, _), _, (_, y0) = outline
        in_cell[y0:y1, x0:x1] = True
    report["rpm_pixels_left_out"] = int(((ev_step[0] >= 0) & ~in_cell).sum())

    # Texture: columns on the right, the artwork on the left. The digital dials draw
    # opaque (no alpha test), so every cell carries the artwork under it.
    x = W
    cols = []  # (kind, slot index, x, width, strip y)
    pitches = {"speed": DIGIT_PITCH, "tach": TACH_PITCH, "gear": GEAR_PITCH}
    for kind, _, cell, slots in columns:
        pitch = int(pitches[kind] * H)
        aspect = (cell[1] - cell[0]) / max(1, cell[3] - cell[2])
        w = max(4, int(math.ceil((pitch - 2 * CELL_MARGIN) * aspect / 4.0)) * 4) + 2 * CELL_MARGIN
        for j in range(len(slots)):
            start = H // 2 if kind == "tach" and j % 2 else 0
            if start == 0:
                x -= w
            cols.append((kind, j, x, w, start))
    mg_cols, x = _pack_meter_gear(mg_strips, x, H)
    # Bar columns: one per (rest, first, second colour, steps between the changes).
    signatures, sig_img = {}, None
    if lit.any() or edges:
        # cells first, then the edge pieces
        e_rest = np.array([e[1] for e in edges], np.float32).reshape(-1, 3)
        e_col = np.array([e[2] for e in edges], np.float32).reshape(-1, CHANGES, 3)
        e_step = np.array([e[3] for e in edges], np.int32).reshape(-1, CHANGES)
        st = [np.concatenate([g_step[level][lit], e_step[:, level]]) for level in range(CHANGES)]
        states = [np.concatenate([g_rest[lit], e_rest])]
        states += [np.concatenate([g_col[level][lit], e_col[:, level]]) for level in range(CHANGES)]
        palette, labels = _palette(np.concatenate(states), PALETTE)
        n = len(states[0])
        lab = [labels[i * n : (i + 1) * n] for i in range(CHANGES + 1)]
        later = [np.where(st[level] >= 0, lab[level + 1], -1) for level in range(1, CHANGES)]
        gaps = [np.where(st[level] >= 0, st[level] - st[0], -1) for level in range(1, CHANGES)]
        keys = np.stack([lab[0], lab[1], *later, *gaps], 1)
        uniq, inverse, freq = np.unique(keys, axis=0, return_counts=True, return_inverse=True)
        # Preserve the legacy bar budget when adding a tachometer. The extra
        # digits share the artwork reserve, never the last 64 pixels of artwork.
        tach_width = sum(w for kind, _, _, w, start in cols if kind == "tach" and not start)
        room = max(0, min(MAX_BAR_COLUMNS, (x + tach_width - 256) // COLUMN, (x - MIN_ARTWORK) // COLUMN))
        order = np.argsort(-freq)
        keep = set(order[:room].tolist())
        # signatures that don't fit fold onto their first change only
        for s_idx in range(len(uniq)):
            if s_idx in keep:
                signatures[s_idx] = tuple(int(v) for v in uniq[s_idx])
        fold = {}
        for s_idx in range(len(uniq)):
            if s_idx not in keep:  # the most common kept column with the same first change,
                same = [k for k in order[:room] if tuple(uniq[k][:2]) == tuple(uniq[s_idx][:2])]
                if not same and room:  # else the nearest in rest and lit colour (a hole otherwise)
                    near = [((palette[uniq[k][:2]] - palette[uniq[s_idx][:2]]) ** 2).sum() for k in order[:room]]
                    same = [order[int(np.argmin(near))]]
                fold[s_idx] = int(same[0]) if same else -1
        if fold:
            lut = np.arange(len(uniq), dtype=np.intp)
            for k, v in fold.items():
                lut[k] = v
            inverse = lut[inverse.ravel()]
        else:
            inverse = inverse.ravel()
        sig_img = np.full(lit.shape, -1, np.int32)
        sig_img[lit] = inverse[: int(lit.sum())]
        edge_sig = inverse[int(lit.sum()) :]
        x -= COLUMN * len(signatures)
        bar_x = x
        report["bar_columns"] = len(signatures)
        report["bar_signatures"] = int(len(uniq))
    bg_w = (x // 4) * 4
    if bg_w < MIN_ARTWORK:
        return None
    # The artwork: the union of the displays' windows.
    k_bg = min(bg_w / max(1e-6, ux1 - ux0), H / max(1e-6, uy1 - uy0))
    if layers.boxes:
        k_bg, tiles = layers.layout(bg_w, H, view)
    bw, bh = max(1, int((ux1 - ux0) * k_bg)), max(1, int((uy1 - uy0) * k_bg))
    full = Image.fromarray(base_img)
    plan.blit(0, 0, full.convert("RGBA").resize((bw, bh), Image.LANCZOS))
    report["artwork"] = [bw, bh]

    def art_uv(px, py):
        return ((px - ux0) * k_bg / W, (py - uy0) * k_bg / H)

    # Digit and gear cells: cell 0 at the top (blank: the artwork), the engine adds the
    # offset. Each slot has its own column: the artwork under it differs.
    digs: list = []  # (x0, x1, y0, y1, uvbox, slot)
    digits = KMH_DIGITS if units == "kmh" else SPEED_DIGITS
    shown_x = {kind: _shown_spans(slots) for kind, _, _, slots in columns}
    for kind, j, cx, cw, start in cols:
        _, cells, cell, slots = next(c for c in columns if c[0] == kind)
        r = slots[j]
        pitch = pitches[kind] * H
        ch = int(pitch) - 2 * CELL_MARGIN
        x0, x1 = max(0, r[0]), min(base_img.shape[1], r[1])
        y0, y1 = max(0, r[2]), min(base_img.shape[0], r[3])
        if x1 <= x0 or y1 <= y0:
            continue
        under_e = ds.srgb_u8_to_edram(base_img[y0:y1, x0:x1, :3])
        for n, img in enumerate(cells):
            if img is None:
                tile = Image.fromarray(base_img[y0:y1, x0:x1, :3]).convert("RGBA")
            else:
                out_e = under_e.copy()
                g = img[y0 - r[2] : y1 - r[2], x0 - r[0] : x1 - r[0]].astype(np.float32) * np.float32(1.0 / 255.0)
                a = g[..., 3:4]
                out_e[: g.shape[0], : g.shape[1]] = out_e[: g.shape[0], : g.shape[1]] * (1 - a) + g[..., :3] * a
                tile = Image.fromarray(ds.edram_to_srgb_u8(out_e)).convert("RGBA")
            tile = tile.resize((cw - 2 * CELL_MARGIN, ch), Image.LANCZOS)
            y = start + int(round(n * pitch)) + CELL_MARGIN
            plan.blit(cx + CELL_MARGIN, y, tile)
            # the margins repeat the cell's edge texels: filtering at its border stays inside it
            t = np.asarray(tile)
            for m in range(CELL_MARGIN):
                plan.blit(cx + CELL_MARGIN, y - 1 - m, Image.fromarray(t[:1]))
                plan.blit(cx + CELL_MARGIN, y + ch + m, Image.fromarray(t[-1:]))
        # Neighbouring slots whose cells overlap (wide glyphs, tight tracking) meet half way:
        # two quads in one plane z-fight where they overlap.
        a, b = shown_x[kind][j]
        # The partition clips against the actual UV triangles, including slanted
        # edges. Only restrict the tile to the rendered part of the viewport here.
        a, b = max(a, x0), min(b, x1)
        row0, row1 = y0, y1
        if b - a < 1 or row1 - row0 < 1:
            continue
        u0, u1 = (cx + CELL_MARGIN) / W, (cx + cw - CELL_MARGIN) / W
        v0, v1 = (start + CELL_MARGIN) / H, (start + CELL_MARGIN + ch) / H
        uvbox = (
            u0 + (u1 - u0) * (a - x0) / (x1 - x0),
            v0,
            u0 + (u1 - u0) * (b - x0) / (x1 - x0),
            v1,
        )
        slot = {"speed": digits, "tach": TACH_DIGITS, "gear": [GEAR]}[kind][j]
        rr = (ux0 + a / SCALE, ux0 + b / SCALE, uy0 + row0 / SCALE, uy0 + row1 / SCALE)
        digs.append((*rr, uvbox, slot))
    _blit_meter_gear(plan, mg_cols, view, W, H, digs)
    if mg_cols:
        report["meter_gear"] = len(mg_cols)

    # Bar pieces: runs of cells along a row with one step and one column. A piece's v puts
    # its first change at its rpm (share of the redline), the column the later one the
    # same number of steps on.
    run_rows: dict[tuple[float, float], list] = {}
    seg_cuts: list = []
    if signatures:
        step_v = 0.5 * top / RPM_STEPS / max(1.0, redline)
        for col, sig in enumerate(signatures.values()):
            cx0 = bar_x + col * COLUMN
            c0, c1 = palette[sig[0]], palette[sig[1]]
            rows = [(0, BAR_LIT_FROM, c0), (BAR_LIT_FROM, 1.0, c1)]
            later, gaps = sig[2 : 2 + CHANGES - 1], sig[2 + CHANGES - 1 :]
            for lab_, gap in zip(later, gaps, strict=True):
                if lab_ >= 0 and gap > 0:
                    rows.append((BAR_LIT_FROM + gap * step_v, 1.0, palette[lab_]))
            for v0, v1, c in rows:
                plan.fill(cx0, int(math.ceil(v0 * H)), cx0 + COLUMN, int(math.ceil(v1 * H)), _rgba(c))
        col_of = {s_idx: k for k, s_idx in enumerate(signatures)}
        runs = cell_runs(g_step[0], sig_img, lit)
        pieces = 0
        for i, row in enumerate(runs):
            y0, y1 = float(uy0 + i * cell_px), float(uy0 + (i + 1) * cell_px)
            for run in row:
                j0, j1, k, s_idx = run
                if s_idx not in col_of:
                    continue
                x0, x1 = float(ux0 + j0 * cell_px), float(ux0 + j1 * cell_px)
                v = bar_v(0.5 * steps[k] / max(1.0, redline), H)
                u = (bar_x + col_of[s_idx] * COLUMN + COLUMN / 2) / W
                run_rows.setdefault((y0, y1), []).append((x0, x1, u, v))
                pieces += 1
        for (outline, _, _, e_steps), s_idx in zip(edges, edge_sig, strict=True):
            if int(s_idx) not in col_of:
                continue
            rt = [(float(ux0 + x), float(uy0 + y)) for x, y in outline]
            v = bar_v(0.5 * steps[e_steps[0]] / max(1.0, redline), H)
            u = (bar_x + col_of[int(s_idx)] * COLUMN + COLUMN / 2) / W
            scuts = [rt] if _is_convex(rt) else [[rt[0], rt[m], rt[m + 1]] for m in range(1, len(rt) - 1)]
            seg_cuts.append((scuts, u, v))
            pieces += 1
        report["bar_pieces"] = pieces
        report["bar_segments"] = len(segments)
        report["bar_edge_pieces"] = len(edges) - len(segments)
        report["bar_cell_mm"] = round(cell_px * size * 1000, 2)
    if layers.boxes:
        layers.encode(plan, tiles, digs, coverage=hd_dash and not (seg_cuts or run_rows))
        report["live_layers"] = len(plan.layers)
        report["live_tracks"] = len(plan.tracks)
        report["live_meters"] = sorted(layers.meters)
        if conflicts := _bar_layer_overlaps(plan.layers, seg_cuts, run_rows):
            report["bar_layer_overlaps"] = conflicts
    _emit_partitioned_quads(plan, patches, digs, seg_cuts, run_rows, cell_px, art_uv)
    drawn = {q.slot for q in plan.quads}
    for kind, slots in (("speed", SPEED_DIGITS + KMH_DIGITS), ("tach", TACH_DIGITS), ("gear", [GEAR])):
        if count := len(drawn.intersection(slots)):
            report[kind] = count
    if hd_dash and (plan.tracks or report.get("tach")):
        # Only FORZA_Dashboard2K reads these bounds. Static artwork starts
        # at (0,0), with zero encoding the full height. Integer-pitch strips
        # start at cx and derive their row from the live offset in the VS.
        plan.filter_cells[STATIC] = (bw, bh % H)
        for kind, j, cx, cw, _ in cols:
            if kind in ("speed", "tach"):
                slot = TACH_DIGITS[j] if kind == "tach" else digits[j]
                plan.filter_cells[slot] = (cw, cx)
    # Diagnostic luminance stats (no artificial dimming: dxt5_dds sets dwCaps | DDS_CAPS_SRGB
    # so Driver.exe enables D3DSAMP_SRGBTEXTURE = 1, matching all 14 vanilla *_Digital_Dials).
    from dsfforza import _accel

    fast_lum = _accel.dash_luminance_stats(base_img, shown, SCALE) if shown.any() else None
    if fast_lum is not None:
        report["luminance"] = [round(fast_lum[0], 1), round(fast_lum[1], 1)]
    else:
        big = np.repeat(np.repeat(shown, SCALE, 0), SCALE, 1)[: base_img.shape[0], : base_img.shape[1]]
        if big.any():
            lum = (
                base_img[: big.shape[0], : big.shape[1], :3][big].astype(np.float32)
                * np.float32(1.0 / 255.0)
                @ np.array([0.299, 0.587, 0.114], np.float32)
                * 255
            )
            report["luminance"] = [round(float(lum.mean()), 1), round(float(np.percentile(lum, 95)), 1)]
    plan.report = report
    plan.needles = found
    plan.patches = patches
    return plan


def digi_data(mph: float, rpm: float, gear: int, redline: float, *, rpm_floor: float = 0.0) -> dict:
    """g_fDigiData as FUN_00891670 fills it: (id, comp) -> v offset."""
    rpm = min(max(rpm, rpm_floor), redline)
    out = {RPM: 0.5 * rpm / max(1.0, redline), GEAR: gear / 7.0, (7, 0): 0.5 if gear else 0.0}
    for slots, value in ((SPEED_DIGITS, mph), (KMH_DIGITS, mph * KMH_PER_MPH), (TACH_DIGITS, rpm)):  # km/h: dsfcars.asi
        pitch = TACH_PITCH if slots == TACH_DIGITS else DIGIT_PITCH
        digits = str(int(abs(value) + 0.5))
        for k, slot in enumerate(slots):
            out[slot] = (int(digits[-1 - k]) + 1) * pitch if k < len(digits) else 0.0
    return out


def _sample(tex, u, v):
    """One bilinear wrap fetch, with u and v in texels (centre = n + 0.5)."""
    h, w = tex.shape[:2]
    x, y = np.floor(u - 0.5).astype(int), np.floor(v - 0.5).astype(int)
    fx, fy = (u - 0.5 - x)[..., None], (v - 0.5 - y)[..., None]
    top = (1 - fx) * tex[y % h, x % w] + fx * tex[y % h, (x + 1) % w]
    bottom = (1 - fx) * tex[(y + 1) % h, x % w] + fx * tex[(y + 1) % h, (x + 1) % w]
    return top * (1 - fy) + bottom * fy


def _cell_sample(plan, tex, slot, off, u, v, gradients):
    """Mirror Dashboard2K's screen-space box filter and VS strip bounds."""
    if slot not in plan.filter_cells or np.max(np.sum(gradients**2, axis=1)) <= 1:
        return _sample(tex, u, v)
    width, edge = plan.filter_cells[slot]
    if slot == STATIC:
        left, top, right, bottom = 0, 0, width, edge or plan.height
    else:
        tach = slot in TACH_DIGITS
        start = plan.height // 2 if tach and TACH_DIGITS.index(slot) % 2 else 0
        pitch = (TACH_PITCH if tach else DIGIT_PITCH) * plan.height
        row = start + off * plan.height
        left, right = edge + CELL_MARGIN, edge + width - CELL_MARGIN
        top, bottom = row + CELL_MARGIN, row + pitch - CELL_MARGIN
    total = np.zeros((*u.shape, 4))
    for x, y in itertools.product((np.arange(4) + 0.5) / 4 - 0.5, repeat=2):
        du, dv = x * gradients[0] + y * gradients[1]
        total += _sample(tex, np.clip(u + du, left + 0.5, right - 0.5), np.clip(v + dv, top + 0.5, bottom - 0.5))
    return total / 16


def _axis_coverage(centre, width, lo, hi):
    left = np.maximum(centre - width / 2, lo)
    right = np.minimum(centre + width / 2, hi)
    return (left + right) / 2, np.clip((right - left) / width, 0, 1)


def _live_rgb(plan, slot, tex, texel, rx, ry, weights, extent):
    from dsfforza.convert import dash_tracks

    rgb = np.sqrt(np.maximum(texel[..., :3], 0.0))
    last, first = divmod(-slot[0] - 1, dash_tracks.ROW)
    area = None
    if (
        first == last
        and plan.width == dash_shader.HD_SIZE
        and min(extent) > 0
        # First of the four identical taps for Dashboard2K's field(a,60).
        and tex[first // 2 * 4 + 1, first % 2 * 256 + 2 * 60, 3] > 0
    ):
        (left, right, top, bottom), _, _ = plan.layers[first]
        rx, fx = _axis_coverage(rx, extent[0], left, right)
        ry, fy = _axis_coverage(ry, extent[1], top, bottom)
        area = (fx * fy)[..., None]
    for j, ((left, right, top, bottom), (u0, u1, v0, v1), index) in enumerate(
        plan.layers[first : last + 1], start=first
    ):
        hit = (rx >= left) & (rx < right) & (ry >= top) & (ry < bottom)
        if not hit.any():
            continue
        u = u0 + (rx[hit] - left) * (u1 - u0) / (right - left)
        v = v0 + (ry[hit] - top) * (v1 - v0) / (bottom - top)
        colour = _sample(tex, u, v)
        a = colour[:, 3:4]
        w = weights[index]
        if plan.width >= dash_shader.SIZE and tex[j // 2 * 4 + 1, j % 2 * 256 + 2 * 61, 3] > 0:
            w *= w
        rgb[hit] += w * (np.minimum(colour[:, :3], a) - rgb[hit] * a)
    linear = np.clip(rgb, 0.0, 1.0) ** 2
    if area is not None:
        linear = texel[..., :3] + area * (linear - texel[..., :3])
    texel[..., :3] = linear


def preview(
    plan: DigitalPlan,
    mph: float,
    rpm: float,
    gear: int,
    redline: float,
    window=None,
    scale: float = 1.0,
    label: bool = True,
    flash_ms: float = 0.0,
    rpm_floor: float = 0.0,
):
    """Offline RT-space preview using the native pass's opaque, filtered RGB.
    Supply decoded BC3 bytes in plan.rgba to include compression in comparisons.
    For a packaged vehicle, supply p40 as rpm_floor and p42 as redline."""
    from PIL import Image, ImageDraw

    from dsfforza.convert import forza_materials as fm

    tex = np.frombuffer(plan.rgba, np.uint8).reshape(plan.height, plan.width, 4).astype(np.float32) / 255
    tex[:, :, :3] = fm.srgb_to_linear(tex[:, :, :3])
    rpm = min(max(rpm, rpm_floor), redline)
    weights = [track.opacity(rpm, redline, flash_ms) for track in plan.tracks]
    digi = digi_data(mph, rpm, gear, redline)
    pts = [p for q in plan.quads for p in q.rt]
    x0, x1, y0, y1 = window or (
        min(p[0] for p in pts),
        max(p[0] for p in pts),
        min(p[1] for p in pts),
        max(p[1] for p in pts),
    )
    w, h = int((x1 - x0) * scale) + 1, int((y1 - y0) * scale) + 1
    out = np.zeros((h, w, 3), np.uint8)
    gx, gy = np.meshgrid(np.arange(w) + 0.5, np.arange(h) + 0.5)
    for q in plan.quads:
        uvs = np.asarray(q.uvs, np.float16).astype(float)
        off = digi.get(q.slot, 0.0)
        for tri in q.triangles():
            P = [((q.rt[i][0] - x0) * scale, (q.rt[i][1] - y0) * scale) for i in tri]
            (ax, ay), (bx, by), (cx, cy) = P
            d = (by - cy) * (ax - cx) + (cx - bx) * (ay - cy)
            if abs(d) < 1e-9:
                continue
            bx0, bx1 = int(max(0, min(ax, bx, cx))), int(min(w, max(ax, bx, cx) + 1))
            by0, by1 = int(max(0, min(ay, by, cy))), int(min(h, max(ay, by, cy) + 1))
            if bx1 <= bx0 or by1 <= by0:
                continue
            X, Y = gx[by0:by1, bx0:bx1], gy[by0:by1, bx0:bx1]
            l1 = ((by - cy) * (X - cx) + (cx - bx) * (Y - cy)) / d
            l2 = ((cy - ay) * (X - cx) + (ax - cx) * (Y - cy)) / d
            l3 = 1 - l1 - l2
            m = (l1 >= 0) & (l2 >= 0) & (l3 >= 0)
            if not m.any():
                continue
            l1, l2, l3 = l1[m], l2[m], l3[m]
            # Screen derivatives of the barycentric UV interpolant.
            grad = np.array([[by - cy, cy - ay], [cx - bx, ax - cx]]) @ (uvs[list(tri[:2])] - uvs[tri[2]]) / d
            U = l1 * uvs[tri[0]][0] + l2 * uvs[tri[1]][0] + l3 * uvs[tri[2]][0]
            V = l1 * uvs[tri[0]][1] + l2 * uvs[tri[1]][1] + l3 * uvs[tri[2]][1] + off
            gradients = grad[:, :2] * [plan.width, plan.height]
            cell = q.slot if uvs.shape[1] == 2 else None
            texel = _cell_sample(plan, tex, cell, off, U * plan.width, V * plan.height, gradients)
            if uvs.shape[1] == 4:
                scene = [l1 * uvs[tri[0], k] + l2 * uvs[tri[1], k] + l3 * uvs[tri[2], k] for k in (2, 3)]
                span = q.slot if q.slot[0] < 0 else (-(1 + 128 * (len(plan.layers) - 1)), 0)
                extent = np.linalg.norm(grad[:, 2:], axis=0)
                _live_rgb(plan, span, tex, texel, scene[0] + RT_W / 2, scene[1] + RT_H / 2, weights, extent)
            region = out[by0:by1, bx0:bx1]
            region[m] = np.rint(255 * fm.linear_to_srgb(texel[..., :3])).astype(np.uint8)
    for n in plan.needles:  # turned as the engine turns them (clockwise unless reverse)
        value = min(rpm, redline) if n["family"] == "tach" else mph
        deg = n["per_unit"] * value * (1 if n["reverse"] else -1)  # y down: negative is clockwise
        c, sn = math.cos(math.radians(deg)), math.sin(math.radians(deg))
        px, py = n["pivot"]
        poly = []
        for x, y in n["rt"]:
            dx, dy = x - px, -(y - py)
            poly.append(((px + dx * c - dy * sn - x0) * scale, (py - (dx * sn + dy * c) - y0) * scale))
        pil = Image.fromarray(out)
        ImageDraw.Draw(pil).polygon(poly, fill=n["colour"][:3])
        out = np.asarray(pil).copy()
    img = Image.fromarray(out)
    if label:
        ImageDraw.Draw(img).text((4, 4), f"{mph:.0f} mph {rpm:.0f} rpm gear {gear}", fill=(255, 255, 0))
    return img
