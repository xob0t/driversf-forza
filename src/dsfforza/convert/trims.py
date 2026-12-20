"""Race exterior shaders. See research/forza-materials.md, Native exterior trims."""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache

import numpy as np

from dsfforza.convert import forza_materials as fm
from dsfforza.formats import dds, xds

FOLDER = "trim_media"
DEFAULTS = "shadersettings/normal.xml"
CARBON = frozenset({"carbon_fiber", "carbon_fiber2", "carbon_fiber3"})
GRILLES = frozenset({"grille1", "grille1_alpha", "grille2", "grille2_alpha"})
CLIPPED = frozenset({"grille1_alpha", "grille2_alpha"})
RGB = frozenset({"misc", "plastic", "plastic2", "matte", "matte_colors", "matte_colors2", "frame"})
CONSTANT = {"black": "BlackColor", "black_glass": None, "rubber_trim": "DiffuseColor", "bottom": "BottomColor"}
# Shared.zip textures.xml, race bindings (the opaque grilles read the same RGB).
NORMAL = "carbonfibernormal.xds"
SHARED = {
    **dict.fromkeys(CARBON, "carbonfiber.xds"),
    **{t: t[:7] + "_alpha.xds" for t in GRILLES},
    "bumper_frame": "bumper_frame.xds",
    "undercarriage": "undercarriage.xds",
}
KEEP_MIPS = frozenset({NORMAL, "solid", *(SHARED[t] for t in CARBON | GRILLES)})
INPUTS = frozenset({DEFAULTS, NORMAL, *SHARED.values()})
TECHNIQUES = RGB | CONSTANT.keys() | SHARED.keys()
REFLECTIVE = CARBON | {"misc", "frame", "black_glass", "bottom", "undercarriage"}


_DEFAULTS_CACHE: dict[tuple[str, int, int], dict] = {}
_NORMAL_MAP_CACHE: dict[tuple[str, int, int], bytes] = {}
_NORMAL_MAP_KEEP = 8


@lru_cache(maxsize=2)
def _defaults(contents):
    return fm.parse_shader_settings(contents, colours=True)


def _defaults_from_path(path):
    st = path.stat()
    key = (str(path.resolve()), st.st_size, st.st_mtime_ns)
    hit = _DEFAULTS_CACHE.get(key)
    if hit is None:
        hit = _defaults(path.read_text(encoding="latin1"))
        if len(_DEFAULTS_CACHE) >= 8:
            del _DEFAULTS_CACHE[next(iter(_DEFAULTS_CACHE))]
        _DEFAULTS_CACHE[key] = hit
    return hit


def settings(folder):
    root = folder.parent / FOLDER
    defaults_path = root / DEFAULTS
    if not defaults_path.is_file():
        return {}
    defaults = _defaults_from_path(defaults_path)
    own = fm.shader_settings(folder, colours=True)
    return {
        t: defaults[t] | own.get(t, {})
        for t in sorted(TECHNIQUES & defaults.keys())
        if (t not in SHARED or (root / SHARED[t]).is_file()) and (t not in CARBON or (root / NORMAL).is_file())
    }


@dataclass(frozen=True)
class Surface:
    clip: float
    mode: tuple  # sample RGB, premultiply, ambient only, carbon
    tint: tuple  # linear albedo / first thread, mip bias
    gloss: tuple  # RGB sun highlight, power
    thread: tuple  # second thread, F0
    reflection: float
    scale: float


