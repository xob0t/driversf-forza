"""Textured DSF materials for converted Forza cars: chassis atlas, TEXC, MACO.

A DSF car textures everything through one chassis texture (TEXC in the full
entry, 512x512 DXT5 with 4 mips on the Desanne) and two local materials that
sample it through UV0 (MACO, `g_texDiffuseMap` = the TEXC's UID):

    Chassis  stride-28 submodels, low specular (interior bits, badges)
    Lights   stride-32 submodels, reflective, decal normal map on UV1

The clean exterior entry (N+2000, the one drawn for the player's car) has its
own pair of materials that reference the full entry's TEXC UID, and the
shared paint material overlays the same texture through UV0. Texel alpha is
a specular / glow mask: it follows luminance on chassis texels
(about (lum - 45) * 0.55) and holds the bulb glow on lamp texels.

This module:

- packs the parts of the Forza atlases (nodamage, Lights, and the car's
  wheel.xds for the rims) that textured subsections actually use into one
  DSF atlas (`Texturing`), with solid cells for colour swatches and for the
  plain paint texel;
- encodes it as DXT5 with mips (`encode_dxt5`, `dds_file`);
- installs it: replaces the host TEXC's DDS and keeps every UID, so the
  host materials of all three entries pick it up (`install_full`,
  `install_exterior`);
- renders a textured preview of a VEHC entry (`preview`).

    uv run dsff dsf_materials atlas out/fh1/NIS_370Z_10 --png out/atlas.png
    uv run dsff dsf_materials preview out/370z-tex.sp 452 --png out/tex.png
"""

from __future__ import annotations

from dsfforza.convert.dsf_materials.base import (
    CHASSIS,
    DEFAULT_PLAIN,
    DROP,
    GLASS_TEMPLATES,
    LIGHTS_MAT,
    OPTICS_MUL_PREFIX,
    PAINT_TEXEL_UV,
    PAINT_THROUGH_ALPHA,
    TEXTURED_COVERS,
    VISIBLE_STEP,
    WINDOW_SECTIONS,
    _pwl_lin_lut,
    fm4_car,
    material_kind,
)
from dsfforza.convert.dsf_materials.binding import Binding
from dsfforza.convert.dsf_materials.cli import FLAT, VIEWS, _render, main, preview
from dsfforza.convert.dsf_materials.emission import CoverEndEmit, NativeLampBundle
from dsfforza.convert.dsf_materials.gloss import (
    CHROME_FRESNEL,
    GLOSS_CELL_GREEN_FLOOR,
    GLOSS_FRESNEL_POWER,
    GLOSS_INTENSITY_MAX,
    GLOSS_POWER_RANGE,
    GLOSS_PREFIX,
    GLOSS_SPECULAR_SCALE,
    GlossMaterial,
    gloss_material,
    merge_gloss,
)
from dsfforza.convert.dsf_materials.macos import (
    STRIDES,
    Installed,
    _upsert_drsp_entry,
    _with_blur,
    add_gloss,
    add_wheel_rims,
    blur_disc_material,
    gloss_uid,
    host_materials,
    host_texture,
    install_exterior,
    install_full,
    shared_macos,
    texture_entry,
)
from dsfforza.convert.dsf_materials.marp import (
    Param,
    current,
    material_info,
    material_params,
    parse_marp,
    retarget_material,
    set_material_params,
)
from dsfforza.convert.dsf_materials.pipeline import prepare
from dsfforza.convert.dsf_materials.regions import (
    ALIGN,
    PAD,
    SOLID_CELL,
    Region,
    _best_split,
    _best_split_np,
    _find_regions_arr,
    _find_regions_loop,
    _find_regions_np_arr,
    _groups,
    _groups_np,
    find_regions,
    skyline_pack,
)
from dsfforza.convert.dsf_materials.routing import is_atlas_kind
from dsfforza.convert.dsf_materials.texturing import Texturing
from dsfforza.convert.dsf_materials.tiles import TileWrapped, lights_image, resolve_lamp, triangle_uv, unwrap_tiles
from dsfforza.convert.dsf_materials.wheel import (
    _BLUR_MU,
    _BLUR_REFL_FLUX,
    _BLUR_SPEC_FLUX,
    _BLUR_W_MU,
    _DXT5_GREEN_LSB,
    _LUMA,
    SPOKE_DISC_MATERIALS,
    SPOKE_DISC_TEXTURE,
    TYRE_FRESNEL_MIN,
    TYRE_REFLECTION_AMOUNT,
    TYRE_SPECULAR_POWER,
    TYRE_SWATCH_GREEN,
    TYRE_SWATCH_RED,
    VANILLA_MAX_SPECULAR_POWER,
    WHEEL_BLUR_ANGLES,
    WHEEL_BLUR_LAYOUT,
    WHEEL_BLUR_MAT,
    WHEEL_BLUR_RINGS,
    WHEEL_BLUR_TEXELS,
    WHEEL_RIM_PREFIX,
    WHEEL_RIM_TEMPLATES,
    WheelRimSpec,
    _build_tyre_swatches,
    _disc_map,
    _fit_disc_fresnel,
    _fit_disc_fresnel_schlick,
    _srgb_decode,
    _srgb_decode_u8_lut,
    _srgb_encode,
    rim_rotational_mean,
    wheel_blur_gloss,
    wheel_blur_gloss_hdr,
    wheel_blur_ramp,
)
from dsfforza.convert.dsf_materials.zbuffer import _zbuffer_fragments
from dsfforza.formats.dds import (
    DDS_HEADER_SIZE,
    DEFAULT_MIPS,
    _alpha_blocks,
    _blocks,
    _colour_blocks,
    _encode_reusing,
    dds_file,
    dds_header,
    dds_size,
    decode_dds,
    downsample,
    encode_dxt1,
    encode_dxt5,
)

