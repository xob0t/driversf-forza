"""Stock FH4 non-spinning brake calipers (ForzaHorizon4.exe + CarLightScenario.pc.pso).

See research/wheels.md, "FH4 non-spinning brake calipers", and research/fh4-calipers.md.

Transforms follow confirmed-static `CarScene::BrakePart::InitLocalTransforms` and
`SetWheelAndTireTransforms`: each exterior `hub{LF,RF,LR,RR}` attachment is paired
with its `spindle{corner}` rotor, translated by `(spindle_x + rc - width_m/2)`
(negated on Right where the two R_y(180) rotations cancel on the 3x3 block and
restore +dz), rotated/scaled by `cal_T[:3, :3]`, and aligned to the axle's
`tyre_centre` so front and rear calipers straddle the placed rotor identically.

Materials evaluate normal-incidence linear reflectance `R_fh4 = diff*(1 - F0) + F0`
from confirmed-static `CarLightScenario.pc.pso` CBMP/TXMP bindings, apply CarScene
v16 material overrides and `ManufacturerColors.bin` default finish groups, and pack
all solid swatches + alpha-tested cutout decals into one compact sRGB DXT5 DDS.
"""

from __future__ import annotations

import contextlib
import io
import math
import os
import sqlite3
import struct
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

import numpy as np
from PIL import Image

from dsfforza.convert import paint
from dsfforza.convert.forza2dsf.car import SceneCalipers
from dsfforza.formats import carbin, dds

# Hub bone names for 4-wheel stock calipers (excludes 6-wheel hubLM/hubRM and inboardCaliper*).
HUB_BONES = ("hubLF", "hubRF", "hubLR", "hubRR")
FOUR_SPINDLES = frozenset({"spindleLF", "spindleRF", "spindleLR", "spindleRR"})

# Additional type-0 vector F0 hashes used on rare caliper shaders (beyond fh4_emblems).
_EXTRA_VEC_HASHES = frozenset(
    {
        2475239088,  # ext_simplemetal [1], simplediffuse [1], clc_*
        3222774398,  # ambakes_genericmaterials [2], ch1ch2normlerpch1glossdiff [4]
        2916885314,  # int_ch2_simple_glossvar_001/002 [1]
        1535809763,  # int_ch1_dualsurface_diffuse [3]
        1141578547,  # int_ch1_dualsurface_diffuse [4]
        707099360,  # int_ch1_normdiffuseopacity [3]
        2395847380,  # int_ch1_normdiffuseopacity [1]
    }
)

# Common CBMP / TXMP hashes across FH4 CarLightScenario shaders.
_DIFF_CH2 = 4015836681  # ch2diffnormglossalphaemissive [0], ch1ch2normlerpch1glossdiff [1], ambakes [0]
_DIFF_CH1 = 4111874494  # ch1diffnormglossalphaemissive [1], badge_*, int_ch1_normdiffuseopacity [0]
_DIFF_SIMPLE = 1472405926  # simplediffuse [0], int_simplediffuse [0], int_ch2_simplenormalao_glossvar* [0]
_DIFF_GLOSSVAR = 1940513503  # int_ch2_simple_glossvar_001/002 [0], clc_metalch2normalch1mask [0]
_F0_COLOR = 237580586  # colour multiplier for [3]*[4] / [1]*[2] / ext_simplemetal [0]
_F0_SCALE = 530277512  # F0 base vector
_F0_FIRST = 2434032491  # F0 lerp low endpoint
_F0_SIMPLE = 2475239088  # ext_simplemetal [1], simplediffuse [1]
_CLC_TINT = 2221386404  # clc_metalch2normalch1mask [1]
_CLC_WEIGHT = 2263846833  # clc_metalch2normalch1mask [11].x
_F0_AMBAKES = 3222774398  # ambakes_genericmaterials [2], ch1ch2normlerpch1glossdiff [4]
_F0_GLOSSVAR = 2916885314  # int_ch2_simple_glossvar_001/002 [1]
_F0_INT_NDO = 707099360  # int_ch1_normdiffuseopacity [3]
_F0_INT_NDO_C = 1559741323  # int_ch1_normdiffuseopacity [2]
_F0_INT_NDO_S = 2395847380  # int_ch1_normdiffuseopacity [1]
_F0_DUAL_S = 1535809763  # int_ch1_dualsurface_diffuse [3]

_PAINT_UNIQUE_COL = 3933310910  # carpaint_standard [0]
_PAINT_GROUP_COL = 1352962  # carpaint_standard [1]
_PAINT_BASE_COL = 3234539552  # carpaint_standard [2], carpaint_pbc [0]
_PAINT_UNIQUE_SW = 3789039613  # carpaint_standard [15].x
_PAINT_GROUP_SW = 2013285020  # carpaint_standard [14].y
_PAINT_DIFF_SW = 1902750849  # carpaint_standard [14].w
_PAINT_USE_DIFF_A = 3494355569  # carpaint_standard [14].z
_PAINT_OPAC_SW = 3780761211  # carpaint_standard [16].x
_PAINT_OPAC_TEX = 3719701651  # carpaint_standard t16.r
_PAINT_DIFF_TEX = 3165326196  # carpaint_standard t17 / int_ch1_normdiffuseopacity t17

_SW_BASE_MAP = 83425786  # ch1diff* / badge_ch1* diffuse map switch
_SW_METAL_DIFF = 259058124  # m_ch1* diffuse map switch
_SW_CH2_DIFF = 1870714593  # m_ch2* diffuse/rtint map switch
_SW_CH2_LERP = 582772019  # m_ch2* F0 lerp switch
_SW_CH1_LERP = 1898331831  # m_ch1* / ch1ch2* F0 lerp switch
_SW_NDO_DIFF = 94634471  # int_ch1_normdiffuseopacity diffuse map switch
_SW_METAL_MODE = 2560295535  # badge_simplemetal / int_ch1_normdiffuseopacity metal switch
_SW_USE_OPAC_CH1 = 2797540840  # CH1 / badge opacity switch
_SW_USE_OPAC_CH2 = 2680666280  # CH2 opacity switch

_TEX_OPAC = 1770825295  # t16.r opacity mask
_TEX_DIFF = 2165207588  # t17 diffuse map (ch1diff*, badge_ch1*, int_symbols)
_TEX_RTINT = 1284940182  # t28 metallic tint/diffuse map (m_ch1*, m_ch2*)
_TEX_GLOSS = 2837404023  # t17.r gloss/lerp mask
_TEX_NRML = 4192733069  # badge_* normal map with alpha in .w

_TILE_OPAC = 1334899531  # CH1 opacity tiling
_TILE_GLOSS = 1711498804  # m_ch1normglossalphaemissive CBMP byte 120, [7].zw
_TILE_NRML = 2485952580  # badge_* normal/alpha tiling
_TILE_DIFF = 1972415244  # int_symbols / badge_ch1* diffuse tiling
_CH2_BLEND = "m_ch1norm_ch2gloss_sch1lerp"
_CH2_SCALE_U = 2675727233  # CBMP byte 128, [8].x
_CH2_SCALE_V = 3810360922  # CBMP byte 132, [8].y

_OPAC_SWITCH_BY_SHADER = {
    "ch1diffnormglossalphaemissive": _SW_USE_OPAC_CH1,
    "m_ch1normglossalphaemissive": _SW_USE_OPAC_CH1,
    "badge_ch1difgloss": _SW_USE_OPAC_CH1,
    "ch1diffnormglossalpha": _SW_USE_OPAC_CH1,
    "int_ch1_normdiffuseopacity": _SW_USE_OPAC_CH1,
    "int_ch1_dualsurface_diffuse": _SW_USE_OPAC_CH1,
    "badge_simplemetal": _SW_USE_OPAC_CH1,
    "int_ch1diffnormglossalpha": _SW_USE_OPAC_CH1,
    "badge_ch1difnormglossao": _SW_USE_OPAC_CH1,
    "m_ch1normglossalphaemissive_updated": _SW_USE_OPAC_CH1,
    "badge_metal_ch1normalglossopacitylocalao": _SW_USE_OPAC_CH1,
    "int_m_ch1normglossalphaemissive": _SW_USE_OPAC_CH1,
    "ch2diffnormglossalphaemissive": _SW_USE_OPAC_CH2,
    "m_ch2normglossalphaemissive": _SW_USE_OPAC_CH2,
    "int_m_ch2normglossalphaemissive": _SW_USE_OPAC_CH2,
    "carpaint_standard": _PAINT_OPAC_SW,
    "carpaint_pbc": _PAINT_OPAC_SW,
    _CH2_BLEND: _PAINT_OPAC_SW,
}

_BACKING_SHADERS = frozenset({"simplediffuse", "zeroblack"})
_BACKING_PARENTS = frozenset({"backfacinggeo", "zeroblack", "frame"})

# Packing constants: 16x16 solid cells survive 2 mip skips cleanly; 4px block-aligned
# guard borders prevent BC3 block and mip bleed across adjacent textured tiles.
_SWATCH_CELL = 16
_TILE_PAD = 4
_MAX_TILE_W = 512
_MAX_TILE_H = 256
_SRGB_TO_LINEAR = np.array([paint.srgb_to_linear(i / 255.0) for i in range(256)], dtype=np.float64)


