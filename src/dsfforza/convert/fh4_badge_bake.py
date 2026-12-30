"""Clean FH4 badge reflectance and coverage. See research/fh4-badges.md."""

import math
import struct
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any

import numpy as np

from dsfforza.convert import decals, fh4_paint, paint
from dsfforza.convert import fh4_calipers as cal
from dsfforza.convert import fh4_emblems as em
from dsfforza.formats import dds

GLOSS = "badge_ch1difgloss"
NORMAL = "badge_ch1difnormglossao"
DNU = "dnu_badge_ch1difnormglossao"
RTINT = "badge_ch1difnormglossao_rtint"
LOCAL = "badge_metal_ch1normalglossopacitylocalao"
SIMPLE = "badge_simplemetal"
TWO = "badge_clc_2metaldiffuselerpch1"
SHADERS = frozenset((GLOSS, NORMAL, DNU, RTINT, LOCAL, SIMPLE, TWO, em.CLC))
# Confirmed-static exterior cutout livery/badge/banner shaders (CarLightScenario.pc.pso).
# Kept outside SHADERS so cabin badges (fh4/sheets.py) and Forzavista keep their
# existing owners unchanged.
DIFF_CH1_EMISSIVE = "ch1diffnormglossalphaemissive"
DIFF_CH1_MULT = 524203945  # CB0[0][0] diffuse map multiplier (PS L171-173)
CARPAINT = "carpaint_standard"
CARPAINT_FLAKE = "carpaint_standard_flakeglossmask"
CARPAINT_LIVERYLERP = "carpaint_liverylerp"
BANNER = "car_windsheildbanner"
BANNER_LIVERY = "car_windsheildbanner_livery"
LIVERY_CARPAINT_SHADERS = frozenset((CARPAINT, CARPAINT_FLAKE))
BANNER_SHADERS = frozenset((BANNER, BANNER_LIVERY))
LIVERY_SHADERS = LIVERY_CARPAINT_SHADERS | frozenset((CARPAINT_LIVERYLERP,)) | BANNER_SHADERS
_BAKE_SHADERS = SHADERS | frozenset((DIFF_CH1_EMISSIVE,)) | LIVERY_SHADERS

# Confirmed-static CBMP and TXMP hashes for livery and windshield banner shaders
# (research/fh4-paint.md, CarLightScenario.pc.pso).
PAINT_DIFFUSE_TEX_SWITCH = fh4_paint.CARPAINT_DIFFUSE_TEX_SWITCH  # 1902750849 CB0[0][14].w
PAINT_DIFFUSE_TEX = fh4_paint.CARPAINT_DIFFUSE_TEX  # 3165326196 T8[17] / T7[17]
PAINT_UNIQUE_COL_SWITCH = 3789039613  # CB0[0][15].x UniqueBaseColorSwitchBool
PAINT_METALLIC_MAP_SWITCH = 4030612271  # CB0[0][15].w MetallicMapSwitch
PAINT_DIFFUSE_SCALE = em.PAINT_SCALE  # 1948413061 CB0[0][9].x / [8].x DiffuseScale
PAINT_METALLIC_WEIGHT = 2263846833  # CB0[0][10].y / [8].w metallic weight w_m
PAINT_METALLIC_F0 = fh4_paint.CARPAINT_METALLIC_F0  # 2752865311 CB0[0][3] / [2] flake F0
PAINT_ALPHA_SWITCH = em.PAINT_OPACITY  # 3780761211 CB0[0][16].x CH1AlphaSwitchBool
PAINT_BASE_COLOUR = 3234539552  # CB0[0][2] / [0] PaintColorColorParam
BANNER_DIFFUSE_SWITCH = 94634471  # car_windsheildbanner(_livery) diffuse texture switch
BANNER_DIFFUSE_COLOUR = 1472405926  # car_windsheildbanner(_livery) solid diffuse colour
BANNER_F0 = 2475239088  # car_windsheildbanner(_livery) F0 vector
_CLEARCOAT_F0 = np.full(3, 0.04)  # carpaint_* normal-incidence clearcoat Fresnel F_cc = 0.04
# carpaint_standard_flakeglossmask PS coverage ramp: saturate((a - 0.2) * 7.501876).
_FLAKE_ALPHA_MIN = 0.2
_FLAKE_ALPHA_GAIN = 7.501876

