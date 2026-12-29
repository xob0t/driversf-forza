"""Software render of a converted car for its garage picture (research/gui-assets.md).

The garage picture of a car without an FH1 thumbnail is drawn from the ported
archive: the clean exterior entry (kind 2, which holds its own cabin) and the
wheel part once per UPVH hub (`interior=False`; `load_scene` also supports
compositing kind 1 for `render_compare`). NumPy raster and shading, Pillow for
the garage blur.

- every triangle is cut into pixel tiles and tested against the pixel centres
  (`_fragments`); per pixel the nearest fragment wins (z-buffer, 1 / z);
- opaque surfaces first, then up to two glass layers in front of them, each
  shaded from its triangle's perspective-correct barycentrics (deferred);
- materials by DSF material UID (the shared paint, glass, trim, tyre and
  chrome materials) and by the local material's name (Lights, Interior,
  Chassis), with their own textures (local DRSPs and the archive's shared
  SSIC chunk);
- light: a soft studio environment (bright sky, dark floor) seen in
  reflections with Schlick's Fresnel term, a key light from the camera's
  upper left, the vertex sky / AO term (vehicle-model.md) as ambient
  occlusion, and the garage cards' soft silhouette shadow.

The camera matches the vanilla garage pictures (`VANILLA_CAMERA`; measured with
`dsff gui_assets camera`, research/gui-assets.md "Camera").

The same renderer draws the comparison renders of `dsff render_compare`
(research/render-compare.md): `load_scene(..., physical=True)` shades each
material with its DSF program's terms and its own parameters (`dsf_shading`),
gives every triangle its lamp (vertex semantic 9 byte 2 and the UPVH light table)
and loads any entry (the clean exterior, the full entry at one LOD mask, the
interior); `rasterize` keeps which triangle each pixel shows (the ID buffer) and
`shade` lights the same frame by day, with the lamps lit by day, or in the dark
mood (`Lighting`).
"""

from __future__ import annotations