def _read_v16_overrides_and_flags(stream) -> tuple[dict[str, bytes], dict[str, int]]:
    """Read both CarRenderModel11 v16 material arrays without mutating caller state."""
    stream.read_string()
    stream.seek(16 * 4 + 2, os.SEEK_CUR)
    stream.read_string()
    stream.seek(2 + 1 + 4, os.SEEK_CUR)
    overrides: dict[str, bytes] = {}
    for _ in range(stream.read_u32()):
        name = stream.read_string()
        size = stream.read_u32()
        overrides[name] = bytes(stream.read(size))
    flags: dict[str, int] = {}
    for _ in range(stream.read_u32()):
        name = stream.read_string()
        flags[name] = stream.read_u32()
    return overrides, flags


def bind(ns) -> None:
    """Capture caliper type-0 vectors and CarRenderModel11 v16 material overrides & flags."""
    parameter = ns["ShaderParameter"]
    orig_param = parameter.deserialize

    def param_deserialize(self, stream):
        orig_param(self, stream)
        if self.type == 0 and self.hash in _EXTRA_VEC_HASHES and not hasattr(self, "value"):
            end = stream.tell()
            self.value = struct.unpack("<4f", stream[end - 16 : end])

    parameter.deserialize = param_deserialize

    model = ns["CarRenderModel11"]
    orig_model = model.deserialize

    def model_deserialize(self, stream):
        start = stream.tell()
        orig_model(self, stream)
        if self.version == 16:
            end = stream.tell()
            stream.seek(start + 2)
            self.material_overrides, self.all_paint_flags = _read_v16_overrides_and_flags(stream)
            stream.seek(end)

    model.deserialize = model_deserialize


def parse_manufacturer_groups(data: bytes) -> dict[int, tuple[float, float, float]]:
    """Parse seq=0 finish colour layers (group_mask -> sRGB (r, g, b)) from ManufacturerColors.bin."""
    if len(data) < 44 or data[:6] != b"burG\x01\x01" or data[20:26] != b"LCNM\x01\x01":
        return {}
    pos, size, raw = struct.unpack_from("<III", data, 32)
    if pos != 44 or not size or size != raw or pos + size > len(data):
        return {}
    s = io.BytesIO(data[pos : pos + size])
    nseq = s.read(1)
    if not nseq or not nseq[0]:
        return {}
    nlayers = s.read(1)
    if not nlayers or not nlayers[0]:
        return {}
    groups: dict[int, tuple[float, float, float]] = {}
    for _ in range(nlayers[0]):
        rec = s.read(17)
        if len(rec) != 17:
            return {}
        group, r, g, b, length = struct.unpack("<I3fB", rec)
        ref = s.read(length)
        if len(ref) != length:
            return {}
        if all(math.isfinite(c) and 0.0 <= c <= 1.0 for c in (r, g, b)):
            groups[group] = (r, g, b)
    return groups


def stock_drum_axles(database: Path | None, ordinal: int) -> frozenset[str]:
    """Return {'front', 'rear'} axles marked 'Drum' in stock List_UpgradeBrakes."""
    if database is None or not Path(database).is_file():
        return frozenset()
    try:
        with contextlib.closing(sqlite3.connect(f"file:{Path(database).resolve().as_posix()}?mode=ro", uri=True)) as db:
            row = db.execute(
                """SELECT f.PartName, r.PartName
                     FROM List_UpgradeBrakes b
                     JOIN List_BrakeType f ON f.BrakeTypeID = b.FrontBrakeTypeID
                     JOIN List_BrakeType r ON r.BrakeTypeID = b.RearBrakeTypeID
                    WHERE b.Ordinal = ? AND b.IsStock = 1""",
                (ordinal,),
            ).fetchone()
    except sqlite3.Error:
        return frozenset()
    if row is None:
        return frozenset()
    drums = set()
    if row[0] == "Drum":
        drums.add("front")
    if row[1] == "Drum":
        drums.add("rear")
    return frozenset(drums)


def rotor_center_x(rotor_model, corner: str) -> float:
    """Read local X offset of the rotor disc centre bone (CarScene::BrakePart::InitLocalTransforms)."""
    bones = rotor_model.skeleton.bones
    by_name = {b.name: b for b in bones}
    for key in (f"rotor{corner}_center", "rotor_center", "rotorLF_center"):
        if key in by_name:
            return float(by_name[key].transform[3][0])
    for b in bones:
        if b.name.startswith("rotor") and b.name.endswith("_center"):
            return float(b.transform[3][0])
    return 0.0


def _vec3(fields: dict, key: int, default=(0.0, 0.0, 0.0)) -> tuple[float, float, float]:
    p = fields.get(key)
    val = getattr(p, "value", None)
    if val is None or len(val) < 3:
        return default
    return (float(val[0]), float(val[1]), float(val[2]))


def _mul3(a: tuple[float, float, float], b: tuple[float, float, float]) -> tuple[float, float, float]:
    return (a[0] * b[0], a[1] * b[1], a[2] * b[2])


def _lerp3(a: tuple[float, float, float], b: tuple[float, float, float], t: float) -> tuple[float, float, float]:
    return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t)


def _reflectance_to_srgb(diff: tuple[float, float, float], f0: tuple[float, float, float]) -> tuple[int, int, int]:
    """Normal-incidence linear reflectance R = diff * (1 - F0) + F0 -> sRGB uint8."""
    out = []
    for d, f in zip(diff, f0, strict=True):
        r = max(0.0, min(1.0, d * (1.0 - f) + f))
        out.append(round(paint.linear_to_srgb(r) * 255.0))
    return (out[0], out[1], out[2])


def _linear_to_srgb_rgb(lin: tuple[float, float, float]) -> tuple[int, int, int]:
    return tuple(round(paint.linear_to_srgb(max(0.0, min(1.0, c))) * 255.0) for c in lin)


def _load_dds_bytes(ns, path: str | None, cache: dict[str, bytes | None]) -> bytes | None:
    if not path:
        return None
    key = path.replace("\\", "/").casefold()
    if key in cache:
        return cache[key]
    try:
        tex = ns["Texture"].from_path(path)
        buf = bytes(tex.buffer) if tex is not None and getattr(tex, "buffer", None) else None
    except (KeyError, OSError, ValueError):
        buf = None
    cache[key] = buf
    return buf


def _decode_dds_rgba(data: bytes) -> tuple[np.ndarray, int | None] | None:
    """Decode a DX10 DDS swatchbin payload to (H, W, 4) uint8 RGBA and its DXGI format."""
    if len(data) < dds.DDS_HEADER_SIZE or data[:4] != b"DDS ":
        return None
    fmt = None
    buf = data
    if data[84:88] == b"DX10" and len(data) >= dds.DDS_HEADER_SIZE + 20:
        fmt = struct.unpack_from("<I", data, dds.DDS_HEADER_SIZE)[0]
        if fmt == 28:  # DXGI_FORMAT_R8G8B8A8_UNORM
            h, w = struct.unpack_from("<II", data, 12)
            start = dds.DDS_HEADER_SIZE + 20
            if len(data) < start + w * h * 4:
                return None
            return np.frombuffer(data, np.uint8, w * h * 4, start).reshape(h, w, 4).copy(), fmt
        if fmt == 81:  # DXGI_FORMAT_BC4_SNORM (e.g. POR_911TurboS_14)
            from dsfforza.convert.fh4 import signed_mask

            try:
                return np.asarray(signed_mask(data).convert("RGBA"), dtype=np.uint8), fmt
            except (ValueError, struct.error):
                return None
        if fmt in (72, 75, 78):  # BC1/2/3_UNORM_SRGB -> UNORM tag for Pillow
            arr = bytearray(data)
            struct.pack_into("<I", arr, dds.DDS_HEADER_SIZE, fmt - 1)
            buf = bytes(arr)
    try:
        im = Image.open(io.BytesIO(buf)).convert("RGBA")
    except (OSError, ValueError, NotImplementedError):
        return None
    return np.asarray(im, dtype=np.uint8), fmt


def _to_linear_rgb(rgb_u8: np.ndarray, dxgi_fmt: int | None) -> np.ndarray:
    if dxgi_fmt in (29, 72, 75, 78, 99):  # RGBA8 and BC1/2/3/7 UNORM_SRGB
        return _SRGB_TO_LINEAR[rgb_u8]
    return rgb_u8.astype(np.float64) / 255.0


def _decode_mask_channel(ns, path: str | None, *, channel: int, cache: dict) -> np.ndarray | None:
    """Decode an opacity mask to (H, W) uint8 from channel 0 (R, BC4/BC7) or 3 (A, RGBA8)."""
    data = _load_dds_bytes(ns, path, cache)
    if data is None:
        return None
    decoded = _decode_dds_rgba(data)
    if decoded is None:
        return None
    rgba, _ = decoded
    return rgba[:, :, channel].copy()


def _decode_diffuse_lin(ns, path: str | None, cache: dict) -> tuple[np.ndarray, np.ndarray] | None:
    """Decode a diffuse texture to (linear_rgb float64 (H,W,3), alpha uint8 (H,W))."""
    data = _load_dds_bytes(ns, path, cache)
    if data is None:
        return None
    decoded = _decode_dds_rgba(data)
    if decoded is None:
        return None
    rgba, fmt = decoded
    return _to_linear_rgb(rgba[:, :, :3], fmt), rgba[:, :, 3].copy()