# CBMP and TXMP in the corresponding .shaderbin files. em.DIFFUSE_MAP
# selects reflection tint, distinct from the base diffuse switch em.BASE_MAP.
TINT = 1284940182  # t25 (GLOSS/LOCAL) or t26 (NORMAL/DNU/RTINT)
TINT_SCALE = 977636089  # [3].xy LOCAL, [5].xy otherwise
SECOND = 1944199385  # TWO t17.r
SECOND_SCALE = 4223801439  # TWO [5].zw
METAL = 2764571043  # TWO [1], retained by fh4_forzavista.bind
# SPMP 4004298235 -> s12, type 7 U/V = 3 (D3D clamp).
_CLAMP_NORMAL = (em.CLC, TWO, LOCAL)
_RGBA_SRGB, _BC1_UNORM, _BC1_SRGB, _BC4_SNORM = 29, 71, 72, 81  # DDS_HEADER_DXT10.dxgiFormat

type Loader = Callable[[str], bytes | None]


class UnsupportedBadgeError(ValueError):
    """A required shader input or mapping cannot be represented."""


@dataclass(frozen=True)
class BadgeBake:
    rgba: np.ndarray
    tiling: tuple[float, float]
    is_cutout: bool
    clamp_alpha: bool


def signed_red(data: bytes) -> np.ndarray:
    """DXGI_FORMAT_BC4_SNORM, D3D block palette and 3-bit selectors."""
    height, width = struct.unpack_from("<II", data, 12)
    rows, cols = (height + 3) // 4, (width + 3) // 4
    blocks = np.frombuffer(data, dtype="<u8", count=rows * cols, offset=em.BLOCK_START)
    a, b = (np.maximum(-127, ((blocks >> shift) & 255).astype(np.int8).astype(np.float64)) for shift in (0, 8))
    palette = [a, b]
    for i in range(1, 7):
        high = ((7 - i) * a + i * b) / 7
        low = ((5 - i) * a + i * b) / 5 if i < 5 else (-127 if i == 5 else 127)
        palette.append(np.where(a > b, high, low))
    selectors = (blocks[:, None] >> (16 + np.arange(16, dtype=np.uint64) * 3)) & 7
    pixels = np.take_along_axis(np.stack(palette, axis=1), selectors.astype(np.intp), axis=1)
    pixels = pixels.reshape(rows, cols, 4, 4).transpose(0, 2, 1, 3).reshape(rows * 4, cols * 4)
    return pixels[:height, :width] / 127


def _decode(data: bytes | None) -> tuple[np.ndarray, int]:
    if not data:
        raise UnsupportedBadgeError("missing texture")
    if len(data) < em.BLOCK_START or data[:4] != b"DDS " or data[84:88] != b"DX10":
        raise UnsupportedBadgeError("invalid DDS")
    fmt = struct.unpack_from("<I", data, dds.DDS_HEADER_SIZE)[0]
    h, w = struct.unpack_from("<II", data, 12)
    block = {_RGBA_SRGB: 64, _BC1_UNORM: 8, _BC1_SRGB: 8, _BC4_SNORM: 8}.get(fmt, em._BLOCK_BYTES.get(fmt))
    if block is None:
        raise UnsupportedBadgeError(f"unsupported DXGI {fmt}")
    if not w or not h or w % 4 or h % 4 or len(data) < em.BLOCK_START + w * h // 16 * block:
        raise UnsupportedBadgeError("invalid DDS dimensions or payload")
    if fmt == _BC4_SNORM:
        # D3D fills missing GBA with (0,0,1). Keep signed red for gloss.
        rgba = np.zeros((h, w, 4))
        rgba[..., 0] = signed_red(data)
        rgba[..., 3] = 1
        return rgba, fmt
    if fmt == _RGBA_SRGB:
        # Same bytes as RGBA8_UNORM. Preserve the transfer function for sample().
        rgba = np.frombuffer(data, np.uint8, w * h * 4, em.BLOCK_START).reshape(h, w, 4)
        return rgba, fmt
    decoded = cal._decode_dds_rgba(data)
    if decoded is None:
        raise UnsupportedBadgeError("undecodable DDS")
    rgba = decoded[0]
    if fmt in (em.BC4, em.BC5):
        # D3D fills missing channels with (0,0,0,1). Pillow expands L to grey.
        rgba = rgba.copy()
        rgba[..., 1 if fmt == em.BC4 else 2 : 3] = 0
        rgba[..., 3] = 255
    return rgba, fmt


