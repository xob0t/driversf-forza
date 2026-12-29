"""FH4 normal-only embossed steering-wheel and cabin logos (#1313 Category 1).

Decodes the four FH4 CarLightScenario interior shaders that carry embossed
manufacturer, model, trim, and parts-brand normal maps without diffuse maps
(`int_ch1_normdiffuseopacity`, `w_int_ch1_normdiffuseopacity`,
`int_ch1diffnormglossalpha`, `int_ch1_dualsurface_diffuse`), unpacks vertex
`TANGENT0` (DXGI 24 `R10G10B10A2_UNORM`) with exact handedness conversion into
DSF space, and packs synchronized sRGB `DXT5` diffuse/coverage and linear
`DXT5_NM` normal sheets for `FORZA_CockpitEmboss_LOD1` (`0xF024A081`).

See research/fh4-badges.md ("FORZA_CockpitEmboss_LOD1 shader ABI" and
"Category 1 wiring").
"""

from __future__ import annotations

import math
import struct
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from dsfforza.convert import decal_shaders as fx
from dsfforza.convert import fh4_badge_bake as bake
from dsfforza.convert import fh4_calipers as cal
from dsfforza.convert import fh4_emblems as em
from dsfforza.convert import fh4_ext_badges as ext
from dsfforza.convert import paint
from dsfforza.formats import carbin, dds

# Technique names carry "badge" so forza_materials.classify_cockpit routes
# them as (TEXTURED, INTERIOR) on cabin sections without extra flat swatches,
# while decals.plan_cockpit claims them exclusively via sub.emboss.
EMBOSS_CUTOUT = "cockpit_badge_emboss.fh4"
EMBOSS_OPAQUE = "cockpit_badge_emboss_opaque.fh4"
EMBOSS_MATERIALS = frozenset((EMBOSS_CUTOUT, EMBOSS_OPAQUE))

NORM_OPACITY = "int_ch1_normdiffuseopacity"
W_NORM_OPACITY = "w_int_ch1_normdiffuseopacity"
DIFF_NORM_GLOSS = "int_ch1diffnormglossalpha"
DUAL_SURFACE = "int_ch1_dualsurface_diffuse"
SHADERS = frozenset((NORM_OPACITY, W_NORM_OPACITY, DIFF_NORM_GLOSS, DUAL_SURFACE))

# Confirmed-static CBMP / TXMP hashes from Shaders.zip CarLightScenario.pc.pso.
DIFFUSE_COLOR = 4111874494  # [0] *normdiffuseopacity, [1] diffnormglossalpha
METAL_COLOUR_A = 2395847380  # [1] int_ch1_normdiffuseopacity
W_METAL_COLOUR_A = 2475239088  # [1] w_int_ch1_normdiffuseopacity
METAL_MULTIPLIER = 1559741323  # [2] *normdiffuseopacity
DIELECTRIC_F0 = 707099360  # [3] *normdiffuseopacity
GLOSS_F0_LOW = 2434032491  # [2] diffnormglossalpha
REFL_TINT = 237580586  # [3] diffnormglossalpha, [2] dualsurface
GLOSS_F0_MULT = 530277512  # [4] diffnormglossalpha
DUAL_DIFFUSE_A = 1525282501  # [0] dualsurface
DUAL_DIFFUSE_B = 1472405926  # [1] dualsurface
DUAL_F0_MULT = 1535809763  # [3] dualsurface
DUAL_F0_HIGH = 1141578547  # [4] dualsurface

OPACITY_TILING = 1334899531
NORMAL_TILING = 2485952580
GLOSS_MASK_TILING = 1711498804
REFL_TINT_TILING = 977636089
LOCAL_AO_TILING = 1737689294
NORMAL_SCALE = 4005214566

USE_DIFFUSE_NORM = 94634471  # [7].x *normdiffuseopacity
USE_DIFFUSE_ALT = 83425786  # [9].x diffnormglossalpha / dualsurface
IS_METAL = 2560295535  # [7].y *normdiffuseopacity
USE_NORMAL_MAP = 1430086685  # [7].z / [9].y
USE_REFL_TINT_MAP = 259058124  # [9].z diffnormglossalpha / dualsurface
USE_F0_LERP = 1898331831  # [9].w diffnormglossalpha / dualsurface
USE_LOCAL_AO = 3900104140  # [8].x / [10].z
USE_OPACITY = 2797540840  # [8].y / [8].z / [11].x

OPACITY_MAP = 1770825295  # T5[16].r
GLOSS_MASK_MAP = 2837404023  # T7[18].r
LOCAL_AO_MAP = 4101427739  # T8[19].r (diffnormglossalpha)
NORMAL_MAP = 4192733069  # T7[18] / T8[19] / T9[20]
REFL_TINT_MAP = 1284940182  # T9[20] / T10[21]

