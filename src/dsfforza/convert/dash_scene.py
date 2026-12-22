"""Forza's digital dash scenes (formats/anark.py): state and an offline renderer.

The scene is a 1280x720 presentation seen by an orthographic camera at z=-600 looking
+z, 1 unit = 1 presentation pixel, y up, origin at the centre. The game draws it into
the render target the cockpit's digital_gauge shader samples; a display shows its part
of it through the subsection's first UV transform (uv_transform[0:4]) applied to UV0
(research/cockpit.md, "Digital displays").
"""

from __future__ import annotations

import functools
import itertools
import math
import re
import struct
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

from dsfforza.formats import anark, xds
from dsfforza.formats.anark import h24

PRES_W, PRES_H = 1280, 720
# Confirmed-static (FM4 0x820323a8 via CDigitalGauge::Update 0x82369a78; FH1 0x82043938 via 0x826ae9cc):
# CShiftLights::SetProgress receives rpm / (0.9 * redline); > 1.0 plays FLASH, <= 1.0 scrubs PROGRESS.
SHIFT_LIGHTS_REDLINE_FRAC = 0.9
# Confirmed-static (FM4 CDigitalGauge::Init 0x824f4e1c..0x824f4f44; FH1 0x826a63b4..0x826a64c8):
# Forza initialises water-temp, oil-temp and oil-pressure progress bars once to
# 0.45 + (rand() / 32767) * 0.15 on [0, 1] and never updates them or reads *_TEMP_MIN/MAX.
SIM_BAR_MIDPOINT = 0.525
# Confirmed-static (FM4 CDigitalGauge::CDigitalGauge 0x824ed2b8..0x824ed2e4; FH1 0x8269fb14..0x8269fb3c):
# default odometer is Uniform(0, 2414016.0) m (0..1500 mi); expected value is 1207008.0 m.
DEFAULT_ODOMETER_M = 1207008.0
# Confirmed-static (FM4 unit table 0x829a36a8: unit 0x0f miles, 0x0c km; FH1 0x82ca81a0).
MILES_PER_M = 0.0006213711066679522
KM_PER_M = 0.001
# Confirmed-static (EnvironmentTimeOfDay[Id=0].Temperature in fm4_gamedb.slt and fh1_gamedb.slt;
# FM4 CDigitalGauge::CDigitalGauge 0x824ed2e8..0x824ed348; FH1 0x8269fb40..0x8269fb9c).
DEFAULT_EXT_TEMP_F = 72.0
# Confirmed-static (FM4 CDigitalGauge::Init 0x824f4b38..0x824f4b94; FH1 0x826a60d8..0x826a6134):
# G-accel bars map [-2, 2] g (X) and [2, -2] g (Y) onto [0, 1]; 0 g at rest is 0.5.
G_ACCEL_REST = 0.5

P = {
    name: h24(name)
    for name in [
        "position.x",
        "position.y",
        "position.z",
        "rotation.x",
        "rotation.y",
        "rotation.z",
        "scale.x",
        "scale.y",
        "scale.z",
        "pivot.x",
        "pivot.y",
        "pivot.z",
        "opacity",
        "diffuse.r",
        "diffuse.g",
        "diffuse.b",
        "diffuse.a",
        "textcolor.r",
        "textcolor.g",
        "textcolor.b",
        "textcolor.a",
        "size",
        "tracking",
        "leading",
        "horzalign",
        "vertalign",
        "font",
        "endtime",
        "positionu",
        "positionv",
    ]
}
HP = {v: k for k, v in P.items()}

# UIContract fields (24-bit name hashes; names cracked where shown, else the bound node).
F = {
    "TEXT_SPEED": 0xF1A7EB,
    "TEXT_ODOMETER": 0x0765FF,
    "TRIP": 0x5CE8CE,
    "METER_TACH": 0x667472,
    "TEXT_TACH": 0x1BB29C,
    "TACH_MAX": 0x8BDC30,
    "METER_GEAR": 0x8EC7D5,
    "TEXT_GEAR": 0x4405FF,
    "GEAR_COUNT": 0xB42F93,
    "LONG_MIN_GEAR": h24("LONG_MIN_GEAR"),
    "LONG_MAX_GEAR": h24("LONG_MAX_GEAR"),
    "BOOLEAN_PROGRESS_BAR_GEAR_EXISTS": h24("BOOLEAN_PROGRESS_BAR_GEAR_EXISTS"),
    "BOOLEAN_ANALOG_GEARED_RPM_TACH_EXISTS": h24("BOOLEAN_ANALOG_GEARED_RPM_TACH_EXISTS"),
    "CONTROL_GEARED_RPM_PROGRESS_BAR": h24("CONTROL_GEARED_RPM_PROGRESS_BAR"),
    "METER_FUEL": 0x01B14E,
    "TEXT_FUEL": 0xB6EF78,
    "FLOAT_MAX_FUEL": h24("FLOAT_MAX_FUEL"),
    "METER_SPEED": 0x2D5B95,
    "SPEED_MAX": 0x1FE357,
    "LIST_SPEED_UNIT": h24("LIST_SPEED_UNIT"),
    "LIST_TACH_UNIT": h24("LIST_TACH_UNIT"),
    "METER_BOOST": h24("CONTROL_PROGRESS_BAR_BOOST"),
    "TEXT_BOOST": 0x4BD82F,
    "FLOAT_MIN_BOOST": h24("FLOAT_MIN_BOOST"),
    "FLOAT_MAX_BOOST": h24("FLOAT_MAX_BOOST"),
    "LIST_BOOST_UNIT": h24("LIST_BOOST_UNIT"),
    "METER_G_ACCEL_X": h24("CONTROL_PROGRESS_BAR_G_ACCEL_X"),
    "METER_G_ACCEL_Y": h24("CONTROL_PROGRESS_BAR_G_ACCEL_Y"),
    "TEXT_G_ACCEL": h24("TEXT_G_ACCEL"),
    "TEXT_CURRENT_LAP_TIME": 0xB74AB7,
    "TEXT_LAST_LAP_TIME": 0xDC8BD8,
    "TEXT_BEST_LAP_TIME": 0xFB9F66,
    "PLACE": 0x446A9B,
    "PLACE_OF": 0x8C0956,
    "TEXT_CURRENT_LAP": 0x2EF57D,
    "TEXT_MAX_LAPS": 0x20D35B,
    "METER_ABS": 0xCD6BF1,
    "METER_STM": 0x1F2EF7,
    "METER_TCS": 0x4CF99F,
    "METER_SHIFT_LIGHTS": 0xEF8E64,
    "TEXT_CLOCK": 0xC92224,
    "METER_OIL_PRESSURE": 0x0C0752,
    "TEXT_OIL_PRESSURE": 0xFE717C,
    "METER_OIL_TEMP": 0x60E6E3,
    "TEXT_OIL_TEMP": 0xDFBB0D,
    "OIL_TEMP_MIN": 0x0C66AF,
    "OIL_TEMP_MAX": 0x27D7C1,
    "METER_WATER_TEMP": 0x3A43C8,
    "TEXT_WATER_TEMP": 0x3DA2F2,
    "WATER_TEMP_MIN": 0x8A9D94,
    "WATER_TEMP_MAX": 0xDAA5A6,
    "TEXT_EXT_TEMP": 0xCD5CEA,
    "LIST_EXTERNAL_TEMP_UNITS": h24("LIST_EXTERNAL_TEMP_UNITS"),
    "METER_TACH_MEMORY": 0x63A72E,
}
BEH = {
    0x20B25330: "PROGRESS_BAR",
    0x00CE884D: "COCKPIT_LIGHT",
    0xAE4BB809: "SHIFT_LIGHTS",
    0x1D469C91: "GEARED_RPM_PROGRESS_BAR",
    0x8BC40DE5: "CAR_PRES_GAUGE_ANIM",
}


def f32(raw: bytes) -> float:
    return struct.unpack(">f", raw)[0]


def u32(raw: bytes) -> int:
    return struct.unpack(">I", raw)[0]


# ------------------------------------------------------------------ assets


# Confirmed-static Xenos EDRAM colour pipeline (#813):
# - All 1,678/1,678 dashboard .xds textures use fetch sign (3,3,3,0) = GPUSIGN_GAMMA
#   (PWLGammaToLinear) on RGB and linear unsigned on A.
# - SetMaterial (FM4 0x82346df8->0x82346b90, FH1 0x82c521e0->0x8244d220) and text D3DCOLOR
#   (FM4 0x8234c6c8->0x82346b90) apply exact IEC sRGB->linear (XMColorSRGBToRGB) to RGB, alpha linear.
# - FixedFunction PS (FM4 0x820db328, FH1 0x82185bb8) and vfont PS (FM4 0x82215f00/66c8,
#   FH1 0x82247548..8ab8) output oC0.rgb = sqrt(|C_lin|) into COLOR_FORMAT_8_8_8_8 EDRAM
#   (0x18280186, SRC_ALPHA / INV_SRC_ALPHA, HIGHPRECISIONBLENDENABLE no-op on format 0).
# - Alpha difference: FM4 FixedFunction PS squares oC0.w = (tex.a * fOpacity)^2 on every pass p0..p9;
#   FH1 FixedFunction PS and both games' vfont PS keep linear oC0.w.
# - Resolve (0x300, expAdjust=0) copies EDRAM verbatim to DigitalGaugeTexture (0x18280186, unsigned);
#   cockpit_digital_gauge PS squares tf1 RGB (L = E^2), which DSF's sRGB DDS encodes as linear_to_srgb(E^2).
def _pwl_gamma_to_linear(byte_val: int) -> float:
    from dsfforza.convert import lamp_shaders as ls

    return ls._pwl_gamma_to_linear(byte_val)


def _iec_srgb_to_linear(v: float) -> float:
    v = max(0.0, min(1.0, float(v)))
    return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4


def _iec_linear_to_srgb(lin: float) -> float:
    lin = max(0.0, min(1.0, float(lin)))
    return lin * 12.92 if lin <= 0.0031308 else 1.055 * (lin ** (1.0 / 2.4)) - 0.055


def srgb_to_edram(c: float) -> float:
    """Convert an authored sRGB material/text channel into Forza's EDRAM register value E = sqrt(linear)."""
    return math.sqrt(_iec_srgb_to_linear(c))


_EDRAM_LUT_SIZE = 16384
_LIN_SQRT_LUT = np.sqrt(np.arange(256, dtype=np.float32) / np.float32(255.0))
_SRGB_U8_TO_EDRAM_LUT = np.array([srgb_to_edram(i / 255.0) for i in range(256)], dtype=np.float32)
_EDRAM_TO_SRGB_U8_LUT = np.array(
    [
        int(max(0, min(255, round(255.0 * _iec_linear_to_srgb((i / (_EDRAM_LUT_SIZE - 1)) ** 2)))))
        for i in range(_EDRAM_LUT_SIZE)
    ],
    dtype=np.uint8,
)


@functools.cache
def _pwl_sqrt_lut() -> np.ndarray:
    return np.array([math.sqrt(_pwl_gamma_to_linear(i)) for i in range(256)], dtype=np.float32)


def edram_to_srgb_u8(e: np.ndarray, dst: np.ndarray | None = None) -> np.ndarray:
    """Encode EDRAM float32 E = sqrt(linear) in [0, 1] to DSF sRGB DDS uint8 = round(255 * linear_to_srgb(E^2))."""
    from dsfforza import _accel

    fast = _accel.dash_edram_to_srgb_u8(e, _EDRAM_TO_SRGB_U8_LUT, dst)
    if fast is not None:
        return fast
    idx = (np.clip(e, np.float32(0.0), np.float32(1.0)) * np.float32(_EDRAM_LUT_SIZE - 1) + np.float32(0.5)).astype(
        np.int32
    )
    out = _EDRAM_TO_SRGB_U8_LUT[idx]
    if dst is not None:
        dst[:] = out
        return dst
    return out


def _rgb_to_u8(src: np.ndarray, dst: np.ndarray | None = None, *, srgb: bool = False) -> np.ndarray:
    """Convert float32 RGB canvas slice to uint8 (EDRAM raw or DSF sRGB via linear_to_srgb(E^2))."""
    if srgb:
        return edram_to_srgb_u8(src, dst)
    from dsfforza import _accel

    fast = _accel.dash_rgb_to_u8(src, dst)
    if fast is not None:
        return fast
    scaled = np.clip(src, np.float32(0.0), np.float32(1.0))
    scaled *= np.float32(255.0)
    scaled += np.float32(0.5)
    out = scaled.astype(np.uint8)
    if dst is not None:
        dst[:] = out
        return dst
    return out


def srgb_u8_to_edram(u8: np.ndarray) -> np.ndarray:
    """Inverse of edram_to_srgb_u8: decode DSF sRGB DDS uint8 back to EDRAM float32 E = sqrt(srgb_to_linear(u))."""
    return _SRGB_U8_TO_EDRAM_LUT[u8]


_ALPHA_F32_LUT = np.arange(256, dtype=np.float32) * np.float32(1.0 / 255.0)