def _sample(values: np.ndarray, shape: tuple[int, int], *, clamp: bool) -> np.ndarray:
    """Linear taps at mip-zero texel centres, after sRGB decoding."""
    mode = "clip" if clamp else "wrap"
    for axis, size in enumerate(shape):
        n = values.shape[axis]
        if size != n:
            coord = (np.arange(size) + 0.5) * (n / size) - 0.5
            i = np.floor(coord).astype(int)
            t = (coord - i).reshape((-1, 1, 1) if axis == 0 else (1, -1, 1))
            lo = values.take(i, axis=axis, mode=mode)
            values = lo + (values.take(i + 1, axis=axis, mode=mode) - lo) * t
    return values


def _flag(fields: dict[int, Any], key: int) -> bool:
    value = fields[key].value
    if not isinstance(value, bool):
        raise UnsupportedBadgeError("invalid switch")
    return value


def _scalar(fields: dict[int, Any], key: int, *, default: float | None = None) -> float:
    if key not in fields:
        if default is not None:
            return default
        raise UnsupportedBadgeError("missing scalar")
    val = fields[key].value
    if isinstance(val, (bool, np.bool_)) or not isinstance(val, (int, float, np.integer, np.floating)):
        raise UnsupportedBadgeError("invalid scalar")
    num = float(val)
    if not math.isfinite(num) or num < 0.0:
        raise UnsupportedBadgeError("invalid scalar")
    return num


def _slot_path(mat: Any, fields: dict[int, Any], key: int) -> str | None:
    if key == PAINT_DIFFUSE_TEX:
        override = getattr(mat, "mfr_livery_t17", None)
        if isinstance(override, str) and override:
            return override
    return getattr(fields.get(key), "path", None)


def _is_black_emission(fields: dict[int, Any]) -> bool:
    path = getattr(fields.get(em.EMISSION_MAP), "path", None)
    if not isinstance(path, str) or not path:
        return False
    norm = path.replace("\\", "/").casefold()
    return PurePosixPath(norm).match("globaltextures/swatches/flatcolor_maskonechnblack_*.swatchbin")


def _diff_ch1_slots(fields: dict[int, Any]) -> Iterator[tuple[int, int | None]]:
    if not _flag(fields, em.USE_OPACITY):
        raise UnsupportedBadgeError("opacity disabled")
    if _flag(fields, em.OVERLAY):
        raise UnsupportedBadgeError("unsupported overlay")
    if _flag(fields, em.DIFFUSE_MAP):
        raise UnsupportedBadgeError("unsupported diffuse reflection tint map")
    if not _is_black_emission(fields):
        raise UnsupportedBadgeError("emissive ch1 material")
    if _flag(fields, em.BASE_MAP):
        yield em.BADGE_DIFFUSE_MAP, em.BADGE_DIFFUSE_TILING
    if _flag(fields, em.LERP):
        yield em.GLOSS, em.BADGE_GLOSS_TILING
    yield em.OPACITY, em.TILING


