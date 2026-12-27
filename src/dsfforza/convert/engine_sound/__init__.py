"""Give a ported car its own Forza engine sound (media swap into a vanilla Wwise bank).

DSF drives a vehicle's engine with two sets of rpm-layered loops in its
Wwise bank (research/engine-sound.md): set A is played by the event at
VSVH+04 on emitter A, set B by VSVH+0C on emitter B. Each loop is a Sound
with a pitch curve 1200*log2(rpm / recording rpm) on vehicle_rpm and a
layer crossfade on vehicle_rpm. The game maps the car's normalised rpm
(VO3D p40..p42) onto VSVH+94..+98, the bank's rpm range.

The conversion keeps a vanilla template bank's hierarchy (events, switches,
layers, load and speed RTPCs) and replaces the loops of both sets:

1. Forza: <car>_ET.xml gives idle/redline and the HT file per emission;
   the HT file gives the FSB bank and every loop's rpm (src/dsfforza/formats/forza_audio.py).
   One emission per set (A = engine ambience, since emitter A sits at the
   engine; B = exhaust, emitter B at the exhaust marker); as many loops as
   the set has slots are picked, spread over idle..redline.
2. Each loop is cut to at most --max-seconds with a crossfaded seam, resampled
   (periodic FFT resample) to 32 kHz and a whole number of 64-sample ADPCM
   blocks, scaled to the template set's loudness and encoded to Wwise IMA ADPCM.
3. Crossfade and other vehicle_rpm curves are warped from the template's rpm
   recording rpms to the Forza ones. Where a layer retains both neighbours
   of an HT handoff, its overlap sets the fade interval. The pitch curves are
   1200*log2(rpm / Forza recording rpm) on x points the loops of a crossfade layer
   share (shared_grid), so loops heard together stay in tune with each other, as
   in every vanilla set. VSVH+94/+98 become the ET's audio idle/redline, and
   port_car sets the VO3D's p596 to 0, so the rpm the bank gets is linear in the
   engine rpm (research/engine-sound.md, "Pitch"). VSVH+4C (engine type) follows
   the Forza cylinder count.
4. Bank ID, every HIRC object, layer and media ID get fresh IDs (Wwise
   indexes them globally: a copy with the template's IDs would play the
   template's media whenever that car is loaded first), and the VSVH event
   fields follow. Fresh IDs live in a deterministic 23-bit car namespace
   derived from the car's Wwise bank name (`car_namespace`: `fnv1` of
   `dsfforza_<game>_<media>`), with 9 bits (512 slots) per bank: independent
   of build-time spool ID, avoiding all vanilla/WWiseDefault.pck reserved IDs
   (`fresh_ids`).

Templates (`template_order`): vanilla sample banks with the 370Z layout (two
loop sets of 6 to 8 loops, no granular GRBK), in the order of
src/dsfforza/build/host_select.py's sound ranking for the car (identity, engine, era), the
explicit --sound-host first. port_car tries them, and shorter loops, until the
car's NONR fits its 0x6D000 buffer, and keeps the host's sound when none does.

Commands:

    uv run dsff engine_sound convert --car MAZ_RX7_97 --game fh1 --host 227 --out out/sound/MAZ_RX7_97
    uv run dsff engine_sound cache-tuning  # alongside the existing .fsb and WAV caches
    uv run dsff engine_sound apply out/sound/build/dngvehicles.sp out/sound/build/dngvehicles.sound.sp \\
        --spool 1 --sound out/sound/MAZ_RX7_97
    uv run dsff engine_sound sets 227          # a vanilla bank's loop sets
    uv run dsff engine_sound templates         # vanilla banks usable as templates
    uv run dsff engine_sound lint out/testdrive8/dngvehicles.sp --id 1 [--vanilla ...]

convert outputs in --out: SBAK.bin, VSVH.bin, report.json, wav/ (every new
loop as the game will decode it) and sweep_{template,new}.wav (an offline
render of an idle -> redline -> idle sweep through both sets' curves, full load).
"""

