"""FH4 opening-panel detail in the full (mask 4) and player exterior
(mask 2) draws. See research/fh4-forzavista.md.
"""

from __future__ import annotations

import copy
import math
import struct
import zipfile
import zlib
from collections import defaultdict
from dataclasses import dataclass, field, replace
from functools import cache
from pathlib import PureWindowsPath

import numpy as np
from PIL import Image

from dsfforza.convert import fh4_badge_bake as bake
from dsfforza.convert import fh4_calipers as cal
from dsfforza.convert import fh4_emblems as em
from dsfforza.convert import paint
from dsfforza.formats import carbin, dds

SLOD = 1  # CarRenderModel11 and Mesh LOD masks, before numbered LOD0
# Rigid modelbin bones, mapped to UPVH roles (research/damage.md).
BONES = {
    "engine": ("root", 38),
    "enginebay": ("root", 38),
    "trunkbay": ("root", 38),
    "hoodliner": ("bonehood", 4),
    "trunkliner": ("bonetrunk", 5),
}
# Separate keys so a mounting foot alone never replaces a driving bay.
_LIDS = {"hoodliner": ("boneHood", "hoodmount"), "trunkliner": ("boneTrunk", "trunkmount")}
# Rigid bay and mount assemblies whose Z centroid decides front structure (37) vs chassis (38).
_BAY_ASSEMBLIES = frozenset({"engine", "enginebay", "trunkbay", "hoodmount", "trunkmount"})
# Physical conductor vs dielectric bounds confirmed across all 759 FH4 player cars
# (26,824 fixed SLOD draws; research/fh4-forzavista.md):
# - Pure bare metals have D == 0 (metal/CLC shaders) or Forza's 0.0048 black diffuse floor
#   (3,020 / 3,036 low-diffuse high-F0 draws on dielectric-capable shaders), <= 0.02.
# - Physical PBR bare conductors (Fe 0.56, Cr 0.55, Ti 0.54, Ni 0.66, Al 0.91, Ag 0.97)
#   satisfy min(F0) >= 0.50 (above all dielectrics F0 <= 0.08 and dark gunmetals).
# - DSF GLOBAL_LOD_Chrome / GLOBAL_Chassis_Chrome is achromatic (SSIC grey ramp), so
#   restrict to neutral conductors ((max - min) / max <= 0.10) to keep brass/copper/gold colored.
_PURE_METAL_DIFFUSE_MAX = 0.02
_PURE_METAL_F0_MIN = 0.50
_PURE_METAL_CHROMA_MAX = 0.10


@dataclass
class DrivingSection(carbin.SubSection):
    """Keep source ownership through split_exposed's dataclasses.replace."""

    assembly: str = field(compare=False)


@dataclass
class Draw:
    assembly: str
    positions: np.ndarray
    normals: np.ndarray
    indices: np.ndarray
    rgb: tuple[int, int, int] | None  # None without artwork uses selectable body paint or shared chrome.
    bundled_bay: bool = False
    uv: np.ndarray | None = None
    tile: np.ndarray | None = None
    repeat: bool = False
    chrome: bool = False

    @property
    def primary_paint(self):
        return self.rgb is None and self.uv is None and not self.chrome


@dataclass
class _Preserved:
    """Non-replaced driving geometry in a Forzavista modelbin kept across separate().

    Carries `positions` and `normals` so `fh4._apply_rake_pitch` pitches it in
    lockstep with `body` and `Draw` entries (#1345). When `lid_bone` is set
    (`"bonehood"` or `"bonetrunk"`), `separate()` keeps a matching subsection
    only if that driving subsection itself carries the same lid ownership,
    preventing lid-descendant geometry from ever staying on chassis `(0, 0)`.
    """

    assembly: str
    positions: np.ndarray
    normals: np.ndarray
    indices: np.ndarray
    lid_bone: str | None = None


# Spatial-hash cell (0.1 mm) and Euclidean corner tolerance (1 nm) for matching
# preserved driving triangles across float64 rake pitch in separate().
# 1 nm is ~1e6x above float64 rake rounding (~1e-15 m) and 1e3x below 1 um.
_TRI_CELL = 1e-4
_TRI_TOL = 1e-9
_CELL_OFFSETS = tuple((dx, dy, dz) for dx in (0, -1, 1) for dy in (0, -1, 1) for dz in (0, -1, 1))
_LID_OPEN_CLIPS = ("hood_open", "hood_close", "trunk_open", "trunk_close")
_LID_STOP_BONES = frozenset({"root", "<root>", "bonehood", "bonetrunk"})
_LID_BONES = frozenset({"bonehood", "bonetrunk"})


def model_assembly(model):
    if not hasattr(model, "attachment"):
        return None
    name = PureWindowsPath(model.attachment[1]).stem.lower().split("_")[0]
    return name if name in BONES else None


def without_detail(car):
    return replace(car, scene=replace(car.scene, forzavista=[]))


def bind(ns):
    """Retain the F0 vectors the Blender reader skips (ShaderParameter v3)."""
    original = ns["ShaderParameter"].deserialize

    def deserialize(self, stream):
        original(self, stream)
        if self.type == 0 and self.hash in (2475239088, 2916885314, 2764571043):
            end = stream.tell()
            self.value = struct.unpack("<4f", stream[end - 16 : end])

    ns["ShaderParameter"].deserialize = deserialize


def reflectance(diffuse, f0):
    """Normal-incidence linear energy, encoded for the DSF sRGB sampler."""
    return tuple(round(paint.linear_to_srgb(d * (1 - f) + f) * 255) for d, f in zip(diffuse[:3], f0[:3], strict=True))


# CarLightScenario.pc.pso CBMP bytes 0, 16, 32. See the shader table in the note.
_INTERIOR = {
    "int_ch2_simplenormalao_glossvar": (1472405926, 2475239088, 3222774398),
    "int_ch2_simplenormalao_glossvar_001": (1472405926, 2475239088, None),
    "int_ch2_simple_glossvar_001": (1940513503, 2916885314, None),
    "int_simplediffuse": (1472405926, 2475239088, em.COLOUR),
}


_METALS = {
    "m_ch2normglossalphaemissive",
    "int_m_ch2normglossalphaemissive",
    "int_m_ch1normglossalphaemissive",
    "int_ch2_dualmetal_rtintmap",
}


def _map_average(ns, field, *, mask=False):
    # Repeated LODs and multiple assemblies share these source textures.
    # reader() creates a new namespace per car. Retain only the linear mean.
    path = getattr(field, "path", None)
    if not path:
        return None
    averages = ns.setdefault("surface_averages", {})
    key = path.casefold(), mask
    if key not in averages:
        decode = cal._mean_mask if mask else cal._mean_texture_lin
        averages[key] = decode(ns, path, {})
    return averages[key]


def surface_swatch(ns, mat, *, driving=True):
    """Shared opaque base inputs for the driving and SLOD palettes (fh4-paint.md)."""
    shader = mat.params.shader_name
    fields = mat.params.parameters

    def value(key):
        return getattr(fields.get(key), "value", None)

    if shader in ("fabric_alcantara", "fabric_suede_custom"):
        # CB0[0][0], before the CH2 fibre, normal and view-dependent terms.
        colour = value(520862240)
        return reflectance(colour, (0, 0, 0)) if colour else None
    if shader == "ext_simplemetal":
        a, b = value(em.COLOUR), value(2475239088)
        return reflectance((0, 0, 0), np.multiply(a[:3], b[:3])) if a and b else None
    if shader not in _METALS:
        return None
    ch1 = shader == "int_m_ch1normglossalphaemissive"
    if driving and ch1 and value(em.EMISSION) is True:
        # Preserve the enabled [3] lamp colour (e.g. MX-5 turn signals).
        return None
    colour, multiplier = value(em.COLOUR), value(em.MULTIPLIER)
    if value(em.DIFFUSE_MAP if ch1 else em.CH2_DIFFUSE) is True:
        colour = _map_average(ns, fields.get(1284940182))
    if not colour or not multiplier:
        return None
    f0 = np.multiply(colour[:3], multiplier[:3])
    if value(em.LERP if ch1 else em.CH2_LERP) is True:
        low = value(em.FIRST)
        if not low:
            return None
        if not np.array_equal(low[:3], f0):
            weight = _map_average(ns, fields.get(em.GLOSS), mask=True)
            if weight is None:
                return None
            f0 = low[:3] + weight * (f0 - low[:3])
    return reflectance((0, 0, 0), f0)


def swatch(ns, mat):
    from dsfforza.convert import fh4

    shader = mat.params.shader_name
    fields = mat.params.parameters

    def value(key):
        return getattr(fields.get(key), "value", None)

    def product(a, b):
        return tuple(x * y for x, y in zip(value(a)[:3], value(b)[:3], strict=True))

    if shader in _INTERIOR:
        d, f, scale = _INTERIOR[shader]
        if value(d) and value(f) and (scale is None or value(scale)):
            return reflectance(value(d), product(f, scale) if scale else value(f))
    elif shader == "int_m_ch1normglossalphaemissive":
        # The private chassis palette is unlit. [3] only contributes
        # through an indexed lamp controller (PS 189-213).
        if (base := surface_swatch(ns, mat, driving=False)) is not None:
            return base
    elif shader in ("ch2diffnormglossalphaemissive", "m_ch2normglossalphaemissive", "m_ch1normglossalphaemissive"):
        if value(em.COLOUR) and value(em.MULTIPLIER):
            diffuse = value(4015836681) if shader.startswith("ch2") else (0, 0, 0)
            if diffuse:
                return reflectance(diffuse, product(em.COLOUR, em.MULTIPLIER))
    # Same constant colour and unresolved-material policy as Sheets.uv.
    return fh4.swatch(ns, mat) or (255, 255, 255)


def _vec3_value(fields: dict, key: int) -> tuple[float, float, float] | None:
    val = getattr(fields.get(key), "value", None)
    if not val or len(val) < 3:
        return None
    return float(val[0]), float(val[1]), float(val[2])


def _vec3_product(fields: dict, a: int, b: int) -> tuple[float, float, float] | None:
    va, vb = _vec3_value(fields, a), _vec3_value(fields, b)
    return (va[0] * vb[0], va[1] * vb[1], va[2] * vb[2]) if va and vb else None


