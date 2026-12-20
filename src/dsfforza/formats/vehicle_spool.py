"""Driver 1.04 type-2 vehicle reads, shared by conversion and package validation.

See research/spool-limits.md and tools/asi/src/mod_archive.cpp. Only the outer
container changes version. Its individual VEHCs are ordinary game data.
"""

from __future__ import annotations

from dsfforza.formats import chnk

STATIC_READ_BUFFER = 0x280000  # FUN_008FC910, static store at 0x0145A7D0
V1_READ_BUFFER = 0x400000
PLUGIN_READ_BUFFER = 0x2000000  # v2 shared buffer, research/spool-limits.md
CAPABILITY = "archive.vehicle_buffer_v1"
CAPABILITY_V2 = "archive.vehicle_buffer_v2"
EXTENDED_VERSION = 4  # old pkg_open and the stock archive reader only accept v3
STAGING_NOTICE = (
    "CHNK v4 requires dsfcars.asi [archive] vehicle_archive. Stage separately and leave Install/dngvehicles.sp intact."
)
SECTOR = 0x800  # FUN_008FB720


def entry_span(entry: chnk.Entry, size: int) -> int:
    """The entry plus its dword-padded name, rounded to its own alignment."""
    # The engine rounds name length in a byte and uses a 32-bit alignment.
    if len(entry.name_raw) > 252 or not 0 <= entry.align_log2 <= 31:
        raise ValueError(f"{entry.tag}: invalid spool name length or alignment")
    name = (len(entry.name_raw) + 3) & ~3
    align = 1 << entry.align_log2
    return (size + name + align - 1) & -align


def read_size(entry: chnk.Entry, size: int) -> int:
    """FUN_008FB720 transfers a whole number of sectors."""
    return (entry_span(entry, size) + SECTOR - 1) & -SECTOR


def buffer_capability(peak: int) -> str | None:
    """Smallest plugin contract that covers the final rounded reads."""
    if peak > V1_READ_BUFFER:
        return CAPABILITY_V2
    return CAPABILITY if peak > STATIC_READ_BUFFER else None


def root_version(peak: int) -> int:
    if peak > PLUGIN_READ_BUFFER:
        raise ValueError(f"VEHC read size {peak:#x} exceeds plugin buffer {PLUGIN_READ_BUFFER:#x}")
    return EXTENDED_VERSION if peak > STATIC_READ_BUFFER else 3


def output_version(entries: list[chnk.Entry], memo: dict, *, merged: bool) -> int:
    """Decide from the final serialized sizes, including names and variants.

    Only merged archives read sectors directly from the backing file.
    The package reader supplies the zero padding for each individual car.
    """
    total, offsets, sizes = chnk.layout(entries, memo)
    peak = 0
    for entry, offset, size in zip(entries, offsets, sizes, strict=True):
        if entry.tag != "VEHC":
            continue
        read = read_size(entry, size)
        if merged and (offset % SECTOR or offset + read > total):
            raise ValueError(f"VEHC at {offset:#x} lacks sector alignment or padding")
        peak = max(peak, read)
    return root_version(peak)