import functools
import math
import struct
import threading
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from dsfforza import REPO
from dsfforza.convert.dsf_common import TYRE_UIDS, WHEEL_BLUR_UIDS
from dsfforza.formats.vehicle_mesh import child, payload
from dsfforza.game.car_render.archive import _CACHE_LOCK as _CACHE_LOCK
from dsfforza.game.car_render.archive import _SHALLOW_INDEX as _SHALLOW_INDEX
from dsfforza.game.car_render.archive import _SHARED as _SHARED
from dsfforza.game.car_render.archive import SHARED_KEEP
from dsfforza.game.car_render.archive import _decode_normals as _decode_normals
from dsfforza.game.car_render.archive import _decode_texture as _decode_texture
from dsfforza.game.car_render.archive import _ensure_maco_parsed as _ensure_maco_parsed
from dsfforza.game.car_render.archive import _face_normals as _face_normals
from dsfforza.game.car_render.archive import _fades_in as _fades_in
from dsfforza.game.car_render.archive import _parse_drsp_shallow as _parse_drsp_shallow
from dsfforza.game.car_render.archive import _parse_vehc_nonr as _parse_vehc_nonr
from dsfforza.game.car_render.archive import _parse_vehc_shallow as _parse_vehc_shallow
from dsfforza.game.car_render.archive import _quat_matrix as _quat_matrix
from dsfforza.game.car_render.archive import _shallow_archive as _shallow_archive
from dsfforza.game.car_render.archive import _shared as _shared
from dsfforza.game.car_render.archive import _submodel_s9 as _submodel_s9
from dsfforza.game.car_render.archive import _submodel_triangles as _submodel_triangles
from dsfforza.game.car_render.archive import _vb_normals as _vb_normals
from dsfforza.game.car_render.archive import _vb_pos_ao as _vb_pos_ao
from dsfforza.game.car_render.archive import _vb_semantic as _vb_semantic
from dsfforza.game.car_render.fragments import TILE
from dsfforza.game.car_render.fragments import _fragments as _fragments
from dsfforza.game.car_render.fragments import _iter_fragments as _iter_fragments
from dsfforza.game.car_render.fragments import _iter_fragments_1x1 as _iter_fragments_1x1
from dsfforza.game.car_render.fragments import _top_left_mask as _top_left_mask
from dsfforza.game.car_render.lighting import _ENV_FLOOR_DELTA as _ENV_FLOOR_DELTA
from dsfforza.game.car_render.lighting import _ENV_SKY_DELTA as _ENV_SKY_DELTA
from dsfforza.game.car_render.lighting import _SOFTBOX_SPAN as _SOFTBOX_SPAN
from dsfforza.game.car_render.lighting import (
    DARK,
    DAY,
    DAY_LIT,
    DIRECTIONAL_OCCLUSION,
    ENV_FLOOR_FAR,
    ENV_GROUND,
    ENV_HORIZON,
    ENV_ZENITH,
    EXPOSURE,
    GARAGE_STUDIO,
    GRADE_FIT,
    GRADE_UID,
    GROUND_AMBIENT,
    KEY_LIGHT,
    KEY_POWER,
    LIGHTINGS,
    REC709,
    SKY_AMBIENT,
    SOFTBOX,
    SOFTBOX_DIR,
    SOFTBOX_EDGE,
    SUN_ELEVATION,
    SUN_POWER,
    Lighting,
    display,
    dsf_lamp_rgb,
    grade,
    grade_lut,
    tonemap,
)
from dsfforza.game.car_render.lighting import _environment as _environment
from dsfforza.game.car_render.lighting import _light as _light
from dsfforza.game.car_render.lighting import _sun as _sun
from dsfforza.game.car_render.materials import _GLOBAL_MAT_UIDS as _GLOBAL_MAT_UIDS
from dsfforza.game.car_render.materials import _OPTICS_MARP_PARAMS as _OPTICS_MARP_PARAMS
from dsfforza.game.car_render.materials import (
    DSF_SPECULAR,
    PAINT_ENV_MULTIPLIER,
    PAINT_FRESNEL_BIAS,
    PAINT_FRESNEL_MIN,
    PAINT_SPEC_MASK,
    PAINT_SPECULAR_POWER,
    dsf_shading,
)
from dsfforza.game.car_render.materials import _chassis_culls_backfaces as _chassis_culls_backfaces
from dsfforza.game.car_render.materials import _configure_vehicle_material as _configure_vehicle_material
from dsfforza.game.car_render.materials import _marp_params as _marp_params
from dsfforza.game.car_render.materials import _optics_from_info as _optics_from_info
from dsfforza.game.car_render.materials import _physical as _physical
from dsfforza.game.car_render.model import _OPTICS_RANK as _OPTICS_RANK
from dsfforza.game.car_render.model import (
    CHROME_UIDS,
    DEFAULT_PAINT,
    GLASS_HAZE,
    GLASS_TINT,
    GLASS_UIDS,
    INTERIOR_GLASS_UIDS,
    OPAQUE_OPTICS_KINDS,
    OPTICS_KINDS,
    PAINT_KINDS,
    PAINT_UIDS,
    SHADING,
    TRANSPARENT_KINDS,
    TRIM_UIDS,
    VANILLA_CAMERA,
    Camera,
    Emboss,
    LampInfo,
    Lens,
    Material,
    Optics,
    Paint,
    Scene,
    Shading,
)
from dsfforza.game.car_render.model import _linear_to_srgb as _linear_to_srgb
from dsfforza.game.car_render.model import _srgb_to_linear as _srgb_to_linear
from dsfforza.game.car_render.optics import _cover_emit_add as _cover_emit_add
from dsfforza.game.car_render.optics import _eval_backing_rgb as _eval_backing_rgb
from dsfforza.game.car_render.optics import _fetch_cover_slot_lvl as _fetch_cover_slot_lvl
from dsfforza.game.car_render.optics import _shade_optics_backing as _shade_optics_backing
from dsfforza.game.car_render.optics import _shade_optics_cover as _shade_optics_cover
from dsfforza.game.car_render.optics import _shade_optics_glass as _shade_optics_glass
from dsfforza.game.car_render.optics import _shade_optics_mul as _shade_optics_mul
from dsfforza.game.car_render.optics import _shade_optics_refl as _shade_optics_refl
from dsfforza.game.car_render.output import (
    COMPARE_SHADOW_ALPHA,
    FIT_GRID,
    GARAGE_SHADOW,
    coverage,
    fit_camera,
    render,
    shade,
    to_rgba,
)
from dsfforza.game.car_render.output import _garage_shadow as _garage_shadow
from dsfforza.game.car_render.output import _shade_transparent_mat as _shade_transparent_mat
from dsfforza.game.car_render.output import _shadow as _shadow
from dsfforza.game.car_render.paint import _rest_hubs as _rest_hubs
from dsfforza.game.car_render.paint import _silhouette_hubs as _silhouette_hubs
from dsfforza.game.car_render.paint import _wheel_instances as _wheel_instances
from dsfforza.game.car_render.paint import _wheel_part_hubs as _wheel_part_hubs
from dsfforza.game.car_render.paint import paint_colour, picture_paint
from dsfforza.game.car_render.physical import _channel as _channel
from dsfforza.game.car_render.physical import _decal_base as _decal_base
from dsfforza.game.car_render.physical import _decal_rgb as _decal_rgb
from dsfforza.game.car_render.physical import _shade_emboss as _shade_emboss
from dsfforza.game.car_render.physical import _shade_glass as _shade_glass
from dsfforza.game.car_render.physical import _shade_lens as _shade_lens
from dsfforza.game.car_render.physical import _shade_paint as _shade_paint
from dsfforza.game.car_render.physical import _shade_physical as _shade_physical
from dsfforza.game.car_render.physical import _shade_trim as _shade_trim
from dsfforza.game.car_render.raster import _MAX_TRI as _MAX_TRI
from dsfforza.game.car_render.raster import (
    BACK_FACE_BIAS,
    GLASS_TEXKILL_THRESHOLD,
    INTERIOR_BIAS,
    INTERIOR_LENS_BIAS,
    Frame,
    rasterize,
)
from dsfforza.game.car_render.raster import _alpha_cut as _alpha_cut
from dsfforza.game.car_render.raster import _commit_z_f32 as _commit_z_f32
from dsfforza.game.car_render.raster import _glass_texkill as _glass_texkill
from dsfforza.game.car_render.raster import _nearest as _nearest
from dsfforza.game.car_render.raster import _peel_modl_ordered as _peel_modl_ordered
from dsfforza.game.car_render.raster import _peel_simple as _peel_simple
from dsfforza.game.car_render.raster import _peel_transparent as _peel_transparent
from dsfforza.game.car_render.raster import _raster_opaque as _raster_opaque
from dsfforza.game.car_render.sampling import _U8_F32 as _U8_F32
from dsfforza.game.car_render.sampling import _U8_SRGB_LIN as _U8_SRGB_LIN
from dsfforza.game.car_render.sampling import _base as _base
from dsfforza.game.car_render.sampling import _base_u8 as _base_u8
from dsfforza.game.car_render.sampling import _sample as _sample
from dsfforza.game.car_render.sampling import _sample_clamp as _sample_clamp
from dsfforza.game.car_render.sampling import _sample_raw as _sample_raw
from dsfforza.game.car_render.scene import FULL_MASK, light_table, load_scene, load_silhouette
from dsfforza.game.car_render.scene import _build_scene as _build_scene
from dsfforza.game.car_render.scene import _load_scene as _load_scene
from dsfforza.game.car_render.scene import _load_scene_direct as _load_scene_direct
from dsfforza.game.car_render.studio import _shade as _shade
from dsfforza.game.car_render.studio import _shade_material_slice as _shade_material_slice
from dsfforza.game.car_render.studio import _shade_studio as _shade_studio
from dsfforza.game.car_render.studio import _sky_occlusion as _sky_occlusion
from dsfforza.game.car_render.studio import _studio_base as _studio_base
from dsfforza.game.car_render.view import _barycentrics as _barycentrics
from dsfforza.game.car_render.view import _basis_from_fwd as _basis_from_fwd
from dsfforza.game.car_render.view import _surface as _surface
from dsfforza.game.car_render.view import _View as _View