def _metal_prog_f0(ns, shader: str, fields: dict) -> tuple[float, float, float] | None:
    ch1 = shader in ("int_m_ch1normglossalphaemissive", "m_ch1normglossalphaemissive")
    colour = _vec3_value(fields, em.COLOUR)
    multiplier = _vec3_value(fields, em.MULTIPLIER)
    if getattr(fields.get(em.DIFFUSE_MAP if ch1 else em.CH2_DIFFUSE), "value", None) is True:
        avg = _map_average(ns, fields.get(1284940182))
        colour = (float(avg[0]), float(avg[1]), float(avg[2])) if avg is not None and len(avg) >= 3 else None
    if colour is None or multiplier is None:
        return None
    f0_arr = np.multiply(colour, multiplier)
    if getattr(fields.get(em.LERP if ch1 else em.CH2_LERP), "value", None) is True:
        low = _vec3_value(fields, em.FIRST)
        if low is None:
            return None
        if not np.array_equal(low, f0_arr):
            weight = _map_average(ns, fields.get(em.GLOSS), mask=True)
            if weight is None:
                return None
            f0_arr = np.asarray(low) + weight * (f0_arr - np.asarray(low))
    return float(f0_arr[0]), float(f0_arr[1]), float(f0_arr[2])


def _clc_metal_diffuse_f0(
    ns, shader: str, fields: dict
) -> tuple[tuple[float, float, float], tuple[float, float, float]] | None:
    # Clean clearcoat-metal branches (fh4/materials.py CLC_METAL_SHADERS and
    # fh4_calipers.py clc_metalch2normalch1mask PS 148-211, 800-829, 1847-1858).
    if shader == "clc_metalch2normalch1mask":
        dv = _vec3_value(fields, 1940513503)
        spec = _vec3_product(fields, 2475239088, 2221386404)
        w = getattr(fields.get(2263846833), "value", None)
        if dv is None or spec is None or not isinstance(w, (int, float)) or isinstance(w, bool):
            return None
        wf = float(w)
        if not (0.0 <= wf <= 1.0):
            return None
        om = 1.0 - wf
        return (om * dv[0], om * dv[1], om * dv[2]), (wf * spec[0], wf * spec[1], wf * spec[2])
    if shader == "int_clc_metalch2normalch1mask" and getattr(fields.get(em.EMISSION), "value", None) is not False:
        return None
    if getattr(fields.get(1812199748), "value", None) is not False:
        return None
    c0 = _vec3_value(fields, 2475239088)
    if shader == "int_clc_metalch2normalch1mask" and getattr(fields.get(1312426078), "value", None) is True:
        avg = _map_average(ns, fields.get(3878017450))
        tint = (float(avg[0]), float(avg[1]), float(avg[2])) if avg is not None and len(avg) >= 3 else None
    else:
        tint = _vec3_value(fields, 1472405926)
    return ((0.0, 0.0, 0.0), (c0[0] * tint[0], c0[1] * tint[1], c0[2] * tint[2])) if c0 and tint else None


def _pure_metal_diffuse_f0(ns, mat) -> tuple[tuple[float, float, float], tuple[float, float, float]] | None:
    """Decode linear `(diffuse, F0)` for SLOD shaders with statically verified PBR inputs."""
    params = getattr(mat, "params", None)
    shader = getattr(params, "shader_name", None)
    fields = getattr(params, "parameters", None)
    if not shader or not isinstance(fields, dict):
        return None
    if shader in _INTERIOR:
        d_key, f_key, scale = _INTERIOR[shader]
        dv = _vec3_value(fields, d_key)
        f0 = _vec3_product(fields, f_key, scale) if scale else _vec3_value(fields, f_key)
        return (dv, f0) if dv and f0 else None
    if shader == "ch2diffnormglossalphaemissive":
        dv, f0 = _vec3_value(fields, 4015836681), _vec3_product(fields, em.COLOUR, em.MULTIPLIER)
        return (dv, f0) if dv and f0 else None
    if shader == "ext_simplemetal":
        f0 = _vec3_product(fields, em.COLOUR, 2475239088)
        return ((0.0, 0.0, 0.0), f0) if f0 else None
    if shader in _METALS or shader == "m_ch1normglossalphaemissive":
        f0 = _metal_prog_f0(ns, shader, fields)
        return ((0.0, 0.0, 0.0), f0) if f0 else None
    if shader in ("clc_ch2norm_ch1knockoutmask", "int_clc_metalch2normalch1mask", "clc_metalch2normalch1mask"):
        return _clc_metal_diffuse_f0(ns, shader, fields)
    return None


def is_pure_metal_chrome(ns, mat) -> bool:
    """True when `mat` is a neutral high-reflectance bare conductor that should draw on
    DSF's shared chrome (`GLOBAL_LOD_Chrome` / `GLOBAL_Chassis_Chrome`) instead of baking
    its specular `F0` as bright chalk-white on the flat diffuse palette."""
    res = _pure_metal_diffuse_f0(ns, mat)
    if res is None:
        return False
    diffuse, f0 = res
    if not all(math.isfinite(x) for x in (*diffuse, *f0)):
        return False
    if max(diffuse) > _PURE_METAL_DIFFUSE_MAX:
        return False
    lo_f0, hi_f0 = min(f0), max(f0)
    if lo_f0 < _PURE_METAL_F0_MIN or hi_f0 <= 0.0:
        return False
    return (hi_f0 - lo_f0) <= _PURE_METAL_CHROMA_MAX * hi_f0


# CarLightScenario PS inputs, indexed by CBMP/TXMP hash. The artwork
# programs and their switch paths are listed in research/fh4-forzavista.md.
ART_PASS = 0x38
_SYMBOL_COLOUR = 623365166  # int_symbols [6].x
_SYMBOL_LIGHT = 3154614827  # [6].z
_MAP_TEXTURE = 82358208  # int_ch1diffusemap t16
_MAP_TILING = 4135425886  # [1].xy
_NDO_DIFFUSE = 94634471  # int_ch1_normdiffuseopacity [7].x
_NDO_TILING = 142355561  # [4].xy


def driving_binding(mat):
    """Group identical unlit shader inputs, including colour overrides and UV scale."""
    shader = getattr(mat.params, "shader_name", None)
    fields = mat.params.parameters
    if shader == "int_ch1diffusemap":
        keys = (_MAP_TEXTURE, _MAP_TILING, 2475239088, em.BADGE_METAL_SWITCH, em.USE_OPACITY)
    elif shader == "int_symbols":
        keys = (em.BADGE_DIFFUSE_MAP, em.BADGE_DIFFUSE_TILING, em.MULTIPLIER, _SYMBOL_COLOUR)
        if getattr(fields.get(_SYMBOL_COLOUR), "value", None) is True:
            keys += (3877557170,)
    elif shader == "undercarriage":
        keys = (em.BADGE_DIFFUSE_MAP, em.GLOSS, em.FIRST, em.MULTIPLIER, 3118343840, 1391041955)
    else:
        return None
    inputs = []
    for key in keys:
        field = fields.get(key)
        path = getattr(field, "path", None)
        value = path.casefold() if path else getattr(field, "value", None)
        if value is None:
            return None
        inputs.append(value)
    return shader, tuple(inputs)


def driving_sheet(ns, mat, cache):
    """Driving bindings checked by driving_binding. Opaque passes ignore source alpha."""
    shader = mat.params.shader_name
    fields = mat.params.parameters
    if shader != "undercarriage":
        sheet = _colour_sheet(ns, shader, fields, cache, driving=True)
        if sheet is not None and shader == "int_ch1diffusemap" and not fields[em.USE_OPACITY].value:
            sheet[0][:, :, 3] = 255
        return sheet

    # PS 126-128, 630-636. The same red mask blends F0 and gloss,
    # then gloss pulls F0 towards the shader's dielectric 0.04.
    decoded = cal._decode_diffuse_lin(ns, fields[em.BADGE_DIFFUSE_MAP].path, cache)
    mask = cal._decode_mask_channel(ns, fields[em.GLOSS].path, channel=0, cache=cache)
    if decoded is None or mask is None:
        return None
    rgb, alpha = decoded
    if mask.shape != alpha.shape:
        mask = np.asarray(Image.fromarray(mask).resize(alpha.shape[::-1], Image.Resampling.BILINEAR))
    weight = mask[:, :, None] / 255
    low = np.asarray(fields[em.FIRST].value[:3])
    f0 = low + weight * (rgb * fields[em.MULTIPLIER].value[:3] - low)
    a, b = fields[3118343840].value, fields[1391041955].value
    gloss = a + weight * (b - a)
    f0 += gloss * (0.04 - f0)
    alpha.fill(255)
    return cal._compose_rgba_tile(np.clip(rgb, 0.02, 0.8), f0, alpha), (1, 1)


def _colour_sheet(ns, shader, fields, cache, *, driving=False):
    """Single-sample RGB and coverage. int_symbols always uses the texture alpha."""
    metal = False
    constant = None
    if shader in ("int_symbols", "w_int_symbols"):
        # Static unlit branch (controller = 0). [6].x substitutes [0].rgb
        # without changing t16.a, e.g. Mustang red and blue buttons; with
        # [6].z enabled, controller 0 leaves diffuse unchanged and emission 0.
        if not isinstance(fields[_SYMBOL_COLOUR].value, bool):
            return None
        if fields[_SYMBOL_COLOUR].value:
            constant = fields[3877557170].value[:3]
        texture, scale, specular = em.BADGE_DIFFUSE_MAP, em.BADGE_DIFFUSE_TILING, em.MULTIPLIER
    elif shader == "int_ch1diffusemap":
        texture, scale, specular = _MAP_TEXTURE, _MAP_TILING, 2475239088
        metal = fields[em.BADGE_METAL_SWITCH].value
    else:
        # int_ch1_normdiffuseopacity [7].x replaces BOTH the colour and the mask.
        texture, scale, specular = em.PAINT_DIFFUSE, _NDO_TILING, 707099360
        if fields[em.BADGE_METAL_SWITCH].value is not False:
            return None
    if not driving and not _art_path(fields[texture].path):
        return None
    tiling = fields[scale].value
    f0 = np.asarray(fields[specular].value[:3])
    decoded = cal._decode_diffuse_lin(ns, fields[texture].path, cache)
    if decoded is None:
        return None
    rgb, alpha = decoded
    if shader != "int_ch1_normdiffuseopacity":
        if constant is not None:
            rgb = np.broadcast_to(constant, rgb.shape)
        elif metal:
            rgb *= f0
            f0 = 0
        else:
            # int_symbols PS 117-118 and int_ch1diffusemap PS 120-121.
            rgb = np.clip(rgb, 0.02, 0.75)
    return cal._compose_rgba_tile(rgb, f0, alpha), tiling