from __future__ import annotations

import argparse as argparse
import contextlib as contextlib
import copy as copy
import hashlib as hashlib
import itertools as itertools
import json as json
import math as math
import os as os
import shutil as shutil
import struct as struct
import sys as sys
import wave as wave
from dataclasses import dataclass as dataclass
from dataclasses import field as field
from pathlib import Path as Path
from types import ModuleType as _ModuleType

import numpy as np

from dsfforza import REPO as REPO
from dsfforza.formats import wwise_bank as wb
from dsfforza.formats.chnk import read_chunk as read_chunk
from dsfforza.formats.chnk import read_root as read_root
from dsfforza.formats.chnk import write_chunk as write_chunk

from . import audio as audio
from . import build as build
from . import checks as checks
from . import cli as cli
from . import constants as constants
from . import curves as curves
from . import forza as forza
from . import index as index
from . import plan as plan
from . import preview as preview
from . import rtpc as rtpc
from . import template as template
from .audio import (
    CUT_SLACK as CUT_SLACK,
)
from .audio import (
    XMA_FRAME_SAMPLES as XMA_FRAME_SAMPLES,
)
from .audio import (
    _cut_candidates as _cut_candidates,
)
from .audio import (
    _peak_normalize as _peak_normalize,
)
from .audio import (
    periodic_resample as periodic_resample,
)
from .audio import (
    read_wav as read_wav,
)
from .audio import (
    rms as rms,
)
from .audio import (
    seamless as seamless,
)
from .audio import (
    to_bank_rate as to_bank_rate,
)
from .audio import (
    write_wav as write_wav,
)
from .build import (
    Sound as Sound,
)
from .build import (
    _apply_volume_mix as _apply_volume_mix,
)
from .build import (
    _combustion as _combustion,
)
from .build import (
    _hybrid_anchor as _hybrid_anchor,
)
from .build import (
    _install_motor as _install_motor,
)
from .build import (
    _rpm_volume_curve as _rpm_volume_curve,
)
from .build import (
    _volume_knots as _volume_knots,
)
from .build import (
    build_sound as build_sound,
)
from .checks import (
    _content as _content,
)
from .checks import (
    _sound_records as _sound_records,
)
from .checks import (
    _vsrt_children as _vsrt_children,
)
from .checks import (
    bank_defined_ids as bank_defined_ids,
)
from .checks import (
    is_forza_bank as is_forza_bank,
)
from .checks import (
    lint as lint,
)
from .checks import (
    lint_bank as lint_bank,
)
from .checks import (
    same_structure as same_structure,
)
from .cli import (
    _cache_tuning as _cache_tuning,
)
from .cli import (
    apply as apply,
)
from .cli import (
    main as main,
)
from .constants import (
    BUS_EXT as BUS_EXT,
)
from .constants import (
    CACHE as CACHE,
)
from .constants import (
    DEFAULT_DSF as DEFAULT_DSF,
)
from .constants import (
    EMISSION_GROUP as EMISSION_GROUP,
)
from .constants import (
    EMISSION_LEVEL as EMISSION_LEVEL,
)
from .constants import (
    ENGINE_TYPE_FIELD as ENGINE_TYPE_FIELD,
)
from .constants import (
    ENGINE_TYPES as ENGINE_TYPES,
)
from .constants import (
    EVENT_FIELDS as EVENT_FIELDS,
)
from .constants import (
    ID_LOCAL_BITS as ID_LOCAL_BITS,
)
from .constants import (
    ID_NAMESPACE_BITS as ID_NAMESPACE_BITS,
)
from .constants import (
    ID_NAMESPACE_MAX as ID_NAMESPACE_MAX,
)
from .constants import (
    MAX_SECONDS as MAX_SECONDS,
)
from .constants import (
    PEAK_TARGET as PEAK_TARGET,
)
from .constants import (
    PITCH_END as PITCH_END,
)
from .constants import (
    PITCH_LIMIT as PITCH_LIMIT,
)
from .constants import (
    RATE as RATE,
)
from .constants import (
    RPM as RPM,
)
from .constants import (
    RPM_JITTER as RPM_JITTER,
)
from .constants import (
    RPM_NOISE as RPM_NOISE,
)
from .constants import (
    SET_EMISSIONS as SET_EMISSIONS,
)
from .constants import (
    TEMPLATE_SLOTS as TEMPLATE_SLOTS,
)
from .constants import (
    VANILLA_INDEX_VERSION as VANILLA_INDEX_VERSION,
)
from .constants import (
    VO3D_AUDIO_SHAPE as VO3D_AUDIO_SHAPE,
)
from .constants import (
    VOLUME_MIN_DB as VOLUME_MIN_DB,
)
from .constants import (
    VSVH_EVENTS as VSVH_EVENTS,
)
from .constants import (
    VSVH_SIZE as VSVH_SIZE,
)
from .constants import (
    fnv1 as fnv1,
)
from .constants import (
    write_atomic as write_atomic,
)
from .curves import (
    _apply_ht_handoffs as _apply_ht_handoffs,
)
from .curves import (
    _apply_layer_fades as _apply_layer_fades,
)
from .curves import (
    _apply_slot0_rpm_min as _apply_slot0_rpm_min,
)
from .curves import (
    _eligible_slot0_sounds as _eligible_slot0_sounds,
)
from .curves import (
    _ht_pair as _ht_pair,
)
from .curves import (
    _ht_windows as _ht_windows,
)
from .curves import (
    _pitch_groups as _pitch_groups,
)
from .curves import (
    _resize_layer_points as _resize_layer_points,
)
from .curves import (
    _template_x as _template_x,
)
from .curves import (
    pitch_error as pitch_error,
)
from .curves import (
    retune as retune,
)
from .curves import (
    shared_grid as shared_grid,
)
from .forza import (
    ForzaLoop as ForzaLoop,
)
from .forza import (
    _audio_sources as _audio_sources,
)
from .forza import (
    _cached_pack as _cached_pack,
)
from .forza import (
    _decoded as _decoded,
)
from .forza import (
    _disc_folder as _disc_folder,
)
from .forza import (
    _dsp_volume_for as _dsp_volume_for,
)
from .forza import (
    _engine_bank as _engine_bank,
)
from .forza import (
    _engine_tuning as _engine_tuning,
)
from .forza import (
    _media_parts as _media_parts,
)
from .forza import (
    _resolve_upgrade_ht as _resolve_upgrade_ht,
)
from .forza import (
    forza_engine as forza_engine,
)
from .forza import (
    isos_for as isos_for,
)
from .forza import (
    nearest_tuning as nearest_tuning,
)
from .forza import (
    package_content_id as package_content_id,
)
from .forza import (
    pick_emissions as pick_emissions,
)
from .forza import (
    pick_loops as pick_loops,
)
from .index import (
    _PCK_BANK_TAGS as _PCK_BANK_TAGS,
)
from .index import (
    _VANILLA_INDEX_MEMO as _VANILLA_INDEX_MEMO,
)
from .index import (
    _pck_bank_ids as _pck_bank_ids,
)
from .index import (
    _read_vanilla_index_cache as _read_vanilla_index_cache,
)
from .index import (
    bank_ids as bank_ids,
)
from .index import (
    car_namespace as car_namespace,
)
from .index import (
    engine_type as engine_type,
)
from .index import (
    find_pck as find_pck,
)
from .index import (
    fresh_ids as fresh_ids,
)
from .index import (
    game_dir as game_dir,
)
from .index import (
    pck_ids as pck_ids,
)
from .index import (
    vanilla_index as vanilla_index,
)
from .plan import (
    Plan as Plan,
)
from .plan import (
    install as install,
)
from .plan import (
    summary as summary,
)
from .plan import (
    template_order as template_order,
)
from .preview import (
    _play as _play,
)
from .preview import (
    pitch_ranges as pitch_ranges,
)
from .preview import (
    render_sweep as render_sweep,
)
from .preview import (
    slot_curves as slot_curves,
)
from .rtpc import (
    _CUBIC as _CUBIC,
)
from .rtpc import (
    _DB_MAX as _DB_MAX,
)
from .rtpc import (
    _DB_SCALE as _DB_SCALE,
)
from .rtpc import (
    _DB_TABLE as _DB_TABLE,
)
from .rtpc import (
    _FADE_MAX as _FADE_MAX,
)
from .rtpc import (
    _FADE_TABLE as _FADE_TABLE,
)
from .rtpc import (
    _POWER as _POWER,
)
from .rtpc import (
    _RECIP as _RECIP,
)
from .rtpc import (
    _RTPC_INTERVALS as _RTPC_INTERVALS,
)
from .rtpc import (
    _lookup as _lookup,
)
from .rtpc import (
    _rpm_volume as _rpm_volume,
)
from .rtpc import (
    _rtpc_tables as _rtpc_tables,
)
from .rtpc import (
    _voice_db as _voice_db,
)
from .rtpc import (
    _voice_gain as _voice_gain,
)
from .rtpc import (
    _volume_curve as _volume_curve,
)
from .rtpc import (
    _weight as _weight,
)
from .rtpc import (
    cents as cents,
)
from .rtpc import (
    curve_at as curve_at,
)
from .rtpc import (
    curve_at_many as curve_at_many,
)
from .rtpc import (
    support as support,
)
from .rtpc import (
    vehicle_rpm_span as vehicle_rpm_span,
)
from .rtpc import (
    warp as warp,
)
from .rtpc import (
    warp_many as warp_many,
)
from .rtpc import (
    warp_map as warp_map,
)
from .template import (
    Slot as Slot,
)
from .template import (
    _ancestor_chain as _ancestor_chain,
)
from .template import (
    _layer_vol_rtpcs as _layer_vol_rtpcs,
)
from .template import (
    _layer_width as _layer_width,
)
from .template import (
    _sound_bus as _sound_bus,
)
from .template import (
    _template_rtpc_db as _template_rtpc_db,
)
from .template import (
    exterior_sound as exterior_sound,
)
from .template import (
    loop_sets as loop_sets,
)
from .template import (
    play_target as play_target,
)
from .template import (
    recording_rpm as recording_rpm,
)
from .template import (
    set_media as set_media,
)
from .template import (
    set_of_objects as set_of_objects,
)
from .template import (
    slot_mix_info as slot_mix_info,
)
from .template import (
    subtree as subtree,
)
from .template import (
    vanilla_sound as vanilla_sound,
)