# Data-derived FH4 emblem library allowlist (759-car census, #1313).
EMBLEM_PREFIXES = (
    "game:/media/cars/_library/textures/mfr/swatches/",
    "game:/media/cars/_library/textures/mfr_model/swatches/",
    "game:/media/cars/_library/textures/mfr_trimlevel/swatches/",
    "game:/media/cars/_library/textures/mfr_partsbrands/swatches/",
    "game:/media/cars/_library/textures/amw_badges/swatches/",
    "game:/media/cars/_library/textures/mfr_emblems/swatches/",
)

# DXGI formats observed across the 759-car FH4 census.
_DXGI_RGBA8_UNORM = 28
_DXGI_RGBA8_SRGB = 29
_DXGI_BC1_UNORM = 71
_DXGI_BC1_SRGB = 72
_DXGI_BC4_UNORM = 80
_DXGI_BC4_SNORM = 81
_DXGI_BC5_UNORM = 83
_DXGI_BC5_SNORM = 84
_DXGI_BC7_UNORM = 98
_DXGI_BC7_SRGB = 99
_DXGI_R10G10B10A2_UNORM = 24
_SRGB_FMTS = frozenset((_DXGI_RGBA8_SRGB, _DXGI_BC1_SRGB, _DXGI_BC7_SRGB))
_BLOCK_BYTES = {
    _DXGI_RGBA8_UNORM: 64,
    _DXGI_RGBA8_SRGB: 64,
    _DXGI_BC1_UNORM: 8,
    _DXGI_BC1_SRGB: 8,
    _DXGI_BC4_UNORM: 8,
    _DXGI_BC4_SNORM: 8,
    _DXGI_BC5_UNORM: 16,
    _DXGI_BC5_SNORM: 16,
    _DXGI_BC7_UNORM: 16,
    _DXGI_BC7_SRGB: 16,
}

# ForzaTech Modelbin vertex layout element byte widths (matches fh4/mesh.py).
_ELEMENT_BYTES = {6: 12, 10: 8, 13: 8, 24: 4, 28: 4, 35: 4, 37: 4}
_SIZE = 2048

type Loader = Callable[[str], bytes | None]


class UnsupportedEmbossError(ValueError):
    """A required emboss shader input, normal map, or tangent stream is invalid."""


@dataclass(frozen=True)
class EmbossBake:
    """Baked mip-zero diffuse/coverage + DXT5_NM normal tiles for one FH4 material."""

    diff_rgba: np.ndarray  # (H, W, 4) uint8 sRGB RGB + linear coverage A
    nrm_nm: np.ndarray  # (H, W, 4) uint8 linear DXT5_NM (R=0, G=ny, B=0, A=nx)
    tiling: tuple[float, float]
    spec: fx.EmbossSpec
    is_cutout: bool


@dataclass(frozen=True)
class EmbossRoute:
    """Packed kind-1 coordinates, DSF-handed tangents, and shader spec for one draw."""

    uv: np.ndarray  # (3*T, 2) float64 in [0, 1] for packed emboss sheets
    tangents: np.ndarray  # (3*T, 4) float32 (T_c.x, T_c.y, T_c.z, h_dsf) in Forza carbin space
    spec: fx.EmbossSpec
    is_cutout: bool


@dataclass(frozen=True)
class CabinEmbossPlan:
    """Synchronized sRGB diffuse and linear DXT5_NM sheets for one FH4 car."""

    diff_dds: bytes
    nrm_dds: bytes
    size: tuple[int, int]
    routes: dict[int, EmbossRoute] = field(default_factory=dict)


@dataclass(frozen=True)
class EmbossSubData:
    """Metadata attached to an embossed kind-1 SubSection (preserved across copy/cull/decimate)."""

    plan: CabinEmbossPlan
    spec: fx.EmbossSpec
    tangents: np.ndarray  # (N_sub, 4) float32 (T_c.x, T_c.y, T_c.z, h_dsf)
    base: int  # vertex offset in the section's lod0_vertices pool


def is_emblem_path(path: str | None) -> bool:
    """True when `path` points into Forza's dedicated embossed-emblem folders (excl. bmw_stitch_*)."""
    if not isinstance(path, str) or not path:
        return False
    norm = path.replace("\\", "/").casefold()
    if norm.rsplit("/", 1)[-1].startswith("bmw_stitch_"):
        return False
    if norm.startswith(EMBLEM_PREFIXES):
        return True
    return "/textures/mfr/swatches/" in norm and not norm.startswith("game:/media/cars/_library/")