def _bake_badge_sheet(ns, mat, cache, *, cutout: bool):
    """Unified zero-bias bake for all 8 badge_* / dnu_badge_* shaders."""
    shader = mat.params.shader_name
    fields = mat.params.parameters
    switch = em.CLC_OPACITY if shader in (em.CLC, bake.TWO) else em.USE_OPACITY
    if fields[switch].value is not cutout:
        return None
    if not any(_art_path(path) for path in bake.active_paths(mat)):
        return None
    try:
        tile = bake.bake_badge(mat, lambda path: cal._load_dds_bytes(ns, path, cache), bias=0.0)
    except bake.UnsupportedBadgeError:
        return None
    return tile.rgba, tile.tiling


_SRGB_FMTS = frozenset((bake._RGBA_SRGB, bake._BC1_SRGB, 75, 78, em.BC7_SRGB))


def _decode_channel_lin(ns, path, *, alpha: bool = False, cache: dict) -> np.ndarray | None:
    """Decode one DDS channel to linear float64 in [0, 1]. Red honors sRGB DXGI formats; alpha stays linear."""
    data = cal._load_dds_bytes(ns, path, cache)
    if data is None:
        return None
    if len(data) >= em.BLOCK_START and data[:4] == b"DDS " and data[84:88] == b"DX10":
        fmt = struct.unpack_from("<I", data, dds.DDS_HEADER_SIZE)[0]
        if fmt == bake._RGBA_SRGB:
            h, w = struct.unpack_from("<II", data, 12)
            if len(data) < em.BLOCK_START + w * h * 4:
                return None
            rgba = np.frombuffer(data, np.uint8, w * h * 4, em.BLOCK_START).reshape(h, w, 4)
            return rgba[:, :, 3].astype(np.float64) / 255.0 if alpha else em._SRGB_TO_LINEAR[rgba[:, :, 0]]
    decoded = cal._decode_dds_rgba(data)
    if decoded is None:
        return None
    rgba, fmt = decoded
    if alpha:
        return rgba[:, :, 3].astype(np.float64) / 255.0
    if fmt in _SRGB_FMTS:
        return em._SRGB_TO_LINEAR[rgba[:, :, 0]]
    return rgba[:, :, 0].astype(np.float64) / 255.0


def _solid_sheet(ns, fields, cache):
    # int_ch1_normdiffuseopacity PS 122-127: metal [1]*[2] or dielectric [0] and [3].
    metal = fields[em.BADGE_METAL_SWITCH].value
    keys = (1559741323, 2395847380) if metal else (em.BASE_COLOUR, 707099360)
    if not all(len(fields[k].value) >= 3 for k in keys):
        return None
    coverage = _mask(ns, fields, cache, em.OPACITY, em.TILING)
    if coverage is None:
        return None
    diffuse, f0 = (
        (np.zeros(3), _rgb(fields, keys[0]) * _rgb(fields, keys[1]))
        if metal
        else (_rgb(fields, keys[0]), _rgb(fields, keys[1]))
    )
    return _tile(diffuse, f0, coverage)


def _fit_mask(mask, shape):
    if mask.shape == shape:
        return mask
    return np.rint(bake._sample(mask[:, :, None].astype(np.float64), shape, clamp=False)[:, :, 0]).astype(np.uint8)


def _tint_rgb(ns, fields, cache, scale, shape):
    """Sample reflection tint map (t20/t21/t28) or return constant em.COLOUR."""
    mapped = fields[em.DIFFUSE_MAP].value
    if mapped is False:
        return _rgb(fields, em.COLOUR)
    if mapped is not True or fields[bake.TINT_SCALE].value != scale:
        return None
    decoded = cal._decode_diffuse_lin(ns, fields[bake.TINT].path, cache)
    if decoded is None:
        return None
    return bake._sample(decoded[0], shape, clamp=False)


def _f0_ch1(ns, fields, cache, coverage):
    """Shared CH1 reflection tint + F0 lerp for m_ch1* and ch1diff* programs."""
    alpha, scale = coverage
    tint = _tint_rgb(ns, fields, cache, scale, alpha.shape)
    if tint is None:
        return None
    f0 = tint * _rgb(fields, em.MULTIPLIER)
    lerp_on = fields[em.LERP].value
    if lerp_on is True:
        weight = _weight(ns, fields, cache, em.GLOSS, em.BADGE_GLOSS_TILING, coverage)
        if weight is None:
            return None
        low = _rgb(fields, em.FIRST)
        return low + weight * (f0 - low)
    return f0 if lerp_on is False else None


def _metal_ch1_sheet(ns, shader, fields, cache):
    # m_ch1normglossalphaemissive PS 186-198, 869-879 and
    # int_m_ch1normglossalphaemissive PS 152-164, 214-227.
    if fields[em.EMISSION].value is not False:
        return None
    if shader == "m_ch1normglossalphaemissive" and fields[em.OVERLAY].value is not False:
        return None
    if not _art_path(fields[em.OPACITY].path):
        return None
    coverage = _mask(ns, fields, cache, em.OPACITY, em.TILING)
    if coverage is None:
        return None
    f0 = _f0_ch1(ns, fields, cache, coverage)
    return _tile(np.zeros(3), f0, coverage) if f0 is not None else None


def _diff_ch1_base(ns, shader, fields, cache, alpha, scale):
    if fields[em.BADGE_DIFFUSE_TILING].value != scale:
        return None
    decoded = cal._decode_diffuse_lin(ns, fields[em.BADGE_DIFFUSE_MAP].path, cache)
    if decoded is None:
        return None
    rgb = decoded[0]
    shape = tuple(map(max, alpha.shape, rgb.shape[:2])) if alpha is not None else rgb.shape[:2]
    alpha = np.full(shape, 255, np.uint8) if alpha is None else _fit_mask(alpha, shape)
    rgb = bake._sample(rgb, shape, clamp=False)
    # ch1diffnormglossalphaemissive clamps t17 before multiplying by [0] (PS 171-173);
    # int_ch1diffnormglossalpha multiplies by [0] before clamping (PS 120-122).
    mult = _rgb(fields, 524203945)
    diffuse = (
        np.clip(rgb, 0.02, 0.75) * mult
        if shader == "ch1diffnormglossalphaemissive"
        else np.clip(rgb * mult, 0.02, 0.75)
    )
    return diffuse, (alpha, scale)


def _diff_ch1_sheet(ns, shader, fields, cache, *, cutout: bool):
    # ch1diffnormglossalphaemissive PS 168-176, 202-214, 877-882 and
    # int_ch1diffnormglossalpha PS 117-125, 158-170, 208-215.
    if fields[em.USE_OPACITY].value is not cutout:
        return None
    if shader == "ch1diffnormglossalphaemissive":
        if fields[em.OVERLAY].value is not False:
            return None
        emission = PureWindowsPath(fields[em.EMISSION_MAP].path)
        if not emission.match("globaltextures/swatches/flatcolor_maskonechnblack_*.swatchbin"):
            return None
    mapped = fields[em.BASE_MAP].value
    if not isinstance(mapped, bool):
        return None
    if cutout:
        if not _art_path(fields[em.OPACITY].path):
            return None
        coverage = _mask(ns, fields, cache, em.OPACITY, em.TILING)
        if coverage is None:
            return None
        alpha, scale = coverage
    else:
        if not mapped or not _art_path(fields[em.BADGE_DIFFUSE_MAP].path):
            return None
        alpha, scale = None, fields[em.BADGE_DIFFUSE_TILING].value
    if mapped:
        base = _diff_ch1_base(ns, shader, fields, cache, alpha, scale)
        if base is None:
            return None
        diffuse, coverage = base
    else:
        diffuse, coverage = _rgb(fields, em.BASE_COLOUR), (alpha, scale)
    f0 = _f0_ch1(ns, fields, cache, coverage)
    return _tile(diffuse, f0, coverage) if f0 is not None else None


def _dual_sheet(ns, fields, cache):
    # int_ch1_dualsurface_diffuse PS 117-132 and 161-171. t18.r mixes
    # diffuse endpoints and, separately, the two F0s when [9].w is set.
    mapped = fields[em.BASE_MAP].value
    path = fields[em.BADGE_DIFFUSE_MAP if mapped else em.OPACITY].path
    scale = fields[em.BADGE_DIFFUSE_TILING if mapped else em.TILING].value
    if not _art_path(path) or scale != fields[1711498804].value:
        return None
    if mapped:
        decoded = cal._decode_diffuse_lin(ns, path, cache)
        if decoded is None:
            return None
        rgb, alpha = decoded
        rgb = np.clip(rgb, 0.005, 0.75)
    else:
        alpha_lin = _decode_channel_lin(ns, path, cache=cache)
        if alpha_lin is None:
            return None
        alpha = np.rint(alpha_lin * 255.0).astype(np.uint8)
        rgb = np.asarray(fields[1472405926].value[:3])
    gloss = _decode_channel_lin(ns, fields[em.GLOSS].path, cache=cache)
    if gloss is None:
        return None
    weight = bake._sample(gloss[:, :, None], alpha.shape, clamp=False)
    tint = _tint_rgb(ns, fields, cache, scale, alpha.shape)
    if tint is None:
        return None
    base = np.asarray(fields[1525282501].value[:3])
    f0 = tint * fields[1535809763].value[:3]
    if fields[em.LERP].value:
        f0 = f0 + (fields[1141578547].value[:3] - f0) * weight
    return cal._compose_rgba_tile(base + (rgb - base) * weight, f0, alpha), scale


def _art_path(path):
    # The same bindings carry grille mesh, fasteners and tiling perforations.
    # Restrict the Part 1 programs to marking and manufacturer libraries.
    if not path:
        return False
    source = PureWindowsPath(path)
    return source.parent.name.lower() == "swatches" and (
        "_symbols_" in source.name.lower()
        or source.parent.parent.name.lower()
        in {
            "symbols",
            "symbol",
            "livery",
            "mfr",
            "mfr_badges",
            "mfr_model",
            "mfr_trimlevel",
            "mfr_emblems",
            "mfr_plates",
            "mfr_engineplates",
            "mfr_partsbrands",
            "mfr_sponsorlogos",
            "amw_badges",
            "mfr_fabric",
        }
    )


