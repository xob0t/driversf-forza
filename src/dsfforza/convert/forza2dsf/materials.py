"""DSF's shared materials the converter draws with, and the limits a converted entry must fit."""

from __future__ import annotations

import fnmatch
import re
import sqlite3
from collections import defaultdict
from collections.abc import Sequence
from pathlib import Path

from dsfforza.convert.dsf_common import (  # noqa: F401 - re-exported for callers/tests
    CHROME,
    CHROME_LOD1,
    GLASS,
    GLASS_LOD1,
    MATERIAL_LAYOUT,
    PAINT,
    PAINT_LOD1,
    ROLE_OF,
    SHARED,
    SHARED_EXTERIOR,
    SPOKE_DISC,
    SPOKE_DISC_LOD1,
    TRIM,
    TRIM_LOD1,
    TYRE,
    TYRE_LOD1,
)
from dsfforza.formats import carbin

DEFAULT_LODS = "4:1,8:3,16:5"  # DSF MODL mask -> Forza LOD
SHADOW_MASK, DEFAULT_SHADOW_LOD = 1, 5
EXTERIOR_MASK = 2
POSITION_SCALE = 4096
# Largest MDXN among vanilla VEHC entries per kind. Spooling a bigger one crashed
# the game (MDXN 0x21D800), so the converter refuses.
MDXN_LIMIT = {0: 0x138800, 1: 0x12D000, 2: 0xDD800}
NONR_LIMIT = {0: 0x6D000, 1: 0x1000, 2: 0x1000}  # SSLP per-kind NONR buffers (spool-limits.md)

# The paint shader overlays the vehicle's chassis texture through UV0. Until
# Forza textures are converted, point every paint vertex at a plain texel the
# Desanne's large paint panels use.
PAINT_UV = (0.835, 0.703)
# Shared trim (GLOBAL_Chassis_Simple) UV: the uniform dark block of the global
# chassis texture (SSIC 00122b73d1fa1227, texels ~(944-1023, 236-268), RG ~24)
# that vanilla trims drawn from a single texel use most (46 hosts: 39% of that area).
TRIM_UV = (0.969, 0.496)
# Shared chrome UV0: the middle of the block of that texture vanilla chrome samples
# most (texels 972-980 x 404-424 on both chrome materials, 150 vehicles; red,
# the grey level, ~98). One texel: Forza's chrome UVs land on its own atlas.
CHROME_UV = (0.9536, 0.8135)
# Vanilla chrome takes its grey per part by where UV0 lands (149 vehicles: the mean R of a
# vehicle's chrome 43 to 156, median 80; most cars span over 30 levels between their
# darker and lighter parts; research/forza-materials.md, "Bare-metal greys"): columns
# x 972 to 1021 of rows 392 to 443, a ramp falling from R 103 (G 126) to 45 (G 58), and
# for its lightest parts a block of R 135, G 135 at x 904 to 941, y 229 to 266 (6 vehicles:
# the Impala taxi, the RS6 Avant...) or one of R 156, G 198 (103 vehicles, small parts).
# Bare-metal trims (trim_art.METAL) take the one nearest their Forza grey; G, the gloss and
# reflection, comes with it. Not 156: its G of 198 made large panels (the Veyron's roof
# scoops, the One-77's grille) bloom in the sky's reflection; 135's G is near CHROME_UV's
# 122. grey -> UV0 (texel centres; ramp columns whose neighbours are within 3).
CHROME_GREYS = {
    135: (922.5 / 1024, 247.5 / 512),
    103: (973.5 / 1024, 416.5 / 512),
    98: (976.5 / 1024, 416.5 / 512),
    92: (981.5 / 1024, 416.5 / 512),
    87: (984.5 / 1024, 416.5 / 512),
    82: (987.5 / 1024, 416.5 / 512),
    74: (992.5 / 1024, 416.5 / 512),
    68: (995.5 / 1024, 416.5 / 512),
    65: (997.5 / 1024, 416.5 / 512),
    62: (1000.5 / 1024, 416.5 / 512),
    57: (1005.5 / 1024, 416.5 / 512),
    49: (1014.5 / 1024, 416.5 / 512),
    45: (1019.5 / 1024, 416.5 / 512),
}


def chrome_grey(grey: float) -> int:
    """The CHROME_GREYS grey nearest an sRGB grey level (0..255)."""
    return min(CHROME_GREYS, key=lambda g: (abs(g - grey), g))