def _mean_texture_lin(ns, path: str | None, cache: dict) -> tuple[float, float, float] | None:
    dec = _decode_diffuse_lin(ns, path, cache)
    if dec is None:
        return None
    mean = dec[0].mean(axis=(0, 1))
    return (float(mean[0]), float(mean[1]), float(mean[2]))


def _mean_mask(ns, path: str | None, cache: dict) -> float | None:
    mask = _decode_mask_channel(ns, path, channel=0, cache=cache)
    if mask is None:
        return None
    return float(mask.mean()) / 255.0


def _is_skipped_material(mat) -> bool:
    slot = mat.name.lower().split("|")[0]
    shader = (getattr(mat.params, "shader_name", None) or "").lower()
    if slot == "nodraw" or shader == "nodraw" or not shader:
        return True
    if slot == "backfacinggeo" or slot.endswith("_backfacinggeo"):
        parent = getattr(mat, "parent_material", None) or ""
        stem = parent.replace("\\", "/").rsplit("/", 1)[-1].lower().removesuffix(".materialbin")
        if shader in _BACKING_SHADERS or stem in _BACKING_PARENTS:
            return True
    return False


def _is_opac_on(shader: str, fields: dict, render_pass: int) -> bool:
    if shader == "int_symbols":
        return True
    sw = _OPAC_SWITCH_BY_SHADER.get(shader)
    if sw is not None:
        val = getattr(fields.get(sw), "value", None)
        if val is True:
            return True
    return bool(render_pass & 0x20)


def _mfr_finish_rgb(mask: int | None, mfr_groups: dict[int, tuple[float, float, float]]) -> tuple[int, int, int] | None:
    if not mask or not mfr_groups:
        return None
    for group, rgb in mfr_groups.items():
        if group & mask:
            return (round(rgb[0] * 255.0), round(rgb[1] * 255.0), round(rgb[2] * 255.0))
    return None


def _carpaint_linear(fields: dict) -> tuple[float, float, float]:
    if getattr(fields.get(_PAINT_UNIQUE_SW), "value", False) is True and _PAINT_UNIQUE_COL in fields:
        return _vec3(fields, _PAINT_UNIQUE_COL)
    if getattr(fields.get(_PAINT_GROUP_SW), "value", False) is True and _PAINT_GROUP_COL in fields:
        return _vec3(fields, _PAINT_GROUP_COL)
    return _vec3(fields, _PAINT_BASE_COL)


def _ch2_blend(ns, fields: dict, cache: dict) -> tuple[tuple, np.ndarray] | None:
    """CarLightScenario PS 139-149. Both samples use the same wrapped TEXCOORD1."""
    mask_path = getattr(fields.get(_TEX_GLOSS), "path", None)
    mask = _decode_mask_channel(ns, mask_path, channel=0, cache=cache)
    if mask is None:
        return None
    low = _vec3(fields, _F0_FIRST)
    scale = _vec3(fields, _F0_SCALE)
    weight = mask[:, :, None].astype(np.float64) / 255.0
    if getattr(fields.get(_SW_CH2_DIFF), "value", False):
        from dsfforza.convert.fh4_badge_bake import _sample

        path = getattr(fields.get(_TEX_RTINT), "path", None)
        decoded = _decode_diffuse_lin(ns, path, cache)
        if decoded is None:
            return None
        tint = decoded[0]
        shape = tuple(map(max, mask.shape, tint.shape[:2]))
        colour = _sample(tint, shape, clamp=False)
        weight = _sample(weight, shape, clamp=False)
        source = path.casefold()
    else:
        source = _vec3(fields, _F0_COLOR)
        colour = np.asarray(source)
    # No LERP switch on this shader. D = 0, so the tile is just linear F0.
    f0 = low + weight * (colour * scale - low)
    return (_CH2_BLEND, mask_path.casefold(), low, source, scale), f0


def _eval_metal_f0(ns, shader: str, fields: dict, cache: dict) -> tuple[int, int, int]:
    if shader == _CH2_BLEND and (blend := _ch2_blend(ns, fields, cache)) is not None:
        return _linear_to_srgb_rgb(blend[1].mean(axis=(0, 1)))
    if shader in ("m_ch2normglossalphaemissive", "int_m_ch2normglossalphaemissive", "int_ch2_dualmetal_rtintmap"):
        base_col = _vec3(fields, _F0_COLOR, (1.0, 1.0, 1.0))
        if getattr(fields.get(_SW_CH2_DIFF), "value", False) is True:
            t_mean = _mean_texture_lin(ns, getattr(fields.get(_TEX_RTINT), "path", None), cache)
            if t_mean is not None:
                base_col = t_mean
        f0 = _mul3(base_col, _vec3(fields, _F0_SCALE, (0.5, 0.5, 0.5)))
        if getattr(fields.get(_SW_CH2_LERP), "value", False) is True:
            t = _mean_mask(ns, getattr(fields.get(_TEX_GLOSS), "path", None), cache)
            f0 = _lerp3(_vec3(fields, _F0_FIRST, f0), f0, 0.5 if t is None else t)
        return _reflectance_to_srgb((0.0, 0.0, 0.0), f0)
    f0 = _mul3(_vec3(fields, _F0_COLOR, (1.0, 1.0, 1.0)), _vec3(fields, _F0_SCALE, (0.5, 0.5, 0.5)))
    if getattr(fields.get(_SW_CH1_LERP), "value", False) is True:
        t = _mean_mask(ns, getattr(fields.get(_TEX_GLOSS), "path", None), cache)
        f0 = _lerp3(_vec3(fields, _F0_FIRST, f0), f0, 0.5 if t is None else t)
    return _reflectance_to_srgb((0.0, 0.0, 0.0), f0)


def _eval_simple_opaque(shader: str, fields: dict) -> tuple[int, int, int] | None:
    if shader == "ext_simplemetal":
        f0 = _mul3(_vec3(fields, _F0_COLOR, (1.0, 1.0, 1.0)), _vec3(fields, _F0_SIMPLE, (0.5, 0.5, 0.5)))
        return _reflectance_to_srgb((0.0, 0.0, 0.0), f0)
    if shader == "ambakes_genericmaterials":
        f0 = _mul3(_vec3(fields, _F0_SCALE, (1.0, 1.0, 1.0)), _vec3(fields, _F0_AMBAKES, (0.04, 0.04, 0.04)))
        return _reflectance_to_srgb(_vec3(fields, _DIFF_CH2), f0)
    if shader in ("carpaint_standard", "carpaint_pbc"):
        return _linear_to_srgb_rgb(_carpaint_linear(fields))
    if shader in (
        "simplediffuse",
        "int_simplediffuse",
        "int_ch2_simplenormalao_glossvar",
        "int_ch2_simplenormalao_glossvar_001",
    ):
        f0 = _vec3(fields, _F0_SIMPLE, (0.04, 0.04, 0.04))
        if shader == "int_simplediffuse":
            # PS 107, 1027-1028, 1038-1039: C1*C2 in both Schlick and C0*(1-F0).
            f0 = _mul3(f0, _vec3(fields, _F0_COLOR, (1.0, 1.0, 1.0)))
        elif shader == "int_ch2_simplenormalao_glossvar" and _F0_AMBAKES in fields:
            f0 = _mul3(f0, _vec3(fields, _F0_AMBAKES, (1.0, 1.0, 1.0)))
        return _reflectance_to_srgb(_vec3(fields, _DIFF_SIMPLE), f0)
    if shader in ("int_ch2_simple_glossvar_001", "int_ch2_simple_glossvar_002"):
        return _reflectance_to_srgb(_vec3(fields, _DIFF_GLOSSVAR), _vec3(fields, _F0_GLOSSVAR, (0.04, 0.04, 0.04)))
    if shader == "clc_metalch2normalch1mask":
        # Clean stock PS 148-211, 800-829, 1847-1858. C16.xz select constants
        # on every caliper. The shader mixes diffuse and tinted specular directly.
        spec = _mul3(_vec3(fields, _F0_SIMPLE), _vec3(fields, _CLC_TINT))
        return _linear_to_srgb_rgb(_lerp3(_vec3(fields, _DIFF_GLOSSVAR), spec, fields[_CLC_WEIGHT].value))
    if shader == "clc_ch2norm_ch1knockoutmask":
        # PS 667-673, 697-708, 728-729, 1700-1711: clean, C10.x off.
        # Schlick starts at C0, C1 tints the specular result. No diffuse.
        return _linear_to_srgb_rgb(_mul3(_vec3(fields, _F0_SIMPLE), _vec3(fields, _DIFF_SIMPLE)))
    if shader == "rotor":
        f0 = _lerp3(_vec3(fields, _F0_FIRST, (0.1, 0.1, 0.1)), _vec3(fields, _F0_SCALE, (0.55, 0.55, 0.55)), 0.5)
        return _reflectance_to_srgb((0.0, 0.0, 0.0), f0)
    return None


