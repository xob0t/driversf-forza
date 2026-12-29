"""Garage capacity, maker groups and spool ID assignment."""

from __future__ import annotations

import sys
from pathlib import Path

from dsfforza.build.port_batch.roster import Pick
from dsfforza.formats.chnk import ENTRY_LIMIT

GARAGE_IDS = range(1, 62)  # garage loop covers 0..303; 0 is left alone, vanilla starts at 62
HIGH_FIRST_ID = 304
# Garage limits (research/batch.md, confirmed-static): the maker list holds at most
# 40 groups (vanilla: 35 selectable) and 20 cars per group (vanilla: Chevrolet 16), with no
# capacity check, so a garage ID is only given while its maker group has room. The
# margin leaves space for mods that make more vanilla cars selectable (Felony Rework);
# register.lua checks the real table again at runtime.
GARAGE_GROUP_CAP = 20 - 1
GARAGE_GROUPS_CAP = 40 - 1
ASI_GROUPS_CAP = 256 - 1  # tools/asi/dsfcars.ini [garage] max_groups, same mod margin as vanilla
ASI_GROUP_CAP = 1000  # dsfcars.asi [garage] max_cars: a maker group holds all its cars
# --id-policy asi: the low IDs first. 62..303 holds 150 vanilla cars (and spool IDs without
# a vehicleStats entry: 123, 131, 277, 289); the 92 others appear in no traffic set,
# vehicleStats key or model-ID field of the game's Lua (research/asi.md), and the
# archive's own IDs are skipped through `taken` anyway.
ASI_LOW_IDS = list(range(1, 304))
RESERVED_IDS = {622, 623}  # Felony Rework's vehicleStats dummies (not models)


def garage_groups() -> tuple[dict[str, int], dict[str, str]]:
    """({group key: vanilla selectable cars}, {DSF maker key: group key}) from the vanilla
    vehicleStats. The group key is the ManufacturerName string ("ID:242753" = Chevrolet),
    the maker key what gui_assets.dsf_make returns ("CHEVROLET")."""
    try:
        from dsfforza.game import gui_assets

        stats = gui_assets.vanilla_stats()
        makes, _ = gui_assets.vanilla_codes(gui_assets.read_strings())
    except (OSError, ValueError, KeyError):
        return {}, {}
    counts: dict[str, int] = {}
    for sid, fields in stats.items():
        if fields.get("Selectable") == "true" and sid <= 303:
            key = fields.get("ManufacturerName", "")
            counts[key] = counts.get(key, 0) + 1
    return counts, {make: name for make, (_, name) in makes.items()}


def car_groups(picks: list[Pick], group_of: dict[str, str], isos: list[Path] | None = None) -> dict[str, str]:
    """{media: garage group key} as gui_assets.build will name the maker: Forza's own
    maker name (src/dsfforza/formats/forza_strings.py via gui_assets.car_texts) mapped by
    gui_assets.dsf_make to a vanilla maker's "ID:nnnnnn" string, else the plain name."""
    from dsfforza.game import gui_assets

    texts = gui_assets.car_texts([{"media": p.media, "game": p.game} for p in picks], isos)
    out = {}
    for p in picks:
        t = texts[p.media]
        key = gui_assets.dsf_make(t["make"], t["model"])
        out[p.media] = group_of.get(key, key)
    return out


# register.lua: makes without a garage group of their own share these. A plain name: the garage
# files cars by ManufacturerName and builds its groups at each game start (FUN_006C57D0); the save
# keeps flags per model ID, not per group (research/asi.md, "Garage list").
OVERFLOW_GROUP = "ADDED CARS"


def garage_group(group: str, counts: dict[str, int], cap: int, groups_cap: int) -> str | None:
    """The garage maker group a car joins, or None: its own group while it has room (a new
    make opens one while fewer than groups_cap exist), else a shared ADDED CARS, ADDED
    CARS 2 ... group (the same rule as register.lua's garageGroup). One group slot is kept for it."""
    if group in counts:
        if counts[group] < cap:
            return group
    elif len(counts) + (0 if OVERFLOW_GROUP in counts else 1) < groups_cap:  # keep room for the shared group
        return group
    n = 1
    while True:
        name = OVERFLOW_GROUP if n == 1 else f"{OVERFLOW_GROUP} {n}"
        if name in counts and counts[name] < cap:
            return name
        if name not in counts:
            return name if len(counts) < groups_cap else None
        n += 1