def _livery_slots(mat: Any, shader: str, fields: dict[int, Any]) -> Iterator[tuple[int, int | None]]:
    if shader in LIVERY_CARPAINT_SHADERS:
        if not _flag(fields, PAINT_DIFFUSE_TEX_SWITCH):
            raise UnsupportedBadgeError("carpaint diffuse texture disabled")
        if _flag(fields, PAINT_UNIQUE_COL_SWITCH):
            raise UnsupportedBadgeError("carpaint unique base colour enabled")
        if _flag(fields, PAINT_METALLIC_MAP_SWITCH):
            raise UnsupportedBadgeError("carpaint metallic map enabled")
        _flag(fields, PAINT_ALPHA_SWITCH)
        if fh4_paint.is_placeholder_t17(_slot_path(mat, fields, PAINT_DIFFUSE_TEX)):
            raise UnsupportedBadgeError("placeholder carpaint t17")
        yield PAINT_DIFFUSE_TEX, None
        return
    if shader == CARPAINT_LIVERYLERP:
        if not _flag(fields, PAINT_DIFFUSE_TEX_SWITCH):
            raise UnsupportedBadgeError("liverylerp diffuse texture disabled")
        _flag(fields, PAINT_ALPHA_SWITCH)
        if fh4_paint.is_placeholder_t17(_slot_path(mat, fields, PAINT_DIFFUSE_TEX)):
            raise UnsupportedBadgeError("placeholder liverylerp t17")
        yield PAINT_DIFFUSE_TEX, None
        return
    if shader in BANNER_SHADERS:
        use_tex = _flag(fields, BANNER_DIFFUSE_SWITCH)
        use_alpha = _flag(fields, PAINT_ALPHA_SWITCH)
        if use_tex or use_alpha:
            if fh4_paint.is_placeholder_t17(_slot_path(mat, fields, PAINT_DIFFUSE_TEX)):
                raise UnsupportedBadgeError("placeholder banner t17")
            yield PAINT_DIFFUSE_TEX, None


def _active_slots(shader: str, fields: dict[int, Any], *, mat: Any = None) -> Iterator[tuple[int, int | None]]:
    """Only bind samples contributing to D, F0 or coverage."""
    if shader == DIFF_CH1_EMISSIVE:
        yield from _diff_ch1_slots(fields)
        return
    if shader in LIVERY_SHADERS:
        yield from _livery_slots(mat, shader, fields)
        return
    if shader in (em.CLC, TWO):
        mapped = _flag(fields, em.CLC_DIFFUSE_MAP)
        if mapped:
            yield em.BADGE_DIFFUSE_MAP, None
        if shader == TWO or (not mapped and _flag(fields, em.CLC_LERP)):
            yield em.CLC_MASK, em.CLC_MASK_TILING
        if shader == TWO:
            yield SECOND, SECOND_SCALE
    elif shader != SIMPLE:
        mapped = shader != LOCAL and _flag(fields, em.BASE_MAP)
        if mapped:
            yield em.BADGE_DIFFUSE_MAP, em.BADGE_DIFFUSE_TILING
        tinted = _flag(fields, em.DIFFUSE_MAP)
        if tinted and (shader != RTINT or _flag(fields, em.LERP)):
            yield TINT, TINT_SCALE
        if not mapped and (shader == RTINT or _flag(fields, em.LERP)) and not (shader == LOCAL and tinted):
            yield em.GLOSS, em.BADGE_GLOSS_TILING
    if _flag(fields, em.CLC_OPACITY if shader in (em.CLC, TWO) else em.USE_OPACITY):
        yield (em.OPACITY, em.TILING) if shader == GLOSS else (em.BADGE_NORMAL_MAP, em.BADGE_NORMAL_TILING)


def active_paths(mat: Any) -> tuple[str, ...]:
    """Paths bound to the active texture slots of a badge shader, or () if invalid."""
    shader, fields = fh4_paint.effective_livery_params(mat)
    if shader not in _BAKE_SHADERS or fields is None:
        return ()
    try:
        return tuple(
            path for key, _ in _active_slots(shader, fields, mat=mat) if (path := _slot_path(mat, fields, key))
        )
    except (UnsupportedBadgeError, KeyError, AttributeError):
        return ()