def chrome_uv(technique: str) -> tuple[float, float]:
    """UV0 of a shared-chrome subsection: its grey's texel (dsf_trim_metal#<grey>,
    trim_art), else CHROME_UV (Forza's chrome techniques)."""
    from dsfforza.convert import forza_materials as fm

    return CHROME_GREYS.get(fm.technique_grey(technique), CHROME_UV)


# Licence plates (src/dsfforza/convert/plates.py): vanilla plates are paint-material quads whose
# UV0 covers the plate in the same shared atlas; the synthetic plate sections
# carry those UVs and keep them (add_geometry).
PLATE_TECHNIQUE = "dsf_plate"
# Exposed inner geometry (src/dsfforza/convert/damage/ split_exposed): bonnet/boot undersides
# (technique INNER_TECHNIQUE, paint) and trims under the bonnet. Their
# subsections carry `exposed_uv`, a sentinel UV0 that add_geometry(exposed=True)
# writes and DamagePlan replaces with a projection onto the shared chassis
# texture and a baked sky.
INNER_TECHNIQUE = "dsf_inner"


def material_for(name: str) -> bytes | None:
    from dsfforza.convert import forza_materials as fm

    n = name.lower()
    if n in fm.BODY_WHEEL_BLUR_TECHNIQUES or n == "missing":
        # CCarBodyModel replaces wheel-blur techniques with `missing` (opaque flat dark trim;
        # FH1 0x82da0c58 / FM4 0x828fa3b0). Wheel sections use wheel_material / wheel_role.
        return TRIM
    if "blur" in n:
        return None
    if n.startswith("body") or n in (PLATE_TECHNIQUE, INNER_TECHNIQUE):
        return PAINT
    if "glass" in n or "window" in n:
        return GLASS
    if n in ("tire", "rim", "inner_rim", "tyre"):
        return TYRE
    if n.startswith("chrome") or n == "lights_chrome":
        return CHROME
    return TRIM


def raised_lamp(name: str, names) -> bool:
    """A pop-up or hidden head lamp's raised (open) state: <base>up beside the
    lowered state <base>down or plain <base>, any case (headlightLup /
    headlightLdown, the NSX's headlightLUp, glassLHLup, the Stratos's and Elan's
    headlightRup next to headlightR). Forza draws the lowered state on a parked
    car and its cockpit carbins hold only that; DSF has no vanilla pop-up lamps
    to switch to (research/lights.md, "Pop-up head lamps")."""
    m = re.fullmatch(r"(.+)up", name, re.I)
    if not m:
        return False
    base = m.group(1).lower()
    lowered = {n.lower() for n in names}
    return base + "down" in lowered or base in lowered


# --- Forza stock/upgrade part visibility (FM4 0x828a8a80 / 0x82906630, FH1 0x82bf6988 / 0x82daf2c8) ---
# Confirmed-static in both retail XEXs and Media/cars/Shared.zip/CarPartAttributes.xml
# (research/forza-materials.md, "Stock vs upgrade part selection (#575)").

# The 72 fixed base section names pushed by GetPartsList (FM4 0x828a8a80, FH1 0x82bf6988)
# before appending the installed upgrades' List_PartsStrings tokens.
FORZA_BASE_PARTS: tuple[str, ...] = (
    "body",
    "bumperFrameF",
    "bumperFrameR",
    "mirrorL",
    "mirrorR",
    "trunk",
    "trunk1",
    "grille",
    "wheelLF",
    "wheelLR",
    "wheelRF",
    "wheelRR",
    "interior",
    "seatL",
    "seatR",
    "steering_wheel",
    "headlightL",
    "headlightR",
    "headlightLdown",
    "headlightRdown",
    "taillightL",
    "taillightR",
    "glassF",
    "glassLF",
    "glassLM",
    "glassLR",
    "glassRF",
    "glassRM",
    "glassRR",
    "glassR",
    "glassLHL",
    "glassRHL",
    "glassLTL",
    "glassRTL",
    "glassT",
    "lexanF",
    "lexanLF",
    "lexanLM",
    "lexanLR",
    "lexanRF",
    "lexanRM",
    "lexanRR",
    "lexanR",
    "lexanLHL",
    "lexanRHL",
    "lexanLTL",
    "lexanRTL",
    "lexanT",
    "glassFB",
    "glassLFB",
    "glassLMB",
    "glassLRB",
    "glassRFB",
    "glassRMB",
    "glassRRB",
    "glassRB",
    "glassTB",
    "lexanFB",
    "lexanLFB",
    "lexanLMB",
    "lexanLRB",
    "lexanRFB",
    "lexanRMB",
    "lexanRRB",
    "lexanRB",
    "lexanTB",
    "exhaust",
    "exhaustL",
    "exhaustR",
    "exhausta",
    "exhaustLa",
    "exhaustRa",
)