# Preserve the original public namespace. Private helpers remain directly importable
# by the comparison harness, model preview and renderer tests.
__all__ = [
    "BACK_FACE_BIAS",
    "CHROME_UIDS",
    "COMPARE_SHADOW_ALPHA",
    "DARK",
    "DAY",
    "DAY_LIT",
    "DEFAULT_PAINT",
    "DIRECTIONAL_OCCLUSION",
    "DSF_SPECULAR",
    "ENV_FLOOR_FAR",
    "ENV_GROUND",
    "ENV_HORIZON",
    "ENV_ZENITH",
    "EXPOSURE",
    "FIT_GRID",
    "FULL_MASK",
    "GARAGE_SHADOW",
    "GARAGE_STUDIO",
    "GLASS_HAZE",
    "GLASS_TEXKILL_THRESHOLD",
    "GLASS_TINT",
    "GLASS_UIDS",
    "GRADE_FIT",
    "GRADE_UID",
    "GROUND_AMBIENT",
    "INTERIOR_BIAS",
    "INTERIOR_GLASS_UIDS",
    "INTERIOR_LENS_BIAS",
    "KEY_LIGHT",
    "KEY_POWER",
    "LIGHTINGS",
    "OPAQUE_OPTICS_KINDS",
    "OPTICS_KINDS",
    "PAINT_ENV_MULTIPLIER",
    "PAINT_FRESNEL_BIAS",
    "PAINT_FRESNEL_MIN",
    "PAINT_KINDS",
    "PAINT_SPECULAR_POWER",
    "PAINT_SPEC_MASK",
    "PAINT_UIDS",
    "REC709",
    "REPO",
    "SHADING",
    "SHARED_KEEP",
    "SKY_AMBIENT",
    "SOFTBOX",
    "SOFTBOX_DIR",
    "SOFTBOX_EDGE",
    "SUN_ELEVATION",
    "SUN_POWER",
    "TILE",
    "TRANSPARENT_KINDS",
    "TRIM_UIDS",
    "TYRE_UIDS",
    "VANILLA_CAMERA",
    "WHEEL_BLUR_UIDS",
    "Camera",
    "Emboss",
    "Frame",
    "LampInfo",
    "Lens",
    "Lighting",
    "Material",
    "Optics",
    "Paint",
    "Path",
    "Scene",
    "Shading",
    "annotations",
    "child",
    "coverage",
    "dataclass",
    "display",
    "dsf_lamp_rgb",
    "dsf_shading",
    "fit_camera",
    "functools",
    "grade",
    "grade_lut",
    "light_table",
    "load_scene",
    "load_silhouette",
    "math",
    "np",
    "paint_colour",
    "payload",
    "picture_paint",
    "rasterize",
    "render",
    "shade",
    "struct",
    "threading",
    "to_rgba",
    "tonemap",
]