def root_limit_of(args) -> int:
    """--root-limit: 1100 (vanilla) unless the install uses dsfcars.asi's archive module."""
    limit = getattr(args, "root_limit", None) or ENTRY_LIMIT
    if limit > ENTRY_LIMIT:
        print(
            f"note: root limit {limit}: the archive needs dsfcars.asi with [archive] enabled "
            f"(the vanilla game reads {ENTRY_LIMIT} entries)",
            file=sys.stderr,
        )
    return limit


def assign_ids(
    picks: list[Pick], taken: set[int], policy: str, first_high: int, isos: list[Path] | None = None
) -> None:
    """policy "garage": IDs 1..61 (listed in the garage) while a maker group has room
    for the car, else first_high and up; "high": first_high and up only; "asi"
    (installs with dsfcars.asi): every free ID below 1000 in order, 1..61, the 92
    IDs in 62..303 the vanilla archive doesn't use, then first_high up, each car
    garage-listed by the plugin while the maker list (ASI_GROUPS_CAP groups) has
    room; the plugin's groups take any number of cars. List order decides which cars get the garage IDs (garage) or the group
    slots (asi). IDs some mod is known to use (RESERVED_IDS) are skipped.

    A car with notes (not on the discs given, its DLC pack not there, no usable host) gets
    no ID but uses up the one it would take without a garage group, so the cars after it
    keep theirs when it can be built later: with the FM4 discs added, the FH1 cars of a list
    keep their IDs, and with them their converted copies (the build ID is part of the reuse
    rule, builder_version.car_key). Under asi that is the ID it would take anyway."""
    low = [i for i in GARAGE_IDS if i not in taken] if policy == "garage" else []
    asi = [i for i in ASI_LOW_IDS if i not in taken and i not in RESERVED_IDS] if policy == "asi" else []
    counts, group_of = garage_groups() if (low or policy == "asi") else ({}, {})
    built = [p for p in picks if not p.notes]
    groups = car_groups(built, group_of, isos) if (low or policy == "asi") and built else {}
    next_id = first_high
    for p in picks:
        if p.notes:
            if asi:
                asi.pop(0)
                continue
            while next_id in taken or next_id in RESERVED_IDS:
                next_id += 1
            next_id += 1
            continue
        own = groups.get(p.media)
        group = garage_group(own, counts, GARAGE_GROUP_CAP, GARAGE_GROUPS_CAP) if low else None
        if group is not None:
            p.spool_id = low.pop(0)
            counts[group] = counts.get(group, 0) + 1
            if group != own:
                p.notes_soft = f"garage group {group}"
            continue
        if low:
            p.notes_soft = "no garage group left"
        if policy == "asi" and own is not None:
            group = garage_group(own, counts, ASI_GROUP_CAP, ASI_GROUPS_CAP)
            if group is None:
                p.notes_soft = "no garage group left (dsfcars.asi)"
            else:
                counts[group] = counts.get(group, 0) + 1
                if group != own:
                    p.notes_soft = f"garage group {group}"
        if asi:
            p.spool_id = asi.pop(0)
            taken.add(p.spool_id)
            continue
        while next_id in taken or next_id in RESERVED_IDS:
            next_id += 1
        if next_id >= 1000:
            raise SystemExit("no free base spool ID below 1000")
        p.spool_id = next_id
        taken.add(next_id)


def vanilla_ids(dsf: Path) -> tuple[int, set[int]]:
    """(how many root entries the vanilla archive has, the spool IDs its vehicles take)."""
    from dsfforza.formats.vehicles import open_shallow

    with dsf.open("rb") as stream:
        entries, _, records = open_shallow(stream)
        return len(entries), {spool_id % 1000 for spool_id, _, _ in records}