# CarLightScenario PS material paths. See "Additional pass 0x38 programs"
# for the offsets, switches and clean-material (no weather) equations.
_GRILLES = ("int_grille", "ext_grille")
_CH2 = (*_GRILLES, "int_ch2diffnormglossalpha")
_SIMPLE = "int_ch1_dualsurface_simple"
_NORM = "int_ch1_normopacity"
_CH1 = "ch1diffnormglossalpha"
_EXTRA = (*_CH2, _SIMPLE, _NORM, _CH1)
_METAL_CH1 = ("m_ch1normglossalphaemissive", "int_m_ch1normglossalphaemissive")
_DIFF_CH1 = ("ch1diffnormglossalphaemissive", "int_ch1diffnormglossalpha")


def _rgb(fields, key):
    return np.asarray(fields[key].value[:3], dtype=float)


def _mask(ns, fields, cache, key, scale, *, alpha: bool = False):
    values = _decode_channel_lin(ns, fields[key].path, alpha=alpha, cache=cache)
    if values is None:
        return None
    return np.rint(values * 255.0).astype(np.uint8), fields[scale].value


def _weight(ns, fields, cache, key, scale, coverage):
    # Secondary linear red sample on the coverage grid with wrapped bilinear filtering.
    if fields[scale].value != coverage[1]:
        return None
    values = _decode_channel_lin(ns, fields[key].path, cache=cache)
    if values is None:
        return None
    return bake._sample(values[:, :, None], coverage[0].shape, clamp=False)


def _tile(diffuse, specular, coverage):
    alpha, scale = coverage
    if np.ndim(diffuse) < 3 and np.ndim(specular) < 3:
        return cal._solid_mask_tile(reflectance(diffuse, specular), alpha), scale
    return cal._compose_rgba_tile(np.broadcast_to(diffuse, (*alpha.shape, 3)), specular, alpha), scale


def _grille(ns, shader, fields, cache):
    if shader == "ext_grille" and fields[1230746363].value % 360:
        return None  # PS 136-143 rotates UV1 about (0.5, 0.5) before tiling.
    coverage = _mask(ns, fields, cache, em.BADGE_NORMAL_MAP, em.BADGE_NORMAL_TILING, alpha=True)
    if coverage is None:
        return None
    if fields[em.BADGE_METAL_SWITCH].value:
        diffuse, f0 = np.zeros(3), _rgb(fields, 2475239088)
    else:
        diffuse, f0 = _rgb(fields, em.BASE_COLOUR), np.full(3, 0.04)
    if shader == "ext_grille":
        # PS 196-200. With no weather the metal path also caps F0 at A.
        a = coverage[0][:, :, None] / 255
        diffuse, f0 = np.minimum(diffuse * a, a), np.minimum(f0, a)
    return _tile(diffuse, f0, coverage)


def _diffuse_alpha(ns, shader, fields, cache):
    f0 = _rgb(fields, em.COLOUR) * _rgb(fields, em.MULTIPLIER)
    if shader == _CH1:
        # PS 169-180, 191-195, 208-220, 861-876, 889-893.
        if any(fields[k].value is not False for k in (em.OVERLAY, em.DIFFUSE_MAP, em.LERP)):
            return None
        emission = fields[em.EMISSION_MAP].path
        if not emission or not PureWindowsPath(emission).match(
            "globaltextures/swatches/flatcolor_maskonechnblack_*.swatchbin"
        ):
            return None
        if fields[em.BASE_MAP].value:
            decoded = cal._decode_diffuse_lin(ns, fields[em.BADGE_DIFFUSE_MAP].path, cache)
            if decoded is None:
                return None
            rgb, alpha = decoded
            return _tile(
                np.clip(rgb, 0.02, 0.75) * _rgb(fields, 524203945), f0, (alpha, fields[em.BADGE_DIFFUSE_TILING].value)
            )
        coverage = _mask(ns, fields, cache, em.OPACITY, em.TILING)
        diffuse = _rgb(fields, em.BASE_COLOUR)
    else:
        # CH2 PS 118-126, 153-162, 200-206. No diffuse/F0 lerps or tint map.
        if any(fields[k].value is not False for k in (1873099624, 1870714593, 582772019)):
            return None
        alpha_lin = _decode_channel_lin(ns, fields[em.OPACITY].path, cache=cache)
        if alpha_lin is None:
            return None
        coverage = np.rint(alpha_lin * 255.0).astype(np.uint8), (fields[2964886654].value, fields[3436818853].value)
        diffuse = _rgb(fields, 4015836681)
    return _tile(diffuse, f0, coverage) if coverage else None


def _simple_sheet(ns, fields, cache):
    coverage = _mask(ns, fields, cache, em.OPACITY, em.TILING)
    if coverage is None:
        return None
    weight = _weight(ns, fields, cache, 1362743256, 574333161, coverage)
    if weight is None:
        return None
    diffuse = _rgb(fields, 4015836681)
    if fields[1457362472].value:
        base = _rgb(fields, 1992206344)
        diffuse = base + weight * (diffuse - base)
    f0 = _rgb(fields, em.MULTIPLIER) * _rgb(fields, 3222774398)
    if fields[em.LERP].value:
        low = _rgb(fields, em.FIRST)
        f0 = low + weight * (f0 - low)
    return _tile(diffuse, f0, coverage)


def _normal_sheet(ns, fields, cache):
    coverage = _mask(ns, fields, cache, em.BADGE_NORMAL_MAP, em.BADGE_NORMAL_TILING, alpha=True)
    if coverage is None:
        return None
    return _tile(_rgb(fields, 1472405926), _rgb(fields, em.COLOUR) * _rgb(fields, 2475239088), coverage)


def _extra_sheet(ns, shader, fields, cache):
    switch = em.USE_OPACITY
    if shader in _GRILLES:
        switch = 1955064695
    elif shader == "int_ch2diffnormglossalpha":
        switch = 2680666280
    if fields[switch].value is not True:
        return None
    if shader in _GRILLES:
        return _grille(ns, shader, fields, cache)
    if shader in (_CH1, "int_ch2diffnormglossalpha"):
        return _diffuse_alpha(ns, shader, fields, cache)
    if shader == _SIMPLE:
        return _simple_sheet(ns, fields, cache)
    return _normal_sheet(ns, fields, cache)


def artwork(ns, mat, cache):
    shader = mat.params.shader_name
    fields = mat.params.parameters
    try:
        if shader in bake.SHADERS:
            return _bake_badge_sheet(ns, mat, cache, cutout=True)
        if shader in _EXTRA:
            return _extra_sheet(ns, shader, fields, cache)
        if shader not in ("int_symbols", "w_int_symbols") and fields[em.USE_OPACITY].value is not True:
            return None
        if shader in ("int_symbols", "w_int_symbols", "int_ch1diffusemap") or (
            shader == "int_ch1_normdiffuseopacity" and fields[_NDO_DIFFUSE].value is True
        ):
            return _colour_sheet(ns, shader, fields, cache)
        if shader == "int_ch1_dualsurface_diffuse":
            return _dual_sheet(ns, fields, cache)
        if shader in _METAL_CH1:
            return _metal_ch1_sheet(ns, shader, fields, cache)
        if shader in _DIFF_CH1:
            return _diff_ch1_sheet(ns, shader, fields, cache, cutout=True)
        if shader == "int_ch1_normdiffuseopacity" and _art_path(fields[em.OPACITY].path):
            return _solid_sheet(ns, fields, cache)
    except (KeyError, AttributeError):
        # Missing CBMP value or TXMP path. Never substitute a default sheet.
        return None
    return None


def _opaque_art(ns, mat, cache):
    """Pass 0x11 textured badge and sticker layers (alpha=255 into the bay atlas)."""
    shader = getattr(getattr(mat, "params", None), "shader_name", None)
    fields = getattr(getattr(mat, "params", None), "parameters", None)
    if not shader or not fields:
        return None
    try:
        if shader in bake.SHADERS:
            return _bake_badge_sheet(ns, mat, cache, cutout=False)
        if (
            shader == "int_ch1_normdiffuseopacity"
            and fields[_NDO_DIFFUSE].value is True
            and fields[em.USE_OPACITY].value is False
        ):
            sheet = _colour_sheet(ns, shader, fields, cache)
            if sheet is not None:
                sheet[0][:, :, 3] = 255
            return sheet
        if shader in _DIFF_CH1 and fields[em.BASE_MAP].value is True:
            return _diff_ch1_sheet(ns, shader, fields, cache, cutout=False)
    except (KeyError, AttributeError):
        return None
    return None


def _art_draws(name, model, mesh, sheet, *, channel=0, tiled: bool = False):
    from dsfforza.convert import dsf_materials as dm
    from dsfforza.convert import fh4

    rgba, tiling = sheet
    if tiling is None or np.shape(tiling) != (2,) or not np.isfinite(tiling).all():
        return
    xyz, nrm, start, indices = fh4.decode(model, mesh)
    tris = indices.reshape(-1, 3)
    if len(model.uvs) <= channel or not len(tris):
        return
    uv = np.asarray(model.uvs[channel][start : start + len(xyz)], dtype=float)
    if uv.shape != (len(xyz), 2) or not np.isfinite(uv).all():
        return
    # process_mesh applies the VS transform, then flips V for Blender.
    uv = uv[tris]
    uv[:, :, 1] = 1 - uv[:, :, 1]
    h, w = rgba.shape[:2]
    uv *= tiling
    # Translate whole triangles across periodic seams, never individual corners.
    shifts = np.floor((uv.min(axis=1) + uv.max(axis=1)) / 2)
    pixels = (uv - shifts[:, None, :]) * (w, h)
    # Copy whole BC3 blocks including both bilinear taps at the last mip,
    # as in fh4_emblems._embossed_layout. Preserve gradients through wraps.
    last = 1 << (dds.DEFAULT_MIPS - 1)
    block = 4 * last
    lo = np.floor((pixels.min(axis=1) - last / 2) / block).astype(int) * block
    hi = np.ceil((pixels.max(axis=1) + last / 2) / block).astype(int) * block
    rects, owners = dm._find_regions_np_arr(np.column_stack((lo, hi)))
    # Keep the same half-texel binary16 precision limit as the FH4 atlas.
    oversized = any(x1 - x > fh4.SIZE or y1 - y > fh4.SIZE for x, y, x1, y1 in rects)
    # Full sheets need no copied border. The DSF decal sampler wraps both
    # axes. Prefer a single source period to replicating a tiled grille.
    if oversized or (channel == 1 and sum((x1 - x) * (y1 - y) for x, y, x1, y1 in rects) >= w * h):
        if not tiled and np.any(np.ptp(uv, axis=1) > 1):
            return
        if max(w, h) > fh4.SIZE or any(n < block or n & (n - 1) for n in (w, h)):
            return
        yield _periodic(name, xyz, nrm, tris, uv, rgba)
        return
    for i, (x, y, x1, y1) in enumerate(rects):
        tile = rgba[np.arange(y, y1)[:, None] % h, np.arange(x, x1) % w]
        selected = owners == i
        # A shared source vertex may need a different repeat in each face.
        corners = np.column_stack((tris[selected].ravel(), np.repeat(shifts[selected], 3, axis=0)))
        _, first, local = np.unique(corners, axis=0, return_index=True, return_inverse=True)
        used = tris[selected].ravel()[first]
        coords = pixels[selected].reshape(-1, 2)[first] - (x, y)
        yield Draw(name, xyz[used], nrm[used], local, None, uv=coords, tile=tile)


