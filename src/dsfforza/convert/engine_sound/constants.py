"""Shared constants and low-level helpers for engine sound conversion."""

from __future__ import annotations

from pathlib import Path

from dsfforza import REPO
from dsfforza.formats import wwise_bank as wb

DEFAULT_DSF = REPO / "out" / "vanilla" / "Install" / "dngvehicles.sp"
CACHE = REPO / "out" / "cache" / "sound"
RPM = 0x9C4D0121
RATE = 32000
VSVH_SIZE = 0x9C
VSVH_EVENTS = (0x04, 0x0C)  # Play events of set A and set B
# VSVH fields holding event IDs of the vehicle's own bank: on all 150 vanilla cars
# every non-zero value at these offsets is an Event in the car's bank, and no
# other field ever is (research/engine-sound.md).
EVENT_FIELDS = (
    0x04,
    0x08,
    0x0C,
    0x10,
    0x14,
    0x1C,
    0x24,
    0x28,
    0x2C,
    0x34,
    0x38,
    0x3C,
    0x40,
    0x44,
    0x48,
    0x54,
    0x58,
    0x5C,
    0x68,
    0x6C,
    0x70,
    0x74,
    0x78,
)
ENGINE_TYPE_FIELD = 0x4C
# VSVH+4C -> sw_engine_type state (Driver.exe 0x550300: value - 1 indexes a table, out of range = v8;
# 10 maps to il5, not il6). The states pick one of three rpm-following tone generators in the
# HUD bank of WWiseDefault.pck: 200 Hz at 12000 rpm (v8, h4, il4), 250 Hz (il5, v10), 300 Hz
# (v6, vr6, h6, v12, il6), i.e. 1, 1.25 and 1.5 times the crank frequency.
ENGINE_TYPES = {1: "v6", 2: "v8", 3: "v10", 4: "v12", 5: "vr6", 6: "h4", 7: "h6", 8: "il4", 9: "il5", 10: "il5"}
TEMPLATE_SLOTS = range(6, 9)  # loops per set of a usable template ("370Z layout")
# Each Forza bank gets its own 512-ID slice (9 local bits; largest vanilla template is 237 IDs,
# plus at most ~30 electric/hybrid motor IDs) under a 23-bit car namespace (8,388,607 buckets).
ID_LOCAL_BITS = 9
ID_NAMESPACE_BITS = 32 - ID_LOCAL_BITS
ID_NAMESPACE_MAX = (1 << ID_NAMESPACE_BITS) - 1
MAX_SECONDS = (1.1, 0.8, 0.6)  # loop lengths tried in turn against the NONR budget
EMISSION_GROUP = {"Exhaust": "ExhaustL", "EngineAmbient": "EngineAmbient", "EngineIntake": "EngineIntake"}
# FH1 default.xex 0x824d688c..0x824d68ac -> 0x82bccac4..0x82bccaec -> 0x82bcb180..0x82bcb1d0;
# FM4 default.xex 0x823d388c..0x823d38a4 -> 0x82a859bc..0x82a859e0 -> 0x82a801f0..0x82a8023c:
# EngineAmbient always reads L0; EngineIntake and Exhaust unconditionally index L3 (literal 3).
EMISSION_LEVEL = {"EngineAmbient": "L0", "EngineIntake": "L3", "Exhaust": "L3"}
# Emission per set, first one the car has (race cars often lack one).
SET_EMISSIONS = {"A": ("EngineAmbient", "EngineIntake", "Exhaust"), "B": ("Exhaust", "EngineAmbient", "EngineIntake")}
VANILLA_INDEX_VERSION = 2
PITCH_LIMIT = 4800.0  # cents; every vanilla pitch curve is clamped to +-4800
PITCH_END = 12000.0  # the last x of every vanilla pitch curve (1986 of 1986)
# Target peak for independent per-loop WAV normalization before IMA ADPCM encoding:
# matches vanilla DSF's median loop peak (0.968) and eliminates whole-set peak-crushing.
PEAK_TARGET = 0.97
# Player Exterior bus IDs in WWiseDefault.pck (identical across all 122 vanilla templates:
# Set A 0x043e8270 and Set B 0x3168b708, both 0 dB -> parent bus 0x064f0542 at -3 dB).
BUS_EXT = frozenset({0x043E8270, 0x3168B708})
VOLUME_MIN_DB = -wb.DB963_MAX  # -96.3 dB Wwise v48 floor (Driver.exe 0x00c85800)
# The vehicle_rpm the game sends (research/engine-sound.md, "rpm path"): FUN_008B2370 multiplies
# the shaped rpm by 1 + 0.1 x noise (DAT_00F3F27C; FUN_008BB7C0 is one octave of gradient noise
# over a table filled at run time, taken here as at most 1 in size); FUN_00552920 multiplies
# vehicle_rpm by 1 + (1 - rec+0xB0) x (2 rand - 1) x 0.05 (DAT_00DD6974), where rec+0xB0 is
# FUN_008BBDE0's 1.0, or 0.8 (DAT_00DD6870) while +0xD84 is above 0.9.
RPM_NOISE = 0.1
RPM_JITTER = 0.05 * (1 - 0.8)
VO3D_AUDIO_SHAPE = 596  # p596: FUN_008B2370's rpm + p596 x (rpm^2 / p42 - rpm), read nowhere else


def fnv1(text: str) -> int:
    h = 2166136261
    for c in text.lower().encode():
        h = (h * 16777619) & 0xFFFFFFFF
        h ^= c
    return h


def write_atomic(path: Path, data: bytes) -> None:
    from dsfforza.build import _fs

    _fs.write_atomic(path, data, keep_if_locked=True)