def evaluate_opaque_swatch(
    ns,
    shader: str,
    fields: dict,
    *,
    paint_mask: int | None = None,
    mfr_groups: dict[int, tuple[float, float, float]] | None = None,
    tex_cache: dict | None = None,
) -> tuple[int, int, int]:
    """Evaluate normal-incidence sRGB swatch from confirmed-static CarLightScenario.pc.pso."""
    if finish := _mfr_finish_rgb(paint_mask, mfr_groups or {}):
        return finish
    cache = {} if tex_cache is None else tex_cache

    if shader in ("ch2diffnormglossalphaemissive", "ch1diffnormglossalpha", "ch1diffnormglossalphaemissive"):
        diff_key = _DIFF_CH2 if shader == "ch2diffnormglossalphaemissive" else _DIFF_CH1
        f0 = _mul3(_vec3(fields, _F0_COLOR, (1.0, 1.0, 1.0)), _vec3(fields, _F0_SCALE, (0.04, 0.04, 0.04)))
        return _reflectance_to_srgb(_vec3(fields, diff_key), f0)
    if shader in (
        "m_ch2normglossalphaemissive",
        "int_m_ch2normglossalphaemissive",
        "int_ch2_dualmetal_rtintmap",
        "m_ch1normglossalphaemissive",
        _CH2_BLEND,
        "int_m_ch1normglossalphaemissive",
    ):
        return _eval_metal_f0(ns, shader, fields, cache)
    if shader == "ch1ch2normlerpch1glossdiff":
        # Confirmed-static PSO lines 144-150: r7 = [3]*[4] (optionally lerped from [2] if [15].y),
        # then unconditionally F0 = lerp(r7, 0.04, 0.5).
        f0 = _mul3(_vec3(fields, _F0_SCALE, (1.0, 1.0, 1.0)), _vec3(fields, _F0_AMBAKES, (1.0, 1.0, 1.0)))
        if getattr(fields.get(_SW_CH1_LERP), "value", False) is True:
            f0 = _lerp3(_vec3(fields, _F0_FIRST, (0.04, 0.04, 0.04)), f0, 0.5)
        return _reflectance_to_srgb(_vec3(fields, _DIFF_CH2), _lerp3(f0, (0.04, 0.04, 0.04), 0.5))
    if (simple := _eval_simple_opaque(shader, fields)) is not None:
        return simple
    for dk in (_DIFF_CH2, _DIFF_CH1, _DIFF_SIMPLE, _DIFF_GLOSSVAR, _PAINT_BASE_COL):
        if dk in fields:
            return _reflectance_to_srgb(_vec3(fields, dk), (0.04, 0.04, 0.04))
    return (128, 128, 128)


def _compose_rgba_tile(
    rgb_lin: np.ndarray, f0: tuple[float, float, float] | np.ndarray, alpha: np.ndarray
) -> np.ndarray:
    """Combine linear diffuse RGB, constant or per-pixel F0, and uint8 alpha into sRGB RGBA uint8."""
    h, w = alpha.shape
    if rgb_lin.shape[:2] != (h, w):
        pil = Image.fromarray(np.rint(np.clip(rgb_lin, 0.0, 1.0) * 255.0).astype(np.uint8), mode="RGB").resize(
            (w, h), Image.Resampling.BILINEAR
        )
        rgb_lin = np.asarray(pil, dtype=np.float64) / 255.0
    f0_arr = np.asarray(f0, dtype=np.float64)
    r_fh4 = np.clip(rgb_lin * (1.0 - f0_arr) + f0_arr, 0.0, 1.0)
    out = np.empty((h, w, 4), dtype=np.uint8)
    out[:, :, :3] = np.rint(255.0 * paint.encode_srgb(r_fh4))
    out[:, :, 3] = alpha
    return out


def _solid_mask_tile(rgb_srgb: tuple[int, int, int], alpha: np.ndarray) -> np.ndarray:
    h, w = alpha.shape
    out = np.empty((h, w, 4), dtype=np.uint8)
    out[:, :, :3] = rgb_srgb
    out[:, :, 3] = alpha
    return out


def _tiling(fields: dict, key: int | None) -> tuple[float, float] | None:
    if key is None:
        return (1.0, 1.0)
    val = getattr(fields.get(key), "value", (1.0, 1.0))
    if not isinstance(val, (tuple, list)) or len(val) < 2:
        return (1.0, 1.0)
    tu, tv = float(val[0]), float(val[1])
    if not (math.isfinite(tu) and math.isfinite(tv) and tu > 0.0 and tv > 0.0):
        return None
    return (tu, tv)


def decode_textured_opaque(
    ns, shader: str, fields: dict, tex_cache: dict
) -> tuple[tuple, np.ndarray, tuple[float, float]] | None:
    """Decode opaque CH1 diffuse textures and CH2 metal blends."""
    if shader == _CH2_BLEND:
        blend = _ch2_blend(ns, fields, tex_cache)
        if blend is None:
            return None
        key, f0 = blend
        tiling = tuple(getattr(fields.get(k), "value", 1.0) for k in (_CH2_SCALE_U, _CH2_SCALE_V))
        alpha = np.full(f0.shape[:2], 255, dtype=np.uint8)
        return key, _compose_rgba_tile(f0, (0.0, 0.0, 0.0), alpha), tiling
    if shader == "carpaint_standard" and getattr(fields.get(_PAINT_DIFF_SW), "value", False) is True:
        path = getattr(fields.get(_PAINT_DIFF_TEX), "path", None)
        dec = _decode_diffuse_lin(ns, path, tex_cache)
        if dec is None:
            return None
        lin, _ = dec
        h, w = lin.shape[:2]
        out = np.empty((h, w, 4), dtype=np.uint8)
        out[:, :, :3] = np.rint(255.0 * paint.encode_srgb(np.clip(lin, 0.0, 1.0)))
        out[:, :, 3] = 255
        return ("opaque_tex", shader, path.casefold()), out, (1.0, 1.0)
    if shader in ("ch1diffnormglossalpha", "ch1diffnormglossalphaemissive") and (
        getattr(fields.get(_SW_BASE_MAP), "value", False) is True
    ):
        path = getattr(fields.get(_TEX_DIFF), "path", None)
        dec = _decode_diffuse_lin(ns, path, tex_cache)
        if dec is None:
            return None
        lin, _ = dec
        f0 = _mul3(_vec3(fields, _F0_COLOR, (1.0, 1.0, 1.0)), _vec3(fields, _F0_SCALE, (0.04, 0.04, 0.04)))
        alpha = np.full(lin.shape[:2], 255, dtype=np.uint8)
        return ("opaque_tex", shader, path.casefold(), f0), _compose_rgba_tile(lin, f0, alpha), (1.0, 1.0)
    return None


def _cutout_ch1_diff(ns, shader: str, fields: dict, finish, cache: dict):
    tiling = _tiling(fields, _TILE_OPAC)
    mask_path = getattr(fields.get(_TEX_OPAC), "path", None)
    if tiling is None or not mask_path:
        return None
    alpha = _decode_mask_channel(ns, mask_path, channel=0, cache=cache)
    if alpha is None:
        return None
    f0 = _mul3(_vec3(fields, _F0_COLOR, (1.0, 1.0, 1.0)), _vec3(fields, _F0_SCALE, (0.04, 0.04, 0.04)))
    if finish is None and getattr(fields.get(_SW_BASE_MAP), "value", False) is True:
        diff_path = getattr(fields.get(_TEX_DIFF), "path", None)
        if (dec := _decode_diffuse_lin(ns, diff_path, cache)) is not None:
            return (
                ("cutout_diff", shader, mask_path.casefold(), diff_path.casefold(), f0),
                _compose_rgba_tile(dec[0], f0, alpha),
                tiling,
            )
    rgb = finish or _reflectance_to_srgb(_vec3(fields, _DIFF_CH1), f0)
    return ("cutout_solid", rgb, mask_path.casefold()), _solid_mask_tile(rgb, alpha), tiling


def _ch1_masks(alpha: np.ndarray, opacity_uv: tuple, gloss: np.ndarray, gloss_uv: tuple):
    """Bake one common wrap period at the finer mip-zero spacing on each axis."""
    from dsfforza.convert.fh4_badge_bake import _sample

    # PS 193-194, 874-876: TEXCOORD0 * C7.zw and * C9.xy, both S1[1].
    if opacity_uv != gloss_uv:
        # Reduce the frequency ratio to whole repeats before wrapping mesh UVs.
        ratios = tuple(Fraction(g) / Fraction(a) for a, g in zip(opacity_uv, gloss_uv, strict=True))
        a_reps = tuple(r.denominator for r in reversed(ratios))  # array order (v, u)
        g_reps = tuple(r.numerator for r in reversed(ratios))
        # Nearly equal floats can require millions of repeats. Only expand
        # distinct scales if their common period fits the atlas tile budget.
        for mask, repeats in ((alpha, a_reps), (gloss, g_reps)):
            if mask.shape[0] * repeats[0] > _MAX_TILE_H or mask.shape[1] * repeats[1] > _MAX_TILE_W:
                return None
        alpha = np.tile(alpha, a_reps)
        gloss = np.tile(gloss, g_reps)
        opacity_uv = tuple(a / r.denominator for a, r in zip(opacity_uv, ratios, strict=True))
    shape = tuple(map(max, alpha.shape, gloss.shape))
    if alpha.shape != shape:
        coverage = _sample(alpha[:, :, None].astype(np.float64), shape, clamp=False)
        alpha = np.rint(coverage[:, :, 0]).astype(np.uint8)
    weight = _sample(gloss[:, :, None] / 255.0, shape, clamp=False)
    return alpha, weight, opacity_uv