# Non-upgrade patterns from CarPartAttributes.xml <DefaultParts> (89 entries total, identical
# in FM4 and FH1, loaded by FM4 0x82906d08 / FH1 0x82daf9a0 and used by SetActiveParts at
# FM4 0x82906670..0x829066b0 / FH1 0x82daf308..0x82daf348 when the caller passes an empty
# include vector). Omits the 6 gamedb-controlled upgrade slots (bumperF, bumperR, hood,
# wing, skirtL, skirtR), raised pop-up lamps (headlightLup, headlightRup), and exhaust*
# (selected by _apply_exhaust_rule). Keeping these alongside GetPartsList's 72 fixed names
# preserves stock parts that artists named with `#` -> `a` (e.g. `mirrorRa` on the Minis,
# `wingcentera` on PAN_050_Abruzzi_11) without admitting any upgrade variant.
FORZA_DEFAULT_NON_UPGRADE_PARTS: tuple[str, ...] = (
    "bumper#",
    "bumperFrameF#",
    "bumperFrameR#",
    "mirrorL#",
    "mirrorR#",
    "wingendL#",
    "wingendR#",
    "wingcenter#",
    "wheelLF#",
    "wheelLR#",
    "wheelRF#",
    "wheelRR#",
    "caliperLF#",
    "caliperLR#",
    "caliperRF#",
    "caliperRR#",
    "interior*",
    "headlightL#",
    "headlightR#",
    "taillightL_LOD#",
    "taillightR_LOD#",
    "lampglassL#",
    "lampglassR#",
    "suspension",
    "trunk#",
    "trunk1#",
    "grille#",
    "wing1#",
    "wing2#",
    "wing3#",
    "taillightL#",
    "taillightR#",
)

# NonUpgradeableParts entries from CarPartAttributes.xml inside Shared.zip (identical in FM4
# and FH1), loaded by FM4 0x82906d08 / 0x82905a48 and unconditionally enabled in SetActiveParts
# (FM4 0x8290693c, FH1 0x82daf5c8).
FORZA_NON_UPGRADEABLE_PARTS: tuple[str, ...] = (
    "doorLF*",
    "doorRF*",
    "door*",
    "engine*",
    "badge*",
    "undercarriage*",
    "a_pillar*",
    "boot*",
    "roof1*",
    "roof2*",
    "roof3*",
    "hoodR*",
    "hoodL*",
)

# The 15 gauge families enabled by SetActiveParts (FM4 0x828f89f4..0x828f8d7c, 0x829068a4;
# FH1 0x82daf544). Forza enables `<gauge>_min*` and animates it from header poses; DSF's
# cockpit.fit reads `_min`, `_mid`, and `_max` sections to calibrate each dial's sweep.
FORZA_GAUGE_NAMES: tuple[str, ...] = (
    "speed",
    "tach",
    "fuel",
    "boost",
    "oiltemp",
    "oilpressure",
    "watertemp",
    "volt",
    "gaugea",
    "gaugeb",
    "gaugec",
    "gauged",
    "gaugee",
    "gaugef",
    "power",
)

# CarBodyID-keyed upgrade tables with hasParts=1 (FM4 0x82d8a160, FH1 0x832a1cb8) and a
# PartsStringID column (List_UpgradeRearWing is the 7th, keyed by Ordinal = Data_Car.Id).
FORZA_CARBODY_PART_TABLES: tuple[str, ...] = (
    "List_UpgradeCarBodyFrontBumper",
    "List_UpgradeCarBodyRearBumper",
    "List_UpgradeCarBodyHood",
    "List_UpgradeCarBodySideSkirt",
    "List_UpgradeCarBodyWeight",
    "List_UpgradeCarBodyChassisStiffness",
)