class _Inputs:
    def __init__(self, mat: Any, load: Loader):
        self.mat = mat
        shader, fields = fh4_paint.effective_livery_params(mat)
        if shader not in _BAKE_SHADERS or fields is None:
            raise UnsupportedBadgeError("unknown badge shader")
        self.shader = shader
        self.fields = fields
        self.textures = {}
        self.shape = (1, 1)
        self.tiling = None
        for key, scale in self.slots():
            tiling = self.fields[scale].value if scale is not None else (1, 1)
            if np.shape(tiling) != (2,) or not np.isfinite(tiling).all() or min(tiling) <= 0:
                raise UnsupportedBadgeError("invalid tiling")
            if self.tiling is not None and tuple(tiling) != self.tiling:
                raise UnsupportedBadgeError("different active tilings")
            self.tiling = tuple(tiling)
            path = _slot_path(mat, self.fields, key)
            rgba, fmt = _decode(load(path) if path else None)
            self.textures[key] = rgba, fmt
            self.shape = tuple(map(max, self.shape, rgba.shape[:2]))

    def flag(self, key: int) -> bool:
        return _flag(self.fields, key)

    def rgb(self, key: int) -> np.ndarray:
        v = np.asarray(self.fields[key].value[:3], dtype=float)
        if v.shape != (3,) or not np.isfinite(v).all():
            raise UnsupportedBadgeError("invalid vector")
        return v

    def opt_rgb(self, key: int) -> np.ndarray | None:
        field = self.fields.get(key)
        val = getattr(field, "value", None)
        if val is None or len(val) < 3:
            return None
        v = np.asarray(val[:3], dtype=float)
        if v.shape != (3,) or not np.isfinite(v).all():
            return None
        return v

    def sample(self, key: int, channel: str = "rgb") -> np.ndarray:
        rgba, fmt = self.textures[key]
        if fmt == _BC4_SNORM:
            values = rgba[..., 3:] if channel == "a" else rgba[..., : 1 if channel == "r" else 3]
        elif channel == "a":
            values = rgba[..., 3:4] / 255.0
        else:
            raw = rgba[..., : 1 if channel == "r" else 3]
            values = em._SRGB_TO_LINEAR[raw] if fmt in (em.BC7_SRGB, _RGBA_SRGB, _BC1_SRGB) else raw / 255.0
        return _sample(values, self.shape, clamp=key == em.BADGE_NORMAL_MAP and self.shader in _CLAMP_NORMAL)

    def slots(self) -> Iterator[tuple[int, int | None]]:
        """Only bind samples contributing to D, F0 or coverage."""
        yield from _active_slots(self.shader, self.fields, mat=self.mat)

    def coverage(self) -> np.ndarray:
        if self.shader in LIVERY_CARPAINT_SHADERS:
            if not self.flag(PAINT_ALPHA_SWITCH):
                return np.ones((1, 1, 1))
            # carpaint_standard PS L160-163 overwrites r1.w with T8[17].a when
            # CH1DiffuseTextureSwitchBool is True, ignoring UseDiffuseAlphaBool and T7[16].
            a = self.sample(PAINT_DIFFUSE_TEX, "a")
            if self.shader == CARPAINT_FLAKE:
                return np.clip((a - _FLAKE_ALPHA_MIN) * _FLAKE_ALPHA_GAIN, 0.0, 1.0)
            return np.clip((a - 0.3) * 2.5, 0.0, 1.0)
        if self.shader == CARPAINT_LIVERYLERP or self.shader in BANNER_SHADERS:
            if not self.flag(PAINT_ALPHA_SWITCH):
                return np.ones((1, 1, 1))
            return self.sample(PAINT_DIFFUSE_TEX, "a")
        if em.OPACITY in self.textures:
            return self.sample(em.OPACITY, "r")
        if em.BADGE_NORMAL_MAP not in self.textures:
            return np.ones((1, 1, 1))
        a = self.sample(em.BADGE_NORMAL_MAP, "a")
        if self.shader in (em.CLC, TWO):
            # CLC PS 768-770 and TWO PS 786-788.
            return np.clip((a - 0.3) * 2.5, 0, 1)
        return a