def _cutout_ch1_metal(ns, shader: str, fields: dict, finish, cache: dict):
    tiling = _tiling(fields, _TILE_OPAC)
    mask_path = getattr(fields.get(_TEX_OPAC), "path", None)
    if tiling is None or not mask_path:
        return None
    alpha = _decode_mask_channel(ns, mask_path, channel=0, cache=cache)
    if alpha is None:
        return None
    if finish is None and getattr(fields.get(_SW_METAL_DIFF), "value", False) is True:
        rt_path = getattr(fields.get(_TEX_RTINT), "path", None)
        if (dec := _decode_diffuse_lin(ns, rt_path, cache)) is not None:
            scale = np.asarray(_vec3(fields, _F0_SCALE, (1.0, 1.0, 1.0)), dtype=np.float64)
            return (
                ("cutout_m_diff", mask_path.casefold(), rt_path.casefold(), tuple(scale)),
                _compose_rgba_tile(dec[0] * scale, (0.0, 0.0, 0.0), alpha),
                tiling,
            )
    f0 = _mul3(_vec3(fields, _F0_COLOR, (1.0, 1.0, 1.0)), _vec3(fields, _F0_SCALE, (0.5, 0.5, 0.5)))
    if shader == "m_ch1normglossalphaemissive" and finish is None and getattr(fields.get(_SW_CH1_LERP), "value", False):
        gloss_path = getattr(fields.get(_TEX_GLOSS), "path", None)
        gloss_uv = _tiling(fields, _TILE_GLOSS)
        gloss = _decode_mask_channel(ns, gloss_path, channel=0, cache=cache)
        if gloss_uv is not None and gloss is not None and (masks := _ch1_masks(alpha, tiling, gloss, gloss_uv)):
            # PS 186-198: C14.y off on every stock C14.z cutout. T17.r
            # is linear BC4_UNORM and weights C1*C2 regardless of brightness.
            first = _vec3(fields, _F0_FIRST, f0)
            key = ("cutout_ch1_lerp", mask_path.casefold(), tiling, gloss_path.casefold(), gloss_uv, first, f0)
            coverage, weight, common_uv = masks
            metal = first + weight * (np.asarray(f0) - first)
            return key, _compose_rgba_tile(metal, (0.0, 0.0, 0.0), coverage), common_uv
    rgb = finish or _reflectance_to_srgb((0.0, 0.0, 0.0), f0)
    return ("cutout_solid", rgb, mask_path.casefold()), _solid_mask_tile(rgb, alpha), tiling


def _cutout_badge_nrml(ns, shader: str, fields: dict, finish, cache: dict):
    tiling = _tiling(fields, _TILE_NRML)
    nrml_path = getattr(fields.get(_TEX_NRML), "path", None)
    if tiling is None or not nrml_path:
        return None
    alpha = _decode_mask_channel(ns, nrml_path, channel=3, cache=cache)
    if alpha is None:
        return None
    if shader == "badge_ch1difnormglossao":
        f0_hi = _mul3(_vec3(fields, _F0_COLOR, (1.0, 1.0, 1.0)), _vec3(fields, _F0_SCALE, (0.04, 0.04, 0.04)))
        lerp_on = getattr(fields.get(_SW_CH1_LERP), "value", False) is True
        f0_lo = _vec3(fields, _F0_FIRST, (0.04, 0.04, 0.04)) if lerp_on else None
        base_on = getattr(fields.get(_SW_BASE_MAP), "value", False) is True
        if finish is None and (base_on or lerp_on):
            diff_path = getattr(fields.get(_TEX_DIFF), "path", None)
            if (dec := _decode_diffuse_lin(ns, diff_path, cache)) is not None:
                h, w = alpha.shape
                const_diff = None if base_on else _vec3(fields, _DIFF_CH1)
                if base_on:
                    diff_lin = np.clip(dec[0], 0.02, 0.75)
                else:
                    diff_lin = np.broadcast_to(np.clip(np.asarray(const_diff, dtype=np.float64), 0.02, 0.75), (h, w, 3))
                if lerp_on and f0_lo is not None:
                    w_u8 = dec[1]
                    if w_u8.shape != (h, w):
                        w_u8 = np.asarray(Image.fromarray(w_u8, mode="L").resize((w, h), Image.Resampling.BILINEAR))
                    wt = w_u8.astype(np.float64)[:, :, None] / 255.0
                    f0 = np.asarray(f0_lo, dtype=np.float64) * (1.0 - wt) + np.asarray(f0_hi, dtype=np.float64) * wt
                else:
                    f0 = f0_hi
                key = (
                    "cutout_badge_diff",
                    nrml_path.casefold(),
                    diff_path.casefold(),
                    base_on,
                    const_diff,
                    lerp_on,
                    f0_lo,
                    f0_hi,
                )
                return key, _compose_rgba_tile(diff_lin, f0, alpha), tiling
        rgb = finish or _reflectance_to_srgb(_vec3(fields, _DIFF_CH1), f0_hi)
        return ("cutout_nrml", rgb, nrml_path.casefold()), _solid_mask_tile(rgb, alpha), tiling
    if finish is not None:
        rgb = finish
    elif (
        shader == "badge_metal_ch1normalglossopacitylocalao"
        or getattr(fields.get(_SW_METAL_MODE), "value", False) is True
    ):
        f0 = _mul3(_vec3(fields, _F0_COLOR, (1.0, 1.0, 1.0)), _vec3(fields, _F0_SCALE, (0.5, 0.5, 0.5)))
        rgb = _reflectance_to_srgb((0.0, 0.0, 0.0), f0)
    else:
        rgb = _reflectance_to_srgb(_vec3(fields, _DIFF_CH1), (0.04, 0.04, 0.04))
    return ("cutout_nrml", rgb, nrml_path.casefold()), _solid_mask_tile(rgb, alpha), tiling


def _cutout_int_ch1(ns, shader: str, fields: dict, finish, cache: dict):
    tiling = _tiling(fields, _TILE_OPAC)
    mask_path = getattr(fields.get(_TEX_OPAC), "path", None)
    if tiling is None or not mask_path:
        return None
    alpha = _decode_mask_channel(ns, mask_path, channel=0, cache=cache)
    if alpha is None:
        return None
    if shader == "int_ch1_dualsurface_diffuse":
        f0 = _mul3(_vec3(fields, _F0_COLOR, (1.0, 1.0, 1.0)), _vec3(fields, _F0_DUAL_S, (0.5, 0.5, 0.5)))
        rgb = finish or _reflectance_to_srgb(_vec3(fields, _DIFF_SIMPLE), f0)
        return ("cutout_solid", rgb, mask_path.casefold()), _solid_mask_tile(rgb, alpha), tiling
    if finish is None and getattr(fields.get(_SW_NDO_DIFF), "value", False) is True:
        diff_path = getattr(fields.get(_PAINT_DIFF_TEX), "path", None)
        if (dec := _decode_diffuse_lin(ns, diff_path, cache)) is not None:
            return (
                ("cutout_ndo_diff", mask_path.casefold(), diff_path.casefold()),
                _compose_rgba_tile(dec[0], _vec3(fields, _F0_INT_NDO, (0.04, 0.04, 0.04)), alpha),
                tiling,
            )
    if finish is not None:
        rgb = finish
    elif getattr(fields.get(_SW_METAL_MODE), "value", False) is True:
        f0 = _mul3(_vec3(fields, _F0_INT_NDO_C, (1.0, 1.0, 1.0)), _vec3(fields, _F0_INT_NDO_S, (0.5, 0.5, 0.5)))
        rgb = _reflectance_to_srgb((0.0, 0.0, 0.0), f0)
    else:
        rgb = _reflectance_to_srgb(_vec3(fields, _DIFF_CH1), _vec3(fields, _F0_INT_NDO, (0.04, 0.04, 0.04)))
    return ("cutout_solid", rgb, mask_path.casefold()), _solid_mask_tile(rgb, alpha), tiling


def _cutout_paint_or_symbols(ns, shader: str, fields: dict, finish, cache: dict):
    if shader == "int_symbols":
        tiling = _tiling(fields, _TILE_DIFF)
        diff_path = getattr(fields.get(_TEX_DIFF), "path", None)
        dec = _decode_diffuse_lin(ns, diff_path, cache) if (tiling is not None and diff_path) else None
        if dec is None:
            return None
        lin, alpha = dec
        return ("cutout_symbols", diff_path.casefold()), _compose_rgba_tile(lin, (0.0, 0.0, 0.0), alpha), tiling
    use_diff = getattr(fields.get(_PAINT_DIFF_SW), "value", False) is True or (
        getattr(fields.get(_PAINT_USE_DIFF_A), "value", False) is True
    )
    if use_diff:
        diff_path = getattr(fields.get(_PAINT_DIFF_TEX), "path", None)
        dec = _decode_diffuse_lin(ns, diff_path, cache) if diff_path else None
        if dec is None:
            return None
        return (
            ("cutout_paint_diff", diff_path.casefold()),
            _compose_rgba_tile(dec[0], (0.0, 0.0, 0.0), dec[1]),
            (1.0, 1.0),
        )
    mask_path = getattr(fields.get(_PAINT_OPAC_TEX), "path", None)
    alpha = _decode_mask_channel(ns, mask_path, channel=0, cache=cache) if mask_path else None
    if alpha is None:
        return None
    rgb = finish or _linear_to_srgb_rgb(_carpaint_linear(fields))
    return ("cutout_solid", rgb, mask_path.casefold()), _solid_mask_tile(rgb, alpha), (1.0, 1.0)