# Upgradeable part base names from List_PartsStrings + SetActiveParts, used only by the
# DB-less fallback when vanilla_sections() is called without a gamedb/media name.
_UPGRADE_FAMILIES: tuple[str, ...] = (
    "bumperf",
    "bumperr",
    "wing",
    "skirtl",
    "skirtr",
    "hood",
    "exhaust",
    "exhaustl",
    "exhaustr",
    "taillightl",
    "taillightr",
    "glassltl",
    "glassrtl",
    "mirrorl",
    "mirrorr",
)

# Per-gamedb cache: (resolved_path, mtime_ns, size) -> {media_lower: (includes, excludes)}.
_STOCK_PARTS_CACHE: dict[tuple[str, int, int], dict[str, tuple[tuple[str, ...], tuple[str, ...]]]] = {}


def _parse_parts_strings(ps_map: dict[int, str], psids: Sequence[int]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Split List_PartsStrings rows on ',' (0x2c) and route leading '-' (0x2d) to excludes
    (FM4 0x828a991c..0x828a9988, FH1 0x82bf7820..0x82bf788c)."""
    inc: list[str] = []
    exc: list[str] = []
    for pid in psids:
        for raw in ps_map.get(pid, "").split(","):
            tok = raw.strip()
            if not tok:
                continue
            if tok.startswith("-"):
                exc.append(tok[1:])
            else:
                inc.append(tok)
    return tuple(inc), tuple(exc)


def _carbody_stock_psids(con: sqlite3.Connection) -> dict[int, list[int]]:
    out: dict[int, list[int]] = defaultdict(list)
    for tbl in FORZA_CARBODY_PART_TABLES:
        cols = [r[1] for r in con.execute(f'PRAGMA table_info("{tbl}")')]
        cb_col = next((c for c in cols if c.lower() == "carbodyid"), None)
        ps_col = next((c for c in cols if c.lower() == "partsstringid"), None)
        if cb_col is None or ps_col is None:
            continue
        for cbid, psid in con.execute(f'SELECT "{cb_col}", "{ps_col}" FROM "{tbl}" WHERE IsStock = 1'):
            if psid is not None and int(psid) != 0:
                out[cbid].append(int(psid))
    return out


def _load_stock_parts_index(db_path: Path) -> dict[str, tuple[tuple[str, ...], tuple[str, ...]]]:
    st = db_path.stat()
    key = (str(db_path.resolve()), st.st_mtime_ns, st.st_size)
    cached = _STOCK_PARTS_CACHE.get(key)
    if cached is not None:
        return cached

    con = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
    try:
        ps = {int(r[0]): r[1] for r in con.execute("SELECT Id, PartsString FROM List_PartsStrings")}
        cars = con.execute("SELECT Id, MediaName FROM Data_Car").fetchall()
        body_by_car = dict(con.execute("SELECT Ordinal, CarBodyID FROM List_UpgradeCarBody WHERE IsStock = 1"))
        rw_by_car: dict[int, list[int]] = defaultdict(list)
        for cid, psid in con.execute("SELECT Ordinal, PartsStringId FROM List_UpgradeRearWing WHERE IsStock = 1"):
            if psid is not None and int(psid) != 0:
                rw_by_car[cid].append(int(psid))
        cb_psids = _carbody_stock_psids(con)

        index: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {}
        for cid, media in cars:
            if not media:
                continue
            psids = list(rw_by_car.get(cid, ()))
            cbid = body_by_car.get(cid)
            if cbid is not None:
                psids.extend(cb_psids.get(cbid, ()))
            index[media.lower()] = _parse_parts_strings(ps, psids)
    except sqlite3.Error:
        return {}
    finally:
        con.close()

    _STOCK_PARTS_CACHE[key] = index
    return index


def stock_part_tokens(
    gamedb: Path | Sequence[Path] | None, name: str | None
) -> tuple[tuple[str, ...], tuple[str, ...]] | None:
    """(include_tokens, exclude_tokens) from Forza's gamedb.slt List_PartsStrings for `name`'s
    stock (IsStock = 1) rows across the 7 visual upgrade tables (FM4 0x828a8a80, FH1 0x82bf6988).
    Returns None if `name` is not found or no readable gamedb is given."""
    if not name or gamedb is None:
        return None
    paths = [gamedb] if isinstance(gamedb, (str, Path)) else list(gamedb)
    low = name.lower()
    for p in paths:
        path = Path(p)
        if not path.is_file():
            continue
        hit = _load_stock_parts_index(path).get(low)
        if hit is not None:
            return hit
    return None


def _glob_ci(name: str, pattern: str) -> bool:
    """Case-insensitive `*`/`?` glob match (FM4 0x82937338 with case_sensitive=0)."""
    nl = name.lower()
    pl = pattern.lower()
    if "*" not in pl and "?" not in pl and "[" not in pl:
        return nl == pl
    if pl.endswith("*") and "*" not in pl[:-1] and "?" not in pl and "[" not in pl:
        return nl.startswith(pl[:-1])
    return fnmatch.fnmatchcase(nl, pl)


def _is_placeholder_stub(section: carbin.Section) -> bool:
    """Turn 10 empty-slot placeholder mesh: every LOD 1 subsection uses the dummy material
    `<section>_LOD1` (e.g. 8-tri placeholder meshes on `exhaustLa`/`exhaustRa` of TOY_Camry_07,
    LAM_ReventonRoadster_09, KEN_T440_12, NIS_Leaf_11 — never a real Forza shader technique)."""
    l1 = [sub for sub in section.subsections if sub.lod == 1]
    return bool(l1) and all(sub.material.lower() == f"{section.name.lower()}_lod1" for sub in l1)


def _apply_exhaust_rule(sections: list[carbin.Section], vis: list[bool]) -> None:
    """Rear-bumper-keyed exhaust selection (FM4 0x82906974..0x82906cf8, FH1 0x82daf610..0x82daf990):
    extract the suffix after `bumperR` (7 chars) of the active rear bumper, turn off all
    `exhaust*`, and enable matching L/R (or single centre) exhausts. Skips Turn 10 `<name>_LOD1`
    placeholder stubs so empty placeholder meshes never suppress a real `exhausta`, and if no standard
    `exhaust[LR]?<suffix|a|>` exists at all, preserves non-upgrade `exhaust*` (e.g. `exhaustaL`/
    `exhaustaR`) rather than blanking the car's only exhausts."""
    names = [s.name for s in sections]
    active_br = next((n for n, v in zip(names, vis) if v and _glob_ci(n, "bumperR*")), None)
    if active_br is None:
        return
    suffix = active_br[7:]
    for i, n in enumerate(names):
        if _glob_ci(n, "exhaust*"):
            vis[i] = False
    if len(suffix) != 1:
        return

    def enable_real(pattern: str) -> bool:
        hit = False
        for i, sec in enumerate(sections):
            if not _is_placeholder_stub(sec) and _glob_ci(sec.name, pattern):
                vis[i] = True
                hit = True
        return hit

    any_lr = False
    for side in ("exhaustL", "exhaustR"):
        if enable_real(side + suffix) or enable_real(side + "a") or enable_real(side):
            any_lr = True
    matched = any_lr or enable_real("exhaust" + suffix) or enable_real("exhausta") or enable_real("exhaust")
    if not matched:
        for i, sec in enumerate(sections):
            low = sec.name.lower()
            if (
                low.startswith("exhaust")
                and not _is_placeholder_stub(sec)
                and not low.endswith("race")
                and not re.fullmatch(r"exhaust[lr]?[b-z]", low)
            ):
                vis[i] = True


def _make_part_enabler(low_names: list[str], vis: list[bool]):
    by_low: dict[str, list[int]] = defaultdict(list)
    for i, ln in enumerate(low_names):
        by_low[ln].append(i)

    def enable(pattern: str) -> bool:
        pl = pattern.lower()
        if "*" not in pl and "?" not in pl and "[" not in pl:
            idxs = by_low.get(pl)
            if not idxs:
                return False
            for i in idxs:
                vis[i] = True
            return True
        if pl.endswith("*") and "*" not in pl[:-1] and "?" not in pl and "[" not in pl:
            pref = pl[:-1]
            hit = False
            for i, ln in enumerate(low_names):
                if ln.startswith(pref):
                    vis[i] = True
                    hit = True
            return hit
        hit = False
        for i, ln in enumerate(low_names):
            if fnmatch.fnmatchcase(ln, pl):
                vis[i] = True
                hit = True
        return hit

    return enable


def _select_active_parts(
    sections: list[carbin.Section],
    stock_includes: Sequence[str],
    stock_excludes: Sequence[str],
) -> list[carbin.Section]:
    """Port of Forza's SetActiveParts (FM4 0x82906630, FH1 0x82daf2c8)."""
    names = [s.name for s in sections]
    low_names = [n.lower() for n in names]
    vis = [False] * len(sections)
    enable = _make_part_enabler(low_names, vis)

    # 1. Fixed 72 base parts + CarPartAttributes.xml non-upgrade <DefaultParts> + stock
    #    List_PartsStrings positive tokens (FM4 0x82906670..0x82906854).
    for item in (*FORZA_BASE_PARTS, *FORZA_DEFAULT_NON_UPGRADE_PARTS, *stock_includes):
        pat = item.replace("#", "A")
        if not enable(pat):
            pat = item.replace("#", "")
            enable(pat)
        enable(pat + "_*")

    # 2. Stock List_PartsStrings negative tokens, e.g. `-seatL`/`-seatR` (FM4 0x82906858..0x829068a0).
    for item in stock_excludes:
        for i, n in enumerate(names):
            if _glob_ci(n, item):
                vis[i] = False

    # 3. Cockpit gauge needles (FM4 0x829068a4..0x82906938 enables `<gauge>_min*`; DSF cockpit.fit
    # also needs `_mid*` and `_max*` to calibrate dial sweep angles).
    for gauge in FORZA_GAUGE_NAMES:
        for pose in ("_min*", "_mid*", "_max*"):
            enable(gauge + pose)

    # 4. NonUpgradeableParts from CarPartAttributes.xml (FM4 0x8290693c..0x82906970).
    for pat in FORZA_NON_UPGRADEABLE_PARTS:
        enable(pat)

    # 5. Non-upgrade glazing not listed among GetPartsList's 44 fixed glass*/lexan* names
    #    (interior bulkhead `glassM` and lowered pop-up covers `glassLHLdown`/`glassRHLdown`):
    #    preserve unless explicitly excluded, a raised pop-up, or an aftermarket lamp variant.
    name_set = set(names)
    for i, n in enumerate(names):
        low = n.lower()
        if (
            not vis[i]
            and low.startswith(("glass", "lexan"))
            and not raised_lamp(n, name_set)
            and not re.fullmatch(r"(glass|lexan)(lhl|rhl|ltl|rtl)[b-z]", low)
            and not any(_glob_ci(n, exc) for exc in stock_excludes)
        ):
            vis[i] = True

    # 6. Rear-bumper-keyed exhaust selection.
    _apply_exhaust_rule(sections, vis)
    return [s for s, v in zip(sections, vis) if v]


def _vanilla_fallback(sections: list[carbin.Section]) -> list[carbin.Section]:
    """DB-less fallback derived from Forza's List_PartsStrings naming conventions when
    vanilla_sections() is called without a gamedb/media name."""
    names = {s.name for s in sections}
    low_names = {n.lower() for n in names}
    base_low = {b.lower() for b in FORZA_BASE_PARTS}
    keep = []
    for s in sections:
        name = s.name
        low = name.lower()
        if low.endswith("race") and low != "race":
            continue
        if raised_lamp(name, names):
            continue
        if low in base_low:
            keep.append(s)
            continue
        m_fam = re.fullmatch(r"([a-z]+)([a-z0-9])", low)
        if m_fam and m_fam.group(1) in _UPGRADE_FAMILIES and m_fam.group(2) != "a":
            continue
        m = re.fullmatch(r"(.*?)([a-z])", name)
        if (
            m
            and m.group(1)
            and m.group(2) != "a"
            and (m.group(1).lower() + "a" in low_names or m.group(1).lower() + "b" in low_names)
        ):
            continue
        keep.append(s)
    return keep


def vanilla_sections(
    sections: list[carbin.Section],
    *,
    name: str | None = None,
    gamedb: Path | Sequence[Path] | None = None,
) -> list[carbin.Section]:
    """Keep Forza's stock (vanilla) sections using gamedb.slt + Forza's SetActiveParts rules
    (FM4 0x828a8a80 / 0x82906630, FH1 0x82bf6988 / 0x82daf2c8). Falls back to List_PartsStrings
    naming conventions when no gamedb / media name is supplied (standalone tests)."""
    tokens = stock_part_tokens(gamedb, name)
    if tokens is not None:
        return _select_active_parts(sections, tokens[0], tokens[1])
    return _vanilla_fallback(sections)