def _layered(p: _Inputs) -> tuple[np.ndarray, np.ndarray]:
    # CLC PS 136-149 and TWO PS 137-153. Only the single-mask
    # program derives its weight from mapped diffuse alpha.
    two = p.shader == TWO
    mapped = em.BADGE_DIFFUSE_MAP in p.textures
    if mapped:
        c = np.clip(p.sample(em.BADGE_DIFFUSE_MAP), 0.02 if two else 0, 0.75)
    else:
        c = p.rgb(em.CLC_COLOUR)
    if not two and not p.flag(em.CLC_LERP):
        return c, p.rgb(em.FIRST)
    w = p.sample(em.BADGE_DIFFUSE_MAP, "a") if mapped and not two else p.sample(em.CLC_MASK, "r")
    low = p.rgb(em.MULTIPLIER)
    f = low + w * (p.rgb(em.FIRST) - low)
    if two:
        v = p.sample(SECOND, "r")
        metal = p.rgb(METAL)
        return c * w * v, metal + v * (f - metal)
    return c * w, f


def _ch1(p: _Inputs) -> tuple[np.ndarray, np.ndarray]:
    # CH1 PS 134-154. LOCAL has no diffuse term and takes w from
    # tint alpha when mapped. RTINT changes which F0 endpoint is tinted.
    w = None
    if p.shader == LOCAL:
        d = np.zeros(3)
        if TINT in p.textures:
            w = p.sample(TINT, "a")
    elif em.BADGE_DIFFUSE_MAP in p.textures:
        d = np.clip(p.sample(em.BADGE_DIFFUSE_MAP), 0.02, 0.75)
        w = p.sample(em.BADGE_DIFFUSE_MAP, "a")
    else:
        d = p.rgb(em.BASE_COLOUR)
    if em.GLOSS in p.textures:
        w = p.sample(em.GLOSS, "r")
        if p.shader == RTINT:
            d = d * w
    high = p.rgb(em.MULTIPLIER)
    if p.shader == RTINT and not p.flag(em.LERP):
        return d, high
    tint = p.sample(TINT) if TINT in p.textures else p.rgb(em.COLOUR)
    if p.shader != RTINT:
        high = high * tint
    if not p.flag(em.LERP):
        return d, high
    low = p.rgb(em.FIRST)
    if p.shader == RTINT:
        low = low * tint
    return d, low + w * (high - low)


def _diff_ch1_emissive(p: _Inputs) -> tuple[np.ndarray, np.ndarray]:
    # ch1diffnormglossalphaemissiveCarLightScenario.pc.pso (CBMP @0x794,
    # TXMP @0xa6c, PS L166-214, L795, L855-882, L2356).
    if em.BADGE_DIFFUSE_MAP in p.textures:
        d = np.clip(p.sample(em.BADGE_DIFFUSE_MAP), 0.02, 0.75) * p.rgb(DIFF_CH1_MULT)
    else:
        d = p.rgb(em.BASE_COLOUR)
    high = p.rgb(em.COLOUR) * p.rgb(em.MULTIPLIER)
    if em.GLOSS in p.textures:
        low = p.rgb(em.FIRST)
        f0 = low + p.sample(em.GLOSS, "r") * (high - low)
    else:
        f0 = high
    return d, f0


def _carpaint_livery(p: _Inputs) -> tuple[np.ndarray, np.ndarray]:
    # Standard and flakeglossmask CarLightScenario.pc.pso: sample T8[17] into r7,
    # clamp diffuse r7 * DiffuseScale to [0, 0.75], blend metallic flake r7 * F0_m
    # by w_m, then apply clearcoat Fresnel F_cc = 0.04.
    r7 = p.sample(PAINT_DIFFUSE_TEX, "rgb")
    ds = _scalar(p.fields, PAINT_DIFFUSE_SCALE)
    d = np.clip(r7 * ds, 0.0, 0.75)
    w_m = min(_scalar(p.fields, PAINT_METALLIC_WEIGHT, default=0.0), 1.0)
    f0_m = p.opt_rgb(PAINT_METALLIC_F0) if w_m > 0.0 else None
    r_base = (1.0 - w_m) * d + w_m * (r7 * f0_m) if f0_m is not None else d
    return r_base, _CLEARCOAT_F0