def decode_cutout_tile(
    ns,
    shader: str,
    fields: dict,
    *,
    paint_mask: int | None = None,
    mfr_groups: dict[int, tuple[float, float, float]] | None = None,
    tex_cache: dict | None = None,
) -> tuple[tuple, np.ndarray, tuple[float, float]] | None:
    """Decode an opac_on / alpha-tested caliper draw into (dedup_key, rgba_u8, tiling), or None to skip."""
    cache = {} if tex_cache is None else tex_cache
    finish = _mfr_finish_rgb(paint_mask, mfr_groups or {})

    if shader in (
        "ch1diffnormglossalphaemissive",
        "badge_ch1difgloss",
        "ch1diffnormglossalpha",
        "int_ch1diffnormglossalpha",
    ):
        return _cutout_ch1_diff(ns, shader, fields, finish, cache)
    if shader in (
        "m_ch1normglossalphaemissive",
        "m_ch1normglossalphaemissive_updated",
        "int_m_ch1normglossalphaemissive",
    ):
        return _cutout_ch1_metal(ns, shader, fields, finish, cache)
    if shader in ("badge_simplemetal", "badge_ch1difnormglossao", "badge_metal_ch1normalglossopacitylocalao"):
        return _cutout_badge_nrml(ns, shader, fields, finish, cache)
    if shader in ("int_ch1_normdiffuseopacity", "int_ch1_dualsurface_diffuse"):
        return _cutout_int_ch1(ns, shader, fields, finish, cache)
    if shader in ("carpaint_standard", "int_symbols"):
        return _cutout_paint_or_symbols(ns, shader, fields, finish, cache)
    return None


@dataclass
class _PendingDraw:
    corner: str
    lod: int
    material: str  # "caliper" or "brake_badge"
    xyz: np.ndarray  # (N, 3) float64
    normals: np.ndarray  # (N, 3) float64
    indices: np.ndarray  # (3*M,) int64
    uv: np.ndarray | None  # (N, 2) float64 in [0, 1]^2 for textured tiles, None for solid swatch
    swatch: tuple[int, int, int] | None = None
    tile_key: tuple | None = None


def _shrink_tile(rgba: np.ndarray, *, max_w: int = _MAX_TILE_W, max_h: int = _MAX_TILE_H) -> np.ndarray:
    h, w = rgba.shape[:2]
    tw, th = w, h
    while (tw > max_w or th > max_h) and tw >= 8 and th >= 8:
        tw //= 2
        th //= 2
    if (tw, th) == (w, h):
        return rgba
    return np.asarray(Image.fromarray(rgba, mode="RGBA").resize((tw, th), Image.Resampling.LANCZOS), dtype=np.uint8)