def _periodic(name, xyz, nrm, tris, uv, rgba):
    """Store one whole period and translate faces by integral UV repeats."""
    from dsfforza.convert import fh4

    size = np.array(rgba.shape[1::-1])
    shifts = np.rint((uv.min(axis=1) + uv.max(axis=1)) / 2)
    coords = uv - shifts[:, None, :]
    # Binary16 spacing below 1 is 1/2048. For a W-wide sheet, the
    # symmetric interval [-2048/W, 2048/W] has at most half-texel error.
    # Clip a wider mesh into those intervals by barycentric interpolation.
    if np.any(np.abs(coords) > np.finfo(np.float16).max) or np.any(
        np.abs(coords - coords.astype(np.float16)) * size > 0.5
    ):
        periods = 2 * fh4.SIZE // size
        ids = tris.ravel()
        pos, normals, indices, local = fh4.tiled_uv(
            xyz[ids], nrm[ids], np.arange(ids.size), uv.reshape(-1, 2) / periods
        )
        return Draw(name, pos, normals, indices, None, uv=(local - 0.5) * periods, tile=rgba, repeat=True)
    corners = np.column_stack((tris.ravel(), np.repeat(shifts, 3, axis=0)))
    _, first, local = np.unique(corners, axis=0, return_index=True, return_inverse=True)
    used = tris.ravel()[first]
    return Draw(name, xyz[used], nrm[used], local, None, uv=coords.reshape(-1, 2)[first], tile=rgba, repeat=True)


def _atlas(draws):
    from dsfforza.convert import dsf_materials as dm
    from dsfforza.convert import fh4

    sizes = [d.tile.shape[1::-1] for d in draws]
    area = sum(w * h for w, h in sizes)
    dims = [1 << i for i in range(fh4.SIZE.bit_length())]
    fits = [(w, h) for w in dims for h in dims if w * h >= area]
    for size in sorted(fits, key=lambda s: (s[0] * s[1], max(s))):
        positions = dm.skyline_pack(sizes, *size)
        if positions is None:
            continue
        image = np.zeros((*size[::-1], 4), dtype=np.uint8)
        mapped = []
        for d, (w, h), (x, y) in zip(draws, sizes, positions, strict=True):
            image[y : y + h, x : x + w] = d.tile
            mapped.append(replace(d, uv=(d.uv + (x, y)) / size, tile=None))
        return mapped, image
    return [], None


def _pages(draws):
    """Preserve every complete source if the combined crops no longer fit."""
    crops = [d for d in draws if not d.repeat]
    if crops:
        mapped, image = _atlas(crops)
        if mapped:
            yield mapped, image
        elif len(crops) > 1:
            # Each crop fits on its own. Split only the overflowing page.
            mid = len(crops) // 2
            yield from _pages(crops[:mid])
            yield from _pages(crops[mid:])
    for draw in draws:
        if draw.repeat:
            yield [replace(draw, tile=None)], draw.tile


@dataclass(frozen=True)
class _Texture:
    uid: bytes
    size: int


def _install_art(builder, damage, textures, draws):
    if not draws or textures._lights_template is None:
        return []
    return [(mapped, *_install_page(builder, damage, textures, image)) for mapped, image in _pages(draws)]


def _install_page(builder, damage, textures, image):
    from dsfforza.convert import dsf_materials as dm
    from dsfforza.formats.vehicle_mesh import child

    _, full, _, _ = damage._entries
    drsp = child(child(full, "MDXN"), "DRSP")
    tex = builder.new_uid()
    blob = bytes(em._srgb(image))
    drsp.children.append(dm.texture_entry(child(drsp, "TEXC"), blob, tex))
    uid = _art_material(builder, damage, textures, tex, exterior=False)
    return uid, _Texture(tex, len(blob))


def _art_material(builder, damage, textures, tex, *, exterior):
    from dsfforza.convert import decals
    from dsfforza.formats.vehicle_mesh import child

    stream, full, ext, _ = damage._entries
    drsp = child(child(ext if exterior else full, "MDXN"), "DRSP")
    uid = builder.new_uid()
    # Same cutout and depth passes as the brake badges. Reflectance already
    # includes F0, so use decals.spec's no-gloss vector.
    spec = replace(decals.spec("brake_badge", {}), gloss=(0.0, 1.0, 0.0, 0.0))
    maco = decals._maco(stream, textures._lights_template, uid, "badge.bay", tex, spec, exterior)
    drsp.children.append(maco)
    builder.layout[uid] = (32, 5)  # decals.install GPVD_STANDARD, opaque MODL
    return uid


def _strut_owner(skeleton, name, bone, tracked):
    """Follow GR2 local transforms, never the flattened modelbin parents."""
    lid, mount = _LIDS[name]
    bay = "root_" + lid
    bones = skeleton.bones
    if not {lid, bay, "root"} <= bones.keys() or bones[lid].parent != bay or bones[bay].parent != "root":
        return None
    if bones["root"].parent != skeleton.name or tracked.intersection((bay, "root", skeleton.name)):
        return None
    if bone == "root":
        return mount
    # The reader enforces parents preceding children. Without a local track
    # each link keeps its bind transform throughout both splines (#1148).
    while bone in bones and bone not in tracked:
        if bone == bay:
            return mount
        bone = bones[bone].parent
        if bone == lid:
            return name
    return None


def _strut_resolver(lib):
    from dsfforza.convert import fh4_aero, fh4_needles

    # Scope both caches to this collection. Most struts have their own
    # tracks, so only decompress a scene if an untracked bone needs it.
    scene = cache(fh4_needles._scene)

    @cache
    def clips(archive, name):
        panel = name.removesuffix("liner")
        return tuple(fh4_aero._read_clip(archive, panel + suffix) for suffix in ("_open", "_close"))

    def resolve(model, name, bone):
        try:
            archive, _ = lib.index[lib.resolve(model.attachment[1])]
            opening, closing = clips(archive, name)
            if not opening or not closing or bone in opening.tracks or bone in closing.tracks:
                return None
            skeleton = scene(archive)
            for clip in (opening, closing):
                if not np.array_equal(clip.basis, skeleton.basis):
                    return None
                rotation = clip.tracks[_LIDS[name][0]].orientation.controls
                if not np.any(rotation != rotation[0]):
                    return None
            return _strut_owner(skeleton, name, bone, opening.tracks.keys() | closing.tracks.keys())
        except (KeyError, ValueError, IndexError, OSError, struct.error, zipfile.BadZipFile, zlib.error):
            return None

    return resolve


def _strut_mesh(parts, model, name, mesh, bone, resolve):
    if name not in _LIDS or not resolve:
        return None
    # Some articulated hinges export their stationary feet on root. Every
    # component of a combined mesh must identify itself as a liner hinge base.
    if "strut" not in bone.lower() and not (
        bone == "root" and all(part.startswith(name + "hingebase") for part in mesh.name.lower().split("|"))
    ):
        return None
    owner = resolve(model, name, bone)
    # An upper arm can follow the lid exactly while its lower partner
    # articulates (XKR-S GT). Only take the liner itself on that branch.
    if owner == name and not all(part.partition("_")[0] == name for part in mesh.name.lower().split("|")):
        return None
    if owner and owner != name and not _touches_bay(parts, model, mesh):
        return None
    return owner


def _crosses(a, b):
    """Does either triangle have a finite edge piercing the other?"""
    from dsfforza.convert import _geom

    for edges, face in ((a, b), (b, a)):
        for i, start in enumerate(edges):
            direction = edges[i - 1] - start
            distance = _geom.ray_hit(start, direction, face)
            # Unnormalised edge vector, so t=1 is the other endpoint.
            if distance is not None and distance <= 1:
                return True
    return False


def _touches_bay(parts, model, mesh):
    """A stationary target can still float when the links are omitted."""
    from dsfforza.convert import fh4

    xyz, _, _, indices = fh4.decode(model, mesh)
    feet = xyz[indices.reshape(-1, 3)]
    # Check both bays. The NSX boot opens over the engine. Its shared
    # SLOD/LOD0 bay stays on the driving path because the engine is visible.
    bays = [part for part in parts if model_assembly(part[1]) in ("enginebay", "trunkbay")]
    for _, bay, surface in candidates(bays):
        if bay.materials[surface.material_id].name.lower().partition("|")[0] == "backfacinggeo":
            continue
        xyz, _, _, indices = fh4.decode(bay, surface)
        triangles = xyz[indices.reshape(-1, 3)]
        lo, hi = triangles.min(axis=1), triangles.max(axis=1)
        for foot in feet:
            overlap = ((lo <= foot.max(axis=0)) & (hi >= foot.min(axis=0))).all(axis=1)
            if any(_crosses(foot, tri) for tri in triangles[overlap]):
                return True
    return False


def candidates(parts, *, render_pass=0x11, strut_owner=None):
    """Use one complete source level. Do not overlay a visible driving engine."""
    from dsfforza.convert import fh4

    models = defaultdict(list)
    for _, model, mask, _, _ in parts:
        if not getattr(model, "draw_groups", 0) & fh4.EXTERIOR:
            continue
        name = model_assembly(model)
        if name:
            models[name].append((model, mask))
    visible = any(mask & ~SLOD for _, mask in models.get("engine", ()))
    for name, rows in models.items():
        if visible and name in ("engine", "enginebay"):
            continue
        for model, mask in rows:
            if not mask & SLOD:
                continue
            for mesh in model.meshes:
                if mesh.material_id < 0 or mesh.render_pass != render_pass or not mesh.levels_of_detail & SLOD:
                    continue
                if mesh.skinning_elements_count or mesh.bone_index < 0:
                    continue
                bone = model.skeleton.bones[mesh.bone_index].name
                if bone.lower() == BONES[name][0]:
                    yield name, model, mesh
                elif owner := _strut_mesh(parts, model, name, mesh, bone, strut_owner):
                    yield owner, model, mesh