def _carpaint_liverylerp(p: _Inputs) -> tuple[np.ndarray, np.ndarray]:
    # Liverylerp CarLightScenario.pc.pso (PS L138-150, L177, L211-219): lerp
    # PaintColor * DiffuseScale toward T7[17].rgb by T7[17].a (clamped to 0.75),
    # weight metallic flake PaintColor * F0_m by w_m * (1 - T7[17].a), clearcoat 0.04.
    r6_rgb = p.sample(PAINT_DIFFUSE_TEX, "rgb")
    r6_a = p.sample(PAINT_DIFFUSE_TEX, "a")
    paint_col = p.rgb(PAINT_BASE_COLOUR)
    ds = _scalar(p.fields, PAINT_DIFFUSE_SCALE)
    base = paint_col * ds
    d = np.clip(base * (1.0 - r6_a) + r6_rgb * r6_a, 0.0, 0.75)
    w_m = min(_scalar(p.fields, PAINT_METALLIC_WEIGHT, default=0.0), 1.0)
    f0_m = p.opt_rgb(PAINT_METALLIC_F0) if w_m > 0.0 else None
    if f0_m is not None:
        w_eff = w_m * (1.0 - r6_a)
        r_base = (1.0 - w_eff) * d + w_eff * (paint_col * f0_m)
    else:
        r_base = d
    return r_base, _CLEARCOAT_F0


def _windshield_banner(p: _Inputs) -> tuple[np.ndarray, np.ndarray]:
    # Windshield banner CarLightScenario.pc.pso: diffuse comes from t17 when
    # switch 94634471 is enabled, else constant 1472405926; F0 from 2475239088.
    d = p.sample(PAINT_DIFFUSE_TEX, "rgb") if p.flag(BANNER_DIFFUSE_SWITCH) else p.rgb(BANNER_DIFFUSE_COLOUR)
    return d, p.rgb(BANNER_F0)


def _surface(p: _Inputs) -> tuple[np.ndarray, np.ndarray]:
    if p.shader in LIVERY_CARPAINT_SHADERS:
        return _carpaint_livery(p)
    if p.shader == CARPAINT_LIVERYLERP:
        return _carpaint_liverylerp(p)
    if p.shader in BANNER_SHADERS:
        return _windshield_banner(p)
    if p.shader == DIFF_CH1_EMISSIVE:
        return _diff_ch1_emissive(p)
    if p.shader in (em.CLC, TWO):
        return _layered(p)
    if p.shader == SIMPLE:
        # PS 128-136. Dielectric F0 is a literal in this program.
        if p.flag(em.BADGE_METAL_SWITCH):
            return np.zeros(3), p.rgb(em.COLOUR) * p.rgb(em.MULTIPLIER)
        return p.rgb(em.BASE_COLOUR), np.full(3, 0.04)
    return _ch1(p)


def bake_badge(mat: Any, load: Loader, *, bias: float | None = None) -> BadgeBake:
    """Return straight sRGB + linear coverage, or raise UnsupportedBadgeError."""
    try:
        p = _Inputs(mat, load)
        d, f = _surface(p)
        a = p.coverage()
    except UnsupportedBadgeError:
        raise
    except (KeyError, AttributeError, IndexError, TypeError, ValueError, OSError, EOFError, struct.error) as exc:
        raise UnsupportedBadgeError("missing or malformed input") from exc
    # decal_shaders._DECAL_PS: clean trim, normal incidence, unit
    # illumination. Default uses wheel_emblem gloss bias; bias=0.0 matches
    # the zero Fresnel bias of bay and cockpit badges.
    if bias is None:
        bias = decals.spec("wheel_emblem", {}).gloss[2]
    ink = np.clip((d * (1 - f) + f - bias) / (1 - bias), 0, 1)
    rgba = np.empty((*p.shape, 4), np.uint8)
    rgba[..., :3] = np.rint(255 * paint.encode_srgb(ink))
    rgba[..., 3:] = np.rint(255 * a)
    return BadgeBake(rgba, p.tiling or (1, 1), bool(np.any(rgba[..., 3] != 255)), p.shader in _CLAMP_NORMAL)