def _try_pack(
    sized_tiles: dict[tuple, np.ndarray],
    swatches: list[tuple[int, int, int]],
    candidates: list[tuple[int, int]],
):
    from dsfforza.convert import dsf_materials as dm

    ordered = sorted(sized_tiles.items(), key=lambda kv: (-kv[1].shape[0] * kv[1].shape[1], str(kv[0])))
    for cw, ch in candidates:
        items: list[tuple[str, object, int, int, int, int]] = []
        fits = True
        for k, im in ordered:
            th, tw = im.shape[:2]
            # Full-axis tiles wrap into themselves under D3DTADDRESS_WRAP at every mip, needing no guard pad on that axis.
            px = 0 if tw == cw else _TILE_PAD
            py = 0 if th == ch else _TILE_PAD
            pw = ((tw + 3) // 4) * 4 + 2 * px
            ph = ((th + 3) // 4) * 4 + 2 * py
            if pw > cw or ph > ch:
                fits = False
                break
            items.append(("tile", k, pw, ph, px, py))
        if not fits:
            continue
        for rgb in swatches:
            items.append(("swatch", rgb, _SWATCH_CELL, _SWATCH_CELL, 0, 0))
        if sum(w * h for _, _, w, h, _, _ in items) > cw * ch:
            continue
        pos = dm.skyline_pack([[w, h] for _, _, w, h, _, _ in items], cw, ch)
        if pos is not None:
            return cw, ch, items, pos
    return None


def _pack_atlas(
    swatches: list[tuple[int, int, int]],
    tiles: dict[tuple, np.ndarray],
) -> tuple[bytes, dict[tuple[int, int, int], tuple[float, float]], dict[tuple, tuple[int, int, int, int, int, int]]]:
    """Pack solid swatches + padded textured tiles into the smallest power-of-two sRGB DXT5 DDS."""
    sized_tiles = {k: _shrink_tile(im) for k, im in tiles.items()}
    # Candidate power-of-two canvases from 64x64 up to 2048x1024, smallest area first.
    candidates = sorted(
        (
            (1 << pw, 1 << ph)
            for pw in range(6, 12)
            for ph in range(6, 12)
            if (1 << pw) >= (1 << ph) // 2 and (1 << ph) >= (1 << pw) // 4
        ),
        key=lambda wh: (wh[0] * wh[1], max(wh), wh[1]),
    )
    packed = _try_pack(sized_tiles, swatches, candidates)
    if packed is None:
        # Halve tiles once more if an extraordinary car had many large textures.
        sized_tiles = {k: _shrink_tile(im, max_w=256, max_h=128) for k, im in sized_tiles.items()}
        packed = _try_pack(sized_tiles, swatches, [(1024, 1024), (2048, 1024), (2048, 2048)])
        if packed is None:
            raise ValueError("FH4 caliper atlas overflow")
    width, height, items, placed = packed

    canvas = np.zeros((height, width, 4), dtype=np.uint8)
    swatch_uv: dict[tuple[int, int, int], tuple[float, float]] = {}
    tile_rect: dict[tuple, tuple[int, int, int, int, int, int]] = {}

    for (kind, key, bw, bh, px, py), (x, y) in zip(items, placed, strict=True):
        if kind == "swatch":
            canvas[y : y + bh, x : x + bw, :3] = key
            canvas[y : y + bh, x : x + bw, 3] = 255
            swatch_uv[key] = ((x + bw * 0.5) / width, (y + bh * 0.5) / height)
        else:
            im = sized_tiles[key]
            th, tw = im.shape[:2]
            # Wrap-replicate into the guard border (matching FH4 LinearWrap S1[1]).
            ys = (np.arange(-py, bh - py) % th)[:, None]
            xs = np.arange(-px, bw - px) % tw
            canvas[y : y + bh, x : x + bw] = im[ys, xs]
            tile_rect[key] = (x + px, y + py, tw, th, width, height)

    blob = bytearray(dds.dds_file(canvas.tobytes(), width, height, fourcc=b"DXT5"))
    # DSF sRGB texture flag (DDS_HEADER.dwCaps |= 0x8000, Driver.exe 0xbc017e -> 0xbc3b2c).
    struct.pack_into("<I", blob, 108, struct.unpack_from("<I", blob, 108)[0] | 0x8000)
    return bytes(blob), swatch_uv, tile_rect


def _apply_tile_uv(uv: np.ndarray, rect: tuple[int, int, int, int, int, int]) -> list[tuple[float, float]]:
    """Map [0, 1]^2 tile UVs (top-left origin) into inset atlas UVs."""
    tx, ty, tw, th, aw, ah = rect
    u = np.clip(uv[:, 0] * tw, 0.5, tw - 0.5)
    v = np.clip(uv[:, 1] * th, 0.5, th - 0.5)
    return list(zip(((tx + u) / aw).tolist(), ((ty + v) / ah).tolist(), strict=True))


def _tile_wrap_mesh(xyz: np.ndarray, normals: np.ndarray, indices: np.ndarray, uv_src: np.ndarray):
    """Wrap source UVs (top-left origin) into [0, 1]^2, splitting triangles at whole-tile edges."""
    from dsfforza.convert.fh4 import tiled_uv

    if np.all((uv_src >= 0.0) & (uv_src <= 1.0)):
        return xyz, normals, indices, uv_src
    # Shift wholly-contained shifted tiles before splitting; avoid blowing up wildly tiling meshes.
    tris = indices.reshape(-1, 3)
    tri_uv = uv_src[tris]
    span = np.ptp(tri_uv, axis=1)
    if (span > 4.0).any():
        # Clamp extreme wrap spans to [0, 1] modulo per-triangle anchor to keep triangle count bounded.
        anchor = np.floor(tri_uv.mean(axis=1))
        pts = xyz[tris].reshape(-1, 3)
        nrm = normals[tris].reshape(-1, 3)
        uv_wrapped = np.clip((tri_uv - anchor[:, None, :]).reshape(-1, 2), 0.0, 1.0)
        return pts, nrm, np.arange(len(pts), dtype=np.int64), uv_wrapped
    return tiled_uv(xyz, normals, indices, uv_src)


def _spindle_x_for_axle(lib, scene, hidden, *, rear: bool) -> float | None:
    """Resolve the wheel local spindle X exactly as fh4._wheel_models does."""
    from dsfforza.convert import fh4

    bone, single = fh4._axle_binding(hidden, "R" if rear else "F")
    wheel = next((m for m in scene.part_wheels.models if fh4.spindle(m.bone_name) == bone), None)
    if wheel is None:
        return None
    if not single and (wheel.draw_groups & fh4.EXTERIOR):
        model = lib.model(lib.read(wheel.path))
        spindles = [float(b.transform[3][0]) for b in model.skeleton.bones if b.name == "spindle"]
        if len(spindles) == 1:
            return spindles[0]
    return None


def _has_real_geometry(draws: list[_PendingDraw]) -> bool:
    """Validate 3D non-degenerate geometry and reject 12-tri drum-placeholder cubes."""
    lod0 = [d for d in draws if d.lod == 0]
    if not lod0:
        return False
    tri_count = sum(len(d.indices) // 3 for d in lod0)
    if tri_count <= 12:
        # All 12-tri stock caliper files (e.g. TRI_TR7_79) are 8-vertex drum-placeholder cubes.
        return False
    pts = np.concatenate([d.xyz[np.unique(d.indices)] for d in lod0], axis=0)
    if len(pts) < 4:
        return False
    return int(np.linalg.matrix_rank(pts - pts[0])) == 3


def _apply_material_overrides(lib, model, md) -> dict[str, int]:
    overrides = getattr(md, "material_overrides", None) or {}
    for mat in model.materials:
        if mat.name in overrides:
            mat.params = lib.ns["MaterialSystemObject"]()
            mat.params.deserialize(lib.ns["BinaryStream"](overrides[mat.name]))
    return getattr(md, "all_paint_flags", None) or getattr(md, "paint_flags", None) or {}


def _resolve_mesh_material(lib, mat, render_pass: int, want_lods: list[int], paint_mask, mfr_groups, tex_cache, stats):
    shader = (getattr(mat.params, "shader_name", None) or "").lower()
    fields = mat.params.parameters
    if _is_opac_on(shader, fields, render_pass):
        decoded = decode_cutout_tile(
            lib.ns, shader, fields, paint_mask=paint_mask, mfr_groups=mfr_groups, tex_cache=tex_cache
        )
        if decoded is None:
            if stats is not None and 0 in want_lods:
                stats["cutout_skipped"] += 1
            return None
        if stats is not None and 0 in want_lods:
            stats["cutout_draws"] += 1
        return "brake_badge", None, decoded
    tex_opaque = (
        None
        if _mfr_finish_rgb(paint_mask, mfr_groups) is not None
        else decode_textured_opaque(lib.ns, shader, fields, tex_cache)
    )
    if tex_opaque is not None:
        if stats is not None and 0 in want_lods:
            stats["textured_opaque_draws"] += 1
        return "caliper", None, tex_opaque
    swatch = evaluate_opaque_swatch(
        lib.ns, shader, fields, paint_mask=paint_mask, mfr_groups=mfr_groups, tex_cache=tex_cache
    )
    if stats is not None and 0 in want_lods:
        stats["opaque_draws"] += 1
    return "caliper", swatch, None


def _transform_mesh_geometry(cal_model, mesh, mat_3x3, inv_mt, det: float, offset_nat, tc_shift):
    _, faces, pts, nrms, start, _ = cal_model.process_mesh(mesh)
    if not len(pts) or not len(faces) or nrms is None:
        return None
    p_raw = np.asarray(pts, dtype=np.float64)[:, [0, 2, 1]] * (-1.0, 1.0, -1.0)
    n_raw = np.asarray(nrms, dtype=np.float64)[:, [0, 2, 1]] * (-1.0, 1.0, -1.0)
    p_nat = p_raw @ mat_3x3 + offset_nat
    n_nat = n_raw @ inv_mt
    n_len = np.linalg.norm(n_nat, axis=1, keepdims=True)
    n_nat = np.divide(n_nat, n_len, out=np.zeros_like(n_nat), where=n_len > 0)
    xyz = p_nat * (1.0, 1.0, -1.0) - tc_shift
    normals = n_nat * (1.0, 1.0, -1.0)
    faces_arr = np.asarray(faces, dtype=np.int64)
    if det < 0.0:
        faces_arr = faces_arr[:, [0, 2, 1]]
    indices = faces_arr.ravel()
    if not np.isfinite(xyz).all() or not np.isfinite(normals).all():
        return None
    return xyz, normals, indices, start, len(pts)


def _rotor_disc_mid_x(rot_model, rot_md) -> float | None:
    """Mean local X of the outer 30% brake disc ring in rotor model space."""
    from dsfforza.convert import fh4

    pts_list = []
    for mesh in rot_model.meshes:
        if mesh.material_id < 0 or not (mesh.render_pass & 16):
            continue
        if not (mesh.levels_of_detail & rot_md.levels_of_detail & 2):
            continue
        xyz, _, _, idx = fh4.decode(rot_model, mesh)
        if len(idx):
            pts_list.append(xyz[np.unique(idx)])
    if not pts_list:
        return None
    pts = np.concatenate(pts_list, axis=0)
    r = np.hypot(pts[:, 1], pts[:, 2])
    rmax = float(r.max())
    if rmax <= 1e-4:
        return None
    disc = pts[r > 0.7 * rmax]
    return float(0.5 * (disc[:, 0].min() + disc[:, 0].max()))


def _skeleton_hub_inboard_offset(lib, media: str, corner: str) -> float:
    """Inboard X offset of hub{corner} relative to its child spindle{corner} in *_skeleton.modelbin."""
    path = f"game:/media/cars/{media}/scene/{media}_skeleton.modelbin"
    try:
        skel = lib.model(lib.read(path))
    except (KeyError, OSError, ValueError):
        return 0.0
    bones = getattr(getattr(skel, "skeleton", None), "bones", ()) or ()
    by_name = {b.name: (i, b) for i, b in enumerate(bones)}
    hub_pair = by_name.get("hub" + corner)
    spindle_pair = by_name.get("spindle" + corner)
    if hub_pair is None or spindle_pair is None:
        return 0.0
    hub_idx, hub_bone = hub_pair
    _, spindle_bone = spindle_pair
    if getattr(spindle_bone, "parent_index", -1) != hub_idx:
        return 0.0
    ht = np.asarray(hub_bone.transform, dtype=np.float64)[3, :3]
    st = np.asarray(spindle_bone.transform, dtype=np.float64)[3, :3]
    if abs(ht[1] - st[1]) > 1e-3 or abs(ht[2] - st[2]) > 1e-3:
        return 0.0
    sign = -1.0 if corner[0] == "R" else 1.0
    return float((ht[0] - st[0]) * sign)


def _hub_spindle_x_correction(
    lib, media: str, corner: str, rot_model, rot_md, cal_model, md, mat_3x3: np.ndarray, rc: float
) -> float:
    """Apply *_skeleton.modelbin's hub->spindle X offset when a caliper was authored in hub space
    and misses its paired rotor disc without it (e.g. MCL_Speedtail_19 hubLF/hubRF ±0.150 m)."""
    from dsfforza.convert import fh4

    disc_mid = _rotor_disc_mid_x(rot_model, rot_md)
    if disc_mid is None:
        return 0.0
    xs_list = []
    for mesh in cal_model.meshes:
        if mesh.material_id < 0 or not (mesh.render_pass & 16):
            continue
        if not (mesh.levels_of_detail & md.levels_of_detail & 2):
            continue
        if _is_skipped_material(cal_model.materials[mesh.material_id]):
            continue
        xyz, _, _, idx = fh4.decode(cal_model, mesh)
        if len(idx):
            p_nat = xyz[np.unique(idx)] * np.array([1.0, 1.0, -1.0])
            xs_list.append((p_nat @ mat_3x3)[:, 0])
    if not xs_list:
        return 0.0
    sign = -1.0 if corner[0] == "R" else 1.0
    # Convert caliper X into rotor-local left-side convention (positive = inboard).
    cal_x = np.concatenate(xs_list) * sign + rc
    cmin, cmax = float(cal_x.min()), float(cal_x.max())
    if cmin <= disc_mid <= cmax:
        return 0.0
    hs = _skeleton_hub_inboard_offset(lib, media, corner)
    if abs(hs) > 1e-4 and (cmin + hs <= disc_mid <= cmax + hs):
        return hs
    return 0.0


def _extract_corner_draws(
    lib,
    media: str,
    md,
    rot_md,
    corner: str,
    spindle_x: float,
    width_m: float,
    tc_shift: np.ndarray,
    mfr_groups: dict,
    tex_cache: dict,
    tile_pool: dict,
    stats: dict | None,
) -> list[_PendingDraw] | None:
    is_right = corner[0] == "R"
    cal_T = np.asarray(md.transform, dtype=np.float64)
    rot_T = np.asarray(rot_md.transform, dtype=np.float64)
    mat_3x3 = cal_T[:3, :3]
    det = float(np.linalg.det(mat_3x3))
    if not np.isfinite(cal_T).all() or not np.isfinite(rot_T).all() or abs(det) < 1e-9:
        return None
    inv_mt = np.linalg.inv(mat_3x3).T
    rot_model = lib.model(lib.read(rot_md.path))
    rc = rotor_center_x(rot_model, corner)
    cal_model = lib.model(lib.read(md.path))
    hs = _hub_spindle_x_correction(lib, media, corner, rot_model, rot_md, cal_model, md, mat_3x3, rc)
    x_off = (spindle_x + rc + hs - width_m / 2.0) * (-1.0 if is_right else 1.0)
    offset_nat = np.array([x_off, float(cal_T[3, 1] - rot_T[3, 1]), float(cal_T[3, 2] - rot_T[3, 2])], dtype=np.float64)

    paint_flags = _apply_material_overrides(lib, cal_model, md)
    draws: list[_PendingDraw] = []
    has_lod1 = False

    for mesh in cal_model.meshes:
        if mesh.material_id < 0 or not (mesh.render_pass & 16):
            continue
        eff_lod = mesh.levels_of_detail & md.levels_of_detail
        want_lods = [lod for lod, bit in ((0, 2), (1, 4)) if eff_lod & bit]
        if not want_lods:
            continue
        mat = cal_model.materials[mesh.material_id]
        if _is_skipped_material(mat):
            continue
        resolved = _resolve_mesh_material(
            lib, mat, mesh.render_pass, want_lods, paint_flags.get(mat.name), mfr_groups, tex_cache, stats
        )
        if resolved is None:
            continue
        draw_mat, swatch_rgb, decoded_tile = resolved
        geom = _transform_mesh_geometry(cal_model, mesh, mat_3x3, inv_mt, det, offset_nat, tc_shift)
        if geom is None:
            continue
        xyz, normals, indices, start, npts = geom
        uv_wrapped = tile_key = None
        if decoded_tile is not None:
            tile_key, tile_rgba, tiling = decoded_tile
            channel = 1 if tile_key[0] == _CH2_BLEND else 0  # PS v0.zw vs v0.xy
            raw_uv = np.asarray(cal_model.uvs[channel][start : start + npts], dtype=np.float64)
            if not np.isfinite(raw_uv).all():
                continue
            uv_src = np.column_stack((raw_uv[:, 0] * tiling[0], (1.0 - raw_uv[:, 1]) * tiling[1]))
            xyz, normals, indices, uv_wrapped = _tile_wrap_mesh(xyz, normals, indices, uv_src)
            if not len(indices):
                continue
            tile_pool.setdefault(tile_key, tile_rgba)
        for lod in want_lods:
            has_lod1 = has_lod1 or lod == 1
            draws.append(_PendingDraw(corner, lod, draw_mat, xyz, normals, indices, uv_wrapped, swatch_rgb, tile_key))

    if not _has_real_geometry(draws):
        return None
    if not has_lod1:
        if stats is not None:
            stats["lod1_fallbacks"] += 1
        draws.extend(
            _PendingDraw(corner, 1, d.material, d.xyz, d.normals, d.indices, d.uv, d.swatch, d.tile_key)
            for d in list(draws)
            if d.lod == 0
        )
    return draws


def _build_sections(
    pending_by_corner: dict[str, list[_PendingDraw]],
    swatch_uv: dict[tuple[int, int, int], tuple[float, float]],
    tile_rect: dict[tuple, tuple[int, int, int, int, int, int]],
) -> dict[str, carbin.Section]:
    zero = (0.0, 0.0, 0.0)
    identity_uv = (0.0, 1.0, 0.0, 1.0) * 2
    sections: dict[str, carbin.Section] = {}
    for corner, draws in pending_by_corner.items():
        sec = carbin.Section("caliper" + corner, zero, zero, zero)
        merged: dict[tuple[int, str], list[int]] = {}
        for d in draws:
            pool = sec.lod_vertices if d.lod else sec.lod0_vertices
            uvs = (
                _apply_tile_uv(d.uv, tile_rect[d.tile_key])
                if d.tile_key is not None
                else [swatch_uv[d.swatch]] * len(d.xyz)
            )
            base = len(pool)
            pool.extend(
                carbin.Vertex(tuple(p), uv, uv, tuple(n))
                for p, n, uv in zip(d.xyz.tolist(), d.normals.tolist(), uvs, strict=True)
            )
            merged.setdefault((d.lod, d.material), []).extend((d.indices + base).tolist())
        for (lod, mat_name), idx_list in sorted(merged.items(), key=lambda kv: (kv[0][0], kv[0][1] == "brake_badge")):
            sec.subsections.append(carbin.SubSection(mat_name, lod, 4, identity_uv, idx_list))
        sections[corner] = sec
    return sections


def _resolve_spindle_x(
    lib, scene, hidden, wheel_by_bone, rot_md, width_m: float, cache: dict, *, is_rear: bool, is_right: bool
) -> float | None:
    from dsfforza.convert import fh4

    if is_rear not in cache:
        cache[is_rear] = _spindle_x_for_axle(lib, scene, hidden, rear=is_rear)
    if cache[is_rear] is not None:
        return cache[is_rear]
    bone, single = fh4._axle_binding(hidden, "R" if is_rear else "F")
    wheel_md = wheel_by_bone.get(bone if single else rot_md.bone_name)
    if wheel_md is None:
        return None
    if single:
        return float(rot_md.transform[3][0] * wheel_md.transform[0][0]) + width_m / 2.0
    return float(rot_md.transform[3][0] - wheel_md.transform[3][0]) * (-1.0 if is_right else 1.0)


def read(
    lib,
    scene,
    spec,
    *,
    hidden=(),
    mfr_data: bytes | None = None,
    front_tyre_centre: tuple[float, float, float] = (0.0, 0.0, 0.0),
    rear_tyre_centre: tuple[float, float, float] = (0.0, 0.0, 0.0),
    database: Path | None = None,
    stats: dict | None = None,
) -> SceneCalipers | None:
    """Extract stock FH4 non-spinning brake calipers for eligible 4-wheel scenes."""
    from dsfforza.convert import fh4

    if scene.part_brakes is None or {fh4.spindle(m.bone_name) for m in scene.part_wheels.models} != FOUR_SPINDLES:
        return None
    hub_models = [m for m in scene.part_brakes.models if m.bone_name in HUB_BONES and (m.draw_groups & fh4.EXTERIOR)]
    if not hub_models:
        return None

    rotors = {
        m.bone_name: m for m in scene.part_brakes.models if m.bone_name in FOUR_SPINDLES and "rotor" in m.path.lower()
    }
    drums = {m.bone_name for m in scene.part_brakes.models if m.bone_name in FOUR_SPINDLES and "drum" in m.path.lower()}
    db_drums = stock_drum_axles(database, scene.ordinal)
    mfr_groups = parse_manufacturer_groups(mfr_data) if mfr_data else {}
    wheel_by_bone = {fh4.spindle(m.bone_name): m for m in scene.part_wheels.models}
    spindle_x_cache: dict[bool, float | None] = {}
    tex_cache: dict[str, bytes | None] = {}
    tile_pool: dict[tuple, np.ndarray] = {}
    pending_by_corner: dict[str, list[_PendingDraw]] = {}
    active_axles: set[str] = set()

    if stats is not None:
        stats.update(opaque_draws=0, cutout_draws=0, cutout_skipped=0, textured_opaque_draws=0, lod1_fallbacks=0)

    for md in hub_models:
        corner = md.bone_name[3:]
        is_rear, is_right = corner[1] == "R", corner[0] == "R"
        axle = "rear" if is_rear else "front"
        spindle_name = "spindle" + corner
        rot_md = None if (axle in db_drums or spindle_name in drums) else rotors.get(spindle_name)
        if rot_md is None or "drum" in rot_md.path.lower():
            continue
        width_m = ((spec.rear_tyre or spec.tyre)[0] if is_rear else spec.tyre[0]) / 1000.0
        spindle_x = _resolve_spindle_x(
            lib, scene, hidden, wheel_by_bone, rot_md, width_m, spindle_x_cache, is_rear=is_rear, is_right=is_right
        )
        if spindle_x is None:
            continue
        cx, cy, cz = rear_tyre_centre if is_rear else front_tyre_centre
        tc_shift = np.array([-cx if is_right else cx, cy, -cz if is_right else cz], dtype=np.float64)
        draws = _extract_corner_draws(
            lib, spec.media, md, rot_md, corner, spindle_x, width_m, tc_shift, mfr_groups, tex_cache, tile_pool, stats
        )
        if draws:
            pending_by_corner[corner] = draws
            active_axles.add(axle)

    if not pending_by_corner:
        return None

    swatch_set: dict[tuple[int, int, int], None] = {}
    tile_images: dict[tuple, np.ndarray] = {}
    for draws in pending_by_corner.values():
        for d in draws:
            if d.tile_key is not None:
                tile_images.setdefault(d.tile_key, tile_pool[d.tile_key])
            elif d.swatch is not None:
                swatch_set.setdefault(d.swatch, None)

    atlas, swatch_uv, tile_rect = _pack_atlas(list(swatch_set), tile_images)
    if stats is not None:
        h, w = struct.unpack_from("<II", atlas, 12)
        stats.update(atlas_size=(w, h), atlas_bytes=len(atlas), swatches=len(swatch_set), tiles=len(tile_images))
    return SceneCalipers(
        sections=_build_sections(pending_by_corner, swatch_uv, tile_rect), atlas=atlas, axles=frozenset(active_axles)
    )
