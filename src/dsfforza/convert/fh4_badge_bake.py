"""Clean FH4 badge reflectance and coverage. See research/fh4-badges.md."""

import struct
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any

import numpy as np

from dsfforza.convert import decals, paint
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
# Confirmed-static exterior cutout livery/badge shader (CBMP @0x794, TXMP @0xa6c).
# Kept outside SHADERS so cabin badges (fh4/sheets.py) and Forzavista keep their
# existing owners unchanged.
DIFF_CH1_EMISSIVE = "ch1diffnormglossalphaemissive"
DIFF_CH1_MULT = 524203945  # CB0[0][0] diffuse map multiplier (PS L171-173)
_BAKE_SHADERS = SHADERS | frozenset((DIFF_CH1_EMISSIVE,))

# CBMP and TXMP in the corresponding .shaderbin files. em.DIFFUSE_MAP
# selects reflection tint, distinct from the base diffuse switch em.BASE_MAP.
TINT = 1284940182  # t25 (GLOSS/LOCAL) or t26 (NORMAL/DNU/RTINT)
TINT_SCALE = 977636089  # [3].xy LOCAL, [5].xy otherwise
SECOND = 1944199385  # TWO t17.r
SECOND_SCALE = 4223801439  # TWO [5].zw
METAL = 2764571043  # TWO [1], retained by fh4_forzavista.bind
# SPMP 4004298235 -> s12, type 7 U/V = 3 (D3D clamp).
_CLAMP_NORMAL = (em.CLC, TWO, LOCAL)
_RGBA_SRGB, _BC1_SRGB, _BC4_SNORM = 29, 72, 81  # DDS_HEADER_DXT10.dxgiFormat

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
    block = {_RGBA_SRGB: 64, _BC1_SRGB: 8, _BC4_SNORM: 8}.get(fmt, em._BLOCK_BYTES.get(fmt))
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


def _active_slots(shader: str, fields: dict[int, Any]) -> Iterator[tuple[int, int | None]]:
    """Only bind samples contributing to D, F0 or coverage."""
    if shader == DIFF_CH1_EMISSIVE:
        yield from _diff_ch1_slots(fields)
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
    shader = getattr(getattr(mat, "params", None), "shader_name", None)
    if shader not in _BAKE_SHADERS:
        return ()
    fields = mat.params.parameters
    try:
        return tuple(
            path for key, _ in _active_slots(shader, fields) if (path := getattr(fields.get(key), "path", None))
        )
    except (UnsupportedBadgeError, KeyError, AttributeError):
        return ()


class _Inputs:
    def __init__(self, mat: Any, load: Loader):
        self.shader = mat.params.shader_name
        self.fields = mat.params.parameters
        if self.shader not in _BAKE_SHADERS:
            raise UnsupportedBadgeError("unknown badge shader")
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
            path = self.fields[key].path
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
        yield from _active_slots(self.shader, self.fields)

    def coverage(self) -> np.ndarray:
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


def _surface(p: _Inputs) -> tuple[np.ndarray, np.ndarray]:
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