def _bone_name(model, mesh) -> str | None:
    bones = getattr(getattr(model, "skeleton", None), "bones", None)
    index = getattr(mesh, "bone_index", -1)
    if bones and 0 <= index < len(bones):
        return bones[index].name.casefold()
    return None


def _car_archives(lib, model):
    index = getattr(lib, "index", None)
    if not index:
        return ()
    archives = []
    key = lib.resolve(model.attachment[1]) if hasattr(lib, "resolve") else model.attachment[1]
    if entry := index.get(key):
        archives.append(entry[0])
    primary = next(iter(index.values()))[0]
    if primary not in archives:
        archives.append(primary)
    return tuple(archives)


def _lid_tracks(lib, model, cache):
    """Casefolded bone names animated by this car's hood/trunk open/close GR2 clips."""
    from dsfforza.convert import fh4_aero

    tracks = set()
    for archive in _car_archives(lib, model):
        if archive not in cache:
            found = set()
            for clip_name in _LID_OPEN_CLIPS:
                try:
                    clip = fh4_aero._read_clip(archive, clip_name)
                except (KeyError, ValueError, IndexError, OSError, struct.error, zipfile.BadZipFile, zlib.error):
                    clip = None
                if clip:
                    found.update(bone.casefold() for bone in clip.tracks)
            cache[archive] = frozenset(found)
        tracks.update(cache[archive])
    return frozenset(tracks)


def _gr2_skeleton(lib, model, cache):
    """Load the car's GR2 skeleton once per archive for parent-chain checks."""
    from dsfforza.convert import fh4_needles

    for archive in _car_archives(lib, model):
        if archive not in cache:
            try:
                cache[archive] = fh4_needles._scene(archive)
            except (KeyError, ValueError, IndexError, OSError, struct.error, zipfile.BadZipFile, zlib.error):
                cache[archive] = None
        if cache[archive] is not None:
            return cache[archive]
    return None


def _lid_ancestor(bones, index, gr2_skeleton=None) -> str | None:
    """Return 'bonehood'/'bonetrunk' if `index` is that lid bone or descends from it."""
    if not bones or not (0 <= index < len(bones)):
        return None
    cur = index
    seen = set()
    while 0 <= cur < len(bones) and cur not in seen:
        seen.add(cur)
        name = bones[cur].name.casefold()
        if name in _LID_BONES:
            return name
        cur = getattr(bones[cur], "parent_index", -1)
    if gr2_skeleton is not None:
        gr2_bones = gr2_skeleton.bones
        by_lower = {k.casefold(): v for k, v in gr2_bones.items()}
        cur_name = bones[index].name.casefold()
        seen_names = set()
        while cur_name and cur_name in by_lower and cur_name not in seen_names:
            seen_names.add(cur_name)
            if cur_name in _LID_BONES:
                return cur_name
            parent = by_lower[cur_name].parent
            cur_name = parent.casefold() if parent else ""
    return None


def _animated_by_lid(bones, index, lid_tracks):
    """True if `index` or any ancestor below root/boneHood/boneTrunk is in a lid clip."""
    cur = index
    seen = set()
    while 0 <= cur < len(bones) and cur not in seen:
        seen.add(cur)
        name = bones[cur].name.casefold()
        if name in _LID_STOP_BONES:
            return False
        if name in lid_tracks:
            return True
        cur = getattr(bones[cur], "parent_index", -1)
    return False


def _preserved_bones(lib, model, mask, assembly, collected_meshes, collected_bones, track_cache):
    """Non-assembly bones on shared LODS0 opaque draws outside lid open/close clips."""
    bones = getattr(getattr(model, "skeleton", None), "bones", None)
    if not bones or not (mask & SLOD and mask & ~SLOD):
        return set()
    model_id = id(model)
    taken = collected_bones.get(model_id, ())
    expected = BONES[assembly][0]
    tracks = None
    kept = set()
    for mesh in model.meshes:
        if (
            mesh.material_id < 0
            or mesh.render_pass != 0x11
            or mesh.skinning_elements_count
            or not (0 <= mesh.bone_index < len(bones))
            or not (mesh.levels_of_detail & SLOD and mesh.levels_of_detail & ~SLOD)
            or (model_id, id(mesh)) in collected_meshes
        ):
            continue
        if model.materials[mesh.material_id].name.lower().split("|")[0] == "backfacinggeo":
            continue
        bone_name = bones[mesh.bone_index].name.casefold()
        if (
            bone_name == expected
            or bone_name in taken
            or bone_name in ("root", "<root>")
            or bone_name.startswith("root_")
        ):
            continue
        if tracks is None:
            tracks = _lid_tracks(lib, model, track_cache)
        if not _animated_by_lid(bones, mesh.bone_index, tracks):
            kept.add(bone_name)
    return kept


def _collect_preserved(lib, parts, draws, replaced, collected_meshes, collected_bones):
    """Record non-replaced driving draws inside replaced Forzavista assemblies (#1345).

    Preserves two data-derived classes that `collect` intentionally skips:
    1. Shared LODS0 `int_gauges` draws on pass 0x38 (non-cutout printed dial/label faces).
    2. Opaque 0x11 draws on independent non-assembly bones outside hood/trunk open/close
       GR2 clips (e.g. `boneTach` hood tach needle, `boneWiper*`/`boneBlade*` wipers),
       across both shared LODS0 and coarser driving LODs of that bone.
    """
    from dsfforza.convert import fh4

    if not replaced:
        return
    track_cache = {}
    skel_cache = {}
    for _, model, mask, _, _ in parts:
        if not getattr(model, "draw_groups", 0) & fh4.EXTERIOR:
            continue
        assembly = model_assembly(model)
        if assembly not in replaced:
            continue
        bones = getattr(getattr(model, "skeleton", None), "bones", None)
        model_id = id(model)
        kept_bones = _preserved_bones(lib, model, mask, assembly, collected_meshes, collected_bones, track_cache)
        for mesh in model.meshes:
            if (
                mesh.material_id < 0
                or not (mask & mesh.levels_of_detail & ~SLOD)
                or (model_id, id(mesh)) in collected_meshes
            ):
                continue
            mat = model.materials[mesh.material_id]
            shader = getattr(getattr(mat, "params", None), "shader_name", None)
            shared_gauge = bool(
                (mask & SLOD)
                and (mesh.levels_of_detail & SLOD)
                and mesh.render_pass == ART_PASS
                and shader == "int_gauges"
            )
            independent_bone = bool(
                kept_bones
                and bones
                and mesh.render_pass == 0x11
                and not mesh.skinning_elements_count
                and 0 <= mesh.bone_index < len(bones)
                and bones[mesh.bone_index].name.casefold() in kept_bones
                and mat.name.lower().split("|")[0] != "backfacinggeo"
            )
            if shared_gauge or independent_bone:
                lid_bone = _lid_ancestor(bones, mesh.bone_index, _gr2_skeleton(lib, model, skel_cache))
                xyz, nrm, _, indices = fh4.decode(model, mesh)
                used, local = np.unique(indices, return_inverse=True)
                draws.append(_Preserved(assembly, xyz[used], nrm[used], local, lid_bone=lid_bone))


def _draw_surface(ns, mat) -> tuple[tuple[int, int, int] | None, bool]:
    """Resolve `(rgb, is_chrome)` for a non-artwork opaque SLOD draw."""
    if getattr(mat, "primary_paint", False):
        return None, False
    if is_pure_metal_chrome(ns, mat):
        return None, True
    return swatch(ns, mat), False


def collect(lib, parts, draws):
    from dsfforza.convert import fh4

    if draws is None:
        return
    opaque = set()
    collected_meshes = set()
    collected_bones = defaultdict(set)
    cache = {}
    resolve = _strut_resolver(lib)
    for name, model, mesh in candidates(parts, strut_owner=resolve):
        mat = model.materials[mesh.material_id]
        if mat.name.lower().split("|")[0] == "backfacinggeo":
            continue
        # Older SLOD engines include the bay in the same model. The material
        # suffix identifies the source assembly, e.g. frame|enginebay_a.
        bundled_bay = name == "engine" and mat.name.lower().endswith("|enginebay_a")
        opaque.add(name)
        collected_meshes.add((id(model), id(mesh)))
        if (bone := _bone_name(model, mesh)) is not None:
            collected_bones[id(model)].add(bone)
        # A shared LODS0 photo (MX-5) would replace the textured driving
        # bay with a white SLOD swatch. Keep its original UVs in the full entry.
        shader = getattr(getattr(mat, "params", None), "shader_name", None)
        if shader in ("int_ch1diffusemap", "undercarriage") and driving_binding(mat):
            sheet = driving_sheet(lib.ns, mat, cache)
        else:
            sheet = _opaque_art(lib.ns, mat, cache)
        if sheet is not None and (regions := list(_art_draws(name, model, mesh, sheet, tiled=True))):
            draws.extend(replace(d, bundled_bay=bundled_bay) for d in regions)
            continue
        xyz, nrm, _, indices = fh4.decode(model, mesh)
        used, local = np.unique(indices, return_inverse=True)
        # fh4_paint.apply already checked the complete slot, group 29 bit and
        # constant carpaint_standard switches. Even a named carpaint can be fixed.
        rgb, is_chrome = _draw_surface(lib.ns, mat)
        draws.append(Draw(name, xyz[used], nrm[used], local, rgb, bundled_bay, chrome=is_chrome))

    # Artwork must never take ownership or evict a driving bay by itself.
    for name, model, mesh in candidates(parts, render_pass=ART_PASS, strut_owner=resolve):
        if name not in opaque:
            continue
        mat = model.materials[mesh.material_id]
        if mat.name.lower().partition("|")[0] == "backfacinggeo":
            continue
        sheet = artwork(lib.ns, mat, cache)
        if sheet is not None:
            shader = mat.params.shader_name
            regions = list(
                _art_draws(
                    name,
                    model,
                    mesh,
                    sheet,
                    channel=int(shader in _CH2),
                    tiled=shader in _EXTRA or shader in bake.SHADERS,
                )
            )
            # Neither bilinear filtering nor box mips can lift an entire
            # source draw below decals.spec's 0.5 cutout past that threshold.
            if any(d.tile[:, :, 3].max() >= 128 for d in regions):
                collected_meshes.add((id(model), id(mesh)))
                draws.extend(regions)

    replaced = set(opaque)
    if any(isinstance(d, Draw) and d.bundled_bay for d in draws):
        replaced.add("enginebay")
    _collect_preserved(lib, parts, draws, replaced, collected_meshes, collected_bones)