def _decode_xds_u8(d: bytes) -> np.ndarray:
    """Untiled uint8 RGBA image (H, W, 4). A texture with a side of 16 px or less keeps its top level
    in the packed mip tail, 4 blocks into the tiled surface (xds.packed_base_offset: the Omni GLHS's
    8 x 90 needle, 16 x 256 strips, 32 x 8 labels); dsfforza's untile reads them as empty, so the
    blocks are taken from there."""
    ox, oy = xds.packed_base_offset(d)
    if ox == 0 and oy == 0:
        blocks, w, h, fourcc = xds.untile(d)
        rgba = xds.decode_rgba(blocks, w, h, fourcc)
        return np.frombuffer(rgba, dtype=np.uint8).reshape(h, w, 4)
    fmt, w, h = xds.parse_header(d)
    fourcc, bs = xds.FORMATS[fmt]
    bw, bh = max(1, (w + 3) // 4), max(1, (h + 3) // 4)
    payload = d[xds.HEADER_SIZE :]
    count = len(payload) // bs
    n = np.arange(count, dtype=np.int64)
    x, y = xds.tiled_x(n, bw, bs), xds.tiled_y(n, bw, bs)
    raw = np.frombuffer(payload, np.uint8, count * bs).reshape(count, bs)
    out = np.zeros((bw * bh, bs), np.uint8)
    xx, yy = x - ox, y - oy
    ok = (xx >= 0) & (yy >= 0) & (xx < bw) & (yy < bh)
    dst = (yy * bw + xx)[ok]
    out[dst] = raw[ok].reshape(-1, bs // 2, 2)[:, :, ::-1].reshape(-1, bs)
    rgba = xds.decode_rgba(out.tobytes(), w, h, fourcc)
    return np.frombuffer(rgba, dtype=np.uint8).reshape(h, w, 4)


def decode_xds(d: bytes) -> np.ndarray:
    """Raw decoded RGBA float image in [0, 1]."""
    return _decode_xds_u8(d).astype(np.float32) / np.float32(255.0)


def decode_xds_edram(d: bytes) -> np.ndarray:
    """Decode an Anark dashboard .xds into Xenos EDRAM-input space: RGB = sqrt(T_lin) using
    the XDS fetch constant's GPUSIGN_GAMMA (PWL) vs unsigned bits at +0x1C; A stays linear."""
    u8 = _decode_xds_u8(d)
    dword0 = struct.unpack_from(">I", d, 0x1C)[0]
    rgb_lut = _pwl_sqrt_lut() if ((dword0 >> 2) & 0x3F) == 0x3F else _LIN_SQRT_LUT
    out = np.empty(u8.shape, dtype=np.float32)
    out[..., :3] = rgb_lut[u8[..., :3]]
    out[..., 3] = _ALPHA_F32_LUT[u8[..., 3]]
    return out


class Assets:
    def __init__(self, folder: Path, media: Path):
        self.folder = folder
        self.media = media
        self.tex_cache: dict[str, np.ndarray | None] = {}
        self.font_cache: dict[str, anark.VFont | None] = {}
        self.missing: set[str] = set()
        self._folder_xds: dict[str, Path] | None = None
        self._shared_xds: dict[str, Path] | None = None

    def texture(self, game_path: str) -> np.ndarray | None:
        key = game_path.lower()
        if key in self.tex_cache:
            return self.tex_cache[key]
        parts = game_path.replace("\\", "/").split("/")
        stem = Path(parts[-1]).stem.lower()
        found: Path | None = None
        if "shared/dashboards" in key.replace("\\", "/"):
            sub = "/".join(parts[parts.index(next(p for p in parts if p.lower() == "dashboards")) + 1 :])
            cand = self.media / "shared" / "dashboards" / Path(sub).with_suffix(".xds")
            if cand.is_file():
                found = cand
        if found is None:
            if self._folder_xds is None:
                self._folder_xds = {
                    p.stem.lower(): p for p in self.folder.iterdir() if p.is_file() and p.suffix.lower() == ".xds"
                }
            found = self._folder_xds.get(stem)
        if found is None:
            if self._shared_xds is None:
                self._shared_xds = {}
                shared_root = self.media / "shared" / "dashboards"
                if shared_root.is_dir():
                    for p in shared_root.rglob("*.xds"):
                        if p.is_file():
                            self._shared_xds.setdefault(p.stem.lower(), p)
            found = self._shared_xds.get(stem)
        img = decode_xds_edram(found.read_bytes()) if found is not None else None
        if img is None:
            self.missing.add(game_path)
        self.tex_cache[key] = img
        return img

    def font(self, name: str) -> anark.VFont | None:
        """Scene font name -> <target>_vector_aa.dt through fontmap.xml (longest mapping name
        that prefixes the scene's name: 'dg5_quartz' for 'dg5_quartzms', 'lcd ' for 'lcd bold',
        'horizon_dg1', 'a_endurance' for 'a_endurancepro')."""
        key = name.lower()
        if key not in self.font_cache:
            target = None
            fm = self.media / "fonts" / "fontmap.xml"
            if fm.exists():
                maps = re.findall(
                    r'fontname="([^"]+)"\s+target="([^"]+)"', fm.read_text(encoding="utf-8", errors="replace")
                )
                best = max((m for m in maps if key.startswith(m[0].lower())), key=lambda m: len(m[0]), default=None)
                target = best[1].lower() if best else None
            if target is None:
                m = re.match(r"(dg\d)", key)
                target = m.group(1) if m else None
            p = self.media / "fonts" / f"{target}_vector_aa.dt" if target else None
            self.font_cache[key] = anark.load_font(p.read_bytes(), target) if p and p.exists() else None
            if self.font_cache[key] is None:
                self.missing.add("font:" + name)
        return self.font_cache[key]


# ------------------------------------------------------------------ scene


def find_files(folder: Path):
    """The Dash_*.bsg/.fbf/.bgf triple in a folder (or a stem path inside a multi-dash folder)."""
    if folder.is_dir():
        bsgs = [p for p in folder.iterdir() if p.suffix.lower() == ".bsg"]
        if len(bsgs) != 1:
            raise ValueError(f"{folder}: {len(bsgs)} .bsg files; pass <folder>/<stem>")
        stem = bsgs[0].with_suffix("")
    else:
        stem = folder
    out = {}
    for p in stem.parent.iterdir():
        if p.stem.lower() == stem.name.lower() and p.suffix.lower() in (".bsg", ".fbf", ".bgf"):
            out[p.suffix.lower()] = p
    return stem.parent, out


def track_value(keys, t: float) -> float:
    """Keys: (time ms, value, ?, out-handle, ?, in-handle of the next key). Cubic Bezier in value
    between keys, linear in time; held outside the key range."""
    if t <= keys[0][0]:
        return keys[0][1]
    for k0, k1 in itertools.pairwise(keys):
        if t <= k1[0]:
            span = k1[0] - k0[0]
            s = (t - k0[0]) / span if span > 0 else 1.0
            p0, p1, p2, p3 = k0[1], k0[3], k0[5], k1[1]
            return (1 - s) ** 3 * p0 + 3 * (1 - s) ** 2 * s * p1 + 3 * (1 - s) * s * s * p2 + s**3 * p3
    return keys[-1][1]


def parse_gear(gear) -> int | None:
    """Convert a gear label ('R', 'N', '1'..'8') or int into Forza's signed gear
    index (-1 = R, 0 = N, 1..8 = forward; FH1 0x826ade94..0x826adeb0, FM4
    0x82368d9c..0x82368db8). Returns None for blank/unrecognized inputs."""
    if isinstance(gear, bool):
        return None
    if isinstance(gear, int):
        return gear
    s = str(gear).strip().upper()
    if not s:
        return None
    if s == "R":
        return -1
    if s == "N":
        return 0
    try:
        return int(s)
    except ValueError:
        return None


class Dash:
    def __init__(self, folder: Path, media: Path, *, is_fm4: bool | None = None):
        base, files = find_files(folder)
        self.name = files[".bsg"].stem
        self.is_fm4 = (
            bool(is_fm4)
            if is_fm4 is not None
            else ("fm4" in {p.lower() for p in (*Path(folder).parts, *Path(media).parts)})
        )
        self.bsg = anark.parse_bsg(files[".bsg"].read_bytes())
        self.fbf = anark.parse_fbf(files[".fbf"].read_bytes())
        self.bgf = anark.parse_bgf(files[".bgf"].read_bytes())
        self.assets = Assets(base, media)
        self.quad_cache = QuadCache()  # render(): quads drawn by earlier renders
        self.objs = {o.id: o for o in self.fbf["objects"]}
        self.nodes = {n.id: n for n in self.bsg["nodes"]}
        self.E = self.bgf["elems"]
        self.S = self.bgf["strings"]
        self.children: dict[int, list[int]] = {}
        for e in self.E:
            if e.parent >= 0:
                self.children.setdefault(e.parent, []).append(e.index)
        self.slides: dict[int, list[dict]] = {}
        for s in self.bgf["slides"]:
            self.slides.setdefault(s["comp"], []).append(s)
        self.contract = {}
        self.behaviours = {}
        for e in self.E:
            if e.type == 8:
                if (e.hash & 0xFFFFFF) == 0xFC7A1A:
                    self.contract = {k & 0xFFFFFF: (k >> 24, raw) for k, raw in e.props}
                else:
                    kind = BEH.get(e.hash, f"{e.hash:08x}")
                    self.behaviours[e.parent] = kind
        self.comp_state: dict[int, tuple[int, float]] = {}
        for ci, sl in self.slides.items():
            self.comp_state[ci] = (1 if len(sl) > 1 else 0, 0.0)
        self.text_override: dict[int, str] = {}
        self.log: list[str] = []
        self._build_eval_caches()

    def _build_slide_index(self) -> dict[int, list[dict[int, list[tuple[int, tuple, tuple]]]]]:
        tracks = self.bgf["tracks"]
        slide_elem: dict[int, list[dict[int, list[tuple[int, tuple, tuple]]]]] = {}
        for ci, sl in self.slides.items():
            per_slide: list[dict[int, list[tuple[int, tuple, tuple]]]] = []
            for s in sl:
                by_elem: dict[int, list[tuple[int, tuple, tuple]]] = {}
                for en in s["entries"]:
                    p_list = tuple(
                        (nm, f32(raw)) for k, raw in en["props"] if (nm := HP.get(k & 0xFFFFFF)) and nm != "endtime"
                    )
                    t_list = tuple(
                        (nm, tracks[ti]["keys"])
                        for on, ti in en["tracks"]
                        if on and (nm := HP.get(tracks[ti]["prop"] & 0xFFFFFF))
                    )
                    by_elem.setdefault(en["elem"], []).append((en["active"], p_list, t_list))
                per_slide.append(by_elem)
            slide_elem[ci] = per_slide
        return slide_elem

    def _build_eval_caches(self) -> None:
        """Precompute O(1) lookup tables for owner(), props(), and drawables() walks."""
        self._owner: list[int | None] = [None] * len(self.E)
        for i in range(len(self.E)):
            p = self.E[i].parent
            while p >= 0:
                if self.E[p].type == 7:
                    self._owner[i] = p
                    break
                p = self.E[p].parent
        self._base_props: list[dict[str, float]] = []
        for e in self.E:
            n = self.nodes.get(e.id)
            v: dict[str, float] = {}
            if n is not None:
                v["position.x"], v["position.y"], v["position.z"] = n.pos
                v["rotation.x"], v["rotation.y"], v["rotation.z"] = n.rot
                v["scale.x"], v["scale.y"], v["scale.z"] = n.scale
                v["opacity"] = n.opacity * 100.0
            for k, raw in e.props:
                nm = HP.get(k & 0xFFFFFF)
                if nm and nm not in ("font", "horzalign", "vertalign", "endtime"):
                    v[nm] = f32(raw)
                elif nm in ("horzalign", "vertalign"):
                    v[nm] = u32(raw)
            self._base_props.append(v)
        self._slide_elem = self._build_slide_index()
        self._mat_child: dict[int, object] = {}
        self._img_child: dict[int, object] = {}
        for parent, chs in self.children.items():
            for c in chs:
                ec = self.E[c]
                if ec.type == 5 and parent not in self._mat_child:
                    self._mat_child[parent] = ec
                elif ec.type == 6 and parent not in self._img_child:
                    self._img_child[parent] = ec

    # -- names and paths
    def ename(self, i: int) -> str:
        o = self.objs.get(self.E[i].id)
        return o.name if o else ("Scene" if i == 0 else f"#{i}")

    def resolve(self, path: str, start: int = 0) -> int | None:
        parts = path.split(".")
        if parts[0] in ("this", "Scene"):
            return None
        cur = start  # "parent" of the UIContract behaviour = the Scene
        for p in parts[1:] if parts[0] == "parent" else parts:
            nxt = [c for c in self.children.get(cur, []) if self.ename(c) == p]
            if not nxt:
                return None
            cur = nxt[0]
        return cur

    def field(self, key: str):
        v = self.contract.get(F[key])
        return v

    def bound(self, key: str) -> int | None:
        v = self.field(key)
        if not v:
            return None
        _, raw = v
        idx = u32(raw)
        if idx >= len(self.S):
            return None
        return self.resolve(self.S[idx])

    def number(self, key: str) -> float:
        """Read a numeric UIContract property using its 3-bit BGF key type tag: FM4 loader
        0x82aa6df4..0x82aa6e1c and FH1 0x82f2683c..0x82f26864 shift file bits 27..29 into
        runtime bits 2..4, and the numeric getters mask 0x1c (kind = (top >> 3) & 7):
        1 = signed int32 (GetLong_inner 0x82354f70, tag 4),
        3 = float32 (GetFloat_inner 0x822e4568, tag 12)."""
        v = self.field(key)
        if not v:
            return 0.0
        top, raw = v
        kind = (top >> 3) & 0x7
        if kind == 1:
            return float(struct.unpack(">i", raw)[0])
        if kind == 3:
            y = f32(raw)
            return y if math.isfinite(y) else 0.0
        return 0.0

    def flag(self, key: str, *, default: bool = False) -> bool:
        """Read a boolean UIContract property (tag 4; FH1 0x82e5d2b0 / 0x82e73470)."""
        v = self.field(key)
        if not v:
            return default
        top, raw = v
        if ((top >> 3) & 0x7) != 4:
            return default
        return u32(raw) != 0

    def gear_range(self) -> tuple[int, int]:
        """(LONG_MIN_GEAR, LONG_MAX_GEAR) as read by CDigitalGauge::Init
        (FH1 0x826a6088..0x826a60bc, FM4 0x824f4ac4..0x824f4af8)."""
        lo = int(self.number("LONG_MIN_GEAR")) if self.field("LONG_MIN_GEAR") else 1
        hi = int(self.number("LONG_MAX_GEAR")) if self.field("LONG_MAX_GEAR") else 6
        return lo, hi

    def _apply_gear(self, gear, rpm: float, tmax: float) -> None:
        """Drive CONTROL_PROGRESS_BAR_GEAR and CONTROL_GEARED_RPM_PROGRESS_BAR
        matching CDigitalGauge::Update (FH1 0x826ade64..0x826adf28, FM4
        0x82368d78..0x82368e30) and CProgressBar::Update / SetProgress
        (FH1 0x82807be0 / 0x82e74c20, FM4 0x822a6d80 / 0x82383420)."""
        g = self.bound("METER_GEAR")
        grpm = self.bound("CONTROL_GEARED_RPM_PROGRESS_BAR")
        if grpm is None and g is not None and self.behaviours.get(g) == "GEARED_RPM_PROGRESS_BAR":
            grpm = g
        use_pb = g is not None and self.flag(
            "BOOLEAN_PROGRESS_BAR_GEAR_EXISTS",
            default=self.behaviours.get(g) != "GEARED_RPM_PROGRESS_BAR",
        )
        use_grpm = grpm is not None and self.flag(
            "BOOLEAN_ANALOG_GEARED_RPM_TACH_EXISTS",
            default=self.behaviours.get(grpm) == "GEARED_RPM_PROGRESS_BAR",
        )
        if not use_pb and not use_grpm:
            return
        gi = parse_gear(gear)
        if gi is None:
            gi = 1
        lo, hi = self.gear_range()
        clamped = max(lo, min(hi, gi))
        if use_pb:
            names = [s["name"] for s in self.slides.get(g, [])]
            self.log.append(f"METER_GEAR -> {self.ename(g)} slides {names} range=[{lo},{hi}]")
            frac = (clamped - lo) / (hi - lo) if hi > lo else 0.0
            frac = max(0.0, min(1.0, frac))
            for i, s in enumerate(self.slides.get(g, [])):
                if s["name"].upper() == "PROGRESS":
                    t = float(int(s["dur"] * frac + 0.5))
                    self.comp_state[g] = (i, t)
                    self.log.append(f"METER_GEAR -> {self.ename(g)} PROGRESS t={t:.0f}/{s['dur']} ms (gear {clamped})")
                    break
        if use_grpm:
            slide_name = "R" if clamped == -1 else ("N" if clamped == 0 else str(clamped))
            if self.set_slide(grpm, slide_name, frac=rpm / tmax if tmax > 0 else 0.0):
                self.log.append(
                    f"METER_GEAR/TACH -> {self.ename(grpm)} slide {slide_name} t={self.comp_state[grpm][1]:.0f}"
                )

    # -- control
    def set_slide(self, comp: int, name: str, frac: float | None = None, t: float | None = None):
        sl = self.slides.get(comp, [])
        for i, s in enumerate(sl):
            if s["name"].upper() == name.upper():
                tt = t if t is not None else (max(0.0, min(1.0, frac)) * s["dur"] if frac is not None else 0.0)
                self.comp_state[comp] = (i, tt)
                return True
        return False

    def progress(self, key: str, frac: float):
        c = self.bound(key)
        if c is None:
            return
        if not self.set_slide(c, "PROGRESS", frac=frac):
            self.log.append(f"{key}: bound to {self.ename(c)} without a PROGRESS slide")
        else:
            i, t = self.comp_state[c]
            self.log.append(
                f"{key} -> {self.ename(c)} PROGRESS t={t:.0f}/{self.slides[c][i]['dur']} ms (fraction {frac:.3f})"
            )

    def text(self, key: str, s: str):
        e = self.bound(key)
        if e is not None:
            self.text_override[e] = s
            self.log.append(f"{key} -> {self.ename(e)} = {s!r}")

    def _apply_undriven(self, fuel: float, extra_text: dict | None) -> None:
        # Fuel: spawn full tank (FuelLoad=1.0, TuneGasTankFillMax=1.0, #504);
        # FM4 0x82369300..0x823693b8 / FH1 0x826ae39c..0x826ae448 scale by FLOAT_MAX_FUEL
        # and format to 1 decimal place (FM4 0x824f5268 / FH1 0x826a671c).
        self.progress("METER_FUEL", fuel)
        self.text("TEXT_FUEL", f"{fuel * self.number('FLOAT_MAX_FUEL'):.1f}")
        # Water temp, oil temp and oil pressure progress bars: Forza sets [0, 1] once in Init
        # to Uniform(0.45, 0.60) (midpoint 0.525) and never updates them or reads *_TEMP_MIN/MAX
        # (FM4 0x824f4e1c..0x824f4f44; FH1 0x826a63b4..0x826a64c8). Neither game binds or writes
        # TEXT_WATER_TEMP, TEXT_OIL_TEMP or TEXT_OIL_PRESSURE, so their .fbf text stays intact.
        self.progress("METER_WATER_TEMP", SIM_BAR_MIDPOINT)
        self.progress("METER_OIL_TEMP", SIM_BAR_MIDPOINT)
        self.progress("METER_OIL_PRESSURE", SIM_BAR_MIDPOINT)
        # G-accel bars map [-2, 2] g (X) / [2, -2] g (Y) onto [0, 1]; 0 g at rest is 0.5,
        # TEXT_G_ACCEL formats to 2 decimals (FM4 0x824f4b38..0x824f4b94, 0x824f5210).
        self.progress("METER_G_ACCEL_X", G_ACCEL_REST)
        self.progress("METER_G_ACCEL_Y", G_ACCEL_REST)
        self.text("TEXT_G_ACCEL", "0.00")
        # Boost: DSF has no intake-pressure channel; 0.0 gauge boost (NA / atmospheric) clamps
        # onto [FLOAT_MIN_BOOST, FLOAT_MAX_BOOST], text uses 1 decimal (FM4 0x823693b8..0x82369538,
        # 0x829a3f40; FH1 0x826ae448..0x826ae5b4).
        lo, hi = self.number("FLOAT_MIN_BOOST"), self.number("FLOAT_MAX_BOOST")
        if hi > lo:
            self.progress("METER_BOOST", max(0.0, min(1.0, (0.0 - lo) / (hi - lo))))
        self.text("TEXT_BOOST", "0.0")
        # External temperature: EnvironmentTimeOfDay[Id=0].Temperature = 72 F in both gamedbs,
        # converted via LIST_EXTERNAL_TEMP_UNITS (0 = F unit 0x2b, 1 = C unit 0x2d) and formatted
        # to 1 decimal (FM4 0x824ed2e8..0x824ed348, 0x824f4ca0..0x824f4ce4, 0x824f5564;
        # FH1 0x8269fb40..0x8269fb9c, 0x826a6250..0x826a6294).
        ext_temp = (
            (DEFAULT_EXT_TEMP_F - 32.0) * (5.0 / 9.0)
            if self.number("LIST_EXTERNAL_TEMP_UNITS") == 1
            else DEFAULT_EXT_TEMP_F
        )
        self.text("TEXT_EXT_TEMP", f"{ext_temp:.1f}")
        # Odometer & tripmeter: ctor sets odometer to Uniform(0, 2414016.0) m (midpoint 1207008 m)
        # and trip to 0.0 m; unit from LIST_SPEED_UNIT (0 = miles 0x0f, 1 = km 0x0c); formatter
        # pads odometer to 6 integer digits + 1 decimal and trip to 3 integer digits + 1 decimal
        # (FM4 0x824ed2b8..0x824ed2e4, 0x824f53f8..0x824f548c; FH1 0x8269fb14..0x8269fb3c,
        # 0x826a6844..0x826a68c0).
        odo = DEFAULT_ODOMETER_M * (KM_PER_M if self.number("LIST_SPEED_UNIT") == 1 else MILES_PER_M)
        self.text("TEXT_ODOMETER", f"{odo:08.1f}")
        self.text("TRIP", "000.0")
        # TODO(fit, #506): DSF has no live clock or race-session counter in g_fDigiData
        # (FUN_00891670). digital_dash.py blanks the race fields via BLANK_TEXT; TEXT_CLOCK
        # keeps 12:00 until DSF's sky/time-of-day gives a derived hour.
        defaults = {
            "TEXT_CLOCK": "12:00",
            "TEXT_CURRENT_LAP": "1",
            "TEXT_MAX_LAPS": "3",
            "PLACE": "1",
            "PLACE_OF": "8",
            "TEXT_CURRENT_LAP_TIME": "0:00.000",
            "TEXT_LAST_LAP_TIME": "0:00.000",
            "TEXT_BEST_LAP_TIME": "0:00.000",
        }
        defaults.update(extra_text or {})
        for k, v in defaults.items():
            self.text(k, v)

    def apply_state(
        self,
        mph=0.0,
        rpm=0.0,
        gear="N",
        fuel=1.0,
        lights=False,
        kmh=False,
        tach_max_default=10000.0,
        extra_text: dict | None = None,
        redline: float | None = None,
        flash_ms: float = 0.0,
    ):
        speed = mph * 1.609344 if kmh else mph
        self.text("TEXT_SPEED", f"{speed:.0f}")
        tmax = self.number("TACH_MAX") or tach_max_default
        if tmax > 0:
            self.progress("METER_TACH", rpm / tmax)
            self.progress("METER_TACH_MEMORY", rpm / tmax)
        # FH1 0x826ae184 / FM4 0x823690b0. Unit 1 divides by 1000 and
        # requests three decimals. Both formatters round positive halves up.
        whole = int(abs(rpm) + 0.5)
        tach = f"{whole // 1000}.{whole % 1000:03d}" if self.number("LIST_TACH_UNIT") == 1 else str(whole)
        self.text("TEXT_TACH", tach)
        smax = self.number("SPEED_MAX")
        if smax > 0:
            self.progress("METER_SPEED", speed / smax)
        self.text("TEXT_GEAR", str(gear))
        self._apply_gear(gear, rpm, tmax)
        self._apply_undriven(fuel, extra_text)
        for c, kind in self.behaviours.items():
            if kind == "COCKPIT_LIGHT":
                self.set_slide(c, "ON" if lights else "OFF")
        sl = self.bound("METER_SHIFT_LIGHTS")
        if sl is not None and self.behaviours.get(sl) == "SHIFT_LIGHTS":
            # Confirmed-static (FM4 CDigitalGauge::Update 0x82369a38..0x82369a88 + CShiftLights::SetProgress
            # 0x826373c8; FH1 0x826ae994..0x826ae9e0 + 0x827d82b0): frac = rpm / (0.9 * redline);
            # > 1.0 plays looping FLASH over wall-clock time, <= 1.0 scrubs PROGRESS at frac.
            # flash_ms is elapsed time since crossing the threshold, not a chosen pose.
            shift_ref = redline if redline and redline > 0 else tmax
            frac = rpm / (SHIFT_LIGHTS_REDLINE_FRAC * shift_ref) if shift_ref > 0 else 0.0
            if frac > 1.0 and self.set_slide(sl, "FLASH"):
                index, _ = self.comp_state[sl]
                duration = self.slides[sl][index]["dur"]
                self.comp_state[sl] = (index, flash_ms % duration if duration else 0.0)
                self.log.append(f"METER_SHIFT_LIGHTS -> {self.ename(sl)} FLASH (frac {frac:.3f})")
            else:
                self.set_slide(sl, "PROGRESS", frac=frac)
                self.log.append(f"METER_SHIFT_LIGHTS -> {self.ename(sl)} PROGRESS fraction {max(0, min(1, frac)):.3f}")

    # -- property evaluation
    def owner(self, i: int) -> int | None:
        return self._owner[i]

    def props(self, i: int) -> tuple[dict, bool]:
        v = self._base_props[i].copy()
        visible = True
        c = self._owner[i]
        if c is not None:
            sl = self._slide_elem.get(c)
            if sl is not None:
                si, t = self.comp_state.get(c, (0, 0.0))
                listed = False
                if si == 0:
                    entries = sl[0].get(i)
                    if entries:
                        for _act, p_list, t_list in entries:
                            for nm, val in p_list:
                                v[nm] = val
                            listed = True
                            for nm, keys in t_list:
                                v[nm] = track_value(keys, t)
                else:
                    e0 = sl[0].get(i)
                    if e0:
                        for _act, p_list, _t_list in e0:
                            for nm, val in p_list:
                                v[nm] = val
                    ec = sl[si].get(i)
                    if ec:
                        for act, p_list, t_list in ec:
                            for nm, val in p_list:
                                v[nm] = val
                            listed = act == 1
                            for nm, keys in t_list:
                                v[nm] = track_value(keys, t)
                visible = listed
        return v, visible

    def local_matrix(self, v: dict) -> np.ndarray:
        """Row-vector 4x4: v' = ((v - pivot) * S) * R + position (confirmed on the S2000 tach cover)."""
        px = v.get("pivot.x", 0.0)
        py = v.get("pivot.y", 0.0)
        pz = v.get("pivot.z", 0.0)
        sx = v.get("scale.x", 1.0)
        sy = v.get("scale.y", 1.0)
        sz = v.get("scale.z", 1.0)
        rx = v.get("rotation.x", 0.0)
        ry = v.get("rotation.y", 0.0)
        rz = v.get("rotation.z", 0.0)
        tx = v.get("position.x", 0.0)
        ty = v.get("position.y", 0.0)
        tz = v.get("position.z", 0.0)
        if rx == 0.0 and ry == 0.0 and rz == 0.0:
            return np.array(
                (
                    (sx, 0.0, 0.0, 0.0),
                    (0.0, sy, 0.0, 0.0),
                    (0.0, 0.0, sz, 0.0),
                    (-px * sx + tx, -py * sy + ty, -pz * sz + tz, 1.0),
                ),
                dtype=np.float64,
            )
        cx, snx = math.cos(rx), math.sin(rx)
        cy, sny = math.cos(ry), math.sin(ry)
        cz, snz = math.cos(rz), math.sin(rz)
        m00 = sx * (cy * cz)
        m01 = sx * (cy * snz)
        m02 = sx * (-sny)
        m10 = sy * (snx * sny * cz - cx * snz)
        m11 = sy * (snx * sny * snz + cx * cz)
        m12 = sy * (snx * cy)
        m20 = sz * (cx * sny * cz + snx * snz)
        m21 = sz * (cx * sny * snz - snx * cz)
        m22 = sz * (cx * cy)
        return np.array(
            (
                (m00, m01, m02, 0.0),
                (m10, m11, m12, 0.0),
                (m20, m21, m22, 0.0),
                (
                    -px * m00 - py * m10 - pz * m20 + tx,
                    -px * m01 - py * m11 - pz * m21 + ty,
                    -px * m02 - py * m12 - pz * m22 + tz,
                    1.0,
                ),
            ),
            dtype=np.float64,
        )

    # -- drawing list
    def drawables(self, *, opaque=()):
        out = []

        def walk(i, parent_m, parent_op, parent_vis):
            e = self.E[i]
            o = self.objs.get(e.id)
            if e.type in (2, 3, 8):  # camera, light, behaviour
                return
            v, vis = self.props(i)
            if i in opaque:
                v["opacity"] = 100.0
            m = self.local_matrix(v) @ parent_m
            op = parent_op * max(0.0, min(100.0, v.get("opacity", 100.0))) / 100.0
            vis = parent_vis and vis
            if o is not None and o.type == 4 and e.type == 1 and vis and op > 0:
                mat = self._mat_child.get(i)
                colour = [1.0, 1.0, 1.0, 1.0]
                tex = None
                if mat is not None:
                    mo = self.objs.get(mat.id)
                    if mo is not None:
                        colour = list(mo.props["ambient"])  # Anark "diffuse" (the authored colour)
                    mv, _ = self.props(mat.index)
                    for j, ch in enumerate("rgba"):
                        if f"diffuse.{ch}" in mv:
                            colour[j] = mv[f"diffuse.{ch}"] / 255.0
                    # SetMaterial (FM4 0x82346df8, FH1 0x82c521e0) converts RGB via XMColorSRGBToRGB,
                    # and FixedFunction PS exports sqrt(|T_lin * M_lin|) = sqrt(T_lin) * sqrt(M_lin).
                    colour = [srgb_to_edram(colour[0]), srgb_to_edram(colour[1]), srgb_to_edram(colour[2]), colour[3]]
                    img = self._img_child.get(mat.index)
                    if img is not None and img.id in self.objs:
                        tex = self.assets.texture(self.objs[img.id].props["path"])
                        iv, _ = self.props(img.index)
                        f = self.objs[img.id].props["f"]  # (?, positionu, positionv, scaleu, scalev, ...)
                        pu, pv = iv.get("positionu", f[1]), iv.get("positionv", f[2])
                        su, sv = iv.get("scaleu", f[3]), iv.get("scalev", f[4])
                        if (pu, pv, su, sv) != (0.0, 0.0, 1.0, 1.0) and tex is not None:
                            tex = ("xform", tex, (pu, pv, su, sv))
                mesh = self.fbf["meshes"]["heads"][o.props["mesh"]]
                if mesh["a"] != 18:
                    out.append(("mesh", m, colour, op, tex, mesh, i, len(out)))
                else:
                    out.append(("quad", m, colour, op, tex, o.name, i, len(out)))
            if o is not None and o.type == 1 and e.type == 4 and vis and op > 0:
                text = self.text_override.get(i, o.props["text"])
                tv = {k: v[k] for k in v}
                tcol = [tv.get(f"textcolor.{c}", 255.0) / 255.0 for c in "rgba"]
                # Text D3DCOLOR helper (FM4 0x8234c6c8->0x82346b90) + vfont PS sqrt(linear); alpha stays linear.
                tcol = [srgb_to_edram(tcol[0]), srgb_to_edram(tcol[1]), srgb_to_edram(tcol[2]), tcol[3]]
                out.append(("text", m, tcol, op, text, o, v, i, len(out)))
            for c in self.children.get(i, []):
                walk(c, m, op, vis)

        walk(0, np.eye(4), 1.0, True)
        # far to near (camera at z=-600 looking +z): larger world z first; stable in tree order
        out.sort(key=lambda d: (-d[1][3, 2], d[-1]))
        return out


# ------------------------------------------------------------------ raster


class QuadCache:
    """Quads a scene's renders drew already, as blended layers (top-left corner, colour,
    coverage), least recently used first: digital_dash renders one scene dozens of times
    with a few elements changed (the Impreza: 716 quads, 112 different), and the texture
    sampling is most of the time. Each key holds everything Canvas.quad reads; layers
    above MAX_LAYER bytes aren't kept, nor more than MAX_BYTES in all."""

    MAX_BYTES = 48 << 20
    MAX_LAYER = 12 << 20

    def __init__(self):
        self.layers: dict = {}  # key -> (texture, layer); insertion order = use order
        self.size = 0

    def get(self, key, tex):
        hit = self.layers.pop(key, None)
        if hit is None or hit[0] is not tex:  # the texture object itself (its id is in the key)
            if hit is not None:
                self.size -= _layer_bytes(hit[1])
            return None
        self.layers[key] = hit
        return hit[1]

    def put(self, key, tex, layer) -> None:
        size = _layer_bytes(layer)
        if size > self.MAX_LAYER:
            return
        self.layers[key] = (tex, layer)
        self.size += size
        while self.size > self.MAX_BYTES:
            _, old = self.layers.pop(next(iter(self.layers)))
            self.size -= _layer_bytes(old)


_TEX_ALPHA_CACHE: dict[int, tuple[object, np.ndarray, np.ndarray, bool, tuple[int, int, int, int]]] = {}


def _tex_alpha_info(img: np.ndarray) -> tuple[np.ndarray, np.ndarray, bool]:
    """Cached (row_nz (H,) bool, col_nz (W,) bool, all_opaque bool) for a texture image."""
    key = id(img)
    hit = _TEX_ALPHA_CACHE.get(key)
    if hit is not None and hit[0] is img:
        return hit[1], hit[2], hit[3]
    h, w = img.shape[:2]
    alpha = img[..., 3]
    all_opaque = bool(alpha.min() > 0.0) if alpha.size else False
    if all_opaque:
        row_nz = np.ones(h, dtype=bool)
        col_nz = np.ones(w, dtype=bool)
        bbox = (0, w, 0, h)
    else:
        nz = alpha != 0.0
        row_nz = nz.any(axis=1)
        col_nz = nz.any(axis=0)
        ys = np.flatnonzero(row_nz)
        xs = np.flatnonzero(col_nz)
        bbox = (int(xs[0]), int(xs[-1]) + 1, int(ys[0]), int(ys[-1]) + 1) if (len(xs) and len(ys)) else (0, 0, 0, 0)
    if len(_TEX_ALPHA_CACHE) >= 256:
        _TEX_ALPHA_CACHE.clear()
    _TEX_ALPHA_CACHE[key] = (img, row_nz, col_nz, all_opaque, bbox)
    return row_nz, col_nz, all_opaque


def _tex_alpha_box(img: np.ndarray) -> tuple[int, int, int, int]:
    """Cached tight non-zero alpha bounding box (tx0, tx1, ty0, ty1) of a texture image."""
    key = id(img)
    hit = _TEX_ALPHA_CACHE.get(key)
    if hit is not None and hit[0] is img:
        return hit[4]
    _tex_alpha_info(img)
    return _TEX_ALPHA_CACHE[key][4]


def _crop_sep_uv_by_alpha(tex, u_f: np.ndarray, v_f: np.ndarray):
    """Tightly crop 1D (u_f, v_f) to pixels whose bilinear neighborhood touches non-zero texture alpha.
    Returns (ux0, ux1, uy0, uy1, all_opaque) or None if completely transparent."""
    if isinstance(tex, tuple):
        _, img, (pu, pv, su, sv) = tex
        tu = np.float32(su) * (u_f + np.float32(pu))
        tv = np.float32(1.0) - np.float32(sv) * (v_f + np.float32(pv))
    else:
        img = tex
        tu = u_f
        tv = np.float32(1.0) - v_f
    row_nz, col_nz, all_opaque = _tex_alpha_info(img)
    if all_opaque:
        return 0, len(u_f), 0, len(v_f), True
    if not row_nz.any():
        return None
    h, w = img.shape[:2]
    x = np.clip(tu, np.float32(0.0), np.float32(1.0)) * np.float32(w) - np.float32(0.5)
    xi = np.floor(x).astype(np.int32)
    x0 = np.clip(xi, 0, w - 1)
    x1 = np.clip(xi + 1, 0, w - 1)
    vx = np.flatnonzero(col_nz[x0] | col_nz[x1])
    if not len(vx):
        return None
    y = np.clip(tv, np.float32(0.0), np.float32(1.0)) * np.float32(h) - np.float32(0.5)
    yi = np.floor(y).astype(np.int32)
    y0 = np.clip(yi, 0, h - 1)
    y1 = np.clip(yi + 1, 0, h - 1)
    vy = np.flatnonzero(row_nz[y0] | row_nz[y1])
    if not len(vy):
        return None
    return int(vx[0]), int(vx[-1]) + 1, int(vy[0]), int(vy[-1]) + 1, False


def _layer_bytes(layer) -> int:
    if not layer:
        return 0
    if layer[0] in ("sparse", "frag"):
        return sum(x.nbytes for x in layer[1:] if isinstance(x, np.ndarray))
    return layer[2].nbytes + layer[3].nbytes if len(layer) >= 4 else 0


class Canvas:
    def __init__(
        self,
        width: int,
        ss: int = 2,
        view=None,
        cache: QuadCache | None = None,
        *,
        track_alpha: bool = True,
        band_y: tuple[int, int] | None = None,
        buf_rect: tuple[int, int, int, int] | None = None,
        square_mesh_alpha: bool = False,
    ):
        """`width` pixels for the whole presentation; `view` (x0, x1, y0, y1, in
        presentation pixels from the top left) draws only that part. `cache`: quad
        layers of earlier renders of the scene (QuadCache). `band_y`: optional
        (y0, y1) backing-buffer slice in canvas pixels (same ox/oy/scale/W/H).
        `buf_rect`: optional (x0, x1, y0, y1) backing-buffer slice in canvas pixels.
        `square_mesh_alpha`: True for FM4 FixedFunction PS (0x820db328), which squares
        oC0.w = (tex.a * opacity)^2 on meshes/quads (never on vfont text)."""
        self.cache = cache
        self.square_mesh_alpha = square_mesh_alpha
        self.scale = width / PRES_W * ss
        self.ss = ss
        self.view = view or (0, PRES_W, 0, PRES_H)
        vx0, vx1, vy0, vy1 = self.view
        self.ox, self.oy = vx0 * self.scale, vy0 * self.scale
        self.W = int(round((vx1 - vx0) * width / PRES_W)) * ss
        self.H = int(round((vy1 - vy0) * width / PRES_W)) * ss
        if buf_rect is None and band_y is not None:
            buf_rect = (0, self.W, band_y[0], band_y[1])
        if buf_rect is not None:
            bx0, bx1, by0, by1 = buf_rect
            if (
                bx0 < 0
                or by0 < 0
                or bx1 > self.W
                or by1 > self.H
                or bx1 < bx0
                or by1 < by0
                or bx0 % ss
                or bx1 % ss
                or by0 % ss
                or by1 % ss
            ):
                raise ValueError(f"buf_rect {buf_rect} out of bounds or not aligned to ss={ss}")
        self.buf_x0 = buf_rect[0] if buf_rect is not None else 0
        self.buf_y0 = buf_rect[2] if buf_rect is not None else 0
        buf_w = (buf_rect[1] - buf_rect[0]) if buf_rect is not None else self.W
        buf_h = (buf_rect[3] - buf_rect[2]) if buf_rect is not None else self.H
        self.rgb = np.zeros((buf_h, buf_w, 3), np.float32)
        self.alpha = np.zeros((buf_h, buf_w), np.float32) if track_alpha else None
        self.rows = (self.H, 0)  # the rows blend has drawn on (first, end); the rest stays 0
        self.clip: tuple[int, int, int, int] | None = buf_rect
        self._band_meshes: dict | None = None
        self._band_meshes_bytes = [0]

    def to_px(self, x, y):
        return (x + PRES_W / 2) * self.scale - self.ox, (PRES_H / 2 - y) * self.scale - self.oy

    def _clip_layer(self, y0: int, x0: int, rgb, a):
        h, w = a.shape
        if self.clip is None:
            return y0, x0, h, w, rgb, a
        cx0, cx1, cy0, cy1 = self.clip
        ny0 = max(y0, cy0)
        ny1 = min(y0 + h, cy1)
        nx0 = max(x0, cx0)
        nx1 = min(x0 + w, cx1)
        if ny1 <= ny0 or nx1 <= nx0:
            return None
        if ny0 != y0 or ny1 != y0 + h or nx0 != x0 or nx1 != x0 + w:
            rgb = rgb[ny0 - y0 : ny1 - y0, nx0 - x0 : nx1 - x0]
            a = a[ny0 - y0 : ny1 - y0, nx0 - x0 : nx1 - x0]
        return ny0, nx0, ny1 - ny0, nx1 - nx0, rgb, a

    @staticmethod
    def _blend_overwrite(dst, dst_a, rgb, a, *, premul: bool) -> None:
        if premul:
            dst[:] = rgb
        else:
            np.multiply(rgb, a[..., None], out=dst)
        if dst_a is not None:
            dst_a[:] = a

    def blend(self, y0, x0, rgb, a, *, premul: bool = False):
        clipped = self._clip_layer(y0, x0, rgb, a)
        if clipped is None:
            return
        y0, x0, h, w, rgb, a = clipped
        empty = self.rows[0] >= self.rows[1]
        self.rows = (min(self.rows[0], y0), max(self.rows[1], y0 + h))
        by0 = y0 - self.buf_y0
        bx0 = x0 - self.buf_x0
        dst = self.rgb[by0 : by0 + h, bx0 : bx0 + w]
        dst_a = self.alpha[by0 : by0 + h, bx0 : bx0 + w] if self.alpha is not None else None
        if a.strides == (0, 0) and rgb.strides[:2] == (0, 0):
            av = a[0, 0]
            prod = rgb[0, 0] if premul else rgb[0, 0] * av
            if empty:
                dst[:] = prod
                if dst_a is not None:
                    dst_a[:] = av
                return
            inv_s = np.float32(1.0) - av
            dst *= inv_s
            dst += prod
            if dst_a is not None:
                dst_a *= inv_s
                dst_a += av
            return
        if empty:
            self._blend_overwrite(dst, dst_a, rgb, a, premul=premul)
            return
        from dsfforza import _accel

        if _accel.dash_blend(dst, dst_a, rgb, a, premul=premul):
            return
        if float(a.min()) >= 1.0:
            self._blend_overwrite(dst, dst_a, rgb, a, premul=premul)
            return
        if premul and float(a.max()) == 0.0 and float(rgb.max()) == 0.0 and float(rgb.min()) == 0.0:
            return
        inv = np.float32(1.0) - a
        dst *= inv[..., None]
        dst += rgb if premul else rgb * a[..., None]
        if dst_a is not None:
            dst_a *= inv
            dst_a += a

    def _blend_sparse(self, py: np.ndarray, px: np.ndarray, rgb_val, cov_val) -> None:
        if self.clip is not None:
            cx0, cx1, cy0, cy1 = self.clip
            keep = (py >= cy0) & (py < cy1) & (px >= cx0) & (px < cx1)
            if not keep.any():
                return
            if not keep.all():
                py, px = py[keep], px[keep]
                if isinstance(cov_val, np.ndarray):
                    cov_val = cov_val[keep]
                    rgb_val = rgb_val[keep]
        if not len(py):
            return
        empty = self.rows[0] >= self.rows[1]
        self.rows = (min(self.rows[0], int(py.min())), max(self.rows[1], int(py.max()) + 1))
        from dsfforza import _accel

        if _accel.dash_blend_sparse(
            self.rgb, self.alpha, self.buf_y0, self.buf_x0, py, px, rgb_val, cov_val, empty=empty
        ):
            return
        by = py - self.buf_y0 if self.buf_y0 else py
        bx = px - self.buf_x0 if self.buf_x0 else px
        if empty:
            self.rgb[by, bx] = rgb_val
            if self.alpha is not None:
                self.alpha[by, bx] = cov_val
            return
        if isinstance(cov_val, np.ndarray):
            inv = np.float32(1.0) - cov_val
            self.rgb[by, bx] = self.rgb[by, bx] * inv[:, None] + rgb_val
            if self.alpha is not None:
                self.alpha[by, bx] = self.alpha[by, bx] * inv + cov_val
        else:
            inv_s = np.float32(1.0) - cov_val
            self.rgb[by, bx] = self.rgb[by, bx] * inv_s + rgb_val
            if self.alpha is not None:
                self.alpha[by, bx] = self.alpha[by, bx] * inv_s + cov_val

    def quad(self, m, colour, op, tex):
        if self.cache is None:
            self._draw_quad(m, colour, op, tex)
            return
        # Check bounding box first: quads too big for QuadCache stream directly into the
        # canvas in row strips so a huge ss=2 quad never allocates a 200+ MB layer.
        box = self._quad_box(m)
        if box is None:
            return
        x0, x1, y0, y1, _det, mat, t = box
        if self.clip is not None:
            cx0, cx1, cy0, cy1 = self.clip
            if x1 <= cx0 or x0 >= cx1 or y1 <= cy0 or y0 >= cy1:
                return
        if (x1 - x0) * (y1 - y0) * 16 > self.cache.MAX_LAYER:
            self._draw_quad_box(x0, x1, y0, y1, mat, t, colour, op, tex)
            return
        image = tex[1] if isinstance(tex, tuple) else tex  # ("xform", image, (pu, pv, su, sv))
        key = (
            m[:2, :2].tobytes(),
            m[3, :2].tobytes(),
            tuple(float(c) for c in colour),
            float(op),
            id(image),
            tex[2] if isinstance(tex, tuple) else None,
            self.scale,
            self.ox,
            self.oy,
            self.W,
            self.H,
            self.square_mesh_alpha,
        )
        layer = self.cache.get(key, image)
        if layer is None:
            layer = self._quad_layer_box(x0, x1, y0, y1, mat, t, colour, op, tex)
            self.cache.put(key, image, layer)
        if layer is not None and layer[0] != "empty":
            if layer[0] == "sparse":
                self._blend_sparse(*layer[1:])
            else:
                self.blend(*layer, premul=True)

    def _quad_box(self, m):
        A = m[:2, :2]  # local (x, y) -> world (x, y) rows
        t = m[3, :2]
        a00, a01 = float(A[0, 0]), float(A[0, 1])
        a10, a11 = float(A[1, 0]), float(A[1, 1])
        det = a00 * a11 - a01 * a10
        if abs(det) < 1e-9:
            return None
        tx, ty = float(t[0]), float(t[1])
        hx0, hx1 = 50.0 * a00, 50.0 * a10
        hy0, hy1 = 50.0 * a01, 50.0 * a11
        wx0 = -hx0 - hx1 + tx
        wx1 = hx0 - hx1 + tx
        wx2 = hx0 + hx1 + tx
        wx3 = -hx0 + hx1 + tx
        wy0 = -hy0 - hy1 + ty
        wy1 = hy0 - hy1 + ty
        wy2 = hy0 + hy1 + ty
        wy3 = -hy0 + hy1 + ty
        sc, ox, oy = self.scale, self.ox, self.oy
        hw, hh = PRES_W * 0.5, PRES_H * 0.5
        x0 = max(math.floor((min(wx0, wx1, wx2, wx3) + hw) * sc - ox), 0)
        x1 = min(math.ceil((max(wx0, wx1, wx2, wx3) + hw) * sc - ox), self.W)
        y0 = max(math.floor((hh - max(wy0, wy1, wy2, wy3)) * sc - oy), 0)
        y1 = min(math.ceil((hh - min(wy0, wy1, wy2, wy3)) * sc - oy), self.H)
        if x1 <= x0 or y1 <= y0:
            return None
        if self.clip is not None:
            cx0, cx1, cy0, cy1 = self.clip
            if x1 <= cx0 or x0 >= cx1 or y1 <= cy0 or y0 >= cy1:
                return None
        return x0, x1, y0, y1, det, A, t

    def _draw_quad(self, m, colour, op, tex) -> None:
        box = self._quad_box(m)
        if box is None:
            return
        x0, x1, y0, y1, _, A, t = box
        self._draw_quad_box(x0, x1, y0, y1, A, t, colour, op, tex)

    def _draw_quad_box_accel(self, x0: int, x1: int, y0: int, y1: int, mat, t, colour, op, tex) -> bool:
        Ai = np.linalg.inv(mat)
        if Ai[0, 1] != 0.0 or Ai[1, 0] != 0.0:
            return False
        col = np.array(colour, np.float32)
        op_a = float(np.float32(col[3] * op))
        if op_a == 0.0:
            return True
        if not (0.0 < op_a <= 1.0):
            return False
        wx_1d = (np.arange(x0, x1, dtype=np.float64) + 0.5 + self.ox) / self.scale - PRES_W / 2 - t[0]
        wy_1d = PRES_H / 2 - (np.arange(y0, y1, dtype=np.float64) + 0.5 + self.oy) / self.scale - t[1]
        u_1d = (wx_1d * Ai[0, 0] + 50.0) / 100.0
        v_1d = (wy_1d * Ai[1, 1] + 50.0) / 100.0
        ix = np.flatnonzero((u_1d >= 0.0) & (u_1d <= 1.0))
        iy = np.flatnonzero((v_1d >= 0.0) & (v_1d <= 1.0))
        if not len(ix) or not len(iy):
            return True
        ix0, ix1 = int(ix[0]), int(ix[-1]) + 1
        iy0, iy1 = int(iy[0]), int(iy[-1]) + 1
        nx0, ny0 = x0 + ix0, y0 + iy0
        u_f = u_1d[ix0:ix1].astype(np.float32)
        v_f = v_1d[iy0:iy1].astype(np.float32)
        crop = _crop_sep_uv_by_alpha(tex, u_f, v_f)
        if crop is None:
            return True
        ux0, ux1, uy0, uy1, all_opaque = crop
        if self.square_mesh_alpha and not (op_a == 1.0 and all_opaque):
            return False
        if ux0 > 0 or ux1 < len(u_f):
            u_f = u_f[ux0:ux1]
            nx0 += ux0
        if uy0 > 0 or uy1 < len(v_f):
            v_f = v_f[uy0:uy1]
            ny0 += uy0
        if isinstance(tex, tuple):
            _, img, (pu, pv, su, sv) = tex
            tu = np.float32(su) * (u_f + np.float32(pu))
            tv = np.float32(1.0) - np.float32(sv) * (v_f + np.float32(pv))
        else:
            img = tex
            tu = u_f
            tv = np.float32(1.0) - v_f
        by0, bx0 = ny0 - self.buf_y0, nx0 - self.buf_x0
        nh, nw = len(tv), len(tu)
        if by0 < 0 or bx0 < 0 or by0 + nh > self.rgb.shape[0] or bx0 + nw > self.rgb.shape[1]:
            return False
        from dsfforza import _accel

        dst_rgb = self.rgb[by0 : by0 + nh, bx0 : bx0 + nw]
        dst_a = self.alpha[by0 : by0 + nh, bx0 : bx0 + nw] if self.alpha is not None else None
        hit = _accel.dash_quad_blend_sep(dst_rgb, dst_a, img, tu, tv, col[:3], op_a)
        if hit is None:
            return False
        hy0, hy1 = hit
        if hy1 > hy0:
            self.rows = (min(self.rows[0], ny0 + hy0), max(self.rows[1], ny0 + hy1))
        return True

    def _draw_quad_box(self, x0: int, x1: int, y0: int, y1: int, mat, t, colour, op, tex) -> None:
        """Stream a large quad directly into self.rgb/self.alpha in bounded row strips."""
        if self.clip is not None:
            cx0, cx1, cy0, cy1 = self.clip
            x0, x1 = max(x0, cx0), min(x1, cx1)
            y0, y1 = max(y0, cy0), min(y1, cy1)
            if x1 <= x0 or y1 <= y0:
                return
        from dsfforza import _accel

        empty = self.rows[0] >= self.rows[1]
        img_raw = tex[1] if isinstance(tex, tuple) else tex
        alpha_box = _tex_alpha_box(img_raw) if img_raw is not None else None
        hit = _accel.dash_quad_blend_direct(
            self.rgb,
            self.alpha,
            self.buf_x0,
            self.buf_y0,
            x0,
            x1,
            y0,
            y1,
            mat,
            t,
            self.ox,
            self.oy,
            self.scale,
            colour,
            op,
            tex,
            square_alpha=self.square_mesh_alpha,
            empty=empty,
            pres_w=PRES_W,
            pres_h=PRES_H,
            alpha_box=alpha_box,
        )
        if hit is not None:
            hy0, hy1 = hit
            if hy1 > hy0:
                self.rows = (min(self.rows[0], hy0), max(self.rows[1], hy1))
            return
        if tex is not None and self._draw_quad_box_accel(x0, x1, y0, y1, mat, t, colour, op, tex):
            return
        w = x1 - x0
        strip = max(1, 262_144 // max(1, w))
        for sy0 in range(y0, y1, strip):
            sy1 = min(y1, sy0 + strip)
            layer = self._quad_layer_box(x0, x1, sy0, sy1, mat, t, colour, op, tex)
            if layer[0] != "empty":
                if layer[0] == "sparse":
                    self._blend_sparse(*layer[1:])
                else:
                    self.blend(*layer, premul=True)

    def _quad_layer(self, m, colour, op, tex):
        """(y0, x0, rgb, a) for blend, or ("empty",) when the quad draws nothing."""
        box = self._quad_box(m)
        if box is None:
            return ("empty",)
        x0, x1, y0, y1, _det, mat, t = box
        return self._quad_layer_box(x0, x1, y0, y1, mat, t, colour, op, tex)

    @staticmethod
    def _quad_layer_axis_aligned_tex(ny0: int, nx0: int, u_f, v_f, col, op_a, tex, *, square_alpha: bool = False):
        crop = _crop_sep_uv_by_alpha(tex, u_f, v_f)
        if crop is None:
            return ("empty",)
        ux0, ux1, uy0, uy1, all_opaque = crop
        if ux0 > 0 or ux1 < len(u_f):
            u_f = u_f[ux0:ux1]
            nx0 += ux0
        if uy0 > 0 or uy1 < len(v_f):
            v_f = v_f[uy0:uy1]
            ny0 += uy0
        op_af = float(op_a)
        need_sq = square_alpha and not (op_a == np.float32(1.0) and all_opaque)
        if not need_sq and 0.0 < op_af <= 1.0:
            from dsfforza import _accel

            if isinstance(tex, tuple):
                _, img, (pu, pv, su, sv) = tex
                tu = np.float32(su) * (u_f + np.float32(pu))
                tv = np.float32(1.0) - np.float32(sv) * (v_f + np.float32(pv))
            else:
                img = tex
                tu = u_f
                tv = np.float32(1.0) - v_f
            nh, nw = len(tv), len(tu)
            rgb_buf = np.zeros((nh, nw, 3), dtype=np.float32)
            a_buf = np.zeros((nh, nw), dtype=np.float32)
            hit = _accel.dash_quad_blend_sep(rgb_buf, a_buf, img, tu, tv, col[:3], op_af)
            if hit is not None:
                hy0, hy1 = hit
                if hy1 <= hy0:
                    return ("empty",)
                if all_opaque and hy0 == 0 and hy1 == nh:
                    return ny0, nx0, rgb_buf, a_buf
                rx = np.flatnonzero(a_buf[hy0:hy1].any(axis=0))
                cx0, cx1 = int(rx[0]), int(rx[-1]) + 1
                if hy0 == 0 and hy1 == nh and cx0 == 0 and cx1 == nw:
                    return ny0, nx0, rgb_buf, a_buf
                return (
                    ny0 + hy0,
                    nx0 + cx0,
                    np.ascontiguousarray(rgb_buf[hy0:hy1, cx0:cx1]),
                    np.ascontiguousarray(a_buf[hy0:hy1, cx0:cx1]),
                )
        s = _tex_sample_sep(tex, u_f, v_f)
        unit_tint = float(col[0]) == 1.0 and float(col[1]) == 1.0 and float(col[2]) == 1.0
        if all_opaque:
            a = np.array(s[..., 3], copy=True, order="C") if op_a == np.float32(1.0) else (s[..., 3] * op_a)
            if need_sq:
                a = a * a
            rgb = s[..., :3] * a[..., None] if unit_tint else (s[..., :3] * col[:3]) * a[..., None]
            return ny0, nx0, rgb, a
        a = s[..., 3] if op_a == np.float32(1.0) else (s[..., 3] * op_a)
        if need_sq:
            a = a * a
        row_any = a.any(axis=1)
        if not row_any.any():
            return ("empty",)
        ry = np.flatnonzero(row_any)
        cy0, cy1 = int(ry[0]), int(ry[-1]) + 1
        rx = np.flatnonzero(a[cy0:cy1].any(axis=0))
        cx0, cx1 = int(rx[0]), int(rx[-1]) + 1
        a = np.array(a[cy0:cy1, cx0:cx1], copy=True, order="C")
        s_crop = s[cy0:cy1, cx0:cx1, :3]
        rgb = s_crop * a[..., None] if unit_tint else (s_crop * col[:3]) * a[..., None]
        return ny0 + cy0, nx0 + cx0, rgb, a

    @staticmethod
    def _quad_layer_rotated_pixels(wx_1d, wy_1d, i00: float, i01: float, i10: float, i11: float):
        """Compute (ly, lx, u_in, v_in) for pixels inside a rotated quad in O(H) interval scan."""
        nh, nw = len(wy_1d), len(wx_1d)
        if nw <= 4 or nh * nw <= 512:
            u = ((wx_1d[None, :] * i00 + wy_1d[:, None] * i10) + 50.0) / 100.0
            vm = ((wx_1d[None, :] * i01 + wy_1d[:, None] * i11) + 50.0) / 100.0
            inside = (u >= 0.0) & (u <= 1.0) & (vm >= 0.0) & (vm <= 1.0)
            ly, lx = np.nonzero(inside)
            if not len(ly):
                return None
            return ly, lx, u[ly, lx], vm[ly, lx]
        step_x = float(wx_1d[1] - wx_1d[0])
        wx0 = float(wx_1d[0])
        lo_f = np.zeros(nh, dtype=np.float64)
        hi_f = np.full(nh, float(nw - 1), dtype=np.float64)
        row_ok = np.ones(nh, dtype=bool)
        for ia, ib in ((i00, i10), (i01, i11)):
            c0 = (wx0 * ia + wy_1d * ib + 50.0) * 0.01
            dc = step_x * ia * 0.01
            if abs(dc) > 1e-15:
                a_lim = -c0 / dc
                b_lim = (1.0 - c0) / dc
                if dc > 0.0:
                    np.maximum(lo_f, a_lim, out=lo_f)
                    np.minimum(hi_f, b_lim, out=hi_f)
                else:
                    np.maximum(lo_f, b_lim, out=lo_f)
                    np.minimum(hi_f, a_lim, out=hi_f)
            else:
                row_ok &= (c0 >= -1e-9) & (c0 <= 1.0 + 1e-9)
        lx0 = np.maximum(0, np.floor(lo_f).astype(np.int32) - 1)
        lx1 = np.minimum(nw, np.ceil(hi_f).astype(np.int32) + 2)
        row_ok &= lx1 > lx0
        ry = np.flatnonzero(row_ok)
        if not len(ry):
            return None
        starts = lx0[ry]
        counts = lx1[ry] - starts
        total_c = int(counts.sum())
        ly_c = np.repeat(ry, counts)
        offsets = np.cumsum(counts) - counts
        lx_c = np.arange(total_c, dtype=np.int32) + np.repeat(starts - offsets, counts)
        u_c = ((wx_1d[lx_c] * i00 + wy_1d[ly_c] * i10) + 50.0) / 100.0
        v_c = ((wx_1d[lx_c] * i01 + wy_1d[ly_c] * i11) + 50.0) / 100.0
        inside = (u_c >= 0.0) & (u_c <= 1.0) & (v_c >= 0.0) & (v_c <= 1.0)
        if not inside.any():
            return None
        return ly_c[inside], lx_c[inside], u_c[inside], v_c[inside]

    def _quad_layer_box(self, x0: int, x1: int, y0: int, y1: int, mat, t, colour, op, tex):
        """(y0, x0, rgb, a) for blend over [x0:x1, y0:y1], or ("empty",)."""
        col = np.array(colour, np.float32)
        op_a = np.float32(col[3] * op)
        if op_a == 0.0:
            return ("empty",)
        can_accel = not self.square_mesh_alpha or (
            op_a == np.float32(1.0) and (tex is None or _tex_alpha_info(tex[1] if isinstance(tex, tuple) else tex)[2])
        )
        if can_accel:
            from dsfforza import _accel

            fast = _accel.dash_quad_layer_box(
                x0, x1, y0, y1, mat, t, self.ox, self.oy, self.scale, colour, op, tex, pres_w=PRES_W, pres_h=PRES_H
            )
            if fast is not None:
                return fast
        a00, a01 = float(mat[0, 0]), float(mat[0, 1])
        a10, a11 = float(mat[1, 0]), float(mat[1, 1])
        inv_det = 1.0 / (a00 * a11 - a01 * a10)
        i00, i01 = a11 * inv_det, -a01 * inv_det
        i10, i11 = -a10 * inv_det, a00 * inv_det
        wx_1d = (np.arange(x0, x1, dtype=np.float64) + 0.5 + self.ox) / self.scale - PRES_W / 2 - t[0]
        wy_1d = PRES_H / 2 - (np.arange(y0, y1, dtype=np.float64) + 0.5 + self.oy) / self.scale - t[1]
        if i01 == 0.0 and i10 == 0.0:
            u_1d = (wx_1d * i00 + 50.0) / 100.0
            v_1d = (wy_1d * i11 + 50.0) / 100.0
            ix = np.flatnonzero((u_1d >= 0.0) & (u_1d <= 1.0))
            iy = np.flatnonzero((v_1d >= 0.0) & (v_1d <= 1.0))
            if not len(ix) or not len(iy):
                return ("empty",)
            ix0, ix1 = int(ix[0]), int(ix[-1]) + 1
            iy0, iy1 = int(iy[0]), int(iy[-1]) + 1
            nx0, ny0 = x0 + ix0, y0 + iy0
            u_f = u_1d[ix0:ix1].astype(np.float32)
            v_f = v_1d[iy0:iy1].astype(np.float32)
            if tex is not None:
                return self._quad_layer_axis_aligned_tex(
                    ny0, nx0, u_f, v_f, col, op_a, tex, square_alpha=self.square_mesh_alpha
                )
            eff_a = np.float32(op_a * op_a) if self.square_mesh_alpha else op_a
            h, w = len(v_f), len(u_f)
            return ny0, nx0, np.broadcast_to(col[:3] * eff_a, (h, w, 3)), np.broadcast_to(eff_a, (h, w))
        rot = self._quad_layer_rotated_pixels(wx_1d, wy_1d, i00, i01, i10, i11)
        if rot is None:
            return ("empty",)
        ly, lx, u_in, v_in = rot
        py = (ly + y0).astype(np.int32)
        px = (lx + x0).astype(np.int32)
        if tex is not None:
            s = tex_sample(tex, u_in.astype(np.float32), v_in.astype(np.float32))
            ai = s[:, 3] * op_a
            if self.square_mesh_alpha:
                ai = ai * ai
            nz = np.flatnonzero(ai)
            if not len(nz):
                return ("empty",)
            if len(nz) < len(ai):
                py, px, s, ai = py[nz], px[nz], s[nz], ai[nz]
            rgb_val = ((s[:, :3] * col[:3]) * ai[:, None]).astype(np.float32)
            return ("sparse", py, px, rgb_val, ai.astype(np.float32))
        eff_a = np.float32(op_a * op_a) if self.square_mesh_alpha else op_a
        return ("sparse", py, px, (col[:3] * eff_a).astype(np.float32), eff_a)

    def mesh(self, m, colour, op, tex, mesh):
        """A non-rectangle model mesh (FH1 Zagato tach arc, old Celica needle): triangles with
        uv; one side of two-sided meshes (vertex normal z >= 0)."""
        if self._band_meshes is not None or self.cache is not None:
            img, xf = (tex[1], tex[2]) if isinstance(tex, tuple) else (tex, None)
            key = (
                "mesh",
                id(mesh),
                self.W,
                self.H,
                self.scale,
                self.ox,
                self.oy,
                m.tobytes(),
                tuple(float(c) for c in colour),
                float(op),
                id(img),
                xf,
                self.square_mesh_alpha,
            )
            hit_b = self._band_meshes.get(key) if self._band_meshes is not None else None
            layer = hit_b[0] if hit_b is not None else None
            if layer is None and self.cache is not None:
                layer = self.cache.get(key, img)
            if layer is None:
                layer = self._mesh_layer(m, colour, op, tex, mesh)
                if self.cache is not None:
                    self.cache.put(key, img, layer)
            if self._band_meshes is not None and key not in self._band_meshes:
                sz = _layer_bytes(layer)
                if sz <= QuadCache.MAX_LAYER and self._band_meshes_bytes[0] + sz <= QuadCache.MAX_BYTES:
                    py_max = int(layer[1].max()) if (layer and layer[0] == "sparse" and len(layer[1])) else self.H
                    self._band_meshes[key] = (layer, py_max, sz)
                    self._band_meshes_bytes[0] += sz
            if layer:
                if layer[0] == "sparse":
                    self._blend_sparse(*layer[1:])
                else:
                    self.blend(*layer, premul=True)
            return
        layer = self._mesh_layer(m, colour, op, tex, mesh)
        if layer:
            if layer[0] == "sparse":
                self._blend_sparse(*layer[1:])
            else:
                self.blend(*layer, premul=True)

    def _mesh_layer(self, m, colour, op, tex, mesh):
        V = mesh["verts"]
        tris = mesh["tris"]
        if not tris or not V:
            return ()
        tri_arr = mesh.get("_front_tris")
        if tri_arr is None:
            front = [tri for tri in tris if V[tri[0]][5] >= 0 and V[tri[1]][5] >= 0 and V[tri[2]][5] >= 0]
            tri_arr = np.asarray(front, dtype=np.intp).reshape(-1, 3)
            mesh["_front_tris"] = tri_arr
            mesh["_front_used"] = np.unique(tri_arr) if len(tri_arr) else np.empty(0, dtype=np.intp)
        if not len(tri_arr):
            return ()
        need_uv = tex is not None
        fkey = ("frag", id(mesh), m.tobytes(), self.scale, self.ox, self.oy, self.W, self.H, need_uv)
        cached = self.cache.get(fkey, mesh) if self.cache is not None else None
        dedup = cached[1:] if cached else (cached if cached is not None else None)
        if dedup is None:
            v_arr = mesh.get("_verts_arr")
            if v_arr is None:
                v_arr = np.asarray(V, dtype=np.float64)
                mesh["_verts_arr"] = v_arr
            xyz1 = np.empty((len(v_arr), 4), dtype=np.float64)
            xyz1[:, :3] = v_arr[:, :3]
            xyz1[:, 3] = 1.0
            wpts = xyz1 @ m
            px = (wpts[:, 0] + PRES_W / 2) * self.scale - self.ox
            py = (PRES_H / 2 - wpts[:, 1]) * self.scale - self.oy
            used = mesh["_front_used"]
            mx0 = max(int(math.floor(float(px[used].min()))), 0)
            my0 = max(int(math.floor(float(py[used].min()))), 0)
            mx1 = min(int(math.ceil(float(px[used].max()))) + 1, self.W)
            my1 = min(int(math.ceil(float(py[used].max()))) + 1, self.H)
            if mx1 <= mx0 or my1 <= my0:
                dedup = ()
            else:
                dedup = _dedup_mesh_fragments(tri_arr, px, py, v_arr[:, 3:5], (mx0, my0, mx1, my1), need_uv=need_uv)
            if self.cache is not None:
                self.cache.put(fkey, mesh, ("frag", *dedup) if dedup else ())
        if not dedup:
            return ()
        ly, lx, u, v, mx0, my0 = dedup
        col = np.array(colour, np.float32)
        op_a = np.float32(col[3] * op)
        col3 = col[:3]
        return _shade_mesh_fragments(ly, lx, u, v, mx0, my0, tex, col3, op_a, square_alpha=self.square_mesh_alpha)

    def _triangles_accel(self, x0: int, x1: int, y0: int, y1: int, tris_px, uv, c_arr, rgb, a_total) -> bool:
        from dsfforza import _accel

        if _accel.load() is None:
            return False
        if self.clip is not None:
            cx0, cx1, cy0, cy1 = self.clip
            if max(x0, cx0) != x0 or min(x1, cx1) != x1 or max(y0, cy0) != y0 or min(y1, cy1) != y1:
                return False
        by0, bx0 = y0 - self.buf_y0, x0 - self.buf_x0
        h_out, w_out = y1 - y0, x1 - x0
        if by0 < 0 or bx0 < 0 or by0 + h_out > self.rgb.shape[0] or bx0 + w_out > self.rgb.shape[1]:
            return False
        k = 4
        origin = np.array([x0, y0], dtype=np.float64)
        mask_u8 = None
        if bool((c_arr == 0).any()):
            mask = Image.new("L", ((x1 - x0) * k, (y1 - y0) * k), 0)
            dr = ImageDraw.Draw(mask)
            for tri in ((tris_px[c_arr == 0] - origin) * k).tolist():
                dr.polygon([(p[0], p[1]) for p in tri], fill=255)
            mask_u8 = np.asarray(mask, dtype=np.uint8)
        pos_m, neg_m = c_arr > 0, c_arr < 0
        dst = self.rgb[by0 : by0 + h_out, bx0 : bx0 + w_out]
        dst_a = self.alpha[by0 : by0 + h_out, bx0 : bx0 + w_out] if self.alpha is not None else None
        ok = _accel.dash_triangles_blend(
            dst,
            dst_a,
            empty=self.rows[0] >= self.rows[1],
            pos_pts=(tris_px[pos_m] - origin) * k if bool(pos_m.any()) else None,
            pos_uv=uv[pos_m] if bool(pos_m.any()) else None,
            neg_pts=(tris_px[neg_m] - origin) * k if bool(neg_m.any()) else None,
            neg_uv=uv[neg_m] if bool(neg_m.any()) else None,
            mask_u8=mask_u8,
            rgb=rgb,
            a_total=a_total,
        )
        if ok:
            self.rows = (min(self.rows[0], y0), max(self.rows[1], y1))
        return ok

    def triangles(self, tris_px, uv, rgb, a_total, curved):
        """Glyph triangles in pixel space -> coverage mask (inside: u*u - v <= 0, Loop-Blinn style)."""
        if not len(tris_px):
            return
        x0, y0 = np.floor(tris_px.reshape(-1, 2).min(0)).astype(int) - 1
        x1, y1 = np.ceil(tris_px.reshape(-1, 2).max(0)).astype(int) + 1
        x0, y0, x1, y1 = max(x0, 0), max(y0, 0), min(x1, self.W), min(y1, self.H)
        if x1 <= x0 or y1 <= y0:
            return
        if self.clip is not None:
            cx0, cx1, cy0, cy1 = self.clip
            if x1 <= cx0 or x0 >= cx1 or y1 <= cy0 or y0 >= cy1:
                return
        c_arr = np.asarray(curved, dtype=np.int8)
        has_pos_curve = bool((c_arr > 0).any())
        has_neg_curve = bool((c_arr < 0).any())
        has_straight = bool((c_arr == 0).any())
        if not (has_pos_curve or has_neg_curve or has_straight):
            return
        if self._triangles_accel(x0, x1, y0, y1, tris_px, uv, c_arr, rgb, a_total):
            return
        k = 4  # coverage supersampling
        bw, bh = (x1 - x0) * k, (y1 - y0) * k
        cov = None
        if has_pos_curve or has_neg_curve:
            cov = np.zeros((bh, bw), np.float32)
            origin = np.array([x0, y0], dtype=np.float64)
            if has_pos_curve:
                c_mask = c_arr > 0
                _rasterize_curves_batch(cov, (tris_px[c_mask] - origin) * k, uv[c_mask], sign=1)
            if has_neg_curve:
                c_mask = c_arr < 0
                _rasterize_curves_batch(cov, (tris_px[c_mask] - origin) * k, uv[c_mask], sign=-1)
        if has_straight:
            mask = Image.new("L", (bw, bh), 0)
            dr = ImageDraw.Draw(mask)
            s_tris = (tris_px[c_arr == 0] - np.array([x0, y0], dtype=np.float64)) * k
            for tri in s_tris.tolist():
                dr.polygon([(p[0], p[1]) for p in tri], fill=255)
            mask_f = np.asarray(mask, np.float32) / 255.0
            cov = mask_f if cov is None else np.maximum(cov, mask_f)
        if cov is None:
            return
        cov = cov.reshape(y1 - y0, k, x1 - x0, k).mean((1, 3))
        self.blend(y0, x0, np.broadcast_to(np.array(rgb, np.float32), cov.shape + (3,)), cov * a_total)

    def _write_image(
        self,
        out: np.ndarray,
        *,
        alpha: bool = False,
        out_offset: tuple[int, int] = (0, 0),
        srgb: bool = False,
    ) -> None:
        ss = self.ss
        ox_out, oy_out = out_offset
        w = self.rgb.shape[1] // ss
        h_buf_out = self.rgb.shape[0] // ss
        r_min = self.buf_y0 // ss
        r_max = r_min + h_buf_out
        r0 = max(r_min, min(self.rows[0] // ss, r_max))
        r1 = max(r0, min(-(-self.rows[1] // ss), r_max))
        if r1 <= r0 or w <= 0:
            return
        c0 = self.buf_x0 // ss - ox_out
        c1 = c0 + w
        by0 = self.buf_y0
        if ss in (1, 2):
            from dsfforza import _accel

            src_view = self.rgb[r0 * ss - by0 : r1 * ss - by0]
            dst_view = out[r0 - oy_out : r1 - oy_out, c0:c1]
            if not alpha and not srgb and ss == 1 and _accel.dash_rgb_to_u8(src_view, dst_view) is not None:
                return
            if ss == 2:
                lut = _EDRAM_TO_SRGB_U8_LUT if srgb else None
                a_view = self.alpha[r0 * ss - by0 : r1 * ss - by0] if alpha else None
                if _accel.dash_write_image_ss2_lut(src_view, dst_view, src_alpha=a_view, lut=lut):
                    return
        # Box-filter in bounded row strips so large ss=2 canvases don't allocate hundreds of MiB of temporaries.
        strip_rows = max(1, (1 << 18) // max(1, w))
        for s0 in range(r0, r1, strip_rows):
            s1 = min(r1, s0 + strip_rows)
            src0, src1 = s0 * ss - by0, s1 * ss - by0
            img = _downsample_canvas(self.rgb[src0:src1], s1 - s0, w, ss)
            dst_band = out[s0 - oy_out : s1 - oy_out, c0:c1]
            if not alpha:
                _rgb_to_u8(img, dst_band, srgb=srgb)
                continue
            a = _downsample_canvas(self.alpha[src0:src1], s1 - s0, w, ss)
            rgb = np.where(a[..., None] > 1e-6, img / np.maximum(a[..., None], 1e-6), 0.0)
            dst_band[..., :3] = edram_to_srgb_u8(rgb) if srgb else (np.clip(rgb, 0, 1) * 255 + 0.5).astype(np.uint8)
            dst_band[..., 3] = (np.clip(a, 0, 1) * 255 + 0.5).astype(np.uint8)

    def image(self, alpha: bool = False, *, srgb: bool = False):
        """The canvas, box-filtered down by the supersampling. With `alpha`, RGBA with
        straight (unpremultiplied) colour over a transparent background. With `srgb`,
        encodes EDRAM E = sqrt(linear) via linear_to_srgb(E^2) for DSF's sRGB DDS."""
        h, w = self.H // self.ss, self.W // self.ss
        out = np.zeros((h, w, 4 if alpha else 3), np.uint8)
        self._write_image(out, alpha=alpha, srgb=srgb)
        return Image.fromarray(out, "RGBA") if alpha else Image.fromarray(out)


def _downsample_canvas(buf: np.ndarray, rows: int, w: int, ss: int) -> np.ndarray:
    if ss == 1:
        return buf
    if ss == 2:
        from dsfforza import _accel

        fast = _accel.dash_downsample_2x2(buf, rows, w)
        if fast is not None:
            return fast
    tail = (buf.shape[2],) if buf.ndim == 3 else ()
    if ss == 2:
        b = buf.reshape(rows, 2, w, 2, *tail)
        if tail:
            out = b[:, 0, :, 0] + b[:, 0, :, 1]
            out += b[:, 1, :, 0]
            out += b[:, 1, :, 1]
        else:
            out = (b[:, 0, :, 0] + b[:, 0, :, 1]) + (b[:, 1, :, 0] + b[:, 1, :, 1])
        out *= np.float32(0.25)
        return out
    return buf.reshape(rows, ss, w, ss, *tail).mean((1, 3))


def _raster_mesh_fragments(tri_arr, px, py, uv, bounds, *, need_uv: bool):
    """Collect (ly, lx, u_or_None, v_or_None) for all covered fragments of `tri_arr`."""
    mx0, my0, mx1, my1 = bounds
    i0, i1, i2 = tri_arr[:, 0], tri_arr[:, 1], tri_arr[:, 2]
    ax, ay = px[i0], py[i0]
    bx, by = px[i1], py[i1]
    cx, cy = px[i2], py[i2]
    dd = (by - cy) * (ax - cx) + (cx - bx) * (ay - cy)
    x0 = np.maximum(np.floor(np.minimum(np.minimum(ax, bx), cx)).astype(np.int64), mx0)
    y0 = np.maximum(np.floor(np.minimum(np.minimum(ay, by), cy)).astype(np.int64), my0)
    x1 = np.minimum(np.ceil(np.maximum(np.maximum(ax, bx), cx)).astype(np.int64) + 1, mx1)
    y1 = np.minimum(np.ceil(np.maximum(np.maximum(ay, by), cy)).astype(np.int64) + 1, my1)
    bw = np.maximum(x1 - x0, 0)
    bh = np.maximum(y1 - y0, 0)
    valid = (np.abs(dd) >= 1e-9) & (bw > 0) & (bh > 0)
    if not valid.any():
        return None
    size = np.where(valid, bw * bh, 0)
    ly_parts, lx_parts, u_parts, v_parts = [], [], [], []
    done, n, chunk = 0, len(size), 1 << 18
    while done < n:
        end = done + max(1, int(np.searchsorted(np.cumsum(size[done:], dtype=np.int64), chunk, "right")))
        sel = np.arange(done, end)[size[done:end] > 0]
        done = end
        if not len(sel):
            continue
        k = size[sel].astype(np.intp, copy=False)
        t = np.repeat(sel, k)
        local = np.arange(int(k.sum()), dtype=np.intp) - np.repeat(np.cumsum(k) - k, k)
        w = bw[t]
        gx = (local % w + x0[t]) + 0.5
        gy = (local // w + y0[t]) + 0.5
        inv_dd_t = 1.0 / dd[t]
        l1 = ((by[t] - cy[t]) * (gx - cx[t]) + (cx[t] - bx[t]) * (gy - cy[t])) * inv_dd_t
        l2 = ((cy[t] - ay[t]) * (gx - cx[t]) + (ax[t] - cx[t]) * (gy - cy[t])) * inv_dd_t
        l3 = 1.0 - l1 - l2
        ins = np.flatnonzero((l1 >= 0) & (l2 >= 0) & (l3 >= 0))
        if not len(ins):
            continue
        ly_parts.append((gy[ins] - 0.5 - my0).astype(np.int32))
        lx_parts.append((gx[ins] - 0.5 - mx0).astype(np.int32))
        if need_uv:
            ti = t[ins]
            l1_i, l2_i, l3_i = l1[ins], l2[ins], l3[ins]
            t0, t1, t2 = i0[ti], i1[ti], i2[ti]
            u_parts.append(l1_i * uv[t0, 0] + l2_i * uv[t1, 0] + l3_i * uv[t2, 0])
            v_parts.append(l1_i * uv[t0, 1] + l2_i * uv[t1, 1] + l3_i * uv[t2, 1])
    if not ly_parts:
        return None
    ly = ly_parts[0] if len(ly_parts) == 1 else np.concatenate(ly_parts)
    lx = lx_parts[0] if len(lx_parts) == 1 else np.concatenate(lx_parts)
    u = (u_parts[0] if len(u_parts) == 1 else np.concatenate(u_parts)) if need_uv else None
    v = (v_parts[0] if len(v_parts) == 1 else np.concatenate(v_parts)) if need_uv else None
    return ly, lx, u, v


def _dedup_mesh_fragments(tri_arr, px, py, uv, bounds, *, need_uv: bool):
    """Rasterize and deduplicate front-triangle fragments (last triangle wins per pixel)."""
    from dsfforza import _accel

    fast = _accel.dash_mesh_dedup(tri_arr, px, py, uv, bounds, need_uv=need_uv)
    if fast is not None:
        return fast
    mx0, my0, mx1, _my1 = bounds
    frags = _raster_mesh_fragments(tri_arr, px, py, uv, bounds, need_uv=need_uv)
    if frags is None:
        return ()
    ly, lx, u, v = frags
    mw = mx1 - mx0
    flat = ly.astype(np.int64) * mw + lx
    if len(flat) > 1:
        order = np.argsort(flat, kind="stable")
        keep = np.ones(len(flat), dtype=bool)
        keep[:-1] = flat[order[:-1]] != flat[order[1:]]
        sel_px = order[keep]
        ly, lx = ly[sel_px], lx[sel_px]
        if need_uv:
            u, v = u[sel_px], v[sel_px]
    return ly, lx, u, v, mx0, my0


def _shade_mesh_fragments(ly, lx, u, v, mx0, my0, tex, col3, op_a, *, square_alpha: bool = False):
    """Shade deduplicated mesh fragments into a sparse layer."""
    if tex is not None:
        if not square_alpha:
            from dsfforza import _accel

            fast = _accel.dash_shade_mesh(ly, lx, u, v, mx0, my0, tex, col3, float(op_a))
            if fast is not None:
                return fast
        smp = tex_sample(tex, u, v)
        cov_val = smp[:, 3] * op_a
        if square_alpha:
            cov_val = cov_val * cov_val
        rgb_val = (smp[:, :3] * col3) * cov_val[:, None]
        nz = np.flatnonzero(cov_val)
        if not len(nz):
            return ()
        ly, lx = ly[nz], lx[nz]
        cov_val = cov_val[nz].astype(np.float32)
        rgb_val = rgb_val[nz].astype(np.float32)
    else:
        if op_a == 0.0:
            return ()
        eff_a = np.float32(op_a * op_a) if square_alpha else np.float32(op_a)
        cov_val = eff_a
        rgb_val = (col3 * eff_a).astype(np.float32)
    # Return sparse covered pixels directly so large curved arcs (e.g. Zagato tach) avoid
    # allocating dense (H, W, 3) float32 bounding-box layers and blending empty space.
    return ("sparse", (ly + my0).astype(np.int32), (lx + mx0).astype(np.int32), rgb_val, cov_val)


def _rasterize_curves_batch(cov: np.ndarray, pts_c: np.ndarray, uv_c: np.ndarray, *, sign: int = 1) -> None:
    """Vectorized Loop-Blinn curve triangle rasterization into `cov` (FM4 Xenos vfont PS
    0x82215f00 / 0x822166c8: inside where (u*u - v) * sign <= 0)."""
    if not len(pts_c):
        return
    from dsfforza import _accel

    if _accel.dash_curves_raster(cov, pts_c, uv_c, sign=sign):
        return
    ch, cw = cov.shape
    ax, ay = pts_c[:, 0, 0], pts_c[:, 0, 1]
    bx, by = pts_c[:, 1, 0], pts_c[:, 1, 1]
    cx, cy = pts_c[:, 2, 0], pts_c[:, 2, 1]
    d = (by - cy) * (ax - cx) + (cx - bx) * (ay - cy)
    x0 = np.maximum(np.floor(np.minimum(np.minimum(ax, bx), cx)).astype(np.int64), 0)
    y0 = np.maximum(np.floor(np.minimum(np.minimum(ay, by), cy)).astype(np.int64), 0)
    x1 = np.minimum(np.ceil(np.maximum(np.maximum(ax, bx), cx)).astype(np.int64) + 1, cw)
    y1 = np.minimum(np.ceil(np.maximum(np.maximum(ay, by), cy)).astype(np.int64) + 1, ch)
    bw = np.maximum(x1 - x0, 0)
    bh = np.maximum(y1 - y0, 0)
    valid = (np.abs(d) >= 1e-9) & (bw > 0) & (bh > 0)
    if not valid.any():
        return
    size = np.where(valid, bw * bh, 0)
    done, n, chunk = 0, len(size), 1 << 18
    while done < n:
        end = done + max(1, int(np.searchsorted(np.cumsum(size[done:], dtype=np.int64), chunk, "right")))
        sel = np.arange(done, end)[size[done:end] > 0]
        done = end
        if not len(sel):
            continue
        k = size[sel].astype(np.intp, copy=False)
        t = np.repeat(sel, k)
        local = np.arange(int(k.sum()), dtype=np.intp) - np.repeat(np.cumsum(k) - k, k)
        w = bw[t]
        ix = local % w + x0[t]
        iy = local // w + y0[t]
        gx = ix + 0.5
        gy = iy + 0.5
        dt = d[t]
        l1 = ((by[t] - cy[t]) * (gx - cx[t]) + (cx[t] - bx[t]) * (gy - cy[t])) / dt
        l2 = ((cy[t] - ay[t]) * (gx - cx[t]) + (ax[t] - cx[t]) * (gy - cy[t])) / dt
        l3 = 1 - l1 - l2
        ins = np.flatnonzero((l1 >= 0) & (l2 >= 0) & (l3 >= 0))
        if not len(ins):
            continue
        ti = t[ins]
        l1_i, l2_i, l3_i = l1[ins], l2[ins], l3[ins]
        u = l1_i * uv_c[ti, 0, 0] + l2_i * uv_c[ti, 1, 0] + l3_i * uv_c[ti, 2, 0]
        v = l1_i * uv_c[ti, 0, 1] + l2_i * uv_c[ti, 1, 1] + l3_i * uv_c[ti, 2, 1]
        hit = (u * u - v) <= 0 if sign > 0 else (u * u - v) >= 0
        if hit.any():
            h_ins = ins[hit]
            cov[iy[h_ins], ix[h_ins]] = 1.0


def rasterize_curve(cov, pts, tuv, *, sign: int = 1):
    x0, y0 = np.floor(pts.min(0)).astype(int)
    x1, y1 = np.ceil(pts.max(0)).astype(int) + 1
    x0, y0 = max(x0, 0), max(y0, 0)
    x1, y1 = min(x1, cov.shape[1]), min(y1, cov.shape[0])
    if x1 <= x0 or y1 <= y0:
        return
    gx, gy = np.meshgrid(np.arange(x0, x1) + 0.5, np.arange(y0, y1) + 0.5)
    (ax, ay), (bx, by), (cx, cy) = pts
    d = (by - cy) * (ax - cx) + (cx - bx) * (ay - cy)
    if abs(d) < 1e-9:
        return
    l1 = ((by - cy) * (gx - cx) + (cx - bx) * (gy - cy)) / d
    l2 = ((cy - ay) * (gx - cx) + (ax - cx) * (gy - cy)) / d
    l3 = 1 - l1 - l2
    inside = (l1 >= 0) & (l2 >= 0) & (l3 >= 0)
    u = l1 * tuv[0, 0] + l2 * tuv[1, 0] + l3 * tuv[2, 0]
    v = l1 * tuv[0, 1] + l2 * tuv[1, 1] + l3 * tuv[2, 1]
    # FM4 Xenos vfont PS (0x82215f00 / 0x822166c8): d = (u*u - v) * sign <= 0,
    # where sign = +1 for x > 0 triangles and -1 for x < 0 triangles (VS 0x82216220).
    f = (u * u - v) * sign
    hit = inside & (f <= 0)
    cov[y0:y1, x0:x1] = np.maximum(cov[y0:y1, x0:x1], hit.astype(np.float32))


def _tex_sample_sep(tex, u_1d, v_1d):
    """Separable bilinear sampling for axis-aligned quads: 1-D u_1d (W,), v_1d (H,) -> (H, W, C)."""
    if isinstance(tex, tuple):
        _, img, (pu, pv, su, sv) = tex
        tu = np.float32(su) * (u_1d + np.float32(pu))
        tv = np.float32(1.0) - np.float32(sv) * (v_1d + np.float32(pv))
    else:
        img = tex
        tu = u_1d
        tv = np.float32(1.0) - v_1d
    from dsfforza import _accel

    fast = _accel.dash_tex_sample_sep(img, tu, tv)
    if fast is not None:
        return fast
    h, w = img.shape[:2]
    x = np.clip(tu, np.float32(0.0), np.float32(1.0)) * np.float32(w) - np.float32(0.5)
    y = np.clip(tv, np.float32(0.0), np.float32(1.0)) * np.float32(h) - np.float32(0.5)
    xi = np.floor(x).astype(np.int32)
    yi = np.floor(y).astype(np.int32)
    fx = (x - xi).astype(np.float32)[None, :, None]
    fy = (y - yi).astype(np.float32)[:, None, None]
    x0, x1 = np.clip(xi, 0, w - 1), np.clip(xi + 1, 0, w - 1)
    y0, y1 = np.clip(yi, 0, h - 1), np.clip(yi + 1, 0, h - 1)
    uy, inv = np.unique(np.concatenate((y0, y1)), return_inverse=True)
    sub = img[uy]
    gx = np.float32(1.0) - fx
    row_h = sub[:, x0]
    row_h *= gx
    row_tmp = sub[:, x1]
    row_tmp *= fx
    row_h += row_tmp
    ny = len(y0)
    out = row_h[inv[:ny]]
    out *= np.float32(1.0) - fy
    out_tmp = row_h[inv[ny:]]
    out_tmp *= fy
    out += out_tmp
    return out


def tex_sample(tex, u, v):
    """Mesh uv (v up) -> texture; the image matrix flips v. A tuple carries the image's
    positionu/positionv (only FH1 AST_V12Zagato_12 animates them: its scrolling tach mask)."""
    if isinstance(tex, tuple):
        # fbf image matrix = scale * (uv + position): e.g. (7.5, 0.5025 = 7.5 * 0.067) on the Zagato
        _, img, (pu, pv, su, sv) = tex
        return sample_bilinear(img, su * (u + pu), 1 - sv * (v + pv))
    return sample_bilinear(tex, u, 1 - v)


def sample_bilinear(tex, u, v, clamp=True):
    """Bilinear samples of `tex` (h, w, channels) at u, v in 0..1. The four texels are
    gathered from the flat image (one take each) and weighed in place, in the same
    order and types as (t00 * (1 - fx) * (1 - fy) + t01 * fx * (1 - fy) + ...), so the
    samples are the same (tests/test_speed.py keeps that form as the reference)."""
    h, w = tex.shape[:2]
    if not clamp:  # outside 0..1: transparent (clamp-to-border)
        out = sample_bilinear(tex, u, v)
        return np.where(((u >= 0) & (u <= 1) & (v >= 0) & (v <= 1))[..., None], out, 0.0)
    from dsfforza import _accel

    fast = _accel.dash_sample_bilinear(tex, u, v)
    if fast is not None:
        return fast
    x = np.clip(u, 0, 1) * w - 0.5
    y = np.clip(v, 0, 1) * h - 0.5
    xi = np.floor(x).astype(int)
    yi = np.floor(y).astype(int)
    fx = (x - xi)[..., None]
    fy = (y - yi)[..., None]
    x0, x1 = np.clip(xi, 0, w - 1), np.clip(xi + 1, 0, w - 1)
    row0, row1 = np.clip(yi, 0, h - 1) * w, np.clip(yi + 1, 0, h - 1) * w
    flat = tex.reshape(h * w, *tex.shape[2:])
    gx, gy = 1 - fx, 1 - fy
    out = flat.take(row0 + x0, axis=0) * gx
    out *= gy
    part = flat.take(row0 + x1, axis=0) * fx
    part *= gy
    out += part
    np.multiply(flat.take(row1 + x0, axis=0), gx, out=part)
    part *= fy
    out += part
    np.multiply(flat.take(row1 + x1, axis=0), fx, out=part)
    part *= fy
    out += part
    return out


def _glyph_triangles(g):
    """Precompute glyph triangles (xy, uv, kind) once per vector font glyph.

    Confirmed-static from FM4 Xenos vfont shaders (VS 0x82216220, PS 0x82215f00 / 0x822166c8):
    each vertex stores its curve sign in the sign of x (pos.x = |x|, sign = (x > 0) - (x < 0)),
    and the pixel shader fills where d = (u*u - v) * sign <= 0.
    - kind ==  0: x > 0 straight interior triangle (all u == 0, all v >= 0 -> d <= 0 everywhere).
    - kind == +1: x > 0 convex curve triangle (u*u - v <= 0).
    - kind == -1: x < 0 concave curve/edge triangle (u*u - v >= 0); pure-exterior x < 0 AA fins
      where all three vertex d = v - u*u >= 0 are dropped (v - u*u is concave, so d >= 0 inside).
    """
    cached = getattr(g, "_tri_cache", None)
    if cached is not None:
        return cached
    V = g.verts
    tris = g.tris
    if not len(tris):
        res = (np.empty((0, 3, 2), V.dtype), np.empty((0, 3, 2), V.dtype), np.empty(0, np.int8))
        g._tri_cache = res
        return res
    tv = V[tris]  # (T, 3, 4): (x, y, u, v)
    pos = tv[:, 0, 0] > 0
    us, vs = tv[:, :, 2], tv[:, :, 3]
    # For x < 0 (sign = -1), d = v - u*u is concave: if all 3 vertices have d >= 0, no interior pixel has d < 0.
    neg_keep = (~pos) & ((vs - us * us) < 0).any(axis=1)
    keep = pos | neg_keep
    if not keep.any():
        res = (np.empty((0, 3, 2), V.dtype), np.empty((0, 3, 2), V.dtype), np.empty(0, np.int8))
        g._tri_cache = res
        return res
    ktv = tv[keep]
    kpos = pos[keep]
    xy = np.empty((len(ktv), 3, 2), dtype=V.dtype)
    xy[..., 0] = np.abs(ktv[..., 0])
    xy[..., 1] = ktv[..., 1]
    uvs = np.ascontiguousarray(ktv[..., 2:4])
    ku, kv = ktv[..., 2], ktv[..., 3]
    solid = kpos & (ku == 0).all(axis=1) & (kv >= 0).all(axis=1)
    kind = np.where(solid, 0, np.where(kpos, 1, -1)).astype(np.int8)
    res = (xy, uvs, kind)
    g._tri_cache = res
    return res


def _text_geometry(scale: float, ox: float, oy: float, dash: Dash, m, text, o, v, only=None):
    """Return (tris_px (M,3,2), uvs (M,3,2), curved (M,)) for a text element, or None if empty."""
    p = o.props
    font = dash.assets.font(p["font"])
    if font is None or not text:
        return None
    size = v.get("size", p["size"])
    tracking = v.get("tracking", p["tracking"])
    halign = int(v.get("horzalign", p["halign"]))
    valign = int(v.get("vertalign", p["valign"]))
    # Confirmed-static from FM4 VFont vtable 0x820058dc and Font::MeasureChar 0x823555bc..0x82355820:
    # header[0] = space advance / em (vt[+0x20]), header[1] = nominal em height (14.0, vt[+0x1c/+0x4c]),
    # missing-glyph fallback advance = 10.0 / header[1] (10.0 at 0x82000e9c).
    hdr = getattr(font, "header", None)
    if hdr is not None and len(hdr) >= 13:
        space_adv = float(hdr[0])
        missing_adv = 10.0 / float(hdr[1]) if hdr[1] > 0 else space_adv
        # Confirmed-static from FM4 ComputeAlignOffset (0x8234c890..0x8234c980) + VFont::DrawGlyph (0x82339e90):
        # vt[+0x3c] = header[9] (hhea_ascender), vt[+0x40] = header[10] (hhea_descender),
        # vt[+0x48] = header[12] (units_per_em). Baseline offset in Y-up Anark coordinates:
        # valign 0 (top) = -asc, 1 (middle) = -0.5 * (asc + desc), 2 (bottom) = -desc.
        em = float(hdr[12]) if hdr[12] > 0 else float(getattr(font, "em", 0.0))
        if em <= 0:
            em = 2048.0  # production loader fallback (formats/anark.py:load_font)
        asc = float(hdr[9]) / em
        desc = float(hdr[10]) / em
    else:
        space_adv = missing_adv = asc = desc = 0.0
    glyphs = [font.glyphs.get(ord(c)) for c in text]
    adv = [
        space_adv * size if c in (" ", "\xa0") else (g.advance * size if g is not None else missing_adv * size)
        for c, g in zip(text, glyphs, strict=True)
    ]
    width = sum(adv) + tracking * max(0, len(text) - 1)
    x = {0: 0.0, 1: -width / 2, 2: -width}.get(halign, 0.0)
    y = {0: -asc * size, 1: -0.5 * (asc + desc) * size, 2: -desc * size}.get(valign, -0.5 * (asc + desc) * size)
    xy_parts, uv_parts, cv_parts = [], [], []
    for n, (ch, g, a) in enumerate(zip(text, glyphs, adv, strict=True)):
        if g is not None and ch not in (" ", "\xa0") and (only is None or n in only):  # space holds a box, not drawn
            rxy, ruvs, rcv = _glyph_triangles(g)
            if len(rxy):
                # Keep V's native dtype (float32 from anark) so x + vx * size matches scalar NumPy 2 rounding.
                xy = np.empty_like(rxy)
                xy[..., 0] = x + rxy[..., 0] * size
                xy[..., 1] = y + rxy[..., 1] * size
                xy_parts.append(xy)
                uv_parts.append(ruvs)
                cv_parts.append(rcv)
        x += a + tracking
    if not xy_parts:
        return None
    xy_all = xy_parts[0] if len(xy_parts) == 1 else np.concatenate(xy_parts, axis=0)
    uv_all = uv_parts[0] if len(uv_parts) == 1 else np.concatenate(uv_parts, axis=0)
    cv_all = cv_parts[0] if len(cv_parts) == 1 else np.concatenate(cv_parts, axis=0)
    n_verts = xy_all.shape[0] * 3
    xy1 = np.empty((n_verts, 4), dtype=np.float64)
    xy1[:, :2] = xy_all.reshape(n_verts, 2)
    xy1[:, 2] = 0.0
    xy1[:, 3] = 1.0
    wpts = xy1 @ m
    tris_px = np.empty((n_verts, 2), dtype=np.float64)
    tris_px[:, 0] = (wpts[:, 0] + PRES_W / 2) * scale - ox
    tris_px[:, 1] = (PRES_H / 2 - wpts[:, 1]) * scale - oy
    return tris_px.reshape(-1, 3, 2), uv_all, cv_all


def draw_text(canvas: Canvas, dash: Dash, m, tcol, op, text, o, v, only=None):
    """A text element; with `only`, just the characters at those indices (laid out as
    the whole text)."""
    geom = _text_geometry(canvas.scale, canvas.ox, canvas.oy, dash, m, text, o, v, only)
    if geom is None:
        return
    tris_px, uvs, curved = geom
    canvas.triangles(tris_px, uvs, tcol[:3], tcol[3] * op, curved)


def _draw_list(cv: Canvas, dash: Dash, items: list, only=None, *, once_keys: set | None = None, item_keys=None) -> None:
    if once_keys and item_keys is not None:
        for d, dk in zip(items, item_keys, strict=True):
            if d[0] == "quad":
                if dk is not None and dk in once_keys:
                    cv._draw_quad(d[1], d[2], d[3], d[4])
                else:
                    cv.quad(d[1], d[2], d[3], d[4])
            elif d[0] == "mesh":
                cv.mesh(d[1], d[2], d[3], d[4], d[5])
            else:
                _, m, tcol, op, text, o, v, i, _ = d
                draw_text(cv, dash, m, tcol, op, text, o, v, (only or {}).get(i))
        return
    for d in items:
        if d[0] == "quad":
            cv.quad(d[1], d[2], d[3], d[4])
        elif d[0] == "mesh":
            cv.mesh(d[1], d[2], d[3], d[4], d[5])
        else:
            _, m, tcol, op, text, o, v, i, _ = d
            draw_text(cv, dash, m, tcol, op, text, o, v, (only or {}).get(i))


def _drawable_key(d):
    """Hashable identity of a quad/mesh drawable's rendered pixels (for static-prefix sharing)."""
    kind = d[0]
    if kind == "quad":
        _, m, colour, op, tex, _, elem, _ = d
        img = tex[1] if isinstance(tex, tuple) else tex
        xf = tex[2] if isinstance(tex, tuple) else None
        return ("quad", elem, m.tobytes(), tuple(float(c) for c in colour), float(op), id(img), xf)
    if kind == "mesh":
        _, m, colour, op, tex, mesh, elem, _ = d
        img = tex[1] if isinstance(tex, tuple) else tex
        xf = tex[2] if isinstance(tex, tuple) else None
        return ("mesh", elem, m.tobytes(), tuple(float(c) for c in colour), float(op), id(img), xf, id(mesh))
    return None  # text: rare in RPM loop, treat as dynamic


def _drawable_bbox(cv: Canvas, d) -> tuple[int, int, int, int] | None:
    """Pixel bounding box (x0, x1, y0, y1) of a drawable on `cv`, or None if outside."""
    kind = d[0]
    if kind == "quad":
        box = cv._quad_box(d[1])
        return None if box is None else (box[0], box[1], box[2], box[3])
    if kind == "mesh":
        mesh = d[5]
        V, tris = mesh["verts"], mesh["tris"]
        if not tris or not V:
            return None
        v_arr = mesh.get("_verts_arr")
        if v_arr is None:
            v_arr = np.asarray(V, dtype=np.float64)
            mesh["_verts_arr"] = v_arr
        xyz1 = np.empty((len(v_arr), 4), dtype=np.float64)
        xyz1[:, :3] = v_arr[:, :3]
        xyz1[:, 3] = 1.0
        wpts = xyz1 @ d[1]
        px = (wpts[:, 0] + PRES_W / 2) * cv.scale - cv.ox
        py = (PRES_H / 2 - wpts[:, 1]) * cv.scale - cv.oy
        x0 = max(int(math.floor(float(px.min()))), 0)
        y0 = max(int(math.floor(float(py.min()))), 0)
        x1 = min(int(math.ceil(float(px.max()))) + 1, cv.W)
        y1 = min(int(math.ceil(float(py.max()))) + 1, cv.H)
        return None if (x1 <= x0 or y1 <= y0) else (x0, x1, y0, y1)
    return (0, cv.W, 0, cv.H)


def _dynamic_span_and_box(cv: Canvas, frames: list[list], keys: list[list]):
    """Longest common static prefix and suffix, plus union pixel bbox of all dynamic drawables."""
    min_len = min(len(k) for k in keys)
    prefix = 0
    while prefix < min_len:
        k0 = keys[0][prefix]
        if k0 is None or any(k[prefix] != k0 for k in keys[1:]):
            break
        prefix += 1
    suffix = 0
    max_suf = min_len - prefix
    while suffix < max_suf:
        k0 = keys[0][-1 - suffix]
        if k0 is None or any(k[-1 - suffix] != k0 for k in keys[1:]):
            break
        suffix += 1
    dx0, dx1, dy0, dy1 = cv.W, 0, cv.H, 0
    same_len = all(len(k) == len(keys[0]) for k in keys[1:])
    static_mid = set()
    if same_len:
        end0 = len(keys[0]) - suffix
        for j in range(prefix, end0):
            kj = keys[0][j]
            if kj is not None and all(k[j] == kj for k in keys[1:]):
                static_mid.add(j)
    for fr in frames:
        end = len(fr) - suffix
        for j in range(prefix, end):
            if j in static_mid:
                continue
            box = _drawable_bbox(cv, fr[j])
            if box is None:
                continue
            bx0, bx1, by0, by1 = box
            dx0 = min(dx0, bx0)
            dx1 = max(dx1, bx1)
            dy0 = min(dy0, by0)
            dy1 = max(dy1, by1)
            if dx0 == 0 and dx1 == cv.W and dy0 == 0 and dy1 == cv.H:
                return prefix, suffix, (0, cv.W, 0, cv.H)
    dirty = (dx0, dx1, dy0, dy1) if (dx1 > dx0 and dy1 > dy0) else None
    return prefix, suffix, dirty


def iter_frame_diffs_rgb(dash: Dash, frames: list[list], width: int = 1280, view=None, *, edram: bool = False):
    """Yield frame 0 as (None, full_u8) and subsequent frames as (dirty_box, crop_u8)
    at ss=1, where `dirty_box` is (x0, x1, y0, y1) covering every dynamic drawable between
    the common static prefix and common static suffix (all pixels outside `dirty_box` are
    bit-exact identical to frame 0). Consecutive identical dynamic slices yield the same
    crop reference; if no dynamic drawable hits the viewport, subsequent frames yield
    (None, None)."""
    if not frames:
        return
    keys = [[_drawable_key(d) for d in fr] for fr in frames]
    cache = getattr(dash, "quad_cache", None)
    sq = bool(getattr(dash, "is_fm4", False))
    base_cv = Canvas(width, 1, view, cache, track_alpha=False, square_mesh_alpha=sq)
    prefix, suffix, dirty = _dynamic_span_and_box(base_cv, frames, keys)
    # Quads appearing only once across the sweep (e.g. rotating tach needles/fans) draw directly
    # without allocating or polluting QuadCache.
    key_counts: dict = {}
    for ks in keys:
        for dk in ks[prefix:]:
            if dk is not None:
                key_counts[dk] = key_counts.get(dk, 0) + 1
    once_keys = {dk for dk, cnt in key_counts.items() if cnt == 1}
    if prefix:
        _draw_list(base_cv, dash, frames[0][:prefix])
    prefix_crop = (
        base_cv.rgb[dirty[2] : dirty[3], dirty[0] : dirty[1]].copy() if (dirty is not None and prefix) else None
    )
    base_rows = base_cv.rows
    if prefix < len(frames[0]):
        _draw_list(base_cv, dash, frames[0][prefix:], once_keys=once_keys, item_keys=keys[0][prefix:])
    base_img = np.zeros((base_cv.H, base_cv.W, 3), np.uint8)
    r0, r1 = min(base_cv.rows[0], base_cv.H), min(base_cv.rows[1], base_cv.H)
    if r1 > r0:
        _rgb_to_u8(base_cv.rgb[r0:r1], base_img[r0:r1], srgb=not edram)
    yield None, base_img
    if len(frames) == 1:
        return
    if dirty is None:
        for _ in frames[1:]:
            yield None, None
        return
    dx0, dx1, dy0, dy1 = dirty
    cv = Canvas(width, 1, view, cache, track_alpha=False, buf_rect=dirty, square_mesh_alpha=sq)
    prev_mid = tuple(keys[0][prefix : len(keys[0]) - suffix])
    prev_crop: np.ndarray | None = base_img[dy0:dy1, dx0:dx1]
    for fr, ks in zip(frames[1:], keys[1:], strict=True):
        mid_key = tuple(ks[prefix : len(ks) - suffix])
        if prev_crop is not None and None not in mid_key and mid_key == prev_mid:
            yield dirty, prev_crop
            continue
        if prefix_crop is not None:
            cv.rgb[:] = prefix_crop
            cv.rows = base_rows
        else:
            cv.rgb.fill(0.0)
            cv.rows = (cv.H, 0)
        if prefix < len(fr):
            _draw_list(cv, dash, fr[prefix:], once_keys=once_keys, item_keys=ks[prefix:])
        crop = _rgb_to_u8(cv.rgb, srgb=not edram)
        prev_mid = mid_key
        prev_crop = crop
        yield dirty, crop


def iter_frames_rgb(dash: Dash, frames: list[list], width: int = 1280, view=None, *, edram: bool = False):
    """Yield uint8 RGB arrays for each pre-filtered drawable list at ss=1.
    Drawables identical across all frames in the prefix and suffix are shared,
    and consecutive frames with identical dynamic drawables yield the same array reference
    without retaining all frames in memory at once."""
    if not frames:
        return
    it = iter_frame_diffs_rgb(dash, frames, width, view=view, edram=edram)
    _, base_img = next(it)
    yield base_img
    prev_crop = None
    prev_img = base_img
    for box, crop in it:
        if box is None or crop is None:
            yield base_img
            continue
        if crop is prev_crop:
            yield prev_img
            continue
        dx0, dx1, dy0, dy1 = box
        img = base_img.copy()
        img[dy0:dy1, dx0:dx1] = crop
        prev_crop = crop
        prev_img = img
        yield img


def _item_bbox_canvas(scale: float, ox: float, oy: float, w: int, h: int, dash: Dash, d, only=None):
    """Exact canvas pixel bbox (x0, x1, y0, y1) of any drawable (quad/mesh/text), or None."""
    kind = d[0]
    if kind == "quad":
        A, t = d[1][:2, :2], d[1][3, :2]
        corners = np.array([[-50, -50], [50, -50], [50, 50], [-50, 50]], float) @ A + t
        px = (corners[:, 0] + PRES_W / 2) * scale - ox
        py = (PRES_H / 2 - corners[:, 1]) * scale - oy
        x0 = max(int(math.floor(float(px.min()))), 0)
        y0 = max(int(math.floor(float(py.min()))), 0)
        x1 = min(int(math.ceil(float(px.max()))), w)
        y1 = min(int(math.ceil(float(py.max()))), h)
        return None if (x1 <= x0 or y1 <= y0) else (x0, x1, y0, y1)
    if kind == "mesh":
        mesh = d[5]
        V, tris = mesh["verts"], mesh["tris"]
        if not tris or not V:
            return None
        v_arr = mesh.get("_verts_arr")
        if v_arr is None:
            v_arr = np.asarray(V, dtype=np.float64)
            mesh["_verts_arr"] = v_arr
        xyz1 = np.empty((len(v_arr), 4), dtype=np.float64)
        xyz1[:, :3] = v_arr[:, :3]
        xyz1[:, 3] = 1.0
        wpts = xyz1 @ d[1]
        px = (wpts[:, 0] + PRES_W / 2) * scale - ox
        py = (PRES_H / 2 - wpts[:, 1]) * scale - oy
        x0 = max(int(math.floor(float(px.min()))), 0)
        y0 = max(int(math.floor(float(py.min()))), 0)
        x1 = min(int(math.ceil(float(px.max()))) + 1, w)
        y1 = min(int(math.ceil(float(py.max()))) + 1, h)
        return None if (x1 <= x0 or y1 <= y0) else (x0, x1, y0, y1)
    _, m, _tcol, _op, text, o, v, i, _ = d
    geom = _text_geometry(scale, ox, oy, dash, m, text, o, v, (only or {}).get(i))
    if geom is None:
        return None
    tris_px = geom[0]
    x0 = max(int(math.floor(float(tris_px[..., 0].min()))) - 1, 0)
    y0 = max(int(math.floor(float(tris_px[..., 1].min()))) - 1, 0)
    x1 = min(int(math.ceil(float(tris_px[..., 0].max()))) + 1, w)
    y1 = min(int(math.ceil(float(tris_px[..., 1].max()))) + 1, h)
    return None if (x1 <= x0 or y1 <= y0) else (x0, x1, y0, y1)


def render_cropped(
    dash: Dash,
    width: int = 1280,
    keep=None,
    only=None,
    ss: int = 2,
    view=None,
    threshold: float = 0.02,
    *,
    edram: bool = False,
):
    """Render `keep` drawables with alpha=True and return (box, crop_rgba_u8) tightly cropped
    to pixels with alpha/255 > threshold, without allocating a full-screen canvas for small glyphs."""
    vx0, vx1, vy0, vy1 = view or (0, PRES_W, 0, PRES_H)
    w_out = int(round((vx1 - vx0) * width / PRES_W))
    h_out = int(round((vy1 - vy0) * width / PRES_W))
    w_cv, h_cv = w_out * ss, h_out * ss
    items = [d for d in dash.drawables() if keep is None or keep(d[-2])]
    if not items or w_cv <= 0 or h_cv <= 0:
        return None, None
    scale = width / PRES_W * ss
    ox, oy = vx0 * scale, vy0 * scale
    ux0, ux1, uy0, uy1 = w_cv, 0, h_cv, 0
    for d in items:
        box = _item_bbox_canvas(scale, ox, oy, w_cv, h_cv, dash, d, only)
        if box is None:
            continue
        ux0, ux1 = min(ux0, box[0]), max(ux1, box[1])
        uy0, uy1 = min(uy0, box[2]), max(uy1, box[3])
    if ux1 <= ux0 or uy1 <= uy0:
        return None, None
    bx0 = (ux0 // ss) * ss
    bx1 = min(w_cv, -(-ux1 // ss) * ss)
    by0 = (uy0 // ss) * ss
    by1 = min(h_cv, -(-uy1 // ss) * ss)
    sq = bool(getattr(dash, "is_fm4", False))
    if (bx1 - bx0) * (by1 - by0) <= 4_000_000:
        cache = getattr(dash, "quad_cache", None)
        cv = Canvas(width, ss, view, cache, track_alpha=True, buf_rect=(bx0, bx1, by0, by1), square_mesh_alpha=sq)
        _draw_list(cv, dash, items, only)
        tw, th = (bx1 - bx0) // ss, (by1 - by0) // ss
        tile = np.zeros((th, tw, 4), np.uint8)
        cv._write_image(tile, alpha=True, out_offset=(bx0 // ss, by0 // ss), srgb=not edram)
        ys, xs = np.nonzero((tile[..., 3] / 255.0) > threshold)
        if not len(xs):
            return None, None
        lx0, lx1 = int(xs.min()), int(xs.max()) + 1
        ly0, ly1 = int(ys.min()), int(ys.max()) + 1
        gx0, gy0 = bx0 // ss, by0 // ss
        return (gx0 + lx0, gx0 + lx1, gy0 + ly0, gy0 + ly1), tile[ly0:ly1, lx0:lx1].copy()
    img = np.asarray(render(dash, width, keep=keep, only=only, alpha=True, ss=ss, view=view, edram=edram))
    ys, xs = np.nonzero((img[..., 3] / 255.0) > threshold)
    if not len(xs):
        return None, None
    lx0, lx1 = int(xs.min()), int(xs.max()) + 1
    ly0, ly1 = int(ys.min()), int(ys.max()) + 1
    return (lx0, lx1, ly0, ly1), img[ly0:ly1, lx0:lx1].copy()


def render(
    dash: Dash,
    width: int = 1280,
    keep=None,
    only=None,
    alpha: bool = False,
    ss: int = 2,
    view=None,
    *,
    edram: bool = False,
) -> Image.Image:
    """The scene in its current state. `keep(element index)` picks the drawables (all by
    default); `only` maps a text element to the character indices drawn; with `alpha`
    an RGBA image over a transparent background; `view` (Canvas) a part of it.
    With `edram=True`, returns raw Xenos EDRAM E = sqrt(linear); otherwise encodes
    linear_to_srgb(E^2) for DSF's sRGB DDS."""
    vx0, vx1, vy0, vy1 = view or (0, PRES_W, 0, PRES_H)
    w_out = int(round((vx1 - vx0) * width / PRES_W))
    h_out = int(round((vy1 - vy0) * width / PRES_W))
    w_cv, h_cv = w_out * ss, h_out * ss
    cache = getattr(dash, "quad_cache", None)
    sq = bool(getattr(dash, "is_fm4", False))
    items = [d for d in dash.drawables() if keep is None or keep(d[-2])]
    # Band huge canvases (> 4M supersampled pixels, e.g. 5120x2880 ss=2 = 225 MiB) into
    # <= 4M-pixel horizontal buffer strips (~48-64 MiB) using the exact same canvas coordinates.
    if w_cv * h_cv > 4_000_000 and h_out > 1:
        out = np.zeros((h_out, w_out, 4 if alpha else 3), np.uint8)
        if not items:
            return Image.fromarray(out, "RGBA") if alpha else Image.fromarray(out)
        scale = width / PRES_W * ss
        ox, oy = vx0 * scale, vy0 * scale
        item_boxes = [_item_bbox_canvas(scale, ox, oy, w_cv, h_cv, dash, d, only) for d in items]
        band_out = max(1, (4_000_000 // max(1, ss)) // max(1, w_cv))
        band_meshes: dict = {}
        band_meshes_bytes = [0]
        for oy0 in range(0, h_out, band_out):
            oy1 = min(h_out, oy0 + band_out)
            by0, by1 = oy0 * ss, oy1 * ss
            band_items = [
                d for d, b in zip(items, item_boxes, strict=True) if b is not None and b[3] > by0 and b[2] < by1
            ]
            if not band_items:
                continue
            cv = Canvas(width, ss, view, cache, track_alpha=alpha, band_y=(by0, by1), square_mesh_alpha=sq)
            cv._band_meshes = band_meshes
            cv._band_meshes_bytes = band_meshes_bytes
            _draw_list(cv, dash, band_items, only)
            cv._write_image(out, alpha=alpha, srgb=not edram)
            # Evict meshes that cannot intersect any remaining lower band.
            for mk in [k for k, (_, py_max, _) in band_meshes.items() if py_max < by1]:
                _, _, sz = band_meshes.pop(mk)
                band_meshes_bytes[0] -= sz
        return Image.fromarray(out, "RGBA") if alpha else Image.fromarray(out)
    cv = Canvas(width, ss, view, cache, track_alpha=alpha, square_mesh_alpha=sq)
    _draw_list(cv, dash, items, only)
    return cv.image(alpha, srgb=not edram)