def surface(t, p):
    from dsfforza.convert.dsf_materials import GLOSS_SPECULAR_SCALE

    def colour(name):
        return fm.srgb_to_linear([p[name + "." + c] for c in "rgb"])

    carbon = t in CARBON
    scale, bias = 1.0, 0.0
    tint = np.ones(3)
    second = spec = np.zeros(3)
    power = 1.0
    if carbon:
        scale, bias = p["CarbonFiberScale"], p["CarbonFiberMipBias"]
        tint, second = colour("CarbonFiberDiffuseColor"), colour("CarbonFiberDiffuseColor2")
        spec, power = colour("CarbonFiberSpecularColor2"), p["CarbonFiberSpecularPower2"]
    elif t in GRILLES:
        scale, tint = p["GrilleScale"], colour("GrilleColor")
    elif t in CONSTANT:
        tint = colour(CONSTANT[t]) if CONSTANT[t] else np.zeros(3)
    elif t in RGB:
        tint *= p.get("PristinePaintScale", 1.0) if t == "frame" else p["PaintScale"]
    if t not in CARBON | GRILLES | {"black"}:
        spec, power = colour("SpecularColor") * p["SpecularAmount"], p["SpecularPower"]
    # TODO(fit, #796): retain the established intensity unit until the
    # absolute directional-light and exposure ratio is known.
    spec = spec * GLOSS_SPECULAR_SCALE
    index = p.get("FresnelIndex", 1.0)
    f0 = ((index - 1) / (index + 1)) ** 2
    return Surface(
        0.5 if t in CLIPPED else -1.0,
        (float(t not in CONSTANT and not carbon), float(t == "frame"), float(t == "black"), float(carbon)),
        (*tint, bias),
        (*spec, power),
        (*second, f0),
        p["FresnelScalar"] if t in REFLECTIVE else 0.0,
        scale,
    )


def transform(uv, family, scale):
    """Centre repeats in the half-float UV domain without changing phase or derivatives."""
    if family == "solid":
        uv.fill(0)
        return None
    uv *= scale
    origin = np.rint((uv.min((0, 1)) + uv.max((0, 1))) / 2)
    uv -= origin
    return tuple(origin)


def _normal_image_from_blocks(blocks, w: int, h: int, fmt: bytes, path):
    if fmt != b"ATI2":
        raise ValueError(f"{path}: expected DXN")
    data = np.frombuffer(blocks, np.uint8).reshape(-1, 16)
    out = np.zeros((h, w, 4), np.uint8)
    for i, channel in enumerate((3, 1)):
        plane = xds._decode_dxt5_alpha(data[:, 8 * i :], len(data))
        out[:, :, channel] = plane.reshape(h // 4, w // 4, 4, 4).transpose(0, 2, 1, 3).reshape(h, w)
    return out


def normal_image(path):
    """Xenos DXN, two BC4 planes. Keep X in alpha and Y in green in DSF BC3."""
    blocks, w, h, fmt = xds.untile(path.read_bytes())
    return _normal_image_from_blocks(blocks, w, h, fmt, path)


def normal_map(path):
    st = path.stat()
    key = (str(path.resolve()), st.st_size, st.st_mtime_ns)
    hit = _NORMAL_MAP_CACHE.get(key)
    if hit is not None:
        _NORMAL_MAP_CACHE[key] = _NORMAL_MAP_CACHE.pop(key)
        return hit
    blocks, w, h, fmt = xds.untile(path.read_bytes())
    image = _normal_image_from_blocks(blocks, w, h, fmt, path)
    blob = bytearray(dds.dds_file(image.tobytes(), w, h))
    # The first BC4 plane is already a complete DXT5 alpha block.
    np.frombuffer(blob, np.uint8, w * h, 128).reshape(-1, 16)[:, :8] = np.frombuffer(blocks, np.uint8).reshape(-1, 16)[
        :, :8
    ]
    out = bytes(blob)
    _NORMAL_MAP_CACHE[key] = out
    while len(_NORMAL_MAP_CACHE) > _NORMAL_MAP_KEEP:
        del _NORMAL_MAP_CACHE[next(iter(_NORMAL_MAP_CACHE))]
    return out


def angles(pool, indices):
    """Encode oT5 in the spherical basis of the DSF vertex normal in s12.w.

    With the carbin's XYZ convention, oT5 is quaternion row 2, oT6 row 1.
    The same 180-degree placement rotation as the body applies to both.
    """
    from dsfforza.formats import carbin

    q = pool.quaternions[indices].astype(float)
    length = np.linalg.norm(q, axis=1, keepdims=True)
    q /= np.where(length == 0, 1, length)
    x, y, z, w = q.T
    tx, ty, tz = -2 * (x * z + w * y), 2 * (y * z - w * x), 2 * (x * x + y * y) - 1
    nx, ny, nz = carbin.pool_arrays(pool)[1][indices].T
    phi = np.arctan2(-nx, -nz)
    sp, cp = np.sin(phi), np.cos(phi)
    return np.arctan2(tx * cp - tz * sp, ny * (tx * sp + tz * cp) - ty * np.hypot(nx, nz))