def _span(draw):
    # DamagePlan._collect_panel_seams picks one corner's UV1 chart. At
    # most the other two corners get copies appended by _apply_split_seams_arr.
    return len(draw.positions) + (2 * (draw.indices.size // 3) if draw.rgb is None else 0)


def _split(draw):
    """Split even a single oversized source draw on triangle boundaries."""
    if _span(draw) <= 0x10000:
        yield draw
        return
    # Three distinct vertices plus any chart copies per triangle. The
    # builder handles the separate primitive count (split_scene_draws).
    step = 3 * (0x10000 // (5 if draw.rgb is None else 3))
    for start in range(0, draw.indices.size, step):
        ids, local = np.unique(draw.indices[start : start + step], return_inverse=True)
        yield replace(
            draw,
            positions=draw.positions[ids],
            normals=draw.normals[ids],
            indices=local,
            uv=None if draw.uv is None else draw.uv[ids],
        )


def batches(draws):
    """Group compatible meshes without overflowing a local 16-bit index."""
    batch = []
    count = 0
    for draw in (part for source in draws for part in _split(source)):
        if count + _span(draw) > 0x10000:
            if batch:
                yield batch
            batch = []
            count = 0
        batch.append(draw)
        count += _span(draw)
    if batch:
        yield batch


def _palette(builder, damage, textures, draws):
    from dsfforza.convert import dsf_materials as dm
    from dsfforza.formats.vehicle_mesh import child, payload

    stream, full, _, _ = damage._entries
    drsp = child(child(full, "MDXN"), "DRSP")
    installed = textures.installed
    source = next(
        e for e in drsp.children if e.tag == "TEXC" and payload(stream, child(e, "UIDC"))[:8] == installed.texture
    )
    # Independent, block-aligned cells. Stop the mip chain before colours mix.
    colours = list(dict.fromkeys(d.rgb for d in draws))
    side = 1 << (((len(colours) - 1).bit_length() + 1) // 2)
    size = side * dm.SOLID_CELL
    pixels = np.zeros((side, side, 4), dtype=np.uint8)
    cells = {}
    for i, rgb in enumerate(colours):
        y, x = divmod(i, side)
        pixels[y, x, :3] = rgb
        cells[rgb] = ((x + 0.5) / side, (y + 0.5) / side)
    rgba = pixels.repeat(dm.SOLID_CELL, 0).repeat(dm.SOLID_CELL, 1)
    template = payload(stream, child(source, "DXTC"))
    blob = dm.dds_file(rgba, size, size, int(math.log2(dm.SOLID_CELL // 4)) + 1, template=template)
    tex = builder.new_uid()
    drsp.children.append(dm.texture_entry(source, blob, tex))
    material = _palette_material(builder, damage, textures, tex, exterior=False)
    return material, cells, _Texture(tex, len(blob))


def _palette_material(builder, damage, textures, tex, *, exterior):
    from dsfforza.convert import dsf_materials as dm
    from dsfforza.formats.vehicle_mesh import child, payload

    stream, full, ext, interior = damage._entries
    target = ext if exterior else full
    installed = textures.installed
    # Like install_exterior, follow the binding even on hosts that store
    # Chassis_LOD1 in the interior or full DRSP.
    chassis = next(
        e
        for entry in ((ext, interior, full) if exterior else (full,))
        if entry is not None
        for e in child(child(entry, "MDXN"), "DRSP").children
        if e.tag == "MACO" and payload(stream, child(e, "MAHE"))[:8] == installed.materials[dm.CHASSIS]
    )
    material = builder.new_uid()
    drsp = child(child(target, "MDXN"), "DRSP")
    drsp.children.append(dm.retarget_material(stream, chassis, {installed.texture: tex}, material))
    builder.layout[material] = dm.STRIDES[dm.CHASSIS]
    return material


def _emit(builder, damage, material, cells, draws, pair, damage_field):
    from dsfforza.convert.damage.exposed import exposed_sky
    from dsfforza.convert.forza2dsf import vertices

    positions = np.vstack([d.positions for d in draws])
    normals = np.vstack([d.normals for d in draws]) * (-1, 1, -1)
    uv = []
    indices = []
    for draw in draws:
        indices.extend((draw.indices + len(uv)).tolist())
        uv.extend(draw.uv.tolist() if draw.uv is not None else [cells[draw.rgb]] * len(draw.positions))
    # Use the same facing terms as DSF's exposed chassis, without a closed lid as an AO occluder.
    tag = {
        "engine": "bay",
        "enginebay": "bay",
        "trunkbay": "boot",
        "hoodliner": "inner",
        "trunkliner": "inner",
        "hoodmount": "bay",
        "trunkmount": "boot",
    }[draws[0].assembly]
    sky = [exposed_sky(tag, n) for n in normals.tolist()]
    raw = vertices.encode_vertices_batch(
        builder.layout[material][0],
        damage.place.points_array(positions),
        uv,
        uv,
        normals,
        [vertices.RIGID] * len(uv),
        sky,
    )
    sub = builder.add_flat(material, raw, indices)
    damage._finish(builder, [sub], pair, damage_field, record_box=False)
    return sub


def _cyclic_match(a, b) -> bool:
    """True when ordered triangle corners `a` match any cyclic rotation of `b` within `_TRI_TOL`."""
    a0, a1, a2 = a
    b0, b1, b2 = b
    for c0, c1, c2 in ((b0, b1, b2), (b1, b2, b0), (b2, b0, b1)):
        if (
            abs(a0[0] - c0[0]) <= _TRI_TOL
            and abs(a0[1] - c0[1]) <= _TRI_TOL
            and abs(a0[2] - c0[2]) <= _TRI_TOL
            and abs(a1[0] - c1[0]) <= _TRI_TOL
            and abs(a1[1] - c1[1]) <= _TRI_TOL
            and abs(a1[2] - c1[2]) <= _TRI_TOL
            and abs(a2[0] - c2[0]) <= _TRI_TOL
            and abs(a2[1] - c2[1]) <= _TRI_TOL
            and abs(a2[2] - c2[2]) <= _TRI_TOL
        ):
            return True
    return False


def _preserved_index(preserved: tuple[_Preserved, ...], replaced: set[str]):
    """Build per-(assembly, lid_bone) centroid-hashed triangle tables."""
    buckets: dict[tuple[str, str | None], list[np.ndarray]] = defaultdict(list)
    for item in preserved:
        if item.assembly in replaced and item.indices.size:
            pts = np.asarray(item.positions, dtype=np.float64)[item.indices.reshape(-1, 3)]
            buckets[(item.assembly, item.lid_bone)].append(pts)
    index = {}
    for key, chunks in buckets.items():
        all_tris = np.concatenate(chunks, axis=0)
        cells = np.floor(all_tris.mean(axis=1) / _TRI_CELL).astype(np.int64)
        tris_list = all_tris.tolist()
        grid: dict[tuple[int, int, int], list] = defaultdict(list)
        for cell, tri in zip(map(tuple, cells.tolist()), tris_list, strict=True):
            grid[cell].append(tri)
        index[key] = grid
    return index


_LID_ROLE_TO_BONE = {4: "bonehood", 5: "bonetrunk"}
_LID_SECTION_ROLES = {"hooda": 4, "trunk": 5}
_LID_KIND_ROLES = {"hood": 4, "trunk": 5}


def _assigned_lid_bone(damage, sub, k_arr) -> tuple[bool, str | None]:
    """Return `(found, lid_bone)` from DamagePlan's resolved panel assignment."""
    assigns = getattr(damage, "_assign", None)
    panels = getattr(damage, "panels", None)
    if not assigns or not panels or not len(k_arr):
        return False, None
    sid = id(sub)
    k0 = int(k_arr[0])
    sub_lod = getattr(sub, "lod", None)
    for (_, entry_lod), assign in reversed(list(assigns.items())):
        if sub_lod is not None and entry_lod != sub_lod:
            continue
        pair = assign.get((sid, k0))
        if pair is None:
            continue
        role = getattr(panels.get(pair), "role", None)
        return True, _LID_ROLE_TO_BONE.get(role)
    return False, None


def _lid_owners(sections) -> dict[tuple, set[int]]:
    """Map `(bone, transform)` on `hooda`/`trunk` LidSections to UPVH roles (lids.py:169)."""
    owners: dict[tuple, set[int]] = defaultdict(set)
    for section in sections:
        role = _LID_SECTION_ROLES.get(getattr(section, "name", "").casefold())
        if role is None:
            continue
        for sub in section.subsections:
            lid_bind = getattr(sub, "lid_bind", None)
            if lid_bind is not None and len(lid_bind) >= 3:
                owners[(str(lid_bind[1]).casefold(), lid_bind[2])].add(role)
    return owners


def _fallback_lid_bone(damage, sec, sub, lid_owners) -> str | None:
    """Resolve lid bone from `hooda`/`trunk` transform ownership when `_assign` is absent."""
    first = getattr(damage, "_first", None)
    sec_name = getattr(sec, "name", "").casefold()
    if sec_name in _LID_SECTION_ROLES:
        role = _LID_SECTION_ROLES[sec_name]
        if callable(first) and first((role,)) is None:
            return None
        return _LID_ROLE_TO_BONE[role]
    if sec_name == "body":
        lid_bind = getattr(sub, "lid_bind", None)
        if lid_bind is not None and len(lid_bind) >= 3:
            kind, bone, transform = lid_bind[0], str(lid_bind[1]).casefold(), lid_bind[2]
            role = _LID_KIND_ROLES.get(str(kind).casefold())
            if (
                role is not None
                and lid_owners.get((bone, transform)) == {role}
                and (not callable(first) or first((role,)) is not None)
            ):
                return _LID_ROLE_TO_BONE[role]
    return None


def _match_preserved_tris(positions: np.ndarray, tri_arr: np.ndarray, grids: list[dict]) -> np.ndarray:
    pts = np.asarray(positions, dtype=np.float64)[tri_arr]
    cells = np.floor(pts.mean(axis=1) / _TRI_CELL).astype(np.int64)
    out = np.zeros(len(tri_arr), dtype=bool)
    for ti, ((cx, cy, cz), tri) in enumerate(zip(cells.tolist(), pts.tolist(), strict=True)):
        matched = False
        for grid in grids:
            for dx, dy, dz in _CELL_OFFSETS:
                cands = grid.get((cx + dx, cy + dy, cz + dz))
                if cands and any(_cyclic_match(tri, cand) for cand in cands):
                    matched = True
                    break
            if matched:
                break
        out[ti] = matched
    return out


@dataclass
class Replacement:
    owners: dict
    draws: list
    coarse: set = field(default_factory=set)
    exterior: bool = False
    palette: _Texture | None = None
    cells: dict = field(default_factory=dict)
    artwork: list[tuple[list[Draw], _Texture]] = field(default_factory=list)
    preserved: tuple[_Preserved, ...] = ()
    _damage: object | None = field(default=None, repr=False, compare=False)

    @staticmethod
    def original_draw_count(damage, builder, lod, kwargs):
        """Only chassis variants allocate driving UIDs after part 0 copies."""
        from dsfforza.convert import chassis_variants
        from dsfforza.convert.forza2dsf.builder import Builder
        from dsfforza.formats.vehicle_mesh import child, payload

        stream, full, _, _ = damage._entries
        modl = payload(stream, child(child(full, "NONR"), "MODL"))
        if not chassis_variants.variant_parts(damage.upvh, {0: modl})[0]:
            return None
        # Run the unmodified mask through the same merge and primitive splits.
        # Keep the probe's panel and seam bookkeeping out of the actual car.
        plan = copy.copy(damage)
        plan.boxes = defaultdict(list)
        plan.drawn = set(damage.drawn)
        plan._seam_written = set(damage._seam_written)
        plan.report = {"panels": {}}
        probe = Builder(builder.uid_prefix, layout=builder.layout)
        parts = {}
        plan.full_lod(probe, parts, 4, lod, **kwargs)
        return merged_count(parts, kwargs["textures"])

    def _preserved_grids(self, kept, assembly, sec, sub, k_arr, sections, lid_cache):
        grids = []
        if (g := kept.get((assembly, None))) is not None:
            grids.append(g)
        if any(a == assembly and lb is not None for a, lb in kept):
            found, lid = _assigned_lid_bone(self._damage, sub, k_arr)
            if not found:
                if "owners" not in lid_cache:
                    body = getattr(getattr(self._damage, "car", None), "body", None) or sections
                    lid_cache["owners"] = _lid_owners(body)
                lid = _fallback_lid_bone(self._damage, sec, sub, lid_cache["owners"])
            if lid is not None and (g := kept.get((assembly, lid))) is not None:
                grids.append(g)
        return grids

    def separate(self, sections, triangles):
        replaced = set(self.owners)
        if any(d.bundled_bay for d in self.draws):
            replaced.add("enginebay")
        kept = _preserved_index(self.preserved, replaced) if self.preserved else {}
        if not kept:
            old = {id(s) for sec in sections for s in sec.subsections if getattr(s, "assembly", None) in replaced}
            return {sid: triangles.pop(sid) for sid in old.intersection(triangles)}
        coarse = {}
        xyz_cache = {}
        lid_cache = {}
        for sec in sections:
            for sub in sec.subsections:
                sid = id(sub)
                assembly = getattr(sub, "assembly", None)
                if sid not in triangles or assembly not in replaced:
                    continue
                k_arr, tri_arr = triangles[sid]
                grids = self._preserved_grids(kept, assembly, sec, sub, k_arr, sections, lid_cache)
                if not grids:
                    coarse[sid] = triangles.pop(sid)
                    continue
                pool = sec.vertices_for(sub)
                pid = id(pool)
                if pid not in xyz_cache:
                    xyz_cache[pid] = carbin.pool_arrays(pool)[0]
                keep_mask = _match_preserved_tris(xyz_cache[pid], tri_arr, grids)
                if keep_mask.all():
                    continue
                if not keep_mask.any():
                    coarse[sid] = triangles.pop(sid)
                    continue
                triangles[sid] = (k_arr[keep_mask], tri_arr[keep_mask])
                coarse[sid] = (k_arr[~keep_mask], tri_arr[~keep_mask])
        return coarse

    def _materials(self, damage, builder, textures, fixed):
        # Like decals.install, only kind 0 owns TEXCs. Carry the exact cell
        # centres and page UVs forward with the UIDs, without repacking.
        if self.exterior:
            art = [
                (mapped, _art_material(builder, damage, textures, tex.uid, exterior=True))
                for mapped, tex in self.artwork
            ]
            mat = (
                _palette_material(builder, damage, textures, self.palette.uid, exterior=True) if self.palette else None
            )
            return mat, art, 0, 0
        pages = _install_art(builder, damage, textures, [d for d in self.draws if d.uv is not None])
        self.artwork = [(mapped, tex) for mapped, _, tex in pages]
        mat = None
        if fixed:
            mat, self.cells, self.palette = _palette(builder, damage, textures, fixed)
        size = self.palette.size if self.palette else 0
        return mat, [(mapped, uid) for mapped, uid, _ in pages], size, sum(tex.size for _, tex in self.artwork)

    def install(self, damage, builder, panels, textures):
        from dsfforza.convert.damage.tree import compact
        from dsfforza.convert.dsf_common import CHROME, CHROME_LOD1, PAINT, PAINT_LOD1
        from dsfforza.convert.forza2dsf.materials import CHROME_UV

        # DSF still draws part 0 after panel removal. Replace the coarse
        # ranges before merging so both paths use the same s9-bound vertices.
        for subs in panels.values():
            subs[:] = [s for s in subs if s.uid not in self.coarse]
        compact(builder, [s for s in builder.subs if s.uid not in self.coarse])
        fixed = [d for d in self.draws if d.rgb is not None]
        live = [d for d in self.draws if d.primary_paint]
        chrome = [d for d in self.draws if d.chrome]
        material, art, size, art_size = self._materials(damage, builder, textures, fixed)
        cells = self.cells.copy()
        if live:
            # Same plain UV0 as the outer skin. _finish supplies UV1, s9,
            # s12 and damage normals before the panel and part 0 share indices.
            cells[None] = textures.paint_uv
        chrome_cells = {None: CHROME_UV}
        report = {"texture_bytes": size + art_size, "artwork_bytes": art_size, "parts": {}}
        groups = [
            (fixed, material, cells),
            (live, PAINT_LOD1 if self.exterior else PAINT, cells),
            (chrome, CHROME_LOD1 if self.exterior else CHROME, chrome_cells),
            *((mapped, uid, cells) for mapped, uid in art),
        ]
        damage_field = damage.ext_field if self.exterior else damage.full_field
        for name, pair in self.owners.items():
            draws = []
            for group, uid, group_cells in groups:
                selected = [d for d in group if d.assembly == name]
                draws.extend(selected)
                for batch in batches(selected):
                    panels.setdefault(pair, []).append(
                        _emit(builder, damage, uid, group_cells, batch, pair, damage_field)
                    )
            report["parts"][name] = {
                "pair": pair,
                "triangles": sum(d.indices.size // 3 for d in draws),
                "paint_triangles": sum(d.indices.size // 3 for d in draws if d.primary_paint),
                "chrome_triangles": sum(d.indices.size // 3 for d in draws if d.chrome),
                "artwork_triangles": sum(d.indices.size // 3 for d in draws if d.uv is not None),
                "vertices": sum(len(d.positions) for d in draws),
            }
        damage.report["forzavista_exterior" if self.exterior else "forzavista"] = report


def merged_count(parts, textures):
    # Builder.split_scene_draws splits at 65,535 primitives, then
    # rebuild_modl lists the reflection twin for each multiply draw.
    return sum(
        math.ceil(s.index_count / (3 * 0xFFFF)) * (1 + (s.material in textures.mul_to_refl)) for s in parts[0][4]
    )


def _bay_owner_pair(damage, draws: list[Draw], name: str):
    """Route front-half bay/mount assemblies (`z_cent > mid_z` in DSF `+Z` forward space)
    to `role 37` (`FRONT_STRUCTURE`, fallback `damage.chassis` if absent), keeping rear-half
    bays on `damage.chassis` (`role 38`)."""
    place = getattr(damage, "place", None)
    box = getattr(damage, "forza_box", None)
    points_fn = getattr(place, "points_array", None)
    centre = getattr(box, "centre", None)
    if callable(points_fn) and isinstance(centre, (tuple, list)) and len(centre) >= 3:
        pts_chunks = [d.positions for d in draws if d.assembly == name and len(d.positions)]
        if pts_chunks:
            pts = pts_chunks[0] if len(pts_chunks) == 1 else np.vstack(pts_chunks)
            placed = points_fn(pts)
            if len(placed) and float(placed[:, 2].mean()) > float(centre[2]):
                first_fn = getattr(damage, "_first", None)
                front = first_fn((37,)) if callable(first_fn) else None
                panels = getattr(damage, "panels", None)
                if front is not None and isinstance(panels, dict) and front in panels and panels[front].part:
                    return front
    return damage.chassis


def replacement(damage, mask, textures, *, full=None):
    if mask == 2 and textures is not None and full is not None:
        # Kind 2 has a merged body, no separate lid draws. Its s9 still
        # indexes the same UPVH panels. Only the coarse draw UIDs differ.
        return replace(full, coarse=set(), exterior=True, _damage=damage)
    if mask != 4 or textures is None:
        return None
    items = getattr(damage.car.scene, "forzavista", ())
    draws = [d for d in items if isinstance(d, Draw)]
    owners = {}
    for name in dict.fromkeys(d.assembly for d in draws):
        if name in _BAY_ASSEMBLIES:
            pair = _bay_owner_pair(damage, draws, name)
        else:
            pair = damage._first((BONES[name][1],))
        if pair is not None and damage.panels[pair].part:
            owners[name] = pair
    if not owners:
        return None
    owned = [d for d in draws if d.assembly in owners]
    active = set(owners)
    if any(d.bundled_bay for d in owned):
        active.add("enginebay")
    preserved = tuple(d for d in items if isinstance(d, _Preserved) and d.assembly in active)
    return Replacement(owners, owned, preserved=preserved, _damage=damage)