def is_candidate(mat: Any) -> bool:
    """True for an untextured-diffuse Category 1 emboss candidate material."""
    if getattr(mat, "primary_paint", False):
        return False
    params = getattr(mat, "params", None)
    shader = getattr(params, "shader_name", None)
    if shader not in SHADERS:
        return False
    fields = getattr(params, "parameters", None)
    if not isinstance(fields, dict):
        return False
    diff_switch = USE_DIFFUSE_NORM if shader in (NORM_OPACITY, W_NORM_OPACITY) else USE_DIFFUSE_ALT
    if getattr(fields.get(diff_switch), "value", None) is not False:
        return False
    return is_emblem_path(getattr(fields.get(NORMAL_MAP), "path", None))


def _decode_snorm_channel(blocks: np.ndarray, height: int, width: int, rows: int, cols: int) -> np.ndarray:
    """Decode one 8-byte-per-block BC4_SNORM channel to float64 in [-1.0, +1.0]."""
    a = np.maximum(-127.0, ((blocks >> 0) & 255).astype(np.int8).astype(np.float64))
    b = np.maximum(-127.0, ((blocks >> 8) & 255).astype(np.int8).astype(np.float64))
    palette = [a, b]
    for i in range(1, 7):
        high = ((7 - i) * a + i * b) / 7.0
        low = ((5 - i) * a + i * b) / 5.0 if i < 5 else (-127.0 if i == 5 else 127.0)
        palette.append(np.where(a > b, high, low))
    selectors = (blocks[:, None] >> (16 + np.arange(16, dtype=np.uint64) * 3)) & 7
    pixels = np.take_along_axis(np.stack(palette, axis=1), selectors.astype(np.intp), axis=1)
    pixels = pixels.reshape(rows, cols, 4, 4).transpose(0, 2, 1, 3).reshape(rows * 4, cols * 4)
    return pixels[:height, :width] / 127.0


def decode_bc5_snorm(data: bytes) -> tuple[np.ndarray, np.ndarray]:
    """Decode DXGI_FORMAT_BC5_SNORM (84) into linear float64 `(r, g)` planes in [-1.0, +1.0]."""
    height, width = struct.unpack_from("<II", data, 12)
    rows, cols = (height + 3) // 4, (width + 3) // 4
    pairs = np.frombuffer(data, dtype="<u8", count=rows * cols * 2, offset=em.BLOCK_START).reshape(rows * cols, 2)
    return (
        _decode_snorm_channel(pairs[:, 0], height, width, rows, cols),
        _decode_snorm_channel(pairs[:, 1], height, width, rows, cols),
    )