__all__ = [
    "BUS_EXT",
    "CACHE",
    "CUT_SLACK",
    "DEFAULT_DSF",
    "EMISSION_GROUP",
    "EMISSION_LEVEL",
    "ENGINE_TYPES",
    "ENGINE_TYPE_FIELD",
    "EVENT_FIELDS",
    "ID_LOCAL_BITS",
    "ID_NAMESPACE_BITS",
    "ID_NAMESPACE_MAX",
    "MAX_SECONDS",
    "PEAK_TARGET",
    "PITCH_END",
    "PITCH_LIMIT",
    "RATE",
    "REPO",
    "RPM",
    "RPM_JITTER",
    "RPM_NOISE",
    "SET_EMISSIONS",
    "TEMPLATE_SLOTS",
    "VANILLA_INDEX_VERSION",
    "VO3D_AUDIO_SHAPE",
    "VOLUME_MIN_DB",
    "VSVH_EVENTS",
    "VSVH_SIZE",
    "XMA_FRAME_SAMPLES",
    "_CUBIC",
    "_DB_MAX",
    "_DB_SCALE",
    "_DB_TABLE",
    "_FADE_MAX",
    "_FADE_TABLE",
    "_PCK_BANK_TAGS",
    "_POWER",
    "_RECIP",
    "_RTPC_INTERVALS",
    "_VANILLA_INDEX_MEMO",
    "ForzaLoop",
    "Path",
    "Plan",
    "Slot",
    "Sound",
    "_ancestor_chain",
    "_apply_ht_handoffs",
    "_apply_layer_fades",
    "_apply_slot0_rpm_min",
    "_apply_volume_mix",
    "_audio_sources",
    "_cache_tuning",
    "_cached_pack",
    "_combustion",
    "_content",
    "_cut_candidates",
    "_decoded",
    "_disc_folder",
    "_dsp_volume_for",
    "_eligible_slot0_sounds",
    "_engine_bank",
    "_engine_tuning",
    "_ht_pair",
    "_ht_windows",
    "_hybrid_anchor",
    "_install_motor",
    "_layer_vol_rtpcs",
    "_layer_width",
    "_lookup",
    "_media_parts",
    "_pck_bank_ids",
    "_peak_normalize",
    "_pitch_groups",
    "_play",
    "_read_vanilla_index_cache",
    "_resize_layer_points",
    "_resolve_upgrade_ht",
    "_rpm_volume",
    "_rpm_volume_curve",
    "_rtpc_tables",
    "_sound_bus",
    "_sound_records",
    "_template_rtpc_db",
    "_template_x",
    "_voice_db",
    "_voice_gain",
    "_volume_curve",
    "_volume_knots",
    "_vsrt_children",
    "_weight",
    "apply",
    "argparse",
    "bank_defined_ids",
    "bank_ids",
    "build_sound",
    "car_namespace",
    "cents",
    "contextlib",
    "copy",
    "curve_at",
    "curve_at_many",
    "dataclass",
    "engine_type",
    "exterior_sound",
    "field",
    "find_pck",
    "fnv1",
    "forza_engine",
    "fresh_ids",
    "game_dir",
    "hashlib",
    "install",
    "is_forza_bank",
    "isos_for",
    "itertools",
    "json",
    "lint",
    "lint_bank",
    "loop_sets",
    "main",
    "math",
    "nearest_tuning",
    "np",
    "os",
    "package_content_id",
    "pck_ids",
    "periodic_resample",
    "pick_emissions",
    "pick_loops",
    "pitch_error",
    "pitch_ranges",
    "play_target",
    "read_chunk",
    "read_root",
    "read_wav",
    "recording_rpm",
    "render_sweep",
    "retune",
    "rms",
    "same_structure",
    "seamless",
    "set_media",
    "set_of_objects",
    "shared_grid",
    "shutil",
    "slot_curves",
    "slot_mix_info",
    "struct",
    "subtree",
    "summary",
    "support",
    "sys",
    "template_order",
    "to_bank_rate",
    "vanilla_index",
    "vanilla_sound",
    "vehicle_rpm_span",
    "warp",
    "warp_many",
    "warp_map",
    "wave",
    "wb",
    "write_atomic",
    "write_chunk",
    "write_wav",
]

_SUBMODULES = (constants, audio, rtpc, template, index, forza, curves, preview, checks, build, plan, cli)
_SYNC_TARGETS: dict[str, tuple[_ModuleType, ...]] = {
    name: targets
    for name in __all__
    if (targets := tuple(mod for mod in _SUBMODULES if name in mod.__dict__ and mod.__dict__[name] is globals()[name]))
}


class _EngineSound(_ModuleType):
    """Keep package-level monkeypatches and CACHE overrides visible to submodules."""

    def __setattr__(self, name: str, value: object) -> None:
        if name in _SYNC_TARGETS:
            for mod in _SYNC_TARGETS[name]:
                setattr(mod, name, value)
        super().__setattr__(name, value)

    def __delattr__(self, name: str) -> None:
        super().__delattr__(name)
        if name in _SYNC_TARGETS:
            for mod in _SYNC_TARGETS[name]:
                if name in mod.__dict__:
                    delattr(mod, name)


sys.modules[__name__].__class__ = _EngineSound
