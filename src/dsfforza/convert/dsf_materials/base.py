"""Chassis, lamp and trim material kinds, paint thresholds and atlas defaults."""

from __future__ import annotations

import functools
from pathlib import Path

import numpy as np

from dsfforza.convert import forza_materials as fm

# The Desanne's chassis texture: DXT5, 4 mip levels, and its plain paint texel.
DEFAULT_SIZE = (512, 512)
# Paint UV0 does not sample the vehicle's texture: both paint materials
# (GLOBAL_Chassis, GLOBAL_Chassis_LOD1) sample the shared SSIC texture
# 00122b73d1fa1227, a 1024 x 512 atlas of masks and parts, and 57 to 91% of
# every vanilla car's paint triangles sit in its (240, 192, 240) block (50 x 50
# texels centred here). UV0 elsewhere draws the paint black or grey
# (research/lights.md, "Paint").
PAINT_TEXEL_UV = (0.8481, 0.7119)  # forza2dsf.PAINT_UV (0.835, 0.703) is inside the same block
VISIBLE_STEP = 0.005  # metres per sample of orthographic lamp-depth grids


def fm4_car(car_dir) -> bool:
    """Whether the car comes from FM4 (its folder under out/cache/fm4)."""
    return "fm4" in (p.lower() for p in Path(car_dir).parts)


DEFAULT_PLAIN = (74, 72, 74, 15)
# TODO(fit, #796): fitted to vanilla chassis textures; replace
# clamp((lum - 45) * 0.55, 0, 255) with a derived linear specular mask for
# GPCH 133/159 (0.03 * tex.a) once Xbox c42 and tone-map exposure are logged.
CHASSIS_ALPHA_LUM, CHASSIS_ALPHA_GAIN = 45, 0.55
# nodamage texels this transparent and this bright are the paint-through body
# area (white, alpha 0): they get the plain texel, and no cockpit tone.
PAINT_THROUGH_ALPHA, PAINT_THROUGH_MIN_RGB = 16, 200


def _paint_through(family: str, r: int, g: int, b: int, a: int) -> bool:
    return fm.base_family(family) == fm.NODAMAGE and a < PAINT_THROUGH_ALPHA and min(r, g, b) > PAINT_THROUGH_MIN_RGB


# Lamp-cover techniques whose texels Forza draws (lights_glass: texel x GlassColor, alpha
# capped by GlassMaxOpacity). Plain `glass` samples no texture at all (shaders_v16.fxobj).
TEXTURED_COVERS = ("lights_glass",)
# A tiling lamp part with at most this share of its UV area past the tiles its triangles are laid
# from (each triangle's UV centroid's) is unwrapped, that area clamped into the tile (unwrap_tiles).
# Roster (out/l6/tile_area.py): the KIA Forte Koup's bowls 0.4%, the Mini JCW's reflector 0.9%,
# the Shelby GT500 13's boot tail lamp 14 to 22%; parts past it are LOD 5's few large triangles.
TILE_CROSS_SHARE = 0.25
WINDOW_SECTIONS = ("glassf", "glassr", "glasslf", "glassrf", "glasslm", "glassrm", "glasslr", "glassrr", "glasst")

CHASSIS, LIGHTS_MAT = "chassis", "lights"
OPTICS_MUL_PREFIX = "optics_mul_"
OPTICS_COV_TEX_PREFIX = "optics_cov_tex_"
OPTICS_COV_PLAIN_PREFIX = "optics_cov_plain_"
OPTICS_BACKING_PREFIX = "optics_backing_"
OPTICS_GLASS_PREFIX = "optics_glass_"
GLASS_TEMPLATES = (bytes.fromhex("001283369afd1027"), bytes.fromhex("10122b9953b14e2a"))


@functools.lru_cache(maxsize=1)
def _pwl_lin_lut() -> np.ndarray:
    from dsfforza.convert import lamp_shaders

    return np.array([lamp_shaders._pwl_gamma_to_linear(i) for i in range(256)], dtype=np.float64)


DROP = "drop"  # triangle_uvs tag: leave this triangle out (alpha-tested away in Forza)
# Trim artwork (src/dsfforza/convert/trim_art.py: the Alfa GTA's quadrifoglio badges,
# the Crossfire's vent strakes) goes through the atlas unless that leaves the car less
# than this share of the atlas scale it has without it; then each of its subsections
# takes one flat colour. 60 tiny `misc` triangles of the Jeep GC SRT8's headlamps
# (a 365 x 15 texel strip) took it from 0.479 to 0.324, the DB9's 4 bumper_frame
# triangles from 0.75 to 0.63 (research/forza-materials.md, "Trim artwork").
# Dark trim detail (trim_art.DETAIL_TECHNIQUE: the Cougar Eliminator's grille bars) goes
# first: past the share it takes one flat colour per subsection and the artwork is tried
# again on its own.
ART_TECHNIQUES = ("dsf_trim_art", "dsf_trim_art_lights")  # trim_art.ART_TECHNIQUE
DETAIL_TECHNIQUES = ("dsf_trim_detail",)  # trim_art.DETAIL_TECHNIQUE
# trim_art.GREY_TECHNIQUE and GLOSS_TECHNIQUE: one flat colour cell each
GREY_TECHNIQUES = ("dsf_trim_grey", "dsf_trim_gloss")
ART_MIN_SCALE_SHARE = 0.9


def material_kind(info: dict) -> str | None:
    """'chassis' or 'lights' for a host vehicle material, by its MATX name,
    else by the decal normal map only the lights material has."""
    path = info["path"].lower().replace("\\", "/").rsplit("/", 1)[-1]
    if "_lights" in path:
        return LIGHTS_MAT
    if "_chassis" in path:
        return CHASSIS
    if "g_texDecalNormalMap" in info["params"]:
        return LIGHTS_MAT
    return None
