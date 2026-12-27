"""Live digital displays in the cockpit view, through DSF's own digital dials.

Driver: San Francisco has a live digital-dashboard path of its own, used by 14
vanilla interiors (Volt, LP670, Alfa 8C, ...; research/cockpit.md, "Digital
displays"): materials `*_Digital_Dials.matxml` whose vertex shader adds
`g_fDigiData[(id - 1) * 4 + comp]` to the vertex's v texture coordinate. The
vertex format is the needles' (DashboardInstrument (u, v, id, comp)), and the
game fills, every frame (FUN_00891670):

    id 1, comp 0: rpm / redline x 0.5
    id 2, comp 0..3: mph digits, units to thousands: (digit + 1) x 23/256,
                     0 for a leading blank
    id 6, comp 0: gear / 7 (0 = reverse)
    id 7, comp 0: 0.5 when the gear isn't reverse
    ids 3..5: dsfcars.asi supplies km/h digits, rpm digits, the FLASH clock
              and needle RPM clamped to [p40,p42]. Component 5.x stays zero.

The Volt digital shader draws opaque digit and gear strips over their own
backgrounds. FORZA_Dashboard also evaluates Anark opacity curves for each visible
element, with control data in the same texture. Mixed transform tracks still
use the legacy sampled bar columns (research/cockpit.md, #506).
"""

from __future__ import annotations

import itertools
import math
import struct
from bisect import bisect_left, bisect_right
from dataclasses import dataclass, field

import numpy as np

from dsfforza.convert import dash_shader