__all__ = [
    "ALIGN",
    "CHASSIS",
    "CHROME_FRESNEL",
    "DDS_HEADER_SIZE",
    "DEFAULT_MIPS",
    "DEFAULT_PLAIN",
    "DROP",
    "FLAT",
    "GLASS_TEMPLATES",
    "GLOSS_CELL_GREEN_FLOOR",
    "GLOSS_FRESNEL_POWER",
    "GLOSS_INTENSITY_MAX",
    "GLOSS_POWER_RANGE",
    "GLOSS_PREFIX",
    "GLOSS_SPECULAR_SCALE",
    "LIGHTS_MAT",
    "OPTICS_MUL_PREFIX",
    "PAD",
    "PAINT_TEXEL_UV",
    "PAINT_THROUGH_ALPHA",
    "SOLID_CELL",
    "SPOKE_DISC_MATERIALS",
    "SPOKE_DISC_TEXTURE",
    "STRIDES",
    "TEXTURED_COVERS",
    "TYRE_FRESNEL_MIN",
    "TYRE_REFLECTION_AMOUNT",
    "TYRE_SPECULAR_POWER",
    "TYRE_SWATCH_GREEN",
    "TYRE_SWATCH_RED",
    "VANILLA_MAX_SPECULAR_POWER",
    "VIEWS",
    "VISIBLE_STEP",
    "WHEEL_BLUR_ANGLES",
    "WHEEL_BLUR_LAYOUT",
    "WHEEL_BLUR_MAT",
    "WHEEL_BLUR_RINGS",
    "WHEEL_BLUR_TEXELS",
    "WHEEL_RIM_PREFIX",
    "WHEEL_RIM_TEMPLATES",
    "WINDOW_SECTIONS",
    "_BLUR_MU",
    "_BLUR_REFL_FLUX",
    "_BLUR_SPEC_FLUX",
    "_BLUR_W_MU",
    "_DXT5_GREEN_LSB",
    "_LUMA",
    "Binding",
    "CoverEndEmit",
    "GlossMaterial",
    "Installed",
    "NativeLampBundle",
    "Param",
    "Region",
    "Texturing",
    "TileWrapped",
    "WheelRimSpec",
    "_alpha_blocks",
    "_best_split",
    "_best_split_np",
    "_blocks",
    "_build_tyre_swatches",
    "_colour_blocks",
    "_disc_map",
    "_encode_reusing",
    "_find_regions_arr",
    "_find_regions_loop",
    "_find_regions_np_arr",
    "_fit_disc_fresnel",
    "_fit_disc_fresnel_schlick",
    "_groups",
    "_groups_np",
    "_pwl_lin_lut",
    "_render",
    "_srgb_decode",
    "_srgb_decode_u8_lut",
    "_srgb_encode",
    "_upsert_drsp_entry",
    "_with_blur",
    "_zbuffer_fragments",
    "add_gloss",
    "add_wheel_rims",
    "blur_disc_material",
    "current",
    "dds_file",
    "dds_header",
    "dds_size",
    "decode_dds",
    "downsample",
    "encode_dxt1",
    "encode_dxt5",
    "find_regions",
    "fm4_car",
    "gloss_material",
    "gloss_uid",
    "host_materials",
    "host_texture",
    "install_exterior",
    "install_full",
    "is_atlas_kind",
    "lights_image",
    "main",
    "material_info",
    "material_kind",
    "material_params",
    "merge_gloss",
    "parse_marp",
    "prepare",
    "preview",
    "resolve_lamp",
    "retarget_material",
    "rim_rotational_mean",
    "set_material_params",
    "shared_macos",
    "skyline_pack",
    "texture_entry",
    "triangle_uv",
    "unwrap_tiles",
    "wheel_blur_gloss",
    "wheel_blur_gloss_hdr",
    "wheel_blur_ramp",
]