def _decode_linear_rgba(data: bytes | None) -> tuple[np.ndarray, int]:
    """Decode a DX10 DDS swatchbin into hardware-linear float64 RGBA `(H, W, 4)`."""
    if not data:
        raise UnsupportedEmbossError("missing texture")
    if len(data) < em.BLOCK_START or data[:4] != b"DDS " or data[84:88] != b"DX10":
        raise UnsupportedEmbossError("invalid DDS")
    fmt = struct.unpack_from("<I", data, dds.DDS_HEADER_SIZE)[0]
    h, w = struct.unpack_from("<II", data, 12)
    block = _BLOCK_BYTES.get(fmt)
    if block is None:
        raise UnsupportedEmbossError(f"unsupported DXGI {fmt}")
    if not w or not h or w % 4 or h % 4 or len(data) < em.BLOCK_START + (w // 4) * (h // 4) * block:
        raise UnsupportedEmbossError("invalid DDS dimensions or payload")
    if fmt == _DXGI_BC4_SNORM:
        out = np.zeros((h, w, 4), dtype=np.float64)
        out[..., 0] = bake.signed_red(data)
        out[..., 3] = 1.0
        return out, fmt
    if fmt == _DXGI_BC5_SNORM:
        out = np.zeros((h, w, 4), dtype=np.float64)
        out[..., 0], out[..., 1] = decode_bc5_snorm(data)
        out[..., 3] = 1.0
        return out, fmt
    if fmt in (_DXGI_RGBA8_UNORM, _DXGI_RGBA8_SRGB):
        raw = np.frombuffer(data, np.uint8, w * h * 4, em.BLOCK_START).reshape(h, w, 4)
    else:
        decoded = cal._decode_dds_rgba(data)
        if decoded is None:
            raise UnsupportedEmbossError(f"undecodable DXGI {fmt}")
        raw = decoded[0]
    out = np.empty((h, w, 4), dtype=np.float64)
    if fmt in _SRGB_FMTS:
        out[..., :3] = em._SRGB_TO_LINEAR[raw[..., :3]]
    else:
        out[..., :3] = raw[..., :3] / 255.0
    out[..., 3] = raw[..., 3] / 255.0
    if fmt == _DXGI_BC4_UNORM:
        out[..., 1:3] = 0.0
        out[..., 3] = 1.0
    elif fmt == _DXGI_BC5_UNORM:
        out[..., 2] = 0.0
        out[..., 3] = 1.0
    return out, fmt


def _flag(fields: dict[int, Any], key: int) -> bool:
    val = fields[key].value
    if not isinstance(val, bool):
        raise UnsupportedEmbossError(f"invalid bool param {key}")
    return val


def _scalar(fields: dict[int, Any], key: int) -> float:
    val = fields[key].value
    if isinstance(val, bool) or not isinstance(val, (int, float, np.integer, np.floating)):
        raise UnsupportedEmbossError(f"invalid scalar param {key}")
    out = float(val)
    if not math.isfinite(out):
        raise UnsupportedEmbossError(f"non-finite scalar param {key}")
    return out


def _rgb(fields: dict[int, Any], key: int) -> np.ndarray:
    vec = np.asarray(fields[key].value[:3], dtype=np.float64)
    if vec.shape != (3,) or not np.isfinite(vec).all():
        raise UnsupportedEmbossError(f"invalid colour param {key}")
    return vec


def _tiling(fields: dict[int, Any], key: int) -> tuple[float, float]:
    val = fields[key].value
    if np.shape(val) != (2,):
        raise UnsupportedEmbossError(f"invalid tiling param {key}")
    u, v = float(val[0]), float(val[1])
    if not (math.isfinite(u) and math.isfinite(v)) or u <= 0.0 or v <= 0.0:
        raise UnsupportedEmbossError(f"non-positive tiling param {key}")
    return (u, v)


class _EmbossInputs:
    """Validated active parameters and linear mip-zero planes for one Category 1 material."""

    def __init__(self, mat: Any, load: Loader) -> None:
        self.shader = mat.params.shader_name
        self.fields = mat.params.parameters
        if self.shader not in SHADERS:
            raise UnsupportedEmbossError(f"unsupported shader {self.shader}")
        self.use_normal = _flag(self.fields, USE_NORMAL_MAP)
        self.use_local_ao = _flag(self.fields, USE_LOCAL_AO)
        self.use_opacity = _flag(self.fields, USE_OPACITY)
        raw_scale = _scalar(self.fields, NORMAL_SCALE)
        self.normal_scale = raw_scale if self.use_normal else 0.0
        if self.normal_scale == 0.0 and not self.use_opacity and not self.use_local_ao:
            raise UnsupportedEmbossError("no active relief, opacity, or local AO")

        self.textures: dict[int, tuple[np.ndarray, int]] = {}
        self.shape = (1, 1)
        self.tiling: tuple[float, float] | None = None
        for key, scale_key in self._active_slots():
            t = _tiling(self.fields, scale_key)
            if self.tiling is not None and t != self.tiling:
                raise UnsupportedEmbossError("mismatched active tilings")
            self.tiling = t
            path = getattr(self.fields.get(key), "path", None)
            rgba, fmt = _decode_linear_rgba(load(path) if path else None)
            self.textures[key] = rgba, fmt
            self.shape = (max(self.shape[0], rgba.shape[0]), max(self.shape[1], rgba.shape[1]))

        if self.normal_scale != 0.0:
            nrm, _ = self.textures[NORMAL_MAP]
            nx_u8 = np.rint(np.clip(nrm[..., 0], 0.0, 1.0) * 255.0).astype(np.int32)
            ny_u8 = np.rint(np.clip(nrm[..., 1], 0.0, 1.0) * 255.0).astype(np.int32)
            if int(max(np.abs(nx_u8 - 128).max(), np.abs(ny_u8 - 128).max())) == 0:
                raise UnsupportedEmbossError("flat normal map")

    def _active_slots(self) -> Iterable[tuple[int, int]]:
        need_normal_tex = self.normal_scale != 0.0 or (self.use_local_ao and self.shader != DIFF_NORM_GLOSS)
        if need_normal_tex:
            yield NORMAL_MAP, NORMAL_TILING
        if self.use_opacity:
            yield OPACITY_MAP, OPACITY_TILING
        if self.shader == DIFF_NORM_GLOSS:
            if _flag(self.fields, USE_REFL_TINT_MAP):
                yield REFL_TINT_MAP, REFL_TINT_TILING
            if _flag(self.fields, USE_F0_LERP):
                yield GLOSS_MASK_MAP, GLOSS_MASK_TILING
            if self.use_local_ao:
                yield LOCAL_AO_MAP, LOCAL_AO_TILING
        elif self.shader == DUAL_SURFACE:
            yield GLOSS_MASK_MAP, GLOSS_MASK_TILING
            if _flag(self.fields, USE_REFL_TINT_MAP):
                yield REFL_TINT_MAP, REFL_TINT_TILING

    def sample(self, key: int, channels: slice) -> np.ndarray:
        rgba, _ = self.textures[key]
        return bake._sample(rgba[..., channels], self.shape, clamp=False)


def _surface_df(inp: _EmbossInputs) -> tuple[np.ndarray, np.ndarray]:
    """Evaluate exact CarLightScenario.pc.pso clean `(D, F0)` in linear RGB."""
    f = inp.fields
    if inp.shader in (NORM_OPACITY, W_NORM_OPACITY):
        if _flag(f, IS_METAL):
            metal_a = _rgb(f, W_METAL_COLOUR_A if inp.shader == W_NORM_OPACITY else METAL_COLOUR_A)
            return np.zeros(3, dtype=np.float64), metal_a * _rgb(f, METAL_MULTIPLIER)
        return _rgb(f, DIFFUSE_COLOR), _rgb(f, DIELECTRIC_F0)
    if inp.shader == DIFF_NORM_GLOSS:
        d = _rgb(f, DIFFUSE_COLOR)
        tint = inp.sample(REFL_TINT_MAP, slice(0, 3)) if REFL_TINT_MAP in inp.textures else _rgb(f, REFL_TINT)
        high = tint * _rgb(f, GLOSS_F0_MULT)
        if _flag(f, USE_F0_LERP):
            w = inp.sample(GLOSS_MASK_MAP, slice(0, 1))
            low = _rgb(f, GLOSS_F0_LOW)
            return d, low + w * (high - low)
        return d, high
    # int_ch1_dualsurface_diffuse (PS L126-171)
    w = inp.sample(GLOSS_MASK_MAP, slice(0, 1))
    d0, d1 = _rgb(f, DUAL_DIFFUSE_A), _rgb(f, DUAL_DIFFUSE_B)
    d = d0 + w * (d1 - d0)
    tint = inp.sample(REFL_TINT_MAP, slice(0, 3)) if REFL_TINT_MAP in inp.textures else _rgb(f, REFL_TINT)
    base_f0 = tint * _rgb(f, DUAL_F0_MULT)
    if _flag(f, USE_F0_LERP):
        f0 = base_f0 + w * (_rgb(f, DUAL_F0_HIGH) - base_f0)
    else:
        f0 = base_f0
    return d, f0


def bake_emboss(mat: Any, load: Loader) -> EmbossBake:
    """Bake one Category 1 material into sRGB diffuse+coverage and linear DXT5_NM tiles."""
    try:
        inp = _EmbossInputs(mat, load)
        d, f0 = _surface_df(inp)
        local_ao: np.ndarray | float = 1.0
        if inp.use_local_ao:
            if inp.shader == DIFF_NORM_GLOSS:
                local_ao = np.clip(inp.sample(LOCAL_AO_MAP, slice(0, 1)), 0.0, 1.0)
            else:
                local_ao = np.clip(inp.sample(NORMAL_MAP, slice(3, 4)), 0.0, 1.0)
        alpha = np.clip(inp.sample(OPACITY_MAP, slice(0, 1)), 0.0, 1.0) if inp.use_opacity else np.ones((*inp.shape, 1))
        if inp.normal_scale != 0.0:
            nrm_rg = np.clip(inp.sample(NORMAL_MAP, slice(0, 2)), 0.0, 1.0)
        else:
            nrm_rg = np.full((*inp.shape, 2), 128.0 / 255.0, dtype=np.float64)
    except UnsupportedEmbossError:
        raise
    except (KeyError, AttributeError, IndexError, TypeError, ValueError, OSError, EOFError, struct.error) as exc:
        raise UnsupportedEmbossError("missing or malformed emboss input") from exc

    # Clean normal-incidence linear reflectance R = D * (1 - F0) + F0 (matching
    # fh4_badge_bake bias=0.0 and fh4_forzavista.reflectance), modulated by
    # authored local AO only when 3900104140=True.
    reflectance = np.clip((d * (1.0 - f0) + f0) * local_ao, 0.0, 1.0)
    diff_rgba = np.empty((*inp.shape, 4), dtype=np.uint8)
    diff_rgba[..., :3] = np.rint(255.0 * paint.encode_srgb(reflectance))
    diff_rgba[..., 3:] = np.rint(255.0 * alpha)

    # Linear DXT5_NM packing for FORZA_CockpitEmboss_LOD1: A = nx, G = ny, R = B = 0.
    nrm_nm = np.zeros((*inp.shape, 4), dtype=np.uint8)
    nrm_nm[..., 3] = np.rint(255.0 * nrm_rg[..., 0])
    nrm_nm[..., 1] = np.rint(255.0 * nrm_rg[..., 1])

    is_cutout = bool(inp.use_opacity and np.any(diff_rgba[..., 3] != 255))
    spec = fx.EmbossSpec(clip=0.5 if is_cutout else -1.0, normal_scale=inp.normal_scale)
    return EmbossBake(diff_rgba, nrm_nm, inp.tiling or (1.0, 1.0), spec, is_cutout)


def _read_tangent_raw(model: Any, mesh: Any, start: int, count: int) -> np.ndarray | None:
    """Read raw uint32 `TANGENT0` (DXGI 24) words for vertices `[start : start + count]`."""
    layouts = getattr(model, "vertex_layouts", None)
    if layouts is None:
        return None
    elements = layouts[mesh.vertex_layout_id].elements
    t_desc = elements.get("TANGENT0")
    if t_desc is None or t_desc.format != _DXGI_R10G10B10A2_UNORM:
        return None
    offsets = [0] * mesh.vertex_buffer_indices_length
    for name, desc in elements.items():
        slot = desc.input_slot
        if name == "TANGENT0":
            binding = mesh.vertex_buffer_indices[slot]
            buf = model.vertex_buffers[binding.id]
            offset = binding.offset + (start + mesh.base_vertex_location) * buf.stride + offsets[slot]
            if offset < 0 or offset + max(count - 1, 0) * buf.stride + 4 > len(buf.stream):
                return None
            return np.ndarray((count,), "<u4", buf.stream, offset, (buf.stride,)).copy()
        width = _ELEMENT_BYTES.get(desc.format)
        if width is None:
            return None
        offsets[slot] += width
    return None


def decode_tangents(model: Any, mesh: Any, start: int, count: int, indices: np.ndarray) -> np.ndarray | None:
    """Unpack FH4 `TANGENT0` (DXGI 24) into Forza carbin space `(T_c.xyz, h_dsf)` per index.

    Follows `int_ch1_normdiffuseopacityCarLightScenario.pc.vso` L360-368:
      T_f = normalize(v2.xyz * 2 - 1),  h_f = v2.w * 2 - 1
    Transforms T_f by `model.transform` and `bone.transform` (matching `fh4/mesh.py`),
    applies `fh4/mesh.py`'s M_1 = diag(+1, +1, -1) into Forza carbin space, and records
    the DSF-space handedness `h_dsf = -sign(det(local) * det(bone)) * sign(h_f)` so that
    DSF's Placement M_2 = diag(-1, +1, -1) yields exact `M B_f = cross(N_dsf, T_dsf) * h_dsf`.
    """
    if not len(indices):
        return None
    # Active vertex morphing perturbs normals without morphing tangents; fail closed if active.
    if getattr(mesh, "morph_weights_count", 0) > 0 and getattr(model, "weights", None):
        return None
    raw = _read_tangent_raw(model, mesh, start, count)
    if raw is None:
        return None
    tx = (raw & 0x3FF).astype(np.float64) / 1023.0 * 2.0 - 1.0
    ty = ((raw >> 10) & 0x3FF).astype(np.float64) / 1023.0 * 2.0 - 1.0
    tz = ((raw >> 20) & 0x3FF).astype(np.float64) / 1023.0 * 2.0 - 1.0
    a2 = ((raw >> 30) & 0x3).astype(np.float64)
    h_f = np.where(a2 >= 2.0, 1.0, -1.0)
    t_vec = np.column_stack((tx, ty, tz))

    local = np.asarray(model.transform, dtype=np.float64)
    bone = np.asarray(model.skeleton.bones[mesh.bone_index].transform, dtype=np.float64)
    det_lb = float(np.linalg.det(local[:3, :3])) * float(np.linalg.det(bone[:3, :3]))
    if not math.isfinite(det_lb) or abs(det_lb) < 1e-12:
        return None
    for mat in (local, bone):
        res = np.zeros_like(t_vec)
        for k in range(3):
            res += t_vec[:, k, None] * mat[k, :3]
        t_vec = res

    used = np.unique(indices)
    lengths = np.linalg.norm(t_vec[used], axis=1)
    if not np.isfinite(lengths).all() or (lengths <= 1e-8).any():
        return None
    full_lengths = np.linalg.norm(t_vec, axis=1, keepdims=True)
    t_vec = t_vec / np.where(full_lengths > 1e-8, full_lengths, 1.0)
    # fh4/mesh.py M_1 = diag(+1, +1, -1) into Forza carbin space; total M = M_2 M_1 has det = -1.
    t_vec[:, 2] *= -1.0
    h_dsf = h_f * (-1.0 if det_lb >= 0.0 else 1.0)
    return np.column_stack((t_vec[indices], h_dsf[indices])).astype(np.float32)


def _draw_uv(model: Any, mesh: Any, tiling: tuple[float, float], start: int, count: int, indices: np.ndarray):
    """Unflip Blender V, apply shader tiling, and integer-center each triangle under LinearWrap."""
    if hasattr(model, "vertex_layouts") and "TEXCOORD0" not in model.vertex_layouts[mesh.vertex_layout_id].elements:
        return None
    uv = np.asarray(model.uvs[0][start : start + count], dtype=np.float64)[indices].reshape(-1, 3, 2)
    uv[..., 1] = 1.0 - uv[..., 1]
    uv *= tiling
    if not np.isfinite(uv).all():
        return None
    # All four Category 1 shaders sample through S1[1] (g_samplerLinearWrap).
    uv -= np.floor((uv.min(axis=1) + uv.max(axis=1)) / 2.0)[:, None, :]
    return uv.reshape(-1, 2)


def _encode_srgb_dds(rgba: np.ndarray) -> bytes:
    h, w = rgba.shape[:2]
    data = bytearray(dds.dds_file(np.ascontiguousarray(rgba), w, h, fourcc=b"DXT5"))
    # DDS_HEADER.dwCaps bit 15 enables D3DSAMP_SRGBTEXTURE (Driver.exe 0xbc017e -> 0xbc3b2c).
    struct.pack_into("<I", data, 108, struct.unpack_from("<I", data, 108)[0] | 0x8000)
    return bytes(data)


def _encode_linear_nm_dds(nrm_nm: np.ndarray) -> bytes:
    h, w = nrm_nm.shape[:2]
    data = bytearray(dds.dds_file(np.ascontiguousarray(nrm_nm), w, h, fourcc=b"DXT5"))
    # Keep dwCaps bit 15 clear for linear DXT5_NM sampling.
    struct.pack_into("<I", data, 108, struct.unpack_from("<I", data, 108)[0] & ~0x8000)
    return bytes(data)


def _downsample_pair(diff_rgba: np.ndarray, nrm_nm: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    h, w = diff_rgba.shape[:2]
    d_bytes, nw, nh = dds.downsample(diff_rgba.tobytes(), w, h)
    n_bytes, _, _ = dds.downsample(nrm_nm.tobytes(), w, h)
    d_out = np.frombuffer(d_bytes, np.uint8).reshape(nh, nw, 4)
    n_out = np.frombuffer(n_bytes, np.uint8).reshape(nh, nw, 4).copy()
    n_out[..., 0] = 0
    n_out[..., 2] = 0
    return d_out, n_out


@dataclass
class _EmbossGroup:
    tile: EmbossBake
    draws: list[tuple[Any, np.ndarray, np.ndarray, fx.EmbossSpec, bool]] = field(default_factory=list)
    lo_px: np.ndarray | None = None
    hi_px: np.ndarray | None = None

    def add(self, mesh: Any, uv: np.ndarray, tangents: np.ndarray, spec: fx.EmbossSpec, *, is_cutout: bool) -> None:
        px = uv * self.tile.diff_rgba.shape[1::-1]
        lo, hi = px.min(axis=0), px.max(axis=0)
        self.draws.append((mesh, uv, tangents, spec, is_cutout))
        if self.lo_px is None or self.hi_px is None:
            self.lo_px = lo.copy()
            self.hi_px = hi.copy()
        else:
            self.lo_px = np.minimum(self.lo_px, lo)
            self.hi_px = np.maximum(self.hi_px, hi)

    def bounds(self) -> tuple[np.ndarray, tuple[int, int]]:
        return ext._bounds(self.lo_px, self.hi_px)


def _group_emboss_items(
    items: list[tuple[Any, EmbossBake, np.ndarray, np.ndarray]],
) -> list[_EmbossGroup]:
    buckets: dict[tuple[tuple[int, int], bytes, bytes], list[_EmbossGroup]] = {}
    for mesh, tile, uv, tangents in items:
        key = (tile.diff_rgba.shape[:2], tile.diff_rgba.tobytes(), tile.nrm_nm.tobytes())
        px = uv * tile.diff_rgba.shape[1::-1]
        lo_px, hi_px = px.min(axis=0), px.max(axis=0)
        _, (dw, dh) = ext._bounds(lo_px, hi_px)
        draw_area = dw * dh
        best: _EmbossGroup | None = None
        best_extra = draw_area + 1
        for grp in buckets.setdefault(key, []):
            _, (cw, ch) = grp.bounds()
            _, (mw, mh) = ext._bounds(np.minimum(grp.lo_px, lo_px), np.maximum(grp.hi_px, hi_px))
            if mw > _SIZE or mh > _SIZE:
                continue
            extra = mw * mh - cw * ch
            if extra <= draw_area and extra < best_extra:
                best = grp
                best_extra = extra
        if best is None:
            best = _EmbossGroup(tile)
            buckets[key].append(best)
        best.add(mesh, uv, tangents, tile.spec, is_cutout=tile.is_cutout)
    return [grp for bucket in buckets.values() for grp in bucket]


def _pack_emboss_items(
    items: list[tuple[Any, EmbossBake, np.ndarray, np.ndarray]],
) -> CabinEmbossPlan | None:
    """Pack synchronized diffuse + normal cells into a minimal power-of-two pair <= 2048^2."""
    groups = _group_emboss_items(items)
    while groups:
        bounds = [grp.bounds() for grp in groups]
        cells = [size for _, size in bounds]
        if packed := ext._pack_minimal(cells):
            (w, h), positions = packed
            diff_atlas = np.zeros((h, w, 4), dtype=np.uint8)
            nrm_atlas = np.zeros((h, w, 4), dtype=np.uint8)
            nrm_atlas[..., 1] = 128
            nrm_atlas[..., 3] = 128
            routes: dict[int, EmbossRoute] = {}
            for grp, ((u, v), (cw, ch)), (x, y) in zip(groups, bounds, positions, strict=True):
                src_h, src_w = grp.tile.diff_rgba.shape[:2]
                rows = np.arange(v, v + ch)[:, None] % src_h
                cols = np.arange(u, u + cw) % src_w
                diff_atlas[y : y + ch, x : x + cw] = grp.tile.diff_rgba[rows, cols]
                nrm_atlas[y : y + ch, x : x + cw] = grp.tile.nrm_nm[rows, cols]
                for mesh, uv, tangents, spec, is_cutout in grp.draws:
                    packed_uv = (uv * (src_w, src_h) + (x - u, y - v)) / (w, h)
                    routes[id(mesh)] = EmbossRoute(packed_uv, tangents, spec, is_cutout)
            return CabinEmbossPlan(
                diff_dds=_encode_srgb_dds(diff_atlas),
                nrm_dds=_encode_linear_nm_dds(nrm_atlas),
                size=(w, h),
                routes=routes,
            )
        i = max(range(len(groups)), key=lambda k: (max(cells[k]) > _SIZE, math.prod(cells[k])))
        grp = groups[i]
        if grp.tile.diff_rgba.shape[:2] == (1, 1):
            groups.pop(i)
            continue
        d_down, n_down = _downsample_pair(grp.tile.diff_rgba, grp.tile.nrm_nm)
        down_tile = EmbossBake(d_down, n_down, grp.tile.tiling, grp.tile.spec, grp.tile.is_cutout)
        new_grp = _EmbossGroup(down_tile)
        for mesh, uv, tangents, spec, is_cutout in grp.draws:
            new_grp.add(mesh, uv, tangents, spec, is_cutout=is_cutout)
        groups[i] = new_grp
    return None


def plan_cabin_emboss(draws: Iterable[tuple[Any, Any, Any]], load: Loader) -> CabinEmbossPlan | None:
    """Validate, bake, and pack all eligible FH4 cabin/steering-wheel emboss draws."""
    from dsfforza.convert.fh4.mesh import decode

    items: list[tuple[Any, EmbossBake, np.ndarray, np.ndarray]] = []
    baked: dict[int, EmbossBake | None] = {}
    for model, mesh, mat in draws:
        mid = id(mat)
        if mid not in baked:
            try:
                baked[mid] = bake_emboss(mat, load)
            except UnsupportedEmbossError:
                baked[mid] = None
        tile = baked[mid]
        if tile is None:
            continue
        try:
            xyz, _, start, indices = decode(model, mesh)
        except (AttributeError, IndexError, KeyError, TypeError, ValueError):
            continue
        if not len(indices):
            continue
        tangents = decode_tangents(model, mesh, start, len(xyz), indices)
        if tangents is None:
            continue
        uv = _draw_uv(model, mesh, tile.tiling, start, len(xyz), indices)
        if uv is None:
            continue
        items.append((mesh, tile, uv, tangents))
    return _pack_emboss_items(items)


def attach_pool_tangents(sections: Iterable[carbin.Section], rake_pose: tuple[float, float, float] | None) -> None:
    """Attach Forza-carbin-space tangents `(T_c.xyz, h_dsf)` onto `sec.lod0_vertices.quaternions`.

    Runs after `_apply_rake_pitch` has finished replacing `lod0_vertices` pools so
    `cull_sections` and `decimate_section` preserve tangents automatically.
    """
    c = s = None
    if rake_pose is not None and abs(rake_pose[2]) > 1e-6:
        c, s = math.cos(rake_pose[2]), math.sin(rake_pose[2])
    for sec in sections:
        emboss_subs = [sub for sub in sec.subsections if sub.lod == 0 and getattr(sub, "emboss", None) is not None]
        if not emboss_subs:
            continue
        pool = sec.lod0_vertices
        if not pool or not isinstance(pool, carbin._VertexPool):
            continue
        quats = np.zeros((len(pool), 4), dtype=np.float32)
        quats[:, 3] = 1.0
        for sub in emboss_subs:
            emb: EmbossSubData = sub.emboss
            end = emb.base + len(emb.tangents)
            if emb.base < 0 or end > len(quats):
                continue
            t_arr = emb.tangents.copy()
            if c is not None and s is not None:
                ty = t_arr[:, 1].copy()
                tz = t_arr[:, 2].copy()
                t_arr[:, 1] = ty * c + tz * s
                t_arr[:, 2] = -ty * s + tz * c
            quats[emb.base : end] = t_arr
        pool.quaternions = quats