from .geometry import _bary_3d as _bary_3d
from .geometry import _clean_poly as _clean_poly
from .geometry import _clip_axis as _clip_axis
from .geometry import _clip_halfplane as _clip_halfplane
from .geometry import _edge_tjunction_hits as _edge_tjunction_hits
from .geometry import _edge_tjunction_scan as _edge_tjunction_scan
from .geometry import _insert_tjunctions as _insert_tjunctions
from .geometry import _is_convex as _is_convex
from .geometry import _oriented_fan as _oriented_fan
from .geometry import _patch_components as _patch_components
from .geometry import _point_in_tris_2d as _point_in_tris_2d
from .geometry import _poly_area as _poly_area
from .geometry import _poly_bbox as _poly_bbox
from .geometry import _rect_covered as _rect_covered
from .geometry import _split_by_convex as _split_by_convex
from .geometry import _tjunction_edge_cache_accel as _tjunction_edge_cache_accel
from .model import BAR_LIT_FROM as BAR_LIT_FROM
from .model import BLANK_TEXT as BLANK_TEXT
from .model import CELL_BLUR as CELL_BLUR
from .model import CELL_MARGIN as CELL_MARGIN
from .model import CELL_SHOWN as CELL_SHOWN
from .model import CHANGES as CHANGES
from .model import COLUMN as COLUMN
from .model import DDS_CAPS_SRGB as DDS_CAPS_SRGB
from .model import DIGIT_PITCH as DIGIT_PITCH
from .model import EDGE_SHOWN as EDGE_SHOWN
from .model import GEAR as GEAR
from .model import GEAR_CHARS as GEAR_CHARS
from .model import GEAR_PITCH as GEAR_PITCH
from .model import KMH_DIGITS as KMH_DIGITS
from .model import KMH_PER_MPH as KMH_PER_MPH
from .model import LIT_DIFFERENCE as LIT_DIFFERENCE
from .model import MAX_BAR_COLUMNS as MAX_BAR_COLUMNS
from .model import MIN_ARTWORK as MIN_ARTWORK
from .model import MODL_FLAG as MODL_FLAG
from .model import NEEDLE_ASPECT as NEEDLE_ASPECT
from .model import NEEDLE_LIFT as NEEDLE_LIFT
from .model import NEEDLE_METERS as NEEDLE_METERS
from .model import NEEDLE_SAMPLES as NEEDLE_SAMPLES
from .model import PALETTE as PALETTE
from .model import PIECE_SIZE as PIECE_SIZE
from .model import PLANAR_TOLERANCE as PLANAR_TOLERANCE
from .model import RPM as RPM
from .model import RPM_METERS as RPM_METERS
from .model import RPM_STEPS as RPM_STEPS
from .model import RT_H as RT_H
from .model import RT_W as RT_W
from .model import SCALE as SCALE
from .model import SEGMENT_DETAIL as SEGMENT_DETAIL
from .model import SEGMENT_FOREIGN as SEGMENT_FOREIGN
from .model import SEGMENT_HULL as SEGMENT_HULL
from .model import SEGMENT_STEPS as SEGMENT_STEPS
from .model import SHEET_SAFE_DEPTH as SHEET_SAFE_DEPTH
from .model import SHEET_SEPARATION_MIN as SHEET_SEPARATION_MIN
from .model import SPEED_DIGITS as SPEED_DIGITS
from .model import SPEED_SLOTS as SPEED_SLOTS
from .model import STATIC as STATIC
from .model import STATIC_DETAIL as STATIC_DETAIL
from .model import STATIC_SHARE as STATIC_SHARE
from .model import TACH_DIGITS as TACH_DIGITS
from .model import TACH_PITCH as TACH_PITCH
from .model import VANILLA_MATERIAL as VANILLA_MATERIAL
from .model import VANILLA_STRIDE as VANILLA_STRIDE
from .model import VANILLA_TEXTURE as VANILLA_TEXTURE
from .model import DigitalPlan as DigitalPlan
from .model import DisplayPatch as DisplayPatch
from .model import Quad as Quad
from .model import bar_v as bar_v
from .model import coverage as coverage
from .model import pixel_size as pixel_size
from .model import run_outline as run_outline
from .model import zipper as zipper
from .needles import _fit_needle_turn as _fit_needle_turn
from .needles import _needle_frame as _needle_frame
from .needles import _needle_pivot as _needle_pivot
from .needles import _needles as _needles
from .needles import _pose as _pose
from .needles import _set_meter as _set_meter
from .needles import _turning as _turning
from .needles import gauge_scale as gauge_scale
from .needles import needle_geometry as needle_geometry
from .needles import needle_mask as needle_mask
from .partition import _bar_layer_overlaps as _bar_layer_overlaps
from .partition import _collect_planar_interior_runs as _collect_planar_interior_runs
from .partition import _comp_rt_area as _comp_rt_area
from .partition import _cut_row_runs_prepared as _cut_row_runs_prepared
from .partition import _cut_tri_overlays_prepared as _cut_tri_overlays_prepared
from .partition import _drop_redundant_sheets as _drop_redundant_sheets
from .partition import _emit_partitioned_quads as _emit_partitioned_quads
from .partition import _face_uvs as _face_uvs
from .partition import _partition_component as _partition_component
from .partition import _prepare_partition_inputs as _prepare_partition_inputs
from .partition import _slice_row_bands_prepared as _slice_row_bands_prepared
from .plan import build_plan as build_plan
from .render import _axis_coverage as _axis_coverage
from .render import _cell_sample as _cell_sample
from .render import _live_rgb as _live_rgb
from .render import _preview_needle as _preview_needle
from .render import _sample as _sample
from .render import digi_data as digi_data
from .render import preview as preview
from .rpm_cells import _accumulate_rpm_events as _accumulate_rpm_events
from .rpm_cells import _accumulate_rpm_events_accel as _accumulate_rpm_events_accel
from .rpm_cells import _apply_rpm_diff as _apply_rpm_diff
from .rpm_cells import _bar_cell_steps as _bar_cell_steps
from .rpm_cells import _block_values as _block_values
from .rpm_cells import _blocks as _blocks
from .rpm_cells import _blur as _blur
from .rpm_cells import _blur_fallback as _blur_fallback
from .rpm_cells import _lower_median_valid as _lower_median_valid
from .rpm_cells import bar_cells as bar_cells
from .rpm_cells import cell_runs as cell_runs
from .rpm_cells import static_detail as static_detail
from .scene import _bbox as _bbox
from .scene import _blit_meter_gear as _blit_meter_gear
from .scene import _layer as _layer
from .scene import _layer_cropped as _layer_cropped
from .scene import _meter_gear_boxes as _meter_gear_boxes
from .scene import _meter_gear_strips as _meter_gear_strips
from .scene import _pack_cell_crops as _pack_cell_crops
from .scene import _pack_meter_gear as _pack_meter_gear
from .scene import _palette as _palette
from .scene import _rest_state as _rest_state
from .scene import _rgba as _rgba
from .scene import _shown_box as _shown_box
from .scene import _shown_spans as _shown_spans
from .scene import _subtree as _subtree
from .scene import _supports_tach_digits as _supports_tach_digits
from .scene import speed_units as speed_units
from .segments import _area as _area
from .segments import _components as _components
from .segments import _hull as _hull
from .segments import _labels as _labels
from .segments import _mask_runs_cropped as _mask_runs_cropped
from .segments import _means as _means
from .segments import _polygon_mask as _polygon_mask
from .segments import _rect as _rect
from .segments import _segment_labels as _segment_labels
from .segments import _union_adjacent_runs as _union_adjacent_runs
from .segments import bar_segments as bar_segments
from .segments import edge_pieces as edge_pieces
from .vanilla import _VANILLA as _VANILLA
from .vanilla import _VANILLA_VB as _VANILLA_VB
from .vanilla import _position_w as _position_w
from .vanilla import _vertices_stride16 as _vertices_stride16
from .vanilla import _volt_first as _volt_first
from .vanilla import dxt5_dds as dxt5_dds
from .vanilla import vanilla_buffer as vanilla_buffer
from .vanilla import vanilla_material as vanilla_material
from .vanilla import vertices as vertices

