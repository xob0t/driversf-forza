"""Garage pictures for ported cars: Install/gui.sp images and their names.

vehicleStats[id].Picture1 (e.g. "nissan_370z") names the car's picture in the
garage and car-select screens. Picture2/3 ("_icon_large", "_icon_small") are
read only by the online lobby Lua (onlineGetVehicleLargeImage/SmallImage).
Install/gui.sp (research/gui-assets.md, confirmed-static):

    root   921 x SPOI (spoolable item: MDXN/DRSP {TEXC {UIDC u64, DXTC DDS}, MDID}),
           SSIC, BINF
    SSIC/NONR
      UIDL  u32 count, count x {u32 name hash, u64 texture UID}
      SPOL  u32 count, count x u64 texture UID, in SPOI order
      SSLP  0x1C header (+0x02 u16 count), count x {u16 spool id, u16 root index, u16 kind}

The name hash is the scripts' CRC variant (lua_scripts.CRC_TABLE, reflected
0xEDB88320 with the top byte of each entry flipped, init 0xFFFFFFFF, no final
xor) of the lower-cased name. Car pictures are 512 x 256 DXT5 without mips:
the car in a front three-quarter view on the right, a fading photo strip with
the maker's logo and model name on the left, transparent elsewhere.

`add_pictures` writes a NEW gui.sp: the vanilla bytes unchanged, new SPOIs
appended after the last entry, and a rebuilt SSIC (UIDL/SPOL/SSLP with the new
names) appended too; the root entry table (which has room for 100 more entries
before the first payload) points at them. Nothing in the vanilla file moves.

Pictures come from the Forza disc: FH1 media/ui/Textures.zip holds
Thumbnails/Thumbnail_<Data_Car.Id>.xds (768 x 288, 32-bit, one per FH1 car)
and UI4/Logos/Manufacturer_Logos*/L_MAN_<Make>_Logo.xds. The car itself is a
render of the converted model from the vanilla pictures' camera (car_render.py);
FH1's thumbnails (eye level, mirrored) only with --fh1-thumbnails.

    uv run dsff gui_assets build out/ported.json --out out/gui [--name MEDIA=TEXT] [--wide-glyphs] [--jobs 2]
    uv run dsff gui_assets camera [--cars nissan_370z,...] [--thumbnails out/ported.json]
    uv run dsff gui_assets extract <name> out/pic.png [--gui gui.sp]
    uv run dsff gui_assets glyphtest --ids 1,2,3 [--out out/hud/glyphtest]
    uv run dsff gui_assets layout [--cars nissan_370z,...]
    uv run dsff gui_assets strings <regex>
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import io
import itertools
import json
import math
import os
import struct
import sys
import zipfile
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType as _ModuleType

import numpy as np

from dsfforza import REPO
from dsfforza import _accel as _accel
from dsfforza.formats import chnk, xds
from dsfforza.formats import dds as dds_fmt
from dsfforza.formats.vehicle_mesh import child, payload
from dsfforza.game import game_paths, plate_fonts

from . import backdrop, lettering, nameplates, strings
from .analysis import (
    FIT_LEFT,
    TONE_KEYS,
    fit_cameras,
    measure_layout,
    picture_tone,
    read_picture,
    vanilla_car_mask,
)
from .analysis import _shape_score as _shape_score
from .analysis import _vanilla_score as _vanilla_score
from .backdrop import _BACKDROP_WORKER as _BACKDROP_WORKER
from .backdrop import _PANEL_OUTSIDE_CACHE as _PANEL_OUTSIDE_CACHE
from .backdrop import (
    BACKDROP_CACHE,
    BACKDROP_COV_CACHE,
    BACKDROP_FILLED_CACHE,
    BACKDROP_FILLED_META_CACHE,
    BACKDROP_META_CACHE,
    CACHE,
    recover_backdrop_from_masks,
    vanilla_backdrop,
    vanilla_backdrop_car_keys,
    vanilla_backdrop_finalize,
    vanilla_backdrop_masks_subset,
    vanilla_backdrop_with_coverage,
    vanilla_picture_names,
    vanilla_pictures,
)
from .backdrop import _apply_compositor_fill as _apply_compositor_fill
from .backdrop import _backdrop_cache_meta as _backdrop_cache_meta
from .backdrop import _compute_backdrop_obs as _compute_backdrop_obs
from .backdrop import _file_stamp as _file_stamp
from .backdrop import _filled_backdrop as _filled_backdrop
from .backdrop import _fit_backdrop_car as _fit_backdrop_car
from .backdrop import _fit_backdrop_car_obs as _fit_backdrop_car_obs
from .backdrop import _harmonic_fill as _harmonic_fill
from .backdrop import _harmonic_init as _harmonic_init
from .backdrop import _init_backdrop_worker as _init_backdrop_worker
from .backdrop import _load_backdrop_cache as _load_backdrop_cache
from .backdrop import _load_filled_backdrop_cache as _load_filled_backdrop_cache
from .backdrop import _panel_outside as _panel_outside
from .backdrop import _prepare_vanilla_backdrop_inputs as _prepare_vanilla_backdrop_inputs
from .backdrop import _save_backdrop_cache as _save_backdrop_cache
from .backdrop import _save_filled_backdrop_cache as _save_filled_backdrop_cache
from .backdrop import _vanilla_picture_records as _vanilla_picture_records
from .backdrop_masks import (
    BACKDROP_FIT_RECALL,
    BACKDROP_MIN_OBS,
    DXT5_BLOCK,
    RGB565_GREY_TOL,
)
from .backdrop_masks import _backdrop_shadow_pad as _backdrop_shadow_pad
from .backdrop_masks import _best_maker_block as _best_maker_block
from .backdrop_masks import _dilate_rect as _dilate_rect
from .backdrop_masks import _glyph_cell_fallback as _glyph_cell_fallback
from .backdrop_masks import _is_greyscale_rgb565 as _is_greyscale_rgb565
from .backdrop_masks import _match_one_glyph as _match_one_glyph
from .backdrop_masks import _multi_maker_dxt5_ref as _multi_maker_dxt5_ref
from .backdrop_masks import _snap_dxt5_blocks as _snap_dxt5_blocks
from .backdrop_masks import _vanilla_glyph_masks as _vanilla_glyph_masks
from .badge_match import _EMBLEM_WORD_CACHE as _EMBLEM_WORD_CACHE
from .badge_match import EMBLEM_PLATE_BOX
from .badge_match import _are_mirror_symmetric as _are_mirror_symmetric
from .badge_match import _clean_word_mask as _clean_word_mask
from .badge_match import _combine_emblems_side_by_side as _combine_emblems_side_by_side
from .badge_match import _emblem_blur3 as _emblem_blur3
from .badge_match import _emblem_crop_runs as _emblem_crop_runs
from .badge_match import _emblem_foreground_ink as _emblem_foreground_ink
from .badge_match import _emblem_gray_alpha as _emblem_gray_alpha
from .badge_match import _emblem_ncc as _emblem_ncc
from .badge_match import _emblem_sobel as _emblem_sobel
from .badge_match import _logo_similarity as _logo_similarity
from .badge_match import _make_word_candidates as _make_word_candidates
from .badge_match import _model_word_candidates as _model_word_candidates
from .badge_match import _pick_emblem_from_kept as _pick_emblem_from_kept
from .badge_match import _resize_mask_f32 as _resize_mask_f32
from .badge_match import _select_emblem_plate as _select_emblem_plate
from .badge_match import _split_logo_parts as _split_logo_parts
from .badge_match import _word_match_score as _word_match_score
from .badge_match import _word_ncc as _word_ncc
from .card import _EMBLEM_TEXTURE_CACHE as _EMBLEM_TEXTURE_CACHE
from .card import (
    CARD_ATLAS_SIZE,
    CARD_SF_BOX,
    EMBLEM_ATLAS_MIPS,
    EMBLEM_ATLAS_SIZE,
    EMBLEM_BLOCK_SRC,
    EMBLEM_FIELD,
    EMBLEM_HIRES_SCALE,
    EMBLEM_PAD_X,
    EMBLEM_PAD_Y,
    EMBLEM_SHADOW_OFFSET,
    EMBLEM_SHADOW_OPACITY,
    EMBLEM_SHADOW_SIGMA,
    EMBLEM_SLOT_DX,
    EMBLEM_SLOT_DY,
    EMBLEM_SLOTS,
    EMBLEM_TILE_DXT5_SIZE,
    EMBLEM_TILE_SIZE,
    FH1_EMBLEM_PATHS,
    FH1_HORIZON_EMBLEM_PATHS,
    FM4_EMBLEM_PATH,
    FM4_EMBLEM_PATHS,
    FORZA_LOGO_UID,
    MAX_EMBLEMS,
    emblem_dds,
    emblem_texture,
    emblem_to_legacy_dds,
    forza_emblem_image,
    forza_emblem_logo,
    forza_emblem_tile,
    pack_emblem_atlas,
)
from .card import _decode_emblem_tile_rgba as _decode_emblem_tile_rgba
from .card import _downsample_premul_2x as _downsample_premul_2x
from .card import _emblem_dds_dims as _emblem_dds_dims
from .card import _encode_dxt5_level as _encode_dxt5_level
from .card import _gaussian_blur_2d as _gaussian_blur_2d
from .card import _hires_atlas_header as _hires_atlas_header
from .card import _pack_legacy_emblem_atlas as _pack_legacy_emblem_atlas
from .card import _read_fh1_emblem as _read_fh1_emblem
from .card import _read_fm4_emblem as _read_fm4_emblem
from .card import _resample_1d_premul as _resample_1d_premul
from .card import _resample_premul_rgba as _resample_premul_rgba
from .cli import _cmd_backdrop as _cmd_backdrop
from .cli import _coverage_heatmap as _coverage_heatmap
from .cli import main
from .emblem_jobs import _collect_emblem_plates as _collect_emblem_plates
from .emblem_jobs import _default_gamedbs as _default_gamedbs
from .emblem_jobs import _emblem_plate_task as _emblem_plate_task
from .emblem_jobs import _forza_car_cache_dir as _forza_car_cache_dir
from .emblem_jobs import emblem_nameplate
from .emblem_mesh import (
    EMBLEM_ALPHA_CUT,
    EMBLEM_CHROME_SECTIONS,
    EMBLEM_CLUSTER_GAP_M,
    EMBLEM_EXCLUDE_SECTIONS,
    EMBLEM_MATERIALS,
)
from .emblem_mesh import _build_cluster_candidate as _build_cluster_candidate
from .emblem_mesh import _cells_touch_3d as _cells_touch_3d
from .emblem_mesh import _cluster_triangles_3d as _cluster_triangles_3d
from .emblem_mesh import _collect_adjacent_chrome as _collect_adjacent_chrome
from .emblem_mesh import _collect_carbin_badge_tris as _collect_carbin_badge_tris
from .emblem_mesh import _emblem_grid_hash as _emblem_grid_hash
from .emblem_mesh import _emblem_visible_mask as _emblem_visible_mask
from .emblem_mesh import _extract_emblem_clusters as _extract_emblem_clusters
from .emblem_mesh import _pca_surface_normal as _pca_surface_normal
from .emblem_mesh import _rasterize_emblem_cluster as _rasterize_emblem_cluster
from .emblem_mesh import _style_emblem_plate as _style_emblem_plate
from .font import _GLYPH_IMAGES_CACHE as _GLYPH_IMAGES_CACHE
from .font import _VANILLA_FONT_PAGE0 as _VANILLA_FONT_PAGE0
from .font import (
    BLANK_CODE,
    FREE_CODES,
    HUD_SLOT_CODES,
    SPARE_CODES,
    UNTESTED_CODES,
    VEHICLES_FONT,
    WIDE_FIRST,
    add_glyphs,
    font_package,
    font_texture,
    glyph_images,
    read_glyphs,
)
from .font import _decode_vanilla_font_page0 as _decode_vanilla_font_page0
from .font import _dxt5_sparse as _dxt5_sparse
from .font import _font_uid as _font_uid
from .font import _shelf_pack as _shelf_pack
from .glyphs import CONTROL_CODES, plan_glyphs, plan_wide_glyphs
from .glyphs import _plate_keys as _plate_keys
from .image import Image
from .image import _area_weights as _area_weights
from .image import _mask_box as _mask_box
from .image import _rescale as _rescale
from .jobs import _PICTURE as _PICTURE
from .jobs import _THREAD_RENDER_MAX as _THREAD_RENDER_MAX
from .jobs import _logo_task as _logo_task
from .jobs import _picture_task as _picture_task
from .jobs import _picture_task_threaded as _picture_task_threaded
from .jobs import _plate_task as _plate_task
from .jobs import _Renders as _Renders
from .jobs import _start_render_process as _start_render_process
from .jobs import (
    finish_picture,
    one_blas_thread,
    picture_plate_keys,
)
from .layout import _BACKDROP_SEED as _BACKDROP_SEED
from .layout import (
    BADGE_BOX,
    BADGE_CELL,
    CAR_FRAME,
    CELL,
    LAYOUT_MATCH,
    PANEL,
    PICTURE_SIZE,
    PLATE_CELL,
    PLATE_CENTRE_Y,
    glyph_y,
    match_glyph,
)
from .lettering import _TEXT_PLATES as _TEXT_PLATES
from .lettering import (
    CHAR_FOLD,
    MARK_STACK,
    MARKS_ABOVE,
    MARKS_BELOW,
    NARROW,
    PLATE_RENDER_H,
    PLATE_TILE,
    STROKES,
    TEXT_BADGE_H,
    TEXT_FOLD,
    badge_glyph,
    glyph_strokes,
    maker_badge,
    missing_glyphs,
    nameplate,
    text_plate,
)
from .lettering import _plate_coverage as _plate_coverage
from .lettering import _segment_distance as _segment_distance
from .lettering import _text_plate as _text_plate
from .nameplates import (
    Nameplate,
    plate_car_key,
    resolve_nameplates,
    standalone_nameplates,
    write_nameplates,
)
from .nameplates import _fill_text_plates as _fill_text_plates
from .nameplates import _plate_artwork as _plate_artwork
from .nameplates import _source_plates as _source_plates
from .picture import _PREVIEW_GREY_CACHE as _PREVIEW_GREY_CACHE
from .picture import (
    RENDER_SIZE,
    compose_picture,
    glyph_offset,
    picture_dds,
    preview_rgba,
    render_car,
    vanilla_glyph,
)
from .picture import _fit_shadow as _fit_shadow
from .picture import _glyph_layer as _glyph_layer
from .picture import _picture_fit as _picture_fit
from .pipeline import _build as _build
from .pipeline import build, glyph_test, write_hud_lua, write_locales
from .silhouette import _bool_u8 as _bool_u8
from .silhouette import _cov_iou_scorer as _cov_iou_scorer
from .silhouette import _eval_silhouette_grid as _eval_silhouette_grid
from .silhouette import _fit_vanilla_silhouette as _fit_vanilla_silhouette
from .silhouette import _iou_on as _iou_on
from .silhouette import _place_coverage as _place_coverage
from .silhouette import _refine_box as _refine_box
from .silhouette import _refine_box_accel as _refine_box_accel
from .silhouette import _refine_box_cands as _refine_box_cands
from .sources import _LOGO_IMAGE_CACHE as _LOGO_IMAGE_CACHE
from .sources import _LOGO_IMAGE_CACHE_MAX as _LOGO_IMAGE_CACHE_MAX
from .sources import (
    LOGO_ALIASES,
    LOGO_FOLDERS,
    ForzaUI,
    cached_logo_image,
    forza_car_image,
    logo_image,
    read_xds_rgba,
    trim_logo,
    untile32,
)
from .sources import _file_stat_key as _file_stat_key
from .sources import _forza_ui_cache_key as _forza_ui_cache_key
from .strings import _FORZA_CAR_IDS as _FORZA_CAR_IDS
from .strings import _STRINGS_CACHE as _STRINGS_CACHE
from .strings import (
    FIRST_STRING_ID,
    GLYPH_STRING_BASE,
    MAKE_ALIASES,
    VEHICLE_STATS_LUA,
    add_strings,
    car_texts,
    dsf_make,
    forza_car_id,
    glyph_strings,
    normalized_models,
    pretty_model,
    read_strings,
    require_vanilla_stats,
    stock_model,
    vanilla_codes,
    vanilla_stats,
)
from .strings import _forza_car_id_map as _forza_car_id_map
from .strings import _normalize_model_name as _normalize_model_name
from .tables import _find_picture_in_tables as _find_picture_in_tables
from .tables import _new_uid as _new_uid
from .tables import _texc as _texc
from .tables import (
    add_pictures,
    append_patch,
    find_picture,
    name_hash,
    read_tables,
    vanilla_file,
)

# Keep the original public names. Private helpers remain available by explicit import.
__all__ = [
    "BACKDROP_CACHE",
    "BACKDROP_COV_CACHE",
    "BACKDROP_FILLED_CACHE",
    "BACKDROP_FILLED_META_CACHE",
    "BACKDROP_FIT_RECALL",
    "BACKDROP_META_CACHE",
    "BACKDROP_MIN_OBS",
    "BADGE_BOX",
    "BADGE_CELL",
    "BLANK_CODE",
    "CACHE",
    "CARD_ATLAS_SIZE",
    "CARD_SF_BOX",
    "CAR_FRAME",
    "CELL",
    "CHAR_FOLD",
    "CONTROL_CODES",
    "DXT5_BLOCK",
    "EMBLEM_ALPHA_CUT",
    "EMBLEM_ATLAS_MIPS",
    "EMBLEM_ATLAS_SIZE",
    "EMBLEM_BLOCK_SRC",
    "EMBLEM_CHROME_SECTIONS",
    "EMBLEM_CLUSTER_GAP_M",
    "EMBLEM_EXCLUDE_SECTIONS",
    "EMBLEM_FIELD",
    "EMBLEM_HIRES_SCALE",
    "EMBLEM_MATERIALS",
    "EMBLEM_PAD_X",
    "EMBLEM_PAD_Y",
    "EMBLEM_PLATE_BOX",
    "EMBLEM_SHADOW_OFFSET",
    "EMBLEM_SHADOW_OPACITY",
    "EMBLEM_SHADOW_SIGMA",
    "EMBLEM_SLOTS",
    "EMBLEM_SLOT_DX",
    "EMBLEM_SLOT_DY",
    "EMBLEM_TILE_DXT5_SIZE",
    "EMBLEM_TILE_SIZE",
    "FH1_EMBLEM_PATHS",
    "FH1_HORIZON_EMBLEM_PATHS",
    "FIRST_STRING_ID",
    "FIT_LEFT",
    "FM4_EMBLEM_PATH",
    "FM4_EMBLEM_PATHS",
    "FORZA_LOGO_UID",
    "FREE_CODES",
    "GLYPH_STRING_BASE",
    "HUD_SLOT_CODES",
    "LAYOUT_MATCH",
    "LOGO_ALIASES",
    "LOGO_FOLDERS",
    "MAKE_ALIASES",
    "MARKS_ABOVE",
    "MARKS_BELOW",
    "MARK_STACK",
    "MAX_EMBLEMS",
    "NARROW",
    "PANEL",
    "PICTURE_SIZE",
    "PLATE_CELL",
    "PLATE_CENTRE_Y",
    "PLATE_RENDER_H",
    "PLATE_TILE",
    "RENDER_SIZE",
    "REPO",
    "RGB565_GREY_TOL",
    "SPARE_CODES",
    "STROKES",
    "TEXT_BADGE_H",
    "TEXT_FOLD",
    "TONE_KEYS",
    "UNTESTED_CODES",
    "VEHICLES_FONT",
    "VEHICLE_STATS_LUA",
    "WIDE_FIRST",
    "ForzaUI",
    "Image",
    "Nameplate",
    "Path",
    "add_glyphs",
    "add_pictures",
    "add_strings",
    "annotations",
    "append_patch",
    "argparse",
    "badge_glyph",
    "build",
    "cached_logo_image",
    "car_texts",
    "child",
    "chnk",
    "compose_picture",
    "copy",
    "dataclass",
    "dds_fmt",
    "dsf_make",
    "emblem_dds",
    "emblem_nameplate",
    "emblem_texture",
    "emblem_to_legacy_dds",
    "find_picture",
    "finish_picture",
    "fit_cameras",
    "font_package",
    "font_texture",
    "forza_car_id",
    "forza_car_image",
    "forza_emblem_image",
    "forza_emblem_logo",
    "forza_emblem_tile",
    "game_paths",
    "glyph_images",
    "glyph_offset",
    "glyph_strings",
    "glyph_strokes",
    "glyph_test",
    "glyph_y",
    "hashlib",
    "io",
    "itertools",
    "json",
    "logo_image",
    "main",
    "maker_badge",
    "match_glyph",
    "math",
    "measure_layout",
    "missing_glyphs",
    "name_hash",
    "nameplate",
    "normalized_models",
    "np",
    "one_blas_thread",
    "os",
    "pack_emblem_atlas",
    "payload",
    "picture_dds",
    "picture_plate_keys",
    "picture_tone",
    "plan_glyphs",
    "plan_wide_glyphs",
    "plate_car_key",
    "plate_fonts",
    "pretty_model",
    "preview_rgba",
    "read_glyphs",
    "read_picture",
    "read_strings",
    "read_tables",
    "read_xds_rgba",
    "recover_backdrop_from_masks",
    "render_car",
    "require_vanilla_stats",
    "resolve_nameplates",
    "standalone_nameplates",
    "stock_model",
    "struct",
    "sys",
    "text_plate",
    "trim_logo",
    "untile32",
    "vanilla_backdrop",
    "vanilla_backdrop_car_keys",
    "vanilla_backdrop_finalize",
    "vanilla_backdrop_masks_subset",
    "vanilla_backdrop_with_coverage",
    "vanilla_car_mask",
    "vanilla_codes",
    "vanilla_file",
    "vanilla_glyph",
    "vanilla_picture_names",
    "vanilla_pictures",
    "vanilla_stats",
    "write_hud_lua",
    "write_locales",
    "write_nameplates",
    "xds",
    "zipfile",
]

# web/worker_py.py uses the original module name to recognize the cacheable
# implementation and bypass the cache for replacements.
car_texts.__module__ = __name__


class _GuiAssets(_ModuleType):
    """Keep the web worker's per-build paths and the lettering tile override writable."""

    def __setattr__(self, name, value):
        if name == "CACHE":
            backdrop.CACHE = value
        elif name == "VEHICLE_STATS_LUA":
            strings.VEHICLE_STATS_LUA = backdrop.VEHICLE_STATS_LUA = nameplates.VEHICLE_STATS_LUA = value
        elif name == "PLATE_TILE":
            lettering.PLATE_TILE = value
        super().__setattr__(name, value)


sys.modules[__name__].__class__ = _GuiAssets