# Preserve the original public namespace. Private helpers remain directly importable
# by cockpit conversion, tests, and accelerator parity checks.
__all__ = [
    "BAR_LIT_FROM",
    "BLANK_TEXT",
    "CELL_BLUR",
    "CELL_MARGIN",
    "CELL_SHOWN",
    "CHANGES",
    "COLUMN",
    "DDS_CAPS_SRGB",
    "DIGIT_PITCH",
    "EDGE_SHOWN",
    "GEAR",
    "GEAR_CHARS",
    "GEAR_PITCH",
    "KMH_DIGITS",
    "KMH_PER_MPH",
    "LIT_DIFFERENCE",
    "MAX_BAR_COLUMNS",
    "MIN_ARTWORK",
    "MODL_FLAG",
    "NEEDLE_ASPECT",
    "NEEDLE_LIFT",
    "NEEDLE_METERS",
    "NEEDLE_SAMPLES",
    "PALETTE",
    "PIECE_SIZE",
    "PLANAR_TOLERANCE",
    "RPM",
    "RPM_METERS",
    "RPM_STEPS",
    "RT_H",
    "RT_W",
    "SCALE",
    "SEGMENT_DETAIL",
    "SEGMENT_FOREIGN",
    "SEGMENT_HULL",
    "SEGMENT_STEPS",
    "SHEET_SAFE_DEPTH",
    "SHEET_SEPARATION_MIN",
    "SPEED_DIGITS",
    "SPEED_SLOTS",
    "STATIC",
    "STATIC_DETAIL",
    "STATIC_SHARE",
    "TACH_DIGITS",
    "TACH_PITCH",
    "VANILLA_MATERIAL",
    "VANILLA_STRIDE",
    "VANILLA_TEXTURE",
    "DigitalPlan",
    "DisplayPatch",
    "Quad",
    "annotations",
    "bar_cells",
    "bar_segments",
    "bar_v",
    "bisect_left",
    "bisect_right",
    "build_plan",
    "cell_runs",
    "coverage",
    "dash_shader",
    "dataclass",
    "digi_data",
    "dxt5_dds",
    "edge_pieces",
    "field",
    "gauge_scale",
    "itertools",
    "math",
    "needle_geometry",
    "needle_mask",
    "np",
    "pixel_size",
    "preview",
    "run_outline",
    "speed_units",
    "static_detail",
    "struct",
    "vanilla_buffer",
    "vanilla_material",
    "vertices",
    "zipper",
]
